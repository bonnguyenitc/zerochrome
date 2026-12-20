#!/usr/bin/env python3
"""Clean still latency benchmark: in-process C bridge vs CLI subprocess.

Measures, for 320x180 / 640x360 / 1920x1080 scenes:
  - full `rr_render_still_png` (ELF render + C PNG encode) over 30 runs
  - split: raw bridge render (`rr_render_still_alloc`) and PNG encode only
  - CLI subprocess wall time (`remotion-rattle still`) median over 15 runs
    for 640x360 and 1920x1080
Asserts median(rr_render_still_png) < 50 ms at 640x360.

Usage: bench_still.py [runs=30] [report_json=/tmp/p2_sdk_followup_bench.json]
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

THIS = Path(__file__).resolve()
REPO_ROOT = THIS.parents[3]
CLI_BIN = REPO_ROOT / "build" / "remotion-rattle-cli"
CLI_SRC = REPO_ROOT / "packages" / "cli" / "bin" / "remotion-rattle"
LIB_PATH = REPO_ROOT / "build" / "lib" / "libremotion_rattle.so"
DEFAULT_REPORT = Path("/tmp/p2_sdk_followup_bench.json")

SCENES = {
    "320x180_simple": """# 320x180 simple scene
CONFIG 320 180 30 10
BG 0 10 10 20 40 30 50 70
""",
    "640x360_typical": """# 640x360 typical scene: gradient + 3 rects + circle + text
CONFIG 640 360 30 10
BG 0 10 10 20 40 30 50 70
RECT 0 10 40 50 40 50 48 32 8 22 44 110 220 3
RECT 0 10 220 50 220 50 48 32 8 22 44 105 220 3
RECT 0 10 420 200 420 200 48 32 8 22 44 110 210 3
CIRCLE 0 10 550 90 550 90 16 16 124 58 237 200 2
TEXT 0 10 320 300 240 2 248 250 252 2 "RATTLE 360P"
""",
    "1920x1080_typical": """# 1920x1080 typical scene: gradient + 3 rects
