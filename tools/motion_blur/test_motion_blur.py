#!/usr/bin/env python3
"""Comprehensive verification suite for Strike A:
  - AVX2+FMA linear-light cinema motion blur (librr_motion_blur.so)
  - IEC 61966-2-1 sRGB <-> linear LUT exact round-trip & luminous highlight math
  - Optical-flow-aware directional velocity blur
  - .rscene sub-frame temporal oversampler
  - True parallel multi-core zero-disk-temp streaming (concurrency=1 vs concurrency=4 SHA-256 parity)
  - Bit-exact determinism across repeated runs
  - CancelSignal cleanup in parallel mode & --o3 / --engine-bin selection
  - CLI end-to-end tests for render & still with --shutter-angle / --concurrency
"""

from __future__ import annotations

import hashlib
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

THIS = Path(__file__).resolve()
REPO_ROOT = THIS.parents[2]
sys.path.insert(0, str(REPO_ROOT / "sdk" / "python"))
sys.path.insert(0, str(REPO_ROOT / "tools"))

import remotion_rattle as rr  # noqa: E402
from motion_blur import motion_blur as mb  # noqa: E402

CLI = REPO_ROOT / "packages" / "cli" / "bin" / "remotion-rattle"
PASSED: list[str] = []


def check(name: str, fn) -> None:
    t0 = time.perf_counter()
    try:
        fn()
    except Exception as exc:
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        raise
    dt = (time.perf_counter() - t0) * 1000.0
    PASSED.append(name)
    print(f"PASS {name} ({dt:.1f} ms)")


def _ref_srgb_to_lin(v: int) -> float:
    u = v / 255.0
    return u / 12.92 if u <= 0.04045 else ((u + 0.055) / 1.055) ** 2.4


def _ref_lin_to_srgb(lin: float) -> int:
    lin = max(0.0, min(1.0, lin))
    s = lin * 12.92 if lin <= 0.0031308 else 1.055 * (lin ** (1.0 / 2.4)) - 0.055
    return max(0, min(255, int(math.floor(s * 255.0 + 0.5))))


MOTION_SCENE = """RSCENE 4
CONFIG 240 136 30 24
BG 0 24 8 10 22 18 14 36
CIRCLE 0 24 24 68 216 68 22 22 255 248 230 255 0
RECT 0 24 20 18 180 18 32 16 4 80 210 255 255 1
ORB 0 24 40 100 200 40 18 24 40 0 1 255 255 0 3
"""


def _decode_mp4_raw_sha256(mp4_path: Path) -> tuple[str, int]:
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(mp4_path),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    return hashlib.sha256(res.stdout).hexdigest(), len(res.stdout)


def test_library_and_avx2() -> None:
    ver = mb.version()
    assert "rr-motion-blur" in ver, ver
    assert mb.has_avx2() is True, f"expected AVX2 build, got {ver}"


def test_linear_lut_exact_roundtrip_and_highlights() -> None:
    # 1. Exact 0-error round-trip for ALL 256 8-bit sRGB codes
    for v in range(256):
        lin = mb.srgb_to_linear(v)
        ref_lin = _ref_srgb_to_lin(v)
        assert abs(lin - ref_lin) < 1e-6, (v, lin, ref_lin)
        back = mb.linear_to_srgb(lin)
        assert back == v, f"round-trip mismatch at {v}: lin={lin} -> {back}"

    # 2. Luminous highlight preservation: 50% white (255) + 50% black (0)
    # Naive sRGB average = 128 (muddy gray); linear-light average = 0.5 -> sRGB 188!
    f_white = bytes([255, 255, 255] * 64)
    f_black = bytes([0, 0, 0] * 64)
    blended = mb.accumulate_frames([f_white, f_black], filter_mode="box")
    expected_mid = _ref_lin_to_srgb(0.5)  # 188
    assert expected_mid == 188, expected_mid
    assert blended[0] == 188 and blended[1] == 188 and blended[2] == 188, list(blended[:6])
    assert blended[0] > 180, "highlights must stay luminous in linear light, not muddy 128!"

    # 3. 25% bright highlight (1 of 4 sub-frames white, 3 black):
    # Naive sRGB = 64; linear-light 0.25 -> sRGB 137!
    packed = f_white + f_black + f_black + f_black
    b4 = mb.accumulate_packed(packed, 4, len(f_white), filter_mode="box")
    assert b4[0] == _ref_lin_to_srgb(0.25) == 137, b4[0]


