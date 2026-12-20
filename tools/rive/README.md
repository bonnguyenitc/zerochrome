# `@remotion/rive` Phase-1 — Rive `.riv` reader, `RiveIR`, deterministic evaluator

Pure-Python + small C rasterizer implementation that parses real Rive `.riv`
runtime binaries, compiles artboards to a flat pointer-free `RiveIR` (binary
`RIVIR1`), evaluates linear animations at fixed-step `frame_q16`, and renders
anti-aliased frames (stills, MP4, and a coarse `.rscene` bridge into the native
Rattle ELF).

Everything here is written fresh for this worker — no dependency on `tools/lottie/`.

## Files

| Path | Purpose |
|---|---|
| `riv_reader.py` | Exact `.riv` binary reader + artboard object-graph importer + minimal `.riv` encoder (round-trip tests) |
| `rive_ir.py` | `RiveIR` compiler, `RIVIR1` binary serializer/deserializer, stateless fixed-step evaluator (`evaluate_artboard`) |
| `rive_runtime.py` | `@remotion/rive`-style API: `load_riv`, `get_rive_metadata`, `get_artboard_size`, `RiveAnimation`, `render_still_png`, `render_video_mp4`, `rive_to_rscene_at_frame`, `run_rscene_native` |
| `rive_cpp_ffi.py` | Honest `rive-cpp` FFI feasibility report + documented C ABI contract / fixed-step wrapper skeleton (not built) |
| `c/rive_raster.c` | Deterministic anti-aliased 2D rasterizer (fills nonzero/even-odd, strokes, solid/linear/radial gradients, source-over alpha) — compiled on demand to `build/librive_raster.so` |
| `fixtures/*.riv` | 12 real `.riv` files cached from `rive-app/rive-runtime` (`MANIFEST.json` records source URLs + SHA-256) |
| `fixtures/defs_cache/definitions.json` | Official Core schema extracted from 370 generated `*_base.hpp` headers + `core_registry.hpp` property type table (loaded dynamically at runtime) |
| `fixtures/cache/` | Cached GitHub API tree listing + repo provenance (no network needed at test time) |
| `test_rive_p3.py` | Full verification suite (run on devbox: `python3 tools/rive/test_rive_p3.py`) |

## `.riv` format facts (verified against official `rive-app/rive-runtime` sources)

Note: `rive-app/rive-cpp` and `rive-app/rive` now redirect to **`rive-app/rive-runtime`**
(default branch `main`; tree SHA recorded in `fixtures/cache/repo_info.json`).

* Header (`include/rive/runtime_header.hpp`): `"RIVE"`, varuint major (7),
  varuint minor, varuint `fileId`, varuint property-key list terminated by `0`,
  then 2-bit field ids packed 4-per-LE-uint32 (index into the key list).
* Objects (`src/importers/runtime_object_reader.cpp`): varuint `typeKey`, then
  `(varuint propertyKey, value)` pairs terminated by `0`.
* Value encodings (`src/core/field_types/*`): `uint`/`id` = LEB128 varuint;
  `int` = zigzag varuint; `double` = 4-byte little-endian float32 (NOT varint);
  `color` = 4-byte LE uint32 **ARGB `0xAARRGGBB`** (verified in `color.cpp`
  `colorRed = (0x00ff0000 & v) >> 16`, `colorAlpha = v >> 24`, and empirically:
  decoded fills have alpha `0xFF` in the top byte); `bool` = 1 byte; `string` =
  varuint length + UTF-8; `bytes` = varuint length + bytes; `id` fields are
  flat indices into the artboard object slot table.
* Artboard runs (`src/file.cpp`, `src/component.cpp`, `artboard_importer.cpp`):
  `Artboard` starts a run and is **slot 0**; every subsequent `Component`
  subclass, `KeyFrameInterpolator` subclass and `BindableProperty` subclass in
  stream order claims the next slot. `parentId`, `objectId` and `interpolatorId`
  all index this slot table. Validated on all 12 fixtures: **0 constraint
  violations across 4000+ references** (every parent is a ContainerComponent of
  the right kind, every keyed target supports the keyed property, every
  `interpolatorId` resolves to an interpolator slot).
* Artboard origin: `ArtboardBase::m_OriginX/Y = 0.0` (most files omit the
  property → top-left origin; files with explicit `0.5` are centred). Rendering
  maps artboard coords to pixels with `+ (width*originX, height*originY)`
  (`Artboard::origin()` / `artboardTransform[4..5]`).
* Draw order: `Artboard::sortDrawOrder` sets `m_FirstDrawable = lastDrawable`
  and walks `prev`, i.e. drawables are drawn in **reverse slot order** (last
  serialized drawable = rearmost background, first = frontmost). Paints of a
  shape draw in forward child-slot order.
* Animation defaults: `LinearAnimation.fps = 60`, `duration = 60` (frames),
  `speed = 1.0`, `loopValue = 0` (oneShot), `enableWorkArea = false`. There is
  no fps property on `Artboard`; metadata `artboard.fps` reports the Rive default
  60 and every animation's fps comes from `LinearAnimation.fps`.
* Loop modes (`include/rive/animation/loop.hpp`): `0` oneShot clamp, `1` loop
  modulo (`positiveMod`), `2` pingPong triangle. Work area `[workStart,
  workEnd]` replaces `[0, duration]` when `enableWorkArea` is true.
