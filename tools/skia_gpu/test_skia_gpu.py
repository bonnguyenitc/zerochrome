#!/usr/bin/env python3
"""tools/skia_gpu/test_skia_gpu.py - verification for Skia Display List IR +
CPU rasterizer + SkSL compiler/bytecode VM + real wgpu (Vulkan) GPU backend.

Runs on the remote Linux devbox (or locally with build/librr_skia.dylib).
Produces PNGs in /tmp/skia_test_out/.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import numpy as np
from PIL import Image

import skia_ir as sk
import sksl
from sksl import SkslError, parse_sksl, compile_sksl, SkslInterpreter
from test_sksl_functions import run_function_tests

OUT_DIR = "/tmp/skia_test_out"
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
RATTLE_BIN = os.path.join(REPO_ROOT, "build", "remotion-rattle")

os.environ.setdefault("RUST_BACKTRACE", "1")

PASSED = []
FAILED = []


def check(cond, desc):
    if cond:
        PASSED.append(desc)
    else:
        FAILED.append(desc)
        raise AssertionError(desc)


def psnr_rgb(a, b, mask=None):
    """PSNR (dB) over RGB channels, 8-bit range 255, float64 MSE."""
    aa = np.asarray(a)[..., :3].astype(np.float64)
    bb = np.asarray(b)[..., :3].astype(np.float64)
    d = aa - bb
    if mask is not None:
        d = d[mask]
    mse = float(np.mean(d * d))
    if mse <= 1e-12:
        return float("inf")
    return 10.0 * math.log10(255.0 * 255.0 / mse)


def to_premul_rgba8(rgba8):
    arr = np.asarray(rgba8, dtype=np.float32) / 255.0
    return sk._premul_straight(arr)


def composite_over_bg(rgba8, bg_hex):
    r, g, b, a = sk.parse_color(bg_hex)
    premul = to_premul_rgba8(rgba8)
    bg = np.array([r * a, g * a, b * a, a], dtype=np.float32)
    comp = sk._blend(np.broadcast_to(bg, premul.shape), premul, "srcOver")
    return sk.premul_to_rgba8(comp)


# ============================================================================
# Section A: CPU Skia Display List IR & rasterizer
# ============================================================================

def test_cpu_ir():
    print("\n=== [A] CPU Skia Display List IR & rasterizer ===")
    W, H = 400, 300

    # --- 1) nested transforms (Translate + Rotate + Scale) vs analytic matrix
    dl = sk.DisplayList(W, H, clear="#000000")
    dl.translate(210, 160)
    dl.rotate(30)
    dl.scale(1.4, 0.8)
    dl.translate(-15, 22)
    dl.draw_rect([0, 0, 70, 34], {"color": "#ffffff"})
    r = sk.render_rgba(dl)
    R = sk.mat_rotate(30)
    M = sk.mat_translate(210, 160) @ R @ sk.mat_scale(1.4, 0.8) @ sk.mat_translate(-15, 22)
    corners = sk.xform_pts([[0, 0], [70, 0], [70, 34], [0, 34]], M)
    ex0, ey0 = corners[:, 0].min(), corners[:, 1].min()
    ex1, ey1 = corners[:, 0].max(), corners[:, 1].max()
    ys, xs = np.nonzero(r[..., 0] > 200)
    got = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)
    check(abs(got[0] - ex0) <= 1.5 and abs(got[1] - ey0) <= 1.5 and
          abs(got[2] - ex1) <= 1.5 and abs(got[3] - ey1) <= 1.5,
          f"nested transforms T*R*S*T bbox device {got} vs analytic ({ex0:.2f},{ey0:.2f},{ex1:.2f},{ey1:.2f})")
    check(len(dl.sha256()) == 64 and dl.copy().sha256() == dl.sha256() and
          dl.canonical_json() == json.dumps(dl.to_dict(), sort_keys=True, separators=(",", ":")) and
          np.array_equal(sk.render_rgba(dl), r),
          "DisplayList canonical JSON + sha256 content hash stable; stateless repeat render identical")
    print(f"  nested transform bbox got={got} analytic=({ex0:.2f},{ey0:.2f},{ex1:.2f},{ey1:.2f})")

    # rotate around center (cx, cy)
    dl = sk.DisplayList(200, 200, clear="#000000")
    dl.rotate(90, 100, 100)
    dl.draw_rect([120, 80, 40, 40], {"color": "#00ff00"})
    r = sk.render_rgba(dl)
    ys, xs = np.nonzero(r[..., 1] > 180)
    # rect [120..160, 80..120] rotate 90 about (100,100) -> x in [80..120], y in [120..160]
    check(abs(xs.min() - 80) <= 1.5 and abs(xs.max() + 1 - 120) <= 1.5 and
          abs(ys.min() - 120) <= 1.5 and abs(ys.max() + 1 - 160) <= 1.5,
          "Rotate around center (cx,cy) maps rectangle correctly")
    print(f"  rotate about (100,100) bbox=({xs.min()},{ys.min()},{xs.max()+1},{ys.max()+1})")

    # Skew
    dl = sk.DisplayList(200, 200, clear="#000000")
    dl.skew(0.5, 0.0)
    dl.draw_rect([20, 40, 80, 40], {"color": "#ffffff"})
    r = sk.render_rgba(dl)
    ys, xs = np.nonzero(r[..., 0] > 128)
    check(abs(xs.min() - 40) <= 1.5 and abs(xs.max() + 1 - 140) <= 1.5 and
          abs(ys.min() - 40) <= 1.5 and abs(ys.max() + 1 - 80) <= 1.5,
          "Skew(sx,sy) transforms rectangle (x'=x+sx*y)")
    print(f"  skew bbox=({xs.min()},{ys.min()},{xs.max()+1},{ys.max()+1}) expect (40,40,140,80)")

    # Concat 3x3 nested matrix
    M = sk.mat_translate(150, 90) @ sk.mat_rotate(25) @ sk.mat_scale(1.2, 0.8)
    dl = sk.DisplayList(300, 220, clear="#000000")
    dl.concat(M.tolist())
    dl.draw_rect([0, 0, 80, 40], {"color": "#ffffff"})
    r = sk.render_rgba(dl)
    c = sk.xform_pts([[0, 0], [80, 0], [80, 40], [0, 40]], M)
    ys, xs = np.nonzero(r[..., 0] > 200)
    got = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)
    exp = (c[:, 0].min(), c[:, 1].min(), c[:, 0].max(), c[:, 1].max())
    check(all(abs(got[i] - exp[i]) <= 1.5 for i in range(4)),
          f"Concat(3x3 matrix) bbox {got} vs {tuple(round(v,2) for v in exp)}")
    print(f"  Concat 3x3 bbox={got} analytic={tuple(round(v,2) for v in exp)}")

    # --- 2) ClipRect intersect & difference + ClipPath
    dl = sk.DisplayList(200, 200, clear="#203040")
    dl.clip_rect([50, 50, 100, 100], op="intersect")
    dl.draw_rect([0, 0, 200, 200], {"color": "#00ff00"})
    r = sk.render_rgba(dl)
    check(np.allclose(r[100, 100], [0, 255, 0, 255]) and
          np.allclose(r[10, 10], [32, 48, 64, 255]) and
          np.allclose(r[180, 180], [32, 48, 64, 255]) and
          np.allclose(r[100, 20], [32, 48, 64, 255]),
          "ClipRect intersect clips outside coverage, backdrop untouched")
    print(f"  ClipRect intersect inside={r[100,100]} outside={r[10,10]}")

    dl = sk.DisplayList(200, 200, clear="#203040")
    dl.clip_rect([40, 40, 120, 120], op="difference")
    dl.draw_rect([0, 0, 200, 200], {"color": "#ff0000"})
    r = sk.render_rgba(dl)
    check(np.allclose(r[100, 100], [32, 48, 64, 255]) and
          np.allclose(r[10, 10], [255, 0, 0, 255]) and
          np.allclose(r[180, 100], [255, 0, 0, 255]) and
          np.allclose(r[100, 180], [255, 0, 0, 255]),
          "ClipRect difference leaves hole untouched, draws outside")
    print(f"  ClipRect difference hole={r[100,100]} outside={r[10,10]}")

    # nested ClipRect intersect + ClipPath difference
    dl = sk.DisplayList(200, 200, clear="#203040")
    dl.save()
    dl.clip_rect([20, 20, 160, 160], op="intersect")
    dl.clip_path(points=[[80, 80], [120, 80], [120, 120], [80, 120]], op="difference")
    dl.draw_rect([0, 0, 200, 200], {"color": "#ff0000"})
    dl.restore()
    dl.draw_rect([0, 0, 10, 10], {"color": "#ffff00"})
    r = sk.render_rgba(dl)
    check(np.allclose(r[60, 60], [255, 0, 0, 255]) and        # in clip rect, outside hole
          np.allclose(r[100, 100], [32, 48, 64, 255]) and     # hole untouched
          np.allclose(r[10, 100], [32, 48, 64, 255]) and      # outside clip rect untouched
          np.allclose(r[2, 2], [255, 255, 0, 255]),           # restore reverted clip
          "nested ClipRect intersect + ClipPath difference + Restore clip state")
    print("  nested clip intersect+difference verified")

    # --- 3) SaveLayer group alpha (overlapping shapes inside layer)
    dl = sk.DisplayList(300, 200, clear=None)
    dl.save_layer({"alpha": 0.5})
    dl.draw_rect([40, 40, 120, 120], {"color": "#ff0000"})
    dl.draw_rect([100, 40, 120, 120], {"color": "#00ff00"})
    dl.restore()
    r = sk.render_rgba(dl)
    solo_red = r[100, 70]
    overlap = r[100, 130]
    solo_green = r[100, 190]
    print(f"  SaveLayer alpha=0.5: red-only={solo_red} overlap={overlap} green-only={solo_green}")
    check(abs(int(solo_red[3]) - 128) <= 1 and abs(int(solo_red[0]) - 255) <= 1,
          f"SaveLayer group alpha red-only RGBA {solo_red} == (255,0,0,128)")
    check(abs(int(overlap[3]) - 128) <= 1 and abs(int(overlap[1]) - 255) <= 1 and overlap[0] <= 1,
          f"SaveLayer group alpha overlap RGBA {overlap} == (0,255,0,128) (not 0.75 double-alpha)")
    check(abs(int(solo_green[3]) - 128) <= 1,
          f"SaveLayer group alpha green-only alpha {solo_green[3]} == 128")
    # numeric formula check: overlap alpha = 0.5; naive would be 0.75 -> 191
    check(not (180 <= int(overlap[3]) <= 200),
          "overlap alpha is group-level 0.5 (128), not per-shape double-multiply")

    # --- 4) Gradients: linear multi-stop, radial, sweep, tile modes
    gw, gh = 256, 100
    dl = sk.DisplayList(gw, gh, clear="#000000")
    dl.draw_rect([0, 0, gw, gh], {"shader": {
        "type": "linearGradient", "start": [0, 0], "end": [gw, 0],
        "colors": ["#ff0000", "#00ff00", "#0000ff"], "positions": [0.0, 0.5, 1.0]}})
    r = sk.render_rgba(dl)
    def lin_ref_stop(xc):
        t = xc / gw
        if t < 0.5:
            u = t / 0.5
            return ((1 - u) * 255, u * 255, 0)
        u = (t - 0.5) / 0.5
        return (0, (1 - u) * 255, u * 255)
    for xc, name in [(64.5, "quarter"), (128.0, "mid"), (192.5, "3/4")]:
        px = r[50, int(xc)]
        exp = lin_ref_stop(xc)
        check(all(abs(int(px[i]) - exp[i]) <= 2 for i in range(3)),
              f"linearGradient 3-stop at x={xc} got {px[:3]} expected {tuple(round(v) for v in exp)}")
    print(f"  linear 3-stop px(64)={r[50,64][:3]} px(192)={r[50,192][:3]} mid={r[50,127][:3]}")
    check(r[50, 0][0] > 250 and r[50, 255][2] > 250, "linearGradient endpoints red->blue")

    # radial
    dl = sk.DisplayList(256, 256, clear="#000000")
    dl.draw_rect([0, 0, 256, 256], {"shader": {
        "type": "radialGradient", "center": [128, 128], "radius": 100,
        "colors": ["#ffffff", "#000000"]}})
    r = sk.render_rgba(dl)
    cpx = r[128, 128][0]
    mid = r[128, 178][0]   # ~50 px from center (+0.5 pixel centers) => t~0.5
    edge = r[128, 228][0]
    far = r[10, 10][0]
    check(cpx >= 252 and 120 <= mid <= 138 and edge <= 6 and far <= 2,
          f"radialGradient center={cpx} half-radius={mid} edge={edge} far={far}")
    print(f"  radial center={cpx} r/2={mid} r={edge} outside={far}")

    # sweep (angles atan2 wrap)
    dl = sk.DisplayList(256, 256, clear="#000000")
    dl.draw_rect([0, 0, 256, 256], {"shader": {
        "type": "sweepGradient", "center": [128, 128],
        "colors": ["#ff0000", "#00ff00", "#0000ff", "#ff0000"]}})
    r = sk.render_rgba(dl)
    right = r[128, 208]   # angle ~0.36 deg -> t~0.001
    down = r[208, 128]    # ~89.6 deg -> t~0.249
    left = r[128, 48]     # ~180.4 deg -> t~0.501
    up = r[48, 128]       # ~269.6 deg -> t~0.749
    check(right[0] >= 250 and right[1] <= 6 and right[2] <= 4,
          f"sweepGradient angle 0 (right) {right[:3]} ~ red")
    check(abs(int(down[0]) - 64) <= 4 and abs(int(down[1]) - 191) <= 4 and down[2] <= 4,
          f"sweepGradient angle 90 (down) {down[:3]} ~ (64,191,0)")
    check(left[0] <= 4 and abs(int(left[1]) - 128) <= 4 and abs(int(left[2]) - 127) <= 4,
          f"sweepGradient angle 180 (left) {left[:3]} ~ (0,128,127)")
    check(abs(int(up[0]) - 64) <= 4 and up[1] <= 4 and abs(int(up[2]) - 191) <= 4,
          f"sweepGradient angle 270 (up / atan2 wrap) {up[:3]} ~ (64,0,191)")
    print(f"  sweep right={right[:3]} down={down[:3]} left={left[:3]} up={up[:3]}")

    # repeat & mirror tile modes
    dl = sk.DisplayList(300, 20, clear="#000000")
    dl.draw_rect([0, 0, 300, 20], {"shader": {
        "type": "linearGradient", "start": [0, 0], "end": [100, 0],
        "colors": ["#ff0000", "#0000ff"], "tileMode": "repeat"}})
    r = sk.render_rgba(dl)
    p50, p150, p250 = r[10, 50][:3], r[10, 150][:3], r[10, 250][:3]
    check(np.allclose(p50, p150, atol=2) and np.allclose(p50, p250, atol=2),
          f"linearGradient repeat tiles: {p50} == {p150} == {p250}")
    check(abs(int(p50[0]) - 126) <= 2 and abs(int(p50[2]) - 129) <= 2,
          f"repeat gradient midpoint {p50} ~ (126,0,129)")
    print(f"  repeat tile x=50 {p50} x=150 {p150} x=250 {p250}")

    dl = sk.DisplayList(300, 20, clear="#000000")
    dl.draw_rect([0, 0, 300, 20], {"shader": {
        "type": "linearGradient", "start": [0, 0], "end": [100, 0],
        "colors": ["#ff0000", "#0000ff"], "tileMode": "mirror"}})
    r = sk.render_rgba(dl)
    m50, m125, m150, m250 = r[10, 50][:3], r[10, 125][:3], r[10, 150][:3], r[10, 250][:3]
    check(np.allclose(m50, m250, atol=2) and
          abs(int(m150[0]) - 129) <= 3 and abs(int(m150[2]) - 126) <= 3 and
          abs(int(m125[0]) - 64) <= 3,
          f"linearGradient mirror tiles: x=50 {m50} == x=250 {m250}, x=150(mirrored) {m150}, x=125 {m125}")
    print(f"  mirror tile x=50 {m50} x=125 {m125} x=150 {m150} x=250 {m250}")

    # --- 5) Filters + color matrix + blend modes
    # Gaussian blur of white square on black
    dl = sk.DisplayList(400, 400, clear="#000000")
    dl.draw_rect([150, 150, 100, 100], {"color": "#ffffff", "maskFilter": {"type": "blur", "sigma": 8}})
    r = sk.render_rgba(dl)
    total_lum = r[..., 0].astype(np.float64).sum() / 255.0
    check(abs(total_lum - 10000.0) / 10000.0 < 0.02,
          f"Gaussian blur preserves total luminance {total_lum:.1f} ~ 10000")
    check(r[200, 200][0] > 250, "Gaussian blur center of white square stays bright")
    check(20 < r[200, 142][0] < 200, f"Gaussian blur spreads beyond square edge px={r[200,142][0]}")
    check(r[200, 40][0] == 0 and r[40, 40][0] == 0, "Gaussian blur decays to 0 far away")
    print(f"  blur total_lum={total_lum:.1f} edge_px(142)={r[200,142][0]} center={r[200,200][0]}")

    # drop shadow
    dl = sk.DisplayList(400, 400, clear="#808080")
    dl.draw_rect([150, 150, 100, 100], {"color": "#ffffff", "imageFilter": {
        "type": "dropShadow", "dx": 14, "dy": 14, "sigma": 4, "color": "#000000ff"}})
    r = sk.render_rgba(dl)
    inside = r[200, 200][:3]
    shadow_below = r[256, 200][:3]
    shadow_right = r[200, 258][:3]
    bg_far = r[10, 10][:3]
    check(np.allclose(inside, [255, 255, 255], atol=1),
          f"dropShadow shape interior unchanged {inside}")
    check(int(shadow_below[0]) < 80 and int(shadow_right[0]) < 80,
          f"dropShadow dark shadow at offset (below={shadow_below}, right={shadow_right})")
    check(np.allclose(bg_far, [128, 128, 128], atol=1), f"dropShadow far bg untouched {bg_far}")
    print(f"  dropShadow interior={inside} below={shadow_below} right={shadow_right} bg={bg_far}")

    # colorMatrix grayscale
    gm = [0.2126, 0.7152, 0.0722, 0, 0,
          0.2126, 0.7152, 0.0722, 0, 0,
          0.2126, 0.7152, 0.0722, 0, 0,
          0, 0, 0, 1, 0]
    dl = sk.DisplayList(200, 200, clear="#000000")
    dl.draw_rect([40, 40, 120, 120], {"color": "#ff8000",
                                      "colorFilter": {"type": "colorMatrix", "matrix": gm}})
    r = sk.render_rgba(dl)
    px = r[100, 100]
    exp_lum = (0.2126 * 255 + 0.7152 * 128) / 1.0
    check(px[0] == px[1] == px[2] and abs(int(px[0]) - exp_lum) <= 2,
          f"colorMatrix grayscale R=G=B {px[:3]} expected ~{exp_lum:.1f}")
    print(f"  colorMatrix grayscale -> {px[:3]} (expected {exp_lum:.1f})")

    # dstOut erases destination where source opaque
    dl = sk.DisplayList(120, 120, clear="#406080")
    dl.draw_rect([30, 30, 60, 60], {"color": "#ff8000", "blendMode": "dstOut"})
    r = sk.render_rgba(dl)
    check(r[60, 60][3] == 0 and np.allclose(r[10, 10], [64, 96, 128, 255]),
          f"blendMode dstOut erases destination alpha={r[60,60,3]}, outside={r[10,10]}")
    print(f"  dstOut erased pixel={r[60,60]} outside={r[10,10]}")

    # W3C blend formulas: multiply, screen, difference (+ srcOver alpha math)
    def w3c_ref(mode, src, dst):
        cs = [c / 255.0 for c in src[:3]]
        cb = [c / 255.0 for c in dst[:3]]
        out = []
        for c_b, c_s in zip(cb, cs):
            if mode == "multiply":
                B = c_b * c_s
            elif mode == "screen":
                B = c_b + c_s - c_b * c_s
            elif mode == "difference":
                B = abs(c_b - c_s)
            elif mode == "overlay":
                B = 2 * c_b * c_s if c_b <= 0.5 else 1 - 2 * (1 - c_b) * (1 - c_s)
            elif mode == "darken":
                B = min(c_b, c_s)
            elif mode == "lighten":
                B = max(c_b, c_s)
            else:
                raise ValueError(mode)
            out.append(B * 255.0)
        return out
    for mode in ("multiply", "screen", "difference", "overlay", "darken", "lighten"):
        dl = sk.DisplayList(80, 80, clear="#406080")
        dl.draw_rect([10, 10, 60, 60], {"color": "#ff8000", "blendMode": mode})
        r = sk.render_rgba(dl)
        got = r[40, 40][:3]
        exp = w3c_ref(mode, (255, 128, 0), (64, 96, 128))
        check(all(abs(int(got[i]) - exp[i]) <= 2 for i in range(3)),
              f"blendMode {mode} got {tuple(int(v) for v in got)} W3C formula {tuple(round(v,1) for v in exp)}")
        print(f"  blend {mode:10s} got={tuple(int(v) for v in got)} ref={tuple(round(v,1) for v in exp)}")

    # srcOver semi-transparent formula over opaque backdrop
    dl = sk.DisplayList(80, 80, clear="#0000ff")
    dl.draw_rect([10, 10, 60, 60], {"color": "rgba(255,0,0,0.5)"})
    r = sk.render_rgba(dl)
    got = r[40, 40][:3]
    exp = (0.5 * 255 + 0.5 * 0, 0.0, 0.5 * 255)  # premul src + dst*(1-as)
    check(all(abs(int(got[i]) - exp[i]) <= 2 for i in range(3)),
          f"srcOver alpha blend got {tuple(int(v) for v in got)} expected {tuple(round(v,1) for v in exp)}")
    print(f"  srcOver 0.5 red over blue -> {tuple(int(v) for v in got)} expected {tuple(round(v,1) for v in exp)}")

    # --- 6) Path winding rules + AA quality
    outer = [[50, 50], [150, 50], [150, 150], [50, 150]]
    inner = [[80, 80], [120, 80], [120, 120], [80, 120]]
    inner_rev = inner[::-1]

    def poly_cmds(p):
        return [["M", *p[0]]] + [["L", *q] for q in p[1:]] + [["Z"]]

    cases = [
        ("winding same-direction", poly_cmds(outer) + poly_cmds(inner), "winding", 255, 255),
        ("winding opposite-direction", poly_cmds(outer) + poly_cmds(inner_rev), "winding", 0, 255),
        ("evenOdd same-direction", poly_cmds(outer) + poly_cmds(inner), "evenOdd", 0, 255),
        ("evenOdd opposite-direction", poly_cmds(outer) + poly_cmds(inner_rev), "evenOdd", 0, 255),
    ]
    for name, path, rule, center_exp, ring_exp in cases:
        dl = sk.DisplayList(200, 200, clear="#000000")
        dl.draw_path(path, {"color": "#ffffff"}, fillType=rule)
        r = sk.render_rgba(dl)
        c = int(r[100, 100, 0])
        ring = int(r[60, 100, 0])
        check(abs(c - center_exp) <= 2 and abs(ring - ring_exp) <= 2,
              f"path {name}: center={c} (expect {center_exp}), ring={ring} (expect {ring_exp})")
        print(f"  path {name:32s} center={c} ring={ring}")
    # explicit hole claim for winding opposite dir
    dl = sk.DisplayList(200, 200, clear="#000000")
    dl.draw_path(poly_cmds(outer) + poly_cmds(inner_rev), {"color": "#ffffff"}, fillType="winding")
    r = sk.render_rgba(dl)
    check(r[100, 100, 0] == 0 and r[60, 100, 0] == 255, "winding opposite winding leaves inner hole")

    # 20-point star path, AA intermediate silhouette pixels
    star_pts = []
    for i in range(20):
        ang = -math.pi / 2 + i * math.pi / 10
        rad = 76 if i % 2 == 0 else 34
        star_pts.append((100 + rad * math.cos(ang), 100 + rad * math.sin(ang)))
    star_path = [["M", *star_pts[0]]] + [["L", *p] for p in star_pts[1:]] + [["Z"]]
    dl = sk.DisplayList(200, 200, clear=None)
    dl.draw_path(star_path, {"color": "#ffd040"})
    r = sk.render_rgba(dl)
    alpha = r[..., 3]
    partial = (alpha > 10) & (alpha < 245)
    distinct = len(np.unique(alpha[partial])) if partial.any() else 0
    n_partial = int(partial.sum())
    check(n_partial >= 20 and distinct >= 5,
          f"20-point star AA: {n_partial} intermediate-alpha boundary pixels, {distinct} distinct alpha values")
    check(r[100, 100, 3] == 255 and r[100, 100, 0] == 255,
          f"20-point star interior filled {r[100,100]}")
    print(f"  star AA partial_px={n_partial} distinct_alpha={distinct}")

    # save CPU showcase PNG
    dl = sk.DisplayList(800, 600, clear="#0b0e1a")
    dl.draw_rect([0, 0, 800, 600], {"shader": {
        "type": "linearGradient", "start": [0, 0], "end": [800, 600],
        "colors": ["#101a3a", "#3b1e6e", "#0d3b4a"], "positions": [0.0, 0.55, 1.0]}})
    dl.draw_circle(170, 150, 90, {"shader": {
        "type": "radialGradient", "center": [170, 150], "radius": 90,
        "colors": ["#ffd166", "#ef476fff"]}})
    dl.draw_rect([330, 70, 160, 160], {"color": "#06d6a0",
                                       "maskFilter": {"type": "blur", "sigma": 14}})
    dl.save_layer({"imageFilter": {"type": "dropShadow", "dx": 10, "dy": 12, "sigma": 7, "color": "#000000cc"}})
    dl.draw_round_rect([340, 300, 380, 190], 30, 30, {"shader": {
        "type": "linearGradient", "start": [340, 300], "end": [720, 490],
        "colors": ["#2b3a67", "#16213e"]}})
    dl.restore()
    card_star = star_path_pts(530, 395, 82, 35)
    dl.save()
    dl.clip_path(card_star, op="intersect")
    dl.draw_rect([300, 250, 480, 300], {"shader": {
        "type": "sweepGradient", "center": [530, 395],
        "colors": ["#ff006e", "#fb5607", "#ffbe0b", "#3a86ff", "#8338ec", "#ff006e"]}})
    dl.restore()
    dl.draw_path(card_star, {"style": "stroke", "strokeWidth": 4, "strokeJoin": "round",
                             "color": "rgba(255,255,255,0.55)"})
    dl.draw_round_rect([340, 300, 380, 190], 30, 30, {"style": "stroke", "strokeWidth": 3,
                                                      "color": "rgba(140,200,255,0.40)"})
    dl.draw_arc([60, 370, 220, 220], -90, 140, False, {
        "style": "stroke", "strokeWidth": 10, "strokeCap": "round", "color": "#38bdf8"})
    dl.draw_line(70, 520, 300, 520, {"style": "stroke", "strokeWidth": 6,
                                     "strokeCap": "round", "color": "#f4f6fb",
                                     "strokeDash": {"intervals": [26, 14], "phase": 4}})
    dl.draw_path([["M", 420, 540], ["Q", 500, 495, 580, 540], ["Q", 660, 585, 740, 540]],
                 {"style": "stroke", "strokeWidth": 8, "strokeJoin": "round",
                  "strokeCap": "round", "color": "#4cc9f0"})
    dl.draw_points([[90, 290], [130, 318], [170, 346]], {"strokeWidth": 10, "color": "#f72585"})
    dl.save_layer({"alpha": 0.5})
    dl.draw_circle(650, 122, 52, {"color": "#ff0000"})
    dl.draw_circle(700, 122, 52, {"color": "#00ff00"})
    dl.restore()
    dl.draw_round_rect([60, 60, 220, 18], 9, 9, {"color": "#f4f6fb"})
    dl.draw_round_rect([60, 88, 150, 10], 5, 5, {"color": "rgba(180,200,255,0.7)"})
    dl.draw_rect([420, 560, 80, 18], {"color": "#ff8000",
                                      "colorFilter": {"type": "colorMatrix", "matrix": gm}})
    dl.draw_path(star_path_pts(760, 560, 28, 12), {"color": "#ffbe0b"})
    sk.render_to_png(dl, os.path.join(OUT_DIR, "cpu_skia_showcase.png"))
    img = np.array(Image.open(os.path.join(OUT_DIR, "cpu_skia_showcase.png")))
    check(img.shape[:2] == (600, 800) and img[..., :3].mean() > 15 and
          len(np.unique(img[..., :3].reshape(-1, 3), axis=0)) > 1000,
          "cpu_skia_showcase.png non-blank & varied")
    print(f"  saved /tmp/skia_test_out/cpu_skia_showcase.png shape={img.shape} mean={img[..., :3].mean():.1f} show_hash={dl.sha256()[:16]}")
    print(f"  [A] {len(PASSED)} checks passed so far")


# ============================================================================
# Section B: SkSL compiler + bytecode VM
# ============================================================================

SKSL_PROGRAMS = {
    "gradient": """
