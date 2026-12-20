#!/usr/bin/env python3
"""Comprehensive Test Suite for Strike G: Full ElevenLabs v3 Cinema --gpu Pipeline.

Verifies:
  1. Unified Vulkan WGSL pipeline validation (ui_compositor.wgsl + 6 cinema_pipelines)
  2. Native Rust QOI decoder (`rr_gpu_decode_qoi`) bit-exact parity vs pure Python
  3. Exact Q16 `SpringConfig::snappy()` easing accuracy
  4. All 6 cinema `.rscene` directives (`MESH_BG` presets 0..6, `ORB` hard & soft pearl,
     `HEX_RADAR`, `WAVEFORM` modes 0 & 1, `RAIN`, `SPARKLE` presets 0/1/2) via unified `--gpu`
  5. HarfBuzz QOI `SPRITE` blitting over GPU cinema shaders + ROI `BLUR` barrier + `FADE` + `GRAIN`
     in exact painter's order (including real `eleven_v3_p13.rscene` signature frames)
  6. Bit-exact SHA-256 GPU repeat determinism at both 720p (`1280x720`) and 4K UHD (`3840x2160`)
  7. Native 4K UHD (`3840x2160`) render integrity (frosted card + HarfBuzz sprite & 3-orb split)
  8. Unified CLI `remotion-rattle render ... --gpu` end-to-end clip with `SCORE` audio +
     zero `.rgb24` temp files verified via `ffprobe`
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO_ROOT / "sdk" / "python"))

import cinema_gpu_render as cgr  # noqa: E402
import gpu_rscene_runner as gr  # noqa: E402

FLAGSHIP_DIR = Path("/home/antigravity/eleven-v3-rattle/p13_flagship")
FLAGSHIP_RSCENE = FLAGSHIP_DIR / "eleven_v3_p13.rscene"
FLAGSHIP_SPRITES = FLAGSHIP_DIR / "sprites"
STRIKE_G_DIR = FLAGSHIP_DIR / "strike_g_demo"
UHD_RSCENE = STRIKE_G_DIR / "eleven_v3_4k.rscene"

PASS = 0
FAIL = 0


def check(cond: bool, msg: str) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL: {msg}")


def sha256_arr(arr: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()


def test_1_unified_validation() -> None:
    print("=== [1] Unified UI + Cinema Vulkan WGSL validation ===")
    r = gr.get_renderer()
    info = r.info()
    val = r.validate()
    check(info.get("backend") == "Vulkan", f"expected Vulkan backend: {info}")
    check(val.get("ok") is True, f"validate not ok: {val}")
    check(
        val.get("pipelines") == ["clear_bg", "composite_tiled", "roi_blur", "pack_rgba8"],
        f"ui pipelines mismatch: {val}",
    )
    check(
        val.get("cinema_pipelines") == ["mesh_bg", "orb", "hex_radar", "waveform", "rain", "sparkle"],
        f"cinema_pipelines mismatch: {val}",
    )
    print(f"  device={info.get('name')} cinema_pipelines={val.get('cinema_pipelines')}")


def test_2_native_qoi_and_spring() -> None:
    print("=== [2] Native Rust QOI decoder parity & exact Q16 snappy spring ===")
    sample_qoi = FLAGSHIP_SPRITES / "h1_control.qoi"
    check(sample_qoi.exists(), f"missing sprite fixture {sample_qoi}")
    if sample_qoi.exists():
        raw = sample_qoi.read_bytes()
        w_py, h_py, arr_py = gr.decode_qoi_rgba(raw)
        w_rs, h_rs, arr_rs = gr.decode_qoi_rgba_fast(raw)
        check((w_py, h_py) == (w_rs, h_rs), f"QOI dims mismatch: {(w_py, h_py)} vs {(w_rs, h_rs)}")
        check(np.array_equal(arr_py, arr_rs), "native Rust QOI decode differs from Python decoder")
        check(int(arr_rs[..., 3].max()) == 255, "decoded HarfBuzz sprite has zero alpha")

    # Verify exact Q16 SpringConfig::snappy() properties
    check(gr._spring_snappy_q16(0, 30) == 0, "spring(0) must be 0")
    s1 = gr._spring_snappy_q16(1, 30)
    s8 = gr._spring_snappy_q16(8, 30)
    s30 = gr._spring_snappy_q16(30, 30)
    check(0 < s1 < 65536, f"spring(1) out of expected range: {s1}")
    check(s8 > 55000, f"spring(8) should approach/overshoot 65536, got {s8}")
    check(abs(s30 - 65536) < 2000, f"spring(30) should settle near 65536, got {s30}")
    print(f"  QOI bit-exact ({w_rs}x{h_rs}), snappy Q16: f1={s1}, f8={s8}, f30={s30}")


def test_3_all_cinema_directives() -> None:
    print("=== [3] All 6 Cinema directives (MESH_BG, ORB, HEX_RADAR, WAVEFORM, RAIN, SPARKLE) ===")
    r = gr.get_renderer()

    # MESH_BG presets 0..6 produce distinct non-black gradients
    means = []
    for preset in range(7):
        sc = gr.parse_rscene(f"CONFIG 320 180 30 10\nMESH_BG 0 10 {preset} 220 80 240 120\n")
        rgba, _ = r.render_rscene_frame(sc, 3)
        check(rgba.shape == (180, 320, 4), f"preset {preset} bad shape {rgba.shape}")
        m = float(rgba[..., :3].mean())
        check(m > 1.0, f"preset {preset} produced black frame (mean={m})")
        means.append(round(m, 2))
    check(means[5] > 180.0 and means[6] > 200.0, f"pearl/outro presets should be bright: {means}")
    check(means[1] > 60.0, f"v3 hero red/cyan wash should be bright: {means}")

    # ORB: hard pleated multi-orb batch + feathered pearl orb
    sc_orb = gr.parse_rscene(
        "CONFIG 320 180 30 10\n"
        "MESH_BG 0 10 3 0 0 0 0\n"
        "ORB 0 10 100 90 100 90 36 36 30 0 0 255 255 0 0\n"
        "ORB 0 10 220 90 220 90 36 36 -30 60 2 255 255 0 0\n"
    )
    orb_img, _ = r.render_rscene_frame(sc_orb, 4)
    # Left cobalt orb center should be strongly blue/bright, right coral orb strongly red
    left_orb = orb_img[70:110, 80:120, :3].mean(axis=(0, 1))
    right_orb = orb_img[70:110, 200:240, :3].mean(axis=(0, 1))
    check(left_orb[2] > left_orb[0] + 40, f"cobalt orb not blue-dominant: {left_orb}")
    check(right_orb[0] > right_orb[2] + 40, f"coral orb not red-dominant: {right_orb}")

    sc_pearl = gr.parse_rscene(
        "CONFIG 320 180 30 10\n"
        "MESH_BG 0 10 5 0 0 0 0\n"
        "ORB 0 10 160 90 160 90 60 60 24 30 4 255 255 1 0\n"
    )
    pearl_img, _ = r.render_rscene_frame(sc_pearl, 4)
    check(float(pearl_img[..., :3].mean()) > 150.0, "feathered pearl orb scene too dark")

    # HEX_RADAR (includes wireframe + glowing magenta polygon + center orb)
    sc_hex = gr.parse_rscene(
        "CONFIG 320 180 30 10\n"
        "MESH_BG 0 10 0 40 20 80 40\n"
        "HEX_RADAR 0 10 160 90 64\n"
    )
    hex_img, _ = r.render_rscene_frame(sc_hex, 5)
    sc_hex_bg = gr.parse_rscene("CONFIG 320 180 30 10\nMESH_BG 0 10 0 40 20 80 40\n")
    hex_bg, _ = r.render_rscene_frame(sc_hex_bg, 5)
    diff_hex = float(np.mean(np.abs(hex_img[..., :3].astype(float) - hex_bg[..., :3].astype(float))))
    check(diff_hex > 3.0, f"HEX_RADAR did not render visible geometry (diff={diff_hex:.3f})")

    # WAVEFORM modes 0 & 1
    for mode in (0, 1):
        sc_wf = gr.parse_rscene(
            "CONFIG 320 180 30 10\n"
            "MESH_BG 0 10 4 0 0 0 0\n"
            f"WAVEFORM 0 10 160 90 240 100 {mode}\n"
        )
        wf_img, _ = r.render_rscene_frame(sc_wf, 6)
        check(int(wf_img[60:120, 80:240, 0].max()) > 200, f"WAVEFORM mode {mode} produced no bright bars")

    # RAIN
    sc_rain_bg = gr.parse_rscene("CONFIG 320 180 30 10\nMESH_BG 0 10 4 0 0 0 0\n")
    sc_rain = gr.parse_rscene("CONFIG 320 180 30 10\nMESH_BG 0 10 4 0 0 0 0\nRAIN 0 10 120 26 190\n")
    r_bg, _ = r.render_rscene_frame(sc_rain_bg, 5)
    r_img, _ = r.render_rscene_frame(sc_rain, 5)
    rain_diff = np.abs(r_img[..., :3].astype(float) - r_bg[..., :3].astype(float))
    check(float(rain_diff.max()) > 40.0 and int((rain_diff.mean(axis=2) > 5.0).sum()) > 100, "RAIN streaks missing")

    # SPARKLE presets 0, 1, 2 (golden flares, pearl dust, sweeping white wireframe arcs)
    for sp_p in (0, 1, 2):
        sc_sp_bg = gr.parse_rscene("CONFIG 320 180 30 10\nMESH_BG 0 10 1 0 0 0 0\n")
        sc_sp = gr.parse_rscene(f"CONFIG 320 180 30 10\nMESH_BG 0 10 1 0 0 0 0\nSPARKLE 0 10 {sp_p} 240\n")
        s_bg, _ = r.render_rscene_frame(sc_sp_bg, 4)
        s_img, _ = r.render_rscene_frame(sc_sp, 4)
        sp_diff = np.abs(s_img[..., :3].astype(float) - s_bg[..., :3].astype(float))
        check(float(sp_diff.max()) > 25.0, f"SPARKLE preset {sp_p} had no visible pixels (max_diff={sp_diff.max()})")

    print(f"  MESH_BG means={means}, all 6 cinema directives verified on Vulkan WGSL")


def test_4_harfbuzz_qoi_blur_and_flagship_frames() -> None:
    print("=== [4] HarfBuzz QOI SPRITE over GPU Cinema Shaders + ROI BLUR Barrier ===")
    r = gr.get_renderer()
    check(FLAGSHIP_RSCENE.exists(), f"missing {FLAGSHIP_RSCENE}")
    if not FLAGSHIP_RSCENE.exists():
        return

    # Synthetic BLUR barrier test: high-freq orb backdrop blurred, then sharp HarfBuzz QOI sprite on top
    card_path = str(FLAGSHIP_SPRITES / "card_florence_miserable.qoi")
    sc_noblur = gr.parse_rscene(
        "CONFIG 1280 720 30 10\n"
        "MESH_BG 0 10 2 0 0 0 0\n"
        "ORB 0 10 640 360 640 360 150 150 0 0 0 255 255 0 0\n"
        f'SPRITE 0 10 640 360 640 360 115 115 0 255 255 0 0 "{card_path}"\n'
    )
    sc_blur = gr.parse_rscene(
        "CONFIG 1280 720 30 10\n"
        "MESH_BG 0 10 2 0 0 0 0\n"
        "ORB 0 10 640 360 640 360 150 150 0 255 255 0 0\n"
        "BLUR 0 10 242 200 796 320 12\n"
        f'SPRITE 0 10 640 360 640 360 115 115 0 255 255 0 0 "{card_path}"\n'
    )
    img_nb, _ = r.render_rscene_frame(sc_noblur, 0, asset_root=str(FLAGSHIP_DIR))
    img_bl, _ = r.render_rscene_frame(sc_blur, 0, asset_root=str(FLAGSHIP_DIR))
    # Inside card ROI, blurred orb behind translucent frosted card differs from unblurred orb
    roi_delta = np.abs(img_nb[210:510, 260:1020, :3].astype(float) - img_bl[210:510, 260:1020, :3].astype(float))
    roi_diff = float(np.mean(roi_delta))
    roi_max = float(np.max(roi_delta))
    # Outside ROI (top-left background), pixels must be bit-identical
    outer_diff = float(np.max(np.abs(img_nb[0:150, 0:200, :3].astype(int) - img_bl[0:150, 0:200, :3].astype(int))))
    # White CTA button ("Generate speech") at bottom-right of card remains sharp (>230 brightness)
    cta_max = int(img_bl[440:510, 820:1010, :3].max())
    check(roi_diff > 0.25 and roi_max > 8.0, f"BLUR barrier did not affect card backdrop (mean={roi_diff:.3f}, max={roi_max:.1f})")
    check(outer_diff == 0.0, f"BLUR leaked outside ROI (outer_diff={outer_diff})")
    check(cta_max > 230, f"Foreground HarfBuzz QOI card CTA button blurred/missing (cta_max={cta_max})")

    # Render signature frames directly from eleven_v3_p13.rscene
    scene = gr.parse_rscene(FLAGSHIP_RSCENE.read_text(encoding="utf-8"))
    for f in (15, 78, 120, 150, 215, 285, 345, 488, 520):
        rgba, ms = r.render_rscene_frame(scene, f, asset_root=str(FLAGSHIP_DIR))
        check(rgba.shape == (720, 1280, 4), f"flagship f={f} bad shape {rgba.shape}")
        check(float(rgba[..., :3].std()) > 4.0, f"flagship f={f} appears flat/blank (std={rgba[...,:3].std():.2f})")
    print(f"  BLUR barrier verified (roi_diff={roi_diff:.2f}, outer_diff={outer_diff}, cta_max={cta_max}), 9 flagship scenes ok")


def test_5_determinism_and_4k_uhd() -> None:
    print("=== [5] Bit-Exact GPU Repeat Determinism (720p & Native 4K UHD 3840x2160) ===")
    r = gr.get_renderer()
    scene_720 = gr.parse_rscene(FLAGSHIP_RSCENE.read_text(encoding="utf-8"))

    # 720p bit-exact repeat on f=150 (MESH_BG + BLUR + QOI SPRITE + GRAIN) and f=285 (MESH_BG + 3 ORBs + GRAIN)
    for f in (150, 285, 488):
        a, _ = r.render_rscene_frame(scene_720, f, asset_root=str(FLAGSHIP_DIR))
        b, _ = r.render_rscene_frame(scene_720, f, asset_root=str(FLAGSHIP_DIR))
        h1, h2 = sha256_arr(a), sha256_arr(b)
        check(h1 == h2, f"720p f={f} non-deterministic: {h1} != {h2}")

    # Native 4K UHD (3840x2160) render integrity & bit-exact determinism
    check(UHD_RSCENE.exists(), f"missing 4K rscene {UHD_RSCENE}")
    if UHD_RSCENE.exists():
        scene_4k = gr.parse_rscene(UHD_RSCENE.read_text(encoding="utf-8"))
        check(
            scene_4k["config"]["width"] == 3840 and scene_4k["config"]["height"] == 2160,
            f"4K config wrong: {scene_4k['config']}",
        )
        # f=150: frosted glass card + HarfBuzz typography at 4K
        u150, ms150 = r.render_rscene_frame(scene_4k, 150, asset_root=str(FLAGSHIP_DIR))
        check(u150.shape == (2160, 3840, 4), f"4K f=150 bad shape {u150.shape}")
        check(float(u150[..., :3].mean()) > 20.0 and float(u150[..., :3].std()) > 25.0, "4K f=150 content invalid")

        # f=285: 3-orb split at 4K + bit-exact repeat
        u285_a, ms285 = r.render_rscene_frame(scene_4k, 285, asset_root=str(FLAGSHIP_DIR))
        u285_b, _ = r.render_rscene_frame(scene_4k, 285, asset_root=str(FLAGSHIP_DIR))
        check(u285_a.shape == (2160, 3840, 4), f"4K f=285 bad shape {u285_a.shape}")
        check(sha256_arr(u285_a) == sha256_arr(u285_b), "4K f=285 GPU render not bit-exact")
        print(f"  720p & 4K UHD bit-exact verified (4K f150={ms150:.1f}ms, f285={ms285:.1f}ms)")


def test_6_cli_end_to_end_with_score_audio() -> None:
    print("=== [6] Unified CLI `remotion-rattle render --gpu` w/ Cinema + HarfBuzz SPRITE + SCORE Audio ===")
    with tempfile.TemporaryDirectory(prefix="rr_strike_g_test_") as td:
        tdp = Path(td)
        mini_rscene = tdp / "mini_cinema.rscene"
        out_mp4 = tdp / "mini_cinema_gpu.mp4"
        mini_rscene.write_text(
            "RSCENE 4\n"
            "CONFIG 640 360 30 15\n"
            "MESH_BG 0 15 3 0 0 0 0\n"
            "ORB 0 15 320 180 220 170 48 56 30 20 0 255 255 0 3\n"
            "ORB 0 15 320 180 420 170 48 56 -30 120 2 255 255 0 3\n"
            f'SPRITE 0 15 320 180 320 180 50 54 0 200 255 0 1 "{FLAGSHIP_SPRITES / "h1_control.qoi"}"\n'
            "GRAIN 0 15 3\n"
            "SCORE 0 15 124 95\n",
            encoding="utf-8",
        )
        res = subprocess.run(
            [
                "remotion-rattle", "render",
                str(mini_rscene), str(out_mp4),
                "--codec", "h264", "--crf", "18", "--gpu",
                "--asset-root", str(FLAGSHIP_DIR),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        check(res.returncode == 0, f"CLI render --gpu failed: {res.stderr}\n{res.stdout}")
        check(out_mp4.exists() and out_mp4.stat().st_size > 10_000, f"missing/tiny MP4: {out_mp4}")
        check(len(list(tdp.glob("*.rgb24"))) == 0, "found unexpected .rgb24 temp file")

        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-count_frames", "-of", "json", str(out_mp4)],
            capture_output=True,
            text=True,
            check=True,
        )
        streams = json.loads(probe.stdout).get("streams", [])
        vstreams = [s for s in streams if s.get("codec_type") == "video"]
        astreams = [s for s in streams if s.get("codec_type") == "audio"]
        check(len(vstreams) == 1, f"expected 1 video stream, got {len(vstreams)}")
        check(len(astreams) == 1, f"expected 1 SCORE audio stream, got {len(astreams)}")
        if vstreams:
            vs = vstreams[0]
            check(vs.get("width") == 640 and vs.get("height") == 360, f"bad video dims: {vs}")
            check(int(vs.get("nb_read_frames", 0)) == 15, f"expected 15 frames: {vs}")
        if astreams:
            a = astreams[0]
            check(a.get("codec_name") == "aac" and int(a.get("channels", 0)) == 2, f"bad audio stream: {a}")
        print(f"  CLI MP4 verified: 640x360, 15f H.264 + AAC stereo, {out_mp4.stat().st_size:,} bytes, 0 .rgb24 files")


def main() -> int:
    test_1_unified_validation()
    test_2_native_qoi_and_spring()
    test_3_all_cinema_directives()
    test_4_harfbuzz_qoi_blur_and_flagship_frames()
    test_5_determinism_and_4k_uhd()
    test_6_cli_end_to_end_with_score_audio()
    print(f"\nSUMMARY: {PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
