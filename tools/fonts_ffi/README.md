# `tools/fonts_ffi` — HarfBuzz + FreeType + Fontconfig bridge

C shared library + Python wrapper for complex-script shaping and rasterization
used by golden tests and the Google Fonts manifest loader.

## Build

```bash
cd tools/fonts_ffi
gcc -O2 -shared -fPIC -Wall \
  $(pkg-config --cflags harfbuzz freetype2) \
  font_bridge.c \
  $(pkg-config --libs harfbuzz freetype2) -lfontconfig -lm \
  -o librr_fonts.so
```

The runner (`scripts/p1/run_fonts_layout_tests.py`) and
`test_fonts_ssim.py` also auto-compile `librr_fonts.so` when missing or older
than `font_bridge.c`.

## C ABI (`font_bridge.c`)

All output writes are bounds-checked against `out_cap` / `width*height*4`.
Every HarfBuzz (blob/face/font/buffer) and FreeType (`FT_Face`) object is
created and destroyed per call; only a process-wide `FT_Library` and
Fontconfig's config cache persist.

| Function | Purpose |
|---|---|
| `rr_shape_text(...)` | HarfBuzz shaping (`hb_ot_font_set_funcs`, scale = `upem`); outputs glyph ids, advances and offsets in pixels. Supports auto/ltr/rtl direction and optional ISO-15924 script tag. |
| `rr_shape_text_ex(...)` | Same as `rr_shape_text` plus HarfBuzz cluster indices (used to verify RTL visual order). |
| `rr_render_text_rgba(...)` | Shapes then rasterizes a single run with FreeType (`FT_Load_Glyph` + `FT_RENDER_MODE_NORMAL`, color bitmaps via `FT_LOAD_COLOR`/BGRA) into a straight RGBA8 canvas; `color_rgba` packs `0xRRGGBBAA`. |
| `rr_char_index(...)` | `FT_Get_Char_Index` for one Unicode codepoint. |
| `rr_glyph_advance(...)` | Font-unit `horiAdvance` and `horiBearingX` with `FT_LOAD_NO_SCALE`. |
| `rr_font_info(...)` | `units_per_EM`, glyph count, hhea ascender/descender/line gap. |
| `rr_font_metrics(...)` | FreeType size metrics in pixels at a requested size (plus fixed-bitmap strike info). |
| `rr_fc_match_char(...)` | Fontconfig `FcFontMatch` with `FC_CHARSET` for per-codepoint fallback path + face index. |

Color emoji handling: bitmap-only fonts (e.g. `NotoColorEmoji.ttf`) are opened
with `FT_Select_Size` fallback when `FT_Set_Char_Size` fails; native BGRA
bitmaps are composited at the requested size (bilinear scaling when the size
differs from the strike nominal size). The bridge emits straight RGBA (it
unpremultiplies the premultiplied CBDT pixels), whereas Pillow's
`embedded_color=True` stores them premultiplied; `test_fonts_ssim.py`
unpremultiplies the Pillow reference so the comparison is visual-output
equivalence (SSIM 0.999999, 285 pixels differing by at most 2/255 from
premultiply round-tripping).

## Format support (honest summary)

- **Pure-Rattle** (`crates/remotion_fonts`): full SFNT / TrueType (`glyf`)
  parser and TrueType Collection (`.ttc`) subfont selection, `cmap` formats 4
  and 12, `glyf` simple + composite outlines (all F2Dot14 scale matrices and
  point-matching alignment), analytic AA rasterizer, shelf atlas packer.
  - `OTTO` (CFF) fonts are recognized as `SFNT_KIND_CFF`; metrics tables work
    but there is no `glyf` outline (`glyf_range` fails clearly).
  - WOFF1 (`wOFF`): `woff1.rt` parses the 44-byte header and 20-byte table
    records and extracts uncompressed tables (`compLength == origLength`) and
    single stored-block (BTYPE=00) zlib streams. Huffman-compressed DEFLATE
    tables return `false` (unsupported).
  - WOFF2 (`wOF2`) is not parsed in pure Rattle (Brotli stream); the SFNT
    entry points reject `wOFF`/`wOF2` magic as `SFNT_KIND_INVALID`.
- **C FFI bridge** (`FT_New_Face`): handles SFNT/TTF/TTC/CFF and delegates
  WOFF/WOFF2 table decompression to FreeType's native support (tested WOFF2
  depends on the distro FreeType being built with brotli). HarfBuzz shaping
  handles Arabic contextual joining, RTL visual ordering, CJK horizontal
  layout and emoji sequences.

## Python API (`text_renderer.py`)

```python
import text_renderer as tr
img = tr.render_text_image("AVATAR", font_path=DEJAVU, size=40,
                           width=440, height=96, baseline_y=38)
rgba = tr.shape_text("مرحبا", font_path=ARABIC, size=48, direction="rtl")
w, h, raw = tr.render_text_bytes("视频", font_path=CJK_TTC, ttc_index=0, size=40)
path, index, is_color = tr.find_font_for_char(ord("🚀"))
```

`render_text_image(text, font_path=None, ...)`: with `font_path=None` (or
`fallback=True`), text is segmented into runs by per-codepoint coverage
preferences (NotoColorEmoji for emoji blocks, NotoSansCJK for CJK,
NotoNaskhArabic for Arabic, DejaVuSans for Latin/symbols, then Fontconfig
`FcFontMatch` fallback), each run is shaped/rendered with its own font, and
multi-line `\n` text is laid out with `line_spacing`.

## Google Fonts manifest loader (`google_fonts.py`)

```python
from google_fonts import load_google_fonts_manifest
paths = load_google_fonts_manifest(manifest_or_path, cache_dir, offline=False)
```

Cache path `<cache_dir>/<family>-<weight>-<sha8>.ttf`; SHA-256 verified before
use or cache write (mismatch raises `ValueError` without caching); `offline=True`
uses only verified cache hits (miss raises `RuntimeError`); supports HTTP(S),
`file://`, and `local_path` sources. Resolved paths plug directly into
`render_text_image(font_path=...)`.

## Golden tests (`test_fonts_ssim.py`)

Canonical SSIM (11x11 Gaussian window, sigma=1.5, C1/C2 standard) on luminance
composited over black. Measured results on the devbox:

| Script | Reference | SSIM |
|---|---|---|
| Latin (`AVATAR Office 123`, DejaVuSans 40px) | Pillow/raqm | 1.000000 (0 differing pixels) |
| CJK (`视频渲染引擎测试`, NotoSansCJK-Regular.ttc idx 0, 40px) | Pillow/raqm | 1.000000 (0 differing pixels) |
| Arabic RTL (`مرحبا بالعالم`, NotoNaskhArabic 48px) | Pillow/raqm `direction="rtl"` | 1.000000 (0 differing pixels) |
| Emoji (`🚀🎬🔥`, NotoColorEmoji 109px) | Pillow `embedded_color=True` (unpremultiplied) | 0.999999 (285 px differ <= 2/255) |

Also verified: Arabic contextual shaped glyph IDs differ from isolated forms and
descending visual clusters; emoji non-grayscale pixels present with non-blank
per-emoji bboxes; mixed Latin+CJK+Emoji fallback line gives exactly 3 script
clusters; 1000-call shape+render loop RSS delta 4 KB; manifest
download/SHA/cache/offline/wrong-SHA tests.

PNG artifacts: `/tmp/p1_fonts_out/*_golden_ref.png` and
`*_bridge_actual.png` (plus `mixed_fallback.png` and pure-Rattle glyph renders
from `run_fonts_layout_tests.py`).
