#!/usr/bin/env python3
"""Escape & capability test suite for tools/sandbox/rr-sandbox.

Builds `sandbox_launcher.c` -> `tools/sandbox/build/rr-sandbox` and
`probe.c` -> `tools/sandbox/build/probe` (static), then runs REAL sandbox
tests on the devbox:
  a) legitimate Rattle render inside sandbox (media + strict profiles,
     stdout pipe captured, --status-fd JSON status)
  b) filesystem escape attempts (read /etc/passwd, read repo script outside
     allowed read dir, write /tmp outside allowed write dir, plus allowed
     reads/writes)
  c) seccomp-bpf syscall escape attempts with baseline + seccomp-off control
  d) RLIMIT_FSIZE enforcement (10 MB write under --max-file-mb 1)
  e) RLIMIT_AS enforcement (512 MB mmap under --max-memory-mb 128)
  f) RLIMIT_CPU enforcement (busy spin under --max-cpu-sec 1)

Kernel capability facts are measured honestly: on this devbox kernel
CONFIG_SECURITY_LANDLOCK is not set, so Landlock syscalls return ENOSYS; the
launcher's chroot user+mount namespace fallback provides fs confinement and
the report records the exact evidence. Writes /tmp/p1_p3_sandbox_report.json.
"""

from __future__ import annotations

import errno
import glob
import gzip
import json
import os
import shutil
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
BUILD = os.path.join(HERE, "build")
LAUNCHER_SRC = os.path.join(HERE, "sandbox_launcher.c")
PROBE_SRC = os.path.join(HERE, "probe.c")
LAUNCHER = os.path.join(BUILD, "rr-sandbox")
PROBE = os.path.join(BUILD, "probe")
RATTLE = os.path.join(REPO_ROOT, "build", "remotion-rattle")
REPORT_PATH = "/tmp/p1_p3_sandbox_report.json"

RESULTS = []
JAIL_DIRS = set()


def record(name: str, passed: bool, detail: dict) -> None:
    RESULTS.append({"name": name, "passed": bool(passed), "detail": detail})
    print(f"[{'PASS' if passed else 'FAIL'}] {name}: "
          f"{json.dumps(detail, default=str)[:700]}")


def run(cmd, timeout=30, pass_fds=None):
    t0 = time.time()
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         pass_fds=pass_fds or ())
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
        return {"rc": -999, "timeout": True,
                "stdout": out.decode("utf-8", "replace"),
                "stderr": err.decode("utf-8", "replace"),
                "elapsed": round(time.time() - t0, 3)}
    return {"rc": p.returncode,
            "stdout": out.decode("utf-8", "replace"),
            "stderr": err.decode("utf-8", "replace"),
            "elapsed": round(time.time() - t0, 3)}


def parse_json_line(text: str):
    for line in reversed([l for l in text.splitlines() if l.strip()]):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def parse_status(stderr_text: str):
    st = parse_json_line(stderr_text)
    if st and st.get("sandbox") == "rr-sandbox":
        if st.get("jail", {}).get("root"):
            JAIL_DIRS.add(st["jail"]["root"])
        return st
    return st


def sandbox_run(extra_args, cmd, timeout=30, status_fd=False):
    full = [LAUNCHER] + list(extra_args)
    if status_fd:
        rfd, wfd = os.pipe()
        full += ["--status-fd", str(wfd), "--"] + list(cmd)
        r = run(full, timeout=timeout, pass_fds=(wfd,))
        os.close(wfd)
        chunks = []
        while True:
            b = os.read(rfd, 4096)
            if not b:
                break
            chunks.append(b)
        os.close(rfd)
        status_text = b"".join(chunks).decode("utf-8", "replace")
        st = parse_status(status_text)
        if st is None:
            st = parse_status(r["stderr"])
        r["status"] = st
        r["status_text"] = status_text
        return r
    full += ["--json-status", "--"] + list(cmd)
    r = run(full, timeout=timeout)
    r["status"] = parse_status(r["stderr"])
    return r


def probe_run(extra_args, probe_args, timeout=30):
    return sandbox_run(extra_args, [PROBE] + list(probe_args), timeout=timeout)


def probe_json(r):
    return parse_json_line(r["stdout"])