def test_avx2_tile_edges_and_reference_parity() -> None:
    # Exercise tail/unaligned/multi-tile byte counts across 4096-byte AVX2 tile boundary
    for nbytes in (1, 3, 7, 8, 15, 16, 17, 31, 33, 4095, 4096, 4097, 8205):
        s0 = bytes([(i * 37 + 11) % 256 for i in range(nbytes)])
        s1 = bytes([(i * 73 + 199) % 256 for i in range(nbytes)])
        s2 = bytes([(i * 19 + 53) % 256 for i in range(nbytes)])
        s3 = bytes([(i * 101 + 7) % 256 for i in range(nbytes)])
        w = mb.compute_shutter_weights(4, "cosine")
        got_list = mb.accumulate_frames([s0, s1, s2, s3], weights=w)
        got_pack = mb.accumulate_packed(s0 + s1 + s2 + s3, 4, nbytes, weights=w)
        assert got_list == got_pack, f"list vs packed mismatch at nbytes={nbytes}"
        # Verify against exact float64 reference (float32 FMA + 16-bit LUT <= 1 LSB at rounding ties)
        max_diff = 0
        sum_diff = 0
        checked = min(nbytes, 256)
        for i in range(checked):
            lin = (
                _ref_srgb_to_lin(s0[i]) * w[0]
                + _ref_srgb_to_lin(s1[i]) * w[1]
                + _ref_srgb_to_lin(s2[i]) * w[2]
                + _ref_srgb_to_lin(s3[i]) * w[3]
            )
            ref = _ref_lin_to_srgb(lin)
            d = abs(got_list[i] - ref)
            sum_diff += d
            if d > max_diff:
                max_diff = d
        assert max_diff <= 1 and (sum_diff / checked) < 0.05, f"max_diff={max_diff}, mean={sum_diff/checked} at nbytes={nbytes}"


def test_shutter_weights_filters() -> None:
    for mode in ("box", "tent", "cosine"):
        w = mb.compute_shutter_weights(5, mode)
        assert len(w) == 5
        assert abs(sum(w) - 1.0) < 1e-5, (mode, w)
        assert all(x > 0 for x in w), (mode, w)
        # Symmetry
        assert abs(w[0] - w[4]) < 1e-6 and abs(w[1] - w[3]) < 1e-6, (mode, w)
        if mode in ("tent", "cosine"):
            assert w[2] > w[1] > w[0], (mode, w)


def test_optical_flow_directional_blur() -> None:
    w, h = 96, 64

    def make_dot(cx: int) -> bytes:
        buf = bytearray(w * h * 3)
        for y in range(h):
            for x in range(w):
                if (x - cx) ** 2 + (y - 32) ** 2 <= 64:
                    idx = (y * w + x) * 3
                    buf[idx] = 255
                    buf[idx + 1] = 240
                    buf[idx + 2] = 200
        return bytes(buf)

    prev_f = make_dot(32)
    curr_f = make_dot(48)
    next_f = make_dot(64)

    # Static frame must remain bit-identical
    static_out = mb.flow_blur_rgb24(curr_f, curr_f, curr_f, w, h, 180.0, 5)
    assert static_out == curr_f, "static frame should not blur"

    # Moving frame must streak horizontally along motion axis
    blur_out = mb.flow_blur_rgb24(prev_f, curr_f, next_f, w, h, 180.0, 5)
    assert blur_out != curr_f, "moving dot should show directional flow blur"
    # Check horizontal trail outside original dot radius (x=48+10=58, y=32) became luminous
    trail_r = blur_out[(32 * w + 58) * 3]
    orig_r = curr_f[(32 * w + 58) * 3]
    assert orig_r == 0 and trail_r > 20, f"expected horizontal motion trail, got orig={orig_r}, blur={trail_r}"


def test_oversample_rscene_syntax() -> None:
    src = (
        "RSCENE 4\n"
        "CONFIG 1280 720 30 100\n"
        "ORB 10 20 100 100 300 200 40 50 -32 45 1 255 255 0 3\n"
        'SPRITE 5 15 640 360 640 300 100 110 16 0 255 0 1 "/tmp/my sprite.qoi"\n'
        'CAPTION 10 30 "HELLO WORLD"\n'
        "RENDER raw 0 100\n"
    )
    ov, k = mb.oversample_rscene(src, shutter_angle=180.0, samples=4)
    assert k == 8, k
    assert "CONFIG 1280 720 240 800" in ov, ov
    assert "ORB 80 160 100 100 300 200 40 50 -4 45 1 255 255 0 3" in ov, ov
    assert 'SPRITE 40 120 640 360 640 300 100 110 2 0 255 0 1 "/tmp/my sprite.qoi"' in ov, ov
    assert 'CAPTION 80 240 "HELLO WORLD"' in ov, ov
    assert "RENDER " not in ov, ov
    assert mb.subframe_window(10, 100, 8, 4) == (78, 82)
    assert mb.subframe_window(0, 100, 8, 4) == (0, 4)
    assert mb.subframe_window(99, 100, 8, 4) == (790, 794)


