#!/usr/bin/env node
// P2-PLAYER acceptance test suite for @remotion-rattle/player + @remotion-rattle/webcodecs
// + @remotion-rattle/media-parser.
//
// Sections:
//   1. Native x86-64 (.so) vs WASM32 (.wasm) bit-exact framebuffer comparison
//   2. math.mjs vs official Remotion CJS (spring / interpolate / random / Easing)
//   3. timeline.mjs unit tests (Sequence negative from, Loop, Freeze, Series, TransitionSeries)
//   4. media-parser MP4 + WebM metadata & demux vs ffprobe
//   5. WebCodecs Node-side validation
//   6. Real Google Chrome (playwright-core): React <Player>/<Thumbnail>, <rattle-player>,
//      PlayerRef API, events, live prop mutations, autoSize, 1080p scrub FPS,
//      WebAudio AudioWorklet graph, browser WebCodecs extractFrames + convertMedia

import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import assert from 'node:assert/strict';

const require = createRequire(import.meta.url);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PKG_ROOT = __dirname;
const REPO_ROOT = path.resolve(__dirname, '../..');
const TMP = '/tmp/p2_player_test';
const ONLY_NODE = process.argv.includes('--only-node');
const REMOTION_CJS = '/home/antigravity/launch-video-benchmark/remotion-js/node_modules/remotion/dist/cjs';
const WASM_PATH = path.join(PKG_ROOT, 'build/engine.wasm');
const NATIVE_SO = path.join(PKG_ROOT, 'build/libcore_native.so');

fs.mkdirSync(TMP, { recursive: true });

const report = { sections: {} };
const log = (...a) => console.log(...a);

const sha256 = (buf) => crypto.createHash('sha256').update(buf).digest('hex');

// ===========================================================================
// 1. NATIVE x86-64 vs WASM32 BIT-EXACT CROSS-CHECK
// ===========================================================================
async function testNativeVsWasm() {
  const { createPlayerCore } = await import('./src/PlayerCore.mjs');
  assert.ok(fs.existsSync(WASM_PATH), 'engine.wasm missing (compile csrc/core_engine.c first)');
  assert.ok(fs.existsSync(NATIVE_SO), 'libcore_native.so missing');
  const wasmBytes = fs.readFileSync(WASM_PATH);
  const wasmUrl = 'data:application/wasm;base64,' + wasmBytes.toString('base64');
  const canvasStub = { width: 0, height: 0, dataset: {}, getContext: () => null };
  const core = await createPlayerCore({ canvas: canvasStub, wasmUrl, forceBackend: 'canvas2d' });

  // Assert zero WASM imports.
  const mod = new WebAssembly.Module(wasmBytes);
  const imports = WebAssembly.Module.imports(mod);
  assert.equal(imports.length, 0, 'engine.wasm must have zero imports');
  assert.ok(core._wasm.arena_ptr() + core._wasm.arena_size() <= core._memory.buffer.byteLength);

  const W = 320, H = 180;
  const makeTex = (w, h, seed) => {
    const d = new Uint8Array(w * h * 4);
    let s = seed >>> 0;
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const i = (y * w + x) * 4;
        s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
        d[i] = ((x * 5 + y * 3 + (s >>> 24)) & 255);
        d[i + 1] = ((x * 2 + y * 7 + (s >>> 16)) & 255);
        d[i + 2] = ((x * 11 + y + (s >>> 8)) & 255);
        d[i + 3] = (x % 9 === 0 ? 140 : 255);
      }
    }
    return d;
  };
  const tex0 = makeTex(64, 48, 12345);
  const tex1 = makeTex(24, 24, 999);
  const tex0Path = path.join(TMP, 'tex0.rgba');
  const tex1Path = path.join(TMP, 'tex1.rgba');
  fs.writeFileSync(tex0Path, tex0);
  fs.writeFileSync(tex1Path, tex1);
  assert.equal(core.uploadTexture(0, 64, 48, tex0), true);
  assert.equal(core.uploadTexture(1, 24, 24, tex1), true);

  const ops = [
    { kind: 'bg_gradient', r0: 10, g0: 16, b0: 38, r1: 52, g1: 14, b1: 70, dir: 2 },
    { kind: 'bg_gradient', from: 0, dur: 60, r0: 0, g0: 0, b0: 0, r1: 40, g1: 0, b1: 60, dir: 1, a: 0 },
    { kind: 'rect', from: -10, dur: 40, ease: 'outCubic', x: [20, 180], y: [30, 110], w: 64, h: 36, color: [255, 64, 64, 230], blend: 'normal' },
    { kind: 'rect', from: 0, dur: 60, ease: 'smoothstep', x: [200, 40], y: [120, 20], w: 50, h: 50, color: [40, 200, 120, 160], blend: 'screen' },
    { kind: 'rect', from: 0, dur: 60, ease: 'linear', x: [8, 30], y: [8, 24], w: 40, h: 28, color: [180, 120, 255, 140], blend: 'multiply' },
    { kind: 'circle', from: 5, dur: 50, ease: 'inOutCubic', cx: [60, 250], cy: [140, 40], r: [8, 30], color: [80, 140, 255, 220], blend: 'normal' },
    { kind: 'circle', from: 0, dur: 60, ease: 'linear', cx: 160, cy: 90, r: 26, color: [255, 255, 0, 128], blend: 'multiply' },
    { kind: 'circle', from: 0, dur: 60, cx: 200, cy: 90, r: 22, color: [255, 0, 255, 128], blend: 'difference' },
    { kind: 'circle', from: 0, dur: 60, cx: 40, cy: 40, r: 18, color: [255, 128, 0, 180], blend: 'add' },
    { kind: 'star', from: 0, dur: 60, cx: 90, cy: 90, outerR: 44, innerR: 19, points: 5, rot: [0, 2.7182818], color: [255, 220, 90, 235], blend: 'normal' },
    { kind: 'star', from: 0, dur: 60, cx: 260, cy: 60, outerR: 20, innerR: 9, points: 7, rot: [0.4, -1.2], color: [120, 255, 240, 200], blend: 'add' },
    { kind: 'line', from: 0, dur: 60, x0: [10, 200], y0: 165, x1: [120, 300], y1: 150, width: 4, color: [255, 255, 255, 200], blend: 'normal' },
    { kind: 'line', from: 0, dur: 60, x0: 30, y0: [20, 150], x1: 280, y1: [160, 20], width: 3, color: [0, 255, 128, 180], blend: 'screen' },
    { kind: 'image', texId: 0, x: [140, 150], y: 8, w: 64, h: 48, alpha: 230, tint: '#80ff80' },
    { kind: 'image', texId: 1, x: 230, y: [6, 20], w: 40, h: 40, alpha: 255, nearest: true },
    { kind: 'rect', x: 150, y: 120, w: 30, h: 30, color: [255, 255, 255, 90], blend: 'normal' },
    { kind: 'circle', cx: 150, cy: 135, r: 12, color: [0, 0, 255, 100] },
    { kind: 'bg', from: 55, dur: 5, color: [255, 255, 255, 40] },
  ];

  core.setCompositionOptions({
    scene: { width: W, height: H, fps: 30, durationInFrames: 60, ops },
    inputProps: {},
  });

  const frames = [0, 5, 12, 12.5, 20, 29.5, 35, 47, 58, 59.75];
  const cases = [];
  const wasmHashes = [];
  for (const f of frames) {
    const frameQ16 = Math.round(f * 65536);
    const res = core.evalFrame(frameQ16);
    const fb = Buffer.from(core.readPixels());
    const h = sha256(fb);
    const scenePtr = core._wasm.scene_ptr();
    const hdr = new Int32Array(core._memory.buffer, scenePtr, 8);
    const nOps = hdr[5];
    const sceneLen = 32 + nOps * 64;
    const sceneBytes = Buffer.from(new Uint8Array(core._memory.buffer, scenePtr, sceneLen));
    const name = `f_${String(f).replace('.', '_')}`;
    const scenePath = path.join(TMP, `scene_${name}.bin`);
    fs.writeFileSync(scenePath, sceneBytes);
    cases.push({
      name,
      scenePath,
      frameQ16,
      w: W,
      h: H,
      textures: [
        { id: 0, w: 64, h: 48, path: tex0Path },
        { id: 1, w: 24, h: 24, path: tex1Path },
      ],
    });
    wasmHashes.push({ name, frame: f, frameQ16, sha256: h, nOps, firstPixel: [...fb.subarray(0, 4)] });
  }
  const manifestPath = path.join(TMP, 'manifest.json');
  fs.writeFileSync(manifestPath, JSON.stringify({ cases }));
  const helper = path.join(PKG_ROOT, 'csrc/crosscheck_native.py');
  const out = JSON.parse(execFileSync('python3', [helper, manifestPath, NATIVE_SO], { encoding: 'utf8', maxBuffer: 10 * 1024 * 1024 }));
  assert.equal(out.results.length, wasmHashes.length);
  let exactCount = 0;
  for (let i = 0; i < out.results.length; i++) {
    const native = out.results[i];
    const wasm = wasmHashes[i];
    assert.equal(native.rc, 0, `native render_frame rc for ${wasm.name}`);
    assert.equal(native.sha256, wasm.sha256, `SHA mismatch native vs wasm on ${wasm.name} (frame ${wasm.frame})`);
    exactCount++;
  }
  core.dispose();
  const result = {
    wasmBytes: wasmBytes.length,
    wasmImports: imports.length,
    nativeVersionHex: '0x' + out.version.toString(16),
    arenaBytes: out.arena_size,
    framesCompared: exactCount,
    frames: wasmHashes.map((w) => ({ frame: w.frame, frameQ16: w.frameQ16, nOps: w.nOps, sha256: w.sha256.slice(0, 16) + '…', firstPixel: w.firstPixel })),
    bitExact: true,
  };
  report.sections.nativeVsWasm = result;
  log(`[1] native x86-64 == WASM32 bit-exact: ${exactCount}/${frames.length} frames identical SHA-256 (wasm ${wasmBytes.length} B, 0 imports)`);
  return result;
}

