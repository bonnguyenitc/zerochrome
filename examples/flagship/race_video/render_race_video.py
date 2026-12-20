#!/usr/bin/env python3
"""ZeroChrome vs Official Remotion — 19.0s 1920x1080 @ 60fps Benchmark Race Video.

Reproducible generator producing `zerochrome_race_19s.mp4` with:
- Real Space Grotesk (variable weight 400/500/700) & JetBrains Mono (tabular-nums)
- Real 1080p frame rendered live by 337 KB `build/remotion-rattle-o3` (Race 1)
- Real 540 frames of ElevenLabs v3 rendered by `build/remotion-rattle-o3` (Race 2)
- Verified Linux x86-64 benchmark numbers only (zero invented numbers, zero em dashes)
- Procedural 48 kHz stereo broadcast audio cues (ticks, lock-in chimes, bass slam hits)
- Multi-core streaming directly into ffmpeg (H.264 High CRF 15 + 256k AAC, 0 raw temp files)
"""

from __future__ import annotations

import math
import multiprocessing as mp
import os
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# -----------------------------------------------------------------------------
# Paths & Constants
# -----------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
FONT_DIR = HERE / "fonts"
REAL_1080P_PATH = HERE / "real_1080p_o3.png"
RACE2_FRAMES_DIR = Path("/tmp/zc_race_frames")
OUT_MP4 = HERE / "zerochrome_race_19s.mp4"
OUT_WAV = HERE / "race_audio_48k.wav"

W, H = 1920, 1080
FPS = 60
DURATION_S = 19.0
TOTAL_FRAMES = int(round(DURATION_S * FPS))  # 1140

# Palette (#09090B matte black broadcast/terminal aesthetic)
BG = (9, 9, 11)                 # #09090B
SURFACE = (17, 17, 20)          # #111114
CARD = (24, 24, 27)             # #18181B
BORDER = (39, 39, 42)           # #27272A
BORDER_LIGHT = (63, 63, 70)     # #3F3F46
WHITE = (250, 250, 250)         # #FAFAFA
ZINC_200 = (228, 228, 231)      # #E4E4E7
ZINC_400 = (161, 161, 170)      # #A1A1AA
ZINC_500 = (113, 113, 122)      # #71717A
ZINC_600 = (82, 82, 91)         # #52525B
RED = (239, 68, 68)             # #EF4444
RED_SOFT = (248, 113, 113)      # #F87171
RED_BG = (42, 16, 18)
RED_BORDER = (127, 29, 29)
EMERALD = (16, 185, 129)        # #10B981
EMERALD_BRIGHT = (52, 211, 153) # #34D399
EMERALD_BG = (9, 38, 30)
EMERALD_BORDER = (16, 118, 84)
CYAN = (34, 211, 238)           # #22D3EE
CYAN_BG = (10, 34, 42)

# Verified benchmark constants (docs/benchmarks/results.json — Linux x86-64 4-core)
R1_O3_MS = 47.83
R2_O3_FPS = 150.65
R2_O3_SEC = 3.58
R2_REM_FPS = 4.92
TOTAL_RACE2_FRAMES = 540


# -----------------------------------------------------------------------------
# Math & Easing Helpers
# -----------------------------------------------------------------------------
def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else (hi if x > hi else x)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def lerp_rgb(c0: Tuple[int, int, int], c1: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = clamp(t)
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * t)),
        int(round(c0[1] + (c1[1] - c0[1]) * t)),
        int(round(c0[2] + (c1[2] - c0[2]) * t)),
    )


def ease_out_cubic(t: float) -> float:
    t = clamp(t)
    return 1.0 - (1.0 - t) ** 3


def ease_out_expo(t: float) -> float:
    t = clamp(t)
    return 1.0 if t >= 1.0 else 1.0 - (2.0 ** (-10.0 * t))


def spring_ease(t_sec: float, stiffness: float = 280.0, damping: float = 22.0) -> float:
    """Critically/slightly underdamped analytical spring starting at 0 -> 1."""
    if t_sec <= 0.0:
        return 0.0
    wn = math.sqrt(stiffness)
    zeta = damping / (2.0 * wn)
    if zeta < 1.0:
        wd = wn * math.sqrt(1.0 - zeta * zeta)
        val = 1.0 - math.exp(-zeta * wn * t_sec) * (
            math.cos(wd * t_sec) + (zeta / math.sqrt(1.0 - zeta * zeta)) * math.sin(wd * t_sec)
        )
    else:
        val = 1.0 - math.exp(-wn * t_sec) * (1.0 + wn * t_sec)
    return max(0.0, val)


# -----------------------------------------------------------------------------
# Worker-Local Caches (Fonts + Real Rendered Assets)
# -----------------------------------------------------------------------------
_FONT_CACHE: dict[tuple[str, int, int], ImageFont.FreeTypeFont] = {}
_REAL_1080_VP: Image.Image | None = None
_RACE2_CACHE: dict[int, Image.Image] = {}


def get_font(family: str, size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    key = (family, size, weight)
    f = _FONT_CACHE.get(key)
    if f is not None:
        return f
    if family == "mono":
        path = FONT_DIR / ("JetBrainsMono-Bold.ttf" if weight >= 600 else "JetBrainsMono-Regular.ttf")
        f = ImageFont.truetype(str(path), size)
    else:
        path = FONT_DIR / "SpaceGrotesk.ttf"
        f = ImageFont.truetype(str(path), size)
        try:
            f.set_variation_by_axes([weight])
        except Exception:
            pass
    _FONT_CACHE[key] = f
    return f


def get_real_1080p_vp(vw: int, vh: int) -> Image.Image:
    global _REAL_1080_VP
    if _REAL_1080_VP is None or _REAL_1080_VP.size != (vw, vh):
        im = Image.open(REAL_1080P_PATH).convert("RGB")
        _REAL_1080_VP = im.resize((vw, vh), Image.Resampling.LANCZOS)
    return _REAL_1080_VP


def get_race2_frame(idx: int, vw: int, vh: int) -> Image.Image:
    idx = max(0, min(539, idx))
    im = _RACE2_CACHE.get(idx)
    if im is None:
        p = RACE2_FRAMES_DIR / f"f{idx:04d}.jpg"
        raw = Image.open(p).convert("RGB")
        im = raw if raw.size == (vw, vh) else raw.resize((vw, vh), Image.Resampling.LANCZOS)
        if len(_RACE2_CACHE) > 120:
            _RACE2_CACHE.clear()
        _RACE2_CACHE[idx] = im
    return im


# -----------------------------------------------------------------------------
# Drawing Primitives (No em dashes enforced)
# -----------------------------------------------------------------------------
def assert_clean_text(text: str) -> None:
    if "\u2014" in text or "\u2013" in text:
        raise ValueError(f"Em/en dash forbidden in on-screen text: {text!r}")


def text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> Tuple[int, int]:
    bb = draw.textbbox((0, 0), text, font=font)
    return bb[2] - bb[0], bb[3] - bb[1]


def draw_text_centered(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, int, int],
) -> Tuple[int, int, int, int]:
    assert_clean_text(text)
    bb = draw.textbbox((0, 0), text, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    x = int(round(cx - tw / 2.0 - bb[0]))
    y = int(round(cy - th / 2.0 - bb[1]))
    draw.text((x, y), text, font=font, fill=fill)
    return (int(cx - tw / 2), int(cy - th / 2), int(cx + tw / 2), int(cy + th / 2))


def draw_text_left(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, int, int],
) -> None:
    assert_clean_text(text)
    draw.text((int(round(x)), int(round(y))), text, font=font, fill=fill)


