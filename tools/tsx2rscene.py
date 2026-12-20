#!/usr/bin/env python3
"""Compile Remotion-style TSX or structured JSON compositions into v4 .rscene DSL.

Supports:
  1. Remotion-style TSX/JSX files containing:
       <Composition width={640} height={360} fps={30} durationInFrames={150} />
       <Sequence from={0} durationInFrames={60}>...</Sequence>
       <AbsoluteFill style={{ background: 'linear-gradient(#0e0a26, #040818)' }} />
       <Img src="logo.png" mask="circle" style={{ left: 260, top: 60, width: 120, height: 120 }} />
       <Audio src="track.mp3" startFrom={0} volume={0.9} pan={50} />
       <Text> / <VText> / <div> / <h1> / <h2> / <p> text nodes
       <Mesh3D kind="cube|octahedron|pyramid|diamond|gridfloor" ... />
       <LightLeak seed={7} warm="#f59e0b" cool="#22d3ee" intensity={140} />
       <Noise seed={11} scale={4} colorA="#7c3aed" colorB="#22d3ee" alpha={90} />
       <ColorGrade lut="cinematic|linear-dark|cyber-neon|warm-film|noir|none" vignette={35} />
       <Caption start={0} end={30}>Timed caption text</Caption>
       <Rect />, <Circle />, <Star />, <Ring />, <Bar />, <Glow />, <Blur />
  2. Structured JSON composition files (--input comp.json --out out.rscene)

Automatically converts referenced .png/.jpg/.jpeg/.webp images to lossless
RGBA QOI (`.qoi`, via PIL or ffmpeg) at native resolution with full alpha,
and .mp3/.aac/.m4a/.ogg/.flac audio to 44.1 kHz 16-bit stereo WAV (via
ffmpeg) when the source files exist on disk. Also emits `VIDEO` (for
`<Video>` / `<OffthreadVideo>`) and the v4.5/v5 `SPRITE`, `FADE`, `GRAIN`,
`MESH_BG`, `ORB`, `HEX_RADAR`, `WAVEFORM`, `RAIN`, `SPARKLE` and `SCORE`
directives.

Pure Python 3 stdlib (optional PIL / ffmpeg for media conversion).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


NAMED_COLORS: dict[str, tuple[int, int, int, int]] = {
    "white": (248, 250, 252, 255),
    "black": (8, 10, 18, 255),
    "red": (239, 68, 68, 255),
    "green": (16, 185, 129, 255),
    "blue": (59, 130, 246, 255),
    "cyan": (34, 211, 238, 255),
    "violet": (124, 58, 237, 255),
    "purple": (139, 92, 246, 255),
    "indigo": (99, 102, 241, 255),
    "emerald": (16, 185, 129, 255),
    "amber": (245, 158, 11, 255),
    "yellow": (250, 204, 21, 255),
    "orange": (249, 115, 22, 255),
    "pink": (236, 72, 153, 255),
    "rose": (244, 63, 94, 255),
    "slate": (148, 163, 184, 255),
    "gray": (156, 163, 175, 255),
    "grey": (156, 163, 175, 255),
    "gold": (250, 204, 21, 255),
    "teal": (20, 184, 166, 255),
    "transparent": (0, 0, 0, 0),
}

EASE_MAP: dict[str, int] = {
    "0": 0,
    "linear": 0,
    "1": 1,
    "quad": 1,
    "quadout": 1,
    "quad_out": 1,
    "easeout": 1,
    "2": 2,
    "cubic": 2,
    "cubicio": 2,
    "cubic_io": 2,
    "cubicinout": 2,
    "easeinout": 2,
    "3": 3,
    "spring": 3,
    "snappy": 3,
    "4": 4,
    "smooth": 4,
    "smoothstep": 4,
}

MESH_KIND_MAP: dict[str, int] = {
    "0": 0,
    "cube": 0,
    "box": 0,
    "1": 1,
    "octahedron": 1,
    "octa": 1,
    "2": 2,
    "pyramid": 2,
    "tetra": 2,
    "3": 3,
    "diamond": 3,
    "gem": 3,
    "bipyramid": 3,
    "4": 4,
    "gridfloor": 4,
    "grid_floor": 4,
    "grid": 4,
    "floor": 4,
}

LUT_PRESET_MAP: dict[str, int] = {
    "0": 0,
    "none": 0,
    "off": 0,
    "1": 1,
    "cinematic": 1,
    "cinematictealorange": 1,
    "cinematic_teal_orange": 1,
    "tealorange": 1,
    "teal_orange": 1,
    "teal-orange": 1,
    "2": 2,
    "lineardark": 2,
    "linear_dark": 2,
    "linear-dark": 2,
    "dark": 2,
    "3": 3,
    "cyberneon": 3,
    "cyber_neon": 3,
    "cyber-neon": 3,
    "neon": 3,
    "cyber": 3,
    "4": 4,
    "warmfilm": 4,
    "warm_film": 4,
    "warm-film": 4,
    "warm": 4,
    "film": 4,
    "5": 5,
    "noirmono": 5,
    "noir_mono": 5,
    "noir-mono": 5,
    "noir": 5,
    "mono": 5,
    "bw": 5,
}

WAVEFORM_MAP: dict[str, int] = {
    "0": 0,
    "sine": 0,
    "sin": 0,
    "1": 1,
    "triangle": 1,
    "tri": 1,
    "2": 2,
    "saw": 2,
    "sawtooth": 2,
    "3": 3,
    "noise": 3,
}

IMAGE_CONVERT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff"}
NATIVE_IMAGE_EXTS = {".ppm", ".bmp", ".qoi"}
AUDIO_CONVERT_EXTS = {".mp3", ".aac", ".m4a", ".ogg", ".flac", ".opus", ".webm"}


def clamp_int(val: Any, lo: int, hi: int, default: int = 0) -> int:
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def positive_int(val: Any, default: int) -> int:
    """Parse a positive unbounded integer (no upper clamp; only >= 1)."""
    if val is None:
        return default
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(1, n)


def encode_qoi_rgba(width: int, height: int, rgba: bytes) -> bytes:
    """Encode raw RGBA pixels to a spec-compliant lossless QOI file (channels=4).

    Uses only QOI_OP_RGBA (0xFF + r g b a) for changed pixels and QOI_OP_RUN
    (0xC0 | (run-1), run 1..62) for repeats of the previous pixel, plus the
    8-byte QOI end marker. Both op chunks are decoded by remotion_media qoi.rt.
    """
    if width <= 0 or height <= 0:
        raise ValueError("QOI dimensions must be positive")
    total = width * height
    need = total * 4
    if len(rgba) < need:
        raise ValueError(f"RGBA buffer too short: have {len(rgba)}, need {need}")
    out = bytearray()
    out.extend(b"qoif")
    out.extend(struct.pack(">IIBB", width, height, 4, 0))
    mv = memoryview(rgba)
    prev_r, prev_g, prev_b, prev_a = 0, 0, 0, 255
    run = 0
    for i in range(total):
        off = i * 4
        r = mv[off]
        g = mv[off + 1]
        b = mv[off + 2]
        a = mv[off + 3]
        if r == prev_r and g == prev_g and b == prev_b and a == prev_a:
            run += 1
            if run == 62:
                out.append(0xC0 | (run - 1))
                run = 0
            continue
        if run > 0:
            out.append(0xC0 | (run - 1))
            run = 0
        out.append(0xFF)
        out.extend((r, g, b, a))
        prev_r, prev_g, prev_b, prev_a = r, g, b, a
    if run > 0:
        out.append(0xC0 | (run - 1))
    out.extend(b"\x00\x00\x00\x00\x00\x00\x00\x01")
    return bytes(out)


def sanitize_text(text: str) -> str:
    cleaned = str(text).replace('"', "'").replace("\r", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_ease(val: Any, default: int = 1) -> int:
    if isinstance(val, (int, float)):
        return clamp_int(val, 0, 4, default)
    if isinstance(val, str):
        key = re.sub(r"[\s\-]+", "_", val.strip().lower())
        if key in EASE_MAP:
            return EASE_MAP[key]
        key_compact = key.replace("_", "")
        if key_compact in EASE_MAP:
            return EASE_MAP[key_compact]
    return default


def parse_mesh_kind(val: Any, default: int = 0) -> int:
    if isinstance(val, (int, float)):
        return clamp_int(val, 0, 4, default)
    if isinstance(val, str):
        key = re.sub(r"[\s\-]+", "", val.strip().lower())
        return MESH_KIND_MAP.get(key, default)
    return default


def parse_lut_preset(val: Any, default: int = 1) -> int:
    if isinstance(val, (int, float)):
        return clamp_int(val, 0, 5, default)
    if isinstance(val, str):
        key = val.strip().lower()
        if key in LUT_PRESET_MAP:
            return LUT_PRESET_MAP[key]
        compact = re.sub(r"[\s\-_]+", "", key)
        return LUT_PRESET_MAP.get(compact, default)
    return default


def parse_waveform(val: Any, default: int = 0) -> int:
    if isinstance(val, (int, float)):
        return clamp_int(val, 0, 3, default)
    if isinstance(val, str):
        return WAVEFORM_MAP.get(val.strip().lower(), default)
    return default


def parse_color(val: Any, default: tuple[int, int, int, int] = (248, 250, 252, 255)) -> tuple[int, int, int, int]:
    """Parse hex, rgb()/rgba(), named CSS color, or [r,g,b(,a)] list into (r,g,b,a)."""
    if val is None:
        return default
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        r = clamp_int(val[0], 0, 255, default[0])
        g = clamp_int(val[1], 0, 255, default[1])
        b = clamp_int(val[2], 0, 255, default[2])
        a = clamp_int(val[3], 0, 255, 255) if len(val) >= 4 else 255
        return (r, g, b, a)
    if not isinstance(val, str):
        return default

    s = val.strip().lower()
    if s in NAMED_COLORS:
        return NAMED_COLORS[s]

    if s.startswith("#"):
        h = s[1:]
        if len(h) == 3:
            try:
                return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), 255)
            except ValueError:
                return default
        if len(h) == 6:
            try:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
            except ValueError:
                return default
        if len(h) == 8:
            try:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16))
            except ValueError:
                return default

    m = re.match(r"rgba?\s*\(\s*([^)]+)\)", s)
    if m:
        parts = [p.strip() for p in re.split(r"[,/]", m.group(1)) if p.strip()]
        if len(parts) >= 3:
            r = clamp_int(parts[0], 0, 255, default[0])
            g = clamp_int(parts[1], 0, 255, default[1])
            b = clamp_int(parts[2], 0, 255, default[2])
            a = 255
            if len(parts) >= 4:
                try:
                    af = float(parts[3])
                    a = clamp_int(af * 255 if af <= 1.0 else af, 0, 255, 255)
                except ValueError:
                    a = 255
            return (r, g, b, a)

    return default


def parse_gradient_or_color(
    val: Any,
    default_top: tuple[int, int, int] = (14, 10, 38),
    default_bot: tuple[int, int, int] = (4, 8, 24),
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Extract (top_rgb, bottom_rgb) from a CSS linear-gradient or solid color."""
    if isinstance(val, str) and "gradient" in val.lower():
        color_tokens = re.findall(r"#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)", val)
        if len(color_tokens) >= 2:
            c1 = parse_color(color_tokens[0])
            c2 = parse_color(color_tokens[-1])
            return ((c1[0], c1[1], c1[2]), (c2[0], c2[1], c2[2]))
    c = parse_color(val, (*default_top, 255))
    if val is None:
        return (default_top, default_bot)
    c2 = (max(0, c[0] - 10), max(0, c[1] - 10), max(0, c[2] - 14))
    return ((c[0], c[1], c[2]), c2)


