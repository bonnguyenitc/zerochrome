#!/usr/bin/env python3
"""P1 math4 verification driver: builds/runs the Rattle harness, verifies bit-exact
determinism under `ulimit -s 8192`, and compares test vectors against official
Remotion JS (`remotion/dist/cjs`) plus Python references for noise/color spaces."""

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile

REPO = os.environ.get("MATH4_REPO", "/home/antigravity/remotion-rattle")
REMOTION_DIR = os.environ.get(
    "REMOTION_CJS_DIR",
    "/home/antigravity/launch-video-benchmark/remotion-js/node_modules/remotion/dist/cjs",
)
HARNESS = os.path.join(REPO, "build/p1/math4_harness")
BUILDER = os.path.join(REPO, "scripts/p1/build_remotion_math4.sh")
Q16 = 65536.0
Q24 = 1 << 24
ONE = 1 << 24


def die(msg):
    print("FAIL: " + msg)
    sys.exit(1)


def run_build():
    import time
    print(f"[build] running {BUILDER}")
    manifest = os.path.join(REPO, "build/p1/math4_harness.manifest")
    proc = subprocess.Popen(
        ["bash", BUILDER], cwd=REPO, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True,
    )
    # Work around a known bug in the generated builder manifest template: the
    # remotion_core line can carry a self-dependency, which makes stage0.sh fail
    # with `below[$it]: unbound variable`. Patch only the emitted manifest of
    # this build (never the builder script itself) while the build starts.
    patch_deadline = time.time() + 180.0
    patched = False
    while proc.poll() is None and time.time() < patch_deadline:
        if os.path.exists(manifest):
            try:
                txt = open(manifest).read()
            except OSError:
                txt = ""
            if "remotion_core/src/lib.rt remotion_core" in txt:
                fixed = txt.replace(
                    "remotion_core/src/lib.rt remotion_core",
                    "remotion_core/src/lib.rt",
                )
                tmp = manifest + ".fix"
                with open(tmp, "w") as f:
                    f.write(fixed)
                os.replace(tmp, manifest)
                patched = True
                print("[build] patched emitted manifest self-dependency (remotion_core)")
                break
        time.sleep(0.05)
    out, _ = proc.communicate()
    print(out[-4000:])
    if patched:
        print("[build] manifest self-dependency patch applied")
    if proc.returncode != 0:
        die(f"builder exited {proc.returncode}")
    ok_skip = ("0 skipped in remotion_math4" in out) or ("0 skipped in worker crates" in out)
    if (not ok_skip) or ("0 uncompiled overall" not in out):
        die("builder did not confirm 0 skipped in math4/worker crates and 0 uncompiled overall")
    if not os.path.exists(HARNESS):
        die("builder did not produce harness binary")
    print("[build] OK")


def run_harness():
    cmd = ["bash", "-c", f"ulimit -s 8192; exec {HARNESS}"]
    proc = subprocess.run(cmd, cwd=REPO, capture_output=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr.decode("utf-8", "replace")[-2000:])
        die(f"harness exited {proc.returncode}")
    if not (proc.stdout.rstrip(b"\n").endswith(b"DONE")):
        die("harness output missing DONE terminator")
    return proc.stdout


TAG_NAMES = [
    "RANDNULL", "CPARSE", "RANDS", "RANDN", "RANDF", "EASEC", "EASE", "SPR",
    "MSR", "BEZ", "CINT", "INTE", "INTS", "PERM", "SIMP2", "SIMP3", "SIMP4",
]


def parse_lines(raw):
    # The harness Line buffer currently writes records back-to-back without a
    # newline separator; records are recovered by splitting before known tags.
    tags = {name: [] for name in TAG_NAMES}
    text = raw.decode("utf-8")
    pat = re.compile(r"(?=" + "|".join(t + " " for t in TAG_NAMES) + r"|DONE$)")
    for chunk in pat.split(text):
        chunk = chunk.strip()
        if not chunk or chunk == "DONE":
            continue
        parts = chunk.split(" ")
        tag = parts[0]
        if tag not in tags:
            die(f"unknown output tag: {chunk[:80]!r}")
        tags[tag].append(parts[1:])
    return tags


# ---------------------------------------------------------------------------
# Python reference: permutation + simplex noise (double, mirrors Rattle logic)
# ---------------------------------------------------------------------------

RAND_ADD = 0x6D2B79F5


def mix_mul(t):
    a = ((t ^ (t >> 15)) * (t | 1)) & 0xFFFFFFFF
    b = (a ^ ((a + ((a ^ (a >> 7)) * (a | 61) & 0xFFFFFFFF)) & 0xFFFFFFFF)) & 0xFFFFFFFF
    return (b ^ (b >> 14)) & 0xFFFFFFFF


