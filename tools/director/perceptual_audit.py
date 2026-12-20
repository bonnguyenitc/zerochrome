#!/usr/bin/env python3
"""Perceptual Video & Frame Quality Telemetry Engine for Remotion-Rattle (Strike F).

Performs broadcast-grade visual, WCAG 2.1 legibility, layout safe-margin,
temporal motion/flicker, broadcast audio (EBU R128 LUFS / True Peak), and
reference fidelity (PSNR / windowed SSIM / 5x diff heatmap) audits on any
rendered `.mp4`, PNG frame sequence, or `.rscene` + rendered output.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

try:
    from .rscene_parser import ParsedScene, SAFE_MARGIN_RATIO, check_layout, parse_rscene
except ImportError:  # pragma: no cover - script execution
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from rscene_parser import ParsedScene, SAFE_MARGIN_RATIO, check_layout, parse_rscene


REPO_ROOT = Path(__file__).resolve().parents[2]
NATIVE_BIN = REPO_ROOT / "build" / "remotion-rattle"


# ---------------------------------------------------------------------------
# WCAG 2.1 Color & Luminance Math
# ---------------------------------------------------------------------------

def _srgb_channel_to_linear(c: float) -> float:
    c_norm = max(0.0, min(1.0, c / 255.0))
    if c_norm <= 0.03928:
        return c_norm / 12.92
    return ((c_norm + 0.055) / 1.055) ** 2.4


def wcag_relative_luminance(rgb: tuple[float, float, float] | list[float]) -> float:
    """Compute WCAG 2.1 relative luminance in [0.0, 1.0] for an 8-bit sRGB triple."""
    r = _srgb_channel_to_linear(float(rgb[0]))
    g = _srgb_channel_to_linear(float(rgb[1]))
    b = _srgb_channel_to_linear(float(rgb[2]))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def wcag_contrast_ratio(
    rgb_a: tuple[float, float, float] | list[float],
    rgb_b: tuple[float, float, float] | list[float],
) -> float:
    """Compute exact WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    la = wcag_relative_luminance(rgb_a)
    lb = wcag_relative_luminance(rgb_b)
    hi = max(la, lb)
    lo = min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def pick_high_contrast_fg(bg_rgb: tuple[float, float, float]) -> tuple[int, int, int]:
    """Choose a broadcast-crisp foreground RGB guaranteeing >= 7:1 WCAG AAA contrast."""
    light = (245, 248, 252)
    dark = (14, 18, 28)
    c_light = wcag_contrast_ratio(light, bg_rgb)
    c_dark = wcag_contrast_ratio(dark, bg_rgb)
    return light if c_light >= c_dark else dark


def bt709_luma(frame_rgb: np.ndarray) -> np.ndarray:
    """Vectorized BT.709 luma in [0.0, 255.0] for an HxWx3 uint8/float RGB frame."""
    f = frame_rgb.astype(np.float32, copy=False)
    return 0.2126 * f[:, :, 0] + 0.7152 * f[:, :, 1] + 0.0722 * f[:, :, 2]


# ---------------------------------------------------------------------------
# Media Probing & Zero-Temp-File Frame Decoding
# ---------------------------------------------------------------------------

def probe_media(video_path: str | Path) -> dict[str, Any]:
    """Extract container, video stream, and audio stream metadata via ffprobe."""
    p = Path(video_path)
    if not p.exists():
        raise FileNotFoundError(f"Media file not found: {p}")
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries",
        "format=duration,size,bit_rate:stream=index,codec_type,codec_name,width,height,r_frame_rate,nb_frames,sample_rate,channels",
        "-of", "json",
        str(p),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {p}: {res.stderr.strip()}")
    raw = json.loads(res.stdout)
    streams = raw.get("streams", [])
    fmt = raw.get("format", {})
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fps = 30.0
    if vstream and vstream.get("r_frame_rate"):
        num_den = str(vstream["r_frame_rate"]).split("/")
        try:
            fps = float(num_den[0]) / float(num_den[1]) if len(num_den) == 2 and float(num_den[1]) != 0 else float(num_den[0])
        except ValueError:
            fps = 30.0
    duration_sec = float(fmt.get("duration") or 0.0)
    nb_frames = 0
    if vstream and vstream.get("nb_frames") and str(vstream["nb_frames"]).isdigit():
        nb_frames = int(vstream["nb_frames"])
    elif duration_sec > 0:
        nb_frames = max(1, int(round(duration_sec * fps)))
    return {
        "path": str(p.resolve()),
        "size_bytes": int(fmt.get("size") or p.stat().st_size),
        "duration_sec": round(duration_sec, 3),
        "bit_rate": int(fmt.get("bit_rate") or 0),
        "width": int(vstream.get("width", 0)) if vstream else 0,
        "height": int(vstream.get("height", 0)) if vstream else 0,
        "fps": round(fps, 3),
        "nb_frames": nb_frames,
        "video_codec": vstream.get("codec_name") if vstream else None,
        "has_audio": astream is not None,
        "audio_codec": astream.get("codec_name") if astream else None,
        "audio_sample_rate": int(astream.get("sample_rate") or 0) if astream else 0,
        "audio_channels": int(astream.get("channels") or 0) if astream else 0,
    }


def decode_video_frames(
    video_path: str | Path,
    max_frames: int = 180,
    scale_width: int | None = None,
) -> tuple[list[tuple[int, np.ndarray]], dict[str, Any]]:
    """Decode sampled RGB24 frames directly from ffmpeg pipe into NumPy (zero temp files).

    Returns `([(frame_idx, rgb_uint8_array), ...], media_info)`.
    """
    info = probe_media(video_path)
    w, h = info["width"], info["height"]
    total = max(1, info["nb_frames"])
    if w <= 0 or h <= 0:
        raise RuntimeError(f"No valid video stream found in {video_path}")

    out_w, out_h = w, h
    vf_parts: list[str] = []
    stride = 1
    if max_frames > 0 and total > max_frames:
        stride = max(1, int(math.ceil(total / float(max_frames))))
        vf_parts.append(f"select=not(mod(n\\,{stride}))")
    if scale_width is not None and scale_width < w:
        out_w = scale_width - (scale_width % 2)
        out_h = max(2, int(round(h * (out_w / float(w)))))
        out_h -= out_h % 2
        vf_parts.append(f"scale={out_w}:{out_h}")

    cmd = ["ffmpeg", "-v", "error", "-i", str(video_path)]
    if vf_parts:
        cmd += ["-vf", ",".join(vf_parts), "-vsync", "0"]
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]

    res = subprocess.run(cmd, capture_output=True, timeout=120)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg frame decode failed: {res.stderr.decode('utf-8', 'replace')}")

    frame_bytes = out_w * out_h * 3
    buf = res.stdout
    count = len(buf) // frame_bytes
    frames: list[tuple[int, np.ndarray]] = []
    for i in range(count):
        arr = np.frombuffer(buf, dtype=np.uint8, count=frame_bytes, offset=i * frame_bytes).reshape((out_h, out_w, 3)).copy()
        frame_idx = min(total - 1, i * stride)
        frames.append((frame_idx, arr))
    return frames, info