def parse_px(val: Any, default: int = 0) -> int:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return int(round(val))
    s = str(val).strip().lower()
    if s.endswith("px"):
        s = s[:-2].strip()
    elif s.endswith("%"):
        return default
    try:
        return int(round(float(s)))
    except ValueError:
        return default


def parse_alpha(val: Any, default: int = 255) -> int:
    if val is None:
        return default
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    if 0.0 <= f <= 1.0:
        return clamp_int(f * 255.0, 0, 255, default)
    return clamp_int(f, 0, 255, default)


def parse_scale_pct(val: Any, default: int = 100) -> int:
    """Parse a scale as percent: 1.0 / 0.5 style factors become 100 / 50, values > 10 are percent."""
    if val is None:
        return default
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    if f <= 0.0:
        return default
    if f <= 10.0:
        return max(1, int(round(f * 100.0)))
    return max(1, int(round(f)))


def parse_rate_pct(val: Any, default: int = 100) -> int:
    """Parse playback rate: 1.0x -> 100%, 2x -> 200%, values > 10 are percent."""
    if val is None:
        return default
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    if f <= 0.0:
        return default
    if f <= 10.0:
        return max(1, int(round(f * 100.0)))
    return max(1, int(round(f)))


def truthy_flag(val: Any) -> int:
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        return 1 if val else 0
    if isinstance(val, str):
        return 1 if val.strip().lower() in ("1", "true", "yes", "on", "loop", "looped") else 0
    return 0


def parse_volume_pct(val: Any, default: int = 100, hi: int = 200) -> int:
    if val is None:
        return default
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    if 0.0 <= f <= 2.0:
        f *= 100.0
    return clamp_int(f, 0, hi, default)


def parse_mask(mask_val: Any, border_radius: Any = None) -> int:
    """Return v4 IMG_MASK integer: 0=None, 1=Circle, >1=RoundedRect(radius)."""
    if mask_val is not None:
        if isinstance(mask_val, (int, float)):
            return max(0, int(mask_val))
        s = str(mask_val).strip().lower()
        if s in ("circle", "round", "avatar", "50%", "1"):
            return 1
        if s in ("none", "0", ""):
            return 0
        if s in ("rounded", "roundedrect", "rounded_rect", "card"):
            return 16
        m = re.match(r"rounded(?:rect)?\s*\(\s*(\d+)\s*\)", s)
        if m:
            return max(2, int(m.group(1)))
        if s.isdigit():
            return int(s)
    if border_radius is not None:
        s = str(border_radius).strip().lower()
        if s == "50%" or s == "9999px":
            return 1
        r = parse_px(border_radius, 0)
        if r >= 2:
            return r
    return 0


IMAGE_EXTS_FOR_VIDEO_CHECK = {".png", ".jpg", ".jpeg", ".qoi", ".bmp", ".webp", ".gif"}


