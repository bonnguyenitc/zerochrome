#!/usr/bin/env python3
"""Worker HOST-LOTTIE verification suite (runs on devbox).

Covers:
  1. real public Lottie fixtures (8 downloaded Bodymovin JSONs) + synthetic edge cases
  2. metadata + LIR1 binary round-trip SHA-256 equality
  3. stateless frame_q16 determinism (out-of-order vs sorted DrawList + pixel SHA)
  4. synthetic semantics: cubic temporal easing, rotation/scale/anchor/group transform,
     bezier path + animated color/opacity, trim path growth, repeater/precomp/solid/parent,
     text layer, star/split-position/hold-keyframe
  5. real Lottie non-blank / motion / exact canvas size
  6. video render (ffmpeg pipe) -> ffprobe frame count + dims + decoded middle frame
  7. .rscene bridge -> native build/remotion-rattle ELF render
  8. Rive .riv container parse (real vehicles.riv) + malformed input error handling

Run:  python3 tools/lottie/test_lottie_p3.py
Outputs: /tmp/p1_lottie_test_out/ (PNGs, MP4, raw bridge outputs)
"""
from __future__ import annotations

import ctypes
import glob
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import lottie_ir as L          # noqa: E402
import player as P             # noqa: E402
import rive_ir as R            # noqa: E402

REAL_DIR = HERE / "fixtures" / "real"
SYN_DIR = HERE / "fixtures" / "synthetic"
RIVE_FILE = HERE / "fixtures" / "rive" / "vehicles.riv"
OUT_DIR = Path("/tmp/p1_lottie_test_out")
NATIVE_BIN = "/home/antigravity/remotion-rattle/build/remotion-rattle"

# Expected metadata for the downloaded public Lottie samples.
REAL_EXPECT = {
    "9squares_AlBoardman.json": {"w": 180, "h": 180, "fr": 30, "ip": 0, "op": 176},
    "AndroidWave.json": {"w": 400, "h": 400, "fr": 60, "ip": 0, "op": 123},
    "Boat_Loader.json": {"w": 1334, "h": 1600, "fr": 60, "ip": 0, "op": 888},
    "HamburgerArrow.json": {"w": 400, "h": 300, "fr": 30, "ip": 0, "op": 180},
    "LottieLogo1.json": {"w": 375, "h": 667, "fr": 30, "ip": 0, "op": 179},
    "PinJump.json": {"w": 150, "h": 150, "fr": 30, "ip": 0, "op": 93},
    "Watermelon.json": {"w": 100, "h": 100, "fr": 60, "ip": 0, "op": 563},
    "data.json": {"w": 1820, "h": 275, "fr": 30, "ip": 0, "op": 103},
}

# Frames chosen (after scanning) with >~2% non-background content and distinct pixels.
REAL_FRAMES = {
    "9squares_AlBoardman.json": [17, 44, 123],
    "AndroidWave.json": [12, 49, 110],
    "Boat_Loader.json": [88, 177, 266],
    "HamburgerArrow.json": [18, 125, 135],
    "LottieLogo1.json": [89, 107, 134],
    "PinJump.json": [18, 37, 69],
    "Watermelon.json": [56, 140, 337],
    "data.json": [20, 51, 82],
}

SAMPLE_FRAMES = {
    "9squares_AlBoardman.json": 105,
    "AndroidWave.json": 49,
    "Boat_Loader.json": 266,
    "HamburgerArrow.json": 18,
    "LottieLogo1.json": 134,
    "PinJump.json": 69,
    "Watermelon.json": 140,
    "data.json": 82,
}

FAILS: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILS.append(msg)
        print(f"  FAIL: {msg}")