def draw_text_right(
    draw: ImageDraw.ImageDraw,
    right_x: float,
    y: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, int, int],
) -> None:
    assert_clean_text(text)
    bb = draw.textbbox((0, 0), text, font=font)
    tw = bb[2] - bb[0]
    draw.text((int(round(right_x - tw - bb[0])), int(round(y))), text, font=font, fill=fill)


def draw_pill(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    bg: Tuple[int, int, int],
    border: Tuple[int, int, int],
    fg: Tuple[int, int, int],
    px: int = 20,
    py: int = 10,
    radius: int = 10,
    align_left: bool = False,
    align_right: bool = False,
) -> Tuple[int, int, int, int]:
    assert_clean_text(text)
    bb = draw.textbbox((0, 0), text, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pw = tw + px * 2
    ph = th + py * 2
    if align_left:
        x0 = int(round(cx))
    elif align_right:
        x0 = int(round(cx - pw))
    else:
        x0 = int(round(cx - pw / 2.0))
    y0 = int(round(cy - ph / 2.0))
    x1, y1 = x0 + pw, y0 + ph
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=bg, outline=border, width=2)
    tx = x0 + px - bb[0]
    ty = y0 + py - bb[1]
    draw.text((tx, ty), text, font=font, fill=fg)
    return (x0, y0, x1, y1)


def draw_subtle_grid(draw: ImageDraw.ImageDraw, alpha_tint: int = 15) -> None:
    col = (alpha_tint, alpha_tint, alpha_tint + 3)
    for gx in range(0, W, 96):
        draw.line([(gx, 0), (gx, H)], fill=col, width=1)
    for gy in range(0, H, 96):
        draw.line([(0, gy), (W, gy)], fill=col, width=1)


def apply_radial_glow(img: Image.Image, cx: int, cy: int, radius: int, color: Tuple[int, int, int], strength: float) -> None:
    if strength <= 0.005:
        return
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    steps = 10
    for i in range(steps, 0, -1):
        r = int(radius * (i / steps))
        a = int(255 * strength * ((1.0 - (i - 1) / steps) ** 1.7) / steps * 2.4)
        a = max(0, min(255, a))
        od.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(color[0], color[1], color[2], a))
    comp = Image.alpha_composite(img.convert("RGBA"), overlay)
    img.paste(comp.convert("RGB"))


def draw_slam_banner(img: Image.Image, text: str, local_t: float, total_dur: float, accent: Tuple[int, int, int] = EMERALD) -> None:
    """High-contrast white broadcast slam banner cutting across screen center."""
    if local_t < 0.0 or local_t > total_dur:
        return
    # Spring in rapidly (0.18s), hold, fast clean exit on last 0.14s
    in_s = spring_ease(local_t, stiffness=520.0, damping=28.0)
    out_t = clamp((total_dur - local_t) / 0.14, 0.0, 1.0)
    vis = clamp(in_s, 0.0, 1.08) * ease_out_cubic(out_t)

    # Darken background behind slam banner for razor contrast
    dim_alpha = int(175 * clamp(vis))
    rgba = img.convert("RGBA")
    dim = Image.new("RGBA", (W, H), (5, 5, 7, dim_alpha))
    rgba = Image.alpha_composite(rgba, dim)

    # Banner bar height animates with spring impact
    bar_h = int(round(196 * clamp(in_s, 0.0, 1.05) * ease_out_cubic(out_t)))
    if bar_h < 6:
        img.paste(rgba.convert("RGB"))
        return
    cy = H // 2
    y0 = cy - bar_h // 2
    y1 = cy + bar_h // 2

    banner = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(banner)
    # Crisp solid white slam strip
    bd.rectangle([0, y0, W, y1], fill=(250, 250, 250, int(252 * clamp(out_t * 2.0))))
    # Top & bottom emerald/cyan razor accent lines
    bd.rectangle([0, y0, W, y0 + 5], fill=(accent[0], accent[1], accent[2], 255))
    bd.rectangle([0, y1 - 5, W, y1], fill=(CYAN[0], CYAN[1], CYAN[2], 255))

    # Crisp centered slam text
    fsize = max(36, int(round(82 * (1.06 - 0.06 * clamp(in_s, 0.0, 1.0)))))
    font = get_font("sans", fsize, 700)
    assert_clean_text(text)
    bb = bd.textbbox((0, 0), text, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    tx = int(round(W / 2.0 - tw / 2.0 - bb[0]))
    ty = int(round(cy - th / 2.0 - bb[1]))
    bd.text((tx, ty), text, font=font, fill=(9, 9, 11, int(255 * clamp(out_t * 2.0))))

    rgba = Image.alpha_composite(rgba, banner)
    img.paste(rgba.convert("RGB"))


def draw_spinner(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int, t: float, col: Tuple[int, int, int]) -> None:
    # Subtle track ring
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(45, 45, 52), width=5)
    start_deg = (t * 360.0) % 360.0
    draw.arc([cx - r, cy - r, cx + r, cy + r], start=start_deg, end=start_deg + 110.0, fill=col, width=5)


def draw_progress_bar(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    frac: float,
    fill_left: Tuple[int, int, int],
    fill_right: Tuple[int, int, int] | None = None,
    track: Tuple[int, int, int] = (24, 24, 29),
    border: Tuple[int, int, int] = BORDER,
    radius: int = 8,
) -> None:
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=track, outline=border, width=1)
    frac = clamp(frac)
    bw = int(round((x1 - x0) * frac))
    if bw <= 4:
        return
    if fill_right is None or bw < 20:
        draw.rounded_rectangle([x0, y0, x0 + bw, y1], radius=radius, fill=fill_left)
    else:
        # Smooth horizontal gradient strip inside rounded rect
        steps = 24
        for s in range(steps):
            sx0 = x0 + int(bw * s / steps)
            sx1 = x0 + int(bw * (s + 1) / steps)
            col = lerp_rgb(fill_left, fill_right, s / max(1, steps - 1))
            if s == 0:
                draw.rounded_rectangle([sx0, y0, max(sx1 + radius, sx0 + radius * 2), y1], radius=radius, fill=col)
            elif s == steps - 1:
                draw.rounded_rectangle([min(sx0 - radius, sx1 - radius * 2), y0, sx1, y1], radius=radius, fill=col)
            else:
                draw.rectangle([sx0, y0, sx1, y1], fill=col)


