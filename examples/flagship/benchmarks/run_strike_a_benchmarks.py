#!/usr/bin/env python3
"""Strike A real-world benchmark + visual proof generator on eleven_v3_p13.rscene."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path("/home/antigravity/remotion-rattle")
sys.path.insert(0, str(REPO_ROOT / "sdk" / "python"))

import remotion_rattle as rr  # noqa: E402

CLI = REPO_ROOT / "packages" / "cli" / "bin" / "remotion-rattle"
SCENE = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/eleven_v3_p13.rscene")
ASSET_ROOT = "/home/antigravity/eleven-v3-rattle/p13_flagship"
OUT_DIR = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/strike_a_demo")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def raw_rgb24_sha256(video_path: Path) -> tuple[str, int]:
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(video_path),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return hashlib.sha256(res.stdout).hexdigest(), len(res.stdout)


def ffprobe_summary(video_path: Path) -> dict:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-count_frames",
            "-show_entries", "stream=codec_type,codec_name,width,height,nb_read_frames,r_frame_rate",
            "-show_entries", "format=duration,size",
            "-of", "json", str(video_path),
        ],
        capture_output=True, text=True, check=True,
    )
    return json.loads(res.stdout)


def load_font(size: int):
    for cand in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(cand).exists():
            return ImageFont.truetype(cand, size)
    return ImageFont.load_default()


def build_comparison_png(out_png: Path) -> dict:
    """Render Crisp 0° vs Cinema 180° (4x AVX2 linear-light) frames + zoomed crops."""
    # Frame 266: 1->3 spinning pearl orbs at peak spring velocity
    # Frame 88: sweeping white wireframe arcs + sparkles
    pairs = [
        {
            "frame": 266,
            "title": "Scene 11 (Frame 266): 1->3 Spinning Pearl Orb Split (Peak Spring Velocity)",
            "crop": (360, 175, 860, 565),  # 500x390 centered on the 3 splitting orbs
        },
        {
            "frame": 88,
            "title": "Scene 03 (Frame 88): Sweeping Wireframe Arcs & Sparkles",
            "crop": (240, 110, 1040, 610),  # 800x500 sweeping wireframe wash
        },
    ]

    font_h1 = load_font(20)
    font_h2 = load_font(18)
    font_lbl = load_font(16)

    row_images = []
    stats = []
    for item in pairs:
        f = item["frame"]
        t0 = time.perf_counter()
        crisp_png = rr.render_still(SCENE, frame=f, asset_root=ASSET_ROOT, shutter_angle=0.0)
        t_crisp = time.perf_counter() - t0
        t0 = time.perf_counter()
        blur_png = rr.render_still(
            SCENE, frame=f, asset_root=ASSET_ROOT,
            shutter_angle=180.0, motion_blur_samples=4, motion_blur_filter="box",
        )
        t_blur = time.perf_counter() - t0

        im_crisp = Image.open(io.BytesIO(crisp_png)).convert("RGB")
        im_blur = Image.open(io.BytesIO(blur_png)).convert("RGB")

        # Compute mean pixel difference inside crop to verify strong motion blur delta
        cbox = item["crop"]
        crop_c = im_crisp.crop(cbox)
        crop_b = im_blur.crop(cbox)
        bc = crop_c.tobytes()
        bb = crop_b.tobytes()
        diffs = [abs(a - b) for a, b in zip(bc, bb)]
        mean_diff = sum(diffs) / max(1, len(diffs))
        max_diff = max(diffs) if diffs else 0
        stats.append({
            "frame": f,
            "crisp_sec": round(t_crisp, 3),
            "blur_sec": round(t_blur, 3),
            "crop_mean_abs_diff": round(mean_diff, 3),
            "crop_max_abs_diff": int(max_diff),
        })

        # Compose row: [Full Crisp | Full 180° Blur] on top, [Zoom Crisp | Zoom 180° Blur] below
        pad = 16
        hdr_h = 38
        panel_w = 640
        panel_h = 360
        zoom_h = 360

        full_c = im_crisp.resize((panel_w, panel_h), Image.Resampling.LANCZOS)
        full_b = im_blur.resize((panel_w, panel_h), Image.Resampling.LANCZOS)
        # Draw yellow crop box indicator on full frames
        sx = panel_w / im_crisp.width
        sy = panel_h / im_crisp.height
        box_scaled = (
            int(cbox[0] * sx), int(cbox[1] * sy),
            int(cbox[2] * sx), int(cbox[3] * sy),
        )
        for im in (full_c, full_b):
            d = ImageDraw.Draw(im)
            d.rectangle(box_scaled, outline=(255, 224, 90), width=2)

        zoom_c = crop_c.resize((panel_w, zoom_h), Image.Resampling.NEAREST)
        zoom_b = crop_b.resize((panel_w, zoom_h), Image.Resampling.NEAREST)

        row_w = pad * 3 + panel_w * 2
        row_h = hdr_h + panel_h + pad + zoom_h + pad
        row = Image.new("RGB", (row_w, row_h), (14, 15, 22))
        draw = ImageDraw.Draw(row)
        draw.text((pad, 8), item["title"], fill=(242, 244, 252), font=font_h2)

        y0 = hdr_h
        row.paste(full_c, (pad, y0))
        row.paste(full_b, (pad * 2 + panel_w, y0))

        y1 = y0 + panel_h + pad
        row.paste(zoom_c, (pad, y1))
        row.paste(zoom_b, (pad * 2 + panel_w, y1))

        # Overlay crisp badges
        def badge(x: int, y: int, text: str, bg: tuple[int, int, int]):
            bbox = draw.textbbox((0, 0), text, font=font_lbl)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            draw.rounded_rectangle((x, y, x + tw + 18, y + th + 10), radius=6, fill=bg)
            draw.text((x + 9, y + 4), text, fill=(255, 255, 255), font=font_lbl)

        badge(pad + 10, y0 + 10, "CRISP 0-deg Shutter (1x)", (36, 40, 56))
        badge(pad * 2 + panel_w + 10, y0 + 10, "CINEMA 180-deg Shutter (4x AVX2 Linear-Light)", (124, 48, 210))
        badge(pad + 10, y1 + 10, "ZOOM 2x — Crisp 0-deg", (36, 40, 56))
        badge(pad * 2 + panel_w + 10, y1 + 10, "ZOOM 2x — Cinema 180-deg Motion Blur", (124, 48, 210))

        row_images.append(row)

    top_banner = 62
    total_w = row_images[0].width
    total_h = top_banner + sum(r.height for r in row_images) + 16
    canvas = Image.new("RGB", (total_w, total_h), (10, 11, 18))
    cdraw = ImageDraw.Draw(canvas)
    cdraw.text(
        (16, 16),
        "Remotion-Rattle Strike A: Crisp 0-deg vs Cinema 180-deg Shutter-Angle Motion Blur (AVX2 Linear-Light)",
        fill=(255, 255, 255),
        font=font_h1,
    )
    cy = top_banner
    for r in row_images:
        canvas.paste(r, (0, cy))
        cy += r.height + 8

    canvas.save(out_png, format="PNG")
    return {"path": str(out_png), "width": canvas.width, "height": canvas.height, "rows": stats}


def main() -> int:
    results: dict = {}

    print("=== 1. Parity & Speedup Benchmark: frames 240..300 (60 frames @ 720p) ===")
    p_c1 = OUT_DIR / "bench_240_300_c1.mp4"
    p_c4 = OUT_DIR / "bench_240_300_c4.mp4"

    t0 = time.perf_counter()
    r1 = rr.render_media(
        SCENE, p_c1, codec="h264", crf=18, frame_range=(240, 300),
        muted=True, concurrency=1, asset_root=ASSET_ROOT,
    )
    dt1 = time.perf_counter() - t0
    print(f"  concurrency=1: {dt1:.3f}s ({60.0 / dt1:.3f} fps), {r1['sizeInBytes']} bytes")

    t0 = time.perf_counter()
    r4 = rr.render_media(
        SCENE, p_c4, codec="h264", crf=18, frame_range=(240, 300),
        muted=True, concurrency=4, asset_root=ASSET_ROOT,
    )
    dt4 = time.perf_counter() - t0
    print(f"  concurrency=4: {dt4:.3f}s ({60.0 / dt4:.3f} fps), {r4['sizeInBytes']} bytes")
    print(f"  Speedup (c4 vs c1): {dt1 / dt4:.2f}x")

    h1, n1 = raw_rgb24_sha256(p_c1)
    h4, n4 = raw_rgb24_sha256(p_c4)
    print(f"  c1 raw RGB24 SHA-256: {h1} ({n1} bytes)")
    print(f"  c4 raw RGB24 SHA-256: {h4} ({n4} bytes)")
    assert h1 == h4 and n1 == n4 == 60 * 1280 * 720 * 3, "BIT-EXACT PARITY FAILED!"
    assert not list(OUT_DIR.glob("*.rgb24")), "Found stray .rgb24 file!"
    print("  BIT-EXACT SHA-256 PARITY: VERIFIED (ZERO .rgb24 files on disk)")

    results["parity_bench_60f"] = {
        "range": "240-300",
        "frames": 60,
        "c1_sec": round(dt1, 3),
        "c1_fps": round(60.0 / dt1, 3),
        "c4_sec": round(dt4, 3),
        "c4_fps": round(60.0 / dt4, 3),
        "speedup": round(dt1 / dt4, 3),
        "sha256_c1": h1,
        "sha256_c4": h4,
        "bit_exact": True,
    }

    print("\n=== 2. Full 540-Frame Parallel Render (--concurrency 4, 720p HD + Stereo SCORE) ===")
    p_full = OUT_DIR / "eleven_v3_parallel.mp4"
    t0 = time.perf_counter()
    res_cli = subprocess.run(
        [
            sys.executable, str(CLI), "render", str(SCENE), str(p_full),
            "--codec", "h264", "--crf", "18", "--concurrency", "4",
            "--asset-root", ASSET_ROOT,
        ],
        capture_output=True, text=True, check=True,
    )
    dt_full = time.perf_counter() - t0
    full_fps = 540.0 / dt_full
    full_probe = ffprobe_summary(p_full)
    assert not list(OUT_DIR.glob("*.rgb24")), "Found stray .rgb24 file!"
    print(f"  540 frames @ 720p (--concurrency 4): {dt_full:.3f}s ({full_fps:.3f} fps)")
    print(f"  Output: {p_full} ({p_full.stat().st_size} bytes)")
    print(f"  CLI last line: {res_cli.stdout.strip().splitlines()[-1]}")

    results["full_540f_parallel"] = {
        "path": str(p_full),
        "frames": 540,
        "wall_sec": round(dt_full, 3),
        "fps": round(full_fps, 3),
        "size_bytes": p_full.stat().st_size,
        "baseline_serial_sec": 357.0,
        "speedup_vs_357s_baseline": round(357.0 / dt_full, 2),
        "ffprobe_streams": full_probe.get("streams", []),
    }

    print("\n=== 3. High-Motion 60-Frame Cinema 180-deg Shutter Motion Blur (frames 245..305) ===")
    p_mb = OUT_DIR / "eleven_v3_motion_blur.mp4"
    t0 = time.perf_counter()
    res_mb = subprocess.run(
        [
            sys.executable, str(CLI), "render", str(SCENE), str(p_mb),
            "--frames", "245-305", "--codec", "h264", "--crf", "18",
            "--concurrency", "4", "--shutter-angle", "180", "--motion-blur-samples", "4",
            "--asset-root", ASSET_ROOT,
        ],
        capture_output=True, text=True, check=True,
    )
    dt_mb = time.perf_counter() - t0
    assert not list(OUT_DIR.glob("*.rgb24"))
    print(f"  245..305 (60f, 180-deg 4x, c=4): {dt_mb:.3f}s ({60.0 / dt_mb:.3f} out-fps / {240.0 / dt_mb:.2f} sub-fps)")
    print(f"  Output: {p_mb} ({p_mb.stat().st_size} bytes)")
    print(f"  CLI last line: {res_mb.stdout.strip().splitlines()[-1]}")

    results["motion_blur_245_305"] = {
        "path": str(p_mb),
        "range": "245-305",
        "frames": 60,
        "shutter_angle": 180,
        "samples": 4,
        "concurrency": 4,
        "wall_sec": round(dt_mb, 3),
        "output_fps": round(60.0 / dt_mb, 3),
        "subframe_fps": round(240.0 / dt_mb, 3),
        "size_bytes": p_mb.stat().st_size,
    }

    print("\n=== 4. High-Motion 60-Frame Sweeping Arcs Cinema 180-deg Motion Blur (frames 65..125) ===")
    p_arcs = OUT_DIR / "eleven_v3_arcs_motion_blur.mp4"
    t0 = time.perf_counter()
    res_arcs = subprocess.run(
        [
            sys.executable, str(CLI), "render", str(SCENE), str(p_arcs),
            "--frames", "65-125", "--codec", "h264", "--crf", "18",
            "--concurrency", "4", "--shutter-angle", "180", "--motion-blur-samples", "4",
            "--asset-root", ASSET_ROOT,
        ],
        capture_output=True, text=True, check=True,
    )
    dt_arcs = time.perf_counter() - t0
    assert not list(OUT_DIR.glob("*.rgb24"))
    print(f"  65..125 (60f, 180-deg 4x, c=4): {dt_arcs:.3f}s ({60.0 / dt_arcs:.3f} out-fps / {240.0 / dt_arcs:.2f} sub-fps)")
    print(f"  Output: {p_arcs} ({p_arcs.stat().st_size} bytes)")

    results["motion_blur_65_125"] = {
        "path": str(p_arcs),
        "range": "65-125",
        "frames": 60,
        "shutter_angle": 180,
        "samples": 4,
        "concurrency": 4,
        "wall_sec": round(dt_arcs, 3),
        "output_fps": round(60.0 / dt_arcs, 3),
        "subframe_fps": round(240.0 / dt_arcs, 3),
        "size_bytes": p_arcs.stat().st_size,
    }

    print("\n=== 5. Generating Side-by-Side Zoomed Comparison PNG ===")
    cmp_png = OUT_DIR / "motion_blur_compare.png"
    cmp_info = build_comparison_png(cmp_png)
    results["comparison_png"] = cmp_info
    print(f"  Wrote {cmp_png} ({cmp_info['width']}x{cmp_info['height']}), stats={cmp_info['rows']}")

    summary_path = OUT_DIR / "benchmark_results.json"
    summary_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nALL BENCHMARKS & VISUAL PROOFS COMPLETE -> {summary_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