def approx(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol


# ---------------------------------------------------------------------------
# Independent reference math (NOT importing lottie_ir's easing/matrix code)
# ---------------------------------------------------------------------------

def ref_bezier_ease(t: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """Independent Newton-Raphson + bisection solver for cubic-bezier y(t)."""
    def bx(u):
        om = 1.0 - u
        return 3 * om * om * u * x1 + 3 * om * u * u * x2 + u ** 3

    def dbx(u):
        om = 1.0 - u
        return 3 * om * om * x1 + 6 * om * u * (x2 - x1) + 3 * u * u * (1 - x2)

    def by(u):
        om = 1.0 - u
        return 3 * om * om * u * y1 + 3 * om * u * u * y2 + u ** 3

    lo, hi = 0.0, 1.0
    u = t
    for _ in range(12):
        x = bx(u) - t
        if abs(x) < 1e-12:
            return by(u)
        if x < 0:
            lo = u
        else:
            hi = u
        d = dbx(u)
        un = u - x / d if abs(d) > 1e-9 else (lo + hi) / 2
        u = un if lo < un < hi else (lo + hi) / 2
    return by((lo + hi) / 2)


def ref_matrix_apply(ops, x, y):
    """Apply a list of ('T',tx,ty) / ('R',deg) / ('S',sx,sy) in order (y-down clockwise R)."""
    for op in ops:
        if op[0] == "T":
            x, y = x + op[1], y + op[2]
        elif op[0] == "R":
            a = math.radians(op[1])
            c, s = math.cos(a), math.sin(a)
            x, y = x * c - y * s, x * s + y * c
        elif op[0] == "S":
            x, y = x * op[1], y * op[2]
    return x, y


def contour_bbox(it):
    xs = [p[0] for c in it["contours"] for p in c]
    ys = [p[1] for c in it["contours"] for p in c]
    return min(xs), min(ys), max(xs), max(ys)


def count_lit(rgba: bytes, threshold: int = 20) -> int:
    return sum(1 for i in range(3, len(rgba), 4) if rgba[i] > threshold)


def px_rgba(rgba: bytes, w: int, x: int, y: int) -> tuple[int, int, int, int]:
    i = (y * w + x) * 4
    return rgba[i], rgba[i + 1], rgba[i + 2], rgba[i + 3]


def blit_rgba(dst: bytearray, dw: int, dx: int, dy: int, src: bytes, sw: int, sh: int) -> None:
    for y in range(sh):
        so = y * sw * 4
        do = ((dy + y) * dw + dx) * 4
        dst[do:do + sw * 4] = src[so:so + sw * 4]


# --- synthetic Bodymovin document builders (mattes / gradients) ------------

def _m_st(v):
    return {"a": 0, "k": v}


def _m_lin_keys(keys):
    """keys: [(t, value_list), ...]; linear easing between keys (last has no tangent)."""
    out = []
    for i, (t, s) in enumerate(keys):
        kf = {"t": t, "s": s}
        if i < len(keys) - 1:
            kf["o"] = {"x": [0.5], "y": [0.5]}
            kf["i"] = {"x": [0.5], "y": [0.5]}
        out.append(kf)
    return {"a": 1, "k": out}


def _m_tr(p=(0, 0), a=(0, 0), s=(100, 100), r=0, o=100):
    return {"ty": "tr", "p": p if isinstance(p, dict) else _m_st(list(p)),
            "a": _m_st(list(a)), "s": _m_st(list(s)),
            "r": r if isinstance(r, dict) else _m_st(r),
            "o": o if isinstance(o, dict) else _m_st(o),
            "sk": _m_st(0), "sa": _m_st(0)}


def _m_shape_layer(ind, shapes, ks, ip=0, op=10, extra=None):
    d = {"ddd": 0, "ind": ind, "ty": 4, "nm": f"shape{ind}", "sr": 1, "ks": ks,
         "ao": 0, "shapes": shapes, "ip": ip, "op": op, "st": 0, "bm": 0}
    if extra:
        d.update(extra)
    return d


def _matte_doc(mode=1, matte_color=(1.0, 1.0, 1.0), matte_rect=False,
               animated_matte=False, op=10, precomp_source=False):
    """Bodymovin track matte pair: layers[0] = source (td:1) ABOVE layers[1] = target (tt:mode)."""
    if precomp_source:
        mks = {"o": _m_st(100), "r": _m_st(0), "p": _m_st([0, 0]),
               "a": _m_st([0, 0]), "s": _m_st([100, 100])}
        msh = [{"ty": "gr", "it": [
            {"ty": "el", "p": _m_st([0, 0]), "s": _m_st([120, 120]), "d": 1},
            {"ty": "fl", "c": _m_st(list(matte_color)), "o": _m_st(100), "r": 1},
            _m_tr()]}]
        child = _m_shape_layer(1, msh, mks, op=op)
        asset = {"id": "comp_matte", "layers": [child]}
        mks2 = {"o": _m_st(100), "r": _m_st(0), "p": _m_st([100, 100]),
                "a": _m_st([0, 0]), "s": _m_st([100, 100])}
        ml = {"ddd": 0, "ind": 1, "ty": 0, "nm": "matte_precomp", "refId": "comp_matte",
              "sr": 1, "ks": mks2, "ao": 0, "w": 200, "h": 200,
              "ip": 0, "op": op, "st": 0, "bm": 0, "td": 1}
        assets = [asset]
    else:
        if animated_matte:
            m_p = _m_lin_keys([(0, [60, 100]), (10, [140, 100])])
            mks = {"o": _m_st(100), "r": _m_st(0), "p": m_p,
                   "a": _m_st([0, 0]), "s": _m_st([100, 100])}
        else:
            mks = {"o": _m_st(100), "r": _m_st(0), "p": _m_st([100, 100]),
                   "a": _m_st([0, 0]), "s": _m_st([100, 100])}
        if matte_rect:
            mshape = {"ty": "rc", "p": _m_st([0, 0]), "s": _m_st([200, 200]), "r": _m_st(0), "d": 1}
        else:
            mshape = {"ty": "el", "p": _m_st([0, 0]), "s": _m_st([120, 120]), "d": 1}
        msh = [{"ty": "gr", "it": [
            mshape,
            {"ty": "fl", "c": _m_st(list(matte_color)), "o": _m_st(100), "r": 1},
            _m_tr()]}]
        ml = _m_shape_layer(1, msh, mks, op=op, extra={"td": 1, "nm": "matte_source"})
        assets = []
    tks = {"o": _m_st(100), "r": _m_st(0), "p": _m_st([100, 100]),
           "a": _m_st([0, 0]), "s": _m_st([100, 100])}
    tsh = [{"ty": "gr", "it": [
        {"ty": "rc", "p": _m_st([0, 0]), "s": _m_st([240, 240]), "r": _m_st(0), "d": 1},
        {"ty": "fl", "c": _m_st([1, 0, 0]), "o": _m_st(100), "r": 1},
        _m_tr()]}]
    tl = _m_shape_layer(2, tsh, tks, op=op, extra={"tt": mode, "nm": "matte_target"})
    return {"v": "5.7.4", "fr": 30, "ip": 0, "op": op, "w": 200, "h": 200,
            "nm": "matte_test", "assets": assets, "layers": [ml, tl]}


def _gradient_doc(gtype=1, color_stops=((0.0, 1.0, 0.0, 0.0), (1.0, 0.0, 0.0, 1.0)),
                  alpha_stops=None, group_rot=False, shape="rc", is_stroke=False,
                  animate_s=False, op=10, canvas=(200, 200)):
    flat: list[float] = []
    for s in color_stops:
        flat.extend([s[0], s[1], s[2], s[3]])
    if alpha_stops:
        for a in alpha_stops:
            flat.extend([a[0], a[1]])
    if group_rot:
        gtr = {"ty": "tr", "p": _m_st([100, 100]), "a": _m_st([0, 0]), "s": _m_st([100, 100]),
               "r": _m_st(90), "o": _m_st(100), "sk": _m_st(0), "sa": _m_st(0)}
        s_prop = _m_st([-100, 0])
        e_prop = _m_st([100, 0])
        rect_p, rect_s = [0, 0], [200, 100]
    elif gtype == 2:
        gtr = _m_tr()
        s_prop = _m_st([100, 100])
        e_prop = _m_st([180, 100])
        rect_p, rect_s = [100, 100], [200, 200]
    else:
        gtr = _m_tr()
        s_prop = _m_lin_keys([(0, [0, 100]), (10, [100, 100])]) if animate_s else _m_st([0, 100])
        e_prop = _m_st([200, 100])
        rect_p, rect_s = [100, 100], [200, 200]
    gdict = {"p": len(color_stops), "k": {"a": 0, "k": flat}}
    if is_stroke:
        gitem = {"ty": "gs", "nm": "GStroke", "t": gtype, "s": s_prop, "e": e_prop,
                 "g": gdict, "o": _m_st(100), "w": _m_st(12), "lc": 2, "lj": 2, "ml": 4, "bm": 0}
        if shape == "sh":
            sh = {"ty": "sh", "ks": _m_st({"i": [[0, 0], [0, 0]], "o": [[0, 0], [0, 0]],
                                           "v": [[20, 100], [180, 100]], "c": False})}
        else:
            sh = {"ty": "el", "p": _m_st([100, 100]), "s": _m_st([140, 140]), "d": 1}
    else:
        gitem = {"ty": "gf", "nm": "GFill", "t": gtype, "s": s_prop, "e": e_prop,
                 "g": gdict, "o": _m_st(100), "r": 1, "bm": 0}
        if shape == "sh":
            sh = {"ty": "sh", "ks": _m_st({
                "i": [[-20, 15], [-25, -20], [25, -10], [-15, 20]],
                "o": [[20, -15], [25, 20], [-25, 10], [15, -20]],
                "v": [[100, 30], [170, 100], [100, 170], [30, 100]], "c": True})}
        else:
            sh = {"ty": "rc", "p": _m_st(rect_p), "s": _m_st(rect_s), "r": _m_st(0), "d": 1}
    grp = {"ty": "gr", "it": [sh, gitem, gtr]}
    lks = {"o": _m_st(100), "r": _m_st(0), "p": _m_st([0, 0]),
           "a": _m_st([0, 0]), "s": _m_st([100, 100])}
    layer = _m_shape_layer(1, [grp], lks, op=op)
    return {"v": "5.7.4", "fr": 30, "ip": 0, "op": op,
            "w": canvas[0], "h": canvas[1], "nm": "gradient_test",
            "assets": [], "layers": [layer]}


def count_nonbg(rgba: bytes, w: int, h: int, stride: int = 2) -> tuple[int, int]:
    """Count pixels differing from top-left pixel (or nonzero alpha if transparent)."""
    r0, g0, b0, a0 = rgba[0], rgba[1], rgba[2], rgba[3]
    diff = 0
    total = 0
    for y in range(0, h, stride):
        base = y * w * 4
        for x in range(0, w, stride):
            i = base + x * 4
            a = rgba[i + 3]
            total += 1
            if a > 10:
                if a0 <= 10 and a0 == 0 and x == 0 and y == 0:
                    pass
                if (x == 0 and y == 0):
                    continue
                if abs(rgba[i] - r0) > 18 or abs(rgba[i + 1] - g0) > 18 or abs(rgba[i + 2] - b0) > 18:
                    diff += 1
    # top-left corner when transparent: alpha-based content counts
    if a0 <= 10:
        diff = 0
        total = 0
        for y in range(0, h, stride):
            base = y * w * 4
            for x in range(0, w, stride):
                i = base + x * 4
                total += 1
                if rgba[i + 3] > 10:
                    diff += 1
    return diff, max(total, 1)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def section_fixtures() -> list[Path]:
    print("[1] fixtures: real public Lottie JSONs + synthetic edge cases")
    reals = sorted(REAL_DIR.glob("*.json"))
    check(len(reals) >= 3, f"need >=3 real Lottie JSONs, found {len(reals)}")
    for p in reals:
        doc = json.loads(p.read_text(encoding="utf-8"))
        check("v" in doc and "layers" in doc, f"{p.name} missing v/layers")
        check(p.name in REAL_EXPECT, f"unexpected real fixture {p.name}")
    syn = sorted(SYN_DIR.glob("*.json"))
    check(len(syn) >= 4, f"need >=4 synthetic fixtures, found {len(syn)}")
    print(f"    real={len(reals)} synthetic={len(syn)}")
    return reals


def section_metadata_and_ir(reals: list[Path]) -> dict[str, dict]:
    print("[2] metadata + LIR1 binary round-trip + compile input modes")
    irs: dict[str, dict] = {}
    for p in reals:
        ir = L.compile_lottie_file(p)
        irs[p.name] = ir
        meta = L.get_lottie_metadata(p)
        exp = REAL_EXPECT[p.name]
        check(meta["width"] == exp["w"], f"{p.name} meta width {meta['width']} != {exp['w']}")
        check(meta["height"] == exp["h"], f"{p.name} meta height {meta['height']} != {exp['h']}")
        check(abs(meta["fps"] - exp["fr"]) < 1e-9, f"{p.name} meta fps {meta['fps']} != {exp['fr']}")
        want_dur = (exp["op"] - exp["ip"]) / exp["fr"]
        check(abs(meta["durationInSeconds"] - want_dur) < 1e-9,
              f"{p.name} durationInSeconds {meta['durationInSeconds']} != {want_dur}")
        check(meta["durationInFrames"] == round(exp["op"] - exp["ip"]),
              f"{p.name} durationInFrames {meta['durationInFrames']}")
        check(meta["inPoint"] == exp["ip"] and meta["outPoint"] == exp["op"],
              f"{p.name} ip/op meta")
        check("version" in meta and meta["version"] != "", f"{p.name} version missing")
        # compile via dict / bytes / json string yields identical IR hash
        raw = p.read_bytes()
        h_path = L.ir_sha256(ir)
        h_bytes = L.ir_sha256(L.compile_lottie_json(raw))
        h_str = L.ir_sha256(L.compile_lottie_json(p.read_text(encoding="utf-8")))
        h_dict = L.ir_sha256(L.compile_lottie_json(json.loads(raw.decode("utf-8"))))
        check(h_path == h_bytes == h_str == h_dict, f"{p.name} compile input-mode mismatch")
        # LIR1 binary round trip
        blob = L.serialize_ir(ir)
        check(blob[:4] == b"LIR1", f"{p.name} LIR1 magic")
        ir2 = L.deserialize_ir(blob)
        check(L.ir_sha256(ir) == L.ir_sha256(ir2), f"{p.name} IR round-trip hash mismatch")
        check(L.serialize_ir(ir2) == blob, f"{p.name} LIR1 serialization not stable")
        check(L.get_lottie_metadata(ir)["width"] == exp["w"], f"{p.name} metadata from IR")
        # metadata from compiled IR equals metadata from path (core fields)
        m2 = L.get_lottie_metadata(ir)
        check(m2["durationInFrames"] == meta["durationInFrames"], f"{p.name} meta ir mismatch")
        print(f"    {p.name}: {meta['width']}x{meta['height']} fps={meta['fps']} "
              f"durationFrames={meta['durationInFrames']} durationSec={meta['durationInSeconds']:.4f} "
              f"LIR1={len(blob)}B flat_layers={ir['header']['comp_layer_count']} ops={len(ir['ops'])}")
    return irs


def section_determinism(irs: dict[str, dict], reals: list[Path]) -> None:
    print("[3] stateless frame_q16 determinism (out-of-order vs sorted)")
    for p in reals:
        ir = irs[p.name]
        frames = [10, 0, 5, 3, 20, 1]
        sha_list = [L.drawlist_sha256(L.evaluate_frame(ir, f * 65536)) for f in frames]
        sorted_frames = sorted(frames)
        sha_sorted = [L.drawlist_sha256(L.evaluate_frame(ir, f * 65536)) for f in sorted_frames]
        m_sorted = dict(zip(sorted_frames, sha_sorted))
        check(all(sha_list[i] == m_sorted[frames[i]] for i in range(len(frames))),
              f"{p.name} DrawList differs out-of-order")
        # pixel level determinism
        px_in_order = []
        for f in frames:
            dl = L.evaluate_frame(ir, f * 65536)
            px_in_order.append(sha(P.render_drawlist_rgba(dl, background=None)))
        px_b = []
        for f in sorted_frames:
            dl = L.evaluate_frame(ir, f * 65536)
            px_b.append(sha(P.render_drawlist_rgba(dl, background=None)))
        mpx = dict(zip(sorted_frames, px_b))
        check(all(px_in_order[i] == mpx[frames[i]] for i in range(len(frames))),
              f"{p.name} pixel SHA differs out-of-order")
        # repeat same call once more -> identical
        dl_repeat = L.evaluate_frame(ir, frames[2] * 65536)
        check(L.drawlist_sha256(dl_repeat) == sha_list[2], f"{p.name} repeat eval not identical")
        # frames at tail + fractions out-of-order
        meta = L.get_lottie_metadata(ir)
        n = meta["durationInFrames"]
        tail = [n - 1, 0, n // 2, 1, max(0, n - 2)]
        a = [L.drawlist_sha256(L.evaluate_frame(ir, f * 65536)) for f in tail]
        s = sorted(tail)
        b = dict(zip(s, [L.drawlist_sha256(L.evaluate_frame(ir, f * 65536)) for f in s]))
        check(all(a[i] == b[tail[i]] for i in range(len(tail))), f"{p.name} tail order determinism")
        print(f"    {p.name}: DrawList+pixel SHA identical out-of-order (frames {frames})")
    # IR is pointer-free JSON-serializable
    for p in reals:
        ir = irs[p.name]
        try:
            json.dumps(ir)
            ok = True
        except Exception:
            ok = False
        check(ok, f"{p.name} IR not JSON-serializable (pointer-free check)")


def section_synthetic() -> None:
    print("[4] synthetic edge-case semantics")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # --- 4a. anim_transform: cubic temporal easing + rotation + scale + anchor + group transform
    ir = L.compile_lottie_file(SYN_DIR / "anim_transform.json")
    def expected_center(frame: float):
        # layer p 40->160 (x), y=100; easing o=(0.2,0.9) i=(0.75,0.35) over t 0..20
        tp = min(max(frame / 20.0, 0.0), 1.0)
        yp = ref_bezier_ease(tp, 0.2, 0.9, 0.75, 0.35)
        px = 40 + (160 - 40) * yp
        py = 100.0
        # scale 100,100 -> 140,70 with o=(0.4,0.2) i=(0.6,0.8)
        ys = ref_bezier_ease(tp, 0.4, 0.2, 0.6, 0.8)
        sx = (100 + 40 * ys) / 100.0
        sy = (100 - 30 * ys) / 100.0
        # layer rotation 0->90 linear over 0..30 (o=0.5,i=0.5 => linear)
        r_layer = 90.0 * min(max(frame / 30.0, 0.0), 1.0)
        # group p (0,0)->(12,-8), r 0->30, o 100->50, over 0..20 linear easing
        tg = min(max(frame / 20.0, 0.0), 1.0)
        gp = (12.0 * tg, -8.0 * tg)
        gr = 30.0 * tg
        # point: local ellipse center (0,0) -> group R(gr) then T(gp) (anchor 0) -> layer:
        x, y = ref_matrix_apply([("R", gr), ("T", gp[0], gp[1])], 0.0, 0.0)
        x, y = ref_matrix_apply([("T", -14.0, -10.0), ("S", sx, sy), ("R", r_layer), ("T", px, py)], x, y)
        return x, y, (0.5 * tg + 1.0 - 0.5 * tg)  # group opacity factor

    for fr in (0, 10, 20):
        dl = L.evaluate_frame(ir, fr * 65536)
        check(len(dl["items"]) == 1, f"anim_transform frame {fr} item count {len(dl['items'])}")
        it = dl["items"][0]
        x0, y0, x1, y1 = contour_bbox(it)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        ex, ey, _ = expected_center(fr)
        check(approx(cx, ex, 0.05) and approx(cy, ey, 0.05),
              f"anim_transform frame {fr} center ({cx:.3f},{cy:.3f}) != expected ({ex:.3f},{ey:.3f})")
        if fr == 0:
            check(abs(it["alpha"] - 1.0) < 1e-3, f"anim frame0 alpha {it['alpha']}")
        elif fr == 10:
            check(abs(it["alpha"] - 0.75) < 1e-3, f"anim frame10 alpha {it['alpha']} != 0.75")
        else:
            check(abs(it["alpha"] - 0.50) < 1e-3, f"anim frame20 alpha {it['alpha']} != 0.50")
    # midpoint must be clearly eased (not linear)
    dl10 = L.evaluate_frame(ir, 10 * 65536)
    x0, y0, x1, y1 = contour_bbox(dl10["items"][0])
    cx10 = (x0 + x1) / 2
    check(abs(cx10 - 76.0) > 2.0, f"anim midpoint x {cx10:.2f} looks linear/uneased")
    # keyframe 0 and 20 exact values (position anchor effect)
    P.save_png(OUT_DIR / "sample_anim_transform_f10.png", 200, 200,
               P.render_drawlist_rgba(dl10, background=(20, 20, 28)))
    print(f"    anim_transform: midpoint center x={cx10:.3f} (linear would be ~76), eased matches reference")

    # --- 4b. bezier path + animated fill color + opacity
    ir2 = L.compile_lottie_file(SYN_DIR / "bezier_shape_color_opacity.json")
    colors = []
    alphas = []
    for fr in (0, 10, 20, 30, 44):
        dl = L.evaluate_frame(ir2, fr * 65536)
        check(len(dl["items"]) == 1, f"bezier frame {fr} items {len(dl['items'])}")
        it = dl["items"][0]
        check(len(it["contours"][0]) == 36, f"bezier frame {fr} npts {len(it['contours'][0])} != 36")
        check(0.0 <= it["alpha"] <= 1.0, f"bezier alpha range {it['alpha']}")
        colors.append(it["color"])
        alphas.append(it["alpha"])
        rgba = P.render_drawlist_rgba(dl, background=None)
        amax = max(rgba[i] for i in range(3, len(rgba), 4))
        check(0 <= amax <= 255, f"bezier RGBA alpha out of range {amax}")
        check(amax == int(round(it["alpha"] * 255)) or abs(amax - round(it["alpha"] * 255)) <= 1,
              f"bezier rendered alpha {amax} vs {it['alpha'] * 255}")
    check(colors[0][0] > 0.99 and colors[0][2] < 0.01, f"bezier frame0 color {colors[0]}")
    check(colors[3][2] > 0.99 and colors[3][0] < 0.01, f"bezier frame30 color {colors[3]}")
    check(alphas[1] > alphas[2] > alphas[3], f"bezier opacity not decreasing {alphas}")
    check(abs(alphas[0] - 1.0) < 1e-3 and abs(alphas[3] - 0.1) < 1e-3, f"bezier keyframe opacity {alphas}")
    rgba0 = P.render_drawlist_rgba(L.evaluate_frame(ir2, 0), background=None)
    check(count_lit(rgba0, 10) > 1000, "bezier frame0 nearly blank")
    P.save_png(OUT_DIR / "sample_bezier_f10.png", 160, 120,
               P.render_drawlist_rgba(L.evaluate_frame(ir2, 10 * 65536), background=(20, 20, 28)))
    print(f"    bezier_shape_color_opacity: color f0={colors[0][:3]} f30={colors[3][:3]} alphas={[round(a, 3) for a in alphas]}")

    # --- 4c. trim path growth
    ir3 = L.compile_lottie_file(SYN_DIR / "trim_path.json")
    lits = []
    frames3 = [0, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30]
    for fr in frames3:
        dl = L.evaluate_frame(ir3, fr * 65536)
        rgba = P.render_drawlist_rgba(dl, background=None)
        lits.append(count_lit(rgba, 20))
    check(lits[0] == 0, f"trim frame0 should be empty, got {lits[0]}")
    check(lits[-1] > 1500, f"trim final lit pixels too small: {lits[-1]}")
    for a, b in zip(lits, lits[1:]):
        check(b >= a, f"trim lit pixel count not monotonic: {lits}")
    check(lits[1] < lits[-2], f"trim growth too flat: {lits}")
    check(len(set(lits)) >= 8, f"trim pixels should grow across frames: {lits}")
    dl35 = L.evaluate_frame(ir3, 35 * 65536)
    check(count_lit(P.render_drawlist_rgba(dl35, background=None), 20) == lits[-1],
          "trim end after 100% should hold full path")
    # trim at 50% should have about half the arc length
    dl15 = L.evaluate_frame(ir3, 15 * 65536)
    pts = dl15["items"][0]["paths"][0]["points"]
    plen = sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))
    full_pts = L.evaluate_frame(ir3, 30 * 65536)["items"][0]["paths"][0]["points"]
    flen = sum(math.hypot(full_pts[i + 1][0] - full_pts[i][0], full_pts[i + 1][1] - full_pts[i][1]) for i in range(len(full_pts) - 1))
    check(0.42 * flen < plen < 0.58 * flen, f"trim 50% arc length {plen:.1f} vs full {flen:.1f}")
    P.save_png(OUT_DIR / "sample_trim_f22.png", 128, 128,
               P.render_drawlist_rgba(L.evaluate_frame(ir3, 22 * 65536), background=(250, 250, 250)))
    print(f"    trim_path: lit pixels {lits} (monotonic growth, 50% arc={plen:.1f}/{flen:.1f})")

    # --- 4d. repeater, precomp, solid, parent hierarchy
    ir4 = L.compile_lottie_file(SYN_DIR / "repeater_precomp_solid_parent.json")
    dl4 = L.evaluate_frame(ir4, 0)
    check(len(dl4["items"]) == 6, f"rep/precomp items {len(dl4['items'])} != 6")
    items = dl4["items"]
    # item 0: precomp blue rect at 110..130
    b0 = contour_bbox(items[0])
    check(items[0]["color"] == [0.0, 0.25, 1.0], f"precomp color {items[0]['color']}")
    check(all(approx(b0[i], v, 0.01) for i, v in enumerate((110, 110, 130, 130))),
          f"precomp bbox {b0} != (110,110,130,130)")
    # items 1..3: repeater red dots centered x 20,38,56 y160
    for idx, cx in enumerate((20.0, 38.0, 56.0)):
        it = items[1 + idx]
        bb = contour_bbox(it)
        check(it["color"] == [1.0, 0.0, 0.0], f"repeater color {it['color']}")
        check(approx((bb[0] + bb[2]) / 2, cx, 0.05) and approx((bb[1] + bb[3]) / 2, 160.0, 0.05),
              f"repeater dot {idx} center ({(bb[0]+bb[2])/2:.2f},{(bb[1]+bb[3])/2:.2f}) != ({cx},160)")
        check(approx(bb[2] - bb[0], 12.0, 0.05) and approx(bb[3] - bb[1], 12.0, 0.05),
              f"repeater dot {idx} size {bb[2]-bb[0]:.2f}x{bb[3]-bb[1]:.2f}")
    # item 4: solid green via parent scale 2 + p(40,50), child p(5,5): bbox (50,60)-(110,100)
    it4 = items[4]
    b4 = contour_bbox(it4)
    check(it4["color"] == [0.0, 1.0, 0.0], f"solid color {it4['color']}")
    check(all(approx(b4[i], v, 0.01) for i, v in enumerate((50, 60, 110, 100))),
          f"solid parent bbox {b4} != (50,60,110,100)")
    # item 5: cyan ellipse via parent p150,50 s150%, child p10,10 => center 165,65 radius 7.5
    it5 = items[5]
    b5 = contour_bbox(it5)
    check(it5["color"] == [0.0, 1.0, 1.0], f"parented ellipse color {it5['color']}")
    check(approx((b5[0] + b5[2]) / 2, 165.0, 0.05) and approx((b5[1] + b5[3]) / 2, 65.0, 0.05),
          "parented ellipse center")
    check(approx(b5[2] - b5[0], 15.0, 0.05) and approx(b5[3] - b5[1], 15.0, 0.05),
          f"parented ellipse size {b5[2]-b5[0]:.2f}x{b5[3]-b5[1]:.2f}")
    rgba4 = P.render_drawlist_rgba(dl4, background=None)
    check(count_lit(rgba4, 10) > 2000, "repeater/precomp render blank")
    P.save_png(OUT_DIR / "sample_repeater_precomp_f0.png", 200, 200,
               P.render_drawlist_rgba(dl4, background=(15, 15, 25)))
    print(f"    repeater_precomp_solid_parent: precomp bbox {b0}, 3 repeater dots x=20/38/56, "
          f"solid bbox {b4}, parent ellipse center ({(b5[0]+b5[2])/2:.1f},{(b5[1]+b5[3])/2:.1f})")

    # --- 4e. text layer
    ir5 = L.compile_lottie_file(SYN_DIR / "text_basic.json")
    dl5 = L.evaluate_frame(ir5, 0)
    texts = [it for it in dl5["items"] if it["type"] == "text"]
    check(len(texts) == 1 and texts[0]["text"] == "HELLO", f"text item {texts}")
    rgba5 = P.render_drawlist_rgba(dl5, background=None)
    white = sum(1 for i in range(0, len(rgba5), 4)
                if rgba5[i] > 180 and rgba5[i + 1] > 180 and rgba5[i + 2] > 180 and rgba5[i + 3] > 100)
    check(white > 80, f"text render white pixels {white}")
    P.save_png(OUT_DIR / "sample_text_f0.png", 200, 100, rgba5)
    print(f"    text_basic: DrawList text item + {white} white glyph pixels via PIL")

    # --- 4f. star, split position, hold keyframe (inline docs)
    star_doc = {
        "v": "5.7.4", "fr": 30, "ip": 0, "op": 20, "w": 120, "h": 120, "nm": "star",
        "layers": [{
            "ddd": 0, "ind": 1, "ty": 4, "nm": "star", "sr": 1,
            "ks": {
                "o": {"a": 0, "k": 100}, "r": {"a": 0, "k": 0},
                "p": {"s": True,
                      "x": {"a": 1, "k": [{"t": 0, "s": [40], "e": [80],
                                           "i": {"x": [0.5], "y": [0.5]},
                                           "o": {"x": [0.5], "y": [0.5]}}, {"t": 10}]},
                      "y": {"a": 0, "k": 60}},
                "a": {"a": 0, "k": [0, 0]}, "s": {"a": 0, "k": [100, 100]},
            },
            "shapes": [{"ty": "gr", "it": [
                {"ty": "sr", "sy": 1, "d": 1, "pt": {"a": 0, "k": 5}, "p": {"a": 0, "k": [0, 0]},
                 "r": {"a": 0, "k": 0}, "or": {"a": 0, "k": 30}, "os": {"a": 0, "k": 0},
                 "ir": {"a": 0, "k": 14}, "is": {"a": 0, "k": 0}},
                {"ty": "fl", "c": {"a": 0, "k": [1, 0.8, 0]}, "o": {"a": 0, "k": 100}, "r": 1},
                {"ty": "tr", "p": {"a": 0, "k": [0, 0]}, "a": {"a": 0, "k": [0, 0]},
                 "s": {"a": 0, "k": [100, 100]}, "r": {"a": 0, "k": 0}, "o": {"a": 0, "k": 100}},
            ]}],
            "ip": 0, "op": 20, "st": 0, "bm": 0,
        }],
    }
    irs_doc = L.compile_lottie_json(json.dumps(star_doc))
    d0 = L.evaluate_frame(irs_doc, 0)
    d10 = L.evaluate_frame(irs_doc, 10 * 65536)
    m0 = d0["items"][0]["rscene"]
    m10 = d10["items"][0]["rscene"]
    check(approx(m0["cx"], 40.0, 0.05) and approx(m0["cy"], 60.0, 0.05),
          f"star split-x frame0 center ({m0['cx']},{m0['cy']})")
    check(approx(m10["cx"], 80.0, 0.05), f"star split-x frame10 center {m10['cx']}")
    check(d0["items"][0]["rscene"]["kind"] == "star", "star src meta")
    check(len(d0["items"][0]["contours"][0]) >= 10, "star polygon point count")
    P.save_png(OUT_DIR / "sample_star_f0.png", 120, 120, P.render_drawlist_rgba(d0, background=(20, 20, 28)))
    # hold keyframe: opacity holds 100 until frame 5 then 0
    hold_doc = json.loads(json.dumps(star_doc))
    hold_doc["layers"][0]["ks"]["o"] = {"a": 1, "k": [{"t": 0, "s": [100], "h": 1}, {"t": 5, "s": [0]}]}
    hold_doc["layers"][0]["ks"]["p"] = {"a": 0, "k": [60, 60]}
    irh = L.compile_lottie_json(hold_doc)
    for fr, expect_alpha in ((0, 1.0), (4, 1.0), (5, 0.0), (9, 0.0)):
        dlh = L.evaluate_frame(irh, fr * 65536)
        got = dlh["items"][0]["alpha"] if dlh["items"] else 0.0
        check(abs(got - expect_alpha) < 1e-6, f"hold keyframe frame {fr} alpha {got} != {expect_alpha}")
    print("    star/split-position/hold-keyframe: ok")


def section_player_semantics() -> None:
    print("[4b] LottieAnimation Remotion semantics (loop / loop=False / playbackRate / speed)")
    ir = L.compile_lottie_file(SYN_DIR / "trim_path.json")
    loop_anim = P.LottieAnimation(ir, loop=True)
    once = P.LottieAnimation(ir, loop=False)
    a0 = L.drawlist_sha256(loop_anim.evaluate_at_frame(0))
    a40 = L.drawlist_sha256(loop_anim.evaluate_at_frame(40))
    a45 = L.drawlist_sha256(loop_anim.evaluate_at_frame(45))
    a5 = L.drawlist_sha256(loop_anim.evaluate_at_frame(5))
    check(a40 == a0, "loop=True frame 40 should wrap to frame 0")
    check(a45 == a5, "loop=True frame 45 should wrap to frame 5")
    # loop=False holds last visible frame
    h1 = L.drawlist_sha256(once.evaluate_at_frame(45))
    h2 = L.drawlist_sha256(once.evaluate_at_frame(90))
    check(h1 == h2, "loop=False should hold last frame after end")
    items_last = json.dumps(once.evaluate_at_frame(39.9999)["items"], sort_keys=True)
    h_last = sha(items_last.encode("utf-8"))
    h1_items = sha(json.dumps(once.evaluate_at_frame(45)["items"], sort_keys=True).encode("utf-8"))
    check(h1_items == h_last, "loop=False hold should equal near-end frame geometry")
    # playbackRate / speed mapping
    rate2 = P.LottieAnimation(ir, loop=False, playback_rate=2.0)
    speed2 = P.LottieAnimation(ir, speed=2.0, loop=False)
    r2 = L.drawlist_sha256(rate2.evaluate_at_frame(10))
    s2 = L.drawlist_sha256(speed2.evaluate_at_frame(10))
    base20 = L.drawlist_sha256(once.evaluate_at_frame(20))
    check(r2 == base20, "playbackRate=2 at frame 10 should equal frame 20")
    check(s2 == r2, "speed alias should equal playbackRate")
    # frame offset
    off = P.LottieAnimation(ir, loop=False, frame_offset=5.0)
    check(L.drawlist_sha256(off.evaluate_at_frame(5)) == L.drawlist_sha256(once.evaluate_at_frame(10)),
          "frame_offset should shift timeline")
    # metadata + background flattening PNG
    check(loop_anim.duration_in_frames == 40 and loop_anim.width == 128 and loop_anim.height == 128,
          "LottieAnimation metadata properties")
    out_bg = OUT_DIR / "anim_bg_test.png"
    P.render_still_png(ir, 20, out_bg, background=(255, 255, 255))
    bg_rgba = P.LottieAnimation(ir, loop=False).render_rgba(20 * 65536, background=(255, 255, 255))
    check(all(bg_rgba[i] == 255 for i in range(3, len(bg_rgba), 4)),
          "background flatten should make alpha 255 everywhere")
    print("    loop wrap / hold last / playbackRate=2 == frame*2 / speed alias / frame_offset / bg flatten ok")


def section_real_render(reals: list[Path], irs: dict[str, dict]) -> None:
    print("[5] real Lottie non-blank + motion + exact canvas dims + sample PNGs")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for p in reals:
        ir = irs[p.name]
        meta = L.get_lottie_metadata(ir)
        frames = REAL_FRAMES[p.name]
        shas = []
        fracs = []
        for fr in frames:
            dl = L.evaluate_frame(ir, fr * 65536)
            w, h = dl["width"], dl["height"]
            check(w == meta["width"] and h == meta["height"], f"{p.name} drawlist dims")
            rgba = P.render_drawlist_rgba(dl, background=None)
            check(len(rgba) == w * h * 4, f"{p.name} rgba byte size")
            shas.append(sha(rgba))
            diff, total = count_nonbg(rgba, w, h, stride=2)
            frac = diff / total
            fracs.append(frac)
            check(frac > 0.015, f"{p.name} frame {fr} non-background fraction {frac*100:.2f}% too low")
            out = OUT_DIR / f"real_{p.stem}_f{fr}.png"
            P.save_png(out, w, h, rgba)
        check(len(set(shas)) == len(shas), f"{p.name} frames have identical pixel SHA (no motion)")
        check(max(fracs) > 0.019, f"{p.name} max content fraction {max(fracs)*100:.2f}%")
        # render_still_png sample (exact dims from JSON, not clamped)
        sf = SAMPLE_FRAMES[p.name]
        sample_path = OUT_DIR / f"sample_{p.stem}.png"
        P.render_still_png(p, sf, sample_path, background=None)
        st = sample_path.stat()
        check(st.st_size > 200, f"{p.name} sample PNG too small")
        # validate PNG dims via PIL if available
        try:
            from PIL import Image  # type: ignore
            with Image.open(sample_path) as im:
                check(im.size == (meta["width"], meta["height"]),
                      f"{p.name} PNG dims {im.size} != {(meta['width'], meta['height'])}")
        except ImportError:
            pass
        print(f"    {p.name}: frames {frames} content%={[round(f*100,1) for f in fracs]} "
              f"distinct_sha={len(set(shas))} sample={sample_path} "
              f"({meta['width']}x{meta['height']} {st.st_size}B)")


def section_video() -> None:
    print("[6] video render (raw RGB24 pipe -> ffmpeg -nostdin libx264)")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # 9squares real Lottie 180x180 @30fps, 176 frames
    real = REAL_DIR / "9squares_AlBoardman.json"
    out_mp4 = OUT_DIR / "9squares.mp4"
    t0 = time.time()
    res = P.render_video(real, out_mp4, background=(15, 15, 25), crf=20)
    dt = time.time() - t0
    check(out_mp4.exists() and out_mp4.stat().st_size > 10 * 1024, "mp4 missing/too small")
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
         "-show_entries", "stream=width,height,nb_read_frames,r_frame_rate,pix_fmt",
         "-of", "json", str(out_mp4)],
        stdin=subprocess.DEVNULL, capture_output=True, text=True)
    check(probe.returncode == 0, f"ffprobe failed: {probe.stderr[:200]}")
    info = json.loads(probe.stdout)["streams"][0]
    check(int(info["nb_read_frames"]) == 176, f"video frames {info.get('nb_read_frames')} != 176")
    check(int(info["width"]) == 180 and int(info["height"]) == 180, f"video dims {info['width']}x{info['height']}")
    check(info["r_frame_rate"] == "30/1", f"video fps {info['r_frame_rate']}")
    check(info["pix_fmt"] == "yuv420p", f"video pix_fmt {info['pix_fmt']}")
    # decode middle frame (frame 88) and assert non-blank
    dec = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(out_mp4),
         "-vf", "select=eq(n\\,88)", "-vframes", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        stdin=subprocess.DEVNULL, capture_output=True)
    raw = dec.stdout
    check(dec.returncode == 0 and len(raw) == 180 * 180 * 3, f"decode mid frame bytes {len(raw)}")
    nonbg = sum(1 for i in range(0, len(raw), 3) if raw[i] > 45 or raw[i + 1] > 45 or raw[i + 2] > 55)
    check(nonbg / (180 * 180) > 0.05, f"decoded middle frame non-blank fraction {nonbg/(180*180):.3f}")
    print(f"    9squares.mp4: frames={info['nb_read_frames']} dims={info['width']}x{info['height']} "
          f"fps={info['r_frame_rate']} pix_fmt={info['pix_fmt']} "
          f"bytes={out_mp4.stat().st_size} render_time={dt:.2f}s mid_nonbg={nonbg/(180*180)*100:.1f}%")

    # synthetic trim path (128x128 @30fps, 40 frames)
    trim = SYN_DIR / "trim_path.json"
    trim_mp4 = OUT_DIR / "trim_path.mp4"
    res2 = P.render_video(trim, trim_mp4, background=(250, 250, 250), crf=20)
    probe2 = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
         "-show_entries", "stream=width,height,nb_read_frames,r_frame_rate",
         "-of", "json", str(trim_mp4)],
        stdin=subprocess.DEVNULL, capture_output=True, text=True)
    info2 = json.loads(probe2.stdout)["streams"][0]
    check(int(info2["nb_read_frames"]) == 40, f"trim video frames {info2.get('nb_read_frames')} != 40")
    check(int(info2["width"]) == 128 and int(info2["height"]) == 128, "trim video dims")
    check(info2["r_frame_rate"] == "30/1", "trim video fps")
    dec2 = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(trim_mp4),
         "-vf", "select=eq(n\\,35)", "-vframes", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        stdin=subprocess.DEVNULL, capture_output=True)
    raw2 = dec2.stdout
    check(len(raw2) == 128 * 128 * 3, "trim decode bytes")
    lit = sum(1 for i in range(0, len(raw2), 3)
              if raw2[i + 1] > raw2[i] + 30 and raw2[i + 1] > 80)
    check(lit > 300, f"trim decoded frame 35 green stroke pixels {lit}")
    print(f"    trim_path.mp4: frames={info2['nb_read_frames']} dims={info2['width']}x{info2['height']} "
          f"bytes={trim_mp4.stat().st_size} frame35_green_pixels={lit}")


