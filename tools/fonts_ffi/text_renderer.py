"""Python wrapper around librr_fonts.so (HarfBuzz + FreeType + Fontconfig).

Provides:
- shape_text(...) / shape_text_detailed(...) -> glyph ids, advances, offsets
- render_text_bytes(...) / render_text_image(...) -> straight RGBA8 rendering
- font_info(...) / font_metrics(...) / char_index(...) / glyph_advance(...)
- find_font_for_char(...) -> Fontconfig-backed per-codepoint fallback

Format support note: the C FFI bridge opens faces with FreeType's
`FT_New_Face`, so it accepts SFNT/TrueType/CFF, TrueType collections (`.ttc`
with `ttc_index`), and WOFF/WOFF2 fonts when the system FreeType was built with
WOFF2 (brotli) support. The pure-Rattle parser in `crates/remotion_fonts`
directly parses SFNT/TrueType/TTC (`glyf`) tables and has a WOFF1 header/table
directory parser limited to uncompressed + stored-block zlib tables; full
deflate/brotli decompression is delegated to FreeType host-side.

Output is **straight (non-premultiplied) RGBA8** for all glyphs, including color
emoji bitmaps (Pillow's `embedded_color=True` reference stores them
premultiplied, so the SSIM golden test unpremultiplies the Pillow emoji
reference before comparing).
"""

import ctypes
import math
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
LIB_PATH = os.path.join(HERE, "librr_fonts.so")

DEJAVU_SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
NOTO_CJK_TTC = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
NOTO_ARABIC = "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf"
NOTO_EMOJI = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"

_LIB = None


def _c_type_array(ctype, n):
    return (ctype * max(1, n))()


def lib():
    """Loads librr_fonts.so and configures ctypes signatures."""
    global _LIB
    if _LIB is not None:
        return _LIB
    if not os.path.exists(LIB_PATH):
        raise RuntimeError("missing shared library: %s (compile with run_fonts_layout_tests.py)" % LIB_PATH)
    L = ctypes.CDLL(LIB_PATH)
    c = ctypes

    shp_args = [
        c.c_char_p, c.c_int, c.c_double, c.c_int, c.c_uint32,
        c.c_char_p, c.c_size_t,
        c.POINTER(c.c_uint32), c.POINTER(c.c_double), c.POINTER(c.c_double),
        c.POINTER(c.c_double), c.POINTER(c.c_double),
    ]
    L.rr_shape_text.argtypes = shp_args + [c.c_size_t, c.POINTER(c.c_size_t)]
    L.rr_shape_text.restype = c.c_int
    L.rr_shape_text_ex.argtypes = shp_args + [
        c.POINTER(c.c_uint32), c.c_size_t, c.POINTER(c.c_size_t)
    ]
    L.rr_shape_text_ex.restype = c.c_int

    L.rr_char_index.argtypes = [c.c_char_p, c.c_int, c.c_uint32]
    L.rr_char_index.restype = c.c_int

    L.rr_glyph_advance.argtypes = [
        c.c_char_p, c.c_int, c.c_uint32, c.POINTER(c.c_int32), c.POINTER(c.c_int32)
    ]
    L.rr_glyph_advance.restype = c.c_int

    L.rr_font_info.argtypes = [
        c.c_char_p, c.c_int, c.POINTER(c.c_uint32), c.POINTER(c.c_uint32),
        c.POINTER(c.c_int32), c.POINTER(c.c_int32), c.POINTER(c.c_int32),
    ]
    L.rr_font_info.restype = c.c_int

    L.rr_font_metrics.argtypes = [
        c.c_char_p, c.c_int, c.c_double, c.POINTER(c.c_double),
        c.POINTER(c.c_double), c.POINTER(c.c_double),
        c.POINTER(c.c_int), c.POINTER(c.c_double),
    ]
    L.rr_font_metrics.restype = c.c_int

    L.rr_render_text_rgba.argtypes = [
        c.c_char_p, c.c_int, c.c_double, c.c_int, c.c_uint32,
        c.c_char_p, c.c_size_t, c.c_double, c.c_double,
        c.POINTER(c.c_uint8), c.c_int, c.c_int, c.c_uint32, c.c_int,
    ]
    L.rr_render_text_rgba.restype = c.c_int

    L.rr_fc_match_char.argtypes = [c.c_uint32, c.c_char_p, c.c_size_t, c.POINTER(c.c_int)]
    L.rr_fc_match_char.restype = c.c_int

    _LIB = L
    return L


