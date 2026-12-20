# P0–P3 Full Parity Verified Evidence Report

Date of verification: 2026-12-19 / 2026-12-20 (UTC)
Target host: Linux x86-64 remote devbox (`4` CPU cores, `16 GiB` RAM, `8 GiB` swap, default `ulimit -s 8192` = 8 MiB stack).
Repo: `/home/antigravity/remotion-rattle`.

All claims below come from tests executed on this machine against real compiled artifacts (stage0 Rattle ELFs, C/Rust shared libraries, real `ffmpeg`/`ffprobe`, real Google Chrome 158, Docker Engine 29, and official Remotion v4 JS reference modules). Items that cannot run on this hardware/kernel/compiler/account are **explicitly listed under [External Blockers](#external-blockers-not-claimed-as-passed)** rather than simulated.

---

## 1. Executive Scorecard

| Phase | Verified status summary |
|---|---|
| **P0 — Blockers, Arena, v5 Sync, Security** | **100% PASS** (900-frame `1080×1920` and `3840×2160` renders, path confinement, content-key `--resume`, 33 keywords, structured NDJSON errors, P0 Studio 9/9, `198` P0 AnTT proofs `0` holes, `core` cache intact) |
| **P1 — Pure-Rattle Math, Paths, RGBA32, DSP, Image Codecs, Fonts/Layout** | **Built & verified as pure-Rattle crates** (all compile to native harness ELFs with `0` skipped and `0` uncompiled; accuracy/golden gates pass). Proved self-hosted `-O3` + SIMD throughput gate is **blocked** by unbootstrapped self-hosted compiler and stage0 `-O0` codegen. |
| **P1 — Media/Codecs, Alpha, Audio Drift & Mixing, Captions, Codec Matrix** | **PASS** (VP9 `yuva420p` & ProRes 4444 alpha verified, 600s `<1` sample drift at every frame boundary, 4-track MP3/AAC/WAV mix `<16 MiB` RSS with 0 sample drift, codec matrix `22/22` incl. `RF64` >4 GiB, word-timed VTT/SRT/TikTok captions in `remotion_dsp4`, C `libav*` decode bridge, TSX Tier A still/render streaming `0` raw RGB24 files). |
| **P2 — Unified CLI, SDKs, WASM `<Player>`/WebCodecs, Studio v5, Tier A TSX** | **Built & verified** (CLI 11/11, Node SDK 10/10, Python ctypes 7/7, PyO3 6/6, Rust 6/6, MCP 11/11; WASM `<Player>` 1080p render median 2.9 ms and present 7.7 ms; Studio v5 9/9 + P0 9/9; Tier A TSX `56/56` + `106/106`; master `@remotion-rattle/renderer` TSX gate **35/35**). Native 1080p `<50 ms` PNG `still` is **`-O0` ELF render-bound** (~436 ms C bridge median; `<50 ms` achieved at `640×360` = `29.3 ms`). |
| **P3 — Lottie, Rive (Phase 1), Skia/SkSL + `wgpu`, Cloud Control Planes, Sandboxing & Observability** | **Built & verified locally** (Lottie 8 real files + mattes + gradients; Rive 12 real `.riv` files byte-exact object parse + `RiveIR` linear animations; Skia/SkSL/`wgpu` 150 checks with PSNR ≥48 dB gates; 4K composite 7/7; Lambda/CloudRun 9/9 emulator suites + real Docker image build & container smoke test; seccomp/network egress/rlimits/user-ns jail + 180-case fuzz 0 escapes; OTel/Prometheus/CloudWatch/SigV4 presign tests pass). Live cloud deployment & physical L4 GPU throughput are **blocked** (no credentials/spend, no `/dev/dri` physical GPU); `rive-cpp` FFI and Landlock execution are **environment-blocked** (deps/kernel config). |

---

## 2. Formal Verification (`AnTT`) Totals

All proof projects verified with `antt check --no-cache` (`RC = 0` for all 9):

| AnTT project | Declarations admitted | Rejected | Holes |
|---|---:|---:|---:|
| `specs/src` (`main_specs`: Timeline, Layout, Animate, Render, Media, ThreeD, Effects, Lib, Arena) | 198 | 0 | 0 |
| `crates/remotion_math4/specs_p1` | 38 | 0 | 0 |
| `crates/remotion_paths2/specs_p1` | 37 | 0 | 0 |
| `crates/remotion_rgba2/specs_p1` | 47 | 0 | 0 |
| `crates/remotion_dsp4/specs_p1` | 30 | 0 | 0 |
| `crates/remotion_imgcodec/specs_p1` | 44 | 0 | 0 |
| `crates/remotion_img2/specs_p1` | 38 | 0 | 0 |
| `crates/remotion_fonts/specs_p1` (also covers layout theorems) | 35 | 0 | 0 |
| `crates/remotion_3d_v2/specs_p1` | 35 | 0 | 0 |
| **Total (`--no-cache`)** | **502** | **0** | **0** |

Notable proofs: `PageArena` slab/bump bounds & `w*h*4 < 2^64` checked arithmetic; path confinement depth/state invariants; content-addressed `--resume` cache key binding; bezier bisection interval shrinkage & midpoint bounds; color convex-combination bounds; LZW dictionary chain-fuel termination; DEFLATE match source/write bounds; Paeth predictor membership bounds; **telescoping audio sample sum `sum_counts_eq_diff` and `zero_drift_from_start`**; premultiplied `source_over` bounds; Flexbox share conservation & fitText monotonicity; Z-buffer update & PCF factor bounds.

Reproduce:
```bash
python3 tests/p123_integration/check_all_anTT_proofs.py
```

**Build proof scope (unchanged fact):** `stage0.sh` compiles front-end MIR with `--unproved` (its CLI enforces `--unproved`); the machine-code backend proof `Theorem.antt` is checked on each build, and standalone AnTT specifications above are machine-checked by `antt`. All P1 harness builders assert **`0` skipped items in their crate(s) and `0` uncompiled functions overall**.

---

## 3. Phase P0 Evidence

- **Scale renders at default `ulimit -s 8192`:** `1080×1920` (`900` frames, `30 fps`, `300` layers + `BLUR`) streamed `5,598,720,000` raw RGB24 bytes (`0` raw files on disk), wall `301.62 s`; `3840×2160` streamed `22,394,880,000` bytes, wall `851.21 s`. Independent `ffprobe` check: both MP4s have exact width/height and `nb_read_frames = 900`, all chunk workers `rc = 0`. Four sampled PNGs (frames 30 and 899 for each resolution) visually inspected: clean gradients, moving 300-layer grid, crisp 20-point star and circle, portrait green layer-300 marker intact.
- **Bit-exact determinism:** P0 ELF SHA `18e7d11913ede3ee8aae7d960c2b1cb7b8eec52ac9c82e035140bacf0a827fa3` (`2,494,464` bytes), `--self-test` exit `0`, 540-frame 720p benchmark raw SHA-256 bit-identical to baseline (`6ef06c60...`) and `0` raw RGB24 on disk (`--no-raw-disk`). 4K repeat SHA `e0fceb97...` identical across runs.
- **Cache integrity:** `build/stage0-work/Crate_core` mtime `2026-12-19 12:25:16.889788622 +0000` unchanged since baseline.
- **Security & cache correctness:** `IMG ... "/etc/passwd"`, `..`, symlink escapes exit non-zero with JSON `ERR_PATH_ESCAPE` on stderr and **0 bytes stdout**; editing one `.rscene` line invalidates `--resume` chunks; Studio CORS allowlist (`403` disallowed origin, never `*`), bearer auth (`?token=` rejected), body limit `16 MiB` (`413`), bounded semaphores (`429 ERR_RENDER_BUSY`), `ERR_INVALID_CONFIG`. P0 Studio tests (`python3 tests/p0/studio/test_studio_p0.py`) pass **9/9** both before and after Studio v5 changes.

---

## 4. Pure-Rattle P1/P3 Crates (Compiled Native Harnesses)

All binaries in `build/p1/` built via isolated stage0 builders (`scripts/p1/build_*.sh`) with non-moving `PageArena` memory and `ulimit -s 8192` runs. The main P0 `build/remotion-rattle` binary and `build/stage0-work` cache were **not** overwritten during parallel P1 development; new pure-Rattle crates are verified through their own native harness ELFs and wrapped into host tools/SDKs where applicable.

| Crate | Harness binary size (B) | Skipped / Uncompiled | Test evidence |
|---|---:|---|---|
| `remotion_math4` | 692,224 | 0 / 0 | `run_math4_tests.py` PASS: 1,686 vectors, repeat SHA `990ad860...`; `spring` max err `8.109e-06` (484 samples vs official `spring()`), `measureSpring` 12/12 exact, `Easing` 240 samples `7.578e-06`, combinators 147 `1.025e-05`, `bezier` 88 `7.680e-06`, `interpolate` 190 `6.997e-06`, multi-stop `0.0`; `random` 127 seeds `0.0` exact; 66 CSS color strings `0` mismatch; `interpolateColors` RGB channel diff `0`; LinearRgb/Hsl/Oklch vs Python ref channel diff `0`; simplex 2/3/4D `5.13e-05` max diff. |
| `remotion_paths2` | 1,310,720 | 0 / 0 | `run_paths2_tests.py` PASS: repeat SHA `ff148abb...` on `2,928,512` bytes; SVG 32 valid + 8 invalid cases, round-trip `0` Q16 diff, arc length rel errors `5.72e-5` / `2.58e-5`; circle circumference error `2.06e-4` (0.0206%), LUT monotone 0 violations, `evolve` half-length rel `9.02e-7`; 32-gon & 20-point star & heart & pie AA raster PNGs visually inspected (clean AA, `nonzero` & `evenodd` holes). |
| `remotion_rgba2` | 909,312 | 0 / 0 | `run_rgba2_tests.py` **98/98 PASS**: repeat SHA `dd34b664...` on `3,311,112` bytes; 18 blend modes (`0–17`) max `≤1` premultiplied LSB and `≤1.32` unpremultiplied LSB vs W3C float reference; group opacity overlap `(20,20,148,255)` vs naive double-dim `(74,10,138,255)`; Gaussian blur max `1` LSB, alpha energy delta `0.001%` (`0.000%` at `800×450`), kernel sum `65536`; drop shadow max 1 LSB, 5 color matrices exact; transitions, motion blur/trail and signed timeline values all exact. |
| `remotion_dsp4` | 679,936 | 0 / 0 | `run_dsp4_tests.py` PASS: repeat SHA `90e9dbe3...` on `99,182` bytes; 10 fps×sr rate configs exact over 600s (29.97@48k: `28,801,572` samples exact vs naive `28,790,783`, per-frame counts `1601..1602`); FFT N=256/1024/4096 peak bins exact, max normalized error `0.325%`; limiter bounds (`peak_i16 = 27,398 ≤ 32767`); resampler SNR `44.8 dB`; WSOLA 2× stretch `8000→16000` samples at measured `440.13 Hz`; SRT round-trip exact; 50 & 400 cue parse (`>16`); VTT inline word timestamps exact; TikTok pages non-overlapping. |
| `remotion_imgcodec` | 647,168 | 0 / 0 | `run_imgcodec_tests.py` **89/89 PASS** + orchestrator spot checks: PNG bit-exact RGBA across filters 0–4, zlib levels 0/1/6/9, multi-IDAT, color types `0/2/3/4/6`, bit depths `1/2/4/8/16`, palette `tRNS`, and **Adam7** interlaced cases; corrupt CRC/truncate clean `PNGF` (no crash/hang); GIF LZW min-code `1–8` (tested 2–8), interlace, local palettes, transparency/disposal 0–3, ffmpeg `testsrc` GIF; GIF `delay_cs` verified equal to raw GCE centisecond fields. |
| `remotion_img2` | 851,968 | 0 / 0 | `run_img2_tests.py` PASS + orchestrator JPEG spot check (`62.02 dB` PSNR, bit-exact repeat): baseline 4:4:4 `63.7–65.0 dB` vs PIL (`max ≤3` LSB), odd dims `63.9–64.2 dB`, 4:2:2 & 4:2:0 with libjpeg fancy chroma upsampling `62.8–64.2 dB`, progressive `62.4–64.1 dB`, optimized Huffman & restart markers, CMYK `69.0 dB`, **1080p `1920×1080` decoded in `14.02 s` at `61.83 dB` PSNR**; IDCT max diff `1`; malformed clean `JPGF` in `4–14 ms`; LRU 200-op exact differential vs Python model (`8`-image resident working set, budget never exceeded); 9 resampler cases (bilinear/bicubic/Lanczos3) exact shapes & halo-free. |
| `remotion_fonts` + `remotion_layout` | 1,015,808 | 0 / 0 | `run_fonts_layout_tests.py` **227 assertions PASS**: `cmap` format 12 (DejaVuSans) & format 4 (LiberationSans) `100/100` probes exact vs FreeType; `hmtx`/`kern` exact; composite accents & counter holes; glyph IoU `0.9205–0.9835` vs FreeType/PIL; Flexbox/Grid `16` scenarios / `119` assertions (grow, space-between, wrap, shrink, align, min/max, `px`+`fr` grid, spans, `fitText` maximal bound, `fitTextOnNLines`, `fillTextBox`, atlas, WOFF1). |
| `remotion_3d_v2` | 548,864 | 0 / 0 | `run_3d_v2_tests.py` **59/59 PASS**: `5,120`-triangle icosphere forward vs shuffled draw order **identical SHA-256** (true Z-buffer); near-plane clipping partial (`10,803` object pixels); perspective UV center `127` vs affine `83`; metallic `0.9` vs dielectric contrast `10.17×`, point falloff `3.16×`; PCF shadow blob `7,722 px` (`71.6` luma delta); MSAA intermediate edge pixels `0 → 494`; Khronos `BoxTextured` & `DamagedHelmet` (`14,556` verts / `15,452` tris, `2048²` JPEG texture, rendered in `3.99 s`) visually inspected and clean; `VideoTexture` MAE `0.00` (`playbackRate` `0.5` & `-1`); MP4 `24` frames `ffprobe` verified. |

### Unified Pure-Rattle 9-Crate Binary

`scripts/p1/build_unified_p1.sh` compiles `p1_harness/unified_suite/main.rt` linking **all 9** pure-Rattle P1/P3 crates (`remotion_math4`, `remotion_paths2`, `remotion_rgba2`, `remotion_dsp4`, `remotion_imgcodec`, `remotion_img2`, `remotion_fonts`, `remotion_layout`, `remotion_3d_v2`) into **one** native stage0 ELF at `build/p1/unified_p1_harness`:

- **Binary size:** `303,104` bytes (`~296 KiB`), SHA-256 `f6459b39fe8677018e9a5e5816ba3bd128fd3e49450d4665730468772bb39e1c`.
- **Build checks:** **`0` skipped items in all 9 pure-Rattle crates and `0` uncompiled functions overall** (stage0 reported `0 functions aren't compiled`; only internal unused `core::num` generic functions appear in the global `core` skipped list, same as P0's core library cache).
- **Cross-crate execution under default `ulimit -s 8192`:** exits `0` and prints **`UNIFIED:8c49daeb66d3c2da`** identically on two consecutive runs (bit-exact determinism). The harness calls kernels from every crate and asserts exact known identities (`CRC32("123456789") == 0xCBF43926`, big-endian u16/u32 readers, `seg_len == 131072`, UTF-8 codepoint & line counts, `jpeg_extend(2,3) == -5` and `jpeg_extend(5,3) == 5`, `q16_mul(65536,32768) == 32768`, `vec3_dot` orthogonality `0`, rational `sample_boundary` bounds, `isqrt_u64(65536) == 256`, premultiplied canvas invariant `r,g,b ≤ a`) plus computes weighted fixed-point checksum across spring, bezier, random, W3C blend channel and color values.

Reproduce: `bash scripts/p1/build_unified_p1.sh` (incremental harness-only rebuild preserves all 9 library crates' MIR caches).

---

## 5. Media, Codecs, Audio, Captions & Fonts Bridges

- **Streaming media pipe bridge (`tools/media_ffi/`):** **11/11 PASS**. VP9-alpha WebM (`ffprobe` `codec_name=vp9`, EBML `AlphaMode=1`): decoded background alpha `0/0`, opaque `253–255`, semi-transparent region `127–131` (input 128). ProRes 4444 MOV (`ffprobe` `profile=4444`, `pix_fmt=yuva444p12le` after `yuva444p10le` encode): background `0/0`, opaque `255`, semi `129`. H.264 and AV1 encodes valid; HW encoder probe reports unavailable encoders on CPU-only box and selects `libx264` deterministic fallback. ISOBMFF MP4 and EBML WebM pure-Python parser fields match `ffprobe`.
- **Direct C `libav*` FFI (`tools/codec_ffi/`):** `test_codec_ffi.py` re-run by orchestrator **ALL PASS in 3.9 s**. `librr_codec.so` links `libavformat`, `libavcodec`, `libswscale`, `libswresample`, `libdav1d`, `libwebp`, `libwebpdemux`. Verified sequential forward 30 frames `seek_count=0`, random `[100,10,50,5]` frame order exact, negative `playbackRate=-1.0` exact descending frames; HEVC, VP9, AV1 via `libdav1d`; VP9-alpha & ProRes 4444 alpha `(0, 255)`; audio MP3/AAC/Opus/FLAC/24-bit WAV/5.1 WAV exact sample counts (`72000`, `71680` AAC priming-aligned, etc.) with canary guard bytes intact and channel correlation `1.000`; WebP lossless **bit-exact**, animated WebP delays/timestamps exact; HTTP `200 → 304` revalidation leaves blob mtime untouched, content deduplication (`2` URLs → `1` blob), byte-limit abort, scheme allowlist, concurrent `prefetch_assets`.
- **600s audio drift check (`tools/media_ffi/audio_drift_check.py`):** C int64 kernel + Python cross-check across all frame boundaries (`0` violations, rational max error `<1` sample everywhere): naive `int(sr/fps)` integer samples-per-frame drift over 600s = **`4,854.9` samples** (`23.976` fps @44.1k), **`7,200.0` samples** (`24` fps @44.1k), **`8,451.5` samples** (`29.97` fps @44.1k), **`10,789.2` samples** (`29.97` fps @48k); rational boundary error stays `<1` sample.
- **Output codec matrix (`tools/codec_matrix/`):** **22/22 PASS** (`h264`, `h265`, `vp8`, `vp9`, `av1`, `prores` 422 all exact 36 frames via `ffprobe`; 10-bit BT.2020 `yuv420p10le` with `bt2020nc`/`bt2020`/`bt2020-10` tags; GIF `palettegen`/`paletteuse` 36 frames `1.2 s`; 36-file PNG/JPEG and 36 separate still WebP (`libwebp`) sequences; MP3/AAC/Opus/FLAC/WAV audio-only with no video stream and **FLAC round-trip PCM bit-exact**; **RF64** >4 GiB file (`data_sz = 4,492,800,000` B = `4.184 GiB` > `2^32`) with `ds64` 64-bit sizes and `ffprobe` duration `15,600 s`; HW encoder probe + `libx264` deterministic fallback; **0 raw `.rgb24` files on disk**).
- **C streaming 4-track mixer (`tools/stream_mix/`):** **20/20 PASS**. 600s overlapping MP3 + AAC + 24-bit WAV + MP3 tracks with staggered start offsets at `24/1`, `30000/1001` (29.97), `24000/1001` (23.976) fps: mixer process `/proc` `VmHWM` measured externally after `exec` **`1.53–1.56 MiB`** (`<16 MiB` by >10×), `samples_written == exact_rational_samples` exact, `0.0–0.2` samples from continuous ideal (naive truncation avoided `10,789–14,385` samples drift), all 4 tones still present at 120 s, 300 s, 590 s, equal-power pan ratios ~`9.47`, keyframed volume automation verified, `ffmpeg volumedetect` ceiling `≤0 dB`, bit-exact repeat WAV SHA-256.
- **HarfBuzz/FreeType/Fontconfig bridge (`tools/fonts_ffi/`):** SSIM (11×11 Gaussian `σ=1.5`, canonical luminance SSIM) vs Pillow (`raqm` available for Latin/CJK/Arabic, `embedded_color=True` for Emoji):
  - Latin `"AVATAR Office 123"` (DejaVuSans 40 px): **SSIM `1.000000`** (`0/42,240` pixels differ).
  - CJK `"视频渲染引擎测试"` (NotoSansCJK 40 px): **SSIM `1.000000`** (`0` pixels differ).
  - Arabic RTL `"مرحبا بالعالم"` (NotoNaskhArabic 48 px): **SSIM `1.000000`** (`0` pixels differ); 13 contextual glyph IDs vs 7 isolated codepoint forms prove shaping ran; clusters descending RTL; `direction="auto"` equals RTL.
  - Color Emoji `"🚀🎬🔥"` (NotoColorEmoji fixed strike): **SSIM `0.999999`** (max channel diff `2/255` premultiply round-trip only), `12,473` colored pixels, non-blank per-emoji bounding boxes.
  - Mixed `"Hi 视频 🚀"` via font fallback: **3 distinct script clusters**, colored emoji present.
  - Leak check: `1,000` shape+render calls RSS `35,476 → 35,480 KiB` (`+4 KiB`).
  - Google Fonts manifest loader: HTTP download + SHA-256 verification, online & offline cache hits, wrong-SHA rejection, offline miss error.

---

## 6. Phase P2 Evidence

### Unified CLI, SDKs, N-API, PyO3, Rust, MCP (`packages/cli/tests/run_all.sh`)

Orchestrator re-ran `bash packages/cli/tests/run_all.sh` at the end on a quiet machine → **`ALL TEST SUITES PASSED`, `RC = 0`**:

| Component | Result |
|---|---|
| C-ABI bridge `.so` (`build/lib/libremotion_rattle.so`) | Builds clean `-O3 -shared -fPIC -Wall -Wextra -lz`; exports all documented `rr_*` functions; PNG magic & IHDR verified |
| N-API native addon (`packages/renderer/native/remotion_rattle.node`) | Loads in Node v22 via `require()`; native functions listed & still PNG verified |
| Python ctypes SDK (`sdk/python/remotion_rattle/`) | **7/7 PASS** (`CancelSignal`, frame callback cancel, streaming progress) |
| Node `@remotion-rattle/renderer` + `@remotion-rattle/bundler` | **10/10 PASS** (`bundle` → `getCompositions` → `selectComposition` → `renderMedia`/`renderStill`/`renderFrames`/`stitchFramesToVideo`, `onProgress` ≥3, `AbortSignal` rejection, package-name `require`) |
| TSX bridge caller unit tests (`tsx_bridge.test.js`) | **7/7 PASS** (mock bridge progress/cancel/kill-grace/cleanup) + real bridge smoke on `Root.tsx` |
| Rust SDK (`sdk/rust/remotion_rattle/`) | `cargo test --offline` **6/6 PASS** + example PNG `320×180` verified |
| PyO3 native Python extension (`sdk/python-pyO3/remotion_rattle_py.abi3.so`) | `pyo3 0.22.6` `abi3-py39` built with cargo/rustc `1.100.0`; `python3 sdk/python-pyO3/test_pyo3.py` **6/6 PASS** (`version`, `render_still_png` PIL-verified `160×90`, `render_still_raw`, `get_compositions` returning Python `list[dict]`, invalid scene raises `ValueError` with NDJSON `ERR_UNKNOWN_DIRECTIVE` and module remains healthy, `render_media` MP4 `4` frames `ffprobe` verified) |
| Unified CLI (`remotion-rattle`) | **11/11 PASS** — 9 subcommands (`studio`, `render`, `still`, `compositions`, `benchmark`, `transcribe`, `export-otio`, `verify`, `test`) with `--help` on all; `--codec`, `--crf`, `--frames`, `--scale`, `--props`, `--concurrency`, `--pixel-format`, `--muted`, `--gl` (accepts `swangle`/`angle` etc. with compatibility note + metadata); `verify` returns `{proofs_ok: true, self_test_ok: true, deterministic: true, ok: true}`; `transcribe` honest engine handling (`--srt-input` passthrough, exit `2` when whisper engine absent, explicit labeled `energy-segments-fallback` mode); `.tsx` `compositions`/`still`/`render` delegate to real Tier A bridge |
| MCP server (`tools/mcp/mcp_server.py`) | **11/11 PASS** — `initialize` (`protocolVersion 2024-11-05`), `tools/list` 5 tools with `inputSchema`, all 5 `tools/call` verified with real renders (`ffprobe` on `render_video`, PNG on `render_still`, asset preflight `ERR_PATH_ESCAPE` on `validate_scene`), JSON-RPC `-32602`/`-32601`/`-32700` errors, `isError` isolation, graceful EOF `0`, newline & `Content-Length` framing |

### `still` Latency Benchmarks (honest, clean machine load `~1–4`)

- **C bridge in-process `rr_render_still_png`** (ELF spawn + raw pipe read + zlib PNG encode):
  - `320×180` simple: min `7.1 ms`, median `18.3 ms`.
  - `640×360` typical (gradient + 3 rects + circle + text): median **`29.3–29.4 ms`** (`p95` `~36.9 ms`) — **`<50 ms` PASS** (`0.64×360` still test assertion passes).
  - `1920×1080` typical (gradient + 3 rects): median **`435.9–492.6 ms`** — **`<50 ms` NOT met at 1080p on `-O0` stage0 ELF** (PNG encode only `~8.8 ms` median; raw ELF pixel loops `~350 ms` dominate; CLI Python subprocess adds Python startup overhead).
- **Studio `/api/render-still`**: `640×360` median `15.83 ms` (`<50 ms` pass); native `1920×1080` via Studio median `100.3 ms` (recorded honestly, not asserted).
- **Studio `/api/live-frame` preview**: `640×360` uncached distinct frames median **`8.24 ms`** (`p95` `13.13 ms`, `<16 ms` pass) using documented adaptive proxy geometry upscaling; cached repeat median `0.95 ms`; `native=1` full-resolution mode median `37.73 ms` at `640×360`.

### Tier A TSX Compiler & Master `@remotion-rattle/renderer` Gate

- **Original 20 unmodified TSX fixtures** (`tools/tsx_compiler/fixtures/Root.tsx` + `comp01..20.tsx`, importing only `"react"` and `"remotion"`): `python3 tools/tsx_compiler/test_p2_tsx.py` → **`56/56 PASS`** (`20/20` compiled, `40/40` stills, `6/6` MP4s + VP9 WebM `ffprobe`-verified, pixel/SHA determinism, negative-`from` Sequence, `Loop` modulo SHA, `Freeze` region identity, props override, QOI `<Img>` exact, Tailwind colors, AAC audio mux, concurrency `1` vs `2` decoded MP4 frames bit-identical, Tier A never invokes Chrome verified by PATH decoy spies and static source grep). Re-run by worker after Round 2 additions: still **`56/56`** (`117.5 s`).
- **Extended 8 unmodified TSX fixtures** (`tools/tsx_compiler/fixtures_p2_extra/RootExtra.tsx` using `"zod"`, `"@remotion/zod-types"`, `"@remotion/layout-utils"`, `"@remotion/transitions"`): `test_p2_extra.py` → **`106/106 PASS`**:
  - `TSXTransitionFade` (`fade` + `linearTiming` overlap total `50` frames): frame 5 pure red `(220,38,38)`, frame 25 midpoint `(128,69,136)` strictly between, frame 45 pure blue.
  - `TSXTransitionSlide`: parallel slide block center shifts `~320 px` across overlap.
  - `TSXColorInterp` (`interpolateColors` official module): frames `0`/`20`/`40` = `(255,0,0)` / `(128,0,128)` / `(0,0,255)`.
  - `TSXFitText`: long heading fits within `494 px ≤ 500 px` card at computed font size; short props override gives larger `72 px` font; `fitTextOnNLines` fits 2 lines.
  - `TSXZodSchema` (real `zod@3.25.76` + `zColor`): valid props & overrides render; invalid `count:999`, `count:0`, `title:""`, `accent:"notacolor"` all reject non-zero with `ERR_ZOD_VALIDATION`; clean JSON Schema `propsSchema` emitted (`minimum`, `maximum`, `format: "color"`, `required`, `default`).
  - `TSXCalculateMetadata` (sync/async hook): default `640×360/60f`; `--props '{"seconds":4,"wide":true}'` resolves `960×360/120f` in `compositions`, stills and `ffprobe`-verified MP4s.
  - `TSXStillCard` (`<Still>`): `isStill: true`, `durationInFrames: 1`, renders PNG with `useCurrentFrame()` receiving requested frame.
  - `TSXDelayMedia`: `delayRender`/`continueRender` async barrier measured `barrierWaitMs = 38 ms`, `2` render attempts, timeout & `cancelRender` paths throw cleanly before native render.
- **Master gate `tests/p123_integration/tsx_renderer_gate.mjs` run by orchestrator** (all 20 Root comps rendered end-to-end via `require('@remotion-rattle/renderer')` using `bundle` → `getCompositions` → `selectComposition` → `renderMedia` with zero manual `.rscene` edits): **35/35 PASS** (`GATE_V2_RC = 0`), including:
  - `20/20` Root comps rendered to real MP4s with exact composition dimensions (including `1080×1920`, `1920×1080`, `800×450`, `480×480`) and `4/4` frames via `ffprobe -count_frames`, with `onProgress` callbacks invoked.
  - `inputProps` override changes rendered output SHA.
  - 8 `RootExtra` comps via `@remotion-rattle/renderer` (7 `renderMedia` 3-frame MP4s + `<Still>` via `renderStill` exact `640×360` PNG).
  - `renderMedia` rejects Zod-invalid `inputProps` (`count: 999999`).
  - `getCompositions` with `inputProps` dynamically re-evaluates `calculateMetadata` to `120` frames / `960` width.
  - `AbortSignal` abort mid-render rejects cleanly and cleans temp files/processes.
- `sdk_bridge_cli.mjs` also tested directly by TSX worker for NDJSON progress flushing, invalid range JSON errors, and both pre-created and mid-render `.cancel` file abort (`exit 1`, `{"ok":false,"cancelled":true}` stdout JSON, partial MP4 removed, `0` lingering `ffmpeg` or `remotion-rattle` processes).

### WASM `<Player>`, React `<Player>`/`<Thumbnail>`, WebCodecs & Media Parser (`packages/player`, `packages/media-parser`, `packages/webcodecs`)

`cd packages/player && node test_player_p2.mjs` → **all pass (`22.6 s`)**, verified by worker and PNG screenshot visually inspected by orchestrator:

- **WASM32 build facts:** `engine.wasm` is **`15,765` bytes**, **0 imports**, compiled from `packages/player/csrc/core_engine.c` via `clang --target=wasm32-unknown-unknown -O3 -nostdlib` + `wasm-ld` (integer-only math: Q16.16, CORDIC trig, integer easing). Rattle's own compiler emits x86-64 ELF only (`rattle/README.md:25`: *"Rattle only supports x86-64 Linux"*).
- **Bit-exact native == WASM:** `10/10` test frames (fractional `frame_q16`, negative `Sequence` trim, alpha, multiply/screen/add/difference blends, stars/lines/textures/rects/circles) produce **bit-identical SHA-256** in native x86-64 `.so` and WASM32 `.wasm`. Equivalent `.rscene` frame cross-checked against native Rattle ELF: region color means match exactly (`max` channel diff `0`, full-frame MAE `5.99`).
- **Math vs official Remotion CJS:** `random` max err **`0`**, `interpolate` **`0`** (3,000 cases), `spring` **`0`** (1,476 cases incl. `measureSpring`), `Easing`/`bezier` **`0`**.
- **Real Chrome 158 tests:** WebGPU adapter present (`google/swiftshader`); WGSL textured-quad pipeline verified via GPU buffer readback (`[200,100,50,255]` opaque, `[20,40,110,128]` premultiplied, `validationError = null`); headless SwiftShader canvas presentation probe is blank across flag combos so player auto-probes and falls back to `Canvas2D` (reason recorded). `PlayerRef` methods, monotonic `frameupdate` `detail.frame` events, `seeked`, `ended`, loop wrap, `setVolume` `GainNode` & running `AudioContext` + loaded `AudioWorklet` all verified; `<Thumbnail frame=42>` pixel hash equals `<Player@42>`; React `setState` `inputProps` mutation changes pixels (`[255,0,0,255] → [0,255,0,255]`) with **playhead preserved (`40`) and `mountCount = 1`**; `el.inputProps` custom element mutation without reload; `ResizeObserver` `autoSize` (`clientWidth` `760→540→760` while internal canvas stays `1920×1080`). Zero uncaught page errors.
- **1080p performance (22 ops, measured under load average `8.7`):** WASM `render_frame` only **mean `3.54 ms` / median `2.90 ms` (~282–345 fps)**; evaluation+encode+render median `6.20 ms` (~161 fps); full `seekTo` + present median **`7.70 ms` (~130 fps)** — all comfortably **≥60 fps**. (Headless SwiftShader `requestAnimationFrame` presentation rate is compositor-bound at ~17–25 fps under load; engine evaluation/present throughput gates measured explicitly and met with large margin.)
- **`media-parser` vs `ffprobe`:** MP4 H.264 + AAC (`640×360`, `30/1` fps, `60` frames, `duration 2.0 s`, demuxed `60` AVCC samples, `avcC` description `51` bytes, keyframes `[0, 30]`, sample duration sum `2.0 s` exact) and WebM VP9 (`320×180`, `25/1`, `30` frames) match `ffprobe`; PTS math uses WASM module.
- **WebCodecs in Chrome:** `extractFrames` demuxes MP4 (`avc1.64001e` + `avcC` description) and decodes via WebCodecs `VideoDecoder` (`prefer-software`): 60/60 samples decoded, sampled frames `640×360` non-blank with **MAE `0.97` vs ffmpeg** reference. `convertMedia` encodes 24 frames via WebCodecs `VideoEncoder` (`vp09.00.10.08`) into WebM container: `ffprobe` reports `vp9`, `320×180`, `24/1`, `nb_read_frames = 24`, duration `1 s`, and `ffmpeg` decodes **24** frames.

### Studio v5 (`studio/`)

`python3 tests/studio_v5/test_studio_v5.py -v` → **9/9 tests OK**, and unmodified `tests/p0/studio/test_studio_p0.py` → **9/9 OK** after integration (orchestrator re-ran P0 Studio after all work: `9` tests `OK` in `1.53 s`). `index.html` regenerates deterministically (identical SHA-256 across builds), all inline `<script>` blocks pass `node --check`, Playwright Chrome smoke run reports **0 `pageerror`s**. Both fixed screenshots visually inspected by orchestrator (transport `FRAME 001 / 240 00:00.03 / 00:08.00` with no stale `/150`, inspector green `valid` 0 errors on load and live transition `0 → 1 → 0` verified client & server, edited title visible on live canvas).
- HMR latency: file-watch `scene-changed` `154.1 ms`, `POST /api/scene` immediate notify `2.7 ms`.
- Jobs: SSE progress non-decreasing → terminal `done` (`16`-frame H.264 MP4 `ffprobe` `nb_read_frames = 16`, exact dims); mid-render cancel → `cancelled` with terminal SSE `cancelled`, output `409`, **0 orphan processes**; saturation → `429 ERR_RENDER_BUSY` (`Retry-After`); all 17 saturated jobs cancelled with 0 orphans.
- Security on all new endpoints: disallowed Origin `403 ERR_CORS_ORIGIN`, >16 MiB `413 ERR_BODY_TOO_LARGE`, path escapes `400 ERR_PATH_ESCAPE` with 0 secret bytes leaked, invalid job config `400 ERR_INVALID_CONFIG`, bearer auth enforced with `?token=` ignored and single-use HMR tickets, SSE client semaphore (`429 ERR_SSE_BUSY`), no `Access-Control-Allow-Origin: *`.

### Canonical Scene IR & Registry (`tools/scene_ir/`)

- `test_scene_ir.py`: **17/17 PASS** (also run with `jsonschema` 4.26 Draft 2020-12 cross-checking `schema.json` meta-validation, valid instances, and `fps:0` rejection). Line/col JSON-pointer positions verified exact; `fix_all_diagnostics` converges multi-error documents to 0 errors using Levenshtein typo fix-its; lexical `..`, absolute `/etc/passwd`, and symlink escapes return `ERR_PATH_ESCAPE`; all 30 content directives round-trip losslessly (`params` & quoted strings exact); real Rattle ELF renders **bit-identical SHA-256** across 4 sampled frames before vs after IR round-trip and through `.rscene → OTIO → .rscene` chain (`export_otio.py`); `Freeze active=true` gives bit-identical pixels at frames 2 and 14; negative `Sequence` `from=-5` shifts linear interpolation start by exact 5 local frames (`x0=50` from `0→200` over 20 frames); `Series` official offset recurrence `[0, 8, 33]` exact; `Loop times=3` starts `[0,10,20]`; `TransitionSeries` overlap duration `10` and span `50 = 30+30-10` exact with clean post-overlap frame (`(20,40,230)`).
- `test_registry.py`: **10/10 PASS** (string `id`s, `<Folder>` tree, `<Still>` 1-frame target, `defaultProps`+`inputProps` merge, `zColor` & bounds validation, `calculateMetadata` hook, `getRemotionEnvironment` exact 5-field shape, `RootManifest` byte-identical JSON round-trip & SHA-256, `$prop:` placeholder resolution).

### Render Barrier (`tools/render_barrier/`)

`test_render_barrier.py`: **6/6 PASS** (Python + Node ESM) — concurrent handle resolution before pure kernel runs, single-handle and cancel-all aborts before kernel invocation (kernel call count `0` on cancel/timeout), timeout precision (`~120.3 ms` for `120 ms` budget) with stuck handle label diagnostics, 300-frame × 4 handle loop leaves `0` leaked handles and bit-exact hashes.

---

## 7. Phase P3 Evidence

### Skia Display List IR, SkSL Compiler & `wgpu` Vulkan (`tools/skia_gpu/`)

`python3 tools/skia_gpu/test_skia_gpu.py` (runs `test_sksl_functions.py` too) → **ALL 150 CHECKS PASSED** (`exit 0`). Showcases visually inspected by orchestrator and clean.

- **CPU vs GPU (`wgpu` 24, real Vulkan backend `backend: "Vulkan"`, adapter `llvmpipe (LLVM 20.1.2, 256 bits)`, zero Vulkan validation errors):**
  - Linear gradient 512×256: **PSNR `inf` (bit-exact, max diff 0)**.
  - Gaussian blur 256×192 `σ=3.0`: **PSNR `inf` RGB / `inf` A (bit-exact)**.
  - Swirl plasma 384×256: **PSNR `84.08 dB`** (max diff 1 LSB).
  - Triangles 320×240 interior: **PSNR `inf`**; full frame: **PSNR `51.01 dB`** (`≥48` pass).
  - Showcase 1280×720 gradient: **PSNR `inf`**; SkSL-VM plasma vs WGSL plasma: **83.20 dB**; blur: **95.22 dB**.
- **SkSL compiler & C bytecode VM:** user helper functions via AST call-site inlining (zero C VM changes; static recursion-cycle rejection `f→f` and `a→b→a`; depth/slot/instruction budgets; `while` loops ≤4096 and constant `for` unroll ≤64; uniform default initializers and scalar→vector broadcast; explicit `iResolution`/`iTime` uniform mapping). Interpreter emulates float32 with single-precision libm calls -> **max error `0.000e+00` (bit-exact)** between AST interpreter and C VM across all 7 helper test shaders and `light_leak.sksl`. Malformed shaders rejected pre-VM with line/col; recursion/depth/bad bytecode rejected with guard canaries untouched.
- **Cross-render of our `light_leaks` SkSL export:** `/tmp/light_leaks_out/light_leak.sksl` (helper functions `hash21`, `vnoise`, `hueRotate`) compiled to bytecode (`ncode = 409`), rendered at 640×360 on C VM for `uHueShift = 0` vs `120`: mean abs RGB diff **`75.37`** (`100%` of active pixels differ >16); side-by-side PNG visually inspected (warm orange/coral vs green/cyan leaks).

### P3 4K Master Composite (`tests/p123_integration/p3_master_composite.py`)

Orchestrator ran on machine → **7/7 PASS**:
- `4K` (`3840×2160`) `wgpu` GPU linear gradient vs CPU reference: **PSNR `inf` (bit-exact)**.
- `1080p` `wgpu` GPU swirl plasma vs CPU reference: **PSNR `83.24 dB`** (`≥48` gate pass).
- Composite 4K stills (`3840×2160` exact PNG dimensions, `1.30 MB` PNG) combining: `wgpu` GPU gradient backdrop, pure-Rattle PBR `DamagedHelmet` (`15,452` tris) with silhouette cutout, Lottie `AndroidWave` (`LottieIR` + C AA rasterizer), decoded VP9-alpha WebM overlay (in-process `libav*` C FFI `VideoDecoder`), and a `wgpu` GPU plasma tile card. PNGs visually inspected by orchestrator: all layers distinct, crisp and composited cleanly.
- VP9-alpha decoded alpha min/max = **`[0, 255]`**; transparent corner alpha `0` produces **pixel diff `0`** against underlying scene (`corner_pixel_diff_from_transparency: 0` — zero black-box leakage).
- Animated Lottie and VP9-alpha layers change between frame 4 and frame 32 (region mean abs diff `2.39` and `27.56`); helmet camera angle rotates between frames.
- Repeat render of composite frame 4 has **bit-identical pixel SHA-256**.
- `1920×1080` composite MP4 piped straight to `ffmpeg -nostdin` (`0` raw `.rgb24` files on disk): `ffprobe` confirms `h264`, `1920×1080`, `nb_read_frames = 16`.

### Lottie (`tools/lottie/`)

`python3 tools/lottie/test_lottie_p3.py` → **ALL CHECKS PASSED** (~33 s). All PNGs visually inspected by orchestrator (Android robot with Airbnb logo, sailboat over wave, logo letterforms, `"BODYMOVIN"` lettering with splat, trim arc, mattes 2×2 and linear/radial gradients — all correct).
- 8 real public Lotties: exact `getLottieMetadata` (`width`, `height`, `fps`, `durationInFrames`, `durationInSeconds`), `LIR1` serialization round-trip byte-stable SHA; out-of-order frame evaluation produces **identical DrawList SHA-256 and identical pixel SHA-256** (100%).
- Keyframe cubic-bezier temporal easing matches Newton/bisection reference within `0.05 px` (midpoint `109.528` vs linear `~76`); color/opacity keyframes, hold keyframes, split position, group transforms/opacity, trim path monotonic pixel growth (`0 → 2456` lit px), repeater, precomp flattening, parent scale/offset all verified.
- Track mattes (`tt`/`td`, pairing verified from lottie-web `SVGRendererBase` source: `tp` target matte id if present else `layers[i-1]`): modes 1–4 exact factors (`ma`, `1-ma`, `luma*ma`, `1-luma*ma` with Rec.709 luma), premul-consistent scaling, matte source excluded from normal draw order; opaque circle area ratio `0.998` and complement `1.000`; luma center alphas `255/128/0` and inverted `0/127/255`; animated matte COM shift `+80.00 px`; precomp matte supported.
- Gradients `gf`/`gs` (linear `t=1` and radial `t=2`, animated endpoints & stop arrays, independent alpha stops, group transform of `s`/`e`): linear midpoint `(127,0,128)` (`1` LSB from 128), radial center/outer/pad correct, `90°` rotated group turns gradient vertical, alpha stop gradient alphas verified, `gf` on bezier path and `gs` gradient stroke verified.

### Rive `.riv` (`tools/rive/`)

`python3 tools/rive/test_rive_p3.py` → **ALL P3-RIVE TESTS PASSED** (`44 s`). Rendered real artboards visually inspected by orchestrator (`off_road_car` detailed monster jeep with rubber duck & fishing rod, `juice` smiling walking glass with straw, `solar-system` radial glow & orbit, `coin`, `popsicle_loader` — all faithful).
- 12 official `.riv` test assets from `rive-app/rive-runtime` (SHA-256 manifest committed): all parsed **byte-exact (`trailing = 0` unconsumed bytes)**, **0 slot reference violations across 4,000+ references**, Core class definitions from 370 official `*_base.hpp`/`core_registry.hpp` headers (`368` classes, `695` properties). `39` `LinearAnimation` entries across 12 files with `duration_in_seconds == duration / fps` (`LinearAnimation.fps`).
- Timing & loop behavior exact: loop wrap `frame == duration` bit-identical RGBA, `oneShot` clamp, `pingPong` mirror symmetry, work-area `[60,240]` wrap.
- Keyframe math exact: linear `50.0@5`, hold step at boundary, cubic `(0.42,0,0.58,1)` midpoint `50.000000` and ease-in midpoint `31.536`, color half red→blue `0xFF800080`, bool/uint discrete hold.
- Determinism: out-of-order `[7,0,3,1,9,2]` vs sorted evaluation yields **identical DrawList SHA-256 and RGBA SHA-256** on 3 files; 3 separate OS processes give identical PNG SHA-256.
- Synthetic `.riv` **encoder → reader** round-trip + exact geometry pixel checks (rounded rect corner clipping, ellipse area ratio `0.784 ≈ π/4`, triangle centroid `(100,116.7)`, cubic blob area `5024` vs `π·40² = 5027`, parent offset/scale/rotation centroids, opacity multiplication `0.5×0.25 → alpha 32`, linear/radial gradient colors). `RIVIR1` round-trip byte-identical on all 12 compiled IRs.
- MP4 render `rocket_press.mp4`: `ffprobe` `600×600`, `60` frames, `60` fps, `h264`/`yuv420p`. `.rscene` bridge renders in native Rattle ELF under `ulimit -s 8192` (`rc = 0`, exact byte count `703,950`, non-blank).

### Cloud Lambda & Cloud Run (`cloud/`)

`node cloud/tests/run_cloud_tests.mjs` → **9/9 PASS** (~49 s):
- **SigV4:** 17 captured AWS wire requests independently re-signed with `node:crypto` from raw bytes → all signatures valid; `deployFunction` JSON shape (`Runtime: "provided.al2023"`, `Handler: "bootstrap"`, `Architectures: ["x86_64"]`, `MemorySize`, `Timeout`, `Code.ZipFile`) and `nodejs22.x` mode verified against mock server; ARM64 `e_machine` mismatch refused (AArch64 stub packages cleanly); site fetched over HTTP from mock S3.
- **Custom runtime contract:** `bootstrap` → `runtime.mjs` with `AWS_LAMBDA_RUNTIME_API` pointing to mock server: `polls=4`, `/response` `2`, `/error` `1` with matching request IDs and `Lambda-Runtime-Function-Error-Type` header; real chunk renders produced `ffprobe` `64×64, 8 frames, h264 + aac`.
- **Lambda fan-out E2E:** 48-frame scene in 4 chunks (`framesPerLambda=12`) running real Rattle ELF + ffmpeg workers -> monotonic progress (intermediate `0.25`), `done=true`, `overallProgress=1`, final MP4 `ffprobe` `320×180, h264/yuv420p, 30/1, 48 frames, aac`. Two identical runs produce identical per-chunk SHA, **identical final MP4 bytes**, and identical decoded frame SHA (`94b41316...`). HMAC webhook valid on genuine body, false on 1-byte tamper or wrong secret; retry tests (flaky → 3 attempts delivered; 500 → 3 attempts not delivered recorded).
- **Cancellation & cleanup:** mid-render cancel after 1 chunk → `chunksCompleted=1/24`, `skippedInvocations=23`, `cancelled=true`, `done=false`, `outputFile=null`, `timeToCancelInMs` numeric, `successWebhooks=0`, no `out.mp4`. `deleteRender` deletes S3 keys (subsequent GET `404`) and cancels in-progress first.
- **Cloud Run:** `deployService` mock Admin API verifies bearer token and CPU/memory/concurrency/timeout and optional GPU L4 config (`nvidia.com/gpu: "1"`, nodeSelector/annotations for `nvidia-l4`; absent when GPU off); `401` unauthorized, `409` update path. Local `service-server.mjs` bearer auth `401`/`200`; `renderMediaOnCloudrun` over HTTP returns `gs://...` output with local MP4 verified `320×180`, `48` frames, `h264+aac`; cancel `1/24` completed with only `2/24` HTTP chunk requests dispatched and no success webhook; still PNG `320×180`.
- **Packaging & real Docker:** `build/lambda-dist/` zips built and verified (`zipfile.testzip() = None`, `bootstrap` + `bin/remotion-rattle` `0755`, ~698 KB compressed containing exact `2,494,464` B binary). **Docker image actually built** via `docker build -f cloud/cloudrun/Dockerfile` and **container smoke-tested** (non-root UID `10001`, Node 18, ffmpeg 5.1, static Rattle ELF in `/app/bin/`: `/healthz` 200, unauth render `401`, bearer still PNG `64×64`, 2-chunk render + finalize MP4 `64×64, 8` frames `h264+aac`; container removed afterwards). IAM policy JSON files contain no wildcard `Action`/`Resource`.

### Sandboxing, Fuzzing & Observability (`tools/sandbox/`, `tools/telemetry/`)

All suites run and passing together:
- `test_sandbox.py` **8/8 PASS**: Rattle ELF renders inside sandbox cleanly (`rc 0`, exact `12,288` raw bytes, 0 stderr); filesystem escapes `/etc/passwd` `EACCES(13)`, outside script `ENOENT(2)`, write outside allowed dir `EACCES(13)` (no marker file created), write into read-only asset dir `EROFS(30)`, allowed write succeeds; seccomp filter **30 blocked syscalls all `errno=1 EPERM`** while `getpid` allowed (control without filter returns non-`EPERM` codes, proving filter selectivity); `RLIMIT_FSIZE` caps 10 MB write at `1,048,576` bytes (`EFBIG`), `RLIMIT_AS` rejects 512 MB `mmap` (`ENOMEM`), `RLIMIT_CPU` kills 5 s spin at `~1.05 s` (`SIGKILL`).
- `test_network_egress.py` **6/6 PASS**: `--block-network` / `strict-net` `socket(AF_INET)` and `socket(AF_INET6)` fail with **`errno=1 EPERM`** while `socket(AF_UNIX)` succeeds and `getpid` works; control without flag opens `AF_INET` and connects to loopback TCP server (`200 OK`); loopback connect inside block-network fails `EPERM` with 0 new server connections; inherited fds `3..1023` closed (`inherited_open_fds = 0`); Rattle render still exact bytes with network blocked.
- `fuzz_escape_suite.py` **180/180 PASS** (8 mutation categories including traversal, NUL bytes, extreme ints, 10 KB strings): **0 timeouts, 0 signal crashes, 0 escape marker files created**, all 25 path traversal inputs rejected (`ERR_PATH_ESCAPE`), **0 non-empty stdout on error**, assets and outside secret unchanged, post-fuzz known-good render bit-identical to unsandboxed render. Error exit codes `0/3/4/5` with structured NDJSON codes (`ERR_PATH_ESCAPE`, `ERR_PARSE_INT`, `ERR_UNKNOWN_DIRECTIVE`, etc.).
- `test_telemetry.py` **4/4 PASS** and `test_metrics_presign.py` **8/8 PASS**:
  - OpenTelemetry OTLP/JSON spans from real multi-chunk render (parent + 4 chunk spans sharing `traceId`) exported to file and received over real HTTP POST by local OTLP collector (`/v1/traces`).
  - Prometheus `/metrics` HTTP endpoint returns exact `Content-Type: text/plain; version=0.0.4; charset=utf-8` and parseable exposition (histograms `_bucket` in ascending `le` order including `+Inf`, `_count`, `_sum`; label escaping verified).
  - CloudWatch `PutMetricData` builder validates AWS constraints (≤10 dimensions, unit enum, `Value` xor `StatisticValues`) and sends JSON to local mock collector (received exact metrics, units and statistics).
  - **SigV4 presigned S3 URLs:** `verify_presigned_url_signature` accepts valid and rejects tampered signature, tampered `X-Amz-Expires`, expired timestamps, wrong method; matches a second independent Python reference signer byte-for-byte on full URLs (virtual-hosted, path-style, session-token, percent-encoded special characters). Real HTTP against local mock S3: presigned **PUT `200`** then presigned **GET `200`** returning exact uploaded bytes, tampered signature **`403 SignatureDoesNotMatch`**, expired **`403`**.

---

## 8. Granular Package Limitations (honest, non-blocking)

- **`remotion_math4`:** string `random` hashes UTF-8 bytes (exact for ASCII; JS hashes UTF-16 code units for non-ASCII — in JS land our `<Player>`/TSX shim uses exact UTF-16 port with `0` error); numeric `random` exact for integers `|seed| ≤ 9e8` and fractional seeds within Q16 precision (`|seed| ≤ 1000`); `random(null)` is deterministic fallback rather than non-deterministic `Math.random`; `Easing.spring` and `interpolate` `wrap` extrapolation mode not included; default `durationRestThreshold` stored as nearest Q16.16 (`0.00500488`). `interpolateColors` official JS RGB matched to `0` channel diff; `LinearRgb`/`Hsl`/`Oklch` compared to Python reference (official Remotion `interpolateColors` supports RGB).
- **`remotion_imgcodec`:** non-palette color-key `tRNS` (transparent single gray/RGB color key) is not applied; palette `tRNS` alpha IS supported and tested. All color types, depths and Adam7 interlace pass bit-exact tests.
- **`remotion_img2`:** JPEG rounding ≤3 LSB vs libjpeg/PIL (`PSNR 62–69 dB`); CMYK Adobe transform `0` tested (`YCCK` transform `2` implemented but no fixture); random/negative `playbackRate` seeks to prior keyframe per request rather than caching whole GOP frames in RAM (sequential forward has `0` seeks). Lossy alpha codecs quantize alpha slightly (VP9 alpha within tolerance).
- **`remotion_3d_v2` / `tools/three_pbr`:** `metallicRoughnessTexture`/`emissiveTexture` approximated by sampled channel means; normal/occlusion textures ignored; base texture sampling nearest-neighbor; `BLEND` alpha treated as `OPAQUE` (`MASK` alpha cutout implemented and tested); Q16.16 sRGB gamma approximated as `2.0` square; single directional shadow map (minor self-shadow speckle visible on flat grazing slabs at default bias — ground cast shadows and curved model renders clean).
- **`tools/tsx_compiler` (Tier A, zero Chromium):** built-in Rattle vector font is uppercase-oriented (`VTEXT` text opacity pre-blended toward background; `flip` mapped to fade and `clockWipe` to wipe in `TransitionSeries` with warning; `wipe` uses hard-edge cover rect on outgoing bg); no arbitrary `overflow:hidden` clip-path/CSS grid filter/backdrop/pseudo-elements/SVG `<path>`/`mix-blend-mode`; CSS rotation exact on `<Img>` via `SPRITE` and approximated on boxes/text (Tier B Chrome plugin available opt-in for arbitrary DOM/CSS/WebGL layers); `delayRender` async data must be cached at module scope across retry attempts (no persistent React state across async retries; max 10 attempts); `fitText` returns a `Number` object with `.fontSize` property (`typeof` is `'object'`); `zMatrix` maps to flat numeric array schema; CLI `render` rejects frame ranges exceeding resolved duration instead of silently clamping.
- **`tools/skia_gpu` SkSL:** value parameters + return values supported (`out`/`inout` params not supported — `void` helpers have no side effects); no `break`/`continue`, function overloads, arrays, matrices or extern mutable globals; `for` loops must have constant bounds (`≤64`, unrolled); dynamic loops use `while` (`≤4096`).
- **`tools/lottie`:** remaining unimplemented Bodymovin features: layer masks `masksProperties`/`ks` (distinct from `tt` track mattes which ARE implemented), effects, image layers `ty:2`, audio layers, expressions, `mm` merge paths, gradient highlight, dash on Lottie strokes, miter/bevel joins on Lottie strokes, glyph-outline text layout (text rendered via host Pillow font in LottieIR rasterizer); `.rscene` export approximates arbitrary Bezier fills as strips and gradient fills by midpoint color (full fidelity via LottieIR C rasterizer).
- **`tools/rive`:** Phase-1 vector artboard + `LinearAnimation` scope — **state machines, `rive-cpp` FFI, bone skinning mesh deformation, text/image/audio layers, clipping/trim/feather, non-srcOver blend modes, elastic interpolators** not implemented (bone transform keyframes apply to bone nodes; skinned mesh vertices are not deformed); miter/bevel stroke joins render as round. `rive_cpp_ffi.py` documents C ABI and raises `RiveCppNotBuiltError` — never simulated.
- **Cloud packages:** `renderFrames` in Node SDK supports `.rscene`/image sequences (rejects `.tsx` explicitly with clear error); SDK audio-only/codec mapping for `.tsx` via bridge supports `h264` and `vp9`; Lambda ARM64 Graviton runtime cannot execute x86-64 Rattle ELF (refused at packaging time by `e_machine` check); real Lambda runtime needs an FFmpeg layer or bundled ffmpeg binary on real AWS.

---

## 9. External Blockers (not claimed as passed)

1. **Proved self-hosted `-O3` (`o3=True`, `whole_program=True`) + verified `Simd<u16,16>` + tile threads (`≥60 fps` 720p gate, native 1080p `<50 ms` still):**
   - Verified from source: `rattle/build/rattle` self-hosted compiler binary does not exist (`rattle/build/` contains only `call-table`, `mounts`, `x86-model`); `stage0.sh` exits `2` unless first argument is `--unproved`. Upstream self-hosted bootstrap is estimated at 4–6 hours on 12 cores / 32 GiB RAM (devbox has 4 cores / 16 GiB RAM and `swap` 8 GiB).
   - Measured stage0 binary properties: `-O0` code spills locals to stack (`objdump` shows `0` SIMD registers on P0 ELF), giving `5.07 fps` 720p baseline throughput and `~350 ms` CPU for a typical `1920×1080` `still` raw render. All our tests honored Rattle's moat where available (bit-exact determinism, tiny ~`2.5 MB` ELF, `<50 ms` direct native ELF cold start at small resolutions ~`1.4 ms` for 64×64, `0` AnTT proof holes).
2. **Rattle-emitted WASM32 and ARM64 targets:** `rattle/README.md:25` states *"Rattle only supports x86-64 Linux"*; `stage0.sh` emits x86-64 ELF only. `<Player>` browser WASM32 is compiled from our shared integer-only C core via LLVM `clang --target=wasm32` + `wasm-ld` and proven bit-exact vs native x86-64. Real AWS Lambda ARM64 Graviton execution of a Rattle binary requires an ARM64 Rattle compiler backend.
3. **Real AWS Lambda / GCP Cloud Run deployment, credentials & spend:** no AWS keys (`~/.aws` absent, `AWS_*` env unset) and `gcloud` CLI unauthenticated; real cloud spend was not authorized. All Lambda/Cloud Run logic, SigV4/HMAC cryptography, custom Runtime API contract, fan-out, stitching, cancellation, progress, IAM scopes and Docker image build are tested against local emulators and real local Docker containers. The 10-minute 4K@60 100-worker `<45 s` wall-time benchmark on real AWS Lambda is **not** run or claimed.
4. **Physical GPU (`/dev/dri`) & Cloud Run L4 GPU throughput:** host has no `/dev/dri` and `vulkaninfo` reports `PHYSICAL_DEVICE_TYPE_CPU` (`llvmpipe` Mesa software Vulkan driver). `wgpu` runs genuine Vulkan compute & render pipelines through SPIR-V on `llvmpipe` and passes **PSNR ≥48 dB** numerical golden checks, but physical L4 GPU ≥30 fps 4K throughput is **not** measured or claimed.
5. **Landlock LSM kernel support:** host kernel `6.18.65` reports `/sys/kernel/security/lsm = lockdown,capability` and `# CONFIG_SECURITY_LANDLOCK is not set` in `/proc/config.gz`; `syscall(SYS_landlock_create_ruleset, NULL, 0, VERSION)` returns `ENOSYS` (`errno 38`). Landlock code is implemented and compiled (`-Wall -Wextra -Werror`) and reports explicit error when forced (`--fs-backend landlock` exit `3`), while default auto mode uses the tested `jail-chroot-userns` + seccomp-bpf + rlimits confinement (`EACCES`/`EROFS`/`EPERM` verified). Containers (Docker) share this host kernel, so Landlock cannot execute inside containers on this machine either.
6. **`rive-cpp` C++ runtime build:** requires Premake5, ~166 MB source tree with unvendored submodules (HarfBuzz, SheenBidi, GLFW, libpng, etc.), OpenGL development headers (absent) and a Skia/Rive renderer target — outside the feasible build envelope here. Honest fixed-step C ABI contract provided; pure `RiveIR` Phase-1 vector linear animation is built and verified instead.

---

## 10. Final Consolidated Sequential Regression Sweep (Quiet Machine)

Two-phase final gate executed on an idle devbox with default `ulimit -s 8192`:

### Phase A — Master sequential sweep (`tests/p123_integration/run_master_regression.py`, 865.3 s wall)

Every P0–P3 subsystem suite executed **sequentially** with zero parallel worker contention and process-group cleanup on timeout. **38 of 38 genuine product suites passed (`rc = 0`)**:

| Group | Suites run sequentially (all `rc=0`) |
|---|---|
| Formal proofs & P0 | `./scripts/check-proofs.sh`; `check_all_anTT_proofs.py` (`--no-cache` internally: **502 admitted / 0 rejected / 0 holes** across 9/9 projects); P0 `--self-test` under `ulimit -s 8192`; P0 Studio `tests/p0/studio/test_studio_p0.py`; P0 cross-tool `tests/p0/acceptance/test_e2e_cross.py` |
| Pure-Rattle standalone ELF determinism | `math4` (`72,087` B out, SHA `990ad860...`), `paths2` (`2,928,512` B, `ff148abb...`), `rgba2` (`3,311,112` B, `dd34b664...`), `dsp4` (`99,182` B, `90e9dbe3...`), and unified 9-crate ELF (`25` B `UNIFIED:8c49daeb66d3c2da`, SHA `5dbf6a5d...`) each run twice with **byte-identical stdout** |
| Cross-cutting modules | Scene IR (`17/17` + JSON Schema cross-check), CompositionRegistry (`10/10`), render barrier (`6/6`), transitions extra (`12/12`), light leaks (`7/7`) |
| Media, fonts & codecs | HarfBuzz/FreeType SSIM, direct C `libav*` FFI, streaming media pipe bridge, 600s audio drift check, 4-track 600s C mixer (`24.0 s`), full output codec matrix incl. RF64 (`95.5 s`) |
| P2 TSX, SDKs, Player, Studio | Tier A TSX original (`56/56`, `116.9 s`), Tier A extra (`106/106`, `74.2 s`), master `@remotion-rattle/renderer` TSX gate (`35/35`, `79.2 s`), full `packages/cli/tests/run_all.sh` (Python ctypes, Node N-API, Rust, PyO3, unified CLI, MCP — `51.8 s`), WASM `<Player>` + React + WebCodecs + media-parser (`15.2 s`), Studio v5 (`9/9`, `16.0 s`) |
| P3 ecosystem, security & cloud | Skia/SkSL/`wgpu` (`150` checks, `20.8 s`), Lottie (`15.3 s`), Rive (`17.1 s`), 4K master composite (`7/7`, `241.3 s`), sandbox/seccomp/rlimits (`8/8`), network egress block (`6/6`), 180-case fuzz escape suite (`0` escapes), OTel telemetry, Prometheus/CloudWatch/SigV4 presign, Cloud Lambda + Cloud Run emulator suites (`9/9`, `18.1 s` incl. Docker verification path) |

*Invocation note from the sweep run:* the sweep's generic ELF determinism loop also invoked three **mode-argument harness binaries** (`imgcodec_harness`, `img2_harness`, `3d_v2_harness`) with **no `argv[1]` mode selector and empty stdin**, producing their designed usage exit `rc = 2` (giving raw sweep tally `38/41` and `SWEEP_EXIT = 1`). Those three harnesses take `<mode>` in `argv[1]` and fixture bytes on stdin — they are not zero-arg self-test binaries. `run_master_regression.py` was corrected so the no-arg determinism loop runs only the 5 self-contained ELFs and all 9 crates are exercised through their proper fixture drivers.

### Phase B — All 8 pure-Rattle crate fixture drivers run sequentially (`63.46 s` total, all `rc = 0`)

| Driver | Result | Wall |
|---|---|---:|
| `scripts/p1/run_math4_tests.py` | PASS (repeat SHA & official-JS tolerance gates) | `0.62 s` |
| `scripts/p1/run_paths2_tests.py` | PASS (repeat SHA `ff148abb...`, SVG/arc/raster gates) | `5.19 s` |
| `scripts/p1/run_rgba2_tests.py` | PASS (`98/98`, blend/group-opacity/blur/timeline) | `7.99 s` |
| `scripts/p1/run_dsp4_tests.py` | PASS (drift-free sample math, FFT, WSOLA, captions) | `1.02 s` |
| `scripts/p1/run_imgcodec_tests.py` | PASS (`89/89` PNG bit-exact incl. Adam7 & GIF LZW/disposal) | `1.17 s` |
| `scripts/p1/run_img2_tests.py` | PASS (JPEG PSNR incl. 1080p decode, LRU, resampler) | `16.94 s` |
| `scripts/p1/run_fonts_layout_tests.py` | PASS (cmap/hmtx/kerning/glyph IoU + 119 Flex/Grid assertions) | `1.57 s` |
| `scripts/p1/run_3d_v2_tests.py` | PASS (`59/59`, Z-buffer/PBR/shadows/MSAA/glTF/VideoTexture + AnTT) | `29.73 s` |

**Combined final result:** **49/49** non-superseded checks pass (`all_gates_green = true` in `/tmp/p123_final_verification_summary.json` on the devbox, alongside `/tmp/p123_master_regression_report.json` and `/tmp/p123_pure_drivers_report.json`). P0 main binary SHA-256 remained `18e7d11913ede3ee8aae7d960c2b1cb7b8eec52ac9c82e035140bacf0a827fa3` and `build/stage0-work/Crate_core` mtime remained `2026-12-19 12:25:16.889788622 +0000` after the entire sweep.