class AssetConverter:
    """Auto-converts raster images -> lossless RGBA .qoi and compressed audio -> 44.1kHz 16-bit WAV."""

    def __init__(
        self,
        source_dir: Path,
        assets_out_dir: Path,
        convert: bool = True,
        max_image_dim: int | None = 8192,
    ) -> None:
        self.source_dir = source_dir
        self.assets_out_dir = assets_out_dir
        self.convert = convert
        self.max_image_dim = max_image_dim
        self._cache: dict[str, str] = {}
        self._video_totals: dict[str, int] = {}

    def _resolve_input(self, raw_src: str) -> Path | None:
        p = Path(raw_src)
        if p.is_file():
            return p.resolve()
        candidate = (self.source_dir / raw_src).resolve()
        if candidate.is_file():
            return candidate
        return None

    def _probe_image_dims(self, src_path: Path) -> tuple[int, int] | None:
        if shutil.which("ffprobe"):
            cmd = [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=p=0:s=x",
                str(src_path),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                m = re.match(r"\s*(\d+)\s*x\s*(\d+)", res.stdout)
                if m:
                    w, h = int(m.group(1)), int(m.group(2))
                    if w > 0 and h > 0:
                        return (w, h)
        return None

    def resolve_image(self, raw_src: str) -> str:
        if not raw_src:
            return raw_src
        key = f"img:{raw_src}"
        if key in self._cache:
            return self._cache[key]

        src_path = self._resolve_input(raw_src)
        ext = Path(raw_src).suffix.lower()

        if src_path is None:
            self._cache[key] = raw_src
            return raw_src

        if ext in NATIVE_IMAGE_EXTS or not self.convert or ext not in IMAGE_CONVERT_EXTS:
            out = str(src_path)
            self._cache[key] = out
            return out

        self.assets_out_dir.mkdir(parents=True, exist_ok=True)
        out_qoi = (self.assets_out_dir / f"{src_path.stem}.qoi").resolve()

        max_dim = self.max_image_dim if (self.max_image_dim and self.max_image_dim > 0) else 0
        converted = False
        width = 0
        height = 0
        rgba: bytes | None = None

        try:
            from PIL import Image

            with Image.open(src_path) as im:
                rgba_im = im.convert("RGBA")
                if max_dim and (rgba_im.width > max_dim or rgba_im.height > max_dim):
                    rgba_im.thumbnail((max_dim, max_dim), Image.LANCZOS)
                width, height = rgba_im.size
                rgba = rgba_im.tobytes()
            if rgba is not None and width > 0 and height > 0:
                out_qoi.write_bytes(encode_qoi_rgba(width, height, rgba))
                converted = True
        except Exception:
            converted = False

        if not converted and shutil.which("ffmpeg"):
            dims = self._probe_image_dims(src_path)
            if dims is not None:
                dw, dh = dims
                tw, th = dw, dh
                if max_dim and (tw > max_dim or th > max_dim):
                    if tw >= th:
                        th = max(1, int(round(th * max_dim / tw)))
                        tw = max_dim
                    else:
                        tw = max(1, int(round(tw * max_dim / th)))
                        th = max_dim
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src_path),
                ]
                if (tw, th) != (dw, dh):
                    cmd += ["-vf", f"scale={tw}:{th}"]
                cmd += ["-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"]
                res = subprocess.run(cmd, capture_output=True)
                needed = tw * th * 4
                if res.returncode == 0 and len(res.stdout) >= needed:
                    out_qoi.write_bytes(encode_qoi_rgba(tw, th, res.stdout[:needed]))
                    converted = True

        result = str(out_qoi) if converted else str(src_path)
        if not converted:
            print(f"warning: could not convert image '{src_path}' to .qoi; emitting original path", file=sys.stderr)
        self._cache[key] = result
        return result

    @staticmethod
    def _ppm_frame_count(dir_path: Path) -> int:
        max_idx = -1
        try:
            for child in dir_path.iterdir():
                m = re.fullmatch(r"(\d+)\.ppm", child.name)
                if m and child.is_file():
                    idx = int(m.group(1))
                    if idx > max_idx:
                        max_idx = idx
        except OSError:
            return 0
        return max_idx + 1 if max_idx >= 0 else 0

    def video_frame_count(self, raw_src: str) -> int | None:
        """Returns known frame count for a VIDEO prefix (directory count or extracted MP4 frames)."""
        if not raw_src:
            return None
        self.resolve_video_prefix(raw_src)
        return self._video_totals.get(f"video:{raw_src}")

    def resolve_video_prefix(self, raw_src: str) -> str:
        """Resolve VIDEO source: PPM dirs -> prefix ending in '/'; local video files -> extracted %04d.ppm prefix."""
        if not raw_src:
            return raw_src
        key = f"video:{raw_src}"
        if key in self._cache:
            return self._cache[key]
        out = raw_src
        src_path = self._resolve_input(raw_src)
        if src_path is not None and src_path.is_dir():
            cnt = self._ppm_frame_count(src_path)
            if cnt > 0:
                self._video_totals[key] = cnt
                out = str(src_path).rstrip("/") + "/"
            else:
                out = str(src_path).rstrip("/") + "/"
        elif src_path is not None and src_path.is_file():
            ext = src_path.suffix.lower()
            if ext == ".ppm" or ext in IMAGE_EXTS_FOR_VIDEO_CHECK:
                out = str(src_path)
            elif self.convert and shutil.which("ffmpeg"):
                frames_dir = (self.assets_out_dir / f"{src_path.stem}_frames").resolve()
                frames_dir.mkdir(parents=True, exist_ok=True)
                cmd = [
                    "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                    "-i", str(src_path), "-start_number", "0", str(frames_dir / "%04d.ppm"),
                ]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
                cnt = self._ppm_frame_count(frames_dir) if res.returncode == 0 else 0
                if cnt > 0:
                    self._video_totals[key] = cnt
                    out = str(frames_dir).rstrip("/") + "/"
        self._cache[key] = out
        return out

    def resolve_audio(self, raw_src: str) -> str:
        if not raw_src:
            return raw_src
        key = f"aud:{raw_src}"
        if key in self._cache:
            return self._cache[key]

        src_path = self._resolve_input(raw_src)
        ext = Path(raw_src).suffix.lower()

        if src_path is None:
            self._cache[key] = raw_src
            return raw_src

        if ext == ".wav" or not self.convert or ext not in AUDIO_CONVERT_EXTS:
            out = str(src_path)
            self._cache[key] = out
            return out

        self.assets_out_dir.mkdir(parents=True, exist_ok=True)
        out_wav = (self.assets_out_dir / f"{src_path.stem}.wav").resolve()

        if shutil.which("ffmpeg"):
            cmd = [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(src_path),
                "-ar",
                "44100",
                "-ac",
                "2",
                "-sample_fmt",
                "s16",
                "-f",
                "wav",
                str(out_wav),
            ]
            res = subprocess.run(cmd, capture_output=True)
            if res.returncode == 0 and out_wav.is_file():
                self._cache[key] = str(out_wav)
                return str(out_wav)

        print(f"warning: could not convert audio '{src_path}' to 44.1kHz WAV; emitting original path", file=sys.stderr)
        self._cache[key] = str(src_path)
        return str(src_path)


# ==============================================================================
# Minimal balanced TSX / JSX AST parser (pure stdlib)
# ==============================================================================


@dataclass
class JsxNode:
    tag: str
    props: dict[str, Any] = field(default_factory=dict)
    children: list[JsxNode | str] = field(default_factory=list)


def strip_js_comments(src: str) -> str:
    """Strip // and /* */ comments outside string literals."""
    out: list[str] = []
    i = 0
    n = len(src)
    in_quote: str | None = None
    while i < n:
        ch = src[i]
        if in_quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            i += 2
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_js_value(expr: str) -> Any:
    """Parse a JS literal / object expression (e.g. style={{ background: '#000', top: 20 }})."""
    s = expr.strip()
    if not s:
        return None
    if s == "true":
        return True
    if s == "false":
        return False
    if s in ("null", "undefined"):
        return None
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.startswith("`") and s.endswith("`"):
        return s[1:-1]
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    if re.fullmatch(r"[+-]?\d+\.\d+", s):
        return float(s)
    if s.startswith("{") and s.endswith("}"):
        return parse_js_object(s[1:-1])
    if s.startswith("[") and s.endswith("]"):
        items = split_top_level(s[1:-1], ",")
        return [parse_js_value(it) for it in items if it.strip()]
    return s


def split_top_level(s: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    i = 0
    while i < len(s):
        ch = s[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < len(s):
                buf.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            quote = ch
            buf.append(ch)
        elif ch in "({[":
            depth += 1
            buf.append(ch)
        elif ch in ")}]":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf))
    return parts


def parse_js_object(body: str) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for entry in split_top_level(body, ","):
        entry = entry.strip()
        if not entry:
            continue
        colon_idx = -1
        quote: str | None = None
        depth = 0
        for idx, ch in enumerate(entry):
            if quote:
                if ch == quote and (idx == 0 or entry[idx - 1] != "\\"):
                    quote = None
                continue
            if ch in ('"', "'"):
                quote = ch
            elif ch in "({[":
                depth += 1
            elif ch in ")}]":
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                colon_idx = idx
                break
        if colon_idx == -1:
            continue
        raw_k = entry[:colon_idx].strip().strip('"').strip("'")
        raw_v = entry[colon_idx + 1 :].strip()
        obj[raw_k] = parse_js_value(raw_v)
    return obj


def read_balanced(src: str, pos: int, open_ch: str, close_ch: str) -> tuple[str, int]:
    """Read balanced {...} starting at pos (where src[pos] == open_ch)."""
    depth = 0
    quote: str | None = None
    i = pos
    n = len(src)
    while i < n:
        ch = src[i]
        if quote:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return src[pos + 1 : i], i + 1
        i += 1
    return src[pos + 1 :], n


def parse_jsx_attributes(attr_src: str) -> dict[str, Any]:
    props: dict[str, Any] = {}
    i = 0
    n = len(attr_src)
    while i < n:
        while i < n and attr_src[i].isspace():
            i += 1
        if i >= n:
            break
        if attr_src[i] == "{":
            # Skip spread props like {...props}
            _, i = read_balanced(attr_src, i, "{", "}")
            continue
        name_start = i
        while i < n and (attr_src[i].isalnum() or attr_src[i] in "_-$:"):
            i += 1
        name = attr_src[name_start:i]
        if not name:
            i += 1
            continue
        while i < n and attr_src[i].isspace():
            i += 1
        if i < n and attr_src[i] == "=":
            i += 1
            while i < n and attr_src[i].isspace():
                i += 1
            if i >= n:
                props[name] = True
                break
            if attr_src[i] in ('"', "'"):
                q = attr_src[i]
                i += 1
                val_start = i
                while i < n and attr_src[i] != q:
                    if attr_src[i] == "\\" and i + 1 < n:
                        i += 2
                    else:
                        i += 1
                props[name] = attr_src[val_start:i]
                i = min(n, i + 1)
            elif attr_src[i] == "{":
                inner, i = read_balanced(attr_src, i, "{", "}")
                props[name] = parse_js_value(inner)
            else:
                val_start = i
                while i < n and not attr_src[i].isspace():
                    i += 1
                props[name] = parse_js_value(attr_src[val_start:i])
        else:
            props[name] = True
    return props


