# `tools/lottie` — LottieIR compiler + deterministic evaluator, `<Lottie>` runtime, `.riv` inspector

Worker **HOST-LOTTIE** deliverable: an `@remotion/lottie` equivalent built from scratch
(Bodymovin JSON → flat **LottieIR** → stateless fixed-point evaluation → DrawList →
C AA rasterizer / PNG / MP4 / `.rscene` bridge), plus an honest initial Rive `.riv`
binary container inspector.

Everything lives under `tools/lottie/` and is pure Python + one small C file
(`raster.c` compiled to `lottie_raster.so` via `gcc -O3 -shared -fPIC`). No external
Python packages are required (Pillow is used for text and PNG when available, with a
pure-stdlib zlib PNG writer fallback).

```
tools/lottie/
├── lottie_ir.py              # Bodymovin parser/compiler, tracks, LottieIR, evaluator, LIR1, metadata
├── raster.c / lottie_raster.so  # C anti-aliased scanline fill + stroke rasterizer (ctypes)
├── player.py                 # LottieAnimation, render_still_png, render_video, .rscene bridge, CLI
├── rive_ir.py                # Rive .riv header/ToC/object-stream parser + scaffold
├── rive_registry.json        # generated Rive type/property registry (304 types, 692 props)
├── gen_synthetic_fixtures.py # deterministic synthetic Bodymovin edge-case generator
├── test_lottie_p3.py         # verification suite (all checks run on devbox)
├── fixtures/
│   ├── real/                 # 8 real public Lottie JSONs (cached offline, 2.3 MB total)
│   ├── synthetic/            # 5 generated edge-case JSONs
│   └── rive/vehicles.riv     # real public Rive sample (58,792 B)
└── README.md
```

## Quick start

```python
import sys; sys.path.insert(0, "tools/lottie")
import lottie_ir as L, player as P

ir = L.compile_lottie_file("tools/lottie/fixtures/real/AndroidWave.json")
meta = L.get_lottie_metadata(ir)     # width/height/fps/durationInSeconds/durationInFrames/ip/op/version
dl = L.evaluate_frame(ir, 49 * 65536)  # pure, stateless at frame_q16
P.render_still_png(ir, 49, "/tmp/out.png", background=None)  # exact Lottie w x h
P.render_video(ir, "/tmp/out.mp4", background=(255, 255, 255))  # raw RGB24 pipe -> ffmpeg
scene = P.lottie_to_rscene_at_frame(ir, 49 * 65536)             # native Rattle .rscene text
```

CLI (from repo root):

```bash
python3 tools/lottie/player.py meta   tools/lottie/fixtures/real/data.json
python3 tools/lottie/player.py still  tools/lottie/fixtures/real/AndroidWave.json /tmp/a.png --frame 49
python3 tools/lottie/player.py video  tools/lottie/fixtures/real/9squares_AlBoardman.json /tmp/a.mp4
python3 tools/lottie/player.py rscene tools/lottie/fixtures/synthetic/trim_path.json /tmp/a.rscene
python3 tools/lottie/rive_ir.py tools/lottie/fixtures/rive/vehicles.riv
python3 tools/lottie/test_lottie_p3.py
```

## LottieIR (flat, pointer-free, functional at `frame_q16`)

`compile_lottie_json(dict | bytes | json-str | path) -> LottieIR` (dict subclass).
All data is JSON-serializable, index-based, no object references:

| table | contents |
|---|---|
| `header` | `w,h, fr, fr_num, fr_den, ip, op, nm, lottie_v, layer_count, asset_count, comp_layer_count` |
| `tracks[]` | flat keyframe tracks (`kind`: scalar/vec2/color/path; `keys[]`: `t,s,e,ox,oy,ix,iy,h`) |
| `group_transforms[]` | group `tr` / repeater `tr` track bundles (`a,p|px,py,s,r,sk,sa,o`) |
| `styles[]` | `fill` / `stroke` records (`color_track, opacity_track, rule, width_track, lc, lj, ml`) and `gradient_fill` / `gradient_stroke` records (`grad_type` 1 linear / 2 radial, `s`, `e`, `grad_track`, `stop_count`, `opacity_track`, `rule`, `width_track`, `lc`, `lj`, `ml`) |
| `geoms[]` | shape geometry records: `path, rect, ellipse, star, solid, text` (track ids + static data) |
| `modifiers[]` | `trim` (`s,e,o,m` tracks) and `repeater` (`c,o,tr,so,eo`) |
| `layers[]` | flattened layers: `parent` (index), `ind, ty, kind, ip, op, st, sr, time_chain[]`, `tm_track`, `xform`, `children[]`, `ops[]` (global op indices), `depth`, `tt` (0–4), `td` (0/1), `matte_source` (layer index), `matte_only`, `matte_target_root` |
| `ops[]` | final draw order: `{layer, geom, style, xforms[], mods[], kind}` (`kind` = `fill | stroke | gradient_fill | gradient_stroke | text`; matte grouping is resolved at evaluation) |