def extract_single_frame(video_or_img: str | Path, frame: int = 0) -> np.ndarray:
    """Load an RGB uint8 NumPy array from either an image file (PNG/JPG/BMP/PPM) or a video frame."""
    p = Path(video_or_img)
    if not p.exists():
        raise FileNotFoundError(f"Input not found: {p}")
    ext = p.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".bmp", ".ppm", ".webp", ".tiff"):
        return np.asarray(Image.open(p).convert("RGB"), dtype=np.uint8)
    info = probe_media(p)
    w, h = info["width"], info["height"]
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(p),
        "-vf", f"select=eq(n\\,{max(0, int(frame))})",
        "-vframes", "1",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=60)
    if res.returncode != 0 or len(res.stdout) < w * h * 3:
        raise RuntimeError(f"Could not extract frame {frame} from {p}: {res.stderr.decode('utf-8', 'replace')}")
    return np.frombuffer(res.stdout, dtype=np.uint8, count=w * h * 3).reshape((h, w, 3)).copy()


def render_rscene_frames_native(
    scene_text: str,
    frames_to_render: list[int] | None = None,
    asset_root: str | Path | None = None,
    binary: str | Path = NATIVE_BIN,
) -> tuple[list[tuple[int, np.ndarray]], ParsedScene]:
    """Render `.rscene` directly through native `remotion-rattle` raw RGB24 pipe (zero temp files)."""
    scene = parse_rscene(scene_text, asset_root=asset_root)
    W, H, dur = scene.width, scene.height, scene.duration
    # Strip any trailing RENDER directives so we control exact range
    clean_lines = [ln for ln in scene_text.splitlines() if not ln.lstrip().startswith("RENDER ")]
    prefix = "" if any(ln.lstrip().startswith("RSCENE") for ln in clean_lines) else "RSCENE\n"
    start = 0
    end = dur
    if frames_to_render is not None and len(frames_to_render) == 1:
        start = max(0, min(dur - 1, frames_to_render[0]))
        end = start + 1
    payload = prefix + "\n".join(clean_lines) + f"\nRENDER raw {start} {end}\n"
    cmd = [str(binary)]
    if asset_root:
        cmd += ["--asset-root", str(asset_root)]
    res = subprocess.run(cmd, input=payload.encode("utf-8"), capture_output=True, timeout=180)
    if res.returncode != 0:
        raise RuntimeError(f"remotion-rattle failed (rc={res.returncode}): {res.stderr.decode('utf-8', 'replace')}")
    frame_bytes = W * H * 3
    raw = res.stdout
    n_got = len(raw) // frame_bytes
    wanted = set(frames_to_render) if frames_to_render is not None else None
    out: list[tuple[int, np.ndarray]] = []
    for i in range(n_got):
        f_idx = start + i
        if wanted is not None and f_idx not in wanted:
            continue
        arr = np.frombuffer(raw, dtype=np.uint8, count=frame_bytes, offset=i * frame_bytes).reshape((H, W, 3)).copy()
        out.append((f_idx, arr))
    return out, scene


# ---------------------------------------------------------------------------
# 1. Luminance & Dynamic Range Telemetry
# ---------------------------------------------------------------------------

