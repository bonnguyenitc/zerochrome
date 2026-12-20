# @remotion-rattle/player

WASM32 composition engine + framework-agnostic `<rattle-player>` Web Component +
React `<Player>` / `<Thumbnail>` wrappers.

## Why a separate C core? (Rattle compiler status)

Rattle's compiler has **no wasm32 backend today**: `/home/antigravity/rattle/rattle/README.md`
line 25 states *"Rattle only supports x86-64 Linux."* and `build/remotion-rattle` is an
ELF 64-bit x86-64 binary. This package therefore compiles a pure-C Scene IR
interpreter / compositor core (`csrc/core_engine.c`) twice:

| Target | Toolchain | Output |
|---|---|---|
| WASM32 (browser) | `clang --target=wasm32-unknown-unknown -O3 -nostdlib -ffreestanding -fno-builtin ...` + `wasm-ld` | `build/engine.wasm` (~16 KB, **zero imports**, 96 MiB initial memory, 80 MiB BSS arena) |
| x86-64 Linux (host cross-check) | `gcc -O3 -shared -fPIC` | `build/libcore_native.so` |

Both builds execute the *same source* with **integer-only** fixed-point math
(Q16.16 positions, integer CORDIC sin/cos, integer easing, straight-alpha
compositor with 5 blend modes). `test_player_p2.mjs` proves bit-exact SHA-256
equality between the native x86-64 and WASM32 RGBA framebuffers on identical
Scene IR packets (10 frames incl. fractional `frame_q16`, negative `Sequence`
trims, alpha, blend modes, textures, stars) and also cross-checks layout/color
against the native Rattle ELF rendering an equivalent `.rscene`.

## Build

```bash
cd packages/player
npm run build:wasm     # -> build/engine.wasm
npm run build:native   # -> build/libcore_native.so
npm test               # full Node + real Google Chrome test suite
```

Requires `clang`/`wasm-ld` 18+, `gcc`, `node` 22+, `ffmpeg`/`ffprobe`, `/usr/bin/google-chrome`.
Node dependencies are installed locally (`packages/player/node_modules`); `npm install`
also needs the `@remotion-rattle/player` symlink in `node_modules/` for bare-specifier
imports in `test-app/main.jsx` (`node_modules/@remotion-rattle/player -> ../..`).

## Scene IR binary packet

Header (32 bytes, 8 × little-endian `int32`): `width, height, fps_num, fps_den,
durationInFrames, n_ops, flags, reserved`. Then `n_ops` × 64-byte op records
(16 × `int32`): `kind, from_q16, dur_q16, ease, payload[12]`.
Ops are active iff `from_q16 <= frame_q16 < from_q16 + dur_q16` (negative
`from_q16` supported). See the header comment of `csrc/core_engine.c` for the
exact per-kind layout and exported functions (`render_frame`, `tex_alloc`,
`stts_total_delta`, `rational_fps_q16`, ...).

Op kinds: `1 BG_SOLID`, `2 BG_GRADIENT` (vertical/horizontal/diagonal, LUT),
`3 RECT` (animated x/y, integer AA), `4 CIRCLE` (animated cx/cy/r, integer AA),
`5 STAR` (CORDIC vertices, 4× vertical supersampled scanline AA),
`6 LINE` (capsule scanline AA), `7 IMAGE` (RGBA32 texture slots, bilinear/nearest,
tint). Blend modes: normal, multiply, screen, add, difference.

## Javascript API

### Hooks / composition components (Remotion-compatible)

```js
import { Player, useCurrentFrame, useVideoConfig, spring, interpolate, Easing, random } from '@remotion-rattle/player';

function MyComp(props) {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const s = spring({ frame, fps, config: { damping: 14, stiffness: 120 } });
  return [
    { kind: 'bg_gradient', r0: 12, g0: 16, b0: 36, r1: 46, g1: 18, b1: 72, dir: 2 },
    { kind: 'rect', x: interpolate(frame, [0, 60], [-400, 200]), y: 330, w: 400 * s, h: 280 * s, color: props.accentColor },
    { kind: 'circle', cx: 900, cy: 400 + Math.sin(frame / 8) * 120, r: 40, color: [90, 255, 230, 210], blend: 'screen' },
    { kind: 'star', cx: 1500, cy: 260, outerR: 100, innerR: 42, points: 5, rot: (frame / fps) * 1.2, color: '#ffdc5a' },
  ];
}
MyComp.meta = { width: 1920, height: 1080, fps: 30, durationInFrames: 180 };

<Player ref={ref} component={MyComp} inputProps={{ accentColor: '#ff3b30' }} loop muted />
<Thumbnail component={MyComp} inputProps={{ accentColor: '#ff3b30' }} frame={42} />
```

