"""Skia-compatible Display List IR + CPU rasterizer (tools/skia_gpu).

Schema `skia-ir-v1`
-------------------
A display list is a JSON-serialisable dict::

    {"schema": "skia-ir-v1", "width": W, "height": H,
     "clear": "#rrggbb" | None,
     "commands": [ {"cmd": "...", ...}, ... ]}

Commands are immutable data; evaluation is stateless/functional per frame
(`render_rgba(dl, frame, fps)` builds a fresh canvas every call and never
mutates the display list).

Supported commands
------------------
  Save, Restore, Translate(x,y), Scale(sx,sy), Rotate(deg,cx,cy), Skew(sx,sy),
  Concat(matrix)  (6-float [a,b,c,d,tx,ty] or 9-float / 3x3),
  ClipRect(rect, clipOp='intersect'|'difference', antialias=True),
  ClipPath(path|points, clipOp=..., antialias=True, fillType='winding'|'evenOdd'),
  SaveLayer(bounds?, paint),
  DrawRect(rect, paint), DrawRoundRect(rect, rx, ry, paint),
  DrawCircle(cx, cy, r, paint), DrawOval(rect, paint),
  DrawArc(oval, start, sweep, useCenter, paint),
  DrawPath(path_cmds|points, paint, fillType='winding'|'evenOdd'),
  DrawLine(x0,y0,x1,y1, paint), DrawPoints(points, paint).

Rects are `[x, y, w, h]`.  Paths are Skia-style command lists:
  ['M',x,y] ['L',x,y] ['Q',x1,y1,x,y] ['C',x1,y1,x2,y2,x,y] ['Z'].

Paint dict (all keys optional):
  color (#rgb/#rrggbb/#rrggbbaa/rgba(...)/named/[r,g,b,a] 0..1),
  alpha (0..1), style ('fill'|'stroke'|'stroke_and_fill'), strokeWidth,
  strokeCap ('butt'|'round'|'square'), strokeJoin ('miter'|'round'|'bevel'),
  strokeMiter, strokeDash ({"intervals":[...],"phase":t} or list),
  antiAlias (bool), blendMode (21 Porter-Duff/W3C modes),
  colorFilter ({"type":"colorMatrix","matrix":[20]} | {"type":"modeColor",...} |
               {"type":"luminanceToAlpha"}),
  maskFilter ({"type":"blur","sigma":s}), imageFilter ({"type":"blur",...} |
               {"type":"dropShadow","dx":..,"dy":..,"sigma":..,"color":..}),
  shader: {"type":"color",...} | {"type":"linearGradient",start,end,colors,
               positions?,tileMode?} | {"type":"radialGradient",center,radius,
               colors,positions?,tileMode?} | {"type":"sweepGradient",center,
               colors,positions?,startAngle?,endAngle?} | {"type":"sksl",
               source, uniforms?, timeScale?, timeOffset?, localMatrix?}.

Internal canvas: float32 premultiplied RGBA (H,W,4), sRGB interpolation.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re

import numpy as np

from sksl import compile_sksl, SkslError, load_skia_lib

# ----------------------------------------------------------------------------
# C library bindings
# ----------------------------------------------------------------------------

_LIB = None


def _lib():
    global _LIB
    if _LIB is not None:
        return _LIB
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [os.path.join(here, "build", "librr_skia.so"),
             os.path.join(here, "build", "librr_skia.dylib")]
    path = next((p for p in cands if os.path.exists(p)), None)
    if path is None:
        raise RuntimeError("librr_skia.so not built; run tools/skia_gpu/build.sh")
    lib = ctypes.CDLL(path)
    c_f = ctypes.c_float
    c_u8 = ctypes.c_uint8
    c_i = ctypes.c_int
    lib.rr_rasterize_mask.argtypes = [
        c_i, c_i, ctypes.POINTER(c_f), c_i, ctypes.POINTER(c_i), c_i, c_i, c_i,
        ctypes.POINTER(c_u8),
    ]
    lib.rr_rasterize_mask.restype = c_i
    lib.rr_blur_f32.argtypes = [
        ctypes.POINTER(c_f), ctypes.POINTER(c_f), c_i, c_i, c_i, c_f, c_f,
    ]
    lib.rr_blur_f32.restype = None
    # touch sksl's loader so both share the same shared library
    _LIB = lib
    return lib


def _pf32(arr):
    return arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float))


# ----------------------------------------------------------------------------
# Colors
# ----------------------------------------------------------------------------

NAMED_COLORS = {
    "transparent": (0.0, 0.0, 0.0, 0.0),
    "black": (0.0, 0.0, 0.0, 1.0), "white": (1.0, 1.0, 1.0, 1.0),
    "red": (1.0, 0.0, 0.0, 1.0), "green": (0.0, 128 / 255, 0.0, 1.0),
    "lime": (0.0, 1.0, 0.0, 1.0), "blue": (0.0, 0.0, 1.0, 1.0),
    "yellow": (1.0, 1.0, 0.0, 1.0), "cyan": (0.0, 1.0, 1.0, 1.0),
    "aqua": (0.0, 1.0, 1.0, 1.0), "magenta": (1.0, 0.0, 1.0, 1.0),
    "fuchsia": (1.0, 0.0, 1.0, 1.0), "gray": (128 / 255,) * 3 + (1.0,),
    "grey": (128 / 255,) * 3 + (1.0,), "orange": (1.0, 165 / 255, 0.0, 1.0),
    "purple": (128 / 255, 0.0, 128 / 255, 1.0), "pink": (1.0, 192 / 255, 203 / 255, 1.0),
    "navy": (0.0, 0.0, 128 / 255, 1.0), "teal": (0.0, 128 / 255, 128 / 255, 1.0),
}


def parse_color(c):
    """Parse color to straight RGBA floats (0..1)."""
    if c is None:
        return (0.0, 0.0, 0.0, 1.0)
    if isinstance(c, (list, tuple, np.ndarray)):
        vals = [float(x) for x in c]
        if len(vals) == 3:
            vals.append(1.0)
        if len(vals) != 4:
            raise ValueError(f"color list must have 3 or 4 components, got {len(vals)}")
        if any(v > 1.0 + 1e-9 for v in vals[:3]):
            vals[:3] = [v / 255.0 for v in vals[:3]]
        if vals[3] > 1.0 + 1e-9:
            vals[3] = vals[3] / 255.0
        return tuple(min(1.0, max(0.0, v)) for v in vals)
    if not isinstance(c, str):
        raise ValueError(f"unsupported color {c!r}")
    s = c.strip().lower()
    if s in NAMED_COLORS:
        return NAMED_COLORS[s]
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) == 3:
            hx = "".join(ch * 2 for ch in hx) + "ff"
        elif len(hx) == 4:
            hx = "".join(ch * 2 for ch in hx)
        elif len(hx) == 6:
            hx += "ff"
        elif len(hx) != 8:
            raise ValueError(f"invalid hex color {c!r}")
        try:
            iv = [int(hx[i:i + 2], 16) for i in range(0, 8, 2)]
        except ValueError:
            raise ValueError(f"invalid hex color {c!r}")
        return tuple(v / 255.0 for v in iv)
    m = re.match(r"^rgba?\s*\(([^)]*)\)$", s)
    if m:
        parts = [p.strip() for p in m.group(1).split(",")]
        if len(parts) == 3 and s.startswith("rgb("):
            parts.append("1")
        if len(parts) != 4:
            raise ValueError(f"invalid rgb()/rgba() color {c!r}")
        try:
            r, g, b = [float(p) for p in parts[:3]]
            a = float(parts[3])
        except ValueError:
            raise ValueError(f"invalid rgb()/rgba() color {c!r}")
        r, g, b = r / 255.0, g / 255.0, b / 255.0
        if a > 1.0:
            a = a / 255.0
        return (min(1, max(0, r)), min(1, max(0, g)), min(1, max(0, b)), min(1, max(0, a)))
    raise ValueError(f"unknown color {c!r}")


def _premul_straight(rgba):
    arr = np.asarray(rgba, dtype=np.float32)
    out = np.empty_like(arr)
    a = arr[..., 3:4]
    out[..., :3] = arr[..., :3] * a
    out[..., 3:4] = a
    return out


def _unpremul(premul):
    a = premul[..., 3:4]
    safe = np.where(a > 1e-6, a, 1.0)
    rgb = np.where(a > 1e-6, premul[..., :3] / safe, 0.0)
    out = np.empty_like(premul)
    out[..., :3] = rgb
    out[..., 3:4] = a
    return out


# ----------------------------------------------------------------------------
# 2D affine matrices (3x3 row-major acting on column vectors [x,y,1])
# ----------------------------------------------------------------------------

def mat_identity():
    return np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=np.float64)


def mat_translate(x, y):
    return np.array([[1, 0, x], [0, 1, y], [0, 0, 1]], dtype=np.float64)


def mat_scale(sx, sy=None):
    if sy is None:
        sy = sx
    return np.array([[sx, 0, 0], [0, sy, 0], [0, 0, 1]], dtype=np.float64)


def mat_rotate(deg, cx=0.0, cy=0.0):
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=np.float64)
    if cx or cy:
        return mat_translate(cx, cy) @ R @ mat_translate(-cx, -cy)
    return R


def mat_skew(sx, sy):
    return np.array([[1, sx, 0], [sy, 1, 0], [0, 0, 1]], dtype=np.float64)


def mat_from_arg(m):
    """Accept 6-float [a,b,c,d,tx,ty], 9-float row-major, or nested 3x3."""
    if isinstance(m, dict) and "matrix" in m:
        m = m["matrix"]
    arr = np.asarray(m, dtype=np.float64)
    if arr.shape == (3, 3):
        return arr.copy()
    flat = arr.reshape(-1)
    if len(flat) == 9:
        return flat.reshape(3, 3).copy()
    if len(flat) == 6:
        a, b, c, d, tx, ty = flat
        return np.array([[a, c, tx], [b, d, ty], [0, 0, 1]], dtype=np.float64)
    raise ValueError(f"matrix must have 6 or 9 entries, got shape {arr.shape}")


def mat_scale_est(m):
    """Rough maximum scale factor of linear part (max column norm)."""
    return max(math.hypot(m[0, 0], m[1, 0]), math.hypot(m[0, 1], m[1, 1]), 1e-9)


def xform_pts(pts, m):
    pts = np.asarray(pts, dtype=np.float64).reshape(-1, 2)
    if len(pts) == 0:
        return pts.copy()
    x = pts[:, 0]
    y = pts[:, 1]
    return np.column_stack([m[0, 0] * x + m[0, 1] * y + m[0, 2],
                            m[1, 0] * x + m[1, 1] * y + m[1, 2]])


# ----------------------------------------------------------------------------
# Path flattening
# ----------------------------------------------------------------------------

def _flatten_quad(p0, p1, p2, tol, out, depth=0):
    # distance of control point from chord
    dx, dy = p2[0] - p0[0], p2[1] - p0[1]
    L = math.hypot(dx, dy)
    if L < 1e-12:
        d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    else:
        d = abs((p1[0] - p0[0]) * dy - (p1[1] - p0[1]) * dx) / L
    if d <= tol or depth >= 12:
        out.append(p2)
        return
    m01 = ((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5)
    m12 = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
    mid = ((m01[0] + m12[0]) * 0.5, (m01[1] + m12[1]) * 0.5)
    _flatten_quad(p0, m01, mid, tol, out, depth + 1)
    _flatten_quad(mid, m12, p2, tol, out, depth + 1)


def _flatten_cubic(p0, p1, p2, p3, tol, out, depth=0):
    dx, dy = p3[0] - p0[0], p3[1] - p0[1]
    L = math.hypot(dx, dy)
    if L < 1e-12:
        d1 = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        d2 = math.hypot(p2[0] - p0[0], p2[1] - p0[1])
    else:
        d1 = abs((p1[0] - p0[0]) * dy - (p1[1] - p0[1]) * dx) / L
        d2 = abs((p2[0] - p0[0]) * dy - (p2[1] - p0[1]) * dx) / L
    if max(d1, d2) <= tol or depth >= 14:
        out.append(p3)
        return
    p01 = ((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5)
    p12 = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
    p23 = ((p2[0] + p3[0]) * 0.5, (p2[1] + p3[1]) * 0.5)
    p012 = ((p01[0] + p12[0]) * 0.5, (p01[1] + p12[1]) * 0.5)
    p123 = ((p12[0] + p23[0]) * 0.5, (p12[1] + p23[1]) * 0.5)
    mid = ((p012[0] + p123[0]) * 0.5, (p012[1] + p123[1]) * 0.5)
    _flatten_cubic(p0, p01, p012, mid, tol, out, depth + 1)
    _flatten_cubic(mid, p123, p23, p3, tol, out, depth + 1)


def path_to_subpaths(path, tol=0.15):
    """Flatten path commands -> list of (np.ndarray (N,2), closed: bool)."""
    if isinstance(path, dict):
        if "points" in path:
            pts = np.asarray(path["points"], dtype=np.float64).reshape(-1, 2)
            return [(pts, bool(path.get("closed", True)))]
        if "path_cmds" in path:
            path = path["path_cmds"]
        elif "path" in path:
            path = path["path"]
    if isinstance(path, (list, tuple)) and len(path) > 0:
        first = path[0]
        if isinstance(first, (list, tuple, np.ndarray)) and len(first) >= 2 and \
                not isinstance(first[0], str):
            pts = np.asarray(path, dtype=np.float64).reshape(-1, 2)
            if len(pts) >= 2 and np.allclose(pts[0], pts[-1]):
                pts = pts[:-1]
            return [(pts, True)]
    subs = []
    cur_pts = None
    cur = None
    start = None
    closed = False

    def finish():
        nonlocal cur_pts, closed
        if cur_pts is not None and len(cur_pts) >= 1:
            subs.append((np.asarray(cur_pts, dtype=np.float64), closed))
        cur_pts = None
        closed = False

    for elem in path:
        if isinstance(elem, str):
            cmd = elem
            vals = []
        else:
            cmd = str(elem[0]); vals = [float(v) for v in elem[1:]]
        c = cmd.upper()
        if c == "M":
            if len(vals) != 2:
                raise ValueError("M requires 2 numbers")
            finish()
            cur = (vals[0], vals[1]); start = cur; cur_pts = [cur]
        elif c == "L":
            if len(vals) != 2:
                raise ValueError("L requires 2 numbers")
            if cur_pts is None:
                cur = (vals[0], vals[1]); start = cur; cur_pts = [cur]
            else:
                cur = (vals[0], vals[1]); cur_pts.append(cur)
        elif c == "Q":
            if len(vals) != 4:
                raise ValueError("Q requires 4 numbers")
            if cur_pts is None:
                raise ValueError("Q without current point")
            p0 = cur; p1 = (vals[0], vals[1]); p2 = (vals[2], vals[3])
            _flatten_quad(p0, p1, p2, tol, cur_pts)
            cur = p2
        elif c == "C":
            if len(vals) != 6:
                raise ValueError("C requires 6 numbers")
            if cur_pts is None:
                raise ValueError("C without current point")
            p0 = cur; p1 = (vals[0], vals[1]); p2 = (vals[2], vals[3]); p3 = (vals[4], vals[5])
            _flatten_cubic(p0, p1, p2, p3, tol, cur_pts)
            cur = p3
        elif c == "Z":
            if cur_pts is not None:
                closed = True
                cur = start
                finish_pts = cur_pts
                subs.append((np.asarray(finish_pts, dtype=np.float64), True))
                cur_pts = None
                closed = False
                # current point becomes start; subsequent non-M commands start new subpath there
                cur = start
                cur_pts = None
        else:
            raise ValueError(f"unsupported path command {cmd!r}")
    finish()
    return subs


def _rect_points(x, y, w, h):
    return np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], dtype=np.float64)


def _ellipse_points(cx, cy, rx, ry, n):
    ang = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    return np.column_stack([cx + rx * np.cos(ang), cy + ry * np.sin(ang)])


def _roundrect_points(x, y, w, h, rx, ry, steps=12):
    rx = max(0.0, min(float(rx), w * 0.5))
    ry = max(0.0, min(float(ry), h * 0.5))
    if rx <= 1e-9 or ry <= 1e-9:
        return _rect_points(x, y, w, h)
    corners = [
        (x + w - rx, y + ry, -90.0, 0.0),
        (x + w - rx, y + h - ry, 0.0, 90.0),
        (x + rx, y + h - ry, 90.0, 180.0),
        (x + rx, y + ry, 180.0, 270.0),
    ]
    pts = []
    for cx, cy, a0, a1 in corners:
        for k in range(steps + 1):
            a = math.radians(a0 + (a1 - a0) * k / steps)
            pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
    return np.asarray(pts, dtype=np.float64)


def _arc_points(x, y, w, h, start_deg, sweep_deg, use_center):
    cx = x + w * 0.5; cy = y + h * 0.5
    rx = w * 0.5; ry = h * 0.5
    steps = max(4, int(math.ceil(abs(sweep_deg) / 2.5)))
    ang = np.radians(start_deg + np.linspace(0.0, sweep_deg, steps + 1))
    arc = np.column_stack([cx + rx * np.cos(ang), cy + ry * np.sin(ang)])
    if use_center:
        pts = np.vstack([np.array([[cx, cy]]), arc])
        return pts, True
    return arc, False


# ----------------------------------------------------------------------------
# Rasterizer
# ----------------------------------------------------------------------------

def rasterize_contours(w, h, contours, fill_rule="winding", antialias=True, ss=4):
    """Rasterize device-space closed contours -> uint8 coverage mask (h,w)."""
    lib = _lib()
    valid = []
    for c in contours:
        arr = np.asarray(c, dtype=np.float32)
        if arr.ndim != 2 or arr.shape[1] != 2 or len(arr) < 3:
            continue
        if not np.all(np.isfinite(arr)):
            arr = arr[np.all(np.isfinite(arr), axis=1)]
            if len(arr) < 3:
                continue
        valid.append(np.ascontiguousarray(arr))
    mask = np.zeros((h, w), dtype=np.uint8)
    if not valid:
        return mask
    pts = np.ascontiguousarray(np.concatenate(valid, axis=0), dtype=np.float32)
    starts = np.zeros(len(valid) + 1, dtype=np.int32)
    for i, c in enumerate(valid):
        starts[i + 1] = starts[i] + len(c)
    rule = 1 if str(fill_rule).lower() in ("evenodd", "even_odd", "even-odd") else 0
    rc = lib.rr_rasterize_mask(
        int(w), int(h), _pf32(pts), int(len(pts)),
        starts.ctypes.data_as(ctypes.POINTER(ctypes.c_int)), len(valid),
        rule, int(ss), mask.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)))
    if rc != 0:
        raise RuntimeError(f"rr_rasterize_mask failed rc={rc}")
    if not antialias:
        mask = np.where(mask >= 128, 255, 0).astype(np.uint8)
    return mask


# ----------------------------------------------------------------------------
# Stroke outlining (union of convex CCW pieces, filled nonzero)
# ----------------------------------------------------------------------------

def _dash_subpath(pts, closed, intervals, phase):
    iv = [float(x) for x in intervals]
    if not iv:
        return [(pts, closed)]
    if len(iv) % 2 == 1:
        iv = iv + iv
    iv = [max(0.0, x) for x in iv]
    period = sum(iv)
    if period <= 1e-9:
        return []
    if all(x <= 1e-12 for x in iv[1::2]):
        return [(pts, closed)]
    segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    if closed and len(pts) > 1:
        segs.append((pts[-1], pts[0]))
    segs = [(a, b, math.hypot(b[0] - a[0], b[1] - a[1])) for a, b in segs]
    segs = [s for s in segs if s[2] > 1e-9]
    if not segs:
        return []

    def on_at(p):
        pp = p % period
        acc = 0.0
        for k, length in enumerate(iv):
            if pp < acc + length - 1e-12:
                return (k % 2 == 0), max(acc + length - pp, 1e-12)
            acc += length
        return False, max(period - acc, 1e-12)

    out = []
    cur = []
    t_cum = 0.0
    ph = float(phase)
    for a, b, L in segs:
        u = 0.0
        while u < 1.0 - 1e-12:
            d = t_cum + u * L
            is_on, dist = on_at(d + ph)
            du = min(1.0 - u, max(dist / L, 1e-12))
            u2 = min(1.0, u + du)
            pA = a + (b - a) * u
            pB = a + (b - a) * u2
            if is_on:
                if not cur:
                    cur = [pA.copy()]
                elif np.hypot(cur[-1][0] - pA[0], cur[-1][1] - pA[1]) > 1e-6:
                    cur.append(pA.copy())
                if np.hypot(cur[-1][0] - pB[0], cur[-1][1] - pB[1]) > 1e-9:
                    cur.append(pB.copy())
            else:
                if len(cur) >= 2:
                    out.append(np.asarray(cur, dtype=np.float64))
                cur = []
            if u2 <= u + 1e-13:
                break
            u = u2
        t_cum += L
    if len(cur) >= 2:
        out.append(np.asarray(cur, dtype=np.float64))
    return [(p, False) for p in out]


def stroke_pieces(subpaths, width, cap="butt", join="miter", miter=4.0, dash=None):
    """Build stroke outline polygons (local space) as list of CCW point arrays."""
    hw = max(float(width), 0.0) * 0.5
    if hw <= 1e-9:
        return []
    pieces = []
    # dash first
    processed = []
    if dash:
        if isinstance(dash, dict):
            iv = dash.get("intervals") or []
            phase = dash.get("phase", 0.0)
        else:
            iv = list(dash)
            phase = 0.0
        for pts, closed in subpaths:
            pts = np.asarray(pts, dtype=np.float64)
            for piece, pc in _dash_subpath(pts, closed, iv, phase):
                processed.append((np.asarray(piece, dtype=np.float64), False))
    else:
        processed = [(np.asarray(pts, dtype=np.float64), closed) for pts, closed in subpaths]

    def add_poly(poly):
        arr = np.asarray(poly, dtype=np.float64)
        if arr.ndim != 2 or len(arr) < 3:
            return
        area = 0.0
        for i in range(len(arr)):
            j = (i + 1) % len(arr)
            area += arr[i, 0] * arr[j, 1] - arr[j, 0] * arr[i, 1]
        if abs(area) < 1e-10:
            return
        if area < 0:
            arr = arr[::-1].copy()
        pieces.append(arr)

    def disc(center, r, segs=16):
        ang = np.linspace(0.0, 2.0 * math.pi, segs, endpoint=False)
        return np.column_stack([center[0] + r * np.cos(ang), center[1] + r * np.sin(ang)])

    cap = str(cap).lower(); join = str(join).lower()

    for pts, closed in processed:
        if len(pts) == 0:
            continue
        # remove consecutive duplicates
        plist = [pts[0]]
        for q in pts[1:]:
            if math.hypot(q[0] - plist[-1][0], q[1] - plist[-1][1]) > 1e-7:
                plist.append(q)
        if closed and len(plist) > 1 and \
                math.hypot(plist[0][0] - plist[-1][0], plist[0][1] - plist[-1][1]) <= 1e-7:
            plist.pop()
        pts = np.asarray(plist, dtype=np.float64)
        n = len(pts)
        if n == 0:
            continue
        if n == 1:
            if cap == "round":
                add_poly(disc(pts[0], hw, 12))
            continue
        seg_count = n if closed else n - 1
        dirs = []
        lens = []
        for i in range(seg_count):
            a = pts[i]; b = pts[(i + 1) % n]
            d = b - a
            L = math.hypot(d[0], d[1])
            lens.append(L)
            dirs.append(d / L if L > 1e-9 else np.array([1.0, 0.0]))
        # segment rectangles
        for i in range(seg_count):
            if lens[i] < 1e-9:
                continue
            a = pts[i]; b = pts[(i + 1) % n]; d = dirs[i]
            nrm = np.array([-d[1], d[0]]) * hw
            aa = a; bb = b
            if not closed:
                if i == 0 and cap == "square":
                    aa = a - d * hw
                if i == seg_count - 1 and cap == "square":
                    bb = b + d * hw
            add_poly([aa + nrm, bb + nrm, bb - nrm, aa - nrm])
        # caps
        if not closed and cap == "round":
            add_poly(disc(pts[0], hw, 20))
            add_poly(disc(pts[-1], hw, 20))
        # joins
        jrange = range(seg_count) if closed else range(1, seg_count)
        for i in jrange:
            i0 = (i - 1) % seg_count
            i1 = i % seg_count
            if lens[i0] < 1e-9 or lens[i1] < 1e-9:
                continue
            v = pts[i]
            d0 = dirs[i0]; d1 = dirs[i1]
            cross = d0[0] * d1[1] - d0[1] * d1[0]
            dot = d0[0] * d1[0] + d0[1] * d1[1]
            if dot > 0.999999:
                continue
            if abs(cross) < 1e-9:
                if dot < 0:
                    add_poly(disc(v, hw, 12))
                continue
            if join == "round":
                if abs(cross) > 0.07:
                    add_poly(disc(v, hw, 16))
                continue
            sgn = 1.0 if cross > 0 else -1.0
            off0 = np.array([-d0[1], d0[0]]) * hw
            off1 = np.array([-d1[1], d1[0]]) * hw
            outer0 = v - sgn * off0
            outer1 = v + off1
            if join == "bevel":
                add_poly([v, outer0, outer1])
                continue
            # miter with limit fallback to bevel
            wvec = outer1 - outer0
            tval = (wvec[0] * d1[1] - wvec[1] * d1[0]) / cross
            mp = outer0 + tval * d0
            ml = math.hypot(mp[0] - v[0], mp[1] - v[1])
            if ml <= float(miter) * hw + 1e-9:
                add_poly([v, outer0, mp, outer1])
            else:
                add_poly([v, outer0, outer1])
    return pieces


# ----------------------------------------------------------------------------
# Blending (premultiplied RGBA float32 arrays)
# ----------------------------------------------------------------------------

W3C_BLEND_MODES = {"multiply", "screen", "overlay", "darken", "lighten",
                   "colorDodge", "colorBurn", "hardLight", "softLight",
                   "difference", "exclusion"}
ALL_BLEND_MODES = {
    "srcOver", "src", "dst", "dstOver", "srcIn", "dstIn", "srcOut", "dstOut",
    "clear", "plus",
} | W3C_BLEND_MODES


def _w3c_B(mode, cb, cs):
    if mode == "multiply":
        return cb * cs
    if mode == "screen":
        return cb + cs - cb * cs
    if mode == "overlay":
        return np.where(cb <= 0.5, 2.0 * cb * cs, 1.0 - 2.0 * (1.0 - cb) * (1.0 - cs))
    if mode == "darken":
        return np.minimum(cb, cs)
    if mode == "lighten":
        return np.maximum(cb, cs)
    if mode == "colorDodge":
        with np.errstate(divide="ignore", invalid="ignore"):
            r = np.minimum(1.0, cb / np.maximum(1.0 - cs, 1e-12))
        return np.where(cb <= 0.0, 0.0, np.where(cs >= 1.0, 1.0, r))
    if mode == "colorBurn":
        with np.errstate(divide="ignore", invalid="ignore"):
            r = 1.0 - np.minimum(1.0, (1.0 - cb) / np.maximum(cs, 1e-12))
        return np.where(cb >= 1.0, 1.0, np.where(cs <= 0.0, 0.0, r))
    if mode == "hardLight":
        return np.where(cs <= 0.5, 2.0 * cb * cs, 1.0 - 2.0 * (1.0 - cb) * (1.0 - cs))
    if mode == "softLight":
        D = np.where(cb <= 0.25, ((16.0 * cb - 12.0) * cb + 4.0) * cb, np.sqrt(np.maximum(cb, 0.0)))
        return np.where(cs <= 0.5, cb - (1.0 - 2.0 * cs) * cb * (1.0 - cb),
                        cb + (2.0 * cs - 1.0) * (D - cb))
    if mode == "difference":
        return np.abs(cb - cs)
    if mode == "exclusion":
        return cb + cs - 2.0 * cb * cs
    raise ValueError(f"unknown blend mode {mode!r}")


def _blend(dst, src, mode="srcOver"):
    """Composite premultiplied src over dst; returns new float32 array."""
    mode = mode or "srcOver"
    if mode not in ALL_BLEND_MODES:
        raise ValueError(f"unknown blend mode {mode!r}")
    dst = np.asarray(dst, dtype=np.float32)
    src = np.asarray(src, dtype=np.float32)
    Cb = dst[..., :3]; ab = dst[..., 3:4]
    Cs = src[..., :3]; as_ = src[..., 3:4]
    if mode == "srcOver":
        co = Cs + Cb * (1.0 - as_); ao = as_ + ab * (1.0 - as_)
    elif mode == "src":
        co = Cs; ao = as_
    elif mode == "dst":
        co = Cb; ao = ab
    elif mode == "dstOver":
        co = Cb + Cs * (1.0 - ab); ao = ab + as_ * (1.0 - ab)
    elif mode == "srcIn":
        co = Cs * ab; ao = as_ * ab
    elif mode == "dstIn":
        co = Cb * as_; ao = ab * as_
    elif mode == "srcOut":
        co = Cs * (1.0 - ab); ao = as_ * (1.0 - ab)
    elif mode == "dstOut":
        co = Cb * (1.0 - as_); ao = ab * (1.0 - as_)
    elif mode == "clear":
        co = np.zeros_like(Cb); ao = np.zeros_like(ab)
    elif mode == "plus":
        ao = np.minimum(ab + as_, 1.0)
        co = np.minimum(Cb + Cs, ao)
    else:
        ao = as_ + ab * (1.0 - as_)
        with np.errstate(divide="ignore", invalid="ignore"):
            cb = np.clip(Cb / np.maximum(ab, 1e-7), 0.0, 1.0)
            cs = np.clip(Cs / np.maximum(as_, 1e-7), 0.0, 1.0)
        B = _w3c_B(mode, cb, cs)
        co = Cs * (1.0 - ab) + Cb * (1.0 - as_) + as_ * ab * B
    co = np.clip(co, 0.0, 1.0)
    ao = np.clip(ao, 0.0, 1.0)
    co = np.minimum(co, ao)
    out = np.empty(dst.shape, dtype=np.float32)
    out[..., :3] = co
    out[..., 3:4] = ao
    return out


# ----------------------------------------------------------------------------
# Filters / blur
# ----------------------------------------------------------------------------

def _blur_arr(arr, sx, sy):
    arr = np.ascontiguousarray(arr, dtype=np.float32)
    if sx <= 0.01 and sy <= 0.01:
        return arr.copy()
    out = np.empty_like(arr)
    lib = _lib()
    if arr.ndim == 2:
        h, w = arr.shape; ch = 1
    else:
        h, w, ch = arr.shape
    lib.rr_blur_f32(_pf32(arr), _pf32(out), int(w), int(h), int(ch), float(sx), float(sy))
    return out


def _apply_color_filter_straight(rgba, cf):
    if not cf:
        return rgba
    rgba = np.asarray(rgba, dtype=np.float32)
    t = cf.get("type")
    if t == "colorMatrix":
        m = cf["matrix"]
        if len(m) != 20:
            raise ValueError("colorMatrix requires 20 floats (4x5 row-major)")
        R = rgba[..., 0]; G = rgba[..., 1]; B = rgba[..., 2]; A = rgba[..., 3]
        inp = [R, G, B, A]
        out = np.empty_like(rgba)
        for r in range(4):
            val = np.zeros_like(R)
            for c in range(4):
                val = val + float(m[r * 5 + c]) * inp[c]
            val = val + float(m[r * 5 + 4])
            out[..., r] = np.clip(val, 0.0, 1.0)
        return out
    if t == "modeColor":
        tint = parse_color(cf.get("color", "#000000ff"))
        mode = cf.get("mode", "srcOver")
        dst_p = _premul_straight(rgba)
        src_p = np.array([tint[0] * tint[3], tint[1] * tint[3], tint[2] * tint[3], tint[3]], dtype=np.float32)
        res = _blend(dst_p, src_p, mode)
        return _unpremul(res)
    if t == "luminanceToAlpha":
        lum = 0.2126 * rgba[..., 0] + 0.7152 * rgba[..., 1] + 0.0722 * rgba[..., 2]
        out = np.zeros_like(rgba)
        out[..., 3] = np.clip(lum, 0.0, 1.0)
        return out
    raise ValueError(f"unknown colorFilter type {t!r}")


def _apply_color_filter_premul(arr, cf):
    if not cf:
        return arr
    return _premul_straight(_apply_color_filter_straight(_unpremul(arr), cf))


def _drop_shadow_premul(src, dx, dy, sigma, color):
    src = np.asarray(src, dtype=np.float32)
    sr, sg, sb, sa = parse_color(color if color is not None else "#000000cc")
    H, W = src.shape[:2]
    mask = np.ascontiguousarray(src[..., 3], dtype=np.float32)
    bm = _blur_arr(mask, float(sigma), float(sigma))
    dxi = int(round(dx)); dyi = int(round(dy))
    shifted = np.zeros_like(bm)
    xs0 = max(0, -dxi); xs1 = min(W, W - dxi)
    xd0 = xs0 + dxi; xd1 = xs1 + dxi
    ys0 = max(0, -dyi); ys1 = min(H, H - dyi)
    yd0 = ys0 + dyi; yd1 = ys1 + dyi
    if xs1 > xs0 and xd0 >= 0 and xd1 <= W and ys1 > ys0 and yd0 >= 0 and yd1 <= H:
        shifted[yd0:yd1, xd0:xd1] = bm[ys0:ys1, xs0:xs1]
    sh_a = shifted * sa
    shadow = np.empty_like(src)
    shadow[..., 0] = sr * sh_a
    shadow[..., 1] = sg * sh_a
    shadow[..., 2] = sb * sh_a
    shadow[..., 3] = sh_a
    src_a = src[..., 3:4]
    out = src + shadow * (1.0 - src_a)
    return out.astype(np.float32)


def _apply_paint_filters(src, paint):
    mf = paint.get("maskFilter")
    if mf:
        if mf.get("type") == "blur":
            sx = float(mf.get("sigmaX", mf.get("sigma", 1.0)))
            sy = float(mf.get("sigmaY", mf.get("sigma", 1.0)))
            src = _blur_arr(src, sx, sy)
        else:
            raise ValueError(f"unknown maskFilter type {mf.get('type')!r}")
    imf = paint.get("imageFilter")
    if imf:
        t = imf.get("type")
        if t == "blur":
            sx = float(imf.get("sigmaX", imf.get("sigma", 1.0)))
            sy = float(imf.get("sigmaY", imf.get("sigma", 1.0)))
            src = _blur_arr(src, sx, sy)
        elif t == "dropShadow":
            src = _drop_shadow_premul(src, float(imf.get("dx", 0)), float(imf.get("dy", 0)),
                                      float(imf.get("sigma", 1.0)),
                                      imf.get("color", "#000000cc"))
        else:
            raise ValueError(f"unknown imageFilter type {t!r}")
    return src


def _filter_margins(paint):
    ml = mr = mt = mb = 0
    mf = paint.get("maskFilter")
    if mf and mf.get("type") == "blur":
        sx = float(mf.get("sigmaX", mf.get("sigma", 1.0)))
        sy = float(mf.get("sigmaY", mf.get("sigma", 1.0)))
        m = int(math.ceil(3.0 * max(sx, sy))) + 1
        ml = max(ml, m); mr = max(mr, m); mt = max(mt, m); mb = max(mb, m)
    imf = paint.get("imageFilter")
    if imf:
        t = imf.get("type")
        if t == "blur":
            sx = float(imf.get("sigmaX", imf.get("sigma", 1.0)))
            sy = float(imf.get("sigmaY", imf.get("sigma", 1.0)))
            m = int(math.ceil(3.0 * max(sx, sy))) + 1
            ml = max(ml, m); mr = max(mr, m); mt = max(mt, m); mb = max(mb, m)
        elif t == "dropShadow":
            s = float(imf.get("sigma", 1.0))
            dx = float(imf.get("dx", 0)); dy = float(imf.get("dy", 0))
            m = int(math.ceil(3.0 * s)) + 1
            ml = max(ml, m + max(0, int(math.ceil(-dx))))
            mr = max(mr, m + max(0, int(math.ceil(dx))))
            mt = max(mt, m + max(0, int(math.ceil(-dy))))
            mb = max(mb, m + max(0, int(math.ceil(dy))))
    return ml, mt, mr, mb


# ----------------------------------------------------------------------------
# Shaders
# ----------------------------------------------------------------------------

_SKSL_BUILD_CACHE = {}


def _compile_sksl_cached(src):
    comp = _SKSL_BUILD_CACHE.get(src)
    if comp is None:
        comp = compile_sksl(src)
        _SKSL_BUILD_CACHE[src] = comp
    return comp


def _gradient_stops(sh):
    colors = sh.get("colors")
    if not colors or len(colors) < 2:
        raise ValueError("gradient requires at least 2 colors")
    stops = np.array([parse_color(c) for c in colors], dtype=np.float64)  # (K,4) straight
    k = len(stops)
    pos = sh.get("positions")
    if pos is None:
        positions = np.linspace(0.0, 1.0, k)
    else:
        positions = np.asarray([float(p) for p in pos], dtype=np.float64)
        if len(positions) != k:
            raise ValueError("positions length must match colors length")
    # convert to premultiplied stops for interpolation
    premul = stops.copy()
    premul[:, :3] *= premul[:, 3:4]
    return premul, positions


def _apply_tile(t, tile_mode):
    tm = str(tile_mode or "clamp").lower()
    if tm == "clamp":
        return np.clip(t, 0.0, 1.0)
    if tm == "repeat":
        return t - np.floor(t)
    if tm == "mirror":
        m = np.mod(t, 2.0)
        return np.where(m > 1.0, 2.0 - m, m)
    raise ValueError(f"unknown tileMode {tile_mode!r}")


def _eval_gradient(sh, xs, ys, inv_ctm):
    H = len(ys); W = len(xs)
    A = np.asarray(inv_ctm, dtype=np.float64)
    lm = sh.get("localMatrix")
    if lm is not None:
        A = np.linalg.inv(mat_from_arg(lm)) @ A
    X = xs[None, :]; Y = ys[:, None]
    lx = A[0, 0] * X + A[0, 1] * Y + A[0, 2]
    ly = A[1, 0] * X + A[1, 1] * Y + A[1, 2]
    kind = sh.get("type")
    if kind == "linearGradient":
        st = sh.get("start", [0.0, 0.0]); en = sh.get("end", [1.0, 0.0])
        x0, y0 = float(st[0]), float(st[1]); x1, y1 = float(en[0]), float(en[1])
        dx, dy = x1 - x0, y1 - y0
        den = dx * dx + dy * dy
        if den < 1e-12:
            t = np.zeros((H, W), dtype=np.float64)
        else:
            t = ((lx - x0) * dx + (ly - y0) * dy) / den
        t = _apply_tile(t, sh.get("tileMode", "clamp"))
    elif kind == "radialGradient":
        c = sh.get("center", [0.0, 0.0]); r = float(sh.get("radius", 1.0))
        cx, cy = float(c[0]), float(c[1])
        t = np.sqrt((lx - cx) ** 2 + (ly - cy) ** 2) / max(r, 1e-9)
        t = _apply_tile(t, sh.get("tileMode", "clamp"))
    elif kind == "sweepGradient":
        c = sh.get("center", [0.0, 0.0]); cx, cy = float(c[0]), float(c[1])
        start_a = float(sh.get("startAngle", 0.0))
        end_a = float(sh.get("endAngle", 360.0))
        deg = np.degrees(np.arctan2(ly - cy, lx - cx))
        span = end_a - start_a
        if abs(span) < 1e-9:
            span = 360.0
        if abs(span - 360.0) < 1e-9 and start_a == 0.0:
            t = np.mod(deg, 360.0) / 360.0
        else:
            rel = np.mod(deg - start_a, 360.0)
            t = rel / span
        t = _apply_tile(t, sh.get("tileMode", "clamp"))
    else:
        raise ValueError(f"unknown gradient shader {kind!r}")
    premul, positions = _gradient_stops(sh)
    tt = t.ravel()
    chans = []
    for c in range(4):
        chans.append(np.interp(tt, positions, premul[:, c]).reshape(H, W))
    a = chans[3]
    out = np.empty((H, W, 4), dtype=np.float32)
    safe = np.where(a > 1e-7, a, 1.0)
    for c in range(3):
        out[..., c] = np.where(a > 1e-7, chans[c] / safe, 0.0)
    out[..., 3] = a
    return out


def _eval_sksl(sh, ix0, iy0, ix1, iy1, inv_ctm, ctx):
    ws = ix1 - ix0; hs = iy1 - iy0
    comp = _compile_sksl_cached(sh["source"])
    A = np.asarray(inv_ctm, dtype=np.float64)
    lm = sh.get("localMatrix")
    if lm is not None:
        A = np.linalg.inv(mat_from_arg(lm)) @ A
    m0 = float(A[0, 0]); m1 = float(A[1, 0])
    m2 = float(A[0, 1]); m3 = float(A[1, 1])
    m4 = float(A[0, 0] * ix0 + A[0, 1] * iy0 + A[0, 2])
    m5 = float(A[1, 0] * ix0 + A[1, 1] * iy0 + A[1, 2])
    mat6 = [m0, m1, m2, m3, m4, m5]
    time = float(ctx["time"]) * float(sh.get("timeScale", 1.0)) + float(sh.get("timeOffset", 0.0))
    uni = {}
    for k, v in (sh.get("uniforms") or {}).items():
        if isinstance(v, dict) and ("timeScale" in v or "timeOffset" in v):
            uni[k] = float(v.get("timeScale", 1.0)) * float(ctx["time"]) + float(v.get("timeOffset", 0.0))
        else:
            uni[k] = v
    uni["iResolution"] = [float(ctx["w"]), float(ctx["h"])]
    raw = comp.render_rgba(ws, hs, uniforms=uni, time=time, frame=ctx["frame"], mat6=mat6)
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(hs, ws, 4).astype(np.float32) / 255.0
    return arr


def _eval_shader_slice(sh, ix0, iy0, ix1, iy1, inv_ctm, ctx):
    t = sh.get("type")
    if t == "color":
        col = np.array(parse_color(sh.get("color", "#000000ff")), dtype=np.float32)
        out = np.empty((iy1 - iy0, ix1 - ix0, 4), dtype=np.float32)
        out[:] = col
        return out
    if t in ("linearGradient", "radialGradient", "sweepGradient"):
        xs = np.arange(ix0, ix1, dtype=np.float64) + 0.5
        ys = np.arange(iy0, iy1, dtype=np.float64) + 0.5
        return _eval_gradient(sh, xs, ys, inv_ctm)
    if t == "sksl":
        return _eval_sksl(sh, ix0, iy0, ix1, iy1, inv_ctm, ctx)
    raise ValueError(f"unsupported shader type {t!r}")


# ----------------------------------------------------------------------------
# Canvas evaluator
# ----------------------------------------------------------------------------

class _Canvas:
    def __init__(self, width, height, clear=None, ctx=None):
        self.w = int(width); self.h = int(height)
        self.ctx = ctx or {"frame": 0, "time": 0.0, "fps": 30, "w": self.w, "h": self.h}
        self.canvas = np.zeros((self.h, self.w, 4), dtype=np.float32)
        if clear is not None:
            r, g, b, a = parse_color(clear)
            self.canvas[:] = np.array([r * a, g * a, b * a, a], dtype=np.float32)
        self.clip = np.ones((self.h, self.w), dtype=np.float32)
        self.matrix = mat_identity()
        self.stack = []

    # -- state --------------------------------------------------------------

    def push(self, layer=None):
        self.stack.append({"matrix": self.matrix.copy(), "clip": self.clip, "layer": layer})

    def save(self):
        self.push(None)

    def save_layer(self, paint, bounds=None):
        self.push({"buf": self.canvas, "paint": paint or {}, "bounds": bounds})
        self.canvas = np.zeros_like(self.canvas)

    def restore(self):
        if not self.stack:
            raise ValueError("Restore without matching Save/SaveLayer")
        ent = self.stack.pop()
        layer = ent["layer"]
        self.matrix = ent["matrix"]
        self.clip = ent["clip"]
        if layer is not None:
            layer_buf = self.canvas
            self.canvas = layer["buf"]
            self._composite_layer(layer_buf, layer["paint"])

    def transform(self, cmd):
        name = cmd["cmd"]
        if name == "Translate":
            m = mat_translate(float(cmd.get("x", 0)), float(cmd.get("y", 0)))
        elif name == "Scale":
            sx = float(cmd.get("sx", 1.0))
            sy = float(cmd.get("sy", sx))
            m = mat_scale(sx, sy)
        elif name == "Rotate":
            m = mat_rotate(float(cmd.get("deg", 0)), float(cmd.get("cx", 0)), float(cmd.get("cy", 0)))
        elif name == "Skew":
            m = mat_skew(float(cmd.get("sx", 0)), float(cmd.get("sy", 0)))
        elif name == "Concat":
            m = mat_from_arg(cmd["matrix"])
        else:
            raise ValueError(f"unknown transform command {name!r}")
        self.matrix = self.matrix @ m

    def _update_clip(self, contours, fill_rule, antialias, op):
        mask = rasterize_contours(self.w, self.h, contours, fill_rule, antialias)
        m = mask.astype(np.float32) / 255.0
        if str(op).lower() == "difference":
            factor = 1.0 - m
        else:
            factor = m
        self.clip = (self.clip * factor).astype(np.float32)

    def clip_rect(self, cmd):
        x, y, w, h = [float(v) for v in cmd["rect"]]
        pts = xform_pts(_rect_points(x, y, w, h), self.matrix)
        aa = bool(cmd.get("antialias", True))
        op = cmd.get("clipOp", cmd.get("op", "intersect"))
        self._update_clip([pts], "winding", aa, op)

    def clip_path(self, cmd):
        path = cmd.get("path", cmd.get("path_cmds", cmd.get("points")))
        if "points" in cmd and path is None:
            path = cmd["points"]
        if "path" not in cmd and "path_cmds" not in cmd and "points" in cmd:
            path = cmd["points"]
        subs = path_to_subpaths(path)
        contours = [xform_pts(pts, self.matrix) for pts, closed in subs]
        rule = cmd.get("fillType", "winding")
        aa = bool(cmd.get("antialias", True))
        op = cmd.get("clipOp", cmd.get("op", "intersect"))
        self._update_clip(contours, rule, aa, op)

    # -- drawing ------------------------------------------------------------

    def _geometry(self, cmd):
        """Returns (subpaths local, fill_rule, force_stroke, is_points)."""
        name = cmd["cmd"]
        if name == "DrawRect":
            x, y, w, h = [float(v) for v in cmd["rect"]]
            return [(_rect_points(x, y, w, h), True)], "winding", False
        if name == "DrawRoundRect":
            x, y, w, h = [float(v) for v in cmd["rect"]]
            sc = mat_scale_est(self.matrix)
            rad = max(float(cmd.get("rx", 0)), float(cmd.get("ry", 0))) * sc
            steps = int(max(6, min(28, 8 + rad * 0.3)))
            return [(_roundrect_points(x, y, w, h, float(cmd.get("rx", 0)),
                                       float(cmd.get("ry", 0)), steps), True)], "winding", False
        if name == "DrawCircle":
            cx = float(cmd.get("cx", 0)); cy = float(cmd.get("cy", 0)); r = float(cmd.get("r", 0))
            rdev = abs(r) * mat_scale_est(self.matrix)
            n = int(max(24, min(256, 16 + rdev * 0.6)))
            return [(_ellipse_points(cx, cy, r, r, n), True)], "winding", False
        if name == "DrawOval":
            x, y, w, h = [float(v) for v in cmd["rect"]]
            cx = x + w * 0.5; cy = y + h * 0.5
            rdev = max(abs(w), abs(h)) * 0.5 * mat_scale_est(self.matrix)
            n = int(max(24, min(256, 16 + rdev * 0.6)))
            return [(_ellipse_points(cx, cy, w * 0.5, h * 0.5, n), True)], "winding", False
        if name == "DrawArc":
            oval = cmd["oval"]
            pts, closed = _arc_points(float(oval[0]), float(oval[1]), float(oval[2]), float(oval[3]),
                                      float(cmd.get("start", 0)), float(cmd.get("sweep", 360)),
                                      bool(cmd.get("useCenter", False)))
            return [(pts, closed)], "winding", False
        if name == "DrawPath":
            path = cmd.get("path", cmd.get("path_cmds", cmd.get("points")))
            if path is None:
                path = cmd.get("points", [])
            if "path_cmds" not in cmd and "path" not in cmd and "points" in cmd:
                pts = np.asarray(cmd["points"], dtype=np.float64).reshape(-1, 2)
                if len(pts) >= 2 and np.allclose(pts[0], pts[-1]):
                    pts = pts[:-1]
                subs = [(pts, True)]
            else:
                subs = path_to_subpaths(path)
            rule = cmd.get("fillType", "winding")
            return subs, rule, False
        if name == "DrawLine":
            pts = np.array([[float(cmd.get("x0", 0)), float(cmd.get("y0", 0))],
                            [float(cmd.get("x1", 0)), float(cmd.get("y1", 0))]], dtype=np.float64)
            return [(pts, False)], "winding", True
        raise ValueError(f"unknown draw command {name!r}")

    def _draw_points(self, cmd):
        paint = cmd.get("paint") or {}
        pts = np.asarray(cmd.get("points", []), dtype=np.float64).reshape(-1, 2)
        sw = float(paint.get("strokeWidth", 1.0))
        rad = max(sw * 0.5, 0.5)
        cap = str(paint.get("strokeCap", "round")).lower()
        subs = []
        for p in pts:
            if cap == "square":
                subs.append((_rect_points(p[0] - rad, p[1] - rad, 2 * rad, 2 * rad), True))
            else:
                subs.append((_ellipse_points(p[0], p[1], rad, rad, 12), True))
        self._paint_geometry(subs, "winding", False, False, paint, cmd)

    def _draw(self, cmd):
        name = cmd["cmd"]
        if name == "DrawPoints":
            self._draw_points(cmd)
            return
        paint = cmd.get("paint") or {}
        subs, fill_rule, force_stroke = self._geometry(cmd)
        self._paint_geometry(subs, fill_rule, force_stroke, False, paint, cmd)

    def _paint_geometry(self, subs, fill_rule, force_stroke, is_points, paint, cmd):
        style = str(paint.get("style", "fill")).lower()
        if force_stroke:
            style = "stroke"
        do_fill = style in ("fill", "stroke_and_fill")
        do_stroke = style in ("stroke", "stroke_and_fill")
        aa = bool(paint.get("antiAlias", True))
        M = self.matrix
        fill_mask = None
        stroke_mask = None
        if do_fill:
            contours = []
            for pts, closed in subs:
                if len(pts) < 3:
                    continue
                contours.append(xform_pts(pts, M))
            if contours:
                fill_mask = rasterize_contours(self.w, self.h, contours, fill_rule, aa)
        if do_stroke:
            width = float(paint.get("strokeWidth", 1.0))
            cap = paint.get("strokeCap", "butt")
            join = paint.get("strokeJoin", "miter")
            miter = float(paint.get("strokeMiter", 4.0))
            dash = paint.get("strokeDash")
            local_pieces = stroke_pieces(subs, width, cap, join, miter, dash)
            if local_pieces:
                dev_pieces = [xform_pts(p, M) for p in local_pieces]
                stroke_mask = rasterize_contours(self.w, self.h, dev_pieces, "winding", aa)
        if fill_mask is None and stroke_mask is None:
            return
        if fill_mask is not None and stroke_mask is not None:
            cov = np.maximum(fill_mask, stroke_mask)
        else:
            cov = fill_mask if fill_mask is not None else stroke_mask
        ys, xs = np.nonzero(cov)
        if len(xs) == 0:
            return
        bx0, bx1 = int(xs.min()), int(xs.max()) + 1
        by0, by1 = int(ys.min()), int(ys.max()) + 1
        ml, mt, mr, mb = _filter_margins(paint)
        ix0 = max(0, bx0 - ml); iy0 = max(0, by0 - mt)
        ix1 = min(self.w, bx1 + mr); iy1 = min(self.h, by1 + mb)
        if ix1 <= ix0 or iy1 <= iy0:
            return
        hs = iy1 - iy0; ws = ix1 - ix0
        cov_s = np.ascontiguousarray(cov[iy0:iy1, ix0:ix1], dtype=np.float32) * (1.0 / 255.0)
        clip_s = self.clip[iy0:iy1, ix0:ix1]
        alpha_cov = cov_s * clip_s
        inv_ctm = np.linalg.inv(M)
        sh = paint.get("shader")
        if sh:
            rgba = _eval_shader_slice(sh, ix0, iy0, ix1, iy1, inv_ctm, self.ctx)
        else:
            col = np.array(parse_color(paint.get("color", "#000000ff")), dtype=np.float32)
            rgba = np.empty((hs, ws, 4), dtype=np.float32)
            rgba[:] = col
        cf = paint.get("colorFilter")
        if cf:
            rgba = _apply_color_filter_straight(rgba, cf)
        alpha_mul = float(paint.get("alpha", 1.0))
        alpha_eff = rgba[..., 3] * alpha_mul * alpha_cov
        src = np.empty((hs, ws, 4), dtype=np.float32)
        src[..., :3] = rgba[..., :3] * alpha_eff[..., None]
        src[..., 3] = alpha_eff
        src = _apply_paint_filters(src, paint)
        mode = paint.get("blendMode", "srcOver")
        dst = self.canvas[iy0:iy1, ix0:ix1]
        self.canvas[iy0:iy1, ix0:ix1] = _blend(dst, src, mode)

    def _composite_layer(self, layer, lpaint):
        if not lpaint:
            self.canvas = _blend(self.canvas, layer, "srcOver")
            return
        arr = layer
        arr = _apply_paint_filters(arr, lpaint)
        cf = lpaint.get("colorFilter")
        if cf:
            arr = _apply_color_filter_premul(arr, cf)
        alpha = float(lpaint.get("alpha", 1.0))
        if alpha != 1.0:
            arr = arr * alpha
        mode = lpaint.get("blendMode", "srcOver")
        self.canvas = _blend(self.canvas, arr, mode)

    def exec(self, cmd):
        name = cmd.get("cmd")
        if name == "Save":
            self.save()
        elif name == "Restore":
            self.restore()
        elif name == "SaveLayer":
            self.save_layer(cmd.get("paint") or {}, cmd.get("bounds"))
        elif name in ("Translate", "Scale", "Rotate", "Skew", "Concat"):
            self.transform(cmd)
        elif name == "ClipRect":
            self.clip_rect(cmd)
        elif name == "ClipPath":
            self.clip_path(cmd)
        elif name in ("DrawRect", "DrawRoundRect", "DrawCircle", "DrawOval",
                      "DrawArc", "DrawPath", "DrawLine", "DrawPoints"):
            self._draw(cmd)
        else:
            raise ValueError(f"unknown display list command {name!r}")


# ----------------------------------------------------------------------------
# Display List IR container
# ----------------------------------------------------------------------------

SCHEMA = "skia-ir-v1"


class DisplayList:
    """Immutable-by-convention JSON-serialisable display list builder."""

    SCHEMA = SCHEMA

    def __init__(self, width, height, commands=None, clear=None):
        self.width = int(width)
        self.height = int(height)
        self.clear = clear
        self.commands = list(commands) if commands else []

    # builder helpers (return self for chaining)
    def add(self, cmd):
        self.commands.append(cmd)
        return self

    def save(self):
        return self.add({"cmd": "Save"})

    def restore(self):
        return self.add({"cmd": "Restore"})

    def translate(self, x, y):
        return self.add({"cmd": "Translate", "x": x, "y": y})

    def scale(self, sx, sy=None):
        return self.add({"cmd": "Scale", "sx": sx, "sy": sx if sy is None else sy})

    def rotate(self, deg, cx=0.0, cy=0.0):
        return self.add({"cmd": "Rotate", "deg": deg, "cx": cx, "cy": cy})

    def skew(self, sx, sy):
        return self.add({"cmd": "Skew", "sx": sx, "sy": sy})

    def concat(self, matrix):
        return self.add({"cmd": "Concat", "matrix": matrix})

    def clip_rect(self, rect, op="intersect", antialias=True):
        return self.add({"cmd": "ClipRect", "rect": _j(rect), "clipOp": op, "antialias": antialias})

    def clip_path(self, path=None, op="intersect", antialias=True, fillType="winding", points=None):
        c = {"cmd": "ClipPath", "clipOp": op, "antialias": antialias, "fillType": fillType}
        if points is not None:
            c["points"] = _j(points)
        else:
            c["path"] = _j(path)
        return self.add(c)

    def save_layer(self, paint=None, bounds=None):
        c = {"cmd": "SaveLayer", "paint": _j(paint or {})}
        if bounds is not None:
            c["bounds"] = _j(bounds)
        return self.add(c)

    def draw_rect(self, rect, paint):
        return self.add({"cmd": "DrawRect", "rect": _j(rect), "paint": _j(paint)})

    def draw_round_rect(self, rect, rx, ry, paint):
        return self.add({"cmd": "DrawRoundRect", "rect": _j(rect), "rx": rx, "ry": ry, "paint": _j(paint)})

    def draw_circle(self, cx, cy, r, paint):
        return self.add({"cmd": "DrawCircle", "cx": cx, "cy": cy, "r": r, "paint": _j(paint)})

    def draw_oval(self, rect, paint):
        return self.add({"cmd": "DrawOval", "rect": _j(rect), "paint": _j(paint)})

    def draw_arc(self, oval, start, sweep, useCenter, paint):
        return self.add({"cmd": "DrawArc", "oval": _j(oval), "start": start, "sweep": sweep,
                         "useCenter": useCenter, "paint": _j(paint)})

    def draw_path(self, path, paint, fillType="winding"):
        return self.add({"cmd": "DrawPath", "path": _j(path), "fillType": fillType, "paint": _j(paint)})

    def draw_line(self, x0, y0, x1, y1, paint):
        return self.add({"cmd": "DrawLine", "x0": x0, "y0": y0, "x1": x1, "y1": y1, "paint": _j(paint)})

    def draw_points(self, points, paint):
        return self.add({"cmd": "DrawPoints", "points": _j(points), "paint": _j(paint)})

    # serialisation / hashing
    def to_dict(self):
        return {"schema": self.SCHEMA, "width": self.width, "height": self.height,
                "clear": self.clear,
                "commands": json.loads(json.dumps(self.commands))}

    def canonical_json(self):
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    def sha256(self):
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    def copy(self):
        d = self.to_dict()
        return DisplayList(d["width"], d["height"], d["commands"], d["clear"])


def _j(x):
    """Convert numpy / tuples to plain JSON-compatible Python data."""
    if isinstance(x, np.ndarray):
        return x.tolist()
    if isinstance(x, (list, tuple)):
        return [_j(v) for v in x]
    if isinstance(x, dict):
        return {k: _j(v) for k, v in x.items()}
    if isinstance(x, (np.floating, np.integer)):
        return x.item()
    return x


# ----------------------------------------------------------------------------
# Public rendering API
# ----------------------------------------------------------------------------

def evaluate_premul(dl, frame=0, fps=30, time=None):
    """Evaluate display list functionally -> float32 premultiplied RGBA (H,W,4)."""
    d = dl.to_dict() if isinstance(dl, DisplayList) else dl
    if d.get("schema") != SCHEMA:
        raise ValueError(f"unsupported display list schema {d.get('schema')!r}")
    w = int(d["width"]); h = int(d["height"])
    t = (frame / float(fps)) if time is None else float(time)
    ctx = {"frame": int(frame), "time": float(t), "fps": float(fps), "w": w, "h": h}
    canvas = _Canvas(w, h, d.get("clear"), ctx)
    for cmd in d.get("commands", []):
        canvas.exec(cmd)
    if canvas.stack:
        raise ValueError(f"unbalanced Save/SaveLayer: {len(canvas.stack)} unclosed state(s)")
    return canvas.canvas


def premul_to_rgba8(premul):
    """Premultiplied float32 RGBA -> straight RGBA uint8 (H,W,4)."""
    arr = np.asarray(premul, dtype=np.float32)
    a = arr[..., 3:4]
    safe = np.where(a > 1e-6, a, 1.0)
    rgb = np.where(a > 1e-6, arr[..., :3] / safe, 0.0)
    vals = np.concatenate([np.clip(rgb, 0.0, 1.0), np.clip(a, 0.0, 1.0)], axis=-1)
    return np.floor(vals * 255.0 + 0.5).astype(np.uint8)


def render_rgba(dl, frame=0, fps=30, time=None):
    return premul_to_rgba8(evaluate_premul(dl, frame=frame, fps=fps, time=time))


def save_rgba_png(rgba_u8, path, background=None):
    from PIL import Image
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if background is not None:
        br, bg, bb, ba = parse_color(background)
        bgarr = np.array([br * ba, bg * ba, bb * ba, ba], dtype=np.float32)
        premul = _premul_straight(rgba_u8.astype(np.float32) / 255.0)
        comp = _blend(np.broadcast_to(bgarr, premul.shape), premul, "srcOver")
        out8 = premul_to_rgba8(comp)[..., :3]
        Image.fromarray(out8, "RGB").save(path)
    else:
        Image.fromarray(rgba_u8, "RGBA").save(path)


def render_to_png(dl, path, frame=0, fps=30, time=None, background=None):
    rgba = render_rgba(dl, frame=frame, fps=fps, time=time)
    save_rgba_png(rgba, path, background=background)
    return path


# ----------------------------------------------------------------------------
# Rattle .rscene export (for native build/remotion-rattle ELF)
# ----------------------------------------------------------------------------

def to_rscene_at_frame(ir, frame=0, fps=30, duration=1, time=None):
    """Export compatible .rscene primitives for the native Rattle ELF renderer.

    Approximates the display list as solid-filled rects / circles / rounded
    rects (paths are approximated by their transformed bounding box, shaders
    and filters are skipped).  Deterministic, text output.
    """
    d = ir.to_dict() if isinstance(ir, DisplayList) else ir
    w = int(d["width"]); h = int(d["height"])
    dur = max(1, int(duration))
    lines = ["RSCENE", f"CONFIG {w} {h} {int(fps)} {dur}"]
    clear = d.get("clear")
    if clear is not None:
        r, g, b, a = parse_color(clear)
        br, bg, bb = int(round(r * a * 255)), int(round(g * a * 255)), int(round(b * a * 255))
    else:
        br = bg = bb = 0
    lines.append(f"BG 0 {dur} {br} {bg} {bb} {br} {bg} {bb}")

    M = mat_identity()
    stack = []
    alpha_stack = [1.0]

    def ceil_i(v):
        return int(math.ceil(v - 1e-9))

    def emit_rect(x0, y0, x1, y1, rad, r, g, b, a):
        bw = max(1, ceil_i(x1 - x0)); bh = max(1, ceil_i(y1 - y0))
        cx = int(round((x0 + x1) * 0.5)); cy = int(round((y0 + y1) * 0.5))
        aa = int(max(0, min(255, round(a * 255))))
        if aa <= 0:
            return
        lines.append(f"RECT 0 {dur} {cx} {cy} {cx} {cy} {bw} {bh} {int(rad)} "
                     f"{int(r)} {int(g)} {int(b)} {aa} 0")

    for cmd in d.get("commands", []):
        name = cmd.get("cmd")
        if name in ("Save", "SaveLayer"):
            stack.append((M.copy(), alpha_stack[-1]))
            if name == "SaveLayer":
                p = cmd.get("paint") or {}
                alpha_stack.append(alpha_stack[-1] * float(p.get("alpha", 1.0)))
            continue
        if name == "Restore":
            if stack:
                M, al = stack.pop()
                alpha_stack = [al]
            continue
        if name in ("Translate", "Scale", "Rotate", "Skew", "Concat"):
            if name == "Translate":
                m = mat_translate(float(cmd.get("x", 0)), float(cmd.get("y", 0)))
            elif name == "Scale":
                sx = float(cmd.get("sx", 1)); sy = float(cmd.get("sy", sx))
                m = mat_scale(sx, sy)
            elif name == "Rotate":
                m = mat_rotate(float(cmd.get("deg", 0)), float(cmd.get("cx", 0)), float(cmd.get("cy", 0)))
            elif name == "Skew":
                m = mat_skew(float(cmd.get("sx", 0)), float(cmd.get("sy", 0)))
            else:
                m = mat_from_arg(cmd["matrix"])
            M = M @ m
            continue
        if name in ("ClipRect", "ClipPath"):
            continue
        if not name.startswith("Draw"):
            continue
        paint = cmd.get("paint") or {}
        if paint.get("shader"):
            continue
        style = paint.get("style", "fill")
        if style == "stroke" and name not in ("DrawLine", "DrawPoints"):
            continue
        col = parse_color(paint.get("color", "#000000ff"))
        a = col[3] * float(paint.get("alpha", 1.0)) * alpha_stack[-1]
        if a <= 0.002:
            continue
        r = int(round(col[0] * 255)); g = int(round(col[1] * 255)); b = int(round(col[2] * 255))
        sc = mat_scale_est(M)
        if name in ("DrawRect", "DrawRoundRect", "DrawOval"):
            x, y, ww, hh = [float(v) for v in cmd["rect"]]
            if name == "DrawOval":
                cx, cy, rx, ry = x + ww * 0.5, y + hh * 0.5, ww * 0.5, hh * 0.5
                pts = _ellipse_points(cx, cy, rx, ry, 32)
            elif name == "DrawRoundRect":
                pts = _roundrect_points(x, y, ww, hh, float(cmd.get("rx", 0)), float(cmd.get("ry", 0)), 4)
            else:
                pts = _rect_points(x, y, ww, hh)
            dp = xform_pts(pts, M)
            rad = 0
            if name == "DrawRoundRect":
                rad = int(round(max(float(cmd.get("rx", 0)), float(cmd.get("ry", 0))) * sc))
            emit_rect(dp[:, 0].min(), dp[:, 1].min(), dp[:, 0].max(), dp[:, 1].max(), rad, r, g, b, a)
        elif name == "DrawCircle":
            c = xform_pts([[float(cmd.get("cx", 0)), float(cmd.get("cy", 0))]], M)[0]
            rr = float(cmd.get("r", 0)) * sc
            dpt = M @ np.array([float(cmd.get("cx", 0)), float(cmd.get("cy", 0)), 1.0])
            aa = int(max(0, min(255, round(a * 255))))
            if aa > 0:
                lines.append(f"CIRCLE 0 {dur} {int(round(c[0]))} {int(round(c[1]))} "
                             f"{int(round(c[0]))} {int(round(c[1]))} {max(1, int(round(rr)))} "
                             f"{max(1, int(round(rr)))} {r} {g} {b} {aa} 0")
        elif name == "DrawLine":
            p0 = xform_pts([[float(cmd.get("x0", 0)), float(cmd.get("y0", 0))]], M)[0]
            p1 = xform_pts([[float(cmd.get("x1", 0)), float(cmd.get("y1", 0))]], M)[0]
            sw = max(1.0, float(paint.get("strokeWidth", 1.0)) * sc)
            x0, x1 = min(p0[0], p1[0]) - sw * 0.5, max(p0[0], p1[0]) + sw * 0.5
            y0, y1 = min(p0[1], p1[1]) - sw * 0.5, max(p0[1], p1[1]) + sw * 0.5
            emit_rect(x0, y0, x1, y1, 0, r, g, b, a)
        elif name == "DrawPath":
            path = cmd.get("path", cmd.get("path_cmds", cmd.get("points")))
            if "path_cmds" not in cmd and "path" not in cmd and "points" in cmd:
                pts = np.asarray(cmd["points"], dtype=np.float64).reshape(-1, 2)
                subs = [(pts, True)]
            else:
                subs = path_to_subpaths(path)
            allp = [xform_pts(pts, M) for pts, cl in subs if len(pts) >= 2]
            if allp:
                cat = np.vstack(allp)
                emit_rect(cat[:, 0].min(), cat[:, 1].min(), cat[:, 0].max(), cat[:, 1].max(), 0,
                          r, g, b, a)
        elif name == "DrawArc":
            oval = cmd["oval"]
            pts, cl = _arc_points(float(oval[0]), float(oval[1]), float(oval[2]), float(oval[3]),
                                  float(cmd.get("start", 0)), float(cmd.get("sweep", 360)), True)
            dp = xform_pts(pts, M)
            emit_rect(dp[:, 0].min(), dp[:, 1].min(), dp[:, 0].max(), dp[:, 1].max(), 0, r, g, b, a)
        elif name == "DrawPoints":
            pts = np.asarray(cmd.get("points", []), dtype=np.float64).reshape(-1, 2)
            sw = max(1.0, float(paint.get("strokeWidth", 1.0)) * sc)
            for p in pts:
                dp = xform_pts([p], M)[0]
                emit_rect(dp[0] - sw * 0.5, dp[1] - sw * 0.5, dp[0] + sw * 0.5, dp[1] + sw * 0.5,
                          0, r, g, b, a)
    return "\n".join(lines) + "\n"