uniform float u_phase;
half4 main(float2 p) {
    float2 uv = p / iResolution.xy;
    float w = 0.5 + 0.5 * sin(p.x * 0.03 + iTime + u_phase);
    return half4(uv.x, uv.y, w, 1.0);
}
""",
    "plasma": """
uniform float u_speed;
half4 main(float2 fragCoord) {
    float2 uv = fragCoord / iResolution.xy;
    float t = iTime * u_speed;
    float v = sin(uv.x * 8.0 + t) + sin(uv.y * 6.0 - t * 1.3);
    v += sin((uv.x + uv.y) * 7.0 + t * 0.7);
    float r = 0.5 + 0.5 * sin(v * 1.7 + 0.0);
    float g = 0.5 + 0.5 * sin(v * 1.7 + 2.094);
    float b = 0.5 + 0.5 * sin(v * 1.7 + 4.188);
    return half4(r, g, b, 1.0);
}
""",
    "sdf_box": """
uniform float4 u_color;
half4 main(float2 p) {
    float2 c = iResolution.xy * 0.5;
    float2 q = abs(p - c) - float2(120.0, 90.0) + 24.0;
    float d = length(max(q, float2(0.0))) + min(max(q.x, q.y), 0.0) - 24.0;
    float aa = smoothstep(1.5, -1.5, d);
    float3 col = mix(float3(0.05, 0.06, 0.12), u_color.rgb, aa);
    return half4(col, 1.0);
}
""",
    "swirl": """
