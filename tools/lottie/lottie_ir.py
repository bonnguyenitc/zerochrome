#!/usr/bin/env python3
"""Lottie (Bodymovin JSON) -> LottieIR compiler and stateless deterministic evaluator.

LottieIR is a flat, pointer-free table IR:
  header          : canvas w/h, rational fps (fr_num/fr_den), ip/op, metadata
  tracks[]        : flat keyframe tracks (scalar / vec2 / color / path)
  group_transforms[] : reusable group `tr` transform track bundles
  styles[]        : fill / stroke paint records (track ids)
  geoms[]         : shape geometry records (path / rect / ellipse / star / solid / text)
  modifiers[]     : trim path (`tm`) and repeater (`rp`) records
  layers[]        : flattened layers (parent index, time_chain precomp indices, ip/op/st/sr,
                    transform track ids, children indices)
  ops[]           : final draw order; each op references (layer, geom, style, xforms[], mods[])

Everything is evaluated as a pure function of `frame_q16` (16.16 fixed point
timeline frame).  No IR state is mutated between frames, so evaluating frames
in any order yields bit-identical DrawLists and pixels.

Bodymovin semantics were verified against lottie-web (PropertyFactory,
TransformProperty, ShapeProperty, TrimModifier, CVShapeElement):
  - layer matrix: T(p) * R(r) * Skew * S(s) * T(-a) (positive r is clockwise in y-down screen)
  - keyframe easing: cubic bezier P1=(o.x,o.y), P2=(i.x,i.y) on the *start* keyframe,
    solved by deterministic bisection on x(u)=t; per-dimension tangents supported.
  - active range: ip <= comp_time < op; keyframes evaluated at comp_time - st
  - precomp children: comp_time = (parent_comp_time - st) / sr (or tm time-remap value)
  - styles are created in reverse JSON order and shapes attach to all *following*
    (open) styles/modifiers; draw order is style-creation order.
  - trim path: s,e scaled 0.01, o = (offset % 360)/360 added, wrapped to [0,2],
    rounded to 1e-4, swapped if s>e.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import struct
import zlib
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable

MAGIC = "LIR1"
IR_FORMAT_VERSION = 1
FRAME_Q16 = 65536.0
Q16 = 65536.0
CUBIC_STEPS = 12
KAPPA = 0.5522847498

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _q(v: float) -> float:
    """Quantize a float to 16.16 fixed point (deterministic IR -> raster boundary)."""
    return round(float(v) * Q16) / Q16


def _f(v: Any, default: float = 0.0) -> float:
    try:
        if isinstance(v, bool):
            return float(int(v))
        return float(v)
    except (TypeError, ValueError):
        return default


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def _pt2(p: Any) -> list[float]:
    if isinstance(p, (list, tuple)):
        x = _f(p[0]) if len(p) > 0 else 0.0
        y = _f(p[1]) if len(p) > 1 else 0.0
        return [x, y]
    return [0.0, 0.0]


def _frac_ratio(fr: float) -> tuple[int, int]:
    if fr is None or fr <= 0:
        return (30, 1)
    # exact decimal representation capped to 6 decimals, then reduced
    frac = Fraction(str(round(float(fr), 6))).limit_denominator(100000)
    return (int(frac.numerator), int(frac.denominator))


# ---------------------------------------------------------------------------
# Cubic bezier temporal easing (deterministic bisection)
# ---------------------------------------------------------------------------

def cubic_bezier_ease(t: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """CSS/Bodymovin cubic-bezier easing: returns y for input progress t in [0,1]."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    if x1 == 0.0 and y1 == 0.0 and x2 == 1.0 and y2 == 1.0:
        return t
    lo = 0.0
    hi = 1.0
    # 44 bisection steps -> < 1e-13 time precision, fully deterministic
    for _ in range(44):
        mid = 0.5 * (lo + hi)
        om = 1.0 - mid
        x = 3.0 * om * om * mid * x1 + 3.0 * om * mid * mid * x2 + mid * mid * mid
        if x < t:
            lo = mid
        else:
            hi = mid
    u = 0.5 * (lo + hi)
    om = 1.0 - u
    return 3.0 * om * om * u * y1 + 3.0 * om * u * u * y2 + u * u * u


# ---------------------------------------------------------------------------
# Value normalization (scalar / vec2 / color / path)
# ---------------------------------------------------------------------------

def _norm_scalar(raw: Any) -> list[float]:
    if isinstance(raw, (list, tuple)):
        return [_f(raw[0]) if len(raw) > 0 else 0.0]
    return [_f(raw)]


def _norm_vec2(raw: Any) -> list[float]:
    if isinstance(raw, (list, tuple)):
        x = _f(raw[0]) if len(raw) > 0 else 0.0
        y = _f(raw[1]) if len(raw) > 1 else x
        return [x, y]
    v = _f(raw)
    return [v, v]


def _norm_color(raw: Any) -> list[float]:
    if not isinstance(raw, (list, tuple)):
        v = _f(raw)
        raw = [v, v, v]
    vals = [_f(c) for c in raw]
    if any(abs(c) > 1.5 for c in vals[:3]):
        vals = [c / 255.0 for c in vals]
    r = _clamp01(vals[0]) if len(vals) > 0 else 0.0
    g = _clamp01(vals[1]) if len(vals) > 1 else 0.0
    b = _clamp01(vals[2]) if len(vals) > 2 else 0.0
    a = _clamp01(vals[3]) if len(vals) > 3 else 1.0
    return [r, g, b, a]


def _norm_shape(raw: Any) -> dict:
    """Normalize a Bodymovin bezier path object to {v,i,o,c} with relative tangents."""
    if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], dict):
        raw = raw[0]
    if not isinstance(raw, dict):
        return {"v": [], "i": [], "o": [], "c": False}
    vraw = raw.get("v") or []
    iraw = raw.get("i") or []
    oraw = raw.get("o") or []
    v = [_pt2(p) for p in vraw]
    n = len(v)

    def tang(arr: Any) -> list[list[float]]:
        out = [_pt2(arr[k]) for k in range(min(len(arr), n))] if isinstance(arr, (list, tuple)) else []
        while len(out) < n:
            out.append([0.0, 0.0])
        return out

    return {"v": v, "i": tang(iraw), "o": tang(oraw), "c": bool(raw.get("c", False))}


def _norm_path(raw: Any) -> list[dict]:
    return [_norm_shape(raw)]


def _norm_arr(raw: Any) -> list[float]:
    """Variable-length numeric array (e.g. flattened Bodymovin gradient stops)."""
    if isinstance(raw, (list, tuple)):
        return [_f(x) for x in raw]
    return [_f(raw)]


_NORMS = {
    "scalar": _norm_scalar,
    "vec2": _norm_vec2,
    "color": _norm_color,
    "path": _norm_path,
    "arr": _norm_arr,
}

_DIMS = {"scalar": 1, "vec2": 2, "color": 4, "path": 1}


def _is_animated_prop(prop: Any) -> bool:
    if not isinstance(prop, dict):
        return False
    k = prop.get("k")
    return isinstance(k, list) and len(k) > 0 and isinstance(k[0], dict) and "t" in k[0]


def _easing_for(kf: dict, dims: int) -> tuple[list[float], list[float], list[float], list[float]]:
    o = kf.get("o")
    i = kf.get("i")
    if not isinstance(o, dict) or not isinstance(i, dict):
        return ([0.0] * dims, [0.0] * dims, [1.0] * dims, [1.0] * dims)

    def per(v: Any, d: int, default: float) -> float:
        if v is None:
            return default
        if isinstance(v, (list, tuple)):
            if not v:
                return default
            return _f(v[d], _f(v[0], default)) if d < len(v) else _f(v[0], default)
        return _f(v, default)

    ox = [per(o.get("x"), d, 0.0) for d in range(dims)]
    oy = [per(o.get("y"), d, 0.0) for d in range(dims)]
    ix = [per(i.get("x"), d, 1.0) for d in range(dims)]
    iy = [per(i.get("y"), d, 1.0) for d in range(dims)]
    return (ox, oy, ix, iy)


def _lerp_shape(a: dict, b: dict, t: float) -> dict:
    if not a:
        return b
    if not b or t <= 0.0:
        return a
    if t >= 1.0:
        return b
    va, vb = a.get("v", []), b.get("v", [])
    if len(va) != len(vb) or not va:
        return a
    ia, ib = a.get("i", []), b.get("i", [])
    oa, ob = a.get("o", []), b.get("o", [])
    if len(ia) != len(va) or len(ib) != len(vb) or len(oa) != len(va) or len(ob) != len(vb):
        return a
    v = [[va[k][0] + (vb[k][0] - va[k][0]) * t, va[k][1] + (vb[k][1] - va[k][1]) * t] for k in range(len(va))]
    i = [[ia[k][0] + (ib[k][0] - ia[k][0]) * t, ia[k][1] + (ib[k][1] - ia[k][1]) * t] for k in range(len(va))]
    o = [[oa[k][0] + (ob[k][0] - oa[k][0]) * t, oa[k][1] + (ob[k][1] - oa[k][1]) * t] for k in range(len(va))]
    return {"v": v, "i": i, "o": o, "c": bool(a.get("c", False))}


# ---------------------------------------------------------------------------
# Track evaluation (pure)
# ---------------------------------------------------------------------------

def _key_start(k: dict) -> list:
    s = k.get("s")
    if s is not None:
        return s
    e = k.get("e")
    if e is not None:
        return e
    return [0.0]


def _key_end(k: dict, nxt: dict) -> list:
    s = nxt.get("s")
    if s is not None:
        return s
    e = k.get("e")
    if e is not None:
        return e
    return _key_start(k)


def evaluate_track_value(track: dict, frame: float) -> list:
    """Evaluate a compiled track at a (local) frame. Pure and side-effect free."""
    keys = track.get("keys") or []
    if not keys:
        kind = track.get("kind", "scalar")
        if kind == "path":
            return [_norm_shape(None)]
        if kind == "vec2":
            return [0.0, 0.0]
        if kind == "color":
            return [0.0, 0.0, 0.0, 1.0]
        return [0.0]
    if len(keys) == 1:
        return keys[0].get("s") if keys[0].get("s") is not None else keys[0].get("e") or [0.0]
    if frame <= keys[0]["t"]:
        return _key_start(keys[0])
    last = keys[-1]
    if frame >= last["t"]:
        return _key_start(last)
    # binary search for segment
    idx = bisect.bisect_right([k["t"] for k in keys], frame) - 1
    if idx < 0:
        idx = 0
    if idx >= len(keys) - 1:
        return _key_start(last)
    k0 = keys[idx]
    k1 = keys[idx + 1]
    s0 = _key_start(k0)
    if k0.get("h"):
        return s0
    s1 = _key_end(k0, k1)
    t0 = k0["t"]
    t1 = k1["t"]
    if t1 <= t0:
        return s0
    t = (frame - t0) / (t1 - t0)
    if t <= 0.0:
        return s0
    if t >= 1.0:
        return s1
    kind = track.get("kind", "scalar")
    dims = len(s0)
    ox = k0.get("ox") or [0.0] * dims
    oy = k0.get("oy") or [0.0] * dims
    ix = k0.get("ix") or [1.0] * dims
    iy = k0.get("iy") or [1.0] * dims
    if kind == "path":
        ys = cubic_bezier_ease(t, ox[0], oy[0], ix[0], iy[0])
        return [_lerp_shape(s0[0], s1[0], ys)]
    out: list[float] = []
    for d in range(dims):
        ys = cubic_bezier_ease(t, ox[d] if d < len(ox) else ox[0], oy[d] if d < len(oy) else oy[0],
                               ix[d] if d < len(ix) else ix[0], iy[d] if d < len(iy) else iy[0])
        a = _f(s0[d]) if d < len(s0) else 0.0
        b = _f(s1[d]) if d < len(s1) else a
        out.append(a + (b - a) * ys)
    return out


