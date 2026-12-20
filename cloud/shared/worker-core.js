'use strict';

/**
 * Shared render worker core used identically by:
 *   - cloud/lambda/runtime/handler.js  (AWS Lambda initialisation handler)
 *   - cloud/cloudrun/service-server.mjs (Cloud Run container HTTP service)
 *   - local emulator fan-out tests
 *
 * Responsibilities:
 *   - execute one chunk: native Rattle `RENDER raw S E` piped into ffmpeg ->
 *     chunk video file -> upload to object storage -> write chunk result JSON
 *   - execute a still: Rattle `RENDER raw F F+1` -> ffmpeg PNG/JPEG -> upload
 *   - execute an explicit finalize or auto-finalize once all chunks are done:
 *     download chunk videos, concat demuxer `-c copy`, mux native
 *     `RENDER audio` WAV (unless muted), upload final output, update progress,
 *     deliver signed webhook
 *   - honour cancellation markers (`renders/<id>/cancel.json`) before, during
 *     (child process abort poller) and after rendering so cancelled renders
 *     never write chunk results, never mark done and never send success webhooks
 *
 * Storage is any object implementing the S3Storage/LocalGcsStorage/GcsStorage
 * interface (see storage-base.js). `storageKind` is 's3' or 'gcs' and only
 * affects the output URI scheme written into progress/chunk records.
 */

const fs = require('node:fs');
const fsp = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawn } = require('node:child_process');
const { readSceneText, parseSceneConfig } = require('./scene.js');
const { isPreconditionFailed } = require('./storage-base.js');
const { lambdaComputeCost, roundUsd } = require('./cost.js');
const { sendWebhook } = require('./webhook.js');

const SUPPORTED_CODECS = ['h264', 'h265', 'vp9'];

function sha256Hex(data) {
  return crypto.createHash('sha256').update(data).digest('hex');
}

async function sha256File(filePath) {
  const hash = crypto.createHash('sha256');
  await new Promise((resolve, reject) => {
    const stream = fs.createReadStream(filePath);
    stream.on('data', (c) => hash.update(c));
    stream.on('error', reject);
    stream.on('end', resolve);
  });
  return hash.digest('hex');
}

function padIndex(index, width = 3) {
  return String(index).padStart(width, '0');
}

function outputScheme(storageKind) {
  return storageKind === 'gcs' ? 'gs' : 's3';
}

function resolveRattleBinary({ env = process.env } = {}) {
  const repoRoot = path.resolve(__dirname, '..', '..');
  const candidates = [];
  if (env.REMOTION_RATTLE_BIN) candidates.push(env.REMOTION_RATTLE_BIN);
  candidates.push(path.join(repoRoot, 'build', 'remotion-rattle'));
  candidates.push(path.join(repoRoot, 'bin', 'remotion-rattle'));
  candidates.push('/var/task/bin/remotion-rattle');
  candidates.push('/app/bin/remotion-rattle');
  candidates.push(path.join(process.cwd(), 'build', 'remotion-rattle'));
  for (const candidate of candidates) {
    try {
      const st = fs.statSync(candidate);
      if (!st.isFile()) continue;
      fs.accessSync(candidate, fs.constants.X_OK);
      return candidate;
    } catch (err) {
      // keep looking
    }
  }
  throw new Error(`Native Rattle binary not found or not executable. Tried: ${candidates.join(', ')}. Set REMOTION_RATTLE_BIN to override.`);
}

function resolveFfmpegPath({ env = process.env } = {}) {
  return env.FFMPEG_PATH || env.REMOTION_FFMPEG_PATH || 'ffmpeg';
}

function parseCodec(codec = 'h264', { crf = 18, pixelFormat = 'yuv420p' } = {}) {
  const normalized = String(codec || 'h264').toLowerCase();
  if (!SUPPORTED_CODECS.includes(normalized)) {
    throw new Error(`Unsupported codec ${JSON.stringify(codec)}. Supported codecs: ${SUPPORTED_CODECS.join(', ')}`);
  }
  if (normalized === 'h264') {
    return {
      name: 'h264',
      container: 'mp4',
      ext: '.mp4',
      contentType: 'video/mp4',
      encodeArgs: ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', String(crf), '-pix_fmt', pixelFormat, '-bf', '0'],
      audioArgs: ['-c:a', 'aac', '-b:a', '192k'],
      faststart: true,
    };
  }
  if (normalized === 'h265') {
    return {
      name: 'h265',
      container: 'mp4',
      ext: '.mp4',
      contentType: 'video/mp4',
      encodeArgs: ['-c:v', 'libx265', '-preset', 'veryfast', '-crf', String(crf), '-pix_fmt', pixelFormat, '-tag:v', 'hvc1', '-x265-params', 'log-level=error'],
      audioArgs: ['-c:a', 'aac', '-b:a', '192k'],
      faststart: true,
    };
  }
  return {
    name: 'vp9',
    container: 'webm',
    ext: '.webm',
    contentType: 'video/webm',
    encodeArgs: ['-c:v', 'libvpx-vp9', '-crf', String(crf), '-b:v', '0', '-pix_fmt', pixelFormat],
    audioArgs: ['-c:a', 'libopus', '-b:a', '128k'],
    faststart: false,
  };
}

function defaultOutName(codec = 'h264') {
  return `out${parseCodec(codec).ext}`;
}

// ---------------------------------------------------------------------------
// Cancellation helpers
// ---------------------------------------------------------------------------

function cancelKey(renderId) {
  return `renders/${renderId}/cancel.json`;
}

async function isCancelled({ storage, bucketName, renderId }) {
  const head = await storage.headObject({ bucket: bucketName, key: cancelKey(renderId) });
  return !!(head && head.exists);
}

/**
 * True when the render can no longer write artifacts: either cancelled, or its
 * render.json metadata has been deleted (deleteRender) so in-flight workers must
 * not resurrect objects.
 */
