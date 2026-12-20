#!/usr/bin/env python3
"""Acceptance tests for the pure-Rattle lossless PNG/GIF harness (remotion_imgcodec).

Generates a rich PNG/GIF corpus with Python + Pillow + ffmpeg, runs the
stage0-compiled harness over stdin/stdout, and checks bit-exact PNG RGBA
output, GIF composited frames vs Pillow's rendered sequence, malformed-input
safety, and byte-for-byte determinism.
"""
import hashlib
import io
import os
import random
import struct
import subprocess
import sys
import zlib

from PIL import Image

BIN = os.environ.get("IMGCODEC_BIN", "/home/antigravity/remotion-rattle/build/p1/imgcodec_harness")
FIX = "/tmp/p1_imgcodec_fixtures"
os.makedirs(FIX, exist_ok=True)

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS " + name)
    else:
        FAIL += 1
        print("FAIL " + name + (" :: " + str(detail) if detail else ""))


def run_harness(mode, data, timeout=120):
    p = subprocess.run([BIN, mode], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


# ---------------------------------------------------------------------------
# PNG encoding helpers
# ---------------------------------------------------------------------------
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def png_chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def paeth(a, b, c):
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def filter_row(raw, prev, bpp, ft):
    n = len(raw)
    out = bytearray(n)
    for i in range(n):
        a = raw[i - bpp] if i >= bpp else 0
        b = prev[i] if prev is not None else 0
        c = prev[i - bpp] if (prev is not None and i >= bpp) else 0
        x = raw[i]
        if ft == 0:
            v = x
        elif ft == 1:
            v = (x - a) & 255
        elif ft == 2:
            v = (x - b) & 255
        elif ft == 3:
            v = (x - ((a + b) // 2)) & 255
        else:
            v = (x - paeth(a, b, c)) & 255
        out[i] = v
    return bytes([ft]) + bytes(out)


def channels_of(color):
    return {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]


def pack_row(values, depth):
    if depth == 8:
        return bytes(v & 255 for v in values)
    if depth == 16:
        return b"".join(struct.pack(">H", v & 0xFFFF) for v in values)
    acc = 0
    nbits = 0
    out = bytearray()
    mask = (1 << depth) - 1
    for v in values:
        acc = (acc << depth) | (v & mask)
        nbits += depth
        while nbits >= 8:
            nbits -= 8
            out.append((acc >> nbits) & 255)
    if nbits > 0:
        out.append((acc << (8 - nbits)) & 255)
    return bytes(out)


def rows_from_pixels(pixels, w, h, color, depth):
    """pixels: list of per-pixel tuples (r,g,b,a) or channel tuples for color."""
    rows = []
    for y in range(h):
        vals = []
        for x in range(w):
            px = pixels[y * w + x]
            if color == 6:
                vals.extend(px[:4])
            elif color == 2:
                vals.extend(px[:3])
            elif color == 0:
                vals.append(px[0])
            elif color == 4:
                vals.extend(px[:2])
            elif color == 3:
                vals.append(px[0])
        rows.append(pack_row(vals, depth))
    return rows


def build_png_raw(w, h, color, depth, raw_rows, palette=None, trns=None, filters=(0,), level=6, idat_split=None, interlace=0):
    bpp = max(1, (channels_of(color) * depth + 7) // 8)
    enc = bytearray()
    prev = None
    for y, row in enumerate(raw_rows):
        ft = filters[y % len(filters)]
        enc += filter_row(row, prev, bpp, ft)
        prev = row
    comp = zlib.compress(bytes(enc), level)
    ihdr = struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, interlace)
    out = PNG_SIG + png_chunk(b"IHDR", ihdr)
    if palette is not None:
        pb = bytearray()
        for rgb in palette:
            pb += bytes(rgb[:3])
        out += png_chunk(b"PLTE", bytes(pb))
    if trns is not None:
        out += png_chunk(b"tRNS", bytes(trns))
    chunks = [comp] if idat_split is None else [comp[i:i + idat_split] for i in range(0, len(comp), idat_split)]
    for c in chunks:
        out += png_chunk(b"IDAT", c)
    out += png_chunk(b"IEND", b"")
    return out


def build_png(w, h, color, depth, pixels, palette=None, trns=None, filters=(0,), level=6, idat_split=None):
    rows = rows_from_pixels(pixels, w, h, color, depth)
    return build_png_raw(w, h, color, depth, rows, palette, trns, filters, level, idat_split, 0)


def build_png_adam7(w, h, color, depth, pixels, palette=None, trns=None, filters=(0,), level=6):
    rows = rows_from_pixels(pixels, w, h, color, depth)
    ch = channels_of(color)
    bpp = max(1, (ch * depth + 7) // 8)
    starts = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
    enc = bytearray()
    for (x0, y0, dx, dy) in starts:
        pw = 0 if w <= x0 else (w - x0 + dx - 1) // dx
        ph = 0 if h <= y0 else (h - y0 + dy - 1) // dy
        if pw == 0 or ph == 0:
            continue
        prev = None
        for ry in range(ph):
            yy = y0 + ry * dy
            vals = []
            for cx in range(pw):
                xx = x0 + cx * dx
                if depth < 8:
                    px_bits = [pixels[yy * w + xx][0]]
                    vals.extend(px_bits)
                else:
                    px = pixels[yy * w + xx]
                    if color == 6:
                        vals.extend(px[:4])
                    elif color == 2:
                        vals.extend(px[:3])
                    elif color == 0:
                        vals.append(px[0])
                    elif color == 4:
                        vals.extend(px[:2])
                    elif color == 3:
                        vals.append(px[0])
            row = pack_row(vals, depth)
            ft = filters[ry % len(filters)]
            enc += filter_row(row, prev, bpp, ft)
            prev = row
    comp = zlib.compress(bytes(enc), level)
    ihdr = struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, 1)
    out = PNG_SIG + png_chunk(b"IHDR", ihdr)
    if palette is not None:
        pb = bytearray()
        for rgb in palette:
            pb += bytes(rgb[:3])
        out += png_chunk(b"PLTE", bytes(pb))
    if trns is not None:
        out += png_chunk(b"tRNS", bytes(trns))
    out += png_chunk(b"IDAT", comp)
    out += png_chunk(b"IEND", b"")
    return out


# ---------------------------------------------------------------------------
# PNG result parsing / checking
# ---------------------------------------------------------------------------
def parse_png_out(out):
    if len(out) < 16:
        return None
    magic = out[:4]
    a, b, c = struct.unpack("<III", out[4:16])
    if magic == b"PNGO":
        return ("ok", a, b, out[16:], c)
    if magic == b"PNGF":
        return ("fail", a, b, c)
    return ("unknown", magic)


def expected_rgba_for(w, h, color, depth, pixels, palette=None, trns=None):
    out = bytearray()
    if palette is not None:
        tr = list(trns) if trns is not None else []
    for (y, x) in [(y, x) for y in range(h) for x in range(w)]:
        px = pixels[y * w + x]
        if color == 6:
            if depth == 8:
                r, g, b, a = px[:4]
            else:
                r, g, b, a = [v >> 8 for v in px[:4]]
            out += bytes([r, g, b, a])
        elif color == 2:
            if depth == 8:
                r, g, b = px[:3]
            else:
                r, g, b = [v >> 8 for v in px[:3]]
            out += bytes([r, g, b, 255])
        elif color == 0:
            v = px[0]
            if depth == 16:
                g = v >> 8
            elif depth == 8:
                g = v
            else:
                g = (v * 255) // ((1 << depth) - 1)
            out += bytes([g, g, g, 255])
        elif color == 4:
            if depth == 8:
                g, a = px[:2]
            else:
                g, a = [v >> 8 for v in px[:2]]
            out += bytes([g, g, g, a])
        elif color == 3:
            idx = px[0]
            r, g, b = palette[idx][:3]
            a = tr[idx] if idx < len(tr) else 255
            out += bytes([r, g, b, a])
    return bytes(out)


def pil_rgba(data):
    im = Image.open(io.BytesIO(data))
    im.load()
    return im.convert("RGBA").tobytes(), im.size


def test_png_case(name, data, w, h, expected_rgba, compare_pil=True):
    rc, out, err = run_harness("png", data)
    parsed = parse_png_out(out)
    if parsed is None or parsed[0] != "ok":
        check(name, False, f"decode failed rc={rc} parsed={parsed} err={err[:100]}")
        return
    _, gw, gh, pix, _zero = parsed
    ok_dims = (gw == w and gh == h)
    ok_len = len(pix) == w * h * 4
    exact = ok_dims and ok_len and pix == expected_rgba
    detail = ""
    if not exact and ok_dims and ok_len:
        ndiff = sum(1 for a, b in zip(pix, expected_rgba) if a != b)
        first = next((i for i, (a, b) in enumerate(zip(pix, expected_rgba)) if a != b), -1)
        detail = f"diff_bytes={ndiff} first={first} got={pix[first:first+4].hex() if first>=0 else ''} exp={expected_rgba[first:first+4].hex() if first>=0 else ''}"
    elif not ok_dims:
        detail = f"dims got={gw}x{gh} exp={w}x{h}"
    elif not ok_len:
        detail = f"len got={len(pix)} exp={w*h*4}"
    if compare_pil:
        try:
            pil_bytes, pil_size = pil_rgba(data)
            if pil_size == (w, h) and len(pil_bytes) == w * h * 4 and pil_bytes != expected_rgba:
                # our own expected disagrees with Pillow: report
                exact = False
                detail += " | Pillow differs from expected_rgba"
        except Exception as e:
            detail += f" | pil error {e}"
    check(name, exact, detail)


# ---------------------------------------------------------------------------
# GIF encoding helpers (manual LZW encoder for exact control)
# ---------------------------------------------------------------------------
def lzw_encode(indices, min_code):
    clear = 1 << min_code
    end = clear + 1
    code_size = min_code + 1
    next_code = end + 1
    table = {bytes([i]): i for i in range(clear)}
    out = bytearray()
    state = {"bits": 0, "nbits": 0}

    def emit(code):
        state["bits"] |= code << state["nbits"]
        state["nbits"] += code_size
        while state["nbits"] >= 8:
            out.append(state["bits"] & 255)
            state["bits"] >>= 8
            state["nbits"] -= 8

    emit(clear)
    w = b""
    for k in indices:
        kb = bytes([k])
        wk = w + kb
        if wk in table:
            w = wk
        else:
            emit(table[w])
            if next_code < 4096:
                table[wk] = next_code
                next_code += 1
                if next_code > (1 << code_size) and code_size < 12:
                    code_size += 1
            else:
                emit(clear)
                table = {bytes([i]): i for i in range(clear)}
                next_code = end + 1
                code_size = min_code + 1
            w = kb
    if w:
        emit(table[w])
    emit(end)
    if state["nbits"] > 0:
        out.append(state["bits"] & 255)
    return bytes(out)


def pal_table_size_bits(n):
    sb = 0
    while (1 << (sb + 1)) < n:
        sb += 1
    return sb


def gif_palette_bytes(pal, total):
    out = bytearray()
    for i in range(total):
        rgb = pal[i] if i < len(pal) else (0, 0, 0)
        out += bytes(rgb[:3])
    return bytes(out)


def build_gif(w, h, frames, gct=None, bg=0, version=b"GIF89a", loop=None):
    out = bytearray(version)
    out += struct.pack("<HH", w, h)
    if gct is not None:
        sb = pal_table_size_bits(len(gct))
        total = 1 << (sb + 1)
        packed = 0x80 | (sb & 7) | ((sb & 7) << 4)
        out += bytes([packed, bg, 0])
        out += gif_palette_bytes(gct, total)
    else:
        out += bytes([0, bg, 0])
    if loop is not None:
        out += bytes([0x21, 0xFF, 0x0B]) + b"NETSCAPE2.0" + bytes([0x03, 0x01]) + struct.pack("<H", loop) + bytes([0])
    for f in frames:
        delay = f.get("delay", 0)
        disp = f.get("disposal", 0)
        transp = f.get("transparent", -1)
        if version == b"GIF89a" and (delay or disp or transp >= 0):
            p = ((disp & 7) << 2) | (1 if transp >= 0 else 0)
            out += bytes([0x21, 0xF9, 0x04, p, delay & 255, (delay >> 8) & 255, (transp & 255) if transp >= 0 else 0, 0])
        fw, fh = f["w"], f["h"]
        left, top = f.get("left", 0), f.get("top", 0)
        pixels = list(f["pixels"])
        local = f.get("palette")
        ipacked = 0
        total = 0
        if local is not None:
            sb = pal_table_size_bits(len(local))
            total = 1 << (sb + 1)
            ipacked |= 0x80 | (sb & 7)
        if f.get("interlace", False):
            ipacked |= 0x40
        out += bytes([0x2C]) + struct.pack("<HHHH", left, top, fw, fh) + bytes([ipacked])
        if local is not None:
            out += gif_palette_bytes(local, total)
        if f.get("interlace", False):
            order = []
            for (y0, dy) in [(0, 8), (4, 8), (2, 4), (1, 2)]:
                for y in range(y0, fh, dy):
                    order.extend(pixels[y * fw:(y + 1) * fw])
            enc_pixels = order
        else:
            enc_pixels = pixels
        min_code = f.get("min_code")
        if min_code is None:
            mx = max(enc_pixels) if enc_pixels else 0
            min_code = max(2, mx.bit_length())
        out.append(min_code)
        comp = lzw_encode(enc_pixels, min_code)
        bs = f.get("block_size", 255)
        for i in range(0, len(comp), bs):
            blk = comp[i:i + bs]
            out.append(len(blk))
            out += blk
        out.append(0)
    out.append(0x3B)
    return bytes(out)


def parse_gif_out(out):
    if len(out) < 16:
        return None
    magic = out[:4]
    if magic == b"GIF0":
        w, h, n = struct.unpack("<III", out[4:16])
        pos = 16
        frames = []
        for i in range(n):
            if pos + 8 > len(out):
                return ("truncated",)
            delay, disp = struct.unpack("<II", out[pos:pos + 8])
            pos += 8
            sz = w * h * 4
            if pos + sz > len(out):
                return ("truncated",)
            frames.append((delay, disp, out[pos:pos + sz]))
            pos += sz
        if pos != len(out):
            return ("trailing", len(out) - pos)
        return ("ok", w, h, frames)
    if magic == b"GIFF":
        return ("fail", struct.unpack("<III", out[4:16]))
    return ("unknown", magic)


def pillow_gif_frames(data):
    im = Image.open(io.BytesIO(data))
    n = getattr(im, "n_frames", 1)
    frames = []
    for i in range(n):
        im.seek(i)
        rgba = im.convert("RGBA")
        dur = im.info.get("duration", 0)
        frames.append((dur, rgba.size, rgba.tobytes()))
    return n, frames


def rgba_diff_stats(a, b, w, h):
    alpha_bad = 0
    opaque_bad = 0
    exact = 0
    total = w * h
    sumdiff = 0
    for p in range(total):
        i = p * 4
        aa = a[i + 3]
        ba = b[i + 3]
        if aa != ba:
            alpha_bad += 1
            sumdiff += abs(aa - ba)
        if aa == 0 and ba == 0:
            exact += 1
        elif aa == ba and a[i] == b[i] and a[i + 1] == b[i + 1] and a[i + 2] == b[i + 2]:
            exact += 1
        else:
            opaque_bad += 1
            sumdiff += abs(a[i] - b[i]) + abs(a[i + 1] - b[i + 1]) + abs(a[i + 2] - b[i + 2])
    return alpha_bad, opaque_bad, exact, sumdiff / max(1, total)


def test_gif_case(name, data, allow_opaque_mismatch=False):
    rc, out, err = run_harness("gif", data)
    parsed = parse_gif_out(out)
    if parsed is None or parsed[0] != "ok":
        check(name, False, f"decode failed rc={rc} parsed={parsed} err={err[:120]}")
        return
    _, gw, gh, frames = parsed
    try:
        pn, pf = pillow_gif_frames(data)
    except Exception as e:
        check(name, False, f"pillow could not read reference: {e}")
        return
    ok_n = len(frames) == pn
    ok_dims = all(sz == (gw, gh) for _, sz, _ in pf) and pn > 0
    if not ok_n:
        check(name, False, f"frame count got={len(frames)} pil={pn}")
        return
    if not ok_dims:
        check(name, False, f"dims got={gw}x{gh} pil={pf[0][1] if pf else None}")
        return
    worst_alpha = 0
    worst_opaque = 0
    worst_mean = 0.0
    min_exact_frac = 1.0
    delays_ok = True
    delay_detail = []
    total_cs = 0
    for i, ((delay_cs, disp, pix), (pdur, psz, ppix)) in enumerate(zip(frames, pf)):
        total_cs += delay_cs
        ab, ob, ex, mean = rgba_diff_stats(pix, ppix, gw, gh)
        frac = ex / max(1, gw * gh)
        if ab > worst_alpha:
            worst_alpha = ab
        if ob > worst_opaque:
            worst_opaque = ob
        if mean > worst_mean:
            worst_mean = mean
        if frac < min_exact_frac:
            min_exact_frac = frac
        if pdur and delay_cs * 10 != pdur:
            delays_ok = False
            delay_detail.append((i, delay_cs * 10, pdur))
    # Allow transparent-RGB differences exact-count but require 99% exact and no alpha mismatch.
    ok = (worst_alpha == 0 and min_exact_frac >= 0.99 and worst_mean < 2.0)
    if allow_opaque_mismatch:
        ok = worst_alpha == 0
    check(name + "_frames", ok, f"alpha_bad={worst_alpha} opaque_bad={worst_opaque} min_exact={min_exact_frac:.4f} mean={worst_mean:.3f}")
    check(name + "_delays", delays_ok, f"mismatch={delay_detail} total_cs={total_cs}")


# ---------------------------------------------------------------------------
# Corpus construction
# ---------------------------------------------------------------------------
def rng_bytes(n, seed):
    r = random.Random(seed)
    return bytes(r.getrandbits(8) for _ in range(n))


def make_rgba(w, h, seed):
    b = rng_bytes(w * h * 4, seed)
    return [(b[i * 4], b[i * 4 + 1], b[i * 4 + 2], b[i * 4 + 3]) for i in range(w * h)]


def make_grad_rgba(w, h):
    px = []
    for y in range(h):
        for x in range(w):
            px.append(((x * 9 + y * 3) & 255, (y * 11 + x * 2) & 255, ((x ^ y) * 7) & 255, 255 if (x + y) % 5 else 128))
    return px


def make_repetitive_rgba(w, h):
    px = []
    for y in range(h):
        for x in range(w):
            if (x // 8 + y // 8) % 2 == 0:
                px.append((10, 20, 30, 255))
            else:
                px.append((250, 240, 230, 200))
    return px


def main():
    print("BIN =", BIN, "exists:", os.path.exists(BIN))

    # ---- 0. CRC / Adler known vectors ----
    rc, out, err = run_harness("crc", b"123456789")
    ok = rc == 0 and len(out) == 8
    if ok:
        crc, adler = struct.unpack("<II", out)
        ok = crc == 0xCBF43926 and adler == zlib.adler32(b"123456789") & 0xFFFFFFFF
        check("crc_adler_known_vector", ok, f"crc={crc:08x} adler={adler:08x}")
    else:
        check("crc_adler_known_vector", False, f"rc={rc} len={len(out)}")
    rnd = rng_bytes(5000, 99)
    rc, out, err = run_harness("crc", rnd)
    if rc == 0 and len(out) == 8:
        crc, adler = struct.unpack("<II", out)
        check("crc_adler_random", crc == zlib.crc32(rnd) & 0xFFFFFFFF and adler == zlib.adler32(rnd) & 0xFFFFFFFF,
              f"crc={crc:08x}/{zlib.crc32(rnd)&0xffffffff:08x} adler={adler:08x}/{zlib.adler32(rnd)&0xffffffff:08x}")
    else:
        check("crc_adler_random", False, f"rc={rc}")

    # ---- 1. PNG filters x zlib levels ----
    w, h = 48, 32
    px = make_grad_rgba(w, h)
    exp = expected_rgba_for(w, h, 6, 8, px)
    for ft in range(5):
        data = build_png(w, h, 6, 8, px, filters=(ft,), level=6)
        open(os.path.join(FIX, f"filter{ft}.png"), "wb").write(data)
        test_png_case(f"png_filter{ft}", data, w, h, exp)
    cyc = (0, 1, 2, 3, 4, 3, 2, 1)
    for lvl in (0, 1, 6, 9):
        data = build_png(w, h, 6, 8, px, filters=cyc, level=lvl)
        test_png_case(f"png_filters_cycle_level{lvl}", data, w, h, exp)

    # ---- 2. Noise (stored/fixed/dynamic) & repetitive runs ----
    wn, hn = 64, 48
    pxn = make_rgba(wn, hn, 1234)
    expn = expected_rgba_for(wn, hn, 6, 8, pxn)
    for lvl in (0, 1, 6, 9):
        data = build_png(wn, hn, 6, 8, pxn, filters=cyc, level=lvl)
        test_png_case(f"png_noise_level{lvl}", data, wn, hn, expn)
    wr, hr = 96, 64
    pxr = make_repetitive_rgba(wr, hr)
    expr = expected_rgba_for(wr, hr, 6, 8, pxr)
    for lvl in (0, 1, 6, 9):
        data = build_png(wr, hr, 6, 8, pxr, filters=(1, 4, 0, 2, 3), level=lvl)
        test_png_case(f"png_repetitive_level{lvl}", data, wr, hr, expr)

    # multi-IDAT split
    data = build_png(wn, hn, 6, 8, pxn, filters=cyc, level=6, idat_split=13)
    test_png_case("png_multi_idat_chunks", data, wn, hn, expn)

    # ---- 3. Color types & bit depths ----
    wc, hc = 40, 28
    rgba = make_grad_rgba(wc, hc)
    rgb_px = [(r, g, b) for (r, g, b, a) in rgba]
    gray_px = [(r,) for (r, g, b, a) in rgba]
    ga_px = [(r, a) for (r, g, b, a) in rgba]
    for color, depth, pixs, label in [
        (2, 8, rgb_px, "rgb8"),
        (0, 8, gray_px, "gray8"),
        (4, 8, ga_px, "ga8"),
    ]:
        data = build_png(wc, hc, color, depth, pixs, filters=cyc, level=6)
        exp = expected_rgba_for(wc, hc, color, depth, pixs)
        test_png_case(f"png_{label}", data, wc, hc, exp)
    # low-depth grayscale
    for depth in (1, 2, 4):
        wl, hl = 29, 17
        mx = (1 << depth) - 1
        gpx = [(((x // 3 + y) % (mx + 1)),) for y in range(hl) for x in range(wl)]
        data = build_png(wl, hl, 0, depth, gpx, filters=cyc, level=6)
        exp = expected_rgba_for(wl, hl, 0, depth, gpx)
        test_png_case(f"png_gray{depth}", data, wl, hl, exp)
    # 16-bit color types
    for color, depth, label in [(6, 16, "rgba16"), (2, 16, "rgb16"), (0, 16, "gray16"), (4, 16, "ga16")]:
        w16, h16 = 23, 19
        px16 = []
        r = random.Random(700 + color)
        for i in range(w16 * h16):
            if color == 6:
                px16.append(tuple(r.randrange(65536) for _ in range(4)))
            elif color == 2:
                px16.append(tuple(r.randrange(65536) for _ in range(3)))
            elif color == 0:
                px16.append((r.randrange(65536),))
            else:
                px16.append(tuple(r.randrange(65536) for _ in range(2)))
        data = build_png(w16, h16, color, depth, px16, filters=cyc, level=6)
        exp = expected_rgba_for(w16, h16, color, depth, px16)
        test_png_case(f"png_{label}", data, w16, h16, exp, compare_pil=False)

    # ---- 4. Palette images + tRNS ----
    pal = [(i * 17 & 255, i * 29 & 255, i * 43 & 255) for i in range(16)]
    trns = [0, 128, 255, 64, 255, 255, 200, 255, 255, 255, 255, 10, 255, 255, 255, 255]
    for depth in (1, 2, 4, 8):
        wp, hp = 33, 21
        nidx = min(1 << depth, len(pal))
        ppx = [(((x + 3 * y) % nidx),) for y in range(hp) for x in range(wp)]
        use_pal = pal[:nidx] if depth >= 4 else pal[:nidx]
        use_trns = trns[:nidx]
        data = build_png(wp, hp, 3, depth, ppx, palette=use_pal, trns=use_trns, filters=cyc, level=6)
        exp = expected_rgba_for(wp, hp, 3, depth, ppx, palette=use_pal, trns=use_trns)
        test_png_case(f"png_palette{depth}_trns", data, wp, hp, exp)
    # partial tRNS (shorter than palette) and no tRNS
    ppx = [((x * 3 + y) % 16,) for y in range(17) for x in range(23)]
    for label, tr in [("partial_trns", trns[:3]), ("no_trns", None)]:
        data = build_png(23, 17, 3, 8, ppx, palette=pal, trns=tr, filters=cyc, level=6)
        exp = expected_rgba_for(23, 17, 3, 8, ppx, palette=pal, trns=tr)
        test_png_case(f"png_palette8_{label}", data, 23, 17, exp)

    # ---- 5. Larger image & runtime ----
    wl, hl = 192, 144
    pxl = make_rgba(wl, hl, 555)
    expl = expected_rgba_for(wl, hl, 6, 8, pxl)
    data = build_png(wl, hl, 6, 8, pxl, filters=(0, 1, 2, 3, 4), level=6)
    test_png_case("png_large_192x144_noise", data, wl, hl, expl)

    # ---- 6. Adam7 interlaced ----
    wa, ha = 37, 29
    pxa = make_grad_rgba(wa, ha)
    expa = expected_rgba_for(wa, ha, 6, 8, pxa)
    data = build_png_adam7(wa, ha, 6, 8, pxa, filters=cyc, level=6)
    test_png_case("png_adam7_rgba8", data, wa, ha, expa)
    pxb = [(r, g, b) for (r, g, b, a) in make_grad_rgba(33, 25)]
    expb = expected_rgba_for(33, 25, 2, 8, pxb)
    data = build_png_adam7(33, 25, 2, 8, pxb, filters=(4, 1, 3), level=6)
    test_png_case("png_adam7_rgb8", data, 33, 25, expb)
    ppa = [((x * 5 + y * 7) % 16,) for y in range(23) for x in range(29)]
    expc = expected_rgba_for(29, 23, 3, 8, ppa, palette=pal, trns=trns)
    data = build_png_adam7(29, 23, 3, 8, ppa, palette=pal, trns=trns, filters=(0, 2, 4), level=6)
    test_png_case("png_adam7_palette8", data, 29, 23, expc)
    # Adam7 palette4
    pp4 = [((x + y) % 16,) for y in range(19) for x in range(17)]
    expd = expected_rgba_for(17, 19, 3, 4, pp4, palette=pal, trns=trns)
    data = build_png_adam7(17, 19, 3, 4, pp4, palette=pal, trns=trns, filters=(1, 3), level=6)
    test_png_case("png_adam7_palette4", data, 17, 19, expd)

    # ---- 7. Malformed PNG (clean failure, no crash) ----
    good = build_png(wn, hn, 6, 8, pxn, filters=cyc, level=6)
    try:
        bad_crc = bytearray(good)
        # flip a byte inside first IDAT payload
        idx = good.find(b"IDAT") + 6
        bad_crc[idx] ^= 0x5A
        rc, out, err = run_harness("png", bytes(bad_crc))
        check("png_bad_idat_crc_fails", rc >= 0 and parse_png_out(out) and parse_png_out(out)[0] == "fail", f"rc={rc} out={out[:16]}")
        rc, out, err = run_harness("png", good[: len(good) // 2])
        check("png_truncated_fails", rc >= 0 and parse_png_out(out) and parse_png_out(out)[0] == "fail", f"rc={rc}")
        rc, out, err = run_harness("png", b"not a png at all")
        check("png_bad_signature_fails", rc >= 0 and parse_png_out(out) and parse_png_out(out)[0] == "fail", f"rc={rc}")
        # corrupt zlib payload with valid CRC -> adler/deflate failure
        comp = bytearray(zlib.compress(b"\x00" + bytes(wn * 4) * hn, 6))
        comp[-1] ^= 0xFF
        ihdr = struct.pack(">IIBBBBB", wn, hn, 8, 6, 0, 0, 0)
        bad_z = PNG_SIG + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", bytes(comp)) + png_chunk(b"IEND", b"")
        rc, out, err = run_harness("png", bad_z)
        check("png_bad_adler_fails", rc >= 0 and parse_png_out(out) and parse_png_out(out)[0] == "fail", f"rc={rc}")
        # short output buffer -> raw output too large for inflate tmp? construct huge IHDR dims with tiny data
        ihdr_big = struct.pack(">IIBBBBB", 1024, 1024, 8, 6, 0, 0, 0)
        big = PNG_SIG + png_chunk(b"IHDR", ihdr_big) + png_chunk(b"IDAT", zlib.compress(b"\x00")) + png_chunk(b"IEND", b"")
        rc, out, err = run_harness("png", big, timeout=60)
        check("png_mismatched_size_fails", rc >= 0 and parse_png_out(out) and parse_png_out(out)[0] == "fail", f"rc={rc}")
    except Exception as e:
        check("png_malformed_exception", False, repr(e))

    # ---- 8. PNG determinism ----
    rc1, o1, _ = run_harness("png", good)
    rc2, o2, _ = run_harness("png", good)
    check("png_deterministic", rc1 == 0 and rc2 == 0 and hashlib.sha256(o1).hexdigest() == hashlib.sha256(o2).hexdigest())

    # ---- 9. GIF manual corpus ----
    G = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255), (128, 128, 128), (255, 255, 255)]
    gw, gh = 16, 12

    def solid(w, h, idx):
        return [idx] * (w * h)

    # 9a: delay metadata & simple full frames
    data = build_gif(gw, gh, [
        {"w": gw, "h": gh, "pixels": solid(gw, gh, 0), "delay": 5, "disposal": 0},
        {"w": gw, "h": gh, "pixels": solid(gw, gh, 1), "delay": 12, "disposal": 0},
        {"w": gw, "h": gh, "pixels": solid(gw, gh, 2), "delay": 20, "disposal": 0},
    ], gct=G, loop=0)
    open(os.path.join(FIX, "basic.gif"), "wb").write(data)
    test_gif_case("gif_basic_delays", data)

    # 9b: checker pattern with multiple colors and interlace
    pattern = [((x // 2 + y // 3) % 6) for y in range(gh) for x in range(gw)]
    data = build_gif(gw, gh, [{"w": gw, "h": gh, "pixels": pattern, "delay": 10}], gct=G)
    test_gif_case("gif_pattern", data)
    data = build_gif(gw, gh, [{"w": gw, "h": gh, "pixels": pattern, "delay": 10, "interlace": True}], gct=G)
    open(os.path.join(FIX, "interlaced.gif"), "wb").write(data)
    test_gif_case("gif_interlaced", data)

    # 9c: local palette override
    local_pal = [(10, 20, 30), (200, 100, 50), (7, 250, 13), (99, 99, 99)]
    data = build_gif(gw, gh, [
        {"w": gw, "h": gh, "pixels": solid(gw, gh, 0), "delay": 10},
        {"w": gw, "h": gh, "pixels": solid(gw, gh, 2), "delay": 10, "palette": local_pal},
    ], gct=G)
    test_gif_case("gif_local_palette", data)

    # 9d: transparency + disposal 2 (full and partial frames)
    for transp in (0, -1):
        frames = [
            {"w": 8, "h": 6, "pixels": solid(8, 6, 2), "delay": 10, "disposal": 2, "transparent": transp},
            {"w": 4, "h": 4, "left": 2, "top": 1, "pixels": solid(4, 4, 3), "delay": 10, "disposal": 2, "transparent": transp},
            {"w": 3, "h": 3, "left": 6, "top": 4, "pixels": solid(3, 3, 0), "delay": 10, "disposal": 0, "transparent": transp},
        ]
        data = build_gif(gw, gh, frames, gct=G, bg=0)
        test_gif_case(f"gif_disposal2_transp{transp}", data)

    # 9e: disposal 3 restore-previous, 3-frame pattern
    frames = [
        {"w": gw, "h": gh, "pixels": [i % 8 for i in range(gw * gh)], "delay": 10, "disposal": 1},
        {"w": 6, "h": 5, "left": 3, "top": 2, "pixels": solid(6, 5, 1), "delay": 10, "disposal": 3},
        {"w": 4, "h": 4, "left": 1, "top": 1, "pixels": solid(4, 4, 3), "delay": 10, "disposal": 2},
    ]
    data = build_gif(gw, gh, frames, gct=G)
    open(os.path.join(FIX, "disposal3.gif"), "wb").write(data)
    test_gif_case("gif_disposal3_restore", data)

    # 9f: min code sizes 2..8 and multiple sub-blocks
    for mcs in range(2, 9):
        ncol = min(1 << mcs, 256)
        pal = [((i * 37) & 255, (i * 71) & 255, (i * 113) & 255) for i in range(ncol)]
        ww, hh = 21, 17
        pxs = [((x * 7 + y * 5) % ncol) for y in range(hh) for x in range(ww)]
        data = build_gif(ww, hh, [{"w": ww, "h": hh, "pixels": pxs, "delay": 8, "min_code": mcs, "block_size": 7}], gct=pal)
        test_gif_case(f"gif_lzw_min{mcs}", data)

    # 9g: larger multi-frame with transparency and disposal 2
    ww, hh = 64, 48
    f1 = [((x // 4 + y // 4) % 8) for y in range(hh) for x in range(ww)]
    f2 = [(((x + 3) // 5) % 8) for y in range(24) for x in range(32)]
    data = build_gif(ww, hh, [
        {"w": ww, "h": hh, "pixels": f1, "delay": 4, "disposal": 1, "transparent": 7},
        {"w": 32, "h": 24, "left": 8, "top": 6, "pixels": f2, "delay": 6, "disposal": 2, "transparent": 7},
        {"w": ww, "h": hh, "pixels": list(reversed(f1)), "delay": 15, "disposal": 0, "transparent": 7},
    ], gct=G, bg=0)
    test_gif_case("gif_multi_64x48", data)

    # 9h: GIF87a without GCE
    data = build_gif(gw, gh, [{"w": gw, "h": gh, "pixels": pattern}], gct=G, version=b"GIF87a")
    test_gif_case("gif87a_no_gce", data)

    # ---- 10. Pillow-saved animated GIF ----
    try:
        frames_pil = []
        colors = [(220, 30, 40), (30, 160, 60), (40, 60, 220), (230, 200, 40)]
        for i, c in enumerate(colors):
            im = Image.new("P", (40, 30), 0)
            pal = [0, 0, 0] * 256
            pal[0:3] = list(c)
            im.putpalette(pal)
            frames_pil.append(im)
        buf = io.BytesIO()
        frames_pil[0].save(buf, format="GIF", save_all=True, append_images=frames_pil[1:],
                           duration=[50, 120, 200, 80], loop=0, disposal=1, optimize=False)
        data = buf.getvalue()
        open(os.path.join(FIX, "pillow_anim.gif"), "wb").write(data)
        test_gif_case("gif_pillow_anim", data)
    except Exception as e:
        check("gif_pillow_anim", False, repr(e))

    # ---- 11. ffmpeg-generated GIF ----
    try:
        outgif = os.path.join(FIX, "ffmpeg_test.gif")
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=80x60:rate=4:duration=1",
               "-vf", "split[a][b];[a]palettegen=max_colors=16[p];[b][p]paletteuse=dither=none", outgif]
        subprocess.run(cmd, timeout=60, check=True)
        data = open(outgif, "rb").read()
        test_gif_case("gif_ffmpeg_testsrc", data)
    except Exception as e:
        check("gif_ffmpeg_testsrc", False, repr(e))

    # ---- 12. Malformed GIF ----
    try:
        good_gif = build_gif(gw, gh, [{"w": gw, "h": gh, "pixels": pattern, "delay": 10}], gct=G)
        for label, bad in [
            ("bad_magic", b"NOTGIF" + good_gif[6:]),
            ("trunc_header", good_gif[:8]),
            ("trunc_frame", good_gif[: len(good_gif) // 2]),
            ("random", rng_bytes(400, 321)),
        ]:
            rc, out, err = run_harness("gif", bad, timeout=30)
            parsed = parse_gif_out(out)
            check(f"gif_malformed_{label}", rc >= 0 and parsed is not None and parsed[0] == "fail", f"rc={rc} parsed={parsed}")
    except Exception as e:
        check("gif_malformed_exception", False, repr(e))

    # ---- 13. GIF determinism ----
    gd = build_gif(gw, gh, [{"w": gw, "h": gh, "pixels": pattern, "delay": 10, "interlace": True}], gct=G)
    rc1, o1, _ = run_harness("gif", gd)
    rc2, o2, _ = run_harness("gif", gd)
    check("gif_deterministic", rc1 == 0 and rc2 == 0 and hashlib.sha256(o1).hexdigest() == hashlib.sha256(o2).hexdigest())

    # ---- 14. ulimit stack check (run one PNG & one GIF under 8 MiB stack) ----
    try:
        png_small = build_png(20, 16, 6, 8, make_rgba(20, 16, 7), filters=(4,))
        hexdata = png_small.hex()
        r = subprocess.run(["bash", "-c", f"ulimit -s 8192; python3 -c 'import sys; sys.stdout.buffer.write(bytes.fromhex(\"{hexdata}\"))' | {BIN} png > /tmp/p1_imgcodec_ulimit.bin"],
                           capture_output=True, timeout=60)
        ok = r.returncode == 0 and open("/tmp/p1_imgcodec_ulimit.bin", "rb").read(4) == b"PNGO"
        check("stack_limit_8192k", ok, f"rc={r.returncode}")
    except Exception as e:
        check("stack_limit_8192k", False, repr(e))

    print(f"\nSUMMARY: {PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
