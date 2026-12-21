#!/usr/bin/env node
// CLI for the Tier A TSX -> native Rattle compiler.
//
//   node tools/tsx_compiler/cli.mjs compositions <entry.tsx> [--props '{}'] [--json]
//   node tools/tsx_compiler/cli.mjs validate <entry.tsx> [--json]
//   node tools/tsx_compiler/cli.mjs still <entry.tsx> --comp <id> --out still.png [--frame N] [--props '{}']
//   node tools/tsx_compiler/cli.mjs render <entry.tsx> --comp <id> --out out.mp4 [--props '{}']
//        [--frames 0-60] [--codec h264|vp9] [--concurrency N]
//   node tools/tsx_compiler/cli.mjs ir <entry.tsx> --comp <id> [--frame N] [--props '{}'] [--rscene]
//
// Tier A uses zero headless-browser code: TypeScript transpile -> React shim -> Yoga Flexbox
// -> .rscene DSL -> native build/remotion-rattle ELF -> raw RGB24 -> PNG/MP4.

import fs from 'node:fs';
import path from 'node:path';
import { createSession } from './src/compiler.mjs';
import { renderStill, renderVideo, probePng } from './src/render.mjs';
import { mathSource } from './src/remotion_math.mjs';

function parseArgs(argv) {
  const positional = [];
  const flags = {};
  const takesValue = new Set([
    'props', 'comp', 'out', 'frame', 'frames', 'codec', 'concurrency',
    'scale', 'quality', 'pixel-format',
    'rattle-bin', 'asset-root', 'public-dir', 'scene-out', 'cache-dir', 'fps', 'width', 'height', 'crf', 'progress-file', 'cancel-file', 'delay-timeout',
    'font-sans', 'font-sans-bold', 'font-mono', 'font-mono-bold',
  ]);
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const eq = a.indexOf('=');
      if (eq >= 0) {
        flags[a.slice(2, eq)] = a.slice(eq + 1);
      } else {
        const key = a.slice(2);
        if (takesValue.has(key) && i + 1 < argv.length) {
          flags[key] = argv[i + 1];
          i++;
        } else {
          flags[key] = true;
        }
      }
    } else {
      positional.push(a);
    }
  }
  return { positional, flags };
}

function parseJsonFlag(flags, name, fallback = {}) {
  if (!flags[name]) return fallback;
  try {
    const v = JSON.parse(flags[name]);
    if (v === null || typeof v !== 'object' || Array.isArray(v)) throw new Error('must be a JSON object');
    return v;
  } catch (e) {
    throw new Error(`--${name} must be valid JSON object: ${e.message}`);
  }
}

function parseFrameRange(str, comp) {
  if (!str) return { start: 0, end: comp.durationInFrames };
  if (/^\d+$/.test(String(str))) {
    const f = parseInt(str, 10);
    return { start: f, end: Math.min(comp.durationInFrames, f + 1) };
  }
  const m = String(str).match(/^(\d+)-(\d+)$/);
  if (!m) throw new Error(`--frames must be N or A-B (end exclusive), got '${str}'`);
  return { start: parseInt(m[1], 10), end: parseInt(m[2], 10) };
}

function makeSession(flags, entry, defaults = {}) {
  const fonts = {...defaults.fonts};
  if (flags['font-sans']) fonts.sans = flags['font-sans'];
  if (flags['font-sans-bold']) fonts.sansBold = flags['font-sans-bold'];
  if (flags['font-mono']) fonts.mono = flags['font-mono'];
  if (flags['font-mono-bold']) fonts.monoBold = flags['font-mono-bold'];
  return createSession(entry, {
    ...defaults,
    cacheDir: flags['cache-dir'] || undefined,
    publicDir: flags['public-dir'] || undefined,
    ttf: !flags['no-ttf'],
    fonts: Object.keys(fonts).length ? fonts : undefined,
    cwd: process.cwd(),
  });
}