_DIR_MAP = {"auto": 0, "ltr": 1, "rtl": 2}


def _dir_code(direction):
    if isinstance(direction, int):
        return direction
    return _DIR_MAP.get(str(direction).lower(), 0)


def _script_tag(script):
    if script is None or script == 0 or script == "":
        return 0
    if isinstance(script, int):
        return script
    s = str(script)
    return int.from_bytes(s.encode("ascii")[:4].ljust(4, b" "), "big")


def char_index(font_path, ttc_index=0, codepoint=0):
    """FT_Get_Char_Index via the C bridge (0 = .notdef/missing)."""
    return int(lib().rr_char_index(os.fsencode(font_path), int(ttc_index), int(codepoint)))


def glyph_advance(font_path, ttc_index=0, gid=0):
    """FreeType font-unit horizontal advance and left side bearing for `gid`."""
    L = lib()
    adv = ctypes.c_int32(0)
    lsb = ctypes.c_int32(0)
    rc = L.rr_glyph_advance(
        os.fsencode(font_path), int(ttc_index), int(gid),
        ctypes.byref(adv), ctypes.byref(lsb),
    )
    if rc != 0:
        raise RuntimeError("rr_glyph_advance failed rc=%d" % rc)
    return int(adv.value), int(lsb.value)


def font_info(font_path, ttc_index=0):
    """Returns face units_per_EM, glyph count, and hhea metrics in font units."""
    L = lib()
    upem = ctypes.c_uint32(0)
    ng = ctypes.c_uint32(0)
    asc = ctypes.c_int32(0)
    desc = ctypes.c_int32(0)
    gap = ctypes.c_int32(0)
    rc = L.rr_font_info(
        os.fsencode(font_path), int(ttc_index),
        ctypes.byref(upem), ctypes.byref(ng),
        ctypes.byref(asc), ctypes.byref(desc), ctypes.byref(gap),
    )
    if rc != 0:
        raise RuntimeError("rr_font_info failed for %s" % font_path)
    return {
        "upem": upem.value,
        "num_glyphs": ng.value,
        "ascender_units": asc.value,
        "descender_units": desc.value,
        "line_gap_units": gap.value,
    }


def font_metrics(font_path, ttc_index, size_px):
    """FreeType size metrics (pixels) at `size_px` (72 dpi)."""
    L = lib()
    asc = ctypes.c_double(0.0)
    desc = ctypes.c_double(0.0)
    gap = ctypes.c_double(0.0)
    fixed = ctypes.c_int(0)
    fs = ctypes.c_double(0.0)
    rc = L.rr_font_metrics(
        os.fsencode(font_path), int(ttc_index), float(size_px),
        ctypes.byref(asc), ctypes.byref(desc), ctypes.byref(gap),
        ctypes.byref(fixed), ctypes.byref(fs),
    )
    if rc != 0:
        raise RuntimeError("rr_font_metrics failed for %s (rc=%d)" % (font_path, rc))
    # Pillow-compatible integer ascent/descent use ceil on FreeType 26.6 values.
    asc_px = asc.value
    desc_px = desc.value
    return {
        "ascent_exact": asc_px,
        "descent_exact": desc_px,
        "line_gap": gap.value,
        "fixed": bool(fixed.value),
        "fixed_size": fs.value,
        "ascent": int(math.ceil(asc_px - 1e-9)) if asc_px > 0 else 0,
        "descent": int(math.ceil(desc_px - 1e-9)) if desc_px > 0 else 0,
    }


def _shape_core(text, font_path, ttc_index, size, direction, script, want_clusters):
    L = lib()
    utf8 = text.encode("utf-8")
    if not utf8:
        return []
    cap = len(utf8) * 8 + 32
    d = _dir_code(direction)
    st = _script_tag(script)
    for _attempt in range(3):
        gids = _c_type_array(ctypes.c_uint32, cap)
        xadv = _c_type_array(ctypes.c_double, cap)
        yadv = _c_type_array(ctypes.c_double, cap)
        xoff = _c_type_array(ctypes.c_double, cap)
        yoff = _c_type_array(ctypes.c_double, cap)
        clusters = _c_type_array(ctypes.c_uint32, cap)
        n = ctypes.c_size_t(0)
        if want_clusters:
            rc = L.rr_shape_text_ex(
                os.fsencode(font_path), int(ttc_index), float(size), d, st,
                utf8, len(utf8), gids, xadv, yadv, xoff, yoff, clusters,
                cap, ctypes.byref(n),
            )
        else:
            rc = L.rr_shape_text(
                os.fsencode(font_path), int(ttc_index), float(size), d, st,
                utf8, len(utf8), gids, xadv, yadv, xoff, yoff,
                cap, ctypes.byref(n),
            )
        if rc == -2:
            cap = max(cap * 2, int(n.value) + 8)
            continue
        if rc != 0:
            raise RuntimeError("shaping failed rc=%d font=%s" % (rc, font_path))
        out = []
        for i in range(int(n.value)):
            item = {
                "gid": int(gids[i]),
                "x_advance": float(xadv[i]),
                "y_advance": float(yadv[i]),
                "x_offset": float(xoff[i]),
                "y_offset": float(yoff[i]),
            }
            if want_clusters:
                item["cluster"] = int(clusters[i])
            out.append(item)
        return out
    raise RuntimeError("shaping capacity retry exhausted")