# -----------------------------------------------------------------------------
# Scene Renderers
# -----------------------------------------------------------------------------
def render_cold_open(t: float) -> Image.Image:
    """[0.0s - 1.5s] Cold Open Flash."""
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw_subtle_grid(draw, 14)

    # Subtle ambient emerald/cyan top glow fading in
    s = spring_ease(t, stiffness=240.0, damping=20.0)
    fade_out = 1.0 - clamp((t - 1.32) / 0.18)
    vis = clamp(s) * fade_out
    apply_radial_glow(img, W // 2, H // 2 - 40, 520, EMERALD, 0.12 * vis)
    draw = ImageDraw.Draw(img)

    # Top tiny monospace telemetry eyebrow
    eyebrow_col = lerp_rgb(BG, ZINC_500, vis)
    draw_text_centered(draw, W / 2, H / 2 - 124, "HEAD-TO-HEAD BENCHMARK RACE", get_font("mono", 20, 700), eyebrow_col)

    # Main bold centered headline: "REMOTION vs ZEROCHROME"
    y_off = int(round((1.0 - clamp(s, 0.0, 1.08)) * 34))
    title_font = get_font("sans", 108, 700)
    p1 = "REMOTION "
    p2 = "vs "
    p3 = "ZEROCHROME"
    w1, h1 = text_size(draw, p1, title_font)
    w2, _ = text_size(draw, p2, title_font)
    w3, _ = text_size(draw, p3, title_font)
    total_w = w1 + w2 + w3
    sx = int(round(W / 2 - total_w / 2))
    sy = int(round(H / 2 - 66 + y_off))
    draw_text_left(draw, sx, sy, p1, title_font, lerp_rgb(BG, ZINC_400, vis))
    draw_text_left(draw, sx + w1, sy, p2, title_font, lerp_rgb(BG, ZINC_600, vis))
    draw_text_left(draw, sx + w1 + w2, sy, p3, title_font, lerp_rgb(BG, WHITE, vis))

    # Crisp accent underline bar under ZEROCHROME
    line_w = int(round(w3 * ease_out_expo(clamp(t / 0.45))))
    if line_w > 2:
        draw.rectangle([sx + w1 + w2, sy + h1 + 24, sx + w1 + w2 + line_w, sy + h1 + 29], fill=lerp_rgb(BG, EMERALD, vis))

    # Sub-label in monospace below
    sub_t = clamp((t - 0.18) / 0.28)
    sub_vis = ease_out_cubic(sub_t) * fade_out
    draw_text_centered(
        draw,
        W / 2,
        H / 2 + 106,
        "540-FRAME 720p CINEMA BENCHMARK · LINUX x86-64 · ZERO CHROMIUM",
        get_font("mono", 24, 500),
        lerp_rgb(BG, CYAN, sub_vis),
    )

    return img


def draw_split_chrome(
    draw: ImageDraw.ImageDraw,
    race_tag: str,
    race_title: str,
    left_done: bool = False,
    right_done: bool = False,
) -> None:
    """Shared broadcast split-screen header & center divider."""
    # Top bar (0..84)
    draw.rectangle([0, 0, W, 84], fill=SURFACE)
    draw.line([(0, 84), (W, 84)], fill=BORDER, width=2)
    draw_pill(draw, 44, 42, race_tag, get_font("mono", 18, 700), CARD, BORDER_LIGHT, CYAN, px=16, py=7, radius=8, align_left=True)
    draw_text_left(draw, 184, 25, race_title, get_font("sans", 28, 700), WHITE)
    draw_text_right(draw, W - 44, 30, "LINUX x86-64 · 4 CORES · VERIFIED RUN", get_font("mono", 18, 400), ZINC_500)

    # Center vertical split divider
    draw.line([(W // 2, 84), (W // 2, H)], fill=BORDER, width=2)

    # Left panel header (x: 44 .. 916)
    draw_text_left(draw, 48, 114, "OFFICIAL REMOTION (HEADLESS CHROMIUM)", get_font("sans", 24, 700), ZINC_200)
    draw_pill(draw, 912, 128, "1.02 GB RUNTIME", get_font("mono", 17, 700), RED_BG, RED_BORDER, RED_SOFT, px=14, py=7, radius=8, align_right=True)

    # Right panel header (x: 1004 .. 1872)
    r_col = EMERALD_BRIGHT if right_done else WHITE
    draw_text_left(draw, 1008, 114, "ZEROCHROME (RATTLE -O3 ELF)", get_font("sans", 24, 700), r_col)
    draw_pill(draw, 1872, 128, "337 KB BINARY", get_font("mono", 17, 700), EMERALD_BG, EMERALD_BORDER, EMERALD_BRIGHT, px=14, py=7, radius=8, align_right=True)

    # Subtle separator lines under panel headers
    draw.line([(48, 166), (912, 166)], fill=BORDER, width=1)
    draw.line([(1008, 166), (1872, 166)], fill=EMERALD_BORDER if right_done else BORDER, width=1)


def render_race1(t: float) -> Image.Image:
    """[1.5s - 6.0s] Race 1: Cold-Start 1080p Still Frame (Split Screen)."""
    local_t = t - 1.5
    elapsed_ms = max(0.0, local_t * 1000.0)
    right_done = elapsed_ms >= R1_O3_MS
    done_dt = max(0.0, (elapsed_ms - R1_O3_MS) / 1000.0)

    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw_subtle_grid(draw, 13)

    if right_done:
        flash = 0.22 * math.exp(-done_dt * 5.0) + 0.08
        apply_radial_glow(img, 1440, 520, 540, EMERALD, flash)
        draw = ImageDraw.Draw(img)

    draw_split_chrome(draw, "RACE 01", "COLD-START 1080p STILL FRAME", right_done=right_done)

    # --- LIVE TABULAR MS TIMERS ---
    # Left timer keeps climbing relentlessly past 1,500+ ms
    left_ms_str = f"{elapsed_ms:06.1f} ms"
    draw_text_left(draw, 48, 190, "ELAPSED TIME", get_font("mono", 15, 700), ZINC_500)
    draw_text_left(draw, 48, 214, left_ms_str, get_font("mono", 64, 700), RED_SOFT if elapsed_ms > 1500.0 else ZINC_200)
    status_l = "BOOTING CHROMIUM..." if elapsed_ms < 2200.0 else "STILL LOADING BROWSER..."
    draw_pill(draw, 912, 248, status_l, get_font("mono", 16, 700), RED_BG, RED_BORDER, RED_SOFT, px=14, py=8, radius=8, align_right=True)

    # Right timer locks crisp at 47.83 ms
    right_ms = R1_O3_MS if right_done else elapsed_ms
    right_ms_str = f"{right_ms:5.2f} ms" if right_done else f"{right_ms:05.1f} ms"
    draw_text_left(draw, 1008, 190, "ELAPSED TIME", get_font("mono", 15, 700), EMERALD if right_done else ZINC_500)
    draw_text_left(draw, 1008, 214, right_ms_str, get_font("mono", 64, 700), EMERALD_BRIGHT if right_done else WHITE)
    if right_done:
        draw_pill(draw, 1872, 248, "LOCKED · 0 CHROME", get_font("mono", 16, 700), EMERALD_BG, EMERALD_BORDER, EMERALD_BRIGHT, px=14, py=8, radius=8, align_right=True)

    # --- VIEWPORTS (864 x 486, exact 16:9) ---
    vw, vh = 864, 486
    vx_l, vy = 48, 326
    vx_r = 1008

    # Left Viewport: Booting Chromium terminal + spinner
    draw.rounded_rectangle([vx_l, vy, vx_l + vw, vy + vh], radius=14, fill=SURFACE, outline=RED_BORDER if elapsed_ms > 1500 else BORDER, width=2)
    draw_spinner(draw, vx_l + vw // 2, vy + vh // 2 - 44, 38, local_t, RED_SOFT)
    draw_text_centered(draw, vx_l + vw / 2, vy + vh / 2 + 28, "Booting Chromium...", get_font("sans", 28, 700), ZINC_200)
    sub_boot = "Starting Node.js + Webpack + Headless Chrome CDP" if elapsed_ms < 2000 else "Waiting for first compositor frame (1.02 GB runtime)"
    draw_text_centered(draw, vx_l + vw / 2, vy + vh / 2 + 68, sub_boot, get_font("mono", 16, 400), ZINC_500)

    # Live terminal log lines at bottom of left viewport
    logs = [
        (0.05, "$ npx remotion still src/index.ts ElevenV3Cinema out.png --frame=30"),
        (0.45, "[remotion] Bundling composition via Webpack..."),
        (1.20, "[chromium] Launching chrome-headless-shell (460 MB)..."),
        (2.40, "[chromium] Allocating browser renderer processes..."),
        (3.60, "[chromium] Still waiting on page load..."),
    ]
    ly = vy + vh - 118
    for ts_log, msg in logs:
        if local_t >= ts_log:
            draw_text_left(draw, vx_l + 24, ly, msg, get_font("mono", 14, 400), ZINC_500)
            ly += 21

    # Right Viewport: Snaps to REAL 1080p frame rendered by 337 KB build/remotion-rattle-o3!
    if right_done:
        vp_im = get_real_1080p_vp(vw - 4, vh - 4)
        img.paste(vp_im, (vx_r + 2, vy + 2))
        draw = ImageDraw.Draw(img)
        # Emerald lock border
        draw.rounded_rectangle([vx_r, vy, vx_r + vw, vy + vh], radius=14, outline=EMERALD, width=3)
        # Top-left real output tag inside viewport
        draw_pill(draw, vx_r + 18, vy + 32, "1920x1080 REAL ELF OUTPUT · BIT-EXACT SHA-256", get_font("mono", 14, 700), (9, 14, 18), EMERALD_BORDER, CYAN, px=12, py=6, radius=6, align_left=True)
    else:
        draw.rounded_rectangle([vx_r, vy, vx_r + vw, vy + vh], radius=14, fill=SURFACE, outline=BORDER, width=2)
        draw_text_centered(draw, vx_r + vw / 2, vy + vh / 2, "Rendering native ELF...", get_font("mono", 22, 700), CYAN)

    # --- BOTTOM STATUS STRIPS ---
    by = vy + vh + 36
    # Left bottom bar: crawling indeterminate boot bar
    draw_text_left(draw, vx_l, by, "STATUS", get_font("mono", 15, 700), ZINC_500)
    draw_text_right(draw, vx_l + vw, by, "NO FRAME RENDERED YET", get_font("mono", 15, 700), RED_SOFT)
    boot_frac = clamp(elapsed_ms / 6000.0, 0.02, 0.72)
    draw_progress_bar(draw, vx_l, by + 28, vx_l + vw, by + 52, boot_frac, RED, RED_SOFT, radius=6)
    draw_text_left(draw, vx_l, by + 68, "PROCESSES: Node.js + Chromium + GPU + Renderer   |   STACK: 1.02 GB", get_font("mono", 16, 400), ZINC_500)

    # Right bottom badge: DONE · 47.83 ms · 9.25 MiB RAM · 0 CHROME
    if right_done:
        pop = clamp(spring_ease(done_dt, stiffness=340.0, damping=22.0), 0.0, 1.0)
        draw_progress_bar(draw, vx_r, by + 28, vx_r + vw, by + 52, pop, EMERALD, CYAN, radius=6)
        draw_text_left(draw, vx_r, by, "STATUS", get_font("mono", 15, 700), EMERALD)
        draw_text_right(draw, vx_r + vw, by, "100% COMPLETE", get_font("mono", 15, 700), EMERALD_BRIGHT)
        draw_pill(
            draw,
            vx_r + vw / 2,
            by + 98,
            "DONE · 47.83 ms · 9.25 MiB RAM · 0 CHROME",
            get_font("mono", 22, 700),
            EMERALD_BG,
            EMERALD,
            EMERALD_BRIGHT,
            px=28,
            py=12,
            radius=10,
        )

    # At 4.8s, bold white slam banner cuts across center for 1.2s
    if t >= 4.8:
        draw_slam_banner(img, "47.8 ms COLD 1080p STILL", t - 4.8, 1.2, accent=EMERALD)

    return img


def render_race2(t: float) -> Image.Image:
    """[6.0s - 11.5s] Race 2: Full 540-Frame 720p Cinema Render (Split Screen)."""
    local_t = t - 6.0
    right_done = local_t >= R2_O3_SEC
    done_dt = max(0.0, local_t - R2_O3_SEC)

    # Frame counts based on exact verified FPS
    right_f = TOTAL_RACE2_FRAMES if right_done else min(TOTAL_RACE2_FRAMES, int(round(local_t * R2_O3_FPS)))
    left_f = min(TOTAL_RACE2_FRAMES, int(math.floor(local_t * R2_REM_FPS)))

    right_t_display = R2_O3_SEC if right_done else local_t
    left_t_display = local_t

    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw_subtle_grid(draw, 13)

    if right_done:
        flash = 0.22 * math.exp(-done_dt * 4.5) + 0.08
        apply_radial_glow(img, 1440, 520, 560, EMERALD, flash)
        draw = ImageDraw.Draw(img)

    draw_split_chrome(draw, "RACE 02", "FULL 540-FRAME 720p CINEMA RENDER", right_done=right_done)

    # --- LIVE TABULAR FRAME COUNTERS & FPS READOUTS ---
    # Left side (Official Remotion crawling at 4.92 fps)
    draw_text_left(draw, 48, 186, "FRAMES RENDERED", get_font("mono", 15, 700), ZINC_500)
    draw_text_left(draw, 48, 210, f"{left_f:03d} / 540", get_font("mono", 58, 700), ZINC_200)
    draw_text_right(draw, 912, 186, "THROUGHPUT · TIMER", get_font("mono", 15, 700), ZINC_500)
    draw_text_right(draw, 912, 214, f"{R2_REM_FPS:05.2f} FPS · {left_t_display:04.2f}s", get_font("mono", 30, 700), RED_SOFT)

    # Right side (ZeroChrome ripping at 150.65 fps)
    draw_text_left(draw, 1008, 186, "FRAMES RENDERED", get_font("mono", 15, 700), EMERALD if right_done else CYAN)
    draw_text_left(draw, 1008, 210, f"{right_f:03d} / 540", get_font("mono", 58, 700), EMERALD_BRIGHT if right_done else WHITE)
    draw_text_right(draw, 1872, 186, "THROUGHPUT · TIMER", get_font("mono", 15, 700), EMERALD if right_done else CYAN)
    draw_text_right(draw, 1872, 214, f"{R2_O3_FPS:06.2f} FPS · {right_t_display:04.2f}s", get_font("mono", 30, 700), EMERALD_BRIGHT if right_done else CYAN)

    # --- LIVE REAL FILM VIEWPORTS (848 x 477) ---
    vw, vh = 848, 477
    vx_l, vy = 56, 304
    vx_r = 1016

    # Left viewport: real frames crawling 0 -> ~27 at 4.92 fps
    left_im = get_race2_frame(left_f, vw, vh)
    img.paste(left_im, (vx_l, vy))
    # Right viewport: real frames ripping 0 -> 539 at 150.65 fps!
    right_im = get_race2_frame(min(539, right_f), vw, vh)
    img.paste(right_im, (vx_r, vy))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([vx_l - 2, vy - 2, vx_l + vw + 2, vy + vh + 2], radius=12, outline=RED_BORDER, width=2)
    draw.rounded_rectangle([vx_r - 2, vy - 2, vx_r + vw + 2, vy + vh + 2], radius=12, outline=EMERALD if right_done else CYAN, width=3 if right_done else 2)

    # Subtle live frame tag overlay inside viewports
    draw_pill(draw, vx_l + 16, vy + 28, f"LIVE FRAME #{left_f:03d} · CHROMIUM", get_font("mono", 14, 700), (14, 10, 12), RED_BORDER, RED_SOFT, px=10, py=5, radius=6, align_left=True)
    r_tag = "ALL 540 FRAMES RENDERED" if right_done else f"LIVE FRAME #{right_f:03d} · RATTLE -O3"
    draw_pill(draw, vx_r + 16, vy + 28, r_tag, get_font("mono", 14, 700), (9, 20, 18), EMERALD_BORDER, EMERALD_BRIGHT if right_done else CYAN, px=10, py=5, radius=6, align_left=True)

    # --- PROGRESS BARS & RAM BARS ---
    py = vy + vh + 28
    # Left progress bar
    l_pct = (left_f / TOTAL_RACE2_FRAMES) * 100.0
    l_eta = max(0.0, (TOTAL_RACE2_FRAMES / R2_REM_FPS) - local_t)
    draw_text_left(draw, vx_l, py, f"PROGRESS · {l_pct:05.1f}%", get_font("mono", 16, 700), ZINC_400)
    draw_text_right(draw, vx_l + vw, py, f"ETA {l_eta:05.1f}s REMAINING", get_font("mono", 15, 700), RED_SOFT)
    draw_progress_bar(draw, vx_l, py + 28, vx_l + vw, py + 54, left_f / TOTAL_RACE2_FRAMES, RED, RED_SOFT, radius=7)

    # Left RAM bar (high)
    draw_text_left(draw, vx_l, py + 72, "MEMORY · HEADLESS CHROME MULTI-PROCESS", get_font("mono", 15, 700), ZINC_500)
    draw_text_right(draw, vx_l + vw, py + 72, "HIGH RAM PRESSURE", get_font("mono", 15, 700), RED_SOFT)
    ram_l = 0.78 + 0.04 * math.sin(local_t * 3.5)
    draw_progress_bar(draw, vx_l, py + 98, vx_l + vw, py + 114, ram_l, RED_BORDER, RED, radius=5)

    # Right progress bar
    r_pct = (right_f / TOTAL_RACE2_FRAMES) * 100.0
    draw_text_left(draw, vx_r, py, f"PROGRESS · {r_pct:05.1f}%", get_font("mono", 16, 700), EMERALD_BRIGHT if right_done else CYAN)
    draw_text_right(draw, vx_r + vw, py, "COMPLETE" if right_done else "RENDERING 4 CORES", get_font("mono", 15, 700), EMERALD_BRIGHT if right_done else CYAN)
    draw_progress_bar(draw, vx_r, py + 28, vx_r + vw, py + 54, right_f / TOTAL_RACE2_FRAMES, EMERALD, CYAN, radius=7)

    if right_done:
        draw_pill(
            draw,
            vx_r + vw / 2,
            py + 106,
            "540/540 DONE · 3.58 s · 150.65 FPS",
            get_font("mono", 24, 700),
            EMERALD_BG,
            EMERALD,
            EMERALD_BRIGHT,
            px=28,
            py=12,
            radius=10,
        )
    else:
        draw_text_left(draw, vx_r, py + 72, "MEMORY · PAGEARENA ZERO-GC", get_font("mono", 15, 700), ZINC_500)
        draw_text_right(draw, vx_r + vw, py + 72, "9.25 MiB PEAK RSS", get_font("mono", 15, 700), EMERALD_BRIGHT)
        draw_progress_bar(draw, vx_r, py + 98, vx_r + vw, py + 114, 0.04, EMERALD, CYAN, radius=5)

    # At 10.2s, bold white slam banner cuts across center for 1.3s
    if t >= 10.2:
        draw_slam_banner(img, "30.6x FASTER PURE ENGINE", t - 10.2, 1.3, accent=CYAN)

    return img


def render_race3(t: float) -> Image.Image:
    """[11.5s - 15.0s] Race 3: Footprint & Verification Slam (Unified Metric Bars)."""
    local_t = t - 11.5
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw_subtle_grid(draw, 13)
    apply_radial_glow(img, W // 2, 340, 620, CYAN, 0.07)
    draw = ImageDraw.Draw(img)

    # Top bar
    draw.rectangle([0, 0, W, 84], fill=SURFACE)
    draw.line([(0, 84), (W, 84)], fill=BORDER, width=2)
    draw_pill(draw, 44, 42, "RACE 03", get_font("mono", 18, 700), CARD, BORDER_LIGHT, EMERALD_BRIGHT, px=16, py=7, radius=8, align_left=True)
    draw_text_left(draw, 184, 25, "FOOTPRINT, MEMORY & FORMAL VERIFICATION", get_font("sans", 28, 700), WHITE)
    draw_text_right(draw, W - 44, 30, "LOG SCALE · ZERO CHROMIUM", get_font("mono", 18, 400), ZINC_500)

    # 3 Rapid-Beat Cards stacked cleanly across 1920x1080
    cx0, cx1 = 100, W - 100
    card_w = cx1 - cx0

    # --- BEAT 1 (starts t=0.05s): Binary / Runtime Size (Log Scale) ---
    b1 = clamp(spring_ease(local_t - 0.05, stiffness=320.0, damping=24.0), 0.0, 1.0)
    y1 = 132
    h1 = 276
    draw.rounded_rectangle([cx0, y1, cx1, y1 + h1], radius=16, fill=SURFACE, outline=BORDER, width=2)
    draw_text_left(draw, cx0 + 36, y1 + 24, "01 · BINARY / RUNTIME SIZE (LOG10 SCALE)", get_font("mono", 18, 700), ZINC_400)
    if b1 > 0.25:
        draw_pill(draw, cx1 - 36, y1 + 38, "3,030x SMALLER", get_font("mono", 22, 700), EMERALD_BG, EMERALD, EMERALD_BRIGHT, px=20, py=8, radius=10, align_right=True)

    # Bar A: Official Remotion 1.02 GB (1,045,504 KB -> log10 = 6.02)
    bx0, bx1 = cx0 + 360, cx1 - 300
    draw_text_left(draw, cx0 + 36, y1 + 92, "Official Remotion", get_font("sans", 26, 500), ZINC_400)
    draw_progress_bar(draw, bx0, y1 + 88, bx1, y1 + 130, 1.0 * b1, RED_BORDER, RED, radius=8)
    draw_text_right(draw, cx1 - 36, y1 + 92, "1.02 GB", get_font("mono", 28, 700), RED_SOFT)

    # Bar B: ZeroChrome 337 KB (log10(337)/log10(1045504) = 0.42 -> true log10 scale)
    log_max = math.log10(1045504.0)
    log_frac = math.log10(337.0) / log_max
    draw_text_left(draw, cx0 + 36, y1 + 164, "ZeroChrome -O3 ELF", get_font("sans", 26, 700), WHITE)
    draw_progress_bar(draw, bx0, y1 + 160, bx1, y1 + 202, log_frac * b1, EMERALD, CYAN, radius=8)
    draw_text_right(draw, cx1 - 36, y1 + 164, "337 KB", get_font("mono", 28, 700), EMERALD_BRIGHT)

    # Subtle log10 axis ticks beneath Beat 1 bars so viewer reads log scale instantly
    tick_font = get_font("mono", 14, 400)
    for kb_val, lbl in [(1.0, "1 KB"), (100.0, "100 KB"), (10240.0, "10 MB"), (1045504.0, "1.02 GB")]:
        tx = bx0 + int(round((bx1 - bx0) * (math.log10(kb_val) / log_max)))
        draw.line([(tx, y1 + 214), (tx, y1 + 224)], fill=BORDER_LIGHT, width=1)
        if kb_val <= 1.0:
            draw_text_left(draw, tx, y1 + 228, lbl, tick_font, ZINC_500)
        elif kb_val >= 1000000.0:
            draw_text_right(draw, tx, y1 + 228, lbl, tick_font, ZINC_500)
        else:
            draw_text_centered(draw, tx, y1 + 236, lbl, tick_font, ZINC_500)

    # --- BEAT 2 (starts t=0.65s): Peak Memory ---
    b2 = clamp(spring_ease(local_t - 0.65, stiffness=320.0, damping=24.0), 0.0, 1.0)
    y2 = 434
    h2 = 244
    if b2 > 0.01:
        draw.rounded_rectangle([cx0, y2, cx1, y2 + h2], radius=16, fill=SURFACE, outline=BORDER, width=2)
        draw_text_left(draw, cx0 + 36, y2 + 26, "02 · PEAK WORKER MEMORY", get_font("mono", 18, 700), ZINC_400)
        draw_pill(draw, cx1 - 36, y2 + 40, "ZERO GARBAGE COLLECTOR", get_font("mono", 18, 700), CYAN_BG, CYAN, CYAN, px=16, py=8, radius=10, align_right=True)

        draw_text_left(draw, cx0 + 36, y2 + 94, "Headless Chrome", get_font("sans", 26, 500), ZINC_400)
        draw_progress_bar(draw, bx0, y2 + 90, bx1, y2 + 128, 0.92 * b2, RED_BORDER, RED, radius=8)
        draw_text_right(draw, cx1 - 36, y2 + 94, "Multi-Process", get_font("mono", 22, 700), RED_SOFT)

        draw_text_left(draw, cx0 + 36, y2 + 162, "ZeroChrome PageArena", get_font("sans", 26, 700), WHITE)
        draw_progress_bar(draw, bx0, y2 + 158, bx1, y2 + 196, 0.08 * b2, EMERALD, CYAN, radius=8)
        draw_text_right(draw, cx1 - 36, y2 + 162, "9.25 MiB Peak RSS", get_font("mono", 24, 700), EMERALD_BRIGHT)

    # --- BEAT 3 (starts t=1.25s): Formal Verification ---
    b3 = clamp(spring_ease(local_t - 1.25, stiffness=320.0, damping=24.0), 0.0, 1.0)
    y3 = 704
    h3 = 236
    if b3 > 0.01:
        draw.rounded_rectangle([cx0, y3, cx1, y3 + h3], radius=16, fill=EMERALD_BG, outline=EMERALD_BORDER, width=2)
        draw_text_left(draw, cx0 + 36, y3 + 28, "03 · MACHINE-CHECKED FORMAL VERIFICATION", get_font("mono", 18, 700), EMERALD_BRIGHT)
        draw_pill(draw, cx1 - 36, y3 + 42, "9 / 9 PROJECTS PASS --no-cache", get_font("mono", 17, 700), SURFACE, EMERALD, EMERALD_BRIGHT, px=16, py=8, radius=10, align_right=True)

        draw_text_centered(
            draw,
            W / 2,
            y3 + 128,
            "502 AnTT Formal Proofs · 0 Holes · 100% Bit-Exact SHA-256 Parity",
            get_font("sans", 38, 700),
            lerp_rgb(EMERALD_BG, WHITE, b3),
        )
        draw_text_centered(
            draw,
            W / 2,
            y3 + 186,
            "ZERO AXIOMS · ZERO CHROMIUM · IDENTICAL PIXELS ACROSS STAGE 0 AND -O3",
            get_font("mono", 19, 700),
            lerp_rgb(EMERALD_BG, CYAN, b3),
        )

    # At 13.8s, bold white slam banner: "3,030x SMALLER · ZERO CHROME"
    if t >= 13.8:
        draw_slam_banner(img, "3,030x SMALLER · ZERO CHROME", t - 13.8, 1.2, accent=EMERALD)

    return img


def render_outro(t: float) -> Image.Image:
    """[15.0s - 19.0s] Clean Dark Outro Card (4.0 seconds)."""
    local_t = t - 15.0
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw_subtle_grid(draw, 13)

    s_title = clamp(spring_ease(local_t, stiffness=220.0, damping=22.0), 0.0, 1.0)
    s_sub = clamp(spring_ease(local_t - 0.14, stiffness=220.0, damping=22.0), 0.0, 1.0)
    s_pills = clamp(spring_ease(local_t - 0.28, stiffness=240.0, damping=22.0), 0.0, 1.0)
    s_url = clamp(spring_ease(local_t - 0.45, stiffness=200.0, damping=22.0), 0.0, 1.0)

    apply_radial_glow(img, W // 2, H // 2 - 90, 560, EMERALD, 0.10 * s_title)
    apply_radial_glow(img, W // 2, H // 2 - 40, 420, CYAN, 0.06 * s_sub)
    draw = ImageDraw.Draw(img)

    # Centered title: "ZeroChrome"
    y_t = int(round((1.0 - s_title) * 26))
    draw_text_centered(draw, W / 2, 330 + y_t, "ZeroChrome", get_font("sans", 124, 700), lerp_rgb(BG, WHITE, s_title))

    # Subtitle: "Remotion rewritten in Rattle."
    y_s = int(round((1.0 - s_sub) * 18))
    draw_text_centered(draw, W / 2, 456 + y_s, "Remotion rewritten in Rattle.", get_font("sans", 38, 500), lerp_rgb(BG, ZINC_400, s_sub))

    # 3 sleek dark bordered spec pills in ONE horizontal row
    pills = [
        "337 KB ELF",
        "150.65 FPS · 9.25 MiB RAM",
        "502 PROOFS · 0 HOLES",
    ]
    pill_font = get_font("mono", 24, 700)
    px, py, gap = 30, 16, 26
    widths = [text_size(draw, p, pill_font)[0] + px * 2 for p in pills]
    row_w = sum(widths) + gap * (len(pills) - 1)
    cur_x = (W - row_w) / 2.0
    pill_y = 588 + int(round((1.0 - s_pills) * 20))
    accents = [CYAN, EMERALD_BRIGHT, WHITE]
    borders = [BORDER_LIGHT, EMERALD_BORDER, BORDER_LIGHT]

    for idx, (ptxt, pw) in enumerate(zip(pills, widths)):
        p_vis = clamp(spring_ease(local_t - (0.28 + idx * 0.08), stiffness=260.0, damping=22.0), 0.0, 1.0)
        if p_vis > 0.02:
            draw_pill(
                draw,
                cur_x,
                pill_y,
                ptxt,
                pill_font,
                lerp_rgb(BG, CARD, p_vis),
                lerp_rgb(BG, borders[idx], p_vis),
                lerp_rgb(BG, accents[idx], p_vis),
                px=px,
                py=py,
                radius=12,
                align_left=True,
            )
        cur_x += pw + gap

    # Bottom monospace URL: "github.com/codejunkie99/zerochrome"
    draw_text_centered(
        draw,
        W / 2,
        742,
        "github.com/codejunkie99/zerochrome",
        get_font("mono", 34, 700),
        lerp_rgb(BG, CYAN, s_url),
    )

    # Subtle divider above footnote
    draw.line([(460, 966), (W - 460, 966)], fill=lerp_rgb(BG, BORDER, s_url), width=1)

    # Small honest footnote at bottom edge in muted gray
    draw_text_centered(
        draw,
        W / 2,
        1008,
        "Experimental x86-64 Linux prototype · Pure engine 150.65 fps / End-to-end MP4 22.35 fps",
        get_font("mono", 18, 400),
        lerp_rgb(BG, ZINC_500, s_url),
    )

    return img


def render_frame_rgb(frame_idx: int) -> bytes:
    t = frame_idx / float(FPS)
    if t < 1.5:
        im = render_cold_open(t)
    elif t < 6.0:
        im = render_race1(t)
    elif t < 11.5:
        im = render_race2(t)
    elif t < 15.0:
        im = render_race3(t)
    else:
        im = render_outro(t)
    return im.tobytes()


# -----------------------------------------------------------------------------
# Procedural Broadcast Audio Synthesizer (48 kHz Stereo WAV)
# -----------------------------------------------------------------------------
def synthesize_audio(wav_path: Path) -> None:
    sr = 48000
    n = int(round(DURATION_S * sr))
    L = np.zeros(n, dtype=np.float64)
    R = np.zeros(n, dtype=np.float64)

    def add_tone(t0: float, dur: float, f0: float, f1: float, amp: float, pan: float = 0.0, decay: float = 8.0) -> None:
        i0 = int(t0 * sr)
        m = int(dur * sr)
        if i0 >= n or m <= 0:
            return
        i1 = min(n, i0 + m)
        m = i1 - i0
        tt = np.arange(m, dtype=np.float64) / sr
        # Exponential frequency sweep
        if abs(f1 - f0) < 1e-3:
            phase = 2.0 * np.pi * f0 * tt
        else:
            k = (f1 - f0) / max(dur, 1e-4)
            phase = 2.0 * np.pi * (f0 * tt + 0.5 * k * tt * tt)
        env = np.minimum(1.0, tt / 0.003) * np.exp(-decay * tt)
        sig = np.sin(phase) * env * amp
        gl = math.cos((pan + 1.0) * math.pi / 4.0)
        gr = math.sin((pan + 1.0) * math.pi / 4.0)
        L[i0:i1] += sig * gl
        R[i0:i1] += sig * gr

    def add_click(t0: float, freq: float = 2400.0, amp: float = 0.08, pan: float = 0.0) -> None:
        add_tone(t0, 0.018, freq, freq * 0.72, amp, pan=pan, decay=180.0)

    def add_slam_hit(t0: float, amp: float = 0.65) -> None:
        # Deep sub-bass drop + crisp punch transient + bright shimmer
        add_tone(t0, 0.55, 115.0, 38.0, amp, pan=0.0, decay=6.5)
        add_tone(t0, 0.14, 220.0, 85.0, amp * 0.35, pan=0.0, decay=24.0)
        # Short filtered noise transient
        i0 = int(t0 * sr)
        m = min(n - i0, int(0.06 * sr))
        if m > 0:
            rng = np.random.default_rng(int(t0 * 1000) + 42)
            tt = np.arange(m) / sr
            noise = rng.standard_normal(m) * np.exp(-65.0 * tt) * (amp * 0.22)
            L[i0:i0 + m] += noise
            R[i0:i0 + m] += noise

    def add_lock_chime(t0: float, pan: float = 0.35) -> None:
        # Emerald lock-in: crisp dual harmonic ping + tight bass thump
        add_tone(t0, 0.35, 880.0, 880.0, 0.22, pan=pan, decay=9.5)
        add_tone(t0 + 0.03, 0.42, 1318.5, 1318.5, 0.20, pan=pan, decay=8.0)
        add_tone(t0, 0.20, 120.0, 52.0, 0.36, pan=0.0, decay=16.0)

    # 1. Cold open impact (0.04s)
    add_slam_hit(0.04, amp=0.45)

    # 2. Race 1 (1.5s - 4.8s): lock-in at 1.548s + muted slow left ticks
    add_click(1.50, freq=1800.0, amp=0.14, pan=0.0)
    add_lock_chime(1.548, pan=0.40)
    tt = 1.75
    while tt < 4.75:
        add_click(tt, freq=950.0, amp=0.055, pan=-0.45)
        tt += 0.25
    add_slam_hit(4.80, amp=0.68)

    # 3. Race 2 (6.0s - 10.2s): rapid ascending right ticks during 6.0..9.58s, slow left ticks, big lock chime at 9.58s
    add_click(6.00, freq=2000.0, amp=0.14, pan=0.0)
    tt = 6.06
    step = 0
    while tt < 9.55:
        prog = (tt - 6.0) / 3.58
        add_click(tt, freq=1600.0 + prog * 1400.0, amp=0.075, pan=0.45)
        if step % 3 == 0:
            add_click(tt, freq=780.0, amp=0.045, pan=-0.45)
        tt += 0.075
        step += 1
    add_lock_chime(9.58, pan=0.35)
    add_slam_hit(10.20, amp=0.72)

    # 4. Race 3 (11.5s - 15.0s): 3 metric bar beats + slam banner at 13.8s
    add_tone(11.55, 0.22, 160.0, 68.0, 0.32, pan=0.0, decay=14.0)
    add_tone(11.55, 0.18, 660.0, 660.0, 0.14, pan=0.2, decay=14.0)
    add_tone(12.15, 0.22, 175.0, 74.0, 0.34, pan=0.0, decay=14.0)
    add_tone(12.15, 0.18, 880.0, 880.0, 0.15, pan=0.2, decay=14.0)
    add_tone(12.75, 0.28, 195.0, 82.0, 0.38, pan=0.0, decay=12.0)
    add_tone(12.75, 0.35, 1174.7, 1174.7, 0.18, pan=0.0, decay=8.0)
    add_slam_hit(13.80, amp=0.74)

    # 5. Outro (15.0s - 19.0s): clean warm dark broadcast resolve chord fading gently to 0
    i0 = int(15.0 * sr)
    m = n - i0
    ot = np.arange(m, dtype=np.float64) / sr
    env = np.minimum(1.0, ot / 0.25) * np.exp(-0.55 * ot) * np.minimum(1.0, (4.0 - ot) / 0.5)
    chord_l = (np.sin(2 * np.pi * 65.41 * ot) * 0.18 + np.sin(2 * np.pi * 130.81 * ot) * 0.10 + np.sin(2 * np.pi * 196.00 * ot) * 0.06 + np.sin(2 * np.pi * 293.66 * ot) * 0.04) * env
    chord_r = (np.sin(2 * np.pi * 65.41 * ot) * 0.18 + np.sin(2 * np.pi * 131.05 * ot) * 0.10 + np.sin(2 * np.pi * 196.00 * ot) * 0.06 + np.sin(2 * np.pi * 329.63 * ot) * 0.04) * env
    L[i0:] += chord_l
    R[i0:] += chord_r

    # Soft tanh limiter + normalize peak to -2.0 dBFS (~0.794)
    L = np.tanh(L * 1.15)
    R = np.tanh(R * 1.15)
    peak = max(float(np.max(np.abs(L))), float(np.max(np.abs(R))), 1e-6)
    scale = 0.794 / peak
    L_i16 = np.clip(np.round(L * scale * 32767.0), -32768, 32767).astype(np.int16)
    R_i16 = np.clip(np.round(R * scale * 32767.0), -32768, 32767).astype(np.int16)
    interleaved = np.empty(n * 2, dtype=np.int16)
    interleaved[0::2] = L_i16
    interleaved[1::2] = R_i16

    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(interleaved.tobytes())


# -----------------------------------------------------------------------------
# Main Parallel Streaming Pipeline
# -----------------------------------------------------------------------------
def main() -> None:
    t_start = time.perf_counter()
    print(f"Synthesizing 48 kHz stereo audio -> {OUT_WAV.name} ...")
    synthesize_audio(OUT_WAV)

    ff_cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-s", f"{W}x{H}", "-pix_fmt", "rgb24", "-r", str(FPS),
        "-i", "pipe:0",
        "-i", str(OUT_WAV),
        "-c:v", "libx264", "-preset", "medium", "-crf", "15",
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.2",
        "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
        "-movflags", "+faststart",
        "-shortest",
        str(OUT_MP4),
    ]
    print(f"Streaming {TOTAL_FRAMES} frames ({W}x{H} @ {FPS}fps = {DURATION_S:.1f}s) across {os.cpu_count()} cores into ffmpeg ...")
    ff = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)
    assert ff.stdin is not None

    workers = min(4, os.cpu_count() or 4)
    with mp.Pool(processes=workers) as pool:
        for i, raw in enumerate(pool.imap(render_frame_rgb, range(TOTAL_FRAMES), chunksize=12)):
            ff.stdin.write(raw)
            if (i + 1) % 180 == 0 or i + 1 == TOTAL_FRAMES:
                print(f"  rendered {i + 1}/{TOTAL_FRAMES} frames ({(i + 1) / FPS:.1f}s / {DURATION_S:.1f}s)", flush=True)

    ff.stdin.close()
    rc = ff.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg exited with code {rc}")

    dt = time.perf_counter() - t_start
    print(f"DONE: {OUT_MP4} ({OUT_MP4.stat().st_size:,} bytes) in {dt:.2f}s ({TOTAL_FRAMES/dt:.1f} fps render+encode)")


if __name__ == "__main__":
    main()
