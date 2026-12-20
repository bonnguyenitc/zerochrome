#!/usr/bin/env python3
"""Comprehensive verification suite for the GPU-Native Cinema WGSL Shader Pipeline."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import cinema_gpu_render as cgr  # noqa: E402

STRIKE_C_DIR = "/home/antigravity/eleven-v3-rattle/p13_flagship/strike_c_demo"
FLAGSHIP_RSCENE = "/home/antigravity/eleven-v3-rattle/p13_flagship/eleven_v3_p13.rscene"

PASSED = []
FAILED = []


def check(cond: bool, desc: str) -> None:
    if cond:
        PASSED.append(desc)
    else:
        FAILED.append(desc)
        raise AssertionError(f"FAILED: {desc}")


def test_wgsl_validation(renderer: cgr.CinemaGpuRenderer) -> None:
    print("=== [1] WGSL shader compilation & Vulkan pipeline validation ===")
    val = renderer.validate()
    check(val.get("ok") is True, "C ABI rr_gpu_cinema_validate ok=True")
    check(val.get("backend") == "Vulkan", f"backend is Vulkan (got {val.get('backend')})")
    expected_shaders = {"cinema_mesh_bg.wgsl", "cinema_orb.wgsl", "cinema_fx.wgsl"}
    check(set(val.get("shaders", [])) == expected_shaders, "all 3 cinema WGSL modules validated")
    expected_pipelines = {
        "mesh_bg",
        "orb",
        "roi_blur",
        "frosted_glass_card",
        "hex_radar",
        "waveform",
        "rain",
        "sparkle",
        "v3_glass_emblem",
        "post_pack",
    }
    check(set(val.get("pipelines", [])) == expected_pipelines, "all 10 cinema compute pipelines compiled")

    # Verify standalone WGSL files exist on disk
    shader_dir = os.path.join(HERE, "wgpu_backend", "shaders")
    for s in sorted(expected_shaders):
        p = os.path.join(shader_dir, s)
        check(os.path.isfile(p) and os.path.getsize(p) > 500, f"shader file present: {s}")

    # Verify rr_wgpu_cli --cinema-validate
    proc = subprocess.run(
        [cgr.WGPU_CLI_PATH, "--cinema-validate"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    check(proc.returncode == 0, f"rr_wgpu_cli --cinema-validate rc={proc.returncode}")
    cli_val = json.loads(proc.stdout.strip())
    check(cli_val.get("ok") is True and len(cli_val.get("pipelines", [])) == 10, "CLI cinema-validate reports 10 pipelines")
    print(f"  device={val.get('device')} shaders={len(val['shaders'])} pipelines={len(val['pipelines'])}")


def test_individual_shaders(renderer: cgr.CinemaGpuRenderer) -> None:
    print("=== [2] Individual cinema WGSL shader passes ===")
    # All 7 mesh presets (0..6)
    means = {}
    for preset in range(7):
        desc = {
            "width": 320,
            "height": 180,
            "ref_width": 1280,
            "ref_height": 720,
            "frame": 10,
            "mesh_bg": {"preset": preset, "local": 24, "tint": [180, 60, 230], "intensity": 96, "grain": 0.0},
            "passes": [],
        }
        rgba, _ = renderer.render_frame(desc)
        check(rgba.shape == (180, 320, 4), f"mesh preset {preset} shape ok")
        check(int(rgba[..., 3].min()) == 255, f"mesh preset {preset} opaque alpha")
        m = float(rgba[..., :3].mean())
        means[preset] = m
        check(m > 2.0, f"mesh preset {preset} non-black (mean={m:.2f})")
    check(means[5] > 180.0 and means[6] > 200.0, f"pearl outro presets are bright ({means[5]:.1f}, {means[6]:.1f})")
    check(means[1] > 60.0 and means[3] < 40.0, f"v3 hero bright vs dark stage ({means[1]:.1f} vs {means[3]:.1f})")

    # Film grain toggle changes output deterministically
    d_no_grain = {"width": 256, "height": 144, "frame": 7, "mesh_bg": {"preset": 2, "local": 10, "grain": 0.0}, "passes": []}
    d_grain = {"width": 256, "height": 144, "frame": 7, "mesh_bg": {"preset": 2, "local": 10, "grain": 6.0}, "passes": []}
    r0, _ = renderer.render_frame(d_no_grain)
    r1, _ = renderer.render_frame(d_grain)
    r2, _ = renderer.render_frame(d_grain)
    diff_g = float(np.abs(r1.astype(np.int16) - r0.astype(np.int16)).mean())
    check(0.3 < diff_g < 12.0, f"mesh film grain subtle variance (mean_abs_diff={diff_g:.2f})")
    check(cgr.sha256_bytes(r1) == cgr.sha256_bytes(r2), "film grain is deterministic across repeated runs")

    # All 5 orb palettes (glossy 0..3 + feathered pearl 4)
    bg_only, _ = renderer.render_frame({"width": 320, "height": 180, "ref_width": 1280, "ref_height": 720, "mesh_bg": {"preset": 3, "local": 5}, "passes": []})
    for pal in range(5):
        desc = {
            "width": 320,
            "height": 180,
            "ref_width": 1280,
            "ref_height": 720,
            "mesh_bg": {"preset": 3, "local": 5},
            "passes": [{"type": "orb", "cx": 640, "cy": 360, "radius": 180, "rot_deg": 45.0, "palette": pal, "alpha": 255, "soft_edge": 1 if pal == 4 else 0}],
        }
        r_orb, _ = renderer.render_frame(desc)
        delta = float(np.abs(r_orb.astype(np.int16) - bg_only.astype(np.int16)).mean())
        check(delta > 5.0, f"orb palette {pal} visibly composited (delta={delta:.2f})")

    # Frosted glass card over orbs: interior blurred & rim bright
    d_orbs = cgr.build_showcase_scene("scene_c", width=480, height=270, grain=0.0)
    d_no_card = dict(d_orbs, passes=[p for p in d_orbs["passes"] if p["type"] != "frosted_card"])
    r_no_card, _ = renderer.render_frame(d_no_card)
    r_card, _ = renderer.render_frame(d_orbs)
    card_delta = float(np.abs(r_card.astype(np.int16) - r_no_card.astype(np.int16)).mean())
    check(card_delta > 4.0, f"frosted glass card modifies backdrop (delta={card_delta:.2f})")
    # Corner outside card should match background
    corner_diff = float(np.abs(r_card[0:20, 0:20, :3].astype(np.int16) - r_no_card[0:20, 0:20, :3].astype(np.int16)).max())
    check(corner_diff == 0.0, f"pixels outside frosted card untouched (max_diff={corner_diff})")

    # Hex radar, waveform, rain, sparkles, v3_glass
    for key in ("scene_a", "scene_d", "scene_e", "scene_f"):
        r_a, _ = renderer.render_frame(cgr.build_showcase_scene(key, width=480, height=270, t_anim=0.0, grain=0.0))
        r_b, _ = renderer.render_frame(cgr.build_showcase_scene(key, width=480, height=270, t_anim=0.5, grain=0.0))
        anim_diff = float(np.abs(r_a.astype(np.int16) - r_b.astype(np.int16)).mean())
        check(anim_diff > 0.3, f"{key} animates cleanly over time (diff={anim_diff:.2f})")
    print("  all individual WGSL shader passes verified")


def test_rscene_and_cli(renderer: cgr.CinemaGpuRenderer) -> None:
    print("=== [3] .rscene subset parsing & rr_wgpu_cli --cinema-json ===")
    check(os.path.isfile(FLAGSHIP_RSCENE), "eleven_v3_p13.rscene present (read-only)")
    with open(FLAGSHIP_RSCENE, "r", encoding="utf-8") as f:
        scene = cgr.parse_rscene_text(f.read())
    check(len(scene["layers"]) >= 30, f"parsed {len(scene['layers'])} cinema layers from eleven_v3_p13.rscene")

    for frame in (120, 155, 285, 345, 488, 520):
        desc = cgr.rscene_to_cinema_desc(scene, frame, width=320, height=180)
        rgba, _ = renderer.render_frame(desc)
        check(rgba.shape == (180, 320, 4) and float(rgba[..., :3].mean()) > 4.0, f"rscene f={frame} rendered non-blank")

    # Test CLI --cinema-json --out-raw
    with tempfile.TemporaryDirectory() as td:
        jp = os.path.join(td, "frame.json")
        rp = os.path.join(td, "frame.rgba")
        desc = cgr.build_showcase_scene("scene_b", width=320, height=180, grain=0.0)
        with open(jp, "w", encoding="utf-8") as f:
            json.dump(desc, f)
        proc = subprocess.run(
            [cgr.WGPU_CLI_PATH, "--cinema-json", jp, "--out-raw", rp],
            capture_output=True,
            text=True,
            timeout=30,
        )
        check(proc.returncode == 0, f"CLI --cinema-json rc={proc.returncode}")
        meta = json.loads(proc.stdout.strip())
        check(meta["ok"] is True and meta["bytes"] == 320 * 180 * 4, "CLI reported exact RGBA byte count")
        cli_raw = np.fromfile(rp, dtype=np.uint8).reshape(180, 320, 4)
        lib_raw, _ = renderer.render_frame(desc)
        check(cgr.sha256_bytes(cli_raw) == cgr.sha256_bytes(lib_raw), "CLI output is bit-identical to C ABI output")
    print("  .rscene & CLI bit-exact parity verified")


def test_cpu_vs_gpu_parity(renderer: cgr.CinemaGpuRenderer) -> None:
    print("=== [4] CPU Rattle vs. WGSL GPU PSNR / SSIM parity ===")
    parity = cgr.run_parity_suite(renderer, width=1280, height=720)
    for name, m in parity.items():
        print(f"  {name:24s} PSNR={m['psnr_db']:6.2f} dB  SSIM={m['ssim']:.5f}  mean_diff={m['mean_abs_diff']:.3f}  cpu={m['cpu_ms']:.1f}ms  gpu={m['gpu_ms']:.1f}ms")
        if name.startswith("mesh_"):
            check(m["psnr_db"] >= 40.0, f"{name} PSNR >= 40 dB (got {m['psnr_db']})")
            check(m["ssim"] >= 0.994, f"{name} SSIM >= 0.994 (got {m['ssim']})")
        else:
            check(m["psnr_db"] >= 40.0, f"{name} PSNR >= 40 dB (got {m['psnr_db']})")
            check(m["ssim"] >= 0.985, f"{name} SSIM >= 0.985 (got {m['ssim']})")


def test_4k_and_determinism(renderer: cgr.CinemaGpuRenderer) -> None:
    print("=== [5] Native 4K UHD (3840x2160) & bit-exact GPU determinism ===")
    desc = cgr.build_showcase_scene("scene_b", width=3840, height=2160, t_anim=0.0, grain=1.5)
    r1, ms1 = renderer.render_frame(desc)
    r2, ms2 = renderer.render_frame(desc)
    check(r1.shape == (2160, 3840, 4), f"4K shape is (2160, 3840, 4)")
    check(float(r1[..., :3].mean()) > 10.0 and float(r1[..., :3].std()) > 25.0, "4K render is rich and non-blank")
    h1, h2 = cgr.sha256_bytes(r1), cgr.sha256_bytes(r2)
    check(h1 == h2, f"4K bit-exact GPU repeat determinism ({h1[:16]} == {h2[:16]})")
    print(f"  4K UHD 3-orb render: run1={ms1:.1f}ms run2={ms2:.1f}ms sha256={h1[:16]}...")


def test_mp4_and_demo_artifacts(renderer: cgr.CinemaGpuRenderer) -> None:
    print("=== [6] Piped H.264 MP4 & strike_c_demo artifact verification ===")
    # Test zero-temp-file piped MP4 creation in a clean temp directory
    with tempfile.TemporaryDirectory() as td:
        mp4_tmp = os.path.join(td, "mini.mp4")
        descs = [cgr.build_showcase_scene("scene_a", 320, 180, t_anim=i * 0.1) for i in range(6)]
        stats = renderer.render_mp4(descs, mp4_tmp, fps=30, crf=18)
        check(stats["frames"] == 6 and stats["size_bytes"] > 1000, "piped mini MP4 encoded cleanly")
        files = os.listdir(td)
        check(files == ["mini.mp4"], f"zero raw .rgb24/.rgba files left on disk (found {files})")

    # Verify strike_c_demo deliverables if present
    contact = os.path.join(STRIKE_C_DIR, "gpu_cinema_contact_sheet.png")
    orbs4k = os.path.join(STRIKE_C_DIR, "gpu_cinema_4k_orbs.png")
    mp4_demo = os.path.join(STRIKE_C_DIR, "gpu_cinema_720p.mp4")
    check(os.path.isfile(contact), "strike_c_demo/gpu_cinema_contact_sheet.png exists")
    check(os.path.isfile(orbs4k), "strike_c_demo/gpu_cinema_4k_orbs.png exists")
    check(os.path.isfile(mp4_demo), "strike_c_demo/gpu_cinema_720p.mp4 exists")

    with Image.open(orbs4k) as im:
        check(im.size == (3840, 2160), f"gpu_cinema_4k_orbs.png is 3840x2160 (got {im.size})")
    with Image.open(contact) as im:
        check(im.size[0] >= 1800 and im.size[1] >= 700, f"contact sheet has full 3x2 resolution ({im.size})")

    # ffprobe verification on gpu_cinema_720p.mp4
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height,pix_fmt,nb_frames,r_frame_rate",
            "-of",
            "json",
            mp4_demo,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    check(probe.returncode == 0, f"ffprobe rc={probe.returncode}")
    st = json.loads(probe.stdout)["streams"][0]
    check(st["codec_name"] == "h264", f"MP4 codec is h264 (got {st['codec_name']})")
    check(int(st["width"]) == 1280 and int(st["height"]) == 720, f"MP4 is 1280x720")
    check(st["pix_fmt"] == "yuv420p", f"MP4 pix_fmt is yuv420p")
    check(int(st["nb_frames"]) == 90, f"MP4 has exactly 90 frames (got {st['nb_frames']})")
    print(f"  ffprobe verified: {st}")


def test_c_abi_error_handling(renderer: cgr.CinemaGpuRenderer) -> None:
    print("=== [7] C ABI bounds & malformed JSON guards ===")
    buf = (ctypes.c_uint8 * 64)()
    bad_json = b"{not valid json"
    rc1 = renderer.lib.rr_gpu_cinema_render_json(bad_json, len(bad_json), buf, 64)
    check(rc1 < 0, f"malformed JSON rejected cleanly (rc={rc1})")
    small_buf_json = b'{"width":64,"height":64,"mesh_bg":{"preset":1}}'
    rc2 = renderer.lib.rr_gpu_cinema_render_json(small_buf_json, len(small_buf_json), buf, 64)
    check(rc2 == -3, f"undersized output buffer rejected with -3 (got {rc2})")
    zero_dim = b'{"width":0,"height":64}'
    rc3 = renderer.lib.rr_gpu_cinema_render_json(zero_dim, len(zero_dim), buf, 64)
    check(rc3 < 0, f"zero dimensions rejected cleanly (rc={rc3})")


def main() -> int:
    t0 = time.perf_counter()
    renderer = cgr.CinemaGpuRenderer()
    test_wgsl_validation(renderer)
    test_individual_shaders(renderer)
    test_rscene_and_cli(renderer)
    test_cpu_vs_gpu_parity(renderer)
    test_4k_and_determinism(renderer)
    test_mp4_and_demo_artifacts(renderer)
    test_c_abi_error_handling(renderer)
    dt = time.perf_counter() - t0
    print(f"\nALL {len(PASSED)} CINEMA GPU CHECKS PASSED in {dt:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
