#!/usr/bin/env node
// Subprocess JSON bridge for @remotion-rattle/renderer (SDK).
//
// Protocol: invoked as `node tools/tsx_compiler/src/sdk_bridge_cli.mjs <subcommand>`.
// Reads ONE JSON object from stdin; writes ONE JSON object to stdout (nothing
// else on stdout — warnings/logs go to stderr). Always emits parseable JSON,
// even on errors (with a non-zero exit code).
//
// Subcommands:
//   compositions
//     stdin:  { entry, inputProps? }
//     stdout: { ok:true, compositions:[{id,width,height,fps,durationInFrames,defaultProps,
//               propsSchema,folder,isStill}], entry, sha256 }
//             sha256 = sha256 of the resolved composition descriptor JSON
//             (sourceSha256 = sha256 of the entry file itself is also included).
//   render-media
//     stdin:  { entry, id, inputProps?, outMp4, frameRange:[start,end]|null,
//               codec?:"h264"|"vp9", crf?:number|null, muted?:boolean,
//               concurrency?:number, progressFile?:string|null }
//     stdout: { ok:true, outMp4, width, height, fps, frames, sha256 }
//     progressFile (optional): NDJSON lines {"renderedFrames", "totalFrames"}
//       written as frames complete, final line {"renderedFrames":N,
//       "totalFrames":N,"done":true}. If "${progressFile}.cancel" appears on
//       disk during render, the render is aborted, partial output removed, and
//       stdout is { ok:false, cancelled:true, error:"render cancelled" } (exit 1).

import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { createSession } from './compiler.mjs';
import { renderVideo, probeVideo } from './render.mjs';

// Keep stdout pure JSON: route any stray console.log to stderr.
const rawStdoutWrite = process.stdout.write.bind(process.stdout);
console.log = (...args) => console.error(...args);

let emitted = false;
function emit(obj, code = 0) {
  if (emitted) return;
  emitted = true;
  rawStdoutWrite(JSON.stringify(obj) + '\n');
  process.exit(code);
}

function sha256(buf) {
  return crypto.createHash('sha256').update(buf).digest('hex');
}

function readStdinJson() {
  const raw = fs.readFileSync(0, 'utf8');
  if (!raw || !raw.trim()) return {};
  const parsed = JSON.parse(raw);
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('stdin JSON must be an object');
  }
  return parsed;
}

function errorPayload(err) {
  if (err && err.code === 'ERR_CANCELLED') {
    return { ok: false, cancelled: true, error: 'render cancelled' };
  }
  const payload = { ok: false, error: err && err.message ? String(err.message) : String(err) };
  if (err && err.code) payload.code = String(err.code);
  if (err && Array.isArray(err.issues)) {
    payload.issues = err.issues.map((i) => ({ path: i.path || [], message: i.message || String(i), code: i.code }));
  }
  return payload;
}

async function cmdCompositions(input) {
  const { entry, inputProps } = input;
  if (!entry || typeof entry !== 'string') {
    return emit({ ok: false, error: 'entry (absolute path string) is required' }, 1);
  }
  const absEntry = path.resolve(entry);
  if (!fs.existsSync(absEntry)) {
    return emit({ ok: false, error: `entry not found: ${absEntry}` }, 1);
  }
  const session = createSession(absEntry, { cwd: process.cwd() });
  const resolved = await session.resolveCompositions(inputProps || {});
  const compositions = resolved.map((c) => ({
    id: c.id,
    width: c.width,
    height: c.height,
    fps: c.fps,
    durationInFrames: c.durationInFrames,
    defaultProps: c.defaultProps || {},
    propsSchema: c.propsSchema || null,
    folder: c.folder || null,
    isStill: !!c.isStill,
  }));
  const sourceBytes = fs.readFileSync(absEntry);
  const descriptorSha = sha256(Buffer.from(JSON.stringify({ entry: absEntry, compositions }), 'utf8'));
  emit({
    ok: true,
    compositions,
    entry: absEntry,
    sha256: descriptorSha,
    sourceSha256: sha256(sourceBytes),
  });
}

