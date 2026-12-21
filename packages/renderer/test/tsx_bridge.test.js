'use strict';
/*
 * Tier A TSX bridge integration unit tests using a deterministic mock bridge
 * (REMOTION_TSX_BRIDGE_CLI -> test/mock_tsx_bridge.js).  These pass even when
 * tools/tsx_compiler/src/sdk_bridge_cli.mjs is not present yet.
 */

const assert = require('assert');
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const Module = require('module');
const { spawnSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..', '..', '..');
const MOCK_BRIDGE = path.join(__dirname, 'mock_tsx_bridge.js');
process.env.REMOTION_TSX_BRIDGE_CLI = MOCK_BRIDGE;

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rr_tsx_node_test_'));
// Scope leak checks to this test process and its children. Other bridge
// clients can legitimately be mid-render when we inspect the directory.
process.env.TMPDIR = process.env.TEMP = process.env.TMP = tmpDir;
fs.mkdirSync(path.join(tmpDir, 'node_modules', '@remotion-rattle'), { recursive: true });
fs.symlinkSync(path.join(ROOT, 'packages', 'renderer'), path.join(tmpDir, 'node_modules', '@remotion-rattle', 'renderer'), 'dir');
fs.symlinkSync(path.join(ROOT, 'packages', 'bundler'), path.join(tmpDir, 'node_modules', '@remotion-rattle', 'bundler'), 'dir');
const req = Module.createRequire(path.join(tmpDir, 'index.js'));
const renderer = req('@remotion-rattle/renderer');
const bundler = req('@remotion-rattle/bundler');
const tsxBridge = require(path.join(ROOT, 'packages', 'renderer', 'tsx_bridge.js'));

const logFile = path.join(tmpDir, 'bridge.log');
process.env.MOCK_LOG = logFile;

const entryPath = path.join(tmpDir, 'HelloSpring.tsx');
fs.writeFileSync(entryPath, '// mock Tier A TSX fixture\nexport const HelloSpring = () => null;\n');
const badEntry = path.join(tmpDir, 'bad.tsx');
fs.writeFileSync(badEntry, '// bad fixture\n');
const failRenderEntry = path.join(tmpDir, 'failrender.tsx');
fs.writeFileSync(failRenderEntry, '// failrender fixture\n');

function logLines() {
  if (!fs.existsSync(logFile)) return [];
  return fs.readFileSync(logFile, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l));
}

function ffprobe(file) {
  const res = spawnSync('ffprobe', [
    '-v', 'error', '-select_streams', 'v:0', '-count_frames',
    '-show_entries', 'stream=width,height,nb_read_frames,codec_name',
    '-of', 'json', file,
  ], { encoding: 'utf8' });
  assert.strictEqual(res.status, 0, res.stderr);
  return JSON.parse(res.stdout).streams[0];
}

function tempTsxDirs() {
  return new Set(fs.readdirSync(os.tmpdir()).filter((n) => n.startsWith('remotion-rattle-tsx-')));
}

let passed = 0;
async function check(name, fn) {
  try {
    await fn();
  } catch (err) {
    console.log(`FAIL ${name}: ${err && err.stack ? err.stack : err}`);
    process.exit(1);
  }
  passed++;
  console.log(`PASS ${name}`);
}