`math.mjs` is an exact port of official Remotion `random`, `interpolate`,
`Easing` (incl. `bezier`) and `spring`/`measureSpring`/`springCalculation`
(matches official Remotion CJS to 0 error on the test corpus).

`timeline.mjs` provides `Sequence` (negative `from` supported), `Series`,
`Loop`, `Freeze`, `TransitionSeries` (fade/slide/wipe overlap presentation),
`useCurrentFrame`, `useVideoConfig`, `withFrameContext`.

### Declarative `<rattle-player>` Web Component

```js
const el = document.querySelector('rattle-player');
el.scene = {
  width: 640, height: 360, fps: 30, durationInFrames: 120,
  ops: [
    { kind: 'bg_gradient', r0: 8, g0: 8, b0: 20, r1: 40, g1: 10, b1: 50, dir: 1 },
    { kind: 'rect', from: 0, dur: 120, ease: 'smoothstep', x: [40, 430], y: 62, w: 150, h: 84, color: '@accentColor' },
    { kind: 'circle', from: 20, dur: 80, ease: 'inQuad', cx: [100, 540], cy: [286, 120], r: [24, 44], color: '#33ddff' },
  ],
};
el.inputProps = { accentColor: '#ff3b30' }; // live mutation -> re-renders current frame, no reload
el.play(); el.seekTo(24); el.setVolume(0.5);
```

Attributes/properties: `wasm-url`, `width`, `height`, `fps`, `duration` /
`duration-in-frames`, `frame`, `autoplay`, `loop`, `muted`, `playback-rate`,
`volume`, `controls`, `auto-size`, `composition-id`; JS properties: `scene`,
`component`, `composition`, `inputProps`, `defaultProps`, `playerRef`.
Shadow DOM contains a `<canvas>`; `autoSize` uses `ResizeObserver` to track CSS
size while keeping the 1920×1080 internal buffer.

### PlayerRef API (React `ref`, custom element, `.playerRef`)

`play()`, `pause()`, `toggle()`, `seekTo(frame)`, `setVolume(v)`, `getVolume()`,
`requestFullscreen()`, `exitFullscreen()`, `getCurrentFrame()`, `isPlaying()`,
`getVideoConfig()`, `setInputProps(props)` / `inputProps`, `setPlaybackRate(r)`,
`renderFrameNow(frame, { present })`, `uploadTexture(id, w, h, rgba)`,
`readPixels()`, `getPixel(x, y)`, `getFrameHash()`, `getCanvasHash()`,
`getBackend()`, `getBackendInfo()`, `getAudioInfo()`.
Events: `frameupdate` (`{frame}`), `seeked` (`{frame}`), `play`, `pause`,
`ended` (`{frame}`), `error`, `ratechange` (`{playbackRate}`), `resize`
(`{width, height}`). Subscribe via DOM `addEventListener` (callback receives
`CustomEvent` with `.detail`), `.on(type, cb)` (callback receives `detail`,
returns unsubscribe) or React props `onFrameUpdate`, `onSeeked`, `onEnded`,
`onPlay`, `onPause`, `onError`, `onRateChange`, `onResize`, `onReady`.

### Rendering backends & audio

1. **WebGPU** — `navigator.gpu.requestAdapter()` → device → WGSL fullscreen
   textured quad (`rgba8unorm` source texture written from the WASM framebuffer,
   premultiplied output). Before committing, a 16×16 canvas presentation probe
   runs; headless SwiftShader Chrome cannot composite WebGPU canvases (blank
   snapshot), so the player automatically falls back to Canvas2D there.
   `validateWebGpuPipeline()` verifies the real WGSL pipeline via GPU buffer
   readback independent of canvas compositing.
2. **Canvas2D** — `putImageData` from the WASM RGBA framebuffer.

Audio: lazily creates `AudioContext` on `play()`, a `GainNode` controlled by
`setVolume`/`muted`, and an `AudioWorkletNode` registered from an inline Blob
module (`rattle-timeline-processor`) as the timeline source. Audio failures
never break visual playback.