def shape_text(text, font_path=None, ttc_index=0, size=48, direction="auto", script=0):
    """Shapes `text` and returns glyph dicts with advances/offsets in pixels."""
    if font_path is None:
        cp = ord(text[0]) if text else 32
        font_path, ttc_index, _ = find_font_for_char(cp)
    return _shape_core(text, font_path, ttc_index, size, direction, script, False)


def shape_text_detailed(text, font_path=None, ttc_index=0, size=48, direction="auto", script=0):
    """Like shape_text but also includes HarfBuzz cluster indices."""
    if font_path is None:
        cp = ord(text[0]) if text else 32
        font_path, ttc_index, _ = find_font_for_char(cp)
    return _shape_core(text, font_path, ttc_index, size, direction, script, True)


# ---------------------------------------------------------------------------
# Fontconfig-backed font fallback
# ---------------------------------------------------------------------------

_FC_MATCH_CACHE = {}
_FONT_COVER_CACHE = {}
_FIXED_CACHE = {}


def _is_fixed_font(path, index):
    key = (path, int(index))
    if key not in _FIXED_CACHE:
        try:
            _FIXED_CACHE[key] = font_metrics(path, index, 48.0)["fixed"]
        except Exception:
            _FIXED_CACHE[key] = False
    return _FIXED_CACHE[key]


def fc_match_char(codepoint):
    """Queries Fontconfig `FcFontMatch` with FC_CHARSET for one codepoint."""
    cp = int(codepoint)
    if cp in _FC_MATCH_CACHE:
        return _FC_MATCH_CACHE[cp]
    L = lib()
    buf = ctypes.create_string_buffer(1024)
    idx = ctypes.c_int(0)
    rc = L.rr_fc_match_char(cp, buf, 1024, ctypes.byref(idx))
    res = (buf.value.decode("utf-8", "replace"), int(idx.value)) if rc == 0 else None
    _FC_MATCH_CACHE[cp] = res
    return res


def find_font_for_char(codepoint):
    """Returns `(font_path, ttc_index, is_color)` covering `codepoint`.

    Preference order: NotoColorEmoji for emoji blocks, NotoSansCJK for CJK,
    NotoNaskhArabic for Arabic, DejaVuSans for Latin/symbols, then Fontconfig
    `FcFontMatch` per-codepoint fallback. Results are cached.
    """
    cp = int(codepoint)
    if cp in _FONT_COVER_CACHE:
        return _FONT_COVER_CACHE[cp]
    candidates = []
    if (0x1F000 <= cp <= 0x1FAFF) or (0x2600 <= cp <= 0x27BF) or (0x1F1E6 <= cp <= 0x1F1FF):
        candidates.append((NOTO_EMOJI, 0))
    if (0x2E80 <= cp <= 0x9FFF) or (0xF900 <= cp <= 0xFAFF) or (0x20000 <= cp <= 0x3FFFF) or (0x3000 <= cp <= 0x30FF):
        candidates.append((NOTO_CJK_TTC, 0))
    if (0x0600 <= cp <= 0x06FF) or (0x0750 <= cp <= 0x077F) or (0xFB50 <= cp <= 0xFDFF) or (0xFE70 <= cp <= 0xFEFF):
        candidates.append((NOTO_ARABIC, 0))
    candidates.append((DEJAVU_SANS, 0))
    for path, idx in candidates:
        if os.path.exists(path) and char_index(path, idx, cp) != 0:
            res = (path, idx, _is_fixed_font(path, idx))
            _FONT_COVER_CACHE[cp] = res
            return res
    fm = fc_match_char(cp)
    if fm is not None:
        path, idx = fm
        res = (path, idx, _is_fixed_font(path, idx))
        _FONT_COVER_CACHE[cp] = res
        return res
    res = (DEJAVU_SANS, 0, False)
    _FONT_COVER_CACHE[cp] = res
    return res


