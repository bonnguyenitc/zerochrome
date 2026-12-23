# ZeroChrome

> [!WARNING]
> **Experimental prototype.** The native Rattle renderer requires Linux x86-64.
> On macOS, use the [Skia engine](tools/tsx_compiler/README.md#browser-free-previews) for TSX images, video and PNG sequences.
> Arbitrary DOM and CSS outside the Tier A subset remain incomplete.

**Remotion rewritten from scratch in Rattle — zero Chromium, zero Node.js runtime, formally verified.**

ZeroChrome compiles to a **`337 KB`** self-hosted `-O3` native Linux ELF (`9.25 MiB` peak RSS) backed by **`502 / 502` machine-checked AnTT formal proofs** (`0` holes) and **100% bit-exact SHA-256 frame parity** against Stage 0.

---

## Verified Benchmarks (Linux x86-64, 4 Cores)

See the [recorded results](docs/benchmarks/results.json) or watch the [19-second split-screen race](examples/flagship/race_video/zerochrome_race_19s.mp4). The [benchmark script](scripts/run_benchmarks.py) combines live measurements with recorded baselines. A full run requires Stage 0, the O3 engine and P1 harness, the WASM player, and the original flagship asset tree, including sprites and a WAV score that are absent from this checkout.

| Metric                     | Official Remotion `4.0.550` |                                                   ZeroChrome `-O3` |                     Delta |
| :------------------------- | --------------------------: | -----------------------------------------------------------------: | ------------------------: |
| **Runtime / Binary Size**  | `1.02 GB` (Chromium + Node) |                                            **`337 KB`** native ELF |        **3,030× smaller** |
| **Cold-Start 1080p Still** |  `9,886 ms` (live cold run) |                  **`47.83 ms`** (`19.47 ms` 720p · `191.12 ms` 4K) |          **~200× faster** |
| **540-Frame 720p Cinema**  |       `4.92 fps` (`~110 s`) | **`150.65 fps`** pure (`3.58 s`) · **`22.35 fps`** MP4 (`24.16 s`) | **30.6× pure · 4.5× MP4** |
| **Peak Memory**            |      Multi-process Chromium |                     **`9.25 MiB`** Peak RSS (`PageArena`, zero GC) |          **Zero browser** |
| **Formal Verification**    |                        None |            **`502 / 502`** AnTT proofs (`9/9` projects, `0` holes) |     **Bit-exact SHA-256** |

![720p Cinema Render Throughput](docs/benchmarks/bench_throughput.png)
![Cold-Start Still Latency Across Resolutions](docs/benchmarks/bench_resolutions.png)
![Per-Scene Single-Core Frame Time](docs/benchmarks/bench_per_scene.png)
![Zero-Chromium TSX and Runtime Footprint](docs/benchmarks/bench_tsx_footprint.png)
![Real-Time Sub-System Microbenchmarks](docs/benchmarks/bench_subsystems.png)

---

## What's Inside

- **Pure-Rattle Core (`crates/`, `specs/`)**: Deterministic fixed-point math (`spring`, `bezier`, `interpolate`), SVG paths, RGBA compositor & transitions, drift-free DSP/FFT/WSOLA, PNG/GIF/JPEG codecs, SFNT fonts/layout, and Z-buffered 3D PBR — all verified with `502/502` AnTT proofs.
- **Zero-Chromium TSX Compiler (`tools/tsx_compiler/`)**: Compiles Remotion `.tsx` directly (Tailwind CSS, 2D CSS Grid, `backdrop-blur`, gradients, `boxShadow`, SVG paths, beat-locked audio hooks) with zero browser processes.
  See the [Remotion compatibility checks](tools/tsx_compiler/README.md#remotion-compatibility) for tested features, known limits and a two-second example with captions, markers and animated SVG.
- **Vulkan WGSL GPU & AVX2 Tooling (`tools/skia_gpu/`, `tools/motion_blur/`, `tools/av_sync/`)**: 10 Vulkan compute pipelines (`--gpu`), 180° linear-light AVX2 shutter motion blur, and `8 ms` AVX2 BPM/LUFS audio analysis.
- **WASM `<Player>`, Studio v6 & AI Director (`packages/player-wasm/`, `studio/`, `tools/director/`, `tools/mcp/`)**: `15.7 KB` WASM32 `<Player>` (`300+ fps`), live GPU preview studio, 5-pillar broadcast QA + self-healing MCP server, OpenTimelineIO export, and Lambda/Cloud Run control planes.

For full architecture, per-gate test results, and known limitations, see [`docs/P1_P3_VERIFIED_REPORT.md`](docs/P1_P3_VERIFIED_REPORT.md).

---

## Quick Start

### Render your first TSX preview

Use Python 3, Node.js 20+, npm and FFmpeg with FFprobe and libx264. This example draws a
waveform, rotates a star and changes the caption halfway through the clip.

```bash
npm ci --prefix tools/tsx_compiler
npm ci --prefix tools/tsx_compiler/preview
packages/cli/bin/remotion-rattle preview tools/tsx_compiler/fixtures/Signal.tsx build/signal.mp4 --comp Signal
packages/cli/bin/remotion-rattle preview tools/tsx_compiler/fixtures/Signal.tsx build/reply.png --comp Signal --frame 30
```

Pass `--props '{"exportFiles":true}'` to the first preview command to also save
[WebVTT captions and a poster](tools/tsx_compiler/README.md#export-files-with-a-render)
alongside the movie.

On macOS, the same install supports `render` and `still` with
`--engine skia-preview`. Export a ProRes 422 HQ master and a half-size
WebP poster with the commands below. ProRes requires FFmpeg with `prores_ks`.

```bash
packages/cli/bin/remotion-rattle render tools/tsx_compiler/fixtures/Signal.tsx build/signal.mov --comp Signal --engine skia-preview
packages/cli/bin/remotion-rattle still tools/tsx_compiler/fixtures/Signal.tsx build/reply.webp --comp Signal --engine skia-preview --frame 30 --scale 0.5 --quality 90
```

See [export formats](tools/tsx_compiler/README.md#export-formats) for HEVC,
AV1 and WebM. The default for `render` and `still` remains native Rattle.
For local playback in Mac apps, start with H.264 MP4. WebM export works on
macOS, but Apple's playback framework can reject the file. Use a player
with WebM support for those exports.

Try the six-second [Aperture demo](tools/tsx_compiler/fixtures/Aperture.tsx) to see
the dials rotate through a cube transition and a flip on macOS or Linux.

```bash
packages/cli/bin/remotion-rattle preview tools/tsx_compiler/fixtures/Aperture.tsx build/dials.mp4 --comp Aperture --props '{"variant":"3d"}'
```

In JavaScript, pass `engine: 'skia-preview'` to the [renderer SDK](tools/tsx_compiler/README.md#javascript-sdk-previews)
to export TSX stills, movies and PNG sequences without a native Linux build.

For 12 [shader transitions](tools/tsx_compiler/README.md#shader-transitions)
and 92 [canvas effects](tools/tsx_compiler/README.md#canvas-effects), add the
optional CPU WebGL2 package on Node.js 22.13+ with supported native bindings.
[Relief](tools/tsx_compiler/fixtures/Relief.tsx) shows the transitions in
an 18-second loop. [Cala](tools/tsx_compiler/fixtures/Cala.tsx) adds a duotone,
vignette and animated grain to a sailing postcard.

```bash
npm ci --prefix tools/tsx_compiler/shaders
npm test --prefix tools/tsx_compiler/shaders
packages/cli/bin/remotion-rattle preview tools/tsx_compiler/fixtures/Relief.tsx build/relief.mp4 --comp Relief
packages/cli/bin/remotion-rattle preview tools/tsx_compiler/fixtures/Cala.tsx build/cala.mp4 --comp Cala --props '{"print":true}'
```

### Render with native Rattle

```bash
# Run from the repository root. Inspect a scene with Python 3 before building.
packages/cli/bin/remotion-rattle compositions examples/product_launch.rscene

# Linux x86-64 with a bootstrapped Rattle checkout containing build/rattle
export RATTLE_DIR=/path/to/rattle
./scripts/build-o3.sh

# FFmpeg with libx264 and AAC. This scene references examples/assets/logo.ppm.
packages/cli/bin/remotion-rattle render examples/product_launch.rscene out.mp4 --asset-root . --o3 --concurrency 4

# TSX also requires Node.js and the compiler dependencies
npm ci --prefix tools/tsx_compiler
packages/cli/bin/remotion-rattle render examples/flagship/ChromiumKillerShowcase.tsx showcase.mp4 --comp ChromiumKillerShowcase --o3 --concurrency 4 --muted

# Render with Vulkan WGSL GPU compositor or launch Studio v6
packages/cli/bin/remotion-rattle render examples/flagship/ChromiumKillerShowcase.tsx out_gpu.mp4 --comp ChromiumKillerShowcase --gpu
./studio/server.py --port 8765
```

## Checks without a native build

After installing the compiler and preview, run the compiler, pixel and audio tests and
compare the pinned release with npm. Omit `-- --latest` to work offline.

```bash
npm run check:remotion --prefix tools/tsx_compiler -- --latest
```

On a Mac with Xcode Command Line Tools, also run
`npm run check:mac --prefix tools/tsx_compiler`. This checks exported
movies with Apple's AVFoundation decoder and stills with ImageIO. It verifies
frame timing, colors and audio in both channels.

The report separates direct transition support, fallbacks and missing imports.
The shader tests run automatically when the optional bindings load.
The release check fails on version drift. Known feature gaps remain visible in
the report even when the tests pass.

Run `./scripts/check-portable.sh` with Bash, Python 3, FFmpeg (libx264 and AAC) and FFprobe. The CLI tests use a mock engine and real media tools. The script also checks the composition registry and runs synthetic frame-parity tests with and without Python optimization. Install `jsonschema` to enable the optional schema validation.

```bash
# Validate the TSX fixture compositions after npm ci --prefix tools/tsx_compiler
npm run validate --prefix tools/tsx_compiler
npm run test:parity --prefix tools/tsx_compiler

# Compare preview pixels with upstream canvas transitions after installing the preview
npm test --prefix tools/tsx_compiler/preview

# Exercise distributed rendering, resume and fault handling on GNU/Linux
bash tests/p0/scripts/run-tests.sh
```

---
