#!/usr/bin/env python3
"""Python ctypes wrapper for all 8 official transition presentations on RGBA32 images."""
from __future__ import annotations
import ctypes
import os

HERE = os.path.dirname(os.path.abspath(__file__))
LIB_PATH = os.path.join(HERE, "build", "librr_transitions.so")
_LIB = ctypes.CDLL(LIB_PATH)
_LIB.tr_apply.argtypes = [
    ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
    ctypes.c_int, ctypes.c_int, ctypes.c_double, ctypes.c_int, ctypes.c_int,
    ctypes.c_double, ctypes.c_double,
]
_LIB.tr_apply.restype = None

PRESENTATION_IDS = {
    "fade": 0, "slide": 1, "wipe": 2, "clockWipe": 3, "iris": 4, "flip": 5, "cube": 6, "none": 7,
}

SLIDE_DIR_MAP = {"left": 0, "right": 1, "top": 2, "up": 2, "bottom": 3, "down": 3}
WIPE_DIR_MAP = {
    "left": 0, "leftToRight": 0, "right": 1, "rightToLeft": 1,
    "top": 2, "topToBottom": 2, "bottom": 3, "bottomToTop": 3,
    "tl-br": 4, "tr-bl": 5, "bl-tr": 6, "br-tl": 7,
}


def apply_transition(a_rgba: bytes, b_rgba: bytes, width: int, height: int,
                     progress: float, presentation: str = "fade",
                     direction: str | int = "left") -> bytes:
    expected = width * height * 4
    if len(a_rgba) != expected or len(b_rgba) != expected:
        raise ValueError(f"expected {expected} RGBA bytes for {width}x{height}, got {len(a_rgba)} and {len(b_rgba)}")
    if presentation not in PRESENTATION_IDS:
        raise ValueError(f"unknown presentation {presentation!r}; valid: {sorted(PRESENTATION_IDS)}")
    kind = PRESENTATION_IDS[presentation]
    dmap = SLIDE_DIR_MAP if kind == 1 else WIPE_DIR_MAP
    if isinstance(direction, int):
        d = direction
    else:
        d = dmap.get(direction, 0)
    out_buf = ctypes.create_string_buffer(expected + 16)
    # Write canary after expected region to prove no overflow
    canary = b"\xA5" * 16
    ctypes.memmove(ctypes.addressof(out_buf) + expected, canary, 16)
    out_slice = ctypes.cast(out_buf, ctypes.c_char_p)
    _LIB.tr_apply(a_rgba, b_rgba, out_slice, width, height, float(progress), kind, d, 0.0, 0.0)
    raw = out_buf.raw
    assert raw[expected:expected + 16] == canary, "C transition kernel wrote past output buffer!"
    return raw[:expected]
