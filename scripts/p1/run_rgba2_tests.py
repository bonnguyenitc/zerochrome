#!/usr/bin/env python3
"""P1 verification suite for remotion_rgba2.

Runs build/p1/rgba2_harness twice (8 MiB stack limit), verifies bit-identical
stdout SHA-256, parses the fixed binary block layout emitted by the harness
(p1_harness/rgba2/*.rt) and checks:

  * 288 deterministic premultiplied RGBA32 pairs x 18 blend modes against an
    exact float W3C Compositing & Blending Level 1 reference (premul diff <= 1,
    unpremultiplied max diff <= 2 on high-alpha pairs);
  * LayerStack group opacity / nested layer / ClipStack semantics;
  * AA circle, nearest + bilinear blit, fill/blend rect exact integer models;
  * Gaussian blur (128x128 vs float separable reference + 800x450 energy +
    premultiplied invariants + normalized kernel sum 65536);
  * drop shadow, 5 CSS color matrices, 12 transition pixel blocks;
  * signed Q16 timeline scalars (negative-from trim, Loop/Freeze, Series,
    TransitionSeries overlap schedules);
  * linear-light sRGB LUT accuracy, CameraMotionBlur accumulation, Trail;
  * 3840x2160 large-canvas crop correctness;
  * premultiplied invariant r,g,b <= a on every emitted RGBA32 canvas.
"""

import hashlib
import math
import os
import resource
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "build" / "p1" / "rgba2_harness"

Q = 65536
PASS = 0
FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {msg}")
    else:
        FAIL += 1
        print(f"[FAIL] {msg}")
    return cond


# ---------------------------------------------------------------------------
# Premultiplied pixel helpers (exact integer mirrors of premul2.rt / blend2.rt)
# ---------------------------------------------------------------------------

