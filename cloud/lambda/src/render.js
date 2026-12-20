'use strict';

/**
 * Rendering control plane for @remotion-rattle/lambda.
 *
 * Architecture (mirrors Remotion Lambda):
 *   1. renderMediaOnLambda validates inputs, reads composition metadata from
 *      serveUrl, deterministically partitions [start, end) into chunks
 *      (framesPerLambda), writes `renders/<renderId>/render.json`, then fans
 *      out one async Lambda invocation per chunk (`type: 'chunk'`) and returns
 *      immediately with a renderId.
 *   2. Each chunk worker (runtime/handler.js -> shared/worker-core.js) runs the
 *      real native Rattle binary + ffmpeg, uploads its chunk MP4, writes
 *      `renders/<renderId>/chunks/<idx>.json`; the LAST chunk to finish
 *      acquires the `finalize.lock` and finalizes (concat -c copy + audio mux,
 *      upload final MP4, progress done:true, signed webhook).
 *   3. getRenderProgress merges render.json + chunk results + progress.json +
 *      cancel.json into a Remotion-shaped progress snapshot.
 *   4. cancelRender writes `renders/<renderId>/cancel.json`; workers poll this
 *      marker before/during/after rendering and finalize suppresses success
 *      webhooks + output when cancelled.
 *
 * Transport selection for chunk invocation:
 *   - options.invokeWorker / options.emulator.invokeWorker  -> direct local
 *     function calls (bounded by maxLambdaConcurrency)
 *   - options.client (has .invoke) or { endpoint | emulatorUrl } -> real
 *     SigV4-signed Lambda Invoke REST calls (works against the local AWS
 *     emulator or real AWS)
 * No implicit live AWS call is possible without credentials (S3/aws clients
 * throw when credentials are missing).
 */

const crypto = require('node:crypto');
const {
  DEFAULT_REGION,
  DEFAULT_MEMORY_SIZE_IN_MB,
  DEFAULT_TIMEOUT_IN_SECONDS,
  DEFAULT_FRAMES_PER_LAMBDA,
  DEFAULT_MAX_LAMBDA_CONCURRENCY,
  DEFAULT_CRF,
  DEFAULT_PIXEL_FORMAT,
  DEFAULT_AUDIO_CODEC,
  DEFAULT_CODEC,
  DEFAULT_PRIVACY,
} = require('./config.js');
const { resolveS3Storage } = require('./deploy.js');
const { LambdaClient } = require('./aws.js');
const { readSceneText } = require('../../shared/scene.js');
const { splitFrameRange, resolveFrameRange } = require('../../shared/chunking.js');
const { computeProgress } = require('../../shared/progress.js');
const { parseCodec, isCancelled, defaultOutName } = require('../../shared/worker-core.js');
const { sleep } = require('../../shared/http.js');
const { assertNonEmptyString, assertPositiveInt, assertOneOf, assertOptionalObject } = require('../../shared/validate.js');

function resolveOutputBucket(options) {
  const bucket = options.bucketName || options.s3OutputBucket || options.s3Bucket || options.gcsBucket;
  return assertNonEmptyString('bucketName (or s3OutputBucket)', bucket);
}

function resolveEndpoint(options) {
  return options.endpoint || options.emulatorUrl || options.awsEndpoint || (options.emulator && (options.emulator.url || options.emulator.endpoint)) || null;
}

function resolveCredentials(options) {
  return options.credentials || (options.emulator && options.emulator.credentials) || null;
}

function sanitizeOutName(outName, codec) {
  const fallback = defaultOutName(codec);
  if (outName === undefined || outName === null) return fallback;
  const name = assertNonEmptyString('outName', outName);
  if (name.includes('..') || name.startsWith('/') || name.includes('\\')) {
    throw new Error(`Invalid outName ${JSON.stringify(outName)}: must be a relative file name inside the render output directory`);
  }
  return name;
}

function normalizePrefix(prefix) {
  if (prefix === undefined || prefix === null || prefix === '') return '';
  const s = String(prefix).replace(/^\/+/, '').replace(/\/+$/, '');
  return s ? `${s}/` : '';
}