KNOWN_JSX_TAGS = {
    "Composition",
    "Sequence",
    "AbsoluteFill",
    "Img",
    "Sprite",
    "Audio",
    "Score",
    "Video",
    "OffthreadVideo",
    "Text",
    "VText",
    "Fade",
    "Grain",
    "MeshBg",
    "Orb",
    "HexRadar",
    "Waveform",
    "Rain",
    "Sparkle",
    "div",
    "span",
    "h1",
    "h2",
    "h3",
    "p",
    "Mesh3D",
    "LightLeak",
    "Noise",
    "ColorGrade",
    "Lut",
    "LUT",
    "Caption",
    "Rect",
    "Circle",
    "Star",
    "Ring",
    "Bar",
    "ProgressBar",
    "Glow",
    "Blur",
    "BackdropBlur",
    "Fragment",
}


def parse_tsx_tree(raw_src: str) -> list[JsxNode]:
    """Extract a forest of JSX element nodes from a Remotion TSX/JSX file."""
    src = strip_js_comments(raw_src)
    n = len(src)
    i = 0
    stack: list[JsxNode] = []
    roots: list[JsxNode] = []

    def push_text(txt: str) -> None:
        cleaned = re.sub(r"\s+", " ", txt).strip()
        if cleaned and stack:
            stack[-1].children.append(cleaned)

    text_start = 0

    while i < n:
        if src[i] != "<":
            i += 1
            continue

        # Closing tag </Tag>
        if i + 1 < n and src[i + 1] == "/":
            m_close = re.match(r"</([A-Za-z][A-Za-z0-9_.\-]*)\s*>", src[i:])
            if m_close:
                if stack:
                    push_text(src[text_start:i])
                close_tag = m_close.group(1)
                for k in range(len(stack) - 1, -1, -1):
                    if stack[k].tag == close_tag:
                        del stack[k:]
                        break
                i += m_close.end()
                text_start = i
                continue
            i += 1
            continue

        # Opening tag <Tag ...>
        m_open = re.match(r"<([A-Za-z][A-Za-z0-9_.\-]*)(?=[\s/>])", src[i:])
        if not m_open:
            i += 1
            continue

        tag = m_open.group(1)
        if tag not in KNOWN_JSX_TAGS and not stack:
            # Avoid mis-parsing TS generics like Array<number> outside JSX
            # Only treat PascalCase or known tags as JSX roots
            if not tag[0].isupper():
                i += 1
                continue

        # Scan to matching '>' respecting quotes and {...}
        j = i + m_open.end()
        quote: str | None = None
        brace_depth = 0
        valid_tag = False
        while j < n:
            ch = src[j]
            if quote:
                if ch == "\\" and j + 1 < n:
                    j += 2
                    continue
                if ch == quote:
                    quote = None
                j += 1
                continue
            if ch in ('"', "'", "`"):
                quote = ch
                j += 1
                continue
            if ch == "{":
                brace_depth += 1
                j += 1
                continue
            if ch == "}":
                brace_depth = max(0, brace_depth - 1)
                j += 1
                continue
            if ch == ">" and brace_depth == 0:
                valid_tag = True
                break
            j += 1

        if not valid_tag:
            i += 1
            continue

        if stack:
            push_text(src[text_start:i])

        raw_attrs = src[i + m_open.end() : j].strip()
        self_closing = raw_attrs.endswith("/")
        if self_closing:
            raw_attrs = raw_attrs[:-1].strip()

        node = JsxNode(tag=tag, props=parse_jsx_attributes(raw_attrs))
        if stack:
            stack[-1].children.append(node)
        else:
            roots.append(node)

        if not self_closing:
            stack.append(node)

        i = j + 1
        text_start = i

    return roots


def extract_node_text(node: JsxNode) -> str:
    parts: list[str] = []
    for ch in node.children:
        if isinstance(ch, str):
            parts.append(ch)
        else:
            sub = extract_node_text(ch)
            if sub:
                parts.append(sub)
    return sanitize_text(" ".join(parts))


# ==============================================================================
# Compiler: TSX / JSON -> .rscene v4
# ==============================================================================


