'use strict';
/* Node N-API addon + @remotion-rattle/renderer + @remotion-rattle/bundler tests */

const assert = require('assert');
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const Module = require('module');
const { spawnSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..', '..', '..');
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr_node_test_'));
fs.mkdirSync(path.join(tmpDir, 'node_modules', '@remotion-rattle'), { recursive: true });
fs.symlinkSync(path.join(ROOT, 'packages', 'renderer'), path.join(tmpDir, 'node_modules', '@remotion-rattle', 'renderer'), 'dir');
fs.symlinkSync(path.join(ROOT, 'packages', 'bundler'), path.join(tmpDir, 'node_modules', '@remotion-rattle', 'bundler'), 'dir');
const req = Module.createRequire(path.join(tmpDir, 'index.js'));

const renderer = req('@remotion-rattle/renderer');
const bundler = req('@remotion-rattle/bundler');
const native = require(path.join(ROOT, 'packages', 'renderer', 'native', 'remotion_rattle.node'));

const SCENE = [
  'RSCENE',
  'CONFIG 160 90 30 12',
  'BG 0 12 10 20 40 30 50 70',
  'RECT 0 12 12 12 12 12 136 66 8 220 70 40 255 1',
  'CIRCLE 0 12 80 45 80 45 20 20 120 80 240 200 2',
  'TEXT 0 12 80 60 60 2 255 255 255 1 "NODE TEST"',
  'CAPTION 0 12 "HELLO NODE"',
  '',
].join('\n');

const SCENE_PATH = path.join(tmpDir, 'demo.rscene');
fs.writeFileSync(SCENE_PATH, SCENE);

let passed = 0;
const passedNames = [];
async function check(name, fn) {
  try {
    await fn();
  } catch (err) {
    console.log(`FAIL ${name}: ${err && err.stack ? err.stack : err}`);
    process.exitCode = 1;
    throw err;
  }
  passed++;
  passedNames.push(name);
  console.log(`PASS ${name}`);
}

function ffprobeVideo(file) {
  const res = spawnSync('ffprobe', [
    '-v', 'error', '-select_streams', 'v:0', '-count_frames',
    '-show_entries', 'stream=width,height,nb_frames,nb_read_frames,codec_name',
    '-of', 'json', file,
  ], { encoding: 'utf8' });
  assert.strictEqual(res.status, 0, res.stderr);
  const streams = JSON.parse(res.stdout).streams;
  assert(streams && streams.length > 0, 'no ffprobe streams');
  return streams[0];
}

function pngDims(buf) {
  assert(buf.length > 24 && buf.slice(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])), 'bad PNG magic');
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

