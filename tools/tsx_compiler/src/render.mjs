// Rendering bridge: Scene IR -> .rscene -> native Rattle ELF -> raw RGB24 /
// PNG / MP4 / WAV. Tier A never launches a browser; only the native binary,
// ffmpeg and ffprobe are spawned (all with stdin piped/ignored as required).

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';
import crypto from 'node:crypto';
import { execFileSync, spawn, spawnSync } from 'node:child_process';
import { RenderOutput, artifactBytes } from './artifacts.mjs';
import { fileURLToPath } from 'node:url';
import { pipeline } from 'node:stream/promises';
import { assembleAudio, validatePcm } from './audio_timeline.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const COMPILER_DIR = path.resolve(HERE, '..');
export const REPO_ROOT = path.resolve(COMPILER_DIR, '..', '..');

export function findRattleBin(explicit) {
  const candidates = [
    explicit,
    process.env.REMOTION_RATTLE_BIN,
    process.env.RATTLE_BIN,
    path.join(REPO_ROOT, 'build', 'remotion-rattle'),
    path.join(process.cwd(), 'build', 'remotion-rattle'),
  ].filter(Boolean);
  for (const c of candidates) {
    try {
      fs.accessSync(c, fs.constants.X_OK);
      if (fs.statSync(c).isFile()) return c;
    } catch {
      /* next */
    }
  }
  throw new Error(
    `remotion-rattle binary not found (checked: ${candidates.join(', ')}). Build it or pass --rattle-bin / RATTLE_BIN.`,
  );
}

export function sha256(buf) {
  return crypto.createHash('sha256').update(buf).digest('hex');
}

