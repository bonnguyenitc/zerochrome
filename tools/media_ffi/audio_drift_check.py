#!/usr/bin/env python3
"""Audio drift verification over 600 seconds (tools/media_ffi).

Compares naive integer samples-per-frame (`floor(sr*den/num)` constant per
frame) against an exact rational accumulator
`floor((f+1)*sr*den/num) - floor(f*sr*den/num)` at every frame boundary over
600s for 23.976, 24, and 29.97 fps at 44.1kHz and 48kHz.

A compiled C kernel (`audio_drift_kernel.c`) checks every frame boundary in
int64 arithmetic, and this script independently reproduces the same numbers in
pure Python as a cross-check. Produces `/tmp/p1_audio_drift_report.json`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from fractions import Fraction
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD_DIR = os.path.join(HERE, "build")
KERNEL_SRC = os.path.join(HERE, "audio_drift_kernel.c")
KERNEL_BIN = os.path.join(BUILD_DIR, "audio_drift_kernel")

DURATION = 600
FPS_CASES = [(24000, 1001), (24, 1), (30000, 1001)]
SAMPLE_RATES = [44100, 48000]


def build_kernel() -> str:
    os.makedirs(BUILD_DIR, exist_ok=True)
    gcc = shutil.which("gcc") or "cc"
    cmd = [gcc, "-O2", "-Wall", "-Wextra", "-o", KERNEL_BIN, KERNEL_SRC]
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                         capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"failed to build drift kernel: {res.stderr}")
    return KERNEL_BIN


def python_accumulator(fps_num: int, fps_den: int, sr: int,
                       duration: int) -> Dict[str, Any]:
    """Pure-Python exact-integer cross-check of every frame boundary."""
    frames = (duration * fps_num) // fps_den
    naive_spf = (sr * fps_den) // fps_num
    prev = 0
    rational_max_err_num = 0
    rational_violations = 0
    naive_max_drift_num = 0
    naive_final_drift_num = 0
    deltas = []
    for f in range(1, frames + 1):
        exact = (f * sr * fps_den) // fps_num
        delta = exact - prev
        deltas.append(delta)
        prev = exact
        err_num = exact * fps_num - f * sr * fps_den
        if abs(err_num) > rational_max_err_num:
            rational_max_err_num = abs(err_num)
        if not (-fps_num < err_num <= 0):
            rational_violations += 1
        drift_num = (f * naive_spf) * fps_num - f * sr * fps_den
        if abs(drift_num) > naive_max_drift_num:
            naive_max_drift_num = abs(drift_num)
        naive_final_drift_num = drift_num
    return {
        "frames_checked": frames,
        "naive_spf": naive_spf,
        "rational_spf_min": min(deltas),
        "rational_spf_max": max(deltas),
        "naive_drift_samples": naive_final_drift_num / fps_num,
        "naive_max_abs_drift_samples": naive_max_drift_num / fps_num,
        "rational_total_samples": prev,
        "rational_max_abs_error_samples": rational_max_err_num / fps_num,
        "rational_lt_one_sample_every_boundary": rational_max_err_num < fps_num,
        "rational_violations": rational_violations,
    }


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/p1_audio_drift_report.json"
    kernel = build_kernel()
    combos: List[Dict[str, Any]] = []
    all_ok = True
    for fps_num, fps_den in FPS_CASES:
        for sr in SAMPLE_RATES:
            cmd = [kernel, str(fps_num), str(fps_den), str(sr), str(DURATION)]
            res = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True)
            if res.returncode != 0:
                all_ok = False
            c_res = json.loads(res.stdout.strip())
            py_res = python_accumulator(fps_num, fps_den, sr, DURATION)
            # Cross-check C vs Python
            cross_ok = (
                c_res["frames_checked"] == py_res["frames_checked"] and
                c_res["naive_spf"] == py_res["naive_spf"] and
                c_res["rational_total_samples"] ==
                py_res["rational_total_samples"] and
                c_res["rational_max_abs_error_num"] ==
                round(py_res["rational_max_abs_error_samples"] * fps_num) and
                c_res["rational_violations"] ==
                py_res["rational_violations"] and
                abs(c_res["naive_max_abs_drift_samples"] -
                    py_res["naive_max_abs_drift_samples"]) < 1e-6
            )
            errors_ok = (
                c_res["rational_lt_one_sample_every_boundary"] and
                c_res["rational_violations"] == 0)
            all_ok = all_ok and cross_ok and errors_ok
            combo = {
                "fps": f"{fps_num}/{fps_den}",
                "fps_num": fps_num, "fps_den": fps_den,
                "fps_decimal": fps_num / fps_den,
                "sample_rate": sr,
                "duration_seconds": DURATION,
                "c_kernel": c_res,
                "python_cross_check": py_res,
                "c_matches_python": cross_ok,
                "rational_error_lt_1_sample_all_boundaries": errors_ok,
            }
            combos.append(combo)
            print(
                f"fps={fps_num}/{fps_den} sr={sr} frames={c_res['frames_checked']} "
                f"naive_spf={c_res['naive_spf']} "
                f"naive_drift={c_res['naive_max_abs_drift_samples']:.3f} samples "
                f"rational_max_err={c_res['rational_max_abs_error_samples']:.9f} "
                f"samples(<1={c_res['rational_lt_one_sample_every_boundary']}) "
                f"c==py={cross_ok}")
    report = {
        "check": "audio_drift_600s",
        "duration_seconds": DURATION,
        "all_frames_checked": True,
        "all_ok": all_ok,
        "combos": combos,
    }
    with open(out_path, "w") as f:
        json.dump(report, f, indent=2)
    print(f"wrote {out_path} all_ok={all_ok}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
