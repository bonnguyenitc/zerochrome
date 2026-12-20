#!/usr/bin/env python3
"""Annotated Director Telemetry Sheet (PNG) & Interactive Studio v6 HTML Dashboard (Strike F)."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

try:
    from .perceptual_audit import extract_single_frame
    from .rscene_parser import SAFE_MARGIN_RATIO
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from perceptual_audit import extract_single_frame
    from rscene_parser import SAFE_MARGIN_RATIO


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for p in candidates:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _score_color(score: float | None) -> tuple[int, int, int]:
    if score is None:
        return (148, 163, 184)
    if score >= 90.0:
        return (52, 211, 153)  # emerald
    if score >= 78.0:
        return (56, 189, 248)  # sky
    if score >= 62.0:
        return (251, 191, 36)  # amber
    return (248, 113, 113)  # red


def _draw_dashed_rect(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int, color: tuple[int, int, int], dash: int = 6):
    for x in range(x0, x1, dash * 2):
        draw.line([x, y0, min(x1, x + dash), y0], fill=color, width=1)
        draw.line([x, y1, min(x1, x + dash), y1], fill=color, width=1)
    for y in range(y0, y1, dash * 2):
        draw.line([x0, y, x0, min(y1, y + dash)], fill=color, width=1)
        draw.line([x1, y, x1, min(y1, y + dash)], fill=color, width=1)


def _draw_waveform_plot(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    waveform: list[dict[str, Any]],
    title: str,
    f_hdr: Any,
    f_sm: Any,
):
    x0, y0, x1, y1 = box
    draw.rounded_rectangle([x0, y0, x1, y1], radius=10, fill=(16, 21, 34), outline=(42, 54, 82), width=1)
    draw.text((x0 + 14, y0 + 10), title, fill=(226, 236, 250), font=f_hdr)

    px0, py0, px1, py1 = x0 + 48, y0 + 36, x1 - 18, y1 - 24
    pw, ph = max(1, px1 - px0), max(1, py1 - py0)

    # Grid lines & broadcast guides
    for val, lbl, col in [(247, "CLIP", (248, 113, 113)), (192, "192", (44, 56, 80)), (128, "128", (44, 56, 80)), (64, "64", (44, 56, 80)), (8, "CRUSH", (129, 140, 248))]:
        yy = py1 - int(round((val / 255.0) * ph))
        draw.line([px0, yy, px1, yy], fill=col, width=1)
        draw.text((x0 + 8, yy - 6), lbl, fill=(148, 163, 184) if lbl.isdigit() else col, font=f_sm)

    if len(waveform) < 2:
        return
    n = len(waveform)

    def pt(i: int, val: float) -> tuple[int, int]:
        xx = px0 + int(round((i / float(n - 1)) * pw))
        yy = py1 - int(round((max(0.0, min(255.0, val)) / 255.0) * ph))
        return (xx, yy)

    # Shaded p5..p95 dynamic range ribbon
    p95_pts = [pt(i, w["p95"]) for i, w in enumerate(waveform)]
    p5_pts = [pt(i, w["p5"]) for i, w in enumerate(waveform)]
    poly = p95_pts + list(reversed(p5_pts))
    draw.polygon(poly, fill=(28, 52, 86))
    draw.line(p95_pts, fill=(56, 189, 248), width=2)
    draw.line(p5_pts, fill=(99, 102, 241), width=1)

    # Mean luma curve
    mean_pts = [pt(i, w["mean_luma"]) for i, w in enumerate(waveform)]
    draw.line(mean_pts, fill=(250, 204, 21), width=2)

    # Legend (right-aligned cleanly without overlapping title)
    legend = "Mean / P95 / P5" if (x1 - x0) < 620 else "— Mean Luma   — P95   — P5 Spread"
    lw = int(draw.textlength(legend, font=f_sm))
    draw.text((x1 - lw - 16, y0 + 11), legend, fill=(186, 204, 232), font=f_sm)


def _draw_motion_plot(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    timeline: list[dict[str, Any]],
    title: str,
    recommend_blur: bool,
    f_hdr: Any,
    f_sm: Any,
):
    x0, y0, x1, y1 = box
    draw.rounded_rectangle([x0, y0, x1, y1], radius=10, fill=(16, 21, 34), outline=(42, 54, 82), width=1)
    draw.text((x0 + 14, y0 + 10), title, fill=(226, 236, 250), font=f_hdr)

    badge = "SHUTTER-ANGLE 180 RECOMMENDED" if recommend_blur else "SMOOTH MOTION PROFILE"
    bcol = (251, 191, 36) if recommend_blur else (52, 211, 153)
    bw = int(draw.textlength(badge, font=f_sm)) + 16
    draw.rounded_rectangle([x1 - bw - 14, y0 + 7, x1 - 14, y0 + 27], radius=5, fill=(24, 32, 52), outline=bcol, width=1)
    draw.text((x1 - bw - 6, y0 + 10), badge, fill=bcol, font=f_sm)

    px0, py0, px1, py1 = x0 + 48, y0 + 36, x1 - 18, y1 - 24
    pw, ph = max(1, px1 - px0), max(1, py1 - py0)

    if len(timeline) < 2:
        return

    max_val = max(30.0, max(t["motion_mad"] for t in timeline) * 1.15)
    # Threshold line at MAD=14
    thr_y = py1 - int(round((14.0 / max_val) * ph))
    draw.line([px0, thr_y, px1, thr_y], fill=(251, 191, 36), width=1)
    draw.text((x0 + 6, thr_y - 6), "14 MAD", fill=(251, 191, 36), font=f_sm)

    n = len(timeline)
    pts_mad = []
    pts_luma = []
    for i, t in enumerate(timeline):
        xx = px0 + int(round((i / float(n - 1)) * pw))
        ym = py1 - int(round((min(max_val, t["motion_mad"]) / max_val) * ph))
        yl = py1 - int(round((min(max_val, t["luma_delta"]) / max_val) * ph))
        pts_mad.append((xx, ym))
        pts_luma.append((xx, yl))
        if t["motion_mad"] >= 14.0 and not t.get("near_cut"):
            draw.line([xx, py1, xx, ym], fill=(244, 63, 94), width=2)

    draw.line(pts_mad, fill=(244, 114, 182), width=2)
    draw.line(pts_luma, fill=(52, 211, 153), width=1)

    # Peak marker
    peak_i = int(np.argmax([t["motion_mad"] for t in timeline]))
    px, py = pts_mad[peak_i]
    draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(244, 63, 94), outline=(255, 255, 255), width=1)
    lbl = f"Peak f{timeline[peak_i]['frame']} ({timeline[peak_i]['motion_mad']:.1f})"
    draw.text((max(px0, min(px1 - 130, px - 40)), max(py0, py - 18)), lbl, fill=(255, 224, 232), font=f_sm)


def _draw_scorecard_panel(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    audit: dict[str, Any],
    f_big: Any,
    f_hdr: Any,
    f_sm: Any,
):
    x0, y0, x1, y1 = box
    draw.rounded_rectangle([x0, y0, x1, y1], radius=10, fill=(16, 21, 34), outline=(42, 54, 82), width=1)

    score = audit["quality_score"]
    grade = audit["grade"]
    scol = _score_color(score)

    draw.text((x0 + 16, y0 + 12), "COMPOSITE BROADCAST SCORE", fill=(148, 163, 184), font=f_sm)
    draw.text((x0 + 16, y0 + 30), f"{score:.1f}", fill=scol, font=f_big)
    draw.text((x0 + 122, y0 + 46), "/ 100", fill=(148, 163, 184), font=f_hdr)

    # Grade badge
    gx0 = x1 - 74
    draw.rounded_rectangle([gx0, y0 + 24, x1 - 16, y0 + 74], radius=10, fill=(22, 34, 52), outline=scol, width=2)
    gw = int(draw.textlength(grade, font=f_big))
    draw.text((gx0 + (58 - gw) // 2, y0 + 31), grade, fill=scol, font=f_big)

    # Pillar progress bars
    pillars = [
        ("Luminance", audit["pillar_scores"].get("luminance")),
        ("WCAG Contrast", audit["pillar_scores"].get("contrast")),
        ("Layout Safe", audit["pillar_scores"].get("layout")),
        ("Temporal", audit["pillar_scores"].get("temporal")),
        ("Audio EBU R128", audit["pillar_scores"].get("audio")),
    ]
    bar_y = y0 + 92
    bar_x0 = x0 + 118
    bar_x1 = x1 - 54
    for name, val in pillars:
        draw.text((x0 + 16, bar_y), name, fill=(208, 220, 238), font=f_sm)
        draw.rounded_rectangle([bar_x0, bar_y + 2, bar_x1, bar_y + 13], radius=4, fill=(28, 36, 56))
        if val is not None:
            fill_w = int(round(((max(0.0, min(100.0, val))) / 100.0) * (bar_x1 - bar_x0)))
            c = _score_color(val)
            if fill_w > 4:
                draw.rounded_rectangle([bar_x0, bar_y + 2, bar_x0 + fill_w, bar_y + 13], radius=4, fill=c)
            draw.text((bar_x1 + 8, bar_y), f"{val:.0f}", fill=c, font=f_sm)
        else:
            draw.text((bar_x1 + 8, bar_y), "N/A", fill=(100, 116, 139), font=f_sm)
        bar_y += 26

    # Audio LUFS / True Peak Telemetry Box
    aud_y = bar_y + 8
    draw.line([x0 + 14, aud_y, x1 - 14, aud_y], fill=(40, 52, 78), width=1)
    aud_y += 10
    audio = audit.get("audio", {})
    if audio.get("has_audio"):
        lufs = audio.get("integrated_lufs")
        tp = audio.get("true_peak_dbtp")
        lra = audio.get("loudness_range_lu")
        ok = audio.get("broadcast_compliant")
        status_col = (52, 211, 153) if ok else (251, 191, 36)
        draw.text((x0 + 16, aud_y), f"AUDIO EBU R128  ({'PASS' if ok else 'CHECK'})", fill=status_col, font=f_sm)
        draw.text((x0 + 16, aud_y + 18), f"Integrated: {lufs:.1f} LUFS   (Target -24..-14)", fill=(224, 234, 248), font=f_sm)
        draw.text((x0 + 16, aud_y + 36), f"True Peak: {tp:.1f} dBTP   LRA: {lra:.1f} LU", fill=(186, 204, 232), font=f_sm)
    else:
        draw.text((x0 + 16, aud_y), "AUDIO STREAM: Video-Only (Muted)", fill=(148, 163, 184), font=f_sm)
        draw.text((x0 + 16, aud_y + 18), f"Crit: {audit['summary']['critical_issues']}   Warn: {audit['summary']['warnings']}   Info: {audit['summary']['info_advisories']}", fill=(186, 204, 232), font=f_sm)


def render_telemetry_sheet(
    primary_video: str | Path,
    primary_audit: dict[str, Any],
    primary_title: str,
    secondary_video: str | Path | None = None,
    secondary_audit: dict[str, Any] | None = None,
    secondary_title: str = "Secondary Showcase",
    out_path: str | Path = "director_telemetry_sheet.png",
) -> str:
    """Generate a high-resolution annotated Director Telemetry Sheet PNG."""
    W = 1600
    H = 1220 if secondary_video and secondary_audit else 760
    pad = 24
    canvas = Image.new("RGB", (W, H), (10, 13, 21))
    draw = ImageDraw.Draw(canvas)

    f_title = _load_font(24, bold=True)
    f_sub = _load_font(14, bold=False)
    f_sec = _load_font(17, bold=True)
    f_hdr = _load_font(14, bold=True)
    f_sm = _load_font(12, bold=False)
    f_big = _load_font(34, bold=True)

    # Top Studio Header
    draw.rectangle([0, 0, W, 78], fill=(15, 20, 33))
    draw.line([0, 77, W, 77], fill=(46, 60, 92), width=2)
    draw.text((pad, 14), "REMOTION-RATTLE AI VIDEO DIRECTOR  //  PERCEPTUAL QUALITY TELEMETRY SHEET", fill=(244, 248, 255), font=f_title)
    draw.text(
        (pad, 46),
        "BT.709 Luminance Waveforms  •  5% Title-Safe Overlays  •  WCAG 2.1 Contrast  •  Motion Velocity / Shutter-Angle Advisor  •  EBU R128 Audio",
        fill=(148, 166, 202),
        font=f_sub,
    )

    def draw_section(
        y_top: int,
        video_p: str | Path,
        aud: dict[str, Any],
        title: str,
        n_thumbs: int,
        compact: bool = False,
    ) -> int:
        media = aud["media"]
        nb = max(1, int(media.get("nb_frames", 1)))
        res_lbl = f"{media.get('width')}x{media.get('height')} @ {media.get('fps')}fps  •  {nb} frames ({media.get('duration_sec', 0):.1f}s)"
        draw.text((pad, y_top), title, fill=(125, 211, 252), font=f_sec)
        draw.text((pad + int(draw.textlength(title, font=f_sec)) + 16, y_top + 3), res_lbl, fill=(148, 163, 184), font=f_sm)

        # Thumbnails strip with 5% safe-margin overlays
        thumb_y = y_top + 28
        gap = 12
        thumb_w = (W - pad * 2 - gap * (n_thumbs - 1)) // n_thumbs
        thumb_h = int(round(thumb_w * 9.0 / 16.0))
        wf_map = {w["frame"]: w for w in aud["luminance"].get("waveform", [])}
        wf_keys = sorted(wf_map.keys()) if wf_map else [0]

        sample_fracs = [0.06 + (0.88 * i / float(max(1, n_thumbs - 1))) for i in range(n_thumbs)]
        for idx, frac in enumerate(sample_fracs):
            f_idx = min(nb - 1, max(0, int(round(frac * (nb - 1)))))
            tx = pad + idx * (thumb_w + gap)
            try:
                rgb = extract_single_frame(video_p, frame=f_idx)
                thumb = Image.fromarray(rgb).resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
                canvas.paste(thumb, (tx, thumb_y))
            except Exception:
                draw.rectangle([tx, thumb_y, tx + thumb_w, thumb_y + thumb_h], fill=(24, 30, 44))

            draw.rectangle([tx, thumb_y, tx + thumb_w, thumb_y + thumb_h], outline=(56, 72, 104), width=1)
            # 5% title-safe dashed overlay
            mx = int(round(thumb_w * SAFE_MARGIN_RATIO))
            my = int(round(thumb_h * SAFE_MARGIN_RATIO))
            _draw_dashed_rect(draw, tx + mx, thumb_y + my, tx + thumb_w - mx, thumb_y + thumb_h - my, (52, 211, 153), dash=5)

            # Per-shot telemetry badge
            nearest = min(wf_keys, key=lambda k: abs(k - f_idx))
            w_info = wf_map.get(nearest, {"mean_luma": 0, "highlight_clip_pct": 0})
            draw.rectangle([tx + 1, thumb_y + thumb_h - 20, tx + thumb_w - 1, thumb_y + thumb_h - 1], fill=(10, 14, 24))
            draw.text(
                (tx + 6, thumb_y + thumb_h - 17),
                f"f{f_idx:03d}  Y:{w_info['mean_luma']:.0f}  Clip:{w_info['highlight_clip_pct']:.1f}%",
                fill=(218, 230, 248),
                font=f_sm,
            )

        # Charts row (left 2/3) + Scorecard (right 1/3)
        charts_y = thumb_y + thumb_h + 14
        card_w = 390
        plot_w = W - pad * 3 - card_w
        plot_h = 152 if not compact else 118
        plot_gap = 12

        if not compact:
            _draw_waveform_plot(
                draw,
                (pad, charts_y, pad + plot_w, charts_y + plot_h),
                aud["luminance"].get("waveform", []),
                "BT.709 LUMINANCE WAVEFORM & DYNAMIC RANGE SPREAD",
                f_hdr,
                f_sm,
            )
            _draw_motion_plot(
                draw,
                (pad, charts_y + plot_h + plot_gap, pad + plot_w, charts_y + plot_h * 2 + plot_gap),
                aud["temporal"].get("timeline", []),
                "TEMPORAL MOTION VELOCITY (MAD) & FLICKER SPIKES",
                aud["temporal"].get("recommend_motion_blur", False),
                f_hdr,
                f_sm,
            )
            _draw_scorecard_panel(
                draw,
                (pad * 2 + plot_w, charts_y, W - pad, charts_y + plot_h * 2 + plot_gap),
                aud,
                f_big,
                f_hdr,
                f_sm,
            )
            return charts_y + plot_h * 2 + plot_gap + 22
        else:
            half_w = (plot_w - plot_gap) // 2
            _draw_waveform_plot(
                draw,
                (pad, charts_y, pad + half_w, charts_y + plot_h + 128),
                aud["luminance"].get("waveform", []),
                "BT.709 LUMINANCE WAVEFORM",
                f_hdr,
                f_sm,
            )
            _draw_motion_plot(
                draw,
                (pad + half_w + plot_gap, charts_y, pad + plot_w, charts_y + plot_h + 128),
                aud["temporal"].get("timeline", []),
                "MOTION VELOCITY & SPIKES",
                aud["temporal"].get("recommend_motion_blur", False),
                f_hdr,
                f_sm,
            )
            _draw_scorecard_panel(
                draw,
                (pad * 2 + plot_w, charts_y, W - pad, charts_y + plot_h + 128),
                aud,
                f_big,
                f_hdr,
                f_sm,
            )
            return charts_y + plot_h + 148

    next_y = draw_section(96, primary_video, primary_audit, primary_title, n_thumbs=5, compact=False)
    if secondary_video and secondary_audit:
        draw.line([pad, next_y - 8, W - pad, next_y - 8], fill=(38, 50, 76), width=1)
        draw_section(next_y + 4, secondary_video, secondary_audit, secondary_title, n_thumbs=4, compact=True)

    out_p = Path(out_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_p)
    return str(out_p.resolve())


def _img_to_data_uri(path: str | Path | None) -> str:
    if path is None:
        return ""
    p = Path(path)
    if not p.exists():
        return ""
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def generate_director_dashboard_html(
    audits: list[dict[str, Any]],
    self_heal_result: dict[str, Any] | None = None,
    telemetry_sheet_png: str | Path | None = None,
    before_after_png: str | Path | None = None,
    out_path: str | Path = "director_dashboard.html",
) -> str:
    """Generate a self-contained interactive Studio v6 AI Director HTML dashboard."""
    payload = {
        "audits": audits,
        "self_heal": {
            k: v
            for k, v in (self_heal_result or {}).items()
            if k not in ("before_audit", "after_audit")
        },
        "telemetry_sheet_uri": _img_to_data_uri(telemetry_sheet_png),
        "before_after_uri": _img_to_data_uri(before_after_png),
    }
    data_json = json.dumps(payload).replace("</", "<\\/")

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Remotion-Rattle AI Video Director — Studio v6 Telemetry Dashboard</title>
<style>
  :root {{
    --bg: #0a0d16; --panel: #111626; --panel2: #161d31; --border: #26324d;
    --text: #e6eefc; --muted: #8fa3c4; --accent: #38bdf8; --ok: #34d399;
    --warn: #fbbf24; --crit: #f87171; --pink: #f472b6;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: Inter, ui-sans-serif, system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }}
  header {{ background: linear-gradient(90deg, #101627, #161f38); border-bottom: 1px solid var(--border); padding: 18px 28px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }}
  h1 {{ margin: 0; font-size: 20px; letter-spacing: 0.4px; }}
  .sub {{ color: var(--muted); font-size: 13px; margin-top: 4px; }}
  .tabs {{ display: flex; gap: 8px; padding: 14px 28px; background: #0d1220; border-bottom: 1px solid var(--border); flex-wrap: wrap; }}
  .tab {{ background: var(--panel); color: var(--muted); border: 1px solid var(--border); padding: 9px 16px; border-radius: 8px; cursor: pointer; font-weight: 600; font-size: 13px; }}
  .tab.active {{ background: #1a2846; color: #fff; border-color: var(--accent); }}
  main {{ max-width: 1440px; margin: 0 auto; padding: 22px 28px 48px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 18px; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }}
  .kpi {{ font-size: 32px; font-weight: 800; margin: 6px 0 2px; }}
  .label {{ color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.6px; }}
  .pill {{ display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; }}
  .pill.ok {{ background: rgba(52,211,153,0.16); color: var(--ok); border: 1px solid rgba(52,211,153,0.4); }}
  .pill.warn {{ background: rgba(251,191,36,0.15); color: var(--warn); border: 1px solid rgba(251,191,36,0.4); }}
  .pill.crit {{ background: rgba(248,113,113,0.16); color: var(--crit); border: 1px solid rgba(248,113,113,0.4); }}
  .pill.info {{ background: rgba(56,189,248,0.15); color: var(--accent); border: 1px solid rgba(56,189,248,0.4); }}
  .charts {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 18px; }}
  @media (max-width: 960px) {{ .charts {{ grid-template-columns: 1fr; }} }}
  canvas {{ width: 100%; height: 220px; background: #0c111e; border-radius: 8px; border: 1px solid #1f2a42; display: block; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid #1d2740; vertical-align: top; }}
  th {{ color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; }}
  code {{ background: #19223a; padding: 2px 6px; border-radius: 5px; font-size: 12px; color: #93c5fd; }}
  img.artifact {{ width: 100%; border-radius: 10px; border: 1px solid var(--border); display: block; margin-top: 10px; }}
  .bar-bg {{ height: 8px; background: #1c253d; border-radius: 4px; overflow: hidden; margin-top: 8px; }}
  .bar-fill {{ height: 100%; border-radius: 4px; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>REMOTION-RATTLE AI VIDEO DIRECTOR <span style="color:#38bdf8">// STUDIO v6</span></h1>
    <div class="sub">Perceptual Quality Telemetry • WCAG 2.1 Contrast • Layout Collision • EBU R128 Broadcast Audio • Autonomous Self-Healing</div>
  </div>
  <div><span class="pill ok">MCP TOOLS LIVE: 4 DIRECTOR + 5 CORE</span></div>
</header>
<div class="tabs" id="tabs"></div>
<main id="app"></main>
<script>
const DATA = {data_json};
let activeTab = 0;

function scoreColor(s) {{
  if (s === null || s === undefined) return '#8fa3c4';
  if (s >= 90) return '#34d399';
  if (s >= 78) return '#38bdf8';
  if (s >= 62) return '#fbbf24';
  return '#f87171';
}}

function renderTabs() {{
  const el = document.getElementById('tabs');
  const labels = DATA.audits.map(a => a.title || a.media?.path?.split('/').pop() || 'Audit');
  labels.push('Closed-Loop Self-Healing Proof');
  labels.push('Annotated Telemetry Sheet');
  el.innerHTML = labels.map((l, i) => `<button class="tab ${{i===activeTab?'active':''}}" onclick="selectTab(${{i}})">${{l}}</button>`).join('');
}}

function selectTab(i) {{ activeTab = i; renderTabs(); renderApp(); }}

function drawLineChart(canvasId, series, maxY, guideY, guideLabel) {{
  const c = document.getElementById(canvasId);
  if (!c) return;
  const dpr = window.devicePixelRatio || 1;
  const W = c.clientWidth || 600, H = 220;
  c.width = W * dpr; c.height = H * dpr;
  const ctx = c.getContext('2d');
  ctx.scale(dpr, dpr);
  const pad = {{l: 42, r: 16, t: 16, b: 24}};
  const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;

  ctx.strokeStyle = '#1d2942'; ctx.lineWidth = 1;
  for (let g = 0; g <= 4; g++) {{
    const y = pad.t + (ph * g / 4);
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
    ctx.fillStyle = '#7c90b2'; ctx.font = '11px monospace';
    ctx.fillText(Math.round(maxY * (1 - g/4)), 6, y + 4);
  }}
  if (guideY !== null && guideY <= maxY) {{
    const gy = pad.t + ph * (1 - guideY / maxY);
    ctx.strokeStyle = '#fbbf24'; ctx.setLineDash([5, 4]);
    ctx.beginPath(); ctx.moveTo(pad.l, gy); ctx.lineTo(W - pad.r, gy); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = '#fbbf24'; ctx.fillText(guideLabel, W - pad.r - 120, gy - 5);
  }}
  series.forEach(s => {{
    if (!s.values.length) return;
    ctx.strokeStyle = s.color; ctx.lineWidth = s.width || 2;
    ctx.beginPath();
    s.values.forEach((v, i) => {{
      const x = pad.l + (pw * i / Math.max(1, s.values.length - 1));
      const y = pad.t + ph * (1 - Math.min(maxY, Math.max(0, v)) / maxY);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }});
    ctx.stroke();
  }});
}}

function renderAuditView(aud) {{
  const app = document.getElementById('app');
  const p = aud.pillar_scores || {{}};
  const a = aud.audio || {{}};
  const l = aud.luminance || {{}};
  const t = aud.temporal || {{}};
  const recs = aud.recommendations || [];

  const audioCard = a.has_audio
    ? `<div class="kpi" style="color:${{a.broadcast_compliant?'#34d399':'#fbbf24'}}">${{a.integrated_lufs}} <span style="font-size:16px">LUFS</span></div>
       <div class="sub">True Peak: ${{a.true_peak_dbtp}} dBTP • LRA: ${{a.loudness_range_lu}} LU • ${{a.broadcast_compliant?'EBU R128 PASS':'CHECK'}}</div>`
    : `<div class="kpi" style="color:#8fa3c4">Muted</div><div class="sub">Video-only stream (no audio track)</div>`;

  app.innerHTML = `
    <div class="grid">
      <div class="card">
        <div class="label">Broadcast Quality Score</div>
        <div class="kpi" style="color:${{scoreColor(aud.quality_score)}}">${{aud.quality_score}} <span style="font-size:18px">/ 100 (${{aud.grade}})</span></div>
        <div class="sub">${{aud.media.width}}×${{aud.media.height}} @ ${{aud.media.fps}}fps • ${{aud.media.nb_frames}} frames</div>
      </div>
      <div class="card">
        <div class="label">Luminance & Clipping</div>
        <div class="kpi" style="color:${{scoreColor(p.luminance)}}">${{l.mean_luma}} <span style="font-size:15px">avg Y</span></div>
        <div class="sub">Max Clip: ${{l.max_highlight_clip_pct}}% • Spread: ${{l.avg_contrast_spread}} • Dead: ${{l.dead_frame_count}}</div>
      </div>
      <div class="card">
        <div class="label">Temporal & Shutter Advisor</div>
        <div class="kpi" style="color:${{scoreColor(p.temporal)}}">${{t.peak_motion_mad}} <span style="font-size:15px">peak MAD</span></div>
        <div class="sub">Flicker: ${{t.flicker_count}} • ${{t.recommend_motion_blur ? 'Recommend --shutter-angle 180' : 'Smooth cadence'}}</div>
      </div>
      <div class="card">
        <div class="label">Broadcast Audio (EBU R128)</div>
        ${{audioCard}}
      </div>
    </div>

    <div class="grid">
      ${{['luminance','contrast','layout','temporal','audio'].map(k => {{
        const v = p[k];
        return `<div class="card"><div class="label">${{k}}</div><div style="font-size:22px;font-weight:700;color:${{scoreColor(v)}}">${{v!==null&&v!==undefined?v.toFixed(1):'N/A'}}</div><div class="bar-bg"><div class="bar-fill" style="width:${{v||0}}%;background:${{scoreColor(v)}}"></div></div></div>`;
      }}).join('')}}
    </div>

    <div class="charts">
      <div class="card">
        <div class="label" style="margin-bottom:10px">BT.709 Luminance Waveform (Mean / P95 / P5)</div>
        <canvas id="cLuma"></canvas>
      </div>
      <div class="card">
        <div class="label" style="margin-bottom:10px">Temporal Motion Velocity (MAD) & Luma Delta</div>
        <canvas id="cMotion"></canvas>
      </div>
    </div>

    <div class="card">
      <div class="label" style="margin-bottom:10px">AI Director Findings & Auto-Patch Recommendations (${{recs.length}})</div>
      ${{recs.length === 0 ? '<div class="sub" style="color:#34d399">Zero defects detected — broadcast ready.</div>' : `
      <table>
        <thead><tr><th>Severity</th><th>Frame</th><th>Code</th><th>Issue</th><th>Auto-Patch</th></tr></thead>
        <tbody>
          ${{recs.map(r => `<tr>
            <td><span class="pill ${{r.severity==='critical'?'crit':r.severity==='warning'?'warn':'info'}}">${{r.severity.toUpperCase()}}</span></td>
            <td>f${{r.frame}}</td>
            <td><code>${{r.code}}</code></td>
            <td>${{r.issue}}</td>
            <td><code>${{JSON.stringify(r.auto_patch)}}</code></td>
          </tr>`).join('')}}
        </tbody>
      </table>`}}
    </div>
  `;

  const wf = l.waveform || [];
  drawLineChart('cLuma', [
    {{color: '#38bdf8', values: wf.map(x => x.p95), width: 1.5}},
    {{color: '#facc15', values: wf.map(x => x.mean_luma), width: 2.2}},
    {{color: '#818cf8', values: wf.map(x => x.p5), width: 1.2}},
  ], 255, 247, 'CLIP 247');

  const tl = t.timeline || [];
  const maxM = Math.max(25, ...tl.map(x => x.motion_mad));
  drawLineChart('cMotion', [
    {{color: '#f472b6', values: tl.map(x => x.motion_mad), width: 2}},
    {{color: '#34d399', values: tl.map(x => x.luma_delta), width: 1.3}},
  ], maxM * 1.1, 14, '--shutter-angle 180');
}}

function renderSelfHealView() {{
  const sh = DATA.self_heal || {{}};
  const app = document.getElementById('app');
  app.innerHTML = `
    <div class="grid">
      <div class="card"><div class="label">Before (Defective)</div><div class="kpi" style="color:#f87171">${{sh.score_before}} / 100</div><div class="sub">Grade ${{sh.grade_before}}</div></div>
      <div class="card"><div class="label">After (Auto-Healed)</div><div class="kpi" style="color:#34d399">${{sh.score_after}} / 100</div><div class="sub">Grade ${{sh.grade_after}}</div></div>
      <div class="card"><div class="label">Quality Score Gain</div><div class="kpi" style="color:#38bdf8">+${{sh.score_delta}} pts</div><div class="sub">${{sh.patches_applied_count}} surgical patches in ${{sh.iterations}} pass(es)</div></div>
    </div>
    ${{DATA.before_after_uri ? `<div class="card"><div class="label">Verified Before vs. After Native Render Proof</div><img class="artifact" src="${{DATA.before_after_uri}}" alt="Self-heal proof"/></div>` : ''}}
    <div class="card" style="margin-top:16px">
      <div class="label" style="margin-bottom:10px">Applied Autonomous .rscene Patches</div>
      <table>
        <thead><tr><th>Code</th><th>Line</th><th>Directive</th><th>Patch Summary</th></tr></thead>
        <tbody>
          ${{(sh.applied_patches||[]).map(p => `<tr><td><code>${{p.code}}</code></td><td>L${{p.line}}</td><td><code>${{p.kind}}</code></td><td>${{p.summary}}</td></tr>`).join('')}}
        </tbody>
      </table>
    </div>
  `;
}}

function renderSheetView() {{
  const app = document.getElementById('app');
  app.innerHTML = `<div class="card"><div class="label">Annotated Broadcast Telemetry Sheet</div>${{DATA.telemetry_sheet_uri ? `<img class="artifact" src="${{DATA.telemetry_sheet_uri}}" alt="Telemetry Sheet"/>` : '<div class="sub">No telemetry sheet attached.</div>'}}</div>`;
}}

function renderApp() {{
  if (activeTab < DATA.audits.length) renderAuditView(DATA.audits[activeTab]);
  else if (activeTab === DATA.audits.length) renderSelfHealView();
  else renderSheetView();
}}

renderTabs();
renderApp();
</script>
</body>
</html>
"""
    out_p = Path(out_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(html, encoding="utf-8")
    return str(out_p.resolve())
