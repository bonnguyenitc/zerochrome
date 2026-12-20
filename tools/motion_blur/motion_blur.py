"""Native AVX2+FMA Cinema 180° Shutter-Angle Motion Blur wrapper & .rscene oversampler.

Provides:
  - ctypes binding to ``tools/motion_blur/librr_motion_blur.so``
  - Exact IEC 61966-2-1 sRGB <-> linear-light float LUT helpers
  - AVX2+FMA linear-light multi-sample temporal shutter accumulator
    (box / tent / cosine shutter filters)
  - Optical-flow-aware bidirectional directional velocity blur
  - Exact `.rscene` sub-frame temporal oversampler (`oversample_rscene`)
"""

from __future__ import annotations

import ctypes
import math
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Iterable, Optional, Sequence

_DIR = Path(__file__).resolve().parent
_SO_PATH = _DIR / "librr_motion_blur.so"
_BUILD_SH = _DIR / "build.sh"

_FILTER_MODES = {
    "box": 0,
    "uniform": 0,
    "rotary": 0,
    "tent": 1,
    "triangle": 1,
    "bartlett": 1,
    "cosine": 2,
    "hann": 2,
    "soft": 2,
}

_lib: Optional[ctypes.CDLL] = None
_lib_lock = threading.Lock()


def _load_lib() -> ctypes.CDLL:
    global _lib
    if _lib is not None:
        return _lib
    with _lib_lock:
        if _lib is not None:
            return _lib
        so = Path(os.environ.get("REMOTION_RATTLE_MB_LIB") or str(_SO_PATH))
        if not so.exists() and _BUILD_SH.exists():
            subprocess.run(["bash", str(_BUILD_SH)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if not so.exists():
            raise RuntimeError(f"librr_motion_blur.so not found at {so}")
        lib = ctypes.CDLL(str(so))
        c = ctypes
        lib.rr_mb_version.restype = c.c_char_p
        lib.rr_mb_version.argtypes = []
        lib.rr_mb_has_avx2.restype = c.c_int
        lib.rr_mb_has_avx2.argtypes = []
        lib.rr_mb_srgb_to_linear_u8.restype = c.c_float
        lib.rr_mb_srgb_to_linear_u8.argtypes = [c.c_uint8]
        lib.rr_mb_linear_to_srgb_u8.restype = c.c_uint8
        lib.rr_mb_linear_to_srgb_u8.argtypes = [c.c_float]
        lib.rr_mb_compute_shutter_weights.restype = c.c_int
        lib.rr_mb_compute_shutter_weights.argtypes = [
            c.c_int,
            c.c_int,
            c.POINTER(c.c_float),
        ]
        lib.rr_mb_accumulate_linear.restype = c.c_int
        lib.rr_mb_accumulate_linear.argtypes = [
            c.POINTER(c.c_void_p),
            c.POINTER(c.c_float),
            c.c_int,
            c.c_size_t,
            c.c_void_p,
        ]
        lib.rr_mb_accumulate_packed.restype = c.c_int
        lib.rr_mb_accumulate_packed.argtypes = [
            c.c_void_p,
            c.POINTER(c.c_float),
            c.c_int,
            c.c_size_t,
            c.c_void_p,
        ]
        lib.rr_mb_flow_blur_rgb24.restype = c.c_int
        lib.rr_mb_flow_blur_rgb24.argtypes = [
            c.c_void_p,
            c.c_void_p,
            c.c_void_p,
            c.c_int,
            c.c_int,
            c.c_float,
            c.c_int,
            c.c_void_p,
        ]
        _lib = lib
        return lib


def version() -> str:
    return _load_lib().rr_mb_version().decode("utf-8", "replace")


def has_avx2() -> bool:
    return bool(_load_lib().rr_mb_has_avx2())


def srgb_to_linear(u8: int) -> float:
    return float(_load_lib().rr_mb_srgb_to_linear_u8(int(u8) & 0xFF))


def linear_to_srgb(lin: float) -> int:
    return int(_load_lib().rr_mb_linear_to_srgb_u8(float(lin)))


def normalize_filter_mode(filter_mode: str | int) -> int:
    if isinstance(filter_mode, int):
        if filter_mode in (0, 1, 2):
            return filter_mode
        raise ValueError(f"unsupported shutter filter mode: {filter_mode}")
    key = str(filter_mode or "box").strip().lower()
    if key not in _FILTER_MODES:
        raise ValueError(f"unsupported shutter filter mode: {filter_mode!r} (expected box, tent, cosine)")
    return _FILTER_MODES[key]


def compute_shutter_weights(num_samples: int, filter_mode: str | int = "box") -> list[float]:
    n = int(num_samples)
    if n <= 0:
        raise ValueError("num_samples must be >= 1")
    mode = normalize_filter_mode(filter_mode)
    lib = _load_lib()
    arr = (ctypes.c_float * n)()
    rc = lib.rr_mb_compute_shutter_weights(n, mode, arr)
    if rc != 0:
        raise RuntimeError(f"rr_mb_compute_shutter_weights failed ({rc})")
    return [float(arr[i]) for i in range(n)]


def accumulate_packed(
    packed_frames: bytes | bytearray | memoryview,
    num_samples: int,
    frame_bytes: int,
    weights: Optional[Sequence[float]] = None,
    filter_mode: str | int = "box",
) -> bytes:
    """Accumulate `num_samples` contiguous RGB24 frames in linear light via AVX2+FMA."""
    n = int(num_samples)
    fb = int(frame_bytes)
    if n <= 0 or fb < 0:
        raise ValueError("invalid num_samples or frame_bytes")
    need = n * fb
    if len(packed_frames) < need:
        raise ValueError(f"packed buffer too small: got {len(packed_frames)}, need {need}")
    if n == 1:
        return bytes(packed_frames[:fb])

    lib = _load_lib()
    if weights is None:
        wlist = compute_shutter_weights(n, filter_mode)
    else:
        if len(weights) != n:
            raise ValueError(f"weights length {len(weights)} != num_samples {n}")
        wlist = [float(x) for x in weights]
    w_arr = (ctypes.c_float * n)(*wlist)

    if isinstance(packed_frames, bytes):
        src_buf = ctypes.c_char_p(packed_frames)
        src_ptr = ctypes.cast(src_buf, ctypes.c_void_p)
    else:
        raw_bytes = bytes(packed_frames[:need])
        src_buf = ctypes.c_char_p(raw_bytes)
        src_ptr = ctypes.cast(src_buf, ctypes.c_void_p)

    out_buf = ctypes.create_string_buffer(fb)
    rc = lib.rr_mb_accumulate_packed(
        src_ptr,
        w_arr,
        n,
        fb,
        ctypes.cast(out_buf, ctypes.c_void_p),
    )
    if rc != 0:
        raise RuntimeError(f"rr_mb_accumulate_packed failed ({rc})")
    return out_buf.raw


def accumulate_frames(
    frames: Sequence[bytes | bytearray],
    weights: Optional[Sequence[float]] = None,
    filter_mode: str | int = "box",
) -> bytes:
    """Accumulate a list of RGB24 frame byte buffers in linear light via AVX2+FMA."""
    if not frames:
        raise ValueError("frames must be non-empty")
    n = len(frames)
    fb = len(frames[0])
    if n == 1:
        return bytes(frames[0])
    for i, f in enumerate(frames):
        if len(f) != fb:
            raise ValueError(f"frame {i} has {len(f)} bytes, expected {fb}")

    lib = _load_lib()
    if weights is None:
        wlist = compute_shutter_weights(n, filter_mode)
    else:
        if len(weights) != n:
            raise ValueError(f"weights length {len(weights)} != num_samples {n}")
        wlist = [float(x) for x in weights]
    w_arr = (ctypes.c_float * n)(*wlist)

    # Pin bytes objects alive during the C call
    pinned = [f if isinstance(f, bytes) else bytes(f) for f in frames]
    ptrs = (ctypes.c_void_p * n)(
        *[ctypes.cast(ctypes.c_char_p(b), ctypes.c_void_p).value for b in pinned]
    )
    out_buf = ctypes.create_string_buffer(fb)
    rc = lib.rr_mb_accumulate_linear(
        ptrs,
        w_arr,
        n,
        fb,
        ctypes.cast(out_buf, ctypes.c_void_p),
    )
    if rc != 0:
        raise RuntimeError(f"rr_mb_accumulate_linear failed ({rc})")
    return out_buf.raw


def flow_blur_rgb24(
    prev_rgb: Optional[bytes],
    curr_rgb: bytes,
    next_rgb: Optional[bytes],
    width: int,
    height: int,
    shutter_angle: float = 180.0,
    num_samples: int = 5,
) -> bytes:
    """Optical-flow-aware bidirectional velocity motion blur on RGB24 frames."""
    fb = int(width) * int(height) * 3
    if len(curr_rgb) < fb:
        raise ValueError("curr_rgb buffer smaller than width*height*3")
    lib = _load_lib()
    p_prev = ctypes.cast(ctypes.c_char_p(prev_rgb), ctypes.c_void_p) if prev_rgb is not None else ctypes.c_void_p(0)
    p_curr = ctypes.cast(ctypes.c_char_p(curr_rgb), ctypes.c_void_p)
    p_next = ctypes.cast(ctypes.c_char_p(next_rgb), ctypes.c_void_p) if next_rgb is not None else ctypes.c_void_p(0)
    out_buf = ctypes.create_string_buffer(fb)
    rc = lib.rr_mb_flow_blur_rgb24(
        p_prev,
        p_curr,
        p_next,
        int(width),
        int(height),
        ctypes.c_float(float(shutter_angle)),
        int(num_samples),
        ctypes.cast(out_buf, ctypes.c_void_p),
    )
    if rc != 0:
        raise RuntimeError(f"rr_mb_flow_blur_rgb24 failed ({rc})")
    return out_buf.raw


# ---------------------------------------------------------------------------
# True .rscene Sub-Frame Temporal Oversampler
# ---------------------------------------------------------------------------

# Directives whose first two integer tokens are (from_frame, duration_frames)
_TIMED_DIRECTIVES = frozenset({
    "BG", "GLOW", "RECT", "CIRCLE", "STAR", "RING", "BAR", "BLUR",
    "IMG", "IMG_MASK", "TEXT", "VTEXT", "VIDEO", "MESH3D",
    "NOISE", "LEAK", "LUT", "SPRITE", "FADE", "GRAIN",
    "ORB", "MESH_BG", "HEX_RADAR", "WAVEFORM", "RAIN", "SPARKLE",
    "AUDIO", "AUDIO_FILE", "SCORE",
})

# Directives with per-frame angular/playback rate tokens that scale by 1/K
# Map: directive -> tuple of (0-based integer-arg index, kind)
_RATE_ARG_MAP: dict[str, tuple[tuple[int, str], ...]] = {
    "ORB": ((8, "signed_rate"),),          # rot_vel in tenths-deg/frame
    "SPRITE": ((8, "signed_rate"),),       # rot_vel in tenths-deg/frame
    "STAR": ((7, "signed_rate"),),         # deg_per_frame
    "MESH3D": ((6, "signed_rate"), (7, "signed_rate")),  # rx_deg, ry_deg per frame
    "VIDEO": ((9, "positive_rate"),),      # rate_pct (100 = 1.0x)
}

_INT_TOKEN_RE = re.compile(r"^[+-]?\d+$")


def _scale_signed_rate(val: int, k: int) -> int:
    if val == 0 or k <= 1:
        return val
    # Half-away-from-zero deterministic rounding
    if val > 0:
        scaled = int(math.floor(val / k + 0.5))
        return max(1, scaled)
    scaled = -int(math.floor((-val) / k + 0.5))
    return min(-1, scaled)


def compute_oversample_factor(shutter_angle: float, samples: int, base_fps: int = 30) -> int:
    """Compute integer sub-frame oversampling factor K for (shutter_angle, samples).

    In the K-oversampled timeline, `samples` consecutive sub-frames span
    `samples / K ~= shutter_angle / 360.0` of one original frame.
    Examples:
      - shutter_angle=180, samples=4 -> K=8  (4/8 = 0.50 frame = 180°)
      - shutter_angle=180, samples=5 -> K=10 (5/10 = 0.50 frame = 180°)
      - shutter_angle=360, samples=4 -> K=4  (4/4 = 1.00 frame = 360°)
      - shutter_angle=90,  samples=4 -> K=16 (4/16 = 0.25 frame = 90°)
    """
    ang = float(shutter_angle)
    s = int(samples)
    if ang <= 0.0 or s <= 1:
        return 1
    if ang > 360.0:
        ang = 360.0
    shutter_frac = ang / 360.0
    raw_k = int(math.floor(s / shutter_frac + 0.5))
    k = max(s, raw_k)
    max_k = max(s, 1_000_000 // max(1, int(base_fps)))
    return min(k, max_k)


def subframe_window(frame: int, duration: int, scale_k: int, samples: int) -> tuple[int, int]:
    """Return contiguous oversampled sub-frame range [sub_start, sub_end) for output `frame`.

    Centers the shutter window around `frame * scale_k` and clamps cleanly
    within `[0, duration * scale_k]`.
    """
    total_sub = int(duration) * int(scale_k)
    s = int(samples)
    if s >= total_sub:
        return 0, total_sub
    if scale_k == s:
        # Full 360° shutter: partition cleanly [f*S, (f+1)*S) with zero gaps/overlap
        sub_start = int(frame) * s
    else:
        sub_start = int(frame) * int(scale_k) - (s // 2)
    max_start = max(0, total_sub - s)
    if sub_start < 0:
        sub_start = 0
    elif sub_start > max_start:
        sub_start = max_start
    return sub_start, sub_start + s


def oversample_rscene(
    scene_text: str,
    shutter_angle: float = 180.0,
    samples: int = 4,
    scale_k: Optional[int] = None,
) -> tuple[str, int]:
    """Scale a `.rscene` script in time by integer factor K for exact sub-frame evaluation.

    Returns ``(oversampled_scene_text, scale_k)``.
    Scales:
      - ``CONFIG w h fps dur`` -> ``CONFIG w h (fps*K) (dur*K)``
      - All timed directives' ``from`` and ``dur`` (and ``CAPTION`` ``start``/``end``) by ``K``
      - ``AUDIO_FILE`` ``trim_frames`` by ``K``
      - Per-frame velocity/rate args on ``ORB``, ``SPRITE``, ``STAR``, ``MESH3D``, ``VIDEO`` by ``1/K``
    Drops any embedded ``RENDER`` line so callers append their own ``RENDER raw sub_s sub_e``.
    """
    # Detect base fps for capping K
    base_fps = 30
    for raw_line in scene_text.splitlines():
        s = raw_line.lstrip(" \t")
        if s.startswith("CONFIG ") or s.startswith("CONFIG\t"):
            parts = s.split()
            if len(parts) >= 5 and all(_INT_TOKEN_RE.match(p) for p in parts[1:5]):
                base_fps = int(parts[3])

    k = int(scale_k) if scale_k is not None else compute_oversample_factor(shutter_angle, samples, base_fps)
    if k <= 1:
        return scene_text, 1

    out_lines: list[str] = []
    for raw_line in scene_text.splitlines():
        stripped = raw_line.lstrip(" \t")
        if not stripped or stripped.startswith("#"):
            out_lines.append(raw_line)
            continue

        # Preserve any quoted tail verbatim (file paths, caption/text strings)
        qpos = stripped.find('"')
        if qpos >= 0:
            head = stripped[:qpos].rstrip()
            tail = " " + stripped[qpos:]
        else:
            head = stripped.rstrip()
            tail = ""

        toks = head.split()
        if not toks:
            out_lines.append(raw_line)
            continue

        cmd = toks[0]
        if cmd == "RENDER":
            # Caller supplies explicit RENDER raw sub_s sub_e
            continue

        if cmd == "CONFIG" and len(toks) >= 5 and all(_INT_TOKEN_RE.match(t) for t in toks[1:5]):
            w, h, fps, dur = int(toks[1]), int(toks[2]), int(toks[3]), int(toks[4])
            toks[3] = str(fps * k)
            toks[4] = str(dur * k)
            out_lines.append(" ".join(toks) + tail)
            continue

        if cmd == "CAPTION" and len(toks) >= 3 and _INT_TOKEN_RE.match(toks[1]) and _INT_TOKEN_RE.match(toks[2]):
            toks[1] = str(int(toks[1]) * k)
            toks[2] = str(int(toks[2]) * k)
            out_lines.append(" ".join(toks) + tail)
            continue

        if cmd in _TIMED_DIRECTIVES and len(toks) >= 3 and _INT_TOKEN_RE.match(toks[1]) and _INT_TOKEN_RE.match(toks[2]):
            toks[1] = str(int(toks[1]) * k)
            toks[2] = str(int(toks[2]) * k)

            if cmd == "AUDIO_FILE" and len(toks) >= 4 and _INT_TOKEN_RE.match(toks[3]):
                toks[3] = str(int(toks[3]) * k)

            rate_specs = _RATE_ARG_MAP.get(cmd)
            if rate_specs:
                for arg_idx, kind in rate_specs:
                    tok_idx = arg_idx + 1  # toks[0] is cmd
                    if tok_idx < len(toks) and _INT_TOKEN_RE.match(toks[tok_idx]):
                        val = int(toks[tok_idx])
                        if kind == "signed_rate":
                            toks[tok_idx] = str(_scale_signed_rate(val, k))
                        elif kind == "positive_rate":
                            toks[tok_idx] = str(max(1, int(math.floor(val / k + 0.5))))

            out_lines.append(" ".join(toks) + tail)
            continue

        out_lines.append(raw_line)

    result = "\n".join(out_lines)
    if scene_text.endswith("\n"):
        result += "\n"
    return result, k