async function cmdRenderMedia(input) {
  const {
    entry,
    id,
    inputProps,
    outMp4,
    frameRange,
    codec: codecRaw,
    crf: crfRaw,
    muted: mutedRaw,
    concurrency: concurrencyRaw,
    progressFile: progressFileRaw,
  } = input;
  if (!entry || typeof entry !== 'string') {
    return emit({ ok: false, error: 'entry (absolute path string) is required' }, 1);
  }
  if (!id || typeof id !== 'string') {
    return emit({ ok: false, error: 'id (composition id string) is required' }, 1);
  }
  if (!outMp4 || typeof outMp4 !== 'string') {
    return emit({ ok: false, error: 'outMp4 (absolute path string) is required' }, 1);
  }
  const absEntry = path.resolve(entry);
  if (!fs.existsSync(absEntry)) {
    return emit({ ok: false, error: `entry not found: ${absEntry}` }, 1);
  }
  const session = createSession(absEntry, { cwd: process.cwd() });
  const comp = await session.getResolvedComposition(id, inputProps || {});

  // Resolve + validate frame range.
  let start = 0;
  let end = comp.durationInFrames;
  if (frameRange !== undefined && frameRange !== null) {
    if (!Array.isArray(frameRange) || frameRange.length !== 2) {
      return emit({ ok: false, error: 'frameRange must be null or [start, end]' }, 1);
    }
    start = Number(frameRange[0]);
    end = Number(frameRange[1]);
    if (!Number.isInteger(start) || !Number.isInteger(end)) {
      return emit({ ok: false, error: `frameRange must contain integers, got [${frameRange[0]}, ${frameRange[1]}]` }, 1);
    }
    if (start < 0 || end <= start || end > comp.durationInFrames) {
      return emit(
        { ok: false, error: `frameRange [${start}, ${end}) is outside composition "${comp.id}" duration 0..${comp.durationInFrames}` },
        1,
      );
    }
  }
  const codec = codecRaw === undefined || codecRaw === null ? 'h264' : codecRaw;
  if (!['h264', 'vp9'].includes(codec)) {
    return emit({ ok: false, error: `codec must be "h264" or "vp9", got ${JSON.stringify(codec)}` }, 1);
  }
  let crf;
  if (crfRaw !== undefined && crfRaw !== null) {
    crf = Number(crfRaw);
    if (!Number.isFinite(crf) || crf < 0 || crf > 51) {
      return emit({ ok: false, error: `crf must be a number 0..51 or null, got ${JSON.stringify(crfRaw)}` }, 1);
    }
  }
  let concurrency = 1;
  if (concurrencyRaw !== undefined && concurrencyRaw !== null) {
    concurrency = Number(concurrencyRaw);
    if (!Number.isInteger(concurrency) || concurrency < 1) {
      return emit({ ok: false, error: `concurrency must be a positive integer, got ${JSON.stringify(concurrencyRaw)}` }, 1);
    }
  }
  const muted = !!mutedRaw;
  const outAbs = path.resolve(outMp4);
  fs.mkdirSync(path.dirname(outAbs), { recursive: true });
  const progressFile = progressFileRaw ? path.resolve(progressFileRaw) : null;
  const cancelFile = progressFile ? `${progressFile}.cancel` : null;

  const res = await renderVideo({
    session,
    comp,
    out: outAbs,
    props: inputProps || {},
    frames: { start, end },
    codec,
    crf,
    muted,
    concurrency,
    progressFile,
    cancelFile,
    bin: input.rattleBin || undefined,
    assetRoot: input.assetRoot || undefined,
  });

  const buf = fs.readFileSync(outAbs);
  let frames = res.frames;
  try {
    const probe = probeVideo(outAbs);
    if (probe && Number.isFinite(probe.nbFrames) && probe.nbFrames > 0) frames = probe.nbFrames;
  } catch {
    /* fall back to encoder-side frame count */
  }
  emit({
    ok: true,
    outMp4: outAbs,
    width: comp.width,
    height: comp.height,
    fps: comp.fps,
    frames,
    sha256: sha256(buf),
  });
}

async function main() {
  const cmd = process.argv[2];
  if (!cmd) return emit({ ok: false, error: 'missing subcommand (compositions | render-media)' }, 1);
  let input;
  try {
    input = readStdinJson();
  } catch (e) {
    return emit({ ok: false, error: `invalid JSON on stdin: ${e.message}` }, 1);
  }
  if (cmd === 'compositions') return cmdCompositions(input);
  if (cmd === 'render-media') return cmdRenderMedia(input);
  return emit({ ok: false, error: `unknown subcommand '${cmd}' (expected compositions | render-media)` }, 1);
}

main().catch((err) => {
  emit(errorPayload(err), 1);
});