def section_rscene_bridge() -> None:
    print("[7] .rscene bridge -> native build/remotion-rattle ELF")
    if not Path(NATIVE_BIN).exists():
        check(False, f"native binary missing at {NATIVE_BIN}")
        return
    ir = L.compile_lottie_file(SYN_DIR / "repeater_precomp_solid_parent.json")
    scene = P.lottie_to_rscene_at_frame(ir, 0, background=(15, 15, 25))
    scene2 = P.lottie_to_rscene_at_frame(ir, 0, background=(15, 15, 25))
    check(scene == scene2, "rscene emission not deterministic")
    check("RSCENE" in scene and "CONFIG 200 200 30 1" in scene, "rscene header missing")
    check("CIRCLE" in scene and "RECT" in scene, "rscene missing CIRCLE/RECT mappings")
    res = P.render_rscene_with_native(ir, 0, OUT_DIR / "rscene_bridge.raw", background=(15, 15, 25))
    del res["scene"]
    raw = (OUT_DIR / "rscene_bridge.raw").read_bytes()
    check(res["rc"] == 0, f"native rc {res['rc']}")
    check(len(raw) == 200 * 200 * 3, f"native raw bytes {len(raw)} != {200*200*3}")
    nonbg = sum(1 for i in range(0, len(raw), 3) if raw[i] > 45 or raw[i + 1] > 45 or raw[i + 2] > 55)
    check(nonbg / (200 * 200) > 0.02, f"rscene render blank fraction {nonbg/(200*200):.3f}")
    # text -> TEXT directive + native render
    irt = L.compile_lottie_file(SYN_DIR / "text_basic.json")
    scene_t = P.lottie_to_rscene_at_frame(irt, 0, background=(0, 0, 0))
    check('TEXT 0 1' in scene_t and '"HELLO"' in scene_t, "rscene TEXT directive missing")
    rest = P.render_rscene_with_native(irt, 0, OUT_DIR / "rscene_bridge_text.raw", background=(0, 0, 0))
    rawt = (OUT_DIR / "rscene_bridge_text.raw").read_bytes()
    check(rest["rc"] == 0 and len(rawt) == 200 * 100 * 3, "native text rscene render bytes/rc")
    # star -> STAR directive
    star = {
        "v": "5.7.4", "fr": 30, "ip": 0, "op": 10, "w": 120, "h": 120, "nm": "star",
        "layers": [{
            "ddd": 0, "ind": 1, "ty": 4, "nm": "star", "sr": 1,
            "ks": {"o": {"a": 0, "k": 100}, "r": {"a": 0, "k": 0}, "p": {"a": 0, "k": [60, 60]},
                   "a": {"a": 0, "k": [0, 0]}, "s": {"a": 0, "k": [100, 100]}},
            "shapes": [{"ty": "gr", "it": [
                {"ty": "sr", "sy": 1, "d": 1, "pt": {"a": 0, "k": 5}, "p": {"a": 0, "k": [0, 0]},
                 "r": {"a": 0, "k": 0}, "or": {"a": 0, "k": 40}, "os": {"a": 0, "k": 0},
                 "ir": {"a": 0, "k": 18}, "is": {"a": 0, "k": 0}},
                {"ty": "fl", "c": {"a": 0, "k": [1, 0.8, 0]}, "o": {"a": 0, "k": 100}, "r": 1},
                {"ty": "tr", "p": {"a": 0, "k": [0, 0]}, "a": {"a": 0, "k": [0, 0]},
                 "s": {"a": 0, "k": [100, 100]}, "r": {"a": 0, "k": 0}, "o": {"a": 0, "k": 100}},
            ]}], "ip": 0, "op": 10, "st": 0, "bm": 0,
        }],
    }
    irs = L.compile_lottie_json(json.dumps(star))
    scene_s = P.lottie_to_rscene_at_frame(irs, 0, background=(10, 10, 20))
    check("STAR 0 1 60 60 40 18 5" in scene_s, f"rscene STAR directive missing: {scene_s}")
    ress = P.render_rscene_with_native(irs, 0, OUT_DIR / "rscene_bridge_star.raw", background=(10, 10, 20))
    raws = (OUT_DIR / "rscene_bridge_star.raw").read_bytes()
    check(ress["rc"] == 0 and len(raws) == 120 * 120 * 3, "native star rscene bytes/rc")
    nonbg_s = sum(1 for i in range(0, len(raws), 3) if raws[i] > 80)
    check(nonbg_s > 1000, f"native star rscene colorful pixels {nonbg_s}")
    print(f"    native ELF rc=0 bytes={len(raw)} nonbg={nonbg/(200*200)*100:.1f}% "
          f"(scene: CIRCLE x3, RECT x2, solid; text rc=0 {len(rawt)}B; star {nonbg_s}px)")
    # Document full-fidelity note
    print("    note: arbitrary bezier fills map to scanline-strip RECTs; strokes stay on LottieIR C rasterizer")