CONFIG 1920 1080 30 10
BG 0 10 12 18 36 6 10 24
RECT 0 10 220 180 220 180 360 220 20 22 44 110 220 3
RECT 0 10 760 180 760 180 320 220 20 22 44 105 220 3
RECT 0 10 1300 620 1300 620 300 200 20 22 44 110 210 3
""",
}


def read_loadavg() -> str:
    try:
        return Path("/proc/loadavg").read_text().strip()
    except OSError:
        return "unavailable"


def png_dims_and_nonblank(data: bytes) -> tuple[int, int, bool]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    w, h = struct.unpack(">II", data[16:24])
    pos = 8
    idat = b""
    while pos + 8 <= len(data):
        ln = int.from_bytes(data[pos:pos + 4], "big")
        typ = data[pos + 4:pos + 8]
        if typ == b"IDAT":
            idat += data[pos + 8:pos + 8 + ln]
        pos += 12 + ln
    raw = zlib.decompress(idat)
    stride = 1 + w * 3
    nonblank = any(b != 0 for b in raw[: stride * h])
    return w, h, nonblank


def stats(values: list[float]) -> dict:
    s = sorted(values)
    p95_idx = min(len(s) - 1, int(round(0.95 * (len(s) - 1))))
    return {
        "runs": len(values),
        "min": round(min(values), 3),
        "median": round(statistics.median(values), 3),
        "p95": round(s[p95_idx], 3),
        "max": round(max(values), 3),
        "mean": round(statistics.mean(values), 3),
    }


def load_bridge():
    lib = ctypes.CDLL(str(LIB_PATH))
    P = ctypes.POINTER(ctypes.c_uint8)
    lib.rr_render_still_png.restype = ctypes.c_int
    lib.rr_render_still_png.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_uint32,
        ctypes.POINTER(P), ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_char_p, ctypes.c_size_t,
    ]
    lib.rr_render_still_alloc.restype = ctypes.c_int
    lib.rr_render_still_alloc.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(P), ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_char_p, ctypes.c_size_t,
    ]
    lib.rr_encode_png_rgb24.restype = ctypes.c_int
    lib.rr_encode_png_rgb24.argtypes = [
        P, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(P), ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_char_p, ctypes.c_size_t,
    ]
    lib.rr_free.restype = None
    lib.rr_free.argtypes = [ctypes.c_void_p]
    return lib, P


def measure_scene(lib, P, name: str, scene_text: str, runs: int, split_runs: int):
    scene_bytes = scene_text.encode("utf-8")
    err = ctypes.create_string_buffer(8192)

    def one_png():
        out_png = P()
        out_len = ctypes.c_size_t(0)
        w = ctypes.c_uint32(0)
        h = ctypes.c_uint32(0)
        t0 = time.perf_counter()
        rc = lib.rr_render_still_png(
            scene_bytes, len(scene_bytes), None, 0,
            ctypes.byref(out_png), ctypes.byref(out_len), ctypes.byref(w), ctypes.byref(h),
            err, len(err),
        )
        dt = (time.perf_counter() - t0) * 1000.0
        if rc != 0:
            raise RuntimeError(err.value.decode("utf-8", "replace"))
        data = ctypes.string_at(out_png, out_len.value)
        lib.rr_free(ctypes.cast(out_png, ctypes.c_void_p))
        return dt, data, w.value, h.value

    def one_raw():
        ptr = P()
        ln = ctypes.c_size_t(0)
        w = ctypes.c_uint32(0)
        h = ctypes.c_uint32(0)
        t0 = time.perf_counter()
        rc = lib.rr_render_still_alloc(
            scene_bytes, len(scene_bytes), None, 0,
            ctypes.byref(w), ctypes.byref(h), ctypes.byref(ptr), ctypes.byref(ln),
            err, len(err),
        )
        dt = (time.perf_counter() - t0) * 1000.0
        if rc != 0:
            raise RuntimeError(err.value.decode("utf-8", "replace"))
        data = ctypes.string_at(ptr, ln.value)
        lib.rr_free(ctypes.cast(ptr, ctypes.c_void_p))
        return dt, data, w.value, h.value

    # Warm-up then full PNG 30 runs
    _, first_png, fw, fh = one_png()
    png_times = []
    last_png = first_png
    for _ in range(runs):
        dt, png, w, h = one_png()
        assert (w, h) == (fw, fh)
        png_times.append(dt)
        last_png = png
    pw, ph, nonblank = png_dims_and_nonblank(last_png)
    assert (pw, ph) == (fw, fh) and nonblank

    # Split: raw render runs + encode-only runs on a fixed RGB buffer
    raw_times = []
    raw_data = None
    for _ in range(split_runs):
        dt, raw, w, h = one_raw()
        raw_times.append(dt)
        raw_data = raw
    assert raw_data is not None and len(raw_data) == fw * fh * 3
    buf = (ctypes.c_uint8 * len(raw_data)).from_buffer_copy(raw_data)
    enc_times = []
    for _ in range(runs):
        out_png = P()
        out_len = ctypes.c_size_t(0)
        t0 = time.perf_counter()
        rc = lib.rr_encode_png_rgb24(buf, fw, fh, ctypes.byref(out_png), ctypes.byref(out_len), err, len(err))
        dt = (time.perf_counter() - t0) * 1000.0
        if rc != 0:
            raise RuntimeError(err.value.decode("utf-8", "replace"))
        lib.rr_free(ctypes.cast(out_png, ctypes.c_void_p))
        enc_times.append(dt)

    return {
        "width": fw,
        "height": fh,
        "png_bytes": len(last_png),
        "non_blank": bool(nonblank),
        "in_process_bridge_png_ms": stats(png_times),
        "raw_bridge_render_ms": stats(raw_times),
        "png_encode_only_ms": stats(enc_times),
    }


def cli_invocation() -> list[str]:
    if CLI_BIN.exists() and os.access(CLI_BIN, os.X_OK):
        return [str(CLI_BIN)]
    return [sys.executable, str(CLI_SRC)]


def measure_cli(scene_path: Path, out_path: Path, runs: int) -> dict:
    base = cli_invocation()
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        res = subprocess.run(
            base + ["still", str(scene_path), str(out_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=120,
        )
        dt = (time.perf_counter() - t0) * 1000.0
        if res.returncode != 0:
            raise RuntimeError(f"cli still failed: {res.stderr.decode('utf-8', 'replace')}")
        times.append(dt)
    data = out_path.read_bytes()
    w, h, nonblank = png_dims_and_nonblank(data)
    return {
        **stats(times),
        "png_bytes": len(data),
        "width": w,
        "height": h,
        "non_blank": bool(nonblank),
    }


def main():
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    report_path = Path(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_REPORT
    if not LIB_PATH.exists():
        raise SystemExit(f"missing {LIB_PATH}; run packages/renderer/build.sh")

    lib, P = load_bridge()
    work = Path(tempfile.mkdtemp(prefix="rr_bench_still_"))
    load_before = read_loadavg()
    affinity = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None

    results = {}
    for name, scene_text in SCENES.items():
        results[name] = measure_scene(lib, P, name, scene_text, runs=runs, split_runs=10)
        results[name]["scene"] = scene_text.strip().splitlines()[0].lstrip("# ")

    cli_results = {}
    for name in ("640x360_typical", "1920x1080_typical"):
        sp = work / f"{name}.rscene"
        sp.write_text(SCENES[name])
        out = work / f"{name}.png"
        t0 = time.perf_counter()
        cli_results[name] = measure_cli(sp, out, runs=15)
        cli_results[name]["scene_path"] = str(sp)
        cli_results[name]["total_elapsed_s"] = round(time.perf_counter() - t0, 3)

    load_after = read_loadavg()
    median_640 = results["640x360_typical"]["in_process_bridge_png_ms"]["median"]
    assertion_640 = median_640 < 50.0
    report = {
        "timestamp_unix": int(time.time()),
        "host": os.uname().nodename,
        "cpu_affinity": affinity,
        "loadavg_before": load_before,
        "loadavg_after": load_after,
        "runs": runs,
        "split_runs": 10,
        "cli_runs": 15,
        "target_ms": 50.0,
        "assertions": {
            "640x360_median_lt_50ms": assertion_640,
            "640x360_median_ms": median_640,
        },
        "in_process_bridge": results,
        "cli_subprocess_wall": cli_results,
        "notes": [
            "in_process_bridge_png_ms = full C bridge render_still_png (spawns native ELF, reads RGB24, encodes PNG).",
            "raw_bridge_render_ms = ELF spawn + render + pipe read only (no PNG encode).",
            "png_encode_only_ms = rr_encode_png_rgb24 on a pre-rendered 1920x1080 RGB buffer (zlib stored blocks).",
            "CLI wall time includes Python interpreter startup + C bridge render + file write.",
        ],
    }
    report_text = json.dumps(report, indent=2)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_text + "\n")
    print(report_text)
    print(f"\nReport written to {report_path}")
    shutil.rmtree(work, ignore_errors=True)
    if not assertion_640:
        print(f"ASSERTION FAILED: 640x360 median {median_640} ms >= 50 ms")
        return 1
    print(f"ASSERTION PASSED: 640x360 median {median_640} ms < 50 ms")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"FAIL bench: {type(exc).__name__}: {exc}")
        sys.exit(1)