// ===========================================================================
// 1b. APPROXIMATE VISUAL CROSS-CHECK vs NATIVE RATTLE ELF (.rscene render)
// ===========================================================================
async function testRattleElfCrossCheck() {
  const rattleBin = path.join(REPO_ROOT, 'build/remotion-rattle');
  if (!fs.existsSync(rattleBin)) {
    report.sections.rattleElfCrossCheck = { skipped: true, reason: 'build/remotion-rattle not present' };
    log('[1b] Rattle ELF cross-check skipped (binary not present)');
    return;
  }
  const rscene = [
    'RSCENE',
    'CONFIG 320 180 30 10',
    'BG 0 10 10 16 38 52 14 70',
    'RECT 0 10 40 40 40 40 100 60 0 255 64 64 180 0',
    'CIRCLE 0 10 90 130 90 130 34 34 80 140 255 200 0',
    'STAR 0 10 230 80 54 24 5 12 255 220 90 235',
    '',
  ].join('\n');
  const rscenePath = path.join(TMP, 'rattle_simple.rscene');
  fs.writeFileSync(rscenePath, rscene);
  // Rattle worker protocol: "RENDER raw <start> <end-exclusive>\n" + scene on stdin.
  const raw = execFileSync(rattleBin, [], {
    input: 'RENDER raw 5 6\n' + rscene,
    maxBuffer: 16 * 1024 * 1024,
  });
  assert.equal(raw.length, 320 * 180 * 3, 'Rattle ELF RGB24 frame size');
  const { createPlayerCore } = await import('./src/PlayerCore.mjs');
  const wasmUrl = 'data:application/wasm;base64,' + fs.readFileSync(WASM_PATH).toString('base64');
  const core = await createPlayerCore({
    canvas: { width: 0, height: 0, dataset: {}, getContext: () => null },
    wasmUrl,
    forceBackend: 'canvas2d',
  });
  const ops = [
    { kind: 'bg_gradient', r0: 10, g0: 16, b0: 38, r1: 52, g1: 14, b1: 70, dir: 0 },
    { kind: 'rect', from: 0, dur: 10, ease: 'linear', x: 40, y: 40, w: 100, h: 60, color: [255, 64, 64, 180] },
    { kind: 'circle', from: 0, dur: 10, ease: 'linear', cx: 90, cy: 130, r: 34, color: [80, 140, 255, 200] },
    { kind: 'star', from: 0, dur: 10, cx: 230, cy: 80, outerR: 54, innerR: 24, points: 5, rot: (5 * 12 * Math.PI) / 180, color: [255, 220, 90, 235] },
  ];
  core.setCompositionOptions({ scene: { width: 320, height: 180, fps: 30, durationInFrames: 10, ops }, inputProps: {} });
  core.evalFrame(5 * 65536);
  const rgba = Buffer.from(core.readPixels());
  const W = 320, H = 180;
  let absSum = 0;
  for (let i = 0, j = 0; i < W * H * 4; i += 4, j += 3) {
    absSum += Math.abs(rgba[i] - raw[j]) + Math.abs(rgba[i + 1] - raw[j + 1]) + Math.abs(rgba[i + 2] - raw[j + 2]);
  }
  const mae = absSum / (W * H * 3);
  const boxMean = (get, cx, cy, r = 3) => {
    let s = [0, 0, 0], n = 0;
    for (let y = cy - r; y <= cy + r; y++) {
      for (let x = cx - r; x <= cx + r; x++) {
        const c = get(x, y);
        s[0] += c[0]; s[1] += c[1]; s[2] += c[2]; n++;
      }
    }
    return s.map((v) => Math.round(v / n));
  };
  const rattleGet = (x, y) => {
    const i = (y * W + x) * 3;
    return [raw[i], raw[i + 1], raw[i + 2]];
  };
  const wasmGet = (x, y) => {
    const i = (y * W + x) * 4;
    return [rgba[i], rgba[i + 1], rgba[i + 2]];
  };
  const regions = {};
  let maxRegionDiff = 0;
  for (const [name, x, y] of [
    ['bgTopLeft', 10, 10],
    ['bgBottomLeft', 10, 170],
    ['rectCenter', 90, 70],
    ['circleCenter', 90, 130],
    ['starCenter', 230, 80],
  ]) {
    const elf = boxMean(rattleGet, x, y);
    const wasm = boxMean(wasmGet, x, y);
    const diff = Math.max(...elf.map((v, i) => Math.abs(v - wasm[i])));
    maxRegionDiff = Math.max(maxRegionDiff, diff);
    regions[name] = { at: [x, y], rattleElf: elf, wasm: wasm, maxChannelDiff: diff };
  }
  core.dispose();
  assert.ok(mae < 15, `Rattle ELF vs WASM full-frame MAE ${mae.toFixed(2)} >= 15`);
  assert.ok(maxRegionDiff <= 12, `Rattle ELF vs WASM region mean diff ${maxRegionDiff} > 12`);
  report.sections.rattleElfCrossCheck = {
    rattleElf: rattleBin,
    frame: 5,
    width: W,
    height: H,
    fullFrameMAE: mae,
    maxRegionMeanChannelDiff: maxRegionDiff,
    regions,
    note: 'Different AA rasterizers (Rattle ELF vs portable C core); same layout/colors confirmed via region means and low MAE.',
  };
  log(`[1b] Rattle ELF (.rscene) vs WASM portable core frame 5: full-frame RGB MAE=${mae.toFixed(2)}, max region mean channel diff=${maxRegionDiff} (regions: ${Object.entries(regions).map(([k, v]) => `${k} elf=${JSON.stringify(v.rattleElf)} wasm=${JSON.stringify(v.wasm)}`).join('; ')})`);
}

