// Master P2 gate: TSX compositions compiled & rendered end-to-end via @remotion-rattle/renderer
// (bundle -> getCompositions -> selectComposition -> renderMedia) with zero manual .rscene edits.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';

const REPO = '/home/antigravity/remotion-rattle';
const TEST_TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'tsx_renderer_gate_'));
// Provide node_modules/@remotion-rattle symlinks in TEST_TMP so package-name require works
fs.mkdirSync(path.join(TEST_TMP, 'node_modules', '@remotion-rattle'), { recursive: true });
fs.symlinkSync(path.join(REPO, 'packages/renderer'), path.join(TEST_TMP, 'node_modules', '@remotion-rattle', 'renderer'), 'dir');
fs.symlinkSync(path.join(REPO, 'packages/bundler'), path.join(TEST_TMP, 'node_modules', '@remotion-rattle', 'bundler'), 'dir');
fs.writeFileSync(path.join(TEST_TMP, 'package.json'), JSON.stringify({ name: 'tsx-gate-runner', private: true }));

const require = createRequire(path.join(TEST_TMP, 'package.json'));
const renderer = require('@remotion-rattle/renderer');
const bundler = require('@remotion-rattle/bundler');

function ffprobeInfo(file) {
  const out = execFileSync('ffprobe', [
    '-v', 'error', '-select_streams', 'v:0', '-count_frames',
    '-show_entries', 'stream=width,height,nb_read_frames,codec_name', '-of', 'json', file,
  ], { stdio: ['ignore', 'pipe', 'pipe'], timeout: 60000 }).toString();
  const s = JSON.parse(out).streams[0];
  return { width: s.width, height: s.height, frames: Number(s.nb_read_frames), codec: s.codec_name };
}