* Keyframes: `interpolationType == 0` = hold; otherwise `KeyFrameDouble` /
  `KeyFrameColor` interpolate linearly, or through the referenced cubic
  interpolator (`CubicInterpolator`/`CubicEaseInterpolator`: `x1,y1,x2,y2`,
  defaults 0.42,0,0.58,1; solves `Bx(t)=x`). Colour lerp is ARGB channel-wise
  with `std::lround` + clamp. Bool/uint/id/int hold at keyframe boundaries.
* Transforms (`Mat2D`): `local = T(x,y) · R(rotation) · S(scaleX,scaleY)`,
  `world = parentWorld · local`; opacity multiplies down the transform
  ancestor chain and into paints. Shape paints (`Fill`/`Stroke`) attach to
  their direct parent shape/artboard; paths belong to their nearest enclosing
  `Shape` ancestor. Gradient coords are in the shape's local space.
* Paths: `Rectangle`/`Ellipse`/`Triangle` parametric paths (origin defaults
  0.5) with Rive's "natural rounding" corner radius formula; `PointsPath`
  vertices `StraightVertex` (radius rounding), `CubicDetachedVertex`
  (`inRotation/inDistance/outRotation/outDistance`), `CubicMirroredVertex`
  (`rotation/distance`), `CubicAsymmetricVertex`; cubics flattened at 12
  subdivisions; `buildPath` logic ported from `src/shapes/path.cpp`.
* `Rectangle` corner radius alias: key `31` is `cornerRadiusTL` in the current
  schema (historically `cornerRadius`); `cornerRadiusTR/BL/BR` = keys
  161/162/163; `linkCornerRadius` default true.
* Legacy aliases: property keys `9`/`10` (`xArtboard`/`yArtboard`) write `x`/`y`.

## Public API summary

```python
import rive_runtime as rr

f = rr.load_riv("fixtures/coin.riv")          # -> RiveFileIR (.ir, .riv, .sha256)
md = rr.get_rive_metadata("fixtures/coin.riv")  # artboards/animations/state_machines/versions
w, h = rr.get_artboard_size("fixtures/coin.riv")

anim = rr.RiveAnimation("fixtures/coin.riv", artboard=0, animation="Vertical",
                        playback_rate=1.0, loop=True)
rgba = anim.render_at_frame(5)                # RGBA8 bytes, pixel dims = ceil(w) x ceil(h)
rgb  = anim.render_at_frame_rgb24(5, background=(0, 0, 0))

rr.render_still_png("fixtures/juice.riv", 30, "/tmp/p3_rive_out/juice_f30.png",
                    artboard=0, animation="walk")
rr.render_video_mp4("fixtures/rocket.riv", "/tmp/p3_rive_out/rocket_press.mp4",
                    fps=60, duration_frames=60, artboard=0, animation="Press")
rr.probe_video("/tmp/p3_rive_out/rocket_press.mp4")

scene = rr.rive_to_rscene_at_frame(f.ir, 0, artboard=0, animation="Untitled 1")
res = rr.run_rscene_native(scene)             # native build/remotion-rattle ELF (rc=0, RGB24 bytes)
```

## Rasterizer notes (`c/rive_raster.c`)

* Fills: 4× vertical supersampling + analytic horizontal span coverage, nonzero
  and even-odd rules, multi-contour fills.
* Strokes: per-segment distance-field coverage (butt/round/square caps) with
  round discs stamped at interior joins. **Approximation:** miter/bevel joins
  render as round joins (no miter spikes); stroke thickness is scaled by
  `sqrt(|det(world)|)` when `transformAffectsStroke` is true.
* Gradients: exact per-pixel linear/radial gradient at pixel centres with
  sorted colour stops (straight sRGB lerp); alpha composited source-over in a
  float canvas; `rc_get_rgb24` composites over black.
* Fractional artboard dimensions round **up** to whole raster pixels
  (`artboard_pixel_size`); most fixtures are integer-sized. `render_video_mp4`
  pads odd dimensions by 1 px for libx264/yuv420p and reports encoded dims
  (`width`/`height`) plus `source_width`/`source_height`.

## Scope / known limitations (honest)

Implemented: vector artboards (Shape/Node/Path hierarchy, parametric shapes,
Vertices, PointsPath, Fill/Stroke, SolidColor, Linear/Radial gradients,
GradientStop), `LinearAnimation` keyframes (double/color/bool/uint/id),
linear/hold/cubic-Bezier easing, loop modes, work area, opacity, transforms,
artboard background fills, deterministic fixed-step evaluation, binary IR.

Not implemented (Phase-2 / out of scope): state machines (only names are
exposed), skeletal bones/skins (e.g. `coin.riv` `Vertical` animates a bone and
therefore changes the draw list but not the skinned pixels), text, image/audio
assets, clipping/layer masks, trim path/feather/path effects, blend modes other
than source-over (drawn as source-over), elastic interpolators (linear
fallback), data binding / view models (tk 7.2 files parse fine, no data-bind
runtime semantics), scripting, nested artboards, `Analyze` constraints/layout.
`rive-cpp` FFI is **not built** — see `rive_cpp_ffi.py` for the observed
blockers (missing Premake5, absent vendored deps, no OpenGL dev headers, no
renderer backend within the 20-minute time box) and the documented C ABI
contract a future wrapper would expose.