def test_parallel_vs_serial_bit_exact_parity() -> None:
    with tempfile.TemporaryDirectory(prefix="rr_mb_parity_") as td:
        p1 = Path(td) / "c1.mp4"
        p4 = Path(td) / "c4.mp4"
        r1 = rr.render_media(MOTION_SCENE, p1, codec="h264", crf=18, muted=True, concurrency=1)
        r4 = rr.render_media(MOTION_SCENE, p4, codec="h264", crf=18, muted=True, concurrency=4)
        assert r1["frames"] == 24 and r4["frames"] == 24
        assert r4["concurrency"] == 4
        # Zero .rgb24 temp files on disk
        assert not list(Path(td).glob("*.rgb24")), list(Path(td).iterdir())

        # Verify decoded raw RGB24 frame stream SHA-256 equality
        h1, n1 = _decode_mp4_raw_sha256(p1)
        h4, n4 = _decode_mp4_raw_sha256(p4)
        assert n1 == n4 == 24 * 240 * 136 * 3, (n1, n4)
        assert h1 == h4, f"concurrency=1 vs concurrency=4 mismatch: {h1} != {h4}"

        # Also verify direct raw RGB24 chunks produced by engine workers match single-process raw stream
        bin_args = [rr._resolve_binary()]
        raw_serial = rr._render_subframes_subprocess(MOTION_SCENE, 0, 24, 24 * 240 * 136 * 3, bin_args)
        chunks = [
            rr._render_subframes_subprocess(MOTION_SCENE, s, s + 6, 6 * 240 * 136 * 3, bin_args)
            for s in range(0, 24, 6)
        ]
        raw_parallel = b"".join(chunks)
        assert hashlib.sha256(raw_serial).hexdigest() == hashlib.sha256(raw_parallel).hexdigest()


def test_motion_blur_determinism_and_visual_effect() -> None:
    # Still: 0° crisp vs 180° motion blur on frame 10 (fast moving circle + orb)
    raw_crisp, w, h = rr.render_still_raw(MOTION_SCENE, frame=10, shutter_angle=0.0)
    raw_blur_a, wb, hb = rr.render_still_raw(
        MOTION_SCENE, frame=10, shutter_angle=180.0, motion_blur_samples=4
    )
    raw_blur_b, _, _ = rr.render_still_raw(
        MOTION_SCENE, frame=10, shutter_angle=180.0, motion_blur_samples=4
    )
    assert (w, h) == (wb, hb) == (240, 136)
    assert hashlib.sha256(raw_blur_a).hexdigest() == hashlib.sha256(raw_blur_b).hexdigest(), (
        "motion blur still must be bit-exact deterministic!"
    )
    assert raw_blur_a != raw_crisp, "180-deg shutter blur must visibly differ from 0-deg crisp on moving scene"

    # Video: repeat 180° motion blur with concurrency=4 -> bit-exact deterministic!
    with tempfile.TemporaryDirectory(prefix="rr_mb_det_") as td:
        m1 = Path(td) / "mb1.mp4"
        m2 = Path(td) / "mb2.mp4"
        r1 = rr.render_media(
            MOTION_SCENE, m1, codec="h264", crf=18, muted=True,
            concurrency=4, shutter_angle=180.0, motion_blur_samples=4,
        )
        r2 = rr.render_media(
            MOTION_SCENE, m2, codec="h264", crf=18, muted=True,
            concurrency=4, shutter_angle=180.0, motion_blur_samples=4,
        )
        assert r1["shutterAngle"] == 180.0 and r1["motionBlurSamples"] == 4
        assert not list(Path(td).glob("*.rgb24"))
        h1, n1 = _decode_mp4_raw_sha256(m1)
        h2, n2 = _decode_mp4_raw_sha256(m2)
        assert n1 == n2 == 24 * 240 * 136 * 3
        assert h1 == h2, f"motion blur video non-deterministic: {h1} != {h2}"