# ---------------------------------------------------------------------------
# Compiler
# ---------------------------------------------------------------------------

class _Compiler:
    def __init__(self, doc: dict):
        self.doc = doc
        self.tracks: list[dict] = []
        self._const_cache: dict[tuple, int] = {}
        self.group_transforms: list[dict] = []
        self._group_cache: dict[str, int] = {}
        self.styles: list[dict] = []
        self.geoms: list[dict] = []
        self.modifiers: list[dict] = []
        self.layers: list[dict] = []
        self.ops: list[dict] = []
        self.warnings: list[str] = []
        self._warned: set[str] = set()
        self.assets: dict[str, dict] = {}
        for a in doc.get("assets") or []:
            if isinstance(a, dict) and "id" in a:
                self.assets[str(a["id"])] = a
        self._asset_stack: list[str] = []
        self._pending_comp_children: dict[int, list[tuple[int, dict]]] = {}

    # -- warnings ---------------------------------------------------------
    def warn(self, msg: str) -> None:
        if msg not in self._warned and len(self.warnings) < 64:
            self._warned.add(msg)
            self.warnings.append(msg)

    # -- tracks -----------------------------------------------------------
    def _add_track(self, kind: str, keys: list[dict]) -> int:
        tid = len(self.tracks)
        self.tracks.append({"kind": kind, "keys": keys})
        return tid

    def const_track(self, kind: str, value: list) -> int:
        key = (kind, json.dumps(value, sort_keys=True, separators=(",", ":")))
        tid = self._const_cache.get(key)
        if tid is not None:
            return tid
        dims = _DIMS.get(kind, 1)
        k = {
            "t": 0.0,
            "s": value,
            "e": None,
            "ox": [0.0] * dims,
            "oy": [0.0] * dims,
            "ix": [1.0] * dims,
            "iy": [1.0] * dims,
            "h": 1,
        }
        tid = self._add_track(kind, [k])
        self._const_cache[key] = tid
        return tid

    def compile_track(self, prop: Any, kind: str, default: list) -> int:
        norm = _NORMS[kind]
        dims = _DIMS.get(kind, 1)
        if prop is None:
            return self.const_track(kind, norm(default))
        if kind == "path":
            if not isinstance(prop, dict):
                return self.const_track(kind, norm(prop))
            k = prop.get("k")
            if isinstance(k, dict) and ("v" in k or "i" in k or "c" in k):
                return self.const_track(kind, [_norm_shape(k)])
            if not _is_animated_prop(prop):
                if isinstance(k, dict):
                    return self.const_track(kind, [_norm_shape(k)])
                return self.const_track(kind, [_norm_shape(None)])
            kf_list = k
            norm = _norm_path
            dims = 1
        else:
            if not isinstance(prop, dict):
                return self.const_track(kind, norm(prop))
            k = prop.get("k")
            if not _is_animated_prop(prop):
                return self.const_track(kind, norm(k))
            kf_list = k

        keys: list[dict] = []
        for kf in kf_list:
            if not isinstance(kf, dict):
                continue
            t = _f(kf.get("t", 0.0))
            s = None
            e = None
            if "s" in kf and kf["s"] is not None:
                try:
                    s = norm(kf["s"])
                except Exception:
                    s = None
            if "e" in kf and kf["e"] is not None:
                try:
                    e = norm(kf["e"])
                except Exception:
                    e = None
            if kind == "arr":
                dims_k = len(s) if s is not None else (len(e) if e is not None else 1)
                if dims_k < 1:
                    dims_k = 1
            else:
                dims_k = dims
            ox, oy, ix, iy = _easing_for(kf, dims_k)
            h = 1 if kf.get("h") == 1 else 0
            keys.append({"t": t, "s": s, "e": e, "ox": ox, "oy": oy, "ix": ix, "iy": iy, "h": h})
        if not keys:
            return self.const_track(kind, norm(default))
        keys.sort(key=lambda kk: kk["t"])
        # Fill missing start values from previous keyframe's `e` (old Bodymovin format)
        if keys[0]["s"] is None:
            keys[0]["s"] = keys[0]["e"] if keys[0]["e"] is not None else norm(default)
        for idx in range(1, len(keys)):
            if keys[idx]["s"] is None:
                prev = keys[idx - 1]
                keys[idx]["s"] = prev["e"] if prev["e"] is not None else prev["s"]
        # Ensure dimension consistency for fixed-dimension tracks
        if kind not in ("path", "arr"):
            for kf in keys:
                sv = kf["s"]
                if len(sv) != dims:
                    sv2 = list(sv) + [0.0] * max(0, dims - len(sv))
                    kf["s"] = sv2[:dims]
                if kf["e"] is not None and len(kf["e"]) != dims:
                    ev = list(kf["e"]) + [0.0] * max(0, dims - len(kf["e"]))
                    kf["e"] = ev[:dims]
        return self._add_track(kind, keys)

    # -- transforms -------------------------------------------------------
    def _compile_position(self, prop: Any) -> dict:
        if isinstance(prop, dict) and prop.get("s") is True and ("x" in prop or "y" in prop):
            px = self.compile_track(prop.get("x"), "scalar", [0.0])
            py = self.compile_track(prop.get("y"), "scalar", [0.0])
            return {"p": -1, "px": px, "py": py}
        p = self.compile_track(prop, "vec2", [0.0, 0.0])
        return {"p": p, "px": -1, "py": -1}

    def _compile_transform(self, ks: Any, is_group: bool = False) -> dict:
        ks = ks if isinstance(ks, dict) else {}
        pos = self._compile_position(ks.get("p"))
        a = self.compile_track(ks.get("a"), "vec2", [0.0, 0.0])
        s = self.compile_track(ks.get("s"), "vec2", [100.0, 100.0])
        if ks.get("r") is not None:
            r = self.compile_track(ks.get("r"), "scalar", [0.0])
        elif ks.get("rz") is not None:
            r = self.compile_track(ks.get("rz"), "scalar", [0.0])
        else:
            r = self.compile_track(None, "scalar", [0.0])
        sk = self.compile_track(ks.get("sk"), "scalar", [0.0])
        sa = self.compile_track(ks.get("sa"), "scalar", [0.0])
        o = self.compile_track(ks.get("o"), "scalar", [100.0])
        out = {"a": a, "p": pos["p"], "px": pos["px"], "py": pos["py"], "s": s,
               "r": r, "sk": sk, "sa": sa, "o": o}
        if is_group:
            out["so"] = -1
            out["eo"] = -1
        return out

    def compile_group_transform(self, item: dict) -> int:
        tr = item.get("tr") if isinstance(item.get("tr"), dict) else item
        key = json.dumps(tr, sort_keys=True, separators=(",", ":"))
        gid = self._group_cache.get(key)
        if gid is not None:
            return gid
        g = self._compile_transform(tr, is_group=True)
        gid = len(self.group_transforms)
        self.group_transforms.append(g)
        self._group_cache[key] = gid
        return gid

    # -- styles / geoms / modifiers --------------------------------------
    def _compile_gradient_style(self, item: dict) -> dict:
        ty = item.get("ty")
        g = item.get("g") if isinstance(item.get("g"), dict) else {}
        p = int(_f(g.get("p", 0), 0.0))
        gk = g.get("k")
        # Determine color-stop count p; infer from a static stop array if absent
        if p <= 0:
            kval = None
            if isinstance(gk, dict) and "k" in gk:
                kval = gk.get("k")
                if isinstance(kval, list) and kval and isinstance(kval[0], dict):
                    kval = kval[0].get("s")
            elif isinstance(gk, list):
                kval = gk
            if isinstance(kval, (list, tuple)) and len(kval) >= 4:
                p = len(kval) // 4
            if p <= 0:
                p = 1
        if isinstance(gk, dict) and "k" in gk:
            grad_track = self.compile_track(gk, "arr", [0.0, 1.0, 1.0, 1.0])
        elif isinstance(gk, list):
            grad_track = self.compile_track(gk, "arr", [0.0, 1.0, 1.0, 1.0])
        else:
            self.warn("gradient item missing stops `g`; using white gradient")
            grad_track = self.compile_track(None, "arr", [0.0, 1.0, 1.0, 1.0])
        s_track = self.compile_track(item.get("s"), "vec2", [0.0, 0.0])
        e_track = self.compile_track(item.get("e"), "vec2", [0.0, 0.0])
        opacity = self.compile_track(item.get("o"), "scalar", [100.0])
        gtype = int(_f(item.get("t", 1), 1.0))
        if gtype not in (1, 2):
            gtype = 1
        if ty == "gf":
            rule = int(_f(item.get("r", 1), 1.0))
            if rule not in (1, 2):
                rule = 1
            return {"kind": "gradient_fill", "grad_type": gtype,
                    "s": s_track, "e": e_track, "grad_track": grad_track,
                    "stop_count": p, "opacity_track": opacity,
                    "rule": rule, "width_track": -1, "lc": 1, "lj": 1, "ml": 4.0}
        w = self.compile_track(item.get("w"), "scalar", [1.0])
        return {"kind": "gradient_stroke", "grad_type": gtype,
                "s": s_track, "e": e_track, "grad_track": grad_track,
                "stop_count": p, "opacity_track": opacity,
                "rule": 0, "width_track": w,
                "lc": int(_f(item.get("lc", 1), 1.0)), "lj": int(_f(item.get("lj", 1), 1.0)),
                "ml": _f(item.get("ml", 4), 4.0)}

    def _compile_style(self, item: dict) -> dict:
        ty = item.get("ty")
        if ty in ("gf", "gs"):
            return self._compile_gradient_style(item)
        color = self.compile_track(item.get("c"), "color", [0.0, 0.0, 0.0, 1.0])
        opacity = self.compile_track(item.get("o"), "scalar", [100.0])
        if ty == "fl":
            rule = int(_f(item.get("r", 1), 1.0))
            if rule not in (1, 2):
                rule = 1
            return {"kind": "fill", "color_track": color, "opacity_track": opacity,
                    "rule": rule, "width_track": -1, "lc": 1, "lj": 1, "ml": 4.0}
        w = self.compile_track(item.get("w"), "scalar", [1.0])
        return {"kind": "stroke", "color_track": color, "opacity_track": opacity,
                "rule": 0, "width_track": w,
                "lc": int(_f(item.get("lc", 1), 1.0)), "lj": int(_f(item.get("lj", 1), 1.0)),
                "ml": _f(item.get("ml", 4), 4.0)}

    def _compile_geom(self, item: dict) -> dict:
        ty = item.get("ty")
        if ty == "sh":
            return {"kind": "path", "path_track": self.compile_track(item.get("ks"), "path", [])}
        if ty == "rc":
            return {"kind": "rect",
                    "p": self.compile_track(item.get("p"), "vec2", [0.0, 0.0]),
                    "s": self.compile_track(item.get("s"), "vec2", [0.0, 0.0]),
                    "r": self.compile_track(item.get("r"), "scalar", [0.0])}
        if ty == "el":
            return {"kind": "ellipse",
                    "p": self.compile_track(item.get("p"), "vec2", [0.0, 0.0]),
                    "s": self.compile_track(item.get("s"), "vec2", [0.0, 0.0]),
                    "d": int(_f(item.get("d", 1), 1.0))}
        if ty == "sr":
            return {"kind": "star",
                    "p": self.compile_track(item.get("p"), "vec2", [0.0, 0.0]),
                    "pt": self.compile_track(item.get("pt"), "scalar", [5.0]),
                    "or": self.compile_track(item.get("or"), "scalar", [0.0]),
                    "os": self.compile_track(item.get("os"), "scalar", [0.0]),
                    "ir": self.compile_track(item.get("ir"), "scalar", [0.0]),
                    "is": self.compile_track(item.get("is"), "scalar", [0.0]),
                    "r": self.compile_track(item.get("r"), "scalar", [0.0]),
                    "sy": int(_f(item.get("sy", 1), 1.0)),
                    "d": int(_f(item.get("d", 1), 1.0))}
        self.warn(f"unsupported shape item ty={ty!r} ignored")
        return {"kind": "empty"}

    def _compile_modifier(self, item: dict) -> dict:
        ty = item.get("ty")
        if ty == "tm":
            s = self.compile_track(item.get("s"), "scalar", [0.0])
            e = self.compile_track(item.get("e"), "scalar", [100.0])
            o = self.compile_track(item.get("o"), "scalar", [0.0])
            m = int(_f(item.get("m", 1), 1.0))
            return {"kind": "trim", "s": s, "e": e, "o": o, "m": m}
        if ty == "rp":
            tr = item.get("tr") if isinstance(item.get("tr"), dict) else {}
            c = self.compile_track(item.get("c"), "scalar", [1.0])
            o = self.compile_track(item.get("o"), "scalar", [0.0])
            gt = self._compile_transform(tr, is_group=True)
            so = self.compile_track(tr.get("so"), "scalar", [100.0])
            eo = self.compile_track(tr.get("eo"), "scalar", [100.0])
            return {"kind": "repeater", "c": c, "o": o, "tr": gt, "so": so, "eo": eo}
        return {"kind": "noop"}

    # -- shape tree traversal (lottie-web reverse-order semantics) -------
    def _walk_group(self, items: list, layer_idx: int, xform_stack: list[int],
                    open_styles: list[int], open_mods: list[int], out_ops: list[dict]) -> None:
        own_xforms = list(xform_stack)
        created_styles: list[int] = []
        created_mods: list[int] = []
        for item in reversed(items):
            if not isinstance(item, dict):
                continue
            ty = item.get("ty")
            if ty == "tr":
                gid = self.compile_group_transform(item)
                own_xforms.append(gid)
            elif ty in ("fl", "st", "gf", "gs"):
                st = self._compile_style(item)
                self.styles.append(st)
                sidx = len(self.styles) - 1
                open_styles.append(sidx)
                created_styles.append(sidx)
            elif ty in ("sh", "rc", "el", "sr"):
                geom = self._compile_geom(item)
                self.geoms.append(geom)
                gidx = len(self.geoms) - 1
                # A shape attaches to every currently open (following) style.
                for sidx in open_styles:
                    st = {"layer": layer_idx, "geom": gidx, "style": sidx,
                          "xforms": list(own_xforms), "mods": list(open_mods)}
                    out_ops.append(st)
            elif ty == "tm":
                mod = self._compile_modifier(item)
                self.modifiers.append(mod)
                midx = len(self.modifiers) - 1
                open_mods.append(midx)
                created_mods.append(midx)
            elif ty == "rp":
                mod = self._compile_modifier(item)
                self.modifiers.append(mod)
                midx = len(self.modifiers) - 1
                open_mods.append(midx)
                created_mods.append(midx)
            elif ty == "gr":
                sub = item.get("it") or []
                if isinstance(sub, list):
                    self._walk_group(sub, layer_idx, own_xforms, open_styles, open_mods, out_ops)
            elif ty == "mm":
                self.warn(f"shape item ty={ty!r} not rendered (merge paths ignored)")
            else:
                self.warn(f"unknown shape item ty={ty!r} ignored")
        # close styles/modifiers created in this group (lottie-web closeStyles/ownModifiers)
        for _ in created_styles:
            if open_styles:
                open_styles.pop()
        for _ in created_mods:
            if open_mods:
                open_mods.pop()

    def _compile_shape_layer_ops(self, layer_idx: int, layer_json: dict, out_ops: list[dict]) -> None:
        # Candidate ops collected in reverse-traversal attachment order per style.
        cand: list[dict] = []
        shapes = layer_json.get("shapes")
        if isinstance(shapes, list):
            # Top-level shape list has no implicit transform unless a `tr` item exists.
            self._walk_group(shapes, layer_idx, [], [], [], cand)
        # Attach ops to styles: style creation order == global index order within this layer;
        # shapes were appended to `cand` during reverse traversal -> stable sort by style index
        # preserves per-style attachment order and yields lottie-web drawLayer order.
        # However ops with no open style have style=-1 and are not drawn.
        cand2 = [op for op in cand if op["style"] >= 0]
        # resolve style indices to global ones (already global) and stable sort by style idx
        cand2.sort(key=lambda op: op["style"])
        # convert to final flat op records with kind
        for op in cand2:
            st = self.styles[op["style"]]
            out_ops.append({"layer": layer_idx, "geom": op["geom"], "style": op["style"],
                            "xforms": op["xforms"], "mods": op["mods"], "kind": st["kind"]})
        # any unattached shapes are simply not drawn

    def _compile_solid_layer_ops(self, layer_idx: int, layer_json: dict, out_ops: list[dict]) -> None:
        sw = _f(layer_json.get("sw", 0.0))
        sh = _f(layer_json.get("sh", 0.0))
        sc = layer_json.get("sc", "#000000")
        color = _parse_hex_color(sc)
        self.geoms.append({"kind": "solid", "w": sw, "h": sh, "color": color})
        gidx = len(self.geoms) - 1
        self.styles.append({"kind": "fill",
                            "color_track": self.const_track("color", [0.0, 0.0, 0.0, 1.0]),
                            "opacity_track": self.const_track("scalar", [100.0]),
                            "rule": 1, "width_track": -1, "lc": 1, "lj": 1, "ml": 4.0})
        sidx = len(self.styles) - 1
        out_ops.append({"layer": layer_idx, "geom": gidx, "style": sidx,
                        "xforms": [], "mods": [], "kind": "fill"})

    def _compile_text_layer_ops(self, layer_idx: int, layer_json: dict, out_ops: list[dict]) -> None:
        txt = _extract_text(layer_json)
        self.geoms.append({"kind": "text", "text": txt["text"], "size": txt["size"],
                           "color": txt["color"], "font": txt["font"]})
        gidx = len(self.geoms) - 1
        out_ops.append({"layer": layer_idx, "geom": gidx, "style": -1,
                        "xforms": [], "mods": [], "kind": "text"})

    # -- layers -----------------------------------------------------------
    def register_comp(self, layers_json: list, time_chain: list[int],
                      default_parent: int) -> list[tuple[int, dict]]:
        """Create layer records for a composition. Returns [(idx, json)] in array order."""
        pairs: list[tuple[int, dict]] = []
        ind_map: dict[Any, int] = {}
        for lj in layers_json:
            if not isinstance(lj, dict):
                continue
            idx = self._register_layer(lj, time_chain, default_parent)
            if idx is None:
                continue
            pairs.append((idx, lj))
            if "ind" in lj:
                ind_map[lj.get("ind")] = idx
        # Resolve parent references within this composition
        for idx, lj in pairs:
            rec = self.layers[idx]
            parent_ind = lj.get("parent")
            if parent_ind is not None and parent_ind in ind_map and ind_map[parent_ind] != idx:
                rec["parent"] = ind_map[parent_ind]
            else:
                rec["parent"] = default_parent
        # cycle guard
        n_layers = len(self.layers)
        for idx, _lj in pairs:
            seen: set[int] = set()
            cur = self.layers[idx]["parent"]
            steps = 0
            bad = False
            while cur is not None and cur >= 0 and cur < n_layers:
                if cur in seen or steps > n_layers + 2:
                    bad = True
                    break
                seen.add(cur)
                cur = self.layers[cur]["parent"]
                steps += 1
            if bad:
                self.warn("parent hierarchy cycle broken")
                self.layers[idx]["parent"] = default_parent
        # Wire Bodymovin track mattes (verified against lottie-web SVGRendererBase):
        #   target layer has tt > 0; matte source = layer with ind == tp when `tp` is
        #   present, else the immediately preceding layer in this composition's layers
        #   array (layers[0] is top-most; the matte source sits directly above target
        #   and carries td: 1).
        for pos, (idx, lj) in enumerate(pairs):
            rec = self.layers[idx]
            tt = int(_f(lj.get("tt", 0), 0.0))
            td = int(_f(lj.get("td", 0), 0.0))
            if tt not in (0, 1, 2, 3, 4):
                self.warn(f"unknown track matte mode tt={tt}; ignored")
                tt = 0
            rec["tt"] = tt
            rec["td"] = 1 if td == 1 else 0
            if rec["td"] == 1:
                self._mark_matte_subtree(idx)
            if tt > 0:
                src = -1
                tp = lj.get("tp")
                if tp is not None:
                    if tp in ind_map:
                        src = ind_map[tp]
                    else:
                        self.warn(f"track matte tp={tp!r} not found; falling back to previous layer")
                if src < 0 and pos > 0:
                    src = pairs[pos - 1][0]
                if src >= 0 and src != idx:
                    rec["matte_source"] = src
                    self._mark_matte_subtree(src)
                else:
                    self.warn(f"track matte target ind={lj.get('ind')!r} (tt={tt}) has no source layer")
        return pairs

    def _mark_matte_subtree(self, idx: int) -> None:
        """Mark a matte source layer and all flattened precomp descendants matte-only."""
        stack = [idx]
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur < 0 or cur >= len(self.layers) or cur in seen:
                continue
            seen.add(cur)
            rec = self.layers[cur]
            rec["matte_only"] = True
            for ch in rec.get("children", []) or []:
                stack.append(ch)

    def _register_layer(self, lj: dict, time_chain: list[int], default_parent: int) -> int | None:
        ty = int(_f(lj.get("ty", -1), -1.0))
        kind = {0: "precomp", 1: "solid", 2: "image", 3: "null", 4: "shape", 5: "text"}.get(ty, "other")
        if kind in ("image",):
            self.warn("image layers (ty=2) are not rasterized (no asset decoding); skipped")
        elif kind == "other":
            self.warn(f"unsupported layer ty={ty} skipped")
        xf = self._compile_transform(lj.get("ks"))
        ip = _f(lj.get("ip", 0.0))
        op = _f(lj.get("op", 0.0))
        st = _f(lj.get("st", 0.0))
        sr = _f(lj.get("sr", 1.0), 1.0)
        if sr <= 0:
            sr = 1.0
        tm_track = -1
        if kind == "precomp":
            tm_prop = lj.get("tm")
            if isinstance(tm_prop, dict):
                if _is_animated_prop(tm_prop) or tm_prop.get("k") is not None:
                    tm_track = self.compile_track(tm_prop, "scalar", [0.0])
        idx = len(self.layers)
        rec = {
            "ind": lj.get("ind"),
            "parent": -1,
            "name": str(lj.get("nm", "")),
            "ty": ty,
            "kind": kind,
            "ip": ip,
            "op": op,
            "st": st,
            "sr": sr,
            "time_chain": list(time_chain),
            "tm_track": tm_track,
            "xform": xf,
            "children": [],
            "ops": [],
            "depth": 0,
            "tt": 0,
            "td": 0,
            "matte_source": -1,
            "matte_only": False,
            "matte_target_root": -1,
        }
        self.layers.append(rec)
        if kind == "precomp":
            ref = lj.get("refId")
            asset = self.assets.get(str(ref)) if ref is not None else None
            if asset is None or not isinstance(asset.get("layers"), list):
                self.warn(f"precomp refId={ref!r} has no asset layers; skipped")
            elif str(ref) in self._asset_stack or len(self._asset_stack) >= 12:
                self.warn(f"precomp recursion guard triggered for refId={ref!r}")
            else:
                self._asset_stack.append(str(ref))
                child_pairs = self.register_comp(asset["layers"], list(time_chain) + [idx], idx)
                self._asset_stack.pop()
                rec["children"] = [c for c, _ in child_pairs]
                self._pending_comp_children[idx] = child_pairs
        return idx

    def compute_depths(self) -> None:
        n = len(self.layers)
        memo: dict[int, int] = {}

        def depth_of(i: int) -> int:
            if i in memo:
                return memo[i]
            seen: set[int] = set()
            chain: list[int] = []
            cur = i
            while cur is not None and cur >= 0 and cur < n and cur not in seen and cur not in memo:
                seen.add(cur)
                chain.append(cur)
                cur = self.layers[cur]["parent"]
            if cur is not None and cur >= 0 and cur < n and cur in memo:
                base = memo[cur]
            else:
                base = 0
            for _ in reversed(chain):
                base += 1
                memo[_] = base
            memo.setdefault(i, len(chain))
            return memo[i]

        for i in range(n):
            self.layers[i]["depth"] = depth_of(i)

    def draw_comp(self, pairs: list[tuple[int, dict]]) -> None:
        # Bodymovin: layers[0] is TOP-most -> draw bottom-to-top (reversed array)
        for idx, lj in reversed(pairs):
            rec = self.layers[idx]
            kind = rec["kind"]
            if kind == "shape":
                self._compile_shape_layer_ops(idx, lj, self.ops)
            elif kind == "solid":
                self._compile_solid_layer_ops(idx, lj, self.ops)
            elif kind == "text":
                self._compile_text_layer_ops(idx, lj, self.ops)
            elif kind == "precomp":
                children = self._pending_comp_children.get(idx)
                if children:
                    self.draw_comp(children)


