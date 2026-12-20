#!/usr/bin/env python3
"""Closed-Loop Self-Healing `.rscene` Auto-Patcher (Strike F).

Takes any `.rscene` with visual/layout/contrast/exposure defects:
  1. Renders via native `/home/antigravity/remotion-rattle/build/remotion-rattle`
  2. Runs `perceptual_audit.audit_video()` to diagnose defects
  3. Automatically applies surgical `.rscene` patches (WCAG contrast, 5% safe-margin
     clamping, text collision separation, highlight-clipping attenuation, opening fade)
  4. Re-renders & re-audits to prove composite Broadcast Quality Score jumped!
  5. Optionally exports a crisp Before vs. After annotated PNG comparison.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

try:
    from .perceptual_audit import (
        NATIVE_BIN,
        audit_video,
        diff_frames,
        pick_high_contrast_fg,
        render_rscene_frames_native,
    )
    from .rscene_parser import SAFE_MARGIN_RATIO, parse_rscene
except ImportError:  # pragma: no cover - script execution
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from perceptual_audit import (
        NATIVE_BIN,
        audit_video,
        diff_frames,
        pick_high_contrast_fg,
        render_rscene_frames_native,
    )
    from rscene_parser import SAFE_MARGIN_RATIO, parse_rscene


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


def _quote_rscene_str(s: str) -> str:
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _format_directive(kind: str, ints: list[int], strings: list[str] | None = None) -> str:
    parts = [kind] + [str(int(v)) for v in ints]
    if strings:
        for s in strings:
            parts.append(_quote_rscene_str(s))
    return " ".join(parts)


def apply_auto_patches(
    scene_text: str,
    audit_report: dict[str, Any],
    asset_root: str | Path | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Apply surgical `.rscene` patches for all actionable recommendations in `audit_report`."""
    scene = parse_rscene(scene_text, asset_root=asset_root)
    lines = list(scene.lines)
    by_line = {d.line_no: d for d in scene.directives}
    W, H = scene.width, scene.height
    safe_x0 = int(math.ceil(W * SAFE_MARGIN_RATIO)) + 8
    safe_y0 = int(math.ceil(H * SAFE_MARGIN_RATIO)) + 8
    safe_x1 = int(math.floor(W * (1.0 - SAFE_MARGIN_RATIO))) - 8
    safe_y1 = int(math.floor(H * (1.0 - SAFE_MARGIN_RATIO))) - 8
    safe_w = max(32, safe_x1 - safe_x0)

    # Track mutable int lists per line so multiple patches on one line compose cleanly
    mut_ints: dict[int, list[int]] = {d.line_no: list(d.ints) for d in scene.directives}
    applied: list[dict[str, Any]] = []
    recs = audit_report.get("recommendations", [])

    # 1. Fix WCAG low-contrast TEXT / VTEXT colors
    for rec in recs:
        if rec.get("code") != "WCAG_LOW_CONTRAST":
            continue
        ap = rec.get("auto_patch", {})
        line_no = ap.get("line")
        d = by_line.get(line_no)
        if not d or d.kind not in ("TEXT", "VTEXT") or len(mut_ints[line_no]) < 10:
            continue
        rgb = ap.get("suggested_rgb") or [245, 248, 252]
        old_rgb = mut_ints[line_no][6:9]
        mut_ints[line_no][6] = int(rgb[0])
        mut_ints[line_no][7] = int(rgb[1])
        mut_ints[line_no][8] = int(rgb[2])
        applied.append({
            "code": "WCAG_LOW_CONTRAST",
            "line": line_no,
            "kind": d.kind,
            "summary": f"Boosted {d.kind} RGB {old_rgb} -> {list(rgb)} (WCAG AAA >= 7:1)",
        })

    # 2. Clamp out-of-bounds & title-safe margin violations
    clamped_lines: set[int] = set()
    for rec in recs:
        if rec.get("code") not in ("LAYOUT_OUT_OF_BOUNDS", "LAYOUT_SAFE_MARGIN"):
            continue
        ap = rec.get("auto_patch", {})
        line_no = ap.get("line")
        if line_no in clamped_lines:
            continue
        d = by_line.get(line_no)
        if not d:
            continue
        ints = mut_ints[line_no]

        if d.kind in ("TEXT", "VTEXT") and len(ints) >= 10:
            txt = d.strings[-1] if d.strings else ""
            n_chars = max(1, len(txt))
            if d.kind == "TEXT":
                sc = max(1, ints[5])
                while sc > 1 and n_chars * 6 * sc > safe_w:
                    sc -= 1
                ints[5] = sc
                half_w = (n_chars * 6 * sc) / 2.0
                th = 7 * sc
                min_y = safe_y0
                max_y = int(math.floor(safe_y1 - th))
            else:
                sz = max(12, ints[5])
                while sz > 12 and int(n_chars * 0.62 * sz) > safe_w:
                    sz -= 1
                ints[5] = sz
                half_w = (n_chars * 0.62 * sz) / 2.0
                min_y = int(math.ceil(safe_y0 + sz / 2.0))
                max_y = int(math.floor(safe_y1 - sz / 2.0))

            old_pos = (ints[2], ints[3], ints[4])
            min_cx = int(math.ceil(safe_x0 + half_w))
            max_cx = int(math.floor(safe_x1 - half_w))
            ints[2] = W // 2 if min_cx > max_cx else max(min_cx, min(max_cx, ints[2]))
            ints[3] = H // 2 if min_y > max_y else max(min_y, min(max_y, ints[3]))
            ints[4] = H // 2 if min_y > max_y else max(min_y, min(max_y, ints[4]))
            clamped_lines.add(line_no)
            applied.append({
                "code": rec["code"],
                "line": line_no,
                "kind": d.kind,
                "summary": f"Clamped {d.kind} ({old_pos[0]}, {old_pos[1]}->{old_pos[2]}) -> ({ints[2]}, {ints[3]}->{ints[4]}) inside 5% safe zone",
            })

        elif d.kind == "RECT" and len(ints) >= 14:
            rw, rh = ints[6], ints[7]
            max_rw = max(16, safe_x1 - safe_x0)
            max_rh = max(16, safe_y1 - safe_y0)
            rw = min(rw, max_rw)
            rh = min(rh, max_rh)
            ints[6], ints[7] = rw, rh
            ints[2] = max(safe_x0, min(safe_x1 - rw, ints[2]))
            ints[3] = max(safe_y0, min(safe_y1 - rh, ints[3]))
            ints[4] = max(safe_x0, min(safe_x1 - rw, ints[4]))
            ints[5] = max(safe_y0, min(safe_y1 - rh, ints[5]))
            clamped_lines.add(line_no)
            applied.append({
                "code": rec["code"],
                "line": line_no,
                "kind": "RECT",
                "summary": f"Clamped RECT into 5% safe zone at ({ints[2]}, {ints[3]}, {rw}x{rh})",
            })

        elif d.kind == "SPRITE" and len(ints) >= 13:
            dims = scene.sprite_dims(d.strings[-1] if d.strings else "")
            scale = max(0.05, max(ints[6], ints[7]) / 100.0)
            sw = (dims[0] * scale) if dims else (W * 0.35 * scale)
            sh = (dims[1] * scale) if dims else (H * 0.2 * scale)
            min_cx = int(math.ceil(safe_x0 + sw / 2.0))
            max_cx = int(math.floor(safe_x1 - sw / 2.0))
            min_cy = int(math.ceil(safe_y0 + sh / 2.0))
            max_cy = int(math.floor(safe_y1 - sh / 2.0))
            if min_cx <= max_cx:
                ints[2] = max(min_cx, min(max_cx, ints[2]))
                ints[4] = max(min_cx, min(max_cx, ints[4]))
            if min_cy <= max_cy:
                ints[3] = max(min_cy, min(max_cy, ints[3]))
                ints[5] = max(min_cy, min(max_cy, ints[5]))
            clamped_lines.add(line_no)
            applied.append({
                "code": rec["code"],
                "line": line_no,
                "kind": "SPRITE",
                "summary": f"Clamped SPRITE center into 5% safe zone ({ints[2]}, {ints[3]})",
            })

    # 3. Separate overlapping TEXT / VTEXT pairs vertically
    for rec in recs:
        if rec.get("code") != "LAYOUT_TEXT_OVERLAP":
            continue
        ap = rec.get("auto_patch", {})
        la, lb = ap.get("line_a"), ap.get("line_b")
        da, db = by_line.get(la), by_line.get(lb)
        if not da or not db:
            continue
        ia, ib = mut_ints[la], mut_ints[lb]
        if len(ia) < 10 or len(ib) < 10:
            continue
        ha = (7 * ia[5]) if da.kind == "TEXT" else ia[5]
        hb = (7 * ib[5]) if db.kind == "TEXT" else ib[5]
        gap = int(ap.get("min_gap_px", 20))
        ya_mid = (ia[3] + ia[4]) / 2.0
        yb_mid = (ib[3] + ib[4]) / 2.0
        if ya_mid <= yb_mid:
            upper_i, lower_i, upper_h, lower_h, lower_line, upper_kind = ia, ib, ha, hb, lb, da.kind
        else:
            upper_i, lower_i, upper_h, lower_h, lower_line, upper_kind = ib, ia, hb, ha, la, db.kind

        # For TEXT (top-y), lower top-y must be >= upper top-y + upper_h + gap
        min_dy = (upper_h + gap) if upper_kind == "TEXT" else (int(math.ceil((upper_h + lower_h) / 2.0)) + gap)
        target_y0 = upper_i[3] + min_dy
        target_y1 = upper_i[4] + min_dy
        max_y = int(math.floor(safe_y1 - lower_h))
        if max(target_y0, target_y1) > max_y:
            overflow = max(target_y0, target_y1) - max_y
            upper_i[3] = max(safe_y0, upper_i[3] - overflow)
            upper_i[4] = max(safe_y0, upper_i[4] - overflow)
            target_y0 = min(max_y, upper_i[3] + min_dy)
            target_y1 = min(max_y, upper_i[4] + min_dy)
        old_ly = (lower_i[3], lower_i[4])
        lower_i[3] = int(target_y0)
        lower_i[4] = int(target_y1)
        applied.append({
            "code": "LAYOUT_TEXT_OVERLAP",
            "line": lower_line,
            "kind": by_line[lower_line].kind,
            "summary": f"Separated overlapping text lines {la} & {lb}: shifted line {lower_line} y {old_ly} -> ({lower_i[3]}, {lower_i[4]})",
        })

    # 4. Attenuate blown-out highlight clipping (GLOW + overexposed BG)
    has_clipping = any(r.get("code") == "LUMA_HIGHLIGHT_CLIPPING" for r in recs)
    if has_clipping:
        for d in scene.directives:
            if d.kind == "GLOW" and len(mut_ints[d.line_no]) >= 9:
                ints = mut_ints[d.line_no]
                old_ga = ints[8]
                old_rgb = ints[5:8]
                max_rad = int(min(W, H) * 0.42)
                ints[4] = min(ints[4], max_rad)
                ints[5] = min(ints[5], 110)
                ints[6] = min(ints[6], 150)
                ints[7] = min(ints[7], 215)
                ints[8] = min(ints[8], 88)
                applied.append({
                    "code": "LUMA_HIGHLIGHT_CLIPPING",
                    "line": d.line_no,
                    "kind": "GLOW",
                    "summary": f"Attenuated blown-out GLOW alpha {old_ga}->{ints[8]}, RGB {old_rgb}->{ints[5:8]}, r<={ints[4]}",
                })
            elif d.kind == "BG" and len(mut_ints[d.line_no]) >= 8:
                ints = mut_ints[d.line_no]
                if max(ints[2:8]) > 235:
                    old_bg = list(ints[2:8])
                    ints[2:8] = [18, 24, 42, 28, 38, 64]
                    applied.append({
                        "code": "LUMA_HIGHLIGHT_CLIPPING",
                        "line": d.line_no,
                        "kind": "BG",
                        "summary": f"Re-exposed clipped BG {old_bg[:3]}..{old_bg[3:]} -> studio slate [18,24,42]..[28,38,64]",
                    })

    # 5. Lift excessive black crush on BG
    has_crush = any(r.get("code") == "LUMA_BLACK_CRUSH" for r in recs)
    if has_crush:
        for d in scene.directives:
            if d.kind == "BG" and len(mut_ints[d.line_no]) >= 8:
                ints = mut_ints[d.line_no]
                floor = [16, 20, 32, 22, 28, 44]
                changed = False
                for idx, val in enumerate(floor):
                    if ints[2 + idx] < val:
                        ints[2 + idx] = val
                        changed = True
                if changed:
                    applied.append({
                        "code": "LUMA_BLACK_CRUSH",
                        "line": d.line_no,
                        "kind": "BG",
                        "summary": f"Lifted crushed BG shadows on line {d.line_no} to midnight slate",
                    })

    # Rebuild patched lines
    for d in scene.directives:
        if mut_ints[d.line_no] != d.ints:
            lines[d.line_no - 1] = _format_directive(d.kind, mut_ints[d.line_no], d.strings)

    # 6. Insert smooth opening fade-in if flagged
    needs_fade = any(r.get("code") == "TEMPORAL_MISSING_FADE_IN" for r in recs)
    if needs_fade and not scene.has_opening_fade():
        fade_dur = min(8, max(4, scene.duration // 5))
        fade_cmd = f"FADE 0 {fade_dur} 8 10 18 255 0 1"
        # Insert before SCORE/RENDER/GRAIN if present, else append
        insert_at = len(lines)
        for idx, ln in enumerate(lines):
            st = ln.lstrip()
            if st.startswith(("GRAIN ", "SCORE ", "RENDER ")):
                insert_at = idx
                break
        lines.insert(insert_at, fade_cmd)
        applied.append({
            "code": "TEMPORAL_MISSING_FADE_IN",
            "line": insert_at + 1,
            "kind": "FADE",
            "summary": f"Inserted smooth broadcast opening fade-in: `{fade_cmd}`",
        })

    return "\n".join(lines) + "\n", applied


def render_before_after_png(
    before_rgb: np.ndarray,
    after_rgb: np.ndarray,
    before_audit: dict[str, Any],
    after_audit: dict[str, Any],
    applied_patches: list[dict[str, Any]],
    out_path: str | Path,
    frame_index: int = 12,
) -> str:
    """Create a publication-grade Before vs. After annotated visual comparison PNG."""
    panel_w = 720
    src_h, src_w = before_rgb.shape[:2]
    panel_h = int(round(panel_w * (src_h / float(max(1, src_w)))))
    sx = panel_w / float(max(1, src_w))
    sy = panel_h / float(max(1, src_h))

    pad = 28
    header_h = 84
    card_hdr_h = 44
    footer_h = max(136, 48 + min(6, len(applied_patches)) * 22)
    W = pad * 3 + panel_w * 2
    H = header_h + card_hdr_h + panel_h + footer_h + pad * 2

    canvas = Image.new("RGB", (W, H), (11, 14, 22))
    draw = ImageDraw.Draw(canvas)

    f_title = _load_font(24, bold=True)
    f_sub = _load_font(14, bold=False)
    f_badge = _load_font(16, bold=True)
    f_small = _load_font(13, bold=False)
    f_mono = _load_font(13, bold=True)

    b_score = before_audit["quality_score"]
    a_score = after_audit["quality_score"]
    delta = round(a_score - b_score, 1)

    # Top header banner
    draw.rectangle([0, 0, W, header_h], fill=(16, 21, 34))
    draw.line([0, header_h - 1, W, header_h - 1], fill=(42, 54, 82), width=2)
    draw.text((pad, 16), "REMOTION-RATTLE AI VIDEO DIRECTOR  //  CLOSED-LOOP SELF-HEALING PROOF", fill=(242, 246, 255), font=f_title)
    draw.text(
        (pad, 48),
        f"Native C/Rattle Render -> Perceptual & WCAG Audit -> Autonomous .rscene Auto-Patch -> Verified Re-Render  (Frame #{frame_index})",
        fill=(148, 166, 200),
        font=f_sub,
    )

    # Score jump pill on top right
    pill_text = f"SCORE JUMP: {b_score:.1f} -> {a_score:.1f}  (+{delta:.1f} pts)"
    pw = int(draw.textlength(pill_text, font=f_badge)) + 32
    px0 = W - pad - pw
    draw.rounded_rectangle([px0, 22, W - pad, 60], radius=10, fill=(18, 92, 62), outline=(52, 211, 153), width=2)
    draw.text((px0 + 16, 31), pill_text, fill=(232, 255, 245), font=f_badge)

    def draw_dashed_rect(x0: int, y0: int, x1: int, y1: int, color: tuple[int, int, int], dash: int = 8):
        for x in range(x0, x1, dash * 2):
            draw.line([x, y0, min(x1, x + dash), y0], fill=color, width=1)
            draw.line([x, y1, min(x1, x + dash), y1], fill=color, width=1)
        for y in range(y0, y1, dash * 2):
            draw.line([x0, y, x0, min(y1, y + dash)], fill=color, width=1)
            draw.line([x1, y, x1, min(y1, y + dash)], fill=color, width=1)

    # Left = BEFORE, Right = AFTER
    panels = [
        (
            pad,
            before_rgb,
            before_audit,
            f"BEFORE  //  DEFECTIVE .rscene   [{b_score:.1f}/100  Grade {before_audit['grade']}]",
            (239, 68, 68),
            (62, 20, 26),
            True,
        ),
        (
            pad * 2 + panel_w,
            after_rgb,
            after_audit,
            f"AFTER  //  AUTO-HEALED .rscene   [{a_score:.1f}/100  Grade {after_audit['grade']}]",
            (52, 211, 153),
            (16, 54, 42),
            False,
        ),
    ]

    for ox, rgb_arr, aud, label, accent, hdr_bg, is_before in panels:
        top_y = header_h + pad
        # Panel header bar
        draw.rounded_rectangle([ox, top_y, ox + panel_w, top_y + card_hdr_h], radius=8, fill=hdr_bg, outline=accent, width=2)
        draw.text((ox + 14, top_y + 12), label, fill=(246, 250, 255), font=f_badge)

        img_y = top_y + card_hdr_h + 6
        pil_frame = Image.fromarray(rgb_arr).resize((panel_w, panel_h), Image.Resampling.LANCZOS)
        canvas.paste(pil_frame, (ox, img_y))
        draw.rectangle([ox, img_y, ox + panel_w, img_y + panel_h], outline=accent, width=2)

        # Draw 5% title-safe dashed overlay
        mx = int(round(panel_w * SAFE_MARGIN_RATIO))
        my = int(round(panel_h * SAFE_MARGIN_RATIO))
        safe_col = (248, 113, 113) if is_before else (52, 211, 153)
        draw_dashed_rect(ox + mx, img_y + my, ox + panel_w - mx, img_y + panel_h - my, safe_col, dash=7)

        # Annotate WCAG contrast checks (place badges cleanly to right or below without obscuring text)
        used_badge_rects: list[tuple[int, int, int, int]] = []
        for idx_c, chk in enumerate(aud.get("wcag_contrast", {}).get("checks", [])):
            bx0, by0, bx1, by1 = chk["bbox"]
            rx0 = ox + max(2, int(round(bx0 * sx)))
            ry0 = img_y + max(2, int(round(by0 * sy)))
            rx1 = ox + min(panel_w - 2, int(round(bx1 * sx)))
            ry1 = img_y + min(panel_h - 2, int(round(by1 * sy)))
            col = (239, 68, 68) if not chk["passed"] else (52, 211, 153)
            draw.rectangle([rx0 - 3, ry0 - 3, rx1 + 3, ry1 + 3], outline=col, width=2)
            tag = f"WCAG {chk['contrast_ratio']:.1f}:1 {'PASS' if chk['passed'] else 'FAIL'}"
            tw = int(draw.textlength(tag, font=f_small)) + 10
            # Try placing to the right of the box, else left, else above
            if rx1 + 6 + tw < ox + panel_w - 4:
                tx, ty = rx1 + 6, max(img_y + 4, ry0)
            elif rx0 - 6 - tw > ox + 4:
                tx, ty = rx0 - 6 - tw, max(img_y + 4, ry0)
            else:
                tx, ty = max(ox + 4, min(ox + panel_w - tw - 4, rx0)), max(img_y + 4, ry0 - 22)
            # Nudge vertically if overlapping a prior badge
            for ux0, uy0, ux1, uy1 in used_badge_rects:
                if not (tx + tw < ux0 or tx > ux1 or ty + 18 < uy0 or ty > uy1):
                    ty = uy1 + 4
            used_badge_rects.append((tx, ty, tx + tw, ty + 18))
            draw.rectangle([tx, ty, tx + tw, ty + 18], fill=(12, 16, 26), outline=col, width=1)
            draw.text((tx + 5, ty + 2), tag, fill=col, font=f_small)

        # Metrics ribbon at bottom of frame
        luma = aud["luminance"]
        lay = aud.get("layout", {})
        crit = aud["summary"]["critical_issues"]
        warn = aud["summary"]["warnings"]
        ribbon = (
            f"Clip: {luma['max_highlight_clip_pct']:.1f}%  |  "
            f"OOB: {len(lay.get('out_of_bounds', []))}  SafeErr: {len(lay.get('safe_margin_violations', []))}  "
            f"Overlaps: {len(lay.get('text_overlaps', []))}  |  "
            f"Crit: {crit}  Warn: {warn}"
        )
        draw.rectangle([ox + 1, img_y + panel_h - 26, ox + panel_w - 1, img_y + panel_h - 1], fill=(10, 14, 24))
        draw.text((ox + 10, img_y + panel_h - 21), ribbon, fill=(216, 226, 244), font=f_small)

    # Bottom Patch Log Strip
    foot_y = header_h + pad + card_hdr_h + 6 + panel_h + 14
    draw.rounded_rectangle([pad, foot_y, W - pad, H - pad], radius=10, fill=(17, 23, 37), outline=(48, 62, 92), width=1)
    draw.text((pad + 16, foot_y + 10), f"AUTONOMOUS PATCHES APPLIED ({len(applied_patches)} surgical .rscene fixes):", fill=(125, 211, 252), font=f_mono)
    y_cursor = foot_y + 34
    for idx, p in enumerate(applied_patches[:6], 1):
        line_txt = f"  [{idx}] {p['code']} (L{p['line']} {p['kind']}): {p['summary']}"
        draw.text((pad + 16, y_cursor), line_txt, fill=(224, 234, 248), font=f_small)
        y_cursor += 20

    out_p = Path(out_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_p)
    return str(out_p.resolve())


def self_heal_rscene(
    scene_text: str | None = None,
    scene_path: str | Path | None = None,
    asset_root: str | Path | None = None,
    max_iterations: int = 3,
    out_rscene: str | Path | None = None,
    before_after_png: str | Path | None = None,
    compare_frame: int | None = None,
    binary: str | Path = NATIVE_BIN,
) -> dict[str, Any]:
    """Closed-loop autonomous `.rscene` self-healing: render -> audit -> patch -> re-render -> verify."""
    if scene_text is None:
        if scene_path is None:
            raise ValueError("self_heal_rscene requires scene_text or scene_path")
        sp = Path(scene_path)
        if not sp.exists():
            raise FileNotFoundError(f"scene_path not found: {sp}")
        scene_text = sp.read_text(encoding="utf-8")
        if asset_root is None:
            asset_root = sp.resolve().parent

    # Initial render + perceptual audit
    parsed_init = parse_rscene(scene_text, asset_root=asset_root)
    step = max(1, parsed_init.duration // 30) if parsed_init.duration > 30 else 1
    sample_idx = list(range(0, parsed_init.duration, step))
    if parsed_init.duration > 0 and (parsed_init.duration - 1) not in sample_idx:
        sample_idx.append(parsed_init.duration - 1)

    before_frames, _ = render_rscene_frames_native(scene_text, frames_to_render=sample_idx, asset_root=asset_root, binary=binary)
    before_audit = audit_video(rscene_text=scene_text, asset_root=asset_root, frames_override=before_frames)

    cur_scene = scene_text
    cur_audit = before_audit
    cur_frames = before_frames
    all_patches: list[dict[str, Any]] = []
    iterations_run = 0

    for _ in range(max(1, max_iterations)):
        actionable = [r for r in cur_audit["recommendations"] if r["severity"] in ("critical", "warning")]
        if not actionable:
            break
        patched_scene, patches = apply_auto_patches(cur_scene, cur_audit, asset_root=asset_root)
        if not patches or patched_scene == cur_scene:
            break
        iterations_run += 1
        all_patches.extend(patches)
        cur_scene = patched_scene
        cur_frames, _ = render_rscene_frames_native(cur_scene, frames_to_render=sample_idx, asset_root=asset_root, binary=binary)
        cur_audit = audit_video(rscene_text=cur_scene, asset_root=asset_root, frames_override=cur_frames)

    if out_rscene is not None:
        op = Path(out_rscene)
        op.parent.mkdir(parents=True, exist_ok=True)
        op.write_text(cur_scene, encoding="utf-8")

    # Pick middle frame for before/after visual diff & PNG
    mid_pos = len(before_frames) // 2
    if compare_frame is not None:
        best_pos = min(range(len(before_frames)), key=lambda i: abs(before_frames[i][0] - compare_frame))
        mid_pos = best_pos
    cmp_frame_idx = before_frames[mid_pos][0]
    before_rgb = before_frames[mid_pos][1]
    after_rgb = cur_frames[mid_pos][1]
    frame_diff = diff_frames(before_rgb, after_rgb)

    png_path = None
    if before_after_png is not None:
        png_path = render_before_after_png(
            before_rgb=before_rgb,
            after_rgb=after_rgb,
            before_audit=before_audit,
            after_audit=cur_audit,
            applied_patches=all_patches,
            out_path=before_after_png,
            frame_index=cmp_frame_idx,
        )

    score_before = before_audit["quality_score"]
    score_after = cur_audit["quality_score"]
    return {
        "ok": True,
        "iterations": iterations_run,
        "score_before": score_before,
        "grade_before": before_audit["grade"],
        "score_after": score_after,
        "grade_after": cur_audit["grade"],
        "score_delta": round(score_after - score_before, 1),
        "improved": score_after > score_before,
        "patches_applied_count": len(all_patches),
        "applied_patches": all_patches,
        "before_summary": before_audit["summary"],
        "after_summary": cur_audit["summary"],
        "before_pillars": before_audit["pillar_scores"],
        "after_pillars": cur_audit["pillar_scores"],
        "visual_diff_midframe": frame_diff,
        "before_after_png": png_path,
        "patched_rscene_path": str(Path(out_rscene).resolve()) if out_rscene else None,
        "patched_scene": cur_scene,
        "before_audit": before_audit,
        "after_audit": cur_audit,
    }


def make_defective_demo_scene() -> str:
    """Construct a realistic HD .rscene exhibiting 5 real-world broadcast defects for self-heal proof."""
    return """RSCENE 4
# Deliberately Defective Broadcast Scene (Strike F Self-Healing Proof)
# Defects:
#  1. Blown-out overexposed BG + clipping GLOW flooding >45% of frame to pure white
#  2. Clipped / off-margin title violating left & top 5% title-safe boundaries + low contrast on white
#  3. Low-contrast dark-gray TEXT on dark slate RECT card (WCAG ~1.2:1 FAIL)
#  4. Two overlapping TEXT lines colliding vertically inside the card
#  5. Missing opening FADE (abrupt hard start on frame 0)
CONFIG 1280 720 30 24
BG 0 24 254 254 255 248 250 255
GLOW 0 24 640 300 620 255 255 255 255
RECT 0 24 220 210 220 210 840 310 22 22 26 42 245 0
TEXT 0 24 210 10 10 5 225 230 242 0 "REMOTION RATTLE LIVE STUDIO"
TEXT 0 24 640 270 270 4 44 50 68 0 "LOW CONTRAST CARD SUBTITLE"
TEXT 0 24 640 390 390 4 235 242 255 0 "OVERLAPPING CALLOUT ONE"
TEXT 0 24 640 400 400 4 125 211 252 0 "OVERLAPPING CALLOUT TWO"
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Closed-Loop Self-Healing .rscene Auto-Patcher")
    ap.add_argument("--rscene", help="Path to input .rscene (uses built-in defective demo when omitted)")
    ap.add_argument("--out-rscene", help="Write healed .rscene here")
    ap.add_argument("--before-after-png", help="Write Before vs. After visual proof PNG here")
    ap.add_argument("--report-json", help="Write full JSON report here")
    ap.add_argument("--max-iterations", type=int, default=2)
    args = ap.parse_args(argv)

    scene_text = None if args.rscene else make_defective_demo_scene()
    res = self_heal_rscene(
        scene_text=scene_text,
        scene_path=args.rscene,
        max_iterations=args.max_iterations,
        out_rscene=args.out_rscene,
        before_after_png=args.before_after_png,
    )
    if args.report_json:
        rp = Path(args.report_json)
        rp.parent.mkdir(parents=True, exist_ok=True)
        compact = {k: v for k, v in res.items() if k not in ("before_audit", "after_audit")}
        rp.write_text(json.dumps(compact, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "ok": res["ok"],
                "iterations": res["iterations"],
                "score_before": res["score_before"],
                "grade_before": res["grade_before"],
                "score_after": res["score_after"],
                "grade_after": res["grade_after"],
                "score_delta": res["score_delta"],
                "patches_applied_count": res["patches_applied_count"],
                "applied_patches": res["applied_patches"],
                "before_after_png": res["before_after_png"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