async function main() {
  await check('native_addon_loads', async () => {
    const keys = Object.keys(native).sort();
    for (const k of ['nativeVersion', 'nativeRenderStillPng', 'nativeRenderStillRaw', 'nativeEncodePng', 'nativeRenderFramesSync']) {
      assert(keys.includes(k), `missing native export ${k}: ${keys}`);
    }
    assert(native.nativeVersion().includes('remotion-rattle-bridge'));
  });

  await check('native_still_png_and_raw', async () => {
    const r = native.nativeRenderStillPng(SCENE, 0, null);
    assert(Buffer.isBuffer(r.data));
    const dims = pngDims(r.data);
    assert.deepStrictEqual([dims.width, dims.height, r.width, r.height], [160, 90, 160, 90]);
    const raw = native.nativeRenderStillRaw(SCENE, 0, null);
    assert.strictEqual(raw.data.length, 160 * 90 * 3);
    assert.strictEqual(raw.width, 160);
    const png2 = native.nativeEncodePng(raw.data, 160, 90);
    assert.deepStrictEqual(pngDims(png2), { width: 160, height: 90 });
    assert.throws(() => native.nativeRenderStillPng(SCENE, 999, null), /out of range/);
  });

  await check('native_render_frames_sync_and_cancel', async () => {
    const seen = [];
    const res = native.nativeRenderFramesSync(SCENE, 1, 5, null, (buf, idx, w, h) => {
      assert(Buffer.isBuffer(buf) && buf.length === w * h * 3);
      seen.push(idx);
      return false;
    });
    assert.deepStrictEqual(seen, [1, 2, 3, 4]);
    assert.strictEqual(res.frames, 4);
    assert.strictEqual(res.width, 160);
    let calls = 0;
    assert.throws(() => {
      native.nativeRenderFramesSync(SCENE, 0, 12, null, () => {
        calls++;
        return calls >= 2;
      });
    }, /cancelled/);
  });

  let bundleDir;
  await check('bundle_manifest_and_compositions', async () => {
    bundleDir = await bundler.bundle({ entryPoint: SCENE_PATH, outDir: path.join(tmpDir, 'bundle') });
    assert(fs.existsSync(path.join(bundleDir, 'manifest.json')));
    const manifest = JSON.parse(fs.readFileSync(path.join(bundleDir, 'manifest.json'), 'utf8'));
    const hashed = path.join(bundleDir, `bundle-${manifest.bundleHash}.json`);
    assert(fs.existsSync(hashed), `missing hashed manifest ${hashed}`);
    assert.strictEqual(manifest.kind, 'rscene');
    assert(manifest.compositions.length === 1 && manifest.compositions[0].width === 160);
    const comps = await renderer.getCompositions(bundleDir);
    assert.strictEqual(comps.length, 1);
    assert.strictEqual(comps[0].width, 160);
    assert.strictEqual(comps[0].height, 90);
    assert.strictEqual(comps[0].fps, 30);
    assert.strictEqual(comps[0].durationInFrames, 12);
    const comp = await renderer.selectComposition({ serveUrl: bundleDir, id: comps[0].id });
    assert.strictEqual(comp.id, comps[0].id);
    await assert.rejects(() => renderer.selectComposition({ serveUrl: bundleDir, id: 'does-not-exist' }), /Could not find composition/);
    const direct = await renderer.getCompositions(SCENE_PATH);
    assert.strictEqual(direct[0].width, 160);
    const jsonPath = path.join(tmpDir, 'comps.json');
    fs.writeFileSync(jsonPath, JSON.stringify({ compositions: [{ id: 'x', width: 100, height: 50, fps: 24, durationInFrames: 8 }] }));
    const jc = await renderer.getCompositions(jsonPath);
    assert.strictEqual(jc[0].id, 'x');
  });

  await check('render_still_via_sdk', async () => {
    const out = path.join(tmpDir, 'still.png');
    const res = await renderer.renderStill({ input: bundleDir, output: out, frame: 2 });
    assert.strictEqual(res.output, out);
    assert(fs.existsSync(out));
    const buf = fs.readFileSync(out);
    assert.deepStrictEqual(pngDims(buf), { width: 160, height: 90 });
    assert(res.bytes === buf.length);
    // scaled output through ffmpeg path
    const outScaled = path.join(tmpDir, 'still_half.png');
    const res2 = await renderer.renderStill({ input: SCENE_PATH, output: outScaled, frame: 0, scale: 0.5 });
    assert(fs.existsSync(outScaled));
    assert.deepStrictEqual(pngDims(fs.readFileSync(outScaled)), { width: 80, height: 45 }, res2);
  });

  await check('render_media_streams_and_progress', async () => {
    const out = path.join(tmpDir, 'video.mp4');
    const events = [];
    const comp = await renderer.selectComposition({ serveUrl: bundleDir });
    const res = await renderer.renderMedia({
      serveUrl: bundleDir,
      composition: comp,
      codec: 'h264',
      outputLocation: out,
      frameRange: [2, 8],
      muted: true,
      crf: 28,
      onProgress: (ev) => events.push({ renderedFrames: ev.renderedFrames, encodedFrames: ev.encodedFrames, progress: ev.progress }),
    });
    assert.strictEqual(res.outputPath, out);
    assert(fs.existsSync(out) && res.sizeInBytes === fs.statSync(out).size);
    const st = ffprobeVideo(out);
    assert.strictEqual(st.width, 160);
    assert.strictEqual(st.height, 90);
    assert.strictEqual(Number(st.nb_read_frames || st.nb_frames), 6, JSON.stringify(st));
    assert(events.length >= 3, `expected >=3 progress calls, got ${events.length}`);
    const rfs = events.map((e) => e.renderedFrames);
    assert.deepStrictEqual(rfs, [...rfs].sort((a, b) => a - b));
    assert.strictEqual(rfs[rfs.length - 1], 6);
    assert.strictEqual(events[events.length - 1].progress, 1);
    // no raw rgb24 temp files in temp dir
    const rawFiles = fs.readdirSync(tmpDir).filter((f) => f.endsWith('.rgb24') || f.endsWith('.raw'));
    assert.deepStrictEqual(rawFiles, []);
  });

  await check('render_media_abortsignal', async () => {
    const bigScene = 'CONFIG 320 180 30 60\nBG 0 60 10 20 40 40 60 90\nRECT 0 60 10 10 10 10 300 160 12 200 60 40 255 1\n';
    const scenePath = path.join(tmpDir, 'big.rscene');
    fs.writeFileSync(scenePath, bigScene);
    const out = path.join(tmpDir, 'aborted.mp4');
    const controller = new AbortController();
    let aborted = false;
    let errCaught = null;
    try {
      await renderer.renderMedia({
        input: scenePath,
        codec: 'h264',
        outputLocation: out,
        muted: true,
        cancelSignal: controller.signal,
        onProgress: (ev) => {
          if (!aborted && ev.renderedFrames >= 1) {
            aborted = true;
            controller.abort();
          }
        },
      });
    } catch (err) {
      errCaught = err;
    }
    assert(errCaught, 'renderMedia should reject after AbortSignal abort');
    assert(aborted, 'onProgress was never called before abort');
    assert(errCaught.name === 'AbortError' || errCaught.code === 'ERR_CANCELLED', `unexpected error: ${errCaught}`);
  });

  await check('render_frames_and_stitch', async () => {
    const framesDir = path.join(tmpDir, 'frames');
    const fres = await renderer.renderFrames({
      input: SCENE_PATH,
      outputDir: framesDir,
      frameRange: [0, 4],
      onProgress: () => {},
    });
    assert.strictEqual(fres.frames.length, 4);
    for (let i = 0; i < 4; i++) {
      const p = path.join(framesDir, `frame-${String(i).padStart(5, '0')}.png`);
      assert(fs.existsSync(p), `missing ${p}`);
      assert.deepStrictEqual(pngDims(fs.readFileSync(p)), { width: 160, height: 90 });
    }
    const mp4 = path.join(tmpDir, 'stitched.mp4');
    const sres = await renderer.stitchFramesToVideo({ framesDir, outputLocation: mp4, fps: 30, codec: 'h264' });
    assert(fs.existsSync(mp4) && sres.sizeInBytes > 0);
    const st = ffprobeVideo(mp4);
    assert.strictEqual(Number(st.nb_read_frames || st.nb_frames), 4, JSON.stringify(st));
    assert.strictEqual(st.width, 160);
  });

  await check('cancellation_from_render_frames', async () => {
    const bigScene = 'CONFIG 320 180 30 30\nBG 0 30 10 20 40 40 60 90\nRECT 0 30 10 10 10 10 300 160 12 200 60 40 255 1\n';
    const scenePath = path.join(tmpDir, 'big2.rscene');
    fs.writeFileSync(scenePath, bigScene);
    const controller = new AbortController();
    let errCaught = null;
    try {
      await renderer.renderFrames({
        input: scenePath,
        outputDir: path.join(tmpDir, 'frames_abort'),
        cancelSignal: controller.signal,
        onProgress: (ev) => {
          if (ev.renderedFrames >= 1) controller.abort();
        },
      });
    } catch (err) {
      errCaught = err;
    }
    assert(errCaught && (errCaught.name === 'AbortError' || errCaught.code === 'ERR_CANCELLED'), `unexpected: ${errCaught}`);
  });

  await check('renderer_version', async () => {
    assert(renderer.version().includes('remotion-rattle-bridge'));
  });

  console.log(`\nNode SDK tests: ${passed}/${passed} passed (${passedNames.join(', ')})`);
}

main().catch((err) => {
  console.log(`\nNode SDK tests: ${passed} passed, FAILED: ${err && err.message ? err.message : err}`);
  process.exit(1);
});