uniform float u_twist;
half4 main(float2 p) {
    float2 c = iResolution.xy * 0.5;
    float2 q = (p - c) / min(iResolution.x, iResolution.y);
    float r = length(q);
    float a = atan(q.y, q.x) + r * u_twist + iTime;
    float2 sp = float2(cos(a), sin(a)) * r;
    float3 col = float3(0.5 + 0.5 * sp.x, 0.5 + 0.5 * sp.y,
                        0.5 + 0.5 * sin(r * 20.0 - iTime * 2.0));
    return half4(clamp(col, 0.0, 1.0), 1.0);
}
""",
    "loop_swizzle": """
uniform float u_gain;
half4 main(vec2 p) {
    float2 uv = p / iResolution.xy;
    float acc = 0.0;
    for (int i = 0; i < 4; i++) {
        float fi = float(i);
        acc += sin(uv.x * (fi + 1.0) * 3.0 + uv.y * 5.0) * 0.25;
    }
    float3 g = float3(uv.x, acc, uv.y).bgr;
    vec4 out = vec4(clamp(g, 0.0, 1.0), 1.0);
    return out * u_gain;
}
""",
    "branches_swz_assign": """
uniform float u_mode;
half4 main(half2 p) {
    half2 uv = p / iResolution.xy;
    half3 col = half3(0.0);
    if (u_mode > 0.5) {
        col = half3(uv.x, 1.0 - uv.y, 0.25);
        if (uv.x > 0.5) {
            col.r = 0.9;
        } else {
            col.g = 0.2;
            col.b += 0.3;
        }
    } else {
        col = half3(uv.y, 0.1, uv.x);
    }
    half4 res = half4(col, 1.0);
    half2 sw = res.xy;
    res.z = sw.yx.x;
    res.w = 0.75;
    return res;
}
""",
    "builtins": """