def _segment_runs(text):
    runs = []
    for ch in text:
        path, idx, is_color = find_font_for_char(ord(ch))
        if runs and runs[-1][0] == path and runs[-1][1] == idx:
            runs[-1][2].append(ch)
        else:
            runs.append([path, idx, [ch]])
    return [(r[0], r[1], "".join(r[2])) for r in runs]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def render_text_bytes(
    text,
    font_path=None,
    size=48,
    width=None,
    height=None,
    color=(255, 255, 255, 255),
    direction="auto",
    line_spacing=1.2,
    ttc_index=0,
    baseline_y=None,
    fallback=None,
    script=0,
):
    """Renders text into a straight RGBA8 buffer; returns `(width, height, bytes)`."""
    L = lib()
    r, g, b, a = (list(color) + [255])[:4] if len(color) == 3 else color
    color_rgba = ((int(r) & 255) << 24) | ((int(g) & 255) << 16) | ((int(b) & 255) << 8) | (int(a) & 255)
    dir_code = _dir_code(direction)
    st_code = _script_tag(script)
    use_fallback = (font_path is None) if fallback is None else bool(fallback)
    lines = text.split("\n")
    line_runs = []
    max_adv = 0.0
    for line in lines:
        if use_fallback:
            runs = _segment_runs(line) if line else []
        else:
            runs = [(font_path, ttc_index, line)] if line else []
        meas = []
        total = 0.0
        for (rp, ri, rtxt) in runs:
            if not rtxt:
                continue
            glyphs = _shape_core(rtxt, rp, ri, size, direction, script, False)
            adv = sum(gl["x_advance"] for gl in glyphs)
            meas.append((rp, ri, rtxt, adv))
            total += adv
        if total > max_adv:
            max_adv = total
        line_runs.append(meas)

    if font_path is not None:
        primary_path, primary_idx = font_path, ttc_index
    else:
        first_cp = ord(text[0]) if text else 32
        primary_path, primary_idx, _ = find_font_for_char(first_cp)
    metrics = font_metrics(primary_path, primary_idx, size)
    ascent_i = metrics["ascent"]
    descent_i = metrics["descent"]
    line_h = int(math.floor(float(size) * float(line_spacing) + 0.5))
    if line_h < 1:
        line_h = 1
    nlines = len(lines)
    if width is None:
        width = int(math.ceil(max_adv)) if max_adv > 0 else 1
        if width < 1:
            width = 1
    if height is None:
        height = max(1, ascent_i + descent_i + line_h * max(0, nlines - 1))
    W = int(width)
    H = int(height)
    if W <= 0 or H <= 0:
        raise ValueError("invalid canvas size")
    buf = (ctypes.c_uint8 * (W * H * 4))()
    base0 = float(baseline_y) if baseline_y is not None else float(ascent_i)
    for li, runs in enumerate(line_runs):
        line_base = base0 + li * line_h
        pen_x = 0.0
        for (rp, ri, rtxt, adv) in runs:
            utf8 = rtxt.encode("utf-8")
            rc = L.rr_render_text_rgba(
                os.fsencode(rp), int(ri), float(size), dir_code, st_code,
                utf8, len(utf8), float(pen_x), float(line_base),
                buf, W, H, ctypes.c_uint32(color_rgba), 0,
            )
            if rc != 0:
                raise RuntimeError("rr_render_text_rgba failed rc=%d font=%s" % (rc, rp))
            pen_x += adv
    return W, H, bytes(buf)


def render_text_image(
    text,
    font_path=None,
    size=48,
    width=None,
    height=None,
    color=(255, 255, 255, 255),
    direction="auto",
    line_spacing=1.2,
    ttc_index=0,
    baseline_y=None,
    fallback=None,
    script=0,
):
    """Renders text and returns a PIL `Image` in RGBA mode (straight alpha)."""
    from PIL import Image
    W, H, data = render_text_bytes(
        text, font_path=font_path, size=size, width=width, height=height,
        color=color, direction=direction, line_spacing=line_spacing,
        ttc_index=ttc_index, baseline_y=baseline_y, fallback=fallback, script=script,
    )
    return Image.frombytes("RGBA", (W, H), data)
