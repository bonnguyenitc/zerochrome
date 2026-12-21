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
//     stdin:  { entry, inputProps?, engine? }
//     stdout: { ok:true, compositions:[{id,width,height,fps,durationInFrames,defaultProps,
//               propsSchema,folder,isStill}], entry, sha256 }
//             sha256 = sha256 of the resolved composition descriptor JSON
//             (sourceSha256 = sha256 of the entry file itself is also included).
//   render-preview
//     Like render-media, with out in place of outMp4. A single worker writes
//     a movie, a PNG (still: true) or a directory of PNGs (sequence: true).
//     The caller publishes the staged output before reporting completion.
//   render-media
//     stdin:  { entry, id, inputProps?, outMp4, frameRange:[start,end]|null,
//               codec?:"h264"|"vp9", crf?:number|null, muted?:boolean,
//               concurrency?:number, progressFile?:string|null }
//     stdout: { ok:true, outMp4, width, height, fps, frames, sha256, artifactsDir?, artifacts? }
//     progressFile (optional): NDJSON lines {"renderedFrames", "totalFrames"}
//       written as frames complete, final line {"renderedFrames":N,
//       "totalFrames":N,"done":true}. If "${progressFile}.cancel" appears on
//       disk during render, the render is aborted, partial output removed, and
//       stdout is { ok:false, cancelled:true, error:"render cancelled" } (exit 1).

import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { createSession } from './compiler.mjs';
import { renderVideo } from './render.mjs';
import { previewDefaults, renderPreview } from '../preview/render.mjs';

// Keep stdout pure JSON: route any stray console.log to stderr.
const rawStdoutWrite = process.stdout.write.bind(process.stdout);
console.log = (...args) => console.error(...args);

let emitted = false;
function emit(obj, code = 0) {
  if (emitted) return;
  emitted = true;
  // A large artifact manifest can exceed the OS pipe buffer.
  rawStdoutWrite(JSON.stringify(obj) + '\n', () => process.exit(code));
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
  const session = createSession(absEntry, input.engine === 'skia-preview' ? previewDefaults() : {});
  // Only enumeration should evaluate unrelated schemas and metadata callbacks.
  let resolved;
  if (input.selectedId === undefined) {
    resolved = await session.resolveCompositions(inputProps || {});
  } else {
    const id = input.selectedId === null ? session.compositions[0]?.id : String(input.selectedId);
    if (!session.compositions.some(c => c.id === id)) {
      throw new Error(`Could not find composition with id "${id}" (available: ${session.compositions.map(c => c.id).join(', ')})`);
    }
    resolved = [await session.getResolvedComposition(id, inputProps || {})];
  }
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

async function cmdRenderMedia(input, preview = false) {
  const {
    entry,
    id,
    inputProps,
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
  const outputKey = preview ? 'out' : 'outMp4';
  const output = input[outputKey];
  if (!output || typeof output !== 'string') {
    return emit({ ok: false, error: outputKey + ' (absolute path string) is required' }, 1);
  }
  const absEntry = path.resolve(entry);
  if (!fs.existsSync(absEntry)) {
    return emit({ ok: false, error: `entry not found: ${absEntry}` }, 1);
  }
  const session = createSession(absEntry, preview ? previewDefaults() : {});
  const comp = await session.getResolvedComposition(id, inputProps || {});
  const still = preview && input.still === true;
  const sequence = preview && input.sequence === true;
  if (still && sequence) throw new Error('Choose either a still or a frame sequence');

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
    if (start < 0 || end <= start || (end > comp.durationInFrames && !(still && comp.isStill))) {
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
  const outAbs = path.resolve(output);
  fs.mkdirSync(path.dirname(outAbs), { recursive: true });
  const progressFile = progressFileRaw ? path.resolve(progressFileRaw) : null;
  const cancelFile = progressFile ? `${progressFile}.cancel` : null;

  if (preview) {
    const extension = still ? '.png' : codec === 'vp9' ? '.webm' : '.mp4';
    if (!sequence && path.extname(outAbs).toLowerCase() !== extension) {
      throw new Error('Expected a ' + extension + ' preview output');
    }
    if (concurrency !== 1) throw new Error('Skia previews use a single rendering worker');
    if (progressFile) fs.mkdirSync(path.dirname(progressFile), { recursive: true });
    const step = Math.max(1, Math.floor((end - start) / 20));
    const res = await renderPreview({
      session, comp, props: inputProps || {}, out: outAbs, start, end, muted, crf, sequence,
      checkCancelled() {
        if (cancelFile && fs.existsSync(cancelFile)) {
          throw Object.assign(new Error('render cancelled'), {code: 'ERR_CANCELLED'});
        }
      },
      onProgress(renderedFrames, totalFrames) {
        if (progressFile && (renderedFrames - 1) % step === 0) {
          fs.appendFileSync(progressFile, JSON.stringify({renderedFrames, totalFrames}) + '\n');
        }
      },
    });
    if (sequence) return emit(res);
    const hash = crypto.createHash('sha256');
    for await (const chunk of fs.createReadStream(outAbs)) hash.update(chunk);
    return emit({...res, sha256: hash.digest('hex')});
  }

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
  emit({
    ok: true,
    outMp4: outAbs,
    width: comp.width,
    height: comp.height,
    fps: comp.fps,
    frames: res.probe.nbFrames,
    sha256: sha256(buf),
    ...(res.artifacts ? {artifactsDir:res.artifactsDir,artifacts:res.artifacts} : {}),
  });
}

async function main() {
  const cmd = process.argv[2];
  if (!cmd) return emit({ ok: false, error: 'missing subcommand (compositions | render-media | render-preview)' }, 1);
  let input;
  try {
    input = readStdinJson();
  } catch (e) {
    return emit({ ok: false, error: `invalid JSON on stdin: ${e.message}` }, 1);
  }
  if (cmd === 'compositions') return cmdCompositions(input);
  if (cmd === 'render-media') return cmdRenderMedia(input);
  if (cmd === 'render-preview') return cmdRenderMedia(input, true);
  return emit({ ok: false, error: `unknown subcommand '${cmd}' (expected compositions | render-media | render-preview)` }, 1);
}

main().catch((err) => {
  emit(errorPayload(err), 1);
});