def section_rive() -> None:
    print("[8] Rive .riv container parser (real public vehicles.riv + malformed inputs)")
    check(RIVE_FILE.exists(), "vehicles.riv fixture missing")
    data = RIVE_FILE.read_bytes()
    info = R.parse_riv(data)
    check(info["magic"] == "RIVE", "rive magic")
    check(info["major"] == 7 and info["minor"] == 0, f"rive version {info['major']}.{info['minor']}")
    check(info["fileId"] == 2639, f"rive fileId {info['fileId']}")
    check(info["header_bytes"] == 15, f"rive header bytes {info['header_bytes']}")
    check(info["toc_keys"] == [160] and info["toc"] == {"160": 0}, f"rive toc {info['toc']}")
    check(info["stream_complete"] and info["stream_error"] is None, f"rive stream error {info['stream_error']}")
    check(info["bytes_consumed"] == info["bytes_total"] == len(data), "rive bytes consumed")
    check(info["objects_parsed"] == 3939, f"rive objects {info['objects_parsed']} != 3939")
    names = [a["name"] for a in info["artboards"]]
    check(names == ["Truck", "Jeep"], f"rive artboards {names}")
    truck, jeep = info["artboards"]
    check(truck["width"] == 1920.0 and truck["height"] == 1080.0, "Truck dims")
    check(jeep["width"] == 1000.0 and jeep["height"] == 1000.0, "Jeep dims")
    truck_anims = [a["name"] for a in truck["animations"]]
    check(truck_anims == ["idle", "curves", "bounce"], f"Truck animations {truck_anims}")
    check(any(a["name"] == "curves" and a["duration"] == 300 and a["workStart"] == 77
              and a["workEnd"] == 198 for a in truck["animations"]), "Truck curves work area")
    check(sorted(a["name"] for a in truck["state_machines"]) == ["bumpy"], "Truck state machines")
    check("weather" in [s["name"] for s in jeep["state_machines"]], "Jeep state machine")
    check(len(jeep["animations"]) == 8, f"Jeep animation count {len(jeep['animations'])}")
    check(info["keyframes"]["KeyFrameDouble"] == 1740, f"KeyFrameDouble count {info['keyframes']['KeyFrameDouble']}")
    check(info["keyframes"]["KeyFrameColor"] == 29, f"KeyFrameColor count {info['keyframes']['KeyFrameColor']}")
    check(len(info["keyframes"]["double_samples"]) == 8, "KeyFrameDouble samples")
    scaffold = R.linear_keyframe_scaffold(info)
    check(len(scaffold) == 8 and scaffold[0].frame == 0, "keyframe scaffold")
    check(info["supported"]["scene_rendering"] is False, "honest supported flags")
    check(len(info["unsupported_scope"]) >= 3, "unsupported_scope documented")
    # malformed inputs must raise RiveParseError
    for bad, label in ((b"", "empty"), (b"NOPE1234", "bad magic"), (b"RIVE", "truncated version"),
                       (b"RIVE\x07", "truncated minor"), (b"RIVE\x07\x00\xcf\x14\xa0\x01\x00", "truncated toc word")):
        raised = False
        try:
            R.parse_riv_header(bad)
        except R.RiveParseError:
            raised = True
        check(raised, f"malformed ({label}) did not raise RiveParseError")
    # truncated object stream: header parses, stream_error reported (graceful non-strict)
    trunc = data[:200]
    info_t = R.parse_riv(data[:120])
    check(info_t["magic"] == "RIVE" and info_t["stream_error"] is not None, "truncated stream should report error")
    strict_raised = False
    try:
        R.parse_riv(data[:120], strict=True)
    except R.RiveParseError:
        strict_raised = True
    check(strict_raised, "strict truncated rive did not raise")
    # future major version header parses with a warning (header-only crafted buffer)
    future = b"RIVE" + bytes([9, 0]) + bytes([1]) + bytes([0])  # major 9 minor 0 fileId 1 empty ToC
    h = R.parse_riv_header(future)
    check(h["major"] == 9 and h["major"] != 7, "future header parse")
    info_f = R.parse_riv(future)
    check(not info_f["stream_complete"] or info_f["objects_parsed"] == 0, "future empty stream")
    check(any("major version 9" in w for w in info_f["warnings"]), "future version warning missing")
    print(f"    vehicles.riv: RIVE {info['major']}.{info['minor']} fileId={info['fileId']} "
          f"header={info['header_bytes']}B toc={info['toc_keys']} objects={info['objects_parsed']} "
          f"bytes={info['bytes_consumed']}/{info['bytes_total']}")
    print(f"    artboards: Truck {truck['width']:.0f}x{truck['height']:.0f} "
          f"anims={truck_anims} sm={[s['name'] for s in truck['state_machines']]}; "
          f"Jeep {jeep['width']:.0f}x{jeep['height']:.0f} anims={len(jeep['animations'])} "
          f"sm={[s['name'] for s in jeep['state_machines']]}")
    print(f"    keyframes: KeyFrameDouble={info['keyframes']['KeyFrameDouble']} "
          f"KeyFrameColor={info['keyframes']['KeyFrameColor']} "
          f"KeyedObject={info['keyframes']['KeyedObject']} KeyedProperty={info['keyframes']['KeyedProperty']}")
    print("    scope: header/ToC/object stream/artboard+animation metadata+keyframe scaffold ONLY; "
          "no Rive rendering (needs rive-cpp FFI)")