async function shouldAbortWork({ storage, bucketName, renderId }) {
  if (await isCancelled({ storage, bucketName, renderId })) return true;
  const meta = await storage.headObject({ bucket: bucketName, key: `renders/${renderId}/render.json` }).catch(() => ({ exists: true }));
  return !(meta && meta.exists);
}

function startCancelPoller({ storage, bucketName, renderId, intervalMs = 200 }) {
  const controller = new AbortController();
  let stopped = false;
  let timer = null;
  let cancelled = false;
  const schedule = (delay) => {
    if (stopped) return;
    timer = setTimeout(check, delay);
    if (typeof timer.unref === 'function') timer.unref();
  };
  async function check() {
    if (stopped) return;
    try {
      const head = await storage.headObject({ bucket: bucketName, key: cancelKey(renderId) });
      if (stopped) return;
      if (head && head.exists) {
        cancelled = true;
        controller.abort(new Error('Render cancelled'));
        return;
      }
    } catch (err) {
      // Transient storage error while polling: try again next tick.
    }
    schedule(intervalMs);
  }
  schedule(intervalMs);
  return {
    signal: controller.signal,
    isCancelled: () => cancelled,
    get aborted() {
      return cancelled || controller.signal.aborted;
    },
    stop() {
      stopped = true;
      if (timer) clearTimeout(timer);
      timer = null;
    },
  };
}

// ---------------------------------------------------------------------------
// Native Rattle + ffmpeg execution
// ---------------------------------------------------------------------------