def _parse_hex_color(sc: Any) -> list[float]:
    if isinstance(sc, (list, tuple)) and len(sc) >= 3:
        return _norm_color(sc)
    s = str(sc or "#000000").strip()
    if s.startswith("#"):
        s = s[1:]
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
        return [r, g, b]
    except Exception:
        return [0.0, 0.0, 0.0]


def _extract_text(layer: dict) -> dict:
    t = layer.get("t")
    docs: list[dict] = []
    if isinstance(t, dict):
        d = t.get("d")
        if isinstance(d, dict):
            k = d.get("k")
            if isinstance(k, list):
                for doc in k:
                    if isinstance(doc, dict):
                        s = doc.get("s")
                        if isinstance(s, dict):
                            docs.append(s)
            elif isinstance(k, dict):
                s = k.get("s")
                docs.append(s if isinstance(s, dict) else k)
        if not docs:
            s = t.get("s")
            if isinstance(s, dict) and "t" in s:
                docs.append(s)
    if not docs:
        return {"text": "", "size": 32.0, "color": [0.0, 0.0, 0.0, 1.0], "font": ""}
    doc = docs[0]
    txt = doc.get("t", "")
    if not isinstance(txt, str):
        txt = str(txt)
    txt = txt.replace("\r\n", "\n").replace("\r", "\n")
    fc = doc.get("fc", [0.0, 0.0, 0.0])
    color = _norm_color(fc)[:3]
    size = _f(doc.get("s", 32.0), 32.0)
    return {"text": txt, "size": size, "color": color, "font": str(doc.get("f", ""))}


