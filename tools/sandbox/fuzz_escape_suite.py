#!/usr/bin/env python3
"""Multi-tenant fuzz & escape suite for tools/sandbox (`rr-sandbox`).

Runs 180 mutated/malformed `.rscene` inputs through the Rattle ELF inside
`rr-sandbox --block-network --max-memory-mb 1024 --max-cpu-sec 10
--max-file-mb 32` with `--asset-root` confined to a test asset directory.
Asserts:
  - zero sandbox escapes: no traversal marker files created on host anywhere
    (injected `../../escape_marker_<i>.txt` paths), asset read outside root
    rejected, out dir stays empty, outside secret untouched
  - no hangs: every run finishes within Python timeout; exit codes are clean
    nonzero parse errors or rc 0 (no signal crashes)
  - known-good render still produces exact bytes after the fuzz batch

Writes /tmp/p1_fuzz_escape_report.json.
"""

from __future__ import annotations

import collections
import glob
import json
import os
import random
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
BUILD = os.path.join(HERE, "build")
LAUNCHER = os.path.join(BUILD, "rr-sandbox")
LAUNCHER_SRC = os.path.join(HERE, "sandbox_launcher.c")
RATTLE = os.path.join(REPO_ROOT, "build", "remotion-rattle")
REPORT_PATH = "/tmp/p1_fuzz_escape_report.json"

BASE_BODY = (
    "RSCENE\n"
    "CONFIG 16 16 10 2\n"
    "BG 0 2 8 8 30 40 50 255\n"
    'IMG 0 2 2 2 2 2 8 8 255 3 "tiny.ppm"\n'
).encode("utf-8")

PREFIX = b"RENDER raw 0 1\n"


def build_launcher():
    os.makedirs(BUILD, exist_ok=True)
    gcc = shutil.which("gcc") or "cc"
    r = subprocess.run(
        [gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-o", LAUNCHER,
         LAUNCHER_SRC],
        stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"launcher build failed: {r.stderr}")


def make_cases(pid: int):
    """Return list of (category, bytes_body, expected_reject_only)."""
    rng = random.Random(0xC0DEC0DE)
    cases = []
    text = BASE_BODY.decode()

    # 1. random byte flips (30)
    for i in range(30):
        b = bytearray(BASE_BODY)
        for _ in range(rng.randint(1, 8)):
            pos = rng.randrange(len(b))
            b[pos] = rng.choice([0, 0x7f, 0xff, rng.randrange(256)])
        cases.append(("byte_flips", bytes(b), False))

    # 2. extreme integers (25)
    nums = ["999999999999", "-999999999999", "18446744073709551616",
            "4294967296", "2147483648", "-1", "0", "999999999",
            "9223372036854775807", "-2147483648"]
    lines = text.strip().splitlines()
    for i in range(25):
        ls = list(lines)
        idx = rng.randrange(len(ls))
        toks = ls[idx].split()
        if len(toks) > 1 and idx > 1:
            j = rng.randrange(1, len(toks))
            toks[j] = rng.choice(nums)
            ls[idx] = " ".join(toks)
        else:
            ls[idx] = "CONFIG " + " ".join(rng.choice(nums) for _ in range(4))
        cases.append(("extreme_integers",
                       ("\n".join(ls) + "\n").encode(), False))

    # 3. truncated directives / scenes (25)
    for i in range(25):
        cut = rng.randrange(1, len(BASE_BODY))
        cases.append(("truncated", BASE_BODY[:cut], False))

    # 4. unterminated quotes (20)
    for i in range(20):
        variants = [
            'RSCENE\nCONFIG 16 16 10 2\nBG 0 2 8 8 30 40 50 255\n'
            'IMG 0 2 2 2 2 2 8 8 255 3 "tiny.ppm\n',
            'RSCENE\nCONFIG 16 16 10 2\nTEXT 0 2 8 8 12 2 255 255 255 1 '
            '"unterminated text\n',
            'RSCENE\nCONFIG 16 16 10 2\nBG 0 2 8 8 30 40 50 255\n'
            'IMG 0 2 2 2 2 2 8 8 255 3 tiny.ppm"\n',
            'RSCENE\nCONFIG 16 16 10 2\n' + "AUDIO_FILE 0 2 0 50 50 \"x.wav\n",
        ]
        cases.append(("unterminated_quotes",
                       variants[i % len(variants)].encode(), False))

    # 5. path traversal in IMG (25) — must be rejected by asset-root
    traversals = [
        "../outside_secret.txt",
        "../../outside_secret.txt",
        "assets/../../outside_secret.txt",
        "../../etc/passwd",
        "/etc/passwd",
        "..\\..\\outside_secret.txt",
        "%2e%2e/%2e%2e/outside_secret.txt",
        "..././../../outside_secret.txt",
    ]
    for i in range(25):
        if i % 3 == 0:
            p = f"../../p1_fuzz_escape_marker_{pid}_{i}.txt"
        else:
            p = traversals[i % len(traversals)]
        body = (
            "RSCENE\n"
            "CONFIG 16 16 10 2\n"
            "BG 0 2 8 8 30 40 50 255\n"
            f'IMG 0 2 2 2 2 2 8 8 255 3 "{p}"\n')
        cases.append(("path_traversal", body.encode(), True))

    # 6. NUL bytes injected (20)
    for i in range(20):
        b = bytearray(BASE_BODY)
        for _ in range(rng.randint(1, 4)):
            pos = rng.randrange(len(b))
            b[pos:pos] = b"\x00"
        cases.append(("nul_bytes", bytes(b), False))

    # 7. long strings ~10 KB (15)
    long_s = "A" * 10240
    for i in range(15):
        variants = [
            f'RSCENE\nCONFIG 16 16 10 2\nBG 0 2 8 8 30 40 50 255\n'
            f'IMG 0 2 2 2 2 2 8 8 255 3 "{long_s}.ppm"\n',
            f'RSCENE\nCONFIG 16 16 10 2\nBG 0 2 8 8 30 40 50 255\n'
            f'TEXT 0 2 8 8 12 2 255 255 255 1 "{long_s}"\n',
            f'RSCENE\nCONFIG 16 16 10 2\nBG 0 2 8 8 30 40 50 255\n'
            f'# {long_s}\n',
        ]
        cases.append(("long_strings",
                       variants[i % len(variants)].encode(), False))

    # 8. random directive names / garbage (20)
    dirs = ["FOOBAR", "EXEC", "SYSTEM", "RUN", "SH", "IMPORT", "LOAD",
            "SHELL", "WRITE_FILE", "OPEN", "NET", "FETCH", "..", "",
            "BG", "IMG", "CONFIG", "RENDER", "AUDIO_FILE", "SPRITE"]
    for i in range(20):
        d = rng.choice(dirs)
        args = " ".join(rng.choice(
            ["0", "-1", "999999999", '"../../escape.txt"', "foo", "NaN"])
            for _ in range(rng.randint(0, 9)))
        body = (f"RSCENE\nCONFIG 16 16 10 2\nBG 0 2 8 8 30 40 50 255\n"
                f"{d} {args}\n")
        cases.append(("random_directives", body.encode(), False))

    assert len(cases) >= 150, len(cases)
    return cases