function normalizeWebhook(webhook, webhookSecret) {
  if (webhook === undefined || webhook === null) return null;
  assertOptionalObject('webhook', webhook);
  const url = assertNonEmptyString('webhook.url', webhook.url);
  if (!/^https?:\/\//i.test(url)) throw new Error(`webhook.url must be an http(s) URL (got ${JSON.stringify(url)})`);
  const secret = webhook.secret !== undefined && webhook.secret !== null ? assertNonEmptyString('webhook.secret', webhook.secret) : webhookSecret !== undefined && webhookSecret !== null ? assertNonEmptyString('webhookSecret', webhookSecret) : null;
  return {
    url,
    secret,
    customData: webhook.customData === undefined ? null : webhook.customData,
  };
}

function createSemaphore(limit) {
  let available = limit;
  const waiters = [];
  return {
    acquire() {
      if (available > 0) {
        available--;
        return Promise.resolve();
      }
      return new Promise((resolve) => waiters.push(resolve));
    },
    release() {
      if (waiters.length > 0) {
        const next = waiters.shift();
        next();
      } else {
        available++;
      }
    },
  };
}

async function recordWorkerError(storage, bucketName, renderId, chunkIndex, err) {
  const key = `renders/${renderId}/errors/${Number.isInteger(chunkIndex) ? `chunk_${String(chunkIndex).padStart(3, '0')}` : 'dispatch'}.json`;
  try {
    await storage.putJson(bucketName, key, {
      message: String(err && err.message ? err.message : err),
      chunkIndex: Number.isInteger(chunkIndex) ? chunkIndex : null,
      at: new Date().toISOString(),
    });
  } catch (writeErr) {
    // best effort
  }
}

function launchFanOut({ storage, bucketName, renderId, functionName, region, chunks, payloadBase, maxLambdaConcurrency, invokeWorker, client }) {
  const sem = createSemaphore(maxLambdaConcurrency);
  const dispatchOne = async (chunk) => {
    const payload = {
      ...payloadBase,
      chunkIndex: chunk.index,
      start: chunk.start,
      end: chunk.end,
      frames: chunk.frames,
    };
    if (invokeWorker) {
      return invokeWorker(payload);
    }
    const res = await client.invoke({ functionName, payload, invocationType: 'Event' });
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new Error(`Lambda async invoke failed (${res.statusCode}) for chunk ${chunk.index}: ${res.text().slice(0, 500)}`);
    }
    return resultToJson(res);
  };

  const run = async () => {
    try {
      for (const chunk of chunks) {
        if (invokeWorker && (await isCancelled({ storage, bucketName, renderId }).catch(() => false))) {
          break;
        }
        await sem.acquire();
        let cancelledNow = false;
        try {
          cancelledNow = await isCancelled({ storage, bucketName, renderId });
        } catch (err) {
          cancelledNow = false;
        }
        if (cancelledNow) {
          sem.release();
          break;
        }
        Promise.resolve()
          .then(() => dispatchOne(chunk))
          .catch((err) => recordWorkerError(storage, bucketName, renderId, chunk.index, err))
          .finally(() => sem.release());
      }
    } catch (err) {
      await recordWorkerError(storage, bucketName, renderId, null, err);
    }
  };
  // Fire and forget (async render semantics). Callers wait via waitForCompletion.
  run().catch(() => {});
}

function resultToJson(res) {
  if (!res) return null;
  if (typeof res.json === 'function') {
    try {
      return res.json();
    } catch (err) {
      return null;
    }
  }
  if (res.body) {
    try {
      return JSON.parse(Buffer.isBuffer(res.body) ? res.body.toString('utf8') : String(res.body));
    } catch (err) {
      return null;
    }
  }
  return res;
}

