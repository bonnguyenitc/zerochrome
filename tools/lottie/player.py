#!/usr/bin/env python3
"""Remotion-style <Lottie> runtime helper + renderer for LottieIR.

Provides:
  LottieAnimation(ir_or_json, playback_rate=1.0, loop=True, ...)
  render_still_png(source, frame, out_png, background=None, ...)
  render_video(source, out_mp4, fps=None, scale=1.0, background=(255,255,255))
  lottie_to_rscene_at_frame(ir, frame_q16, ...) -> .rscene text (native Rattle bridge)

Vector rasterization is performed by `raster.c` compiled to `lottie_raster.so`
(ctypes), with a pure-Python zlib PNG writer fallback when Pillow is absent.
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import struct
import subprocess
import sys
import zlib
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from lottie_ir import (  # noqa: E402
    FRAME_Q16, LottieIR, compile_lottie_file, compile_lottie_json,
    evaluate_frame, get_lottie_metadata, _build_segs, _point_at_dist,
)

_LIB = None


def ensure_raster_lib(force_rebuild: bool = False):
    """Compile (if needed) and load lottie_raster.so. Returns ctypes.CDLL."""
    global _LIB
    if _LIB is not None and not force_rebuild:
        return _LIB
    so_path = _HERE / "lottie_raster.so"
    c_path = _HERE / "raster.c"
    if force_rebuild or not so_path.exists() or (
        c_path.exists() and c_path.stat().st_mtime > so_path.stat().st_mtime
    ):
        cmd = ["gcc", "-O3", "-shared", "-fPIC", "-o", str(so_path), str(c_path), "-lm"]
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"gcc failed building lottie_raster.so: {r.stderr}")
    lib = ctypes.CDLL(str(so_path))
    f_ptr = ctypes.POINTER(ctypes.c_float)
    d_ptr = ctypes.POINTER(ctypes.c_double)
    i32_ptr = ctypes.POINTER(ctypes.c_int32)
    u8_ptr = ctypes.POINTER(ctypes.c_uint8)
    lib.lottie_canvas_clear.argtypes = [f_ptr, ctypes.c_int32, ctypes.c_int32,
                                        ctypes.c_double, ctypes.c_double,
                                        ctypes.c_double, ctypes.c_double]
    lib.lottie_canvas_clear.restype = None
    lib.lottie_fill_rgba.argtypes = [f_ptr, ctypes.c_int32, ctypes.c_int32, d_ptr, i32_ptr,
                                     ctypes.c_int32, ctypes.c_double, ctypes.c_double,
                                     ctypes.c_double, ctypes.c_double, ctypes.c_int32]
    lib.lottie_fill_rgba.restype = None
    lib.lottie_stroke_rgba.argtypes = [f_ptr, ctypes.c_int32, ctypes.c_int32, d_ptr,
                                       ctypes.c_int32, ctypes.c_int32, ctypes.c_double,
                                       ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                       ctypes.c_double, ctypes.c_int32, ctypes.c_int32]
    lib.lottie_stroke_rgba.restype = None
    lib.lottie_fill_gradient_rgba.argtypes = [
        f_ptr, ctypes.c_int32, ctypes.c_int32, d_ptr, i32_ptr, ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
        d_ptr, ctypes.c_int32, d_ptr, ctypes.c_int32,
        ctypes.c_double, ctypes.c_int32,
    ]
    lib.lottie_fill_gradient_rgba.restype = None
    lib.lottie_stroke_gradient_rgba.argtypes = [
        f_ptr, ctypes.c_int32, ctypes.c_int32, d_ptr, ctypes.c_int32, ctypes.c_int32,
        ctypes.c_int32,
        ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
        d_ptr, ctypes.c_int32, d_ptr, ctypes.c_int32,
        ctypes.c_double, ctypes.c_double, ctypes.c_int32, ctypes.c_int32,
    ]
    lib.lottie_stroke_gradient_rgba.restype = None
    lib.lottie_apply_matte_float.argtypes = [f_ptr, f_ptr, ctypes.c_int32, ctypes.c_int32,
                                             ctypes.c_int32]
    lib.lottie_apply_matte_float.restype = None
    lib.lottie_apply_matte_rgba.argtypes = [u8_ptr, u8_ptr, ctypes.c_int32, ctypes.c_int32,
                                            ctypes.c_int32]
    lib.lottie_apply_matte_rgba.restype = None
    lib.lottie_canvas_composite_over.argtypes = [f_ptr, f_ptr, ctypes.c_int32, ctypes.c_int32]
    lib.lottie_canvas_composite_over.restype = None
    lib.lottie_canvas_from_rgba8.argtypes = [f_ptr, u8_ptr, ctypes.c_int32, ctypes.c_int32]
    lib.lottie_canvas_from_rgba8.restype = None
    lib.lottie_canvas_to_rgba8.argtypes = [f_ptr, ctypes.c_int32, ctypes.c_int32,
                                           ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                           ctypes.c_int32, u8_ptr]
    lib.lottie_canvas_to_rgba8.restype = None
    lib.lottie_canvas_to_rgb24.argtypes = [f_ptr, ctypes.c_int32, ctypes.c_int32,
                                           ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                           u8_ptr]
    lib.lottie_canvas_to_rgb24.restype = None
    lib.lottie_raster_version.argtypes = []
    lib.lottie_raster_version.restype = ctypes.c_int32
    if lib.lottie_raster_version() != 2:
        raise RuntimeError("unexpected lottie_raster.so version")
    _LIB = lib
    return lib


def _stops_arrays(item: dict):
    """Convert DrawList gradient stops to ctypes arrays for the C rasterizer."""
    stops = item.get("stops") or []
    c_flat: list[float] = []
    for s in stops:
        c_flat.extend([float(s[0]), float(s[1]), float(s[2]), float(s[3])])
    if not c_flat:
        c_flat = [0.0, 1.0, 1.0, 1.0]
        nc = 1
    else:
        nc = len(stops)
    c_arr = (ctypes.c_double * len(c_flat))(*c_flat)
    astops = item.get("alpha_stops") or []
    a_flat: list[float] = []
    for s in astops:
        a_flat.extend([float(s[0]), float(s[1])])
    a_arr = (ctypes.c_double * len(a_flat))(*a_flat) if a_flat else None
    return c_arr, nc, a_arr, len(astops)


def _rasterize_items_into(canvas, w: int, h: int, items: list[dict]) -> None:
    """Rasterize a list of DrawList vector items (fill/gradient/matte) into a float canvas."""
    lib = ensure_raster_lib()
    c_int32 = ctypes.c_int32
    f_ptr = ctypes.POINTER(ctypes.c_float)
    for item in items:
        typ = item.get("type")
        if typ in ("fill", "gradient_fill"):
            contours = item.get("contours") or []
            if not contours:
                continue
            flat_xy: list[float] = []
            counts: list[int] = []
            for c in contours:
                if len(c) < 3:
                    continue
                counts.append(len(c))
                for p in c:
                    flat_xy.append(float(p[0]))
                    flat_xy.append(float(p[1]))
            if not counts:
                continue
            xy_arr = (ctypes.c_double * len(flat_xy))(*flat_xy)
            cnt_arr = (c_int32 * len(counts))(*counts)
            alpha = float(item.get("alpha", 1.0))
            evenodd = 1 if item.get("evenodd") else 0
            if typ == "fill":
                col = item.get("color", [0.0, 0.0, 0.0])
                lib.lottie_fill_rgba(canvas, w, h, xy_arr, cnt_arr, len(counts),
                                     float(col[0]), float(col[1]), float(col[2]),
                                     alpha, evenodd)
            else:
                c_arr, nc, a_arr, na = _stops_arrays(item)
                sp = item.get("start", [0.0, 0.0])
                ep = item.get("end", [0.0, 0.0])
                lib.lottie_fill_gradient_rgba(
                    canvas, w, h, xy_arr, cnt_arr, len(counts),
                    int(item.get("grad_type", 1)),
                    float(sp[0]), float(sp[1]), float(ep[0]), float(ep[1]),
                    c_arr, nc, a_arr, na, alpha, evenodd)
        elif typ in ("stroke", "gradient_stroke"):
            width = float(item.get("width", 1.0))
            cap = int(item.get("cap", 1))
            join = int(item.get("join", 1))
            alpha = float(item.get("alpha", 1.0))
            col = item.get("color", [0.0, 0.0, 0.0])
            if typ == "gradient_stroke":
                c_arr, nc, a_arr, na = _stops_arrays(item)
                sp = item.get("start", [0.0, 0.0])
                ep = item.get("end", [0.0, 0.0])
                gtype = int(item.get("grad_type", 1))
            for path in item.get("paths") or []:
                pts = path.get("points") or []
                if len(pts) < 1:
                    continue
                flat: list[float] = []
                for p in pts:
                    flat.append(float(p[0]))
                    flat.append(float(p[1]))
                xy_arr = (ctypes.c_double * len(flat))(*flat)
                closed = 1 if path.get("closed") else 0
                if typ == "stroke":
                    lib.lottie_stroke_rgba(canvas, w, h, xy_arr, len(pts), closed,
                                           float(col[0]), float(col[1]), float(col[2]),
                                           alpha, width, cap, join)
                else:
                    lib.lottie_stroke_gradient_rgba(
                        canvas, w, h, xy_arr, len(pts), closed, gtype,
                        float(sp[0]), float(sp[1]), float(ep[0]), float(ep[1]),
                        c_arr, nc, a_arr, na, alpha, width, cap, join)
        elif typ == "matte":
            mode = int(item.get("mode", 1))
            tcv = (ctypes.c_float * (w * h * 4))()
            lib.lottie_canvas_clear(tcv, w, h, 0.0, 0.0, 0.0, 0.0)
            _rasterize_group_into(tcv, w, h, item.get("target_items") or [])
            mcv = (ctypes.c_float * (w * h * 4))()
            lib.lottie_canvas_clear(mcv, w, h, 0.0, 0.0, 0.0, 0.0)
            _rasterize_group_into(mcv, w, h, item.get("matte_items") or [])
            lib.lottie_apply_matte_float(tcv, mcv, w, h, mode)
            lib.lottie_canvas_composite_over(canvas, tcv, w, h)
            del tcv, mcv
        # text items are composited in Python/PIL after vector rasterization


def _rasterize_group_into(cv, w: int, h: int, items: list[dict]) -> None:
    """Rasterize an offscreen matte group (handles nested text via PIL fallback)."""
    texts = [it for it in items if it.get("type") == "text"]
    if not texts:
        _rasterize_items_into(cv, w, h, items)
        return
    vec = [it for it in items if it.get("type") != "text"]
    _rasterize_items_into(cv, w, h, vec)
    rgba = _canvas_to_rgba8(cv, w, h, None)
    rgba = _composite_texts_rgba(rgba, w, h, texts)
    lib = ensure_raster_lib()
    u8 = (ctypes.c_uint8 * (w * h * 4)).from_buffer_copy(rgba)
    lib.lottie_canvas_from_rgba8(cv, u8, w, h)


def _rasterize_canvas(drawlist: dict):
    """Run the C rasterizer over a DrawList. Returns (canvas_ctypes_array, w, h)."""
    lib = ensure_raster_lib()
    w = int(drawlist["width"])
    h = int(drawlist["height"])
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid drawlist dims {w}x{h}")
    canvas = (ctypes.c_float * (w * h * 4))()
    lib.lottie_canvas_clear(canvas, w, h, 0.0, 0.0, 0.0, 0.0)
    _rasterize_items_into(canvas, w, h, drawlist.get("items") or [])
    return canvas, w, h


def _canvas_to_rgba8(canvas, w: int, h: int, background=None) -> bytes:
    lib = ensure_raster_lib()
    out = (ctypes.c_uint8 * (w * h * 4))()
    if background is not None:
        br, bg, bb = [float(c) for c in background[:3]]
        if max(br, bg, bb) > 1.5:
            br, bg, bb = br / 255.0, bg / 255.0, bb / 255.0
        lib.lottie_canvas_to_rgba8(canvas, w, h, br, bg, bb, 1, out)
    else:
        lib.lottie_canvas_to_rgba8(canvas, w, h, 0.0, 0.0, 0.0, 0, out)
    return bytes(bytearray(out))


def _canvas_to_rgb24(canvas, w: int, h: int, background=(255, 255, 255)) -> bytes:
    lib = ensure_raster_lib()
    out = (ctypes.c_uint8 * (w * h * 3))()
    br, bg, bb = [float(c) for c in background[:3]]
    if max(br, bg, bb) > 1.5:
        br, bg, bb = br / 255.0, bg / 255.0, bb / 255.0
    lib.lottie_canvas_to_rgb24(canvas, w, h, br, bg, bb, out)
    return bytes(bytearray(out))


def _pil():
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
        return Image, ImageDraw, ImageFont
    except Exception:
        return None


def _composite_texts_rgba(rgba: bytes, w: int, h: int, texts: list[dict]) -> bytes:
    """Composite text items onto RGBA bytes via Pillow. Falls back to opaque boxes."""
    if not texts:
        return rgba
    Image, ImageDraw, ImageFont = _pil()  # type: ignore
    if Image is None:
        # Fallback: draw a simple opaque marker rectangle per text item.
        buf = bytearray(rgba)
        for t in texts:
            x = int(round(t.get("x", 0)))
            y = int(round(t.get("y", 0)))
            size = max(4, int(round(t.get("size", 16))))
            col = t.get("color", [0, 0, 0])
            a = int(round(float(t.get("alpha", 1.0)) * 255))
            for yy in range(max(0, y - size), min(h, y)):
                for xx in range(max(0, x), min(w, x + size * max(1, len(str(t.get("text", "")))))):
                    off = (yy * w + xx) * 4
                    buf[off] = int(col[0] * 255)
                    buf[off + 1] = int(col[1] * 255)
                    buf[off + 2] = int(col[2] * 255)
                    buf[off + 3] = a
        return bytes(buf)
    img = Image.frombytes("RGBA", (w, h), rgba)
    for t in texts:
        txt = str(t.get("text", ""))
        if not txt:
            continue
        size = max(1, int(round(float(t.get("size", 16)))))
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay)
        try:
            font = ImageFont.load_default(size=size)
        except Exception:
            font = ImageFont.load_default()
        col = t.get("color", [0, 0, 0])
        fill = (int(round(col[0] * 255)), int(round(col[1] * 255)), int(round(col[2] * 255)),
                int(round(max(0.0, min(1.0, float(t.get("alpha", 1.0)))) * 255)))
        x, y = float(t.get("x", 0.0)), float(t.get("y", 0.0))
        lines = txt.split("\n")
        for li, line in enumerate(lines):
            yy = y + li * size * 1.2
            try:
                d.text((x, yy), line, fill=fill, font=font, anchor="ls")
            except Exception:
                d.text((x, yy), line, fill=fill, font=font)
        img = Image.alpha_composite(img, overlay)
    return img.tobytes()


def render_drawlist_rgba(drawlist: dict, background=None) -> bytes:
    """Rasterize a DrawList to straight-alpha RGBA8 bytes (w*h*4)."""
    canvas, w, h = _rasterize_canvas(drawlist)
    rgba = _canvas_to_rgba8(canvas, w, h, background)
    texts = [it for it in drawlist.get("items", []) if it.get("type") == "text"]
    if texts:
        rgba = _composite_texts_rgba(rgba, w, h, texts)
        # if background was requested, keep alpha at 255 (text compositing preserves)
    return rgba


def render_drawlist_rgb24(drawlist: dict, background=(255, 255, 255)) -> bytes:
    """Rasterize a DrawList to flattened RGB24 bytes (w*h*3)."""
    texts = [it for it in drawlist.get("items", []) if it.get("type") == "text"]
    if not texts:
        canvas, w, h = _rasterize_canvas(drawlist)
        return _canvas_to_rgb24(canvas, w, h, background)
    canvas, w, h = _rasterize_canvas(drawlist)
    rgba = _canvas_to_rgba8(canvas, w, h, background)
    rgba = _composite_texts_rgba(rgba, w, h, texts)
    # drop alpha
    rgb = bytearray(w * h * 3)
    for i in range(w * h):
        rgb[3 * i:3 * i + 3] = rgba[4 * i:4 * i + 3]
    return bytes(rgb)


# ---------------------------------------------------------------------------
# PNG writer
# ---------------------------------------------------------------------------

def _write_png_stdlib(path: Path, w: int, h: int, rgba: bytes) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = bytearray()
    stride = w * 4
    for y in range(h):
        raw.append(0)
        raw.extend(rgba[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    Path(path).write_bytes(png)


def save_png(path: str | Path, w: int, h: int, rgba: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image = None
    try:
        from PIL import Image as _Image  # type: ignore
        Image = _Image
    except Exception:
        Image = None
    if Image is not None:
        Image.frombytes("RGBA", (w, h), rgba).save(str(path), format="PNG")
    else:
        _write_png_stdlib(path, w, h, rgba)
    return path


# ---------------------------------------------------------------------------
# LottieAnimation (Remotion <Lottie> equivalent)
# ---------------------------------------------------------------------------

def _coerce_ir(source: Any) -> LottieIR:
    if isinstance(source, dict) and source.get("magic") == "LIR1" and "header" in source:
        return source if isinstance(source, LottieIR) else LottieIR(source)
    if isinstance(source, (str, Path)) and not str(source).lstrip().startswith("{"):
        return compile_lottie_file(source)
    return compile_lottie_json(source)


class LottieAnimation:
    """Remotion `<Lottie>`-style wrapper around a compiled LottieIR.

    Props-equivalent:
      playback_rate : animation speed multiplier (Remotion `playbackRate`, default 1.0)
      loop          : True (default, Remotion default) wraps timeline into [ip, op);
                      False plays once and holds the last visible frame.
      speed         : alias for playback_rate (takes precedence if given)
      frame_offset  : seconds? no - Lottie timeline frames added to the mapped frame.
    Timeline frame 0 corresponds to Lottie in-point `ip`.
    """

    def __init__(self, source: Any, playback_rate: float = 1.0, loop: bool = True,
                 speed: float | None = None, frame_offset: float = 0.0):
        self.ir = _coerce_ir(source)
        self.playback_rate = float(speed if speed is not None else playback_rate)
        self.loop = bool(loop)
        self.frame_offset = float(frame_offset)
        self.metadata = get_lottie_metadata(self.ir)

    @property
    def width(self) -> int:
        return int(self.metadata["width"])

    @property
    def height(self) -> int:
        return int(self.metadata["height"])

    @property
    def fps(self) -> float:
        return float(self.metadata["fps"])

    @property
    def duration_in_frames(self) -> int:
        return int(self.metadata["durationInFrames"])

    @property
    def duration_in_seconds(self) -> float:
        return float(self.metadata["durationInSeconds"])

    def evaluate(self, frame_q16: int = 0) -> dict:
        return evaluate_frame(
            self.ir,
            int(frame_q16),
            playback_rate_q16=int(round(self.playback_rate * FRAME_Q16)),
            frame_offset_q16=int(round(self.frame_offset * FRAME_Q16)),
            loop_behavior="loop" if self.loop else "hold_last",
        )

    def evaluate_at_frame(self, frame: float) -> dict:
        return self.evaluate(int(round(float(frame) * FRAME_Q16)))

    def render_rgba(self, frame_q16: int = 0, background=None) -> bytes:
        return render_drawlist_rgba(self.evaluate(frame_q16), background=background)

    def render_rgb24(self, frame_q16: int = 0, background=(255, 255, 255)) -> bytes:
        return render_drawlist_rgb24(self.evaluate(frame_q16), background=background)


# ---------------------------------------------------------------------------
# High-level still / video rendering
# ---------------------------------------------------------------------------

def render_still_png(source: Any, frame: float, out_png: str | Path,
                     background=None, playback_rate: float = 1.0,
                     loop: bool = True, frame_offset: float = 0.0) -> Path:
    """Render one composition frame of a Lottie animation to a PNG file.

    `frame` is the composition timeline frame (0 == animation in-point ip).
    Canvas dimensions are the exact Lottie `w` x `h` (never clamped).
    `background`: None => transparent RGBA; (r,g,b) 0-255 or 0-1 => opaque.
    """
    anim = LottieAnimation(source, playback_rate=playback_rate, loop=loop, frame_offset=frame_offset)
    dl = anim.evaluate_at_frame(frame)
    w, h = int(dl["width"]), int(dl["height"])
    rgba = render_drawlist_rgba(dl, background=background)
    return save_png(out_png, w, h, rgba)


def _fps_rational(fps: float | None, meta: dict) -> str:
    if fps is None:
        return f"{meta['fr_num']}/{meta['fr_den']}"
    frac = Fraction(str(round(float(fps), 6))).limit_denominator(100000)
    return f"{frac.numerator}/{frac.denominator}"


def render_video(source: Any, out_mp4: str | Path, fps: float | None = None,
                 scale: float = 1.0, background=(255, 255, 255),
                 crf: int = 20, playback_rate: float = 1.0) -> dict:
    """Render all frames [ip, op) of a Lottie to H.264 MP4 via an ffmpeg pipe.

    Frames are evaluated with playback_rate and loop=False (plays once), piped
    as raw RGB24 into `ffmpeg -nostdin ... libx264 yuv420p`. No raw frames on disk.
    Returns {"frames": n, "width": w, "height": h, "fps": rational, "out": path}.
    """
    ir = _coerce_ir(source)
    meta = get_lottie_metadata(ir)
    w, h = int(meta["width"]), int(meta["height"])
    out_w = max(1, int(round(w * scale)))
    out_h = max(1, int(round(h * scale)))
    anim = LottieAnimation(ir, playback_rate=playback_rate, loop=False)
    nframes = max(1, int(meta["durationInFrames"]))
    fps_str = _fps_rational(fps if fps is not None else meta["fps"], meta)
    out_path = Path(out_mp4)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{out_w}x{out_h}",
        "-r", fps_str, "-i", "pipe:0",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", str(int(crf)),
        "-movflags", "+faststart", str(out_path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    Image = None
    if abs(scale - 1.0) > 1e-9:
        Image, _, _ = _pil()  # type: ignore
    try:
        assert proc.stdin is not None
        for f in range(nframes):
            dl = anim.evaluate_at_frame(f)
            if abs(scale - 1.0) <= 1e-9:
                rgb = render_drawlist_rgb24(dl, background=background)
            elif Image is not None:
                rgba = render_drawlist_rgba(dl, background=background)
                img = Image.frombytes("RGBA", (w, h), rgba).convert("RGB").resize((out_w, out_h), Image.BILINEAR)
                rgb = img.tobytes()
            else:
                # nearest-neighbor fallback
                canvas, _, _ = _rasterize_canvas(dl)
                rgb_full = _canvas_to_rgb24(canvas, w, h, background)
                buf = bytearray(out_w * out_h * 3)
                for yy in range(out_h):
                    sy = min(h - 1, int(yy * h / out_h))
                    for xx in range(out_w):
                        sx = min(w - 1, int(xx * w / out_w))
                        si = (sy * w + sx) * 3
                        di = (yy * out_w + xx) * 3
                        buf[di:di + 3] = rgb_full[si:si + 3]
                rgb = bytes(buf)
            proc.stdin.write(rgb)
        proc.stdin.close()
    except BrokenPipeError:
        pass
    finally:
        if proc.stdin and not proc.stdin.closed:
            try:
                proc.stdin.close()
            except Exception:
                pass
    stderr = proc.stderr.read() if proc.stderr else b""
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg failed rc={rc}: {stderr.decode('utf-8', 'replace')[-500:]}")
    return {"frames": nframes, "width": out_w, "height": out_h, "fps": fps_str,
            "out": str(out_path), "bytes": out_path.stat().st_size if out_path.exists() else 0}


# ---------------------------------------------------------------------------
# .rscene bridge (native Rattle ELF)
# ---------------------------------------------------------------------------

def _spans_at_y(contours: list[list[list[float]]], ys: float, evenodd: bool) -> list[tuple[float, float]]:
    crosses: list[tuple[float, int]] = []
    for cont in contours:
        n = len(cont)
        if n < 3:
            continue
        for k in range(n):
            x0, y0 = cont[k]
            x1, y1 = cont[(k + 1) % n]
            if (y0 <= ys < y1) or (y1 <= ys < y0):
                t = (ys - y0) / (y1 - y0)
                crosses.append((x0 + (x1 - x0) * t, 1 if y1 > y0 else -1))
    crosses.sort(key=lambda c: c[0])
    spans: list[tuple[float, float]] = []
    if evenodd:
        inside = False
        start = 0.0
        for x, _d in crosses:
            if not inside:
                start = x
                inside = True
            else:
                inside = False
                if x > start:
                    spans.append((start, x))
    else:
        winding = 0
        start = 0.0
        for x, d in crosses:
            prev = winding
            winding += d
            if prev == 0 and winding != 0:
                start = x
            elif prev != 0 and winding == 0 and x > start:
                spans.append((start, x))
    return spans


def lottie_to_rscene_at_frame(ir: Any, frame_q16: int = 0,
                              background=(0, 0, 0),
                              loop_behavior: str = "none",
                              playback_rate_q16: int = 65536,
                              frame_offset_q16: int = 0,
                              max_strips: int = 160,
                              scene_fps: int | None = None,
                              include_bg: bool = True) -> str:
    """Map a LottieIR DrawList at `frame_q16` to native Rattle `.rscene` text.

    Supported mappings:
      fill ellipse -> CIRCLE   fill rect/solid -> RECT   fill star -> STAR
      fill arbitrary bezier path -> horizontal scanline-strip RECTs (approximation)
      text -> TEXT (approximate font sizing/placement)
    Strokes are not mapped in the .rscene bridge (full stroke fidelity uses the
    LottieIR C rasterizer).  Rattle geometry coordinates are integers, so
    positions/radii are rounded.
    Returns a complete .rscene scene rendering frame 0 as a 1-frame still.
    """
    ir = _coerce_ir(ir)
    hdr = ir["header"]
    w, h = int(hdr["w"]), int(hdr["h"])
    fps = int(scene_fps if scene_fps else max(1, round(float(hdr["fr"]))))
    dl = evaluate_frame(ir, int(frame_q16), playback_rate_q16=playback_rate_q16,
                        frame_offset_q16=frame_offset_q16, loop_behavior=loop_behavior)
    lines = ["RSCENE", "RENDER raw 0 1", f"CONFIG {w} {h} {fps} 1"]
    if include_bg and background is not None:
        br, bg, bb = [int(round(c * 255)) if max(background[:3]) <= 1.5 else int(round(c)) for c in background[:3]]
        lines.append(f"BG 0 1 {br} {bg} {bb} {br} {bg} {bb}")
    flat_items: list[dict] = []

    def _flatten(items: list[dict]) -> None:
        for it in items:
            if it.get("type") == "matte":
                # .rscene cannot express track matte buffers; approximate by drawing
                # the unmatted target layer only (documented bridge limitation).
                _flatten(it.get("target_items") or [])
            else:
                flat_items.append(it)

    _flatten(dl.get("items", []))
    for item in flat_items:
        typ = item.get("type")
        if typ == "gradient_fill":
            # .rscene has solid fills only; approximate with gradient color at u=0.5
            stops = item.get("stops") or []
            u = 0.5
            if not stops:
                col = [0.5, 0.5, 0.5]
            elif u <= stops[0][0]:
                col = stops[0][1:4]
            elif u >= stops[-1][0]:
                col = stops[-1][1:4]
            else:
                col = stops[-1][1:4]
                for i in range(len(stops) - 1):
                    a0, a1 = stops[i], stops[i + 1]
                    if a0[0] <= u <= a1[0]:
                        d = a1[0] - a0[0]
                        t = (u - a0[0]) / d if d > 1e-12 else 1.0
                        col = [a0[1 + k] + (a1[1 + k] - a0[1 + k]) * t for k in range(3)]
                        break
            col = [float(c) for c in col]
        else:
            col = item.get("color", [0, 0, 0])
        r8 = max(0, min(255, int(round(col[0] * 255))))
        g8 = max(0, min(255, int(round(col[1] * 255))))
        b8 = max(0, min(255, int(round(col[2] * 255))))
        a8 = max(0, min(255, int(round(float(item.get("alpha", 1.0)) * 255))))
        if a8 <= 0:
            continue
        if typ in ("fill", "gradient_fill"):
            meta = item.get("rscene") or {}
            mk = meta.get("kind", "path")
            contours = item.get("contours") or []
            if not contours:
                continue
            if mk == "ellipse":
                cx = int(round(meta.get("cx", 0.0)))
                cy = int(round(meta.get("cy", 0.0)))
                rr = int(round((meta.get("rx", 0.0) + meta.get("ry", 0.0)) * 0.5))
                if rr >= 1:
                    lines.append(f"CIRCLE 0 1 {cx} {cy} {cx} {cy} {rr} {rr} {r8} {g8} {b8} {a8} 0")
            elif mk == "rect":
                x = int(round(meta.get("x", 0.0)))
                y = int(round(meta.get("y", 0.0)))
                rw = max(1, int(round(meta.get("w", 0.0))))
                rh = max(1, int(round(meta.get("h", 0.0))))
                rad = max(0, int(round(meta.get("rad", 0.0))))
                rad = min(rad, min(rw, rh) // 2)
                lines.append(f"RECT 0 1 {x} {y} {x} {y} {rw} {rh} {rad} {r8} {g8} {b8} {a8} 0")
            elif mk == "star" and meta.get("sy", 1) == 1:
                cx = int(round(meta.get("cx", 0.0)))
                cy = int(round(meta.get("cy", 0.0)))
                outer = max(1, int(round(meta.get("outer", 0.0))))
                inner = max(1, int(round(meta.get("inner", 0.0))))
                pts = max(3, int(meta.get("pts", 5)))
                lines.append(f"STAR 0 1 {cx} {cy} {outer} {inner} {pts} 0 {r8} {g8} {b8} {a8}")
            else:
                xs = [p[0] for c in contours for p in c]
                ys = [p[1] for c in contours for p in c]
                if not xs:
                    continue
                y0 = max(0, int(math.floor(min(ys))))
                y1 = min(h, int(math.ceil(max(ys))))
                if y1 <= y0:
                    continue
                evenodd = bool(item.get("evenodd"))
                band = max(1, int(math.ceil((y1 - y0) / float(max(1, max_strips)))))
                y = y0
                emitted = 0
                while y < y1 and emitted < 4 * max_strips:
                    ymid = y + band * 0.5
                    spans = _spans_at_y(contours, ymid, evenodd)
                    bh = min(band, y1 - y)
                    for (xa, xb) in spans:
                        x0i = max(0, int(round(xa)))
                        x1i = min(w, int(round(xb)))
                        if x1i > x0i + 1:
                            lines.append(f"RECT 0 1 {x0i} {y} {x0i} {y} {x1i - x0i} {bh} 0 {r8} {g8} {b8} {a8} 0")
                            emitted += 1
                    y += band
        elif typ == "text":
            txt = str(item.get("text", "")).replace('"', "'").replace("\n", " ")
            if not txt:
                continue
            x = int(round(item.get("x", 0.0)))
            y = int(round(item.get("y", 0.0)))
            size_pct = max(1, min(12, int(round(float(item.get("size", 32.0)) / max(1, h) * 20))))
            lines.append(f'TEXT 0 1 {x} {y} {y} {size_pct} {r8} {g8} {b8} 0 "{txt}"')
        elif typ in ("stroke", "gradient_stroke"):
            # Strokes are not mapped into .rscene (documented limitation).
            continue
    return "\n".join(lines) + "\n"


def render_rscene_with_native(ir: Any, frame_q16: int, out_raw: str | Path,
                              native_bin: str = "/home/antigravity/remotion-rattle/build/remotion-rattle",
                              background=(0, 0, 0), **kwargs) -> dict:
    """Emit .rscene for a frame, render with the native Rattle ELF, save raw bytes."""
    scene = lottie_to_rscene_at_frame(ir, frame_q16, background=background, **kwargs)
    out_path = Path(out_raw)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([native_bin], input=scene.encode("utf-8"),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise RuntimeError(f"remotion-rattle rc={r.returncode}: {r.stderr.decode('utf-8', 'replace')[:500]}")
    out_path.write_bytes(r.stdout)
    return {"rc": r.returncode, "scene": scene, "bytes": len(r.stdout), "out": str(out_path)}


def _cli(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="LottieIR renderer (still / video / rscene)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("still")
    ps.add_argument("json")
    ps.add_argument("out_png")
    ps.add_argument("--frame", type=float, default=0.0)
    ps.add_argument("--background", default="")
    ps.add_argument("--no-loop", action="store_true")
    ps.add_argument("--rate", type=float, default=1.0)
    pv = sub.add_parser("video")
    pv.add_argument("json")
    pv.add_argument("out_mp4")
    pv.add_argument("--fps", type=float, default=None)
    pv.add_argument("--scale", type=float, default=1.0)
    pv.add_argument("--background", default="255,255,255")
    pv.add_argument("--crf", type=int, default=20)
    pr = sub.add_parser("rscene")
    pr.add_argument("json")
    pr.add_argument("out_rscene")
    pr.add_argument("--frame", type=float, default=0.0)
    pr.add_argument("--background", default="0,0,0")
    pa = sub.add_parser("meta")
    pa.add_argument("json")
    a = ap.parse_args(argv)
    if a.cmd == "still":
        bg = None
        if a.background:
            bg = tuple(int(x) for x in a.background.split(","))
        p = render_still_png(a.json, a.frame, a.out_png, background=bg,
                             playback_rate=a.rate, loop=not a.no_loop)
        print(str(p))
        return 0
    if a.cmd == "video":
        bg = tuple(int(x) for x in a.background.split(","))
        res = render_video(a.json, a.out_mp4, fps=a.fps, scale=a.scale, background=bg, crf=a.crf)
        print(json.dumps(res))
        return 0
    if a.cmd == "rscene":
        bg = tuple(int(x) for x in a.background.split(","))
        ir = compile_lottie_file(a.json)
        scene = lottie_to_rscene_at_frame(ir, int(round(a.frame * FRAME_Q16)), background=bg)
        Path(a.out_rscene).write_text(scene, encoding="utf-8")
        print(str(a.out_rscene))
        return 0
    if a.cmd == "meta":
        print(json.dumps(get_lottie_metadata(a.json), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
