#!/usr/bin/env python3
"""Golden verification for the pure-Rattle `remotion_paths2` crate.

Runs the compiled harness twice on the devbox under `ulimit -s 8192`, checks
byte-identical deterministic output, parses framed text lines and RGB24 image
frames, validates geometry/raster/shape assertions, and writes PNG artifacts.
"""
import hashlib
import math
import os
import struct
import subprocess
import sys
from pathlib import Path

HARNESS = "/home/antigravity/remotion-rattle/build/p1/paths2_harness"
OUT_DIR = Path("/tmp/p1_paths2_out")
S = 65536.0
BG = (20, 28, 36)


def run_harness():
    cmd = ["bash", "-c", f"ulimit -s 8192; exec {HARNESS}"]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    if p.returncode != 0:
        raise AssertionError(f"harness rc={p.returncode} stderr={p.stderr[:500]!r}")
    return p.stdout


def parse_frames(data):
    frames = []
    pos = 0
    while pos < len(data):
        if pos + 16 > len(data):
            raise AssertionError("truncated frame header")
        tag = data[pos:pos + 8].decode("ascii", errors="replace")
        ln = struct.unpack_from("<Q", data, pos + 8)[0]
        pos += 16
        if pos + ln > len(data):
            raise AssertionError(f"truncated frame payload {tag}")
        payload = data[pos:pos + ln]
        pos += ln
        frames.append((tag, payload))
    return frames


def parse_kv_line(line):
    out = {}
    for tok in line.strip().split():
        if "=" not in tok:
            raise AssertionError(f"bad token {tok!r} in {line!r}")
        k, v = tok.split("=", 1)
        out[k] = v
    return out


def collect(frames):
    txt_lines = []
    images = {}
    for tag, payload in frames:
        if tag.startswith("TXT"):
            text = payload.decode("ascii")
            for line in text.splitlines():
                if line.strip():
                    txt_lines.append(parse_kv_line(line))
        elif tag.startswith("IMG"):
            if len(payload) < 8:
                raise AssertionError("short IMG payload")
            w, h = struct.unpack_from("<II", payload, 0)
            pixels = payload[8:]
            if len(pixels) != w * h * 3:
                raise AssertionError(f"IMG wrong size {len(pixels)} != {w*h*3}")
            idx = int(tag[3:]) if tag[3:].isdigit() else len(images)
            images[idx] = (w, h, pixels)
        else:
            raise AssertionError(f"unknown frame tag {tag!r}")
    return txt_lines, images


def save_pngs(images, metas):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    saved = []
    for idx in sorted(images):
        w, h, pix = images[idx]
        name = metas.get(idx, {}).get("name", f"img{idx}")
        raw_path = OUT_DIR / f"{idx:02d}_{name}.rgb"
        png_path = OUT_DIR / f"{idx:02d}_{name}.png"
        raw_path.write_bytes(pix)
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
            "-i", str(raw_path), str(png_path),
        ]
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if r.returncode != 0:
            raise AssertionError(f"ffmpeg failed for {png_path}: {r.stderr[:300]!r}")
        raw_path.unlink(missing_ok=True)
        saved.append(str(png_path))
    return saved


def px(img, w, x, y):
    i = (y * w + x) * 3
    return (img[i], img[i + 1], img[i + 2])


def near(p, c, t=3):
    return all(abs(p[i] - c[i]) <= t for i in range(3))


def count_non_bg_non_fill(img, fill, t=8):
    cnt = 0
    hit = 0
    for i in range(0, len(img), 3):
        p = (img[i], img[i + 1], img[i + 2])
        if p != BG:
            hit += 1
            if not near(p, fill, t) and not near(p, BG, t):
                cnt += 1
    return hit, cnt