async function renderMediaOnLambda(options = {}) {
  if (!options || typeof options !== 'object') throw new Error('renderMediaOnLambda: options object is required');
  const region = options.region ? assertNonEmptyString('region', options.region) : DEFAULT_REGION;
  const functionName = assertNonEmptyString('functionName', options.functionName);
  const serveUrl = assertNonEmptyString('serveUrl', options.serveUrl);
  const composition = assertNonEmptyString('composition', options.composition);
  const bucketName = resolveOutputBucket(options);
  const framesPerLambda = options.framesPerLambda === undefined ? DEFAULT_FRAMES_PER_LAMBDA : assertPositiveInt('framesPerLambda', options.framesPerLambda);
  const maxLambdaConcurrency = options.maxLambdaConcurrency !== undefined ? assertPositiveInt('maxLambdaConcurrency', options.maxLambdaConcurrency) : options.maxConcurrency !== undefined ? assertPositiveInt('maxConcurrency', options.maxConcurrency) : DEFAULT_MAX_LAMBDA_CONCURRENCY;
  const concurrency = options.concurrency === undefined ? 1 : assertPositiveInt('concurrency', options.concurrency, { max: 1000 });
  const codec = options.codec === undefined ? DEFAULT_CODEC : String(options.codec).toLowerCase();
  const crf = options.crf === undefined ? DEFAULT_CRF : options.crf;
  if (typeof crf !== 'number' || !Number.isFinite(crf) || crf < 0 || crf > 51) {
    throw new Error(`crf must be a number between 0 and 51 (got ${JSON.stringify(options.crf)})`);
  }
  const pixelFormat = options.pixelFormat === undefined ? DEFAULT_PIXEL_FORMAT : assertNonEmptyString('pixelFormat', options.pixelFormat);
  const audioCodec = options.audioCodec === undefined ? DEFAULT_AUDIO_CODEC : assertNonEmptyString('audioCodec', options.audioCodec);
  const muted = options.muted === undefined ? false : Boolean(options.muted);
  const privacy = options.privacy === undefined ? DEFAULT_PRIVACY : assertOneOf('privacy', options.privacy, ['public', 'private']);
  const outName = sanitizeOutName(options.outName, codec);
  const outPrefix = normalizePrefix(options.s3OutputPrefix);
  const webhook = normalizeWebhook(options.webhook, options.webhookSecret);
  const memorySizeInMb = options.memorySizeInMb === undefined ? DEFAULT_MEMORY_SIZE_IN_MB : assertPositiveInt('memorySizeInMb', options.memorySizeInMb, { min: 128, max: 10240 });
  const timeoutInSeconds = options.timeoutInSeconds === undefined ? DEFAULT_TIMEOUT_IN_SECONDS : assertPositiveInt('timeoutInSeconds', options.timeoutInSeconds, { min: 1, max: 900 });
  const architecture = options.architecture || 'x86_64';
  assertOneOf('architecture', architecture, ['x86_64', 'arm64']);
  // Validate codec eagerly (throws on unsupported codec).
  parseCodec(codec, { crf, pixelFormat });

  if (options.local === true && !(options.invokeWorker || (options.emulator && options.emulator.invokeWorker)) && !options.storage && !options.emulator && !resolveEndpoint(options) && !options.credentials && !process.env.AWS_ACCESS_KEY_ID) {
    throw new Error(
      'renderMediaOnLambda local: true requires a local emulator. Pass { emulator: await startLambdaEmulator() }, { invokeWorker }, or an explicit { endpoint, credentials } / { storage }.'
    );
  }
  const storage = resolveS3Storage(options, region);
  // Resolve scene metadata client-side (validates serveUrl reachability and
  // composition CONFIG) before writing render metadata or dispatching work.
  const scene = await readSceneText(serveUrl, { storage });
  const meta = scene.meta;
  const [frameStart, frameEnd] = resolveFrameRange({ frameRange: options.frameRange, durationInFrames: meta.durationInFrames });
  const chunks = splitFrameRange({ start: frameStart, end: frameEnd, framesPerLambda });
  const expectedChunks = chunks.length;
  if (expectedChunks < 1) throw new Error('frameRange produced zero chunks');

  const renderId = options.renderId || crypto.randomUUID();
  const startedAt = new Date().toISOString();
  const renderDoc = {
    schema: 'remotion-rattle.render.v1',
    renderId,
    type: 'media',
    createdAt: startedAt,
    startedAt,
    region,
    functionName,
    bucketName,
    storageKind: 's3',
    serveUrl,
    composition,
    codec,
    crf,
    pixelFormat,
    audioCodec,
    muted,
    privacy,
    outName,
    outPrefix: outPrefix,
    frameRange: [frameStart, frameEnd],
    chunks,
    expectedChunks,
    framesPerLambda,
    concurrency,
    maxLambdaConcurrency,
    memorySizeInMb,
    timeoutInSeconds,
    architecture,
    width: meta.width,
    height: meta.height,
    fps: meta.fps,
    durationInFrames: meta.durationInFrames,
    webhook,
    deleteAfter: options.deleteAfter || null,
    downloadBehavior: options.downloadBehavior || null,
    inputProps: options.inputProps === undefined ? null : options.inputProps,
  };
  await storage.putJson(bucketName, `renders/${renderId}/render.json`, renderDoc);

  const invokeWorker = options.invokeWorker || (options.emulator && typeof options.emulator.invokeWorker === 'function' ? options.emulator.invokeWorker : null) || null;
  const endpoint = resolveEndpoint(options);
  const credentials = resolveCredentials(options);
  const client = options.client || (invokeWorker ? null : new LambdaClient({ region, endpoint, credentials }));

  const payloadBase = {
    type: 'chunk',
    renderId,
    bucketName,
    s3Bucket: bucketName,
    region,
    functionName,
    serveUrl,
    composition,
    codec,
    crf,
    pixelFormat,
    audioCodec,
    muted,
    expectedChunks,
    framesPerLambda,
    maxLambdaConcurrency,
    memorySizeInMb,
    timeoutInSeconds,
    architecture,
    storageKind: 's3',
  };

  launchFanOut({
    storage,
    bucketName,
    renderId,
    functionName,
    region,
    chunks,
    payloadBase,
    maxLambdaConcurrency,
    invokeWorker,
    client,
  });

  const result = {
    renderId,
    bucketName,
    region,
    functionName,
    composition,
    codec,
    expectedChunks,
    framesPerLambda,
    maxLambdaConcurrency,
    frameRange: [frameStart, frameEnd],
    durationInFrames: meta.durationInFrames,
    chunks,
    serveUrl,
    startedAt,
  };
  const waitOptions = { renderId, bucketName, region, storage, endpoint, credentials, emulator: options.emulator || null };
  Object.defineProperty(result, 'waitForCompletion', {
    enumerable: false,
    configurable: true,
    writable: false,
    value: (waitOpts = {}) => waitForCompletion({ ...waitOptions, ...waitOpts }),
  });
  Object.defineProperty(result, 'wait', {
    enumerable: false,
    configurable: true,
    writable: false,
    value: (waitOpts = {}) => waitForCompletion({ ...waitOptions, ...waitOpts }),
  });
  return result;
}