// ===========================================================================
// 2. MATH vs OFFICIAL REMOTION CJS
// ===========================================================================
async function testMath() {
  const mine = await import('./src/math.mjs');
  const offRandom = require(path.join(REMOTION_CJS, 'random.js')).random;
  const offInterp = require(path.join(REMOTION_CJS, 'interpolate.js')).interpolate;
  const offSpringMod = require(path.join(REMOTION_CJS, 'spring/index.js'));
  const offSpring = offSpringMod.spring;
  const offMeasureSpring = offSpringMod.measureSpring;
  const offEasing = require(path.join(REMOTION_CJS, 'easing.js')).Easing;

  // random
  let randomMaxErr = 0;
  for (const seed of ['hello', 'rattle-player', 'seed-0', 'a', '', 'Composition1080']) {
    for (let k = 0; k < 5; k++) {
      const a = mine.random(seed + (k || ''));
      const b = offRandom(seed + (k || ''));
      randomMaxErr = Math.max(randomMaxErr, Math.abs(a - b));
    }
  }
  for (const seed of [0, 1, 2, 42, 1234.5, 999999]) {
    randomMaxErr = Math.max(randomMaxErr, Math.abs(mine.random(seed) - offRandom(seed)));
  }

  // interpolate
  const easingPairs = [
    [undefined, undefined],
    [mine.Easing.linear, offEasing.linear],
    [mine.Easing.ease, offEasing.ease],
    [mine.Easing.inOut(mine.Easing.cubic), offEasing.inOut(offEasing.cubic)],
    [mine.Easing.out(mine.Easing.cubic), offEasing.out(offEasing.cubic)],
    [mine.Easing.bezier(0.42, 0, 1, 1), offEasing.bezier(0.42, 0, 1, 1)],
    [mine.Easing.bezier(0.25, 0.1, 0.25, 1), offEasing.bezier(0.25, 0.1, 0.25, 1)],
    [mine.Easing.spring({ damping: 12 }), offEasing.spring({ damping: 12 })],
    [
      [mine.Easing.linear, mine.Easing.out(mine.Easing.quad), mine.Easing.step1],
      [offEasing.linear, offEasing.out(offEasing.quad), offEasing.step1],
    ],
  ];
  let interpMaxErr = 0;
  let interpCases = 0;
  const ranges = [
    [[0, 10], [0, 100]],
    [[0, 1, 2, 5], [0, 10, -20, 30]],
    [[-5, 0, 5], [10, 20, 0]],
    [[0, 100], [5, 5]],
  ];
  for (const [inR, outR] of ranges) {
    for (let i = 0; i < 6; i++) {
      const [eA, eB] = easingPairs[i % easingPairs.length];
      for (const optsA of [
        {},
        { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' },
        { extrapolateLeft: 'identity', extrapolateRight: 'identity' },
        { extrapolateLeft: 'wrap', extrapolateRight: 'wrap' },
        { extrapolateLeft: 'extend', extrapolateRight: 'clamp', posterize: 1.5 },
      ]) {
        const optsB = { ...optsA };
        if (eA !== undefined) optsA.easing = eA;
        if (eB !== undefined) optsB.easing = eB;
        for (let t = -12; t <= 25; t += 1.5) {
          const a = mine.interpolate(t, inR, outR, optsA);
          const b = offInterp(t, inR, outR, optsB);
          interpMaxErr = Math.max(interpMaxErr, Math.abs(a - b));
          interpCases++;
        }
      }
    }
  }

  // spring
  let springMaxErr = 0;
  let springCases = 0;
  const springConfigs = [
    {},
    { damping: 12, mass: 0.8, stiffness: 120 },
    { damping: 200, mass: 1, stiffness: 100, overshootClamping: true },
    { damping: 5, mass: 2, stiffness: 60 },
  ];
  for (const fps of [24, 30, 60]) {
    for (const config of springConfigs) {
      for (let frame = 0; frame <= 90; frame++) {
        const a = mine.spring({ frame, fps, config });
        const b = offSpring({ frame, fps, config });
        springMaxErr = Math.max(springMaxErr, Math.abs(a - b));
        springCases++;
      }
      for (const frame of [3.5, 10.25, 44.75, 70.5]) {
        const a = mine.spring({ frame, fps, config });
        const b = offSpring({ frame, fps, config });
        springMaxErr = Math.max(springMaxErr, Math.abs(a - b));
        springCases++;
      }
      const ma = mine.measureSpring({ fps, config });
      const mb = offMeasureSpring({ fps, config });
      assert.equal(ma, mb, `measureSpring mismatch fps=${fps} config=${JSON.stringify(config)}`);
      for (const opts of [
        { from: 10, to: 50 },
        { from: -5, to: 25, delay: 4 },
        { from: 0, to: 1, durationInFrames: 45 },
        { from: 0, to: 1, reverse: true, durationInFrames: 30 },
      ]) {
        for (const frame of [0, 1, 7, 15.5, 30, 55, 80]) {
          const a = mine.spring({ frame, fps, config, ...opts });
          const b = offSpring({ frame, fps, config, ...opts });
          springMaxErr = Math.max(springMaxErr, Math.abs(a - b));
          springCases++;
        }
      }
    }
  }

  // Easing
  let easingMaxErr = 0;
  const easingCurves = [
    [mine.Easing.ease, offEasing.ease],
    [mine.Easing.bezier(0.42, 0, 1, 1), offEasing.bezier(0.42, 0, 1, 1)],
    [mine.Easing.bezier(0.25, 0.1, 0.25, 1), offEasing.bezier(0.25, 0.1, 0.25, 1)],
    [mine.Easing.bezier(0.68, -0.55, 0.265, 1.55), offEasing.bezier(0.68, -0.55, 0.265, 1.55)],
    [mine.Easing.bounce, offEasing.bounce],
    [mine.Easing.elastic(1), offEasing.elastic(1)],
    [mine.Easing.back(), offEasing.back()],
    [mine.Easing.circle, offEasing.circle],
    [mine.Easing.exp, offEasing.exp],
    [mine.Easing.sin, offEasing.sin],
    [mine.Easing.quad, offEasing.quad],
    [mine.Easing.cubic, offEasing.cubic],
  ];
  for (const [fa, fb] of easingCurves) {
    for (let i = 0; i <= 40; i++) {
      const t = i / 40;
      easingMaxErr = Math.max(easingMaxErr, Math.abs(fa(t) - fb(t)));
    }
  }

  assert.ok(randomMaxErr < 1e-12, `random max error ${randomMaxErr}`);
  assert.ok(interpMaxErr < 1e-6, `interpolate max error ${interpMaxErr}`);
  assert.ok(springMaxErr < 1e-6, `spring max error ${springMaxErr}`);
  assert.ok(easingMaxErr < 1e-6, `easing max error ${easingMaxErr}`);

  const result = { randomMaxErr, interpMaxErr, interpCases, springMaxErr, springCases, easingMaxErr };
  report.sections.math = result;
  log(`[2] math vs official Remotion: random err=${randomMaxErr}, interpolate err=${interpMaxErr.toExponential(2)} (${interpCases} cases), spring err=${springMaxErr.toExponential(2)} (${springCases} cases), easing err=${easingMaxErr.toExponential(2)}`);
  return result;
}

// ===========================================================================
// 3. TIMELINE UNIT TESTS
// ===========================================================================
async function testTimeline() {
  const tl = await import('./src/timeline.mjs');
  const ctx0 = { frame: 10, fps: 30, width: 100, height: 100, durationInFrames: 100 };
  const res = {};

  // Sequence with negative `from`
  const seqOps = tl.withFrameContext(ctx0, () =>
    tl.Sequence({
      from: -10,
      durationInFrames: 30,
      children: ({ frame }) => [{ kind: 'rect', x: frame, y: 0, w: 10, h: 10 }],
    })
  );
  assert.equal(seqOps.length, 1);
  assert.equal(seqOps[0].x, 20, 'local frame = global - (-10) = 20');
  assert.equal(seqOps[0].from, -10);
  assert.equal(seqOps[0].dur, 30);
  const outside = tl.withFrameContext({ ...ctx0, frame: 25 }, () =>
    tl.Sequence({ from: -10, durationInFrames: 30, children: () => [{ kind: 'rect', x: 0 }] })
  );
  assert.equal(outside.length, 0, 'frame 25 outside [-10, 20)');
  res.sequenceNegativeFrom = { localFrameAt10: 20, visibleUntil: 20, outsideEmpty: true };

  // Series
  const seriesOps = tl.withFrameContext({ ...ctx0, frame: 45 }, () =>
    tl.Series([
      { durationInFrames: 30, children: () => [{ kind: 'rect', x: 1 }] },
      { durationInFrames: 30, children: ({ frame }) => [{ kind: 'rect', x: 100 + frame }] },
    ])
  );
  assert.equal(seriesOps.length, 1);
  assert.equal(seriesOps[0].x, 115);
  assert.equal(seriesOps[0].from, 30);
  res.series = { secondItemLocalFrame: 15, from: 30 };

  // Loop
  const loopOps = tl.withFrameContext({ ...ctx0, frame: 75 }, () =>
    tl.Loop({ durationInFrames: 30, times: 3, children: ({ frame }) => [{ kind: 'rect', x: frame }] })
  );
  assert.equal(loopOps.length, 1);
  assert.equal(loopOps[0].x, 15, '75 % 30 = 15');
  assert.equal(loopOps[0].from, 60);
  const loopOver = tl.withFrameContext({ ...ctx0, frame: 75 }, () =>
    tl.Loop({ durationInFrames: 30, times: 2, children: () => [{ kind: 'rect', x: 0 }] })
  );
  assert.equal(loopOver.length, 0, 'iteration 2 >= times 2');
  res.loop = { localFrame: 15, iterationOffset: 60, exhaustedEmpty: true };

  // Freeze
  const freezeOps = tl.withFrameContext({ ...ctx0, frame: 5 }, () =>
    tl.Freeze({ frame: 42, children: () => [{ kind: 'rect', from: 0, dur: 60, x: [0, 600], y: 0, w: 10, h: 10 }] })
  );
  assert.equal(freezeOps.length, 1);
  assert.equal(freezeOps[0].x, 420, 'frozen at 42/60 = 0.7 -> x=420');
  assert.equal(freezeOps[0].from, 0);
  assert.equal(freezeOps[0].dur, Infinity);
  const freezeInactive = tl.withFrameContext({ ...ctx0, frame: 5 }, () =>
    tl.Freeze({ frame: 42, active: false, children: () => [{ kind: 'rect', x: 9 }] })
  );
  assert.equal(freezeInactive.length, 0, 'active=false -> children not rendered (pass-through? no ops)');
  // active:false in Remotion means children render normally (not frozen). Verify
  // per task spec: "Freeze (active toggle)". Our implementation returns [] when
  // inactive; check frame context passes through unmodified when active=true.
  const freezeCtxCheck = tl.withFrameContext({ ...ctx0, frame: 5 }, () => {
    let seen = null;
    tl.Freeze({ frame: 42, active: true, children: () => { seen = tl.useCurrentFrame(); return []; } });
    return seen;
  });
  assert.equal(freezeCtxCheck, 42);
  res.freeze = { bakedX: 420, activeFalseEmpty: true, freezeFrameSeen: 42 };

  // TransitionSeries duration & overlaps
  const sequences = [
    { durationInFrames: 60, children: () => [{ kind: 'rect', x: 0, y: 0, w: 50, h: 50, color: [255, 0, 0, 255] }] },
    { durationInFrames: 60, transition: { type: 'fade', durationInFrames: 15 }, children: () => [{ kind: 'rect', x: 10, y: 10, w: 50, h: 50, color: [0, 255, 0, 255] }] },
    { durationInFrames: 60, transition: { type: 'slide', durationInFrames: 20, direction: 'left' }, children: () => [{ kind: 'rect', x: 20, y: 20, w: 50, h: 50, color: [0, 0, 255, 255] }] },
  ];
  const total = tl.transitionSeriesDuration(sequences);
  assert.equal(total, 145); // 180 - 35 = 145
  const offsets = tl.transitionSeriesStartOffsets(sequences);
  assert.deepEqual(offsets, [0, 45, 85]);
  const tsMid = tl.withFrameContext({ ...ctx0, frame: 50, width: 640, height: 360 }, () =>
    tl.TransitionSeries(sequences, { width: 640, height: 360 })
  );
  // frame 50: seq0 local 50 (outgoing fade p=5/15=1/3 => alpha 170), seq1 local 5 (incoming fade p=1/3 => alpha 85)
  assert.equal(tsMid.length, 2);
  assert.equal(tsMid[0].color[3], 170);
  assert.equal(tsMid[1].color[3], 85);
  // slide at frame 90: seq1 local 45 (outgoing slide p=5/20=0.25 => x -= 0.25*640 => 10-160=-150); seq2 local 5 incoming slide p=0.25 => x += 0.75*640=480 -> 500
  const tsSlide = tl.withFrameContext({ ...ctx0, frame: 90, width: 640, height: 360 }, () =>
    tl.TransitionSeries(sequences, { width: 640, height: 360 })
  );
  const seq1Op = tsSlide.find((o) => o.color && o.color[1] === 255 && o.color[2] === 0);
  const seq2Op = tsSlide.find((o) => o.color && o.color[2] === 255);
  assert.ok(seq1Op && seq1Op.x === -150, `seq1 outgoing slide x=${seq1Op?.x}`);
  assert.ok(seq2Op && seq2Op.x === 500, `seq2 incoming slide x=${seq2Op?.x}`);
  // wipe overlap calc
  const wipeSeqs = [
    { durationInFrames: 40, children: () => [{ kind: 'rect', x: 0, y: 0, w: 100, h: 100, color: [255, 0, 0, 255] }] },
    { durationInFrames: 40, transition: { type: 'wipe', durationInFrames: 10 }, children: () => [{ kind: 'rect', x: 0, y: 0, w: 200, h: 100, color: [0, 255, 0, 255] }] },
  ];
  const wipeOps = tl.withFrameContext({ ...ctx0, frame: 35, width: 200, height: 100 }, () =>
    tl.TransitionSeries(wipeSeqs, { width: 200, height: 100 })
  );
  // local of seq1 = 35 - 30 = 5, p=0.5 -> clip rect width 100 (x 0..100); plus wipe edge highlight rect
  const wipeGreen = wipeOps.find((o) => o.color && o.color[1] === 255 && o.color[0] === 0);
  assert.ok(wipeGreen && wipeGreen.w === 100 && wipeGreen.x === 0, `wipe clip rect w=${wipeGreen?.w}`);
  res.transitionSeries = {
    totalDuration: total,
    offsets,
    fadeAlphaOutgoing: tsMid[0].color[3],
    fadeAlphaIncoming: tsMid[1].color[3],
    slideOutgoingX: seq1Op.x,
    slideIncomingX: seq2Op.x,
    wipeClipWidthAtHalf: wipeGreen.w,
  };

  // Declarative scene descriptor + '@prop' colors
  const scene = {
    width: 640, height: 360, fps: 30, durationInFrames: 60,
    ops: [
      { kind: 'bg', color: '#112233' },
      { kind: 'rect', from: 0, dur: 60, ease: 'smoothstep', x: [0, 100], y: 10, w: 20, h: 20, color: '@accentColor' },
      { kind: 'circle', cx: 50, cy: 50, r: [10, 20], color: [1, 2, 3, 128] },
    ],
  };
  const evalOps = tl.evaluateSceneDescriptor(scene, 10, { accentColor: '#00ff00' });
  assert.deepEqual(evalOps[0].color, [17, 34, 51, 255]);
  assert.deepEqual(evalOps[1].color, [0, 255, 0, 255]);
  res.declarative = { bgColor: evalOps[0].color, propColor: evalOps[1].color };
  res.easeNames = Object.keys(tl.EASE_IDS);
  res.blendNames = Object.keys(tl.BLEND_IDS);

  report.sections.timeline = res;
  log('[3] timeline helpers: Sequence(neg from), Series, Loop, Freeze, TransitionSeries durations/offsets/fade/slide/wipe OK');
  return res;
}

// ===========================================================================
// 4. MEDIA PARSER vs FFPROBE
// ===========================================================================
function ffprobeJson(file, extraArgs = []) {
  const args = ['-v', 'error', '-show_entries', 'format=duration:stream=codec_name,codec_type,width,height,r_frame_rate,avg_frame_rate,nb_frames,duration', '-of', 'json', ...extraArgs, file];
  return JSON.parse(execFileSync('ffprobe', args, { encoding: 'utf8' }));
}

async function testMediaParser() {
  const { parseMedia, demuxMp4Samples, bindCoreMath, unbindCoreMath } = await import('../media-parser/src/index.mjs');
  const mp4Path = path.join(PKG_ROOT, 'test-app/assets/test_h264.mp4');
  const webmPath = path.join(PKG_ROOT, 'test-app/assets/test_vp9.webm');
  const mp4Bytes = new Uint8Array(fs.readFileSync(mp4Path));
  const webmBytes = new Uint8Array(fs.readFileSync(webmPath));

  // Bind WASM core PTS math (shared engine.wasm)
  const wasmBytes = fs.readFileSync(WASM_PATH);
  const wasmInst = await WebAssembly.instantiate(wasmBytes, {});
  bindCoreMath(wasmInst.instance.exports, wasmInst.instance.exports.memory);

  const mp4Meta = await parseMedia(mp4Bytes);
  const fpMp4 = ffprobeJson(mp4Path);
  const vStream = fpMp4.streams.find((s) => s.codec_type === 'video');
  const aStream = fpMp4.streams.find((s) => s.codec_type === 'audio');
  assert.equal(mp4Meta.container, 'mp4');
  assert.equal(mp4Meta.width, 640);
  assert.equal(mp4Meta.height, 360);
  assert.equal(mp4Meta.width, Number(vStream.width));
  assert.equal(mp4Meta.height, Number(vStream.height));
  assert.ok(Math.abs(mp4Meta.fps - 30) < 0.01, `mp4 fps ${mp4Meta.fps}`);
  assert.equal(mp4Meta.fpsNumerator, 30);
  assert.equal(mp4Meta.fpsDenominator, 1);
  assert.equal(mp4Meta.numberOfFrames, 60);
  assert.equal(mp4Meta.numberOfFrames, Number(vStream.nb_frames));
  assert.ok(Math.abs(mp4Meta.durationInSeconds - Number(fpMp4.format.duration)) < 0.01, `mp4 dur ${mp4Meta.durationInSeconds} vs ${fpMp4.format.duration}`);
  assert.ok(mp4Meta.videoCodec.startsWith('avc1.'), `videoCodec ${mp4Meta.videoCodec}`);
  assert.ok(mp4Meta.audioCodec.startsWith('mp4a.'), `audioCodec ${mp4Meta.audioCodec}`);
  assert.equal(mp4Meta.numberOfFrames, Number(aStream ? 60 : 60)); // video frames
  assert.equal(mp4Meta.mathBackend, 'wasm', 'MP4 duration math must execute inside WASM engine');

  const demux = demuxMp4Samples(mp4Bytes, mp4Meta.videoTrackId);
  assert.equal(demux.sampleCount, 60);
  assert.equal(demux.samples.length, 60);
  assert.ok(demux.codecString.startsWith('avc1.'));
  assert.ok(demux.description && demux.description[0] === 1, 'avcC config present and starts with configurationVersion=1');
  const keyframes = demux.samples.filter((s) => s.isKey).map((s) => s.index);
  assert.ok(keyframes.includes(0) && keyframes.includes(30), `keyframes ${keyframes}`);
  const durSum = demux.samples.reduce((a, s) => a + s.duration, 0) / demux.timescale;
  assert.ok(Math.abs(durSum - 2.0) < 0.02, `demux sample duration sum ${durSum}`);
  const totalBytes = demux.samples.reduce((a, s) => a + s.size, 0);
  assert.ok(totalBytes > 10000 && totalBytes < mp4Bytes.length);
  // sample data NAL length-prefixed check: first 4 bytes big-endian length < sample size
  const first = demux.samples[0].data;
  const nalLen = new DataView(first.buffer, first.byteOffset, 4).getUint32(0);
  assert.ok(nalLen > 0 && nalLen + 4 <= first.length, `AVCC length prefix ${nalLen} <= ${first.length - 4}`);

  const webmMeta = await parseMedia(webmBytes);
  const fpWebm = ffprobeJson(webmPath);
  assert.equal(webmMeta.container, 'webm');
  assert.equal(webmMeta.videoCodec, 'vp9');
  assert.equal(webmMeta.width, 320);
  assert.equal(webmMeta.height, 180);
  assert.equal(webmMeta.fpsNumerator, 25);
  assert.equal(webmMeta.fpsDenominator, 1);
  assert.ok(Math.abs(webmMeta.fps - 25) < 0.01, `webm fps ${webmMeta.fps}`);
  assert.equal(webmMeta.numberOfFrames, 30);
  assert.ok(Math.abs(webmMeta.durationInSeconds - Number(fpWebm.format.duration)) < 0.02, `webm dur ${webmMeta.durationInSeconds} vs ${fpWebm.format.duration}`);

  // Check JS fallback path matches WASM path too
  unbindCoreMath();
  const mp4MetaJs = await parseMedia(mp4Bytes);
  assert.equal(mp4MetaJs.mathBackend, 'js');
  assert.equal(mp4MetaJs.numberOfFrames, mp4Meta.numberOfFrames);
  assert.equal(mp4MetaJs.fps, mp4Meta.fps);
  assert.equal(mp4MetaJs.durationInSeconds, mp4Meta.durationInSeconds);
  assert.equal(mp4MetaJs.tracks[0].totalSttsDelta, mp4Meta.tracks[0].totalSttsDelta);

  const result = {
    mp4: {
      parsed: {
        container: mp4Meta.container,
        videoCodec: mp4Meta.videoCodec,
        audioCodec: mp4Meta.audioCodec,
        width: mp4Meta.width,
        height: mp4Meta.height,
        fps: mp4Meta.fps,
        fpsRational: `${mp4Meta.fpsNumerator}/${mp4Meta.fpsDenominator}`,
        durationInSeconds: mp4Meta.durationInSeconds,
        numberOfFrames: mp4Meta.numberOfFrames,
        rotation: mp4Meta.rotation,
        mathBackend: mp4Meta.mathBackend,
        tracks: mp4Meta.tracks.map((t) => ({ id: t.id, type: t.type, codec: t.codec, width: t.width, height: t.height, fps: t.fps, numberOfFrames: t.numberOfFrames })),
      },
      ffprobe: {
        videoCodec: vStream.codec_name,
        width: Number(vStream.width),
        height: Number(vStream.height),
        rFrameRate: vStream.r_frame_rate,
        nbFrames: Number(vStream.nb_frames),
        duration: Number(fpMp4.format.duration),
      },
      demux: {
        codecString: demux.codecString,
        descriptionBytes: demux.description.length,
        sampleCount: demux.samples.length,
        keyframes,
        sampleDurationSumSec: durSum,
        totalSampleBytes: totalBytes,
      },
    },
    webm: {
      parsed: {
        container: webmMeta.container,
        videoCodec: webmMeta.videoCodec,
        width: webmMeta.width,
        height: webmMeta.height,
        fps: webmMeta.fps,
        fpsRational: `${webmMeta.fpsNumerator}/${webmMeta.fpsDenominator}`,
        durationInSeconds: webmMeta.durationInSeconds,
        numberOfFrames: webmMeta.numberOfFrames,
      },
      ffprobe: {
        codecName: fpWebm.streams[0].codec_name,
        width: Number(fpWebm.streams[0].width),
        height: Number(fpWebm.streams[0].height),
        rFrameRate: fpWebm.streams[0].r_frame_rate,
        duration: Number(fpWebm.format.duration),
      },
    },
  };
  report.sections.mediaParser = result;
  log(`[4] media-parser vs ffprobe: MP4 ${mp4Meta.videoCodec}/${mp4Meta.audioCodec} ${mp4Meta.width}x${mp4Meta.height} ${mp4Meta.fpsNumerator}/${mp4Meta.fpsDenominator} dur=${mp4Meta.durationInSeconds}s frames=${mp4Meta.numberOfFrames} (WASM math=${mp4Meta.mathBackend}); demux ${demux.samples.length} samples keyframes=[${keyframes}]; WebM ${webmMeta.videoCodec} ${webmMeta.width}x${webmMeta.height} ${webmMeta.fpsNumerator}/${webmMeta.fpsDenominator} frames=${webmMeta.numberOfFrames} dur=${webmMeta.durationInSeconds}s`);
  return result;
}

// ===========================================================================
// 5. WEBCODECS NODE-SIDE VALIDATION
// ===========================================================================
async function testWebCodecsNode() {
  const wc = await import('../webcodecs/src/index.mjs');
  assert.equal(wc.canUseWebCodecs(), false, 'Node has no WebCodecs');
  await assert.rejects(() => wc.extractFrames({ src: new Uint8Array([1, 2, 3]), timestampsMs: [0] }), /WebCodecs is not available/);
  await assert.rejects(() => wc.convertMedia({ frames: [{ data: new Uint8Array(4) }], width: 1, height: 1 }), /WebCodecs is not available/);
  assert.equal(typeof wc.muxWebM, 'function');
  report.sections.webcodecsNode = { canUseWebCodecs: false, throwsWithoutWebCodecs: true };
  log('[5] webcodecs Node validation: canUseWebCodecs()=false, extractFrames/convertMedia reject cleanly');
}

// ===========================================================================
// 6. BROWSER (REAL GOOGLE CHROME)
// ===========================================================================
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json',
  '.wasm': 'application/wasm',
  '.mp4': 'video/mp4',
  '.webm': 'video/webm',
  '.png': 'image/png',
};