def test_parallel_cancel_and_binary_selection() -> None:
    # --o3 clean fallback when build/remotion-rattle-o3 does not exist
    b_o3 = rr._resolve_binary(o3=True)
    assert Path(b_o3).exists(), b_o3
    b_exp = rr._resolve_binary(engine_bin=str(REPO_ROOT / "build" / "remotion-rattle"))
    assert b_exp.endswith("remotion-rattle")

    # CancelSignal in parallel mode
    with tempfile.TemporaryDirectory(prefix="rr_mb_cancel_") as td:
        out = Path(td) / "cancelled.mp4"
        sig = rr.CancelSignal()

        def on_prog(ev: dict) -> None:
            if ev["renderedFrames"] >= 2:
                sig.cancel()

        try:
            rr.render_media(
                MOTION_SCENE, out, codec="h264", muted=True,
                concurrency=4, chunk_frames=2, on_progress=on_prog, cancel_signal=sig,
            )
            raise AssertionError("expected RenderCancelledError in parallel mode")
        except rr.RenderCancelledError:
            pass
        assert sig.aborted and not out.exists()


def test_cli_flags_end_to_end() -> None:
    with tempfile.TemporaryDirectory(prefix="rr_mb_cli_") as td:
        sc = Path(td) / "motion.rscene"
        sc.write_text(MOTION_SCENE, encoding="utf-8")
        out_still = Path(td) / "blur_still.png"
        out_vid = Path(td) / "blur_vid.mp4"

        rs = subprocess.run(
            [
                sys.executable, str(CLI), "still", str(sc), str(out_still),
                "--frame", "10", "--shutter-angle", "180", "--motion-blur-samples", "4", "--o3",
            ],
            capture_output=True, text=True, timeout=120,
        )
        assert rs.returncode == 0, rs.stderr
        assert "shutter=180.0deg/4x" in rs.stdout, rs.stdout
        assert out_still.exists() and out_still.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

        rv = subprocess.run(
            [
                sys.executable, str(CLI), "render", str(sc), str(out_vid),
                "--frames", "0-16", "--concurrency", "4",
                "--shutter-angle", "180", "--motion-blur-samples", "4", "--o3", "--muted",
            ],
            capture_output=True, text=True, timeout=120,
        )
        assert rv.returncode == 0, rv.stderr
        assert "concurrency=4" in rv.stdout and "shutter=180.0deg/4x" in rv.stdout, rv.stdout
        assert out_vid.exists() and out_vid.stat().st_size > 500
        assert not list(Path(td).glob("*.rgb24"))


def test_avx2_720p_microbench() -> None:
    fb = 1280 * 720 * 3
    packed = os.urandom(fb) * 4
    w = mb.compute_shutter_weights(4, "box")
    # Warmup
    mb.accumulate_packed(packed, 4, fb, weights=w)
    iters = 20
    t0 = time.perf_counter()
    for _ in range(iters):
        mb.accumulate_packed(packed, 4, fb, weights=w)
    dt = time.perf_counter() - t0
    ms_per_frame = (dt / iters) * 1000.0
    print(f"  [AVX2 720p 4x linear-light accumulate: {ms_per_frame:.2f} ms/frame ({1000.0/ms_per_frame:.1f} fps)]")
    assert ms_per_frame < 50.0, f"unexpectedly slow AVX2 kernel: {ms_per_frame:.2f} ms/frame"


def main() -> int:
    check("library_and_avx2", test_library_and_avx2)
    check("linear_lut_exact_roundtrip_and_highlights", test_linear_lut_exact_roundtrip_and_highlights)
    check("avx2_tile_edges_and_reference_parity", test_avx2_tile_edges_and_reference_parity)
    check("shutter_weights_filters", test_shutter_weights_filters)
    check("optical_flow_directional_blur", test_optical_flow_directional_blur)
    check("oversample_rscene_syntax", test_oversample_rscene_syntax)
    check("parallel_vs_serial_bit_exact_parity", test_parallel_vs_serial_bit_exact_parity)
    check("motion_blur_determinism_and_visual_effect", test_motion_blur_determinism_and_visual_effect)
    check("parallel_cancel_and_binary_selection", test_parallel_cancel_and_binary_selection)
    check("cli_flags_end_to_end", test_cli_flags_end_to_end)
    check("avx2_720p_microbench", test_avx2_720p_microbench)
    print(f"\nMotion blur & parallel streaming tests: {len(PASSED)}/{len(PASSED)} passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print(f"\nMotion blur & parallel streaming tests: {len(PASSED)} passed, FAILED")
        sys.exit(1)
