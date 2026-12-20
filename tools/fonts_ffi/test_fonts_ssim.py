#!/usr/bin/env python3
"""HarfBuzz + FreeType + Fontconfig C FFI bridge golden tests.

Verifies:
- Latin (DejaVuSans), CJK (NotoSansCJK-Regular.ttc), Arabic RTL
  (NotoNaskhArabic) and color Emoji (NotoColorEmoji) renders against an
  independent Pillow/raqm + FreeType reference with canonical 11x11 Gaussian
  SSIM >= 0.99.
- Arabic contextual shaping (joined glyph IDs differ from isolated forms,
  RTL visual cluster order is reversed) and auto-direction guessing.
- Emoji color rendering (non-grayscale pixels, non-blank per-emoji bbox).
- Mixed Latin + CJK + Emoji fallback line via Fontconfig / coverage selection
  produces 3 distinct non-empty horizontal clusters.
- Memory-leak loop of 1000 shape+render calls keeps RSS delta small.
- Google Fonts manifest loader: HTTP download + SHA-256 verification + cache,
  offline cache hit, wrong-SHA rejection, local_path copy.

Prints exact SSIM per script and writes golden/actual PNGs to
`/tmp/p1_fonts_out/` for visual inspection.
"""

import hashlib
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import text_renderer as tr  # noqa: E402

OUT_DIR = "/tmp/p1_fonts_out"

DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
CJK_TTC = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
ARABIC = "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf"
EMOJI = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"


def ensure_library():
    so = tr.LIB_PATH
    src = os.path.join(HERE, "font_bridge.c")
    need = (not os.path.exists(so)) or (
        os.path.exists(src) and os.path.getmtime(src) > os.path.getmtime(so)
    )
    if not need:
        return
    flags = subprocess.check_output(
        ["pkg-config", "--cflags", "harfbuzz", "freetype2"], text=True
    ).split()
    libs = subprocess.check_output(
        ["pkg-config", "--libs", "harfbuzz", "freetype2"], text=True
    ).split()
    cmd = ["gcc", "-O2", "-shared", "-fPIC", "-Wall"] + flags + [
        src, "-o", so
    ] + libs + ["-lfontconfig", "-lm"]
    subprocess.check_call(cmd)
    print("[build] compiled %s" % so)


# ---------------------------------------------------------------------------
# Canonical SSIM (11x11 Gaussian window, sigma=1.5) in pure Python
# ---------------------------------------------------------------------------

def _gaussian_kernel(size=11, sigma=1.5):
    r = size // 2
    vals = [math.exp(-0.5 * (x / sigma) ** 2) for x in range(-r, r + 1)]
    s = sum(vals)
    return [v / s for v in vals], r


def _blur_valid(img, w, h, kernel, r):
    win = len(kernel)
    wv = w - 2 * r
    hv = h - 2 * r
    if wv <= 0 or hv <= 0:
        # Fallback to full-image mean for tiny canvases.
        m = sum(img) / float(len(img))
        return [m] * len(img)
    horiz = [0.0] * (wv * h)
    for y in range(h):
        row = img[y * w:(y + 1) * w]
        base = y * wv
        for x in range(wv):
            acc = 0.0
            for k in range(win):
                acc += kernel[k] * row[x + k]
            horiz[base + x] = acc
    out = [0.0] * (wv * hv)
    for y in range(hv):
        for x in range(wv):
            acc = 0.0
            for k in range(win):
                acc += kernel[k] * horiz[(y + k) * wv + x]
            out[y * wv + x] = acc
    return out, wv, hv


def _blur(img, w, h, kernel, r):
    res = _blur_valid(img, w, h, kernel, r)
    if isinstance(res, list):
        return res, len(img), 1
    return res


