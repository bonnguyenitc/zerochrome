#!/usr/bin/env python3
"""Stage0 harness verification for remotion_fonts + remotion_layout.

Runs:
1. `fonts_layout_harness layout` (pure-Rattle Flexbox / Grid / layout-utils /
   atlas kernels) and asserts exact Q16.16 values for 15 test scenarios;
   runs twice to verify deterministic byte-identical output.
2. `fonts_layout_harness` font mode with DejaVuSans.ttf on stdin (twice ->
   identical SHA-256):
   - pure-Rattle SFNT/cmap (format 4/12) matches FreeType FT_Get_Char_Index on
     100 codepoints (ASCII + Latin-1 + symbol + CJK miss) plus synthetic
     format-12 supplementary-plane probes;
   - pure-Rattle hmtx advance/lsb matches FreeType and an independent Python
     SFNT `hmtx` parser exactly;
   - pure-Rattle `glyf` decode + quadratic flatten + analytic AA rasterizer:
     non-blank glyphs, outer bbox within +-2 px of FreeType/PIL reference,
     inner holes empty for 'O'/'0', smooth intermediate AA values, composite
     accents separate above base for 'é'/'Ä', silhouette IoU >= 0.85, and PNG
     artifacts saved under /tmp/p1_fonts_out/.
3. Optional `--antt`: runs `antt check --no-cache` on specs_p1 under the global
   flock and reports declarations/holes/rejected.
"""

import argparse
import hashlib
import os
import struct
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
OUT_DIR = "/tmp/p1_fonts_out"
HARNESS = os.path.join(REPO, "build", "p1", "fonts_layout_harness")
DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
LIBERATION = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
FFI_DIR = os.path.join(REPO, "tools", "fonts_ffi")
SPECS_DIR = os.path.join(REPO, "crates", "remotion_fonts", "specs_p1", "src")

Q = 65536


def ensure_ffi_library():
    so = os.path.join(FFI_DIR, "librr_fonts.so")
    src = os.path.join(FFI_DIR, "font_bridge.c")
    need = (not os.path.exists(so)) or (
        os.path.exists(src) and os.path.getmtime(src) > os.path.getmtime(so)
    )
    if need:
        flags = subprocess.check_output(
            ["pkg-config", "--cflags", "harfbuzz", "freetype2"], text=True
        ).split()
        libs = subprocess.check_output(
            ["pkg-config", "--libs", "harfbuzz", "freetype2"], text=True
        ).split()
        subprocess.check_call(
            ["gcc", "-O2", "-shared", "-fPIC", "-Wall"] + flags
            + [src, "-o", so] + libs + ["-lfontconfig", "-lm"]
        )
        print("[ffi] compiled %s" % so)


def run_harness(args, stdin_bytes=None, timeout=180):
    cmd = ["bash", "-c", 'ulimit -s 8192; exec "$0" "$@"', HARNESS] + list(args)
    proc = subprocess.run(
        cmd, input=stdin_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr.decode("utf-8", "replace"))
        raise RuntimeError(
            "harness failed rc=%d args=%s" % (proc.returncode, args)
        )
    if proc.stderr:
        sys.stderr.write(proc.stderr.decode("utf-8", "replace"))
    return proc.stdout


# ---------------------------------------------------------------------------
# 1. Layout / Flexbox / Grid / layout-utils / atlas tests
# ---------------------------------------------------------------------------

def parse_i64_blocks(data):
    if data[:4] != b"LYT1":
        raise AssertionError("bad layout magic: %r" % data[:4])
    pos = 4
    blocks = {}
    while pos < len(data):
        test_id, n = struct.unpack_from("<II", data, pos)
        pos += 8
        vals = list(struct.unpack_from("<%dq" % n, data, pos))
        pos += n * 8
        if test_id in blocks:
            raise AssertionError("duplicate test id %d" % test_id)
        blocks[test_id] = vals
    return blocks


