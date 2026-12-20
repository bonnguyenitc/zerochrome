#!/usr/bin/env python3
"""Network egress blocking tests for tools/sandbox/rr-sandbox --block-network.

Verifies:
  a) With --block-network: socket(AF_INET) and socket(AF_INET6) return EPERM(1),
     socket(AF_UNIX) succeeds (fd >= 0), getpid() succeeds, connect to a real
     local loopback TCP server fails EPERM(1) and the server receives 0
     connections, and inherited non-stdio fds are closed before exec.
  b) Control run WITHOUT --block-network (same jail): AF_INET/AF_INET6 sockets
     and loopback TCP connect succeed -> proves the seccomp network rule, not
     jail side effects, caused the block.
  c) Legitimate Rattle ELF render still produces exact bytes with
     --block-network active (stdin/stdout pipes on fds 0/1/2 unaffected).
  d) Out-of-root filesystem reads still EACCES/ENOENT simultaneously with
     --block-network active.
  + strict-net profile and seccomp-level none + --block-network combinations.

Writes /tmp/p1_network_egress_report.json.
"""

from __future__ import annotations

import errno
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
BUILD = os.path.join(HERE, "build")
LAUNCHER_SRC = os.path.join(HERE, "sandbox_launcher.c")
NET_PROBE_SRC = os.path.join(HERE, "net_probe.c")
PROBE_SRC = os.path.join(HERE, "probe.c")
LAUNCHER = os.path.join(BUILD, "rr-sandbox")
NET_PROBE = os.path.join(BUILD, "net_probe")
PROBE_BIN = os.path.join(BUILD, "probe")
RATTLE = os.path.join(REPO_ROOT, "build", "remotion-rattle")
REPORT_PATH = "/tmp/p1_network_egress_report.json"

RESULTS = []


def record(name: str, passed: bool, detail: dict) -> None:
    RESULTS.append({"name": name, "passed": bool(passed), "detail": detail})
    print(f"[{'PASS' if passed else 'FAIL'}] {name}: "
          f"{json.dumps(detail, default=str)[:750]}")


def parse_json_line(text: str):
    for line in reversed([l for l in text.splitlines() if l.strip()]):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def run_capture(cmd, timeout=30, pass_fds=()):
    t0 = time.time()
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         pass_fds=tuple(pass_fds))
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
        return {"rc": -999, "timeout": True, "out_bytes": out,
                "err_bytes": err, "elapsed": round(time.time() - t0, 3),
                "stdout": out.decode("utf-8", "replace"),
                "stderr": err.decode("utf-8", "replace")}
    return {"rc": p.returncode, "timeout": False, "out_bytes": out,
            "err_bytes": err, "elapsed": round(time.time() - t0, 3),
            "stdout": out.decode("utf-8", "replace"),
            "stderr": err.decode("utf-8", "replace")}