def rgba_to_luma(data, w, h):
    """Straight RGBA -> luminance composited over black."""
    out = [0.0] * (w * h)
    n = w * h
    for i in range(n):
        o = i * 4
        r = data[o]
        g = data[o + 1]
        b = data[o + 2]
        a = data[o + 3]
        af = a / 255.0
        out[i] = (0.299 * r + 0.587 * g + 0.114 * b) * af
    return out


def ssim(x, y, w, h, kernel=None, r=None):
    if kernel is None:
        kernel, r = _gaussian_kernel(11, 1.5)
    if w <= 2 * r + 1 or h <= 2 * r + 1:
        # degenerate: compare means
        mx = sum(x) / len(x)
        my = sum(y) / len(y)
        C1 = (0.01 * 255) ** 2
        return ((2 * mx * my + C1) / (mx * mx + my * my + C1))
    n = len(x)
    xx = [x[i] * x[i] for i in range(n)]
    yy = [y[i] * y[i] for i in range(n)]
    xy = [x[i] * y[i] for i in range(n)]
    mu1, wv, hv = _blur(x, w, h, kernel, r)
    mu2, _, _ = _blur(y, w, h, kernel, r)
    s11, _, _ = _blur(xx, w, h, kernel, r)
    s22, _, _ = _blur(yy, w, h, kernel, r)
    s12, _, _ = _blur(xy, w, h, kernel, r)
    C1 = (0.01 * 255) ** 2
    C2 = (0.03 * 255) ** 2
    total = 0.0
    for i in range(len(mu1)):
        m1 = mu1[i]
        m2 = mu2[i]
        v1 = s11[i] - m1 * m1
        v2 = s22[i] - m2 * m2
        if v1 < 0.0:
            v1 = 0.0
        if v2 < 0.0:
            v2 = 0.0
        cov = s12[i] - m1 * m2
        num = (2.0 * m1 * m2 + C1) * (2.0 * cov + C2)
        den = (m1 * m1 + m2 * m2 + C1) * (v1 + v2 + C2)
        total += num / den
    return total / float(len(mu1))


# ---------------------------------------------------------------------------
# Image diagnostics + golden test helper
# ---------------------------------------------------------------------------

def image_from_bytes(w, h, data):
    from PIL import Image
    return Image.frombytes("RGBA", (w, h), data)


def bbox_nonzero(data, w, h, thresh=1):
    x0, y0, x1, y1 = w, h, -1, -1
    for y in range(h):
        row = y * w * 4
        for x in range(w):
            o = row + x * 4
            if data[o] or data[o + 1] or data[o + 2] or data[o + 3] >= thresh:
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


def compare_images(name, ref_img, actual_img, text, save=True):
    from PIL import Image, ImageChops
    W, H = ref_img.size
    assert actual_img.size == ref_img.size, "size mismatch for %s" % name
    ref_data = ref_img.convert("RGBA").tobytes()
    act_data = actual_img.convert("RGBA").tobytes()
    lx = rgba_to_luma(ref_data, W, H)
    ly = rgba_to_luma(act_data, W, H)
    score = ssim(lx, ly, W, H)
    # diagnostics
    n = W * H
    diff_px = 0
    max_diff = 0.0
    sum_diff = 0.0
    for i in range(n):
        o = i * 4
        d = max(abs(ref_data[o + k] - act_data[o + k]) for k in range(4))
        if d > 0:
            diff_px += 1
        if d > max_diff:
            max_diff = d
        sum_diff += d
    bb_ref = bbox_nonzero(ref_data, W, H)
    bb_act = bbox_nonzero(act_data, W, H)
    if save:
        os.makedirs(OUT_DIR, exist_ok=True)
        ref_path = os.path.join(OUT_DIR, "%s_golden_ref.png" % name)
        act_path = os.path.join(OUT_DIR, "%s_bridge_actual.png" % name)
        ref_img.save(ref_path)
        actual_img.save(act_path)
        print("[png] %s" % ref_path)
        print("[png] %s" % act_path)
    print(
        "[ssim] %-8s text=%r ssim=%.6f bbox_ref=%s bbox_actual=%s diff_px=%d/%d max_diff=%.0f mean_diff=%.3f"
        % (name, text, score, bb_ref, bb_act, diff_px, n, max_diff, sum_diff / n)
    )
    return score, bb_ref, bb_act