async function main() {
  await check('native_tsx_preserves_legacy_converter_without_compiler_bridge', async () => {
    const dir = path.join(tmpDir, 'minimal');
    for (const file of ['packages/renderer/index.js', 'packages/renderer/tsx_bridge.js',
      'packages/renderer/preview_formats.js',
      'packages/renderer/render_output.js', 'packages/bundler/index.js', 'tools/tsx2rscene.py']) {
      const dest = path.join(dir, file);
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.copyFileSync(path.join(ROOT, file), dest);
    }
    const entry = path.join(dir, 'Legacy.tsx');
    fs.writeFileSync(entry, '<Composition id="Legacy" width={64} height={48} fps={12} durationInFrames={2} />');
    const bin = process.env.REMOTION_RATTLE_BIN;
    delete process.env.REMOTION_TSX_BRIDGE_CLI;
    process.env.REMOTION_RATTLE_BIN = path.join(ROOT, 'tests/p0/scripts/mock-remotion-rattle');
    try {
      const minimal = require(path.join(dir, 'packages/renderer/index.js'));
      const output = path.join(dir, 'legacy.mp4');
      const { width, height } = await minimal.selectComposition({ serveUrl: entry });
      assert.deepStrictEqual([width, height], [64, 48]);
      await minimal.renderMedia({ serveUrl: entry, output, muted: true });
      assert.strictEqual(ffprobe(output).nb_read_frames, '2');
      await assert.rejects(minimal.renderMedia({ serveUrl: entry, engine: 'skia-preview', output }),
        { code: 'ERR_TSX_BRIDGE_MISSING' });
    } finally {
      process.env.REMOTION_TSX_BRIDGE_CLI = MOCK_BRIDGE;
      if (bin === undefined) delete process.env.REMOTION_RATTLE_BIN;
      else process.env.REMOTION_RATTLE_BIN = bin;
    }
  });

  await check('compositions_bridge_parses_and_normalizes', async () => {
    const r = await tsxBridge.compositionsBridge({ entry: entryPath, inputProps: {} });
    assert.strictEqual(r.compositions.length, 2);
    const c = r.compositions[0];
    assert.strictEqual(c.id, 'HelloSpring');
    assert.strictEqual(c.width, 160);
    assert.strictEqual(c.height, 90);
    assert.strictEqual(c.fps, 30);
    assert.strictEqual(c.durationInFrames, 6);
    assert.deepStrictEqual(c.defaultProps, { greeting: 'hello', scale: 1 });
    assert.strictEqual(c.isStill, false);
    assert.strictEqual(c.folder, 'fixtures');
    assert(c.propsSchema && c.propsSchema.type === 'object');
    assert.strictEqual(r.compositions[1].id, 'StillCard');
    assert.strictEqual(r.compositions[1].isStill, true);
    const r2 = await tsxBridge.compositionsBridge({ entry: entryPath, inputProps: { scale: 2 } });
    assert.strictEqual(r2.compositions[0].width, 320);
    await assert.rejects(
      () => tsxBridge.compositionsBridge({ entry: badEntry, inputProps: {} }),
      /mock compositions failure/,
    );
  });

  let bundleDir;
  await check('bundle_tsx_manifest_and_cached_compositions', async () => {
    const before = logLines().length;
    bundleDir = await bundler.bundle({ entryPoint: entryPath, outDir: path.join(tmpDir, 'tsx-bundle') });
    assert(fs.existsSync(path.join(bundleDir, 'manifest.json')));
    const manifest = JSON.parse(fs.readFileSync(path.join(bundleDir, 'manifest.json'), 'utf8'));
    assert.strictEqual(manifest.format, 'rattle-tsx-bundle');
    assert.strictEqual(manifest.version, 1);
    assert.strictEqual(manifest.kind, 'tsx');
    assert.strictEqual(manifest.entryPoint, entryPath);
    assert.strictEqual(
      manifest.entrySha256,
      crypto.createHash('sha256').update(fs.readFileSync(entryPath)).digest('hex'),
    );
    assert.strictEqual(manifest.compositions.length, 2);
    assert.strictEqual(manifest.compositions[0].id, 'HelloSpring');
    assert.strictEqual(manifest.compositions[0].width, 160);
    const afterBundle = logLines().length;
    assert(afterBundle > before, 'bundle must call bridge compositions');
    const lastReq = logLines()[logLines().length - 1];
    assert.strictEqual(lastReq.subcommand, 'compositions');
    assert.strictEqual(lastReq.request.entry, entryPath);

    // Cached read: no extra bridge invocation without inputProps
    const comps = await renderer.getCompositions(bundleDir);
    assert.strictEqual(comps.length, 2);
    assert.strictEqual(comps[0].id, 'HelloSpring');
    assert.strictEqual(comps[0].defaultProps.greeting, 'hello');
    assert.strictEqual(typeof comps[0].isStill, 'boolean');
    assert.strictEqual(logLines().length, afterBundle, 'cached getCompositions must not call bridge');

    // With inputProps: re-evaluates via bridge
    const compsScaled = await renderer.getCompositions({ serveUrl: bundleDir, inputProps: { scale: 2 } });
    assert.strictEqual(compsScaled[0].width, 320);
    const l2 = logLines();
    assert.strictEqual(l2.length, afterBundle + 1);
    assert.deepStrictEqual(l2[l2.length - 1].request.inputProps, { scale: 2 });
    const compsScale3 = await renderer.getCompositions(bundleDir, { inputProps: { scale: 3 } });
    assert.strictEqual(compsScale3[0].width, 480);

    // Direct .tsx input path uses real bridge and returns normalized comps
    const directComps = await renderer.getCompositions(entryPath);
    assert.strictEqual(directComps[0].id, 'HelloSpring');
    assert.strictEqual(directComps[0].width, 160);

    // selectComposition exact id + unknown ids list
    const selected = await renderer.selectComposition({ serveUrl: bundleDir, id: 'StillCard' });
    assert.strictEqual(selected.id, 'StillCard');
    assert.strictEqual(selected.isStill, true);
    const selectedProps = await renderer.selectComposition({
      serveUrl: bundleDir, id: 'HelloSpring', inputProps: { scale: 2 },
    });
    assert.strictEqual(selectedProps.width, 320);
    await assert.rejects(
      () => renderer.selectComposition({ serveUrl: bundleDir, id: 'Missing' }),
      /Could not find composition with id "Missing".*HelloSpring.*StillCard/,
    );

    // bridge failure during bundle rejects clearly
    await assert.rejects(
      () => bundler.bundle({ entryPoint: badEntry, outDir: path.join(tmpDir, 'bad-bundle') }),
      /mock compositions failure/,
    );
  });

  await check('render_media_tsx_progress_result_and_cleanup', async () => {
    const beforeDirs = tempTsxDirs();
    const out = path.join(tmpDir, 'hello.mp4');
    const events = [];
    const res = await renderer.renderMedia({
      serveUrl: bundleDir,
      composition: { id: 'HelloSpring' },
      codec: 'h264',
      outputLocation: out,
      frameRange: [0, 5],
      muted: true,
      crf: 23,
      inputProps: { greeting: 'yo' },
      onProgress: (ev) => events.push({
        renderedFrames: ev.renderedFrames,
        encodedFrames: ev.encodedFrames,
        progress: ev.progress,
        totalFrames: ev.totalFrames,
      }),
    });
    assert.strictEqual(res.outputPath, out);
    assert(fs.existsSync(out) && res.sizeInBytes === fs.statSync(out).size);
    assert.strictEqual(res.frames, 5);
    assert.strictEqual(res.width, 160);
    assert.strictEqual(res.height, 90);
    assert.strictEqual(res.fps, 30);
    assert.strictEqual(res.codec, 'h264');
    assert(/^[0-9a-f]{64}$/.test(res.sha256), `bad sha256: ${res.sha256}`);
    const st = ffprobe(out);
    assert.strictEqual(Number(st.nb_read_frames), 5, JSON.stringify(st));
    assert.strictEqual(st.width, 160);
    assert.strictEqual(st.height, 90);

    assert(events.length >= 3, `expected >=3 progress events, got ${events.length}`);
    const rfs = events.map((e) => e.renderedFrames);
    assert.deepStrictEqual(rfs, [...rfs].sort((a, b) => a - b), JSON.stringify(rfs));
    const last = events[events.length - 1];
    assert.strictEqual(last.renderedFrames, 5);
    assert.strictEqual(last.encodedFrames, 5);
    assert.strictEqual(last.progress, 1);

    const lastLog = logLines()[logLines().length - 1];
    assert.strictEqual(lastLog.subcommand, 'render-media');
    assert.strictEqual(lastLog.request.entry, entryPath);
    assert.strictEqual(lastLog.request.id, 'HelloSpring');
    assert.deepStrictEqual(lastLog.request.inputProps, { greeting: 'yo' });
    assert.strictEqual(lastLog.request.outMp4, out);
    assert.deepStrictEqual(lastLog.request.frameRange, [0, 5]);
    assert.strictEqual(lastLog.request.codec, 'h264');
    assert.strictEqual(lastLog.request.crf, 23);
    assert.strictEqual(lastLog.request.muted, true);
    assert.strictEqual(lastLog.request.concurrency, 1);
    assert(typeof lastLog.request.progressFile === 'string');
    const progressDir = path.dirname(lastLog.request.progressFile);
    assert(!fs.existsSync(progressDir), `temp progress dir leaked: ${progressDir}`);

    const afterDirs = tempTsxDirs();
    const leaked = [...afterDirs].filter((d) => !beforeDirs.has(d));
    assert.deepStrictEqual(leaked, [], `leaked temp dirs: ${leaked}`);

    // direct .tsx input + compositionId path
    const out2 = path.join(tmpDir, 'hello_direct.mp4');
    const res2 = await renderer.renderMedia({
      input: entryPath,
      compositionId: 'HelloSpring',
      outputLocation: out2,
      frameRange: [0, 2],
      muted: true,
    });
    assert.strictEqual(res2.frames, 2);
    assert(fs.existsSync(out2));
    assert.strictEqual(Number(ffprobe(out2).nb_read_frames), 2);

    // unsupported codec fails cleanly before spawning
    const beforeBadCodec = logLines().length;
    await assert.rejects(
      () => renderer.renderMedia({
        serveUrl: bundleDir, compositionId: 'HelloSpring', outputLocation: path.join(tmpDir, 'x.mp4'), codec: 'prores',
      }),
      /supports codecs: h264, vp9/,
    );
    assert.strictEqual(logLines().length, beforeBadCodec);

    // bridge render failure rejects with bridge error
    const failBundle = await bundler.bundle({ entryPoint: failRenderEntry, outDir: path.join(tmpDir, 'fail-bundle') });
    await assert.rejects(
      () => renderer.renderMedia({
        serveUrl: failBundle, compositionId: 'HelloSpring', outputLocation: path.join(tmpDir, 'fail.mp4'),
      }),
      /mock render failure/,
    );
  });

  await check('render_still_tsx_bridge_extracts_png', async () => {
    const afterDirsBefore = tempTsxDirs();
    const out = path.join(tmpDir, 'still_tsx.png');
    const res = await renderer.renderStill({
      input: bundleDir,
      compositionId: 'HelloSpring',
      output: out,
      frame: 2,
    });
    assert.strictEqual(res.output, out);
    assert.strictEqual(res.width, 160);
    assert.strictEqual(res.height, 90);
    const buf = fs.readFileSync(out);
    assert.strictEqual(buf.length, res.bytes);
    assert(buf.slice(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])));
    assert.strictEqual(buf.readUInt32BE(16), 160);
    assert.strictEqual(buf.readUInt32BE(20), 90);
    const lastLog = logLines()[logLines().length - 1];
    assert.strictEqual(lastLog.subcommand, 'render-media');
    assert.deepStrictEqual(lastLog.request.frameRange, [2, 3]);
    const afterDirs = tempTsxDirs();
    const leaked = [...afterDirs].filter((d) => !afterDirsBefore.has(d));
    assert.deepStrictEqual(leaked, [], `leaked temp dirs: ${leaked}`);
  });

  await check('cancel_signal_marker_aborts_and_cleans', async () => {
    const prevSteps = process.env.MOCK_STEPS;
    const prevDelay = process.env.MOCK_DELAY_MS;
    const prevIgnore = process.env.MOCK_IGNORE_CANCEL;
    process.env.MOCK_STEPS = '40';
    process.env.MOCK_DELAY_MS = '100';
    delete process.env.MOCK_IGNORE_CANCEL;
    try {
      const out = path.join(tmpDir, 'cancel.mp4');
      const beforeDirs = tempTsxDirs();
      const controller = new AbortController();
      const t0 = Date.now();
      let events = 0;
      let errCaught = null;
      try {
        await renderer.renderMedia({
          input: entryPath,
          compositionId: 'HelloSpring',
          outputLocation: out,
          muted: true,
          cancelSignal: controller.signal,
          onProgress: (ev) => {
            events++;
            if (ev.renderedFrames >= 1 && !controller.signal.aborted) controller.abort();
          },
        });
      } catch (err) {
        errCaught = err;
      }
      const elapsed = Date.now() - t0;
      assert(errCaught, 'renderMedia must reject on cancel');
      assert(errCaught.name === 'AbortError' || errCaught.code === 'ERR_CANCELLED' || errCaught.cancelled, `unexpected error: ${errCaught}`);
      assert(elapsed < 2500, `cancel took too long (${elapsed}ms) — marker not observed?`);
      assert(events >= 1);
      assert(!fs.existsSync(out), 'cancelled output should be removed');
      const afterDirs = tempTsxDirs();
      const leaked = [...afterDirs].filter((d) => !beforeDirs.has(d));
      assert.deepStrictEqual(leaked, [], `leaked temp dirs after cancel: ${leaked}`);
    } finally {
      if (prevSteps === undefined) delete process.env.MOCK_STEPS; else process.env.MOCK_STEPS = prevSteps;
      if (prevDelay === undefined) delete process.env.MOCK_DELAY_MS; else process.env.MOCK_DELAY_MS = prevDelay;
      if (prevIgnore === undefined) delete process.env.MOCK_IGNORE_CANCEL; else process.env.MOCK_IGNORE_CANCEL = prevIgnore;
    }
  });

  await check('cancel_keeps_previous_movie', async () => {
    const outputLocation = path.join(tmpDir, 'existing.mp4');
    fs.writeFileSync(outputLocation, 'previous');
    const controller = new AbortController();
    await assert.rejects(renderer.renderMedia({
      input: entryPath, compositionId: 'HelloSpring', outputLocation,
      cancelSignal: controller.signal,
      onProgress: () => controller.abort(),
    }), {name: 'AbortError'});
    assert.strictEqual(fs.readFileSync(outputLocation, 'utf8'), 'previous');
  });

  await check('abort_before_start_does_not_spawn', async () => {
    const beforeLogs = logLines().length;
    const controller = new AbortController();
    controller.abort();
    const out = path.join(tmpDir, 'precancel.mp4');
    let errCaught = null;
    try {
      await renderer.renderMedia({
        input: entryPath,
        compositionId: 'HelloSpring',
        outputLocation: out,
        muted: true,
        cancelSignal: controller.signal,
      });
    } catch (err) {
      errCaught = err;
    }
    assert(errCaught && (errCaught.name === 'AbortError' || errCaught.code === 'ERR_CANCELLED'), `unexpected: ${errCaught}`);
    assert.strictEqual(logLines().length, beforeLogs, 'must not spawn bridge when already aborted');
    assert(!fs.existsSync(out));
  });

  await check('cancel_grace_kill_kills_stubborn_bridge', async () => {
    const prevSteps = process.env.MOCK_STEPS;
    const prevDelay = process.env.MOCK_DELAY_MS;
    const prevIgnore = process.env.MOCK_IGNORE_CANCEL;
    process.env.MOCK_STEPS = '200';
    process.env.MOCK_DELAY_MS = '100';
    process.env.MOCK_IGNORE_CANCEL = '1';
    try {
      const out = path.join(tmpDir, 'grace.mp4');
      const beforeDirs = tempTsxDirs();
      const controller = new AbortController();
      const t0 = Date.now();
      let errCaught = null;
      const renderPromise = renderer.renderMedia({
        input: entryPath,
        compositionId: 'HelloSpring',
        outputLocation: out,
        muted: true,
        cancelSignal: controller.signal,
        onProgress: (ev) => {
          if (ev.renderedFrames >= 1 && !controller.signal.aborted) controller.abort();
        },
      });
      try {
        await renderPromise;
      } catch (err) {
        errCaught = err;
      }
      const elapsed = Date.now() - t0;
      assert(errCaught && (errCaught.name === 'AbortError' || errCaught.code === 'ERR_CANCELLED' || errCaught.cancelled), `unexpected: ${errCaught}`);
      assert(elapsed >= 1800 && elapsed < 5000, `expected grace kill around 2s, took ${elapsed}ms`);
      const lastLog = logLines().filter((l) => l.subcommand === 'render-media').pop();
      assert(lastLog && lastLog.pid, 'mock log missing pid');
      let alive = true;
      try { process.kill(lastLog.pid, 0); } catch (e) { alive = false; }
      assert.strictEqual(alive, false, `stubborn bridge pid ${lastLog.pid} still alive after SIGKILL`);
      assert(!fs.existsSync(out));
      const afterDirs = tempTsxDirs();
      const leaked = [...afterDirs].filter((d) => !beforeDirs.has(d));
      assert.deepStrictEqual(leaked, [], `leaked temp dirs after kill: ${leaked}`);
    } finally {
      if (prevSteps === undefined) delete process.env.MOCK_STEPS; else process.env.MOCK_STEPS = prevSteps;
      if (prevDelay === undefined) delete process.env.MOCK_DELAY_MS; else process.env.MOCK_DELAY_MS = prevDelay;
      if (prevIgnore === undefined) delete process.env.MOCK_IGNORE_CANCEL; else process.env.MOCK_IGNORE_CANCEL = prevIgnore;
    }
  });

  // Clean up temp dirs created by direct .tsx calls (default bundle dirs + test tmpdir)
  try {
    const bundlesRoot = path.join(os.tmpdir(), 'remotion-rattle-bundles');
    for (const p of [entryPath, failRenderEntry]) {
      const h = crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex').slice(0, 12);
      const stem = path.basename(p, path.extname(p));
      fs.rmSync(path.join(bundlesRoot, `${stem}-${h}`), { recursive: true, force: true });
    }
    fs.rmSync(tmpDir, { recursive: true, force: true });
  } catch (e) { /* ignore cleanup errors */ }
  console.log(`\nTSX bridge mock tests: ${passed}/${passed} passed`);
}

main().catch((err) => {
  console.log(`\nTSX bridge mock tests: ${passed} passed, FAILED: ${err && err.message ? err.message : err}`);
  process.exit(1);
});