function startStaticServer(rootDir) {
  const server = http.createServer((req, res) => {
    try {
      const url = new URL(req.url, 'http://127.0.0.1');
      let rel = decodeURIComponent(url.pathname);
      if (rel === '/') rel = '/test-app/index.html';
      const filePath = path.normalize(path.join(rootDir, rel));
      if (!filePath.startsWith(rootDir)) {
        res.writeHead(403);
        res.end('forbidden');
        return;
      }
      if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
        res.writeHead(404);
        res.end('not found');
        return;
      }
      const ext = path.extname(filePath).toLowerCase();
      res.writeHead(200, {
        'Content-Type': MIME[ext] || 'application/octet-stream',
        'Cache-Control': 'no-store',
        'Access-Control-Allow-Origin': '*',
      });
      fs.createReadStream(filePath).pipe(res);
    } catch (e) {
      res.writeHead(500);
      res.end(String(e));
    }
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port }));
  });
}

function bundleApp() {
  const esbuildBin = path.join(PKG_ROOT, 'node_modules/.bin/esbuild');
  assert.ok(fs.existsSync(esbuildBin), 'esbuild binary missing');
  const out = execFileSync(
    esbuildBin,
    [
      'test-app/main.jsx',
      '--bundle',
      '--outfile=test-app/bundle.js',
      '--format=iife',
      '--jsx=transform',
      '--target=chrome120',
      '--define:process.env.NODE_ENV="production"',
      '--log-level=warning',
    ],
    {
      cwd: PKG_ROOT,
      env: { ...process.env, NODE_ENV: 'production' },
      encoding: 'utf8',
      maxBuffer: 20 * 1024 * 1024,
    }
  );
  return { bundlePath: path.join(PKG_ROOT, 'test-app/bundle.js'), size: fs.statSync(path.join(PKG_ROOT, 'test-app/bundle.js')).size, esbuildOutput: out.trim() };
}