Convenience aliases on `LottieIR`: `.layers_ir`, `.shapes_ir`, `.tracks_ir`.

Binary container `LIR1` (`serialize_ir` / `deserialize_ir`):
```
"LIR1" (4) | format_version u16 | flags u16 | reserved u32 |
w u32 h u32 fr_num u32 fr_den u32 layer_table_count u32 | ip f64 op f64 |
payload_len u32 | zlib(canonical JSON without magic)
```
`deserialize_ir` validates magic/version/header/payload consistency. Round-trip is
byte-stable and SHA-256 identical via `ir_sha256(ir)`.

### Semantics (verified against lottie-web sources)

- **Layer matrix**: `T(p) · R(r) · Skew · S(s) · T(-a)` applied to child/group coords;
  positive `r` rotates clockwise in y-down screen coordinates. 3D layers fall back to
  `r` (or `rz` when `r` is absent). Split position (`p.s == true` with `x`/`y`) supported.
- **Parenting**: `parent` by layer `ind` within a composition; transform inherits,
  **opacity does not** (After Effects semantics); cycles are broken with a warning.
- **Keyframes**: Bodymovin `{t, s, e, o:{x,y}, i:{x,y}, h}` and old `e`-on-previous-key
  form; per-dimension cubic-bezier temporal easing solved by deterministic bisection
  (`o`/`i` on the start keyframe, `P1=(o.x,o.y)`, `P2=(i.x,i.y)`); hold keyframes `h:1`;
  before first → first value, after last → last value; animated path vertex
  interpolation; animated colors (0–1 floats, 0–255 auto-detected).
- **Time**: layer active iff `ip <= comp_time < op`; keyframes evaluated at
  `comp_time - st`. Precomp children use `comp_time = (parent_comp_time - st)/sr`
  (or `tm` time-remap value). `time_chain[]` encodes the enclosing precomp layer
  indices and is evaluated functionally per frame.
- **Precomp flattening**: `ty:0` layers recurse into `assets[id].layers`, creating
  separate flattened layer records per instance (parent <-> precomp container chain),
  so matrix/time composition is exact and cycles are depth-guarded.
- **Shape tree order** (lottie-web `CVShapeElement.searchShapes`): groups are walked in
  reverse JSON order; styles/modifiers open for shapes that appear *before* them in the
  array (and for shapes in nested groups); styles are drawn in style-creation order
  (reverse JSON order = bottom-to-top); a shape attaches to every open style
  (multiple fills/strokes supported); group `tr` transforms/opacity compose along
  the enclosing group chain.
- **Geometry**: `sh` freeform bezier (relative `v + o[k]` / `v[k+1] + i[k+1]`,
  closed flag, animated path keys, 12 samples/cubic), `el` ellipse (4 kappa cubics),
  `rc` rounded rect (kappa corners, animated radius), `sr` star/polygon (`sy`, `pt`,
  `or/os`, `ir/is`, `r`, `d`, exact sharp points at roundness 0), `solid` (`ty:1`
  `sw/sh/sc` rect in layer coords), `text` (`ty:5`, first text document string/size/
  color/font).
- **Trim path (`tm`)**: lottie-web normalization `s,e *= 0.01`, `o=(offset % 360)/360`
  added, values >1/>2 wrapped, rounded to 1e-4, swapped if `s>e`; full/empty and
  arc-length sub-polyline trimming (periodic wrap for closed contours; `m:2`
  sequential over shapes, `m:1` per shape).