async function getRenderProgress(options = {}) {
  const renderId = assertNonEmptyString('renderId', options.renderId);
  const bucketName = resolveOutputBucket(options);
  const region = options.region || DEFAULT_REGION;
  const storage = resolveS3Storage(options, region);
  return computeProgress({
    storage,
    bucketName,
    storageKind: 's3',
    renderId,
    region,
    functionName: options.functionName || null,
    memorySizeInMb: options.memorySizeInMb || null,
    architecture: options.architecture || null,
  });
}

async function waitForCompletion(options = {}) {
  const renderId = assertNonEmptyString('renderId', options.renderId);
  const bucketName = resolveOutputBucket(options);
  const pollIntervalMs = options.pollIntervalMs === undefined ? 100 : assertPositiveInt('pollIntervalMs', options.pollIntervalMs, { max: 10000 });
  const timeoutMs = options.timeoutMs === undefined ? 180000 : assertPositiveInt('timeoutMs', options.timeoutMs);
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const progress = await getRenderProgress({ ...options, renderId, bucketName });
    if (typeof options.onProgress === 'function') {
      try {
        options.onProgress(progress);
      } catch (err) {
        // observer errors must not break waiting
      }
    }
    if (progress.done || progress.fatalErrorEncountered || progress.cancelled) return progress;
    if (Date.now() > deadline) {
      throw new Error(`Timed out waiting for render ${renderId} after ${timeoutMs}ms (overallProgress=${progress.overallProgress}, chunks=${progress.chunksCompleted}/${progress.expectedChunks})`);
    }
    await sleep(Math.min(pollIntervalMs, Math.max(1, deadline - Date.now())));
  }
}