def hash_seed_bytes(bs):
    h = 0
    for b in bs:
        h = (h * 31 + b) & 0xFFFFFFFF
    return h


def perm_from_seed(bs):
    arr = list(range(256))
    state = hash_seed_bytes(bs)
    for k in range(255, 0, -1):
        state = (state + RAND_ADD) & 0xFFFFFFFF
        r = mix_mul(state)
        j = r % (k + 1)
        arr[k], arr[j] = arr[j], arr[k]
    return arr + arr


def idx8(v):
    return v % 256


GRAD3 = [
    (1, 1, 0), (-1, 1, 0), (1, -1, 0), (-1, -1, 0),
    (1, 0, 1), (-1, 0, 1), (1, 0, -1), (-1, 0, -1),
    (0, 1, 1), (0, -1, 1), (0, 1, -1), (0, -1, -1),
]


def grad4_double(h):
    h = h % 32
    zero = h // 8
    bits = h % 8
    g = [0, 0, 0, 0]
    rank = 0
    for idx in range(4):
        if idx == zero:
            g[idx] = 0
        else:
            bitpos = 2 - rank
            bitv = (bits // (1 << bitpos)) % 2
            g[idx] = 1 if bitv == 0 else -1
            rank += 1
    return g


def hash2_at(i, j, di, dj, perm):
    return perm[idx8(i + di) + perm[idx8(j + dj)]] % 12


def hash3_at(i, j, k, di, dj, dk, perm):
    inner = perm[idx8(j + dj) + perm[idx8(k + dk)]]
    return perm[idx8(i + di) + inner] % 12


def hash4_at(i, j, k, l, d, perm):
    t1 = perm[idx8(j + d[1]) + perm[idx8(k + d[2]) + perm[idx8(l + d[3])]]]
    return perm[idx8(i + d[0]) + t1] % 32


def sh(rank, level):
    return 1 if rank < level else 0


def rank2(x, y):
    rx = 1 if y > x else 0
    ry = 1 if x >= y else 0
    return rx, ry


def rank3(x, y, z):
    rx = (1 if y > x else 0) + (1 if z > x else 0)
    ry = (1 if x >= y else 0) + (1 if z > y else 0)
    rz = (1 if x >= z else 0) + (1 if y >= z else 0)
    return rx, ry, rz


def rank4(x, y, z, w):
    rx = (1 if y > x else 0) + (1 if z > x else 0) + (1 if w > x else 0)
    ry = (1 if x >= y else 0) + (1 if z > y else 0) + (1 if w > y else 0)
    rz = (1 if x >= z else 0) + (1 if y >= z else 0) + (1 if w > z else 0)
    rw = (1 if x >= w else 0) + (1 if y >= w else 0) + (1 if z >= w else 0)
    return rx, ry, rz, rw


def coord_corner(c0, rank, level, g):
    return c0 - sh(rank, level) + level * g


F2 = (math.sqrt(3) - 1) / 2
G2 = (3 - math.sqrt(3)) / 6
F3 = 1.0 / 3.0
G3 = 1.0 / 6.0
F4 = (math.sqrt(5) - 1) / 4
G4 = (5 - math.sqrt(5)) / 20


def corner(t, x, y, gx, gy):
    if t <= 0:
        return 0.0
    return (t ** 4) * (gx * x + gy * y)


def corner3(t, x, y, z, gx, gy, gz):
    if t <= 0:
        return 0.0
    return (t ** 4) * (gx * x + gy * y + gz * z)


def corner4(t, x, y, z, w, gx, gy, gz, gw):
    if t <= 0:
        return 0.0
    return (t ** 4) * (gx * x + gy * y + gz * z + gw * w)


def sim2(x, y, perm):
    s = (x + y) * F2
    i = math.floor(x + s)
    j = math.floor(y + s)
    tt = (i + j) * G2
    x0 = x - (i - tt)
    y0 = y - (j - tt)
    rx, ry = rank2(x0, y0)
    g0 = GRAD3[hash2_at(i, j, 0, 0, perm)]
    g1 = GRAD3[hash2_at(i, j, sh(rx, 1), sh(ry, 1), perm)]
    g2 = GRAD3[hash2_at(i, j, 1, 1, perm)]
    x1 = coord_corner(x0, rx, 1, G2)
    y1 = coord_corner(y0, ry, 1, G2)
    x2 = coord_corner(x0, rx, 2, G2)
    y2 = coord_corner(y0, ry, 2, G2)
    n0 = corner(0.5 - x0 * x0 - y0 * y0, x0, y0, g0[0], g0[1])
    n1 = corner(0.5 - x1 * x1 - y1 * y1, x1, y1, g1[0], g1[1])
    n2 = corner(0.5 - x2 * x2 - y2 * y2, x2, y2, g2[0], g2[1])
    return 70.0 * (n0 + n1 + n2)


def sim3(x, y, z, perm):
    s = (x + y + z) * F3
    i = math.floor(x + s)
    j = math.floor(y + s)
    k = math.floor(z + s)
    tt = (i + j + k) * G3
    x0 = x - (i - tt)
    y0 = y - (j - tt)
    z0 = z - (k - tt)
    rx, ry, rz = rank3(x0, y0, z0)
    total = 0.0
    for level in range(4):
        di, dj, dk = sh(rx, level), sh(ry, level), sh(rz, level)
        xc = coord_corner(x0, rx, level, G3)
        yc = coord_corner(y0, ry, level, G3)
        zc = coord_corner(z0, rz, level, G3)
        t = 0.6 - xc * xc - yc * yc - zc * zc
        g = GRAD3[hash3_at(i, j, k, di, dj, dk, perm)]
        total += corner3(t, xc, yc, zc, g[0], g[1], g[2])
    return 32.0 * total


def sim4(x, y, z, w, perm):
    s = (x + y + z + w) * F4
    i = math.floor(x + s)
    j = math.floor(y + s)
    k = math.floor(z + s)
    l = math.floor(w + s)
    tt = (i + j + k + l) * G4
    x0 = x - (i - tt)
    y0 = y - (j - tt)
    z0 = z - (k - tt)
    w0 = w - (l - tt)
    rx, ry, rz, rw = rank4(x0, y0, z0, w0)
    total = 0.0
    for level in range(5):
        di, dj, dk, dl = sh(rx, level), sh(ry, level), sh(rz, level), sh(rw, level)
        xc = coord_corner(x0, rx, level, G4)
        yc = coord_corner(y0, ry, level, G4)
        zc = coord_corner(z0, rz, level, G4)
        wc = coord_corner(w0, rw, level, G4)
        t = 0.6 - xc * xc - yc * yc - zc * zc - wc * wc
        g = grad4_double(hash4_at(i, j, k, l, [di, dj, dk, dl], perm))
        total += corner4(t, xc, yc, zc, wc, g[0], g[1], g[2], g[3])
    return 27.0 * total


# ---------------------------------------------------------------------------
# Python reference: color spaces (double, mirrors documented Rattle formulas)
# ---------------------------------------------------------------------------

def srgb_to_linear(c):
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb(c):
    if c <= 0.0031308:
        return 12.92 * c
    return 1.055 * (c ** (1.0 / 2.4)) - 0.055


def round_half_up(x):
    return int(math.floor(x + 0.5))


def byte_q(b):
    return b / 255.0


def lin_byte(b):
    return srgb_to_linear(b / 255.0)


def byte_from_lin(x):
    s = linear_to_srgb(x)
    v = max(0.0, min(1.0, s)) * 255.0
    return round_half_up(v)


def rgb_to_hsl(r, g, b):
    r, g, b = r / 255.0, g / 255.0, b / 255.0
    mx, mn = max(r, g, b), min(r, g, b)
    l = (mx + mn) / 2.0
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (2.0 - mx - mn) if l > 0.5 else d / (mx + mn)
    if mx == r:
        t = (g - b) / d
        h = (t + (6.0 if g < b else 0.0)) / 6.0
    elif mx == g:
        h = ((b - r) / d + 2.0) / 6.0
    else:
        h = ((r - g) / d + 4.0) / 6.0
    return h, s, l


def hue2rgb(p, q, t):
    if t < 0:
        t += 1.0
    if t > 1:
        t -= 1.0
    if t < 1.0 / 6.0:
        return p + (q - p) * 6.0 * t
    if t < 1.0 / 2.0:
        return q
    if t < 2.0 / 3.0:
        return p + (q - p) * (2.0 / 3.0 - t) * 6.0
    return p


def hsl_to_byte_rgb(h, s, l):
    q = l * (1.0 + s) if l < 0.5 else l + s - l * s
    p = 2.0 * l - q
    vals = [hue2rgb(p, q, h + 1.0 / 3.0), hue2rgb(p, q, h), hue2rgb(p, q, h - 1.0 / 3.0)]
    return [round_half_up(max(0.0, min(1.0, v)) * 255.0) for v in vals]


def rgb_to_oklch(r, g, b):
    rl, gl, bl = lin_byte(r), lin_byte(g), lin_byte(b)
    l = 0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl
    m = 0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl
    s = 0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl
    l_, m_, s_ = l ** (1 / 3), m ** (1 / 3), s ** (1 / 3)
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    C = math.hypot(a, bb)
    h = math.atan2(bb, a)
    return L, C, h


def oklch_to_rgb(L, C, h):
    a = C * math.cos(h)
    bb = C * math.sin(h)
    l_ = L + 0.3963377774 * a + 0.2158037573 * bb
    m_ = L - 0.1055613458 * a - 0.0638541728 * bb
    s_ = L - 0.0894841775 * a - 1.291485548 * bb
    l, m, s = l_ ** 3, m_ ** 3, s_ ** 3
    rl = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    gl = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bl = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s
    return [byte_from_lin(rl), byte_from_lin(gl), byte_from_lin(bl)]


def lerp_hue(a, b, t, period):
    d = b - a
    half = period / 2.0
    if d > half:
        d -= period
    elif d < -half:
        d += period
    return a + d * t


def interp_byte(a, b, t):
    num = a * (1.0 - t) + b * t
    return round_half_up(num)


def py_interp_color(space, t_q16, c1, c2):
    t = max(0.0, min(1.0, t_q16 / 65536.0))
    a = interp_byte(c1[3], c2[3], t)
    if space == 0:
        return [interp_byte(c1[i], c2[i], t) for i in range(3)] + [a]
    if space == 1:
        out = []
        for i in range(3):
            l1 = srgb_to_linear(byte_q(c1[i]))
            l2 = srgb_to_linear(byte_q(c2[i]))
            out.append(byte_from_lin(l1 + (l2 - l1) * t))
        return out + [a]
    if space == 2:
        h1, s1, l1 = rgb_to_hsl(c1[0], c1[1], c1[2])
        h2, s2, l2 = rgb_to_hsl(c2[0], c2[1], c2[2])
        h = lerp_hue(h1, h2, t, 1.0)
        rgb = hsl_to_byte_rgb(h, s1 + (s2 - s1) * t, l1 + (l2 - l1) * t)
        return rgb + [a]
    L1, C1, h1 = rgb_to_oklch(c1[0], c1[1], c1[2])
    L2, C2, h2 = rgb_to_oklch(c2[0], c2[1], c2[2])
    h = lerp_hue(h1, h2, t, 2.0 * math.pi)
    rgb = oklch_to_rgb(L1 + (L2 - L1) * t, C1 + (C2 - C1) * t, h)
    return rgb + [a]


# ---------------------------------------------------------------------------
# Build golden cases from harness output and invoke official Remotion JS
# ---------------------------------------------------------------------------

def make_js_cases(tags):
    cases = {}
    cases["spring"] = []
    for p in tags["SPR"]:
        v = [int(x) for x in p]
        cases["spring"].append({
            "damping": v[0] / Q16, "mass": v[1] / Q16, "stiffness": v[2] / Q16,
            "from": v[3] / Q16, "to": v[4] / Q16, "delay": v[5],
            "dur": v[6], "rest": v[7] / Q16, "reverse": bool(v[8]),
            "clamp": bool(v[9]), "fps": v[10], "frame": v[11] / Q16, "out": v[12],
        })
    cases["measure"] = []
    for p in tags["MSR"]:
        v = [int(x) for x in p]
        cases["measure"].append({
            "damping": v[0] / Q16, "mass": v[1] / Q16, "stiffness": v[2] / Q16,
            "rest": v[3] / Q16, "fps": v[4], "out": v[5],
        })
    cases["ease"] = []
    for p in tags["EASE"]:
        v = [int(x) for x in p]
        cases["ease"].append({"kind": v[0], "t": v[1] / Q16, "param": v[2], "out": v[3]})
    cases["easec"] = []
    for p in tags["EASEC"]:
        v = [int(x) for x in p]
        cases["easec"].append({
            "comb": v[0], "kind": v[1], "t": v[2] / Q16, "param": v[3], "out": v[4],
        })
    cases["bez"] = []
    for p in tags["BEZ"]:
        v = [int(x) for x in p]
        cases["bez"].append({
            "t": v[0] / Q16, "x1": v[1] / Q16, "y1": v[2] / Q16,
            "x2": v[3] / Q16, "y2": v[4] / Q16, "out": v[5],
        })
    cases["rands"] = []
    for p in tags["RANDS"]:
        cases["rands"].append({"seed": p[0], "out": int(p[1])})
    cases["randn"] = []
    for p in tags["RANDN"]:
        cases["randn"].append({"seed": int(p[0]), "out": int(p[1])})
    cases["randf"] = []
    for p in tags["RANDF"]:
        cases["randf"].append({"seed_q16": int(p[0]), "out": int(p[1])})
    cases["cparse"] = []
    for p in tags["CPARSE"]:
        cases["cparse"].append({
            "tok": " ".join(p[:-4]), "r": int(p[-4]), "g": int(p[-3]),
            "b": int(p[-2]), "a": int(p[-1]),
        })
    cases["cint"] = []
    for p in tags["CINT"]:
        v = [int(x) for x in p]
        space, inp, n = v[0], v[1], v[2]
        idx = 3
        inputs = v[idx:idx + n]
        idx += n
        colors = []
        for _ in range(n):
            colors.append(v[idx:idx + 4])
            idx += 4
        out = v[idx:idx + 4]
        cases["cint"].append({
            "space": space, "input": inp, "inputs": inputs, "colors": colors, "out": out,
        })
    cases["inte"] = []
    for p in tags["INTE"]:
        v = [int(x) for x in p]
        cases["inte"].append({
            "input": v[0], "in_min": v[1], "in_max": v[2], "om": v[3], "ox": v[4],
            "kind": v[5], "param": v[6], "lm": v[7], "rm": v[8], "out": v[9],
        })
    cases["ints"] = []
    for p in tags["INTS"]:
        v = [int(x) for x in p]
        inp, n = v[0], v[1]
        idx = 2
        inputs = v[idx:idx + n]
        idx += n
        outputs = v[idx:idx + n]
        idx += n
        m = v[idx]
        idx += 1
        kinds = v[idx:idx + m]
        idx += m
        cases["ints"].append({
            "input": inp, "inputs": inputs, "outputs": outputs, "kinds": kinds,
            "param": v[idx], "lm": v[idx + 1], "rm": v[idx + 2], "out": v[idx + 3],
        })
    cases["perm"] = []
    for p in tags["PERM"]:
        cases["perm"].append({
            "name": p[0], "len": int(p[1]),
            "first8": [int(x) for x in p[2:10]], "sum": int(p[10]),
        })
    cases["simp"] = []
    for tag, dim in (("SIMP2", 2), ("SIMP3", 3), ("SIMP4", 4)):
        for p in tags[tag]:
            name = p[0]
            coords = [int(x) for x in p[1:1 + dim]]
            out = int(p[1 + dim])
            cases["simp"].append({"dim": dim, "name": name, "coords": coords, "out": out})
    return cases


NODE_SCRIPT = r"""
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const cases = input.cases;
const R = require(input.remotionDir + '/index.js');
const colorsMod = require(input.remotionDir + '/interpolate-colors.js');
const E = R.Easing;
const modes = ['extend', 'clamp', 'identity', 'wrap'];
function easeFn(kind, param) {
  switch (kind) {
    case 0: return E.linear;
    case 1: return E.quad;
    case 2: return E.cubic;
    case 3: return E.sin;
    case 4: return E.circle;
    case 5: return E.exp;
    case 6: return param === 0 ? E.elastic() : E.elastic(param / 65536);
    case 7: return param === 0 ? E.back() : E.back(param / 65536);
    case 8: return E.bounce;
    case 9: return E.poly(param);
    case 10: return E.step0;
    case 11: return E.step1;
    case 12: return E.ease;
    default: throw new Error('bad kind ' + kind);
  }
}
const out = {};
out.spring = cases.spring.map((c) => {
  const args = {
    frame: c.frame, fps: c.fps,
    config: { damping: c.damping, mass: c.mass, stiffness: c.stiffness, overshootClamping: c.clamp },
    from: c.from, to: c.to, delay: c.delay, reverse: c.reverse,
  };
  if (c.dur > 0) args.durationInFrames = c.dur;
  if (c.dur > 0 || c.reverse) args.durationRestThreshold = c.rest;
  return R.spring(args);
});
out.measure = cases.measure.map((c) => R.measureSpring({
  fps: c.fps, config: { damping: c.damping, mass: c.mass, stiffness: c.stiffness }, threshold: c.rest,
}));
out.ease = cases.ease.map((c) => easeFn(c.kind, c.param)(c.t));
out.easec = cases.easec.map((c) => {
  const f = easeFn(c.kind, c.param);
  const g = c.comb === 0 ? E.in(f) : (c.comb === 1 ? E.out(f) : E.inOut(f));
  return g(c.t);
});
out.bez = cases.bez.map((c) => E.bezier(c.x1, c.y1, c.x2, c.y2)(c.t));
out.rands = cases.rands.map((c) => R.random(c.seed));
out.randn = cases.randn.map((c) => R.random(c.seed));
out.randf = cases.randf.map((c) => R.random(c.seed_q16 / 65536));
out.cparse = cases.cparse.map((c) => {
  const p = colorsMod.processColor(c.tok);
  return { r: (p >>> 16) & 255, g: (p >>> 8) & 255, b: p & 255, a: (p >>> 24) & 255 };
});
out.cint = cases.cint.map((c) => {
  const inRange = c.inputs.map((x) => x / 65536);
  const outRange = c.colors.map((col) => 'rgba(' + col[0] + ', ' + col[1] + ', ' + col[2] + ', ' + (col[3] / 255) + ')');
  const s = R.interpolateColors(c.input / 65536, inRange, outRange);
  const m = /^rgba\((\d+),\s*(\d+),\s*(\d+),\s*([-\d.eE+]+)\)$/.exec(s);
  if (!m) throw new Error('bad interpolateColors output: ' + s);
  return { r: +m[1], g: +m[2], b: +m[3], a: +m[4], str: s };
});
out.inte = cases.inte.map((c) => {
  const opt = {
    easing: easeFn(c.kind, c.param),
    extrapolateLeft: modes[c.lm], extrapolateRight: modes[c.rm],
  };
  return R.interpolate(c.input / 65536, [c.in_min / 65536, c.in_max / 65536], [c.om / 65536, c.ox / 65536], opt);
});
out.ints = cases.ints.map((c) => {
  const segCount = c.inputs.length - 1;
  const ks = (c.kinds.length === 1 ? [c.kinds[0]] : c.kinds.slice(0, segCount));
  const easeOpt = ks.length === 1 ? easeFn(ks[0], c.param) : ks.map((k) => easeFn(k, c.param));
  const opt = { easing: easeOpt, extrapolateLeft: modes[c.lm], extrapolateRight: modes[c.rm] };
  return R.interpolate(c.input / 65536, c.inputs.map((x) => x / 65536), c.outputs.map((x) => x / 65536), opt);
});
fs.writeFileSync(process.argv[3], JSON.stringify(out));
"""


def run_js_golden(cases, tmpdir):
    js_path = os.path.join(tmpdir, "golden.cjs")
    in_path = os.path.join(tmpdir, "cases.json")
    out_path = os.path.join(tmpdir, "golden.json")
    with open(js_path, "w") as f:
        f.write(NODE_SCRIPT)
    with open(in_path, "w") as f:
        json.dump({"cases": cases, "remotionDir": REMOTION_DIR}, f)
    proc = subprocess.run(["node", js_path, in_path, out_path], capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout + proc.stderr)
        die("node golden generation failed")
    with open(out_path) as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# Comparisons
# ---------------------------------------------------------------------------

class Result:
    def __init__(self):
        self.failures = []
        self.lines = []

    def info(self, msg):
        self.lines.append(msg)
        print(msg)

    def check(self, cond, msg):
        if not cond:
            self.failures.append(msg)
            print("  FAIL: " + msg)


def compare_spring(tags, golden, res):
    cases = make_js_cases(tags)["spring"]
    refs = golden["spring"]
    max_err = 0.0
    worst = None
    for c, ref in zip(cases, refs):
        got = c["out"] / Q16
        err = abs(got - ref)
        if err > max_err:
            max_err = err
            worst = (c["damping"], c["fps"], c["frame"], got, ref)
    res.info(f"[spring] {len(cases)} samples vs official spring(): max_abs_err={max_err:.3e} worst={worst}")
    res.check(max_err <= 1e-4, f"spring max_abs_err {max_err:.3e} > 1e-4")


def compare_measure(tags, golden, res):
    cases = make_js_cases(tags)["measure"]
    refs = golden["measure"]
    bad = 0
    worst = None
    for c, ref in zip(cases, refs):
        if int(c["out"]) != int(ref):
            bad += 1
            if worst is None:
                worst = (c, ref)
    res.info(f"[measureSpring] {len(cases)} cases exact-matches={len(cases) - bad} mismatches={bad} worst={worst}")
    res.check(bad == 0, f"measureSpring mismatches={bad}")


def compare_curve(tag, label, tags, golden, res, limit=1e-4):
    cases = make_js_cases(tags)[tag]
    refs = golden[tag]
    max_err = 0.0
    worst = None
    for c, ref in zip(cases, refs):
        got = c["out"] / Q16
        err = abs(got - ref)
        if err > max_err:
            max_err = err
            worst = (c, got, ref)
    res.info(f"[{label}] {len(cases)} samples vs official JS: max_abs_err={max_err:.3e} worst={worst}")
    res.check(max_err <= limit, f"{label} max_abs_err {max_err:.3e} > {limit:.0e}")


def compare_random(tags, golden, res):
    cases = make_js_cases(tags)
    max_err = 0.0
    total = 0
    bad = 0
    for key, refs in (("rands", golden["rands"]), ("randn", golden["randn"]), ("randf", golden["randf"])):
        for c, ref in zip(cases[key], refs):
            total += 1
            got = c["out"] / 2.0 ** 32
            err = abs(got - ref)
            if err > max_err:
                max_err = err
            if err > 1e-9:
                bad += 1
    res.info(f"[random] {total} seeds vs official random(): max_abs_err={max_err:.3e} mismatches(>1e-9)={bad}")
    res.check(max_err <= 1e-6, f"random max_abs_err {max_err:.3e} > 1e-6")
    # deterministic null fallback sanity
    null_ok = True
    for p in tags["RANDNULL"]:
        v = int(p[1])
        if not (0 <= v < 65536):
            null_ok = False
    res.info(f"[random(null)] {len(tags['RANDNULL'])} deterministic fallback Q16 values in [0,65536): {null_ok}")
    res.check(null_ok, "random_null_q16 out of range")


def compare_cparse(tags, golden, res):
    cases = make_js_cases(tags)["cparse"]
    refs = golden["cparse"]
    bad = 0
    worst = None
    for c, ref in zip(cases, refs):
        got = [c["r"], c["g"], c["b"], c["a"]]
        expected = [ref["r"], ref["g"], ref["b"], ref["a"]]
        if got != expected:
            bad += 1
            if worst is None:
                worst = (c["tok"], got, expected)
    res.info(f"[parse_color] {len(cases)} CSS strings vs official processColor: mismatches={bad} worst={worst}")
    res.check(bad == 0, f"parse_color mismatches={bad} worst={worst}")


def compare_cint(tags, golden, res):
    cases = make_js_cases(tags)["cint"]
    # space 0 vs official interpolateColors
    js_cases = [c for c in cases if c["space"] == 0]
    refs = golden["cint"]
    # golden cint includes all spaces; recompute zip alignment: golden produced for all harness cint cases
    max_ch = 0
    max_a = 0.0
    bad = 0
    for c, ref in zip(cases, refs):
        if c["space"] != 0:
            continue
        got = c["out"]
        ch_err = max(abs(got[0] - ref["r"]), abs(got[1] - ref["g"]), abs(got[2] - ref["b"]))
        a_err = abs(got[3] / 255.0 - ref["a"])
        max_ch = max(max_ch, ch_err)
        max_a = max(max_a, a_err)
        if ch_err > 1 or a_err > 0.005:
            bad += 1
    res.info(f"[interpolateColors rgb] {len(js_cases)} cases vs official interpolateColors: max_channel_diff={max_ch} max_alpha_diff={max_a:.4f} bad={bad}")
    res.check(max_ch <= 1 and max_a <= 0.005, f"interpolateColor rgb mismatch max_ch={max_ch} max_a={max_a}")

    # spaces 1..3 vs Python references
    space_stats = {1: [0, 0], 2: [0, 0], 3: [0, 0]}
    for c in cases:
        sp = c["space"]
        if sp == 0:
            continue
        n = len(c["inputs"])
        if n != 2:
            continue
        # harness color_stop_suite uses 2-stop cases only (with clamped/extended input)
        a = c["inputs"][0]
        b = c["inputs"][1]
        t = c["input"]
        if t < a:
            t = a
        if t > b:
            t = b
        tq = 0 if b <= a else (t - a) * 65536 // (b - a)
        ref = py_interp_color(sp, tq, c["colors"][0], c["colors"][1])
        err = max(abs(c["out"][i] - ref[i]) for i in range(4))
        space_stats[sp][0] = max(space_stats[sp][0], err)
        space_stats[sp][1] += 1
    for sp, name in ((1, "LinearRgb"), (2, "Hsl"), (3, "Oklch")):
        mx, cnt = space_stats[sp]
        res.info(f"[color space {sp}={name}] {cnt} cases vs Python ref: max_channel_diff={mx}")
        res.check(mx <= 2, f"color space {name} max channel diff {mx} > 2")


def compare_interp(tags, golden, res):
    cases = make_js_cases(tags)["inte"]
    refs = golden["inte"]
    max_err = 0.0
    worst = None
    for c, ref in zip(cases, refs):
        got = c["out"] / Q16
        err = abs(got - ref)
        if err > max_err:
            max_err = err
            worst = (c, got, ref)
    res.info(f"[interpolate eased] {len(cases)} samples vs official interpolate(): max_abs_err={max_err:.3e} worst={worst}")
    res.check(max_err <= 1e-4, f"interpolate eased max_abs_err {max_err:.3e} > 1e-4")

    cases = make_js_cases(tags)["ints"]
    refs = golden["ints"]
    max_err = 0.0
    worst = None
    for c, ref in zip(cases, refs):
        got = c["out"] / Q16
        err = abs(got - ref)
        if err > max_err:
            max_err = err
            worst = (c, got, ref)
    res.info(f"[interpolate stops eased] {len(cases)} samples vs official interpolate(): max_abs_err={max_err:.3e} worst={worst}")
    res.check(max_err <= 1e-4, f"interpolate stops eased max_abs_err {max_err:.3e} > 1e-4")


PERM_SEEDS = {
    "remotion-simplex": b"remotion-simplex",
    "seed-0": b"seed-0",
    "seed-1": b"seed-1",
    "abc": b"abc",
    "frame-42": b"frame-42",
    "empty": b"",
}


def compare_simplex(tags, res):
    max_err = 0.0
    worst = None
    perm_ok = True
    for p in tags["PERM"]:
        name = p[0]
        seed = PERM_SEEDS.get(name)
        if seed is None:
            perm_ok = False
            continue
        ref = perm_from_seed(seed)
        first8 = [int(x) for x in p[2:10]]
        sm = int(p[10])
        if int(p[1]) != 512 or first8 != ref[:8] or sm != sum(ref):
            perm_ok = False
    res.info(f"[permutation] {len(tags['PERM'])} seeds: exact table match={perm_ok}")
    res.check(perm_ok, "permutation table mismatch")

    perms = {name: perm_from_seed(seed) for name, seed in PERM_SEEDS.items()}
    vals = {2: [], 3: [], 4: []}
    for p in tags["SIMP2"]:
        name = p[0]
        x, y, out = int(p[1]) / Q16, int(p[2]) / Q16, int(p[3]) / Q16
        ref = sim2(x, y, perms[name])
        err = abs(out - ref)
        if err > max_err:
            max_err = err
            worst = ("2d", name, x, y, out, ref)
        vals[2].append(out)
    for p in tags["SIMP3"]:
        name = p[0]
        x, y, z, out = int(p[1]) / Q16, int(p[2]) / Q16, int(p[3]) / Q16, int(p[4]) / Q16
        ref = sim3(x, y, z, perms[name])
        err = abs(out - ref)
        if err > max_err:
            max_err = err
            worst = ("3d", name, x, y, z, out, ref)
        vals[3].append(out)
    for p in tags["SIMP4"]:
        name = p[0]
        x, y, z, w, out = int(p[1]) / Q16, int(p[2]) / Q16, int(p[3]) / Q16, int(p[4]) / Q16, int(p[5]) / Q16
        ref = sim4(x, y, z, w, perms[name])
        err = abs(out - ref)
        if err > max_err:
            max_err = err
            worst = ("4d", name, x, y, z, w, out, ref)
        vals[4].append(out)
    res.info(f"[simplex] {sum(len(v) for v in vals.values())} samples vs Python double ref: max_abs_err={max_err:.3e} worst={worst}")
    res.check(max_err <= 5e-3, f"simplex max_abs_err {max_err:.3e} > 5e-3")
    for d in (2, 3, 4):
        v = vals[d]
        mn, mx = min(v), max(v)
        mean = sum(v) / len(v)
        var = sum((x - mean) ** 2 for x in v) / len(v)
        res.info(f"  simplex{d}: n={len(v)} min={mn:.4f} max={mx:.4f} mean={mean:.4f} std={var ** 0.5:.4f}")
        res.check(mn >= -1.0 and mx <= 1.0, f"simplex{d} out of [-1,1]: {mn}..{mx}")
        res.check(var ** 0.5 > 0.05, f"simplex{d} distribution too trivial: std={var ** 0.5}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true", help="force rebuilding remotion_math4 harness")
    ap.add_argument("--no-build", action="store_true", help="never build (fail if binary missing)")
    args = ap.parse_args()

    if args.build or (not args.no_build and not os.path.exists(HARNESS)):
        run_build()
    if not os.path.exists(HARNESS):
        die(f"harness binary missing: {HARNESS}")

    raw1 = run_harness()
    raw2 = run_harness()
    h1 = hashlib.sha256(raw1).hexdigest()
    h2 = hashlib.sha256(raw2).hexdigest()
    res = Result()
    res.info(f"[determinism] run1 sha256={h1} run2 sha256={h2} bytes={len(raw1)} equal={h1 == h2}")
    res.check(h1 == h2, "harness output not bit-exact deterministic across two runs")
    res.check(raw1 == raw2, "harness raw bytes differ across runs")

    tags = parse_lines(raw1)
    counts = {k: len(v) for k, v in tags.items()}
    res.info(f"[vectors] {counts} total={sum(counts.values())}")

    cases = make_js_cases(tags)
    with tempfile.TemporaryDirectory(prefix="math4_golden_") as td:
        golden = run_js_golden(cases, td)

    compare_spring(tags, golden, res)
    compare_measure(tags, golden, res)
    compare_curve("ease", "easing", tags, golden, res)
    compare_curve("easec", "easing combinator", tags, golden, res)
    compare_curve("bez", "bezier", tags, golden, res)
    compare_random(tags, golden, res)
    compare_cparse(tags, golden, res)
    compare_cint(tags, golden, res)
    compare_interp(tags, golden, res)
    compare_simplex(tags, res)

    if res.failures:
        print(f"\nRESULT: FAIL ({len(res.failures)} failures)")
        for f in res.failures:
            print(" - " + f)
        sys.exit(1)
    print("\nRESULT: PASS — all math4 checks within tolerance")


if __name__ == "__main__":
    main()