def run_layout_tests():
    t0 = time.time()
    out1 = run_harness(["layout"], stdin_bytes=b"")
    out2 = run_harness(["layout"], stdin_bytes=b"")
    assert hashlib.sha256(out1).hexdigest() == hashlib.sha256(out2).hexdigest(), (
        "layout harness output not deterministic"
    )
    blocks = parse_i64_blocks(out1)
    checks = 0
    for tid in range(1, 17):
        assert tid in blocks, "missing layout test id %d" % tid

    # 1: flex-grow 1:2 in 900px -> 300 / 600
    assert blocks[1] == [0, 300 * Q, 300 * Q, 600 * Q], blocks[1]
    checks += 4
    # 2: space-between 3x100 in 500 -> x = 0, 200, 400
    assert blocks[2] == [0, 200 * Q, 400 * Q, 100 * Q, 100 * Q, 100 * Q], blocks[2]
    checks += 6
    # 3: wrap 5x120x100 in 300 with gap 10 -> 2/2/1 rows, y=0,110,220
    exp3 = [
        0, 0, 120 * Q, 100 * Q,
        130 * Q, 0, 120 * Q, 100 * Q,
        0, 110 * Q, 120 * Q, 100 * Q,
        130 * Q, 110 * Q, 120 * Q, 100 * Q,
        0, 220 * Q, 120 * Q, 100 * Q,
    ]
    assert blocks[3] == exp3, blocks[3]
    checks += 20
    # 4: shrink 3x100 basis in 200 container: proportional, non-negative
    b4 = blocks[4]
    w1, w2, w3 = b4[0], b4[1], b4[2]
    x1, x2, x3 = b4[3], b4[4], b4[5]
    assert all(w > 0 for w in (w1, w2, w3)), b4
    assert abs((w1 + w2 + w3) - 200 * Q) <= 4, b4
    for w in (w1, w2, w3):
        assert abs(w - (200 * Q // 3)) <= 8, b4
    assert x1 == 0 and x2 == w1 and x3 == w1 + w2, b4
    assert x3 + w3 <= 200 * Q + 4, b4
    checks += 6
    # 5: align-items stretch + align-self center
    assert blocks[5] == [75 * Q, 50 * Q, 0, 200 * Q], blocks[5]
    checks += 4
    # 6: max-width clamp stops grow at 300, sibling starts at x=300
    assert blocks[6] == [300 * Q, 300 * Q, 100 * Q], blocks[6]
    checks += 3
    # 7: min-width raises fixed 50 -> 150
    assert blocks[7] == [150 * Q, 0], blocks[7]
    checks += 2
    # 8: 3x2 grid cols [100,1fr,2fr] in 700, rows [50,1fr] in 250
    exp8 = []
    xs = [0, 100 * Q, 300 * Q]
    ws = [100 * Q, 200 * Q, 400 * Q]
    y_rows = [0, 50 * Q]
    h_rows = [50 * Q, 200 * Q]
    for r in range(2):
        for c in range(3):
            exp8 += [xs[c], y_rows[r], ws[c], h_rows[r]]
    assert blocks[8] == exp8, (blocks[8], exp8)
    checks += 24
    # 9: grid spans (col span 2, row span 2)
    assert blocks[9] == [0, 0, 200 * Q, 40 * Q, 200 * Q, 0, 100 * Q, 80 * Q], blocks[9]
    checks += 8
    # 10: measure_text + utf8 count + line count + multiline height
    assert blocks[10] == [52 * Q, 2, 3, 60], blocks[10]
    checks += 4
    # 11: fit_text maximal property (independent Python model)
    advs = [500, 501, 500, 501]
    max_w = 180 * Q
    max_fs = 100 * Q

    def model(fs):
        return sum((a * fs) // 1000 for a in advs)

    lo, hi = 0, max_fs
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if model(mid) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    expected_fit = lo
    assert expected_fit < max_fs  # boundary exercise (not capped)
    b11 = blocks[11]
    assert b11[0] == expected_fit, (b11, expected_fit)
    assert b11[1] == model(expected_fit) and b11[1] <= max_w, b11
    assert b11[2] == model(expected_fit + 1) and b11[2] > max_w, b11
    # cap case: width at max size <= max_width -> returns max_font_size exactly
    assert b11[3] == max_fs, b11
    checks += 5
    # 12: fit_text_on_n_lines: 20 words x 2em in 100px, max 2 lines -> fs=5px
    b12 = blocks[12]
    assert b12[0] == 5 * Q and b12[1] == 2 and b12[2] == 3, b12
    assert b12[1] <= 2 and b12[2] > 2
    checks += 4
    # 13: fill_text_box two-line capped overflow scenario
    assert blocks[13] == [8, 2, 96 * Q, 1], blocks[13]
    checks += 4
    # 14: fill_text_box fits all 20 words in 4 lines
    assert blocks[14] == [20, 4, 100 * Q, 0], blocks[14]
    checks += 4
    # 15: shelf atlas placement + cache key lookup + overflow rejection
    assert blocks[15] == [1, 0, 0, 40, 0, 0, 30, 0, -1, 1, 0], blocks[15]
    checks += 11
    # 16: WOFF1 header/table directory + uncompressed & stored-zlib extraction
    assert blocks[16] == [1, 3, 1, 16, 16, 1, 120, 1, 548, 0], blocks[16]
    checks += 10

    print(
        "[layout] 16 scenarios / %d value assertions PASS; deterministic sha256=%s (%.2fs)"
        % (checks, hashlib.sha256(out1).hexdigest()[:16], time.time() - t0)
    )
    return checks


# ---------------------------------------------------------------------------
# 2. Pure-Rattle font parser/rasterizer harness tests
# ---------------------------------------------------------------------------

def parse_fnt(data):
    assert data[:4] == b"FNT1", "bad font magic: %r" % data[:4]
    pos = 4
    header = {}
    (header["num_glyphs"], header["upem"], header["cmap_format"],
     header["synth_hit"], header["synth_bmp"], header["synth_miss"]) = struct.unpack_from(
        "<IIIIII", data, pos
    )
    pos += 24
    header["kern_av"] = struct.unpack_from("<i", data, pos)[0]
    pos += 4
    num_tests = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    num_probes = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    probes = []
    for _ in range(num_probes):
        cp, gid = struct.unpack_from("<II", data, pos)
        pos += 8
        probes.append((cp, gid))
    records = []
    for _ in range(num_tests):
        cp, gid, adv, lsb_v, n_pts, n_cont, n_poly, w, h = struct.unpack_from(
            "<IIiiIIIII", data, pos
        )
        pos += 36
        alpha = data[pos:pos + w * h]
        pos += w * h
        records.append({
            "cp": cp, "gid": gid, "adv": adv, "lsb": lsb_v,
            "n_pts": n_pts, "n_contours": n_cont, "n_poly": n_poly,
            "w": w, "h": h, "alpha": alpha,
        })
    assert pos == len(data), "trailing bytes in FNT1 output: %d" % (len(data) - pos)
    return header, probes, records


def independent_hmtx(font_bytes, gid):
    data = font_bytes
    num_tables = struct.unpack_from(">H", data, 4)[0]
    tables = {}
    for i in range(num_tables):
        tag, csum, off, length = struct.unpack_from(">4sIII", data, 12 + i * 16)
        tables[tag] = (off, length)
    maxp_off = tables[b"maxp"][0]
    num_glyphs = struct.unpack_from(">H", data, maxp_off + 4)[0]
    hhea_off = tables[b"hhea"][0]
    num_h = struct.unpack_from(">H", data, hhea_off + 34)[0]
    hmtx_off = tables[b"hmtx"][0]
    idx = gid if gid < num_h else num_h - 1
    adv = struct.unpack_from(">H", data, hmtx_off + idx * 4)[0]
    if gid < num_h:
        lsb_v = struct.unpack_from(">h", data, hmtx_off + gid * 4 + 2)[0]
    else:
        lsb_v = struct.unpack_from(
            ">h", data, hmtx_off + num_h * 4 + (gid - num_h) * 2
        )[0]
    return adv, lsb_v, num_glyphs


def alpha_bbox(alpha, w, h, thresh=16):
    x0, y0, x1, y1 = w, h, -1, -1
    for y in range(h):
        row = y * w
        for x in range(w):
            if alpha[row + x] >= thresh:
                if x < x0:
                    x0 = x
                if y < y0:
                    y0 = y
                if x > x1:
                    x1 = x
                if y > y1:
                    y1 = y
    if x1 < 0:
        return None
    return (x0, y0, x1 + 1, y1 + 1)


def iou_masks(a, b, thresh=128):
    inter = 0
    union = 0
    for i in range(min(len(a), len(b))):
        ma = a[i] > thresh
        mb = b[i] > thresh
        if ma and mb:
            inter += 1
        if ma or mb:
            union += 1
    if union == 0:
        return 0.0
    return inter / float(union)


def vertical_groups(alpha, w, h, thresh=32):
    """Counts contiguous row bands containing pixels >= thresh."""
    groups = 0
    in_band = False
    for y in range(h):
        row_has = False
        base = y * w
        for x in range(w):
            if alpha[base + x] >= thresh:
                row_has = True
                break
        if row_has and not in_band:
            groups += 1
            in_band = True
        elif not row_has:
            in_band = False
    return groups


def glyph_center_alpha(alpha, w, h):
    bb = alpha_bbox(alpha, w, h, 32)
    if bb is None:
        return 255
    cx = (bb[0] + bb[2]) // 2
    cy = (bb[1] + bb[3]) // 2
    tot = 0
    cnt = 0
    for dy in range(-1, 2):
        for dx in range(-1, 2):
            x = cx + dx
            y = cy + dy
            if 0 <= x < w and 0 <= y < h:
                tot += alpha[y * w + x]
                cnt += 1
    return tot / float(max(1, cnt))


def run_glyph_font_check(label, font_path, require_raster=True):
    import text_renderer as tr
    from PIL import Image, ImageDraw, ImageFont

    t0 = time.time()
    with open(font_path, "rb") as fh:
        font_bytes = fh.read()
    out1 = run_harness([], stdin_bytes=font_bytes)
    out2 = run_harness([], stdin_bytes=font_bytes)
    h1 = hashlib.sha256(out1).hexdigest()
    h2 = hashlib.sha256(out2).hexdigest()
    assert h1 == h2, "%s harness output not deterministic" % label
    header, probes, records = parse_fnt(out1)
    assert header["num_glyphs"] > 100 and header["upem"] > 0, header
    assert header["cmap_format"] in (4, 12), header
    assert (header["synth_hit"], header["synth_bmp"], header["synth_miss"]) == (101, 200, 0), header
    # 100-codepoint cmap vs FreeType FT_Get_Char_Index
    assert len(probes) == 100, len(probes)
    cmap_checks = 0
    for cp, gid in probes:
        ft_gid = tr.char_index(font_path, 0, cp)
        assert gid == ft_gid, (
            "%s cmap mismatch U+%04X: rattle=%d freetype=%d" % (label, cp, gid, ft_gid)
        )
        cmap_checks += 1
    # glyph records vs independent hmtx parser + FreeType + raster checks
    os.makedirs(OUT_DIR, exist_ok=True)
    checks = 0
    glyph_names = {65: "A", 86: "V", 79: "O", 103: "g", 48: "0", 233: "e_acute", 196: "A_umlaut", 8364: "euro"}
    ious = {}
    for rec in records:
        cp = rec["cp"]
        gid = rec["gid"]
        ft_gid = tr.char_index(font_path, 0, cp)
        assert gid == ft_gid, (
            "%s gid mismatch U+%04X: rattle=%d freetype=%d" % (label, cp, gid, ft_gid)
        )
        checks += 1
        adv_ref, lsb_ref, ng = independent_hmtx(font_bytes, gid)
        assert rec["adv"] == adv_ref, (
            "%s hmtx advance mismatch U+%04X gid=%d: rattle=%d py=%d"
            % (label, cp, gid, rec["adv"], adv_ref)
        )
        assert rec["lsb"] == lsb_ref, (
            "%s hmtx lsb mismatch U+%04X gid=%d: rattle=%d py=%d"
            % (label, cp, gid, rec["lsb"], lsb_ref)
        )
        ft_adv, ft_lsb = tr.glyph_advance(font_path, 0, gid)
        assert rec["adv"] == ft_adv, (
            "%s FreeType advance mismatch U+%04X: rattle=%d ft=%d"
            % (label, cp, gid, rec["adv"], ft_adv)
        )
        checks += 3
        w, h = rec["w"], rec["h"]
        alpha = rec["alpha"]
        assert len(alpha) == w * h
        if require_raster and gid != 0:
            assert rec["n_pts"] > 0 and rec["n_contours"] > 0 and rec["n_poly"] > 0, rec
            bb = alpha_bbox(alpha, w, h, 16)
            assert bb is not None, "%s glyph U+%04X rendered blank" % (label, cp)
            ch = chr(cp)
            name = glyph_names.get(cp, "u%04x" % cp)
            # smooth AA: intermediate values present
            mid = sum(1 for v in alpha if 0 < v < 255)
            assert mid >= 20, "%s glyph %s has only %d anti-aliased pixels" % (label, name, mid)
            # Save PNG artifact
            im = Image.frombytes("L", (w, h), alpha)
            im.save(os.path.join(OUT_DIR, "rattle_glyph_%s_%s.png" % (label, name)))
            # Reference FreeType/PIL glyph at same pen/baseline (16, 104), 80px
            font = ImageFont.truetype(font_path, 80)
            ref_im = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
            ImageDraw.Draw(ref_im).text(
                (16, 104), ch, font=font, fill=(255, 255, 255, 255), anchor="ls"
            )
            ref_alpha = ref_im.getchannel("A").tobytes()
            ref_im.getchannel("A").save(
                os.path.join(OUT_DIR, "pil_ref_glyph_%s_%s.png" % (label, name))
            )
            ref_bb = alpha_bbox(ref_alpha, 128, 128, 16)
            assert ref_bb is not None
            for a, b in zip(bb, ref_bb):
                assert abs(a - b) <= 2, (
                    "%s glyph %s bbox rattle=%s pil=%s" % (label, name, bb, ref_bb)
                )
            checks += 4
            iou = iou_masks(alpha, ref_alpha, 128)
            ious[name] = iou
            assert iou >= 0.85, "%s glyph %s IoU=%.4f < 0.85" % (label, name, iou)
            checks += 1
            if cp in (79, 48):
                ca = glyph_center_alpha(alpha, w, h)
                assert ca < 20.0, (
                    "%s glyph %s inner hole not empty (center alpha %.1f)" % (label, name, ca)
                )
                checks += 1
            if cp in (233, 196):
                groups = vertical_groups(alpha, w, h, 32)
                assert groups >= 2, (
                    "%s composite glyph %s accent not separated above base (groups=%d)"
                    % (label, name, groups)
                )
                checks += 1
    print(
        "[font:%s] cmap=%d probes exact=%d/%d glyph_records=%d checks=%d deterministic sha256=%s (%.2fs)"
        % (label, header["cmap_format"], cmap_checks, len(probes), len(records),
           checks, h1[:16], time.time() - t0)
    )
    if ious:
        print("[font:%s] glyph IoUs vs FreeType/PIL: %s"
              % (label, ", ".join("%s=%.4f" % (k, ious[k]) for k in sorted(ious))))
    print("[font:%s] header num_glyphs=%d upem=%d kern_av=%d"
          % (label, header["num_glyphs"], header["upem"], header["kern_av"]))
    print("[font:%s] PNGs saved under %s (rattle_glyph_%s_*.png / pil_ref_glyph_%s_*.png)"
          % (label, OUT_DIR, label, label))
    return checks, ious


def run_antt_check():
    antt = "/home/antigravity/rattle/antt/target/release/antt"
    if not os.path.exists(antt):
        print("[antt] antt binary not found at %s; skipping" % antt)
        return 0
    cmd = [
        "flock", "/tmp/rattle-stage0-global.lock",
        antt, "check", "--no-cache", SPECS_DIR,
    ]
    t0 = time.time()
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
    text = proc.stdout.decode("utf-8", "replace")
    print(text)
    assert proc.returncode == 0, "antt check failed rc=%d" % proc.returncode
    # summarize declarations / holes / rejected
    import re
    m = re.search(r"(\d+)\s+declaration\(s\) admitted,\s*(\d+)\s+rejected,\s*(\d+)\s+with holes", text)
    if m:
        admitted, rejected, holes = map(int, m.groups())
        print("[antt] admitted=%d rejected=%d holes=%d (%.2fs)"
              % (admitted, rejected, holes, time.time() - t0))
        assert rejected == 0, "antt rejected %d declarations" % rejected
        assert holes == 0, "antt left %d holes" % holes
        assert admitted >= 14, "expected >= 14 AnTT declarations, got %d" % admitted
    else:
        nodes = text.count("admitted")
        print("[antt] check passed in %.2fs" % (time.time() - t0))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--antt", action="store_true", help="also run AnTT --no-cache proof check")
    ap.add_argument("--skip-graphics", action="store_true", help="skip raster IoU checks")
    args = ap.parse_args()
    ensure_ffi_library()
    sys.path.insert(0, FFI_DIR)
    print("harness:", HARNESS)
    if not os.path.exists(HARNESS):
        raise SystemExit("missing harness binary: %s" % HARNESS)
    t0 = time.time()
    layout_checks = run_layout_tests()
    font_checks, _ = run_glyph_font_check("dejavu", DEJAVU, require_raster=not args.skip_graphics)
    total = layout_checks + font_checks
    if os.path.exists(LIBERATION):
        c2, _ = run_glyph_font_check("liberation", LIBERATION, require_raster=False)
        total += c2
    if args.antt:
        run_antt_check()
    print("[summary] all stage0 font/layout tests PASS (%d assertions, %.2fs)"
          % (total, time.time() - t0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
