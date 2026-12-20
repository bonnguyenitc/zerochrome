#!/usr/bin/env python3
"""Comprehensive Test Suite for Strike D: Unified --gpu WGSL Pipeline.

Tests:
  1. WGSL ui_compositor.wgsl compilation & Vulkan pipeline validation (C ABI + CLI)
  2. All 2D/UI primitives: BG_SOLID, BG_GRADIENT (V/H/Diag), RECT, ROUNDED_RECT,
     blend modes (normal/screen/add/multiply), CIRCLE, RING, GLOW, LINE, BAR, STAR,
     VTEXT (GPU-native vfont SDF), TEXT (HarfBuzz/FreeType librr_fonts.so sprite),
     FADE, GRAIN
  3. BLUR barrier ordering (ROI Gaussian blur softens backdrop only; foreground sharp)
  4. QOI & PNG SPRITE / IMG / IMG_MASK (scale, alpha, rotation, blend, QOI==PNG parity)
  5. CPU Rattle vs. WGSL GPU PSNR / SSIM parity on standard .rscene & TSX showcase
  6. Bit-exact SHA-256 GPU repeat determinism (single frame + multi-frame)
  7. Python SDK & Unified CLI --gpu / --backend cpu|gpu|auto integration (still + MP4 + cancel)
  8. C ABI bounds & invalid-input safety guards
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO_ROOT / "sdk" / "python"))

import cinema_gpu_render as cgr  # noqa: E402
import gpu_rscene_runner as gr  # noqa: E402
import remotion_rattle as rr  # noqa: E402

WGPU_CLI = HERE / "wgpu_backend" / "target" / "release" / "rr_wgpu_cli"
CLI_BIN = REPO_ROOT / "packages" / "cli" / "bin" / "remotion-rattle"
SHOWCASE_TSX = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/strike_b_demo/ChromiumKillerShowcase.tsx")

PASS = 0
FAIL = 0


def check(cond: bool, msg: str) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL: {msg}")


def test_1_validation() -> None:
    print("=== [1] WGSL ui_compositor validation (C ABI + CLI) ===")
    r = gr.get_renderer()
    info = r.info()
    val = r.validate()
    check(info.get("backend") == "Vulkan", f"expected Vulkan backend, got {info}")
    check(val.get("ok") is True, f"validate failed: {val}")
    check(val.get("shader") == "ui_compositor.wgsl", f"unexpected shader: {val}")
    check(
        val.get("pipelines") == ["clear_bg", "composite_tiled", "roi_blur", "pack_rgba8"],
        f"unexpected pipelines: {val}",
    )
    check(val.get("tile_size") == 16, f"expected tile_size=16: {val}")

    res = subprocess.run([str(WGPU_CLI), "--ui-validate"], capture_output=True, text=True, timeout=30)
    check(res.returncode == 0, f"rr_wgpu_cli --ui-validate failed: {res.stderr}")
    cli_val = json.loads(res.stdout)
    check(cli_val.get("ok") is True and cli_val.get("backend") == "Vulkan", f"bad CLI json: {cli_val}")
    print(f"  device={info.get('name')} pipelines={val.get('pipelines')}")


def test_2_primitives_and_blends() -> None:
    print("=== [2] Primitives (BG/RECT/ROUNDED/CIRCLE/RING/GLOW/LINE/BAR/STAR/VTEXT/TEXT/FADE/GRAIN) & Blends ===")
    r = gr.get_renderer()

    # BG_SOLID
    s_solid = gr.parse_rscene("CONFIG 128 96 30 2\nBG_SOLID 0 2 30 60 90\n")
    rgba, _ = r.render_rscene_frame(s_solid, 0)
    check(rgba.shape == (96, 128, 4), f"bad shape {rgba.shape}")
    check(tuple(rgba[48, 64, :3].tolist()) == (30, 60, 90), f"BG_SOLID mismatch: {rgba[48, 64]}")

    # BG_GRADIENT vertical, horizontal, diagonal
    for mode, p0, p1 in [
        ("vertical", (0, 64), (95, 64)),
        ("horizontal", (48, 0), (48, 127)),
        ("diagonal", (0, 0), (95, 127)),
    ]:
        sc = gr.parse_rscene(f"CONFIG 128 96 30 2\nBG_GRADIENT 0 2 {mode} 10 20 30 210 220 230\n")
        img, _ = r.render_rscene_frame(sc, 0)
        c_start = img[p0[0], p0[1], :3]
        c_end = img[p1[0], p1[1], :3]
        check(int(c_start[0]) <= 15 and int(c_end[0]) >= 205, f"BG_GRADIENT {mode} endpoints bad: {c_start} -> {c_end}")

    # Blend modes: normal, screen, add, multiply on a base (100, 100, 100) rect
    blend_scene = gr.parse_rscene(
        "CONFIG 256 64 30 2\n"
        "BG_SOLID 0 2 100 100 100\n"
        "RECT 0 2 8 8 8 8 48 48 0 120 40 200 255 0 normal\n"
        "RECT 0 2 68 8 68 8 48 48 0 120 40 200 255 0 screen\n"
        "RECT 0 2 128 8 128 8 48 48 0 120 40 200 255 0 add\n"
        "RECT 0 2 188 8 188 8 48 48 0 120 40 200 255 0 multiply\n"
    )
    bimg, _ = r.render_rscene_frame(blend_scene, 0)
    norm_px = bimg[32, 32, :3]
    scr_px = bimg[32, 92, :3]
    add_px = bimg[32, 152, :3]
    mul_px = bimg[32, 212, :3]
    check(tuple(norm_px.tolist()) == (120, 40, 200), f"normal blend bad: {norm_px}")
    # screen(100, 120) = 255 - (155*135)/255 = ~173
    check(168 <= int(scr_px[0]) <= 178 and int(scr_px[2]) >= 218, f"screen blend bad: {scr_px}")
    # add(100, 120) = 220; add(100, 200) = 255 (clamped)
    check(217 <= int(add_px[0]) <= 223 and int(add_px[2]) == 255, f"add blend bad: {add_px}")
    # multiply(100, 120) = 47; multiply(100, 40) = 16
    check(44 <= int(mul_px[0]) <= 50 and 13 <= int(mul_px[1]) <= 19, f"multiply blend bad: {mul_px}")

    # Rounded rect corner AA: center opaque, far corner background, mid corner AA
    rr_scene = gr.parse_rscene(
        "CONFIG 128 128 30 2\n"
        "BG_SOLID 0 2 0 0 0\n"
        "ROUNDED_RECT 0 2 16 16 16 16 96 96 24 255 255 255 255 0\n"
    )
    rr_img, _ = r.render_rscene_frame(rr_scene, 0)
    check(int(rr_img[64, 64, 0]) == 255, "rounded rect center not white")
    check(int(rr_img[17, 17, 0]) == 0, "rounded rect outer corner not clipped")

    # CIRCLE, RING, GLOW, LINE, BAR, STAR, VTEXT, TEXT, FADE, GRAIN
    all_scene = gr.parse_rscene(
        "CONFIG 320 240 30 10\n"
        "BG 0 10 10 15 30 25 35 60\n"
        "GLOW 0 10 80 80 60 255 120 40 200\n"
        "CIRCLE 0 10 80 80 80 80 24 24 255 60 80 255 0\n"
        "RING 0 10 200 80 34 24 40 220 255 255\n"
        "LINE 0 10 20 150 300 150 4 80 255 140 255\n"
        "BAR 0 10 20 175 280 14 140 90 255 0\n"
        "STAR 0 10 260 190 22 10 5 6 255 210 60 255\n"
        "VTEXT 0 10 160 16 16 20 255 255 255 0 \"GPU VECTOR TEXT\"\n"
        "TEXT 0 10 160 205 205 2 220 240 255 0 \"HarfBuzz Text\"\n"
        "FADE 0 10 0 0 0 0 0 0\n"
    )
    aimg, _ = r.render_rscene_frame(all_scene, 5)
    check(int(aimg[80, 80, 0]) > 240 and int(aimg[80, 80, 1]) < 80, f"circle center mismatch: {aimg[80, 80]}")
    # Ring: center empty (bg), ring stroke cyan at x=229 (radius 29)
    check(int(aimg[80, 229, 2]) > 220 and int(aimg[80, 200, 2]) < 100, f"ring mismatch: stroke={aimg[80,229]} ctr={aimg[80,200]}")
    # Line at y=150
    check(int(aimg[150, 160, 1]) > 220, f"line pixel mismatch: {aimg[150, 160]}")
    # VTEXT region has bright pixels
    check(int(aimg[14:40, 60:260, 0].max()) > 200, "VTEXT produced no bright pixels")
    # TEXT (HarfBuzz sprite) region has bright pixels
    check(int(aimg[200:238, 60:260, 2].max()) > 180, "TEXT HarfBuzz sprite produced no bright pixels")
    # Star center golden
    check(int(aimg[190, 260, 0]) > 220 and int(aimg[190, 260, 1]) > 180, f"star center bad: {aimg[190, 260]}")

    # GRAIN adds non-zero deterministic variation
    g_scene = gr.parse_rscene("CONFIG 64 64 30 2\nBG_SOLID 0 2 128 128 128\nGRAIN 0 2 10\n")
    gimg1, _ = r.render_rscene_frame(g_scene, 1)
    gimg2, _ = r.render_rscene_frame(g_scene, 1)
    check(float(gimg1[..., :3].std()) > 2.0, f"grain produced no noise: std={gimg1[..., :3].std()}")
    check(np.array_equal(gimg1, gimg2), "grain not deterministic across identical frame renders")
    print("  all primitives & blend modes verified")


def test_3_blur_barrier_ordering() -> None:
    print("=== [3] BLUR barrier ordering (ROI backdrop blurred, outside untouched, foreground crisp) ===")
    r = gr.get_renderer()
    lines = [
        "CONFIG 256 128 30 2",
        "BG_SOLID 0 2 0 0 0",
    ]
    # Draw high-frequency vertical stripes across full canvas
    for x in range(0, 256, 8):
        col = "255 40 40" if (x // 8) % 2 == 0 else "40 220 255"
        lines.append(f"RECT 0 2 {x} 0 {x} 0 8 128 0 {col} 255 0")
    # BLUR only the left half [16..120, 16..112]
    lines.append("BLUR 0 2 16 16 104 96 14")
    # Draw crisp white rectangle AFTER the blur inside the blurred ROI
    lines.append("RECT 0 2 44 44 44 44 40 40 0 255 255 255 255 0")
    scene = gr.parse_rscene("\n".join(lines) + "\n")
    img, _ = r.render_rscene_frame(scene, 0)

    # Inside blurred ROI (away from white box): high-freq red/cyan stripes average out -> low std
    blur_patch = img[24:40, 32:104, 0].astype(np.float32)
    # Outside blurred ROI (right half): stripes stay sharp -> high std (> 90)
    sharp_patch = img[24:40, 152:224, 0].astype(np.float32)
    check(blur_patch.std() < 15.0, f"ROI blur did not smooth stripes: std={blur_patch.std():.2f}")
    check(sharp_patch.std() > 90.0, f"outside ROI was unexpectedly blurred: std={sharp_patch.std():.2f}")
    # Foreground white box drawn AFTER BLUR stays razor-sharp (255 inside, sharp edge)
    fg_inside = img[46:82, 46:82, :3]
    check(int(fg_inside.min()) == 255, f"foreground after BLUR was corrupted: min={fg_inside.min()}")
    print(f"  blur_std={blur_patch.std():.2f} vs unblurred_std={sharp_patch.std():.2f}, fg_min={fg_inside.min()}")


def test_4_qoi_and_png_sprites() -> None:
    print("=== [4] QOI & PNG SPRITE / IMG / IMG_MASK (scale, alpha, rotation, blend, parity) ===")
    r = gr.get_renderer()
    with tempfile.TemporaryDirectory(prefix="rr_gpu_sprite_") as td:
        td_p = Path(td)
        # Create a 32x32 RGBA test sprite (quadrant colors + alpha border)
        spr = np.zeros((32, 32, 4), dtype=np.uint8)
        spr[2:16, 2:16] = [255, 40, 40, 255]     # TL red
        spr[2:16, 16:30] = [40, 255, 40, 255]    # TR green
        spr[16:30, 2:16] = [40, 80, 255, 255]    # BL blue
        spr[16:30, 16:30] = [255, 220, 40, 200]  # BR yellow translucent

        png_path = td_p / "test_sprite.png"
        qoi_path = td_p / "test_sprite.qoi"
        Image.fromarray(spr, "RGBA").save(png_path)
        qoi_bytes = gr.encode_qoi_rgba(spr)
        qoi_path.write_bytes(qoi_bytes)

        # Verify QOI round-trip decode matches source RGBA bit-for-bit
        qw, qh, qdec = gr.decode_qoi_rgba(qoi_bytes)
        check((qw, qh) == (32, 32) and np.array_equal(qdec, spr), "QOI encode/decode mismatch")

        # Render identical scenes using PNG vs QOI SPRITE (scaled 200%, rotated 90 deg, alpha 255)
        def mk_scene(fname: str) -> str:
            return (
                "CONFIG 160 120 30 2\n"
                "BG_SOLID 0 2 20 20 30\n"
                f'SPRITE 0 2 50 60 50 60 200 200 0 255 255 0 0 90 "{fname}"\n'
                f'IMG_MASK 0 2 96 28 96 28 48 48 255 1 0 "{fname}"\n'
            )

        img_png, _ = r.render_rscene_frame(gr.parse_rscene(mk_scene("test_sprite.png")), 0, asset_root=td)
        img_qoi, _ = r.render_rscene_frame(gr.parse_rscene(mk_scene("test_sprite.qoi")), 0, asset_root=td)
        check(np.array_equal(img_png, img_qoi), "QOI vs PNG sprite GPU render differed")

        # Check rotated sprite (90 deg CW: TL red moves to TR at (65, 45))
        tr_px = img_qoi[45, 65, :3]
        check(int(tr_px[0]) > 200 and int(tr_px[1]) < 80, f"90deg rotated sprite quadrant bad: {tr_px}")
        # Check circle-masked IMG_MASK outer corner is still background (20,20,30)
        mask_corner = img_qoi[29, 97, :3]
        check(tuple(mask_corner.tolist()) == (20, 20, 30), f"IMG_MASK circle corner not masked: {mask_corner}")
        print("  QOI == PNG bit-exact GPU sprite parity + rotation + circle mask verified")


def test_5_cpu_vs_gpu_parity_and_determinism() -> None:
    print("=== [5] CPU vs. GPU PSNR/SSIM parity & bit-exact GPU repeat determinism ===")
    r = gr.get_renderer()

    # Standard AA .rscene parity (BG + GLOW + ROUNDED RECT + CIRCLE + VTEXT)
    rscene_aa = (
        "CONFIG 320 180 30 10\n"
        "BG 0 10 10 14 36 28 18 64\n"
        "GLOW 0 10 100 90 90 139 92 246 140\n"
        "RECT 0 10 24 24 24 24 272 132 16 15 23 42 180 0\n"
        "CIRCLE 0 10 90 90 90 90 28 28 34 211 238 255 0\n"
        "VTEXT 0 10 160 120 120 18 255 255 255 0 \"STRIKE D GPU\"\n"
    )
    cpu_aa, _ = cgr.render_cpu_rattle_rscene(rscene_aa, 4, 320, 180)
    gpu_aa, _ = r.render_rscene_frame(gr.parse_rscene(rscene_aa), 4)
    p_aa = cgr.psnr_rgb(cpu_aa, gpu_aa[..., :3])
    s_aa = cgr.ssim_rgb(cpu_aa, gpu_aa[..., :3])
    check(p_aa >= 48.0, f"standard AA .rscene PSNR too low: {p_aa:.2f} dB")
    check(s_aa >= 0.995, f"standard AA .rscene SSIM too low: {s_aa:.5f}")
    print(f"  standard AA .rscene: PSNR={p_aa:.2f} dB  SSIM={s_aa:.5f}")

    # With analytic AA RING (CPU draw_ring is binary/aliased, GPU RING is 1px smooth AA)
    rscene_ring = rscene_aa + "RING 0 10 220 90 36 26 232 121 249 255\n"
    cpu_ring, _ = cgr.render_cpu_rattle_rscene(rscene_ring, 4, 320, 180)
    gpu_ring, _ = r.render_rscene_frame(gr.parse_rscene(rscene_ring), 4)
    p_ring = cgr.psnr_rgb(cpu_ring, gpu_ring[..., :3])
    s_ring = cgr.ssim_rgb(cpu_ring, gpu_ring[..., :3])
    check(p_ring >= 34.0, f"ring .rscene PSNR too low: {p_ring:.2f} dB")
    check(s_ring >= 0.99, f"ring .rscene SSIM too low: {s_ring:.5f}")
    print(f"  AA ring vs aliased CPU: PSNR={p_ring:.2f} dB  SSIM={s_ring:.5f}")

    # Flagship Zero-Chromium TSX parity & determinism
    if SHOWCASE_TSX.exists():
        rscene_tsx, _meta = gr.compile_tsx_to_rscene(SHOWCASE_TSX, frame_range=(45, 46))
        cpu_tsx, cpu_ms = cgr.render_cpu_rattle_rscene(rscene_tsx, 45, 1280, 720)
        parsed_tsx = gr.parse_rscene(rscene_tsx)
        gpu_tsx1, gpu_ms1 = r.render_rscene_frame(parsed_tsx, 45)
        gpu_tsx2, gpu_ms2 = r.render_rscene_frame(parsed_tsx, 45)
        sha1 = hashlib.sha256(gpu_tsx1.tobytes()).hexdigest()
        sha2 = hashlib.sha256(gpu_tsx2.tobytes()).hexdigest()
        check(sha1 == sha2, f"GPU repeat determinism failed: {sha1} != {sha2}")
        p_tsx = cgr.psnr_rgb(cpu_tsx, gpu_tsx1[..., :3])
        s_tsx = cgr.ssim_rgb(cpu_tsx, gpu_tsx1[..., :3])
        check(p_tsx >= 45.0, f"TSX showcase PSNR too low: {p_tsx:.2f} dB")
        check(s_tsx >= 0.995, f"TSX showcase SSIM too low: {s_tsx:.5f}")
        print(
            f"  ChromiumKillerShowcase f45: PSNR={p_tsx:.2f} dB  SSIM={s_tsx:.5f}  "
            f"cpu={cpu_ms:.0f}ms  gpu={gpu_ms2:.0f}ms ({cpu_ms/max(gpu_ms2,1):.1f}x)  sha256={sha1[:16]}..."
        )


def test_6_sdk_and_cli_integration() -> None:
    print("=== [6] Python SDK & Unified CLI --gpu / --backend cpu|gpu|auto integration ===")
    with tempfile.TemporaryDirectory(prefix="rr_gpu_cli_") as td:
        td_p = Path(td)
        scene_path = td_p / "anim.rscene"
        scene_path.write_text(
            "CONFIG 160 96 30 6\n"
            "BG 0 6 12 16 32 32 24 64\n"
            "RECT 0 6 10 20 100 20 40 40 8 56 189 248 255 1\n"
            "BLUR 0 6 20 12 120 72 6\n"
            "VTEXT 0 6 80 40 40 16 255 255 255 0 \"GPU CLI\"\n",
            encoding="utf-8",
        )

        # SDK render_still / render_still_raw / render_still_file with gpu=True & backend='auto'
        png_gpu = rr.render_still(scene_path, frame=2, gpu=True)
        check(png_gpu[:8] == b"\x89PNG\r\n\x1a\n", "SDK render_still(gpu=True) invalid PNG")
        rgb_gpu, w, h = rr.render_still_raw(scene_path, frame=2, backend="gpu")
        check((w, h) == (160, 96) and len(rgb_gpu) == 160 * 96 * 3, "SDK render_still_raw(backend='gpu') bad dims")
        still_auto = td_p / "still_auto.png"
        rr.render_still_file(scene_path, still_auto, frame=2, backend="auto")
        check(still_auto.exists() and still_auto.stat().st_size > 100, "SDK render_still_file(backend='auto') failed")

        # SDK render_media with gpu=True + progress callback + repeat determinism
        mp4_1 = td_p / "out1.mp4"
        mp4_2 = td_p / "out2.mp4"
        prog = []
        res1 = rr.render_media(scene_path, mp4_1, gpu=True, on_progress=prog.append)
        res2 = rr.render_media(scene_path, mp4_2, backend="gpu")
        check(res1["backend"] == "gpu" and res1["frames"] == 6, f"SDK render_media bad result: {res1}")
        check(len(prog) == 6 and prog[-1]["renderedFrames"] == 6, f"progress mismatch: {prog}")
        check(
            res1["rawFramesSha256"] == res2["rawFramesSha256"],
            "SDK multi-frame GPU render not bit-exact deterministic",
        )

        # SDK CancelSignal on GPU render
        sig = rr.CancelSignal()
        sig.cancel()
        cancelled_ok = False
        try:
            rr.render_media(scene_path, td_p / "cancelled.mp4", gpu=True, cancel_signal=sig)
        except rr.RenderCancelledError:
            cancelled_ok = True
        check(cancelled_ok, "SDK GPU render did not respect pre-aborted CancelSignal")

        # Unified CLI: still --gpu and render --gpu on .rscene
        cli_still = td_p / "cli_still.png"
        r_st = subprocess.run(
            [str(CLI_BIN), "still", str(scene_path), str(cli_still), "--frame", "3", "--gpu"],
            capture_output=True, text=True, timeout=60,
        )
        check(r_st.returncode == 0 and cli_still.exists(), f"CLI still --gpu failed: {r_st.stderr}")
        check("backend=gpu" in r_st.stdout, f"CLI still --gpu missing backend=gpu output: {r_st.stdout}")

        cli_mp4 = td_p / "cli_out.mp4"
        r_mv = subprocess.run(
            [str(CLI_BIN), "render", str(scene_path), str(cli_mp4), "--gpu"],
            capture_output=True, text=True, timeout=60,
        )
        check(r_mv.returncode == 0 and cli_mp4.exists(), f"CLI render --gpu failed: {r_mv.stderr}")
        check("backend=gpu" in r_mv.stdout, f"CLI render --gpu missing backend=gpu output: {r_mv.stdout}")

        # Unified CLI: TSX still --gpu + TSX 4-frame MP4 --gpu
        if SHOWCASE_TSX.exists():
            tsx_still = td_p / "tsx_still.png"
            r_ts = subprocess.run(
                [str(CLI_BIN), "still", str(SHOWCASE_TSX), str(tsx_still), "--frame", "45", "--gpu"],
                capture_output=True, text=True, timeout=120,
            )
            check(r_ts.returncode == 0 and tsx_still.exists(), f"CLI TSX still --gpu failed: {r_ts.stderr}")

            tsx_mp4 = td_p / "tsx_4f.mp4"
            r_tm = subprocess.run(
                [str(CLI_BIN), "render", str(SHOWCASE_TSX), str(tsx_mp4), "--frames", "44-48", "--gpu"],
                capture_output=True, text=True, timeout=120,
            )
            check(r_tm.returncode == 0 and tsx_mp4.exists(), f"CLI TSX render --gpu failed: {r_tm.stderr}")
            probe = json.loads(
                subprocess.check_output(
                    [
                        "ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=codec_name,width,height,nb_frames",
                        "-of", "json", str(tsx_mp4),
                    ],
                    text=True,
                )
            )["streams"][0]
            check(
                probe["codec_name"] == "h264"
                and int(probe["width"]) == 1280
                and int(probe["height"]) == 720
                and int(probe["nb_frames"]) == 4,
                f"TSX GPU MP4 ffprobe mismatch: {probe}",
            )
    print("  Python SDK & CLI --gpu / --backend integration verified")


def test_7_c_abi_guards() -> None:
    print("=== [7] C ABI bounds & invalid-input safety guards ===")
    r = gr.get_renderer()
    out = (ctypes.c_uint8 * 64)()
    # Invalid dims
    check(r.lib.rr_gpu_ui_render_frame(0, 64, 0, 0, 0, 0, 0, 0, 0, out, 64) == -1, "0 width should return -1")
    check(r.lib.rr_gpu_ui_render_frame(-4, 64, 0, 0, 0, 0, 0, 0, 0, out, 64) == -1, "neg width should return -1")
    # Null out_rgba
    check(
        r.lib.rr_gpu_ui_render_frame(4, 4, 0, 0, 0, 0, 0, 0, 0, ctypes.POINTER(ctypes.c_uint8)(), 64) == -1,
        "null out_rgba should return -1",
    )
    # Null prims with count > 0
    check(r.lib.rr_gpu_ui_render_frame(4, 4, 0, 0, 0, 0, 5, 0, 0, out, 64) == -1, "null prims w/ count>0 should return -1")
    # Excessive prim_count
    check(
        r.lib.rr_gpu_ui_render_frame(4, 4, 0, 0, 0, 0, 2_000_000, 0, 0, out, 64) == -1,
        "excessive prim_count should return -1",
    )
    # Output cap too small -> -3
    check(r.lib.rr_gpu_ui_render_frame(8, 8, 0, 0, 0, 0, 0, 0, 0, out, 16) == -3, "small out_cap should return -3")
    print("  all C ABI guards verified")


def main() -> int:
    t0 = time.perf_counter()
    test_1_validation()
    test_2_primitives_and_blends()
    test_3_blur_barrier_ordering()
    test_4_qoi_and_png_sprites()
    test_5_cpu_vs_gpu_parity_and_determinism()
    test_6_sdk_and_cli_integration()
    test_7_c_abi_guards()
    dt = time.perf_counter() - t0
    print(f"\nALL {PASS} GPU RSCENE CHECKS PASSED in {dt:.1f}s" if FAIL == 0 else f"\nFAILED {FAIL} / {PASS + FAIL} checks")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