class LottieIR(dict):
    """Flat, pointer-free IR mapping (dict subclass).

    Blueprint alias accessors: `layers_ir` -> layers table, `shapes_ir` -> geometry
    records (`geoms`), `tracks_ir` -> keyframe track table (`tracks`).
    """
    @property
    def header(self) -> dict:
        return self["header"]

    @property
    def layers_ir(self) -> list:
        return self["layers"]

    @property
    def shapes_ir(self) -> list:
        return self["geoms"]

    @property
    def tracks_ir(self) -> list:
        return self["tracks"]


def compile_lottie_json(doc_or_bytes: Any) -> LottieIR:
    """Compile a Bodymovin/Lottie JSON object (dict, str, bytes) into a LottieIR."""
    if isinstance(doc_or_bytes, (bytes, bytearray)):
        doc = json.loads(doc_or_bytes.decode("utf-8-sig"))
    elif isinstance(doc_or_bytes, str):
        s = doc_or_bytes.strip()
        if s.startswith("{") or s.startswith("["):
            doc = json.loads(s)
        else:
            doc = json.loads(Path(doc_or_bytes).read_text(encoding="utf-8-sig"))
    elif isinstance(doc_or_bytes, dict):
        doc = doc_or_bytes
    else:
        raise TypeError("compile_lottie_json expects dict/bytes/str/Path")
    if not isinstance(doc, dict) or "layers" not in doc:
        raise ValueError("not a Lottie/Bodymovin document (missing 'layers')")

    w = int(round(_f(doc.get("w", 0), 0.0)))
    h = int(round(_f(doc.get("h", 0), 0.0)))
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid Lottie canvas dimensions w={w} h={h}")
    fr = _f(doc.get("fr", 30.0), 30.0)
    if fr <= 0:
        fr = 30.0
    fr_num, fr_den = _frac_ratio(fr)
    ip = _f(doc.get("ip", 0.0), 0.0)
    op = _f(doc.get("op", ip + 1.0), ip + 1.0)

    comp = _Compiler(doc)
    root_pairs = comp.register_comp(doc.get("layers") or [], [], -1)
    comp.compute_depths()
    comp.draw_comp(root_pairs)
    for oi, op_rec in enumerate(comp.ops):
        li = op_rec.get("layer", -1)
        if 0 <= li < len(comp.layers):
            comp.layers[li]["ops"].append(oi)
    # Resolve the matte-target root for each layer (supports precomp target layers:
    # descendants inherit their enclosing precomp container's matte group).
    n_layers_total = len(comp.layers)
    for i, rec in enumerate(comp.layers):
        root = -1
        tt_i = int(rec.get("tt", 0) or 0)
        msrc_i = rec.get("matte_source", -1)
        if tt_i > 0 and isinstance(msrc_i, int) and 0 <= msrc_i < n_layers_total:
            root = i
        else:
            for pidx in reversed(rec.get("time_chain", [])):
                if 0 <= pidx < n_layers_total:
                    p = comp.layers[pidx]
                    p_tt = int(p.get("tt", 0) or 0)
                    p_src = p.get("matte_source", -1)
                    if p_tt > 0 and isinstance(p_src, int) and 0 <= p_src < n_layers_total:
                        root = pidx
                        break
        rec["matte_target_root"] = root

    header = {
        "w": w,
        "h": h,
        "fr": fr,
        "fr_num": fr_num,
        "fr_den": fr_den,
        "ip": ip,
        "op": op,
        "nm": str(doc.get("nm", "")),
        "lottie_v": str(doc.get("v", "")),
        "layer_count": len(doc.get("layers") or []),
        "asset_count": len(doc.get("assets") or []),
        "comp_layer_count": len(comp.layers),
    }
    ir = LottieIR({
        "magic": MAGIC,
        "format_version": IR_FORMAT_VERSION,
        "header": header,
        "tracks": comp.tracks,
        "group_transforms": comp.group_transforms,
        "styles": comp.styles,
        "geoms": comp.geoms,
        "modifiers": comp.modifiers,
        "layers": comp.layers,
        "ops": comp.ops,
        "warnings": comp.warnings,
    })
    return ir


def compile_lottie_file(path: str | Path) -> LottieIR:
    return compile_lottie_json(Path(path).read_text(encoding="utf-8-sig"))


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------

def get_lottie_metadata(source: Any) -> dict:
    """Return Remotion-compatible Lottie metadata.

    `source` may be a path, JSON bytes/str, Lottie doc dict, or compiled LottieIR.
    Remotion `getLottieMetadata` fields are `width`, `height`, `fps`,
    `durationInSeconds`; we also expose `durationInFrames`, `inPoint`, `outPoint`,
    `version` and `fr_num`/`fr_den` for exact rational fps.
    """
    if isinstance(source, dict) and source.get("magic") == MAGIC and "header" in source:
        hdr = source["header"]
        w, h = hdr["w"], hdr["h"]
        fr = hdr["fr"]
        fr_num, fr_den = hdr["fr_num"], hdr["fr_den"]
        ip, op = hdr["ip"], hdr["op"]
        nm = hdr.get("nm", "")
        ver = hdr.get("lottie_v", "")
        nlayers = hdr.get("layer_count", 0)
        nassets = hdr.get("asset_count", 0)
    else:
        if isinstance(source, (str, Path)) and not str(source).strip().startswith("{"):
            doc = json.loads(Path(source).read_text(encoding="utf-8-sig"))
        elif isinstance(source, (bytes, bytearray)):
            doc = json.loads(source.decode("utf-8-sig"))
        elif isinstance(source, str):
            doc = json.loads(source)
        elif isinstance(source, dict):
            doc = source
        else:
            raise TypeError("unsupported metadata source")
        w = int(round(_f(doc.get("w", 0))))
        h = int(round(_f(doc.get("h", 0))))
        fr = _f(doc.get("fr", 30.0), 30.0)
        fr_num, fr_den = _frac_ratio(fr)
        ip = _f(doc.get("ip", 0.0))
        op = _f(doc.get("op", ip + 1.0))
        nm = str(doc.get("nm", ""))
        ver = str(doc.get("v", ""))
        nlayers = len(doc.get("layers") or [])
        nassets = len(doc.get("assets") or [])
    duration_in_frames = int(round(op - ip))
    dur_sec = (op - ip) / fr if fr > 0 else 0.0
    return {
        "width": w,
        "height": h,
        "fps": fr,
        "fr": fr,
        "fr_num": fr_num,
        "fr_den": fr_den,
        "durationInSeconds": dur_sec,
        "durationInFrames": duration_in_frames,
        "duration": dur_sec,
        "inPoint": ip,
        "outPoint": op,
        "ip": ip,
        "op": op,
        "version": ver,
        "name": nm,
        "layers": nlayers,
        "assets": nassets,
    }


# ---------------------------------------------------------------------------
# Binary LIR1 serialization
# ---------------------------------------------------------------------------

_LIR_HEADER = struct.Struct("<4sHHIIIIII dd")  # magic, ver, flags, reserved, w,h,fr_num,fr_den,nlayers, ip,op


def ir_canonical_bytes(ir: dict) -> bytes:
    payload = {k: v for k, v in ir.items() if k != "magic"}
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def ir_sha256(ir: dict) -> str:
    return hashlib.sha256(ir_canonical_bytes(ir)).hexdigest()


def serialize_ir(ir: dict) -> bytes:
    """Serialize LottieIR to the compact LIR1 binary container.

    Layout: magic "LIR1" (4) | format_version u16 | flags u16 | reserved u32 |
            w u32 h u32 fr_num u32 fr_den u32 layer_table_count u32 |
            ip f64 op f64 | payload_len u32 |
            zlib(canonical-json payload without magic)
    """
    hdr = ir["header"]
    payload = zlib.compress(ir_canonical_bytes(ir), 6)
    head = _LIR_HEADER.pack(
        b"LIR1", IR_FORMAT_VERSION, 0, 0,
        int(hdr["w"]), int(hdr["h"]), int(hdr["fr_num"]), int(hdr["fr_den"]),
        int(len(ir["layers"])), float(hdr["ip"]), float(hdr["op"]),
    )
    return head + struct.pack("<I", len(payload)) + payload


