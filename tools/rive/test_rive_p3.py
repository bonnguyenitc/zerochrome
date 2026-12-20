#!/usr/bin/env python3
"""Verification suite for Worker P3-RIVE: Rive .riv reader + RiveIR + rasterizer.

Run on the Linux devbox:  python3 tools/rive/test_rive_p3.py
"""

from __future__ import annotations

import collections
import glob
import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import rive_runtime as rr
from riv_reader import (
    RivFormatError,
    encode_riv_objects,
    load_definitions,
    parse_riv,
)
from rive_ir import (
    RiveIR,
    color_channels,
    color_lerp,
    compile_riv,
    cubic_ease_factor,
    deserialize_ir,
    drawlist_sha256,
    eval_keyframe_track,
    evaluate_artboard,
    serialize_ir,
)
import rive_cpp_ffi

FIXTURES = os.path.join(HERE, "fixtures")
OUT_DIR = "/tmp/p3_rive_out"
os.makedirs(OUT_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def decode_png_rgba(path):
    """Decode PNGs written by rive_runtime.write_png_rgba (8-bit RGBA, filter 0)."""
    data = open(path, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path}: bad PNG signature"
    pos = 8
    idat = bytearray()
    w = h = 0
    while pos < len(data):
        ln = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + ln]
        pos += 12 + ln
        if tag == b"IHDR":
            w, h = struct.unpack(">II", body[:8])
            assert body[8] == 8 and body[9] == 6, "expected 8-bit RGBA PNG"
        elif tag == b"IDAT":
            idat += body
    raw = zlib.decompress(bytes(idat))
    stride = w * 4
    out = bytearray()
    for y in range(h):
        assert raw[y * (stride + 1)] == 0, "unexpected PNG filter"
        out += raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)]
    return w, h, bytes(out)


