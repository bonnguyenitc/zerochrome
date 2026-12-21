# `tools/tsx_compiler` — Tier A TSX/React compiler for `remotion-rattle`

Zero-browser (Tier A) compiler that turns genuine Remotion v4 `.tsx` compositions into
native Rattle `.rscene` scenes, rendered by the `build/remotion-rattle` ELF. An opt-in
Tier B plugin (`tier_b.mjs`) rasterizes arbitrary HTML/CSS with system headless Chrome
as an escape hatch — **Tier A never imports or launches any browser**.

Everything lives inside `tools/tsx_compiler/` (code, `node_modules`, fixtures, tests).
All files are ESM (`.mjs`, `"type": "module"`).

---

## 1. Pipeline

```
entry.tsx
  │  src/loader.mjs      TypeScript `ts.transpileModule` -> CommonJS + VM module loader
  │                      maps "react" -> runtime React shim, "remotion" -> Remotion API shim
  ▼
runtime React tree       src/runtime.mjs
  │  createElement -> virtual nodes; function components invoked directly
  │  hooks: pure per-frame render scope (see §3)
  │  Remotion: useCurrentFrame/useVideoConfig, Sequence/Series/Loop/Freeze
  │  frames, AbsoluteFill, Img, Video, Audio, delayRender barriers
  │  math: official `remotion` dist/cjs pure-JS modules (random, interpolate,
  │        Easing, spring, measureSpring, interpolateColors) or exact fallback
  ▼
host tree (div/span/img/text/audio/svg/native tags)
  │  src/style.mjs + src/tailwind.mjs   tailwind classes + inline style -> canonical style
  │  src/layout.mjs                     Yoga WASM Flexbox layout + op emission
  │  src/assets.mjs                     images and alpha video -> RGBA QOI, opaque video -> PPM, audio -> WAV
  ▼
Scene IR (plain JSON)  { width, height, fps, durationInFrames, frame, ops: [...], audioOps }
  │  src/compiler.mjs   irToRscene() -> .rscene directives (from=frame, dur=1)
  ▼
.rscene text -> build/remotion-rattle ELF (stdin `RENDER raw start end`) -> raw RGB24
  │  src/render.mjs    raw RGB -> PNG (zlib encoder) / ffmpeg -> MP4 (h264|vp9) / WAV
  ▼
still.png / out.mp4
```

### npm dependencies (installed inside `tools/tsx_compiler/node_modules`)

| package | version | role |
|---|---|---|
| `typescript` | 5.9.3 | real `.tsx`/`.ts` -> CommonJS transpile (`jsx: React`) |
| `yoga-layout` | 3.2.1 | real Flexbox layout engine (WASM, `setMeasureFunc` text measure) |
| `remotion` | 4.0.551 | Official animation math loaded from `dist/cjs/` |
| `@remotion/animation-utils`, `@remotion/captions`, `@remotion/noise`, `@remotion/paths` | 4.0.551 | Transform helpers, caption processing, seeded noise and SVG path operations |
| `@remotion/shapes` | 4.0.551 | Geometry factories for Tier A shape components |
| `@remotion/transitions` | 4.0.551 | Linear and spring timing functions, validation and optional WebGL programs |
| `@remotion/effects` | 4.0.551 | Optional effect factories and programs, installed by the shader package |
| `zod` | 3.25.76 (optionalDependencies) | real Zod v3 for composition `schema` validation; loaded lazily only when a TSX module imports `"zod"` / `"@remotion/zod-types"` |

If `remotion` cannot be resolved, `src/remotion_math.mjs` falls back to faithful internal
ports of the same algorithms.

> Note: `typescript@7` (native preview) does not expose `transpileModule` in its Node
> entry point, so `typescript@5.9.3` is pinned.

---

## Remotion compatibility

Run these commands from `tools/tsx_compiler` with Node 20+, npm, Python 3 and
FFmpeg 5.1+ with FFprobe, FFV1, QOI, APNG, GIF, libx264 and AAC. The example
[Signal.tsx](fixtures/Signal.tsx) uses two WebVTT cues, a path that draws itself,
a rotating star and two timeline markers. Inspect the cue change at frames 29 and 30.

```sh
npm ci
npm run parity
npm run test:parity
node cli.mjs markers fixtures/Signal.tsx --comp Signal
node cli.mjs ir fixtures/Signal.tsx --comp Signal --frame 30 --rscene
```