- **Repeater (`rp`)**: cumulative per-copy `R(r*i) · S((s/100)^i) · T(p*i)` around
  anchor, `so`/`eo` opacity interpolation, `c` copies, `o` offset (simplified
  linear-repeater model; sees the common `[shapes..., tr, rp]` pattern).
- **Opacity**: layer `ks.o` × group `tr.o` chain × paint `o` × color alpha, clamped.
- **Text**: emitted as a DrawList `text` item; the Python player rasterizes it with
  Pillow's default font (baseline-left at the transformed origin; rotation is not
  applied to glyphs). `.rscene` export emits a `TEXT` directive. Missing Pillow falls
  back to opaque marker rectangles (documented degradation).

### Bodymovin track mattes (`tt` / `td`) — supported

Convention verified against lottie-web `SVGRendererBase` / `CVBaseElement`:
- In Bodymovin `layers[0]` is the **top-most** layer. A **target** layer carries
  `tt: <mode>` (1–4). Its **matte source** is the layer with `ind == tp` when the
  optional `tp` field is present, otherwise the **immediately preceding layer in the
  composition's `layers` array** (`i - 1`, the layer directly above the target, which
  normally carries `td: 1`).
- `td: 1` layers (and any layer consumed as a matte source, including all flattened
  precomp descendants of a matte-source precomp layer) are marked `matte_only` and are
  **not drawn in normal z-order** — they are consumed only by their target layer.
- At evaluation each matte target layer is emitted as one DrawList item
  `{"type":"matte","mode":1..4,"target_items":[...],"matte_items":[...]}` at the
  target's normal z-position (precomp targets group all descendant ops).
  The Python player rasterizes target and matte layers into separate premultiplied
  float canvases with the same C rasterizer (own transform/parent/shape/opacity/trim/
  gradient evaluation), applies the matte in C, then composites the resulting layer
  over the main canvas (`source-over`). Animated matte layers move frame-by-frame.

Exact matte formula (matte straight RGBA in 0..1, `ma` = matte alpha,
`luma = 0.2126*R + 0.7152*G + 0.0722*B` Rec.709; transparent matte pixels have
`RGB=0, ma=0`):

```
mode 1 (alpha)          factor = ma
mode 2 (inverted alpha) factor = 1 - ma
mode 3 (luma)           factor = luma * ma          # coverage-weighted; outside=0
mode 4 (inverted luma)  factor = 1 - luma * ma      # transparent outside -> 1
target_premul_rgba *= factor                        # preserves straight RGB color
```

C API:
- `lottie_apply_matte_float(float *target, const float *matte, w, h, mode)` — premultiplied
  float canvas version used by the player (multiplies all 4 premul channels by `factor`,
  so un-premultiplied colors stay unchanged and `rgb <= alpha` invariant holds).
- `lottie_apply_matte_rgba(uint8_t *target_rgba, const uint8_t *matte_rgba, w, h, mode)` —
  straight-alpha RGBA8 API with exact integer math:
  `target_alpha' = round(target_alpha * factor / 255)`, RGB unchanged; mode 3/4 use
  `luma = (2126*R + 7152*G + 722*B)/10000`, `factor = round(luma * A / 255)`.
- `lottie_canvas_composite_over(float *dst, const float *src, w, h)` and
  `lottie_canvas_from_rgba8(...)` support offscreen matte compositing.

### Bodymovin gradients (`gf` / `gs`) — supported

- `ty: "gf"` (gradient fill) / `"gs"` (gradient stroke); `t`: 1 = linear, 2 = radial;
  `s` start point (radial center), `e` end point (linear end; radial radius =
  `|e - s|`); `s`/`e` may be keyframed (standard property tracks).