def png_pixel_stats(rgba, w, h):
    """Return (nonbg_fraction, distinct_quantized_buckets, nontransparent_fraction, dominant_bucket)."""
    n = w * h
    buckets = collections.Counter()
    for i in range(n):
        r, g, b, a = rgba[i * 4 : i * 4 + 4]
        key = ("t",) if a == 0 else (r // 32, g // 32, b // 32, a // 32)
        buckets[key] += 1
    dom, _ = buckets.most_common(1)[0]
    nonbg = 0
    nontrans = 0
    for i in range(n):
        r, g, b, a = rgba[i * 4 : i * 4 + 4]
        if a > 0:
            nontrans += 1
        key = ("t",) if a == 0 else (r // 32, g // 32, b // 32, a // 32)
        if key != dom:
            nonbg += 1
    return nonbg / float(n), len(buckets), nontrans / float(n), dom


def pixel_at(rgba, w, x, y):
    i = (int(y) * w + int(x)) * 4
    return rgba[i], rgba[i + 1], rgba[i + 2], rgba[i + 3]


def pixel_centroid(rgba, w, h, pred):
    sx = sy = cnt = 0.0
    for y in range(h):
        base = y * w * 4
        for x in range(w):
            r, g, b, a = rgba[base + x * 4 : base + x * 4 + 4]
            if pred(r, g, b, a):
                sx += x + 0.5
                sy += y + 0.5
                cnt += 1.0
    if cnt == 0:
        return None, 0
    return (sx / cnt, sy / cnt), int(cnt)


def bbox_of_opaque(rgba, w, h, min_alpha=128):
    minx = miny = 10**9
    maxx = maxy = -1
    for y in range(h):
        base = y * w * 4
        for x in range(w):
            if rgba[base + x * 4 + 3] >= min_alpha:
                if x < minx:
                    minx = x
                if x > maxx:
                    maxx = x
                if y < miny:
                    miny = y
                if y > maxy:
                    maxy = y
    return (minx, miny, maxx, maxy)



def items_sha(dl):
    """Canonical hash of evaluated draw items (independent of frame_q16 echo)."""
    return hashlib.sha256(
        json.dumps(dl["items"], sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def render_ir(ir, artboard=0, animation=None, frame_q16=0):
    dl = evaluate_artboard(ir, artboard, animation, frame_q16)
    raster = rr._get_raster()
    rgba = raster.render_drawlist(dl)
    w, h = rr.artboard_pixel_size(dl["width"], dl["height"])
    return rgba, w, h, dl


def render_scene_bytes(riv_bytes, animation=None, frame=0.0, artboard=0):
    riv = parse_riv(riv_bytes)
    assert riv.trailing_bytes == 0
    ir = compile_riv(riv)
    return render_ir(ir, artboard, animation, int(round(frame * 65536.0)))


# ---- synthetic .riv scene builder (also exercises the .riv encoder) --------


class Scene:
    """Build a minimal valid .riv stream in exact serialization/slot order."""

    def __init__(self, w=200.0, h=200.0, ox=0.0, oy=0.0, name="Test"):
        self.w, self.h = float(w), float(h)
        self.objects = [
            ("Backboard", {}),
            (
                "Artboard",
                {
                    "name": name,
                    "width": float(w),
                    "height": float(h),
                    "originX": float(ox),
                    "originY": float(oy),
                },
            ),
        ]
        self.slots = 1  # slot 0 = artboard

    def component(self, cls, **props):
        slot = self.slots
        self.slots += 1
        self.objects.append((cls, props))
        return slot

    def raw(self, cls, **props):
        self.objects.append((cls, props))

    def encode(self):
        return encode_riv_objects(self.objects)


def add_shape(sc, parent=0, x=100.0, y=100.0, **kw):
    return sc.component("Shape", parentId=parent, x=float(x), y=float(y), **kw)


def add_rect(sc, shape, x=0.0, y=0.0, w=100.0, h=100.0, radius=None, **kw):
    props = dict(parentId=shape, x=float(x), y=float(y), width=float(w), height=float(h))
    if radius is not None:
        props["cornerRadiusTL"] = float(radius)
    props.update(kw)
    return sc.component("Rectangle", **props)


def add_ellipse(sc, shape, x=0.0, y=0.0, w=100.0, h=100.0, **kw):
    return sc.component(
        "Ellipse", parentId=shape, x=float(x), y=float(y), width=float(w), height=float(h), **kw
    )


def add_solid_fill(sc, parent, argb):
    fill = sc.component("Fill", parentId=parent)
    sc.component("SolidColor", parentId=fill, colorValue=int(argb) & 0xFFFFFFFF)
    return fill


def add_linear_gradient_fill(sc, parent, start, end, stops):
    fill = sc.component("Fill", parentId=parent)
    grad = sc.component(
        "LinearGradient",
        parentId=fill,
        startX=float(start[0]),
        startY=float(start[1]),
        endX=float(end[0]),
        endY=float(end[1]),
    )
    for pos, argb in stops:
        sc.component("GradientStop", parentId=grad, colorValue=int(argb) & 0xFFFFFFFF, position=float(pos))
    return fill


def add_radial_gradient_fill(sc, parent, start, end, stops):
    fill = sc.component("Fill", parentId=parent)
    grad = sc.component(
        "RadialGradient",
        parentId=fill,
        startX=float(start[0]),
        startY=float(start[1]),
        endX=float(end[0]),
        endY=float(end[1]),
    )
    for pos, argb in stops:
        sc.component("GradientStop", parentId=grad, colorValue=int(argb) & 0xFFFFFFFF, position=float(pos))
    return fill


def add_points_path(sc, shape, vertices, closed=True):
    path = sc.component("PointsPath", parentId=shape, x=0.0, y=0.0, isClosed=closed)
    for v in vertices:
        cls = v[0]
        props = dict(v[1])
        props["parentId"] = path
        sc.component(cls, **props)
    return path


# ===========================================================================
# 1. Fixture manifest + exact .riv reader consumption
# ===========================================================================


def test_reader_and_fixtures(defs):
    print("\n=== 1. Fixture manifest + .riv reader byte-exact consumption ===")
    manifest = json.load(open(os.path.join(FIXTURES, "MANIFEST.json")))
    files = manifest["files"]
    assert len(files) >= 6, "need >= 6 real .riv fixtures"
    loaded = {}
    for entry in files:
        path = os.path.join(FIXTURES, entry["file"])
        data = open(path, "rb").read()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], f"sha mismatch {entry['file']}"
        assert len(data) == entry["size_bytes"]
        assert entry["source_url"].startswith("https://raw.githubusercontent.com/rive-app/rive-runtime/")
        riv = parse_riv(data, defs)
        assert riv.consumed_bytes == len(data), f"{entry['file']}: not fully consumed"
        assert riv.trailing_bytes == 0, f"{entry['file']}: {riv.trailing_bytes} trailing bytes"
        assert riv.major_version == 7, f"{entry['file']}: unexpected major {riv.major_version}"
        assert len(riv.objects) > 0 and len(riv.artboards) >= 1
        assert riv.class_histogram
        loaded[entry["file"]] = riv
        top = sorted(riv.class_histogram.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        abs_desc = ", ".join(
            f"{ab.name!r} {ab.width:g}x{ab.height:g} (origin {ab.origin_x:g},{ab.origin_y:g}; "
            f"{len(ab.animations)} anim, {len(ab.state_machines)} sm, {len(ab.slots)} slots)"
            for ab in riv.artboards
        )
        print(
            f"  {entry['file']:38s} {len(data):6d}B v{riv.major_version}.{riv.minor_version} "
            f"fid={riv.file_id:<7d} consumed={riv.consumed_bytes}/{riv.total_bytes} "
            f"objects={len(riv.objects):4d} artboards=[{abs_desc}]"
        )
        print(f"      top core classes: {', '.join(f'{k}:{v}' for k, v in top)}")
    # malformed input must raise RivFormatError cleanly (never loop/hang)
    for bad in [b"", b"RIV", b"RIVE", b"RIVE\x07", b"NOPE\x07\x00\x00"]:
        try:
            parse_riv(bad, defs)
            raise AssertionError(f"malformed input accepted: {bad!r}")
        except RivFormatError:
            pass
    # truncated stream that cuts inside a property value raises cleanly
    tiny = encode_riv_objects(
        [("Backboard", {}), ("Artboard", {"name": "TruncatedTest", "width": 200.0, "height": 100.0})]
    )
    parse_riv(tiny, defs)  # sanity: complete stream parses
    for cut in [len(tiny) - 1, len(tiny) - 2, len(tiny) - 5]:
        try:
            parse_riv(tiny[:cut], defs)
            raise AssertionError(f"truncated .riv accepted at cut {cut}/{len(tiny)}")
        except RivFormatError:
            pass
    # truncating a real file mid-value (drop last byte) must also raise
    raw = open(os.path.join(FIXTURES, files[0]["file"]), "rb").read()
    raised = 0
    for cut in [len(raw) - 1, len(raw) - 3, len(raw) - 7]:
        try:
            r = parse_riv(raw[:cut], defs)
            # only acceptable if the cut landed exactly on an object boundary
            assert r.consumed_bytes == cut and r.trailing_bytes == 0
        except RivFormatError:
            raised += 1
    assert raised >= 1, "expected at least one mid-object truncation to raise" 
    # absurd varuint (11 x 0x80 + ...) must raise RivFormatError
    try:
        parse_riv(b"RIVE" + b"\x80" * 12 + b"\x00" * 8, defs)
        raise AssertionError("overlong varuint accepted")
    except RivFormatError:
        pass
    print("  malformed/truncated streams raise RivFormatError cleanly: OK")
    return loaded


# ===========================================================================
# 2. Metadata
# ===========================================================================


def test_metadata():
    print("\n=== 2. Metadata (get_rive_metadata / get_artboard_size) ===")
    files = sorted(glob.glob(os.path.join(FIXTURES, "*.riv")))
    total_anims = 0
    files_with_duration = 0
    for path in files:
        name = os.path.basename(path)
        md = rr.get_rive_metadata(path)
        assert md["major_version"] == 7
        assert md["sha256"] == hashlib.sha256(open(path, "rb").read()).hexdigest()
        assert md["default_artboard"] == md["artboards"][0]["name"]
        for ab in md["artboards"]:
            assert ab["width"] > 0 and ab["height"] > 0
            pw, ph = rr.get_artboard_pixel_size(path, ab["name"])
            assert (pw, ph) == (math.ceil(ab["width"] - 1e-6), math.ceil(ab["height"] - 1e-6))
            assert rr.get_artboard_size(path, ab["name"]) == (ab["width"], ab["height"])
            assert ab["origin_x"] in (0.0, 0.5) and ab["origin_y"] in (0.0, 0.5)
            for anim in ab["animations"]:
                total_anims += 1
                assert anim["fps"] > 0
                assert anim["duration_in_frames"] > 0
                assert abs(anim["duration_in_seconds"] - anim["duration_in_frames"] / float(anim["fps"])) < 1e-12
                assert anim["loop"] in ("oneShot", "loop", "pingPong")
                if anim["duration_in_frames"] > 0:
                    files_with_duration += 1
            if ab["animations"]:
                print(
                    f"  {name:38s} ab={ab['name']!r:16s} {ab['width']:g}x{ab['height']:g} "
                    f"anims={[(a['name'], a['duration_in_frames'], round(a['duration_in_seconds'], 3), a['fps'], a['loop']) for a in ab['animations'][:3]]}"
                    f"{' ...' if len(ab['animations'])>3 else ''} sm={len(ab['state_machines'])}"
                )
        # file-level metadata via load_riv wrapper
        md2 = rr.load_riv(path).get_rive_metadata()
        assert md2["ir_sha256"] == md["ir_sha256"]
    assert total_anims >= 4
    assert files_with_duration >= 4, f"expected >= 4 files with LinearAnimation duration>0, got {files_with_duration}"
    assert len(files) == 12
    print(f"  total animations={total_anims}, files with timed LinearAnimation={files_with_duration}, files={len(files)}: OK")
    return files


# ===========================================================================
# 3. Visual non-blank & multi-color rendering
# ===========================================================================

# Per-file render plan: (file, artboard_selector, animation_selector, tag)
VISUAL_PLAN = [
    ("coin.riv", 0, "Vertical", "f0"),
    ("fix_rectangle.riv", 0, "Untitled 1", "f0"),
    ("juice.riv", 0, "walk", "f0"),
    ("off_road_car.riv", 0, "idle", "f0"),
    ("popsicle_loader.riv", 0, "Bite_5", "f0"),
    ("solar-system.riv", 0, "Orbits", "f0"),
    ("rocket.riv", 0, None, "static"),
    ("shapetest.riv", 0, None, "static"),
    ("two_artboards.riv", 1, None, "ab1"),
    ("color_passthrough_test.riv", 0, None, "static"),
    ("artboard_opacity_and_transform_test.riv", 1, "Timeline 1", "ab1_f0"),
]


def test_visual_rendering():
    print("\n=== 3. Visual non-blank & multi-color rendering ===")
    center_ok = 0
    paths = []
    for fname, ab_sel, anim_sel, tag in VISUAL_PLAN:
        path = os.path.join(FIXTURES, fname)
        out_png = os.path.join(OUT_DIR, f"{fname[:-4]}_{tag}.png")
        info = rr.render_still_png(path, 0, out_png, artboard=ab_sel, animation=anim_sel)
        w_png, h_png = rr.read_png_size(out_png)
        assert (w_png, h_png) == (info["width"], info["height"])
        dw, dh, rgba = decode_png_rgba(out_png)
        assert (dw, dh) == (w_png, h_png)
        assert len(rgba) == dw * dh * 4
        nonbg, buckets, nontrans, dom = png_pixel_stats(rgba, dw, dh)
        assert nonbg > 0.02, f"{fname}: non-background coverage {nonbg:.3f} <= 2%"
        assert buckets >= 3, f"{fname}: only {buckets} color buckets"
        assert nontrans > 0.01, f"{fname}: transparent frame ({nontrans:.3f} opaque)"
        cpx = pixel_at(rgba, dw, dw // 2, dh // 2)
        ckey = ("t",) if cpx[3] == 0 else (cpx[0] // 32, cpx[1] // 32, cpx[2] // 32, cpx[3] // 32)
        if ckey != dom:
            center_ok += 1
        print(
            f"  {fname:38s} {dw}x{dh} items={info['items']:3d} nonbg={nonbg*100:5.1f}% "
            f"buckets={buckets:3d} opaque={nontrans*100:5.1f}% center={cpx[:3]} -> {out_png}"
        )
        paths.append(out_png)
    assert center_ok >= len(VISUAL_PLAN) // 2 + 1, f"center-of-artboard blank across too many files ({center_ok}/{len(VISUAL_PLAN)})"
    # lock_icon_demo is a tiny 0.5-scaled icon (0.6% coverage) — still non-blank & colorful
    out_png = os.path.join(OUT_DIR, "lock_icon_demo_f0.png")
    info = rr.render_still_png(os.path.join(FIXTURES, "lock_icon_demo.riv"), 0, out_png, artboard=0, animation="IdleClosed")
    dw, dh, rgba = decode_png_rgba(out_png)
    nonbg, buckets, nontrans, _ = png_pixel_stats(rgba, dw, dh)
    assert nonbg > 0.002 and buckets >= 3 and nontrans > 0.5
    print(f"  lock_icon_demo.riv                     {dw}x{dh} nonbg={nonbg*100:.1f}% buckets={buckets} (tiny icon) -> {out_png}")
    paths.append(out_png)
    print(f"  center non-dominant in {center_ok}/{len(VISUAL_PLAN)} visual-plan files: OK")
    return paths


# ===========================================================================
# 4. Animation & fixed-step correctness
# ===========================================================================


def test_keyframe_math():
    print("\n=== 4a. Keyframe interpolation math (synthetic RiveIR tracks) ===")
    # linear double 0 @0 -> 100 @10
    lin = {
        "target": 0,
        "prop_key": 13,
        "prop": "x",
        "type": "double",
        "frames": [0, 10],
        "values": [0.0, 100.0],
        "interp": [1, 1],
        "interps": [None, None],
    }
    assert abs(eval_keyframe_track(lin, 5.0) - 50.0) < 1e-6
    assert abs(eval_keyframe_track(lin, 4.9) - 49.0) < 1e-6
    assert eval_keyframe_track(lin, -3.0) == 0.0
    assert eval_keyframe_track(lin, 10.0) == 100.0
    assert eval_keyframe_track(lin, 99.0) == 100.0
    print("  linear double: t=5 -> 50.0, t=4.9 -> 49.0, clamped endpoints: OK")

    # hold keyframe
    hold = dict(lin, interp=[0, 1])
    assert eval_keyframe_track(hold, 4.9) == 0.0
    assert eval_keyframe_track(hold, 5.0) == 0.0
    assert eval_keyframe_track(hold, 9.999) == 0.0
    assert eval_keyframe_track(hold, 10.0) == 100.0
    print("  hold keyframe: t=4.9 -> 0.0, t=10.0 -> 100.0: OK")

    # cubic-bezier ease-in-out symmetric (0.42, 0, 0.58, 1)
    ease = {
        "kind": "cubic",
        "x1": 0.42,
        "y1": 0.0,
        "x2": 0.58,
        "y2": 1.0,
    }
    cubic = dict(lin, interp=[2, 2], interps=[dict(ease), dict(ease)])
    v5 = eval_keyframe_track(cubic, 5.0)
    assert abs(v5 - 50.0) < 1e-6, f"cubic symmetric midpoint {v5} != 50"
    v_a = eval_keyframe_track(cubic, 2.5)
    v_b = eval_keyframe_track(cubic, 7.5)
    assert abs((v_a + v_b) - 100.0) < 1e-6, "cubic symmetry failed"
    assert 0.0 < v_a < 25.0, f"ease-in-out at t=2.5 should be below linear (got {v_a})"
    # monotonic ease-in (0.42, 0, 1, 1)
    ease_in = {"kind": "cubic", "x1": 0.42, "y1": 0.0, "x2": 1.0, "y2": 1.0}
    cubic_in = dict(lin, interp=[2, 2], interps=[dict(ease_in), dict(ease_in)])
    vals = [eval_keyframe_track(cubic_in, t) for t in (1.0, 2.0, 5.0, 8.0, 9.0)]
    assert all(vals[i] < vals[i + 1] for i in range(4))
    assert 0.0 < vals[2] < 35.0, f"ease-in at midpoint should be well below linear 50, got {vals[2]}"
    assert abs(cubic_ease_factor(0.42, 0.0, 0.58, 1.0, 0.5) - 0.5) < 1e-9
    print(f"  cubic bezier (0.42,0,0.58,1): t=5 -> {v5:.6f}; symmetry ({v_a:.3f}+{v_b:.3f})=100; ease-in midpoint={vals[2]:.3f}: OK")

    # colour interpolation red -> blue at half
    col = {
        "target": 0,
        "prop_key": 37,
        "prop": "colorValue",
        "type": "color",
        "frames": [0, 10],
        "values": [0xFFFF0000, 0xFF0000FF],
        "interp": [1, 1],
        "interps": [None, None],
    }
    mid = eval_keyframe_track(col, 5.0)
    a, r, g, b = color_channels(mid)
    assert a == 255 and abs(r - 128) <= 2 and g == 0 and abs(b - 128) <= 2, f"color half = {mid:#010x}"
    assert color_lerp(0xFFFF0000, 0xFF0000FF, 0.5) == mid
    print(f"  colour red->blue @ half = ARGB(0x{mid:08X}) channels=({a},{r},{g},{b}): OK")

    # discrete bool / uint hold (no fractional blend)
    bl = {
        "target": 0,
        "prop_key": 41,
        "prop": "isVisible",
        "type": "bool",
        "frames": [0, 10],
        "values": [False, True],
        "interp": [1, 1],
        "interps": [None, None],
    }
    assert eval_keyframe_track(bl, 4.9) is False
    assert eval_keyframe_track(bl, 9.999) is False
    assert eval_keyframe_track(bl, 10.0) is True
    u = {
        "target": 0,
        "prop_key": 59,
        "prop": "loopValue",
        "type": "uint",
        "frames": [0, 10],
        "values": [0, 5],
        "interp": [1, 1],
        "interps": [None, None],
    }
    assert eval_keyframe_track(u, 7.0) == 0
    assert eval_keyframe_track(u, 9.99) == 0
    assert eval_keyframe_track(u, 10.0) == 5
    print("  discrete bool/uint hold at keyframe boundary (no fractional blend): OK")


def test_real_animation_motion():
    print("\n=== 4b. Real animated .riv files: keyed tracks move pixels ===")
    defs = load_definitions()
    candidates = []
    for path in sorted(glob.glob(os.path.join(FIXTURES, "*.riv"))):
        riv = parse_riv(open(path, "rb").read(), defs)
        for ab in riv.artboards:
            for anim in ab.animations:
                tracks = sum(len(ko.properties) for ko in anim.keyed_objects)
                kfs = sum(len(kp.keyframes) for ko in anim.keyed_objects for kp in ko.properties)
                if tracks > 0 and kfs > 0 and anim.duration > 0:
                    candidates.append((os.path.basename(path), ab.name, anim.name, tracks, kfs, anim.duration))
    print(f"  files/animations with non-empty KeyedProperty tracks: {len(candidates)}")
    assert len(candidates) >= 2
    animated_files = {c[0] for c in candidates}
    assert len(animated_files) >= 4, f"expected >= 4 files with keyed animations, got {sorted(animated_files)}"

    proof_files = [
        ("fix_rectangle.riv", 0, "Untitled 1"),
        ("popsicle_loader.riv", 0, "Bite_5"),
        ("rocket.riv", 0, "Press"),
        ("juice.riv", 0, "walk"),
    ]
    for fname, ab, aname in proof_files:
        path = os.path.join(FIXTURES, fname)
        md = rr.get_rive_metadata(path)
        anim_md = [a for a in md["artboards"][ab]["animations"] if a["name"] == aname][0]
        d = anim_md["duration_in_frames"]
        assert anim_md["keyed_tracks"] > 0 and anim_md["keyframes"] > 0
        f_set = [0, d // 4, d // 2, (3 * d) // 4]
        draw_shas = []
        pix_shas = []
        for f in f_set:
            rgba, w, h, dl = render_ir(rr.load_riv(path).ir, ab, aname, f * 65536)
            draw_shas.append(drawlist_sha256(dl))
            pix_shas.append(hashlib.sha256(rgba).hexdigest())
        assert len(set(draw_shas)) >= 2, f"{fname}/{aname}: drawlist does not change across frames"
        assert pix_shas[0] != pix_shas[2], f"{fname}/{aname}: frame 0 and mid frame pixels identical"
        print(
            f"  {fname:24s} anim={aname!r:14s} dur={d:3d}f tracks={anim_md['keyed_tracks']:3d} kf={anim_md['keyframes']:3d} "
            f"distinct_drawlists={len(set(draw_shas))}/4 pix0={pix_shas[0][:12]} pixMid={pix_shas[2][:12]} DIFF=OK"
        )

    # loop wrap: frame 0 == frame duration bit-identical for loop_value == 1
    print("\n=== 4c. Loop wrap bit-identity (loop_value=1) ===")
    for fname, ab, aname in [
        ("popsicle_loader.riv", 0, "Idle"),
        ("lock_icon_demo.riv", 0, "Example"),
        ("solar-system.riv", 0, "Orbits"),
    ]:
        path = os.path.join(FIXTURES, fname)
        md = rr.get_rive_metadata(path)
        anim_md = [a for a in md["artboards"][ab]["animations"] if a["name"] == aname][0]
        assert anim_md["loop"] == "loop" and anim_md["loop_value"] == 1
        d = anim_md["duration_in_frames"]
        ir = rr.load_riv(path).ir
        a0 = render_ir(ir, ab, aname, 0)[0]
        ad = render_ir(ir, ab, aname, d * 65536)[0]
        assert a0 == ad, f"{fname}/{aname}: frame 0 != frame duration ({d})"
        for k in (3, 7, 13):
            if k < d:
                ak = render_ir(ir, ab, aname, k * 65536)[0]
                adk = render_ir(ir, ab, aname, (d + k) * 65536)[0]
                assert ak == adk, f"{fname}/{aname}: frame {k} != {d + k}"
        print(f"  {fname:24s} anim={aname!r:10s} loop: frame0 == frame{d} bit-identical RGBA; frame k == k+{d}: OK")

    # oneShot clamp: frame > duration equals frame == duration
    ir = rr.load_riv(os.path.join(FIXTURES, "coin.riv")).ir
    coin_md = rr.get_rive_metadata(os.path.join(FIXTURES, "coin.riv"))
    assert coin_md["artboards"][0]["animations"][0]["loop_value"] == 0
    end_rgba = render_ir(ir, 0, "Vertical", 60 * 65536)[0]
    beyond_rgba = render_ir(ir, 0, "Vertical", 999 * 65536)[0]
    assert end_rgba == beyond_rgba
    print("  oneShot clamp: frame 999 == frame duration for coin/Vertical: OK")

    # pingPong triangle wave: frame d+x == frame d-x (mirror)
    ir = rr.load_riv(os.path.join(FIXTURES, "fix_rectangle.riv")).ir
    md = rr.get_rive_metadata(os.path.join(FIXTURES, "fix_rectangle.riv"))
    assert md["artboards"][0]["animations"][0]["loop_value"] == 2
    d = 20
    for x in (2, 5, 8):
        dl_a = evaluate_artboard(ir, 0, "Untitled 1", (d - x) * 65536)
        dl_b = evaluate_artboard(ir, 0, "Untitled 1", (d + x) * 65536)
        assert items_sha(dl_a) == items_sha(dl_b), f"pingPong mirror failed at d±{x}"
    dl_0 = evaluate_artboard(ir, 0, "Untitled 1", 0)
    dl_2d = evaluate_artboard(ir, 0, "Untitled 1", 2 * d * 65536)
    dl_d = evaluate_artboard(ir, 0, "Untitled 1", d * 65536)
    dl_3d = evaluate_artboard(ir, 0, "Untitled 1", 3 * d * 65536)
    assert items_sha(dl_0) == items_sha(dl_2d), "pingPong: frame 2d should equal frame 0"
    assert items_sha(dl_d) == items_sha(dl_3d), "pingPong: frame 3d should equal frame d"
    assert abs(dl_d["local_frame"] - d) < 1e-6 and abs(dl_2d["local_frame"]) < 1e-6
    print(f"  pingPong triangle wave: frame d±x mirrored; frame 2d == 0, frame 3d == d (fix_rectangle/Untitled 1): OK")

    # work area: off_road_car 'bouncing' enableWorkArea [60,240], duration 300, loop=1
    ir = rr.load_riv(os.path.join(FIXTURES, "off_road_car.riv")).ir
    md = rr.get_rive_metadata(os.path.join(FIXTURES, "off_road_car.riv"))
    b = [a for a in md["artboards"][0]["animations"] if a["name"] == "bouncing"][0]
    assert b["enable_work_area"] is True and b["work_start"] == 60 and b["work_end"] == 240 and b["loop_value"] == 1
    span = b["work_end"] - b["work_start"]
    dl_start = evaluate_artboard(ir, 0, "bouncing", 60 * 65536)
    dl_wrap = evaluate_artboard(ir, 0, "bouncing", (60 + span) * 65536)
    dl_wrap2 = evaluate_artboard(ir, 0, "bouncing", (60 + 2 * span) * 65536)
    assert items_sha(dl_start) == items_sha(dl_wrap) == items_sha(dl_wrap2)
    assert abs(dl_start["local_frame"] - 60.0) < 1e-6
    print(f"  work area [60,240] loop: frames 60, 300, 540 wrap to identical drawlist (local={dl_start['local_frame']}): OK")
    return candidates


def test_order_independence():
    print("\n=== 4d. Stateless / order-independent determinism (out-of-order vs sorted) ===")
    order = [7, 0, 3, 1, 9, 2]
    for fname, ab, aname in [
        ("fix_rectangle.riv", 0, "Untitled 1"),
        ("popsicle_loader.riv", 0, "Bite_5"),
        ("off_road_car.riv", 0, "idle"),
    ]:
        path = os.path.join(FIXTURES, fname)
        f = rr.load_riv(path)
        # evaluate in scrambled order and sorted order, compare per-frame hashes
        scrambled_draw = {}
        scrambled_pix = {}
        raster = rr._get_raster()
        for fr in order:
            dl = evaluate_artboard(f.ir, ab, aname, fr * 65536)
            scrambled_draw[fr] = drawlist_sha256(dl)
            scrambled_pix[fr] = hashlib.sha256(raster.render_drawlist(dl)).hexdigest()
        for fr in sorted(order):
            dl = evaluate_artboard(f.ir, ab, aname, fr * 65536)
            assert drawlist_sha256(dl) == scrambled_draw[fr], f"{fname}: drawlist differs for frame {fr}"
            assert hashlib.sha256(raster.render_drawlist(dl)).hexdigest() == scrambled_pix[fr], f"{fname}: pixels differ for frame {fr}"
        assert len(set(scrambled_pix.values())) >= 2
        print(
            f"  {fname:24s} order {order} == sorted [0,1,2,3,7,9]: drawlist & RGBA bit-identical "
            f"(unique pix={len(set(scrambled_pix.values()))}/6): OK"
        )

    # repeated OS process runs produce identical PNG SHA-256
    out_a = os.path.join(OUT_DIR, "det_proc_a.png")
    out_b = os.path.join(OUT_DIR, "det_proc_b.png")
    code = (
        "import sys; sys.path.insert(0, %r); import rive_runtime as rr; "
        "rr.render_still_png(%r, 3, %r, artboard=0, animation='Untitled 1')"
    ) % (HERE, os.path.join(FIXTURES, "fix_rectangle.riv"), out_a)
    code_b = code.replace(repr(out_a), repr(out_b))
    for c in (code, code_b):
        res = subprocess.run([sys.executable, "-c", c], capture_output=True, text=True, cwd=HERE)
        assert res.returncode == 0, res.stderr
    sha_a = hashlib.sha256(open(out_a, "rb").read()).hexdigest()
    sha_b = hashlib.sha256(open(out_b, "rb").read()).hexdigest()
    info = rr.render_still_png(os.path.join(FIXTURES, "fix_rectangle.riv"), 3, os.path.join(OUT_DIR, "det_proc_c.png"), artboard=0, animation="Untitled 1")
    sha_c = hashlib.sha256(open(os.path.join(OUT_DIR, "det_proc_c.png"), "rb").read()).hexdigest()
    assert sha_a == sha_b == sha_c, f"cross-process PNG sha mismatch: {sha_a} {sha_b} {sha_c}"
    print(f"  repeated process PNG SHA-256 identical across 3 runs: {sha_a[:16]}...: OK")


# ===========================================================================
# 5. Synthetic scene: hierarchy, shapes, vertices, paint, gradients,
#    RIVIR1 serialization round-trip, and .riv encoder -> reader round-trip
# ===========================================================================


def test_ir_serialization_roundtrip():
    print("\n=== 5a. RiveIR binary serialization (RIVIR1) round-trip ===")
    for path in sorted(glob.glob(os.path.join(FIXTURES, "*.riv"))):
        riv = parse_riv(open(path, "rb").read())
        ir = compile_riv(riv)
        blob = serialize_ir(ir)
        assert blob[:6] == b"RIVIR1"
        ir2 = deserialize_ir(blob)
        assert ir.canonical_json() == ir2.canonical_json(), f"{path}: canonical JSON differs"
        assert ir.sha256() == ir2.sha256()
        assert serialize_ir(ir2) == blob, f"{path}: re-serialized bytes differ"
        print(f"  {os.path.basename(path):38s} ir={len(blob):6d}B sha256={ir.sha256()[:16]}... byte-identical round-trip: OK")


def test_synthetic_shapes():
    print("\n=== 5b. Synthetic .riv writer -> reader round-trip + shape/hierarchy/paint unit tests ===")

    # 5b.1 ---------- rectangle: sharp vs rounded corners, centroid, roundtrip
    def rect_scene(radius):
        sc = Scene(200, 200)
        shape = add_shape(sc, 0, x=100.0, y=100.0)
        add_rect(sc, shape, 0.0, 0.0, 120.0, 80.0, radius=radius)
        add_solid_fill(sc, shape, 0xFFFF0000)
        return sc

    sharp_bytes = rect_scene(0.0).encode()
    round_bytes = rect_scene(30.0).encode()
    # field-level reader sanity on our own encoded stream
    parsed = parse_riv(round_bytes)
    assert parsed.consumed_bytes == len(round_bytes) and parsed.trailing_bytes == 0
    assert parsed.class_histogram.get("Rectangle") == 1 and parsed.class_histogram.get("SolidColor") == 1
    ab0 = parsed.artboards[0]
    assert ab0.name == "Test" and ab0.width == 200.0 and ab0.height == 200.0
    rect_obj = [s for s in ab0.slots if s.class_name == "Rectangle"][0]
    assert rect_obj.props["width"] == 120.0 and rect_obj.props["height"] == 80.0
    assert rect_obj.props["cornerRadiusTL"] == 30.0
    print("  .riv encoder -> reader round-trip: Artboard/Rectangle/Fill/SolidColor parsed byte-exact: OK")

    rgba_s, w, h, _ = render_scene_bytes(sharp_bytes)
    rgba_r, _, _, _ = render_scene_bytes(round_bytes)
    # interior red
    assert pixel_at(rgba_s, w, 100, 100) == (255, 0, 0, 255)
    assert pixel_at(rgba_r, w, 100, 100) == (255, 0, 0, 255)
    # sharp rect spans x in [40,160], y in [60,140]; pixel (42,62) is inside sharp, outside rounded(r=30)
    assert pixel_at(rgba_s, w, 42, 62)[3] == 255, "sharp rect corner should be opaque"
    assert pixel_at(rgba_r, w, 42, 62)[3] == 0, "rounded rect corner should be clipped"
    assert pixel_at(rgba_r, w, 100, 62)[3] == 255, "rounded rect top middle should be filled"
    cen_s, area_s = pixel_centroid(rgba_s, w, h, lambda r, g, b, a: a > 128 and r > 200)
    cen_r, area_r = pixel_centroid(rgba_r, w, h, lambda r, g, b, a: a > 128 and r > 200)
    assert abs(cen_s[0] - 100.0) <= 1.5 and abs(cen_s[1] - 100.0) <= 1.5
    assert abs(cen_r[0] - 100.0) <= 1.5 and abs(cen_r[1] - 100.0) <= 1.5
    assert abs(area_s - 120 * 80) / (120 * 80) < 0.02
    assert area_r < area_s and area_r > 0.85 * area_s
    print(f"  rounded rect (r=30) clips corner pixel (42,62) vs sharp opaque; centroid=({cen_s[0]:.1f},{cen_s[1]:.1f}); area sharp={area_s} rounded={area_r}: OK")

    # 5b.2 ---------- ellipse aspect ratio
    sc = Scene(200, 200)
    shape = add_shape(sc, 0, x=100.0, y=100.0)
    add_ellipse(sc, shape, 0.0, 0.0, 160.0, 60.0)
    add_solid_fill(sc, shape, 0xFF0000FF)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    assert pixel_at(rgba, w, 160, 100) == (0, 0, 255, 255)
    assert pixel_at(rgba, w, 100, 125)[3] == 255
    assert pixel_at(rgba, w, 100, 140)[3] == 0, "outside ellipse vertically"
    assert pixel_at(rgba, w, 190, 100)[3] == 0, "outside ellipse horizontally"
    cen, area = pixel_centroid(rgba, w, h, lambda r, g, b, a: a > 128 and b > 200)
    bbox = bbox_of_opaque(rgba, w, h)
    bw, bh = bbox[2] - bbox[0] + 1, bbox[3] - bbox[1] + 1
    assert bw > 2.2 * bh, f"ellipse aspect ratio wrong: bbox {bw}x{bh}"
    assert abs(area / float(bw * bh) - math.pi / 4.0) < 0.04
    assert abs(cen[0] - 100.0) <= 1.5 and abs(cen[1] - 100.0) <= 1.5
    print(f"  ellipse 160x60: bbox {bw}x{bh} (aspect {bw/bh:.2f}), area/bbox={area/(bw*bh):.3f} (pi/4=0.785), centroid=({cen[0]:.1f},{cen[1]:.1f}): OK")

    # 5b.3 ---------- triangle
    sc = Scene(200, 200)
    shape = add_shape(sc, 0, x=100.0, y=100.0)
    sc.component("Triangle", parentId=shape, x=0.0, y=0.0, width=100.0, height=100.0)
    add_solid_fill(sc, shape, 0xFF00FF00)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    # vertices: (100,50), (150,150), (50,150)
    assert pixel_at(rgba, w, 100, 130)[3] == 255, "inside triangle bottom center"
    assert pixel_at(rgba, w, 100, 55)[3] == 255, "inside triangle near apex"
    assert pixel_at(rgba, w, 60, 65)[3] == 0, "top-left outside triangle"
    assert pixel_at(rgba, w, 140, 65)[3] == 0, "top-right outside triangle"
    cen, area = pixel_centroid(rgba, w, h, lambda r, g, b, a: a > 128 and g > 200)
    assert abs(cen[0] - 100.0) <= 1.5 and abs(cen[1] - (100.0 + 50.0 / 3.0)) <= 1.5, f"triangle centroid {cen}"
    assert abs(area - 0.5 * 100 * 100) / (0.5 * 100 * 100) < 0.03
    print(f"  triangle 100x100: centroid=({cen[0]:.1f},{cen[1]:.1f}) expected ~(100,116.7); area={area} (~5000): OK")

    # 5b.4 ---------- PointsPath closed diamond (straight vertices)
    sc = Scene(200, 200)
    shape = add_shape(sc, 0, x=100.0, y=100.0)
    add_points_path(
        sc,
        shape,
        [
            ("StraightVertex", {"x": 0.0, "y": -40.0}),
            ("StraightVertex", {"x": 30.0, "y": 0.0}),
            ("StraightVertex", {"x": 0.0, "y": 40.0}),
            ("StraightVertex", {"x": -30.0, "y": 0.0}),
        ],
        closed=True,
    )
    add_solid_fill(sc, shape, 0xFFFFFF00)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    assert pixel_at(rgba, w, 100, 100)[3] == 255, "center inside diamond"
    assert pixel_at(rgba, w, 120, 100)[3] == 255, "inside diamond right of center"
    assert pixel_at(rgba, w, 130, 70)[3] == 0, "outside diamond top-right"
    cen, area = pixel_centroid(rgba, w, h, lambda r, g, b, a: a > 128 and r > 200 and b < 50)
    # diamond area = 0.5 * 80 * 60 = 2400
    assert abs(area - 2400) / 2400.0 < 0.05, f"diamond area {area}"
    assert abs(cen[0] - 100.0) <= 1.5 and abs(cen[1] - 100.0) <= 1.5
    print(f"  PointsPath closed diamond (4 straight vertices): area={area} (~2400), centroid=({cen[0]:.1f},{cen[1]:.1f}): OK")

    # 5b.5 ---------- PointsPath closed cubic circle-like blob (CubicDetachedVertex)
    k = 0.5522847498 * 40.0
    verts = [
        (
            "CubicDetachedVertex",
            {"x": 0.0, "y": -40.0, "inRotation": math.pi, "inDistance": k, "outRotation": 0.0, "outDistance": k},
        ),
        (
            "CubicDetachedVertex",
            {"x": 40.0, "y": 0.0, "inRotation": -math.pi / 2, "inDistance": k, "outRotation": math.pi / 2, "outDistance": k},
        ),
        (
            "CubicDetachedVertex",
            {"x": 0.0, "y": 40.0, "inRotation": 0.0, "inDistance": k, "outRotation": math.pi, "outDistance": k},
        ),
        (
            "CubicDetachedVertex",
            {"x": -40.0, "y": 0.0, "inRotation": math.pi / 2, "inDistance": k, "outRotation": -math.pi / 2, "outDistance": k},
        ),
    ]
    sc = Scene(200, 200)
    shape = add_shape(sc, 0, x=100.0, y=100.0)
    add_points_path(sc, shape, verts, closed=True)
    add_solid_fill(sc, shape, 0xFF00FFFF)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    assert pixel_at(rgba, w, 100, 100)[3] == 255
    assert pixel_at(rgba, w, 135, 100)[3] == 255, "inside cubic blob at +35px"
    assert pixel_at(rgba, w, 145, 100)[3] == 0, "outside cubic blob at +45px"
    assert pixel_at(rgba, w, 132, 132)[3] == 0, "outside cubic blob corner"
    cen, area = pixel_centroid(rgba, w, h, lambda r, g, b, a: a > 128 and g > 200 and r < 80)
    expect = math.pi * 40.0 * 40.0
    assert abs(area - expect) / expect < 0.04, f"cubic blob area {area} vs {expect}"
    print(f"  PointsPath closed cubic blob (CubicDetachedVertex handles): area={area} (pi*r^2={expect:.0f}): OK")

    # 5b.6 ---------- parent group offset + scale + rotation
    sc = Scene(200, 200)
    node = sc.component("Node", parentId=0, x=80.0, y=100.0, scaleX=2.0, scaleY=2.0)
    shape = add_shape(sc, node, x=10.0, y=0.0)
    add_rect(sc, shape, 0.0, 0.0, 20.0, 20.0)
    add_solid_fill(sc, shape, 0xFFFF0000)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    cen, area = pixel_centroid(rgba, w, h, lambda r, g, b, a: a > 128 and r > 200)
    # parent (80,100) scale 2 * child (10,0) -> (100,100); rect 20x20 scaled by 2 -> 40x40 = 1600px
    assert abs(cen[0] - 100.0) <= 2.0 and abs(cen[1] - 100.0) <= 2.0, f"scaled child centroid {cen}"
    assert abs(area - 1600) / 1600.0 < 0.06, f"scaled child area {area}"
    bbox = bbox_of_opaque(rgba, w, h)
    assert (bbox[2] - bbox[0] + 1, bbox[3] - bbox[1] + 1) == (40, 40) or abs((bbox[2] - bbox[0] + 1) - 40) <= 1
    print(f"  parent offset+scale: child rect centroid=({cen[0]:.1f},{cen[1]:.1f}) expected (100,100); area={area} (~1600), bbox={bbox}: OK")

    # rotation: parent at (80,100) rotated 90deg, child at local (10,0) -> world (80,110)
    sc = Scene(200, 200)
    node = sc.component("Node", parentId=0, x=80.0, y=100.0, rotation=math.pi / 2.0)
    shape = add_shape(sc, node, x=10.0, y=0.0)
    add_rect(sc, shape, 0.0, 0.0, 16.0, 16.0)
    add_solid_fill(sc, shape, 0xFFFF0000)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    cen, area = pixel_centroid(rgba, w, h, lambda r, g, b, a: a > 128 and r > 200)
    assert abs(cen[0] - 80.0) <= 2.0 and abs(cen[1] - 110.0) <= 2.0, f"rotated child centroid {cen} expected (80,110)"
    print(f"  parent rotation 90deg: child centroid=({cen[0]:.1f},{cen[1]:.1f}) expected (80,110): OK")

    # 5b.7 ---------- opacity propagation (parent node opacity + shape opacity)
    sc = Scene(200, 200)
    node = sc.component("Node", parentId=0, x=100.0, y=100.0, opacity=0.5)
    shape = add_shape(sc, node, x=0.0, y=0.0)
    add_rect(sc, shape, 0.0, 0.0, 80.0, 80.0)
    add_solid_fill(sc, shape, 0xFFFF0000)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    r, g, b, a = pixel_at(rgba, w, 100, 100)
    assert (r, g, b) == (255, 0, 0) and abs(a - 128) <= 3, f"parent opacity 0.5 alpha={a} rgb=({r},{g},{b})"
    # shape own opacity 0.25 (multiplied with node 0.5 -> 0.125 -> alpha ~32)
    sc = Scene(200, 200)
    node = sc.component("Node", parentId=0, x=100.0, y=100.0, opacity=0.5)
    shape = add_shape(sc, node, x=0.0, y=0.0, opacity=0.25)
    add_rect(sc, shape, 0.0, 0.0, 80.0, 80.0)
    add_solid_fill(sc, shape, 0xFFFF0000)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    r, g, b, a = pixel_at(rgba, w, 100, 100)
    assert abs(a - 32) <= 3, f"multiplied opacity alpha={a} expected ~32"
    print(f"  opacity: node 0.5 -> alpha={128}; node 0.5 * shape 0.25 -> alpha={a} (expected ~32): OK")

    # 5b.8 ---------- linear + radial gradients
    sc = Scene(200, 200)
    shape = add_shape(sc, 0, x=100.0, y=100.0)
    add_rect(sc, shape, 0.0, 0.0, 160.0, 60.0)
    add_linear_gradient_fill(
        sc, shape, (-80.0, 0.0), (80.0, 0.0), [(0.0, 0xFFFF0000), (1.0, 0xFF0000FF)]
    )
    ir = compile_riv(parse_riv(sc.encode()))
    rgba, w, h, dl = render_scene_bytes(sc.encode())
    left = pixel_at(rgba, w, 45, 100)
    mid = pixel_at(rgba, w, 100, 100)
    right = pixel_at(rgba, w, 155, 100)
    assert left[0] > left[2] + 100, f"linear gradient left should be reddish: {left}"
    assert right[2] > right[0] + 100, f"linear gradient right should be bluish: {right}"
    assert abs(mid[0] - mid[2]) <= 24 and mid[3] == 255, f"linear gradient midpoint should be purple: {mid}"
    # monotonic r decreasing across x
    rs = [pixel_at(rgba, w, x, 100)[0] for x in range(35, 166, 10)]
    assert all(rs[i] >= rs[i + 1] - 2 for i in range(len(rs) - 1)), f"gradient not monotonic: {rs}"
    print(f"  linear gradient red->blue: left={left[:3]} mid={mid[:3]} right={right[:3]}: OK")

    sc = Scene(200, 200)
    shape = add_shape(sc, 0, x=100.0, y=100.0)
    add_rect(sc, shape, 0.0, 0.0, 140.0, 140.0)
    add_radial_gradient_fill(
        sc, shape, (0.0, 0.0), (60.0, 0.0), [(0.0, 0xFFFF0000), (1.0, 0xFF0000FF)]
    )
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    c = pixel_at(rgba, w, 100, 100)
    edge = pixel_at(rgba, w, 100 + 65, 100 + 65)
    assert c[0] > c[2] + 60, f"radial gradient centre should be reddish: {c}"
    assert edge[2] > edge[0], f"radial gradient edge should be bluish: {edge}"
    print(f"  radial gradient red->blue: centre={c[:3]} corner={edge[:3]}: OK")

    # 5b.9 ---------- stroke rendering (thickness + cap)
    sc = Scene(200, 200)
    shape = add_shape(sc, 0, x=100.0, y=100.0)
    add_points_path(
        sc,
        shape,
        [
            ("StraightVertex", {"x": -60.0, "y": 0.0}),
            ("StraightVertex", {"x": 60.0, "y": 0.0}),
        ],
        closed=False,
    )
    stroke = sc.component("Stroke", parentId=shape, thickness=12.0)
    sc.component("SolidColor", parentId=stroke, colorValue=0xFF00FF00)
    rgba, w, h, _ = render_scene_bytes(sc.encode())
    assert pixel_at(rgba, w, 100, 100) == (0, 255, 0, 255), "on stroke line"
    assert pixel_at(rgba, w, 100, 104)[3] == 255, "within half thickness (6px)"
    assert pixel_at(rgba, w, 100, 110)[3] == 0, "outside thickness"
    print("  stroke thickness=12 horizontal line: on-line opaque, 4px offset opaque, 10px offset clear: OK")


def test_synthetic_animation():
    print("\n=== 5c. Synthetic .riv animation: linear / cubic / hold / loop round-trip ===")

    def build():
        sc = Scene(200, 200)
        shape = add_shape(sc, 0, x=100.0, y=100.0)
        add_rect(sc, shape, 0.0, 0.0, 20.0, 20.0)
        add_solid_fill(sc, shape, 0xFFFF0000)
        # Move: linear double x 20 -> 120 over frames 0..10
        sc.raw("LinearAnimation", name="Move", fps=60, duration=10, loopValue=0)
        sc.raw("KeyedObject", objectId=shape)
        sc.raw("KeyedProperty", propertyKey=13)  # Shape.x
        sc.raw("KeyFrameDouble", frame=0, interpolationType=1, value=20.0)
        sc.raw("KeyFrameDouble", frame=10, interpolationType=1, value=120.0)
        # Hold: hold keyframes (interpolationType=0)
        sc.raw("LinearAnimation", name="Hold", fps=60, duration=10, loopValue=0)
        sc.raw("KeyedObject", objectId=shape)
        sc.raw("KeyedProperty", propertyKey=13)
        sc.raw("KeyFrameDouble", frame=0, interpolationType=0, value=20.0)
        sc.raw("KeyFrameDouble", frame=10, interpolationType=0, value=120.0)
        # Ease: cubic ease-in-out interpolator (claims a slot!)
        interp = sc.component("CubicEaseInterpolator", x1=0.42, y1=0.0, x2=0.58, y2=1.0)
        sc.raw("LinearAnimation", name="Ease", fps=60, duration=10, loopValue=0)
        sc.raw("KeyedObject", objectId=shape)
        sc.raw("KeyedProperty", propertyKey=13)
        sc.raw("KeyFrameDouble", frame=0, interpolationType=2, interpolatorId=interp, value=20.0)
        sc.raw("KeyFrameDouble", frame=10, interpolationType=2, interpolatorId=interp, value=120.0)
        # Loop: loop_value = 1
        sc.raw("LinearAnimation", name="Loop", fps=60, duration=10, loopValue=1)
        sc.raw("KeyedObject", objectId=shape)
        sc.raw("KeyedProperty", propertyKey=13)
        sc.raw("KeyFrameDouble", frame=0, interpolationType=1, value=20.0)
        sc.raw("KeyFrameDouble", frame=10, interpolationType=1, value=120.0)
        return sc

    sc = build()
    blob = sc.encode()
    riv = parse_riv(blob)
    assert riv.consumed_bytes == len(blob) and riv.trailing_bytes == 0
    ab = riv.artboards[0]
    assert len(ab.animations) == 4, ab.animations
    assert [a.name for a in ab.animations] == ["Move", "Hold", "Ease", "Loop"]
    ease_anim = ab.animations[2]
    kf = ease_anim.keyed_objects[0].properties[0].keyframes[0]
    assert kf.interpolation_type == 2 and kf.interpolator_id > 0
    islot = ab.resolve_slot(kf.interpolator_id)
    assert islot is not None and islot.class_name == "CubicEaseInterpolator"
    assert abs(islot.props["x1"] - 0.42) < 1e-6 and abs(islot.props["y2"] - 1.0) < 1e-6
    # IR round-trip on synthetic
    ir = compile_riv(riv)
    assert deserialize_ir(serialize_ir(ir)).canonical_json() == ir.canonical_json()
    print("  .riv round-trip: 4 animations, keyed track + CubicEaseInterpolator slot resolved: OK")

    def centroid_x(anim, frame):
        dl = evaluate_artboard(ir, 0, anim, int(round(frame * 65536.0)))
        raster = rr._get_raster()
        rgba = raster.render_drawlist(dl)
        w, h = rr.artboard_pixel_size(dl["width"], dl["height"])
        cen, area = pixel_centroid(rgba, w, h, lambda r, g, b, a: a > 128 and r > 200)
        return cen[0], dl

    # linear Move: frame 0 -> 20, frame 5 -> 70, frame 10 -> 120
    for f, expect in [(0, 20.0), (5, 70.0), (10, 120.0)]:
        cx, _ = centroid_x("Move", f)
        assert abs(cx - expect) <= 1.0, f"Move frame {f}: centroid x {cx} != {expect}"
    print("  linear track: frame 0/5/10 x = 20/70/120 px: OK")

    # hold: frame 9.5 stays 20, frame 10 jumps to 120
    cx, _ = centroid_x("Hold", 9.5)
    assert abs(cx - 20.0) <= 1.0
    cx, _ = centroid_x("Hold", 10.0)
    assert abs(cx - 120.0) <= 1.0
    print("  hold track: frame 9.5 x=20 (held), frame 10 x=120: OK")

    # cubic ease: frame 5 = midpoint 70; frame 2.5 = 20 + 100 * ease(0.25)
    cx, dl = centroid_x("Ease", 5.0)
    assert abs(cx - 70.0) <= 1.0, f"Ease frame 5 centroid {cx}"
    expected_25 = 20.0 + 100.0 * cubic_ease_factor(0.42, 0.0, 0.58, 1.0, 0.25)
    cx, _ = centroid_x("Ease", 2.5)
    assert abs(cx - expected_25) <= 1.0, f"Ease frame 2.5 centroid {cx} != {expected_25}"
    print(f"  cubic ease track: frame 5 x=70 (symmetric), frame 2.5 x={cx:.2f} (expected {expected_25:.2f}): OK")

    # loop: frame 10 wraps to frame 0; frame 12 == frame 2
    dl0 = evaluate_artboard(ir, 0, "Loop", 0)
    dl10 = evaluate_artboard(ir, 0, "Loop", 10 * 65536)
    dl12 = evaluate_artboard(ir, 0, "Loop", 12 * 65536)
    dl2 = evaluate_artboard(ir, 0, "Loop", 2 * 65536)
    assert items_sha(dl0) == items_sha(dl10)
    assert items_sha(dl12) == items_sha(dl2)
    assert abs(dl0["local_frame"]) < 1e-9 and abs(dl10["local_frame"]) < 1e-9
    print("  loop track: frame 10 == frame 0 (local=0), frame 12 == frame 2: OK")


# ===========================================================================
# 6. Video render (MP4) + .rscene bridge into native Rattle ELF
# ===========================================================================


def test_video_render():
    print("\n=== 6a. MP4 video render (fixed-step) + ffprobe verification ===")
    riv_path = os.path.join(FIXTURES, "rocket.riv")
    md = rr.get_rive_metadata(riv_path)
    anim_md = [a for a in md["artboards"][0]["animations"] if a["name"] == "Press"][0]
    assert anim_md["duration_in_frames"] == 120 and anim_md["fps"] == 60 and anim_md["loop_value"] == 0
    out_mp4 = os.path.join(OUT_DIR, "rocket_press.mp4")
    frames = min(60, anim_md["duration_in_frames"])
    info = rr.render_video_mp4(
        riv_path,
        out_mp4,
        fps=anim_md["fps"],
        duration_frames=frames,
        artboard=0,
        animation="Press",
        background=(0, 0, 0),
    )
    assert info["frames"] == frames == 60
    assert info["width"] == md["artboards"][0]["pixel_width"]
    assert info["height"] == md["artboards"][0]["pixel_height"]
    probe = rr.probe_video(out_mp4)
    assert probe["width"] == info["width"] and probe["height"] == info["height"]
    assert probe["nb_read_frames"] == frames, f"ffprobe frames={probe['nb_read_frames']} expected {frames}"
    assert abs(probe["fps"] - 60.0) < 0.01
    assert probe["codec_name"] == "h264" and probe["pix_fmt"] == "yuv420p"
    w, h, rgb_mid = rr.decode_video_frame_rgb24(out_mp4, frames // 2)
    assert (w, h) == (info["width"], info["height"]) and len(rgb_mid) == w * h * 3
    nonzero = sum(1 for v in rgb_mid[::7] if v > 8)
    assert nonzero / float(len(rgb_mid[::7])) > 0.02, "decoded middle frame is blank"
    w0, h0, rgb0 = rr.decode_video_frame_rgb24(out_mp4, 0)
    assert rgb0 != rgb_mid, "video frames 0 and 30 identical (no animation)"
    colors = len({(rgb_mid[i] // 32, rgb_mid[i + 1] // 32, rgb_mid[i + 2] // 32) for i in range(0, len(rgb_mid), 21)})
    assert colors >= 3, f"decoded middle frame has only {colors} colours"
    print(
        f"  {out_mp4}: ffprobe width={probe['width']} height={probe['height']} "
        f"nb_read_frames={probe['nb_read_frames']} fps={probe['fps']:.2f} codec={probe['codec_name']} "
        f"pix_fmt={probe['pix_fmt']}; decoded mid frame nonzero={nonzero/len(rgb_mid[::7])*100:.1f}% buckets={colors}: OK"
    )
    return out_mp4


def test_rscene_bridge():
    print("\n=== 6b. .rscene bridge -> native Rattle ELF ===")
    riv_path = os.path.join(FIXTURES, "fix_rectangle.riv")
    f = rr.load_riv(riv_path)
    rscene = rr.rive_to_rscene_at_frame(f.ir, 0, artboard=0, animation="Untitled 1", max_layers=48)
    assert rscene.startswith("RSCENE\n")
    assert "CONFIG " in rscene and "RENDER raw 0 1" in rscene
    assert "BG " in rscene and "RECT " in rscene and "CIRCLE " in rscene
    print("  generated .rscene:\n" + "\n".join("    " + ln for ln in rscene.strip().splitlines()))
    binary = os.environ.get("RATTLE_BIN") or rr.DEFAULT_RATTLE_BIN
    if not os.path.exists(binary):
        print(f"  SKIP native run: binary not found at {binary}")
        return
    res = rr.run_rscene_native(rscene, binary=binary, timeout=120)
    assert res["rc"] == 0, f"native Rattle rc={res['rc']} stderr={res['stderr'][:400]}"
    w, h, nframes = res["width"], res["height"], res["frames"]
    assert nframes == 1
    raw = res["stdout"]
    assert len(raw) == w * h * 3, f"native output bytes {len(raw)} != {w*h*3}"
    nonzero = sum(1 for v in raw[::13] if v > 8)
    assert nonzero / float(len(raw[::13])) > 0.05, "native rattle frame is blank"
    buckets = len({(raw[i] // 32, raw[i + 1] // 32, raw[i + 2] // 32) for i in range(0, len(raw), 39)})
    assert buckets >= 3, f"native rattle frame buckets {buckets}"
    print(
        f"  native Rattle ELF rc=0, output={len(raw)} bytes == {w}x{h}x3, non-blank={nonzero/len(raw[::13])*100:.1f}%, "
        f"colour buckets={buckets}: OK"
    )


# ===========================================================================
# 7. rive-cpp FFI feasibility (honest)
# ===========================================================================


def test_rive_cpp_ffi_honest():
    print("\n=== 7. rive-cpp deterministic FFI feasibility ===")
    pf = rive_cpp_ffi.PROBE_FINDINGS
    assert pf["built"] is False
    assert pf["premake5_installed"] is False
    assert pf["gl_dev_headers"] is False
    assert "rivffi_step_fixed" in rive_cpp_ffi.C_ABI_CONTRACT
    assert "rivffi_rasterize_rgba8" in rive_cpp_ffi.C_ABI_CONTRACT
    try:
        rive_cpp_ffi.RiveCppFixedStepWrapper(os.path.join(FIXTURES, "coin.riv"))
        raise AssertionError("RiveCppFixedStepWrapper should raise RiveCppNotBuiltError")
    except rive_cpp_ffi.RiveCppNotBuiltError as exc:
        assert "rive-cpp" in str(exc)
    assert rive_cpp_ffi.rive_cpp_available() is False
    print(f"  built=False; blocker: {pf['blocker_summary']}")
    print("  deterministic fixed-step wrapper interface documented (C_ABI_CONTRACT) & raises RiveCppNotBuiltError: OK")


# ===========================================================================
# Main
# ===========================================================================


def main():
    print("Worker P3-RIVE verification suite")
    print("fixtures:", FIXTURES)
    defs = load_definitions()
    print(f"definitions: {len(defs.classes)} classes, {len(defs.property_by_key)} properties loaded from {defs.source_path}")
    loaded = test_reader_and_fixtures(defs)
    test_metadata()
    pngs = test_visual_rendering()
    test_keyframe_math()
    test_real_animation_motion()
    test_order_independence()
    test_ir_serialization_roundtrip()
    test_synthetic_shapes()
    test_synthetic_animation()
    mp4 = test_video_render()
    test_rscene_bridge()
    test_rive_cpp_ffi_honest()
    print("\nArtifacts for visual inspection:")
    for p in pngs:
        print("  PNG ", p)
    print("  MP4 ", mp4)
    print("\nALL P3-RIVE TESTS PASSED")


if __name__ == "__main__":
    main()