def deserialize_ir(data: bytes) -> LottieIR:
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("deserialize_ir expects bytes")
    if len(data) < _LIR_HEADER.size + 4:
        raise ValueError("LIR1 data too short")
    magic, ver, flags, _reserved, w, h, fr_num, fr_den, nlayers, ip, op = _LIR_HEADER.unpack_from(data, 0)
    if magic != b"LIR1":
        raise ValueError(f"bad LIR1 magic {magic!r}")
    if ver != IR_FORMAT_VERSION:
        raise ValueError(f"unsupported LIR1 version {ver}")
    off = _LIR_HEADER.size
    (plen,) = struct.unpack_from("<I", data, off)
    off += 4
    if off + plen > len(data):
        raise ValueError("truncated LIR1 payload")
    payload = zlib.decompress(data[off:off + plen])
    body = json.loads(payload.decode("utf-8"))
    body["magic"] = MAGIC
    # validate header consistency
    hdr = body.get("header") or {}
    if int(hdr.get("w", -1)) != w or int(hdr.get("h", -1)) != h:
        raise ValueError("LIR1 header/payload dimension mismatch")
    if int(hdr.get("fr_num", -1)) != fr_num or int(hdr.get("fr_den", -1)) != fr_den:
        raise ValueError("LIR1 header/payload fps mismatch")
    if len(body.get("layers") or []) != nlayers:
        raise ValueError("LIR1 header/payload layer count mismatch")
    return LottieIR(body)


# ---------------------------------------------------------------------------
# Geometry builders (Bodymovin shape -> control point shape dict) & flattening
# ---------------------------------------------------------------------------

def _ellipse_shape(p: list[float], s: list[float], d: int = 1) -> dict:
    p0, p1 = p[0], p[1]
    s0, s1 = s[0] * 0.5, s[1] * 0.5
    cw = d != 3
    k = KAPPA
    v = [[p0, p1 - s1], [p0 + s0 if cw else p0 - s0, p1],
         [p0, p1 + s1], [p0 - s0 if cw else p0 + s0, p1]]
    ii = [[p0 - s0 * k if cw else p0 + s0 * k, p1 - s1],
          [p0 + s0 if cw else p0 - s0, p1 - s1 * k],
          [p0 + s0 * k if cw else p0 - s0 * k, p1 + s1],
          [p0 - s0 if cw else p0 + s0, p1 + s1 * k]]
    oo = [[p0 + s0 * k if cw else p0 - s0 * k, p1 - s1],
          [p0 + s0 if cw else p0 - s0, p1 + s1 * k],
          [p0 - s0 * k if cw else p0 + s0 * k, p1 + s1],
          [p0 - s0 if cw else p0 + s0, p1 - s1 * k]]
    # store tangents relative to vertices
    vv = [[x - p0, y - p1] for x, y in v]
    i_rel = [[ii[j][0] - v[j][0], ii[j][1] - v[j][1]] for j in range(4)]
    o_rel = [[oo[j][0] - v[j][0], oo[j][1] - v[j][1]] for j in range(4)]
    # convert vertices back to absolute (shape dict convention: v absolute, i/o relative)
    return {"v": v, "i": i_rel, "o": o_rel, "c": True}


def _rect_shape(p: list[float], s: list[float], r: float, d: int = 1) -> dict:
    p0, p1 = p[0], p[1]
    v0, v1 = s[0] * 0.5, s[1] * 0.5
    round_ = min(abs(v0), abs(v1), max(0.0, _f(r)))
    if round_ <= 1e-9:
        v = [[p0 + v0, p1 - v1], [p0 + v0, p1 + v1], [p0 - v0, p1 + v1], [p0 - v0, p1 - v1]]
        # CW order like lottie-web default (d 1/2)
        shape = {"v": v, "i": [[0.0, 0.0]] * 4, "o": [[0.0, 0.0]] * 4, "c": True}
        return _reverse_shape(shape) if d == 3 else shape
    cp = round_ * (1.0 - 0.5519)
    # lottie-web convertRectToPath clockwise vertex/tangent triples
    # vertex, in(absolute), out(absolute)
    data = [
        ([p0 + v0, p1 - v1 + round_], [p0 + v0, p1 - v1 + round_], [p0 + v0, p1 - v1 + cp]),
        ([p0 + v0, p1 + v1 - round_], [p0 + v0, p1 + v1 - cp], [p0 + v0, p1 + v1 - round_]),
        ([p0 + v0 - round_, p1 + v1], [p0 + v0 - round_, p1 + v1], [p0 + v0 - cp, p1 + v1]),
        ([p0 - v0 + round_, p1 + v1], [p0 - v0 + cp, p1 + v1], [p0 - v0 + round_, p1 + v1]),
        ([p0 - v0, p1 + v1 - round_], [p0 - v0, p1 + v1 - round_], [p0 - v0, p1 + v1 - cp]),
        ([p0 - v0, p1 - v1 + round_], [p0 - v0, p1 - v1 + cp], [p0 - v0, p1 - v1 + round_]),
        ([p0 - v0 + round_, p1 - v1], [p0 - v0 + round_, p1 - v1], [p0 - v0 + cp, p1 - v1]),
        ([p0 + v0 - round_, p1 - v1], [p0 + v0 - cp, p1 - v1], [p0 + v0 - round_, p1 - v1]),
    ]
    # ensure tangents point in the drawing direction: lottie-web setTripleAt(x,y,in,out)
    v = [row[0] for row in data]
    i_abs = [row[1] for row in data]
    o_abs = [row[2] for row in data]
    # lottie-web's rect triples: for vertex 0, in is the same as vertex (corner), out is towards next vertex
    i_rel = [[i_abs[j][0] - v[j][0], i_abs[j][1] - v[j][1]] for j in range(len(v))]
    o_rel = [[o_abs[j][0] - v[j][0], o_abs[j][1] - v[j][1]] for j in range(len(v))]
    shape = {"v": v, "i": i_rel, "o": o_rel, "c": True}
    return _reverse_shape(shape) if d == 3 else shape


def _reverse_shape(shape: dict) -> dict:
    v = list(reversed(shape["v"]))
    i = list(reversed(shape["o"]))
    o = list(reversed(shape["i"]))
    return {"v": v, "i": i, "o": o, "c": shape["c"]}


def _star_shape(p: list[float], pt: float, sy: int, or_: float, os_: float,
                ir_: float, is_: float, r_deg: float, d: int = 1) -> dict:
    deg = math.radians(r_deg)
    direction = -1.0 if d == 3 else 1.0
    v: list[list[float]] = []
    i_rel: list[list[float]] = []
    o_rel: list[list[float]] = []
    if sy == 1:
        num_pts = int(math.floor(pt)) * 2
        if num_pts < 4:
            num_pts = 4
        angle = math.pi * 2.0 / num_pts
        long_flag = True
        long_rad = or_
        short_rad = ir_
        long_round = os_ * 0.01
        short_round = is_ * 0.01
        long_perim = (2.0 * math.pi * long_rad) / (num_pts * 2.0) if long_rad else 0.0
        short_perim = (2.0 * math.pi * short_rad) / (num_pts * 2.0) if short_rad else 0.0
        cur = -math.pi * 0.5 + deg
        for idx in range(num_pts):
            rad = long_rad if long_flag else short_rad
            rnd = long_round if long_flag else short_round
            perim = long_perim if long_flag else short_perim
            x = rad * math.cos(cur)
            y = rad * math.sin(cur)
            L = math.hypot(x, y)
            ox = y / L if L > 0 else 0.0
            oy = -x / L if L > 0 else 0.0
            vx, vy = x + p[0], y + p[1]
            v.append([vx, vy])
            i_rel.append([-ox * perim * rnd * direction, -oy * perim * rnd * direction])
            o_rel.append([ox * perim * rnd * direction, oy * perim * rnd * direction])
            long_flag = not long_flag
            cur += angle * direction
    else:
        num_pts = max(3, int(math.floor(pt)))
        angle = math.pi * 2.0 / num_pts
        rad = or_
        rnd = os_ * 0.01
        perim = (2.0 * math.pi * rad) / (num_pts * 4.0) if rad else 0.0
        cur = -math.pi * 0.5 + deg
        for idx in range(num_pts):
            x = rad * math.cos(cur)
            y = rad * math.sin(cur)
            L = math.hypot(x, y)
            ox = y / L if L > 0 else 0.0
            oy = -x / L if L > 0 else 0.0
            vx, vy = x + p[0], y + p[1]
            v.append([vx, vy])
            i_rel.append([-ox * perim * rnd * direction, -oy * perim * rnd * direction])
            o_rel.append([ox * perim * rnd * direction, oy * perim * rnd * direction])
            cur += angle * direction
    return {"v": v, "i": i_rel, "o": o_rel, "c": True}


def flatten_shape(shape: dict, steps: int = CUBIC_STEPS) -> dict:
    """Flatten a relative-tangent bezier shape into a polygon.

    Returns {"points": [[x,y]...], "closed": bool}.
    """
    v = shape.get("v") or []
    n = len(v)
    if n == 0:
        return {"points": [], "closed": bool(shape.get("c", False))}
    if n == 1:
        return {"points": [[v[0][0], v[0][1]]], "closed": False}
    ii = shape.get("i") or [[0.0, 0.0]] * n
    oo = shape.get("o") or [[0.0, 0.0]] * n
    closed = bool(shape.get("c", False))
    pts: list[list[float]] = [[v[0][0], v[0][1]]]
    nseg = n if closed else n - 1
    for k in range(nseg):
        k2 = (k + 1) % n
        x0, y0 = v[k]
        x1, y1 = v[k2]
        cx1, cy1 = x0 + oo[k][0], y0 + oo[k][1]
        cx2, cy2 = x1 + ii[k2][0], y1 + ii[k2][1]
        # Straight segment if handles collapse to endpoints
        if (abs(cx1 - x0) < 1e-12 and abs(cy1 - y0) < 1e-12 and
                abs(cx2 - x1) < 1e-12 and abs(cy2 - y1) < 1e-12):
            pts.append([x1, y1])
            continue
        for s in range(1, steps + 1):
            t = s / steps
            om = 1.0 - t
            bx = om * om * om * x0 + 3.0 * om * om * t * cx1 + 3.0 * om * t * t * cx2 + t * t * t * x1
            by = om * om * om * y0 + 3.0 * om * om * t * cy1 + 3.0 * om * t * t * cy2 + t * t * t * y1
            pts.append([bx, by])
    if closed and len(pts) > 1:
        # last sample equals first vertex; drop duplicate closing point for polygon representation
        if abs(pts[-1][0] - pts[0][0]) < 1e-9 and abs(pts[-1][1] - pts[0][1]) < 1e-9:
            pts.pop()
    return {"points": pts, "closed": closed}


# ---------------------------------------------------------------------------
# Polyline trim (arc-length) helpers
# ---------------------------------------------------------------------------

def _build_segs(points: list[list[float]], closed: bool):
    segs = []
    cum = 0.0
    n = len(points)
    if n < 2:
        return segs, 0.0
    cnt = n if closed else n - 1
    for i in range(cnt):
        a = points[i]
        b = points[(i + 1) % n]
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        l = math.hypot(dx, dy)
        segs.append((cum, l, a, b))
        cum += l
    return segs, cum


def _point_at_dist(segs, total: float, d: float, closed: bool) -> list[float]:
    if not segs or total <= 0.0:
        return segs[0][2][:] if segs else [0.0, 0.0]
    if closed:
        d = d % total
    if d <= 0.0:
        return segs[0][2][:]
    if d >= total:
        return segs[-1][3][:]
    for cum, l, a, b in segs:
        if d <= cum + l + 1e-15:
            if l <= 1e-15:
                return a[:]
            t = (d - cum) / l
            return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
    return segs[-1][3][:]