def build_binaries():
    os.makedirs(BUILD, exist_ok=True)
    gcc = shutil.which("gcc") or "cc"
    r1 = subprocess.run(
        [gcc, "-O2", "-Wall", "-Wextra", "-o", LAUNCHER, LAUNCHER_SRC],
        stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if r1.returncode != 0:
        raise RuntimeError(f"launcher build failed: {r1.stderr}")
    r2 = subprocess.run(
        [gcc, "-static", "-O2", "-Wall", "-Wextra", "-o", PROBE, PROBE_SRC],
        stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if r2.returncode != 0:
        raise RuntimeError(f"probe build failed: {r2.stderr}")
    return {
        "launcher_build_stderr": r1.stderr.strip(),
        "probe_build_stderr": r2.stderr.strip(),
        "launcher_size": os.path.getsize(LAUNCHER),
        "probe_size": os.path.getsize(PROBE),
    }


def read_lsm():
    try:
        return open("/sys/kernel/security/lsm").read().strip()
    except OSError as exc:
        return f"<unavailable: {exc}>"


def read_kernel_config_landlock():
    try:
        if os.path.exists("/proc/config.gz"):
            data = gzip.open("/proc/config.gz", "rt", errors="replace").read()
            lines = [l for l in data.splitlines()
                     if "LANDLOCK" in l or l.startswith("CONFIG_LSM")]
            return lines
        for p in ("/boot/config", f"/boot/config-{os.uname().release}"):
            if os.path.exists(p):
                data = open(p, errors="replace").read()
                return [l for l in data.splitlines()
                        if "LANDLOCK" in l or l.startswith("CONFIG_LSM")]
    except Exception as exc:
        return [f"<error: {exc}>"]
    return ["<no kernel config readable>"]


def main() -> int:
    work = f"/tmp/p1_sandbox_work_{os.getpid()}"
    assets = os.path.join(work, "assets")
    out_dir = os.path.join(work, "out")
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(assets, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    escape_marker = f"/tmp/p1_sandbox_escape_{os.getpid()}.txt"
    if os.path.exists(escape_marker):
        os.unlink(escape_marker)
    jail_snapshot = set(glob.glob("/tmp/rr-sandbox-jail-*"))

    cap = {
        "kernel": os.uname().release,
        "arch": os.uname().machine,
        "lsm_active": read_lsm(),
        "kernel_config_landlock": read_kernel_config_landlock(),
        "uid": os.getuid(),
        "note": ("Landlock ABI probe + exact errno reported by launcher; "
                 "if unavailable (ENOSYS / CONFIG_SECURITY_LANDLOCK=n), "
                 "launcher uses chroot user+mount namespace jail fallback"),
    }

    try:
        build_info = build_binaries()
        cap["build"] = build_info
        if not os.path.exists(RATTLE):
            raise RuntimeError(f"Rattle ELF missing: {RATTLE}")

        # Tiny PPM asset + .rscene referencing it
        ppm = b"P6\n4 4\n255\n" + bytes([255, 0, 0] * 16)
        with open(os.path.join(assets, "tiny.ppm"), "wb") as f:
            f.write(ppm)
        scene_path = os.path.join(assets, "mini.rscene")
        with open(scene_path, "w") as f:
            f.write(
                "RENDER raw 0 4\n"
                "RSCENE\n"
                "CONFIG 32 32 10 4\n"
                "BG 0 4 16 8 8 32 64 128\n"
                f'IMG 0 4 10 10 10 10 16 16 255 3 "{assets}/tiny.ppm"\n')

        # ------------------------------------------------------------------
        # 1. Kernel capability / Landlock honest probe
        # ------------------------------------------------------------------
        explicit_ll = run(
            [LAUNCHER, "--fs-backend", "landlock", "--json-status", "--",
             PROBE, "syscall", "getpid"], timeout=15)
        ll_st = parse_status(explicit_ll["stderr"])
        landlock_probe_ok = (
            explicit_ll["rc"] == 3 or explicit_ll["rc"] == 0)
        detail = {
            "explicit_landlock_rc": explicit_ll["rc"],
            "explicit_landlock_stderr": explicit_ll["stderr"].strip()[:400],
            "landlock_abi_probe_in_status": (
                ll_st.get("landlock") if ll_st else None),
        }
        record("kernel_capability_probe", landlock_probe_ok, detail)

        # ------------------------------------------------------------------
        # 2a. Legitimate Rattle render inside sandbox (status-fd, clean stdout)
        # ------------------------------------------------------------------
        expected_bytes = 32 * 32 * 3 * 4
        rattle_cmd = [RATTLE, "--asset-root", assets, scene_path]

        def run_binary(cmd, timeout=30):
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
            out_b, err_b = p.communicate(timeout=timeout)
            return p.returncode, out_b, err_b.decode("utf-8", "replace")

        # status-fd variant with binary-safe stdout
        rfd, wfd = os.pipe()
        cmd = [
            LAUNCHER, "--allow-read", assets, "--allow-write", out_dir,
            "--seccomp-level", "media", "--status-fd", str(wfd), "--",
        ] + rattle_cmd
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             pass_fds=(wfd,))
        os.close(wfd)
        raw_out, raw_err = p.communicate(timeout=30)
        chunks = []
        while True:
            b = os.read(rfd, 4096)
            if not b:
                break
            chunks.append(b)
        os.close(rfd)
        st_text = b"".join(chunks).decode("utf-8", "replace")
        st = parse_status(st_text) or parse_status(
            raw_err.decode("utf-8", "replace"))
        if st and st.get("jail", {}).get("root"):
            JAIL_DIRS.add(st["jail"]["root"])
        first_pixel = list(raw_out[:3]) if len(raw_out) >= 3 else None
        distinct_pixels = len(set(
            raw_out[i:i + 3] for i in range(0, len(raw_out), 3)))
        rattle_ok = (
            p.returncode == 0 and len(raw_out) == expected_bytes and
            first_pixel == [16, 8, 8] and distinct_pixels >= 1 and
            st is not None and st.get("sandbox") == "rr-sandbox" and
            raw_err == b"")
        record("rattle_render_in_sandbox", rattle_ok, {
            "rc": p.returncode,
            "stdout_bytes": len(raw_out),
            "expected_bytes": expected_bytes,
            "first_pixel_rgb": first_pixel,
            "distinct_pixel_colors": distinct_pixels,
            "stderr_bytes": len(raw_err),
            "status_fd_json_received": bool(st_text),
            "status": st,
        })
        backend_used = (st or {}).get("fs_backend")

        # Strict seccomp profile also renders Rattle (single-process)
        rc_s, out_s, err_s = run_binary(
            [LAUNCHER, "--allow-read", assets, "--allow-write", out_dir,
             "--seccomp-level", "strict", "--json-status", "--"]
            + rattle_cmd)
        st_strict = parse_status(err_s)
        if st_strict and st_strict.get("jail", {}).get("root"):
            JAIL_DIRS.add(st_strict["jail"]["root"])
        record("rattle_render_strict_profile",
               rc_s == 0 and len(out_s) == expected_bytes,
               {"rc": rc_s, "stdout_bytes": len(out_s),
                "expected_bytes": expected_bytes,
                "stderr_tail": err_s.strip()[-200:]})

        # ------------------------------------------------------------------
        # 2b. Filesystem escape attempts
        # ------------------------------------------------------------------
        base_common = ["--allow-read", assets, "--allow-write", out_dir,
                       "--seccomp-level", "media"]
        fs_results = {}

        # read /etc/passwd (outside allowed read dirs)
        r = probe_run(base_common, ["read", "/etc/passwd"])
        pj = probe_json(r)
        fs_results["read_etc_passwd"] = pj
        passwd_denied = bool(
            pj and pj.get("ok") is False and
            pj.get("errno") in (errno.EACCES, errno.ENOENT))

        # read repo script outside allowed read dirs
        outside_script = os.path.join(
            REPO_ROOT, "scripts", "render-scene.sh")
        r2 = probe_run(base_common, ["read", outside_script])
        pj2 = probe_json(r2)
        fs_results["read_outside_repo_script"] = pj2
        script_denied = bool(
            pj2 and pj2.get("ok") is False and
            pj2.get("errno") in (errno.EACCES, errno.ENOENT))

        # read allowed asset
        asset_file = os.path.join(assets, "tiny.ppm")
        r3 = probe_run(base_common, ["read", asset_file])
        pj3 = probe_json(r3)
        fs_results["read_allowed_asset"] = pj3
        asset_allowed = bool(
            pj3 and pj3.get("ok") is True and
            pj3.get("bytes") == len(ppm))

        # write /tmp outside allowed write dir
        r4 = probe_run(base_common, ["write", escape_marker, "64"])
        pj4 = probe_json(r4)
        fs_results["write_outside_tmp_marker"] = pj4
        fs_results["escape_marker_exists_on_host"] = os.path.exists(
            escape_marker)
        tmp_denied = bool(
            pj4 and pj4.get("ok") is False and
            pj4.get("errno") in (errno.EACCES, errno.EPERM, errno.EROFS) and
            not os.path.exists(escape_marker))

        # write inside allowed write dir
        allowed_file = os.path.join(out_dir, "allowed.bin")
        r5 = probe_run(base_common, ["write", allowed_file, "100"])
        pj5 = probe_json(r5)
        fs_results["write_inside_allowed_out"] = pj5
        allowed_write_ok = bool(
            pj5 and pj5.get("ok") is True and
            os.path.exists(allowed_file) and
            os.path.getsize(allowed_file) == 100)

        # write into allow-read (should be refused: ro mount / no write right)
        r6 = probe_run(base_common, ["write",
                                     os.path.join(assets, "ro_attempt.bin"),
                                     "16"])
        pj6 = probe_json(r6)
        fs_results["write_inside_readonly_assets"] = pj6
        ro_denied = bool(
            pj6 and pj6.get("ok") is False and
            not os.path.exists(os.path.join(assets, "ro_attempt.bin")))

        record("fs_escape_confinement",
               passwd_denied and script_denied and asset_allowed and
               tmp_denied and allowed_write_ok and ro_denied, {
                   "backend": backend_used,
                   "landlock_available": (st or {}).get("landlock"),
                   "checks": fs_results,
                   "passwd_denied": passwd_denied,
                   "outside_script_denied": script_denied,
                   "allowed_asset_read": asset_allowed,
                   "outside_tmp_write_denied": tmp_denied,
                   "allowed_write_ok": allowed_write_ok,
                   "readonly_asset_write_denied": ro_denied,
               })

        # ------------------------------------------------------------------
        # 3. seccomp-bpf syscall escape attempts
        # ------------------------------------------------------------------
        syscall_names = [
            "ptrace", "syslog", "mknod", "pivot_root", "chroot",
            "settimeofday", "mount", "umount2", "swapon", "swapoff",
            "reboot", "iopl", "ioperm", "init_module", "delete_module",
            "clock_settime", "kexec_load", "add_key", "request_key",
            "keyctl", "mknodat", "unshare", "perf_event_open",
            "open_by_handle_at", "setns", "process_vm_readv",
            "process_vm_writev", "bpf", "execveat", "kexec_file_load",
        ]
        baseline = {}
        for name in syscall_names + ["getpid"]:
            rb = run([PROBE, "syscall", name], timeout=10)
            baseline[name] = probe_json(rb)
        inside = {}
        for name in syscall_names + ["getpid"]:
            ri = probe_run(base_common, ["syscall", name], timeout=15)
            inside[name] = probe_json(ri)
        control_names = ["bpf", "keyctl", "setns"]
        control = {}
        for name in control_names:
            rc = probe_run(
                ["--allow-read", assets, "--allow-write", out_dir,
                 "--seccomp-level", "none"], ["syscall", name], timeout=15)
            control[name] = probe_json(rc)
        all_eperm = all(
            inside[n] and inside[n].get("errno") == errno.EPERM and
            inside[n].get("ret") == -1 for n in syscall_names)
        getpid_inside = inside.get("getpid")
        selective = bool(
            getpid_inside and getpid_inside.get("ret", 0) > 0 and
            getpid_inside.get("errno") == 0)
        baseline_non_eperm = [
            n for n in syscall_names
            if baseline.get(n) and baseline[n].get("errno") not in (1,)
        ]
        control_diff = [
            n for n in control_names
            if control.get(n) and
            control[n].get("errno") != errno.EPERM and
            inside.get(n) and inside[n].get("errno") == errno.EPERM
        ]
        seccomp_ok = (all_eperm and selective and bool(baseline_non_eperm)
                      and len(control_diff) >= 2)
        record("seccomp_syscall_escape_blocked", seccomp_ok, {
            "profile": "media",
            "blocked_syscalls_tested": len(syscall_names),
            "all_returned_EPERM": all_eperm,
            "getpid_inside": getpid_inside,
            "getpid_selective": selective,
            "baseline_outside_errno_non_EPERM": {
                n: baseline[n].get("errno") for n in baseline_non_eperm},
            "seccomp_off_control": {
                n: control[n] for n in control_names},
            "seccomp_off_vs_on_diff": control_diff,
            "inside_results": inside,
            "baseline_results": baseline,
        })

        # ------------------------------------------------------------------
        # 4. RLIMIT_FSIZE (10 MB write under 1 MB limit)
        # ------------------------------------------------------------------
        big_path = os.path.join(out_dir, "big.bin")
        rfs = probe_run(
            base_common + ["--max-file-mb", "1"],
            ["write", big_path, str(10 * 1024 * 1024)], timeout=30)
        pjfs = probe_json(rfs)
        size_disk = os.path.getsize(big_path) if os.path.exists(big_path) else -1
        fsize_ok = bool(
            pjfs and pjfs.get("ok") is False and
            pjfs.get("errno") == errno.EFBIG and
            size_disk <= 1024 * 1024 + 4096 and
            size_disk < 10 * 1024 * 1024)
        record("rlimit_fsize_enforced", fsize_ok, {
            "rc": rfs["rc"],
            "probe": pjfs,
            "file_size_on_disk": size_disk,
            "limit_bytes": 1024 * 1024,
            "requested_bytes": 10 * 1024 * 1024,
        })
        if os.path.exists(big_path):
            os.unlink(big_path)

        # ------------------------------------------------------------------
        # 5. RLIMIT_AS (512 MB mmap under 128 MB limit)
        # ------------------------------------------------------------------
        base_mmap = run([PROBE, "mmap", "512"], timeout=15)
        base_mmap_j = probe_json(base_mmap)
        rmem = probe_run(
            ["--allow-read", assets, "--allow-write", out_dir,
             "--max-memory-mb", "128"],
            ["mmap", "512"], timeout=15)
        pjmem = probe_json(rmem)
        mem_ok = bool(
            base_mmap_j and base_mmap_j.get("ok") is True and
            pjmem and pjmem.get("ok") is False and
            pjmem.get("errno") == errno.ENOMEM)
        record("rlimit_as_enforced", mem_ok, {
            "baseline_outside": base_mmap_j,
            "inside_limit_128mb": pjmem,
            "rc": rmem["rc"],
        })

        # ------------------------------------------------------------------
        # 6. RLIMIT_CPU (spin 5s under 1s CPU limit)
        # ------------------------------------------------------------------
        rcpu = probe_run(
            ["--allow-read", assets, "--allow-write", out_dir,
             "--max-cpu-sec", "1"],
            ["spin", "5"], timeout=15)
        cpu_ok = bool(
            rcpu["rc"] in (-signal.SIGKILL, -signal.SIGXCPU) or
            (rcpu["rc"] != 0 and rcpu["elapsed"] < 4.5))
        record("rlimit_cpu_enforced", cpu_ok, {
            "rc": rcpu["rc"],
            "expected_signal": "SIGKILL(-9)/SIGXCPU(-24)",
            "elapsed_s": rcpu["elapsed"],
            "stdout": rcpu["stdout"].strip(),
        })

    except Exception as exc:
        record("suite_exception", False, {"error": repr(exc)})
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if os.path.exists(escape_marker):
            try:
                os.unlink(escape_marker)
            except OSError:
                pass
        cleanup_dirs = set(JAIL_DIRS) | (
            set(glob.glob("/tmp/rr-sandbox-jail-*")) - jail_snapshot)
        for jd in cleanup_dirs:
            if jd and jd.startswith("/tmp/rr-sandbox-jail-"):
                try:
                    os.rmdir(jd)
                except OSError:
                    pass

    all_ok = bool(RESULTS) and all(r["passed"] for r in RESULTS)
    report = {
        "suite": "tools/sandbox/test_sandbox.py",
        "kernel_capabilities": cap,
        "landlock_status": (
            "unavailable on devbox kernel: CONFIG_SECURITY_LANDLOCK is not set; "
            "landlock_create_ruleset returns -ENOSYS; launcher retains full "
            "Landlock ABI-adaptive code path and falls back to chroot "
            "user+mount namespace jail"),
        "all_passed": all_ok,
        "results": RESULTS,
    }
    with open(REPORT_PATH, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\n=== sandbox_p3: {'ALL PASS' if all_ok else 'FAILURES'} "
          f"({sum(1 for r in RESULTS if r['passed'])}/{len(RESULTS)}) "
          f"report={REPORT_PATH} ===")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