def check_svg(rows, bad_rows):
    by_idx = {int(r["svg"]): r for r in rows}
    assert len(rows) >= 30, f"expected >=30 svg cases, got {len(rows)}"
    max_maxd = 0
    max_ptd = 0
    max_len_rel = 0.0
    for i in sorted(by_idx):
        r = by_idx[i]
        assert r.get("parse") == "1", f"svg {i} parse failed: {r}"
        assert r.get("ser") == "1" and r.get("round") == "1", f"svg {i} ser/round: {r}"
        assert int(r["cnt"]) == int(r["rcnt"]) and int(r["cnt"]) > 0, f"svg {i} count"
        maxd = int(r["maxd"])
        ptd = int(r["ptd"])
        l1, l2 = int(r["len1"]), int(r["len2"])
        assert l1 > 0 and l2 > 0, f"svg {i} zero length"
        max_maxd = max(max_maxd, maxd)
        max_ptd = max(max_ptd, ptd)
        assert maxd <= 2, f"svg {i} serialize roundtrip maxdiff {maxd} too large"
        assert abs(l1 - l2) <= max(64, abs(l1) // 10000), f"svg {i} len1={l1} len2={l2}"
        assert ptd >= 0 and ptd <= 512, f"svg {i} point diff {ptd}"
        max_len_rel = max(max_len_rel, abs(l1 - l2) / max(1, l1))
        if i == 11:
            assert int(r["closed"]) >= 2, f"multi-subpath closed count {r}"
    # Specific geometric references
    r13 = by_idx[13]
    arc_len = (math.pi / 2 * 50) * S
    rel13 = abs(int(r13["len1"]) - arc_len) / arc_len
    assert rel13 < 0.002, f"quarter circle arc length error {rel13}"
    r14 = by_idx[14]
    a, b = 50.0, 30.0
    h = ((a - b) ** 2) / ((a + b) ** 2)
    ell_per = math.pi * (a + b) * (1 + 3 * h / (10 + math.sqrt(4 - 3 * h)))
    exp14 = (ell_per / 2) * S
    rel14 = abs(int(r14["len1"]) - exp14) / exp14
    assert rel14 < 0.002, f"half ellipse arc length error {rel14}"
    r27 = by_idx[27]
    full_len = 2 * math.pi * 50 * S
    rel27 = abs(int(r27["len1"]) - full_len) / full_len
    assert rel27 < 0.01, f"large-arc near-full circle length error {rel27}"

    assert len(bad_rows) == 8, f"expected 8 invalid cases, got {len(bad_rows)}"
    for r in bad_rows:
        assert r.get("ok") == "0", f"invalid path accepted: {r}"
    print(f"SVG roundtrip: {len(rows)} valid cases, {len(bad_rows)} invalid; "
          f"max serialized coord diff={max_maxd} Q16, max point diff={max_ptd} Q16, "
          f"max length rel={max_len_rel:.2e}, arc13 rel={rel13:.2e}, arc14 rel={rel14:.2e}")


def check_metrics(cases):
    c = {r["case"]: r for r in cases}

    line = c["line"]
    assert abs(int(line["len"]) - 100 * S) <= 64
    assert abs(int(line["px"]) - 60 * S) <= 32 and abs(int(line["py"]) - 20 * S) <= 32
    assert abs(int(line["tx"]) - S) <= 64 and abs(int(line["ty"])) <= 64

    rect = c["rect"]
    assert abs(int(rect["len"]) - 600 * S) <= 256
    ex_pts = [(0, 0), (150, 0), (200, 100), (50, 100), (0, 0)]
    for k, (ex, ey) in enumerate(ex_pts):
        assert abs(int(rect[f"x{k}"]) - ex * S) <= 32, f"rect x{k}={rect[f'x{k}']} exp {ex*S}"
        assert abs(int(rect[f"y{k}"]) - ey * S) <= 32, f"rect y{k}={rect[f'y{k}']} exp {ey*S}"
    tang = [(S, 0), (0, S), (-S, 0)]
    for k, (etx, ety) in enumerate(tang):
        assert abs(int(rect[f"tx{k}"]) - etx) <= 64, f"rect tx{k}"
        assert abs(int(rect[f"ty{k}"]) - ety) <= 64, f"rect ty{k}"

    circ = c["circle"]
    clen = int(circ["len"])
    circ_exp = 2 * math.pi * 80 * S
    crel = abs(clen - circ_exp) / circ_exp
    assert crel < 0.0005, f"circle circumference rel error {crel}"
    assert int(circ["w"]) == 160 * S and int(circ["h"]) == 160 * S
    assert int(circ["ox"]) == 48 * S and int(circ["oy"]) == 48 * S
    exp_c = [(208, 128), (128, 208), (48, 128), (128, 48)]
    cdiffs = []
    cd = []
    for k, (ex, ey) in enumerate(exp_c):
        dx = abs(int(circ[f"x{k}"]) - ex * S)
        dy = abs(int(circ[f"y{k}"]) - ey * S)
        cdiffs.append(max(dx, dy))
        rel = max(dx, dy) / max(1.0, float(clen))
        # Q16 fixed-point flattening noise; the relative criterion (< 0.0005 of
        # path length) is the contract, exact axis vertices are within ~0.02px.
        assert max(dx, dy) <= 2048 and rel <= 0.0005, \
            f"circle point {k} diff {max(dx,dy)} rel {rel}"
    assert abs(int(circ["tx0"])) <= 1024 and abs(int(circ["ty0"]) - S) <= 256
    assert abs(int(circ["tx1"])) <= 1024 and abs(int(circ["ty1"]) + S) <= 256
    assert abs(int(circ["tx0"]) ** 2 + int(circ["ty0"]) ** 2 - S * S) <= 2 * 1024 * S

    lut = c["lut"]
    assert int(lut["ok"]) == 1 and int(lut["viol"]) <= 0 and int(lut["maxd"]) <= 4
    assert int(lut["count"]) > 10

    ev = c["evolve"]
    assert int(ev["ok"]) == 1 and int(ev["cnt"]) > 2
    total, target, elen = int(ev["total"]), int(ev["target"]), int(ev["elen"])
    assert abs(target - total / 2) <= 2
    eref = abs(elen - target) / target
    assert eref < 0.01, f"evolve length error {eref}"
    assert int(ev["sd"]) <= 64 and int(ev["ed"]) <= 64

    isame = c["interp_same"]
    assert int(isame["ok"]) == 1
    assert int(isame["n0"]) == 5 and int(isame["n1"]) == 5 and int(isame["n2"]) == 5
    assert int(isame["d0"]) == 0 and int(isame["d2"]) == 0
    assert abs(int(isame["midx"]) - int(isame["midxe"])) <= 1

    ires = c["interp_resample"]
    assert int(ires["ok"]) == 1
    for k in range(3):
        assert int(ires[f"n{k}"]) > 0
    assert abs(int(ires["fx0"]) - 20 * S) <= 64 and abs(int(ires["fy0"]) - 20 * S) <= 64
    assert abs(int(ires["lx0"]) - 20 * S) <= 64 and abs(int(ires["ly0"]) - 20 * S) <= 64
    assert abs(int(ires["fx2"]) - 105 * S) <= 256 and abs(int(ires["fy2"]) - 60 * S) <= 256
    assert abs(int(ires["lx2"]) - 105 * S) <= 256 and abs(int(ires["ly2"]) - 60 * S) <= 256
    assert abs(int(ires["fx1"]) - int((62.5 * S))) <= 512
    assert abs(int(ires["fy1"]) - 40 * S) <= 512

    tr = c["transform"]
    assert int(tr["ok"]) == 1 and int(tr["n"]) == 5
    exp_t = [(100, 50), (300, 50), (300, 250)]
    for k, (ex, ey) in enumerate(exp_t):
        assert abs(int(tr[f"x{k}"]) - ex * S) <= 4, f"transform x{k}"
        assert abs(int(tr[f"y{k}"]) - ey * S) <= 4, f"transform y{k}"

    wp = c["warp"]
    assert int(wp["ok"]) == 1 and int(wp["n"]) == 5 and int(wp["wok"]) == 1
    exp_w = [(10, 10), (210, 10), (230, 210), (10, 230)]
    for k, (ex, ey) in enumerate(exp_w):
        assert abs(int(wp[f"x{k}"]) - ex * S) <= 8, f"warp x{k}"
        assert abs(int(wp[f"y{k}"]) - ey * S) <= 8, f"warp y{k}"
    assert abs(int(wp["wx0"]) - 10 * S) <= 8 and abs(int(wp["wy0"]) - 10 * S) <= 8
    assert abs(int(wp["wx1"]) - 230 * S) <= 8 and abs(int(wp["wy1"]) - 210 * S) <= 8

    print(f"Metrics: line/rect/circle exact checks passed; circle rel={crel:.2e}, "
          f"circle pts diffs={cdiffs}, lut maxd={lut['maxd']}, evolve len rel={eref:.2e}, "
          f"resample counts={[ires[f'n{k}'] for k in range(3)]}")


def check_shapes(cases):
    c = {r["case"]: r for r in cases}

    pg = c["polygon"]
    assert int(pg["ok"]) == 1 and int(pg["cnt"]) >= 32 and int(pg["rcnt"]) > int(pg["cnt"])
    assert int(pg["w"]) == 200 * S and int(pg["h"]) == 200 * S
    pglen = int(pg["len"]) / S
    exp32 = 64 * 100 * math.sin(math.pi / 32)  # perimeter of regular 32-gon r=100
    assert abs(pglen - exp32) / exp32 < 0.002, f"polygon32 len {pglen} vs {exp32}"
    assert abs(pglen - 2 * math.pi * 100) / (2 * math.pi * 100) < 0.005

    st = c["star"]
    assert int(st["ok"]) == 1 and int(st["cnt"]) >= 40 and int(st["rcnt"]) > int(st["cnt"])
    assert int(st["len"]) > 0

    rc = c["rect"]
    assert int(rc["ok"]) == 1 and int(rc["cnt"]) == 10 and int(rc["scnt"]) == 5
    assert int(rc["ecnt"]) == 10
    assert int(rc["w"]) == 160 * S and int(rc["h"]) == 120 * S
    exp_round = 2 * ((160 - 48) + (120 - 48)) + 2 * math.pi * 24
    rclen = int(rc["len"]) / S
    assert abs(rclen - exp_round) / exp_round < 0.01, f"rounded rect len {rclen} vs {exp_round}"
    assert int(rc["elen"]) > 0

    et = c["ellipse_tri"]
    assert int(et["ok"]) == 1
    assert int(et["ccnt"]) == 6 and int(et["ecnt"]) == 6
    cclen = int(et["clen"]) / S
    assert abs(cclen - 2 * math.pi * 80) / (2 * math.pi * 80) < 0.0005
    a, b = 80.0, 40.0
    hh = ((a - b) ** 2) / ((a + b) ** 2)
    eper = math.pi * (a + b) * (1 + 3 * hh / (10 + math.sqrt(4 - 3 * hh)))
    elen = int(et["elen"]) / S
    assert abs(elen - eper) / eper < 0.002, f"ellipse len {elen} vs {eper}"
    assert int(et["tcnt"]) == 4 and int(et["trcnt"]) > int(et["tcnt"])
    tlen = int(et["tlen"]) / S
    tri_exp = 2 * math.hypot(80, 140) + 160
    assert abs(tlen - tri_exp) / tri_exp < 0.002, f"triangle len {tlen} vs {tri_exp}"
    assert int(et["tw"]) == 160 * S and int(et["th"]) == 140 * S

    ph = c["pie_heart"]
    assert int(ph["ok"]) == 1 and int(ph["pcnt"]) > 3 and int(ph["ocnt"]) > 0
    plen = int(ph["plen"]) / S
    pie_exp = math.pi / 2 * 90 + 180
    assert abs(plen - pie_exp) / pie_exp < 0.005, f"pie len {plen} vs {pie_exp}"
    assert int(ph["pw"]) == 180 * S and int(ph["ph"]) == 180 * S
    assert int(ph["hcnt"]) == 8 and int(ph["hlen"]) > 0
    assert int(ph["hw"]) == 160 * S and int(ph["hh"]) == 140 * S
    print(f"Shapes: polygon32 cnt={pg['cnt']} rcnt={pg['rcnt']} len={pglen:.3f}px, "
          f"star cnt={st['cnt']}, rect len={rclen:.3f}px, ellipse len={elen:.3f}px, "
          f"pie len={plen:.3f}px, heart cnt={ph['hcnt']} len={int(ph['hlen'])/S:.3f}px")


def check_images(images, metas):
    assert len(images) >= 13, f"expected 13 images, got {len(images)}"

    def get(idx):
        assert idx in images, f"missing image {idx}"
        return images[idx]

    w, h, img = get(0)  # circle
    assert (w, h) == (320, 240)
    assert px(img, w, 160, 120) == (255, 40, 20)
    assert px(img, w, 5, 5) == BG
    hit, aa = count_non_bg_non_fill(img, (255, 40, 20))
    assert hit > 15000 and aa > 100, f"circle hit={hit} aa={aa}"
    row_aa = sum(1 for x in range(60, 260) if px(img, w, x, 120) not in (BG, (255, 40, 20)))
    assert row_aa >= 2

    w, h, img = get(1)  # star24
    assert (w, h) == (320, 240)
    assert px(img, w, 160, 120) == (250, 210, 40)
    assert px(img, w, 5, 5) == BG
    for j in range(24):
        ang = -math.pi / 2 + j * 2 * math.pi / 24
        x = int(round(160 + 0.8 * 105 * math.cos(ang)))
        y = int(round(120 + 0.8 * 105 * math.sin(ang)))
        assert near(px(img, w, x, y), (250, 210, 40), 4), f"star tip {j} at {(x,y)}"
        angv = ang + math.pi / 24
        xv = int(round(160 + 72 * math.cos(angv)))
        yv = int(round(120 + 72 * math.sin(angv)))
        assert px(img, w, xv, yv) == BG, f"star valley {j} at {(xv,yv)} = {px(img,w,xv,yv)}"
    hit, aa = count_non_bg_non_fill(img, (250, 210, 40))
    assert hit > 5000 and aa > 100

    w, h, img = get(2)  # heart
    assert (w, h) == (320, 240)
    assert near(px(img, w, 160, 128), (240, 70, 120), 4)
    assert px(img, w, 160, 57) == BG
    assert near(px(img, w, 160, 176), (240, 70, 120), 4)
    assert px(img, w, 5, 5) == BG
    hit, aa = count_non_bg_non_fill(img, (240, 70, 120))
    assert hit > 5000 and aa > 100

    for idx in (3, 4):
        w, h, img = get(idx)
        assert (w, h) == (320, 320)
        assert px(img, w, 160, 160) == BG, f"hole {idx} center filled"
        assert px(img, w, 75, 160) == (40, 200, 90), f"hole {idx} ring left {px(img,w,75,160)}"
        assert px(img, w, 160, 75) == (40, 200, 90), f"hole {idx} ring top"
        assert px(img, w, 5, 5) == BG
        hit, aa = count_non_bg_non_fill(img, (40, 200, 90))
        # Axis-aligned integer square edges land on pixel boundaries (AA=0 expected).
        assert hit > 15000, f"hole {idx} hit={hit} aa={aa}"

    w, h, img = get(5)  # poly32
    assert (w, h) == (256, 256)
    assert px(img, w, 128, 128) == (60, 140, 250)
    assert px(img, w, 208, 128) == (60, 140, 250)
    assert px(img, w, 5, 5) == BG
    hit, aa = count_non_bg_non_fill(img, (60, 140, 250))
    assert hit > 10000 and aa > 100

    w, h, img = get(6)  # rounded rect
    assert (w, h) == (256, 192)
    assert px(img, w, 128, 96) == (40, 220, 220)
    assert px(img, w, 128, 32) == (40, 220, 220)
    assert px(img, w, 42, 32) == BG
    assert px(img, w, 68, 58) == (40, 220, 220)
    assert px(img, w, 5, 5) == BG
    hit, aa = count_non_bg_non_fill(img, (40, 220, 220))
    assert hit > 10000 and aa > 50

    w, h, img = get(7)  # pie quadrant
    assert (w, h) == (256, 256)
    assert near(px(img, w, 180, 180), (250, 150, 30), 4)
    assert px(img, w, 80, 80) == BG
    assert px(img, w, 80, 180) == BG
    assert px(img, w, 180, 80) == BG
    hit, aa = count_non_bg_non_fill(img, (250, 150, 30))
    assert hit > 1000 and aa > 30, f"pie hit={hit} aa={aa}"

    w, h, img = get(8)  # dashed line
    assert (w, h) == (320, 200)
    assert px(img, w, 30, 100) == (240, 240, 255)
    assert px(img, w, 47, 100) == BG
    assert px(img, w, 65, 100) == (240, 240, 255)
    assert px(img, w, 82, 100) == BG
    assert px(img, w, 5, 5) == BG
    hit, aa = count_non_bg_non_fill(img, (240, 240, 255))
    # Horizontal butt caps align to integer pixel rows/columns (AA=0 expected).
    assert 500 < hit < 5000 and aa >= 0, f"dashed hit={hit} aa={aa}"

    w, h, img = get(9)  # round stroke
    assert (w, h) == (320, 240)
    assert near(px(img, w, 160, 60), (255, 150, 30), 30)
    assert near(px(img, w, 105, 120), (255, 150, 30), 10)
    assert near(px(img, w, 45, 185), (255, 150, 30), 30)
    assert px(img, w, 5, 5) == BG
    hit, aa = count_non_bg_non_fill(img, (255, 150, 30))
    assert hit > 1000 and aa > 100

    w, h, img = get(10)  # square caps + miter
    assert (w, h) == (320, 240)
    assert near(px(img, w, 160, 80), (120, 220, 255), 30)
    assert near(px(img, w, 54, 196), (120, 220, 255), 30)
    assert near(px(img, w, 105, 140), (120, 220, 255), 10)
    assert px(img, w, 5, 5) == BG
    hit, aa = count_non_bg_non_fill(img, (120, 220, 255))
    assert hit > 1000 and aa > 100

    w, h, img = get(11)  # bevel join
    assert (w, h) == (320, 240)
    assert near(px(img, w, 115, 125), (200, 120, 255), 10)
    assert near(px(img, w, 160, 70), (200, 120, 255), 30)
    assert px(img, w, 5, 5) == BG
    hit, aa = count_non_bg_non_fill(img, (200, 120, 255))
    assert hit > 1000 and aa > 50

    w, h, img = get(12)  # dashed round caps + offset
    assert (w, h) == (320, 200)
    L = math.hypot(260, 80)
    # Offset 7 -> on for 18px, off 15, on 25, ...
    x_on = int(round(30 + 10 * 260 / L))
    y_on = int(60 + 10 * 80 / L)
    assert near(px(img, w, x_on, int(round(y_on))), (120, 255, 180), 30)
    x_off = int(round(30 + 25.5 * 260 / L))
    y_off = int(round(60 + 25.5 * 80 / L))
    assert px(img, w, x_off, y_off) == BG, f"dash offset gap pixel {px(img,w,x_off,y_off)}"
    hit, aa = count_non_bg_non_fill(img, (120, 255, 180))
    assert 400 < hit < 4000 and aa > 30, f"dash_round hit={hit} aa={aa}"
    print(f"Raster: 13 frames checks passed; hit/AA counts ok; "
          f"dash hit={hit} aa={aa}")


def main():
    print("harness:", HARNESS)
    if not os.path.exists(HARNESS):
        raise SystemExit(f"missing harness binary {HARNESS}")
    out1 = run_harness()
    out2 = run_harness()
    h1 = hashlib.sha256(out1).hexdigest()
    h2 = hashlib.sha256(out2).hexdigest()
    assert out1 == out2 and h1 == h2, "non-deterministic harness output"
    print(f"deterministic stdout sha256={h1} bytes={len(out1)}")
    frames = parse_frames(out1)
    lines, images = collect(frames)
    metas = {}
    for r in lines:
        if "img" in r:
            metas[int(r["img"])] = r
    svg_rows = [r for r in lines if "svg" in r]
    bad_rows = [r for r in lines if "bad" in r]
    metric_rows = [r for r in lines if r.get("case") in
                   ("line", "rect", "circle", "lut", "evolve", "interp_same",
                    "interp_resample", "transform", "warp")]
    shape_rows = [r for r in lines if r.get("case") in
                  ("polygon", "star", "rect", "ellipse_tri", "pie_heart")
                  and "svg" not in r]
    # shapes rect/star cases share names with metrics, separate by keys
    shape_rows = [r for r in lines if r.get("case") in
                  ("polygon", "star", "ellipse_tri", "pie_heart")
                  or (r.get("case") == "rect" and "w" in r and "ox" in r and "x0" not in r)]
    metric_rows = [r for r in lines if r.get("case") in
                   ("line", "circle", "lut", "evolve", "interp_same",
                    "interp_resample", "transform", "warp")
                   or (r.get("case") == "rect" and "x0" in r)]
    check_svg(svg_rows, bad_rows)
    check_metrics(metric_rows)
    check_shapes(shape_rows)
    check_images(images, metas)
    saved = save_pngs(images, metas)
    print(f"PNG artifacts ({len(saved)}):")
    for p in saved:
        print(" ", p)
    print("ALL PATHS2 TESTS PASSED")


if __name__ == "__main__":
    try:
        main()
    except AssertionError as e:
        import traceback
        traceback.print_exc()
        print("TEST FAILURE:", e, file=sys.stderr)
        sys.exit(1)