- Stops `g = {"p": N, "k": <property>}`: the `k` array is flat
  `[pos0, r0, g0, b0, pos1, r1, g1, b1, ...]` for `N` color stops (positions/colors
  0..1), optionally followed by alpha stops as `[pos, alpha]` pairs. Animated stop
  arrays (keyframed `g.k`) are compiled as a variable-length array track and linearly
  interpolated per component. Color and alpha stops are interpolated independently
  (matching lottie-web's two-gradient mask model); missing alpha stops = alpha 1.
  Stops are sorted by position and positions clamped to `[0,1]`.
- Shader: linear `u = ((p-s)·(e-s))/|e-s|²`; radial `u = |p-s|/|e-s|`; `u` clamped to
  `[0,1]` (pad spread); piecewise-linear RGBA interpolation between stops.
- Paint opacity = layer opacity × group `tr.o` chain × gradient `o` (0–100) × stop
  alpha × geometric coverage (winding fill or distance-field stroke). Fill rule `r`
  (1 nonzero / 2 evenodd) applies to `gf`; `gs` uses stroke `w`, `lc`, `lj`, `ml`.
- Group/layer/repeater transform matrices are applied to the `s` and `e` endpoints
  (gradient axis rotates/scales with the shape). Radial gradients under non-uniform
  scale approximate the ellipse with the transformed endpoint distance.
- C API: `lottie_fill_gradient_rgba(...)` and `lottie_stroke_gradient_rgba(...)`
  (stop arrays `[pos,r,g,b]*N` and `[pos,a]*M`).
- `.rscene` bridge approximation: gradient fills use the interpolated stop color at
  `u = 0.5` (solid), gradient strokes are not mapped; gradient highlight (`h`/`a`
  radial highlight) is ignored.

### Honest limitations (Lottie)

- **Layer masks** (`hasMask` / `masksProperties`, separate from `tt`/`td` track
  mattes), effects (`ef`), image layers (`ty:2`), audio layers (`ty:6`), camera
  layers and expressions are not rendered; the compiler records warnings in
  `ir["warnings"]`. (`data.json` has 3 layer masks that are still ignored; track
  mattes `tt`/`td` and gradients `gf`/`gs` ARE supported now.)
- Merge paths (`mm`) are ignored (shapes still render un-merged; 2 fixtures warn).
- Gradient radial highlight (`h`/`a`) ignored; gradient spread is pad/clamp only.
- Stroke joins: round-join distance field used (miter/bevel differences approximated);
  line caps 0 butt / 1 round / 2 square implemented; dash (`ds`) ignored.
- Text layout/kerning/alignment is approximate (single Pillow default font; no glyph
  outlines from Lottie font tables).
- 3D layer rotations other than `r`/`rz` are flattened to 2D.

## Rasterizer (`raster.c` → `lottie_raster.so`)

Premultiplied float RGBA canvas, deterministic, no globals, bounds-checked:

- `lottie_fill_rgba(canvas, w, h, xy, poly_counts, npolys, r, g, b, a, evenodd)` —
  4×4 supersampled scanline winding fill (nonzero or even-odd, multiple contours/holes,
  half-open edge rule). Example: 1080×1080 Lottie frame in ~20 ms in pure C.
- `lottie_stroke_rgba(canvas, w, h, xy, npts, closed, r, g, b, a, width, cap, join)` —
  segment distance field with max-coverage union (round joins), butt/round/square caps.
- `lottie_fill_gradient_rgba(...)` / `lottie_stroke_gradient_rgba(...)` — per-pixel
  linear/radial gradient evaluation (`u` from transformed `s`/`e`) with piecewise
  color + alpha stop interpolation over winding/distance coverage.
- `lottie_apply_matte_float(...)` (premultiplied float canvas, modes 1–4),
  `lottie_apply_matte_rgba(...)` (uint8 straight alpha, exact integer formula),
  `lottie_canvas_composite_over(...)`, `lottie_canvas_from_rgba8(...)`.
- `lottie_canvas_to_rgba8` (straight alpha or flattened over background) and
  `lottie_canvas_to_rgb24` (flattened) conversions.
- All emitted DrawList coordinates/colors/widths are quantized to 16.16 fixed point at
  the IR→raster boundary. `ensure_raster_lib()` rebuilds `lottie_raster.so` when
  `raster.c` is newer.

Render performance observed on the devbox: `AndroidWave` 400×400 ~12 ms;
`9squares` 180×180 ~4 ms; `data.json` 1820×275 ~90 ms (eval+raster); `Boat_Loader`
1334×1600 ~0.3 s/frame.

## `<Lottie>` runtime (`player.py`)

`LottieAnimation(source, playback_rate=1.0, loop=True, speed=None, frame_offset=0.0)`
- `speed` is an alias for `playback_rate`.
- Timeline frame 0 maps to Lottie in-point `ip`; `local = ip + frame·playback_rate + offset`.
- `loop=True` (Remotion default) wraps relative time into `[ip, op)`.
- `loop=False` clamps into `[ip, op - 1/65536]` (holds last visible frame).
- `evaluate(frame_q16)` / `evaluate_at_frame(frame)`, `render_rgba`, `render_rgb24`,
  `width/height/fps/duration_in_frames/duration_in_seconds/metadata`.

`evaluate_frame(ir, frame_q16, playback_rate_q16=65536, frame_offset_q16=0, loop_behavior="none")`
is the pure core; `loop_behavior`: `"none"`, `"loop"`, `"hold_last"` (clamp both ends),
`"hold_first"` (freeze at `ip`). No state is mutated between calls, so frames can be
evaluated in any order with bit-identical DrawLists and pixels (tested).

`render_still_png(source, frame, out_png, background=None, ...)` → exact Lottie `w×h`
PNG (no clamping); `background=None` keeps straight alpha RGBA, `(r,g,b)` (0–255 or
0–1) flattens onto an opaque background.

`render_video(source, out_mp4, fps=None, scale=1.0, background=(255,255,255), crf=20)`
→ evaluates frames `[0, durationInFrames)` and pipes raw **RGB24** into
`ffmpeg -nostdin -f rawvideo -pix_fmt rgb24 -s WxH -r FR -i pipe:0 -c:v libx264 -pix_fmt yuv420p -crf 20`.
No raw frames touch disk; `fps` defaults to the exact rational Lottie `fr_num/fr_den`.

### `.rscene` bridge (native Rattle ELF)

`lottie_to_rscene_at_frame(ir, frame_q16, background=(0,0,0), ...) -> str` maps the
evaluated DrawList to the v5 `.rscene` DSL (`RSCENE`, `RENDER raw 0 1`, `CONFIG`,
`BG`, `RECT`, `CIRCLE`, `STAR`, `TEXT`):
- fill ellipse → `CIRCLE`; rect/solid → `RECT` (including corner radius);
  star → `STAR`; text → `TEXT`; arbitrary bezier fills → horizontal scanline-strip
  `RECT` approximation; strokes are not mapped in `.rscene` (full stroke fidelity lives
  in the LottieIR C rasterizer).
- Gradient fills are approximated with their `u=0.5` interpolated solid color;
  gradient strokes are not mapped. Track matte items are flattened to their unmatted
  target content in `.rscene` (matte buffers require the LottieIR rasterizer).
- Rattle geometry coordinates/colors are 8-bit integers, so positions are rounded.
- `render_rscene_with_native(...)` feeds the scene into `build/remotion-rattle`
  (tested: `rc == 0`, exact `w*h*3` raw bytes, non-blank).

Full arbitrary Bezier/trim/stroke fidelity uses the LottieIR + `lottie_raster.so`
path; the `.rscene` bridge exists to connect Lottie evaluation to the native Rattle
engine for shapes it can express directly.

## Rive `.riv` inspector (`rive_ir.py`)

Verified against upstream `rive-runtime` sources (`runtime_header.hpp`,
`runtime_object_reader.cpp`, `core/field_types/*.cpp`, `core/reader.h`):

- Header: `"RIVE"` magic, major/minor unsigned LEB128 varuints, `fileId` varuint64,
  ToC property-key varuint list terminated by 0, then 2-bit field-type indices packed
  into uint32le words (new word every 4 keys, bit 8 → reset).
- Object stream: `typeKey(varuint) (propertyKey(varuint) value)* 0`, field values:
  `0` uint varuint, `1` bytes/string (varuint length + bytes), `2` float32 LE,
  `3` color uint32 LE, `4` bool 1 byte.
- `rive_registry.json` was generated from the 369 generated `*_base.hpp` headers and
  `core_registry.hpp` of rive-runtime (304 object types, 692 property field ids) so
  the full stream can be walked and unknown keys reported with byte offsets.

`parse_riv(data, strict=False)` / `parse_riv_file(path)` returns:
- header fields + ToC,
- `objects_parsed`, `bytes_consumed/bytes_total`, `stream_complete`, `stream_error`,
- `artboards`: `{name, width, height, originX, originY, animations[], state_machines[]}`,
- `animations`: `{name, fps, duration, speed, loop, workStart, workEnd, enableWorkArea}`,
- `object_type_counts`, `keyframes` counts (`KeyFrameDouble`, `KeyFrameColor`,
  `KeyedObject`, `KeyedProperty`) and 8 `double_samples` + `linear_keyframe_scaffold()`,
- `supported` / `unsupported_scope` and warnings for non-7.x major versions.

Verified on real `vehicles.riv` (58,792 B): RIVE 7.0, fileId 2639, 15-byte header,
ToC `{160: 0}`, **3,939 objects parsed consuming exactly 58,792 bytes**, artboards
**Truck** 1920×1080 (`idle`, `curves`, `bounce`; state machine `bumpy`) and **Jeep**
1000×1000 (8 animations; state machine `weather`), 1,740 KeyFrameDouble + 29
KeyFrameColor records.

**Honest scope:** this module inspects/validates the container and extracts artboard/
animation/keyframe metadata only. It does **not** render Rive content, evaluate state
machines, skin bones/meshes, or play skeletal animation — those require the `rive-cpp`
runtime via FFI. `supported.scene_rendering/skeletal_animation/state_machine_evaluation`
are explicitly `False`.

## Verification (`test_lottie_p3.py`)

Run `python3 tools/lottie/test_lottie_p3.py` on the devbox (~15 s). It asserts:

1. 8 real public Lottie JSONs (downloaded from `airbnb/lottie-web`,
   `airbnb/lottie-ios`, `airbnb/lottie-android` GitHub raw URLs; cached in
   `fixtures/real/`) + 5 synthetic edge-case fixtures.
2. Exact metadata for every real file + `compile_lottie_json` dict/bytes/str/path
   equivalence + LIR1 binary SHA-256 round-trip and byte-stable re-serialization.
3. Out-of-order vs sorted frame evaluation `[10,0,5,3,20,1]` and tail frames →
   identical DrawList SHA and pixel SHA for all 8 real Lotties (stateless proof).
4. Synthetic semantics: cubic-bezier temporal easing vs an independent Newton/bisection
   reference + rotation/scale/anchor/group transform; bezier path/animated color/
   opacity bounds; trim-path monotonic pixel growth + arc-length; repeater/precomp/
   solid/parent hierarchy bboxes; text layer; star/split-position/hold keyframe.
5. Real Lottie renders: non-blank content fraction, distinct pixel SHA across 3 frames,
   exact canvas dims; sample PNGs saved to `/tmp/p1_lottie_test_out/`.
6. Video: `ffprobe -count_frames` exact frame count/dims/fps/pix_fmt, size > 10 KB,
   decoded middle frame non-blank (real `9squares` 180×180@30 176 frames and synthetic
   `trim_path` 128×128@30 40 frames).
7. `.rscene` bridge → native `build/remotion-rattle` ELF: `rc == 0`, exact byte count,
   non-blank; CIRCLE/RECT/STAR/TEXT directives.
8. Rive parser on real `vehicles.riv` + malformed/truncated inputs raising
   `RiveParseError` and graceful non-strict `stream_error`.
9. Track mattes: modes 1–4 pixel checks (alpha/inverted alpha/luma/inverted luma,
   circle area within 5%, matte source not drawn normally, matte color not leaked),
   animated matte centroid shift (~80 px), precomp matte source consumption, C
   uint8 matte integer-math table, and `/tmp/p1_lottie_test_out/mattes_modes.png`
   4-quadrant composite.
10. Gradients: linear quarter/midpoint RGB checks (midpoint ≈ (128,0,128)), radial
    center/outer/corner checks, rotated-group axis rotation, alpha stops, animated
    `s`, `gf` on bezier `sh`, `gs` stroke ring, `.rscene` approximation, and
    `/tmp/p1_lottie_test_out/gradients_linear_radial.png` composite.

### Fixture sources

Real Lottie JSONs (HTTP 200 verified at download time):
- `airbnb/lottie-web` `demo/bodymovin/data.json`
- `airbnb/lottie-ios` `Tests/Samples/{9squares_AlBoardman,Boat_Loader,LottieLogo1,PinJump,Watermelon}.json`
- `airbnb/lottie-android` `sample/src/main/assets/{AndroidWave,HamburgerArrow}.json`

Real Rive asset: `https://cdn.rive.app/animations/vehicles.riv` (58,792 B).
Synthetic fixtures are regenerated deterministically by `gen_synthetic_fixtures.py`.