def _dedupe_pts(pts: list[list[float]]) -> list[list[float]]:
    out: list[list[float]] = []
    for p in pts:
        if not out or abs(p[0] - out[-1][0]) > 1e-9 or abs(p[1] - out[-1][1]) > 1e-9:
            out.append(p)
    return out


def trim_polyline(points: list[list[float]], closed: bool, a: float, b: float) -> dict | None:
    """Extract sub-polyline between arc-length positions a..b.

    For closed inputs b may exceed total length (periodic wrap).
    Returns {"points": [...], "closed": bool} or None if empty.
    """
    segs, total = _build_segs(points, closed)
    if total <= 1e-12 or len(points) < 2:
        return None
    if closed:
        if b - a >= total - 1e-9:
            return {"points": [p[:] for p in points], "closed": True}
        if b <= a:
            return None
        out = [_point_at_dist(segs, total, a, True)]
        for cum, l, pa, pb in segs:
            x = cum
            while x <= a + 1e-12:
                x += total
            while x < b - 1e-12:
                out.append(_point_at_dist(segs, total, x, True))
                x += total
        out.append(_point_at_dist(segs, total, b, True))
        out = _dedupe_pts(out)
        if len(out) < 2:
            return None
        return {"points": out, "closed": False}
    a2 = max(0.0, a)
    b2 = min(total, b)
    if b2 <= a2 + 1e-12:
        return None
    out = [_point_at_dist(segs, total, a2, False)]
    for cum, l, pa, pb in segs[1:]:
        if a2 + 1e-12 < cum < b2 - 1e-12:
            out.append(pa[:])
    out.append(_point_at_dist(segs, total, b2, False))
    out = _dedupe_pts(out)
    if len(out) < 2:
        return None
    return {"points": out, "closed": False}


def _trim_intervals(s: float, e: float) -> list[tuple[float, float]]:
    """Bodymovin trim edges in normalized length space [0,1] (e may be >1)."""
    edges: list[tuple[float, float]] = []
    if e <= 1.0:
        edges.append((s, e))
    elif s >= 1.0:
        edges.append((s - 1.0, e - 1.0))
    else:
        edges.append((s, 1.0))
        edges.append((0.0, e - 1.0))
    return edges


def _apply_trim_to_polys(polys: list[dict], s: float, e: float, m: int) -> list[dict]:
    """Apply normalized trim range [s,e] to a shape's flattened polylines."""
    if not polys:
        return []
    if abs(e - s) < 1e-12:
        return []
    if (abs(e - 1.0) < 1e-12 and abs(s) < 1e-12) or (abs(e) < 1e-12 and abs(s - 1.0) < 1e-12):
        return [dict(p) for p in polys]
    out: list[dict] = []
    if m == 2 and sum(len(p["points"]) for p in polys) > 0:
        # sequential over concatenated total length across contours
        lens = []
        for p in polys:
            _segs, L = _build_segs(p["points"], p.get("closed", False))
            lens.append(L)
        total = sum(lens)
        if total <= 1e-12:
            return []
        edges = _trim_intervals(s, e)
        added = 0.0
        for p, L in zip(polys, lens):
            if L <= 1e-12:
                added += L
                continue
            for (ea, eb) in edges:
                a_abs = ea * total
                b_abs = eb * total
                lo = max(a_abs, added)
                hi = min(b_abs, added + L)
                if hi > lo + 1e-12:
                    if p.get("closed", False):
                        # local interval may wrap around this closed contour; sample periodically
                        loc_start = lo - added
                        loc_len = hi - lo
                        if loc_len >= L - 1e-9:
                            out.append({"points": [pt[:] for pt in p["points"]], "closed": True})
                        else:
                            r = trim_polyline(p["points"], True, loc_start, loc_start + loc_len)
                            if r:
                                out.append(r)
                    else:
                        r = trim_polyline(p["points"], False, lo - added, hi - added)
                        if r:
                            out.append(r)
            added += L
        return out
    # m == 1 (default): each contour trimmed individually with same normalized range
    for p in polys:
        closed = bool(p.get("closed", False))
        _segs, L = _build_segs(p["points"], closed)
        if L <= 1e-12:
            continue
        edges = _trim_intervals(s, e)
        if closed and len(edges) == 2 and abs(edges[0][1] - 1.0) < 1e-12 and abs(edges[1][0]) < 1e-12:
            # merge wrap into one periodic arc for closed contours
            a = edges[0][0] * L
            b = L + edges[1][1] * L
            r = trim_polyline(p["points"], True, a, b)
            if r:
                out.append(r)
        else:
            for (ea, eb) in edges:
                r = trim_polyline(p["points"], closed, ea * L, eb * L)
                if r:
                    out.append(r)
    return out


# ---------------------------------------------------------------------------
# Matrix helpers (a,b,c,d,tx,ty): x' = a*x + c*y + tx; y' = b*x + d*y + ty
# ---------------------------------------------------------------------------

IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(m1: tuple, m2: tuple) -> tuple:
    """Composite: apply m1 first, then m2."""
    a1, b1, c1, d1, tx1, ty1 = m1
    a2, b2, c2, d2, tx2, ty2 = m2
    a = a2 * a1 + c2 * b1
    b = b2 * a1 + d2 * b1
    c = a2 * c1 + c2 * d1
    d = b2 * c1 + d2 * d1
    tx = a2 * tx1 + c2 * ty1 + tx2
    ty = b2 * tx1 + d2 * ty1 + ty2
    return (a, b, c, d, tx, ty)


def mat_apply(m: tuple, x: float, y: float) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def mat_apply_list(m: tuple, pts: list[list[float]]) -> list[list[float]]:
    a, b, c, d, tx, ty = m
    return [[a * p[0] + c * p[1] + tx, b * p[0] + d * p[1] + ty] for p in pts]


def _local_matrix(a_val, p_val, s_val, r_deg, sk_deg, sa_deg, split_x=None, split_y=None) -> tuple:
    ax, ay = a_val[0], a_val[1]
    if split_x is not None:
        px, py = split_x, split_y
    else:
        px, py = p_val[0], p_val[1]
    sx = s_val[0] / 100.0
    sy = s_val[1] / 100.0
    if not math.isfinite(sx):
        sx = 1.0
    if not math.isfinite(sy):
        sy = 1.0
    m = (1.0, 0.0, 0.0, 1.0, -ax, -ay)
    m = mat_mul(m, (sx, 0.0, 0.0, sy, 0.0, 0.0))
    if sk_deg != 0.0 or sa_deg != 0.0:
        sk = math.radians(-sk_deg)
        sa = math.radians(sa_deg)
        cs = math.cos(sa)
        sn = math.sin(sa)
        tn = math.tan(sk)
        r1 = (cs, sn, -sn, cs, 0.0, 0.0)
        sh = (1.0, 0.0, tn, 1.0, 0.0, 0.0)
        r2 = (cs, -sn, sn, cs, 0.0, 0.0)
        skew_m = mat_mul(mat_mul(r1, sh), r2)
        m = mat_mul(m, skew_m)
    r = math.radians(r_deg)
    cr = math.cos(r)
    sr = math.sin(r)
    m = mat_mul(m, (cr, sr, -sr, cr, 0.0, 0.0))
    m = mat_mul(m, (1.0, 0.0, 0.0, 1.0, px, py))
    return m


# ---------------------------------------------------------------------------
# Core evaluator (stateless: every call allocates fresh caches)
# ---------------------------------------------------------------------------