def unpremultiply_rgba(data):
    """Converts premultiplied RGBA bytes to straight RGBA bytes.

    Pillow's `embedded_color=True` color-emoji path stores FreeType CBDT
    premultiplied BGRA bytes directly in the RGBA image (while normal outline
    glyphs are stored straight). Our bridge always writes straight RGBA, so
    for a fair visual comparison the Pillow emoji reference is unpremultiplied
    here before SSIM/luma conversion.
    """
    out = bytearray(len(data))
    n = len(data) // 4
    for i in range(n):
        o = i * 4
        r = data[o]
        g = data[o + 1]
        b = data[o + 2]
        a = data[o + 3]
        if a == 0:
            continue
        if a == 255:
            out[o] = r
            out[o + 1] = g
            out[o + 2] = b
            out[o + 3] = 255
        else:
            half = a // 2
            out[o] = min(255, (r * 255 + half) // a)
            out[o + 1] = min(255, (g * 255 + half) // a)
            out[o + 2] = min(255, (b * 255 + half) // a)
            out[o + 3] = a
    return bytes(out)


def pil_reference(text, font_path, size, W, H, baseline, ttc_index=0, direction=None,
                  embedded_color=False):
    from PIL import Image, ImageDraw, ImageFont
    kwargs = {"index": ttc_index}
    font = ImageFont.truetype(font_path, size, **kwargs)
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    dkw = {}
    if direction is not None:
        dkw["direction"] = direction
    if embedded_color:
        dkw["embedded_color"] = True
    draw.text(
        (0, baseline), text, font=font, fill=(255, 255, 255, 255),
        anchor="ls", **dkw
    )
    return im


# ---------------------------------------------------------------------------
# Golden tests
# ---------------------------------------------------------------------------

RESULTS = {}


def test_latin():
    text = "AVATAR Office 123"
    size = 40
    W, H = 440, 96
    baseline = 38
    ref = pil_reference(text, DEJAVU, size, W, H, baseline)
    act = tr.render_text_image(
        text, font_path=DEJAVU, size=size, width=W, height=H,
        color=(255, 255, 255, 255), baseline_y=baseline,
    )
    score, bb_ref, bb_act = compare_images("latin", ref, act, text)
    RESULTS["latin"] = score
    assert score >= 0.99, "Latin SSIM %.4f < 0.99" % score
    assert bb_act is not None and bb_ref is not None
    for a, b in zip(bb_ref, bb_act):
        assert abs(a - b) <= 2, "latin bbox mismatch ref=%s act=%s" % (bb_ref, bb_act)


def test_cjk():
    from PIL import ImageFont
    text = "视频渲染引擎测试"
    size = 40
    W, H = 420, 100
    font = ImageFont.truetype(CJK_TTC, size, index=0)
    ascent, _ = font.getmetrics()
    baseline = ascent
    ref = pil_reference(text, CJK_TTC, size, W, H, baseline, ttc_index=0)
    act = tr.render_text_image(
        text, font_path=CJK_TTC, ttc_index=0, size=size, width=W, height=H,
        color=(255, 255, 255, 255), baseline_y=baseline,
    )
    score, bb_ref, bb_act = compare_images("cjk", ref, act, text)
    RESULTS["cjk"] = score
    assert score >= 0.99, "CJK SSIM %.4f < 0.99" % score
    assert bb_act is not None and bb_ref is not None
    for a, b in zip(bb_ref, bb_act):
        assert abs(a - b) <= 2, "cjk bbox mismatch ref=%s act=%s" % (bb_ref, bb_act)


def test_arabic():
    from PIL import ImageFont
    text = "مرحبا بالعالم"
    size = 48
    W, H = 360, 130
    font = ImageFont.truetype(ARABIC, size)
    ascent, _ = font.getmetrics()
    baseline = ascent
    ref = pil_reference(text, ARABIC, size, W, H, baseline, direction="rtl")
    act = tr.render_text_image(
        text, font_path=ARABIC, size=size, width=W, height=H,
        color=(255, 255, 255, 255), direction="rtl", baseline_y=baseline,
    )
    score, bb_ref, bb_act = compare_images("arabic_rtl", ref, act, text)
    RESULTS["arabic"] = score
    assert score >= 0.99, "Arabic SSIM %.4f < 0.99" % score
    # Contextual shaping: joined glyph IDs must not all be isolated forms.
    isolated = set()
    for ch in text:
        if ch == " ":
            continue
        gid = tr.char_index(ARABIC, 0, ord(ch))
        if gid:
            isolated.add(gid)
    shaped = tr.shape_text(text, font_path=ARABIC, size=size, direction="rtl")
    shaped_detail = tr.shape_text_detailed(text, font_path=ARABIC, size=size, direction="rtl")
    shaped_auto = tr.shape_text(text, font_path=ARABIC, size=size, direction="auto")
    shaped_gids = [g["gid"] for g in shaped]
    assert len(shaped_gids) > 0
    assert any(g not in isolated for g in shaped_gids), (
        "Arabic shaping did not produce contextual forms: %s vs isolated %s"
        % (shaped_gids, isolated)
    )
    clusters = [g["cluster"] for g in shaped_detail]
    assert clusters == sorted(clusters, reverse=True), (
        "RTL visual order should have descending clusters, got %s" % clusters
    )
    assert clusters[0] > clusters[-1], "RTL cluster sequence not reversed"
    assert sorted(g["gid"] for g in shaped_auto) == sorted(shaped_gids), (
        "direction=auto should guess RTL for Arabic"
    )
    print(
        "[shape] arabic glyphs=%d shaped_gids=%s clusters=%s isolated=%s"
        % (len(shaped_gids), shaped_gids, clusters, sorted(isolated))
    )
    assert bb_act is not None and bb_ref is not None


def test_emoji():
    from PIL import ImageFont
    text = "🚀🎬🔥"
    size = 109
    W, H = 480, 150
    font = ImageFont.truetype(EMOJI, size)
    ascent, _ = font.getmetrics()
    baseline = ascent
    print(
        "[emoji] PIL metrics=%s bridge metrics=%s"
        % (font.getmetrics(), tr.font_metrics(EMOJI, 0, size))
    )
    ref = pil_reference(text, EMOJI, size, W, H, baseline, embedded_color=True)
    from PIL import Image
    # Pillow stores embedded-color bitmaps premultiplied; our bridge is straight.
    ref_straight = Image.frombytes(
        "RGBA", (W, H), unpremultiply_rgba(ref.convert("RGBA").tobytes())
    )
    act = tr.render_text_image(
        text, font_path=EMOJI, size=size, width=W, height=H,
        color=(255, 255, 255, 255), baseline_y=baseline,
    )
    score, bb_ref, bb_act = compare_images("emoji", ref_straight, act, text)
    RESULTS["emoji"] = score
    assert score >= 0.99, "Emoji SSIM %.4f < 0.99" % score
    # True color pixels present (non-grayscale).
    act_data = act.convert("RGBA").tobytes()
    colored = 0
    for i in range(0, len(act_data), 4):
        r, g, b, a = act_data[i], act_data[i + 1], act_data[i + 2], act_data[i + 3]
        if a > 0 and (max(r, g, b) - min(r, g, b)) > 50:
            colored += 1
    assert colored > 100, "expected colored emoji pixels, got %d" % colored
    # Each individual emoji renders non-blank.
    for ch in ["🚀", "🎬", "🔥"]:
        im = tr.render_text_image(
            ch, font_path=EMOJI, size=size, width=150, height=140,
            baseline_y=baseline,
        )
        bb = bbox_nonzero(im.convert("RGBA").tobytes(), 150, 140)
        assert bb is not None, "emoji %r rendered blank" % ch
        print("[emoji] %s bbox=%s" % (ch, bb))
    print("[emoji] colored_pixels=%d" % colored)


def test_mixed_fallback():
    text = "Hi 视频 🚀"
    size = 40
    W, H = 440, 100
    act = tr.render_text_image(
        text, font_path=None, size=size, width=W, height=H,
        color=(255, 255, 255, 255), fallback=True,
    )
    data = act.convert("RGBA").tobytes()
    luma = rgba_to_luma(data, W, H)
    cols = []
    for x in range(W):
        mx = 0.0
        for y in range(H):
            v = luma[y * W + x]
            if v > mx:
                mx = v
        cols.append(mx > 8.0)
    clusters = []
    in_run = False
    run_start = 0
    for x in range(W):
        if cols[x] and not in_run:
            in_run = True
            run_start = x
        elif not cols[x] and in_run:
            in_run = False
            clusters.append((run_start, x))
    if in_run:
        clusters.append((run_start, W))
    # Merge clusters separated by intra-word glyph spacing (<= 10 px).
    merged = []
    for c in clusters:
        if merged and c[0] - merged[-1][1] <= 10:
            merged[-1] = (merged[-1][0], c[1])
        else:
            merged.append(c)
    print("[mixed] non-empty x clusters=%s" % (merged,))
    assert len(merged) == 3, "expected 3 script clusters (Latin/CJK/Emoji), got %s" % (merged,)
    colored = 0
    for i in range(0, len(data), 4):
        r, g, b, a = data[i], data[i + 1], data[i + 2], data[i + 3]
        if a > 0 and (max(r, g, b) - min(r, g, b)) > 50:
            colored += 1
    assert colored > 50, "mixed line missing color emoji pixels (%d)" % colored
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, "mixed_fallback.png")
    act.save(p)
    print("[png] %s" % p)
    os.makedirs(OUT_DIR, exist_ok=True)
    assert bbox_nonzero(data, W, H) is not None


def test_memory_leak():
    def rss_kb():
        with open("/proc/self/statm", "r") as fh:
            pages = int(fh.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") // 1024

    # Warm up code paths + libraries.
    for _ in range(5):
        tr.shape_text("AVATAR", font_path=DEJAVU, size=40, direction="ltr")
        tr.render_text_bytes("AV", font_path=DEJAVU, size=20, width=96, height=32,
                             baseline_y=20)
    before = rss_kb()
    for i in range(1000):
        tr.shape_text("AVATAR", font_path=DEJAVU, size=40, direction="ltr")
        tr.render_text_bytes("AV", font_path=DEJAVU, size=20, width=96, height=32,
                             baseline_y=20)
    after = rss_kb()
    delta = after - before
    print("[leak] RSS before=%d KB after=%d KB delta=%d KB (1000 shape+render calls)"
          % (before, after, delta))
    assert delta <= 8192, "RSS grew by %d KB over 1000 calls (possible leak)" % delta


# ---------------------------------------------------------------------------
# Google Fonts manifest loader tests
# ---------------------------------------------------------------------------

def test_google_fonts():
    import google_fonts as gf

    with open(DEJAVU, "rb") as fh:
        font_bytes = fh.read()
    good_sha = hashlib.sha256(font_bytes).hexdigest()

    tmp_root = tempfile.mkdtemp(prefix="p1_gf_")
    serve_dir = os.path.join(tmp_root, "serve")
    os.makedirs(serve_dir)
    shutil.copyfile(DEJAVU, os.path.join(serve_dir, "DejaVuSans.ttf"))
    cache_dir = os.path.join(tmp_root, "cache")

    handler = partial(SimpleHTTPRequestHandler, directory=serve_dir)

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

    handler = partial(QuietHandler, directory=serve_dir)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = "http://127.0.0.1:%d/DejaVuSans.ttf" % port
        manifest = {
            "fonts": [
                {
                    "family": "DejaVu Sans",
                    "style": "normal",
                    "weight": 400,
                    "url": url,
                    "sha256": good_sha,
                }
            ]
        }
        paths = gf.load_google_fonts_manifest(manifest, cache_dir)
        assert len(paths) == 1 and os.path.exists(paths[0])
        expect_name = "DejaVu Sans-400-%s.ttf" % good_sha[:8]
        assert os.path.basename(paths[0]) == expect_name, paths[0]
        with open(paths[0], "rb") as fh:
            assert hashlib.sha256(fh.read()).hexdigest() == good_sha
        # Resolved path renders usable text through the C bridge.
        im = tr.render_text_image(
            "Google", font_path=paths[0], size=32, width=140, height=48,
        )
        assert bbox_nonzero(im.convert("RGBA").tobytes(), 140, 48) is not None
        # Wrong SHA-256 must be rejected (and not cached).
        bad_manifest = {
            "fonts": [
                {
                    "family": "Bad Font",
                    "style": "normal",
                    "weight": 400,
                    "url": url,
                    "sha256": "0" * 64,
                }
            ]
        }
        rejected = False
        try:
            gf.load_google_fonts_manifest(bad_manifest, cache_dir)
        except ValueError as exc:
            rejected = True
            print("[google_fonts] wrong-sha rejected: %s" % exc)
        assert rejected, "loader accepted wrong SHA-256"
        bad_cache = os.path.join(cache_dir, "Bad Font-400-00000000.ttf")
        assert not os.path.exists(bad_cache), "bad font was cached"
        # local_path copy (offline source, no url).
        local_manifest = {
            "fonts": [
                {
                    "family": "Local DejaVu",
                    "style": "normal",
                    "weight": 700,
                    "local_path": DEJAVU,
                    "sha256": good_sha,
                }
            ]
        }
        local_paths = gf.load_google_fonts_manifest(local_manifest, cache_dir)
        assert len(local_paths) == 1 and os.path.exists(local_paths[0])
        assert hashlib.sha256(open(local_paths[0], "rb").read()).hexdigest() == good_sha
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    # Server is down: cache hit must succeed offline (and also online via cache).
    paths_off = gf.load_google_fonts_manifest(manifest, cache_dir, offline=True)
    assert paths_off == paths
    paths_cached = gf.load_google_fonts_manifest(manifest, cache_dir, offline=False)
    assert paths_cached == paths
    # Offline with empty cache must raise without touching the network.
    empty_cache = os.path.join(tmp_root, "empty_cache")
    raised = False
    try:
        gf.load_google_fonts_manifest(manifest, empty_cache, offline=True)
    except RuntimeError as exc:
        raised = True
        print("[google_fonts] offline miss rejected: %s" % exc)
    assert raised, "offline miss should raise"
    print("[google_fonts] download+sha+cache+offline+negative tests PASS (cached=%s)"
          % paths[0])
    shutil.rmtree(tmp_root, ignore_errors=True)


def main():
    ensure_library()
    t0 = time.time()
    test_latin()
    test_cjk()
    test_arabic()
    test_emoji()
    test_mixed_fallback()
    test_memory_leak()
    test_google_fonts()
    elapsed = time.time() - t0
    print("\n=== SSIM SUMMARY ===")
    for k in ("latin", "cjk", "arabic", "emoji"):
        print("  %-8s SSIM = %.6f" % (k, RESULTS[k]))
    print("  all >= 0.99: %s" % all(RESULTS[k] >= 0.99 for k in RESULTS))
    print("  elapsed = %.2fs" % elapsed)
    print("  PNG output dir = %s" % OUT_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