def px_from_straight(r, g, b, a):
    return ((r * a + 127) // 255, (g * a + 127) // 255, (b * a + 127) // 255, a)


def px_to_straight(p):
    r, g, b, a = p
    if a == 0:
        return (0, 0, 0, 0)
    return (min(255, (r * 255 + a // 2) // a),
            min(255, (g * 255 + a // 2) // a),
            min(255, (b * 255 + a // 2) // a), a)


def unpremul_bytes(p):
    r, g, b, a = p
    if a == 0:
        return (0, 0, 0, 0)
    return (min(255, (r * 255 + a // 2) // a),
            min(255, (g * 255 + a // 2) // a),
            min(255, (b * 255 + a // 2) // a), a)


def px_scale_alpha(p, op):
    op = max(0, min(Q, op))
    a = ((p[3] * op + 32768) // 65536)
    def sc(c):
        v = (c * op + 32768) // 65536
        return min(v, a)
    return (sc(p[0]), sc(p[1]), sc(p[2]), a)


def px_lerp(a, b, t):
    t = max(0, min(Q, t))
    inv = 65536 - t
    ao = (a[3] * inv + b[3] * t + 32768) // 65536
    def ch(x, y):
        v = (x * inv + y * t + 32768) // 65536
        return min(v, ao)
    return (ch(a[0], b[0]), ch(a[1], b[1]), ch(a[2], b[2]), ao)


def tdiv(a, b):
    """C-style truncating integer division (Rattle i64 `/`)."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def isqrt64(n):
    return math.isqrt(n)


def clamp_q16(v):
    return 0 if v <= 0 else (65536 if v >= 65536 else v)


def iso_chan(cb, cs):
    cb = clamp_q16(cb)
    cs = clamp_q16(cs)
    return (cb, cs)


def iso_blend_sep(mode, cb, cs):
    if mode == 0:
        return cs
    if mode == 1:
        return (cb * cs) // Q
    if mode == 2:
        return 65536 - ((65536 - cb) * (65536 - cs)) // Q
    if mode == 3:
        if cb <= 32768:
            return min(Q, (2 * cb * cs) // Q)
        t = 2 * cb - Q
        return 65536 - ((65536 - cs) * (65536 - t)) // Q
    if mode == 4:
        return min(cb, cs)
    if mode == 5:
        return max(cb, cs)
    if mode == 6:
        if cb <= 0:
            return 0
        if cs >= Q:
            return Q
        return min(Q, (cb * Q) // (Q - cs))
    if mode == 7:
        if cb >= Q:
            return Q
        if cs <= 0:
            return 0
        v = ((Q - cb) * Q) // cs
        return 0 if v >= Q else Q - v
    if mode == 8:
        if cs <= 32768:
            return min(Q, (2 * cb * cs) // Q)
        t = 2 * cs - Q
        return 65536 - ((65536 - cb) * (65536 - t)) // Q
    if mode == 9:
        if cs <= 32768:
            t = ((Q - 2 * cs) * cb) // Q
            t2 = (t * (Q - cb)) // Q
            return clamp_q16(cb - t2)
        if cb <= 16384:
            a = tdiv((16 * cb - 12 * Q) * cb, Q) + 4 * Q
            d = tdiv(a * cb, Q)
        else:
            d = isqrt64(cb * Q)
        return clamp_q16(cb + ((2 * cs - Q) * (d - cb)) // Q)
    if mode == 10:
        return abs(cb - cs)
    if mode == 11:
        return clamp_q16(cb + cs - (2 * cb * cs) // Q)
    return cs


def iso_lum(r, g, b):
    return (30 * r + 59 * g + 11 * b) // 100


def iso_clip(r, g, b):
    l = iso_lum(r, g, b)
    n = min(r, g, b)
    x = max(r, g, b)
    if n < 0:
        den = l - n
        if den != 0:
            r = l + tdiv((r - l) * l, den)
            g = l + tdiv((g - l) * l, den)
            b = l + tdiv((b - l) * l, den)
    if x > Q:
        den = x - l
        if den != 0:
            span = Q - l
            r = l + tdiv((r - l) * span, den)
            g = l + tdiv((g - l) * span, den)
            b = l + tdiv((b - l) * span, den)
    return (clamp_q16(r), clamp_q16(g), clamp_q16(b))


def iso_set_sat(r, g, b, s):
    mx = max(r, g, b)
    mn = min(r, g, b)
    if mx == mn:
        return (0, 0, 0)
    den = mx - mn
    def f(c):
        if c >= mx:
            return s
        if c <= mn:
            return 0
        return ((c - mn) * s) // den
    return (f(r), f(g), f(b))


def iso_set_lum(r, g, b, l):
    d = l - iso_lum(r, g, b)
    return iso_clip(r + d, g + d, b + d)


def iso_blend_rgb(mode, cb, cs):
    cr = clamp_q16(cb[0]); cg = clamp_q16(cb[1]); cl = clamp_q16(cb[2])
    sr = clamp_q16(cs[0]); sg = clamp_q16(cs[1]); sb = clamp_q16(cs[2])
    if mode == 12:
        return iso_set_lum(*iso_set_sat(sr, sg, sb, max(cr, cg, cl) - min(cr, cg, cl)),
                           iso_lum(cr, cg, cl))
    if mode == 13:
        return iso_set_lum(*iso_set_sat(cr, cg, cl, max(sr, sg, sb) - min(sr, sg, sb)),
                           iso_lum(cr, cg, cl))
    if mode == 14:
        return iso_set_lum(sr, sg, sb, iso_lum(cr, cg, cl))
    if mode == 15:
        return iso_set_lum(cr, cg, cl, iso_lum(sr, sg, sb))
    return (iso_blend_sep(mode, cr, sr), iso_blend_sep(mode, cg, sg), iso_blend_sep(mode, cl, sb))


def iso_source_over(dst, src, mode):
    """Integer mirror of premul2.rt source_over."""
    dst = tuple(min(dst[i], dst[3]) for i in range(3)) + (dst[3],)
    src = tuple(min(src[i], src[3]) for i in range(3)) + (src[3],)
    if src[3] == 0:
        return dst
    if mode == 16:
        a = min(255, dst[3] + src[3])
        return (min(a, 255, dst[0] + src[0]), min(a, 255, dst[1] + src[1]),
                min(a, 255, dst[2] + src[2]), a)
    if mode == 17:
        sa, da = src[3], dst[3]
        a = (sa * 255 + da * (255 - sa) + 127) // 255
        return (min(a, 255, dst[0] + src[0]), min(a, 255, dst[1] + src[1]),
                min(a, 255, dst[2] + src[2]), a)
    if mode == 0 or dst[3] == 0:
        sa, da = src[3], dst[3]
        ao = (sa * 255 + da * (255 - sa) + 127) // 255
        out = []
        for i in range(3):
            v = (src[i] * 255 + dst[i] * (255 - sa) + 127) // 255
            out.append(min(ao, v))
        return (out[0], out[1], out[2], ao)
    sa, da = src[3], dst[3]
    ao = (sa * 255 + da * (255 - sa) + 127) // 255
    csq = tuple((src[i] * Q + sa // 2) // sa for i in range(3))
    cbq = tuple((dst[i] * Q + da // 2) // da for i in range(3))
    bq = iso_blend_rgb(mode, cbq, csq)
    denom = 255 * Q
    half = denom // 2
    out = []
    for i in range(3):
        num = (255 - da) * sa * csq[i] + sa * da * bq[i] + (255 - sa) * da * cbq[i]
        out.append(max(0, min(ao, (num + half) // denom)))
    return (out[0], out[1], out[2], ao)


# ---------------------------------------------------------------------------
# Exact float W3C Compositing & Blending Level 1 reference
# ---------------------------------------------------------------------------

def f_lin(c):
    return c / 255.0


def fblend_sep(mode, cb, cs):
    if mode == 0:
        return cs
    if mode == 1:
        return cb * cs
    if mode == 2:
        return cb + cs - cb * cs
    if mode == 3:
        if cb <= 0.5:
            return 2.0 * cb * cs
        return 1.0 - 2.0 * (1.0 - cb) * (1.0 - cs)
    if mode == 4:
        return min(cb, cs)
    if mode == 5:
        return max(cb, cs)
    if mode == 6:
        if cb == 0.0:
            return 0.0
        if cs == 1.0:
            return 1.0
        return min(1.0, cb / (1.0 - cs))
    if mode == 7:
        if cb == 1.0:
            return 1.0
        if cs == 0.0:
            return 0.0
        return 1.0 - min(1.0, (1.0 - cb) / cs)
    if mode == 8:
        if cs <= 0.5:
            return 2.0 * cb * cs
        return 1.0 - 2.0 * (1.0 - cb) * (1.0 - cs)
    if mode == 9:
        if cs <= 0.5:
            return cb - (1.0 - 2.0 * cs) * cb * (1.0 - cb)
        if cb <= 0.25:
            d = ((16.0 * cb - 12.0) * cb + 4.0) * cb
        else:
            d = math.sqrt(cb)
        return cb + (2.0 * cs - 1.0) * (d - cb)
    if mode == 10:
        return abs(cb - cs)
    if mode == 11:
        return cb + cs - 2.0 * cb * cs
    return cs


def flum(c):
    return 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]


def fclip(c):
    r, g, b = c
    l = flum(c)
    n = min(r, g, b)
    x = max(r, g, b)
    if n < 0.0:
        r = l + ((r - l) * l) / (l - n)
        g = l + ((g - l) * l) / (l - n)
        b = l + ((b - l) * l) / (l - n)
    if x > 1.0:
        r = l + ((r - l) * (1.0 - l)) / (x - l)
        g = l + ((g - l) * (1.0 - l)) / (x - l)
        b = l + ((b - l) * (1.0 - l)) / (x - l)
    return tuple(max(0.0, min(1.0, v)) for v in (r, g, b))


def fsetsat(c, s):
    r, g, b = c
    mx = max(r, g, b)
    mn = min(r, g, b)
    if mx == mn:
        return (0.0, 0.0, 0.0)
    def f(v):
        if v == mx:
            return s
        if v == mn:
            return 0.0
        return (v - mn) * s / (mx - mn)
    return (f(r), f(g), f(b))


def fsetlum(c, l):
    d = l - flum(c)
    return fclip((c[0] + d, c[1] + d, c[2] + d))


def fblend_rgb(mode, cb, cs):
    if mode == 12:
        return fsetlum(fsetsat(cs, max(cb) - min(cb)), flum(cb))
    if mode == 13:
        return fsetlum(fsetsat(cb, max(cs) - min(cs)), flum(cb))
    if mode == 14:
        return fsetlum(cs, flum(cb))
    if mode == 15:
        return fsetlum(cb, flum(cs))
    return tuple(fblend_sep(mode, cb[i], cs[i]) for i in range(3))


def fsource_over(dst, src, mode):
    """Exact float W3C reference on premultiplied byte tuples; returns premultiplied float RGBA."""
    sc = [src[i] / 255.0 for i in range(3)]
    sa = src[3] / 255.0
    dc = [dst[i] / 255.0 for i in range(3)]
    da = dst[3] / 255.0
    if mode == 16:
        return [min(1.0, sc[i] + dc[i]) for i in range(3)] + [min(1.0, sa + da)]
    if mode == 17:
        ao = min(1.0, sa + da - sa * da)
        co = [min(ao, min(1.0, sc[i] + dc[i])) for i in range(3)]
        return co + [ao]
    if sa == 0.0:
        return [dc[0], dc[1], dc[2], da]
    if da == 0.0:
        return [sc[0], sc[1], sc[2], sa]
    Cs = [min(1.0, sc[i] / sa) for i in range(3)]
    Cb = [min(1.0, dc[i] / da) for i in range(3)]
    if mode == 0:
        Bm = Cs
    else:
        Bm = list(fblend_rgb(mode, Cb, Cs))
    ao = sa + da - sa * da
    co = [sa * ((1.0 - da) * Cs[i] + da * Bm[i]) + (1.0 - sa) * da * Cb[i] for i in range(3)]
    return co + [ao]


def fstraight(px):
    r, g, b, a = px
    if a <= 0.0:
        return (0.0, 0.0, 0.0, 0.0)
    return (r / a * 255.0, g / a * 255.0, b / a * 255.0, a * 255.0)


# ---------------------------------------------------------------------------
# Gaussian / sRGB helpers
# ---------------------------------------------------------------------------

def gauss_weights_float(radius):
    r = radius
    if r == 0:
        return [1.0]
    ws = [math.exp(-2.0 * i * i / (r * r)) for i in range(r + 1)]
    tot = ws[0] + 2.0 * sum(ws[1:])
    return [ws[0] / tot] + [w / tot for w in ws[1:]]


def blur_ref_float(data, w, h, radius):
    """Separable float Gaussian (sigma=radius/2, zero-padded), returns float premul RGBA list."""
    half = gauss_weights_float(radius)
    kern = list(reversed(half[1:])) + half  # index i -> offset i-radius
    # Horizontal into tmp (floats)
    tmp = [0.0] * (w * h * 4)
    for y in range(h):
        base = y * w * 4
        for x in range(w):
            acc = [0.0, 0.0, 0.0, 0.0]
            for k in range(-radius, radius + 1):
                sx = x + k
                if 0 <= sx < w:
                    wt = kern[k + radius]
                    si = base + sx * 4
                    for c in range(4):
                        acc[c] += wt * data[si + c]
            di = base + x * 4
            for c in range(4):
                tmp[di + c] = acc[c]
    out = [0.0] * (w * h * 4)
    for y in range(h):
        for x in range(w):
            acc = [0.0, 0.0, 0.0, 0.0]
            for k in range(-radius, radius + 1):
                sy = y + k
                if 0 <= sy < h:
                    wt = kern[k + radius]
                    si = (sy * w + x) * 4
                    for c in range(4):
                        acc[c] += wt * tmp[si + c]
            di = (y * w + x) * 4
            for c in range(4):
                out[di + c] = acc[c]
    return out


def srgb_to_linear_q16_py(c):
    if c <= 10:
        return (c * 6553600 + 164730) // 329460
    xq = (c * 65536 + 127) // 255
    base = ((xq + 3604) * 65536 + 34570) // 69140
    base2 = (base * base + 32768) // 65536
    y = 65536
    for _ in range(14):
        y2 = (y * y + 32768) // 65536
        y4 = (y2 * y2 + 32768) // 65536
        if y4 == 0:
            break
        qv = (base2 * 65536) // y4
        y = (4 * y + qv + 2) // 5
    r = (base2 * y + 32768) // 65536
    return min(65536, r)


def linear_q16_to_srgb_py(x):
    if x == 0:
        return 0
    if x >= 65536:
        return 255
    lo, hi = 0, 255
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if srgb_to_linear_q16_py(mid) <= x:
            lo = mid
        else:
            hi = mid
    vlo = srgb_to_linear_q16_py(lo)
    vhi = srgb_to_linear_q16_py(hi)
    return lo if (x - vlo) <= (vhi - x) else hi


def make_lut_py():
    return [srgb_to_linear_q16_py(c) for c in range(256)]


# ---------------------------------------------------------------------------
# Harness execution and binary reader
# ---------------------------------------------------------------------------

def run_harness():
    def set_limits():
        resource.setrlimit(resource.RLIMIT_STACK, (8 * 1024 * 1024, 8 * 1024 * 1024))
    r = subprocess.run([str(HARNESS)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       preexec_fn=set_limits, timeout=600)
    if r.returncode != 0:
        print("harness stderr:", r.stderr.decode(errors="replace")[:2000])
        raise SystemExit(f"harness failed rc={r.returncode}")
    return r.stdout


class Reader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, n, name=""):
        if self.pos + n > len(self.data):
            raise AssertionError(f"output truncated while reading {name} ({n} B at {self.pos})")
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def u32(self):
        b = self.take(4)
        return int.from_bytes(b, "little")

    def i64s(self, n):
        out = []
        for _ in range(n):
            b = self.take(8)
            out.append(int.from_bytes(b, "little", signed=True))
        return out


def premul_ok(buf, npx, label):
    bad = 0
    for i in range(npx):
        r, g, b, a = buf[i * 4], buf[i * 4 + 1], buf[i * 4 + 2], buf[i * 4 + 3]
        if r > a or g > a or b > a:
            bad += 1
    return check(bad == 0, f"{label}: premultiplied invariant r,g,b <= a on all {npx} pixels")


def blit_src_reference():
    src = []
    for sy in range(4):
        for sx in range(4):
            r = (sx * 60 + 30) & 255
            g = (sy * 70 + 20) & 255
            bl = ((sx + sy) * 30 + 10) % 256
            a = 255 if (sx + sy) % 2 == 0 else 128
            src.append(px_from_straight(r, g, bl, a))
    return src


def blit_coord_q16_py(local2, src_len, dest_len):
    if src_len <= 0 or dest_len <= 0:
        return 0
    num = local2 * src_len * 65536
    den = 2 * dest_len
    q = num // den - 32768
    max_q = (src_len - 1) * 65536
    return max(0, min(max_q, q))


def bilinear_ref(src, sw, x0, y0, x1, y1, fx, fy, ch):
    def v(x, y):
        return src[y * sw + x][ch]
    ix = 65536 - fx
    iy = 65536 - fy
    s = (v(x0, y0) * ix * iy + v(x1, y0) * fx * iy +
         v(x0, y1) * ix * fy + v(x1, y1) * fx * fy)
    return (s + 2147483648) // 4294967296


# ---------------------------------------------------------------------------
# Main test sequence
# ---------------------------------------------------------------------------

def main():
    if not HARNESS.exists():
        print(f"missing harness: {HARNESS}")
        return 1
    out1 = run_harness()
    out2 = run_harness()
    h1 = hashlib.sha256(out1).hexdigest()
    h2 = hashlib.sha256(out2).hexdigest()
    check(h1 == h2, f"determinism: identical SHA-256 across two runs ({h1[:16]}...)")
    data = out1
    rd = Reader(data)
    magic = rd.take(8, "magic")
    check(magic == b"RGBA2P1\n", "output magic RGBA2P1\\n")

    # ---------------- 1. Blend pairs & 18 modes ----------------
    pairs_raw = rd.take(288 * 8, "blend pairs")
    MASK = (1 << 64) - 1
    state = 88172645463325252
    exp_pairs = []
    for i in range(288):
        state = (state * 6364136223846793005 + 1442695040888963407) & MASK
        bs = [(state >> (56 - 8 * k)) & 255 for k in range(8)]
        if i < 256:
            sa = 192 + bs[0] % 64
            da = 192 + bs[4] % 64
            sr, sg, sb = bs[1], bs[2], bs[3]
            dr, dg, db = bs[5], bs[6], bs[7]
        else:
            ev = lambda x: [0, 1, 127, 128, 254, 255, x, 255 - x][x % 8]
            sr, sg, sb, sa = ev(bs[0]), ev(bs[1]), ev(bs[2]), ev(bs[3])
            dr, dg, db, da = ev(bs[4]), ev(bs[5]), ev(bs[6]), ev(bs[7])
        src = px_from_straight(sr, sg, sb, sa)
        dst = px_from_straight(dr, dg, db, da)
        exp_pairs.append((src, dst))
    raw_pairs_ok = True
    for i, (src, dst) in enumerate(exp_pairs):
        got = tuple(pairs_raw[i * 8:i * 8 + 8])
        if got != tuple(src) + tuple(dst):
            raw_pairs_ok = False
            break
    check(raw_pairs_ok, "blend pairs: 288 harness pairs match deterministic LCG generator")

    mode_names = ["Normal", "Multiply", "Screen", "Overlay", "Darken", "Lighten",
                  "ColorDodge", "ColorBurn", "HardLight", "SoftLight", "Difference",
                  "Exclusion", "Hue", "Saturation", "Color", "Luminosity",
                  "PlusLighter", "Plus"]
    max_premul_all = 0
    max_straight_all = 0.0
    for mode in range(18):
        block = rd.take(288 * 4, f"mode {mode}")
        max_prem = 0
        max_str = 0.0
        prem_ok = True
        for i, (src, dst) in enumerate(exp_pairs):
            got = tuple(block[i * 4:i * 4 + 4])
            fp = fsource_over(dst, src, mode)
            fpr = [int(round(max(0.0, min(1.0, fp[k])) * 255.0)) for k in range(4)]
            dp = max(abs(got[k] - fpr[k]) for k in range(4))
            if dp > max_prem:
                max_prem = dp
            if dp > 1:
                prem_ok = False
            if src[3] >= 192 and dst[3] >= 192:
                istr = unpremul_bytes(got)
                fstr = fstraight([max(0.0, min(1.0, x)) for x in fp])
                ds = max(abs(istr[k] - fstr[k]) for k in range(4))
                if ds > max_str:
                    max_str = ds
        max_premul_all = max(max_premul_all, max_prem)
        max_straight_all = max(max_straight_all, max_str)
        ok = prem_ok and max_str <= 2.0
        check(ok, f"blend mode {mode:2d} {mode_names[mode]:12s}: premul_max={max_prem} "
                  f"straight_max={max_str:.2f} (288 pairs; 256 high-alpha)")

    # ---------------- 2. Layered canvases ----------------
    # Group opacity 64x64
    group = rd.take(64 * 64 * 4, "group canvas")
    premul_ok(group, 64 * 64, "group layer canvas")
    bg = px_from_straight(40, 40, 40, 255)
    red = px_from_straight(255, 0, 0, 255)
    blue = px_from_straight(0, 0, 255, 255)
    layer_exp = [bg] * (64 * 64)
    # group offscreen layer
    off = [(0, 0, 0, 0)] * (64 * 64)
    for y in range(8, 40):
        for x in range(8, 40):
            off[y * 64 + x] = iso_source_over(off[y * 64 + x], red, 0)
    for y in range(24, 56):
        for x in range(24, 56):
            off[y * 64 + x] = iso_source_over(off[y * 64 + x], blue, 0)
    exp_group = []
    for p in off:
        sp = px_scale_alpha(p, 32768)
        exp_group.append((iso_source_over(bg, sp, 0)))
    got_group = [tuple(group[i * 4:i * 4 + 4]) for i in range(64 * 64)]
    group_exact = (got_group == exp_group)
    check(group_exact, "group layer: 64x64 canvas matches offscreen-render-then-0.5-composite exactly")
    ov_px = got_group[30 * 64 + 30]
    red_px = got_group[12 * 64 + 12]
    out_px = got_group[2 * 64 + 2]
    # naive per-shape 0.5 alpha double-dimming would give a different overlap pixel
    naive = iso_source_over(iso_source_over(bg, px_scale_alpha(red, 32768), 0),
                            px_scale_alpha(blue, 32768), 0)
    check(ov_px == (20, 20, 148, 255) and red_px == (148, 20, 20, 255) and
          out_px == bg and ov_px != naive,
          f"group opacity semantics: overlap={ov_px} (not naive {naive}), red-only={red_px}, bg={out_px}")

    # Nested layers 32x32
    nested = rd.take(32 * 32 * 4, "nested canvas")
    premul_ok(nested, 32 * 32, "nested layer canvas")
    black = px_from_straight(0, 0, 0, 255)
    outer = [(0, 0, 0, 0)] * (32 * 32)
    for y in range(0, 20):
        for x in range(0, 20):
            outer[y * 32 + x] = iso_source_over(outer[y * 32 + x], red, 0)
    inner = [(0, 0, 0, 0)] * (32 * 32)
    for y in range(0, 20):
        for x in range(8, 28):
            inner[y * 32 + x] = iso_source_over(inner[y * 32 + x], blue, 0)
    for y in range(0, 20):
        for x in range(8, 28):
            outer[y * 32 + x] = iso_source_over(outer[y * 32 + x], px_scale_alpha(inner[y * 32 + x], 32768), 0)
    exp_nested = [iso_source_over(black, px_scale_alpha(p, 65536), 0) for p in outer]
    got_nested = [tuple(nested[i * 4:i * 4 + 4]) for i in range(32 * 32)]
    check(got_nested == exp_nested,
          f"nested layers: pop_layer inner->outer then pop_layer_onto canvas exact (overlap={got_nested[5*32+10]})")

    # Clip canvas 64x64
    clipc = rd.take(64 * 64 * 4, "clip canvas")
    premul_ok(clipc, 64 * 64, "clip canvas")
    got_clip = [tuple(clipc[i * 4:i * 4 + 4]) for i in range(64 * 64)]
    bgc = px_from_straight(10, 20, 30, 255)
    green_scaled = px_scale_alpha(px_from_straight(0, 255, 0, 255), 32768)
    exp_clip = []
    for y in range(64):
        for x in range(64):
            p = bgc
            if 4 <= x < 60 and 4 <= y < 60:
                p = iso_source_over(p, red, 0)
            if 16 <= x < 48 and 16 <= y < 48:
                p = iso_source_over(p, blue, 0)
            if 4 <= x < 60 and 4 <= y < 60:
                p = iso_source_over(p, green_scaled, 0)
            exp_clip.append(p)
    check(got_clip == exp_clip, "clip stack: nested push/pop intersection and restore exact on 64x64")

    # ---------------- 3. Shapes ----------------
    circle = rd.take(64 * 64 * 4, "circle canvas")
    premul_ok(circle, 64 * 64, "circle AA canvas")
    got_circle = [tuple(circle[i * 4:i * 4 + 4]) for i in range(64 * 64)]
    circ_col = px_from_straight(255, 128, 0, 255)
    exp_circle = []
    for y in range(64):
        for x in range(64):
            dx = (x - 32) * 65536 + 32768
            dy = (y - 32) * 65536 + 32768
            dist = isqrt64(dx * dx + dy * dy)
            cov = clamp_q16(20 * 65536 - dist + 32768)
            sp = px_scale_alpha(circ_col, cov)
            exp_circle.append(iso_source_over((0, 0, 0, 0), sp, 0))
    check(got_circle == exp_circle, "circle AA: 64x64 signed-distance coverage exact (incl. partial edges)")

    blit = rd.take(32 * 32 * 4, "blit canvas")
    premul_ok(blit, 32 * 32, "blit canvas")
    got_blit = [tuple(blit[i * 4:i * 4 + 4]) for i in range(32 * 32)]
    src4 = blit_src_reference()
    exp_blit = [(0, 0, 0, 0)] * (32 * 32)
    for y in range(0, 16):
        for x in range(0, 16):
            sx = (x * 4) // 16
            sy = (y * 4) // 16
            sp = px_scale_alpha(src4[sy * 4 + sx], 32768)
            exp_blit[y * 32 + x] = iso_source_over((0, 0, 0, 0), sp, 0)
    for y in range(0, 16):
        for x in range(16, 32):
            lx = x - 16
            sxq = blit_coord_q16_py(2 * lx + 1, 4, 16)
            x0 = sxq // 65536; fx = sxq % 65536
            x1 = x0 + 1 if x0 + 1 < 4 else x0
            syq = blit_coord_q16_py(2 * y + 1, 4, 16)
            y0 = syq // 65536; fy = syq % 65536
            y1 = y0 + 1 if y0 + 1 < 4 else y0
            pix = tuple(bilinear_ref(src4, 4, x0, y0, x1, y1, fx, fy, ch) for ch in range(4))
            sp = px_scale_alpha(pix, 65536)
            exp_blit[y * 32 + x] = iso_source_over((0, 0, 0, 0), sp, 0)
    check(got_blit == exp_blit, "blit: nearest (tint 0.5) and bilinear (clamp-to-edge) 4x4->16x16 exact")

    rectc = rd.take(32 * 32 * 4, "rect canvas")
    premul_ok(rectc, 32 * 32, "rect canvas")
    got_rect = [tuple(rectc[i * 4:i * 4 + 4]) for i in range(32 * 32)]
    exp_rect = []
    fill_col = (100, 50, 25, 128)
    blend_base = px_from_straight(200, 100, 50, 200)
    blend_src = px_scale_alpha(blend_base, 32768)
    for y in range(32):
        for x in range(32):
            p = px_from_straight(40, 40, 40, 255)
            if 4 <= x < 12 and 4 <= y < 12:
                p = fill_col
            if 8 <= x < 24 and 8 <= y < 24:
                p = iso_source_over(p, blend_src, 1)
            exp_rect.append(p)
    check(got_rect == exp_rect, "rect: rgba_fill_rect overwrite + Multiply opacity-0.5 blend_rect exact")

    # ---------------- 4. Blur 128 ----------------
    blur_in = rd.take(128 * 128 * 4, "blur128 input")
    blur_out = rd.take(128 * 128 * 4, "blur128 output")
    premul_ok(blur_in, 128 * 128, "blur128 input")
    premul_ok(blur_out, 128 * 128, "blur128 output")
    # verify input formula
    exp_in_ok = True
    for y in range(128):
        for x in range(128):
            dx, dy = x - 64, y - 64
            a = 255 if dx * dx + dy * dy <= 784 else 0
            p = px_from_straight(240, 160, 80, a)
            if tuple(blur_in[(y * 128 + x) * 4:(y * 128 + x) * 4 + 4]) != p:
                exp_in_ok = False
                break
        if not exp_in_ok:
            break
    check(exp_in_ok, "blur128 input pattern exact")
    ref = blur_ref_float(blur_in, 128, 128, 6)
    max_blur_diff = 0
    for i in range(128 * 128 * 4):
        v = int(round(ref[i]))
        d = abs(blur_out[i] - v)
        if d > max_blur_diff:
            max_blur_diff = d
    check(max_blur_diff <= 2, f"blur128: every channel vs float separable Gaussian ref <=2 LSB (max={max_blur_diff})")
    sum_in = sum(blur_in[i * 4 + 3] for i in range(128 * 128))
    sum_out = sum(blur_out[i * 4 + 3] for i in range(128 * 128))
    pct128 = abs(sum_out - sum_in) / sum_in * 100 if sum_in else 100.0
    check(sum_in > 0 and abs(sum_out - sum_in) <= sum_in * 0.02,
          f"blur128: alpha energy conserved within 2% ({sum_in} -> {sum_out}, {pct128:.3f}%)")
    # symmetry (pattern centered on integer pixel 64: x <-> 128-x, y <-> 128-y) and soft edge
    sym_max = 0
    for y in range(128):
        for x in range(1, 128):
            i = (y * 128 + x) * 4
            j = (y * 128 + (128 - x)) * 4
            for c in range(4):
                sym_max = max(sym_max, abs(blur_out[i + c] - blur_out[j + c]))
    for y in range(1, 128):
        for x in range(128):
            i = (y * 128 + x) * 4
            j = ((128 - y) * 128 + x) * 4
            for c in range(4):
                sym_max = max(sym_max, abs(blur_out[i + c] - blur_out[j + c]))
    soft = sum(1 for i in range(128 * 128) if 0 < blur_out[i * 4 + 3] < 255)
    center_idx = (64 * 128 + 64) * 4 + 3
    check(sym_max <= 1 and soft > 100 and blur_out[center_idx] > 240 and blur_out[3] == 0,
          f"blur128: symmetric (max {sym_max}), {soft} soft edge pixels, center alpha {blur_out[center_idx]}, corner 0")

    # ---------------- 5. Blur 800x450 ----------------
    blur8_in = rd.take(800 * 450 * 4, "blur800 input")
    blur8_out = rd.take(800 * 450 * 4, "blur800 output")
    premul_ok(blur8_in, 800 * 450, "blur800 input (no 640x360 cap)")
    premul_ok(blur8_out, 800 * 450, "blur800 output (no 640x360 cap)")
    s8_in = sum(blur8_in[i * 4 + 3] for i in range(800 * 450))
    s8_out = sum(blur8_out[i * 4 + 3] for i in range(800 * 450))
    pct800 = abs(s8_out - s8_in) / s8_in * 100 if s8_in else 100.0
    check(s8_in > 0 and abs(s8_out - s8_in) <= s8_in * 0.02,
          f"blur 800x450 (radius 3): alpha energy conserved ({s8_in} -> {s8_out}, "
          f"{pct800:.3f}%)")
    cidx = (225 * 800 + 400) * 4
    check(blur8_out[cidx + 3] >= 240 and blur8_out[3] == 0,
          f"blur 800x450: center alpha {blur8_out[cidx+3]}, corner alpha {blur8_out[3]}")

    # ---------------- 6. Drop shadow ----------------
    sh_in = rd.take(64 * 64 * 4, "shadow input")
    sh_out = rd.take(64 * 64 * 4, "shadow output")
    premul_ok(sh_in, 64 * 64, "shadow input")
    premul_ok(sh_out, 64 * 64, "shadow output")
    shadow = [0.0] * (64 * 64 * 4)
    for y in range(64):
        for x in range(64):
            a = sh_in[(y * 64 + x) * 4 + 3]
            if a > 0:
                eff = (a * 32768 + 32768) // 65536
                tx, ty = x + 4, y + 4
                if 0 <= tx < 64 and 0 <= ty < 64 and eff > 0:
                    idx = (ty * 64 + tx) * 4
                    shadow[idx + 3] = float(eff)  # black shadow premul channels 0,0,0,eff
    shadow_blur = blur_ref_float(shadow, 64, 64, 4)
    max_sh = 0
    for i in range(64 * 64):
        idx = i * 4
        sp = (sh_in[idx], sh_in[idx + 1], sh_in[idx + 2], sh_in[idx + 3])
        shp = tuple(int(round(shadow_blur[idx + c])) for c in range(4))
        # float source-over (normal) over shadow then round
        sa = sp[3] / 255.0
        da = shp[3] / 255.0
        ao = sa + da - sa * da
        co = []
        for c in range(3):
            sc = sp[c] / 255.0
            dc = shp[c] / 255.0
            co.append(255.0 * (sc * sa + dc * (1.0 - sa)))
        exp = [int(round(max(0.0, min(255.0, co[c])))) for c in range(3)] + [int(round(255.0 * ao))]
        for c in range(4):
            max_sh = max(max_sh, abs(sh_out[idx + c] - exp[c]))
    check(max_sh <= 3, f"drop shadow: 64x64 blurred offset shadow + src-over vs float ref <=3 LSB (max={max_sh})")

    # ---------------- 7. Color matrices ----------------
    mtx_in = rd.take(32 * 32 * 4, "matrix input")
    premul_ok(mtx_in, 32 * 32, "matrix input")
    mtx_outs = [rd.take(32 * 32 * 4, f"matrix output {k}") for k in range(5)]
    for k, name in enumerate(["brightness 1.5", "contrast 0.5", "saturate 0.5", "sepia", "hue-rotate 90deg"]):
        premul_ok(mtx_outs[k], 32 * 32, f"matrix {name}")
    def matrix_entries(kind):
        if kind == 0:  # brightness 1.5
            m = [0] * 20
            m[0] = m[6] = m[12] = 98304; m[18] = 65536
            return m
        if kind == 1:  # contrast 0.5
            m = [0] * 20
            m[0] = m[6] = m[12] = 32768; m[4] = m[9] = m[14] = 16384; m[18] = 65536
            return m
        if kind == 2:  # saturate 0.5
            m = [0] * 20
            s = 32768; a = 13959; b = 46858; c = 4719
            m[0] = a + (65536 - a) * s // 65536
            m[1] = b - b * s // 65536
            m[2] = c - c * s // 65536
            m[5] = a - a * s // 65536
            m[6] = b + (65536 - b) * s // 65536
            m[7] = c - c * s // 65536
            m[10] = a - a * s // 65536
            m[11] = b - b * s // 65536
            m[12] = c + (65536 - c) * s // 65536
            m[18] = 65536
            return m
        if kind == 3:  # sepia
            m = [0] * 20
            m[0], m[1], m[2] = 25756, 50397, 12386
            m[5], m[6], m[7] = 22872, 44958, 11010
            m[10], m[11], m[12] = 17826, 34996, 8585
            m[18] = 65536
            return m
        # hue-rotate 90deg: cos=0, sin=65536
        m = [0] * 20
        cs, sn = 0, 65536
        a = 13959; b = 46858; c = 4719; inv_a = 51577; inv_c = 60817
        def he(base, ccoef, scoef):
            return base + tdiv(ccoef * cs, 65536) + tdiv(scoef * sn, 65536)
        m[0] = he(a, inv_a, -a); m[1] = he(b, -b, -b); m[2] = he(c, -c, inv_c)
        m[5] = he(a, -a, 9372); m[6] = he(b, 18678, 9175); m[7] = he(c, -c, -18547)
        m[10] = he(a, -a, -inv_a); m[11] = he(b, -b, b); m[12] = he(c, inv_c, c)
        m[18] = 65536
        return m
    for kind in range(5):
        m = matrix_entries(kind)
        maxd = 0
        got = mtx_outs[kind]
        for i in range(32 * 32):
            idx = i * 4
            st = px_to_straight((mtx_in[idx], mtx_in[idx + 1], mtx_in[idx + 2], mtx_in[idx + 3]))
            rq = (st[0] * 65536 + 127) // 255
            gq = (st[1] * 65536 + 127) // 255
            bq = (st[2] * 65536 + 127) // 255
            aq = (st[3] * 65536 + 127) // 255
            def row(ro):
                base = ro * 5
                v = (tdiv(m[base] * rq, 65536) + tdiv(m[base + 1] * gq, 65536) +
                     tdiv(m[base + 2] * bq, 65536) + tdiv(m[base + 3] * aq, 65536) + m[base + 4])
                return clamp_q16(v)
            orq = row(0); ogq = row(1); obq = row(2); oaq = row(3)
            oa = min(255, (oaq * 255 + 32768) // 65536)
            def prem(v):
                pv = ((v * oaq) // 65536 * 255 + 32768) // 65536
                return max(0, min(oa, pv))
            exp = (prem(orq), prem(ogq), prem(obq), oa)
            gotp = tuple(got[idx:idx + 4])
            maxd = max(maxd, max(abs(gotp[c] - exp[c]) for c in range(4)))
        check(maxd <= 2, f"matrix[{kind}] {['brightness','contrast','saturate','sepia','hue-rotate'][kind]}: max diff {maxd} <= 2")

    # ---------------- 8. Transitions ----------------
    ta = rd.take(32 * 32 * 4, "transition a")
    tb = rd.take(32 * 32 * 4, "transition b")
    premul_ok(ta, 32 * 32, "transition frame a")
    premul_ok(tb, 32 * 32, "transition frame b")
    pa = [tuple(ta[i * 4:i * 4 + 4]) for i in range(32 * 32)]
    pb = [tuple(tb[i * 4:i * 4 + 4]) for i in range(32 * 32)]
    exp_a_ok = all(pa[y * 32 + x] == px_from_straight(((x * 7 + 10) % 256), ((y * 5 + 20) % 256),
                                                      ((x + y) * 3) % 256, 255)
                   for y in range(32) for x in range(32))
    exp_b_ok = all(pb[y * 32 + x] == px_from_straight(250 - x * 6, 240 - y * 5,
                                                      (x * 4 + y * 2) % 256, 255)
                   for y in range(32) for x in range(32))
    check(exp_a_ok and exp_b_ok, "transition input frames match deterministic formulas")

    def slide_vert(src_a, src_b, p, from_bottom):
        shift = ((32 * p) // 65536)
        split = 32 - shift
        out = []
        for y in range(32):
            for x in range(32):
                if from_bottom:
                    if y < split:
                        out.append(src_a[(y + shift) * 32 + x])
                    else:
                        out.append(src_b[(y - split) * 32 + x])
                else:
                    if y < shift:
                        out.append(src_b[(split + y) * 32 + x])
                    else:
                        out.append(src_a[(y - shift) * 32 + x])
        return out

    def expected_transition(kind, p):
        out = []
        shift = (32 * p) // 65536
        split = 32 - shift
        for y in range(32):
            for x in range(32):
                if kind == 0:
                    v = pa[y * 32 + x]
                elif kind == 1:
                    v = px_lerp(pa[y * 32 + x], pb[y * 32 + x], p)
                elif kind == 2:  # slide left (B from right)
                    v = pa[y * 32 + x + shift] if x < split else pb[y * 32 + (x - split)]
                elif kind == 3:  # slide right (B from left)
                    v = pb[y * 32 + (32 - shift + x)] if x < shift else pa[y * 32 + (x - shift)]
                elif kind == 4:  # slide up (B from bottom)
                    if y < split:
                        v = pa[(y + shift) * 32 + x]
                    else:
                        v = pb[(y - split) * 32 + x]
                elif kind == 5:  # slide down (B from top)
                    if y < shift:
                        v = pb[(split + y) * 32 + x]
                    else:
                        v = pa[(y - shift) * 32 + x]
                elif kind == 6:  # wipe left (B from right)
                    v = pa[y * 32 + x] if x < 32 - shift else pb[y * 32 + x]
                elif kind == 7:  # wipe right (B from left)
                    v = pb[y * 32 + x] if x < shift else pa[y * 32 + x]
                elif kind == 8:  # wipe up (B from bottom)
                    v = pa[y * 32 + x] if y < 32 - shift else pb[y * 32 + x]
                elif kind == 9:  # wipe down (B from top)
                    v = pb[y * 32 + x] if y < shift else pa[y * 32 + x]
                elif kind == 10:  # flip
                    v = pb[y * 32 + (31 - x)] if p >= 32768 else pa[y * 32 + x]
                else:
                    v = pa[y * 32 + x]
                out.append(v)
        return out

    tnames = ["none", "fade", "slide-left", "slide-right", "slide-up", "slide-down",
              "wipe-left", "wipe-right", "wipe-up", "wipe-down", "flip"]
    for kind in range(11):
        blk = rd.take(32 * 32 * 4, f"transition kind {kind}")
        premul_ok(blk, 32 * 32, f"transition {tnames[kind]}")
        got = [tuple(blk[i * 4:i * 4 + 4]) for i in range(32 * 32)]
        exp = expected_transition(kind, 32768)
        check(got == exp, f"transition {tnames[kind]} @0.5: exact pixel match")
    fq = rd.take(32 * 32 * 4, "transition fade @0.25")
    premul_ok(fq, 32 * 32, "transition fade@0.25")
    got_fq = [tuple(fq[i * 4:i * 4 + 4]) for i in range(32 * 32)]
    check(got_fq == expected_transition(1, 16384), "transition fade @0.25: exact pixel match")

    # ---------------- 9. Motion blur / Trail / LUT ----------------
    frames_raw = rd.take(4 * 64 * 64 * 4, "mblur frames")
    mblur_out = rd.take(64 * 64 * 4, "mblur output")
    trail_out = rd.take(64 * 64 * 4, "trail output")
    lut_raw = rd.take(256 * 4, "sRGB LUT")
    premul_ok(mblur_out, 64 * 64, "motion blur output")
    premul_ok(trail_out, 64 * 64, "trail output")
    frames = []
    frames_ok = True
    for f in range(4):
        fb = frames_raw[f * 16384:(f + 1) * 16384]
        fpx = []
        for y in range(64):
            for x in range(64):
                inside = 16 <= y < 48 and 10 + f * 4 <= x < 22 + f * 4
                p = px_from_straight(220, 180, 100, 255 if inside else 0)
                fpx.append(p)
                if tuple(fb[(y * 64 + x) * 4:(y * 64 + x) * 4 + 4]) != p:
                    frames_ok = False
        frames.append(fpx)
    check(frames_ok, "motion blur input frames match deterministic moving square")
    # integer mirror of linear-light accumulation
    exp_mblur = [None] * (64 * 64)
    for i in range(64 * 64):
        acc = [0, 0, 0, 0]
        for f in range(4):
            r, g, b, a = frames[f][i]
            if a == 0:
                continue
            st = px_to_straight((r, g, b, a))
            aq = (st[3] * 65536 + 127) // 255
            w = 16384
            for c in range(3):
                lin = srgb_to_linear_q16_py(st[c])
                prem = (lin * aq) // 65536
                acc[c] += prem * w
            acc[3] += aq * w
        if acc[3] == 0:
            exp_mblur[i] = (0, 0, 0, 0)
        else:
            avg_a = acc[3] // 65536
            oa = min(255, (avg_a * 255 + 32768) // 65536)
            chs = []
            for c in range(3):
                avg_lp = acc[c] // 65536
                sl = (avg_lp * 65536) // avg_a if avg_a else 0
                s = linear_q16_to_srgb_py(sl)
                oc = (s * oa + 127) // 255
                chs.append(max(0, min(oa, oc)))
            exp_mblur[i] = (chs[0], chs[1], chs[2], oa)
    got_mblur = [tuple(mblur_out[i * 4:i * 4 + 4]) for i in range(64 * 64)]
    check(got_mblur == exp_mblur, "camera motion blur: 4-sample linear-light accumulation/resolve exact")
    mid = got_mblur[32 * 64 + 22]
    check(mid[3] in (64, 128, 191) and mid[3] not in (0, 255),
          f"camera motion blur: moving edge has intermediate alpha {mid[3]} pixel {mid}")
    # trail compose mirror
    ops = [65536, 32768, 16384]
    exp_trail = [(0, 0, 0, 0)] * (64 * 64)
    for li in (2, 1, 0):
        for i in range(64 * 64):
            sp = px_scale_alpha(frames[li][i], ops[li])
            exp_trail[i] = iso_source_over(exp_trail[i], sp, 0)
    got_trail = [tuple(trail_out[i * 4:i * 4 + 4]) for i in range(64 * 64)]
    check(got_trail == exp_trail, "trail compose: oldest-to-newest decreasing opacity layers exact")
    # LUT accuracy
    lut = [int.from_bytes(lut_raw[i * 4:i * 4 + 4], "little") for i in range(256)]
    max_lut_abs = 0.0
    max_lut_rel16 = 0.0
    max_lut_rel_all = 0.0
    for c in range(256):
        v = c / 255.0
        exact = (v / 12.92 if c <= 10 else ((v + 0.055) / 1.055) ** 2.4) * 65536.0
        d = abs(lut[c] - exact)
        max_lut_abs = max(max_lut_abs, d)
        if c >= 1:
            max_lut_rel_all = max(max_lut_rel_all, d / exact)
        if c >= 16:
            max_lut_rel16 = max(max_lut_rel16, d / exact)
    mono = all(lut[c] <= lut[c + 1] for c in range(255))
    # Q16 output resolution alone limits c=1..4 to ~0.55% relative; c>=16 is <0.5%.
    check(lut[0] == 0 and lut[255] == 65536 and mono and max_lut_abs <= 2.5 and
          max_lut_rel16 < 0.005 and max_lut_rel_all < 0.006,
          f"sRGB LUT: 256 Q16 entries, monotone, max abs err {max_lut_abs:.2f}/65536, "
          f"max rel err {max_lut_rel_all*100:.3f}% (c>=16: {max_lut_rel16*100:.3f}%) < 0.5% for c>=16")

    # ---------------- 10. Large 4K crops ----------------
    crops = [rd.take(8 * 8 * 4, f"4K crop {k}") for k in range(4)]
    crop_pos = [(0, 0), (96, 96), (2000, 1000), (3832, 2152)]
    bg4 = px_from_straight(200, 100, 50, 255)
    rect4 = px_from_straight(10, 20, 30, 255)
    ok4 = True
    for k, (cx, cy) in enumerate(crop_pos):
        for dy in range(8):
            for dx in range(8):
                gx, gy = cx + dx, cy + dy
                exp = rect4 if (100 <= gx < 3700 and 100 <= gy < 2000) else bg4
                i = (dy * 8 + dx) * 4
                if tuple(crops[k][i:i + 4]) != exp:
                    ok4 = False
    check(ok4, "4K (3840x2160) canvas clear+fill_rect: 4 crops exact (no size cap)")

    # ---------------- 11. Scalars ----------------
    scal = rd.i64s(64)
    check(rd.pos == len(data), f"binary layout consumed exactly all {len(data)} bytes")
    exp_scal = {}
    exp_scal.update({0: 0, 1: 4, 2: 60, 3: 16, 4: 4, 5: 2, 6: 50, 7: 1, 8: 3, 9: 20})
    exp_scal[10] = 65536
    # blur energies filled from pixels
    exp_scal[11] = sum_in
    exp_scal[12] = sum_out
    exp_scal[13] = s8_in
    exp_scal[14] = s8_out
    exp_scal[15] = 1
    exp_scal[16] = 0
    exp_scal.update({
        20: 1, 21: 5 * Q,
        22: 1, 23: 5 * Q,
        24: 0, 25: -1 * Q,
        26: 1, 27: -2 * Q,
        28: 0,
        29: 1, 30: 7 * Q,
        31: 0,
        32: 1, 33: 1 * Q,
        34: 0,
        35: 1, 36: 7 * Q,
        37: 0,
        38: 2 * Q, 39: 7 * Q,
        40: 3, 41: 0, 42: 5 * Q, 43: 27 * Q, 44: 57 * Q,
        45: 1, 46: 7 * Q,
        47: 3, 48: 0, 49: 6 * Q, 50: 10 * Q, 51: 20 * Q,
    })
    full_exp = [exp_scal.get(i, 0) for i in range(64)]
    scal_ok = (scal == full_exp)
    if not scal_ok:
        bad = [(i, scal[i], full_exp[i]) for i in range(64) if scal[i] != full_exp[i]]
        print("scalar mismatches:", bad[:12])
    check(scal_ok, "timeline/clip/blur scalars: all 64 fields exact (negative trim, Loop/Freeze, Series, TransitionSeries)")
    check(scal[22] == 1 and scal[23] == 5 * Q,
          "negative Sequence from=-5 at global 0 -> active, local=5 frames")
    check(scal[44] == 57 * Q and scal[51] == 20 * Q,
          "Series total 57f and TransitionSeries total 20f = sum(durations)-sum(overlaps)")
    check(scal[10] == 65536, "Gaussian kernel weights normalized to exactly 65536")

    print("")
    print(f"Blend summary: max premul diff vs float W3C = {max_premul_all} LSB; "
          f"max straight diff (high alpha) = {max_straight_all:.2f} LSB")
    print(f"Checks passed: {PASS}, failed: {FAIL}")
    if FAIL == 0:
        print("ALL RGBA2 TESTS PASSED")
        return 0
    print("RGBA2 TESTS FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())