def _evaluate_core(ir: dict, lottie_frame: float) -> dict:
    header = ir["header"]
    tracks = ir["tracks"]
    gtrans = ir["group_transforms"]
    styles = ir["styles"]
    geoms = ir["geoms"]
    modifiers = ir["modifiers"]
    layers = ir["layers"]
    ops = ir["ops"]

    tcache: dict[tuple, list] = {}

    def track_val(tid: int, frame: float) -> list:
        key = (tid, round(frame, 6))
        v = tcache.get(key)
        if v is None:
            v = evaluate_track_value(tracks[tid], frame)
            tcache[key] = v
        return v

    def scalar_val(tid: int, frame: float) -> float:
        return track_val(tid, frame)[0]

    def comp_time(layer_idx: int, frame: float) -> float | None:
        lay = layers[layer_idx]
        ct = frame
        for pidx in lay["time_chain"]:
            P = layers[pidx]
            if not (P["ip"] <= ct < P["op"]):
                return None
            local_p = ct - P["st"]
            if P["tm_track"] >= 0:
                tv = track_val(P["tm_track"], local_p)[0]
                if abs(tv - P["op"]) < 1e-9:
                    tv = P["op"] - 1.0
                ct = tv
            else:
                sr = P["sr"] if P["sr"] else 1.0
                ct = local_p / sr
        return ct

    # --- layer matrices / opacity (parents first by depth) ---
    n_layers = len(layers)
    order = sorted(range(n_layers), key=lambda i: layers[i]["depth"])
    world: list[tuple | None] = [None] * n_layers
    local_frames: list[float | None] = [None] * n_layers
    comp_times: list[float | None] = [None] * n_layers
    layer_opac: list[float] = [0.0] * n_layers

    def eval_xform(xf: dict, lf: float):
        a_v = track_val(xf["a"], lf)
        if xf.get("p", -1) >= 0:
            p_v = track_val(xf["p"], lf)
            sx = sy = None
        else:
            p_v = [0.0, 0.0]
            sx = scalar_val(xf["px"], lf)
            sy = scalar_val(xf["py"], lf)
        s_v = track_val(xf["s"], lf)
        r_v = scalar_val(xf["r"], lf)
        sk_v = scalar_val(xf["sk"], lf)
        sa_v = scalar_val(xf["sa"], lf)
        o_v = scalar_val(xf["o"], lf)
        m = _local_matrix(a_v, p_v, s_v, r_v, sk_v, sa_v, sx, sy)
        return m, o_v / 100.0

    for i in order:
        lay = layers[i]
        ct = comp_time(i, lottie_frame)
        comp_times[i] = ct
        if ct is None:
            world[i] = None
            continue
        lf = ct - lay["st"]
        local_frames[i] = lf
        m_local, op = eval_xform(lay["xform"], lf)
        par = lay["parent"]
        if par is not None and par >= 0 and par < n_layers and world[par] is not None:
            world[i] = mat_mul(m_local, world[par])  # type: ignore[arg-type]
            # NB: After Effects / lottie-web parenting inherits transform only,
            # NOT the parent layer's opacity.
            layer_opac[i] = op
        else:
            world[i] = m_local
            layer_opac[i] = op

    # --- group transform evaluation cache ---
    gcache: dict[tuple[int, float], tuple[tuple, float]] = {}

    def group_xform(gid: int, lf: float):
        key = (gid, round(lf, 6))
        v = gcache.get(key)
        if v is None:
            v = eval_xform(gtrans[gid], lf)
            gcache[key] = v
        return v

    # --- geometry evaluation cache ---
    geom_cache: dict[tuple[int, float], dict] = {}

    def geom_base(gidx: int, lf: float) -> dict:
        key = (gidx, round(lf, 6))
        v = geom_cache.get(key)
        if v is not None:
            return v
        g = geoms[gidx]
        kind = g.get("kind")
        res: dict = {}
        if kind == "path":
            shape = track_val(g["path_track"], lf)[0]
            res = {"kind": "path", "polys": [flatten_shape(shape)]}
        elif kind == "ellipse":
            p = track_val(g["p"], lf)
            s = track_val(g["s"], lf)
            res = {"kind": "ellipse", "polys": [flatten_shape(_ellipse_shape(p, s, g.get("d", 1)))],
                   "center": [p[0], p[1]], "size": [s[0], s[1]]}
        elif kind == "rect":
            p = track_val(g["p"], lf)
            s = track_val(g["s"], lf)
            r = scalar_val(g["r"], lf)
            res = {"kind": "rect", "polys": [flatten_shape(_rect_shape(p, s, r))],
                   "center": [p[0], p[1]], "size": [s[0], s[1]], "radius": r}
        elif kind == "star":
            p = track_val(g["p"], lf)
            pt = scalar_val(g["pt"], lf)
            or_ = scalar_val(g["or"], lf)
            os_ = scalar_val(g["os"], lf)
            ir_ = scalar_val(g["ir"], lf)
            is_ = scalar_val(g["is"], lf)
            r_v = scalar_val(g["r"], lf)
            shape = _star_shape(p, pt, g.get("sy", 1), or_, os_, ir_, is_, r_v, g.get("d", 1))
            res = {"kind": "star", "polys": [flatten_shape(shape)],
                   "center": [p[0], p[1]], "points": pt, "outer": or_, "inner": ir_, "rot": r_v, "sy": g.get("sy", 1)}
        elif kind == "solid":
            w = g.get("w", 0.0)
            h = g.get("h", 0.0)
            res = {"kind": "solid", "polys": [{"points": [[0.0, 0.0], [w, 0.0], [w, h], [0.0, h]], "closed": True}],
                   "color": g.get("color", [0.0, 0.0, 0.0]), "w": w, "h": h}
        elif kind == "text":
            res = {"kind": "text", "text": g.get("text", ""), "size": g.get("size", 32.0),
                   "color": g.get("color", [0.0, 0.0, 0.0]), "polys": []}
        else:
            res = {"kind": "empty", "polys": []}
        geom_cache[key] = res
        return res

    # --- trim modifier parameter + result evaluation (shared across ops) ---
    def trim_params(mod: dict, lf: float) -> tuple[float, float, int]:
        s = scalar_val(mod["s"], lf) * 0.01
        e = scalar_val(mod["e"], lf) * 0.01
        o_raw = scalar_val(mod["o"], lf)
        o = (o_raw % 360.0) / 360.0
        if o < 0.0:
            o += 1.0
        if s > 1.0:
            s = 1.0 + o
        elif s < 0.0:
            s = 0.0 + o
        else:
            s = s + o
        if e > 1.0:
            e = 1.0 + o
        elif e < 0.0:
            e = 0.0 + o
        else:
            e = e + o
        if s > e:
            s, e = e, s
        s = round(s * 10000.0) * 0.0001
        e = round(e * 10000.0) * 0.0001
        return s, e, int(mod.get("m", 1))

    # Precompute trim results for modifiers across unique shapes (needed for m==2)
    trim_shape_cache: dict[tuple[int, int, int], list[dict]] = {}

    def trim_result_for(mod_idx: int, gidx: int, lf: float) -> list[dict]:
        key = (mod_idx, gidx, 0)
        v = trim_shape_cache.get(key)
        if v is not None:
            return v
        mod = modifiers[mod_idx]
        if mod.get("kind") != "trim":
            gb = geom_base(gidx, lf)
            v = [dict(p) for p in gb.get("polys", [])]
            trim_shape_cache[key] = v
            return v
        s, e, m = trim_params(mod, lf)
        base = geom_base(gidx, lf).get("polys", [])
        if m == 2:
            # collect unique shapes using this modifier on this layer, evaluate sequential total
            # (lazy: only current geometry's polys as a shape; multi-geometry total handled below)
            shared_key = (mod_idx,)
            shared = trim_shared.get(shared_key)
            if shared is None:
                shared = {}
                # gather unique (layer, geom) from ops referencing this modifier
                seen: set[tuple[int, int]] = set()
                ordered: list[tuple[int, int, float]] = []
                for op in ops:
                    if mod_idx in op.get("mods", []):
                        k = (op["layer"], op["geom"])
                        if k not in seen:
                            seen.add(k)
                            lf2 = local_frames[op["layer"]]
                            if lf2 is not None:
                                ordered.append((op["layer"], op["geom"], lf2))
                # compute per-shape trimmed polys sequentially over concatenated lengths
                lens = []
                shapes_polys = []
                for (l2, g2, lf2) in ordered:
                    ps = geom_base(g2, lf2).get("polys", [])
                    shapes_polys.append((g2, ps))
                    lens.append(sum(_build_segs(p["points"], p.get("closed", False))[1] for p in ps))
                total = sum(lens)
                edges = _trim_intervals(s, e) if total > 1e-12 else []
                added = 0.0
                for (g2, ps), L in zip(shapes_polys, lens):
                    out_ps: list[dict] = []
                    if L > 1e-12:
                        # sample across the shape's contours sequentially
                        for (ea, eb) in edges:
                            lo = max(ea * total, added)
                            hi = min(eb * total, added + L)
                            if hi <= lo + 1e-12:
                                continue
                            # map [lo,hi] to this shape's contours
                            loc_a = lo - added
                            loc_b = hi - added
                            # iterate contours
                            cadd = 0.0
                            for p in ps:
                                _sg, cL = _build_segs(p["points"], p.get("closed", False))
                                if cL <= 1e-12:
                                    continue
                                ca = max(loc_a, cadd)
                                cb = min(loc_b, cadd + cL)
                                if cb > ca + 1e-12:
                                    if p.get("closed", False) and (cb - ca) >= cL - 1e-9:
                                        out_ps.append({"points": [q[:] for q in p["points"]], "closed": True})
                                    elif p.get("closed", False):
                                        r = trim_polyline(p["points"], True, ca - cadd, cb - cadd)
                                        if r:
                                            out_ps.append(r)
                                    else:
                                        r = trim_polyline(p["points"], False, ca - cadd, cb - cadd)
                                        if r:
                                            out_ps.append(r)
                                cadd += cL
                    shared[g2] = out_ps
                    added += L
                trim_shared[shared_key] = shared
            v = shared.get(gidx, [])
            trim_shape_cache[key] = v
            return v
        v = _apply_trim_to_polys(base, s, e, 1)
        trim_shape_cache[key] = v
        return v

    trim_shared: dict[tuple, dict[int, list[dict]]] = {}

    # --- repeater expansion helper ---
    def repeater_copies(mod: dict, lf: float):
        copies = int(math.ceil(scalar_val(mod["c"], lf)))
        if copies < 0:
            copies = 0
        if copies > 4096:
            copies = 4096
        offset = scalar_val(mod["o"], lf)
        tr_xf = mod["tr"]
        a_v = track_val(tr_xf["a"], lf)
        p_v = track_val(tr_xf["p"], lf) if tr_xf.get("p", -1) >= 0 else [0.0, 0.0]
        s_v = track_val(tr_xf["s"], lf)
        r_v = scalar_val(tr_xf["r"], lf)
        so = scalar_val(mod["so"], lf) / 100.0
        eo = scalar_val(mod["eo"], lf) / 100.0
        ax, ay = a_v[0], a_v[1]
        out = []
        for i in range(copies):
            e = offset + i
            # cumulative rotation/scale around anchor, linear translation
            cs = math.cos(math.radians(r_v * e))
            sn = math.sin(math.radians(r_v * e))
            sx = (s_v[0] / 100.0) ** e if s_v[0] / 100.0 > 0 else 0.0
            sy = (s_v[1] / 100.0) ** e if s_v[1] / 100.0 > 0 else 0.0
            # R around anchor: T(-a) R T(a)
            m = (1.0, 0.0, 0.0, 1.0, -ax, -ay)
            m = mat_mul(m, (cs, sn, -sn, cs, 0.0, 0.0))
            m = mat_mul(m, (1.0, 0.0, 0.0, 1.0, ax, ay))
            # S around anchor
            m = mat_mul(m, (1.0, 0.0, 0.0, 1.0, -ax, -ay))
            m = mat_mul(m, (sx, 0.0, 0.0, sy, 0.0, 0.0))
            m = mat_mul(m, (1.0, 0.0, 0.0, 1.0, ax, ay))
            # P translate
            m = mat_mul(m, (1.0, 0.0, 0.0, 1.0, p_v[0] * e, p_v[1] * e))
            if copies > 1:
                frac = i / (copies - 1.0)
            else:
                frac = 0.0
            op = so + (eo - so) * frac
            out.append((m, op))
        return out

    # --- DrawList emission helpers (gradient stops / rscene metadata) ---
    def split_gradient(flat, pcount):
        vals = list(flat or [])
        p = int(pcount) if pcount else 0
        if p <= 0:
            p = max(1, len(vals) // 4)
        p_eff = min(p, len(vals) // 4)
        colors = []
        for i in range(p_eff):
            pos = vals[4 * i]
            r = vals[4 * i + 1]
            g = vals[4 * i + 2]
            b = vals[4 * i + 3]
            if max(abs(r), abs(g), abs(b)) > 1.5:
                r /= 255.0
                g /= 255.0
                b /= 255.0
            colors.append((_clamp01(pos), _clamp01(r), _clamp01(g), _clamp01(b)))
        if not colors:
            colors = [(0.0, 1.0, 1.0, 1.0)]
        colors.sort(key=lambda s: s[0])
        rest = vals[4 * p:] if len(vals) > 4 * p else []
        astops = []
        for i in range(len(rest) // 2):
            astops.append((_clamp01(rest[2 * i]), _clamp01(rest[2 * i + 1])))
        astops.sort(key=lambda s: s[0])
        return colors, astops

    def shape_meta(gkind, gb, m_eff, scale_avg, polys):
        meta: dict = {"kind": "path"}
        if gkind == "ellipse" and "center" in gb:
            ecx, ecy = mat_apply(m_eff, gb["center"][0], gb["center"][1])
            meta = {"kind": "ellipse", "cx": _q(ecx), "cy": _q(ecy),
                    "rx": _q(abs(gb["size"][0]) * 0.5 * scale_avg),
                    "ry": _q(abs(gb["size"][1]) * 0.5 * scale_avg)}
        elif gkind in ("rect", "solid"):
            base_pts = polys[0].get("points") if polys else []
            if base_pts:
                tp = mat_apply_list(m_eff, base_pts)
                xs = [q[0] for q in tp]
                ys = [q[1] for q in tp]
                meta = {"kind": "rect", "x": _q(min(xs)), "y": _q(min(ys)),
                        "w": _q(max(xs) - min(xs)), "h": _q(max(ys) - min(ys)),
                        "rad": _q(_f(gb.get("radius", 0.0)) * scale_avg)}
        elif gkind == "star" and "center" in gb:
            scx, scy = mat_apply(m_eff, gb["center"][0], gb["center"][1])
            srot = gb.get("rot", 0.0) + math.degrees(math.atan2(m_eff[1], m_eff[0]))
            meta = {"kind": "star", "cx": _q(scx), "cy": _q(scy),
                    "outer": _q(abs(gb.get("outer", 0.0)) * scale_avg),
                    "inner": _q(abs(gb.get("inner", 0.0)) * scale_avg),
                    "pts": int(round(gb.get("points", 5.0))),
                    "rot": _q(srot),
                    "sy": gb.get("sy", 1)}
        return meta

    def emit_op(op):
        """Evaluate one draw op record into zero or more DrawList items."""
        out: list[dict] = []
        lidx = op["layer"]
        if lidx < 0 or lidx >= n_layers:
            return out
        wm = world[lidx]
        ct = comp_times[lidx]
        lf = local_frames[lidx]
        if wm is None or ct is None or lf is None:
            return out
        lay = layers[lidx]
        if not (lay["ip"] <= ct < lay["op"]):
            return out
        gidx = op["geom"]
        if gidx < 0:
            return out
        gb = geom_base(gidx, lf)
        gkind = gb.get("kind")
        if gkind == "empty":
            return out
        base_opacity = layer_opac[lidx]

        # group transform chain (outer -> inner xforms list, applied inner-first)
        gop = 1.0
        m_groups = IDENT
        for gid in reversed(op.get("xforms", [])):
            gm, go = group_xform(gid, lf)
            m_groups = mat_mul(m_groups, gm)
            gop *= go
        m_total = mat_mul(m_groups, wm)
        det = abs(m_total[0] * m_total[3] - m_total[1] * m_total[2])
        scale_avg = math.sqrt(det) if det > 0 else 0.0

        # text items
        if gkind == "text":
            st_op = base_opacity * gop
            if st_op <= 0.0:
                return out
            alpha = _clamp01(st_op)
            tx, ty = mat_apply(m_total, 0.0, 0.0)
            rot = math.degrees(math.atan2(m_total[1], m_total[0]))
            col = gb.get("color", [0.0, 0.0, 0.0])
            out.append({
                "type": "text",
                "text": gb.get("text", ""),
                "x": _q(tx), "y": _q(ty),
                "size": _q(gb.get("size", 32.0) * (scale_avg if scale_avg > 0 else 1.0)),
                "color": [_q(col[0]), _q(col[1]), _q(col[2])],
                "alpha": _q(_clamp01(alpha)),
                "rotation": _q(rot),
                "src_kind": "text",
            })
            return out

        sidx = op.get("style", -1)
        if sidx < 0:
            return out
        st = styles[sidx]
        kind = st["kind"]
        is_gradient = kind in ("gradient_fill", "gradient_stroke")
        is_fill_kind = kind in ("fill", "gradient_fill")
        is_stroke_kind = kind in ("stroke", "gradient_stroke")
        cr = cg = cb = 0.0
        grad_type = 1
        grad_s = [0.0, 0.0]
        grad_e = [0.0, 0.0]
        gcolors: list = []
        gastops: list = []
        if is_gradient:
            style_o = scalar_val(st["opacity_track"], lf) / 100.0
            alpha = _clamp01(base_opacity * gop * style_o)
            if alpha <= 0.0:
                return out
            grad_type = int(st.get("grad_type", 1))
            grad_s = track_val(st["s"], lf)
            grad_e = track_val(st["e"], lf)
            flat_stops = track_val(st["grad_track"], lf)
            gcolors, gastops = split_gradient(flat_stops, st.get("stop_count", 1))
        else:
            color = track_val(st["color_track"], lf)
            style_o = scalar_val(st["opacity_track"], lf) / 100.0
            alpha = _clamp01(base_opacity * gop * style_o * (color[3] if len(color) > 3 else 1.0))
            if alpha <= 0.0:
                return out
            cr, cg, cb = color[0], color[1], color[2]
            if gkind == "solid":
                scol = gb.get("color", [cr, cg, cb])
                cr, cg, cb = scol[0], scol[1], scol[2]
        width = 0.0
        if is_stroke_kind:
            width = scalar_val(st["width_track"], lf) * (scale_avg if scale_avg > 0 else 1.0)
            if width <= 1e-6:
                return out

        polys = gb.get("polys", [])
        if not polys:
            return out

        # modifiers in order
        mods = op.get("mods", [])
        repeater_list = []
        for midx in mods:
            if midx < 0 or midx >= len(modifiers):
                continue
            mod = modifiers[midx]
            mkind = mod.get("kind")
            if mkind == "trim":
                polys = trim_result_for(midx, gidx, lf)
            elif mkind == "repeater":
                repeater_list.append(mod)
        if not polys:
            return out

        # repeater copies in local shape space
        copies: list[tuple[tuple, float]] = [(IDENT, 1.0)]
        for mod in repeater_list:
            rc = repeater_copies(mod, lf)
            new_copies: list[tuple[tuple, float]] = []
            for (cm, co) in copies:
                for (rm, ro) in rc:
                    new_copies.append((mat_mul(cm, rm), co * ro))
            copies = new_copies
        if not copies:
            return out

        for (cm, co) in copies:
            cop_alpha = alpha * co
            if cop_alpha <= 0.0:
                continue
            m_eff = mat_mul(cm, m_total)
            if is_fill_kind:
                contours: list[list[list[float]]] = []
                for p in polys:
                    pts = p.get("points") or []
                    if len(pts) < 3:
                        continue
                    tp = mat_apply_list(m_eff, pts)
                    if tp:
                        contours.append([[_q(x), _q(y)] for x, y in tp])
                if not contours:
                    continue
                meta = shape_meta(gkind, gb, m_eff, scale_avg, polys)
                if is_gradient:
                    stx, sty = mat_apply(m_eff, grad_s[0], grad_s[1])
                    etx, ety = mat_apply(m_eff, grad_e[0], grad_e[1])
                    out.append({
                        "type": "gradient_fill",
                        "contours": contours,
                        "grad_type": grad_type,
                        "start": [_q(stx), _q(sty)],
                        "end": [_q(etx), _q(ety)],
                        "stops": [[_q(p0), _q(r), _q(g), _q(b)] for (p0, r, g, b) in gcolors],
                        "alpha_stops": [[_q(p0), _q(a)] for (p0, a) in gastops],
                        "alpha": _q(_clamp01(cop_alpha)),
                        "evenodd": st.get("rule", 1) == 2,
                        "src_kind": gkind,
                        "rscene": meta,
                    })
                else:
                    out.append({
                        "type": "fill",
                        "contours": contours,
                        "color": [_q(cr), _q(cg), _q(cb)],
                        "alpha": _q(_clamp01(cop_alpha)),
                        "evenodd": st.get("rule", 1) == 2,
                        "src_kind": gkind,
                        "rscene": meta,
                    })
            else:
                paths: list[dict] = []
                for p in polys:
                    pts = p.get("points") or []
                    if len(pts) < 2:
                        continue
                    tp = mat_apply_list(m_eff, pts)
                    if not tp:
                        continue
                    paths.append({
                        "points": [[_q(x), _q(y)] for x, y in tp],
                        "closed": bool(p.get("closed", False)),
                    })
                if not paths:
                    continue
                if is_gradient:
                    stx, sty = mat_apply(m_eff, grad_s[0], grad_s[1])
                    etx, ety = mat_apply(m_eff, grad_e[0], grad_e[1])
                    out.append({
                        "type": "gradient_stroke",
                        "paths": paths,
                        "grad_type": grad_type,
                        "start": [_q(stx), _q(sty)],
                        "end": [_q(etx), _q(ety)],
                        "stops": [[_q(p0), _q(r), _q(g), _q(b)] for (p0, r, g, b) in gcolors],
                        "alpha_stops": [[_q(p0), _q(a)] for (p0, a) in gastops],
                        "alpha": _q(_clamp01(cop_alpha)),
                        "width": _q(width),
                        "cap": int(st.get("lc", 1)),
                        "join": int(st.get("lj", 1)),
                        "miter": _q(st.get("ml", 4.0)),
                        "src_kind": gkind,
                    })
                else:
                    out.append({
                        "type": "stroke",
                        "paths": paths,
                        "color": [_q(cr), _q(cg), _q(cb)],
                        "alpha": _q(_clamp01(cop_alpha)),
                        "width": _q(width),
                        "cap": int(st.get("lc", 1)),
                        "join": int(st.get("lj", 1)),
                        "miter": _q(st.get("ml", 4.0)),
                        "src_kind": gkind,
                    })
        return out

    # --- main draw op emission (with Bodymovin track mattes) ---
    def collect_tree_ops(root_idx: int) -> list[int]:
        """Global op indices for a layer and all flattened precomp descendants (z-order)."""
        idxs: list[int] = []
        stack = [root_idx]
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur < 0 or cur >= n_layers or cur in seen:
                continue
            seen.add(cur)
            idxs.extend(layers[cur].get("ops", []) or [])
            for ch in layers[cur].get("children", []) or []:
                stack.append(ch)
        idxs.sort()
        return idxs

    items: list[dict] = []
    matte_done: set[int] = set()
    for op in ops:
        lidx = op["layer"]
        if lidx < 0 or lidx >= n_layers:
            continue
        lay = layers[lidx]
        if lay.get("matte_only"):
            continue  # td:1 layers / matte sources are consumed by their target only
        root = lay.get("matte_target_root", -1)
        if root is None:
            root = -1
        if 0 <= root < n_layers:
            if root in matte_done:
                continue
            matte_done.add(root)
            rlay = layers[root]
            target_items: list[dict] = []
            for oi in collect_tree_ops(root):
                target_items.extend(emit_op(ops[oi]))
            if not target_items:
                continue
            msrc = rlay.get("matte_source", -1)
            matte_items: list[dict] = []
            if isinstance(msrc, int) and 0 <= msrc < n_layers:
                for oi in collect_tree_ops(msrc):
                    matte_items.extend(emit_op(ops[oi]))
            items.append({
                "type": "matte",
                "mode": int(rlay.get("tt", 1) or 1),
                "layer": root,
                "target_items": target_items,
                "matte_items": matte_items,
                "src_kind": "matte",
            })
            continue
        items.extend(emit_op(op))

    return {
        "type": "DrawList",
        "width": header["w"],
        "height": header["h"],
        "fps": header["fr"],
        "ip": header["ip"],
        "op": header["op"],
        "local_frame": lottie_frame,
        "local_frame_q16": int(round(lottie_frame * FRAME_Q16)),
        "items": items,
    }


def evaluate_frame(ir: dict, frame_q16: int,
                   playback_rate_q16: int = 65536,
                   frame_offset_q16: int = 0,
                   loop_behavior: str = "none") -> dict:
    """Evaluate LottieIR at `frame_q16` (16.16 fixed-point timeline frame).

    Timeline frame 0 maps to the animation in-point `ip`.  The raw Lottie frame
    is computed as:
        local = ip + (frame_q16 * playback_rate_q16 / 65536^2) + frame_offset_q16/65536
    `loop_behavior`:
        "none"       : no out-of-range mapping (raw layer ip/op gates apply)
        "loop"       : wrap relative time into [ip, op)
        "hold_last"  : clamp relative time into [ip, op - 1/65536] (hold first/last frame)
        "hold_first" : freeze at frame ip
    Pure function: no mutation of `ir`, deterministic and order-independent.
    """
    hdr = ir["header"]
    ip = float(hdr["ip"])
    op = float(hdr["op"])
    rate = playback_rate_q16 / FRAME_Q16
    local = ip + (frame_q16 / FRAME_Q16) * rate + (frame_offset_q16 / FRAME_Q16)
    span = op - ip
    if loop_behavior == "loop" and span > 0.0:
        u = (local - ip) % span
        local = ip + u
    elif loop_behavior == "hold_last" and span > 0.0:
        u = local - ip
        if u < 0.0:
            u = 0.0
        elif u >= span:
            u = max(span - 1.0 / FRAME_Q16, 0.0)
        local = ip + u
    elif loop_behavior == "hold_first":
        local = ip
    out = _evaluate_core(ir, local)
    out["frame_q16"] = int(frame_q16)
    out["loop_behavior"] = loop_behavior
    return out


# ---------------------------------------------------------------------------
# DrawList helpers used by player/export
# ---------------------------------------------------------------------------

def drawlist_sha256(drawlist: dict) -> str:
    s = json.dumps({k: v for k, v in drawlist.items() if k != "frame_q16"},
                   sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(s).hexdigest()