def section_mattes() -> None:
    print("[9] Bodymovin track mattes (tt/td): alpha, inverted alpha, luma, inverted luma, animated, precomp")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # --- mode 1: alpha matte ---
    ir1 = L.compile_lottie_json(json.dumps(_matte_doc(1)))
    check(ir1["layers"][0]["td"] == 1 and ir1["layers"][0]["matte_only"] is True,
          "matte source layer td:1 should be matte_only")
    check(ir1["layers"][1]["tt"] == 1 and ir1["layers"][1]["matte_source"] == 0,
          "matte target tt/source wiring (prev layer in array)")
    dl1 = L.evaluate_frame(ir1, 0)
    check(len(dl1["items"]) == 1 and dl1["items"][0]["type"] == "matte"
          and dl1["items"][0]["mode"] == 1, f"matte DrawList grouping {dl1['items']}")
    check(len(dl1["items"][0]["matte_items"]) >= 1 and len(dl1["items"][0]["target_items"]) >= 1,
          "matte item target/matte sub-items present")
    rgba1 = P.render_drawlist_rgba(dl1, background=None)
    c1 = px_rgba(rgba1, 200, 100, 100)
    check(c1[3] > 250 and c1[0] > 250 and c1[1] < 10 and c1[2] < 10,
          f"mode1 center pixel {c1} should be opaque red")
    for (x, y) in ((5, 5), (195, 195), (20, 100), (180, 100), (100, 20)):
        p = px_rgba(rgba1, 200, x, y)
        check(p[3] == 0, f"mode1 outside pixel ({x},{y}) alpha {p[3]} != 0 (matte source leaked?)")
    opaque1 = sum(1 for i in range(3, len(rgba1), 4) if rgba1[i] > 128)
    area = math.pi * 60 * 60
    ratio1 = opaque1 / area
    check(0.95 <= ratio1 <= 1.05, f"mode1 opaque area {opaque1} vs circle {area:.1f} ratio {ratio1:.4f}")

    # --- mode 2: inverted alpha matte ---
    ir2 = L.compile_lottie_json(json.dumps(_matte_doc(2)))
    dl2 = L.evaluate_frame(ir2, 0)
    check(dl2["items"][0]["mode"] == 2, "mode2 drawlist mode")
    rgba2 = P.render_drawlist_rgba(dl2, background=None)
    c2 = px_rgba(rgba2, 200, 100, 100)
    k2 = px_rgba(rgba2, 200, 5, 5)
    check(c2[3] == 0, f"mode2 center alpha {c2[3]} != 0")
    check(k2[3] > 250 and k2[0] > 250 and k2[1] < 10, f"mode2 corner {k2} should be opaque red")
    opaque2 = sum(1 for i in range(3, len(rgba2), 4) if rgba2[i] > 128)
    ratio2 = opaque2 / (200 * 200 - area)
    check(0.95 <= ratio2 <= 1.05,
          f"mode2 opaque area {opaque2} vs (canvas-circle) {200*200-area:.1f} ratio {ratio2:.4f}")

    # --- modes 3/4: luma mattes (Rec.709 luma * coverage) ---
    white = (1.0, 1.0, 1.0)
    black = (0.0, 0.0, 0.0)
    gray = (128.0 / 255.0, 128.0 / 255.0, 128.0 / 255.0)
    measured = {}

    def matte_center_alpha(mode, color):
        ir = L.compile_lottie_json(json.dumps(_matte_doc(mode, color, matte_rect=True)))
        rgba = P.render_drawlist_rgba(L.evaluate_frame(ir, 0), background=None)
        return px_rgba(rgba, 200, 100, 100)

    for label, mode, col, check_fn in (
        ("white_luma", 3, white, lambda a: a >= 250),
        ("gray_luma", 3, gray, lambda a: abs(a / 255.0 - 0.5) <= 0.06),
        ("black_luma", 3, black, lambda a: a <= 3),
        ("black_inv_luma", 4, black, lambda a: a >= 250),
        ("white_inv_luma", 4, white, lambda a: a <= 3),
        ("gray_inv_luma", 4, gray, lambda a: abs(a / 255.0 - 0.5) <= 0.06),
    ):
        p = matte_center_alpha(mode, col)
        measured[label] = p
        check(check_fn(p[3]), f"{label} mode{mode} center pixel {p} failed alpha expectation")
        if p[3] > 10:
            check(p[0] > 240 and p[1] < 10 and p[2] < 10,
                  f"{label} target RGB leaked matte color: {p}")
    # luma gray alpha ~ 0.5 test ±0.06 (explicit)
    check(abs(measured["gray_luma"][3] / 255.0 - 0.5) <= 0.06,
          f"gray luma alpha {measured['gray_luma'][3]/255.0}")

    # --- animated matte movement ---
    ira = L.compile_lottie_json(json.dumps(_matte_doc(1, animated_matte=True, op=12)))

    def com_x(rgba, w, h):
        sx = 0
        n = 0
        for y in range(h):
            base = y * w * 4
            for x in range(w):
                if rgba[base + x * 4 + 3] > 128:
                    sx += x
                    n += 1
        return (sx / n if n else 0.0), n

    ra0 = P.render_drawlist_rgba(L.evaluate_frame(ira, 0), background=None)
    ra10 = P.render_drawlist_rgba(L.evaluate_frame(ira, 10 * 65536), background=None)
    x0, n0 = com_x(ra0, 200, 200)
    x10, n10 = com_x(ra10, 200, 200)
    shift = x10 - x0
    check(70.0 <= shift <= 90.0, f"animated matte centroid shift {shift:.2f}px (expected ~80)")
    check(abs(n0 - n10) / max(1, n0) < 0.02, f"animated matte area changed {n0} -> {n10}")
    check(px_rgba(ra0, 200, 170, 100)[3] == 0, "animated matte frame0 leaked at x=170")
    check(px_rgba(ra10, 200, 20, 100)[3] == 0, "animated matte frame10 leaked at x=20")
    # motion determinism/stateless check for matte frames
    check(sha(ra0) == sha(P.render_drawlist_rgba(L.evaluate_frame(ira, 0), background=None)),
          "matte frame determinism")

    # --- precomp matte source (flattened child layers consumed by container td:1) ---
    irp = L.compile_lottie_json(json.dumps(_matte_doc(1, precomp_source=True)))
    dlp = L.evaluate_frame(irp, 0)
    check(len(dlp["items"]) == 1 and dlp["items"][0]["type"] == "matte",
          f"precomp matte grouping {len(dlp['items'])} items")
    check(len(dlp["items"][0]["matte_items"]) >= 1, "precomp matte source children not consumed")
    rp = P.render_drawlist_rgba(dlp, background=None)
    cp = px_rgba(rp, 200, 100, 100)
    kp = px_rgba(rp, 200, 5, 5)
    check(cp[3] > 250 and kp[3] == 0, f"precomp matte center/corner {cp}/{kp}")
    check(irp["layers"][0]["matte_only"] and irp["layers"][1]["matte_only"]
          and not irp["layers"][2]["matte_only"],
          "precomp matte source container+child layers should be matte_only (target not)")

    # --- C uint8 straight-alpha matte API formula checks ---
    lib = P.ensure_raster_lib()
    u8 = ctypes.c_uint8

    def apply_rgba(mode, target, matte):
        t = (u8 * 4)(*target)
        m = (u8 * 4)(*matte)
        lib.lottie_apply_matte_rgba(t, m, 1, 1, mode)
        return list(t)

    red = (255, 0, 0, 255)
    cases_u8 = [
        (1, (255, 255, 255, 200), 200, "mode1 factor=ma"),
        (2, (255, 255, 255, 200), 55, "mode2 factor=255-ma"),
        (3, (128, 128, 128, 255), 128, "mode3 gray 128"),
        (3, (255, 255, 255, 255), 255, "mode3 white"),
        (3, (0, 0, 0, 255), 0, "mode3 black"),
        (3, (0, 0, 0, 0), 0, "mode3 transparent coverage=0"),
        (4, (128, 128, 128, 255), 127, "mode4 gray 127"),
        (4, (0, 0, 0, 255), 255, "mode4 black"),
        (4, (255, 255, 255, 255), 0, "mode4 white"),
        (4, (0, 0, 0, 0), 255, "mode4 transparent=255"),
    ]
    for mode, mcol, exp_a, label in cases_u8:
        out = apply_rgba(mode, red, mcol)
        check(out[3] == exp_a, f"lottie_apply_matte_rgba {label}: alpha {out[3]} != {exp_a}")
        check(out[0] == 255 and out[1] == 0 and out[2] == 0,
              f"lottie_apply_matte_rgba {label}: straight RGB changed {out}")

    # --- 4-quadrant composite PNG for visual inspection ---
    comp = bytearray(400 * 400 * 4)
    tile_specs = [
        (1, (1.0, 1.0, 1.0)),          # alpha: red circle
        (2, (1.0, 1.0, 1.0)),          # inverted alpha: dark circle in red field
        (3, (128.0 / 255.0,) * 3),     # luma gray: half-transparent red circle
        (4, (1.0, 1.0, 1.0)),          # inverted luma: red outside circle
    ]
    for i, (mode, col) in enumerate(tile_specs):
        ir = L.compile_lottie_json(json.dumps(_matte_doc(mode, col)))
        tile = P.render_drawlist_rgba(L.evaluate_frame(ir, 0), background=(20, 20, 28))
        blit_rgba(comp, 400, (i % 2) * 200, (i // 2) * 200, tile, 200, 200)
    matte_png = OUT_DIR / "mattes_modes.png"
    P.save_png(matte_png, 400, 400, bytes(comp))

    print(f"    mode1: center={c1} corner_alpha=0 opaque={opaque1} area_ratio={ratio1:.3f}")
    print(f"    mode2: center={c2} corner={k2} opaque={opaque2} complement_ratio={ratio2:.3f}")
    print("    luma: " + " ".join(f"{k}_alpha={v[3]}" for k, v in measured.items()))
    print(f"    animated matte: COM x {x0:.2f} -> {x10:.2f} shift={shift:.2f}px (counts {n0}/{n10})")
    print(f"    precomp matte: center={cp} corner_alpha={kp[3]}")
    print(f"    composite PNG: {matte_png} (4 quadrants 200x200: mode1 TL, mode2 TR, mode3 BL, mode4 BR)")


def section_gradients() -> None:
    print("[10] Bodymovin gradients (gf/gs): linear, radial, rotation, alpha stops, animated, bezier/trim path")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # --- linear gradient fill ---
    irl = L.compile_lottie_json(json.dumps(_gradient_doc(1)))
    check(any(s["kind"] == "gradient_fill" for s in irl["styles"]), "gradient_fill style compiled")
    dll = L.evaluate_frame(irl, 0)
    itl = dll["items"][0]
    check(itl["type"] == "gradient_fill" and itl["grad_type"] == 1, f"linear item {itl['type']}")
    check(len(itl["stops"]) == 2 and itl["start"] == [0.0, 100.0] and itl["end"] == [200.0, 100.0],
          f"linear gradient endpoints/stops {itl['start']} {itl['end']}")
    rgbl = P.render_drawlist_rgba(dll, background=(0, 0, 0))
    left = px_rgba(rgbl, 200, 25, 100)
    mid = px_rgba(rgbl, 200, 100, 100)
    right = px_rgba(rgbl, 200, 175, 100)
    check(left[0] > 200 and left[2] < 60, f"linear left quarter {left} not red-dominant")
    check(right[2] > 200 and right[0] < 60, f"linear right quarter {right} not blue-dominant")
    check(abs(mid[0] - 128) <= 12 and abs(mid[2] - 128) <= 12 and mid[1] <= 5 and mid[3] == 255,
          f"linear midpoint {mid} not ~ (128,0,128)")
    check(left[0] > mid[0] > right[0] and left[2] < mid[2] < right[2],
          f"linear gradient not monotonic: {left} {mid} {right}")

    # --- radial gradient fill ---
    irr = L.compile_lottie_json(json.dumps(_gradient_doc(2)))
    dlr = L.evaluate_frame(irr, 0)
    check(dlr["items"][0]["grad_type"] == 2, "radial grad_type 2")
    rgbr = P.render_drawlist_rgba(dlr, background=(0, 0, 0))
    rc = px_rgba(rgbr, 200, 100, 100)
    ro = px_rgba(rgbr, 200, 175, 100)
    rcorner = px_rgba(rgbr, 200, 5, 5)
    check(rc[0] > 200 and rc[2] < 60, f"radial center {rc} not red-dominant")
    check(ro[2] > 200 and ro[0] < 60, f"radial outer edge {ro} not blue-dominant")
    check(rcorner[2] > 200 and rcorner[0] < 60, f"radial outside radius {rcorner} should pad to last stop")
    # radial is isotropic: equal distance => similar color
    r45 = px_rgba(rgbr, 200, 145, 145)
    check(abs(int(r45[0]) - int(ro[0])) < 60 and r45[0] < 80,
          f"radial isotropic sample (145,145) {r45}")

    # --- group rotation transforms gradient axis ---
    irrot = L.compile_lottie_json(json.dumps(_gradient_doc(1, group_rot=True)))
    dlrot = L.evaluate_frame(irrot, 0)
    rgbrot = P.render_drawlist_rgba(dlrot, background=(0, 0, 0))
    top = px_rgba(rgbrot, 200, 100, 10)
    bottom = px_rgba(rgbrot, 200, 100, 190)
    midl = px_rgba(rgbrot, 200, 60, 100)
    midr = px_rgba(rgbrot, 200, 140, 100)
    check(top[0] > 200 and top[2] < 60, f"rotated gradient top {top} not red-dominant")
    check(bottom[2] > 200 and bottom[0] < 60, f"rotated gradient bottom {bottom} not blue-dominant")
    check(abs(midl[0] - 128) <= 20 and abs(midl[2] - 128) <= 20
          and abs(midr[0] - 128) <= 20 and abs(midr[2] - 128) <= 20,
          f"rotated gradient mid-left/right {midl}/{midr} not purple")
    check(abs(midl[0] - midr[0]) <= 8, f"rotated gradient axis not horizontal-constant {midl}/{midr}")

    # --- alpha stops (Bodymovin appended [pos, alpha] pairs) ---
    ira = L.compile_lottie_json(json.dumps(_gradient_doc(
        1, alpha_stops=((0.0, 1.0), (1.0, 0.0)))))
    dla = L.evaluate_frame(ira, 0)
    ita = dla["items"][0]
    check(len(ita["alpha_stops"]) == 2 and abs(ita["stops"][0][1] - 1.0) < 1e-3,
          f"alpha stops parsed {ita.get('alpha_stops')}")
    rgbaa = P.render_drawlist_rgba(dla, background=None)
    pa = px_rgba(rgbaa, 200, 100, 100)
    check(abs(pa[3] - 128) <= 12, f"gradient alpha at midpoint {pa[3]} != ~128")
    pl = px_rgba(rgbaa, 200, 25, 100)
    pr = px_rgba(rgbaa, 200, 175, 100)
    check(pl[3] > pr[3], f"gradient alpha stops not decreasing {pl[3]} -> {pr[3]}")

    # --- animated gradient start point (s keyframed) ---
    iran = L.compile_lottie_json(json.dumps(_gradient_doc(1, animate_s=True, op=12)))
    pa0 = px_rgba(P.render_drawlist_rgba(L.evaluate_frame(iran, 0), background=(0, 0, 0)), 200, 100, 100)
    pa5 = px_rgba(P.render_drawlist_rgba(L.evaluate_frame(iran, 5 * 65536), background=(0, 0, 0)), 200, 100, 100)
    pa10 = px_rgba(P.render_drawlist_rgba(L.evaluate_frame(iran, 10 * 65536), background=(0, 0, 0)), 200, 100, 100)
    check(abs(pa0[0] - 128) <= 12, f"animated-s frame0 mid {pa0} not purple")
    check(pa10[0] > 240 and pa10[2] < 15, f"animated-s frame10 mid {pa10} not red")
    check(pa0[0] < pa5[0] < pa10[0], f"animated gradient s not progressing {pa0[0]} {pa5[0]} {pa10[0]}")
    check(sha(P.render_drawlist_rgba(L.evaluate_frame(iran, 0), background=(0, 0, 0))) !=
          sha(P.render_drawlist_rgba(L.evaluate_frame(iran, 10 * 65536), background=(0, 0, 0))),
          "animated gradient frames identical")

    # --- gradient fill on bezier sh path (with trim engine compatibility) ---
    irsh = L.compile_lottie_json(json.dumps(_gradient_doc(1, shape="sh")))
    dlsh = L.evaluate_frame(irsh, 0)
    rgbash = P.render_drawlist_rgba(dlsh, background=(0, 0, 0))
    nb_sh = sum(1 for i in range(0, len(rgbash), 4) if rgbash[i] > 10 or rgbash[i + 2] > 10)
    check(nb_sh > 1000, f"gf on sh path blank ({nb_sh} px)")
    check(max(rgbash[i] for i in range(0, len(rgbash), 4)) > 200
          and max(rgbash[i + 2] for i in range(0, len(rgbash), 4)) > 200,
          "gf on sh path should show both stop colors")

    # --- gradient stroke (gs) ---
    irgs = L.compile_lottie_json(json.dumps(_gradient_doc(1, is_stroke=True)))
    check(any(s["kind"] == "gradient_stroke" for s in irgs["styles"]), "gradient_stroke style compiled")
    dlgs = L.evaluate_frame(irgs, 0)
    check(dlgs["items"][0]["type"] == "gradient_stroke", f"gs item type {dlgs['items'][0]['type']}")
    rgbgs = P.render_drawlist_rgba(dlgs, background=(0, 0, 0))
    nb_gs = sum(1 for i in range(0, len(rgbgs), 4) if rgbgs[i] > 10 or rgbgs[i + 2] > 10)
    gl = px_rgba(rgbgs, 200, 25, 100)
    gr = px_rgba(rgbgs, 200, 175, 100)
    check(nb_gs > 500, f"gs ring blank ({nb_gs} px)")
    check(gl[0] > 150 and gl[2] < 100, f"gs left {gl} not red-dominant")
    check(gr[2] > 150 and gr[0] < 100, f"gs right {gr} not blue-dominant")

    # --- rscene bridge handles gradient fills (approximated with solid midpoint) ---
    scene_g = P.lottie_to_rscene_at_frame(irl, 0, background=(0, 0, 0))
    check("RECT 0 1" in scene_g and "RSCENE" in scene_g, "rscene gradient fill approximation missing RECT")

    # --- composite PNG linear (left) + radial (right) ---
    lin_tile = P.render_drawlist_rgba(L.evaluate_frame(irl, 0), background=(0, 0, 0))
    rad_tile = P.render_drawlist_rgba(L.evaluate_frame(irr, 0), background=(0, 0, 0))
    comp = bytearray(400 * 200 * 4)
    blit_rgba(comp, 400, 0, 0, lin_tile, 200, 200)
    blit_rgba(comp, 400, 200, 0, rad_tile, 200, 200)
    grad_png = OUT_DIR / "gradients_linear_radial.png"
    P.save_png(grad_png, 400, 200, bytes(comp))

    print(f"    linear: x25={left} mid={mid} x175={right}")
    print(f"    radial: center={rc} outer(175,100)={ro} corner_pad={rcorner}")
    print(f"    rotated group: top={top} midL={midl} midR={midr} bottom={bottom}")
    print(f"    alpha stops: mid={pa} left={pl} right={pr}")
    print(f"    animated s: mid frame0={pa0} frame5={pa5} frame10={pa10}")
    print(f"    gf on sh={nb_sh}px, gs ring={nb_gs}px left={gl} right={gr}")
    print(f"    composite PNG: {grad_png} (left linear 200x200, right radial 200x200)")


def main() -> int:
    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("=== LottieIR / RiveIR verification (tools/lottie/test_lottie_p3.py) ===")
    reals = section_fixtures()
    irs = section_metadata_and_ir(reals)
    section_determinism(irs, reals)
    section_synthetic()
    section_player_semantics()
    section_real_render(reals, irs)
    section_video()
    section_rscene_bridge()
    section_rive()
    section_mattes()
    section_gradients()
    elapsed = time.time() - t0
    if FAILS:
        print(f"\nFAILED {len(FAILS)} check(s) in {elapsed:.1f}s:")
        for f in FAILS[:40]:
            print("  -", f)
        return 1
    print(f"\nALL CHECKS PASSED in {elapsed:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