class PingServer:
    """Local loopback TCP HTTP-ish server counting accepted connections."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.count = 0
        self.requests = []
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while self.running:
            try:
                conn, addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.count += 1
            try:
                conn.settimeout(1.0)
                data = conn.recv(4096)
                self.requests.append(data.decode("latin1", "replace"))
                conn.sendall(
                    b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nOK")
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def wait_count(self, minimum, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.count >= minimum:
                return True
            time.sleep(0.02)
        return self.count >= minimum

    def stop(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=1.0)


def build_binaries():
    os.makedirs(BUILD, exist_ok=True)
    gcc = shutil.which("gcc") or "cc"
    for src, out, extra in (
            (LAUNCHER_SRC, LAUNCHER, []),
            (NET_PROBE_SRC, NET_PROBE, ["-static"]),
            (PROBE_SRC, PROBE_BIN, ["-static"])):
        r = subprocess.run(
            [gcc] + extra +
            ["-O2", "-Wall", "-Wextra", "-Werror", "-o", out, src],
            stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"build {out} failed: {r.stderr}")


def main() -> int:
    work = f"/tmp/p1_net_work_{os.getpid()}"
    assets = os.path.join(work, "assets")
    out_dir = os.path.join(work, "out")
    probe_dir = os.path.join(work, "probe_dir")
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(assets, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(probe_dir, exist_ok=True)
    jail_snapshot = set(glob.glob("/tmp/rr-sandbox-jail-*"))
    server = None
    extra_fds = []
    try:
        build_binaries()
        # Place static probes inside a jail allow-read/execute dir
        shutil.copy2(NET_PROBE, os.path.join(probe_dir, "net_probe"))
        shutil.copy2(PROBE_BIN, os.path.join(probe_dir, "probe"))
        os.chmod(os.path.join(probe_dir, "net_probe"), 0o755)
        os.chmod(os.path.join(probe_dir, "probe"), 0o755)
        net_probe_in = os.path.join(probe_dir, "net_probe")
        probe_in = os.path.join(probe_dir, "probe")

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

        server = PingServer()
        port = server.port

        base_args = [
            "--allow-read", probe_dir, "--allow-read", assets,
            "--allow-write", out_dir,
            "--max-memory-mb", "1024", "--max-cpu-sec", "10",
            "--max-file-mb", "32",
        ]

        # ------------------------------------------------------------------
        # a) Control (no --block-network) — proves baseline connectivity works
        # ------------------------------------------------------------------
        rfd, wfd = os.pipe()
        extra_fds.extend([rfd, wfd])
        ctrl = run_capture(
            [LAUNCHER] + base_args + [
                "--seccomp-level", "media", "--json-status", "--",
                net_probe_in, "probe", str(port)],
            pass_fds=(wfd,))
        ctrl_json = parse_json_line(ctrl["stdout"])
        ctrl_status = parse_json_line(ctrl["stderr"])
        server.wait_count(1)
        ctrl_count = server.count
        ctrl_ok = bool(
            ctrl["rc"] == 0 and ctrl_json and
            ctrl_json["af_inet"]["fd"] >= 3 and
            ctrl_json["af_inet"]["errno"] == 0 and
            ctrl_json["af_inet6"]["fd"] >= 3 and
            ctrl_json["af_inet6"]["errno"] == 0 and
            ctrl_json["af_unix"]["fd"] >= 3 and
            ctrl_json["af_unix"]["errno"] == 0 and
            ctrl_json["getpid_errno"] == 0 and
            ctrl_json["pid"] > 0 and
            ctrl_json["connect"]["ok"] is True and
            ctrl_json["connect"]["response_ok"] is True and
            ctrl_json["inherited_open_fds"] == 0 and
            ctrl_count >= 1 and
            ctrl_status and ctrl_status["seccomp"]["block_network"] is False)
        record("control_without_block_network_allows_loopback", ctrl_ok, {
            "control_probe": ctrl_json,
            "control_status_seccomp": ctrl_status.get("seccomp")
            if ctrl_status else None,
            "server_connections_after_control": ctrl_count,
            "inherited_pipe_fd_passed": wfd,
        })

        # ------------------------------------------------------------------
        # b) Blocked run with --block-network
        # ------------------------------------------------------------------
        rfd2, wfd2 = os.pipe()
        extra_fds.extend([rfd2, wfd2])
        blocked = run_capture(
            [LAUNCHER] + base_args + [
                "--seccomp-level", "media", "--block-network",
                "--json-status", "--", net_probe_in, "probe", str(port)],
            pass_fds=(wfd2,))
        blk_json = parse_json_line(blocked["stdout"])
        blk_status = parse_json_line(blocked["stderr"])
        time.sleep(0.15)
        blk_count = server.count
        blocked_ok = bool(
            blocked["rc"] == 0 and blk_json and
            blk_json["af_inet"]["fd"] == -1 and
            blk_json["af_inet"]["errno"] == errno.EPERM and
            blk_json["af_inet"]["errno_name"] == "EPERM" and
            blk_json["af_inet6"]["fd"] == -1 and
            blk_json["af_inet6"]["errno"] == errno.EPERM and
            blk_json["af_inet6"]["errno_name"] == "EPERM" and
            blk_json["af_unix"]["fd"] >= 3 and
            blk_json["af_unix"]["errno"] == 0 and
            blk_json["getpid_errno"] == 0 and blk_json["pid"] > 0 and
            blk_json["connect"]["ok"] is False and
            blk_json["connect"]["errno"] == errno.EPERM and
            blk_json["inherited_open_fds"] == 0 and
            blk_count == ctrl_count and
            blk_status and
            blk_status["seccomp"]["block_network"] is True and
            blk_status["seccomp"]["network_blocked"] is True and
            blk_status["inherited_fds_closed"] is True)
        record("block_network_blocks_ip_sockets_and_connect", blocked_ok, {
            "blocked_probe": blk_json,
            "blocked_status_seccomp": blk_status.get("seccomp")
            if blk_status else None,
            "server_connections_before_blocked_run": ctrl_count,
            "server_connections_after_blocked_run": blk_count,
            "fd_passed_into_launcher": wfd2,
            "inherited_open_fds_inside_child":
                blk_json.get("inherited_open_fds") if blk_json else None,
        })

        # ------------------------------------------------------------------
        # c) strict-net profile implies --block-network
        # ------------------------------------------------------------------
        strict_net = run_capture(
            [LAUNCHER] + base_args + [
                "--seccomp-level", "strict-net", "--json-status", "--",
                net_probe_in, "probe", "0"])
        sn_json = parse_json_line(strict_net["stdout"])
        sn_status = parse_json_line(strict_net["stderr"])
        sn_ok = bool(
            strict_net["rc"] == 0 and sn_json and
            sn_json["af_inet"]["errno"] == errno.EPERM and
            sn_json["af_inet6"]["errno"] == errno.EPERM and
            sn_json["af_unix"]["fd"] >= 3 and
            sn_json["getpid_errno"] == 0 and
            sn_status and sn_status["seccomp"]["level"] == "strict-net" and
            sn_status["seccomp"]["block_network"] is True and
            sn_status["seccomp"]["network_blocked"] is True)
        record("strict_net_profile_implies_block_network", sn_ok, {
            "strict_net_probe": sn_json,
            "strict_net_status_seccomp": sn_status.get("seccomp")
            if sn_status else None,
        })

        # ------------------------------------------------------------------
        # d) seccomp-level none + --block-network still enforces socket rule
        #    while media blocklist stays off (bpf returns baseline EINVAL 22,
        #    ptrace PTRACE_TRACEME returns 0)
        # ------------------------------------------------------------------
        none_args = [LAUNCHER] + base_args + [
            "--seccomp-level", "none", "--block-network", "--json-status",
            "--"]
        none_net = run_capture(none_args + [net_probe_in, "probe", "0"])
        none_net_json = parse_json_line(none_net["stdout"])
        none_bpf = run_capture(none_args + [probe_in, "syscall", "bpf"])
        none_bpf_json = parse_json_line(none_bpf["stdout"])
        none_ptrace = run_capture(
            none_args + [probe_in, "syscall", "ptrace"])
        none_ptrace_json = parse_json_line(none_ptrace["stdout"])
        none_ok = bool(
            none_net["rc"] == 0 and none_net_json and
            none_net_json["af_inet"]["errno"] == errno.EPERM and
            none_net_json["af_unix"]["fd"] >= 3 and
            none_bpf_json and none_bpf_json["errno"] == errno.EINVAL and
            none_ptrace_json and none_ptrace_json["errno"] == 0)
        record("seccomp_none_plus_block_network_selective", none_ok, {
            "net_probe": none_net_json,
            "bpf_without_media_list": none_bpf_json,
            "ptrace_without_media_list": none_ptrace_json,
        })

        # ------------------------------------------------------------------
        # e) Rattle render exact bytes with --block-network
        # ------------------------------------------------------------------
        def run_rattle(net_blocked: bool):
            args = [LAUNCHER] + base_args + [
                "--seccomp-level", "media"] + (
                ["--block-network"] if net_blocked else []) + [
                "--json-status", "--",
                RATTLE, "--asset-root", assets, scene_path]
            return run_capture(args)

        rr = run_rattle(True)
        expected_bytes = 32 * 32 * 3 * 4
        out_b = rr["out_bytes"]
        status_r = parse_json_line(rr["stderr"])
        rr_ok = bool(
            rr["rc"] == 0 and len(out_b) == expected_bytes and
            list(out_b[:3]) == [16, 8, 8] and
            status_r and status_r["seccomp"]["block_network"] is True and
            status_r["seccomp"]["network_blocked"] is True)
        record("rattle_render_exact_bytes_with_block_network", rr_ok, {
            "rc": rr["rc"], "stdout_bytes": len(out_b),
            "expected_bytes": expected_bytes,
            "first_pixel_rgb": list(out_b[:3]) if len(out_b) >= 3 else None,
            "status_seccomp": status_r.get("seccomp")
            if status_r else None,
        })

        # ------------------------------------------------------------------
        # f) Filesystem confinement still active with --block-network
        # ------------------------------------------------------------------
        fs_args = [LAUNCHER] + base_args + [
            "--seccomp-level", "media", "--block-network", "--json-status",
            "--"]
        r_passwd = run_capture(fs_args + [probe_in, "read", "/etc/passwd"])
        r_script = run_capture(fs_args + [
            probe_in, "read",
            os.path.join(REPO_ROOT, "scripts", "render-scene.sh")])
        r_asset = run_capture(fs_args + [
            probe_in, "read", os.path.join(assets, "tiny.ppm")])
        p_passwd = parse_json_line(r_passwd["stdout"])
        p_script = parse_json_line(r_script["stdout"])
        p_asset = parse_json_line(r_asset["stdout"])
        fs_ok = bool(
            p_passwd and p_passwd["ok"] is False and
            p_passwd["errno"] == errno.EACCES and
            p_script and p_script["ok"] is False and
            p_script["errno"] in (errno.EACCES, errno.ENOENT) and
            p_asset and p_asset["ok"] is True and
            p_asset["bytes"] == len(ppm))
        record("fs_confinement_active_with_block_network", fs_ok, {
            "read_etc_passwd": p_passwd,
            "read_outside_script": p_script,
            "read_allowed_asset": p_asset,
        })

    except Exception as exc:
        record("suite_exception", False, {"error": repr(exc)})
    finally:
        if server is not None:
            server.stop()
        for fd in extra_fds:
            try:
                os.close(fd)
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)
        for jd in set(glob.glob("/tmp/rr-sandbox-jail-*")) - jail_snapshot:
            try:
                os.rmdir(jd)
            except OSError:
                pass

    all_ok = bool(RESULTS) and all(r["passed"] for r in RESULTS)
    report = {
        "suite": "tools/sandbox/test_network_egress.py",
        "all_passed": all_ok,
        "results": RESULTS,
    }
    with open(REPORT_PATH, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\n=== network_egress: {'ALL PASS' if all_ok else 'FAILURES'} "
          f"({sum(1 for r in RESULTS if r['passed'])}/{len(RESULTS)}) "
          f"report={REPORT_PATH} ===")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
