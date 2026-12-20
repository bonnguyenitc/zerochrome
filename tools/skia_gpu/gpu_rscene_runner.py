#!/usr/bin/env python3
"""Unified GPU WGSL Rendering Pipeline for ALL .rscene & Zero-Chromium .tsx Compositions.

Drives `ui_compositor.wgsl` compiled into `wgpu_backend/target/release/librr_wgpu.so`
via ctypes (`rr_gpu_ui_render_frame`), keeping the Vulkan device, compute pipelines,
and GPU framebuffers hot across all frames with zero subprocess startup per frame.

Supports:
  - Full `.rscene` DSL: BG (solid & vertical/horizontal/diagonal gradient), RECT /
    ROUNDED_RECT (analytic 1px AA SDF + blend modes), CIRCLE, RING, GLOW, LINE
    (capsule SDF), BAR, STAR, BLUR (ROI-bounded separable Gaussian backdrop blur),
    VTEXT (exact GPU-native vfont SDF strokes), TEXT (HarfBuzz/FreeType RGBA sprite
    upload via tools/fonts_ffi/librr_fonts.so with VGLYPH fallback), SPRITE / IMG /
    IMG_MASK (QOI/PNG/BMP/PPM RGBA atlas blitting w/ scale, alpha, rotation, blend),
    FADE, GRAIN, and CAPTION.
  - Zero-Chromium `.tsx` compositions via `tools/tsx_compiler` -> `.rscene` -> GPU WGSL.
  - Zero-temp-file piped video encoding straight into `ffmpeg` (`-pix_fmt rgba -i pipe:0`).
"""

from __future__ import annotations

import argparse
import ctypes
import functools
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
WGPU_LIB_PATH = HERE / "wgpu_backend" / "target" / "release" / "librr_wgpu.so"
TSX_COMPILER_DIR = REPO_ROOT / "tools" / "tsx_compiler"
FONTS_FFI_DIR = REPO_ROOT / "tools" / "fonts_ffi"

# Primitive kinds matching ui_compositor.wgsl & ui_gpu.rs
KIND_BG = 1
KIND_RECT = 2
KIND_CIRCLE = 3
KIND_RING = 4
KIND_GLOW = 5
KIND_LINE = 6
KIND_VGLYPH = 7
KIND_SPRITE = 8
KIND_BLUR = 9
KIND_STAR = 10
KIND_FADE = 11
KIND_GRAIN = 12
KIND_MESH_BG = 13
KIND_ORB = 14
KIND_HEX_RADAR = 15
KIND_WAVEFORM = 16
KIND_RAIN = 17
KIND_SPARKLE = 18

# Blend modes matching ui_compositor.wgsl
BLEND_NORMAL = 0
BLEND_SCREEN = 1
BLEND_ADD = 2
BLEND_MULTIPLY = 3

# Map dsl.rt blend IDs (0=Normal, 1=Multiply, 2=Screen, 3=Add, 4=Overlay) -> WGSL blend modes
_DSL_BLEND_TO_WGSL = {
    0: BLEND_NORMAL,
    1: BLEND_MULTIPLY,
    2: BLEND_SCREEN,
    3: BLEND_ADD,
    4: BLEND_SCREEN,
}

_BLEND_NAME_TO_WGSL = {
    "normal": BLEND_NORMAL,
    "screen": BLEND_SCREEN,
    "add": BLEND_ADD,
    "multiply": BLEND_MULTIPLY,
}

# Exact 64-byte C-ABI struct matching Rust `ui_gpu::UiPrim`
UI_PRIM_DTYPE = np.dtype(
    [
        ("p0", "<f4", (4,)),
        ("p1", "<f4", (4,)),
        ("col", "<f4", (4,)),
        ("meta", "<u4", (4,)),
    ],
    align=False,
)
assert UI_PRIM_DTYPE.itemsize == 64

# Exact VFONT offset/count tables matching crates/remotion_fx/src/vfont.rt
_VFONT_OFFSETS = (
    0, 3, 13, 22, 30, 34, 37, 48, 51, 54, 59, 62, 64, 68, 71, 83, 89, 102, 109, 120, 122,
    129, 131, 135, 137, 140, 143, 152, 155, 161, 172, 175, 183, 194, 196, 211, 222, 223,
    224, 226, 227, 229, 231, 240, 241, 252, 253, 260, 264,
)
_VFONT_COUNTS = (
    3, 10, 9, 8, 4, 3, 11, 3, 3, 5, 3, 2, 4, 3, 12, 6, 13, 7, 11, 2, 7,
    2, 4, 2, 3, 3, 9, 3, 6, 11, 3, 8, 11, 2, 15, 11, 1, 1,
    2, 1, 2, 2, 9, 1, 11, 1, 7, 4, 4,
)
_SYMBOL_MAP = {
    45: 36,  # '-'
    46: 37,  # '.'
    58: 38,  # ':'
    47: 39,  # '/'
    33: 40,  # '!'
    43: 41,  # '+'
    37: 42,  # '%'
    95: 43,  # '_'
    38: 44,  # '&'
    44: 45,  # ','
    63: 46,  # '?'
    40: 47,  # '('
    41: 48,  # ')'
}


def pack_rgba_u32(r: int, g: int, b: int, a: int = 255) -> int:
    return (
        (max(0, min(255, int(r))) & 255)
        | ((max(0, min(255, int(g))) & 255) << 8)
        | ((max(0, min(255, int(b))) & 255) << 16)
        | ((max(0, min(255, int(a))) & 255) << 24)
    )


def _vfont_glyph_index(ch: int) -> Tuple[int, bool]:
    if 65 <= ch <= 90:
        return ch - 65, False
    if 97 <= ch <= 122:
        return ch - 97, True
    if 48 <= ch <= 57:
        return ch - 48 + 26, False
    return _SYMBOL_MAP.get(ch, -1), False