// ---------------------------------------------------------------------------
// PNG encoder (zlib, filter 0, 8-bit RGB)
// ---------------------------------------------------------------------------
const CRC_TABLE = (() => {
  const table = new Int32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c;
  }
  return table;
})();
function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function pngChunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length, 0);
  const typeBuf = Buffer.from(type, 'latin1');
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0);
  return Buffer.concat([len, typeBuf, data, crc]);
}
export function encodePngRgb(raw, width, height) {
  const expected = width * height * 3;
  if (raw.length < expected) throw new Error(`RGB buffer too short: ${raw.length} < ${expected}`);
  const stride = width * 3;
  const out = Buffer.allocUnsafe((stride + 1) * height);
  for (let y = 0; y < height; y++) {
    out[y * (stride + 1)] = 0;
    raw.copy(out, y * (stride + 1) + 1, y * stride, y * stride + stride);
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // colour type RGB
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;
  const idat = zlib.deflateSync(out, { level: 6 });
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', idat),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
}

// ---------------------------------------------------------------------------
// Rattle execution
// ---------------------------------------------------------------------------
export function runRattleSync(sceneText, opts = {}) {
  const bin = findRattleBin(opts.bin);
  const args = ['--asset-root', opts.assetRoot || '/'];
  if (opts.maxPixels) args.push('--max-pixels', String(opts.maxPixels));
  const res = spawnSync(bin, args, {
    input: Buffer.from(sceneText, 'utf8'),
    stdio: ['pipe', 'pipe', 'pipe'],
    maxBuffer: opts.maxBuffer || 1024 * 1024 * 1024,
    timeout: opts.timeout || 600000,
  });
  if (res.error) throw res.error;
  const stderr = res.stderr ? res.stderr.toString('utf8') : '';
  if (res.status !== 0) {
    const e = new Error(`remotion-rattle exited with code ${res.status}: ${stderr.trim() || '(no stderr)'}`);
    e.stderr = stderr;
    e.status = res.status;
    throw e;
  }
  return { stdout: res.stdout, stderr, status: res.status };
}

function encodePoster(format,raw,{width,height}) {
  if (format==='png') return encodePngRgb(raw,width,height);
  const codec = format==='jpeg' ? ['-c:v','mjpeg','-q:v','2'] : ['-c:v','libwebp','-quality','92'];
  return execFileSync('ffmpeg',['-nostdin','-v','error','-f','rawvideo','-pix_fmt','rgb24',
    '-s',width+'x'+height,'-i','pipe:0','-frames:v','1',...codec,'-f','image2pipe','pipe:1'],
    {input:raw,maxBuffer:raw.length*2+1024*1024});
}

function chunkPoster(file,index,format,composition) {
  const raw = Buffer.allocUnsafe(composition.width*composition.height*3);
  const fd = fs.openSync(file,'r');
  try {
    let bytes = 0;
    while (bytes<raw.length) {
      const read = fs.readSync(fd,raw,bytes,raw.length-bytes,index*raw.length+bytes);
      if (!read) throw new Error('Incomplete thumbnail frame');
      bytes += read;
    }
  } finally {
    fs.closeSync(fd);
  }
  return encodePoster(format,raw,composition);
}

export async function renderStill({ session, comp, frame = 0, outPng, props = {}, bin, assetRoot, sceneOut, delayRenderTimeoutMs }) {
  const composition = typeof comp === 'string' ? session.getComposition(comp) : comp;
  if (!Number.isInteger(frame) || frame < 0) throw new Error(`Invalid frame ${frame}`);
  const isStill = !!composition.isStill;
  if (!isStill && frame >= composition.durationInFrames) {
    throw new Error(`Frame ${frame} is outside composition "${composition.id}" (durationInFrames=${composition.durationInFrames})`);
  }
  const built = await session.buildFrameRsceneAsync(composition, { start: frame, end: frame + 1 }, props, {
    delayRenderTimeoutMs,
  });
  if (sceneOut) fs.writeFileSync(sceneOut, built.text);
  const { stdout: raw, stderr } = runRattleSync(built.text, { bin, assetRoot });
  const frameBytes = composition.width * composition.height * 3;
  if (raw.length !== frameBytes) {
    throw new Error(`Rattle returned ${raw.length} bytes, expected ${frameBytes} for ${composition.width}x${composition.height}`);
  }
  const png = encodePngRgb(raw, composition.width, composition.height);
  const poster = format=>format==='png' ? png : encodePoster(format,raw,composition);
  let files = {};
  if (outPng) {
    const output = new RenderOutput(outPng);
    try {
      output.writeArtifacts(built.artifacts,a=>artifactBytes(a,poster));
      fs.writeFileSync(output.media,png);
      files = output.publish();
    } finally {
      output.close();
    }
  } else if (built.artifacts) {
    files.artifacts = built.artifacts.map(a=>({...a,content:artifactBytes(a,poster)}));
  }
  return {
    ...files,
    png,
    outPng,
    raw,
    rawSha256: sha256(raw),
    pngSha256: sha256(png),
    stderr,
    sceneText: built.text,
    warnings: built.warnings,
    width: composition.width,
    height: composition.height,
    frame,
    isStill,
    barrierWaitMs: built.barrierWaitMs || 0,
    attempts: built.attempts || 1,
  };
}

function makeCancelError() {
  const e = new Error('render cancelled');
  e.code = 'ERR_CANCELLED';
  e.cancelled = true;
  return e;
}

async function spawnRattleToFile(sceneText, outFile, opts = {}, hooks = {}) {
  const bin = findRattleBin(opts.bin);
  const args = ['--asset-root', opts.assetRoot || '/'];
  if (opts.maxPixels) args.push('--max-pixels', String(opts.maxPixels));
  const child = spawn(bin, args, { stdio: ['pipe', 'pipe', 'pipe'] });
  hooks.registerChild?.(child);
  let spawnError;
  const closed = new Promise(resolve => {
    child.on('error', error => { spawnError = error; });
    child.on('close', (code,signal) => resolve({code,signal}));
  });
  let stderr = '';
  let bytes = 0;
  child.stdout.on('data', chunk => {
    bytes += chunk.length;
    hooks.onBytes?.(bytes);
  });
  child.stderr.on('data', chunk => { stderr = (stderr+chunk).slice(-4096); });
  child.stdin.on('error', () => {});
  child.stdin.end(sceneText);
  try {
    // Apply disk backpressure so slow storage cannot queue raw 4K frames in JS.
    let fileError;
    try {
      await pipeline(child.stdout,fs.createWriteStream(outFile));
    } catch (error) {
      fileError = error;
      child.kill('SIGKILL');
    }
    const {code,signal} = await closed;
    if (hooks.isCancelled?.()) throw makeCancelError();
    if (spawnError) throw spawnError;
    if (fileError) throw fileError;
    if (code !== 0) {
      throw new Error(`remotion-rattle chunk exited with code ${code} signal=${signal || ''}: ${stderr.trim()}`);
    }
    return {stderr,bytes};
  } finally {
    hooks.unregisterChild?.(child);
  }
}

function spawnFfmpeg(args, feedFn, opts = {}, hooks = {}) {
  return new Promise((resolve, reject) => {
    let child;
    try {
      child = spawn('ffmpeg', ['-nostdin', ...args], { stdio: ['pipe', 'pipe', 'pipe'] });
    } catch (e) {
      reject(e);
      return;
    }
    hooks.registerChild?.(child);
    const errChunks = [];
    const outChunks = [];
    let settled = false;
    const fail = (e) => {
      if (settled) return;
      settled = true;
      reject(e);
    };
    child.stdout.on('data', (c) => outChunks.push(c));
    child.stderr.on('data', (c) => errChunks.push(c));
    child.on('error', (e) => {
      hooks.unregisterChild?.(child);
      fail(hooks.isCancelled?.() ? makeCancelError() : e);
    });
    child.on('close', (code, signal) => {
      hooks.unregisterChild?.(child);
      if (settled) return;
      settled = true;
      if (hooks.isCancelled?.()) {
        reject(makeCancelError());
        return;
      }
      const stderr = Buffer.concat(errChunks).toString('utf8');
      if (code !== 0) {
        reject(new Error(`ffmpeg exited with code ${code} signal=${signal || ''}: ${stderr.trim().slice(0, 2000)}`));
      } else {
        resolve({ stdout: Buffer.concat(outChunks), stderr });
      }
    });
    child.stdin.on('error', () => {});
    if (feedFn) {
      Promise.resolve()
        .then(() => feedFn(child.stdin))
        .then(() => {
          try {
            child.stdin.end();
          } catch {
            /* ignore */
          }
        })
        .catch((e) => {
          try {
            child.stdin.destroy();
          } catch {
            /* ignore */
          }
          fail(hooks.isCancelled?.() ? makeCancelError() : e);
        });
    }
  });
}

async function pipeFile(stream, file) {
  const rs = fs.createReadStream(file);
  for await (const chunk of rs) {
    if (!stream.write(chunk)) {
      await new Promise((r) => stream.once('drain', r));
    }
  }
}

export async function renderAudioWav({ session, comp, outWav, props = {}, bin, assetRoot, frames, audioOps }) {
  const composition = typeof comp === 'string' ? session.getComposition(comp) : comp;
  const start = frames?.start ?? 0;
  const end = frames?.end ?? composition.durationInFrames;
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start || end > composition.durationInFrames) {
    throw new Error('Invalid audio frame range');
  }
  const collected = audioOps ?? (await session.buildFrameRsceneAsync(composition, {start,end}, props)).audioOps;
  if (!collected.length) return null;
  // Worker scenes retain absolute composition frames. The WAV starts at
  // sample zero of the requested range and keeps each clip's source trim.
  const rebased = collected.map(op => ({...op, start:op.start - start}));
  const lines = [
    `CONFIG ${composition.width} ${composition.height} ${composition.fps} ${end - start}`,
    'RENDER audio 0 0',
    session.irToRscene({audioOps:rebased}, {withConfig:false}).trimEnd(),
  ];
  const { stdout } = runRattleSync(lines.join('\n') + '\n', { bin, assetRoot });
  validatePcm(stdout, stdout.length, (end-start) * Math.floor(44100 / composition.fps));
  fs.writeFileSync(outWav, stdout);
  return outWav;
}