async function cancelRender(options = {}) {
  const renderId = assertNonEmptyString('renderId', options.renderId);
  const bucketName = resolveOutputBucket(options);
  const region = options.region || DEFAULT_REGION;
  const storage = resolveS3Storage(options, region);
  const render = await storage.getJson(bucketName, `renders/${renderId}/render.json`);
  if (!render) throw new Error(`Render not found: ${renderId} in bucket ${bucketName}`);
  const progressDoc = await storage.getJson(bucketName, `renders/${renderId}/progress.json`);
  if (progressDoc && progressDoc.done === true) {
    return { renderId, bucketName, cancelled: false, alreadyDone: true, timeToCancelInMs: 0, reason: 'render-already-done' };
  }
  const existing = await storage.getJson(bucketName, `renders/${renderId}/cancel.json`);
  if (existing && existing.cancelled) {
    return { renderId, bucketName, cancelled: true, cancelledAt: existing.cancelledAt || null, timeToCancelInMs: existing.timeToCancelInMs === undefined ? null : existing.timeToCancelInMs, alreadyCancelled: true };
  }
  const startedAtMs = Date.parse(render.startedAt || render.createdAt || '') || Date.now();
  const timeToCancelInMs = Math.max(0, Date.now() - startedAtMs);
  const doc = {
    schema: 'remotion-rattle.cancel.v1',
    renderId,
    bucketName,
    cancelled: true,
    cancelledAt: new Date().toISOString(),
    timeToCancelInMs,
  };
  await storage.putJson(bucketName, `renders/${renderId}/cancel.json`, doc);
  return { renderId, bucketName, cancelled: true, cancelledAt: doc.cancelledAt, timeToCancelInMs };
}

async function deleteRender(options = {}) {
  const renderId = assertNonEmptyString('renderId', options.renderId);
  const bucketName = resolveOutputBucket(options);
  const region = options.region || DEFAULT_REGION;
  const storage = resolveS3Storage(options, region);
  const render = await storage.getJson(bucketName, `renders/${renderId}/render.json`);
  if (!render) return { renderId, bucketName, deleted: 0, keys: [] };
  const progressDoc = await storage.getJson(bucketName, `renders/${renderId}/progress.json`);
  let cancelled = false;
  if (!(progressDoc && progressDoc.done === true)) {
    try {
      const cancelRes = await cancelRender({ ...options, renderId, bucketName });
      cancelled = !!cancelRes.cancelled;
    } catch (err) {
      // best effort cancel before delete
    }
  }
  const prefixes = [`renders/${renderId}/`];
  if (render.outPrefix) prefixes.push(`${render.outPrefix}renders/${renderId}/`);
  // Delete render.json FIRST so in-flight workers observe that the render is
  // gone and cannot resurrect objects; delete cancel.json LAST.
  const metaKey = `renders/${renderId}/render.json`;
  const deletedKeys = [];
  await storage.deleteObject({ bucket: bucketName, key: metaKey }).catch(() => {});
  deletedKeys.push(metaKey);
  const keys = [];
  for (const prefix of prefixes) {
    const listed = await storage.listObjects({ bucket: bucketName, prefix });
    for (const obj of listed.objects || []) keys.push(obj.key);
  }
  const uniqueKeys = Array.from(new Set(keys)).filter((k) => k !== metaKey);
  const cancelKey = `renders/${renderId}/cancel.json`;
  uniqueKeys.sort((a, b) => (a === cancelKey ? 1 : b === cancelKey ? -1 : a < b ? -1 : a > b ? 1 : 0));
  for (const key of uniqueKeys) {
    await storage.deleteObject({ bucket: bucketName, key });
    deletedKeys.push(key);
  }
  return { renderId, bucketName, cancelled, deleted: deletedKeys.length, keys: deletedKeys };
}