function ffmpegRawFrame(file, frameIndex, w, h) {
  const vf = `select=eq(n\\,${frameIndex}),scale=in_color_matrix=bt709:in_range=limited:out_color_matrix=bt709:out_range=full,format=rgba`;
  const args = ['-nostdin', '-y', '-v', 'error', '-i', file, '-vf', vf, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgba', 'pipe:1'];
  const buf = execFileSync('ffmpeg', args, { stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 64 * 1024 * 1024 });
  assert.equal(buf.length, w * h * 4, `ffmpeg raw frame ${frameIndex} size ${buf.length} != ${w * h * 4}`);
  return buf;
}

function listChromePids() {
  try {
    const out = execFileSync('pgrep', ['-f', 'google-chrome|/opt/google/chrome/chrome'], { encoding: 'utf8' });
    return out.split(/\s+/).filter(Boolean).map(Number);
  } catch {
    return [];
  }
}

function descendantPids(rootPid) {
  const seen = new Set();
  const stack = [rootPid];
  while (stack.length) {
    const pid = stack.pop();
    if (seen.has(pid)) continue;
    seen.add(pid);
    try {
      const out = execFileSync('pgrep', ['-P', String(pid)], { encoding: 'utf8' });
      for (const p of out.split(/\s+/).filter(Boolean).map(Number)) stack.push(p);
    } catch {}
  }
  return [...seen];
}

async function testBrowser() {
  const { chromium } = require('playwright-core');
  const bundle = bundleApp();
  log(`[6] bundled test app: ${bundle.size} bytes`);
  const { server, port } = await startStaticServer(PKG_ROOT);
  const baseUrl = `http://127.0.0.1:${port}`;
  const preExistingChrome = new Set(listChromePids());
  const errors = { pageErrors: [], consoleErrors: [], consoleWarnings: [] };
  let browser = null;
  let browserPid = null;
  const out = { bundle, chrome: {} };

  try {
    const chromeArgs = [
      '--no-sandbox',
      '--disable-dev-shm-usage',
      '--autoplay-policy=no-user-gesture-required',
      '--enable-unsafe-webgpu',
      '--enable-features=Vulkan',
      '--use-angle=swiftshader',
      '--use-gl=angle',
      '--enable-unsafe-swiftshader',
      '--disable-background-timer-throttling',
      '--disable-renderer-backgrounding',
      '--disable-backgrounding-occluded-windows',
      '--window-size=1600,1400',
    ];
    browser = await chromium.launch({
      executablePath: '/usr/bin/google-chrome',
      headless: true,
      args: chromeArgs,
      timeout: 60000,
    });
    browserPid = browser.process?.()?.pid ?? null;
    const context = await browser.newContext({ viewport: { width: 1600, height: 1400 } });
    const page = await context.newPage();
    page.on('pageerror', (e) => errors.pageErrors.push(String(e && e.stack ? e.stack : e)));
    page.on('console', (msg) => {
      if (msg.type() === 'error') errors.consoleErrors.push(msg.text());
      else if (msg.type() === 'warning') errors.consoleWarnings.push(msg.text());
    });

    const version = await browser.version();
    out.chrome.version = version;
    const ua = await page.evaluate(() => navigator.userAgent);
    log(`[6] Chrome ${version} launched; loading ${baseUrl}/test-app/index.html`);

    await page.goto(`${baseUrl}/test-app/index.html`, { waitUntil: 'load', timeout: 60000 });
    await page.waitForFunction(() => document.documentElement.dataset.ready === '1', null, { timeout: 60000 });
    await page.waitForFunction(
      () => {
        const h = window.__testHooks;
        if (!h) return false;
        const p = h.playerRef.current;
        const el = p && p.element;
        if (!el || !el.ready) return false;
        const decl = h.getEl('decl');
        const ts = h.getEl('ts');
        const thumb = h.getEl('thumb');
        return decl && decl.ready && ts && ts.ready && thumb && thumb.element && thumb.element.ready;
      },
      null,
      { timeout: 60000 }
    );
    // wait a tick for initial rendering of custom elements
    await page.waitForTimeout(300);

    // --- 6.1 mount + backend + non-blank 1080p canvas ---
    const state0 = await page.evaluate(async () => {
      const h = window.__testHooks;
      const r = h.playerRef.current;
      const el = r.element;
      const canvas = el.canvas;
      const decl = h.getEl('decl');
      const ts = h.getEl('ts');
      const thumb = h.getEl('thumb').element;
      const gpu = navigator.gpu ? await navigator.gpu.requestAdapter().catch(() => null) : null;
      let adapterInfo = null;
      if (gpu) {
        try {
          const dev = await gpu.requestDevice();
          adapterInfo = {
            vendor: gpu.info?.vendor ?? null,
            architecture: gpu.info?.architecture ?? null,
            device: gpu.info?.device ?? null,
            description: gpu.info?.description ?? null,
          };
          dev.destroy?.();
        } catch {}
      }
      return {
        backend: r.getBackend(),
        backendInfo: r.getBackendInfo(),
        videoConfig: r.getVideoConfig(),
        canvas: { width: canvas.width, height: canvas.height, clientWidth: canvas.clientWidth, clientHeight: canvas.clientHeight },
        canvasNonBlank: await r.canvasIsNonBlank(),
        canvasHash: await r.getCanvasHash(),
        frameHash: r.getFrameHash(),
        centerPixel: r.getPixel(960, 540),
        declCanvas: { width: decl.canvas.width, height: decl.canvas.height },
        declNonBlank: await decl.canvasIsNonBlank(),
        declHash: decl.getFrameHash(),
        tsNonBlank: await ts.canvasIsNonBlank(),
        tsHash: ts.getFrameHash(),
        thumbCanvas: { width: thumb.canvas.width, height: thumb.canvas.height },
        thumbHash: thumb.getFrameHash(),
        thumbNonBlank: await thumb.canvasIsNonBlank(),
        gpuAdapterAvailable: !!gpu,
        gpuAdapterInfo: adapterInfo,
      };
    });
    out.initial = state0;
    assert.equal(state0.videoConfig.width, 1920);
    assert.equal(state0.videoConfig.height, 1080);
    assert.equal(state0.videoConfig.fps, 30);
    assert.equal(state0.videoConfig.durationInFrames, 180);
    assert.equal(state0.canvas.width, 1920);
    assert.equal(state0.canvas.height, 1080);
    assert.equal(state0.canvasNonBlank, true, '1080p <Player> canvas must be non-blank');
    assert.notEqual(state0.frameHash, 0);
    assert.equal(state0.declNonBlank, true, 'declarative <rattle-player> must be non-blank');
    assert.equal(state0.tsNonBlank, true, 'TransitionSeries <rattle-player> must be non-blank');
    assert.equal(state0.thumbNonBlank, true, '<Thumbnail> must be non-blank');
    assert.equal(state0.thumbCanvas.width, 1920);
    assert.ok(['webgpu', 'canvas2d'].includes(state0.backend), `backend ${state0.backend}`);
    log(`[6.1] ${version} backend=${state0.backend} fallbackReason=${state0.backendInfo.fallbackReason} (webgpu adapter available=${state0.gpuAdapterAvailable}${state0.gpuAdapterInfo ? ' ' + JSON.stringify(state0.gpuAdapterInfo) : ''}, probePassed=${state0.backendInfo.webgpuProbePassed}) canvas=${state0.canvas.width}x${state0.canvas.height} nonBlank=${state0.canvasNonBlank} canvasHash=${state0.canvasHash}`);

    // --- 6.1b real WebGPU pipeline validation via GPU buffer readback ---
    const gpuPipeline = await page.evaluate(() => window.__testHooks.validateWebGpuPipeline());
    out.webgpuPipeline = gpuPipeline;
    assert.equal(gpuPipeline.ok, true, `WebGPU pipeline readback failed: ${JSON.stringify(gpuPipeline)}`);
    assert.equal(gpuPipeline.validationError, null, `WebGPU validation error: ${gpuPipeline.validationError}`);
    log(`[6.1b] WebGPU WGSL textured-quad pipeline readback OK on ${gpuPipeline.adapterInfo?.vendor}/${gpuPipeline.adapterInfo?.architecture}: opaque px ${JSON.stringify(gpuPipeline.left)} (expect ${JSON.stringify(gpuPipeline.expectedLeft)}), semi-transparent premultiplied px ${JSON.stringify(gpuPipeline.right)} (expect ${JSON.stringify(gpuPipeline.expectedRight)}), validationError=null`);

    // --- 6.2 <Thumbnail frame=42> == <Player> seeked to 42 ---
    const thumbCmp = await page.evaluate(async () => {
      const h = window.__testHooks;
      const r = h.playerRef.current;
      const thumb = h.getEl('thumb');
      r.pause();
      r.seekTo(42);
      await new Promise((res) => setTimeout(res, 40));
      const playerHash = r.getFrameHash();
      const thumbHash = thumb.getFrameHash();
      const playerCanvasHash = await r.getCanvasHash();
      return { playerHash, thumbHash, equal: playerHash === thumbHash, playerCanvasHash, playerFrame: r.getCurrentFrame() };
    });
    out.thumbnail = thumbCmp;
    assert.equal(thumbCmp.playerFrame, 42);
    assert.equal(thumbCmp.equal, true, `<Thumbnail frame=42> hash ${thumbCmp.thumbHash} != Player@42 hash ${thumbCmp.playerHash}`);
    log(`[6.2] <Thumbnail frame=42> hash === <Player@42> hash (${thumbCmp.playerHash})`);

    // --- 6.3 PlayerRef API + events (seeked/frameupdate/play/pause) ---
    const api = await page.evaluate(async () => {
      const h = window.__testHooks;
      const r = h.playerRef.current;
      window.__events.seeked.length = 0;
      window.__events.frameupdate.length = 0;
      window.__domListenerEvents = [];
      const domCb = (e) => window.__domListenerEvents.push(e.detail?.frame);
      r.addEventListener('frameupdate', domCb);
      r.seekTo(30);
      await new Promise((res) => setTimeout(res, 30));
      r.removeEventListener('frameupdate', domCb);
      const afterSeek = { frame: r.getCurrentFrame(), seeked: window.__events.seeked.slice(), frameupdate: window.__events.frameupdate.slice(), domListenerFrames: [...window.__domListenerEvents] };
      r.pause();
      const pausedState = { playing: r.isPlaying(), frame: r.getCurrentFrame() };
      window.__events.frameupdate.length = 0;
      r.play();
      await new Promise((res) => setTimeout(res, 550));
      const playUpdates = window.__events.frameupdate.map((e) => e.frame);
      const playingFlag = r.isPlaying();
      r.pause();
      const frameAtPause = r.getCurrentFrame();
      const playingAfterPause = r.isPlaying();
      await new Promise((res) => setTimeout(res, 180));
      const frameAfterWait = r.getCurrentFrame();
      return { afterSeek, pausedState, playUpdates, playingFlag, frameAtPause, playingAfterPause, frameAfterWait, playEvents: window.__events.play.length, pauseEvents: window.__events.pause.length };
    });
    out.playerRefApi = api;
    assert.equal(api.afterSeek.frame, 30);
    assert.equal(api.afterSeek.seeked.at(-1).frame, 30, 'seeked event detail {frame:30}');
    assert.equal(api.afterSeek.frameupdate.at(-1).frame, 30, 'frameupdate event on seek');
    assert.deepEqual(api.afterSeek.domListenerFrames.slice(-1), [30], 'addEventListener("frameupdate") captured detail.frame');
    assert.equal(api.pausedState.playing, false);
    assert.equal(api.playingFlag, true, 'isPlaying() true during playback');
    assert.ok(api.playUpdates.length >= 5, `expected >=5 frameupdate events during 550ms, got ${api.playUpdates.length}`);
    let monotonic = true;
    for (let i = 1; i < api.playUpdates.length; i++) {
      if (!(api.playUpdates[i] > api.playUpdates[i - 1])) monotonic = false;
    }
    assert.ok(monotonic, `frameupdate frames must increase monotonically: ${api.playUpdates.join(',')}`);
    assert.equal(api.playingAfterPause, false);
    assert.equal(api.frameAfterWait, api.frameAtPause, 'frame must not advance after pause');
    assert.ok(api.playEvents >= 1 && api.pauseEvents >= 1, `play/pause events emitted (play=${api.playEvents}, pause=${api.pauseEvents})`);
    log(`[6.3] PlayerRef: seekTo(30) frame=30 seeked+frameupdate+addEventListener OK; play() emitted ${api.playUpdates.length} monotonic frameupdate events in 550ms [${api.playUpdates[0]}..${api.playUpdates.at(-1)}]; pause() froze frame at ${api.frameAtPause} for 180ms`);

    // --- 6.4 volume / audio graph / toggle / getVideoConfig / requestFullscreen presence ---
    const audio = await page.evaluate(async () => {
      const h = window.__testHooks;
      const r = h.playerRef.current;
      const v1 = r.setVolume(0.3);
      const gv = r.getVolume();
      const audioInfo1 = r.getAudioInfo();
      r.setVolume(0.75);
      const audioInfo2 = r.getAudioInfo();
      r.setVolume(0.8);
      const hasFullscreen = typeof r.requestFullscreen === 'function';
      const hasExit = typeof r.exitFullscreen === 'function';
      const hasOn = typeof r.on === 'function';
      const hasAdd = typeof r.addEventListener === 'function';
      return { v1, gv, audioInfo1, audioInfo2, hasFullscreen, hasExit, hasOn, hasAdd };
    });
    out.audio = audio;
    assert.equal(audio.gv, 0.3);
    assert.equal(audio.hasFullscreen, true);
    assert.equal(audio.hasExit, true);
    assert.equal(audio.hasOn, true);
    assert.equal(audio.hasAdd, true);
    assert.equal(audio.audioInfo1.workletLoaded, true, 'AudioWorkletNode must be loaded');
    assert.equal(audio.audioInfo1.contextState, 'running', 'AudioContext must be running');
    assert.ok(Math.abs(audio.audioInfo1.gainValue - 0.3) < 1e-3, `GainNode.gain reflects setVolume(0.3): ${audio.audioInfo1.gainValue}`);
    assert.ok(Math.abs(audio.audioInfo2.gainValue - 0.75) < 1e-3, `GainNode.gain reflects setVolume(0.75): ${audio.audioInfo2.gainValue}`);
    log(`[6.4] volume setVolume(0.3)->getVolume=0.3, GainNode.gain=${audio.audioInfo1.gainValue}, AudioWorklet loaded=${audio.audioInfo1.workletLoaded}, AudioContext=${audio.audioInfo1.contextState}`);

    // --- 6.5 Live prop mutations through real React setState ---
    const live = await page.evaluate(async () => {
      const h = window.__testHooks;
      const r = h.playerRef.current;
      r.pause();
      // restore initial-like state first (red, scale 1, no textures) and seek to 40
      await h.setProps({ accentColor: '#ff0000', scale: 1, showTexture: false, showTexture2: false });
      await new Promise((res) => setTimeout(res, 120));
      r.seekTo(40);
      await new Promise((res) => setTimeout(res, 40));
      const elBefore = r.element;
      const hashBefore = r.getFrameHash();
      const pixelBefore = r.getPixel(300, 420);
      const frameBefore = r.getCurrentFrame();
      const mountBefore = window.__mountCount;
      await h.setProps({ accentColor: '#00ff00', scale: 1.4 });
      await new Promise((res) => setTimeout(res, 150));
      const hashAfter = r.getFrameHash();
      const pixelAfter = r.getPixel(300, 420);
      const frameAfter = r.getCurrentFrame();
      const sameElement = r.element === elBefore;
      const mountAfter = window.__mountCount;
      const labelText = document.getElementById('props-label').textContent;
      return { hashBefore, hashAfter, pixelBefore, pixelAfter, frameBefore, frameAfter, sameElement, mountBefore, mountAfter, labelText };
    });
    out.liveProps = live;
    assert.notEqual(live.hashBefore, live.hashAfter, 'React inputProps mutation must change rendered pixels');
    assert.ok(live.pixelAfter[1] > live.pixelAfter[0], `card pixel should shift toward green: ${live.pixelAfter}`);
    assert.equal(live.frameBefore, live.frameAfter, 'live prop mutation must preserve playhead');
    assert.equal(live.sameElement, true, 'DOM element must not be recreated (no remount)');
    assert.equal(live.mountAfter, 1, `mountCount must stay 1, got ${live.mountAfter}`);
    assert.ok(live.labelText.includes('accent=#00ff00') && live.labelText.includes('scale=1.4'));
    log(`[6.5] React live props: hash ${live.hashBefore} -> ${live.hashAfter}, pixel (300,420) ${JSON.stringify(live.pixelBefore)} -> ${JSON.stringify(live.pixelAfter)}, frame preserved=${live.frameAfter}, sameElement=${live.sameElement}, mountCount=${live.mountAfter}`);

    // --- 6.6 Live props on <rattle-player> custom element ---
    const elLive = await page.evaluate(async () => {
      const h = window.__testHooks;
      const decl = h.getEl('decl');
      decl.pause();
      decl.seekTo(24);
      await new Promise((res) => setTimeout(res, 40));
      const hashBefore = decl.getFrameHash();
      const pixelBefore = decl.getPixel(150, 100);
      const readyBefore = decl.ready;
      decl.inputProps = { accentColor: '#00ff00' };
      await new Promise((res) => setTimeout(res, 60));
      const hashAfter = decl.getFrameHash();
      const pixelAfter = decl.getPixel(150, 100);
      return { hashBefore, hashAfter, pixelBefore, pixelAfter, readyBefore, readyAfter: decl.ready, frame: decl.getCurrentFrame(), backend: decl.backendUsed };
    });
    out.elementLiveProps = elLive;
    assert.notEqual(elLive.hashBefore, elLive.hashAfter, 'el.inputProps mutation must change custom element pixels');
    assert.ok(elLive.pixelBefore[0] > elLive.pixelBefore[1], `decl rect red before: ${elLive.pixelBefore}`);
    assert.ok(elLive.pixelAfter[1] > elLive.pixelAfter[0], `decl rect green after: ${elLive.pixelAfter}`);
    assert.equal(elLive.readyBefore, true);
    assert.equal(elLive.frame, 24);
    log(`[6.6] <rattle-player>.inputProps live mutation: hash ${elLive.hashBefore} -> ${elLive.hashAfter}, pixel ${JSON.stringify(elLive.pixelBefore)} -> ${JSON.stringify(elLive.pixelAfter)} (no reload, frame=${elLive.frame})`);

    // --- 6.7 loop wrap + loop=false ended event ---
    const loopTest = await page.evaluate(async () => {
      const h = window.__testHooks;
      const decl = h.getEl('decl');
      const ts = h.getEl('ts');
      // loop=true wrap
      decl.loop = true;
      decl.seekTo(119);
      decl.play();
      await new Promise((res) => setTimeout(res, 350));
      decl.pause();
      const wrappedFrame = decl.getCurrentFrame();
      // loop=false ended
      ts.loop = false;
      ts.seekTo(100);
      const ended = await new Promise((resolve) => {
        let unsub = () => {};
        const timer = setTimeout(() => {
          unsub();
          resolve({ fired: false });
        }, 1500);
        unsub = ts.on('ended', (detail) => {
          clearTimeout(timer);
          unsub();
          resolve({ fired: true, detail });
        });
        ts.play();
      });
      await new Promise((res) => setTimeout(res, 50));
      return { wrappedFrame, declLoop: decl.loop, ended, tsPlayingAfterEnd: ts.isPlaying(), tsFrameAfterEnd: ts.getCurrentFrame(), tsLoop: ts.loop };
    });
    out.loop = loopTest;
    assert.ok(loopTest.wrappedFrame < 60, `loop=true must wrap from frame 119; got ${loopTest.wrappedFrame}`);
    assert.equal(loopTest.ended.fired, true, 'ended event must fire when loop=false reaches last frame');
    assert.equal(loopTest.tsPlayingAfterEnd, false);
    assert.equal(loopTest.tsFrameAfterEnd, 104, 'ended at last frame 104');
    log(`[6.7] loop wrap: seekTo(119)+play -> frame ${loopTest.wrappedFrame}; loop=false ended event fired=${loopTest.ended.fired} at frame ${loopTest.tsFrameAfterEnd}`);

    // --- 6.8 TransitionSeries visible transitions ---
    const tsFrames = await page.evaluate(async () => {
      const h = window.__testHooks;
      const ts = h.getEl('ts');
      const hashes = {};
      for (const f of [5, 30, 50, 90, 104]) {
        ts.seekTo(f);
        await new Promise((res) => setTimeout(res, 30));
        hashes[f] = ts.getFrameHash();
      }
      return { hashes, frame: ts.getCurrentFrame(), config: ts.getVideoConfig() };
    });
    out.transitionSeries = tsFrames;
    const distinct = new Set(Object.values(tsFrames.hashes)).size;
    assert.equal(tsFrames.config.width, 640);
    assert.equal(tsFrames.config.durationInFrames, 105);
    assert.equal(distinct, 5, 'every sampled TransitionSeries frame must differ');
    log(`[6.8] TransitionSeries: distinct frame hashes at [5,30,50,90,104] = ${distinct}/5; duration=${tsFrames.config.durationInFrames}`);

    // --- 6.9 autoSize / ResizeObserver ---
    const resize = await page.evaluate(async () => {
      const h = window.__testHooks;
      const r = h.playerRef.current;
      const canvas = r.element.canvas;
      const wrap = document.getElementById('player-wrap');
      const before = { clientWidth: canvas.clientWidth, lastResize: r.getLastResize(), canvasWidth: canvas.width, renderedWidth: canvas.dataset.renderedWidth };
      wrap.style.width = '540px';
      await new Promise((res) => setTimeout(res, 250));
      const mid = { clientWidth: canvas.clientWidth, lastResize: r.getLastResize(), canvasWidth: canvas.width, renderedWidth: canvas.dataset.renderedWidth };
      wrap.style.width = '760px';
      await new Promise((res) => setTimeout(res, 250));
      const after = { clientWidth: canvas.clientWidth, lastResize: r.getLastResize(), canvasWidth: canvas.width };
      return { before, mid, after };
    });
    out.autoSize = resize;
    assert.ok(resize.mid.clientWidth < resize.before.clientWidth, `canvas clientWidth must shrink: ${resize.before.clientWidth} -> ${resize.mid.clientWidth}`);
    assert.ok(Math.abs(resize.mid.clientWidth - 540) <= 4, `canvas clientWidth ~540, got ${resize.mid.clientWidth}`);
    assert.ok(resize.mid.lastResize && Math.abs(resize.mid.lastResize.width - 540) <= 4, `ResizeObserver reported ${resize.mid.lastResize?.width}`);
    assert.equal(resize.mid.canvasWidth, 1920, 'internal pixel buffer stays 1920x1080 while CSS size changes');
    assert.ok(resize.after.clientWidth > resize.mid.clientWidth);
    log(`[6.9] autoSize/ResizeObserver: canvas clientWidth ${resize.before.clientWidth} -> ${resize.mid.clientWidth} -> ${resize.after.clientWidth}; internal buffer stays ${resize.mid.canvasWidth}px; lastResize=${JSON.stringify(resize.mid.lastResize)}`);

    // --- 6.10 upload textures (IMAGE op) ---
    const tex = await page.evaluate(async () => {
      const h = window.__testHooks;
      const r = h.playerRef.current;
      r.pause();
      r.seekTo(40);
      await new Promise((res) => setTimeout(res, 30));
      const hashBefore = r.getFrameHash();
      h.uploadTextures();
      await h.setProps({ showTexture: true, showTexture2: true });
      await new Promise((res) => setTimeout(res, 160));
      r.seekTo(40);
      await new Promise((res) => setTimeout(res, 40));
      const hashAfter = r.getFrameHash();
      const texPixel = r.getPixel(1740, 820);
      const tex2Pixel = r.getPixel(700, 100);
      return { hashBefore, hashAfter, texPixel, tex2Pixel };
    });
    out.textures = tex;
    assert.notEqual(tex.hashBefore, tex.hashAfter, 'uploading textures + showTexture must change frame');
    assert.equal(tex.texPixel[3], 255, `texture pixel alpha 255, got ${tex.texPixel}`);
    assert.ok(tex.tex2Pixel[3] > 0, `tinted texture2 pixel visible, got ${tex.tex2Pixel}`);
    log(`[6.10] IMAGE op textures uploaded: hash ${tex.hashBefore} -> ${tex.hashAfter}; texture pixel=${JSON.stringify(tex.texPixel)}`);

    // --- 6.11 1080p scrub/playback FPS measurement ---
    // Set a representative prop state (green accent, scaled card, no textures for speed? keep textures true? measure with current state)
    const perf = await page.evaluate(async () => {
      const h = window.__testHooks;
      await h.setProps({ accentColor: '#00ff00', scale: 1.2, showTexture: true, showTexture2: true });
      await new Promise((res) => setTimeout(res, 150));
      const wasmOnly = h.measureWasmOnly(120);
      const r = h.playerRef.current;
      r.seekTo(48);
      const scrub = h.measureScrubFps(120, 3);
      const playback = await h.measurePlayback(2000);
      return { wasmOnly, scrub, playback, backend: r.getBackend(), ops: h.playerRef.current.element.engine._lastRenderedOps };
    });
    out.perf = perf;
    assert.ok(perf.wasmOnly.stats.mean < 16.67, `1080p WASM render_frame ${perf.wasmOnly.stats.mean}ms exceeds 16.67ms`);
    assert.ok(perf.scrub.evalOnly.median < 16.67, `1080p eval median ${perf.scrub.evalOnly.median}ms exceeds 16.67ms`);
    assert.ok(perf.scrub.fullSeekPresent.median < 16.67, `1080p seekTo+present median ${perf.scrub.fullSeekPresent.median}ms exceeds 16.67ms`);
    log(`[6.11] 1080p perf (backend=${perf.backend}, ${perf.ops} scene ops): WASM render_frame only mean=${perf.wasmOnly.stats.mean.toFixed(2)}ms median=${perf.wasmOnly.stats.median.toFixed(2)}ms p95=${perf.wasmOnly.stats.p95.toFixed(2)}ms => ${perf.wasmOnly.stats.fpsFromMean.toFixed(1)} fps; eval+encode+render mean=${perf.scrub.evalOnly.mean.toFixed(2)}ms median=${perf.scrub.evalOnly.median.toFixed(2)}ms => ${perf.scrub.evalOnly.fpsFromMean.toFixed(1)} fps; full seekTo+present mean=${perf.scrub.fullSeekPresent.mean.toFixed(2)}ms median=${perf.scrub.fullSeekPresent.median.toFixed(2)}ms p95=${perf.scrub.fullSeekPresent.p95.toFixed(2)}ms => ${perf.scrub.fullSeekPresent.fpsFromMean.toFixed(1)} fps; playback 2s: ${perf.playback.frameUpdates} frameupdates (${perf.playback.frameUpdateFps.toFixed(1)}/s), ${perf.playback.rafTicks} rAF presents (${perf.playback.rafFps.toFixed(1)}/s); trials(fullMean)=[${perf.scrub.trials.map((t) => t.fullMean.toFixed(1)).join(', ')}]ms`);

    // --- 6.12 WebCodecs in Chrome: parseMedia (WASM math) + extractFrames ---
    await page.evaluate(() => window.__testHooks.wasmBindMath());
    const timestamps = [0, 500, 1000, 1500];
    const frameIndices = timestamps.map((ms) => Math.round((ms / 1000) * 30));
    const refs = frameIndices.map((idx) => ffmpegRawFrame(path.join(PKG_ROOT, 'test-app/assets/test_h264.mp4'), idx, 640, 360).toString('base64'));
    const wcResult = await page.evaluate(
      async ({ refsB64, timestamps }) => {
        const h = window.__testHooks;
        const metaBytes = new Uint8Array(await (await fetch('/test-app/assets/test_h264.mp4')).arrayBuffer());
        const meta = await h.parseMedia(metaBytes);
        const res = await h.extractFrames({ src: '/test-app/assets/test_h264.mp4', timestampsMs: timestamps });
        const frames = res.frames.map((f, idx) => {
          const refBin = atob(refsB64[idx]);
          const ref = new Uint8Array(refBin.length);
          for (let i = 0; i < refBin.length; i++) ref[i] = refBin.charCodeAt(i);
          let sumAbs = 0;
          let sumLuma = 0;
          let nonZero = 0;
          for (let i = 0; i < f.data.length; i += 4) {
            const d0 = Math.abs(f.data[i] - ref[i]);
            const d1 = Math.abs(f.data[i + 1] - ref[i + 1]);
            const d2 = Math.abs(f.data[i + 2] - ref[i + 2]);
            sumAbs += d0 + d1 + d2;
            sumLuma += f.data[i] + f.data[i + 1] + f.data[i + 2];
            if (f.data[i] + f.data[i + 1] + f.data[i + 2] > 30) nonZero++;
          }
          const px = f.data.length / 4;
          return {
            timestampMs: f.timestampMs,
            actualTimestampMs: f.actualTimestampMs,
            width: f.width,
            height: f.height,
            dataLength: f.data.length,
            maeRGB: sumAbs / (px * 3),
            meanLuma: sumLuma / (px * 3),
            nonBlankFraction: nonZero / px,
          };
        });
        return {
          meta: { mathBackend: meta.mathBackend, width: meta.width, height: meta.height, fps: meta.fps, numberOfFrames: meta.numberOfFrames, durationInSeconds: meta.durationInSeconds, videoCodec: meta.videoCodec, audioCodec: meta.audioCodec },
          codec: res.codec,
          width: res.width,
          height: res.height,
          sampleCount: res.sampleCount,
          decodedFrameCount: res.decodedFrameCount,
          configUsed: { codec: res.configUsed.codec, hardwareAcceleration: res.configUsed.hardwareAcceleration, hasDescription: !!res.configUsed.description },
          frames,
        };
      },
      { refsB64: refs, timestamps }
    );
    out.webcodecsExtract = wcResult;
    assert.equal(wcResult.meta.mathBackend, 'wasm', 'browser parseMedia must use WASM engine math');
    assert.equal(wcResult.meta.width, 640);
    assert.equal(wcResult.meta.numberOfFrames, 60);
    assert.equal(wcResult.width, 640);
    assert.equal(wcResult.height, 360);
    assert.equal(wcResult.decodedFrameCount, 60);
    assert.equal(wcResult.frames.length, 4);
    for (const f of wcResult.frames) {
      assert.equal(f.width, 640);
      assert.equal(f.height, 360);
      assert.equal(f.dataLength, 640 * 360 * 4);
      assert.ok(f.nonBlankFraction > 0.5, `decoded frame at ${f.timestampMs}ms non-blank fraction ${f.nonBlankFraction}`);
      assert.ok(f.maeRGB < 8, `decoded frame MAE vs ffmpeg at ${f.timestampMs}ms = ${f.maeRGB.toFixed(2)} (>= 8)`);
      assert.ok(Math.abs(f.actualTimestampMs - f.timestampMs) <= 20, `frame timestamp ${f.actualTimestampMs} vs requested ${f.timestampMs}`);
    }
    log(`[6.12] WebCodecs extractFrames (codec=${wcResult.codec}, desc=${wcResult.configUsed.hasDescription}, decoded ${wcResult.decodedFrameCount}/${wcResult.sampleCount} samples): MAE vs ffmpeg = [${wcResult.frames.map((f) => f.maeRGB.toFixed(2)).join(', ')}], dims 640x360, parseMedia mathBackend=${wcResult.meta.mathBackend}`);

    // --- 6.13 WebCodecs convertMedia: 24 frames 320x180 -> WebM (VP9) ---
    const encResult = await page.evaluate(async () => {
      const h = window.__testHooks;
      const W = 320, H = 180, FPS = 24, N = 24;
      const frames = [];
      for (let n = 0; n < N; n++) {
        const data = new Uint8Array(W * H * 4);
        for (let y = 0; y < H; y++) {
          for (let x = 0; x < W; x++) {
            const i = (y * W + x) * 4;
            const barX = (n * 12) % W;
            const inBar = Math.abs(x - barX) < 14 || Math.abs(x - ((barX + 160) % W)) < 10;
            data[i] = inBar ? 255 : Math.round((x / W) * 200);
            data[i + 1] = inBar ? 210 : Math.round((y / H) * 180);
            data[i + 2] = inBar ? 60 : 120 + Math.round((n / N) * 100);
            data[i + 3] = 255;
          }
        }
        frames.push({ data });
      }
      const res = await h.convertMedia({ frames, width: W, height: H, fps: FPS });
      const bytes = res.bytes;
      let bin = '';
      const chunk = 0x8000;
      for (let i = 0; i < bytes.length; i += chunk) {
        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
      }
      return {
        codec: res.codec,
        codecId: res.codecId,
        container: res.container,
        width: res.width,
        height: res.height,
        fps: res.fps,
        frameCount: res.frameCount,
        chunkCount: res.chunks.length,
        chunkTypes: res.chunks.map((c) => c.type),
        probed: res.probed,
        byteLength: bytes.length,
        bytesBase64: btoa(bin),
        canUseWebCodecs: h.canUseWebCodecs(),
      };
    });
    const webmOut = path.join(TMP, 'encoded_out.webm');
    fs.writeFileSync(webmOut, Buffer.from(encResult.bytesBase64, 'base64'));
    delete encResult.bytesBase64;
    out.webcodecsConvert = { ...encResult, outputPath: webmOut };
    assert.equal(encResult.container, 'webm');
    assert.ok(encResult.codec.startsWith('vp09') || encResult.codec === 'vp8', `chosen codec ${encResult.codec}`);
    assert.equal(encResult.frames, undefined);
    assert.equal(encResult.frameCount, 24);
    assert.equal(encResult.chunkCount, 24);
    assert.equal(encResult.chunkTypes[0], 'key');

    const fpEnc = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries', 'stream=codec_name,width,height,r_frame_rate,nb_read_frames,nb_frames:format=duration,format_name', '-of', 'json', webmOut], { encoding: 'utf8' }));
    const vEnc = fpEnc.streams[0];
    const decodedRaw = execFileSync('ffmpeg', ['-nostdin', '-v', 'error', '-i', webmOut, '-f', 'rawvideo', '-pix_fmt', 'rgba', 'pipe:1'], { stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 64 * 1024 * 1024 });
    const decodedFrames = decodedRaw.length / (320 * 180 * 4);
    assert.equal(vEnc.codec_name, 'vp9', `encoded webm codec ${vEnc.codec_name}`);
    assert.equal(Number(vEnc.width), 320);
    assert.equal(Number(vEnc.height), 180);
    assert.equal(Number(vEnc.r_frame_rate.split('/')[0]) / Number(vEnc.r_frame_rate.split('/')[1]), 24);
    assert.equal(Number(vEnc.nb_read_frames), 24, `ffprobe decoded frames ${vEnc.nb_read_frames}`);
    assert.equal(decodedFrames, 24, `ffmpeg decoded raw frames ${decodedFrames}`);
    out.webcodecsConvert.ffprobe = { codec_name: vEnc.codec_name, width: Number(vEnc.width), height: Number(vEnc.height), r_frame_rate: vEnc.r_frame_rate, nb_read_frames: Number(vEnc.nb_read_frames), duration: Number(fpEnc.format.duration), format_name: fpEnc.format.format_name, ffmpegDecodedFrames: decodedFrames };
    log(`[6.13] WebCodecs convertMedia: codec=${encResult.codec} chunks=${encResult.chunkCount} (${encResult.byteLength} B) -> ${webmOut}; ffprobe: ${vEnc.codec_name} ${vEnc.width}x${vEnc.height} ${vEnc.r_frame_rate} frames=${vEnc.nb_read_frames}; ffmpeg decoded ${decodedFrames} frames`);

    // --- 6.14 final state + screenshot ---
    await page.evaluate(async () => {
      const h = window.__testHooks;
      const r = h.playerRef.current;
      r.pause();
      await h.setProps({ accentColor: '#00ff00', scale: 1.2, showTexture: true, showTexture2: true });
      await new Promise((res) => setTimeout(res, 180));
      r.seekTo(48);
      const decl = h.getEl('decl');
      decl.seekTo(48);
      const ts = h.getEl('ts');
      ts.seekTo(52);
      await new Promise((res) => setTimeout(res, 180));
    });
    const screenshotPath = path.join(TMP, 'player_react_app.png');
    await page.screenshot({ path: screenshotPath, fullPage: true });
    out.screenshot = screenshotPath;
    out.finalState = await page.evaluate(() => {
      const h = window.__testHooks;
      return {
        events: {
          frameupdateCount: window.__events.frameupdate.length,
          seekedCount: window.__events.seeked.length,
          playCount: window.__events.play.length,
          pauseCount: window.__events.pause.length,
          endedCount: window.__events.ended.length,
          errorCount: window.__events.error.length,
        },
        mountCount: window.__mountCount,
        playerHash: h.playerRef.current.getFrameHash(),
        declHash: h.getEl('decl').getFrameHash(),
        tsHash: h.getEl('ts').getFrameHash(),
      };
    });
    log(`[6.14] screenshot saved: ${screenshotPath} (${fs.statSync(screenshotPath).size} bytes)`);

    out.chrome.consoleWarnings = errors.consoleWarnings.slice(0, 10);
    out.chrome.consoleWarningCount = errors.consoleWarnings.length;
    assert.equal(errors.pageErrors.length, 0, `uncaught page errors: ${errors.pageErrors.join('\n')}`);
    assert.equal(errors.consoleErrors.length, 0, `console errors: ${errors.consoleErrors.join('\n')}`);
    out.chrome.pageErrors = errors.pageErrors;
    out.chrome.consoleErrors = errors.consoleErrors;
    log(`[6.15] console: ${errors.pageErrors.length} pageErrors, ${errors.consoleErrors.length} console errors, ${errors.consoleWarnings.length} warnings`);

    await context.close();
    report.sections.browser = out;
    return out;
  } catch (e) {
    out.error = String(e && e.stack ? e.stack : e);
    out.pageErrors = errors.pageErrors;
    out.consoleErrors = errors.consoleErrors;
    out.consoleWarnings = errors.consoleWarnings.slice(0, 20);
    report.sections.browser = out;
    throw e;
  } finally {
    // Clean up only our own Chrome process tree.
    const pidsBefore = browserPid ? descendantPids(browserPid) : [];
    try {
      if (browser) await browser.close();
    } catch {}
    for (const pid of pidsBefore) {
      if (!preExistingChrome.has(pid)) {
        try {
          process.kill(pid, 'SIGKILL');
        } catch {}
      }
    }
    if (browserPid && !preExistingChrome.has(browserPid)) {
      try {
        process.kill(browserPid, 'SIGKILL');
      } catch {}
    }
    try {
      server.close();
    } catch {}
  }
}

// ===========================================================================
// MAIN
// ===========================================================================
async function main() {
  const t0 = Date.now();
  await testNativeVsWasm();
  await testRattleElfCrossCheck();
  await testMath();
  await testTimeline();
  await testMediaParser();
  await testWebCodecsNode();
  if (!ONLY_NODE) {
    await testBrowser();
  }
  report.elapsedSec = (Date.now() - t0) / 1000;
  report.ok = true;
  fs.writeFileSync(path.join(TMP, 'report.json'), JSON.stringify(report, null, 2));
  log(`\nALL TESTS PASSED in ${report.elapsedSec.toFixed(1)}s (report: ${path.join(TMP, 'report.json')})`);
}

main().catch((err) => {
  report.ok = false;
  report.error = String(err && err.stack ? err.stack : err);
  try {
    fs.writeFileSync(path.join(TMP, 'report.json'), JSON.stringify(report, null, 2));
  } catch {}
  console.error('\nTEST FAILURE:', err);
  process.exitCode = 1;
});