function printCompositions(compositions, props, asJson) {
  const rows = compositions.map((c) => ({
    id: c.id,
    folder: c.folder || null,
    width: c.width,
    height: c.height,
    fps: c.fps,
    durationInFrames: c.durationInFrames,
    defaultProps: c.defaultProps || {},
    isStill: !!c.isStill,
    propsSchema: c.propsSchema || null,
  }));
  if (asJson) {
    console.log(JSON.stringify({ engine: 'tier-a', math: mathSource, inputProps: props, compositions: rows }, null, 2));
    return;
  }
  console.log(`Tier A — ${rows.length} composition(s) (math: ${mathSource})`);
  const idW = Math.max(4, ...rows.map((r) => r.id.length));
  console.log(`${'ID'.padEnd(idW)}  ${'SIZE'.padEnd(11)}  FPS  FRAMES  FOLDER`);
  for (const r of rows) {
    console.log(
      `${r.id.padEnd(idW)}  ${`${r.width}x${r.height}`.padEnd(11)}  ${String(r.fps).padEnd(3)}  ${String(r.durationInFrames).padEnd(6)}  ${r.folder || '-'}${r.isStill ? '  (STILL)' : ''}${r.propsSchema ? '  (schema)' : ''}`,
    );
  }
}

async function main() {
  const argv = process.argv.slice(2);
  if (argv.length === 0 || argv[0] === '--help' || argv[0] === '-h') {
    console.log(
      [
        'remotion-rattle Tier A TSX compiler (zero browser runtime)',
        '',
        'Usage:',
        '  cli.mjs compositions <entry.tsx> [--props JSON] [--json]',
        '  cli.mjs validate <entry.tsx> [--json]',
        '  cli.mjs markers <entry.tsx> --comp <id> [--props JSON]',
        '  cli.mjs preview <entry.tsx> --comp <id> --out <image.png|.jpg|.webp or video.mp4|.webm|.mov> [--frame N | --frames A-B] [--scale N] [--muted] [--props JSON]',
        '    Video: --codec h264|h265|av1|vp8|vp9|prores [--crf N] [--pixel-format FORMAT]. JPEG/WebP: --quality 0..100',
        '  cli.mjs still <entry.tsx> --comp <id> --out <file.png> [--frame N] [--props JSON] [--scene-out file.rscene]',
        '  cli.mjs render <entry.tsx> --comp <id> --out <file.mp4> [--frames A-B] [--codec h264|vp9] [--concurrency N] [--props JSON]',
        '  cli.mjs ir <entry.tsx> --comp <id> [--frame N] [--props JSON] [--rscene]',
        '',
        'Flags: --rattle-bin <path>  --asset-root <dir>  --cache-dir <dir>  --crf N  --muted  --progress-file <ndjson>  --cancel-file <path>',
      ].join('\n'),
    );
    return 0;
  }
  const cmd = argv[0];
  const { positional, flags } = parseArgs(argv.slice(1));
  const entry = positional[0];
  if (!entry) throw new Error('Missing <entry.tsx> argument');
  if (!fs.existsSync(entry)) throw new Error(`Entry file not found: ${entry}`);

  if (cmd === 'compositions') {
    const props = parseJsonFlag(flags, 'props');
    const session = makeSession(flags, entry);
    const resolved = await session.resolveCompositions(props);
    printCompositions(resolved, props, !!flags.json);
    if (session.warnings.length && flags.verbose) console.error('warnings:\n  ' + session.warnings.join('\n  '));
    return 0;
  }

  if (cmd === 'validate') {
    const props = parseJsonFlag(flags, 'props');
    const session = makeSession(flags, entry);
    const resolvedComps = await session.resolveCompositions(props);
    const rows = resolvedComps.map((c) => ({
      id: c.id, folder: c.folder || null, width: c.width, height: c.height, fps: c.fps, durationInFrames: c.durationInFrames,
      isStill: !!c.isStill, propsSchema: c.propsSchema || null,
    }));
    const warnings = [...new Set([...session.warnings, ...(session.assets ? session.assets.warnings : [])])];
    if (flags.json) {
      console.log(JSON.stringify({ ok: true, engine: 'tier-a', math: mathSource, entry, compositions: rows, warnings, diagnostics: session.diagnostics }, null, 2));
    } else {
      console.log(`OK ${entry}`);
      console.log(`  engine: tier-a (TypeScript transpile + React hooks runtime + Yoga Flexbox -> Rattle native DSL)`);
      console.log(`  remotion math: ${mathSource}`);
      console.log(`  compositions: ${rows.length}`);
      for (const r of rows) {
        console.log(`    - ${r.id} ${r.width}x${r.height} @${r.fps}fps, ${r.durationInFrames} frames${r.folder ? ` [folder: ${r.folder}]` : ''}${r.isStill ? ' [still]' : ''}${r.propsSchema ? ' [schema]' : ''}`);
      }
      if (session.diagnostics.length) {
        console.log(`  diagnostics: ${session.diagnostics.length}`);
        for (const d of session.diagnostics) console.log(`    ${d.file}:${d.line}:${d.column} ${d.severity}: ${d.message}`);
      }
      if (warnings.length) {
        console.log(`  warnings: ${warnings.length}`);
        for (const w of warnings) console.log(`    ! ${w}`);
      }
    }
    return 0;
  }

  if (cmd === 'markers') {
    if (!flags.comp) throw new Error('--comp <id> is required');
    const session = makeSession(flags, entry);
    const markers = await session.collectMarkers(flags.comp, parseJsonFlag(flags, 'props'));
    console.log(JSON.stringify(markers, null, 2));
    return 0;
  }

  if (cmd === 'ir') {
    if (!flags.comp) throw new Error('--comp <id> is required');
    const props = parseJsonFlag(flags, 'props');
    const session = makeSession(flags, entry);
    const comp = await session.getResolvedComposition(flags.comp, props);
    const frame = flags.frame !== undefined ? parseInt(flags.frame, 10) : 0;
    const ir = await session.renderSceneIRAsync(frame, comp, props);
    if (flags.rscene) process.stdout.write(session.irToRscene(ir));
    else console.log(JSON.stringify(ir, null, 2));
    return 0;
  }

  if (cmd === 'preview') {
    if (typeof flags.comp!=='string' || typeof flags.out!=='string') {
      throw new Error('Preview requires --comp <id> and --out <image or movie>');
    }
    const {default:formats} = await import('../../packages/renderer/preview_formats.js');
    const still = !!formats.imageType(flags.out);
    for (const flag of ['codec','crf','scale','pixel-format','quality']) {
      if (flags[flag]===true) throw new Error('--'+flag+' requires a value');
    }
    if ((still && flags.frames!==undefined) || (!still && flags.frame!==undefined)) {
      throw new Error('Use --frame for an image or --frames for video');
    }
    if (still && flags.frame!==undefined && !/^\d+$/.test(String(flags.frame))) {
      throw new Error('--frame must be a non-negative integer');
    }
    const {renderPreview,previewDefaults} = await import('./preview/render.mjs');
    const props = parseJsonFlag(flags, 'props');
    const session = makeSession(flags,entry,previewDefaults());
    const comp = await session.getResolvedComposition(flags.comp,props);
    const frame = Number(flags.frame ?? 0);
    const range = still ? {start:frame,end:frame+1} : parseFrameRange(flags.frames,comp);
    const report = await renderPreview({session,comp,props,out:flags.out,...range,muted:!!flags.muted,
      codec:flags.codec,crf:flags.crf,scale:flags.scale,pixelFormat:flags['pixel-format'],quality:flags.quality,
      delayRenderTimeoutMs: flags['delay-timeout']!==undefined ? Number(flags['delay-timeout']) : undefined});
    console.log(JSON.stringify(report));
    return 0;
  }

  if (cmd === 'still') {
    if (!flags.comp) throw new Error('--comp <id> is required');
    if (!flags.out) throw new Error('--out <file.png> is required');
    const props = parseJsonFlag(flags, 'props');
    const session = makeSession(flags, entry);
    const comp = await session.getResolvedComposition(flags.comp, props);
    const frame = flags.frame !== undefined ? parseInt(flags.frame, 10) : 0;
    const res = await renderStill({
      session, comp, frame, outPng: flags.out, props,
      bin: flags['rattle-bin'], assetRoot: flags['asset-root'], sceneOut: flags['scene-out'],
      delayRenderTimeoutMs: flags['delay-timeout'] !== undefined ? Number(flags['delay-timeout']) : undefined,
    });
    const png = probePng(flags.out);
    console.log(JSON.stringify({
      ok: true,
      engine: 'tier-a',
      comp: comp.id,
      frame,
      isStill: !!comp.isStill,
      out: flags.out,
      width: png.width,
      height: png.height,
      png_bytes: png.bytes,
      raw_sha256: res.rawSha256,
      png_sha256: res.pngSha256,
      barrierWaitMs: res.barrierWaitMs || 0,
      attempts: res.attempts || 1,
      stderr: res.stderr || '',
      ...(res.artifacts ? {artifactsDir:res.artifactsDir,artifacts:res.artifacts} : {}),
      warnings: res.warnings,
    }));
    return 0;
  }

  if (cmd === 'render') {
    if (!flags.comp) throw new Error('--comp <id> is required');
    if (!flags.out) throw new Error('--out <file> is required');
    const props = parseJsonFlag(flags, 'props');
    const session = makeSession(flags, entry);
    const comp = await session.getResolvedComposition(flags.comp, props);
    const range = parseFrameRange(flags.frames, comp);
    const codec = flags.codec || (/\.webm$/i.test(flags.out) ? 'vp9' : 'h264');
    if (!['h264', 'vp9'].includes(codec)) throw new Error(`--codec must be h264 or vp9, got '${codec}'`);
    const concurrency = flags.concurrency ? parseInt(flags.concurrency, 10) : 1;
    const res = await renderVideo({
      session, comp, out: flags.out, props, frames: range, codec, concurrency,
      crf: flags.crf !== undefined ? Number(flags.crf) : undefined,
      muted: !!flags.muted,
      progressFile: flags['progress-file'] || null,
      cancelFile: flags['cancel-file'] || null,
      bin: flags['rattle-bin'], assetRoot: flags['asset-root'], sceneOut: flags['scene-out'],
      delayRenderTimeoutMs: flags['delay-timeout'] !== undefined ? Number(flags['delay-timeout']) : undefined,
    });
    const {probe} = res;
    console.log(JSON.stringify({
      ok: true,
      engine: 'tier-a',
      comp: comp.id,
      out: flags.out,
      width: probe.width,
      height: probe.height,
      fps: comp.fps,
      frames: probe.nbFrames,
      expected_frames: range.end - range.start,
      codec: probe.codec,
      size: probe.size,
      audio: res.audio,
      ...(res.artifacts ? {artifactsDir:res.artifactsDir,artifacts:res.artifacts} : {}),
      concurrency: res.concurrency,
      barrierWaitMs: res.barrierWaitMs || 0,
      warnings: res.warnings,
    }));
    return 0;
  }

  throw new Error(`Unknown command '${cmd}'. Try --help.`);
}

main().then(
  (code) => process.stdout.write('', () => process.exit(code || 0)),
  (err) => {
    console.error(`error: ${err.message}`);
    if (err.diagnostics && err.diagnostics.length) {
      for (const d of err.diagnostics) console.error(`  ${d.file}:${d.line}:${d.column} ${d.severity}: ${d.message}`);
    }
    if (err.issues && err.issues.length) {
      for (const iss of err.issues) {
        const where = Array.isArray(iss.path) && iss.path.length ? iss.path.join('.') : '(root)';
        console.error(`  zod ${where}: ${iss.message}`);
      }
    }
    if (process.env.RATTLE_DEBUG && err.stack) console.error(err.stack);
    process.exit(1);
  },
);