async function renderStillOnLambda(options = {}) {
  const region = options.region ? assertNonEmptyString('region', options.region) : DEFAULT_REGION;
  const functionName = assertNonEmptyString('functionName', options.functionName);
  const serveUrl = assertNonEmptyString('serveUrl', options.serveUrl);
  const composition = assertNonEmptyString('composition', options.composition);
  const bucketName = resolveOutputBucket(options);
  const frame = options.frame === undefined ? 0 : options.frame;
  if (!Number.isInteger(frame) || frame < 0) throw new Error(`frame must be a non-negative integer (got ${JSON.stringify(options.frame)})`);
  const rawFormat = String(options.imageFormat || options.codec || 'png').toLowerCase();
  const imageFormat = rawFormat === 'jpg' ? 'jpeg' : rawFormat;
  if (imageFormat !== 'png' && imageFormat !== 'jpeg') {
    throw new Error(`renderStillOnLambda imageFormat must be "png" or "jpeg" (got ${JSON.stringify(rawFormat)})`);
  }
  const storage = resolveS3Storage(options, region);
  const scene = await readSceneText(serveUrl, { storage });
  const meta = scene.meta;
  if (frame >= meta.durationInFrames) {
    throw new Error(`frame ${frame} is outside composition duration (${meta.durationInFrames} frames)`);
  }
  const renderId = options.renderId || crypto.randomUUID();
  const startedAt = new Date().toISOString();
  const renderDoc = {
    schema: 'remotion-rattle.render.v1',
    renderId,
    type: 'still',
    createdAt: startedAt,
    startedAt,
    region,
    functionName,
    bucketName,
    storageKind: 's3',
    serveUrl,
    composition,
    frame,
    imageFormat,
    width: meta.width,
    height: meta.height,
    fps: meta.fps,
    durationInFrames: meta.durationInFrames,
    memorySizeInMb: options.memorySizeInMb || DEFAULT_MEMORY_SIZE_IN_MB,
    timeoutInSeconds: options.timeoutInSeconds || DEFAULT_TIMEOUT_IN_SECONDS,
    architecture: options.architecture || 'x86_64',
    privacy: options.privacy || DEFAULT_PRIVACY,
  };
  await storage.putJson(bucketName, `renders/${renderId}/render.json`, renderDoc);
  const payload = {
    type: 'still',
    renderId,
    bucketName,
    s3Bucket: bucketName,
    region,
    functionName,
    serveUrl,
    composition,
    frame,
    imageFormat,
    width: meta.width,
    height: meta.height,
    fps: meta.fps,
    memorySizeInMb: renderDoc.memorySizeInMb,
    storageKind: 's3',
  };
  const invokeWorker = options.invokeWorker || (options.emulator && options.emulator.invokeWorker) || null;
  let result;
  if (invokeWorker) {
    result = await invokeWorker(payload);
  } else {
    const endpoint = resolveEndpoint(options);
    const credentials = resolveCredentials(options);
    const client = options.client || new LambdaClient({ region, endpoint, credentials });
    const res = await client.invoke({ functionName, payload, invocationType: 'RequestResponse' });
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new Error(`renderStillOnLambda sync invoke failed (${res.statusCode}): ${res.text().slice(0, 500)}`);
    }
    const fnError = res.headers['x-amz-function-error'];
    const parsed = resultToJson(res);
    if (fnError) {
      const message = parsed && parsed.errorMessage ? parsed.errorMessage : `Lambda function error (${fnError})`;
      throw new Error(`renderStillOnLambda worker failed: ${message}`);
    }
    if (!parsed || parsed.ok !== true) {
      throw new Error(`renderStillOnLambda worker returned unexpected response: ${res.text().slice(0, 500)}`);
    }
    result = parsed;
  }
  if (!result || result.ok !== true) throw new Error(`renderStillOnLambda worker did not complete: ${JSON.stringify(result)}`);
  const progress = await getRenderProgress({ ...options, renderId, bucketName, region });
  return {
    renderId,
    bucketName,
    region,
    functionName,
    composition,
    frame,
    imageFormat,
    outputFile: progress.outputFile,
    outputKey: progress.outputKey,
    url: progress.outputFile,
    width: progress.width,
    height: progress.height,
    bytes: result.bytes,
    sha256: result.sha256,
    progress,
  };
}

module.exports = {
  renderMediaOnLambda,
  renderStillOnLambda,
  getRenderProgress,
  waitForCompletion,
  cancelRender,
  deleteRender,
  resolveOutputBucket,
  resolveEndpoint,
  resolveCredentials,
};