def _vchar_advance(size_px: int) -> int:
    return max(1, (size_px * 76 + 50) // 100)


def _measure_vtext_width(length: int, size_px: int) -> int:
    if length <= 0 or size_px <= 0:
        return 0
    adv = _vchar_advance(size_px)
    gw = max(1, (size_px * 66 + 50) // 100)
    return (length - 1) * adv + gw


def _fit_vtext_size(length: int, max_width: int, max_size: int) -> int:
    if max_size <= 1:
        return 1
    if length == 0:
        return max_size
    if max_width <= 0:
        return 1
    denom = (length - 1) * 76 + 66
    if denom <= 0:
        return max_size
    s = max(1, min(max_size, (max_width * 100) // denom))
    while s > 1 and _measure_vtext_width(length, s) > max_width:
        s -= 1
    return s


# ---------------------------------------------------------------------------
# Fast QOI Decoder + Image Loader (QOI / PNG / BMP / PPM)
# ---------------------------------------------------------------------------

def decode_qoi_rgba(data: bytes) -> Tuple[int, int, np.ndarray]:
    """Decode QOI image bytes into contiguous (H, W, 4) uint8 straight RGBA."""
    if len(data) < 22 or data[:4] != b"qoif":
        raise ValueError("not a valid QOI file")
    w, h, _channels, _colorspace = struct.unpack(">IIBB", data[4:14])
    if w == 0 or h == 0 or w * h > 64_000_000:
        raise ValueError(f"invalid QOI dimensions {w}x{h}")

    total = w * h
    out = bytearray(total * 4)
    index = [[0, 0, 0, 0] for _ in range(64)]
    r, g, b, a = 0, 0, 0, 255
    run = 0
    p = 14
    chunks_end = len(data) - 8
    px_pos = 0
    mv = memoryview(data)

    for _ in range(total):
        if run > 0:
            run -= 1
        elif p < chunks_end:
            b1 = mv[p]
            p += 1
            if b1 == 0xFE:  # QOI_OP_RGB
                r, g, b = mv[p], mv[p + 1], mv[p + 2]
                p += 3
            elif b1 == 0xFF:  # QOI_OP_RGBA
                r, g, b, a = mv[p], mv[p + 1], mv[p + 2], mv[p + 3]
                p += 4
            else:
                tag = b1 & 0xC0
                if tag == 0x00:  # QOI_OP_INDEX
                    px = index[b1]
                    r, g, b, a = px[0], px[1], px[2], px[3]
                elif tag == 0x40:  # QOI_OP_DIFF
                    r = (r + ((b1 >> 4) & 0x03) - 2) & 0xFF
                    g = (g + ((b1 >> 2) & 0x03) - 2) & 0xFF
                    b = (b + (b1 & 0x03) - 2) & 0xFF
                elif tag == 0x80:  # QOI_OP_LUMA
                    b2 = mv[p]
                    p += 1
                    vg = (b1 & 0x3F) - 32
                    r = (r + vg - 8 + ((b2 >> 4) & 0x0F)) & 0xFF
                    g = (g + vg) & 0xFF
                    b = (b + vg - 8 + (b2 & 0x0F)) & 0xFF
                else:  # QOI_OP_RUN
                    run = b1 & 0x3F
            hidx = (r * 3 + g * 5 + b * 7 + a * 11) & 63
            index[hidx][0] = r
            index[hidx][1] = g
            index[hidx][2] = b
            index[hidx][3] = a
        out[px_pos] = r
        out[px_pos + 1] = g
        out[px_pos + 2] = b
        out[px_pos + 3] = a
        px_pos += 4

    arr = np.frombuffer(out, dtype=np.uint8).reshape(h, w, 4).copy()
    return w, h, arr


def encode_qoi_rgba(rgba: np.ndarray) -> bytes:
    """Encode (H, W, 4) uint8 RGBA image to QOI bytes (useful for tests & fixtures)."""
    arr = np.ascontiguousarray(rgba, dtype=np.uint8)
    h, w, ch = arr.shape
    assert ch == 4
    out = bytearray(struct.pack(">4sIIBB", b"qoif", w, h, 4, 0))
    flat = arr.reshape(-1, 4)
    index = [(0, 0, 0, 0)] * 64
    pr, pg, pb, pa = 0, 0, 0, 255
    run = 0
    total = len(flat)
    for i in range(total):
        r, g, b, a = int(flat[i, 0]), int(flat[i, 1]), int(flat[i, 2]), int(flat[i, 3])
        if r == pr and g == pg and b == pb and a == pa:
            run += 1
            if run == 62 or i == total - 1:
                out.append(0xC0 | (run - 1))
                run = 0
        else:
            if run > 0:
                out.append(0xC0 | (run - 1))
                run = 0
            hidx = (r * 3 + g * 5 + b * 7 + a * 11) & 63
            if index[hidx] == (r, g, b, a):
                out.append(hidx)
            else:
                index[hidx] = (r, g, b, a)
                if a == pa:
                    vr = (r - pr + 128) % 256 - 128
                    vg = (g - pg + 128) % 256 - 128
                    vb = (b - pb + 128) % 256 - 128
                    vg_r = vr - vg
                    vg_b = vb - vg
                    if -2 <= vr <= 1 and -2 <= vg <= 1 and -2 <= vb <= 1:
                        out.append(0x40 | ((vr + 2) << 4) | ((vg + 2) << 2) | (vb + 2))
                    elif -32 <= vg <= 31 and -8 <= vg_r <= 7 and -8 <= vg_b <= 7:
                        out.append(0x80 | (vg + 32))
                        out.append(((vg_r + 8) << 4) | (vg_b + 8))
                    else:
                        out.extend((0xFE, r, g, b))
                else:
                    out.extend((0xFF, r, g, b, a))
            pr, pg, pb, pa = r, g, b, a
    out.extend(b"\x00\x00\x00\x00\x00\x00\x00\x01")
    return bytes(out)


_NATIVE_QOI_LIB: Any = None
_NATIVE_QOI_TRIED = False


def _get_native_qoi_fn() -> Any:
    global _NATIVE_QOI_LIB, _NATIVE_QOI_TRIED
    if _NATIVE_QOI_TRIED:
        return _NATIVE_QOI_LIB
    _NATIVE_QOI_TRIED = True
    try:
        if WGPU_LIB_PATH.exists():
            lib = ctypes.CDLL(str(WGPU_LIB_PATH))
            fn = lib.rr_gpu_decode_qoi
            fn.argtypes = [
                ctypes.c_char_p,
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint8),
                ctypes.c_size_t,
            ]
            fn.restype = ctypes.c_int32
            _NATIVE_QOI_LIB = fn
    except Exception:
        _NATIVE_QOI_LIB = None
    return _NATIVE_QOI_LIB


def decode_qoi_rgba_fast(data: bytes) -> Tuple[int, int, np.ndarray]:
    """Decode QOI bytes via native Rust librr_wgpu.so (~140x faster), with pure-Python fallback."""
    fn = _get_native_qoi_fn()
    if fn is not None and len(data) >= 22 and data[:4] == b"qoif":
        w_c = ctypes.c_uint32(0)
        h_c = ctypes.c_uint32(0)
        rc = fn(data, len(data), ctypes.byref(w_c), ctypes.byref(h_c), None, 0)
        if rc == 0 and w_c.value > 0 and h_c.value > 0:
            w, h = int(w_c.value), int(h_c.value)
            arr = np.empty((h, w, 4), dtype=np.uint8)
            rc2 = fn(
                data,
                len(data),
                ctypes.byref(w_c),
                ctypes.byref(h_c),
                arr.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                arr.nbytes,
            )
            if rc2 == 0:
                return w, h, arr
    return decode_qoi_rgba(data)


def load_image_rgba_u32(path: Path) -> Tuple[int, int, np.ndarray]:
    """Load QOI/PNG/BMP/PPM image into packed little-endian RGBA8 uint32 flat array."""
    raw = path.read_bytes()
    if len(raw) >= 14 and raw[:4] == b"qoif":
        w, h, rgba = decode_qoi_rgba_fast(raw)
    else:
        with Image.open(io.BytesIO(raw)) as im:
            rgba_im = im.convert("RGBA")
            w, h = rgba_im.size
            rgba = np.asarray(rgba_im, dtype=np.uint8)
    packed = np.ascontiguousarray(rgba).view(np.uint32).reshape(-1).copy()
    return w, h, packed


# ---------------------------------------------------------------------------
# Optional HarfBuzz / FreeType TEXT Sprite Rasterizer (via tools/fonts_ffi)
# ---------------------------------------------------------------------------

_FONTS_MOD: Any = None
_FONTS_LOAD_TRIED = False


def _get_fonts_renderer() -> Any:
    global _FONTS_MOD, _FONTS_LOAD_TRIED
    if _FONTS_LOAD_TRIED:
        return _FONTS_MOD
    _FONTS_LOAD_TRIED = True
    tr_path = FONTS_FFI_DIR / "text_renderer.py"
    so_path = FONTS_FFI_DIR / "librr_fonts.so"
    if not tr_path.exists() or not so_path.exists():
        return None
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("_rr_fonts_tr", str(tr_path))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.lib()
        _FONTS_MOD = mod
    except Exception:
        _FONTS_MOD = None
    return _FONTS_MOD


def rasterize_text_sprite_u32(
    text: str,
    size_px: float,
    rgb: Tuple[int, int, int],
    alpha: int = 255,
    font_path: Optional[str] = None,
    shadow: bool = True,
) -> Optional[Tuple[int, int, np.ndarray]]:
    """Render UTF-8 text via librr_fonts.so (HarfBuzz+FreeType) into packed RGBA8 u32."""
    mod = _get_fonts_renderer()
    if mod is None or not text:
        return None
    try:
        fpath = font_path or getattr(mod, "DEJAVU_SANS", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        if not os.path.exists(fpath):
            return None
        glyphs = mod.shape_text(text, font_path=fpath, size=float(size_px))
        if not glyphs:
            return None
        metrics = mod.font_metrics(fpath, 0, float(size_px))
        total_adv = sum(g["x_advance"] for g in glyphs)
        asc = max(int(math.ceil(metrics["ascent_exact"])), int(size_px))
        desc = max(int(math.ceil(abs(metrics["descent_exact"]))), int(size_px * 0.3))
        pad = 4
        w = max(8, int(math.ceil(total_adv)) + pad * 2 + 4)
        h = max(8, asc + desc + pad * 2 + 4)
        buf = np.zeros((h, w, 4), dtype=np.uint8)
        L = mod.lib()
        utf8 = text.encode("utf-8")
        bx = float(pad)
        by = float(pad + asc)

        if shadow:
            sh_rgba = (4 << 24) | (6 << 16) | (18 << 8) | 200
            sh_off = max(1.0, size_px / 16.0)
            L.rr_render_text_rgba(
                os.fsencode(fpath), 0, float(size_px), 0, 0,
                utf8, len(utf8), bx + sh_off, by + sh_off,
                buf.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                w, h, ctypes.c_uint32(sh_rgba), 0,
            )

        fg_rgba = (
            ((int(rgb[0]) & 255) << 24)
            | ((int(rgb[1]) & 255) << 16)
            | ((int(rgb[2]) & 255) << 8)
            | (int(alpha) & 255)
        )
        L.rr_render_text_rgba(
            os.fsencode(fpath), 0, float(size_px), 0, 0,
            utf8, len(utf8), bx, by,
            buf.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
            w, h, ctypes.c_uint32(fg_rgba), 0,
        )
        packed = np.ascontiguousarray(buf).view(np.uint32).reshape(-1).copy()
        return w, h, packed
    except Exception:
        return None


# ---------------------------------------------------------------------------
# In-Process Vulkan UI GPU Renderer (librr_wgpu.so ctypes singleton)
# ---------------------------------------------------------------------------

class GpuUiRenderer:
    """In-process Vulkan WGSL UI compositor backed by `librr_wgpu.so`."""

    def __init__(self, lib_path: str | Path = WGPU_LIB_PATH):
        self.lib_path = Path(lib_path)
        if not self.lib_path.exists():
            raise FileNotFoundError(
                f"librr_wgpu.so not found at {self.lib_path}; build tools/skia_gpu/wgpu_backend with cargo build --release"
            )
        self.lib = ctypes.CDLL(str(self.lib_path))
        self.lib.rr_gpu_init.restype = ctypes.c_int32
        self.lib.rr_gpu_info_json.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self.lib.rr_gpu_info_json.restype = ctypes.c_int32
        self.lib.rr_gpu_ui_validate.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self.lib.rr_gpu_ui_validate.restype = ctypes.c_int32
        self.lib.rr_gpu_ui_render_frame.argtypes = [
            ctypes.c_int32,  # w
            ctypes.c_int32,  # h
            ctypes.c_uint32,  # bg_mode
            ctypes.c_uint32,  # bg_c0_rgba
            ctypes.c_uint32,  # bg_c1_rgba
            ctypes.c_void_p,  # prims_ptr
            ctypes.c_uint32,  # prim_count
            ctypes.c_void_p,  # atlas_ptr
            ctypes.c_uint32,  # atlas_len
            ctypes.POINTER(ctypes.c_uint8),  # out_rgba
            ctypes.c_size_t,  # out_cap
        ]
        self.lib.rr_gpu_ui_render_frame.restype = ctypes.c_int32
        self.lib.rr_gpu_shutdown.restype = None

        rc = self.lib.rr_gpu_init()
        if rc != 1:
            raise RuntimeError(f"rr_gpu_init failed (rc={rc})")

        self._img_cache: Dict[str, Tuple[int, int, np.ndarray]] = {}
        self._text_cache: Dict[Tuple[str, int, Tuple[int, int, int], int], Optional[Tuple[int, int, np.ndarray]]] = {}

    def info(self) -> Dict[str, Any]:
        buf = ctypes.create_string_buffer(2048)
        n = self.lib.rr_gpu_info_json(buf, len(buf))
        if n <= 0:
            raise RuntimeError("rr_gpu_info_json failed")
        return json.loads(buf.value.decode("utf-8"))

    def validate(self) -> Dict[str, Any]:
        buf = ctypes.create_string_buffer(4096)
        n = self.lib.rr_gpu_ui_validate(buf, len(buf))
        if n <= 0:
            raise RuntimeError(f"rr_gpu_ui_validate failed (rc={n})")
        return json.loads(buf.value.decode("utf-8"))

    def render_prims(
        self,
        width: int,
        height: int,
        prims: np.ndarray,
        atlas: Optional[np.ndarray] = None,
        bg_mode: int = 0,
        bg_c0: Tuple[int, int, int, int] = (8, 10, 20, 255),
        bg_c1: Tuple[int, int, int, int] = (8, 10, 20, 255),
    ) -> Tuple[np.ndarray, float]:
        prims_c = np.ascontiguousarray(prims, dtype=UI_PRIM_DTYPE)
        p_count = len(prims_c)
        p_ptr = prims_c.ctypes.data if p_count > 0 else 0

        if atlas is not None and len(atlas) > 0:
            atlas_c = np.ascontiguousarray(atlas, dtype=np.uint32)
            a_len = len(atlas_c)
            a_ptr = atlas_c.ctypes.data
        else:
            atlas_c = None
            a_len = 0
            a_ptr = 0

        out_arr = np.empty((height, width, 4), dtype=np.uint8)
        out_ptr = out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8))
        c0_u32 = pack_rgba_u32(*bg_c0)
        c1_u32 = pack_rgba_u32(*bg_c1)

        t0 = time.perf_counter()
        rc = self.lib.rr_gpu_ui_render_frame(
            int(width),
            int(height),
            int(bg_mode),
            ctypes.c_uint32(c0_u32),
            ctypes.c_uint32(c1_u32),
            ctypes.c_void_p(p_ptr),
            ctypes.c_uint32(p_count),
            ctypes.c_void_p(a_ptr),
            ctypes.c_uint32(a_len),
            out_ptr,
            out_arr.nbytes,
        )
        ms = (time.perf_counter() - t0) * 1000.0
        if rc != 0:
            raise RuntimeError(f"rr_gpu_ui_render_frame failed (rc={rc})")
        return out_arr, ms

    def _load_cached_image(self, rel_or_abs: str, asset_root: Optional[str]) -> Tuple[int, int, np.ndarray]:
        p = Path(rel_or_abs)
        if not p.is_absolute() and asset_root:
            p = Path(asset_root) / p
        key = str(p.resolve())
        cached = self._img_cache.get(key)
        if cached is None:
            cached = load_image_rgba_u32(p)
            self._img_cache[key] = cached
        return cached

    def _render_cached_text_sprite(
        self, text: str, size_px: int, rgb: Tuple[int, int, int], alpha: int = 255
    ) -> Optional[Tuple[int, int, np.ndarray]]:
        key = (text, int(size_px), rgb, int(alpha))
        if key not in self._text_cache:
            self._text_cache[key] = rasterize_text_sprite_u32(text, float(size_px), rgb, alpha=alpha, shadow=True)
        return self._text_cache[key]

    def render_rscene_frame(
        self,
        scene: Dict[str, Any],
        frame: int,
        asset_root: Optional[str] = None,
    ) -> Tuple[np.ndarray, float]:
        cfg = scene["config"]
        w, h, fps = int(cfg["width"]), int(cfg["height"]), int(cfg["fps"])
        prims, atlas, bg_mode, bg_c0, bg_c1 = build_frame_prims(
            scene,
            frame,
            w,
            h,
            fps,
            asset_root=asset_root,
            image_loader=self._load_cached_image,
            text_rasterizer=self._render_cached_text_sprite,
        )
        return self.render_prims(w, h, prims, atlas=atlas, bg_mode=bg_mode, bg_c0=bg_c0, bg_c1=bg_c1)


_SHARED_RENDERER: Optional[GpuUiRenderer] = None
_SHARED_LOCK = threading.Lock()


def get_renderer() -> GpuUiRenderer:
    global _SHARED_RENDERER
    if _SHARED_RENDERER is not None:
        return _SHARED_RENDERER
    with _SHARED_LOCK:
        if _SHARED_RENDERER is not None:
            return _SHARED_RENDERER
        _SHARED_RENDERER = GpuUiRenderer()
        return _SHARED_RENDERER


def is_gpu_available() -> bool:
    if not WGPU_LIB_PATH.exists():
        return False
    try:
        r = get_renderer()
        v = r.validate()
        return bool(v.get("ok"))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Fast Frame-Bucketed .rscene Parser & Primitive Evaluator
# ---------------------------------------------------------------------------

def _trunc_div(a: int, b: int) -> int:
    return -((-a) // b) if a < 0 else a // b


@functools.lru_cache(maxsize=2048)
def _spring_snappy_q16(frame: int, fps: int) -> int:
    """Exact Q16 fixed-point SpringConfig::snappy() matching crates/remotion_animate/src/spring.rt."""
    if frame <= 0 or fps <= 0:
        return 0
    scale = 65536
    stiffness = 180 * scale
    damping = 14 * scale
    dt = max(1, scale // (fps * 4))
    x = 0
    v = 0
    for _ in range(frame * 4):
        f_spring = _trunc_div(-stiffness * (x - scale), scale)
        f_damp = _trunc_div(-damping * v, scale)
        accel = f_spring + f_damp
        v = v + _trunc_div(accel * dt, scale)
        x = x + _trunc_div(v * dt, scale)
    return x


def _eval_ease(local: int, dur: int, fps: int, ease_id: int) -> float:
    if ease_id == 3:
        return _spring_snappy_q16(int(local), int(fps)) / 65536.0
    span = max(dur - 1, 1)
    t = max(0.0, min(1.0, float(local) / float(span)))
    if ease_id == 1:
        return 1.0 - (1.0 - t) * (1.0 - t)
    if ease_id == 2:
        return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0
    if ease_id == 4:
        return t * t * (3.0 - 2.0 * t)
    return t


def _lerp_i32(a: int, b: int, t: float) -> int:
    tq = int(t * 65536.0)
    return a + int(((b - a) * tq) / 65536)


def _split_line_with_quote(line: str) -> Tuple[List[str], Optional[str]]:
    q_idx = line.find('"')
    if q_idx < 0:
        return line.split(), None
    head = line[:q_idx].split()
    tail = line[q_idx + 1 :]
    end_q = tail.rfind('"')
    quoted = tail[:end_q] if end_q >= 0 else tail
    # Unescape \" and \\
    quoted = quoted.replace('\\"', '"').replace("\\\\", "\\")
    return head, quoted


def _parse_blend_tok(tok: str) -> int:
    low = tok.lower()
    if low in _BLEND_NAME_TO_WGSL:
        return _BLEND_NAME_TO_WGSL[low]
    try:
        return _DSL_BLEND_TO_WGSL.get(int(tok), BLEND_NORMAL)
    except ValueError:
        return BLEND_NORMAL


def parse_rscene(text: str) -> Dict[str, Any]:
    """Parse `.rscene` into frame-bucketed layers for O(active_layers) per-frame eval."""
    cfg = {"width": 640, "height": 360, "fps": 30, "duration": 120}
    by_frame: Dict[int, List[Tuple[int, Tuple[Any, ...]]]] = {}
    multi: List[Tuple[int, int, int, Tuple[Any, ...]]] = []  # (order, from, end, rec)
    captions: List[Tuple[int, int, str]] = []
    order = 0

    def push_layer(frm: int, dur: int, rec: Tuple[Any, ...]) -> None:
        nonlocal order
        if dur <= 0:
            return
        if dur == 1:
            lst = by_frame.get(frm)
            if lst is None:
                by_frame[frm] = [(order, rec)]
            else:
                lst.append((order, rec))
        else:
            multi.append((order, frm, frm + dur, rec))
        order += 1

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line[0] == "#":
            continue
        if '"' in line:
            parts, qstr = _split_line_with_quote(line)
        else:
            parts = line.split()
            qstr = None
        if not parts:
            continue
        cmd = parts[0]

        if cmd == "CONFIG" and len(parts) >= 5:
            cfg = {
                "width": int(parts[1]),
                "height": int(parts[2]),
                "fps": int(parts[3]),
                "duration": int(parts[4]),
            }
        elif cmd == "BG" and len(parts) >= 9:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "BG", 1,
                int(parts[3]), int(parts[4]), int(parts[5]), 255,
                int(parts[6]), int(parts[7]), int(parts[8]), 255,
            ))
        elif cmd == "BG_SOLID" and len(parts) >= 6:
            frm, dur = int(parts[1]), int(parts[2])
            a = int(parts[6]) if len(parts) >= 7 else 255
            r, g, b = int(parts[3]), int(parts[4]), int(parts[5])
            push_layer(frm, dur, ("BG", 0, r, g, b, a, r, g, b, a))
        elif cmd == "BG_GRADIENT" and len(parts) >= 10:
            frm, dur = int(parts[1]), int(parts[2])
            mode_s = parts[3].lower()
            mode_map = {"v": 1, "vertical": 1, "h": 2, "horizontal": 2, "diag": 3, "diagonal": 3, "diag_tl_br": 3, "diag_bl_tr": 4}
            gmode = mode_map.get(mode_s, int(mode_s) if mode_s.isdigit() else 1)
            push_layer(frm, dur, (
                "BG", gmode,
                int(parts[4]), int(parts[5]), int(parts[6]), 255,
                int(parts[7]), int(parts[8]), int(parts[9]), 255,
            ))
        elif cmd in ("RECT", "ROUNDED_RECT") and len(parts) >= 15:
            frm, dur = int(parts[1]), int(parts[2])
            blend = _parse_blend_tok(parts[15]) if len(parts) >= 16 else BLEND_NORMAL
            push_layer(frm, dur, (
                "RECT", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]),
                int(parts[10]), int(parts[11]), int(parts[12]), int(parts[13]),
                int(parts[14]), blend,
            ))
        elif cmd == "CIRCLE" and len(parts) >= 14:
            frm, dur = int(parts[1]), int(parts[2])
            blend = _parse_blend_tok(parts[14]) if len(parts) >= 15 else BLEND_NORMAL
            push_layer(frm, dur, (
                "CIRCLE", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]),
                int(parts[9]), int(parts[10]), int(parts[11]), int(parts[12]),
                int(parts[13]), blend,
            ))
        elif cmd == "RING" and len(parts) >= 11:
            frm, dur = int(parts[1]), int(parts[2])
            blend = _parse_blend_tok(parts[11]) if len(parts) >= 12 else BLEND_NORMAL
            push_layer(frm, dur, (
                "RING",
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]), int(parts[10]),
                blend,
            ))
        elif cmd == "GLOW" and len(parts) >= 10:
            frm, dur = int(parts[1]), int(parts[2])
            blend = _parse_blend_tok(parts[10]) if len(parts) >= 11 else BLEND_NORMAL
            push_layer(frm, dur, (
                "GLOW",
                int(parts[3]), int(parts[4]), int(parts[5]),
                int(parts[6]), int(parts[7]), int(parts[8]), int(parts[9]),
                blend,
            ))
        elif cmd == "LINE" and len(parts) >= 12:
            frm, dur = int(parts[1]), int(parts[2])
            blend = _parse_blend_tok(parts[12]) if len(parts) >= 13 else BLEND_NORMAL
            push_layer(frm, dur, (
                "LINE",
                float(parts[3]), float(parts[4]), float(parts[5]), float(parts[6]),
                float(parts[7]),
                int(parts[8]), int(parts[9]), int(parts[10]), int(parts[11]),
                blend,
            ))
        elif cmd == "BAR" and len(parts) >= 11:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "BAR", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]), int(parts[10]),
            ))
        elif cmd == "STAR" and len(parts) >= 13:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "STAR", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]),
                int(parts[9]), int(parts[10]), int(parts[11]), int(parts[12]),
            ))
        elif cmd == "BLUR" and len(parts) >= 8:
            frm, dur = int(parts[1]), int(parts[2])
            sigma_ov = float(parts[8]) if len(parts) >= 9 else 0.0
            push_layer(frm, dur, (
                "BLUR",
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                float(parts[7]), sigma_ov,
            ))
        elif cmd == "VTEXT" and len(parts) >= 11 and qstr is not None:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "VTEXT", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]), int(parts[10]),
                qstr,
            ))
        elif cmd == "TEXT" and len(parts) >= 11 and qstr is not None:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "TEXT", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]), int(parts[10]),
                qstr,
            ))
        elif cmd == "SPRITE" and len(parts) >= 14 and qstr is not None:
            frm, dur = int(parts[1]), int(parts[2])
            rot0 = int(parts[14]) if len(parts) >= 15 else 0
            push_layer(frm, dur, (
                "SPRITE", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]), rot0,
                int(parts[10]), int(parts[11]), int(parts[12]), int(parts[13]),
                qstr,
            ))
        elif cmd == "IMG" and len(parts) >= 11 and qstr is not None:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "IMG", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]), 0, int(parts[10]),
                qstr,
            ))
        elif cmd == "IMG_MASK" and len(parts) >= 12 and qstr is not None:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "IMG", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]), int(parts[10]), int(parts[11]),
                qstr,
            ))
        elif cmd == "FADE" and len(parts) >= 9:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "FADE", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]),
                int(parts[6]), int(parts[7]), int(parts[8]),
            ))
        elif cmd == "GRAIN" and len(parts) >= 4:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, ("GRAIN", int(parts[3])))
        elif cmd == "MESH_BG" and len(parts) >= 8:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "MESH_BG", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]), int(parts[7]),
            ))
        elif cmd == "ORB" and len(parts) >= 16:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "ORB", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]),
                int(parts[7]), int(parts[8]), int(parts[9]), int(parts[10]),
                int(parts[11]), int(parts[12]), int(parts[13]), int(parts[14]), int(parts[15]),
            ))
        elif cmd == "HEX_RADAR" and len(parts) >= 6:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "HEX_RADAR", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]),
            ))
        elif cmd == "WAVEFORM" and len(parts) >= 8:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "WAVEFORM", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6]), int(parts[7]),
            ))
        elif cmd == "RAIN" and len(parts) >= 6:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "RAIN", frm, dur,
                int(parts[3]), int(parts[4]), int(parts[5]),
            ))
        elif cmd == "SPARKLE" and len(parts) >= 5:
            frm, dur = int(parts[1]), int(parts[2])
            push_layer(frm, dur, (
                "SPARKLE", frm, dur,
                int(parts[3]), int(parts[4]),
            ))
        elif cmd == "CAPTION" and len(parts) >= 3 and qstr is not None:
            captions.append((int(parts[1]), int(parts[2]), qstr))

    return {
        "config": cfg,
        "by_frame": by_frame,
        "multi": multi,
        "captions": captions,
    }