* `npm run parity` compares names exposed by the Tier A runtime with the installed
  [Remotion release](https://github.com/remotion-dev/remotion/tree/v4.0.551).
  It reports missing exports and fails for mismatched package versions. The
  `presentations` section compares the installed transitions package's export
  map with the actual TSX loader. It lists direct implementations, approximations
  and missing imports separately. Check `requiresSkia` for effects that use
  the optional preview bindings and `requiresWebGL` for the additional shader
  package. The `effects` section reports the installed version, runtime
  availability and number of import paths and effect factories.
  Run the report in the environment you render in.
  Add `-- --latest` to check the npm registry for a newer release without installing it.
  A matching export name alone says nothing about visual accuracy or supported props.
  `interactive` counts HTML and SVG elements. See `renderModeOnly` for APIs
  whose Studio or Player behavior is unavailable in an offline render.
* After installing `preview`, run `npm run check:remotion` for the compiler,
  preview and offline compatibility checks together. Append `-- --latest` to
  also check the registry. The preview suite uses Python 3 for a unified CLI test
  and renders the first, middle and last frames of the bundled examples with
  host fonts. Known missing APIs are reported without failing the test run.
* On macOS with Xcode Command Line Tools, `npm run check:mac` runs the
  export suite and decodes the H.264, HEVC and ProRes fixtures again with
  AVFoundation. ImageIO checks the format, size and pixels of PNG, JPEG
  and WebP stills. The video decoder checks eight frames at 24 fps, the color change
  halfway through the cut and 14,700 samples per channel at 44.1 kHz.
  FFmpeg with libx264 is required. The suite reports missing optional
  encoders as skips. Other checks do not require Swift.
* `npm run test:parity` checks compiled frame operations, shape geometry against
  upstream server-rendered SVG, timing, math and the bundled compositions.
  Media tests generate short local clips, verify decoded pixels and PCM samples,
  compare frame selection to the installed Remotion decoder and run the encoder
  against a mock Rattle executable. Tests for animated WebP, animated AVIF and
  transparent VP9 WebM require the corresponding FFmpeg codecs and report skips
  when unavailable.
  These tests work without a native executable. The optional preview suite below
  checks rendered pixels against the upstream transition canvas and decodes real
  video and audio. The Rattle suites still need a native Linux build.

| Area | Tier A behavior and boundaries |
|---|---|
| [Video](https://www.remotion.dev/docs/media/video) and [Audio](https://www.remotion.dev/docs/media/audio) | Import from `@remotion/media` or use the legacy `remotion` aliases. Local media uses the enclosing sequence clock, including speed changes, trims and loops. |
| [AnimatedImage](https://www.remotion.dev/docs/animatedimage) and [CanvasImage](https://www.remotion.dev/docs/canvasimage) | Local images support alpha, explicit dimensions and `fill`, `contain` and `cover`. The image decoders available in FFmpeg determine format support. |
| [Captions](https://www.remotion.dev/docs/captions/serialize-vtt) | Import the official SRT and WebVTT parsers, serializers and page helpers. The composition controls cue layout and typography. |
| [Shapes](https://www.remotion.dev/docs/shapes) and paths | The 11 shape components use upstream geometry and Tier A SVG paint. `pathStyle`, `hidden`, `from` and `durationInFrames` are supported. Use `evolvePath()` for dashed path animation. |
| [Solid](https://www.remotion.dev/docs/solid) | A sized color layer with optional timing. Install the preview package for cropping and custom 2D effects. |
| [HtmlInCanvas](https://www.remotion.dev/docs/remotion/html-in-canvas) | Paint Tier A children as a group, apply [canvas effects](#canvas-effects) and composite the result back into the scene. |
| [Marker](https://www.remotion.dev/docs/marker) | Metadata only. The `markers` command expands every frame to find conditional markers, combines identical records and sorts by composition frame. This does not create a Studio UI. |
| [Artifact](https://www.remotion.dev/docs/artifact) | Emit text, bytes or a thumbnail from a specific frame. See [how to export files](#export-files-with-a-render). |
| [TransitionSeries](https://www.remotion.dev/docs/transitions/transitionseries) | Overlaps, edge transitions, overlays and [progress hooks](https://www.remotion.dev/docs/transitions/use-transition-progress). Timing and local frame values are compared against Remotion in `test:parity`. |
| [Interactive](https://www.remotion.dev/docs/interactive) | Render the 35 HTML and SVG elements and [custom timed components](#timed-components). Studio controls and source editing are unavailable. |
| Rendering context | `getStaticFiles()` snapshots local files once per session. `getRemotionEnvironment()` and `useRemotionEnvironment()` report rendering. `useDelayRender()` uses the compiler barrier. `useCurrentScale()` and `usePixelDensity()` return 1 at logical resolution. |

Tier A does not emulate the browser, the Studio editor or the full effects API.
The upstream packages retain their own licenses.

## Browser-free previews

To see a TSX composition before building Rattle, run the following inside
`tools/tsx_compiler`. Install the compiler dependencies with `npm ci` first.

```sh
npm ci --prefix preview
node cli.mjs preview fixtures/Signal.tsx --comp Signal --out out/trace.png --frame 30
node cli.mjs preview fixtures/Signal.tsx --comp Signal --out out/signal.mp4
node cli.mjs preview fixtures/Signal.tsx --comp Signal --out out/reply.webm --frames 30-60 --muted
node cli.mjs preview fixtures/Aperture.tsx --comp Aperture --out out/aperture.mp4
npm test --prefix preview
```

`preview` shares the compiler's TSX execution, layout, media clocks, image assets
and audio windows. It draws the resulting frames on a CPU Skia canvas with
`@napi-rs/canvas`. This package has a separate lockfile. Previews and 3D
transitions require a platform supported by its native bindings.
Movies require FFmpeg and FFprobe. Skia can encode stills directly.

From the repository root, the unified CLI accepts the output path as its second
positional argument. It needs Python 3 in addition to the dependencies above.

```sh
packages/cli/bin/remotion-rattle preview tools/tsx_compiler/fixtures/Signal.tsx build/clip.mp4 --comp Signal --frames 10-50
packages/cli/bin/remotion-rattle render tools/tsx_compiler/fixtures/Signal.tsx build/clip-hevc.mp4 --comp Signal --engine skia-preview --codec h265 --crf 20
packages/cli/bin/remotion-rattle still tools/tsx_compiler/fixtures/Signal.tsx build/cover.webp --comp Signal --engine skia-preview --frame 30 --quality 90
```

Ranges are end-exclusive. Audio starts relative to the selected range, including
trimmed clips and delayed tracks. Video is streamed to FFmpeg, then checked for
dimensions, codec, pixel format, packet count and audio before replacing an existing output. The JSON result
identifies this backend as `skia-preview`. PNG results include both the file
digest (`png_sha256`) and a digest of the uncompressed, straight RGBA pixels
(`raw_sha256`). A `<Still>` can be sampled at any nonnegative safe frame index
with a representable end. Movies stay within the resolved composition range.

Skia text metrics, sampling, blur, glow and antialiasing may differ from Rattle.
Skia uses local font paths, including Windows drive paths. On macOS the CLI
looks for Arial and Courier New in the system's supplemental fonts. Use
`--font-sans`, `--font-sans-bold`, `--font-mono` or `--font-mono-bold` to
select matching TTF files across machines.
The preview rejects native `noise` and `mesh3d` operations and decoded images
larger than 256 MiB. The unified CLI defaults to native Rattle for `render`
and `still`. Pass `--engine skia-preview` for a TSX entry on macOS. This
uses one CPU worker. Native binary, GPU and motion blur flags are incompatible.

[Aperture.tsx](fixtures/Aperture.tsx) animates three dials. At frame 54 a
clock wipe starts. At frame 108 an iris opens. Each reveal takes 18 frames.
Pass `--props '{"variant":"push"}'` for a push cut that zooms around the
center of the dial and flashes at frame 63. Pass `--props '{"variant":"3d"}'`
to see a cube followed by a vertical flip.

The preview tests compare Remotion's canvas presentations with compiled frames
for fades, push cuts, clock wipes, irises, four slide directions and eight wipe directions. They check
nine points per transition, allowing two levels per color channel and excluding
partially covered clip edges. Each frame must include at least 97% of its pixels.
These two-color scenes isolate coverage and timing. They do not establish
pixel equality for arbitrary overlapping layers, text or native rendering.

### Export formats

Skia infers H.264 for `.mp4`, VP9 for `.webm` and ProRes 422 HQ for `.mov`.
Use `--codec` to choose another codec in the same container. Each encoder
must be present in the local FFmpeg build. Audio is included when the
selected frames contain tracks and `--muted` is absent.

| File | Codec | FFmpeg video encoder | Audio | CRF range (default) |
|---|---|---|---|---|
| MP4 | `h264` | libx264 | AAC | 0–51 (16) |
| MP4 | `h265` | libx265, tagged hvc1 | AAC | 0–51 (20) |
| MP4 | `av1` | libsvtav1 at 64×64 or larger, or libaom-av1 | AAC | 0–63 (28) |
| WebM | `vp8` | libvpx | Opus | 4–63 (10) |
| WebM | `vp9` | libvpx-vp9 | Opus | 0–63 (24) |
| MOV | `prores` | prores_ks | 16-bit PCM | None |

- H.264 and HEVC require even dimensions with `--pixel-format yuv420p`.
  They and VP9 use `yuv444p` automatically for odd dimensions.
  ProRes defaults to `yuv422p10le`. For ProRes 4444, select
  `yuv444p10le` or `yuva444p10le`. FFprobe may report 12-bit decoded
  planes. The preview compositor draws an opaque background.
- Use `--frame` with `.png`, `.jpg`, `.jpeg` or `.webp`. Set `--quality`
  from 0 to 100 for JPEG (default 90) or WebP (default 85). Stills do
  not need FFmpeg image encoders. Media in the input may still need decoding.
- `--scale 0.5` halves both output dimensions after drawing the frame.
  The logical dimensions and thumbnail artifacts stay unchanged.
  Source and output canvases are limited to 33,554,432 pixels each.
- For Mac apps using AVFoundation, choose H.264 MP4 or ProRes MOV.
  WebM export and verification use FFmpeg. A Mac can encode WebM even
  when its system decoder cannot play that container. The exporter asks
  FFmpeg to use stable track IDs to avoid changes on otherwise identical
  repeat exports. Encoded bytes can still differ across encoder versions.

### Shader transitions

To use all 21 [built-in presentations](https://www.remotion.dev/docs/transitions/presentations/)
from 4.0.551, install the compiler, preview and shader packages. The shader
package requires Node 22.13+ and a platform with a working
[`@drawcall/webgl`](https://github.com/drawcall-ai/webgl) binding. It runs WebGL2
on the CPU. The two existing packages do not install this dependency.

```sh
# Inside tools/tsx_compiler, after npm ci and npm ci --prefix preview
npm ci --prefix shaders
npm test --prefix shaders
node cli.mjs preview fixtures/Relief.tsx --comp Relief --out out/relief.mp4
```

[Relief](fixtures/Relief.tsx) runs through 12 effects in 18 seconds. Each
transition has a timeline marker. Add `--props '{"audio":"/absolute/path/to/track.wav"}'`
to use a local soundtrack. The presentations accept their standard subpath
imports and options, for example `import {ripple} from '@remotion/transitions/ripple'`.

| Package installed | Direct presentations added |
| --- | --- |
| Compiler | Clock wipe, fade, iris, none, push cut, slide, wipe |
| Preview | Cube, flip |
| Preview and shaders | Blur slide, book flip, cross zoom, crosswarp, dissolve, dreamy zoom, film burn, linear blur, ripple, swap, zoom blur, zoom in/out |

During an overlap, ZeroChrome paints each sequence into a separate transparent
Skia surface and passes both to the installed Remotion program. The same output
is available to the preview in memory and to native scene files as QOI.
Effects use one CPU WebGL context per process. Use axis-aligned parents, Skia
layers and source surfaces up to 16,777,216 pixels. Earlier overlaps feed into
later ones, using the incoming sequence clock. The optional `effects` array
processes the blended frame once, or the visible side for single-sided holds.
Custom transition callbacks and motion blur are unsupported.

When the bindings load, `npm run check:remotion` includes the shader tests.
The comparison runs 84 full 96×64 frames, including endpoints and repeated
seeks. The reference process feeds independent asymmetric RGBA textures into
Remotion directly. Both processes use the same software WebGL backend.
Browser DOM capture and GPU differences are outside this comparison.

### Canvas effects

Install `preview` and `shaders` as above to use [Remotion effects](https://www.remotion.dev/docs/effects).
The TSX loader accepts the package root and all 91 effect subpaths in 4.0.551.
The tests render each of the 92 factories twice, seeking in opposite orders.
They check that the frames are distinct and repeatable on the software backend.

```tsx
import {HtmlInCanvas, Solid} from 'remotion';
import {duotone} from '@remotion/effects/duotone';
import {vignette} from '@remotion/effects/vignette';

export const Card = () => (
  <HtmlInCanvas width={480} height={300} effects={[
    duotone({darkColor: '#101f47', lightColor: '#ffd588'}),
    vignette({amount: 0.38}),
  ]}>
    <Solid width={480} height={300} color="#f8a46e" />
  </HtmlInCanvas>
);
```

Try the animated [Cala postcard](fixtures/Cala.tsx) with and without the
`print` prop to switch the duotone pass on and off.

```sh
node cli.mjs preview fixtures/Cala.tsx --comp Cala --out out/cala.mp4 --props '{"print":true}'
```

- Pass `effects` to `HtmlInCanvas`, `Solid`, shapes, `Img`, `CanvasImage`,
  `AnimatedImage` or local `Video`. Enabled effects run in array order.
  `effectsOutputSize={{width, height}}` sets the working resolution.
  The result returns to the original display size.
- `HtmlInCanvas` captures the supported Tier A layout and can nest. Use
  `pixelDensity` for extra samples and `growBounds` for padding around the
  content. Use axis-aligned parents and at most 16,777,216 pixels per surface.
  Crop values such as `cropLeft={0.2}` clear a fraction of the output on that side.
- With just the preview bindings, you can use synchronous 2D
  `createEffect` and `createEffectImplementation` callbacks. For each frame
  the renderer calls `onInit` (which must return a cleanup function), then
  `onPaint` and cleanup, then applies the effects. Draw the captured pixels
  with `canvas.getContext('2d').drawElementImage(element, 0, 0)` or use
  `elementImage` as a canvas source. The element exposes dimensions and a
  style object. Browser feature probes still report no native DOM support.
- Arbitrary DOM elements, asynchronous paint callbacks, custom WebGL programs
  and WebGPU are outside this implementation. The tests do not establish
  pixel equality with a browser or a hardware GPU.

## Export files with a render

Run this inside `tools/tsx_compiler` to save a movie with two caption cues
and an exact PNG of the first frame of the reply.

```sh
node cli.mjs preview fixtures/Signal.tsx --comp Signal --out out/signal.mp4 --props '{"exportFiles":true}'
```

[Signal.tsx](fixtures/Signal.tsx) emits `captions/signal.vtt` at frame 0 and
`poster.png` at frame 30. Only frames in the requested range can emit files.
Mount each filename once, including inside loops. For example, in a component
that calls `const frame = useCurrentFrame()`, use

```tsx
{frame === 30 ? <Artifact filename="poster.png" content={Artifact.Thumbnail} /> : null}
```

Import `Artifact` from `remotion`. Its content can be a UTF-8 string, a
`Uint8Array` or the current frame as a PNG, JPEG or WebP thumbnail. For native
JPEG and WebP thumbnails, FFmpeg needs the matching encoder. A thumbnail uses
the composition frame before video compression. In the renderer SDK it keeps the
original composition size even if the final still is scaled.

The TSX `preview`, `still` and `render` commands and the JS renderer SDK
save these files in `<output>.artifacts/`. If the directory exists, the next
render uses `.artifacts-2/`, then `.artifacts-3/` and so on. Check `artifactsDir`
and `artifacts` in the JSON or SDK result for the actual paths, frames and
byte counts. In-memory TSX stills return each file as a Buffer in `content`.
Compiled IR stores binary payloads as base64. Raw `.rscene` text contains no
file-writing instructions.

Use portable relative filenames with forward slashes. Absolute paths, traversal,
empty segments, device names and case-insensitive duplicates are rejected.
This is a narrower filename set than upstream. `downloadBehavior` is recorded
as metadata only. There is no serverless upload in this workflow.

## 2. CLI

```bash
node tools/tsx_compiler/cli.mjs compositions <entry.tsx> [--props JSON] [--json]
node tools/tsx_compiler/cli.mjs validate    <entry.tsx> [--json]
node tools/tsx_compiler/cli.mjs markers     <entry.tsx> --comp <id> [--props JSON]
node tools/tsx_compiler/cli.mjs preview     <entry.tsx> --comp <id> --out <image-or-movie> [--scale N] [--codec NAME]
                                            [--frame N | --frames A-B] [--muted] [--props JSON]
node tools/tsx_compiler/cli.mjs still       <entry.tsx> --comp <id> --out still.png [--frame N] [--props JSON]
node tools/tsx_compiler/cli.mjs render      <entry.tsx> --comp <id> --out out.mp4 [--props JSON]
                                            [--frames A-B] [--codec h264|vp9] [--concurrency N]
node tools/tsx_compiler/cli.mjs ir          <entry.tsx> --comp <id> [--frame N] [--props JSON] [--rscene]
```

Extra flags: `--rattle-bin <path>` (default `build/remotion-rattle`), `--asset-root <dir>`
(default `/` because compiler-generated asset paths are absolute), `--scene-out <file.rscene>`,
`--cache-dir <dir>` (asset cache, default `tools/tsx_compiler/.cache/assets`).
`--frames A-B` is `[A, B)` end-exclusive. `--concurrency N` allows up to N native
workers. Image-heavy movies split into smaller batches to keep the estimated
image cache within 256 MiB across workers, or one whole frame if it exceeds
that target. This estimate covers image files and decoded QOI buffers, excluding
the renderer's other allocations. A single FFmpeg process reads the raw chunks
in order. With multiple chunks, `--scene-out movie.rscene` saves numbered
scenes such as `movie.0.rscene` and `movie.1.rscene`.

Supported entry idioms:

1. **Standard Remotion Root** — `registerRoot(Root)` or `export const Root`, where `Root`
   returns `<Composition id component width height fps durationInFrames defaultProps/>`,
   optionally nested in [Folders](https://www.remotion.dev/docs/folder).
   Each composition lists its `folder` path. Read `FolderContext` during
   discovery and rendering for the current `folderName` and its slash-separated
   `parentName`. Both are `null` at the root.
2. **Config object** — default/named export `{ id, component, width, height, fps,
   durationInFrames, defaultProps }` (or an array of them / `export const compositions = [...]`).

`compositions`/`validate` print exact metadata. `validate` reports TypeScript/Runtime
errors with `file:line:column`.

---

## 3. Runtime semantics (deterministic, frame-oriented)

Every rendered frame re-expands the composition tree from scratch with `useCurrentFrame()`
set to that frame (Components are pure functions of the frame, matching Remotion's
rendering model). There is **no persistent hook state across frames**:

| hook | Tier A behaviour |
|---|---|
| `useCurrentFrame()` | top of the frame stack (local frame inside `Sequence`/`Series.Sequence`/`Loop`, frozen frame inside `Freeze`) |
| `useVideoConfig()` | `{ id, width, height, fps, durationInFrames, defaultProps, props }` |
| `useState` / `useReducer` | returns `[initial, noopSetter]` fresh per render |
| `useMemo(fn)` / `useCallback(fn)` | recomputed per render (`fn()` / `fn`) — deterministic |
| `useRef(v)` | fresh `{ current: v }` per render |
| `useEffect` / `useLayoutEffect` | **no-op** (effects never run; frame renders are pure) |
| `useContext` | reads active `<Context.Provider>` stack |
| `useId()` | deterministic counter reset per frame |
| `React.memo` / `forwardRef` | supported (function components) |
| class components | minimal support (`render()`, `this.props`) |

Remotion components (nested frame stack):

* `<Sequence from durationInFrames layout="absolute-fill"|"none" style>` starts at
  `from`. At normal speed children see `frame - from`. `playbackRate` changes
  the source clock, `durationInFrames` limits the source range, `trimBefore` offsets
  the local frame, `loop` repeats the selected range and `freeze` pins child time.
  Negative `from` works (`local = frame - from`), so a sequence can start pre-rolled.
  The default wrapper is a full-size flex row. `useVideoConfig()` reflects the local
  duration and any width and height overrides. `<Track>` defaults to no wrapper.
* `<Series.Sequence durationInFrames offset>` starts after the preceding clip's
  playback duration plus the offset. A negative offset can overlap two clips.
* `<Loop durationInFrames times>` repeats the source clock for the requested number
  of passes. `Loop.useLoop()` returns the innermost loop's zero-based iteration
  and duration, or `null` outside a loop.
* `<Freeze frame active={true|fn}>` pins the local clock when active. The
  requested frame is clamped on the composition timeline before converting
  back to sequence time. Negative starts and trims can change the result.
* [AbsoluteFill](https://www.remotion.dev/docs/absolute-fill) is a timed,
  full-size flex column. It merges `style` and `className`.
* `<Img src style>` accepts timing, width and height props. The asset
  resolves to lossless RGBA `.qoi` (converted via ffprobe/ffmpeg +
  JS QOI encoder) and drawn with `IMG` / `IMG_MASK` (rounded/circle mask) / `SPRITE`
  (rotation & scale from `transform`).
* `<CanvasImage>` decodes one frame. `<AnimatedImage>` selects the nearest
  timestamp and loops by default. Set `loopBehavior="pause-after-finish"` to
  hold the last frame or `"clear-after-finish"` to clear the image and keep
  its place in the layout. The containing sequence controls the start, trim,
  speed, freeze and end. With `loop` and no explicit duration, a trimmed
  animation repeats only its remaining frames. The loop uses the exact
  source duration even when it falls between output frames. Both components call `onError`
  for failed asset loads and throw if no handler is supplied. Set the
  `width` and `height` props to change the canvas size, and use `style` to
  place or scale it. With the preview bindings you can crop the canvas and
  use synchronous `onCanvasUpdated` callbacks. See [canvas effects](#canvas-effects).
* `<Video>`, `<Html5Video>` and `<OffthreadVideo>` use the source presentation
  timestamps, including variable frame rates. Set `transparent` to keep alpha
  in lossless QOI frames. For VP8/VP9 WebM with alpha, install FFmpeg with
  libvpx. Opaque frames use PPM. A numbered PPM directory uses one file per composition frame. Video
  without an explicit end holds its last image when playback finishes.
* `<Audio>`, `<Html5Audio>` and embedded video sound honor `muted`, `audioStreamIndex`,
  numeric or callback `volume` and the active clip range. Frozen clips are silent.
  Embedded audio keeps its start offset from the first video frame. Speed
  changes and loop boundaries split the audio within a frame. Changing gain
  is baked into one PCM track per simultaneous occurrence of the source so
  the mixer can reuse it across the render. A partial render starts its WAV at
  the requested composition frame. The encoder muxes AAC into the MP4.
* For both media types, `from` sets the start in the parent. `trimBefore` skips
  source frames and `durationInFrames` selects a source length. The earlier
  of that end and `trimAfter` wins. Legacy `startFrom` and `endAt` are also
  accepted. Numeric and callback `playbackRate` work with `loop`. A looping
  callback restarts by default, or use `loopBehavior="extend"` to keep counting.
* Local files only. Streams, pitch preservation at changed speeds
  and custom pitch are unsupported. Large clips require
  enough free space in the cache for all decoded frames.
* `staticFile(name)` resolves `<entryDir>/public/<name>`. `getInputProps()` returns
  `defaultProps` merged with `--props` overrides.
* [prefetch](https://www.remotion.dev/docs/prefetch) returns the source without
  its fragment from `waitUntilDone()` and performs no network I/O in render mode.
  [watchStaticFile](https://www.remotion.dev/docs/watchstaticfile) reports a
  Studio-only warning and returns a cancellable handle. [useBufferState](https://www.remotion.dev/docs/use-buffer-state)
  issues independent playback handles. Only `delayRender()` can stall an export.
* `MediaPlaybackError`, `absoluteFillSchema` and the two interpolation option
  validators come from the installed release. `Experimental.useIsPlayer()` returns
  false. Remotion's retired `Experimental.Clipper` and `Experimental.Null`
  throw their upstream removal errors.
* `delayRender()` / `continueRender()` / `cancelRender()` — synchronous barrier: pending
  handles after tree expansion throw a clear error; `cancelRender` throws immediately.
* Extension tags (Rattle-native, exported from `"remotion"` shim): `<Star>`, `<Glow>`,
  `<Noise>`, `<Mesh3D>` map directly to `STAR`, `GLOW`, `NOISE`, `MESH3D` directives.
  (`<Star>` rotation speed is not animated in the static per-frame model.)

### Timed components

Use the same timing props on `AbsoluteFill`, `Img`, `Interactive` elements
and components built with [Interactive.create](https://www.remotion.dev/docs/interactive-create).
Timing applies to the whole subtree. This progress bar appears at frame 12
and reaches its final width at frame 41.

```tsx
import {AbsoluteFill, Interactive, useCurrentFrame} from 'remotion';

const Progress = Interactive.create({
  Component: () => (
    <Interactive.Div style={{
      backgroundColor: '#4bd6aa', height: 14, width: 8 * (useCurrentFrame() + 1),
    }} />
  ),
});

export const Scene = () => (
  <AbsoluteFill style={{backgroundColor: '#122022'}}>
    <Progress from={12} durationInFrames={30} />
  </AbsoluteFill>
);
```

The default layout forwards dimensions and style to the child. With
`layout: 'absolute-fill'` the sequence owns the box and its dimensions
appear in `useVideoConfig()`. The legacy `Interactive.withSchema()`
adds timing only with `wrapInSequence: true`. Crop props become a CSS
inset on the forwarded style. Apply that style to a Tier A layout element.
The native clip follows rotation and reflection without the preview bindings.
SVG descendants share the surrounding SVG viewport.

The parity suite compares the hooks and visibility of 3,000 seeded nested
timelines at 16 frames each against React server rendering with the installed
Remotion package. It includes speed ramps, loops, trims, negative starts and
freezes. The visual output still follows the Tier A layout and SVG limits.

### Extended Remotion ecosystem

* **`calculateMetadata`** on `<Composition>` (sync or async): after `defaultProps` +
  `--props` are merged (and schema-validated), `await calculateMetadata({ props, defaultProps })`
  is called; returned `{ durationInFrames, width, height, fps, props? }` override the
  resolved composition metadata used by `compositions`, `validate`, `still`, `render`, IR
  `CONFIG`, and the SDK bridge. `compositions` / `resolveCompositions(inputProps)` are
  async for this reason.
* **`<Still id component width height fps defaultProps/>`**: listed with `isStill: true`
  and `durationInFrames: 1`; `still --frame N` renders the component with `useCurrentFrame()`
  = `N` (frame 0 by default). Works inside `<Folder>`.
* **Zod `schema`** on `<Composition>` (or config object): resolved props are validated with
  `schema.safeParse(mergedProps)` (defaults applied). Invalid props reject with a clear
  `Zod validation failed for composition "<id>": ...` error (CLI/bridge non-zero exit, no
  silent render). A `propsSchema` JSON Schema description (object/properties/type/
  minimum/maximum/default/required/format, `zColor()` → `format: "color"`) is attached to
  every composition descriptor.
* **`delayRender()` / `continueRender()` / `cancelRender()`**: the async render path
  (`still`, `render`, `ir`, SDK bridge) expands the tree; if `delayRender` handles are
  pending it waits for `continueRender(handle)` (polling, default timeout 1000 ms, override
  with `--delay-timeout N` / `RATTLE_DELAY_RENDER_TIMEOUT_MS`), then **re-renders** the tree
  with the freshly loaded data (up to 10 attempts), recording `barrierWaitMs` and
  `attempts` in render metadata. Unresolved handles fail with `delayRender() timed out...`;
  `cancelRender(err)` throws `ERR_RENDER_CANCELLED` before the native engine runs. The sync
  `renderSceneIR` API still throws immediately on pending handles. Because Tier A has no
  persistent React state, async-loaded data must be stored outside component hooks (e.g.
  module-level cache), since components are re-invoked per render attempt.
* **`interpolateColors()`** is the official Remotion implementation
  (`remotion/dist/cjs/interpolate-colors.js`), verified in Node for hex and CSS named
  colors; it returns `rgba(r, g, b, a)` strings which `color.mjs` parses directly.
* **`<TransitionSeries>`** from `@remotion/transitions` places sequences in
  playback order. A `TransitionSeries.Transition` overlaps its neighbors by
  the timing duration. A `TransitionSeries.Overlay` centers its children on
  the cut, adjusted by `offset`, without shortening the series. Use
  `useTransitionProgress()` to read entering and exiting progress inside a clip.
  - `linearTiming()` and `springTiming()` come from the pinned upstream package.
    Custom TSX presentations can wrap children and use direction, progress,
    duration and passed props. Browser canvas callbacks and motion blur are unsupported.
  - `fade()` blends the incoming layer and optionally fades the outgoing layer
    with `shouldFadeOutExitingScene`. Enter and exit styles are independent.
  - `slide()` translates both layers. The default presentation slides from the left.
  - `wipe()` clips the two scenes to complementary regions in all eight directions.
    Diagonals use pixel-center coverage and cached alpha masks for pictures. Edges
    can differ from a browser's antialiasing.
  - [`clockWipe({width,height})`](https://www.remotion.dev/docs/transitions/presentations/clock-wipe)
    reveals the incoming layer clockwise from twelve o'clock.
    [`iris({width,height})`](https://www.remotion.dev/docs/transitions/presentations/iris)
    expands a circle from the center. Pass the dimensions from `useVideoConfig()`.
    Transparent pixels reveal the previous scene. Both support independent inner
    and outer styles for entering and exiting layers.
  - [`pushCut()`](https://www.remotion.dev/docs/transitions/presentations/push-cut)
    supports the cut point, outgoing and incoming zooms, transform origin,
    flash color, opacity and duration, and separate inner and outer styles.
    During the overlap, transparent parts of the incoming scene reveal the
    outgoing scene. As in Remotion 4.0.551, `flashFrames: 0` removes the
    incoming tail. Use `flashOpacity: 0` to disable the entire flash.
  - `none()` draws both layers.
  - [`flip()`](https://www.remotion.dev/docs/transitions/presentations/flip)
    and [`cube()`](https://www.remotion.dev/docs/transitions/presentations/cube)
    rotate scenes in all four directions with configurable perspective. Flip
    supports plain pixel lengths, a custom pivot, and 2D transform overrides
    that replace the default rotation. Install
    the optional preview dependencies for both the preview and native paths.
    Without them, flip keeps its previous fade fallback and warns. Cube reports
    the missing dependency. Projected scenes use Skia for the source textures,
    including text. CPU sampling blends premultiplied colors and discards
    back faces. The preview keeps pixels in memory. Rattle receives ordinary
    QOI images, which can consume substantial cache space for longer transitions.
    Use axis-aligned parents, layers supported by Skia and frames and faces of at most
    16,777,216 pixels. The reference tests check geometry using the values
    Remotion sends to WebGL. They do not compare live GPU antialiasing or drivers.

JSX elements: `div span p h1..h6 button label section header footer main ul ol li` etc. are
layout containers; an element whose children are only text becomes a measured text leaf.
Pure-whitespace text nodes between elements are dropped.

---

## 4. Layout, style & Tailwind

* **Yoga Flexbox** (`yoga-layout` WASM): every element is a Yoga node. Plain HTML elements
  default to block-like column stacking (`flexDirection: column`); `display: flex` /
  Tailwind `flex` uses CSS default `row`. Supports `flexDirection`, `flexWrap`,
  `justifyContent`, `alignItems`, `alignSelf`, `gap`/`rowGap`/`columnGap`, `flexGrow`,
  `flexShrink`, `flexBasis`, `width/height/min/max` (px & `%`), padding/margin (px, `%`,
  `auto`), `position: absolute|relative` + `top/right/bottom/left/inset` (px/%), borders
  (layout box), `aspectRatio`, `zIndex` (sibling paint order), `display: none`.
* **Text**: measured with Rattle's own vector-font metrics
  (`advance = round(size*0.76)`, `glyph = round(size*0.66)`), greedy word wrapping to the
  computed Yoga box width. Emitted as `VTEXT` lines (Rattle's vector font). `textAlign`
  left/center/right, `textTransform`, `lineHeight`, `fontSize`, `color` supported.
  `fontWeight`/`fontFamily`/`letterSpacing` do not change Rattle's built-in font.
* **Colors**: `#rgb/#rgba/#rrggbb/#rrggbbaa`, `rgb()/rgba()`, `hsl()/hsla()`, CSS named
  colors, `transparent`; `opacity` multiplies into alpha for rects/circles/images/borders.
* **Backgrounds**: solid → `RECT`/`CIRCLE` (rounded `borderRadius`, `50%` → circle). A
  root `linear-gradient(to bottom, a, b)` becomes `BG` (vertical gradient); other
  gradients approximate with their average colour (warning).
* **Shadows**: approximated with a translucent rounded rect behind the box.
* **Borders**: uniform rounded borders are emulated as outer border-coloured shape + inner
  background/parent-bg shape; non-uniform widths use edge rects.
* **Transforms** use 2D affine matrices. The individual `translate`, `rotate`
  and `scale` styles apply in that order, followed by the `transform` list.
  Percentages work for translation and scale. Angles support degrees,
  radians, gradians and turns in the individual rotate property.
  Children inherit the accumulated matrix. Scale and rotation
  use the element center by default. Set `transformOrigin` with keywords,
  percentages or pixel offsets such as `'bottom left'`, `'25% 80%'` or `'40px 32px'`.
  A third length has no effect on 2D transforms. Unsupported origins warn and use the center.
  - `<Img>` with rotation/scale → `SPRITE` (native rotated/scaled QOI sprite).
  - Thin rotated boxes (lines/dots) → chain of circles along the rotated axis.
  - Large rotated boxes: axis-aligned rectangle at the transformed centre (warning).
  - Rotated text: stays horizontal (warning).
* **SVG** supports paths, basic shapes, text and group transforms. The root
  `viewBox` supports aligned `meet` and `slice` fitting and independent scales with
  `preserveAspectRatio="none"`. Dash offsets advance along each subpath.
* **Tailwind subset** (`src/tailwind.mjs`, deterministic table, inline `style` overrides):
  `w-* h-* min-w-* max-w-* min-h-* max-h-* size-*` (spacing scale, fractions, `auto`,
  `full`, `screen`, arbitrary `[...]`), `flex inline-flex block hidden flex-row/col(-reverse)
  flex-wrap(-nowrap) flex-1/auto/none grow shrink-0`, `items-* justify-* self-*`,
  `gap-* gap-x/y-*`, `p-* px-* py-* pt/pr/pb/pl-*`, `m-* mx/my/mt/mr/mb/ml-*`,
  `absolute relative fixed inset-* top/right/bottom/left-*`, `bg-[#hex] bg-<palette>-<shade>
  bg-white/black/transparent`, `text-white/black/[..] text-<palette>-<shade>`,
  `text-xs..9xl text-[Npx] text-left/center/right`, `font-thin..black`, `rounded(-sm/md/lg/
  xl/2xl/3xl/full/none)/-[..]`, `opacity-*`, `z-*`, `border border-0/2/4/8 border-<color>`,
  `shadow(-sm/md/lg/xl/2xl/none)`, `uppercase lowercase capitalize`, `overflow-hidden`,
  `aspect-square/video`, `leading-*`, arbitrary `[property:value]`. Unknown utilities emit a
  warning (never crash).
* **Paint order**: ops emitted in tree order; siblings sorted by `zIndex` (stable).

### Scene IR → `.rscene` mapping (per frame, `from = frame`, `dur = 1`)

| IR op | `.rscene` directive |
|---|---|
| `bg` | `BG frame 1 r0 g0 b0 r1 g1 b1` |
| `rect` | `RECT f 1 x y x y w h radius r g b a 0` |
| `circle` | `CIRCLE f 1 cx cy cx cy r r r g b a 0` |
| `text` | `VTEXT f 1 cx y y sizePx r g b 0 "text"` |
| `img` | `IMG f 1 x y x y w h alpha 0 "path.qoi"` |
| `imgmask` | `IMG_MASK f 1 x y x y w h alpha mask 0 "path.qoi"` |
| `sprite` | `SPRITE f 1 cx cy cx cy scale scale 0 alpha alpha 0 0 rotDeg "path.qoi"` |
| `star`/`glow`/`noise`/`mesh3d` | `STAR` / `GLOW` / `NOISE` / `MESH3D` |
| `audio_file` | `AUDIO_FILE start dur trim volume pan "path.wav"` (timeline-global) |

`renderSceneIR(frame, composition, inputProps)` returns the IR JSON; `irToRscene(ir)` turns
it into `.rscene` text; `buildFrameRscene()` concatenates `CONFIG` + `RENDER raw start end`
+ per-frame directives (+ audio ops once) for any frame range.

### Ecosystem module shims (loader-resolved, all deterministic / no DOM)

| specifier | implementation |
|---|---|
| `zod` | the real `zod@3` npm package (`safeParse`/`parse`/`z.object`/`z.string`/`z.number`/`z.enum`/`z.array`/`.default()`/`.optional()`/`.refine()` … all real) |
| `@remotion/zod-types` | `zColor()` → `z.string().refine(parseColor, {message:'Invalid color'})` tagged for `format:"color"` (`#hex`, `rgb()/rgba()`, `hsl()/hsla()`, CSS named colours); `zTextarea()` → `z.string()`; `zMatrix()` → `z.array(z.number())` |
| `@remotion/layout-utils` | `measureText` (object or positional; uses the selected font at integer `size_px`), `fitText({text, withinWidth|maxWidth, maxFontSize|size})` → largest integer font size fitting (returns a `Number` object carrying `.fontSize`, so `const fs = fitText(...)` and `const { fontSize } = fitText(...)` both work), `fitTextOnNLines({text, maxLines|lines|numberOfLines, maxBoxWidth|withinWidth|maxWidth, maxFontSize|size})` → `{fontSize, lines}` (greedy wrap), `fillTextBox({maxBoxWidth, maxLines})` → `{add(word) -> {exceedsBox, newLine}}` |
| `@remotion/transitions` and its presentation subpaths | `TransitionSeries` (+ `.Sequence`, `.Transition`, `.Overlay`), `useTransitionProgress`, `linearTiming`, `springTiming` and [built-in presentations by dependency](#shader-transitions) |

Pass the same `fontFamily` and `fontWeight` to the layout helpers and the rendered
element. The helpers use the renderer's regular or bold sans/mono font metrics
at integer pixel sizes. With no family or weight, or with TrueType disabled,
they use the built-in vector metrics. The fit is based on advances. Visible ink
can differ with rasterization, shaping or glyph overhangs.

---

## 5. Fixtures (`fixtures/`)

20 unmodified Remotion v4-style `.tsx` files (`comp01.tsx` … `comp20.tsx`), each importing
only from `"react"` and `"remotion"`, plus `fixtures/Root.tsx` (standard
`registerRoot(Root)` with 20 `<Composition>`s, including `<Folder name="Marketing">` with
two compositions). Individual files export `Root` returning one `<Composition>` (comp18's
`Root` is a `<Folder>` with `MultiFolderRoot` + `MultiFolderBadge`).

> **Honesty note:** no preprocessing or edits to the TSX files are performed for Tier A.
> They import from `"remotion"`/`"react"` exactly like real Remotion projects; the loader
> resolves those bare specifiers to the compiler's runtime shim modules (standard
> bundler-alias practice, same as Remotion's own webpack bundler resolving to the Remotion
> package).

| # | file | id | size | fps | frames |
|---|---|---|---|---|---|
| 01 | comp01 | HelloSpring | 640×360 | 30 | 90 |
| 02 | comp02 | CountUp | 640×360 | 30 | 120 |
| 03 | comp03 | SlideSequence | 640×360 | 30 | 120 |
| 04 | comp04 | SeriesSequence | 640×360 | 30 | 120 |
| 05 | comp05 | LoopingOrbit | 640×360 | 30 | 90 |
| 06 | comp06 | FreezeFrame | 640×360 | 30 | 90 |
| 07 | comp07 | StaggeredList | 640×360 | 30 | 120 |
| 08 | comp08 | GridCards | 800×450 | 30 | 90 |
| 09 | comp09 | RandomParticles | 640×360 | 30 | 90 |
| 10 | comp10 | ImageReveal | 640×360 | 30 | 90 |
| 11 | comp11 | AnimatedCircle | 480×480 | 30 | 90 |
| 12 | comp12 | TextKaraoke | 1080×1920 | 30 | 120 |
| 13 | comp13 | WaveBars | 640×360 | 30 | 90 |
| 14 | comp14 | BezierPath | 640×360 | 30 | 90 |
| 15 | comp15 | FadeTransition | 1920×1080 | 30 | 75 |
| 16 | comp16 | DataChart | 800×450 | 30 | 100 |
| 17 | comp17 | TypographyPoster | 1080×1920 | 30 | 90 |
| 18 | comp18 | MultiFolderRoot (+ MultiFolderBadge) | 640×360 (+320×180) | 30 | 60 (+40) |
| 19 | comp19 | InputPropsBadge | 640×360 | 30 | 60 |
| 20 | comp20 | ThreeDOrbitFallback | 640×360 | 30 | 90 |

`fixtures/public/demo.png` (PNG → converted to QOI at compile time) and `demo.qoi` are
generated by `scripts/gen_assets.py`. `.rattle-cache/` is created next to the entry when
the default cache dir is overridden; the default cache is `tools/tsx_compiler/.cache/assets`.

---

## 6. Tier B — opt-in headless-Chromium HTML/CSS layer plugin (`tier_b.mjs`)

Separate module, never imported by `src/`, `cli.mjs` or fixtures. Requires system Chrome
(`/usr/bin/google-chrome`, `CHROME_BIN`, or macOS Chrome).

```js
import { checkTierB, renderDomLayerToPng, renderHtmlFragmentToPng, renderDomLayerToQoi } from './tier_b.mjs'

const info = checkTierB() // { available, chrome, chromeVersion, platform }
const res = renderDomLayerToPng(fullHtmlDoc, 640, 360, 'layer.png') // exact dims, transparent bg default
const frag = renderHtmlFragmentToPng({ html, css, width: 640, height: 360, outPng: 'card.png' })
const qoi = await renderDomLayerToQoi(fullHtmlDoc, 640, 360, 'card.qoi') // bridge into Rattle IMG layers
```

CLI: `node tools/tsx_compiler/tier_b.mjs --check` or
`node tools/tsx_compiler/tier_b.mjs card.html --width 640 --height 360 --out card.png`.
Implementation: writes temp HTML, runs `google-chrome --headless=new --no-sandbox
--disable-gpu --hide-scrollbars --force-device-scale-factor=1 --window-size=W,H
--screenshot=out.png file:///...` with stdin ignored, 45 s timeout, kills on timeout, verifies
PNG dimensions. Good for gradients, shadows, filters, web fonts, border-radius, CSS grids.

---

## 7. Known Tier A limitations vs arbitrary DOM/CSS

* No clipping/masking (`overflow: hidden` does not crop children; no `clip-path`, no alpha
  masks beyond `IMG_MASK` rounded/circle images).
* No CSS grid, no inline text flow/mixed inline elements (each child is a flex item),
  no `space-between` multi-line quirks beyond Yoga's implementation, no CSS tables.
* Rattle has no stroke primitives: borders are emulated with shapes; non-uniform borders
  use axis-aligned edge rects and ignore rotation.
* Text: Rattle's built-in vector font is uppercase-only glyphs, ASCII only, no font
  family/weight/letter-spacing; `VTEXT` is opaque, so `opacity` on text is approximated by
  blending the colour toward the effective background behind the node. Rotated text stays
  horizontal. Rich inline runs (`<b>` inside `<p>`) become separate stacked items unless
  placed in a flex row.
* `rotate()` is exact only for `<Img>` (`SPRITE`). Thin rects are approximated with dot
  chains; large rotated boxes fall back to an axis-aligned box at the transformed centre.
* `scale()` on containers scales descendants' boxes/text sizes approximately (no reflow).
* `linear-gradient` is native only as the full-canvas vertical `BG`; box gradients use the
  average colour. `radial-gradient`, `filter`, `backdrop-filter`, `mix-blend-mode`,
  `transform-origin` overrides, `perspective`, `skew`, `matrix`, CSS animations/transitions
  and pseudo-elements (`::before/::after`) are unsupported.
* SVG uses tessellated curves and approximate stroke joins. Very short dash
  patterns and nonuniform stroke scaling can differ from a browser. Rotated
  viewports use pixel-center scanline clipping.
  SVG filters, gradient definitions and arbitrary clip paths are unsupported.
* `<Video>` uses JS frame mapping into extracted PPM frames (no `VIDEO` directive emitted).
* Async data (`fetch`, promises, `delayRender` waiting on timers) cannot block the
  synchronous render — pending `delayRender` handles fail loudly; use Tier B for async DOM
  APIs.
* `useEffect` never runs; refs are not attached to DOM.

---

## 7b. P2-extra fixtures (`fixtures_p2_extra/RootExtra.tsx`, 8 compositions, folder `P2Extra`)

Original `fixtures/Root.tsx` (20 comps) is untouched. `RootExtra.tsx` registers:

| id | file | size @fps, frames | covers |
|---|---|---|---|
| TSXTransitionFade | TSXTransitionFade.tsx | 640×360 @30, 50 | `TransitionSeries` + `fade()` + `linearTiming(10)` (30+30−10=50) |
| TSXTransitionSlide | TSXTransitionSlide.tsx | 640×360 @30, 52 | `TransitionSeries` + `slide({direction:'from-right'})` + linear (32+32−12=52) |
| TSXColorInterp | TSXColorInterp.tsx | 640×360 @30, 60 | `interpolateColors(frame,[0,40],['#ff0000','#0000ff'])` full-screen bg |
| TSXFitText | TSXFitText.tsx | 640×360 @30, 30 | `fitText`, `measureText`, `fitTextOnNLines`; `--props {title}` |
| TSXZodSchema | TSXZodSchema.tsx | 640×360 @30, 60 | real `zod` schema + `zColor()`, `schema` prop, `propsSchema` JSON Schema, validation reject/accept |
| TSXCalculateMetadata | TSXCalculateMetadata.tsx | 640×360 @30, 60 → override 960×360, 120 | async `calculateMetadata` (`seconds`, `wide` props) |
| TSXStillCard | TSXStillCard.tsx | 640×360 @30, still | `<Still>` registration (`isStill: true`, duration 1, `--frame N` passed to `useCurrentFrame`) |
| TSXDelayMedia | TSXDelayMedia.tsx | 480×270 @30, 30 | `delayRender` + `setTimeout(continueRender, 25)` async barrier (`barrierWaitMs`, attempts=2) |

---

## JavaScript SDK previews

After installing the compiler and preview dependencies, run this ES module from
the repository root. The same option works on TSX entry points and TSX bundles.

```js
import {selectComposition, renderStill, renderMedia, renderFrames} from './packages/renderer/index.js';

const source = {
  engine: 'skia-preview',
  serveUrl: 'tools/tsx_compiler/fixtures/Aperture.tsx',
  inputProps: {variant: '3d'},
};
const composition = await selectComposition({...source, id: 'Aperture'});
const job = {...source, composition};
await renderStill({...job, frame: 63, output: 'build/cube.png'});
await renderMedia({...job, outputLocation: 'build/dials.mp4'});
const batch = await renderFrames({...job, frameRange: [54, 72], outputDir: 'build/turn'});
console.log(batch.frames[9]); // frame 63
```

- The default engine remains native Rattle. Select `skia-preview` explicitly
  for each call, including `getCompositions` and `selectComposition` when host
  fonts affect metadata. Only trusted TSX inputs should be executed.
- `renderStill` infers the image format from `output`. Without a path it
  returns a buffer in `data` and any artifact bytes. Set `imageFormat` to
  `png` (default in memory), `jpeg` or `webp`, with optional lossy `quality`.
- `renderMedia` uses one rendering worker. Pass `codec`, `crf`, `pixelFormat`
  and `scale` as described in [export formats](#export-formats). It supports
  `muted`, `signal` or `cancelSignal`, and `onProgress`.
- `renderFrames` numbers PNGs relative to the start of the half-open range.
  On success, `onFrame({frame, index, output})` reports each published file in
  order with its absolute composition frame and relative index. Use
  `stitchFramesToVideo({framesDir: batch.outputDir, fps: batch.fps, outputLocation: 'build/turn.mp4'})`
  from the same module to create a silent clip. Both functions accept
  `scale`. Stitching reads the first PNG's dimensions and accepts the
  same video codecs as the preview. Use a fresh directory when
  shortening a sequence to keep stale frames out of the clip.
- Preview exports are staged until the complete render succeeds. Extra files
  from `Artifact` go in the returned `artifactsDir`. Sequences and stills have
  no audio. Preview warnings and the selected engine are included in results.

## 7c. SDK subprocess JSON bridge (`src/sdk_bridge_cli.mjs`)

Invoked by Node v22 as `node tools/tsx_compiler/src/sdk_bridge_cli.mjs <subcommand>`.
Reads **one JSON object from stdin**, writes **exactly one JSON object to stdout** (logs
to stderr only). Always parseable JSON, even on errors (non-zero exit + `{ok:false,error}`).

### `compositions`

stdin: `{ "entry": "/abs/entry.tsx", "inputProps": { ... } }`

stdout (ok):
```json
{ "ok": true,
  "compositions": [
    { "id": "TSXZodSchema", "width": 640, "height": 360, "fps": 30, "durationInFrames": 60,
      "defaultProps": { ... }, "propsSchema": { ... } | null, "folder": "P2Extra" | null,
      "isStill": false }
  ],
  "entry": "/abs/entry.tsx",
  "sha256": "<64-hex sha256 of resolved descriptor JSON {entry, compositions}>",
  "sourceSha256": "<64-hex sha256 of entry file bytes>" }
```
Metadata honours `calculateMetadata` with `inputProps`; Zod validation errors return
`{ "ok": false, "error": "Zod validation failed ...", "code": "ERR_ZOD_VALIDATION", "issues": [...] }`.

### `render-preview`

The SDK uses a separate subcommand for previews. Supply `out` in place of
`outMp4` in the request below. Use `still: true` with a single-frame range
for a PNG, JPEG or WebP, or `sequence: true` with a directory to export numbered PNGs.
The result includes the engine, dimensions, start frame, frame count, byte
count, warnings and any artifacts. Movies and stills include a SHA-256 digest.
The SDK sends its final progress event after publishing the completed files.

### `render-media`

stdin:
```json
{ "entry": "/abs/entry.tsx", "id": "CompId", "inputProps": { ... },
  "outMp4": "/abs/out.mp4", "frameRange": [start, end] | null,
  "codec": "h264" | "vp9", "crf": 23 | null, "muted": false,
  "concurrency": 1, "progressFile": "/abs/progress.ndjson" | null }
```
- `frameRange` defaults to `[0, durationInFrames)`; must satisfy
  `0 <= start < end <= durationInFrames` (validated against resolved metadata, otherwise
  clean JSON error). Frames stream as raw RGB24 from native Rattle into `ffmpeg -nostdin`
  through one temporary RGB file per chunk. These files are removed afterwards.
  If the composition has `<Audio>` and `muted` is false, the WAV track is muxed as AAC.
- `progressFile` (optional): NDJSON lines appended as frames complete:
  `{"renderedFrames":1,"totalFrames":N}` … (first frame, then every ~`max(1, N/20)` frames)
  and a final `{"renderedFrames":N,"totalFrames":N,"done":true}` line (fsync-free
  `fs.writeSync` per line).
- Cancellation: if `${progressFile}.cancel` appears on disk before/during the render, the
  bridge kills the active Rattle/ffmpeg children, removes the partial output file, and
  exits non-zero with `{"ok":false,"cancelled":true,"error":"render cancelled"}`.
- stdout (ok):
  `{"ok":true,"outMp4":"/abs/out.mp4","width":W,"height":H,"fps":fps,"frames":FF,"sha256":"<sha256 of mp4 bytes>"}`
  (`frames` is verified through ffprobe `-count_frames` when available, else the
  encoder-side count).

---

## 8. Tests

From the repository root, run `npm run test:preview-fixtures --prefix tools/tsx_compiler`
after installing the compiler and preview packages. This requires Python 3 with
Pillow, FFmpeg and ffprobe. It runs both fixture suites in `--preview` mode,
including pixel, timeline, props, schema, metadata, delay and determinism checks.
The scripts print their temporary output and JSON summary paths. The default
commands below also test native video, audio, the SDK render and cancellation
paths, and Tier B. Those require the Linux renderer and a system browser.

`python3 tools/tsx_compiler/test_p2_tsx.py` verifies:
composition discovery (20 comps + folders), validate/line-number errors, all 20 fills
rendered at 2 frames via Tier A → Rattle, deterministic SHA-256 repeats, pixel/semantic
checks (frame difference, freeze, loop period, negative `from`, `--props` override, PNG→QOI
`<Img>`, Tailwind), 6 MP4 renders with ffprobe checks + concurrency equivalence + vp9, an
audio mux smoke test, Tier B 640×360 complex-CSS render, and Chrome-spy + static grep
proofs that the Tier A path never launches a browser.

`python3 tools/tsx_compiler/test_p2_extra.py` verifies the P2-extra features and SDK bridge:
8 new compositions discovery (folders, `isStill`, `propsSchema`), loader-shim unit assertions
via a real TSX module (`measureText`/`fitText`/`fitTextOnNLines`/`fillTextBox`,
`linearTiming`/`springTiming`, `fade`/`slide`/`wipe`, `interpolateColors` hex+named, `zod` +
`zColor`), fade/slide/color/fitText/zod pixel checks, Zod invalid-prop rejection for
`count>50`/`count<1`/empty title/bad color, async `calculateMetadata` resolved dimensions +
duration (stills + MP4s + range validation), `<Still>` frame rendering, `delayRender`
`barrierWaitMs >= 20` / attempts=2 / timeout error / `cancelRender`, and the
`sdk_bridge_cli.mjs` contract (compositions on both roots, 5 `render-media` MP4s with
ffprobe + sha256 + progress NDJSON, invalid ranges/props, pre-existing + mid-render
`.cancel` abort with zero lingering children).
