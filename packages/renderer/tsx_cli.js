#!/usr/bin/env node
'use strict';
/**
 * CLI helper used by `packages/cli/bin/remotion-rattle` for `.tsx` inputs.
 * Delegates to the Tier A TSX bridge via packages/renderer/tsx_bridge.js and
 * the @remotion-rattle/renderer API.
 *
 *   node tsx_cli.js compositions <entry.tsx> [--props JSON]
 *   node tsx_cli.js render <entry.tsx> <out.mp4> [--comp ID] [--frames S-E]
 *        [--engine rattle|skia-preview] [--codec CODEC] [--crf N] [--muted] [--props JSON] [--gl VAL]
 *   node tsx_cli.js still <entry.tsx> <out.png> [--comp ID] [--frame N]
 *        [--image-format png|jpeg|webp] [--scale F] [--props JSON] [--gl VAL]
 */

const fs = require('fs');
const path = require('path');
const tsxBridge = require('./tsx_bridge.js');
const renderer = require('./index.js');

function parseFlags(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--muted') {
      out.muted = true;
    } else if (a === '--engine') {
      out.engine = argv[++i];
      if (!out.engine) throw new Error('--engine requires a value');
    } else if (a === '--comp' || a === '--composition') {
      out.comp = argv[++i];
    } else if (a === '--frames') {
      const m = /^(\d+)-(\d+)$/.exec(String(argv[++i] || '').trim());
      if (!m) throw new Error(`invalid --frames (expected START-END): ${argv[i]}`);
      out.frames = [Number(m[1]), Number(m[2])];
    } else if (a === '--codec') {
      out.codec = argv[++i];
    } else if (a === '--crf') {
      out.crf = Number(argv[++i]);
    } else if (a === '--props') {
      const raw = argv[++i];
      try {
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('must be a JSON object');
        out.props = parsed;
      } catch (err) {
        throw new Error(`--props is not valid JSON object: ${err.message}`);
      }
    } else if (a === '--gl') {
      out.gl = argv[++i];
    } else if (a === '--frame') {
      out.frame = Number(argv[++i]);
    } else if (a === '--image-format') {
      out.imageFormat = argv[++i];
    } else if (a === '--scale') {
      out.scale = Number(argv[++i]);
    } else if (a === '--concurrency') {
      out.concurrency = Number(argv[++i]);
    } else if (a === '--quality') {
      out.quality = Number(argv[++i]);
    } else if (a === '--pixel-format') {
      out.pixelFormat = argv[++i];
    } else {
      throw new Error(`unknown option: ${a}`);
    }
  }
  return out;
}

function fail(err, code = 2) {
  const message = err && err.message ? err.message : String(err);
  const payload = { ok: false, error: { code: (err && err.code) || 'ERR_TSX', message } };
  process.stderr.write(`${message}\n`);
  process.stderr.write(`${JSON.stringify(payload)}\n`);
  process.exit(code);
}

async function main() {
  const args = process.argv.slice(2);
  const sub = args[0];
  if (!sub) {
    process.stderr.write('usage: tsx_cli.js <compositions|render|still> ...\n');
    process.exit(2);
  }
  if (sub === 'compositions') {
    const entry = args[1];
    if (!entry) throw new Error('compositions requires <entry.tsx>');
    const flags = parseFlags(args.slice(2));
    const bridged = await tsxBridge.compositionsBridge({ entry, inputProps: flags.props || {} });
    process.stdout.write(JSON.stringify(bridged.compositions) + '\n');
    return;
  }
  if (sub === 'render') {
    const entry = args[1];
    const out = args[2];
    if (!entry || !out) throw new Error('render requires <entry.tsx> <out.mp4>');
    const flags = parseFlags(args.slice(3));
    let lastPrinted = -1;
    const res = await renderer.renderMedia({
      input: entry,
      outputLocation: out,
      compositionId: flags.comp,
      frameRange: flags.frames,
      engine: flags.engine,
      codec: flags.codec,
      pixelFormat: flags.pixelFormat,
      scale: flags.scale,
      crf: flags.crf,
      muted: flags.muted === true,
      inputProps: flags.props || {},
      concurrency: flags.concurrency ?? 1,
      gl: flags.gl,
      onProgress: (ev) => {
        const rf = Number(ev.renderedFrames);
        const total = Number(ev.totalFrames) || (flags.frames ? flags.frames[1] - flags.frames[0] : 0);
        if (total > 0 && rf !== lastPrinted) {
          lastPrinted = rf;
          process.stdout.write(`rendered ${rf}/${total} frames\n`);
        }
      },
    });
    const glPart = res.gl ? `, gl=${res.gl}` : '';
    const details = res.engine ? `, engine=${res.engine}, ${res.width}x${res.height}, ${res.pixelFormat}` : '';
    process.stdout.write(`Rendered ${res.frames} frames to ${res.outputPath} (${res.sizeInBytes} bytes, codec=${res.codec}${details}${glPart})\n`);
    for (const warning of res.warnings || []) console.warn(warning);
    if (res.artifactsDir) process.stdout.write(`Saved ${res.artifacts.length} artifacts in ${res.artifactsDir}\n`);
    return;
  }
  if (sub === 'still') {
    const entry = args[1];
    const out = args[2];
    if (!entry || !out) throw new Error('still requires <entry.tsx> <out.png>');
    const flags = parseFlags(args.slice(3));
    const res = await renderer.renderStill({
      input: entry,
      output: out,
      frame: flags.frame !== undefined ? flags.frame : 0,
      compositionId: flags.comp,
      engine: flags.engine,
      imageFormat: flags.imageFormat,
      scale: flags.scale,
      inputProps: flags.props || {},
      crf: flags.crf,
      quality: flags.quality,
      gl: flags.gl,
    });
    const glPart = res.gl ? `, gl=${res.gl}` : '';
    const details = res.engine ? `, engine=${res.engine}, ${res.imageFormat}` : '';
    process.stdout.write(`Wrote ${res.output} (${res.width}x${res.height}, ${res.bytes} bytes${details}${glPart})\n`);
    for (const warning of res.warnings || []) console.warn(warning);
    if (res.artifactsDir) process.stdout.write(`Saved ${res.artifacts.length} artifacts in ${res.artifactsDir}\n`);
    return;
  }
  throw new Error(`unknown subcommand: ${sub}`);
}

main().catch((err) => {
  fail(err, err && err.name === 'AbortError' ? 130 : 2);
});