def _emit_vtext_glyphs(
    out_rows: List[Tuple[Any, ...]],
    text: str,
    cx: int,
    y: int,
    size_px: int,
    rgb: Tuple[float, float, float],
    alpha: float,
    max_w: int,
    with_shadow: bool = True,
) -> None:
    if not text or size_px <= 0:
        return
    sz = _fit_vtext_size(len(text), max_w, size_px)
    tw = _measure_vtext_width(len(text), sz)
    adv = _vchar_advance(sz)
    rad = max(sz / 17.0, 176.0 / 256.0)
    pad = rad + 2.0
    gw = sz * 0.70 + 2.0

    passes: List[Tuple[int, int, Tuple[float, float, float, float]]] = []
    if with_shadow:
        off_x = max(1, sz // 18)
        off_y = max(1, sz // 14)
        passes.append((cx - tw // 2 + off_x, y + off_y, (4.0 / 255.0, 6.0 / 255.0, 18.0 / 255.0, (200.0 / 255.0) * alpha)))
    passes.append((cx - tw // 2, y, (rgb[0], rgb[1], rgb[2], alpha)))

    for x_start, y_pos, col in passes:
        cur_x = x_start
        for ch_s in text:
            ch = ord(ch_s) if ord(ch_s) < 128 else 32
            if ch != 32:
                gidx, is_lower = _vfont_glyph_index(ch)
                if gidx >= 0:
                    s0 = _VFONT_OFFSETS[gidx]
                    sc = _VFONT_COUNTS[gidx]
                    bx0 = float(cur_x) - pad
                    by0 = float(y_pos) - pad
                    bx1 = float(cur_x) + gw + pad
                    by1 = float(y_pos) + float(sz) + pad
                    out_rows.append((
                        (float(cur_x), float(y_pos), float(sz), 1.0 if is_lower else 0.0),
                        (bx0, by0, bx1, by1),
                        col,
                        (KIND_VGLYPH, s0, sc, 0),
                    ))
            cur_x += adv


def build_frame_prims(
    scene: Dict[str, Any],
    frame: int,
    width: int,
    height: int,
    fps: int,
    asset_root: Optional[str] = None,
    image_loader: Optional[Callable[[str, Optional[str]], Tuple[int, int, np.ndarray]]] = None,
    text_rasterizer: Optional[Callable[[str, int, Tuple[int, int, int], int], Optional[Tuple[int, int, np.ndarray]]]] = None,
) -> Tuple[np.ndarray, Optional[np.ndarray], int, Tuple[int, int, int, int], Tuple[int, int, int, int]]:
    """Evaluate all active layers at `frame` into a contiguous `UiPrim` array + sprite atlas."""
    active_single = scene["by_frame"].get(frame)
    multi = scene["multi"]

    if not multi:
        ordered = [r for _, r in (active_single or ())]
    elif not active_single:
        ordered = [r for _, frm, end, r in multi if frm <= frame < end]
    else:
        combined: List[Tuple[int, Tuple[Any, ...]]] = list(active_single)
        for ord_i, frm, end, rec in multi:
            if frm <= frame < end:
                combined.append((ord_i, rec))
        combined.sort(key=lambda x: x[0])
        ordered = [r for _, r in combined]

    bg_mode = 0
    bg_c0 = (8, 10, 20, 255)
    bg_c1 = (8, 10, 20, 255)
    has_bg = False

    rows: List[Tuple[Any, ...]] = []
    atlas_chunks: List[np.ndarray] = []
    atlas_offset = 0
    inv255 = 1.0 / 255.0
    max_text_w = width - 32 if width > 32 else width

    def append_atlas(u32_pixels: np.ndarray) -> int:
        nonlocal atlas_offset
        off = atlas_offset
        atlas_chunks.append(u32_pixels)
        atlas_offset += len(u32_pixels)
        return off

    for rec in ordered:
        kind = rec[0]
        if kind == "BG":
            _, gmode, r0, g0, b0, a0, r1, g1, b1, a1 = rec
            if not rows and not has_bg and a0 == 255:
                bg_mode = gmode
                bg_c0 = (r0, g0, b0, a0)
                bg_c1 = (r1, g1, b1, a1)
                has_bg = True
            else:
                rows.append((
                    (0.0, 0.0, float(width), float(height)),
                    (r1 * inv255, g1 * inv255, b1 * inv255, a1 * inv255),
                    (r0 * inv255, g0 * inv255, b0 * inv255, a0 * inv255),
                    (KIND_BG, gmode, 0, 0),
                ))
        elif kind == "RECT":
            _, frm, dur, x0, y0, x1, y1, rw, rh, rad, r, g, b, a, ease, blend = rec
            if rw <= 0 or rh <= 0 or a <= 0:
                continue
            if x0 == x1 and y0 == y1:
                x, y = x0, y0
            else:
                t = _eval_ease(frame - frm, dur, fps, ease)
                x = _lerp_i32(x0, x1, t)
                y = _lerp_i32(y0, y1, t)
            rows.append((
                (float(x), float(y), float(rw), float(rh)),
                (float(rad), 0.0, 0.0, 0.0),
                (r * inv255, g * inv255, b * inv255, a * inv255),
                (KIND_RECT | (blend << 16), 0, 0, 0),
            ))
        elif kind == "CIRCLE":
            _, frm, dur, x0, y0, x1, y1, r0, r1, r, g, b, a, ease, blend = rec
            if a <= 0:
                continue
            if x0 == x1 and y0 == y1 and r0 == r1:
                cx, cy, rad = x0, y0, r0
            else:
                t = _eval_ease(frame - frm, dur, fps, ease)
                cx = _lerp_i32(x0, x1, t)
                cy = _lerp_i32(y0, y1, t)
                rad = _lerp_i32(r0, r1, t)
            if rad <= 0:
                continue
            rows.append((
                (float(cx), float(cy), float(rad), 0.0),
                (0.0, 0.0, 0.0, 0.0),
                (r * inv255, g * inv255, b * inv255, a * inv255),
                (KIND_CIRCLE | (blend << 16), 0, 0, 0),
            ))
        elif kind == "RING":
            _, cx, cy, outer_r, inner_r, r, g, b, a, blend = rec
            if outer_r <= 0 or a <= 0 or inner_r >= outer_r:
                continue
            rows.append((
                (float(cx), float(cy), float(outer_r), float(max(0, inner_r))),
                (0.0, 0.0, 0.0, 0.0),
                (r * inv255, g * inv255, b * inv255, a * inv255),
                (KIND_RING | (blend << 16), 0, 0, 0),
            ))
        elif kind == "GLOW":
            _, cx, cy, rad, r, g, b, a, blend = rec
            if rad <= 0 or a <= 0:
                continue
            rows.append((
                (float(cx), float(cy), float(rad), 0.0),
                (0.0, 0.0, 0.0, 0.0),
                (r * inv255, g * inv255, b * inv255, a * inv255),
                (KIND_GLOW | (blend << 16), 0, 0, 0),
            ))
        elif kind == "LINE":
            _, x0, y0, x1, y1, thick, r, g, b, a, blend = rec
            if thick <= 0 or a <= 0:
                continue
            rows.append((
                (x0, y0, x1, y1),
                (thick, 0.0, 0.0, 0.0),
                (r * inv255, g * inv255, b * inv255, a * inv255),
                (KIND_LINE | (blend << 16), 0, 0, 0),
            ))
        elif kind == "BAR":
            _, frm, dur, x, y, bw, bh, r, g, b, ease = rec
            if bw <= 0 or bh <= 0:
                continue
            t = max(0.0, min(1.0, _eval_ease(frame - frm, dur, fps, ease)))
            rad = min(bh // 2, bw // 2)
            rows.append((
                (float(x), float(y), float(bw), float(bh)),
                (float(rad), 0.0, 0.0, 0.0),
                (24 * inv255, 34 * inv255, 54 * inv255, 195 * inv255),
                (KIND_RECT, 0, 0, 0),
            ))
            fw = int(bw * t)
            if fw > 0:
                fr = min(fw // 2, rad)
                rows.append((
                    (float(x), float(y), float(fw), float(bh)),
                    (float(fr), 0.0, 0.0, 0.0),
                    (r * inv255, g * inv255, b * inv255, 1.0),
                    (KIND_RECT, 0, 0, 0),
                ))
        elif kind == "STAR":
            _, frm, dur, cx, cy, outer_r, inner_r, pts, rot_deg, r, g, b, a = rec
            if outer_r <= 0 or a <= 0:
                continue
            local = frame - frm
            ang = math.radians(local * rot_deg)
            rows.append((
                (float(cx), float(cy), float(outer_r), float(max(1, inner_r))),
                (float(max(3, pts)), float(ang), 0.0, 0.0),
                (r * inv255, g * inv255, b * inv255, a * inv255),
                (KIND_STAR, 0, 0, 0),
            ))
        elif kind == "BLUR":
            _, bx, by, bw, bh, rad, sigma_ov = rec
            if bw <= 0 or bh <= 0 or (rad <= 0 and sigma_ov <= 0):
                continue
            rows.append((
                (float(bx), float(by), float(bw), float(bh)),
                (float(rad), float(sigma_ov), 0.0, 0.0),
                (0.0, 0.0, 0.0, 0.0),
                (KIND_BLUR, 0, 0, 0),
            ))
        elif kind == "VTEXT":
            _, frm, dur, cx, y0, y1, sz, r, g, b, ease, txt = rec
            y = y0 if y0 == y1 else _lerp_i32(y0, y1, _eval_ease(frame - frm, dur, fps, ease))
            _emit_vtext_glyphs(rows, txt, cx, y, sz, (r * inv255, g * inv255, b * inv255), 1.0, max_text_w, with_shadow=True)
        elif kind == "TEXT":
            _, frm, dur, cx, y0, y1, scale, r, g, b, ease, txt = rec
            y = y0 if y0 == y1 else _lerp_i32(y0, y1, _eval_ease(frame - frm, dur, fps, ease))
            px_size = max(10, int(scale * 9))
            rendered = text_rasterizer(txt, px_size, (r, g, b), 255) if text_rasterizer else None
            if rendered is not None:
                tw, th, pix_u32 = rendered
                off = append_atlas(pix_u32)
                rows.append((
                    (float(cx), float(y) + th * 0.5, 1.0, 1.0),
                    (1.0, 0.0, tw * 0.5, th * 0.5),
                    (1.0, 1.0, 1.0, 1.0),
                    (KIND_SPRITE, off, tw, th),
                ))
            else:
                _emit_vtext_glyphs(rows, txt, cx, y, max(12, scale * 8), (r * inv255, g * inv255, b * inv255), 1.0, max_text_w, with_shadow=True)
        elif kind == "SPRITE":
            _, frm, dur, x0, y0, x1, y1, s0, s1, rot_speed, rot0, a0, a1, blend_dsl, ease, path_s = rec
            if image_loader is None:
                continue
            local = frame - frm
            t = _eval_ease(local, dur, fps, ease)
            cx = _lerp_i32(x0, x1, t)
            cy = _lerp_i32(y0, y1, t)
            s_pct = max(1, _lerp_i32(s0, s1, t))
            alpha = max(0, min(255, _lerp_i32(a0, a1, t)))
            if alpha <= 0:
                continue
            scale_f = s_pct / 100.0
            ang_deg = rot0 + local * (rot_speed / 10.0)
            ang_rad = math.radians(ang_deg)
            ca = math.cos(ang_rad)
            sa = math.sin(ang_rad)
            tw, th, pix_u32 = image_loader(path_s, asset_root)
            off = append_atlas(pix_u32)
            hx = 0.5 * (abs(tw * scale_f * ca) + abs(th * scale_f * sa))
            hy = 0.5 * (abs(tw * scale_f * sa) + abs(th * scale_f * ca))
            blend = _DSL_BLEND_TO_WGSL.get(blend_dsl, BLEND_NORMAL)
            rows.append((
                (float(cx), float(cy), 1.0 / scale_f, 1.0 / scale_f),
                (float(ca), float(sa), float(hx), float(hy)),
                (1.0, 1.0, 1.0, alpha * inv255),
                (KIND_SPRITE | (blend << 16), off, tw, th),
            ))
        elif kind == "IMG":
            _, frm, dur, x0, y0, x1, y1, dw, dh, alpha, mask_id, ease, path_s = rec
            if image_loader is None or dw <= 0 or dh <= 0 or alpha <= 0:
                continue
            t = _eval_ease(frame - frm, dur, fps, ease)
            x = _lerp_i32(x0, x1, t)
            y = _lerp_i32(y0, y1, t)
            tw, th, pix_u32 = image_loader(path_s, asset_root)
            off = append_atlas(pix_u32)
            flags = 1 if mask_id == 1 else (2 if mask_id >= 2 else 0)
            rows.append((
                (x + dw * 0.5, y + dh * 0.5, float(tw) / float(dw), float(th) / float(dh)),
                (1.0, 0.0, dw * 0.5, dh * 0.5),
                (1.0, 1.0, 1.0, alpha * inv255),
                (KIND_SPRITE | (flags << 24), off, tw, th),
            ))
        elif kind == "FADE":
            _, frm, dur, r, g, b, a0, a1, ease = rec
            t = _eval_ease(frame - frm, dur, fps, ease)
            alpha = max(0, min(255, _lerp_i32(a0, a1, t)))
            if alpha > 0:
                rows.append((
                    (0.0, 0.0, float(width), float(height)),
                    (0.0, 0.0, 0.0, 0.0),
                    (r * inv255, g * inv255, b * inv255, alpha * inv255),
                    (KIND_FADE, 0, 0, 0),
                ))
        elif kind == "GRAIN":
            _, strength = rec
            if strength > 0:
                rows.append((
                    (float(min(32, strength)), 0.0, 0.0, 0.0),
                    (0.0, 0.0, 0.0, 0.0),
                    (0.0, 0.0, 0.0, 0.0),
                    (KIND_GRAIN, int(frame), 0, 0),
                ))
        elif kind == "MESH_BG":
            _, frm, dur, preset, r, g, b, intensity = rec
            local = frame - frm
            rows.append((
                (float(local), float(intensity), 0.0, 0.0),
                (0.0, 0.0, 0.0, 0.0),
                (r * inv255, g * inv255, b * inv255, 1.0),
                (KIND_MESH_BG, int(preset), int(frame), 0),
            ))
        elif kind == "ORB":
            _, frm, dur, x0, y0, x1, y1, r0, r1, rot_speed, rot_init, palette, a0, a1, soft_edge, ease = rec
            local = frame - frm
            t = _eval_ease(local, dur, fps, ease)
            cx = _lerp_i32(x0, x1, t)
            cy = _lerp_i32(y0, y1, t)
            rad = _lerp_i32(r0, r1, t)
            alpha = max(0, min(255, _lerp_i32(a0, a1, t)))
            if rad > 2 and alpha > 0:
                ang_tenths = rot_init * 10 + local * rot_speed
                rot_q16 = int((ang_tenths * 65536) / 3600)
                rot_rad = rot_q16 * (2.0 * math.pi / 65536.0)
                rows.append((
                    (float(cx), float(cy), float(rad), float(rot_rad)),
                    (float(palette), alpha * inv255, float(soft_edge), 0.0),
                    (0.0, 0.0, 0.0, 0.0),
                    (KIND_ORB, 0, 0, 0),
                ))
        elif kind == "HEX_RADAR":
            _, frm, dur, cx, cy, rad = rec
            local = frame - frm
            sc = 0.5 * (width / 1280.0 + height / 720.0)
            rows.append((
                (float(cx), float(cy), float(rad), float(local)),
                (float(sc), float(900.0 * sc), 0.0, 0.0),
                (0.0, 0.0, 0.0, 0.0),
                (KIND_HEX_RADAR, 0, 0, 0),
            ))
        elif kind == "WAVEFORM":
            _, frm, dur, cx, cy, wf_w, max_h, mode = rec
            local = frame - frm
            sc = 0.5 * (width / 1280.0 + height / 720.0)
            rows.append((
                (float(cx), float(cy), float(wf_w), float(max_h)),
                (float(local), float(sc), 0.0, 0.0),
                (0.0, 0.0, 0.0, 0.0),
                (KIND_WAVEFORM, int(mode), 0, 0),
            ))
        elif kind == "RAIN":
            _, frm, dur, count, slant, alpha = rec
            if count > 0 and alpha > 0:
                local = frame - frm
                ref_w = 1280.0
                ref_h = 720.0
                sx = width / ref_w
                sy = height / ref_h
                rows.append((
                    (float(local), float(slant), float(alpha), 0.0),
                    (ref_w, ref_h, float(sx), float(sy)),
                    (0.0, 0.0, 0.0, 0.0),
                    (KIND_RAIN, int(min(512, count)), 0, 0),
                ))
        elif kind == "SPARKLE":
            _, frm, dur, preset, alpha = rec
            if alpha > 0:
                local = frame - frm
                sx = width / 1280.0
                sy = height / 720.0
                rows.append((
                    (float(local), alpha * inv255, float(sx), float(sy)),
                    (0.0, 0.0, 0.0, 0.0),
                    (0.0, 0.0, 0.0, 0.0),
                    (KIND_SPARKLE, int(preset), 0, 0),
                ))

    # Active captions (draw bottom pill bar matching dsl.rt)
    for cs, ce, ctxt in scene["captions"]:
        if cs <= frame < ce:
            cy = height - 52 if height > 56 else 4
            pill_w = min(width - 40, max(180, _measure_vtext_width(len(ctxt), 18) + 40))
            px = (width - pill_w) // 2
            rows.append((
                (float(px), float(cy), float(pill_w), 36.0),
                (12.0, 0.0, 0.0, 0.0),
                (8 * inv255, 13 * inv255, 28 * inv255, 210 * inv255),
                (KIND_RECT, 0, 0, 0),
            ))
            _emit_vtext_glyphs(
                rows, ctxt, width // 2, cy + 9, 18,
                (226 * inv255, 232 * inv255, 240 * inv255), 1.0, pill_w - 16, with_shadow=True,
            )
            break

    if rows:
        prims_arr = np.array(rows, dtype=UI_PRIM_DTYPE)
    else:
        prims_arr = np.empty((0,), dtype=UI_PRIM_DTYPE)

    if not atlas_chunks:
        atlas_arr = None
    elif len(atlas_chunks) == 1:
        atlas_arr = atlas_chunks[0]
    else:
        atlas_arr = np.concatenate(atlas_chunks)
    return prims_arr, atlas_arr, bg_mode, bg_c0, bg_c1


# ---------------------------------------------------------------------------
# Zero-Chromium TSX -> .rscene Compilation Helper (1 Node startup for all frames!)
# ---------------------------------------------------------------------------

def compile_tsx_to_rscene(
    tsx_path: str | Path,
    comp_id: Optional[str] = None,
    frame_range: Optional[Tuple[int, int]] = None,
    props: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Compile a `.tsx` composition to `.rscene` using `tools/tsx_compiler` (Zero Chromium)."""
    abs_tsx = str(Path(tsx_path).resolve())
    compiler_mjs = (TSX_COMPILER_DIR / "src" / "compiler.mjs").resolve()
    cli_mjs = (TSX_COMPILER_DIR / "cli.mjs").resolve()
    node_bin = shutil.which("node") or "node"

    if compiler_mjs.exists():
        # Single-invocation Node bridge calling createSession -> buildFrameRsceneAsync
        script = r"""
import { pathToFileURL } from 'node:url';
const { createSession } = await import(pathToFileURL(process.argv[1]).href);
const entry = process.argv[2];
const compArg = process.argv[3] || '';
const startArg = process.argv[4];
const endArg = process.argv[5];
const propsJson = process.argv[6] || '{}';
const props = JSON.parse(propsJson);
const session = createSession(entry, { cwd: process.cwd() });
const comps = await session.resolveCompositions(props);
if (!comps || comps.length === 0) {
  throw new Error('No compositions registered in ' + entry);
}
const comp = compArg ? await session.getResolvedComposition(compArg, props) : comps[0];
const start = startArg !== '' ? parseInt(startArg, 10) : 0;
const end = endArg !== '' ? parseInt(endArg, 10) : comp.durationInFrames;
const built = await session.buildFrameRsceneAsync(comp, { start, end }, props);
const meta = {
  id: comp.id,
  width: comp.width,
  height: comp.height,
  fps: comp.fps,
  durationInFrames: comp.durationInFrames,
  start,
  end,
  warnings: built.warnings || [],
};
process.stdout.write(JSON.stringify(meta) + '\n---RSCENE---\n' + built.text);
"""
        s_str = str(frame_range[0]) if frame_range is not None else ""
        e_str = str(frame_range[1]) if frame_range is not None else ""
        p_str = json.dumps(props or {})
        res = subprocess.run(
            [node_bin, "--input-type=module", "-e", script, str(compiler_mjs), abs_tsx, comp_id or "", s_str, e_str, p_str],
            capture_output=True,
            text=True,
            timeout=300,
            cwd=str(REPO_ROOT),
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"TSX compiler failed (rc={res.returncode}): {res.stderr.strip() or res.stdout.strip()}"
            )
        marker = "\n---RSCENE---\n"
        pos = res.stdout.find(marker)
        if pos < 0:
            raise RuntimeError("TSX compiler did not emit expected .rscene payload")
        meta = json.loads(res.stdout[:pos])
        rscene_text = res.stdout[pos + len(marker) :]
        return rscene_text, meta

    if cli_mjs.exists() and frame_range is not None and frame_range[1] - frame_range[0] == 1:
        # Fallback for single-frame via cli.mjs ir
        cmd = [node_bin, str(cli_mjs), "ir", abs_tsx, "--frame", str(frame_range[0]), "--rscene"]
        if comp_id:
            cmd += ["--comp", comp_id]
        if props:
            cmd += ["--props", json.dumps(props)]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=str(REPO_ROOT))
        if res.returncode != 0:
            raise RuntimeError(f"cli.mjs ir failed: {res.stderr.strip()}")
        parsed = parse_rscene(res.stdout)
        cfg = parsed["config"]
        return res.stdout, {
            "id": comp_id or Path(abs_tsx).stem,
            "width": cfg["width"],
            "height": cfg["height"],
            "fps": cfg["fps"],
            "durationInFrames": cfg["duration"],
            "start": frame_range[0],
            "end": frame_range[1],
        }

    raise RuntimeError(f"tools/tsx_compiler not found at {TSX_COMPILER_DIR}")


# ---------------------------------------------------------------------------
# High-Level Still & Piped Video Rendering API (Zero .rgb24 Temp Files)
# ---------------------------------------------------------------------------

_CODEC_MAP = {
    "h264": ("libx264", "yuv420p"),
    "h265": ("libx265", "yuv420p"),
    "hevc": ("libx265", "yuv420p"),
    "vp9": ("libvpx-vp9", "yuv420p"),
    "vp8": ("libvpx", "yuv420p"),
    "prores": ("prores_ks", "yuva444p10le"),
    "av1": ("libaom-av1", "yuv420p"),
}


def encode_png_rgba(rgba: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(rgba[..., :3], "RGB").save(buf, format="PNG")
    return buf.getvalue()


def render_still_gpu(
    scene_or_path: Any,
    frame: int = 0,
    asset_root: Optional[str] = None,
    comp: Optional[str] = None,
    props: Optional[Dict[str, Any]] = None,
) -> Tuple[np.ndarray, int, int, float]:
    """Render a single frame from `.rscene` text/path or `.tsx` path on Vulkan WGSL GPU."""
    p: Optional[Path] = None
    if isinstance(scene_or_path, os.PathLike):
        p = Path(scene_or_path)
    elif isinstance(scene_or_path, str) and "\n" not in scene_or_path and len(scene_or_path) < 4096:
        cand = Path(scene_or_path)
        if cand.is_file():
            p = cand

    if p is not None and p.suffix.lower() in (".tsx", ".jsx", ".ts"):
        rscene_text, _meta = compile_tsx_to_rscene(p, comp_id=comp, frame_range=(int(frame), int(frame) + 1), props=props)
        eff_root = asset_root if asset_root is not None else str(p.parent)
    elif p is not None:
        rscene_text = p.read_text(encoding="utf-8")
        eff_root = asset_root if asset_root is not None else str(p.parent)
    else:
        rscene_text = bytes(scene_or_path).decode("utf-8") if isinstance(scene_or_path, (bytes, bytearray)) else str(scene_or_path)
        eff_root = asset_root

    scene = parse_rscene(rscene_text)
    cfg = scene["config"]
    renderer = get_renderer()
    rgba, gpu_ms = renderer.render_rscene_frame(scene, int(frame), asset_root=eff_root)
    return rgba, int(cfg["width"]), int(cfg["height"]), gpu_ms


def _has_audio_directives(scene_text: str) -> bool:
    return re.search(r"^[ \t]*(AUDIO|AUDIO_FILE|SCORE)(?:\s|$)", scene_text, re.MULTILINE) is not None


def render_media_gpu(
    scene_or_path: Any,
    out_path: str | Path,
    codec: str = "h264",
    frame_range: Optional[Tuple[int, int]] = None,
    muted: bool = False,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    asset_root: Optional[str] = None,
    crf: Optional[int] = None,
    pixel_format: Optional[str] = None,
    scale: Optional[float] = None,
    cancel_signal: Any = None,
    comp: Optional[str] = None,
    props: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Render `.rscene` or `.tsx` on Vulkan WGSL GPU -> piped directly into `ffmpeg` (0 raw temp files)."""
    t_wall0 = time.perf_counter()
    p: Optional[Path] = None
    if isinstance(scene_or_path, os.PathLike):
        p = Path(scene_or_path)
    elif isinstance(scene_or_path, str) and "\n" not in scene_or_path and len(scene_or_path) < 4096:
        cand = Path(scene_or_path)
        if cand.is_file():
            p = cand

    tsx_compile_ms = 0.0
    if p is not None and p.suffix.lower() in (".tsx", ".jsx", ".ts"):
        t_c0 = time.perf_counter()
        rscene_text, meta = compile_tsx_to_rscene(p, comp_id=comp, frame_range=frame_range, props=props)
        tsx_compile_ms = (time.perf_counter() - t_c0) * 1000.0
        eff_root = asset_root if asset_root is not None else str(p.parent)
        start = int(meta["start"])
        end = int(meta["end"])
    elif p is not None:
        rscene_text = p.read_text(encoding="utf-8")
        eff_root = asset_root if asset_root is not None else str(p.parent)
        start = frame_range[0] if frame_range is not None else 0
        end = frame_range[1] if frame_range is not None else -1
    else:
        rscene_text = bytes(scene_or_path).decode("utf-8") if isinstance(scene_or_path, (bytes, bytearray)) else str(scene_or_path)
        eff_root = asset_root
        start = frame_range[0] if frame_range is not None else 0
        end = frame_range[1] if frame_range is not None else -1

    scene = parse_rscene(rscene_text)
    cfg = scene["config"]
    width, height, fps, duration = int(cfg["width"]), int(cfg["height"]), int(cfg["fps"]), int(cfg["duration"])
    if end < 0:
        end = duration
    if start < 0 or end <= start or end > duration:
        raise ValueError(f"invalid frame range [{start}, {end}) for duration {duration}")
    total_frames = end - start

    out = Path(out_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    codec_key = str(codec or "h264").lower()
    if codec_key not in _CODEC_MAP:
        raise ValueError(f"unsupported codec: {codec}")
    encoder, default_pixfmt = _CODEC_MAP[codec_key]
    is_prores = encoder == "prores_ks"

    renderer = get_renderer()
    gpu_info = renderer.info()

    audio_file: Optional[str] = None
    rattle_bin = REPO_ROOT / "build" / "remotion-rattle"
    try:
        ff_args = [
            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgba",
            "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0",
        ]
        if not muted and _has_audio_directives(rscene_text) and rattle_bin.exists():
            bin_args = [str(rattle_bin)] + (["--asset-root", eff_root] if eff_root else [])
            ares = subprocess.run(
                bin_args,
                input=(rscene_text + "\nRENDER audio\n").encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=300,
            )
            if ares.returncode == 0 and len(ares.stdout) >= 44:
                fd, audio_file = tempfile.mkstemp(prefix="remotion-rattle-gpu-audio-", suffix=".wav")
                with os.fdopen(fd, "wb") as af:
                    af.write(ares.stdout)
                if start > 0:
                    ff_args += ["-ss", str(start / fps)]
                ff_args += ["-i", audio_file]

        if is_prores:
            ff_args += ["-c:v", "prores_ks", "-profile:v", "422", "-pix_fmt", pixel_format or "yuva444p10le"]
        else:
            ff_args += ["-c:v", encoder]
            if crf is not None:
                ff_args += ["-crf", str(int(crf))]
                if encoder in ("libvpx-vp9", "libvpx"):
                    ff_args += ["-b:v", "0"]
            elif encoder == "libx264":
                ff_args += ["-crf", "16", "-preset", "medium"]
            ff_args += ["-pix_fmt", pixel_format or default_pixfmt]

        if scale is not None and float(scale) != 1.0:
            sw = max(1, round(width * float(scale)))
            sh = max(1, round(height * float(scale)))
            ff_args += ["-vf", f"scale={sw}:{sh}"]

        ff_args += ["-r", str(fps), "-frames:v", str(total_frames)]
        if encoder == "libx264":
            ff_args += ["-movflags", "+faststart"]
        if audio_file:
            ff_args += ["-c:a", "aac", "-b:a", "192k"]
        else:
            ff_args += ["-an"]
        ff_args.append(str(out))

        ff = subprocess.Popen(
            ff_args,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        assert ff.stdin is not None and ff.stderr is not None
        ff_err_chunks: List[bytes] = []

        def _drain_err() -> None:
            try:
                ff_err_chunks.append(ff.stderr.read())
            except Exception:
                pass

        err_t = threading.Thread(target=_drain_err, daemon=True)
        err_t.start()

        frame_gpu_ms: List[float] = []
        hasher = hashlib.sha256()
        try:
            for idx, f in enumerate(range(start, end), 1):
                if cancel_signal is not None and getattr(cancel_signal, "aborted", False):
                    ff.kill()
                    ff.wait(timeout=5)
                    try:
                        out.unlink()
                    except OSError:
                        pass
                    raise InterruptedError("render_media_gpu aborted by CancelSignal")
                rgba, gms = renderer.render_rscene_frame(scene, f, asset_root=eff_root)
                frame_gpu_ms.append(gms)
                mv = memoryview(np.ascontiguousarray(rgba))
                hasher.update(mv)
                ff.stdin.write(mv)
                if on_progress is not None:
                    try:
                        on_progress({
                            "renderedFrames": idx,
                            "encodedFrames": idx,
                            "totalFrames": total_frames,
                            "progress": idx / float(total_frames),
                        })
                    except Exception:
                        pass
            ff.stdin.close()
            rc = ff.wait()
            err_t.join(timeout=5)
            if rc != 0:
                ferr = b"".join(ff_err_chunks).decode("utf-8", "replace")
                raise RuntimeError(f"ffmpeg failed (exit {rc}): {ferr.strip()}")
        except BaseException:
            try:
                if ff.poll() is None:
                    ff.kill()
                ff.wait(timeout=5)
            except Exception:
                pass
            err_t.join(timeout=2)
            raise
    finally:
        if audio_file:
            try:
                os.unlink(audio_file)
            except OSError:
                pass

    wall_s = time.perf_counter() - t_wall0
    size = out.stat().st_size if out.exists() else 0
    return {
        "output": str(out),
        "outputPath": str(out),
        "sizeInBytes": size,
        "frames": total_frames,
        "renderedFrames": total_frames,
        "width": width,
        "height": height,
        "fps": fps,
        "codec": codec_key,
        "backend": "gpu",
        "gpuDevice": gpu_info.get("name", "Vulkan"),
        "avgGpuMs": round(float(np.mean(frame_gpu_ms)), 2) if frame_gpu_ms else 0.0,
        "tsxCompileMs": round(tsx_compile_ms, 2),
        "wallSeconds": round(wall_s, 3),
        "rawFramesSha256": hasher.hexdigest(),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="GPU WGSL .rscene & Zero-Chromium .tsx renderer")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("validate", help="Validate WGSL ui_compositor pipelines on Vulkan")

    ps = sub.add_parser("still", help="Render a single frame PNG on GPU")
    ps.add_argument("input")
    ps.add_argument("output")
    ps.add_argument("--frame", type=int, default=0)
    ps.add_argument("--comp", default=None)
    ps.add_argument("--props", default=None)
    ps.add_argument("--asset-root", default=None)

    pr = sub.add_parser("render", help="Render video MP4/WebM on GPU -> ffmpeg pipe:0")
    pr.add_argument("input")
    pr.add_argument("output")
    pr.add_argument("--frames", default=None)
    pr.add_argument("--codec", default="h264")
    pr.add_argument("--crf", type=int, default=None)
    pr.add_argument("--scale", type=float, default=None)
    pr.add_argument("--muted", action="store_true")
    pr.add_argument("--comp", default=None)
    pr.add_argument("--props", default=None)
    pr.add_argument("--asset-root", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "validate":
        r = get_renderer()
        print(json.dumps({"info": r.info(), "ui": r.validate()}, indent=2))
        return 0

    props = json.loads(args.props) if getattr(args, "props", None) else None
    if args.cmd == "still":
        t0 = time.perf_counter()
        rgba, w, h, gms = render_still_gpu(
            args.input, frame=args.frame, asset_root=args.asset_root, comp=args.comp, props=props
        )
        out = Path(args.output).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(encode_png_rgba(rgba))
        sha = hashlib.sha256(np.ascontiguousarray(rgba).tobytes()).hexdigest()
        print(json.dumps({
            "ok": True,
            "backend": "gpu",
            "output": str(out),
            "width": w,
            "height": h,
            "gpu_ms": round(gms, 2),
            "wall_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "raw_rgba_sha256": sha,
        }))
        return 0

    if args.cmd == "render":
        fr = None
        if args.frames:
            m = re.match(r"^(\d+)-(\d+)$", args.frames.strip())
            if not m:
                raise SystemExit(f"invalid --frames: {args.frames}")
            fr = (int(m.group(1)), int(m.group(2)))
        res = render_media_gpu(
            args.input,
            args.output,
            codec=args.codec,
            frame_range=fr,
            muted=args.muted,
            asset_root=args.asset_root,
            crf=args.crf,
            scale=args.scale,
            comp=args.comp,
            props=props,
        )
        print(json.dumps(res, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