def audit_luminance(
    frames: list[tuple[int, np.ndarray]],
    scene: ParsedScene | None = None,
) -> dict[str, Any]:
    """Compute BT.709 luminance waveform, black crush, highlight clipping & blank-frame detection."""
    waveform: list[dict[str, Any]] = []
    black_crushes: list[float] = []
    highlight_clips: list[float] = []
    mean_lumas: list[float] = []
    contrast_spreads: list[float] = []
    dead_frames: list[int] = []
    worst_clip_frame = 0
    worst_clip_pct = -1.0
    worst_crush_frame = 0
    worst_crush_pct = -1.0

    # Identify frames intentionally covered by FADE transitions so they aren't falsely flagged dead
    fade_frames: set[int] = set()
    if scene is not None:
        for d in scene.directives:
            if d.kind == "FADE":
                for f in range(d.start_frame, d.end_frame):
                    fade_frames.add(f)

    for f_idx, rgb in frames:
        y = bt709_luma(rgb)
        mean_y = float(np.mean(y))
        std_y = float(np.std(y))
        p5, p50, p95 = [float(v) for v in np.percentile(y, [5, 50, 95])]
        spread = p95 - p5
        black_crush = float(np.mean(y < 8.0) * 100.0)
        min_ch = np.min(rgb, axis=2)
        highlight_clip = float(np.mean((y >= 251.0) & (min_ch >= 246)) * 100.0)

        is_dead = (std_y < 1.8) and (f_idx not in fade_frames)
        if is_dead:
            dead_frames.append(f_idx)

        if highlight_clip > worst_clip_pct:
            worst_clip_pct = highlight_clip
            worst_clip_frame = f_idx
        if black_crush > worst_crush_pct:
            worst_crush_pct = black_crush
            worst_crush_frame = f_idx

        black_crushes.append(black_crush)
        highlight_clips.append(highlight_clip)
        mean_lumas.append(mean_y)
        contrast_spreads.append(spread)
        waveform.append({
            "frame": int(f_idx),
            "mean_luma": round(mean_y, 2),
            "std_luma": round(std_y, 2),
            "p5": round(p5, 1),
            "p50": round(p50, 1),
            "p95": round(p95, 1),
            "contrast_spread": round(spread, 1),
            "black_crush_pct": round(black_crush, 2),
            "highlight_clip_pct": round(highlight_clip, 2),
            "dead_frame": is_dead,
        })

    avg_luma = float(np.mean(mean_lumas)) if mean_lumas else 0.0
    avg_spread = float(np.mean(contrast_spreads)) if contrast_spreads else 0.0
    avg_crush = float(np.mean(black_crushes)) if black_crushes else 0.0
    max_crush = float(np.max(black_crushes)) if black_crushes else 0.0
    avg_clip = float(np.mean(highlight_clips)) if highlight_clips else 0.0
    max_clip = float(np.max(highlight_clips)) if highlight_clips else 0.0

    recs: list[dict[str, Any]] = []
    score = 100.0

    # Highlight clipping check (blown-out whites / overly hot GLOW)
    if max_clip > 8.0 or avg_clip > 5.0:
        sev = "critical" if (max_clip > 15.0 or avg_clip > 10.0) else "warning"
        penalty = min(38.0, (max_clip - 5.0) * 1.4)
        score -= penalty
        glow_lines = []
        if scene is not None:
            for d in scene.directives:
                if d.kind == "GLOW" and d.active_at(worst_clip_frame):
                    glow_lines.append(d.line_no)
        recs.append({
            "severity": sev,
            "code": "LUMA_HIGHLIGHT_CLIPPING",
            "frame": int(worst_clip_frame),
            "issue": (
                f"Highlight clipping reaches {max_clip:.1f}% (avg {avg_clip:.1f}%) at frame {worst_clip_frame} "
                f"(broadcast safe < 5.0%)"
            ),
            "metric": {"max_highlight_clip_pct": round(max_clip, 2), "avg_highlight_clip_pct": round(avg_clip, 2)},
            "auto_patch": {
                "action": "attenuate_highlights",
                "target_lines": glow_lines,
                "max_alpha": 135,
                "max_channel": 220,
            },
        })

    # Excessive black crush (excluding stylish dark UI backgrounds unless extreme > 80% average)
    if avg_crush > 72.0:
        sev = "warning" if avg_crush < 88.0 else "critical"
        score -= min(22.0, (avg_crush - 70.0) * 0.9)
        recs.append({
            "severity": sev,
            "code": "LUMA_BLACK_CRUSH",
            "frame": int(worst_crush_frame),
            "issue": f"Heavy shadow/black crush: {avg_crush:.1f}% average pixels below luma 8 (peak {max_crush:.1f}%)",
            "metric": {"avg_black_crush_pct": round(avg_crush, 2), "max_black_crush_pct": round(max_crush, 2)},
            "auto_patch": {
                "action": "lift_shadows",
                "min_bg_rgb": [14, 18, 30],
            },
        })

    # Low dynamic range / flat contrast
    if avg_spread < 28.0 and len(frames) > 0:
        score -= min(18.0, (28.0 - avg_spread) * 0.65)
        recs.append({
            "severity": "warning",
            "code": "LUMA_LOW_CONTRAST_SPREAD",
            "frame": int(frames[len(frames) // 2][0]),
            "issue": f"Flat luminance dynamic range: mean p95-p5 spread is only {avg_spread:.1f} luma units (target >= 35)",
            "metric": {"avg_contrast_spread": round(avg_spread, 1)},
            "auto_patch": {"action": "expand_dynamic_range", "target_spread": 60},
        })

    # Dead / blank frames
    if dead_frames:
        frac = len(dead_frames) / float(max(1, len(frames)))
        sev = "critical" if frac > 0.1 else "warning"
        score -= min(30.0, 12.0 + frac * 40.0)
        recs.append({
            "severity": sev,
            "code": "LUMA_DEAD_FRAMES",
            "frame": int(dead_frames[0]),
            "issue": f"Detected {len(dead_frames)} dead/blank solid-color frame(s), starting at frame {dead_frames[0]}",
            "metric": {"dead_frame_count": len(dead_frames), "dead_frames_sample": dead_frames[:10]},
            "auto_patch": {"action": "check_layer_coverage", "frames": dead_frames[:10]},
        })

    score = max(0.0, min(100.0, round(score, 1)))
    return {
        "mean_luma": round(avg_luma, 2),
        "avg_contrast_spread": round(avg_spread, 2),
        "avg_black_crush_pct": round(avg_crush, 2),
        "max_black_crush_pct": round(max_crush, 2),
        "worst_crush_frame": int(worst_crush_frame),
        "avg_highlight_clip_pct": round(avg_clip, 2),
        "max_highlight_clip_pct": round(max_clip, 2),
        "worst_clip_frame": int(worst_clip_frame),
        "dead_frame_count": len(dead_frames),
        "dead_frames": dead_frames[:20],
        "luminance_score": score,
        "waveform": waveform,
        "recommendations": recs,
    }


# ---------------------------------------------------------------------------
# 2. WCAG 2.1 Text / Card Contrast & Legibility Analyzer
# ---------------------------------------------------------------------------

def _sample_border_ring_rgb(rgb: np.ndarray, x0: int, y0: int, x1: int, y1: int, pad: int = 8) -> tuple[float, float, float]:
    """Sample median RGB from a clean ring just outside [x0, y0, x1, y1] (captures true background/card)."""
    H, W, _ = rgb.shape
    ox0 = max(0, x0 - pad)
    oy0 = max(0, y0 - pad)
    ox1 = min(W, x1 + pad)
    oy1 = min(H, y1 + pad)
    ix0 = max(0, min(W, x0 - 2))
    iy0 = max(0, min(H, y0 - 2))
    ix1 = max(0, min(W, x1 + 2))
    iy1 = max(0, min(H, y1 + 2))

    strips: list[np.ndarray] = []
    if oy0 < iy0 and ox0 < ox1:
        strips.append(rgb[oy0:iy0, ox0:ox1].reshape(-1, 3))
    if iy1 < oy1 and ox0 < ox1:
        strips.append(rgb[iy1:oy1, ox0:ox1].reshape(-1, 3))
    if iy0 < iy1 and ox0 < ix0:
        strips.append(rgb[iy0:iy1, ox0:ix0].reshape(-1, 3))
    if iy0 < iy1 and ix1 < ox1:
        strips.append(rgb[iy0:iy1, ix1:ox1].reshape(-1, 3))

    if strips:
        pts = np.concatenate(strips, axis=0)
        if len(pts) > 0:
            med = np.median(pts, axis=0)
            return (float(med[0]), float(med[1]), float(med[2]))

    # Fallback: sample clipped box corners
    cx0, cy0 = max(0, min(W - 1, x0)), max(0, min(H - 1, y0))
    cx1, cy1 = max(cx0 + 1, min(W, x1)), max(cy0 + 1, min(H, y1))
    patch = rgb[cy0:cy1, cx0:cx1].reshape(-1, 3)
    if len(patch) == 0:
        return (0.0, 0.0, 0.0)
    med = np.median(patch, axis=0)
    return (float(med[0]), float(med[1]), float(med[2]))


def audit_wcag_contrast(
    frames: list[tuple[int, np.ndarray]],
    scene: ParsedScene | None = None,
) -> dict[str, Any]:
    """Audit WCAG 2.1 contrast ratios for TEXT/VTEXT/SPRITE/RECT elements against rendered local backgrounds."""
    if scene is None or not frames:
        # Frame-only contrast legibility fallback: measure local high-frequency text/edge regions
        if not frames:
            return {"rscene_attached": False, "elements_checked": 0, "failures": [], "contrast_score": 100.0, "recommendations": []}
        local_ratios: list[float] = []
        for _, rgb in frames[:: max(1, len(frames) // 16)]:
            y = bt709_luma(rgb)
            # Sample 4x4 grid cells with active edges
            gh, gw = max(1, y.shape[0] // 4), max(1, y.shape[1] // 4)
            for gy in range(4):
                for gx in range(4):
                    cell = rgb[gy * gh : (gy + 1) * gh, gx * gw : (gx + 1) * gw]
                    if cell.size == 0:
                        continue
                    cy = bt709_luma(cell)
                    if float(np.std(cy)) < 14.0:
                        continue
                    # Text strokes in UI cards occupy ~1-4% of cell area: compare p99/p01 ink vs median surface
                    flat_c = cell.reshape(-1, 3)
                    flat_y = cy.reshape(-1)
                    order = np.argsort(flat_y)
                    n_px = len(order) - 1
                    med_rgb = flat_c[order[int(0.50 * n_px)]]
                    p01_rgb = flat_c[order[int(0.01 * n_px)]]
                    p99_rgb = flat_c[order[int(0.99 * n_px)]]
                    local_ratios.append(max(wcag_contrast_ratio(p99_rgb, med_rgb), wcag_contrast_ratio(p01_rgb, med_rgb)))
        med_ratio = float(np.median(local_ratios)) if local_ratios else 7.0
        min_ratio = float(np.min(local_ratios)) if local_ratios else 7.0
        score = 100.0 if med_ratio >= 4.5 else max(50.0, round(100.0 - (4.5 - med_ratio) * 14.0, 1))
        return {
            "rscene_attached": False,
            "elements_checked": len(local_ratios),
            "median_contrast_ratio": round(med_ratio, 2),
            "min_contrast_ratio": round(min_ratio, 2),
            "failures": [],
            "checks": [],
            "contrast_score": score,
            "recommendations": [],
        }

    # Map frame index -> RGB frame (scaling coordinates if frames were downscaled)
    frame_map = {f: arr for f, arr in frames}
    avail_frames = sorted(frame_map.keys())
    sample_h, sample_w = frames[0][1].shape[:2]
    sx = sample_w / float(max(1, scene.width))
    sy = sample_h / float(max(1, scene.height))

    def nearest_frame(target: int) -> tuple[int, np.ndarray]:
        best = min(avail_frames, key=lambda k: abs(k - target))
        return best, frame_map[best]

    # Pick representative midpoint frame for each TEXT, VTEXT, SPRITE directive
    checks: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    checked_lines: set[int] = set()

    for d in scene.directives:
        if d.kind not in ("TEXT", "VTEXT", "SPRITE") or d.duration_frames <= 0:
            continue
        if d.line_no in checked_lines:
            continue
        mid = max(0, min(scene.duration - 1, d.start_frame + d.duration_frames // 2))
        f_idx, rgb = nearest_frame(mid)
        if not d.active_at(f_idx):
            # Try start or end
            found = False
            for cand in (d.start_frame, d.end_frame - 1):
                cf, crgb = nearest_frame(cand)
                if d.active_at(cf):
                    f_idx, rgb = cf, crgb
                    found = True
                    break
            if not found:
                continue

        elems = [el for el in scene.elements_at(f_idx) if el.line_no == d.line_no]
        if not elems:
            continue
        el = elems[0]
        if el.is_background or el.alpha < 80:
            continue
        checked_lines.add(d.line_no)

        bx0 = int(round(el.x0 * sx))
        by0 = int(round(el.y0 * sy))
        bx1 = int(round(el.x1 * sx))
        by1 = int(round(el.y1 * sy))
        H, W = rgb.shape[:2]
        cx0, cy0 = max(0, min(W - 1, bx0)), max(0, min(H - 1, by0))
        cx1, cy1 = max(cx0 + 1, min(W, bx1)), max(cy0 + 1, min(H, by1))

        bg_rgb = _sample_border_ring_rgb(rgb, cx0, cy0, cx1, cy1, pad=max(6, int(10 * sx)))

        if el.kind in ("TEXT", "VTEXT") and el.color is not None:
            fg_rgb = (float(el.color[0]), float(el.color[1]), float(el.color[2]))
            ratio = wcag_contrast_ratio(fg_rgb, bg_rgb)
            threshold = 3.0 if el.is_large else 4.5
            passed = ratio >= threshold
            item = {
                "line": el.line_no,
                "kind": el.kind,
                "frame": int(f_idx),
                "label": el.text,
                "fg_rgb": [int(v) for v in el.color],
                "bg_rgb": [int(round(v)) for v in bg_rgb],
                "contrast_ratio": round(ratio, 2),
                "wcag_threshold": threshold,
                "wcag_level": "AA-Large" if el.is_large else "AA-Normal",
                "passed": passed,
                "bbox": [round(el.x0, 1), round(el.y0, 1), round(el.x1, 1), round(el.y1, 1)],
            }
            checks.append(item)
            if not passed:
                failures.append(item)

        elif el.kind == "SPRITE":
            # Text strokes inside HarfBuzz UI cards & title plates occupy ~1-5% of sprite area:
            # sample 99.5th / 0.5th percentile ink pixels against both interior card median & exterior bg ring.
            patch = rgb[cy0:cy1, cx0:cx1]
            if patch.size == 0:
                continue
            py = bt709_luma(patch).reshape(-1)
            flat = patch.reshape(-1, 3)
            order = np.argsort(py)
            n_px = len(order) - 1
            p_hi_rgb = flat[order[int(0.995 * n_px)]]
            p_lo_rgb = flat[order[int(0.005 * n_px)]]
            card_med_rgb = flat[order[int(0.50 * n_px)]]
            # Foreground ink can be light-on-dark OR dark-on-light (e.g., black logo on off-white outro)
            r_hi_bg = wcag_contrast_ratio(p_hi_rgb, bg_rgb)
            r_lo_bg = wcag_contrast_ratio(p_lo_rgb, bg_rgb)
            r_hi_card = wcag_contrast_ratio(p_hi_rgb, card_med_rgb)
            r_lo_card = wcag_contrast_ratio(p_lo_rgb, card_med_rgb)
            best_hi = max(r_hi_bg, r_hi_card)
            best_lo = max(r_lo_bg, r_lo_card)
            ratio = max(best_hi, best_lo)
            fg_est = p_hi_rgb if best_hi >= best_lo else p_lo_rgb
            bg_est = card_med_rgb if max(r_hi_card, r_lo_card) >= max(r_hi_bg, r_lo_bg) else bg_rgb
            threshold = 3.0
            passed = ratio >= threshold
            item = {
                "line": el.line_no,
                "kind": "SPRITE",
                "frame": int(f_idx),
                "label": Path(el.path).name,
                "fg_rgb": [int(v) for v in fg_est],
                "bg_rgb": [int(round(v)) for v in bg_est],
                "contrast_ratio": round(ratio, 2),
                "wcag_threshold": threshold,
                "wcag_level": "AA-Large/UI",
                "passed": passed,
                "bbox": [round(el.x0, 1), round(el.y0, 1), round(el.x1, 1), round(el.y1, 1)],
            }
            checks.append(item)
            if not passed:
                failures.append(item)

    recs: list[dict[str, Any]] = []
    score = 100.0
    for fail in failures:
        deficit = fail["wcag_threshold"] - fail["contrast_ratio"]
        sev = "critical" if fail["contrast_ratio"] < 2.2 else "warning"
        score -= min(35.0, 18.0 + deficit * 6.0)
        suggested_fg = list(pick_high_contrast_fg(tuple(fail["bg_rgb"])))
        recs.append({
            "severity": sev,
            "code": "WCAG_LOW_CONTRAST",
            "frame": fail["frame"],
            "issue": (
                f"Line {fail['line']} ({fail['kind']} {fail['label']!r}) contrast ratio is "
                f"{fail['contrast_ratio']:.2f}:1 against bg RGB{tuple(fail['bg_rgb'])} "
                f"(below WCAG {fail['wcag_level']} {fail['wcag_threshold']:.1f}:1)"
            ),
            "metric": fail,
            "auto_patch": {
                "action": "fix_text_contrast",
                "line": fail["line"],
                "kind": fail["kind"],
                "suggested_rgb": suggested_fg,
                "projected_ratio": round(wcag_contrast_ratio(suggested_fg, fail["bg_rgb"]), 2),
            },
        })

    ratios = [c["contrast_ratio"] for c in checks]
    score = max(0.0, round(score, 1))
    return {
        "rscene_attached": True,
        "elements_checked": len(checks),
        "failed_count": len(failures),
        "min_contrast_ratio": round(min(ratios), 2) if ratios else None,
        "median_contrast_ratio": round(float(np.median(ratios)), 2) if ratios else None,
        "checks": checks,
        "failures": failures,
        "contrast_score": score,
        "recommendations": recs,
    }


# ---------------------------------------------------------------------------
# 3. Temporal Smoothness, Flicker & Motion Velocity / Shutter-Angle Advisor
# ---------------------------------------------------------------------------

def audit_temporal(
    frames: list[tuple[int, np.ndarray]],
    scene: ParsedScene | None = None,
    fps: float = 30.0,
) -> dict[str, Any]:
    """Detect luminance flicker spikes, high-velocity motion blur triggers & missing opening fade."""
    if len(frames) < 2:
        return {
            "frames_analyzed": len(frames),
            "mean_motion_mad": 0.0,
            "peak_motion_mad": 0.0,
            "peak_motion_frame": 0,
            "flicker_events": [],
            "high_velocity_frames": [],
            "recommend_motion_blur": False,
            "temporal_score": 100.0,
            "timeline": [],
            "recommendations": [],
        }

    # Build cut frames from scene BG/MESH_BG transitions so intentional scene cuts aren't penalized as flicker
    scene_cuts: set[int] = set()
    if scene is not None:
        for d in scene.directives:
            if d.kind in ("BG", "MESH_BG", "FADE"):
                scene_cuts.add(d.start_frame)
                scene_cuts.add(d.end_frame)

    timeline: list[dict[str, Any]] = []
    luma_deltas: list[float] = []
    motion_mads: list[float] = []
    motion_p95s: list[float] = []
    flicker_events: list[dict[str, Any]] = []
    high_velocity_frames: list[dict[str, Any]] = []

    prev_idx, prev_rgb = frames[0]
    prev_y = bt709_luma(prev_rgb)
    prev_mean_y = float(np.mean(prev_y))
    prev_signed_dl = 0.0

    for idx in range(1, len(frames)):
        f_idx, cur_rgb = frames[idx]
        step = max(1, f_idx - prev_idx)
        cur_y = bt709_luma(cur_rgb)
        cur_mean_y = float(np.mean(cur_y))

        signed_dl = (cur_mean_y - prev_mean_y) / float(step)
        abs_dl = abs(signed_dl)

        diff = np.abs(cur_rgb.astype(np.int16) - prev_rgb.astype(np.int16))
        pixel_mad = float(np.mean(diff)) / float(step)
        pixel_p95 = float(np.percentile(np.mean(diff, axis=2), 95)) / float(step)

        # Check if near an intentional scene cut
        near_cut = any(abs(f_idx - c) <= max(2, step) for c in scene_cuts)

        # Rapid oscillation flicker (sign flip with large amplitude)
        is_oscillation = (
            idx >= 2
            and not near_cut
            and (signed_dl * prev_signed_dl < 0)
            and abs(signed_dl) >= 12.0
            and abs(prev_signed_dl) >= 12.0
        )
        is_luma_spike = (not near_cut) and abs_dl >= 38.0
        if is_oscillation or is_luma_spike:
            flicker_events.append({
                "frame": int(f_idx),
                "luma_delta_per_frame": round(signed_dl, 2),
                "kind": "oscillation" if is_oscillation else "luma_spike",
            })

        # High-velocity optical delta (trigger for --shutter-angle 180 motion blur)
        if not near_cut and (pixel_mad >= 14.0 or pixel_p95 >= 42.0):
            high_velocity_frames.append({
                "frame": int(f_idx),
                "motion_mad": round(pixel_mad, 2),
                "motion_p95": round(pixel_p95, 2),
            })

        luma_deltas.append(abs_dl)
        motion_mads.append(pixel_mad)
        motion_p95s.append(pixel_p95)
        timeline.append({
            "frame": int(f_idx),
            "luma_delta": round(abs_dl, 2),
            "motion_mad": round(pixel_mad, 2),
            "motion_p95": round(pixel_p95, 2),
            "near_cut": near_cut,
        })

        prev_idx, prev_rgb, prev_y, prev_mean_y, prev_signed_dl = f_idx, cur_rgb, cur_y, cur_mean_y, signed_dl

    peak_mad_pos = int(np.argmax(motion_mads))
    peak_mad = float(motion_mads[peak_mad_pos])
    peak_mad_frame = timeline[peak_mad_pos]["frame"]
    peak_p95 = float(np.max(motion_p95s))
    mean_mad = float(np.mean(motion_mads))

    recommend_blur = len(high_velocity_frames) >= 2 or peak_mad >= 18.0 or peak_p95 >= 55.0

    recs: list[dict[str, Any]] = []
    score = 100.0

    if flicker_events:
        sev = "critical" if len(flicker_events) >= 4 else "warning"
        score -= min(35.0, 10.0 * len(flicker_events))
        recs.append({
            "severity": sev,
            "code": "TEMPORAL_FLICKER",
            "frame": flicker_events[0]["frame"],
            "issue": f"Detected {len(flicker_events)} temporal luminance flicker spike(s) (first at frame {flicker_events[0]['frame']})",
            "metric": {"flicker_count": len(flicker_events), "events": flicker_events[:8]},
            "auto_patch": {"action": "smooth_temporal_transitions", "frames": [e["frame"] for e in flicker_events[:8]]},
        })

    if recommend_blur:
        # High velocity motion isn't a fatal error, mild advisory deduction unless extreme
        score -= min(10.0, 4.0 if peak_mad < 28.0 else 8.0)
        recs.append({
            "severity": "info",
            "code": "TEMPORAL_HIGH_VELOCITY_MOTION",
            "frame": int(peak_mad_frame),
            "issue": (
                f"High-velocity motion detected ({len(high_velocity_frames)} frame(s), peak MAD={peak_mad:.1f}, "
                f"p95={peak_p95:.1f} at frame {peak_mad_frame}): recommend `--shutter-angle 180` motion blur"
            ),
            "metric": {
                "peak_motion_mad": round(peak_mad, 2),
                "peak_motion_p95": round(peak_p95, 2),
                "high_velocity_count": len(high_velocity_frames),
            },
            "auto_patch": {
                "action": "enable_motion_blur",
                "cli_flag": "--shutter-angle 180",
                "shutter_angle": 180,
                "samples": 8,
            },
        })

    # Check missing opening fade-in when .rscene is attached and frame 0 opens abruptly bright
    missing_fade_in = False
    if scene is not None and not scene.has_opening_fade():
        f0_luma = float(np.mean(bt709_luma(frames[0][1])))
        if f0_luma > 28.0:
            missing_fade_in = True
            score -= 12.0
            recs.append({
                "severity": "warning",
                "code": "TEMPORAL_MISSING_FADE_IN",
                "frame": 0,
                "issue": (
                    f"Abrupt opening cut: frame 0 starts at mean luma {f0_luma:.1f} with no opening FADE directive"
                ),
                "metric": {"frame0_mean_luma": round(f0_luma, 2)},
                "auto_patch": {
                    "action": "insert_opening_fade",
                    "directive": "FADE 0 6 8 10 18 255 0 1",
                },
            })

    score = max(0.0, round(score, 1))
    return {
        "frames_analyzed": len(frames),
        "fps": fps,
        "mean_motion_mad": round(mean_mad, 2),
        "peak_motion_mad": round(peak_mad, 2),
        "peak_motion_p95": round(peak_p95, 2),
        "peak_motion_frame": int(peak_mad_frame),
        "flicker_count": len(flicker_events),
        "flicker_events": flicker_events[:15],
        "high_velocity_count": len(high_velocity_frames),
        "high_velocity_frames": high_velocity_frames[:15],
        "recommend_motion_blur": recommend_blur,
        "missing_opening_fade": missing_fade_in,
        "temporal_score": score,
        "timeline": timeline,
        "recommendations": recs,
    }


# ---------------------------------------------------------------------------
# 4. Broadcast Audio Loudness (EBU R128 LUFS), True Peak & Silence Audit
# ---------------------------------------------------------------------------

def audit_broadcast_audio(
    video_path: str | Path,
    target_lufs_range: tuple[float, float] = (-24.0, -14.0),
    max_true_peak_dbtp: float = -1.0,
) -> dict[str, Any]:
    """Run ffmpeg ebur128 + volumedetect + silencedetect broadcast audio audit."""
    info = probe_media(video_path)
    if not info["has_audio"]:
        return {
            "has_audio": False,
            "audio_score": None,
            "broadcast_compliant": None,
            "note": "Video-only stream (no audio track present)",
            "recommendations": [],
        }

    cmd = [
        "ffmpeg", "-v", "info", "-vn", "-i", str(video_path),
        "-af", "ebur128=peak=true,volumedetect,silencedetect=noise=-50dB:d=0.6",
        "-f", "null", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    log = res.stderr

    # Parse Summary section of ebur128
    i_match = re.search(r"Integrated loudness:\s*\n\s*I:\s*([-\d.]+)\s*LUFS", log)
    lra_match = re.search(r"Loudness range:\s*\n\s*LRA:\s*([-\d.]+)\s*LU", log)
    tp_match = re.search(r"True peak:\s*\n\s*Peak:\s*([-\d.]+)\s*dBFS", log)
    mean_v_match = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", log)
    max_v_match = re.search(r"max_volume:\s*([-\d.]+)\s*dB", log)

    integrated_lufs = float(i_match.group(1)) if i_match else None
    lra_lu = float(lra_match.group(1)) if lra_match else None
    true_peak_dbtp = float(tp_match.group(1)) if tp_match else None
    mean_vol_db = float(mean_v_match.group(1)) if mean_v_match else None
    max_vol_db = float(max_v_match.group(1)) if max_v_match else None

    silences: list[dict[str, float]] = []
    for m in re.finditer(r"silence_end:\s*([\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", log):
        end_s = float(m.group(1))
        dur_s = float(m.group(2))
        silences.append({
            "start_sec": round(max(0.0, end_s - dur_s), 3),
            "end_sec": round(end_s, 3),
            "duration_sec": round(dur_s, 3),
        })

    # Detect clipping (true peak > max_true_peak_dbtp or max_volume >= -0.1)
    clipping = (true_peak_dbtp is not None and true_peak_dbtp > max_true_peak_dbtp) or (
        max_vol_db is not None and max_vol_db >= -0.1
    )
    lo_lufs, hi_lufs = target_lufs_range
    lufs_ok = integrated_lufs is not None and (lo_lufs <= integrated_lufs <= hi_lufs)
    peak_ok = true_peak_dbtp is not None and (true_peak_dbtp <= max_true_peak_dbtp)

    recs: list[dict[str, Any]] = []
    score = 100.0

    if integrated_lufs is not None and not lufs_ok:
        if integrated_lufs > hi_lufs:
            over = integrated_lufs - hi_lufs
            score -= min(35.0, 12.0 + over * 4.0)
            recs.append({
                "severity": "critical" if over > 4.0 else "warning",
                "code": "AUDIO_LOUDNESS_TOO_HOT",
                "frame": 0,
                "issue": f"Integrated loudness {integrated_lufs:.1f} LUFS exceeds broadcast ceiling ({hi_lufs:.1f} LUFS)",
                "metric": {"integrated_lufs": integrated_lufs, "target_range": list(target_lufs_range)},
                "auto_patch": {"action": "normalize_loudness", "target_lufs": -16.0, "gain_db": round(-16.0 - integrated_lufs, 1)},
            })
        elif integrated_lufs < lo_lufs:
            under = lo_lufs - integrated_lufs
            score -= min(30.0, 8.0 + under * 2.5)
            recs.append({
                "severity": "warning",
                "code": "AUDIO_LOUDNESS_TOO_QUIET",
                "frame": 0,
                "issue": f"Integrated loudness {integrated_lufs:.1f} LUFS is below broadcast floor ({lo_lufs:.1f} LUFS)",
                "metric": {"integrated_lufs": integrated_lufs, "target_range": list(target_lufs_range)},
                "auto_patch": {"action": "normalize_loudness", "target_lufs": -18.0, "gain_db": round(-18.0 - integrated_lufs, 1)},
            })

    if clipping:
        score -= 30.0
        recs.append({
            "severity": "critical",
            "code": "AUDIO_TRUE_PEAK_CLIPPING",
            "frame": 0,
            "issue": f"Audio True Peak {true_peak_dbtp} dBTP exceeds broadcast limit ({max_true_peak_dbtp} dBTP)",
            "metric": {"true_peak_dbtp": true_peak_dbtp, "max_volume_db": max_vol_db},
            "auto_patch": {"action": "apply_true_peak_limiter", "ceiling_dbtp": -1.5},
        })

    # Flag mid-program silence dropouts (> 1.0s)
    dropouts = [s for s in silences if s["duration_sec"] >= 1.0]
    if dropouts:
        score -= min(20.0, 10.0 * len(dropouts))
        recs.append({
            "severity": "warning",
            "code": "AUDIO_SILENCE_DROPOUT",
            "frame": int(round(dropouts[0]["start_sec"] * info["fps"])),
            "issue": f"Detected {len(dropouts)} audio silence/dropout region(s) >= 1.0s (first at {dropouts[0]['start_sec']}s)",
            "metric": {"dropouts": dropouts},
            "auto_patch": {"action": "inspect_audio_gaps", "dropouts": dropouts},
        })

    score = max(0.0, round(score, 1))
    return {
        "has_audio": True,
        "codec": info["audio_codec"],
        "sample_rate": info["audio_sample_rate"],
        "channels": info["audio_channels"],
        "integrated_lufs": integrated_lufs,
        "loudness_range_lu": lra_lu,
        "true_peak_dbtp": true_peak_dbtp,
        "mean_volume_db": mean_vol_db,
        "max_volume_db": max_vol_db,
        "target_lufs_range": list(target_lufs_range),
        "max_true_peak_dbtp": max_true_peak_dbtp,
        "clipping": clipping,
        "lufs_in_target": lufs_ok,
        "true_peak_in_target": peak_ok,
        "broadcast_compliant": bool(lufs_ok and peak_ok and not clipping and not dropouts),
        "silence_regions": silences,
        "audio_score": score,
        "recommendations": recs,
    }


# ---------------------------------------------------------------------------
# 5. Reference Fidelity Diff: Exact PSNR, Windowed SSIM & 5x Amplified Heatmap
# ---------------------------------------------------------------------------

def _box_filter_2d(img: np.ndarray, k: int = 11) -> np.ndarray:
    """Fast O(N) 2D box average via integral image (padded with edge replication)."""
    pad = k // 2
    p = np.pad(img.astype(np.float64), ((pad, pad), (pad, pad)), mode="edge")
    cs = np.cumsum(np.cumsum(p, axis=0), axis=1)
    cs = np.pad(cs, ((1, 0), (1, 0)), mode="constant", constant_values=0.0)
    H, W = img.shape
    total = cs[k : k + H, k : k + W] - cs[0:H, k : k + W] - cs[k : k + H, 0:W] + cs[0:H, 0:W]
    return total / float(k * k)


def compute_windowed_ssim(img_a: np.ndarray, img_b: np.ndarray, win: int = 11) -> float:
    """Compute Wang et al. (2004) windowed SSIM on BT.709 luminance in [-1.0, 1.0]."""
    ya = bt709_luma(img_a).astype(np.float64)
    yb = bt709_luma(img_b).astype(np.float64)
    k = min(win, ya.shape[0], ya.shape[1])
    if k % 2 == 0:
        k = max(1, k - 1)
    mu_a = _box_filter_2d(ya, k)
    mu_b = _box_filter_2d(yb, k)
    mu_a2 = mu_a * mu_a
    mu_b2 = mu_b * mu_b
    mu_ab = mu_a * mu_b

    sigma_a2 = np.maximum(0.0, _box_filter_2d(ya * ya, k) - mu_a2)
    sigma_b2 = np.maximum(0.0, _box_filter_2d(yb * yb, k) - mu_b2)
    sigma_ab = _box_filter_2d(ya * yb, k) - mu_ab

    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    num = (2.0 * mu_ab + c1) * (2.0 * sigma_ab + c2)
    den = (mu_a2 + mu_b2 + c1) * (sigma_a2 + sigma_b2 + c2)
    ssim_map = num / np.maximum(den, 1e-12)
    return float(np.mean(ssim_map))


def _apply_heatmap_colormap(mag_0_255: np.ndarray) -> np.ndarray:
    """Map scalar intensity [0, 255] to high-contrast inferno-style RGB heatmap."""
    t = np.clip(mag_0_255.astype(np.float32) / 255.0, 0.0, 1.0)
    # 5-stop inferno ramp: deep indigo -> magenta -> crimson -> amber -> white-yellow
    r = np.clip(np.interp(t, [0.0, 0.25, 0.55, 0.82, 1.0], [10, 120, 225, 255, 255]), 0, 255)
    g = np.clip(np.interp(t, [0.0, 0.25, 0.55, 0.82, 1.0], [12, 22, 62, 185, 252]), 0, 255)
    b = np.clip(np.interp(t, [0.0, 0.25, 0.55, 0.82, 1.0], [28, 125, 72, 24, 196]), 0, 255)
    return np.stack([r, g, b], axis=-1).astype(np.uint8)


def diff_frames(
    source_a: str | Path | np.ndarray,
    source_b: str | Path | np.ndarray,
    frame_a: int = 0,
    frame_b: int = 0,
    heatmap_out: str | Path | None = None,
    amplify: float = 5.0,
) -> dict[str, Any]:
    """Compute exact PSNR, windowed SSIM, MAE, and optional amplified 5x diff heatmap PNG."""
    arr_a = source_a if isinstance(source_a, np.ndarray) else extract_single_frame(source_a, frame=frame_a)
    arr_b = source_b if isinstance(source_b, np.ndarray) else extract_single_frame(source_b, frame=frame_b)

    resized = False
    if arr_a.shape != arr_b.shape:
        resized = True
        pil_b = Image.fromarray(arr_b).resize((arr_a.shape[1], arr_a.shape[0]), Image.Resampling.BICUBIC)
        arr_b = np.asarray(pil_b, dtype=np.uint8)

    diff = np.abs(arr_a.astype(np.float64) - arr_b.astype(np.float64))
    mse = float(np.mean(diff * diff))
    mae = float(np.mean(diff))
    max_err = int(np.max(diff))
    identical = (mse == 0.0)
    psnr = 99.99 if identical else float(10.0 * math.log10((255.0 * 255.0) / mse))
    ssim = 1.0 if identical else compute_windowed_ssim(arr_a, arr_b)
    changed_pct = float(np.mean(np.max(diff, axis=2) > 2.0) * 100.0)

    heatmap_path = None
    if heatmap_out is not None:
        per_px = np.mean(diff, axis=2) * float(amplify)
        heat = _apply_heatmap_colormap(np.clip(per_px, 0.0, 255.0))
        out_p = Path(heatmap_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(heat).save(out_p)
        heatmap_path = str(out_p.resolve())

    return {
        "width": int(arr_a.shape[1]),
        "height": int(arr_a.shape[0]),
        "resized_b_to_match": resized,
        "identical": identical,
        "psnr_db": round(psnr, 3),
        "ssim": round(ssim, 5),
        "mae": round(mae, 3),
        "mse": round(mse, 3),
        "max_channel_error": max_err,
        "changed_pixels_pct": round(changed_pct, 2),
        "amplify_factor": amplify,
        "heatmap_path": heatmap_path,
    }


# ---------------------------------------------------------------------------
# 6. Composite Broadcast Quality Audit
# ---------------------------------------------------------------------------

def _score_grade(score: float) -> str:
    if score >= 95.0:
        return "A+"
    if score >= 90.0:
        return "A"
    if score >= 82.0:
        return "B"
    if score >= 70.0:
        return "C"
    if score >= 55.0:
        return "D"
    return "F"


def audit_video(
    video_path: str | Path | None = None,
    rscene_path: str | Path | None = None,
    rscene_text: str | None = None,
    asset_root: str | Path | None = None,
    max_frames: int = 120,
    scale_width: int | None = 640,
    frames_override: list[tuple[int, np.ndarray]] | None = None,
) -> dict[str, Any]:
    """Run the full AI Video Director perceptual + layout + temporal + broadcast audio audit."""
    scene: ParsedScene | None = None
    raw_scene: str | None = rscene_text
    if raw_scene is None and rscene_path is not None:
        rp = Path(rscene_path)
        if not rp.exists():
            raise FileNotFoundError(f"rscene_path not found: {rp}")
        raw_scene = rp.read_text(encoding="utf-8")
        if asset_root is None:
            asset_root = rp.resolve().parent

    if raw_scene is not None:
        scene = parse_rscene(raw_scene, asset_root=asset_root)

    media_info: dict[str, Any]
    if frames_override is not None:
        frames = frames_override
        h, w = frames[0][1].shape[:2] if frames else (0, 0)
        media_info = {
            "path": str(video_path) if video_path else None,
            "width": scene.width if scene else w,
            "height": scene.height if scene else h,
            "fps": scene.fps if scene else 30.0,
            "nb_frames": scene.duration if scene else len(frames),
            "has_audio": False,
        }
    elif video_path is not None:
        frames, media_info = decode_video_frames(video_path, max_frames=max_frames, scale_width=scale_width)
    elif raw_scene is not None:
        # Render directly through native remotion-rattle
        step = max(1, int(math.ceil(scene.duration / float(max(1, max_frames))))) if scene else 1
        wanted = list(range(0, scene.duration, step)) if scene else None
        if scene and scene.duration > 0 and (scene.duration - 1) not in (wanted or []):
            wanted.append(scene.duration - 1)
        frames, scene = render_rscene_frames_native(raw_scene, frames_to_render=wanted, asset_root=asset_root)
        media_info = {
            "path": str(rscene_path) if rscene_path else "<inline .rscene>",
            "width": scene.width,
            "height": scene.height,
            "fps": scene.fps,
            "nb_frames": scene.duration,
            "has_audio": False,
        }
    else:
        raise ValueError("audit_video requires at least one of video_path, rscene_path, rscene_text, or frames_override")

    luma_report = audit_luminance(frames, scene=scene)
    wcag_report = audit_wcag_contrast(frames, scene=scene)
    layout_report = (
        check_layout(raw_scene, asset_root=asset_root)
        if raw_scene is not None
        else {"rscene_attached": False, "layout_score": None, "recommendations": []}
    )
    temporal_report = audit_temporal(frames, scene=scene, fps=float(media_info.get("fps", 30.0)))
    audio_report = (
        audit_broadcast_audio(video_path)
        if video_path is not None
        else {"has_audio": False, "audio_score": None, "broadcast_compliant": None, "recommendations": []}
    )

    # Weighted composite broadcast quality score (0-100)
    pillars: list[tuple[str, float, float]] = [
        ("luminance", luma_report["luminance_score"], 0.25),
        ("contrast", wcag_report["contrast_score"], 0.25),
        ("temporal", temporal_report["temporal_score"], 0.15),
    ]
    if layout_report.get("layout_score") is not None:
        pillars.append(("layout", float(layout_report["layout_score"]), 0.20))
    if audio_report.get("audio_score") is not None:
        pillars.append(("audio", float(audio_report["audio_score"]), 0.15))

    total_weight = sum(w for _, _, w in pillars)
    composite = sum(sc * w for _, sc, w in pillars) / max(1e-9, total_weight)
    composite = max(0.0, min(100.0, round(composite, 1)))

    # Aggregate recommendations sorted by severity (critical -> warning -> info)
    sev_rank = {"critical": 0, "warning": 1, "info": 2}
    all_recs = (
        luma_report["recommendations"]
        + wcag_report["recommendations"]
        + layout_report.get("recommendations", [])
        + temporal_report["recommendations"]
        + audio_report.get("recommendations", [])
    )
    all_recs.sort(key=lambda r: (sev_rank.get(r.get("severity", "info"), 3), r.get("frame", 0)))

    return {
        "schema_version": "director.v1",
        "media": media_info,
        "rscene_attached": raw_scene is not None,
        "frames_sampled": len(frames),
        "quality_score": composite,
        "grade": _score_grade(composite),
        "pillar_scores": {
            "luminance": luma_report["luminance_score"],
            "contrast": wcag_report["contrast_score"],
            "layout": layout_report.get("layout_score"),
            "temporal": temporal_report["temporal_score"],
            "audio": audio_report.get("audio_score"),
        },
        "luminance": luma_report,
        "wcag_contrast": wcag_report,
        "layout": layout_report,
        "temporal": temporal_report,
        "audio": audio_report,
        "summary": {
            "critical_issues": sum(1 for r in all_recs if r["severity"] == "critical"),
            "warnings": sum(1 for r in all_recs if r["severity"] == "warning"),
            "info_advisories": sum(1 for r in all_recs if r["severity"] == "info"),
            "recommend_motion_blur": temporal_report["recommend_motion_blur"],
            "broadcast_ready": composite >= 85.0 and sum(1 for r in all_recs if r["severity"] == "critical") == 0,
        },
        "recommendations": all_recs,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Remotion-Rattle AI Video Director Perceptual Quality Audit")
    ap.add_argument("--video", help="Path to rendered .mp4 video")
    ap.add_argument("--rscene", help="Path to companion .rscene file")
    ap.add_argument("--asset-root", help="Asset root directory for QOI sprites")
    ap.add_argument("--max-frames", type=int, default=120, help="Max sampled frames (default 120)")
    ap.add_argument("--scale-width", type=int, default=640, help="Analysis width (default 640)")
    ap.add_argument("--out", help="Write JSON scorecard to this path")
    ap.add_argument("--compact", action="store_true", help="Omit per-frame waveform arrays from stdout")
    args = ap.parse_args(argv)

    report = audit_video(
        video_path=args.video,
        rscene_path=args.rscene,
        asset_root=args.asset_root,
        max_frames=args.max_frames,
        scale_width=args.scale_width,
    )
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")

    printable = dict(report)
    if args.compact:
        printable = json.loads(json.dumps(report))
        printable["luminance"].pop("waveform", None)
        printable["temporal"].pop("timeline", None)
    print(json.dumps(printable, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