class RSceneBuilder:
    def __init__(self, converter: AssetConverter, source_name: str) -> None:
        self.converter = converter
        self.source_name = source_name
        self.width = 640
        self.height = 360
        self.fps = 30
        self.duration = 120
        self.layers: list[str] = []
        self.captions: list[str] = []
        self.audio: list[str] = []

    def set_config(self, width: Any, height: Any, fps: Any, duration: Any) -> None:
        if width is not None:
            self.width = positive_int(width, self.width)
        if height is not None:
            self.height = positive_int(height, self.height)
        if fps is not None:
            self.fps = positive_int(fps, self.fps)
        if duration is not None:
            self.duration = positive_int(duration, self.duration)

    def emit_bg(self, start: int, dur: int, bg_val: Any, top: Any = None, bottom: Any = None) -> None:
        if top is not None or bottom is not None:
            c1 = parse_color(top, (14, 10, 38, 255))
            c2 = parse_color(bottom, (4, 8, 24, 255))
            t_rgb, b_rgb = (c1[0], c1[1], c1[2]), (c2[0], c2[1], c2[2])
        else:
            t_rgb, b_rgb = parse_gradient_or_color(bg_val)
        self.layers.append(f"BG {start} {dur} {t_rgb[0]} {t_rgb[1]} {t_rgb[2]} {b_rgb[0]} {b_rgb[1]} {b_rgb[2]}")

    def emit_glow(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        cx = parse_px(props.get("cx", style.get("left", self.width // 2)), self.width // 2)
        cy = parse_px(props.get("cy", style.get("top", self.height // 2)), self.height // 2)
        rad = parse_px(props.get("radius", props.get("r", 180)), 180)
        c = parse_color(props.get("color", style.get("color", "#7c3aed")))
        alpha = parse_alpha(props.get("alpha", props.get("opacity", style.get("opacity"))), c[3] if c[3] < 255 else 115)
        self.layers.append(f"GLOW {start} {dur} {cx} {cy} {rad} {c[0]} {c[1]} {c[2]} {alpha}")

    def emit_rect(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        x0 = parse_px(props.get("x0", props.get("x", style.get("left", 64))), 64)
        y0 = parse_px(props.get("y0", props.get("y", style.get("top", 64))), 64)
        x1 = parse_px(props.get("x1", x0), x0)
        y1 = parse_px(props.get("y1", y0), y0)
        w = parse_px(props.get("width", props.get("w", style.get("width", 240))), 240)
        h = parse_px(props.get("height", props.get("h", style.get("height", 120))), 120)
        rad = parse_px(props.get("radius", props.get("rad", style.get("borderRadius", 12))), 12)
        c = parse_color(props.get("color", props.get("fill", style.get("background", style.get("backgroundColor", "#141828")))))
        alpha = parse_alpha(props.get("alpha", props.get("opacity", style.get("opacity"))), c[3] if c[3] < 255 else 210)
        ease = parse_ease(props.get("ease", props.get("easing")), 3)
        self.layers.append(f"RECT {start} {dur} {x0} {y0} {x1} {y1} {w} {h} {rad} {c[0]} {c[1]} {c[2]} {alpha} {ease}")

    def emit_circle(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        cx0 = parse_px(props.get("cx0", props.get("cx", style.get("left", self.width // 2))), self.width // 2)
        cy0 = parse_px(props.get("cy0", props.get("cy", style.get("top", self.height // 2))), self.height // 2)
        cx1 = parse_px(props.get("cx1", cx0), cx0)
        cy1 = parse_px(props.get("cy1", cy0), cy0)
        r0 = parse_px(props.get("r0", props.get("r", props.get("radius", 32))), 32)
        r1 = parse_px(props.get("r1", r0), r0)
        c = parse_color(props.get("color", props.get("fill", style.get("backgroundColor", "#22d3ee"))))
        alpha = parse_alpha(props.get("alpha", props.get("opacity", style.get("opacity"))), c[3])
        ease = parse_ease(props.get("ease", props.get("easing")), 2)
        self.layers.append(f"CIRCLE {start} {dur} {cx0} {cy0} {cx1} {cy1} {r0} {r1} {c[0]} {c[1]} {c[2]} {alpha} {ease}")

    def emit_star(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        cx = parse_px(props.get("cx", style.get("left", self.width // 2)), self.width // 2)
        cy = parse_px(props.get("cy", style.get("top", self.height // 2)), self.height // 2)
        outer_r = parse_px(props.get("outerR", props.get("outerRadius", props.get("radius", 48))), 48)
        inner_r = parse_px(props.get("innerR", props.get("innerRadius", max(8, outer_r // 2))), max(8, outer_r // 2))
        pts = clamp_int(props.get("points", props.get("pts", 5)), 3, 16, 5)
        rot = clamp_int(props.get("rot", props.get("rotSpeed", 3)), -30, 30, 3)
        c = parse_color(props.get("color", style.get("color", "#7c3aed")))
        alpha = parse_alpha(props.get("alpha", props.get("opacity", style.get("opacity"))), c[3])
        self.layers.append(f"STAR {start} {dur} {cx} {cy} {outer_r} {inner_r} {pts} {rot} {c[0]} {c[1]} {c[2]} {alpha}")

    def emit_ring(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        cx = parse_px(props.get("cx", style.get("left", self.width // 2)), self.width // 2)
        cy = parse_px(props.get("cy", style.get("top", self.height // 2)), self.height // 2)
        outer_r = parse_px(props.get("outerR", props.get("outerRadius", 64)), 64)
        inner_r = parse_px(props.get("innerR", props.get("innerRadius", max(4, outer_r - 5))), max(4, outer_r - 5))
        c = parse_color(props.get("color", style.get("color", "#22d3ee")))
        alpha = parse_alpha(props.get("alpha", props.get("opacity", style.get("opacity"))), c[3])
        self.layers.append(f"RING {start} {dur} {cx} {cy} {outer_r} {inner_r} {c[0]} {c[1]} {c[2]} {alpha}")

    def emit_bar(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        x = parse_px(props.get("x", style.get("left", 64)), 64)
        y = parse_px(props.get("y", style.get("top", self.height - 48)), self.height - 48)
        w = parse_px(props.get("width", props.get("w", style.get("width", self.width - 128))), self.width - 128)
        h = parse_px(props.get("height", props.get("h", style.get("height", 16))), 16)
        c = parse_color(props.get("color", style.get("backgroundColor", "#22d3ee")))
        ease = parse_ease(props.get("ease", props.get("easing")), 1)
        self.layers.append(f"BAR {start} {dur} {x} {y} {w} {h} {c[0]} {c[1]} {c[2]} {ease}")

    def emit_blur(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        x = parse_px(props.get("x", style.get("left", 48)), 48)
        y = parse_px(props.get("y", style.get("top", 48)), 48)
        w = parse_px(props.get("width", props.get("w", style.get("width", self.width - 96))), self.width - 96)
        h = parse_px(props.get("height", props.get("h", style.get("height", self.height - 96))), self.height - 96)
        radius = clamp_int(props.get("radius", 5), 1, 4096, 5)
        self.layers.append(f"BLUR {start} {dur} {x} {y} {w} {h} {radius}")

    def emit_img(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        raw_src = str(props.get("src", props.get("path", "")))
        resolved = sanitize_text(self.converter.resolve_image(raw_src))
        w = parse_px(props.get("width", props.get("w", style.get("width", 96))), 96)
        h = parse_px(props.get("height", props.get("h", style.get("height", 96))), 96)
        default_x = (self.width - w) // 2
        default_y = (self.height - h) // 2
        x0 = parse_px(props.get("x0", props.get("x", style.get("left", default_x))), default_x)
        y0 = parse_px(props.get("y0", props.get("y", style.get("top", default_y))), default_y)
        x1 = parse_px(props.get("x1", x0), x0)
        y1 = parse_px(props.get("y1", y0), y0)
        alpha = parse_alpha(props.get("alpha", props.get("opacity", style.get("opacity"))), 255)
        ease = parse_ease(props.get("ease", props.get("easing")), 3)
        mask = parse_mask(props.get("mask"), style.get("borderRadius", props.get("borderRadius")))
        if mask > 0 or props.get("_force_mask"):
            self.layers.append(f'IMG_MASK {start} {dur} {x0} {y0} {x1} {y1} {w} {h} {alpha} {mask} {ease} "{resolved}"')
        else:
            # IMG auto-detects PPM / BMP / QOI via draw_auto_img_masked in dsl.rt.
            self.layers.append(f'IMG {start} {dur} {x0} {y0} {x1} {y1} {w} {h} {alpha} {ease} "{resolved}"')

    def emit_video(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        raw_src = str(props.get("src", props.get("path", "")))
        prefix = sanitize_text(self.converter.resolve_video_prefix(raw_src))
        w = parse_px(props.get("width", props.get("w", style.get("width", self.width))), self.width)
        h = parse_px(props.get("height", props.get("h", style.get("height", self.height))), self.height)
        x = parse_px(props.get("x", props.get("left", style.get("left", 0))), 0)
        y = parse_px(props.get("y", props.get("top", style.get("top", 0))), 0)
        alpha = parse_alpha(props.get("alpha", props.get("opacity", style.get("opacity"))), 255)
        mask = parse_mask(props.get("mask"), style.get("borderRadius", props.get("borderRadius")))
        trim = clamp_int(props.get("startFrom", props.get("trim", props.get("trimFrames", 0))), 0, 1000000, 0)
        rate_pct = parse_rate_pct(props.get("ratePct", props.get("playbackRate", props.get("rate"))), 100)
        total_raw = props.get("totalFrames", props.get("sourceFrames", props.get("sourceDurationInFrames")))
        if total_raw is not None:
            total = clamp_int(total_raw, 1, 100000000, max(1, dur))
        else:
            known_total = self.converter.video_frame_count(raw_src)
            total = known_total if (known_total and known_total > 0) else max(1, dur)
        loop = truthy_flag(props.get("loop", props.get("looped", False)))
        # VIDEO <from> <dur> <x> <y> <w> <h> <alpha> <mask> <trim> <rate_pct> <total_frames> <loop> "<prefix>"
        self.layers.append(
            f'VIDEO {start} {dur} {x} {y} {w} {h} {alpha} {mask} {trim} {rate_pct} {total} {loop} "{prefix}"'
        )

    def emit_sprite(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        raw_src = str(props.get("src", props.get("path", "")))
        resolved = sanitize_text(self.converter.resolve_image(raw_src))
        default_x = self.width // 2
        default_y = self.height // 2
        x0 = parse_px(props.get("x0", props.get("x", style.get("left", default_x))), default_x)
        y0 = parse_px(props.get("y0", props.get("y", style.get("top", default_y))), default_y)
        x1 = parse_px(props.get("x1", x0), x0)
        y1 = parse_px(props.get("y1", y0), y0)
        s0 = parse_scale_pct(props.get("scaleFrom", props.get("s0", props.get("scale", 100))), 100)
        s1 = parse_scale_pct(props.get("scaleTo", props.get("s1", props.get("scale", 100))), s0)
        spin = clamp_int(props.get("spin", props.get("rotSpeed", 0)), -3600, 3600, 0)
        rot0 = clamp_int(props.get("rot", props.get("rotation", 0)), -3600, 3600, 0)
        base_alpha = props.get("alpha", props.get("opacity", style.get("opacity")))
        a0 = parse_alpha(props.get("alphaFrom", props.get("fromAlpha", props.get("alpha0", base_alpha))), 255)
        a1 = parse_alpha(props.get("alphaTo", props.get("toAlpha", props.get("alpha1", base_alpha))), a0)
        blend = clamp_int(props.get("blend", props.get("blendMode", 0)), 0, 4, 0)
        ease = parse_ease(props.get("ease", props.get("easing")), 0)
        # SPRITE <from> <dur> <x0> <y0> <x1> <y1> <s0> <s1> <spin> <alpha0> <alpha1> <blend> <ease> [rot0] "<path.qoi>"
        self.layers.append(
            f'SPRITE {start} {dur} {x0} {y0} {x1} {y1} {s0} {s1} {spin} {a0} {a1} {blend} {ease} {rot0} "{resolved}"'
        )

    def emit_fade(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        raw_color = props.get(
            "color",
            props.get("fill", props.get("background", style.get("background", style.get("backgroundColor", "#000000")))),
        )
        c = parse_color(raw_color, (0, 0, 0, 255))
        has_range = any(k in props for k in ("alphaFrom", "fromAlpha", "alphaTo", "toAlpha", "alpha0", "alpha1"))
        base_alpha = props.get("alpha", props.get("opacity", style.get("opacity")))
        if base_alpha is not None and not has_range:
            a0 = parse_alpha(base_alpha, 255)
            a1 = a0
        else:
            a0 = parse_alpha(props.get("alphaFrom", props.get("fromAlpha", props.get("alpha0"))), 255)
            a1 = parse_alpha(props.get("alphaTo", props.get("toAlpha", props.get("alpha1"))), 0)
        ease = parse_ease(props.get("ease", props.get("easing")), 1)
        # FADE <from> <dur> <r> <g> <b> <alpha0> <alpha1> <ease>
        self.layers.append(f"FADE {start} {dur} {c[0]} {c[1]} {c[2]} {a0} {a1} {ease}")

    def emit_grain(self, start: int, dur: int, props: dict[str, Any]) -> None:
        strength = clamp_int(props.get("strength", props.get("amount", 14)), 0, 32, 14)
        self.layers.append(f"GRAIN {start} {dur} {strength}")

    def emit_mesh_bg(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        preset = clamp_int(props.get("preset", props.get("pattern", 0)), 0, 8, 0)
        c = parse_color(props.get("color", props.get("tint", style.get("color", "#7c3aed"))))
        intensity = parse_alpha(props.get("intensity", props.get("alpha")), 90)
        # MESH_BG <from> <dur> <preset> <r> <g> <b> <intensity>
        self.layers.append(f"MESH_BG {start} {dur} {preset} {c[0]} {c[1]} {c[2]} {intensity}")

    def emit_orb(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        default_x = self.width // 2
        default_y = self.height // 2
        cx0 = parse_px(props.get("cx0", props.get("x", style.get("left", default_x))), default_x)
        cy0 = parse_px(props.get("cy0", props.get("y", style.get("top", default_y))), default_y)
        cx1 = parse_px(props.get("cx1", cx0), cx0)
        cy1 = parse_px(props.get("cy1", cy0), cy0)
        r0 = parse_px(props.get("r0", props.get("radius", props.get("r", 120))), 120)
        r1 = parse_px(props.get("r1", r0), r0)
        spin = clamp_int(props.get("spin", props.get("rotSpeed", 12)), -3600, 3600, 12)
        rot0 = clamp_int(props.get("rot", props.get("rotation", 0)), -3600, 3600, 0)
        palette = clamp_int(props.get("palette", props.get("hue", 0)), 0, 8, 0)
        base_alpha = props.get("alpha", props.get("opacity", style.get("opacity")))
        a0 = parse_alpha(props.get("alphaFrom", props.get("fromAlpha", props.get("alpha0", base_alpha))), 220)
        a1 = parse_alpha(props.get("alphaTo", props.get("toAlpha", props.get("alpha1", base_alpha))), a0)
        soft = clamp_int(props.get("soft", props.get("softEdge", 20)), 0, 255, 20)
        ease = parse_ease(props.get("ease", props.get("easing")), 0)
        # ORB <from> <dur> <cx0> <cy0> <cx1> <cy1> <r0> <r1> <spin> <rot0> <palette> <alpha0> <alpha1> <soft> <ease>
        self.layers.append(
            f"ORB {start} {dur} {cx0} {cy0} {cx1} {cy1} {r0} {r1} {spin} {rot0} {palette} {a0} {a1} {soft} {ease}"
        )

    def emit_hex_radar(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        default_x = self.width // 2
        default_y = self.height // 2
        cx = parse_px(props.get("cx", props.get("x", style.get("left", default_x))), default_x)
        cy = parse_px(props.get("cy", props.get("y", style.get("top", default_y))), default_y)
        radius = parse_px(props.get("radius", props.get("r", min(self.width, self.height) // 3)), min(self.width, self.height) // 3)
        # HEX_RADAR <from> <dur> <cx> <cy> <radius>
        self.layers.append(f"HEX_RADAR {start} {dur} {cx} {cy} {radius}")

    def emit_waveform(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        w = parse_px(props.get("width", props.get("w", min(max(64, self.width - 64), 600))), 600)
        h = parse_px(props.get("height", props.get("maxHeight", props.get("h", max(24, self.height // 3)))), 120)
        cx = parse_px(props.get("cx", props.get("x", style.get("left", self.width // 2))), self.width // 2)
        cy = parse_px(props.get("cy", props.get("y", style.get("top", self.height // 2))), self.height // 2)
        raw_mode = props.get("mode", props.get("color", 0))
        mode = clamp_int(raw_mode, 0, 255, 0)
        # WAVEFORM <from> <dur> <cx> <cy> <width> <maxHeight> <mode>
        self.layers.append(f"WAVEFORM {start} {dur} {cx} {cy} {w} {h} {mode}")

    def emit_rain(self, start: int, dur: int, props: dict[str, Any]) -> None:
        count = clamp_int(props.get("count", props.get("speed", props.get("density", 80))), 0, 10000, 80)
        slant = clamp_int(props.get("slant", props.get("angle", 12)), -3600, 3600, 12)
        alpha = parse_alpha(props.get("alpha", props.get("opacity")), 180)
        # RAIN <from> <dur> <count> <slant> <alpha>
        self.layers.append(f"RAIN {start} {dur} {count} {slant} {alpha}")

    def emit_sparkle(self, start: int, dur: int, props: dict[str, Any]) -> None:
        preset = clamp_int(props.get("preset", props.get("pattern", 0)), 0, 2, 0)
        alpha = parse_alpha(props.get("alpha", props.get("opacity")), 220)
        # SPARKLE <from> <dur> <preset> <alpha>
        self.layers.append(f"SPARKLE {start} {dur} {preset} {alpha}")

    def emit_score(self, start: int, dur: int, props: dict[str, Any]) -> None:
        s = max(0, clamp_int(props.get("start", props.get("from", start)), 0, 10**9, start))
        raw_dur = props.get("dur", props.get("durationInFrames", dur))
        d = max(0, clamp_int(raw_dur, 0, 10**9, dur))
        bpm = clamp_int(props.get("bpm", 124), 60, 200, 124)
        vol_pct = parse_volume_pct(props.get("volume", props.get("volPct")), 100, hi=150)
        # SCORE <start> <dur> <bpm> <vol_pct>
        self.audio.append(f"SCORE {s} {d} {bpm} {vol_pct}")

    def emit_text(
        self,
        start: int,
        dur: int,
        text: str,
        props: dict[str, Any],
        style: dict[str, Any],
        *,
        vector: bool = True,
        default_size: int = 28,
    ) -> None:
        clean = sanitize_text(text)
        if not clean:
            return
        cx = parse_px(props.get("cx", props.get("x", style.get("left", self.width // 2))), self.width // 2)
        y1 = parse_px(props.get("y1", props.get("y", style.get("top", self.height // 2 - 16))), self.height // 2 - 16)
        y0 = parse_px(props.get("y0", y1 + 18), y1 + 18)
        c = parse_color(props.get("color", style.get("color", "#f8fafc")))
        ease = parse_ease(props.get("ease", props.get("easing")), 3)
        mode = str(props.get("mode", "")).strip().lower()
        use_vector = vector and mode != "bitmap"
        if use_vector:
            size_px = clamp_int(
                parse_px(props.get("size", props.get("fontSize", style.get("fontSize", default_size))), default_size),
                10,
                96,
                default_size,
            )
            self.layers.append(f'VTEXT {start} {dur} {cx} {y0} {y1} {size_px} {c[0]} {c[1]} {c[2]} {ease} "{clean}"')
        else:
            scale = clamp_int(props.get("scale", 2), 1, 8, 2)
            self.layers.append(f'TEXT {start} {dur} {cx} {y0} {y1} {scale} {c[0]} {c[1]} {c[2]} {ease} "{clean}"')

    def emit_mesh3d(self, start: int, dur: int, props: dict[str, Any], style: dict[str, Any]) -> None:
        kind = parse_mesh_kind(props.get("kind", props.get("mesh", "cube")), 0)
        cx = parse_px(props.get("cx", style.get("left", self.width // 2)), self.width // 2)
        cy = parse_px(props.get("cy", style.get("top", self.height // 2)), self.height // 2)
        scale_px = clamp_int(props.get("scale", props.get("scalePx", props.get("size", 82))), 12, 240, 82)
        rx_speed = clamp_int(props.get("rxSpeed", props.get("rx", 3)), -40, 40, 3)
        ry_speed = clamp_int(props.get("rySpeed", props.get("ry", 5)), -40, 40, 5)
        bc = parse_color(props.get("color", props.get("baseColor", style.get("color", "#7c3aed"))))
        wc = parse_color(props.get("wireColor", props.get("wire", "#22d3ee")))
        self.layers.append(
            f"MESH3D {start} {dur} {kind} {cx} {cy} {scale_px} {rx_speed} {ry_speed} "
            f"{bc[0]} {bc[1]} {bc[2]} {wc[0]} {wc[1]} {wc[2]}"
        )

    def emit_noise(self, start: int, dur: int, props: dict[str, Any]) -> None:
        seed = clamp_int(props.get("seed", 42), 0, 65535, 42)
        scale_shift = clamp_int(props.get("scaleShift", props.get("scale", 4)), 1, 8, 4)
        c1 = parse_color(props.get("colorA", props.get("color1", "#7c3aed")))
        c2 = parse_color(props.get("colorB", props.get("color2", "#22d3ee")))
        alpha = parse_alpha(props.get("alpha", props.get("opacity")), 95)
        self.layers.append(
            f"NOISE {start} {dur} {seed} {scale_shift} {c1[0]} {c1[1]} {c1[2]} {c2[0]} {c2[1]} {c2[2]} {alpha}"
        )

    def emit_light_leak(self, start: int, dur: int, props: dict[str, Any]) -> None:
        seed = clamp_int(props.get("seed", 7), 0, 65535, 7)
        warm = parse_color(props.get("warm", props.get("colorA", "#f59e0b")))
        cool = parse_color(props.get("cool", props.get("colorB", "#22d3ee")))
        intensity = parse_alpha(props.get("intensity", props.get("alpha", props.get("opacity"))), 145)
        self.layers.append(
            f"LEAK {start} {dur} {seed} {warm[0]} {warm[1]} {warm[2]} {cool[0]} {cool[1]} {cool[2]} {intensity}"
        )

    def emit_color_grade(self, start: int, dur: int, props: dict[str, Any]) -> None:
        preset = parse_lut_preset(props.get("lut", props.get("preset", "cinematic")), 1)
        vignette = clamp_int(props.get("vignette", props.get("vignettePct", 30)), 0, 100, 30)
        self.layers.append(f"LUT {start} {dur} {preset} {vignette}")

    def emit_caption(self, start: int, end: int, text: str) -> None:
        clean = sanitize_text(text)
        if not clean:
            return
        s = max(0, start)
        e = max(s + 1, end)
        self.captions.append(f'CAPTION {s} {e} "{clean}"')

    def emit_audio(self, start: int, dur: int, props: dict[str, Any]) -> None:
        raw_src = props.get("src") or props.get("path")
        if raw_src:
            resolved = sanitize_text(self.converter.resolve_audio(str(raw_src)))
            trim = clamp_int(props.get("startFrom", props.get("trim", props.get("trimFrames", 0))), 0, 6000, 0)
            vol_raw = props.get("volume", props.get("volPct", 100))
            try:
                vf = float(vol_raw)
                vol_pct = clamp_int(vf * 100.0 if vf <= 2.0 else vf, 0, 200, 100)
            except (TypeError, ValueError):
                vol_pct = 100
            pan_pct = clamp_int(props.get("pan", props.get("panPct", 50)), 0, 100, 50)
            self.audio.append(f'AUDIO_FILE {start} {dur} {trim} {vol_pct} {pan_pct} "{resolved}"')
            return

        f0 = clamp_int(props.get("f0", props.get("freq", props.get("freqStart", 220))), 20, 8000, 220)
        f1 = clamp_int(props.get("f1", props.get("freqEnd", f0)), 20, 8000, f0)
        amp = clamp_int(props.get("amp", props.get("amplitude", 2800)), 0, 32767, 2800)
        wave = parse_waveform(props.get("wave", props.get("waveform", "sine")), 0)
        pan = clamp_int(props.get("pan", 50), 0, 100, 50)
        self.audio.append(f"AUDIO {start} {dur} {f0} {f1} {amp} {wave} {pan}")

    def compile_tsx(self, nodes: list[JsxNode]) -> None:
        # First pass: locate <Composition .../> to lock canvas dimensions & total duration
        def find_comp(items: list[JsxNode]) -> None:
            for node in items:
                if node.tag == "Composition":
                    self.set_config(
                        node.props.get("width"),
                        node.props.get("height"),
                        node.props.get("fps"),
                        node.props.get("durationInFrames", node.props.get("duration")),
                    )
                for ch in node.children:
                    if isinstance(ch, JsxNode):
                        find_comp([ch])

        find_comp(nodes)

        def walk(node: JsxNode, seq_from: int, seq_dur: int) -> None:
            tag = node.tag
            props = node.props
            style = props.get("style") if isinstance(props.get("style"), dict) else {}

            if tag == "Composition":
                for ch in node.children:
                    if isinstance(ch, JsxNode):
                        walk(ch, 0, self.duration)
                return

            if tag == "Sequence":
                rel_from = clamp_int(props.get("from", 0), 0, 10**9, 0)
                cur_from = seq_from + rel_from
                remaining = max(1, self.duration - cur_from)
                raw_dur = props.get("durationInFrames", props.get("duration"))
                cur_dur = clamp_int(raw_dur, 1, remaining, min(seq_dur, remaining)) if raw_dur is not None else min(seq_dur, remaining)
                for ch in node.children:
                    if isinstance(ch, JsxNode):
                        walk(ch, cur_from, cur_dur)
                return

            if tag == "AbsoluteFill":
                bg_val = style.get("background", style.get("backgroundColor", props.get("background")))
                if bg_val is not None:
                    self.emit_bg(seq_from, seq_dur, bg_val)
                for ch in node.children:
                    if isinstance(ch, JsxNode):
                        walk(ch, seq_from, seq_dur)
                return

            if tag == "Img":
                self.emit_img(seq_from, seq_dur, props, style)
            elif tag == "Sprite":
                self.emit_sprite(seq_from, seq_dur, props, style)
            elif tag == "Audio":
                self.emit_audio(seq_from, seq_dur, props)
            elif tag in ("Video", "OffthreadVideo"):
                self.emit_video(seq_from, seq_dur, props, style)
            elif tag == "Fade":
                self.emit_fade(seq_from, seq_dur, props, style)
            elif tag == "Grain":
                self.emit_grain(seq_from, seq_dur, props)
            elif tag == "MeshBg":
                self.emit_mesh_bg(seq_from, seq_dur, props, style)
            elif tag == "Orb":
                self.emit_orb(seq_from, seq_dur, props, style)
            elif tag == "HexRadar":
                self.emit_hex_radar(seq_from, seq_dur, props, style)
            elif tag == "Waveform":
                self.emit_waveform(seq_from, seq_dur, props, style)
            elif tag == "Rain":
                self.emit_rain(seq_from, seq_dur, props)
            elif tag == "Sparkle":
                self.emit_sparkle(seq_from, seq_dur, props)
            elif tag == "Score":
                self.emit_score(seq_from, seq_dur, props)
            elif tag in ("Text", "VText", "h1", "h2", "h3", "p", "div", "span"):
                # If a container div has background, emit a card RECT or BG before text/children
                bg_val = style.get("background", style.get("backgroundColor"))
                if tag == "div" and bg_val is not None and ("width" in style or "height" in style):
                    self.emit_rect(seq_from, seq_dur, props, style)
                direct_text = sanitize_text(" ".join(c for c in node.children if isinstance(c, str)))
                if not direct_text and isinstance(props.get("text"), str):
                    direct_text = sanitize_text(props["text"])
                if direct_text:
                    default_sz = {"h1": 40, "h2": 28, "h3": 22, "p": 18, "span": 18}.get(tag, 26)
                    self.emit_text(seq_from, seq_dur, direct_text, props, style, vector=(tag != "Text" or props.get("mode") != "bitmap"), default_size=default_sz)
                for ch in node.children:
                    if isinstance(ch, JsxNode):
                        walk(ch, seq_from, seq_dur)
            elif tag == "Mesh3D":
                self.emit_mesh3d(seq_from, seq_dur, props, style)
            elif tag == "LightLeak":
                self.emit_light_leak(seq_from, seq_dur, props)
            elif tag == "Noise":
                self.emit_noise(seq_from, seq_dur, props)
            elif tag in ("ColorGrade", "Lut", "LUT"):
                self.emit_color_grade(seq_from, seq_dur, props)
            elif tag == "Caption":
                start = clamp_int(props.get("start", props.get("from", seq_from)), 0, 10**9, seq_from)
                if "end" in props:
                    end = clamp_int(props["end"], start + 1, 10**9, start + seq_dur)
                else:
                    dur = clamp_int(props.get("durationInFrames", props.get("duration", seq_dur)), 1, 10**9, seq_dur)
                    end = start + dur
                txt = extract_node_text(node) or sanitize_text(str(props.get("text", "")))
                self.emit_caption(start, end, txt)
            elif tag == "Rect":
                self.emit_rect(seq_from, seq_dur, props, style)
            elif tag == "Circle":
                self.emit_circle(seq_from, seq_dur, props, style)
            elif tag == "Star":
                self.emit_star(seq_from, seq_dur, props, style)
            elif tag == "Ring":
                self.emit_ring(seq_from, seq_dur, props, style)
            elif tag in ("Bar", "ProgressBar"):
                self.emit_bar(seq_from, seq_dur, props, style)
            elif tag == "Glow":
                self.emit_glow(seq_from, seq_dur, props, style)
            elif tag in ("Blur", "BackdropBlur"):
                self.emit_blur(seq_from, seq_dur, props, style)
            else:
                if tag and tag[0].isupper() and tag not in KNOWN_JSX_TAGS:
                    print(
                        f"warning: tsx2rscene: unmapped JSX component <{tag}>; recursing into children only",
                        file=sys.stderr,
                    )
                for ch in node.children:
                    if isinstance(ch, JsxNode):
                        walk(ch, seq_from, seq_dur)

        for root in nodes:
            walk(root, 0, self.duration)

    def compile_json(self, spec: dict[str, Any]) -> None:
        cfg = spec.get("config", spec)
        self.set_config(
            cfg.get("width", spec.get("width")),
            cfg.get("height", spec.get("height")),
            cfg.get("fps", spec.get("fps")),
            cfg.get("durationInFrames", cfg.get("duration", spec.get("durationInFrames", spec.get("duration")))),
        )

        def emit_item(item: dict[str, Any], base_from: int, base_dur: int) -> None:
            kind = str(item.get("type", item.get("kind", ""))).strip().lower()
            rel_from = clamp_int(item.get("from", item.get("start", 0)), 0, 10**9, 0)
            start = base_from + rel_from if item.get("_relative", True) else rel_from
            rem = max(1, self.duration - start)
            raw_dur = item.get("durationInFrames", item.get("duration", item.get("dur")))
            dur = clamp_int(raw_dur, 1, rem, min(base_dur, rem)) if raw_dur is not None else min(base_dur, rem)
            style = item.get("style") if isinstance(item.get("style"), dict) else {}

            if kind == "sequence":
                for child in item.get("children", item.get("layers", [])):
                    if isinstance(child, dict):
                        emit_item(child, start, dur)
                return

            if kind in ("bg", "background", "absolutefill"):
                self.emit_bg(
                    start,
                    dur,
                    item.get("background", style.get("background", item.get("color"))),
                    top=item.get("top", item.get("colorTop")),
                    bottom=item.get("bottom", item.get("colorBottom")),
                )
            elif kind == "glow":
                self.emit_glow(start, dur, item, style)
            elif kind == "rect":
                self.emit_rect(start, dur, item, style)
            elif kind == "circle":
                self.emit_circle(start, dur, item, style)
            elif kind == "star":
                self.emit_star(start, dur, item, style)
            elif kind == "ring":
                self.emit_ring(start, dur, item, style)
            elif kind in ("bar", "progressbar"):
                self.emit_bar(start, dur, item, style)
            elif kind in ("blur", "backdropblur"):
                self.emit_blur(start, dur, item, style)
            elif kind in ("img", "image", "img_mask"):
                p = dict(item)
                if kind == "img_mask":
                    p["_force_mask"] = True
                self.emit_img(start, dur, p, style)
            elif kind == "sprite":
                self.emit_sprite(start, dur, item, style)
            elif kind == "video":
                self.emit_video(start, dur, item, style)
            elif kind == "fade":
                self.emit_fade(start, dur, item, style)
            elif kind == "grain":
                self.emit_grain(start, dur, item)
            elif kind in ("mesh_bg", "meshbg"):
                self.emit_mesh_bg(start, dur, item, style)
            elif kind == "orb":
                self.emit_orb(start, dur, item, style)
            elif kind == "hex_radar":
                self.emit_hex_radar(start, dur, item, style)
            elif kind == "waveform":
                self.emit_waveform(start, dur, item, style)
            elif kind == "rain":
                self.emit_rain(start, dur, item)
            elif kind == "sparkle":
                self.emit_sparkle(start, dur, item)
            elif kind == "score":
                self.emit_score(start, dur, item)
            elif kind in ("vtext", "text", "heading", "label"):
                self.emit_text(start, dur, str(item.get("text", "")), item, style, vector=(kind != "text"))
            elif kind in ("mesh3d", "mesh", "3d"):
                p = dict(item)
                if "mesh" in item:
                    p["kind"] = item["mesh"]
                elif "shape" in item:
                    p["kind"] = item["shape"]
                self.emit_mesh3d(start, dur, p, style)
            elif kind == "noise":
                self.emit_noise(start, dur, item)
            elif kind in ("leak", "lightleak", "light_leak"):
                self.emit_light_leak(start, dur, item)
            elif kind in ("lut", "colorgrade", "color_grade"):
                self.emit_color_grade(start, dur, item)
            elif kind == "caption":
                c_start = clamp_int(item.get("start", start), 0, 10**9, start)
                c_end = clamp_int(item.get("end", c_start + dur), c_start + 1, 10**9, c_start + dur)
                self.emit_caption(c_start, c_end, str(item.get("text", "")))
            elif kind in ("audio", "audio_file", "audiofile"):
                self.emit_audio(start, dur, item)

        for seq in spec.get("sequences", []):
            if isinstance(seq, dict):
                s_item = dict(seq)
                s_item.setdefault("type", "sequence")
                emit_item(s_item, 0, self.duration)

        for layer in spec.get("layers", []):
            if isinstance(layer, dict):
                emit_item(layer, 0, self.duration)

        for cap in spec.get("captions", []):
            if isinstance(cap, dict):
                c_start = clamp_int(cap.get("start", cap.get("from", 0)), 0, 10**9, 0)
                c_end = clamp_int(
                    cap.get("end", c_start + clamp_int(cap.get("durationInFrames", cap.get("duration", 30)), 1, 10**9, 30)),
                    c_start + 1,
                    10**9,
                    c_start + 30,
                )
                self.emit_caption(c_start, c_end, str(cap.get("text", "")))

        for aud in spec.get("audio", []):
            if isinstance(aud, dict):
                a_start = clamp_int(aud.get("start", aud.get("from", 0)), 0, 10**9, 0)
                a_dur = clamp_int(
                    aud.get("durationInFrames", aud.get("duration", aud.get("dur", self.duration - a_start))),
                    1,
                    10**9,
                    max(1, self.duration - a_start),
                )
                self.emit_audio(a_start, a_dur, aud)

    def render_rscene(self) -> str:
        lines: list[str] = [
            f"# Compiled by tsx2rscene.py from {self.source_name}",
            f"# Canvas: {self.width}x{self.height} @ {self.fps}fps, {self.duration} frames ({self.duration / max(1, self.fps):.2f}s)",
            "RSCENE",
            f"CONFIG {self.width} {self.height} {self.fps} {self.duration}",
            "",
        ]
        if self.layers:
            lines.append("# Visual & FX Layers")
            lines.extend(self.layers)
            lines.append("")
        if self.captions:
            lines.append("# Timed <Captions>")
            lines.extend(self.captions)
            lines.append("")
        if self.audio:
            lines.append("# Stereo Audio Tracks")
            lines.extend(self.audio)
            lines.append("")
        return "\n".join(lines)


def compile_file(
    input_path: Path,
    out_path: Path | None = None,
    *,
    assets_dir: Path | None = None,
    convert_assets: bool = True,
    max_image_dim: int | None = 8192,
) -> str:
    raw = input_path.read_text(encoding="utf-8")
    target_assets_dir = (
        assets_dir
        if assets_dir is not None
        else ((out_path.parent / "assets") if out_path is not None else (input_path.parent / "assets"))
    )
    converter = AssetConverter(
        input_path.parent,
        target_assets_dir,
        convert=convert_assets,
        max_image_dim=max_image_dim,
    )
    builder = RSceneBuilder(converter, input_path.name)

    stripped = raw.lstrip()
    is_json = input_path.suffix.lower() == ".json" or stripped.startswith("{")
    if is_json:
        spec = json.loads(raw)
        if not isinstance(spec, dict):
            raise ValueError("JSON composition root must be an object")
        builder.compile_json(spec)
    else:
        nodes = parse_tsx_tree(raw)
        builder.compile_tsx(nodes)

    return builder.render_rscene()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compile Remotion-style TSX or structured JSON into v4/v5 .rscene Scene Graph DSL."
    )
    parser.add_argument("positional_input", nargs="?", type=Path, help="Input .tsx/.jsx/.json composition file")
    parser.add_argument("--input", "-i", type=Path, default=None, help="Input .tsx/.jsx/.json composition file")
    parser.add_argument("--out", "-o", type=Path, default=None, help="Output .rscene path (omit for stdout)")
    parser.add_argument("--assets-dir", type=Path, default=None, help="Directory for auto-converted .qoi/.wav assets")
    parser.add_argument("--no-convert", action="store_true", help="Skip automatic image/audio format conversion")
    parser.add_argument(
        "--max-image-dim",
        type=int,
        default=8192,
        help="Optional generous guardrail: downscale converted images only when wider/taller than this (0 = unlimited; default 8192)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    input_path = args.input or args.positional_input
    if input_path is None:
        print("error: specify --input <comp.tsx|comp.json>", file=sys.stderr)
        return 2
    if not input_path.is_file():
        print(f"error: input file not found: {input_path}", file=sys.stderr)
        return 1

    try:
        rscene_text = compile_file(
            input_path,
            args.out,
            assets_dir=args.assets_dir,
            convert_assets=not args.no_convert,
            max_image_dim=args.max_image_dim,
        )
    except Exception as exc:
        print(f"error: failed to compile '{input_path}': {exc}", file=sys.stderr)
        return 1

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rscene_text, encoding="utf-8")
        print(f"==> Compiled {input_path} -> {args.out} ({len(rscene_text.splitlines())} lines)")
    else:
        sys.stdout.write(rscene_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