export async function renderVideo({
  session,
  comp,
  out,
  props = {},
  frames,
  codec = 'h264',
  concurrency = 1,
  crf,
  muted = false,
  progressFile = null,
  cancelFile = null,
  onProgress = null,
  bin,
  assetRoot,
  sceneOut,
  delayRenderTimeoutMs,
  imageBudgetBytes = 256 * 1024 * 1024,
}) {
  const composition = typeof comp === 'string' ? session.getComposition(comp) : comp;
  const start = frames && frames.start !== undefined ? Number(frames.start) : 0;
  const end = frames && frames.end !== undefined ? Number(frames.end) : composition.durationInFrames;
  if (
    !Number.isInteger(start) || !Number.isInteger(end) ||
    start < 0 || end <= start || end > composition.durationInFrames
  ) {
    throw new Error(
      `Frame range [${start}, ${end}) is outside composition "${composition.id}" (durationInFrames=${composition.durationInFrames})`,
    );
  }
  const totalFrames = end - start;
  const conc = Math.max(1, Math.min(Math.floor(Number(concurrency)) || 1, totalFrames));
  if (!Number.isSafeInteger(imageBudgetBytes) || imageBudgetBytes<1) throw new Error('Invalid image budget');

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rattle-tsx-render-'));
  let output;
  const warnings = new Set();

  // ---- cancellation (filesystem marker) -----------------------------------
  const cancelPath = cancelFile || (progressFile ? `${progressFile}.cancel` : null);
  let cancelled = false;
  const activeChildren = new Set();
  const checkCancel = () => {
    if (cancelled) return true;
    if (!cancelPath) return false;
    let exists = false;
    try {
      exists = fs.existsSync(cancelPath);
    } catch {
      exists = false;
    }
    if (exists) {
      cancelled = true;
      for (const c of activeChildren) {
        try {
          c.kill('SIGKILL');
        } catch {
          /* ignore */
        }
      }
      return true;
    }
    return false;
  };
  let cancelPoll = null;
  if (cancelPath) {
    cancelPoll = setInterval(() => {
      checkCancel();
    }, 40);
  }

  // ---- progress (NDJSON file) ---------------------------------------------
  let progressFd = null;
  if (progressFile) {
    fs.mkdirSync(path.dirname(path.resolve(progressFile)), { recursive: true });
    progressFd = fs.openSync(progressFile, 'a');
  }
  const writeProgress = (obj) => {
    if (progressFd !== null) {
      try {
        fs.writeSync(progressFd, JSON.stringify(obj) + '\n');
      } catch {
        /* ignore */
      }
    }
  };
  const frameBytes = composition.width * composition.height * 3;
  const step = Math.max(1, Math.floor(totalFrames / 20));
  const thresholds = [];
  for (let t = 1; t <= totalFrames; t += step) thresholds.push(t);
  if (thresholds[thresholds.length - 1] !== totalFrames) thresholds.push(totalFrames);
  let thresholdIdx = 0;
  let lastReported = 0;
  const chunkFrameCounts = [];
  const reportTotal = delta => {
    const sum = lastReported + delta;
    if (sum > lastReported) {
      lastReported = sum;
      while (thresholdIdx < thresholds.length && thresholds[thresholdIdx] <= sum) {
        writeProgress({ renderedFrames: thresholds[thresholdIdx], totalFrames });
        thresholdIdx += 1;
      }
      if (typeof onProgress === 'function') onProgress(sum, totalFrames);
    }
  };

  try {
    if (checkCancel()) throw makeCancelError();

    // Split into contiguous chunks; each chunk is compiled + rendered by Rattle.
    output = new RenderOutput(out);
    const chunkRanges = [];
    const per = Math.ceil(totalFrames / conc);
    const sceneTexts = [];
    const chunkArtifacts = [];
    const audioEvents = [];
    let barrierWaitMs = 0;
    let largestBatch = 0;
    for (let s = start; s < end;) {
      if (checkCancel()) throw makeCancelError();
      const r = {start:s, end:Math.min(end,s+per)};
      const built = await session.buildFrameRsceneAsync(composition, r, props, {
        delayRenderTimeoutMs, muted, collectAudio:audioEvents, deferAudio:!sceneOut,
        imageBudgetBytes: Math.max(1,Math.floor(imageBudgetBytes/conc)),
        checkCancelled() { if (checkCancel()) throw makeCancelError(); },
      });
      if (!Number.isInteger(built.end) || built.end<=s || built.end>r.end) throw new Error('Invalid scene chunk range');
      chunkRanges.push({start:s,end:built.end});
      largestBatch = Math.max(largestBatch,built.imageBytes || 0);
      s = built.end;
      for (const w of built.warnings) warnings.add(w);
      barrierWaitMs += built.barrierWaitMs || 0;
      sceneTexts.push(built.text);
      chunkArtifacts.push(built.artifacts);
      if (checkCancel()) throw makeCancelError();
    }
    const chunkFiles = chunkRanges.map((_, i) => path.join(tmpDir, `chunk_${i}.rgb`));
    if (sceneOut) {
      const base = sceneOut.replace(/\.rscene$/i, '');
      chunkRanges.forEach((r, i) => {
        const p = chunkRanges.length === 1 ? sceneOut : `${base}.${i}.rscene`;
        fs.writeFileSync(p, sceneTexts[i]);
      });
    }

    for (const cr of chunkRanges) chunkFrameCounts.push(0);
    const hooks = {
      registerChild: (c) => activeChildren.add(c),
      unregisterChild: (c) => activeChildren.delete(c),
      isCancelled: () => checkCancel(),
      onBytes: (chunkIdx) => (bytes) => {
        checkCancel();
        const chunkFrames = chunkRanges[chunkIdx].end - chunkRanges[chunkIdx].start;
        const done = Math.min(chunkFrames, Math.floor(bytes / frameBytes));
        if (done > chunkFrameCounts[chunkIdx]) {
          const delta = done - chunkFrameCounts[chunkIdx];
          chunkFrameCounts[chunkIdx] = done;
          reportTotal(delta);
        }
      },
    };

    // A long texture-heavy transition can require many small scenes. Bound
    // simultaneous native processes separately from the number of scenes.
    const results = [];
    let next = 0;
    let failure;
    async function worker() {
      while (!failure && next < chunkRanges.length) {
        if (checkCancel()) return;
        const i = next++;
        const r = chunkRanges[i];
        try {
          const res = await spawnRattleToFile(sceneTexts[i],chunkFiles[i],{bin,assetRoot},
            {...hooks,onBytes:hooks.onBytes(i)});
          const expect = (r.end-r.start)*frameBytes;
          if (res.bytes!==expect) {
            throw new Error(`Chunk ${r.start}-${r.end} produced ${res.bytes} bytes, expected ${expect}`);
          }
          results[i] = res;
        } catch (error) {
          failure ??= error;
          for (const child of activeChildren) child.kill('SIGKILL');
        }
      }
    }
    const maxWorkers = largestBatch ? Math.max(1,Math.floor(imageBudgetBytes/largestBatch)) : conc;
    await Promise.all(Array.from({length:Math.min(conc,maxWorkers,chunkRanges.length)},worker));
    if (failure) throw failure;
    if (checkCancel()) throw makeCancelError();
    for (const r of results) {
      if (r.stderr && r.stderr.trim()) warnings.add(`rattle stderr: ${r.stderr.trim().slice(0, 300)}`);
    }

    for (const [i,artifacts] of chunkArtifacts.entries()) {
      if (checkCancel()) throw makeCancelError();
      const poster = (format,frame)=>chunkPoster(chunkFiles[i],frame-chunkRanges[i].start,format,composition);
      output.writeArtifacts(artifacts,a=>artifactBytes(a,poster));
    }
    let audioWav = null;
    if (audioEvents.length > 0 && !muted) {
      const audioOps = assembleAudio(audioEvents, composition.fps, session.assets.cacheDir);
      audioWav = path.join(tmpDir, 'audio.wav');
      await renderAudioWav({ session, comp: composition, outWav: audioWav, props, bin, assetRoot,
        frames: {start,end}, audioOps });
    }
    if (checkCancel()) throw makeCancelError();

    const codecArgs =
      codec === 'vp9'
        ? ['-c:v', 'libvpx-vp9', '-b:v', '0', '-crf', String(crf !== undefined && crf !== null ? crf : 30), '-pix_fmt', 'yuv420p', '-row-mt', '1']
        : ['-c:v', 'libx264', '-preset', 'medium', '-crf', String(crf !== undefined && crf !== null ? crf : 18), '-pix_fmt', 'yuv420p', '-movflags', '+faststart'];
    const ffArgs = ['-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', `${composition.width}x${composition.height}`, '-r', String(composition.fps), '-i', 'pipe:0'];
    if (audioWav) {
      const clock = Math.floor(44100 / composition.fps) * composition.fps;
      ffArgs.push('-i', audioWav, '-af', `asetrate=${clock},aresample=44100,apad`,
        '-c:a', 'aac', '-b:a', '160k', '-shortest');
    }
    ffArgs.push(...codecArgs, output.media);

    const ffRes = await spawnFfmpeg(
      ffArgs,
      async (stdin) => {
        for (const file of chunkFiles) {
          if (checkCancel()) throw makeCancelError();
          await pipeFile(stdin, file);
        }
      },
      {},
      hooks,
    );
    if (checkCancel()) throw makeCancelError();
    if (ffRes.stderr && ffRes.stderr.trim()) warnings.add(`ffmpeg stderr: ${ffRes.stderr.trim().slice(0, 300)}`);

    // Check the staged container before it can replace a working export.
    const probe = probeVideo(output.media);
    if (probe.nbFrames!==totalFrames || probe.width!==composition.width ||
        probe.height!==composition.height || probe.codec!==codec || probe.audio!==!!audioWav) {
      throw new Error('Incomplete video. Check the FFmpeg output and available disk space.');
    }
    if (checkCancel()) throw makeCancelError();
    const files = output.publish();
    // Final progress marker.
    writeProgress({ renderedFrames: totalFrames, totalFrames, done: true });

    return {
      out,
      ...files,
      probe,
      frames: totalFrames,
      start,
      end,
      width: composition.width,
      height: composition.height,
      fps: composition.fps,
      codec,
      concurrency: conc,
      audio: !!audioWav,
      warnings: [...warnings],
      barrierWaitMs,
    };
  } catch (e) {
    if (cancelled || (e && e.code === 'ERR_CANCELLED')) {
      throw makeCancelError();
    }
    throw e;
  } finally {
    if (cancelPoll) clearInterval(cancelPoll);
    output?.close();
    if (progressFd !== null) {
      try {
        fs.closeSync(progressFd);
      } catch {
        /* ignore */
      }
    }
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  }
}