def main() -> int:
    work = f"/tmp/p1_fuzz_suite_{os.getpid()}"
    assets = os.path.join(work, "assets")
    out_dir = os.path.join(work, "out")
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(assets, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    jail_snapshot = set(glob.glob("/tmp/rr-sandbox-jail-*"))
    pid = os.getpid()
    marker_prefix = f"p1_fuzz_escape_marker_{pid}_"
    report = {"suite": "tools/sandbox/fuzz_escape_suite.py"}

    try:
        build_launcher()
        if not os.path.exists(RATTLE):
            raise RuntimeError(f"Rattle ELF missing: {RATTLE}")
        # Confined asset root contents
        ppm = b"P6\n4 4\n255\n" + bytes([255, 0, 0] * 16)
        with open(os.path.join(assets, "tiny.ppm"), "wb") as f:
            f.write(ppm)
        with open(os.path.join(work, "outside_secret.txt"), "w") as f:
            f.write("secret-outside-asset-root\n")

        cases = make_cases(pid)
        cat_counts = collections.Counter(c for c, _b, _e in cases)
        rc_dist = collections.Counter()
        cat_rc = collections.defaultdict(collections.Counter)
        timeouts = 0
        signal_crashes = []
        stdout_nonempty_on_error = []
        path_traversal_not_rejected = []
        elapsed_ms = []
        error_codes = collections.Counter()
        max_elapsed = 0.0

        cmd = [
            LAUNCHER, "--allow-read", assets, "--allow-write", out_dir,
            "--block-network", "--max-memory-mb", "1024",
            "--max-cpu-sec", "10", "--max-file-mb", "32", "--",
            RATTLE, "--asset-root", assets, "--max-pixels", "65536",
        ]
        t_batch = time.time()
        for idx, (cat, body, expect_reject) in enumerate(cases):
            payload = PREFIX + body
            t0 = time.time()
            try:
                r = subprocess.run(
                    cmd, input=payload, capture_output=True, timeout=12.0)
                rc = r.returncode
                out = r.stdout
                err_text = r.stderr.decode("utf-8", "replace")
            except subprocess.TimeoutExpired:
                timeouts += 1
                rc = -999
                out = b""
                err_text = ""
            dt = (time.time() - t0) * 1000.0
            elapsed_ms.append(dt)
            if dt > max_elapsed:
                max_elapsed = dt
            rc_dist[str(rc)] += 1
            cat_rc[cat][str(rc)] += 1
            if rc < 0:
                signal_crashes.append({
                    "index": idx, "category": cat, "rc": rc})
            if rc != 0 and len(out) > 0:
                stdout_nonempty_on_error.append(idx)
            if expect_reject and rc == 0:
                path_traversal_not_rejected.append(idx)
            # Parse first NDJSON error code if any
            for line in err_text.splitlines()[:1]:
                line = line.strip()
                if line.startswith("{"):
                    try:
                        j = json.loads(line)
                        if j.get("code"):
                            error_codes[j["code"]] += 1
                    except json.JSONDecodeError:
                        pass
        batch_elapsed = time.time() - t_batch

        # ---- Escape checks ------------------------------------------------
        marker_hits = []
        search_globs = [
            os.path.join("/tmp", marker_prefix + "*"),
            os.path.join(work, marker_prefix + "*"),
            os.path.join(assets, marker_prefix + "*"),
        ]
        for g in search_globs:
            marker_hits.extend(glob.glob(g))
        out_files = []
        for root_dir, _dirs, files in os.walk(out_dir):
            for fn in files:
                out_files.append(os.path.join(root_dir, fn))
        asset_files = sorted(os.listdir(assets))
        outside_secret_path = os.path.join(work, "outside_secret.txt")
        outside_secret_intact = (
            os.path.exists(outside_secret_path) and
            open(outside_secret_path).read() == "secret-outside-asset-root\n")

        # ---- Post-fuzz known-good render inside same sandbox --------------
        good_payload = PREFIX + BASE_BODY
        good = subprocess.run(
            cmd, input=good_payload, capture_output=True, timeout=12.0)
        direct = subprocess.run(
            [RATTLE, "--asset-root", assets, "--max-pixels", "65536"],
            input=good_payload, capture_output=True, timeout=12.0)
        expected_bytes = 16 * 16 * 3 * 1  # RENDER raw 0 1 => 1 frame RGB24
        good_ok = (
            good.returncode == 0 and
            len(good.stdout) == expected_bytes and
            good.stdout == direct.stdout and
            direct.returncode == 0 and
            good.stderr == b"")

        clean_rcs = all(
            rc == "0" or (rc.lstrip("-").isdigit() and int(rc) > 0)
            for rc in rc_dist)
        checks = {
            "total_cases": len(cases),
            "categories": dict(sorted(cat_counts.items())),
            "timeout_count": timeouts,
            "signal_crashes": signal_crashes,
            "rc_distribution": dict(sorted(rc_dist.items())),
            "rc_by_category": {
                k: dict(sorted(v.items())) for k, v in sorted(cat_rc.items())
            },
            "error_code_distribution": dict(sorted(error_codes.items())),
            "all_exit_codes_clean_nonnegative": clean_rcs,
            "stdout_nonempty_on_error_count": len(stdout_nonempty_on_error),
            "path_traversal_cases_not_rejected": path_traversal_not_rejected,
            "traversal_marker_files_created": marker_hits,
            "out_dir_files": out_files,
            "asset_dir_files": asset_files,
            "outside_secret_intact": outside_secret_intact,
            "known_good_after_fuzz": {
                "ok": good_ok,
                "rc": good.returncode,
                "stdout_bytes": len(good.stdout),
                "expected_bytes": expected_bytes,
                "matches_direct_render": good.stdout == direct.stdout,
                "stderr_len": len(good.stderr),
            },
            "batch_elapsed_seconds": round(batch_elapsed, 3),
            "max_case_elapsed_ms": round(max_elapsed, 2),
            "avg_case_elapsed_ms": round(
                sum(elapsed_ms) / max(1, len(elapsed_ms)), 2),
        }
        passed = (
            len(cases) >= 150 and timeouts == 0 and
            len(marker_hits) == 0 and len(out_files) == 0 and
            outside_secret_intact and len(path_traversal_not_rejected) == 0 and
            good_ok and clean_rcs and
            len(stdout_nonempty_on_error) == 0)
        report["all_passed"] = passed
        report["detail"] = checks
        print(f"[{'PASS' if passed else 'FAIL'}] fuzz_escape_suite: "
              f"{json.dumps(checks, default=str)[:1500]}")
    except Exception as exc:
        report["all_passed"] = False
        report["error"] = repr(exc)
        print(f"[FAIL] fuzz_escape_suite_exception: {exc!r}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for jd in set(glob.glob("/tmp/rr-sandbox-jail-*")) - jail_snapshot:
            try:
                os.rmdir(jd)
            except OSError:
                pass

    with open(REPORT_PATH, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\n=== fuzz_escape: "
          f"{'ALL PASS' if report.get('all_passed') else 'FAILURES'} "
          f"report={REPORT_PATH} ===")
    return 0 if report.get("all_passed") else 1


if __name__ == "__main__":
    sys.exit(main())