function killQuietly(child) {
  try {
    if (child && child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
  } catch (err) {
    // ignore
  }
}

async function renderRawToChunk({ sceneText, start, end, width, height, fps, outPath, codec = 'h264', crf = 18, pixelFormat = 'yuv420p', rattleBin, ffmpegPath = 'ffmpeg', signal = null }) {
  const codecInfo = parseCodec(codec, { crf, pixelFormat });
  const frameCount = end - start;
  const expectedRawBytes = frameCount * width * height * 3;
  const ffmpegArgs = [
    '-nostdin',
    '-y',
    '-loglevel',
    'error',
    '-f',
    'rawvideo',
    '-pixel_format',
    'rgb24',
    '-video_size',
    `${width}x${height}`,
    '-framerate',
    String(fps),
    '-i',
    'pipe:0',
    '-fflags',
    '+bitexact',
    '-flags:v',
    '+bitexact',
    '-map_metadata',
    '-1',
    '-an',
    ...codecInfo.encodeArgs,
    outPath,
  ];

  const rattle = spawn(rattleBin, [], { stdio: ['pipe', 'pipe', 'pipe'] });
  const ffmpeg = spawn(ffmpegPath, ffmpegArgs, { stdio: ['pipe', 'ignore', 'pipe'] });
  const rawHash = crypto.createHash('sha256');
  let rawBytes = 0;
  let rattleStderr = '';
  let ffmpegStderr = '';
  let aborted = false;

  const onAbort = () => {
    aborted = true;
    killQuietly(rattle);
    killQuietly(ffmpeg);
  };
  if (signal) {
    if (signal.aborted) onAbort();
    else signal.addEventListener('abort', onAbort, { once: true });
  }

  const rattleDone = new Promise((resolve, reject) => {
    rattle.on('error', reject);
    rattle.stderr.on('data', (d) => {
      if (rattleStderr.length < 16384) rattleStderr += d.toString('utf8');
    });
    rattle.stdout.on('data', (c) => {
      rawBytes += c.length;
      rawHash.update(c);
    });
    rattle.stdin.on('error', () => {});
    rattle.on('close', (code, sig) => resolve({ code, sig }));
  });
  const ffmpegDone = new Promise((resolve, reject) => {
    ffmpeg.on('error', reject);
    ffmpeg.stderr.on('data', (d) => {
      if (ffmpegStderr.length < 16384) ffmpegStderr += d.toString('utf8');
    });
    ffmpeg.stdin.on('error', () => {});
    ffmpeg.on('close', (code, sig) => resolve({ code, sig }));
  });

  rattle.stdout.pipe(ffmpeg.stdin);
  rattle.stdin.end(`RENDER raw ${start} ${end}\n${sceneText}`);

  let rattleRes;
  let ffmpegRes;
  try {
    [rattleRes, ffmpegRes] = await Promise.all([rattleDone, ffmpegDone]);
  } catch (err) {
    killQuietly(rattle);
    killQuietly(ffmpeg);
    if (signal) signal.removeEventListener('abort', onAbort);
    throw err;
  }
  if (signal) signal.removeEventListener('abort', onAbort);

  if (aborted || (signal && signal.aborted)) {
    const err = new Error('Chunk render aborted');
    err.code = 'ABORTED';
    throw err;
  }
  if (rattleRes.code !== 0) {
    const err = new Error(`Rattle failed (exit ${rattleRes.code}${rattleRes.sig ? `, signal ${rattleRes.sig}` : ''}) rendering frames ${start}..${end}: ${rattleStderr.trim().slice(0, 1500)}`);
    err.code = 'RATTLE_FAILED';
    err.rattleStderr = rattleStderr;
    throw err;
  }
  if (ffmpegRes.code !== 0) {
    const err = new Error(`ffmpeg failed (exit ${ffmpegRes.code}) encoding chunk ${start}..${end}: ${ffmpegStderr.trim().slice(0, 1500)}`);
    err.code = 'FFMPEG_FAILED';
    throw err;
  }
  if (rawBytes !== expectedRawBytes) {
    const err = new Error(`Rattle raw byte count mismatch for frames ${start}..${end}: got ${rawBytes}, expected ${expectedRawBytes} (${width}x${height} rgb24 x ${frameCount})`);
    err.code = 'RAW_SIZE_MISMATCH';
    throw err;
  }
  const st = await fsp.stat(outPath);
  return {
    rawSha256: rawHash.digest('hex'),
    rawBytes,
    bytes: st.size,
    sha256: await sha256File(outPath),
    codec: codecInfo.name,
    ext: codecInfo.ext,
  };
}

function runRattleCollect({ sceneText, header, rattleBin, signal = null, timeoutMs = 120000 }) {
  return new Promise((resolve, reject) => {
    const child = spawn(rattleBin, [], { stdio: ['pipe', 'pipe', 'pipe'] });
    const chunks = [];
    let stderr = '';
    let finished = false;
    const done = (fn, value) => {
      if (finished) return;
      finished = true;
      if (signal) signal.removeEventListener('abort', onAbort);
      if (timer) clearTimeout(timer);
      fn(value);
    };
    const onAbort = () => {
      killQuietly(child);
      const err = new Error('Rattle render aborted');
      err.code = 'ABORTED';
      done(reject, err);
    };
    const timer = setTimeout(() => {
      killQuietly(child);
      const err = new Error(`Rattle timed out after ${timeoutMs}ms`);
      err.code = 'TIMEOUT';
      done(reject, err);
    }, timeoutMs);
    if (typeof timer.unref === 'function') timer.unref();
    if (signal) {
      if (signal.aborted) {
        onAbort();
        return;
      }
      signal.addEventListener('abort', onAbort, { once: true });
    }
    child.on('error', (err) => done(reject, err));
    child.stderr.on('data', (d) => {
      if (stderr.length < 16384) stderr += d.toString('utf8');
    });
    child.stdout.on('data', (c) => chunks.push(c));
    child.stdin.on('error', () => {});
    child.on('close', (code) => {
      if (code !== 0) {
        const err = new Error(`Rattle command ${JSON.stringify(header.trim())} failed (exit ${code}): ${stderr.trim().slice(0, 1500)}`);
        err.code = 'RATTLE_FAILED';
        done(reject, err);
        return;
      }
      done(resolve, Buffer.concat(chunks));
    });
    child.stdin.end(`${header}${sceneText}`);
  });
}

function runFfmpegCommand({ ffmpegPath = 'ffmpeg', args, input = null, signal = null, timeoutMs = 180000 }) {
  return new Promise((resolve, reject) => {
    const child = spawn(ffmpegPath, args, { stdio: [input === null ? 'ignore' : 'pipe', 'ignore', 'pipe'] });
    let stderr = '';
    let finished = false;
    const done = (fn, value) => {
      if (finished) return;
      finished = true;
      if (signal) signal.removeEventListener('abort', onAbort);
      if (timer) clearTimeout(timer);
      fn(value);
    };
    const onAbort = () => {
      killQuietly(child);
      const err = new Error('ffmpeg command aborted');
      err.code = 'ABORTED';
      done(reject, err);
    };
    const timer = setTimeout(() => {
      killQuietly(child);
      const err = new Error(`ffmpeg timed out after ${timeoutMs}ms`);
      err.code = 'TIMEOUT';
      done(reject, err);
    }, timeoutMs);
    if (typeof timer.unref === 'function') timer.unref();
    if (signal) {
      if (signal.aborted) {
        onAbort();
        return;
      }
      signal.addEventListener('abort', onAbort, { once: true });
    }
    child.on('error', (err) => done(reject, err));
    child.stderr.on('data', (d) => {
      if (stderr.length < 16384) stderr += d.toString('utf8');
    });
    child.on('close', (code) => {
      if (code !== 0) {
        const err = new Error(`ffmpeg failed (exit ${code}): ${stderr.trim().slice(0, 1500)}`);
        err.code = 'FFMPEG_FAILED';
        done(reject, err);
        return;
      }
      done(resolve, { code, stderr });
    });
    if (input !== null) {
      child.stdin.on('error', () => {});
      child.stdin.end(input);
    }
  });
}

async function renderStillImage({ sceneText, frame, width, height, outPath, imageFormat = 'png', rattleBin, ffmpegPath = 'ffmpeg', signal = null }) {
  const fmt = String(imageFormat || 'png').toLowerCase();
  if (fmt !== 'png' && fmt !== 'jpeg' && fmt !== 'jpg') {
    throw new Error(`Unsupported still imageFormat ${JSON.stringify(imageFormat)}. Supported: png, jpeg`);
  }
  const raw = await runRattleCollect({
    sceneText,
    header: `RENDER raw ${frame} ${frame + 1}\n`,
    rattleBin,
    signal,
  });
  const expected = width * height * 3;
  if (raw.length !== expected) {
    throw new Error(`Rattle still byte count mismatch for frame ${frame}: got ${raw.length}, expected ${expected}`);
  }
  const args = [
    '-nostdin',
    '-y',
    '-loglevel',
    'error',
    '-f',
    'rawvideo',
    '-pixel_format',
    'rgb24',
    '-video_size',
    `${width}x${height}`,
    '-framerate',
    '1',
    '-i',
    'pipe:0',
    '-fflags',
    '+bitexact',
    '-flags:v',
    '+bitexact',
    '-map_metadata',
    '-1',
    '-frames:v',
    '1',
  ];
  if (fmt === 'png') args.push('-update', '1');
  else args.push('-q:v', '2', '-update', '1');
  args.push(outPath);
  await runFfmpegCommand({ ffmpegPath, args, input: raw, signal });
  const st = await fsp.stat(outPath);
  return { bytes: st.size, sha256: await sha256File(outPath), rawSha256: sha256Hex(raw), width, height, imageFormat: fmt === 'jpg' ? 'jpeg' : fmt };
}

async function renderAudioWav({ sceneText, outPath, rattleBin, signal = null }) {
  const wav = await runRattleCollect({ sceneText, header: 'RENDER audio\n', rattleBin, signal });
  if (wav.length < 44 || wav.slice(0, 4).toString('ascii') !== 'RIFF' || wav.slice(8, 12).toString('ascii') !== 'WAVE') {
    throw new Error(`Rattle RENDER audio did not produce a valid RIFF/WAVE file (got ${wav.length} bytes)`);
  }
  await fsp.writeFile(outPath, wav);
  return { bytes: wav.length, sha256: sha256Hex(wav) };
}

// ---------------------------------------------------------------------------
// Chunk result listing + progress writes
// ---------------------------------------------------------------------------

async function listChunkResults(storage, bucketName, renderId) {
  const prefix = `renders/${renderId}/chunks/`;
  let listed;
  try {
    listed = await storage.listObjects({ bucket: bucketName, prefix });
  } catch (err) {
    // One retry protects progress reads from transient listing races.
    listed = await storage.listObjects({ bucket: bucketName, prefix });
  }
  const keys = (listed.objects || [])
    .map((o) => o.key)
    .filter((k) => k.endsWith('.json'))
    .sort();
  const out = [];
  for (const key of keys) {
    const value = await storage.getJson(bucketName, key).catch(() => null);
    if (value && Number.isInteger(value.chunkIndex)) out.push(value);
  }
  out.sort((a, b) => a.chunkIndex - b.chunkIndex);
  return out;
}

async function listChunkErrors(storage, bucketName, renderId) {
  const prefix = `renders/${renderId}/errors/`;
  const listed = await storage.listObjects({ bucket: bucketName, prefix }).catch(() => ({ objects: [] }));
  const keys = (listed.objects || [])
    .map((o) => o.key)
    .filter((k) => k.endsWith('.json'))
    .sort();
  const out = [];
  for (const key of keys) {
    const value = await storage.getJson(bucketName, key).catch(() => null);
    if (value) out.push({ key, ...value });
  }
  return out;
}

async function writeCancelledProgress({ storage, bucketName, renderId, renderMeta }) {
  const progress = {
    schema: 'remotion-rattle.progress.v1',
    renderId,
    bucketName,
    storageKind: renderMeta && renderMeta.storageKind ? renderMeta.storageKind : 's3',
    done: false,
    cancelled: true,
    fatalErrorEncountered: false,
    errors: [],
    outputFile: null,
    cancelledAt: new Date().toISOString(),
  };
  await storage.putJson(bucketName, `renders/${renderId}/progress.json`, progress).catch(() => {});
  return progress;
}

async function writeFatalProgress({ storage, bucketName, renderId, renderMeta, error, webhookResult }) {
  const progress = {
    schema: 'remotion-rattle.progress.v1',
    renderId,
    bucketName,
    storageKind: renderMeta && renderMeta.storageKind ? renderMeta.storageKind : 's3',
    done: false,
    cancelled: false,
    fatalErrorEncountered: true,
    errors: [{ message: String(error && error.message ? error.message : error), at: new Date().toISOString() }],
    outputFile: null,
    doneAt: null,
    webhook: webhookResult || null,
  };
  await storage.putJson(bucketName, `renders/${renderId}/progress.json`, progress).catch(() => {});
  return progress;
}

// ---------------------------------------------------------------------------
// Finalize (concat chunks -c copy + audio mux + upload + progress + webhook)
// ---------------------------------------------------------------------------

async function finalizeRender({ storage, bucketName, storageKind = 's3', renderId, renderMeta, chunkResults, rattleBin, ffmpegPath = 'ffmpeg', workRoot, log = () => {} }) {
  const scheme = outputScheme(storageKind);
  const codecInfo = parseCodec(renderMeta.codec || 'h264', { crf: renderMeta.crf === undefined ? 18 : renderMeta.crf, pixelFormat: renderMeta.pixelFormat || 'yuv420p' });
  const outName = renderMeta.outName || defaultOutName(renderMeta.codec || 'h264');
  const outPrefix = renderMeta.outPrefix || '';
  const outputKey = `${outPrefix}renders/${renderId}/${outName}`;
  const outputFile = `${scheme}://${bucketName}/${outputKey}`;
  const expectedChunks = renderMeta.expectedChunks || (renderMeta.chunks ? renderMeta.chunks.length : chunkResults.length);
  const totalFrames = renderMeta.frameRange ? renderMeta.frameRange[1] - renderMeta.frameRange[0] : renderMeta.durationInFrames;
  const workDir = await fsp.mkdtemp(path.join(workRoot || os.tmpdir(), `rattle-finalize-${renderId.slice(0, 8)}-`));

  const webhook = renderMeta.webhook && renderMeta.webhook.url ? renderMeta.webhook : null;
  const webhookSecret = webhook ? webhook.secret || renderMeta.webhookSecret || null : null;
  const customData = webhook && webhook.customData !== undefined ? webhook.customData : null;

  const sendErrorWebhook = async (message) => {
    if (!webhook) return null;
    try {
      const delivery = await sendWebhook({
        url: webhook.url,
        secret: webhookSecret,
        event: {
          type: 'error',
          payload: {
            renderId,
            bucketName,
            storageKind,
            region: renderMeta.region || null,
            functionName: renderMeta.functionName || null,
            serviceName: renderMeta.serviceName || null,
            composition: renderMeta.composition || null,
            fatalErrorEncountered: true,
            errors: [{ message }],
            customData,
          },
        },
      });
      return { delivered: delivery.delivered, statusCode: delivery.statusCode, attempts: delivery.attempts, error: delivery.error };
    } catch (err) {
      return { delivered: false, statusCode: null, attempts: 0, error: String(err.message || err) };
    }
  };

  try {
    if (await isCancelled({ storage, bucketName, renderId })) {
      await writeCancelledProgress({ storage, bucketName, renderId, renderMeta });
      return { finalized: false, cancelled: true };
    }

    const sorted = [...chunkResults].sort((a, b) => a.chunkIndex - b.chunkIndex);
    if (sorted.length < expectedChunks) {
      return { finalized: false, ready: false, completed: sorted.length, expectedChunks };
    }
    const listLines = [];
    for (const chunk of sorted) {
      const extFromKey = path.extname(chunk.outputKey || '') || codecInfo.ext;
      const localFile = path.join(workDir, `chunk_${padIndex(chunk.chunkIndex)}${extFromKey}`);
      const obj = await storage.getObject({ bucket: bucketName, key: chunk.outputKey });
      await fsp.writeFile(localFile, obj.body);
      const escaped = localFile.replace(/'/g, "'\\''");
      listLines.push(`file '${escaped}'`);
    }
    const listPath = path.join(workDir, 'list.txt');
    await fsp.writeFile(listPath, `${listLines.join('\n')}\n`, 'utf8');

    const videoOnly = path.join(workDir, `video_only${codecInfo.ext}`);
    await runFfmpegCommand({
      ffmpegPath,
      args: ['-nostdin', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', listPath, '-c', 'copy', videoOnly],
    });

    const finalPath = path.join(workDir, `final${codecInfo.ext}`);
    let audioMuxed = false;
    if (!renderMeta.muted) {
      const audioPath = path.join(workDir, 'audio.wav');
      let audioOk = false;
      try {
        await renderAudioWav({ sceneText: renderMeta.__sceneText || '', outPath: audioPath, rattleBin });
        audioOk = (await fsp.stat(audioPath)).size >= 44;
      } catch (err) {
        log(`finalize: audio render skipped: ${err.message}`);
      }
      if (audioOk) {
        const muxArgs = ['-nostdin', '-y', '-loglevel', 'error', '-i', videoOnly, '-i', audioPath, '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'copy', ...codecInfo.audioArgs];
        if (codecInfo.faststart) muxArgs.push('-movflags', '+faststart');
        muxArgs.push(finalPath);
        await runFfmpegCommand({ ffmpegPath, args: muxArgs });
        audioMuxed = true;
      }
    }
    if (!audioMuxed) {
      const remuxArgs = ['-nostdin', '-y', '-loglevel', 'error', '-i', videoOnly, '-c', 'copy'];
      if (codecInfo.faststart) remuxArgs.push('-movflags', '+faststart');
      remuxArgs.push(finalPath);
      await runFfmpegCommand({ ffmpegPath, args: remuxArgs });
    }

    if (await isCancelled({ storage, bucketName, renderId })) {
      await writeCancelledProgress({ storage, bucketName, renderId, renderMeta });
      return { finalized: false, cancelled: true };
    }

    const finalBuf = await fsp.readFile(finalPath);
    const outputSha256 = sha256Hex(finalBuf);
    await storage.putObject({ bucket: bucketName, key: outputKey, body: finalBuf, contentType: codecInfo.contentType });

    if (await isCancelled({ storage, bucketName, renderId })) {
      await storage.deleteObject({ bucket: bucketName, key: outputKey }).catch(() => {});
      await writeCancelledProgress({ storage, bucketName, renderId, renderMeta });
      return { finalized: false, cancelled: true };
    }

    let delivery = null;
    if (webhook) {
      const event = {
        type: 'success',
        payload: {
          renderId,
          bucketName,
          storageKind,
          region: renderMeta.region || null,
          functionName: renderMeta.functionName || null,
          serviceName: renderMeta.serviceName || null,
          composition: renderMeta.composition || null,
          outputFile,
          outputKey,
          overallProgress: 1,
          renderedFrames: totalFrames,
          encodedFrames: totalFrames,
          durationInFrames: renderMeta.durationInFrames,
          customData,
          deleteAfter: renderMeta.deleteAfter || null,
        },
      };
      const res = await sendWebhook({ url: webhook.url, secret: webhookSecret, event });
      delivery = { delivered: res.delivered, statusCode: res.statusCode, attempts: res.attempts, error: res.error };
    }

    if (await isCancelled({ storage, bucketName, renderId })) {
      await storage.deleteObject({ bucket: bucketName, key: outputKey }).catch(() => {});
      await writeCancelledProgress({ storage, bucketName, renderId, renderMeta });
      return { finalized: false, cancelled: true };
    }

    const progress = {
      schema: 'remotion-rattle.progress.v1',
      renderId,
      bucketName,
      storageKind,
      done: true,
      cancelled: false,
      fatalErrorEncountered: false,
      errors: [],
      outputKey,
      outputFile,
      outputBytes: finalBuf.length,
      outputSha256,
      audioMuxed,
      doneAt: new Date().toISOString(),
      startedAt: renderMeta.startedAt || renderMeta.createdAt || null,
      renderedFrames: totalFrames,
      encodedFrames: totalFrames,
      durationInFrames: renderMeta.durationInFrames,
      chunksCompleted: sorted.length,
      expectedChunks,
      webhook: delivery,
    };
    await storage.putJson(bucketName, `renders/${renderId}/progress.json`, progress);
    return { finalized: true, outputKey, outputFile, outputBytes: finalBuf.length, outputSha256, audioMuxed, webhook: delivery };
  } catch (err) {
    const message = String(err && err.message ? err.message : err);
    const webhookResult = await sendErrorWebhook(message);
    await writeFatalProgress({ storage, bucketName, renderId, renderMeta, error: err, webhookResult });
    return { finalized: false, error: message, fatalError: true };
  } finally {
    await fsp.rm(workDir, { recursive: true, force: true }).catch(() => {});
  }
}

async function tryFinalizeIfComplete(opts) {
  const { storage, bucketName, renderId } = opts;
  const renderMeta = opts.renderMeta || (await storage.getJson(bucketName, `renders/${renderId}/render.json`));
  if (!renderMeta) return { finalized: false, reason: 'render-meta-missing' };
  const expectedChunks = renderMeta.expectedChunks || (renderMeta.chunks ? renderMeta.chunks.length : 1);
  let chunkResults = await listChunkResults(storage, bucketName, renderId);
  if (chunkResults.length < expectedChunks) {
    return { finalized: false, ready: false, completed: chunkResults.length, expectedChunks };
  }
  const lockKey = `renders/${renderId}/finalize.lock`;
  try {
    await storage.putObject({
      bucket: bucketName,
      key: lockKey,
      body: JSON.stringify({ lockedAt: new Date().toISOString(), pid: process.pid, host: os.hostname() }),
      contentType: 'application/json',
      ifNoneMatch: '*',
    });
  } catch (err) {
    if (isPreconditionFailed(err)) return { finalized: false, ready: true, alreadyLocked: true };
    throw err;
  }
  try {
    chunkResults = await listChunkResults(storage, bucketName, renderId);
    if (chunkResults.length < expectedChunks) {
      await storage.deleteObject({ bucket: bucketName, key: lockKey }).catch(() => {});
      return { finalized: false, ready: false, completed: chunkResults.length, expectedChunks };
    }
    if (await isCancelled({ storage, bucketName, renderId })) {
      await writeCancelledProgress({ storage, bucketName, renderId, renderMeta });
      return { finalized: false, cancelled: true };
    }
    // Scene text is needed for native `RENDER audio` during finalize.
    if (!renderMeta.__sceneText && renderMeta.serveUrl) {
      try {
        const scene = await readSceneText(renderMeta.serveUrl, {
          storage,
          gcsStorage: opts.gcsStorage || null,
          localGcsDir: opts.localGcsDir || null,
        });
        renderMeta.__sceneText = scene.text;
      } catch (err) {
        // Keep renderMeta without scene; audio mux will be skipped if audio cannot be rendered.
      }
    }
    return await finalizeRender({ ...opts, renderMeta, chunkResults });
  } catch (err) {
    await storage.deleteObject({ bucket: bucketName, key: lockKey }).catch(() => {});
    throw err;
  }
}

// ---------------------------------------------------------------------------
// Event handlers (called by Lambda handler and Cloud Run service)
// ---------------------------------------------------------------------------

function validateChunkEvent(event) {
  const problems = [];
  if (typeof event.renderId !== 'string' || !event.renderId.trim()) problems.push('renderId');
  const bucket = event.bucketName || event.s3Bucket || event.gcsBucket;
  if (typeof bucket !== 'string' || !bucket.trim()) problems.push('bucketName/s3Bucket/gcsBucket');
  if (!Number.isInteger(event.chunkIndex) || event.chunkIndex < 0) problems.push('chunkIndex');
  if (!Number.isInteger(event.start) || event.start < 0) problems.push('start');
  if (!Number.isInteger(event.end) || !Number.isInteger(event.start) || event.end <= event.start) problems.push('end (must be > start)');
  if (problems.length > 0) {
    throw new Error(`Invalid chunk event: missing or malformed field(s): ${problems.join(', ')}`);
  }
}

async function handleChunkEvent(opts) {
  const {
    storage,
    storageKind = 's3',
    bucketName,
    renderId,
    chunkIndex,
    start,
    end,
    serveUrl,
    composition,
    codec,
    crf,
    pixelFormat,
    memorySizeInMb,
    architecture,
    rattleBin,
    ffmpegPath = 'ffmpeg',
    workRoot,
    cancelPollMs = 200,
    workerId = `${os.hostname()}-${process.pid}`,
    log = () => {},
  } = opts;
  validateChunkEvent(opts);
  if (!storage) throw new Error('handleChunkEvent: storage is required');

  const scheme = outputScheme(storageKind);
  const workDir = path.join(workRoot || os.tmpdir(), `rattle-chunk-${renderId.slice(0, 16)}-${chunkIndex}-${process.pid}-${Date.now()}`);
  let poller = null;
  try {
    await fsp.mkdir(workDir, { recursive: true });
    if (await isCancelled({ storage, bucketName, renderId })) {
      return { ok: true, skipped: true, cancelled: true, renderId, chunkIndex };
    }

    const renderMeta = (await storage.getJson(bucketName, `renders/${renderId}/render.json`)) || null;
    if (!renderMeta) {
      const err = new Error(`Render metadata not found: renders/${renderId}/render.json in bucket ${bucketName} (deleted or never created)`);
      err.code = 'RENDER_NOT_FOUND';
      throw err;
    }
    const sceneLocation = serveUrl || renderMeta.serveUrl;
    if (!sceneLocation) throw new Error('handleChunkEvent: no serveUrl provided and render.json has none');
    const scene = await readSceneText(sceneLocation, {
      storage,
      gcsStorage: opts.gcsStorage || null,
      localGcsDir: opts.localGcsDir || null,
    });
    const { width, height, fps, durationInFrames } = scene.meta;
    if (end > durationInFrames) {
      throw new Error(`Invalid chunk event: frame range ${start}..${end} exceeds scene duration ${durationInFrames}`);
    }

    const effCodec = codec || (renderMeta && renderMeta.codec) || 'h264';
    const effCrf = crf === undefined || crf === null ? (renderMeta && renderMeta.crf !== undefined ? renderMeta.crf : 18) : crf;
    const effPixelFormat = pixelFormat || (renderMeta && renderMeta.pixelFormat) || 'yuv420p';
    const effMemory = memorySizeInMb || (renderMeta && renderMeta.memorySizeInMb) || 1024;
    const effArch = architecture || (renderMeta && renderMeta.architecture) || 'x86_64';
    const codecInfo = parseCodec(effCodec, { crf: effCrf, pixelFormat: effPixelFormat });

    if (await isCancelled({ storage, bucketName, renderId })) {
      return { ok: true, skipped: true, cancelled: true, renderId, chunkIndex };
    }

    poller = startCancelPoller({ storage, bucketName, renderId, intervalMs: cancelPollMs });
    const outPath = path.join(workDir, `chunk_${padIndex(chunkIndex)}${codecInfo.ext}`);
    const t0 = Date.now();
    let renderRes;
    try {
      renderRes = await renderRawToChunk({
        sceneText: scene.text,
        start,
        end,
        width,
        height,
        fps,
        outPath,
        codec: effCodec,
        crf: effCrf,
        pixelFormat: effPixelFormat,
        rattleBin,
        ffmpegPath,
        signal: poller.signal,
      });
    } catch (err) {
      if ((err && err.code === 'ABORTED') || poller.aborted) {
        return { ok: true, skipped: true, cancelled: true, renderId, chunkIndex };
      }
      throw err;
    } finally {
      if (poller) {
        poller.stop();
        poller = null;
      }
    }
    const durationMs = Date.now() - t0;

    if (await shouldAbortWork({ storage, bucketName, renderId })) {
      return { ok: true, skipped: true, cancelled: true, renderId, chunkIndex };
    }

    const frameCount = end - start;
    const chunkKey = `renders/${renderId}/chunks/chunk_${padIndex(chunkIndex)}_${start}_${end}${codecInfo.ext}`;
    const chunkBuf = await fsp.readFile(outPath);
    await storage.putObject({ bucket: bucketName, key: chunkKey, body: chunkBuf, contentType: codecInfo.contentType });

    const costPerWorker = {
      durationMs,
      memorySizeInMb: effMemory,
      architecture: effArch,
      accruedSoFarInUsd: lambdaComputeCost({ memorySizeInMb: effMemory, durationMs, architecture: effArch }),
    };
    const chunkResult = {
      schema: 'remotion-rattle.chunk.v1',
      renderId,
      chunkIndex,
      start,
      end,
      frames: frameCount,
      renderedFrames: frameCount,
      encodedFrames: frameCount,
      done: true,
      outputKey: chunkKey,
      outputFile: `${scheme}://${bucketName}/${chunkKey}`,
      bytes: renderRes.bytes,
      sha256: renderRes.sha256,
      rawSha256: renderRes.rawSha256,
      rawBytes: renderRes.rawBytes,
      durationMs,
      costPerWorker,
      workerId,
      storageKind,
      width,
      height,
      fps,
      codec: codecInfo.name,
      finishedAt: new Date().toISOString(),
    };
    await storage.putJson(bucketName, `renders/${renderId}/chunks/${padIndex(chunkIndex)}.json`, chunkResult);

    let finalize = null;
    try {
      finalize = await tryFinalizeIfComplete({
        storage,
        bucketName,
        storageKind,
        renderId,
        renderMeta,
        rattleBin,
        ffmpegPath,
        workRoot,
        log,
        gcsStorage: opts.gcsStorage || null,
        localGcsDir: opts.localGcsDir || null,
      });
    } catch (err) {
      log(`auto-finalize failed: ${err && err.message ? err.message : err}`);
      finalize = { finalized: false, error: String(err && err.message ? err.message : err) };
    }

    return {
      ok: true,
      renderId,
      chunkIndex,
      start,
      end,
      frames: frameCount,
      renderedFrames: frameCount,
      encodedFrames: frameCount,
      sha256: renderRes.sha256,
      rawSha256: renderRes.rawSha256,
      bytes: renderRes.bytes,
      durationMs,
      outputKey: chunkKey,
      finalized: !!(finalize && finalize.finalized),
    };
  } catch (err) {
    if (poller) poller.stop();
    // Do not resurrect artifacts for a render whose metadata was deleted.
    if (err && err.code === 'RENDER_NOT_FOUND') throw err;
    // Record the error for getRenderProgress, but only for structurally valid events.
    if (opts.renderId && bucketName && Number.isInteger(opts.chunkIndex)) {
      try {
        await storage.putJson(bucketName, `renders/${opts.renderId}/errors/chunk_${padIndex(opts.chunkIndex)}.json`, {
          message: String(err && err.message ? err.message : err),
          chunkIndex: opts.chunkIndex,
          at: new Date().toISOString(),
        });
      } catch (writeErr) {
        // best effort
      }
    }
    throw err;
  } finally {
    await fsp.rm(workDir, { recursive: true, force: true }).catch(() => {});
  }
}

async function handleFinalizeEvent(opts) {
  const { storage, storageKind = 's3', bucketName, renderId } = opts;
  if (typeof renderId !== 'string' || !renderId.trim()) throw new Error('Invalid finalize event: renderId is required');
  if (typeof bucketName !== 'string' || !bucketName.trim()) throw new Error('Invalid finalize event: bucketName is required');
  if (!storage) throw new Error('handleFinalizeEvent: storage is required');
  const renderMeta = await storage.getJson(bucketName, `renders/${renderId}/render.json`);
  if (!renderMeta) throw new Error(`Invalid finalize event: render ${renderId} not found in bucket ${bucketName}`);
  if (await isCancelled({ storage, bucketName, renderId })) {
    await writeCancelledProgress({ storage, bucketName, renderId, renderMeta });
    return { ok: true, renderId, cancelled: true, skipped: true };
  }
  const expectedChunks = renderMeta.expectedChunks || (renderMeta.chunks ? renderMeta.chunks.length : 1);
  const chunkResults = await listChunkResults(storage, bucketName, renderId);
  if (chunkResults.length < expectedChunks) {
    throw new Error(`Cannot finalize render ${renderId}: only ${chunkResults.length}/${expectedChunks} chunks complete`);
  }
  const lockKey = `renders/${renderId}/finalize.lock`;
  try {
    await storage.putObject({
      bucket: bucketName,
      key: lockKey,
      body: JSON.stringify({ lockedAt: new Date().toISOString(), pid: process.pid, host: os.hostname(), explicit: true }),
      contentType: 'application/json',
      ifNoneMatch: '*',
    });
  } catch (err) {
    if (isPreconditionFailed(err)) {
      const existing = await storage.getJson(bucketName, `renders/${renderId}/progress.json`);
      return { ok: true, renderId, alreadyFinalized: !!(existing && existing.done), outputFile: existing ? existing.outputFile || null : null };
    }
    throw err;
  }
  if (await isCancelled({ storage, bucketName, renderId })) {
    await writeCancelledProgress({ storage, bucketName, renderId, renderMeta });
    return { ok: true, renderId, cancelled: true, skipped: true };
  }
  if (!renderMeta.__sceneText && renderMeta.serveUrl) {
    try {
      const scene = await readSceneText(renderMeta.serveUrl, {
        storage,
        gcsStorage: opts.gcsStorage || null,
        localGcsDir: opts.localGcsDir || null,
      });
      renderMeta.__sceneText = scene.text;
    } catch (err) {
      // audio mux will be skipped if scene cannot be re-read
    }
  }
  const result = await finalizeRender({ ...opts, renderMeta, chunkResults });
  return { ok: !!result.finalized, renderId, ...result };
}

async function handleStillEvent(opts) {
  const { storage, storageKind = 's3', bucketName, renderId, serveUrl, frame = 0, imageFormat = 'png', rattleBin, ffmpegPath = 'ffmpeg', workRoot, composition } = opts;
  if (typeof renderId !== 'string' || !renderId.trim()) throw new Error('Invalid still event: renderId is required');
  if (typeof bucketName !== 'string' || !bucketName.trim()) throw new Error('Invalid still event: bucketName is required');
  if (typeof serveUrl !== 'string' || !serveUrl.trim()) throw new Error('Invalid still event: serveUrl is required');
  if (!Number.isInteger(frame) || frame < 0) throw new Error(`Invalid still event: frame must be a non-negative integer (got ${JSON.stringify(frame)})`);
  if (!storage) throw new Error('handleStillEvent: storage is required');
  const scheme = outputScheme(storageKind);
  const workDir = path.join(workRoot || os.tmpdir(), `rattle-still-${renderId.slice(0, 16)}-${process.pid}-${Date.now()}`);
  const fmt = String(imageFormat || 'png').toLowerCase();
  const ext = fmt === 'jpeg' || fmt === 'jpg' ? '.jpg' : '.png';
  try {
    await fsp.mkdir(workDir, { recursive: true });
    if (await isCancelled({ storage, bucketName, renderId })) {
      return { ok: true, skipped: true, cancelled: true, renderId };
    }
    const scene = await readSceneText(serveUrl, {
      storage,
      gcsStorage: opts.gcsStorage || null,
      localGcsDir: opts.localGcsDir || null,
    });
    const { width, height, durationInFrames } = scene.meta;
    if (frame >= durationInFrames) {
      throw new Error(`Invalid still event: frame ${frame} is outside composition duration ${durationInFrames}`);
    }
    const outPath = path.join(workDir, `still${ext}`);
    const res = await renderStillImage({
      sceneText: scene.text,
      frame,
      width,
      height,
      outPath,
      imageFormat: fmt,
      rattleBin,
      ffmpegPath,
    });
    const key = `renders/${renderId}/still${ext}`;
    const buf = await fsp.readFile(outPath);
    await storage.putObject({ bucket: bucketName, key, body: buf, contentType: ext === '.png' ? 'image/png' : 'image/jpeg' });
    const outputFile = `${scheme}://${bucketName}/${key}`;
    const nowIso = new Date().toISOString();
    const progress = {
      schema: 'remotion-rattle.progress.v1',
      renderId,
      bucketName,
      storageKind,
      isStill: true,
      done: true,
      cancelled: false,
      fatalErrorEncountered: false,
      errors: [],
      outputKey: key,
      outputFile,
      outputBytes: res.bytes,
      outputSha256: res.sha256,
      doneAt: nowIso,
      startedAt: opts.startedAt || nowIso,
      renderedFrames: 1,
      encodedFrames: 1,
      durationInFrames: 1,
      chunksCompleted: 1,
      expectedChunks: 1,
      frame,
      imageFormat: res.imageFormat,
      width,
      height,
      composition: composition || null,
      webhook: null,
    };
    await storage.putJson(bucketName, `renders/${renderId}/progress.json`, progress);
    return {
      ok: true,
      renderId,
      outputKey: key,
      outputFile,
      bytes: res.bytes,
      sha256: res.sha256,
      width,
      height,
      frame,
      imageFormat: res.imageFormat,
    };
  } finally {
    await fsp.rm(workDir, { recursive: true, force: true }).catch(() => {});
  }
}

async function handleDirectEvent(event, { rattleBin, ffmpegPath = 'ffmpeg', workRoot } = {}) {
  if (typeof event.scene !== 'string' || event.scene.trim().length === 0) {
    throw new Error('Invalid direct event: "scene" (.rscene text) is required');
  }
  if (!Array.isArray(event.frameRange) || event.frameRange.length !== 2) {
    throw new Error('Invalid direct event: "frameRange" must be [start, end]');
  }
  const [start, end] = event.frameRange;
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start) {
    throw new Error(`Invalid direct event: invalid frameRange ${JSON.stringify(event.frameRange)}`);
  }
  const meta = parseSceneConfig(event.scene);
  if (end > meta.durationInFrames) throw new Error(`Invalid direct event: frameRange ${start}..${end} exceeds duration ${meta.durationInFrames}`);
  const codec = event.codec || 'h264';
  const codecInfo = parseCodec(codec, { crf: event.crf === undefined ? 18 : event.crf, pixelFormat: event.pixelFormat || 'yuv420p' });
  const workDir = await fsp.mkdtemp(path.join(workRoot || os.tmpdir(), 'rattle-direct-'));
  try {
    const outPath = path.join(workDir, `direct${codecInfo.ext}`);
    const res = await renderRawToChunk({
      sceneText: event.scene,
      start,
      end,
      width: meta.width,
      height: meta.height,
      fps: meta.fps,
      outPath,
      codec,
      crf: event.crf === undefined ? 18 : event.crf,
      pixelFormat: event.pixelFormat || 'yuv420p',
      rattleBin,
      ffmpegPath,
    });
    const buf = await fsp.readFile(outPath);
    return {
      ok: true,
      frames: end - start,
      width: meta.width,
      height: meta.height,
      fps: meta.fps,
      bytes: res.bytes,
      sha256: res.sha256,
      rawSha256: res.rawSha256,
      codec: codecInfo.name,
      videoBase64: buf.toString('base64'),
    };
  } finally {
    await fsp.rm(workDir, { recursive: true, force: true }).catch(() => {});
  }
}

module.exports = {
  SUPPORTED_CODECS,
  sha256Hex,
  sha256File,
  padIndex,
  outputScheme,
  resolveRattleBinary,
  resolveFfmpegPath,
  parseCodec,
  defaultOutName,
  cancelKey,
  isCancelled,
  shouldAbortWork,
  startCancelPoller,
  renderRawToChunk,
  renderStillImage,
  renderAudioWav,
  listChunkResults,
  listChunkErrors,
  writeCancelledProgress,
  writeFatalProgress,
  finalizeRender,
  tryFinalizeIfComplete,
  handleChunkEvent,
  handleFinalizeEvent,
  handleStillEvent,
  handleDirectEvent,
};