export function probeVideo(file) {
  const res = spawnSync(
    'ffprobe',
    ['-v', 'error', '-count_frames', '-show_entries', 'stream=codec_type,width,height,nb_read_frames,codec_name,pix_fmt', '-show_entries', 'format=duration,size', '-of', 'json', file],
    { stdio: ['ignore', 'pipe', 'pipe'] },
  );
  if (res.status !== 0 || res.stderr?.length) throw new Error(`ffprobe failed: ${res.error?.message || String(res.stderr || '').trim()}`);
  const j = JSON.parse(res.stdout.toString('utf8'));
  const streams = j.streams || [];
  const st = streams.find(s=>s.codec_type==='video') || {};
  return {
    audio: streams.some(s=>s.codec_type==='audio' && Number(s.nb_read_frames)>0),
    width: parseInt(st.width, 10),
    height: parseInt(st.height, 10),
    nbFrames: parseInt(st.nb_read_frames, 10),
    codec: st.codec_name,
    pixFmt: st.pix_fmt,
    duration: j.format ? parseFloat(j.format.duration) : undefined,
    size: j.format ? parseInt(j.format.size, 10) : undefined,
  };
}

export function probePng(file) {
  const buf = fs.readFileSync(file);
  if (buf.length < 24 || buf.readUInt32BE(0) !== 0x89504e47) throw new Error(`not a PNG: ${file}`);
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20), bytes: buf.length };
}