uniform float u_x;
half4 main(float2 p) {
    float2 q = (p - iResolution.xy * 0.5) / iResolution.y + u_x;
    float r = length(q);
    float a = atan(q.y, q.x);
    float t1 = sin(q.x) + cos(q.y) + tan(clamp(q.x, -0.9, 0.9));
    float t2 = asin(clamp(q.y, -0.9, 0.9)) + acos(clamp(q.x, -0.9, 0.9)) + atan(r);
    float t3 = sqrt(abs(q.x) + 0.1) + pow(abs(q.y) + 0.2, 1.5);
    float t4 = exp(q.x * 0.5) + exp2(q.y * 0.5) + log(r + 1.0) + log2(r + 2.0);
    float t5 = floor(q.x * 5.0) + ceil(q.y * 5.0) + fract(q.x * 3.0) + mod(q.y * 7.0, 2.0);
    float t6 = sign(q.x) * 0.5 + round(q.y * 4.0) * 0.1 + trunc(q.x * 2.0) * 0.1;
    float t7 = step(0.0, q.x) + smoothstep(-1.0, 1.0, q.y) + saturate(q.x + 0.5);
    float t8 = distance(q, float2(0.2, -0.1)) + dot(q, float2(0.7, 0.3));
    float2 nrm = normalize(q + float2(0.01, 0.02));
    float t9 = radians(30.0) + degrees(0.5);
    float v = (t1 + t2 + t3 + t4 + t5 + t6 + t7 + t8 + t9) * 0.05;
    return half4(fract(v), saturate(length(nrm) * 0.1), clamp(fract(a), 0.0, 1.0), 1.0);
}
""",
}

PLASMA_SKSL = """
half4 main(float2 fragCoord) {
    float w = iResolution.x;
    float h = iResolution.y;
    float t = iTime;
    float u = (fragCoord.x - w * 0.5) / (h * 0.5);
    float v = (fragCoord.y - h * 0.5) / (h * 0.5);
    float r = sqrt(u * u + v * v);
    float ang = atan(v, u) + 2.5 * exp(-r * 2.0) + t;
    float su = r * cos(ang);
    float sv = r * sin(ang);
    float rr = clamp(0.5 + 0.5 * sin(su * 6.0 + t * 1.3), 0.0, 1.0);
    float gg = clamp(0.5 + 0.5 * sin(sv * 6.0 - t * 0.9 + 2.094), 0.0, 1.0);
    float bb = clamp(0.5 + 0.5 * sin((su + sv) * 5.0 + t * 0.7 + 4.188), 0.0, 1.0);
    return half4(rr, gg, bb, 1.0);
}
"""


def test_sksl():
    print("\n=== [B] SkSL compiler + bytecode VM ===")
    import random
    rng = random.Random(20261220)
    W, H = 512, 384
    uniform_sets = {
        "gradient": {"u_phase": 0.7},
        "plasma": {"u_speed": 1.1},
        "sdf_box": {"u_color": [0.2, 0.8, 0.5, 1.0]},
        "swirl": {"u_twist": 3.0},
        "loop_swizzle": {"u_gain": 0.9},
        "branches_swz_assign": {"u_mode": 0.8},
        "builtins": {"u_x": 0.137},
    }
    global_max_err = 0.0
    compiled = {}
    for name, src in SKSL_PROGRAMS.items():
        prog = parse_sksl(src)
        comp = compile_sksl(prog)
        interp = SkslInterpreter(prog)
        compiled[name] = comp
        uni = uniform_sets[name]
        maxerr = 0.0
        checked = 0
        for _ in range(100):
            x = rng.uniform(0, W)
            y = rng.uniform(0, H)
            a = interp.run([x, y], uniforms=uni, w=W, h=H, time=1.3, frame=7.0)
            b = comp.eval([x, y], uniforms=uni, w=W, h=H, time=1.3, frame=7.0)
            if len(a) != len(b):
                raise AssertionError(f"SkSL {name}: interpreter width {len(a)} != VM width {len(b)}")
            for u, v in zip(a, b):
                if math.isfinite(u) and math.isfinite(v):
                    maxerr = max(maxerr, abs(u - v))
            checked += 1
        global_max_err = max(global_max_err, maxerr)
        check(maxerr <= 1e-4, f"SkSL {name}: interpreter vs C VM max error {maxerr:.3e} <= 1e-4")
        print(f"  {name:22s} ncode={comp.ncode:3d} uniforms={comp.uniform_names} "
              f"max|interp-VM|={maxerr:.3e} ({checked} random coords)")
    print(f"  ALL SkSL programs max error = {global_max_err:.3e}")

    # render 3 full 512x512 programs
    render_times = {}
    for idx, (name, uni) in enumerate([("gradient", {"u_phase": 0.7}),
                                       ("plasma", {"u_speed": 1.15}),
                                       ("swirl", {"u_twist": 3.4})]):
        comp = compiled[name]
        sk._SKSL_BUILD_CACHE[SKSL_PROGRAMS[name]] = comp  # warm compile cache; time pure VM render
        t0 = time.perf_counter()
        dl = sk.DisplayList(512, 512, clear="#000000")
        dl.draw_rect([0, 0, 512, 512], {"shader": {
            "type": "sksl", "source": SKSL_PROGRAMS[name], "uniforms": uni,
            "timeScale": 1.0}})
        rgba = sk.render_rgba(dl, frame=0, fps=1, time=0.8)
        dt = time.perf_counter() - t0
        render_times[name] = dt
        # determinism: re-render
        rgba2 = sk.render_rgba(dl, frame=0, fps=1, time=0.8)
        sha1 = hashlib.sha256(rgba.tobytes()).hexdigest()
        sha2 = hashlib.sha256(rgba2.tobytes()).hexdigest()
        path = os.path.join(OUT_DIR, f"sksl_{idx}.png")
        Image.fromarray(rgba[..., :3], "RGB").save(path)
        mean = float(rgba[..., :3].mean())
        std = float(rgba[..., :3].astype(np.float64).std())
        ncolors = len(np.unique(rgba[..., :3].reshape(-1, 3), axis=0))
        check(sha1 == sha2, f"SkSL {name} 512x512 render deterministic sha256 {sha1[:16]}")
        check(mean > 30 and std > 15 and ncolors > 400,
              f"SkSL {name} 512x512 non-blank/varied mean={mean:.1f} std={std:.1f} colors={ncolors}")
        print(f"  sksl_{idx}.png ({name:8s}) t={dt*1000:.1f}ms mean={mean:.1f} std={std:.1f} "
              f"colors={ncolors} sha256={sha1[:16]}")
    check(max(render_times.values()) < 10.0, "SkSL 512x512 CPU VM render fast (<10s)")

    # error handling: malformed programs -> clean SkslError with position / message
    bad_cases = [
        ("syntax_semicolon", "half4 main(float2 p) { return half4(1.0, 0.0, 0.0, 1.0) }"),
        ("ctor_width", "half4 main(float2 p) { float2 a = float3(1.0,2.0,3.0); return half4(a, 0.0, 1.0); }"),
        ("bin_width", "half4 main(float2 p) { return vec4(1.0,0.0,0.0,1.0) + vec3(1.0); }"),
        ("undefined_var", "half4 main(float2 p) { return half4(unknownVar, 0.0, 0.0, 1.0); }"),
        ("unterminated_comment", "half4 main(float2 p) { /* oops }"),
        ("break_unsupported", "half4 main(float2 p) { break; return half4(1.0); }"),
        ("nonconst_loop", "half4 main(float2 p) { int n = 4; float s = 0.0; for (int i = 0; i < n; i++) { s += 1.0; } return half4(s); }"),
        ("assign_uniform", "uniform float u_a; half4 main(float2 p) { u_a = 1.0; return half4(1.0); }"),
        ("return_width", "half4 main(float2 p) { return half4(1.0, 0.0, 0.0); }"),
        ("bad_swizzle", "half4 main(float2 p) { float2 a = float2(1.0, 2.0); return half4(a.xzw, 1.0); }"),
        ("bad_token", "half4 main(float2 p) { return @half4(1.0); }"),
    ]
    for nm, src in bad_cases:
        raised = None
        try:
            compile_sksl(src)
        except SkslError as ex:
            raised = ex
        except Exception as ex:  # noqa: BLE001
            raise AssertionError(f"bad shader {nm} raised non-SkslError {type(ex).__name__}: {ex}")
        check(raised is not None, f"malformed SkSL `{nm}` raises SkslError")
        if raised.line is not None:
            check(raised.col is not None, f"malformed SkSL `{nm}` error has position line/col")
        print(f"  reject {nm:20s}: {raised}")
    # unterminated comment should have position
    try:
        compile_sksl(bad_cases[4][1])
    except SkslError as ex:
        check(ex.line is not None and ex.col is not None, "unterminated comment error has line/col")

    # static bytecode verifier catches corrupted code
    comp = compiled["gradient"]
    good = list(comp.code)
    nunif = len(comp.uniform_names)
    corrupt_cases = []
    # 1) pop with empty stack: replace first instruction
    bad = list(good)
    bad[0] = (sksl.OP_POP, 0, 0, 0, (0.0, 0.0, 0.0, 0.0))
    corrupt_cases.append(("underflow_at_entry", bad, nunif))
    # 2) jump out of range (use branch shader which has JMPs)
    comp_j = compiled["branches_swz_assign"]
    bad = list(comp_j.code)
    idx = next(i for i, ins in enumerate(bad) if ins[0] == sksl.OP_JMP)
    op, a, b, n, f = bad[idx]
    bad[idx] = (op, len(bad) + 7, b, n, f)
    corrupt_cases.append(("bad_jump_target", bad, len(comp_j.uniform_names)))
    # 3) out-of-range local slot
    bad = list(good)
    idx = next(i for i, ins in enumerate(bad) if ins[0] == sksl.OP_STORE)
    op, a, b, n, f = bad[idx]
    bad[idx] = (op, 200, b, n, f)
    corrupt_cases.append(("bad_local_slot", bad, nunif))
    # 4) CALL wrong argc
    bad = list(good)
    idx = next(i for i, ins in enumerate(bad) if ins[0] == sksl.OP_CALL)
    op, a, b, n, f = bad[idx]
    bad[idx] = (op, a, 0, n, f)
    corrupt_cases.append(("call_bad_argc", bad, nunif))
    # 5) remove final return -> falls off / stack mismatch
    bad = [ins for ins in good if ins[0] != sksl.OP_RETURN]
    corrupt_cases.append(("no_return", bad, nunif))
    for nm, bad, nu in corrupt_cases:
        raised = None
        try:
            sksl.verify_bytecode(bad, nu)
        except SkslError as ex:
            raised = ex
        check(raised is not None, f"static verifier rejects corrupted bytecode `{nm}`")
        print(f"  verifier rejects {nm:18s}: {raised}")

    # C VM guard canary + malicious bytecode safety
    lib = sksl._lib()
    from ctypes import c_float, c_int, c_uint8, c_void_p
    # normal render with guard canaries around output buffer
    test_src = """
    uniform float u_a;
    half4 main(float2 p) { float2 uv = p / iResolution.xy; return half4(uv.x, uv.y, u_a, 1.0); }
    """
    comp2 = compile_sksl(test_src)
    w2, h2 = 32, 16
    nbytes = w2 * h2 * 4
    guard = (c_uint8 * (nbytes + 64))()
    ctypes.memset(guard, 0xA5, nbytes + 64)
    ub, nu = comp2._uniform_bytes({"u_a": 0.25}, w2, h2, 0.0, 0.0)
    ubuf = ctypes.create_string_buffer(ub, max(1, len(ub)))
    cbuf = ctypes.create_string_buffer(comp2.code_bytes, len(comp2.code_bytes))
    rc = lib.rr_sksl_render(cbuf, comp2.ncode, ubuf, nu, w2, h2, None,
                            ctypes.cast(ctypes.byref(guard, 32), c_void_p))
    garr = np.frombuffer(guard, dtype=np.uint8)
    out_bytes = garr[32:32 + nbytes].copy()
    canary_ok = bool(np.all(garr[:32] == 0xA5) and np.all(garr[32 + nbytes:] == 0xA5))
    ref = comp2.render_rgba(w2, h2, uniforms={"u_a": 0.25})
    check(rc == 0 and canary_ok and out_bytes.tobytes() == ref,
          f"C VM render guard-canary test rc={rc} canary_ok={canary_ok} bytes_match={out_bytes.tobytes()==ref}")
    print(f"  C VM guard canary render: rc={rc} canaries_intact={canary_ok} bytes_match={out_bytes.tobytes()==ref}")

    # handcrafted malformed bytecode must return negative error, never touch guard buffer
    def pack_instr(op, a=0, b=0, n=0, f=(0.0, 0.0, 0.0, 0.0)):
        return struct.pack("<iiii4f", op, a, b, n, f[0], f[1], f[2], f[3])

    malformed = {
        "underflow_return": pack_instr(sksl.OP_RETURN),
        "underflow_add": pack_instr(sksl.OP_CONST, n=1, f=(1.0, 0, 0, 0)) + pack_instr(sksl.OP_ADD) + pack_instr(sksl.OP_RETURN),
        "swizzle_oob": pack_instr(sksl.OP_CONST, n=2, f=(1.0, 2.0, 0, 0)) + pack_instr(sksl.OP_SWIZZLE, a=3, n=1) + pack_instr(sksl.OP_RETURN),
        "ctor_bad": pack_instr(sksl.OP_CONST, n=2, f=(1.0, 2.0, 0, 0)) + pack_instr(sksl.OP_CTOR, a=4, b=1, n=4) + pack_instr(sksl.OP_RETURN),
        "bad_opcode": pack_instr(999) + pack_instr(sksl.OP_RETURN),
        "bad_uniform_idx": pack_instr(sksl.OP_UNIFORM, a=7) + pack_instr(sksl.OP_RETURN),
        "pop_empty": pack_instr(sksl.OP_POP) + pack_instr(sksl.OP_RETURN),
    }
    for nm, raw in malformed.items():
        code_buf = ctypes.create_string_buffer(raw, len(raw))
        u0 = ctypes.create_string_buffer(8)
        out4 = (c_float * 6)()   # 4 + 2 guard floats
        for i in range(6):
            out4[i] = 777.0
        out_n = c_int(-55)
        rc = lib.rr_sksl_eval_pixel(code_buf, len(raw) // 32, u0, 0,
                                    1.5, 2.5, ctypes.cast(out4, ctypes.POINTER(c_float)),
                                    ctypes.byref(out_n))
        guard_ok = all(out4[i] == 777.0 for i in (4, 5)) and out_n.value == -55
        g2 = (c_uint8 * (64 + 64))()
        ctypes.memset(g2, 0x5A, 128)
        rc2 = lib.rr_sksl_render(code_buf, len(raw) // 32, u0, 0, 4, 4, None,
                                 ctypes.cast(ctypes.byref(g2, 32), c_void_p))
        garr2 = np.frombuffer(g2, dtype=np.uint8)
        guard_ok2 = bool(np.all(garr2[:32] == 0x5A) and np.all(garr2[96:] == 0x5A))
        check(rc < 0 and guard_ok and rc2 < 0 and guard_ok2,
              f"C VM malformed bytecode `{nm}` returns negative rc={rc}/{rc2}, guards intact={guard_ok}/{guard_ok2}")
        print(f"  C VM malformed `{nm:18s}` -> rc={rc}, render_rc={rc2}, guards_ok={guard_ok and guard_ok2}")
    print(f"  [B] {len(PASSED)} checks passed so far")
    return render_times


# ============================================================================
# Section C: wgpu Vulkan compute + render pipelines
# ============================================================================

class GpuLib:
    def __init__(self):
        self.path = os.path.join(HERE, "wgpu_backend", "target", "release", "librr_wgpu.so")
        if not os.path.exists(self.path):
            raise RuntimeError(f"missing {self.path}; build wgpu_backend first")
        self.lib = ctypes.CDLL(self.path)
        L = self.lib
        L.rr_gpu_init.restype = ctypes.c_int
        L.rr_gpu_device_name.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        L.rr_gpu_device_name.restype = ctypes.c_int
        L.rr_gpu_info_json.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        L.rr_gpu_info_json.restype = ctypes.c_int
        L.rr_gpu_linear_gradient.argtypes = [
            ctypes.c_int, ctypes.c_int,
            ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ]
        L.rr_gpu_linear_gradient.restype = ctypes.c_int
        L.rr_gpu_blur_rgba.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_float, ctypes.c_void_p, ctypes.c_void_p,
        ]
        L.rr_gpu_blur_rgba.restype = ctypes.c_int
        L.rr_gpu_swirl_plasma.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_float, ctypes.c_void_p,
        ]
        L.rr_gpu_swirl_plasma.restype = ctypes.c_int
        L.rr_gpu_draw_tris.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
        ]
        L.rr_gpu_draw_tris.restype = ctypes.c_int
        L.rr_gpu_shutdown.argtypes = []
        L.rr_gpu_shutdown.restype = None


def cbuf_alloc(nbytes):
    buf = (ctypes.c_uint8 * (nbytes + 64))()
    ctypes.memset(buf, 0xA5, nbytes + 64)
    return buf


def cbuf_out(buf, nbytes):
    return ctypes.cast(ctypes.byref(buf, 32), ctypes.c_void_p)


def cbuf_check(buf, nbytes):
    arr = np.frombuffer(buf, dtype=np.uint8)
    return bool(np.all(arr[:32] == 0xA5) and np.all(arr[32 + nbytes:] == 0xA5))


def cbuf_read(buf, nbytes):
    arr = np.frombuffer(buf, dtype=np.uint8, count=nbytes, offset=32)
    return arr.copy()


def gpu_linear_gradient(gpu, w, h, x0, y0, x1, y1, c0, c1):
    nb = w * h * 4
    buf = cbuf_alloc(nb)
    t0 = time.perf_counter()
    rc = gpu.lib.rr_gpu_linear_gradient(w, h, x0, y0, x1, y1, c0, c1, cbuf_out(buf, nb))
    dt = time.perf_counter() - t0
    if rc != 0:
        raise RuntimeError(f"rr_gpu_linear_gradient rc={rc}")
    if not cbuf_check(buf, nb):
        raise RuntimeError("rr_gpu_linear_gradient wrote outside output buffer (canary)")
    return cbuf_read(buf, nb).reshape(h, w, 4), dt


def gpu_blur(gpu, w, h, sigma, inp_rgba8):
    nb = w * h * 4
    inp = np.ascontiguousarray(inp_rgba8, dtype=np.uint8)
    buf = cbuf_alloc(nb)
    t0 = time.perf_counter()
    rc = gpu.lib.rr_gpu_blur_rgba(w, h, sigma, inp.ctypes.data_as(ctypes.c_void_p),
                                  cbuf_out(buf, nb))
    dt = time.perf_counter() - t0
    if rc != 0:
        raise RuntimeError(f"rr_gpu_blur_rgba rc={rc}")
    if not cbuf_check(buf, nb):
        raise RuntimeError("rr_gpu_blur_rgba wrote outside output buffer (canary)")
    return cbuf_read(buf, nb).reshape(h, w, 4), dt


def gpu_plasma(gpu, w, h, t):
    nb = w * h * 4
    buf = cbuf_alloc(nb)
    t0 = time.perf_counter()
    rc = gpu.lib.rr_gpu_swirl_plasma(w, h, t, cbuf_out(buf, nb))
    dt = time.perf_counter() - t0
    if rc != 0:
        raise RuntimeError(f"rr_gpu_swirl_plasma rc={rc}")
    if not cbuf_check(buf, nb):
        raise RuntimeError("rr_gpu_swirl_plasma wrote outside output buffer (canary)")
    return cbuf_read(buf, nb).reshape(h, w, 4), dt


def gpu_draw_tris(gpu, w, h, verts, indices):
    nb = w * h * 4
    v = np.ascontiguousarray(verts, dtype=np.float32)
    idx = np.ascontiguousarray(indices, dtype=np.uint32)
    buf = cbuf_alloc(nb)
    t0 = time.perf_counter()
    rc = gpu.lib.rr_gpu_draw_tris(w, h, v.ctypes.data_as(ctypes.c_void_p), len(v) // 7,
                                  idx.ctypes.data_as(ctypes.c_void_p), len(idx),
                                  cbuf_out(buf, nb))
    dt = time.perf_counter() - t0
    if rc != 0:
        raise RuntimeError(f"rr_gpu_draw_tris rc={rc}")
    if not cbuf_check(buf, nb):
        raise RuntimeError("rr_gpu_draw_tris wrote outside output buffer (canary)")
    return cbuf_read(buf, nb).reshape(h, w, 4), dt


def cpu_linear_gradient_ref(w, h, x0, y0, x1, y1, c0, c1):
    def unpackf(c):
        return np.array([((c >> 24) & 255) / 255.0, ((c >> 16) & 255) / 255.0,
                         ((c >> 8) & 255) / 255.0, (c & 255) / 255.0], dtype=np.float32)
    xs = np.arange(w, dtype=np.float32) + np.float32(0.5)
    ys = np.arange(h, dtype=np.float32) + np.float32(0.5)
    X = xs[None, :]
    Y = ys[:, None]
    p0x = np.float32(x0); p0y = np.float32(y0)
    dx = np.float32(x1 - x0); dy = np.float32(y1 - y0)
    den = np.float32(max(float(dx * dx + dy * dy), 1e-12))
    t = ((X - p0x) * dx + (Y - p0y) * dy) / den
    t = np.clip(t, 0.0, 1.0).astype(np.float32)
    c0f = unpackf(c0); c1f = unpackf(c1)
    out = np.empty((h, w, 4), dtype=np.uint8)
    one = np.float32(1.0)
    for k in range(4):
        c = c0f[k] * (one - t) + c1f[k] * t
        out[..., k] = np.floor(np.clip(c, 0.0, 1.0) * np.float32(255.0) + np.float32(0.5)).astype(np.uint8)
    return out


def cpu_blur_ref(w, h, sigma, inp):
    """Reference matching GPU: straight RGBA8 -> premul f32 -> separable clamp Gaussian."""
    radius = int(max(1, min(32, math.ceil(sigma * 3.0))))
    sd = float(sigma)
    raw = [np.float32(math.exp(-(i * i) / (2.0 * sd * sd))) for i in range(-radius, radius + 1)]
    ssum = sum(float(x) for x in raw)
    weights = np.array([float(np.float32(float(x) / ssum)) for x in raw], dtype=np.float64)
    arr = inp.astype(np.float64) / 255.0
    a = arr[..., 3:4]
    prem = np.concatenate([arr[..., :3] * a, a], axis=-1)  # f64 premul of f32-rounded inputs
    # actually premultiply in f32 then cast f64 like GPU/CPU pipeline
    arr32 = inp.astype(np.float32) / np.float32(255.0)
    a32 = arr32[..., 3:4]
    prem = np.concatenate([arr32[..., :3] * a32, a32], axis=-1).astype(np.float64)

    def blur_axis(src, axis):
        pad = [(0, 0), (0, 0), (0, 0)]
        pad[axis] = (radius, radius)
        p = np.pad(src, pad, mode="edge")
        acc = np.zeros_like(src)
        n = src.shape[axis]
        for k in range(2 * radius + 1):
            if axis == 0:
                acc += weights[k] * p[k:k + n, :, :]
            else:
                acc += weights[k] * p[:, k:k + n, :]
        return acc
    tmp = blur_axis(prem, 1)
    out_p = blur_axis(tmp, 0)
    a_out = out_p[..., 3:4]
    safe = np.maximum(a_out, 1e-6)
    rgb = np.where(a_out > 1e-6, out_p[..., :3] / safe, 0.0)
    vals = np.concatenate([np.clip(rgb, 0.0, 1.0), np.clip(a_out, 0.0, 1.0)], axis=-1)
    return np.floor(vals * 255.0 + 0.5).astype(np.uint8)


def cpu_plasma_ref(w, h, t):
    xs = (np.arange(w, dtype=np.float32) + np.float32(0.5))
    ys = (np.arange(h, dtype=np.float32) + np.float32(0.5))
    X = np.broadcast_to(xs[None, :], (h, w)).astype(np.float32)
    Y = np.broadcast_to(ys[:, None], (h, w)).astype(np.float32)
    wf = np.float32(w); hf = np.float32(h); tf = np.float32(t)
    u = (X - wf * np.float32(0.5)) / (hf * np.float32(0.5))
    v = (Y - hf * np.float32(0.5)) / (hf * np.float32(0.5))
    r = np.sqrt(u * u + v * v)
    ang = np.arctan2(v, u) + np.float32(2.5) * np.exp(-r * np.float32(2.0)) + tf
    su = r * np.cos(ang)
    sv = r * np.sin(ang)
    rr = np.clip(np.float32(0.5) + np.float32(0.5) * np.sin(su * np.float32(6.0) + tf * np.float32(1.3)), 0.0, 1.0)
    gg = np.clip(np.float32(0.5) + np.float32(0.5) * np.sin(sv * np.float32(6.0) - tf * np.float32(0.9) + np.float32(2.094)), 0.0, 1.0)
    bb = np.clip(np.float32(0.5) + np.float32(0.5) * np.sin((su + sv) * np.float32(5.0) + tf * np.float32(0.7) + np.float32(4.188)), 0.0, 1.0)
    out = np.empty((h, w, 4), dtype=np.uint8)
    for i, ch in enumerate((rr, gg, bb)):
        out[..., i] = np.floor(ch.astype(np.float32) * np.float32(255.0) + np.float32(0.5)).astype(np.uint8)
    out[..., 3] = 255
    return out


def cpu_tri_raster_ref(w, h, verts, indices):
    """CPU barycentric rasterizer matching wgpu pipeline (pixel-center sampling,
    z-buffer LessEqual, alpha blend, straight color). Returns (rgba8, interior_mask)."""
    verts = np.asarray(verts, dtype=np.float64).reshape(-1, 7)
    idx = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    W, H = int(w), int(h)
    # premultiplied float canvas for blending (source is straight vertex color)
    canvas = np.zeros((H, W, 4), dtype=np.float32)
    zbuf = np.ones((H, W), dtype=np.float64)
    xg = np.arange(W, dtype=np.float64)[None, :] + 0.5
    yg = np.arange(H, dtype=np.float64)[:, None] + 0.5
    X = np.broadcast_to(xg, (H, W))
    Y = np.broadcast_to(yg, (H, W))
    tri_mask = np.zeros((H, W), dtype=bool)
    for (i0, i1, i2) in idx:
        p0 = verts[i0]; p1 = verts[i1]; p2 = verts[i2]
        x0, y0, z0 = p0[0], p0[1], p0[2]
        x1, y1, z1 = p1[0], p1[1], p1[2]
        x2, y2, z2 = p2[0], p2[1], p2[2]
        den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(den) < 1e-12:
            continue
        w0 = ((y1 - y2) * (X - x2) + (x2 - x1) * (Y - y2)) / den
        w1 = ((y2 - y0) * (X - x2) + (x0 - x2) * (Y - y2)) / den
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-9) & (w1 >= -1e-9) & (w2 >= -1e-9)
        zval = w0 * z0 + w1 * z1 + w2 * z2
        # tolerance 0 on z: depth LessEqual
        depth_ok = inside & (zval <= zbuf + 1e-9)
        tri_mask |= inside
        if not depth_ok.any():
            continue
        r = w0 * p0[3] + w1 * p1[3] + w2 * p2[3]
        g = w0 * p0[4] + w1 * p1[4] + w2 * p2[4]
        b = w0 * p0[5] + w1 * p1[5] + w2 * p2[5]
        a = w0 * p0[6] + w1 * p1[6] + w2 * p2[6]
        sa = a.astype(np.float32)
        sr = r.astype(np.float32); sg = g.astype(np.float32); sb = b.astype(np.float32)
        dst = canvas
        out_rgb = np.stack([sr * sa, sg * sa, sb * sa], axis=-1) + dst[..., :3] * (1.0 - sa[..., None])
        out_a = sa + dst[..., 3] * (1.0 - sa)
        canvas[..., :3] = np.where(depth_ok[..., None], out_rgb, dst[..., :3])
        canvas[..., 3] = np.where(depth_ok, out_a, dst[..., 3])
        zbuf = np.where(depth_ok, zval, zbuf)
    a = canvas[..., 3:4]
    safe = np.where(a > 1e-6, a, 1.0)
    rgb = np.where(a > 1e-6, canvas[..., :3] / safe, 0.0)
    vals = np.concatenate([np.clip(rgb, 0.0, 1.0), np.clip(a, 0.0, 1.0)], axis=-1)
    out8 = np.floor(vals * 255.0 + 0.5).astype(np.uint8)
    # interior mask: distance to all triangle edges > 1.5 px (and not too near background?)
    # compute min distance to edges for every pixel; interior = tri_mask or outside, exclude near-edge band
    min_d = np.full((H, W), 1e9, dtype=np.float64)
    for (i0, i1, i2) in idx:
        for ia, ib in ((i0, i1), (i1, i2), (i2, i0)):
            ax, ay = verts[ia, 0], verts[ia, 1]
            bx, by = verts[ib, 0], verts[ib, 1]
            ex, ey = bx - ax, by - ay
            L2 = ex * ex + ey * ey
            if L2 < 1e-12:
                d = np.hypot(X - ax, Y - ay)
            else:
                tpar = np.clip(((X - ax) * ex + (Y - ay) * ey) / L2, 0.0, 1.0)
                px = ax + tpar * ex; py = ay + tpar * ey
                d = np.hypot(X - px, Y - py)
            min_d = np.minimum(min_d, d)
    interior = min_d > 1.5
    return out8, interior, tri_mask


def test_wgpu():
    print("\n=== [C] wgpu Vulkan compute + render pipelines ===")
    gpu = GpuLib()
    rc = gpu.lib.rr_gpu_init()
    check(rc == 1, f"rr_gpu_init() returned {rc}")
    name_buf = ctypes.create_string_buffer(512)
    n = gpu.lib.rr_gpu_device_name(name_buf, 512)
    dev_name = name_buf.value.decode()
    info_buf = ctypes.create_string_buffer(2048)
    gpu.lib.rr_gpu_info_json(info_buf, 2048)
    info = json.loads(info_buf.value.decode())
    print(f"  adapter info: {json.dumps(info)}")
    print(f"  rr_gpu_device_name: '{dev_name}'")
    check(n > 0 and info.get("backend") == "Vulkan", f"wgpu backend is Vulkan: {info}")
    check(("llvmpipe" in dev_name.lower()) or ("lavapipe" in dev_name.lower()),
          f"Vulkan adapter is software llvmpipe/lavapipe: {dev_name}")
    check(info.get("device_type") == "Cpu", f"adapter deviceType Cpu (software Vulkan): {info.get('device_type')}")
    print("  NOTE: /dev/dri absent -> Mesa llvmpipe (LLVM) software Vulkan ICD executing real SPIR-V pipelines on CPU.")

    # CLI selftest: zero validation errors, no panic
    cli = os.path.join(HERE, "wgpu_backend", "target", "release", "rr_wgpu_cli")
    env = dict(os.environ)
    env["RUST_BACKTRACE"] = "1"
    p = subprocess.run([cli, "--selftest"], capture_output=True, text=True, timeout=180, env=env)
    print(f"  CLI --selftest rc={p.returncode} stdout={p.stdout.strip()[:220]}")
    check(p.returncode == 0 and '"ok":true' in p.stdout,
          f"rr_wgpu_cli --selftest rc={p.returncode}")
    check("panicked" not in p.stderr.lower() and "validation error" not in p.stderr.lower(),
          f"CLI selftest clean stderr (no panic/validation): {p.stderr.strip()[:200]}")
    p2 = subprocess.run([cli], capture_output=True, text=True, timeout=60, env=env)
    check(p2.returncode == 0 and '"backend":"Vulkan"' in p2.stdout,
          f"rr_wgpu_cli info JSON valid: {p2.stdout.strip()[:160]}")

    timings = {}

    # --- GPU linear gradient vs CPU reference ---
    gw, gh = 512, 256
    c0, c1 = 0xFF6A00FF, 0x2040FFFF
    gimg, dt = gpu_linear_gradient(gpu, gw, gh, 20.0, 10.0, 460.0, 220.0, c0, c1)
    timings["gpu_gradient_512x256"] = dt
    ref = cpu_linear_gradient_ref(gw, gh, 20.0, 10.0, 460.0, 220.0, c0, c1)
    ps = psnr_rgb(gimg, ref)
    maxd = int(np.abs(gimg.astype(int) - ref.astype(int)).max())
    check(ps >= 48.0, f"GPU linear gradient vs CPU reference PSNR={ps:.2f} dB >= 48 dB")
    print(f"  [GPU gradient 512x256] PSNR={ps:.2f} dB, max_abs_diff={maxd}, t={dt*1000:.1f} ms")

    # --- GPU Gaussian blur vs CPU reference ---
    bw, bh = 256, 192
    bimg = np.zeros((bh, bw, 4), dtype=np.uint8)
    bimg[30:100, 30:110] = [240, 240, 240, 255]
    yy, xx = np.mgrid[0:bh, 0:bw]
    bimg[(xx - 180) ** 2 + (yy - 60) ** 2 <= 35 ** 2] = [220, 60, 40, 128]
    bimg[120:170, 80:220] = [40, 210, 120, 200]
    bimg[(xx - 60) ** 2 + (yy - 140) ** 2 <= 28 ** 2] = [40, 100, 240, 60]
    sigma = 3.0
    gblur, dt = gpu_blur(gpu, bw, bh, sigma, bimg)
    timings["gpu_blur_256x192"] = dt
    cblur = cpu_blur_ref(bw, bh, sigma, bimg)
    ps_b = psnr_rgb(gblur, cblur)
    ps_ba = psnr_rgb(gblur, cblur) if True else 0.0
    # include alpha in extra report
    da = gblur[..., 3].astype(np.float64) - cblur[..., 3].astype(np.float64)
    mse_a = float(np.mean(da * da))
    psnr_a = float("inf") if mse_a < 1e-12 else 10 * math.log10(255 * 255 / mse_a)
    maxd_b = int(np.abs(gblur.astype(int) - cblur.astype(int)).max())
    check(ps_b >= 48.0, f"GPU Gaussian blur vs CPU reference PSNR={ps_b:.2f} dB >= 48 dB")
    print(f"  [GPU blur 256x192 sigma={sigma}] PSNR_RGB={ps_b:.2f} dB PSNR_A={psnr_a:.2f} dB "
          f"max_abs_diff={maxd_b}, t={dt*1000:.1f} ms")
    # verify semi-transparent region isn't double-premultiplied: center of red circle
    check(np.allclose(gblur[60, 180, :3].astype(int), cblur[60, 180, :3].astype(int), atol=3),
          f"GPU blur semi-transparent pixel matches CPU ref: gpu={gblur[60,180]} cpu={cblur[60,180]}")

    # --- GPU swirl plasma vs CPU reference ---
    pw, ph = 384, 256
    gpl, dt = gpu_plasma(gpu, pw, ph, 0.8)
    timings["gpu_plasma_384x256"] = dt
    cpl = cpu_plasma_ref(pw, ph, 0.8)
    ps_p = psnr_rgb(gpl, cpl)
    check(ps_p >= 48.0, f"GPU swirl plasma vs CPU reference PSNR={ps_p:.2f} dB >= 48 dB")
    print(f"  [GPU plasma 384x256] PSNR={ps_p:.2f} dB, max_abs_diff={int(np.abs(gpl.astype(int)-cpl.astype(int)).max())}, t={dt*1000:.1f} ms")

    # --- GPU triangle render pipeline vs CPU barycentric rasterizer ---
    tw, th = 320, 240
    verts = [
        # main big triangle R->G->B gradient
        20, 200, 0.2, 1.0, 0.15, 0.15, 1.0,
        160, 25, 0.2, 0.15, 1.0, 0.25, 1.0,
        300, 200, 0.2, 0.15, 0.25, 1.0, 1.0,
        # overlapping triangle with larger z (0.5) -> hidden behind z=0.2 in overlap
        60, 50, 0.5, 1.0, 0.9, 0.1, 1.0,
        200, 50, 0.5, 1.0, 0.9, 0.1, 1.0,
        130, 160, 0.5, 1.0, 0.9, 0.1, 1.0,
        # foreground triangle z=0.1 on top of both, yellow->cyan
        200, 110, 0.1, 1.0, 0.95, 0.2, 1.0,
        310, 60, 0.1, 0.2, 1.0, 0.95, 1.0,
        290, 170, 0.1, 0.6, 0.3, 1.0, 1.0,
    ]
    indices = [0, 1, 2, 3, 4, 5, 6, 7, 8]
    gtris, dt = gpu_draw_tris(gpu, tw, th, verts, indices)
    timings["gpu_tris_320x240"] = dt
    ctris, interior, trimask = cpu_tri_raster_ref(tw, th, verts, indices)
    ps_full = psnr_rgb(gtris, ctris)
    ps_int = psnr_rgb(gtris, ctris, mask=interior)
    maxd_t = int(np.abs(gtris.astype(int) - ctris.astype(int)).max())
    check(ps_int >= 48.0, f"GPU triangle render interior PSNR={ps_int:.2f} dB >= 48 dB")
    check(trimask.mean() > 0.15, f"triangle scene covers frame ({trimask.mean()*100:.1f}%)")
    print(f"  [GPU tris 320x240] interior PSNR={ps_int:.2f} dB, full-frame PSNR={ps_full:.2f} dB, "
          f"max_abs_diff={maxd_t}, t={dt*1000:.1f} ms")
    # depth test sanity: overlap region under z=0.5 triangle should show main triangle (not red)
    # pixel (row=100, col=120): inside main triangle and behind red z=0.5 triangle; foreground? check
    print(f"    depth-check pixel (100,120): GPU={gtris[100,120][:3]} CPU={ctris[100,120][:3]}")
    # side-by-side PNG: GPU | CPU | abs diff x4
    def over_dark(img):
        premul = to_premul_rgba8(img)
        bg = np.array([0.06, 0.06, 0.09, 1.0], dtype=np.float32)
        comp = sk._blend(np.broadcast_to(bg, premul.shape), premul, "srcOver")
        return sk.premul_to_rgba8(comp)[..., :3]
    g_rgb = over_dark(gtris)
    c_rgb = over_dark(ctris)
    diff_rgb = np.clip(np.abs(g_rgb.astype(int) - c_rgb.astype(int)) * 4, 0, 255).astype(np.uint8)
    side = np.concatenate([g_rgb, c_rgb, diff_rgb], axis=1)
    Image.fromarray(side, "RGB").save(os.path.join(OUT_DIR, "gpu_tris_vs_cpu.png"))
    print("  saved /tmp/skia_test_out/gpu_tris_vs_cpu.png (GPU | CPU | 4x abs diff)")

    # --- bounds / safety checks (no crash, nonzero rc) ---
    bad_buf = (ctypes.c_uint8 * 16)()
    rc_null = gpu.lib.rr_gpu_linear_gradient(8, 8, 0, 0, 8, 8, c0, c1, None)
    check(rc_null < 0, f"GPU gradient null output rejected rc={rc_null}")
    rc_dim = gpu.lib.rr_gpu_linear_gradient(0, 8, 0, 0, 8, 8, c0, c1, ctypes.cast(bad_buf, ctypes.c_void_p))
    check(rc_dim < 0, f"GPU gradient zero width rejected rc={rc_dim}")
    rc_big = gpu.lib.rr_gpu_linear_gradient(100000, 100000, 0, 0, 8, 8, c0, c1, ctypes.cast(bad_buf, ctypes.c_void_p))
    check(rc_big < 0, f"GPU gradient oversize rejected rc={rc_big}")
    rc_nt = gpu.lib.rr_gpu_draw_tris(8, 8, None, 0, None, 0, ctypes.cast(bad_buf, ctypes.c_void_p))
    check(rc_nt < 0, f"GPU draw_tris no verts rejected rc={rc_nt}")
    print(f"  bounds checks: null_out={rc_null} zero_dim={rc_dim} oversize={rc_big} no_verts={rc_nt}")
    return gpu, timings


# ============================================================================
# Composite showcase (CPU Skia display list vs wgpu GPU-accelerated layers)
# ============================================================================

def rounded_rect_path(x, y, w, h, r):
    r = min(r, w * 0.5, h * 0.5)
    return [
        ["M", x + r, y],
        ["L", x + w - r, y],
        ["Q", x + w, y, x + w, y + r],
        ["L", x + w, y + h - r],
        ["Q", x + w, y + h, x + w - r, y + h],
        ["L", x + r, y + h],
        ["Q", x, y + h, x, y + h - r],
        ["L", x, y + r],
        ["Q", x, y, x + r, y],
        ["Z"],
    ]


def star_path_pts(cx, cy, outer_r, inner_r, spikes=5, rot_deg=-90):
    pts = []
    for i in range(spikes * 2):
        ang = math.radians(rot_deg + i * 180.0 / spikes)
        rr = outer_r if i % 2 == 0 else inner_r
        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
    return [["M", *pts[0]]] + [["L", *p] for p in pts[1:]] + [["Z"]]


def add_vector_overlays(dl):
    """Vector card / star / arcs / title bars (used on CPU showcase and GPU overlay)."""
    # drop-shadowed glass card on the right (true SaveLayer + DropShadow image filter)
    dl.save_layer({"imageFilter": {"type": "dropShadow", "dx": 12, "dy": 16, "sigma": 11,
                                  "color": "#000000dd"}})
    dl.draw_round_rect([760, 130, 440, 440], 32, 32, {"shader": {
        "type": "linearGradient", "start": [760, 130], "end": [1200, 570],
        "colors": ["#26345c", "#131c36"]}})
    dl.restore()
    # card border stroke
    dl.draw_round_rect([760, 130, 440, 440], 32, 32, {"style": "stroke", "strokeWidth": 3,
                                                      "color": "rgba(120,180,255,0.45)"})
    # ClipPath difference: translucent panel with circular cutout hole
    dl.save()
    dl.clip_path(points=[(960 + 72 * math.cos(a), 350 + 72 * math.sin(a))
                         for a in np.linspace(0, 2 * math.pi, 24, endpoint=False)],
                 op="difference")
    dl.draw_round_rect([792, 162, 376, 376], 20, 20, {"color": "rgba(255,255,255,0.10)"})
    dl.restore()
    # sweep-gradient 5-point star inside the hole
    dl.draw_path(star_path_pts(960, 350, 78, 33), {"shader": {
        "type": "sweepGradient", "center": [960, 350],
        "colors": ["#ff006e", "#fb5607", "#ffbe0b", "#3a86ff", "#8338ec", "#ff006e"]}})
    # stroked arc ring + dashed orbit + round-cap arc
    dl.draw_arc([876, 266, 168, 168], -90, 130, False, {
        "style": "stroke", "strokeWidth": 9, "strokeCap": "round", "color": "#38bdf8"})
    dl.draw_arc([890, 280, 140, 140], 150, 100, False, {
        "style": "stroke", "strokeWidth": 6, "strokeCap": "round", "color": "#f472b6"})
    dl.draw_line(820, 530, 1140, 530, {"style": "stroke", "strokeWidth": 5,
                                       "strokeCap": "round", "color": "rgba(244,246,251,0.75)",
                                       "strokeDash": {"intervals": [22, 13], "phase": 5}})
    # title bars (text substitute)
    dl.draw_round_rect([80, 52, 250, 22], 11, 11, {"color": "#f4f6fb"})
    dl.draw_round_rect([80, 86, 170, 13], 6.5, 6.5, {"color": "rgba(180,200,255,0.75)"})
    dl.draw_round_rect([720, 52, 120, 16], 8, 8, {"shader": {
        "type": "linearGradient", "start": [720, 52], "end": [840, 68],
        "colors": ["#22d3ee", "#a78bfa"]}})
    # badge: star with round join outline + solid circle dots
    dl.draw_circle(820, 640, 14, {"color": "#22d3ee"})
    dl.draw_circle(860, 640, 14, {"color": "#a78bfa"})
    dl.draw_circle(900, 640, 14, {"color": "#f472b6"})
    dl.draw_round_rect([80, 640, 240, 12], 6, 6, {"color": "rgba(255,255,255,0.35)"})
    dl.draw_round_rect([340, 640, 150, 12], 6, 6, {"color": "rgba(255,255,255,0.2)"})


def test_showcase(gpu, timings):
    print("\n=== [D] Composite showcase (CPU Skia vs wgpu GPU-accelerated layers) ===")
    W, H = 1280, 720
    t0 = 0.6
    grad_c0, grad_c1 = 0x0D1B3AFF, 0x3B1E6EFF
    grad_cpu_hex0 = "#" + format(grad_c0, "08x")
    grad_cpu_hex1 = "#" + format(grad_c1, "08x")

    # ---- shared layer 1: linear gradient
    dl_grad = sk.DisplayList(W, H, clear="#000000")
    dl_grad.draw_rect([0, 0, W, H], {"shader": {
        "type": "linearGradient", "start": [0, 0], "end": [W, H],
        "colors": [grad_cpu_hex0, grad_cpu_hex1]}})
    grad_cpu = sk.render_rgba(dl_grad)
    grad_gpu, dt = gpu_linear_gradient(gpu, W, H, 0.0, 0.0, float(W), float(H), grad_c0, grad_c1)
    timings["gpu_gradient_1280x720"] = dt
    ps_grad = psnr_rgb(grad_cpu, grad_gpu)
    check(ps_grad >= 48.0, f"showcase shared linear gradient GPU vs CPU Skia PSNR={ps_grad:.2f} dB >= 48 dB")
    print(f"  shared gradient 1280x720: PSNR={ps_grad:.2f} dB, gpu_t={dt*1000:.0f} ms")

    # ---- shared layer 2: SkSL swirl plasma vs WGSL swirl plasma
    dl_plasma = sk.DisplayList(W, H, clear="#000000")
    dl_plasma.draw_rect([0, 0, W, H], {"shader": {
        "type": "sksl", "source": PLASMA_SKSL, "timeScale": 1.0}})
    t0p = time.perf_counter()
    plasma_cpu = sk.render_rgba(dl_plasma, frame=0, fps=1, time=t0)
    dt_plasma_cpu = time.perf_counter() - t0p
    plasma_gpu, dt_pg = gpu_plasma(gpu, W, H, t0)
    timings["gpu_plasma_1280x720"] = dt_pg
    timings["cpu_sksl_plasma_1280x720"] = dt_plasma_cpu
    ps_plasma = psnr_rgb(plasma_cpu, plasma_gpu)
    check(ps_plasma >= 48.0, f"showcase shared plasma SkSL(CPU VM) vs WGSL(GPU) PSNR={ps_plasma:.2f} dB >= 48 dB")
    print(f"  shared plasma 1280x720: PSNR={ps_plasma:.2f} dB, cpu_sksl_t={dt_plasma_cpu*1000:.0f} ms, gpu_t={dt_pg*1000:.0f} ms")

    # ---- shared layer 3: Gaussian blur (Skia maskFilter CPU vs wgpu compute)
    orbs = [(170, 590, 46, "rgba(56,200,255,220)"),
            (310, 628, 34, "rgba(180,90,255,200)"),
            (1120, 610, 38, "rgba(52,220,160,190)")]
    dl_sharp = sk.DisplayList(W, H, clear=None)
    for cx, cy, r, col in orbs:
        dl_sharp.draw_circle(cx, cy, r, {"color": col})
    sharp_rgba = sk.render_rgba(dl_sharp)
    dl_blur = sk.DisplayList(W, H, clear=None)
    for cx, cy, r, col in orbs:
        dl_blur.draw_circle(cx, cy, r, {"color": col, "maskFilter": {"type": "blur", "sigma": 10}})
    t0b = time.perf_counter()
    blur_cpu = sk.render_rgba(dl_blur)
    dt_blur_cpu = time.perf_counter() - t0b
    blur_gpu, dt_bg = gpu_blur(gpu, W, H, 10.0, sharp_rgba)
    timings["gpu_blur_1280x720"] = dt_bg
    timings["cpu_blur_1280x720"] = dt_blur_cpu
    # composite both over showcase backdrop so faint alpha fringes are judged as seen
    blur_cpu_bg = composite_over_bg(blur_cpu, "#141b35")
    blur_gpu_bg = composite_over_bg(blur_gpu, "#141b35")
    ps_blur = psnr_rgb(blur_cpu_bg, blur_gpu_bg)
    ps_blur_raw = psnr_rgb(blur_cpu, blur_gpu)
    check(ps_blur >= 48.0, f"showcase shared blur GPU vs CPU Skia PSNR={ps_blur:.2f} dB >= 48 dB")
    print(f"  shared blur 1280x720: PSNR(over backdrop)={ps_blur:.2f} dB, PSNR(raw)={ps_blur_raw:.2f} dB, "
          f"cpu_t={dt_blur_cpu*1000:.0f} ms, gpu_t={dt_bg*1000:.0f} ms")

    # ---- CPU showcase (pure Skia display list)
    dl_cpu = sk.DisplayList(W, H, clear="#0b0e1a")
    dl_cpu.draw_rect([0, 0, W, H], {"shader": {
        "type": "linearGradient", "start": [0, 0], "end": [W, H],
        "colors": [grad_cpu_hex0, grad_cpu_hex1]}})
    # plasma clipped to rounded card on the left
    dl_cpu.save()
    dl_cpu.clip_path(rounded_rect_path(70, 120, 620, 470, 36), op="intersect")
    dl_cpu.draw_rect([0, 0, W, H], {"shader": {
        "type": "sksl", "source": PLASMA_SKSL, "timeScale": 1.0}, "alpha": 0.92})
    dl_cpu.restore()
    # card border glow stroke
    dl_cpu.draw_round_rect([70, 120, 620, 470], 36, 36, {
        "style": "stroke", "strokeWidth": 3, "color": "rgba(140,200,255,0.5)"})
    # blurred glowing orbs (Gaussian blur)
    for cx, cy, r, col in orbs:
        dl_cpu.draw_circle(cx, cy, r, {"color": col, "maskFilter": {"type": "blur", "sigma": 10}})
    # vector overlays
    add_vector_overlays(dl_cpu)
    # label inside plasma card
    dl_cpu.draw_round_rect([110, 520, 200, 16], 8, 8, {"color": "rgba(255,255,255,0.8)"})
    dl_cpu.draw_round_rect([110, 548, 130, 10], 5, 5, {"color": "rgba(255,255,255,0.45)"})
    t0c = time.perf_counter()
    cpu_show = sk.render_rgba(dl_cpu, frame=0, fps=1, time=t0)
    dt_cpu_show = time.perf_counter() - t0c
    timings["cpu_showcase_1280x720"] = dt_cpu_show
    cpu_path = os.path.join(OUT_DIR, "p3_showcase_cpu.png")
    Image.fromarray(cpu_show[..., :3], "RGB").save(cpu_path)

    # ---- GPU showcase (GPU gradient + GPU plasma + GPU blur + GPU tris + CPU vector overlay)
    canvas = to_premul_rgba8(grad_gpu).copy()
    # plasma clipped to rounded card via CPU-rendered mask
    dl_mask = sk.DisplayList(W, H, clear=None)
    dl_mask.clip_path(rounded_path := rounded_rect_path(70, 120, 620, 470, 36), op="intersect")
    dl_mask.draw_rect([0, 0, W, H], {"color": "#ffffff"})
    mask = sk.render_rgba(dl_mask)[..., 3].astype(np.float32) / 255.0
    plasma_layer = to_premul_rgba8(plasma_gpu) * (mask[..., None] * 0.92)
    canvas = sk._blend(canvas, plasma_layer, "srcOver")
    # glow orbs from GPU blur layer (screen blend)
    canvas = sk._blend(canvas, to_premul_rgba8(blur_gpu), "screen")
    # GPU triangle emblem (render pipeline) composited top-right
    ew, eh = 240, 150
    emblem_verts = [
        20, 130, 0.1, 1.0, 0.3, 0.3, 1.0,
        120, 15, 0.1, 0.3, 1.0, 0.4, 1.0,
        220, 130, 0.1, 0.4, 0.3, 1.0, 1.0,
        70, 110, 0.2, 1.0, 0.85, 0.2, 1.0,
        170, 110, 0.2, 0.2, 0.9, 0.9, 1.0,
        120, 45, 0.2, 0.9, 0.3, 1.0, 1.0,
    ]
    emblem_idx = [0, 1, 2, 3, 4, 5]
    emblem, dt_emb = gpu_draw_tris(gpu, ew, eh, emblem_verts, emblem_idx)
    timings["gpu_tris_emblem_240x150"] = dt_emb
    emb_p = to_premul_rgba8(emblem)
    ey0, ex0 = 40, 1010
    region = canvas[ey0:ey0 + eh, ex0:ex0 + ew]
    canvas[ey0:ey0 + eh, ex0:ex0 + ew] = sk._blend(region, emb_p, "srcOver")
    # GPU border stroke on plasma card (render thin rounded frame via overlay? use CPU overlay)
    # CPU vector overlay layer rendered transparent and composited over GPU canvas
    dl_ov = sk.DisplayList(W, H, clear=None)
    add_vector_overlays(dl_ov)
    dl_ov.draw_round_rect([70, 120, 620, 470], 36, 36, {
        "style": "stroke", "strokeWidth": 3, "color": "rgba(140,200,255,0.5)"})
    dl_ov.draw_round_rect([110, 520, 200, 16], 8, 8, {"color": "rgba(255,255,255,0.8)"})
    dl_ov.draw_round_rect([110, 548, 130, 10], 5, 5, {"color": "rgba(255,255,255,0.45)"})
    t0o = time.perf_counter()
    overlay_cpu = sk.render_rgba(dl_ov, frame=0, fps=1, time=t0)
    timings["cpu_overlay_1280x720"] = time.perf_counter() - t0o
    canvas = sk._blend(canvas, to_premul_rgba8(overlay_cpu), "srcOver")
    gpu_show = sk.premul_to_rgba8(canvas)[..., :3]
    gpu_path = os.path.join(OUT_DIR, "p3_showcase_gpu.png")
    Image.fromarray(gpu_show, "RGB").save(gpu_path)

    for name, path, img in [("CPU", cpu_path, cpu_show[..., :3]), ("GPU", gpu_path, gpu_show)]:
        im = np.array(Image.open(path))
        mean = float(im.mean())
        std = float(im.astype(np.float64).std())
        ncol = len(np.unique(im.reshape(-1, 3), axis=0))
        check(im.shape == (H, W, 3) and mean > 12 and std > 10 and ncol > 1500,
              f"showcase {name} PNG valid non-blank/varied mean={mean:.1f} std={std:.1f} colors={ncol}")
        print(f"  {name} showcase: {path} shape={im.shape} mean={mean:.1f} std={std:.1f} colors={ncol} "
              f"sha256={hashlib.sha256(im.tobytes()).hexdigest()[:16]}")
    print(f"  showcase PSNR summary: gradient={ps_grad:.2f} dB, plasma(SkSL vs WGSL)={ps_plasma:.2f} dB, "
          f"blur={ps_blur:.2f} dB")
    return ps_grad, ps_plasma, ps_blur


# ============================================================================
# Rattle native ELF integration (to_rscene_at_frame)
# ============================================================================

def test_rattle_elf():
    print("\n=== [E] Rattle native ELF integration (to_rscene_at_frame) ===")
    W, H = 320, 180
    dl = sk.DisplayList(W, H, clear="#101a2e")
    dl.draw_rect([0, 0, W, 60], {"color": "#1e293b"})
    dl.draw_round_rect([24, 24, 110, 56], 12, 12, {"color": "#22d3ee", "alpha": 0.9})
    dl.draw_circle(230, 56, 34, {"color": "#f472b6", "alpha": 0.85})
    dl.draw_line(20, 100, 300, 100, {"color": "#ffffff", "strokeWidth": 4})
    dl.draw_path(star_path_pts(160, 138, 32, 14), {"color": "#ffbe0b"})
    dl.draw_rect([270, 120, 24, 24], {"shader": {"type": "color", "color": "#22c55e"}})
    rscene = sk.to_rscene_at_frame(dl, frame=0, fps=30, duration=1)
    path = os.path.join(OUT_DIR, "test_export.rscene")
    with open(path, "w") as f:
        f.write(rscene)
    print(f"  exported {path}: {len(rscene.splitlines())} lines, "
          f"RECT={rscene.count('RECT ')} CIRCLE={rscene.count('CIRCLE ')} BG={rscene.count('BG ')}")
    check("RSCENE" in rscene and "RECT " in rscene and "CIRCLE " in rscene,
          "to_rscene_at_frame exports RSCENE/RECT/CIRCLE directives")
    if not os.path.exists(RATTLE_BIN):
        raise AssertionError(f"native Rattle binary not found at {RATTLE_BIN}")
    stdin_data = ("RENDER raw 0 1\n" + rscene).encode()
    t0 = time.perf_counter()
    p = subprocess.run([RATTLE_BIN], input=stdin_data, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=120, cwd=REPO_ROOT)
    dt = time.perf_counter() - t0
    expected = W * H * 3
    check(p.returncode == 0, f"native rattle ELF rc={p.returncode} stderr={p.stderr.decode(errors='replace')[:200]}")
    check(len(p.stdout) == expected, f"native rattle ELF produced {len(p.stdout)} bytes (expected {expected})")
    rgb = np.frombuffer(p.stdout, dtype=np.uint8).reshape(H, W, 3)
    nonblank = float((rgb.sum(axis=-1) > 24).mean())
    check(nonblank > 0.3 and float(rgb.mean()) > 8.0,
          f"native rattle ELF render non-blank (nonblack_frac={nonblank:.2f} mean={rgb.mean():.1f})")
    png = os.path.join(OUT_DIR, "rattle_elf_render.png")
    Image.fromarray(rgb, "RGB").save(png)
    print(f"  native ELF render: rc={p.returncode} bytes={len(p.stdout)} nonblack={nonblank*100:.1f}% "
          f"mean={rgb.mean():.1f} t={dt*1000:.0f} ms -> {png}")
    if p.stderr:
        print(f"  native ELF stderr: {p.stderr.decode(errors='replace').strip()[:300]}")


# ============================================================================

def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    t_start = time.time()
    try:
        test_cpu_ir()
        sksl_times = test_sksl()
        func_info = run_function_tests(check, OUT_DIR)
        gpu, timings = test_wgpu()
        test_showcase(gpu, timings)
        test_rattle_elf()
        gpu.lib.rr_gpu_shutdown()
    except AssertionError as ex:
        print(f"\nFAILED: {ex}")
        print(f"passed={len(PASSED)} failed={len(FAILED)}: {FAILED}")
        sys.exit(1)
    print("\n=== Timing summary (software Vulkan llvmpipe on CPU; not physical GPU) ===")
    print(f"  CPU SkSL 512x512 render times: " +
          ", ".join(f"{k}={v*1000:.0f}ms" for k, v in sksl_times.items()))
    for k, v in timings.items():
        print(f"  {k}: {v*1000:.1f} ms")
    print(f"\nALL {len(PASSED)} CHECKS PASSED in {time.time()-t_start:.1f}s")
    print("PNGs in /tmp/skia_test_out/: cpu_skia_showcase.png, sksl_0.png, sksl_1.png, sksl_2.png, "
          "gpu_tris_vs_cpu.png, p3_showcase_cpu.png, p3_showcase_gpu.png, rattle_elf_render.png")
    print("Honest limitation: no physical GPU (/dev/dri absent); wgpu runs real Vulkan pipelines on "
          "Mesa llvmpipe software ICD (CPU-emulated Vulkan). PSNR correctness gates are hardware-independent; "
          "physical L4 GPU >=30fps throughput is NOT measured here.")


if __name__ == "__main__":
    main()