const results = [];
function record(name, ok, detail) {
  results.push({ name, ok: !!ok, detail });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}: ${JSON.stringify(detail).slice(0, 300)}`);
}

const rootEntry = path.join(REPO, 'tools/tsx_compiler/fixtures/Root.tsx');

try {
  const tBundle = Date.now();
  const bundleDir = await bundler.bundle({ entryPoint: rootEntry, outDir: path.join(TEST_TMP, 'bundle_root') });
  record('bundler.bundle(.tsx) via Tier A bridge', fs.existsSync(path.join(bundleDir, 'manifest.json')), { bundleDir, ms: Date.now() - tBundle });

  const comps = await renderer.getCompositions({ serveUrl: bundleDir });
  record('renderer.getCompositions on TSX bundle finds 20 compositions', Array.isArray(comps) && comps.length === 20, { count: comps.length, ids: comps.slice(0, 4).map(c => c.id) });

  let renderedOk = 0;
  const frameRange = [0, 4];
  for (const c of comps) {
    const outMp4 = path.join(TEST_TMP, `render_${c.id}.mp4`);
    let progressCalls = 0;
    let maxProgress = 0;
    const sel = await renderer.selectComposition({ serveUrl: bundleDir, id: c.id, inputProps: {} });
    try {
      const r = await renderer.renderMedia({
        composition: sel,
        serveUrl: bundleDir,
        outputLocation: outMp4,
        codec: 'h264',
        muted: true,
        frameRange,
        onProgress: (p) => { progressCalls++; const pr = p.progress ?? (p.renderedFrames / 4); if (pr > maxProgress) maxProgress = pr; },
      });
      const info = ffprobeInfo(outMp4);
      const sizeOk = fs.statSync(outMp4).size > 200;
      const ok = sizeOk && info.width === c.width && info.height === c.height && info.frames === 4;
      if (ok) renderedOk++;
      record(`renderMedia TSX ${c.id} -> ffprobe exact dims & 4 frames`, ok, { codec: info.codec, w: info.width, h: info.height, frames: info.frames, progressCalls, size: fs.statSync(outMp4).size });
    } catch (e) {
      record(`renderMedia TSX ${c.id} -> ffprobe exact dims & 4 frames`, false, { error: String(e.message || e).slice(0, 300) });
    }
  }

  // inputProps reactivity via renderer (InputPropsBadge accent override)
  try {
    const badgeOutDefault = path.join(TEST_TMP, 'badge_def.mp4');
    const badgeOutCustom = path.join(TEST_TMP, 'badge_cust.mp4');
    const selB = await renderer.selectComposition({ serveUrl: bundleDir, id: 'InputPropsBadge', inputProps: {} });
    await renderer.renderMedia({ composition: selB, serveUrl: bundleDir, outputLocation: badgeOutDefault, codec: 'h264', muted: true, frameRange: [0, 2], inputProps: {} });
    await renderer.renderMedia({ composition: selB, serveUrl: bundleDir, outputLocation: badgeOutCustom, codec: 'h264', muted: true, frameRange: [0, 2], inputProps: { title: 'RENDERER PROPS', accent: '#00ff88' } });
    const dSha = execFileSync('sha256sum', [badgeOutDefault]).toString().split(' ')[0];
    const cSha = execFileSync('sha256sum', [badgeOutCustom]).toString().split(' ')[0];
    record('renderMedia inputProps override changes output pixels (InputPropsBadge)', dSha !== cSha, { dSha: dSha.slice(0, 16), cSha: cSha.slice(0, 16) });
  } catch (e) {
    record('renderMedia inputProps override changes output pixels', false, { error: String(e).slice(0, 200) });
  }

  // Extra P2 blueprint list compositions if present (TransitionSeries, interpolateColors, fitText, Zod, calculateMetadata, Still)
  const extraEntry = path.join(REPO, 'tools/tsx_compiler/fixtures_p2_extra/RootExtra.tsx');
  if (fs.existsSync(extraEntry)) {
    const extraBundle = await bundler.bundle({ entryPoint: extraEntry, outDir: path.join(TEST_TMP, 'bundle_extra') });
    const extraComps = await renderer.getCompositions({ serveUrl: extraBundle });
    record('getCompositions on RootExtra lists >=8 extended P2 compositions', extraComps.length >= 8, { count: extraComps.length, ids: extraComps.map(c => c.id) });
    for (const c of extraComps) {
      const outMp4 = path.join(TEST_TMP, `extra_${c.id}.mp4`);
      try {
        const sel = await renderer.selectComposition({ serveUrl: extraBundle, id: c.id, inputProps: {} });
        if (c.isStill) {
          const outPng = path.join(TEST_TMP, `still_${c.id}.png`);
          await renderer.renderStill({ composition: sel, serveUrl: extraBundle, output: outPng, frame: 0, inputProps: {} });
          const sinfo = ffprobeInfo(outPng);
          record(`renderStill Extra TSX <Still> ${c.id} renders exact PNG`, sinfo.width === c.width && sinfo.height === c.height, { w: sinfo.width, h: sinfo.height, isStill: true });
        } else {
          await renderer.renderMedia({ composition: sel, serveUrl: extraBundle, outputLocation: outMp4, codec: 'h264', muted: true, frameRange: [0, 3], inputProps: {} });
          const info = ffprobeInfo(outMp4);
          record(`renderMedia Extra TSX ${c.id} renders 3 frames`, info.frames === 3 && info.width === c.width, { w: info.width, h: info.height, frames: info.frames, propsSchema: !!c.propsSchema, isStill: !!c.isStill });
        }
      } catch (e) {
        record(`renderMedia Extra TSX ${c.id} renders 3 frames`, false, { error: String(e.message || e).slice(0, 250) });
      }
    }
    // Zod invalid props rejection via renderer
    const zodComp = extraComps.find(c => c.propsSchema || /Zod/i.test(c.id));
    if (zodComp) {
      let rejected = false;
      try {
        const outBad = path.join(TEST_TMP, 'zod_bad.mp4');
        const selZ = await renderer.selectComposition({ serveUrl: extraBundle, id: zodComp.id, inputProps: {} });
        await renderer.renderMedia({ composition: selZ, serveUrl: extraBundle, outputLocation: outBad, codec: 'h264', muted: true, frameRange: [0, 2], inputProps: { count: 999999 } });
      } catch (e) {
        rejected = true;
      }
      record('renderMedia rejects Zod-invalid inputProps (count: 999999)', rejected, { zodComp: zodComp.id });
    }
    // calculateMetadata via getCompositions inputProps
    const cmComp = extraComps.find(c => /CalculateMetadata/i.test(c.id));
    if (cmComp) {
      const withProps = await renderer.getCompositions({ serveUrl: extraBundle, inputProps: { seconds: 4, wide: true } });
      const found = withProps.find(c => c.id === cmComp.id);
      record('getCompositions inputProps re-evaluates calculateMetadata dynamically', found && found.durationInFrames === 120 && found.width === 960, found ? { durationInFrames: found.durationInFrames, width: found.width } : null);
    }
  } else {
    record('RootExtra.tsx exists', false, { reason: 'not present' });
  }

  // AbortSignal cancellation via @remotion-rattle/renderer on TSX
  try {
    const ac = new AbortController();
    const outCancel = path.join(TEST_TMP, 'should_not_complete.mp4');
    const selS = await renderer.selectComposition({ serveUrl: bundleDir, id: 'CountUp', inputProps: {} });
    setTimeout(() => ac.abort(), 250);
    let aborted = false;
    try {
      await renderer.renderMedia({ composition: selS, serveUrl: bundleDir, outputLocation: outCancel, codec: 'h264', muted: true, frameRange: [0, 60], inputProps: {}, cancelSignal: ac.signal });
    } catch (e) {
      aborted = true;
    }
    await new Promise(r => setTimeout(r, 500));
    record('renderMedia AbortSignal cancels TSX render (rejects cleanly)', aborted, { rejected: aborted });
  } catch (e) {
    record('renderMedia AbortSignal cancels TSX render', false, { error: String(e).slice(0, 200) });
  }

  // Summary
  const passed = results.filter(r => r.ok).length;
  const report = { total: results.length, passed, allOk: passed === results.length, results };
  fs.writeFileSync('/tmp/p2_tsx_renderer_gate_report.json', JSON.stringify(report, null, 2));
  console.log(`=== TSX VIA @remotion-rattle/renderer GATE: ${passed}/${results.length} passed -> /tmp/p2_tsx_renderer_gate_report.json ===`);
  fs.rmSync(TEST_TMP, { recursive: true, force: true });
  process.exit(report.allOk ? 0 : 1);
} catch (e) {
  console.error('GATE FATAL ERROR:', e && e.stack ? e.stack : e);
  fs.rmSync(TEST_TMP, { recursive: true, force: true });
  process.exit(1);
}
