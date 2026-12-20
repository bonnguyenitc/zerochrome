'use strict';

/**
 * Rendering control plane for @remotion-rattle/cloudrun.
 *
 * Mirrors @remotion-rattle/lambda semantics over HTTP + GCS:
 *   1. renderMediaOnCloudrun validates options, reads the .rscene CONFIG from
 *      `input`/`serveUrl`, partitions [start, end) into chunks of
 *      `framesPerCloudRun` frames, writes `renders/<renderId>/render.json` to
 *      GCS and fans out HTTP POST `<serviceUrl>/render` requests (chunk worker
 *      endpoint) with `Authorization: Bearer <ID token>` (injected via
 *      getAuthToken()/accessToken; omitted only for local 127.0.0.1 emulators
 *      when no token is supplied). Returns immediately with renderId.
 *   2. Each chunk request is handled by cloud/cloudrun/service-server.mjs using
 *      the shared worker-core (native Rattle + ffmpeg + GCS upload); the last
 *      chunk auto-finalizes (concat -c copy + audio mux + webhook).
 *   3. getRenderProgress merges render.json + chunk results + progress.json +
 *      cancel.json from GCS (localGcsDir filesystem emulation or GCS JSON API),
 *      or queries `<serviceUrl>/progress` when no GCS access is configured.
 *   4. cancelRender writes `renders/<renderId>/cancel.json` (and/or calls
 *      `<serviceUrl>/cancel`); the client dispatch loop and the service worker
 *      stop remaining chunks; no success webhook is sent.
 */

const crypto = require('node:crypto');
const path = require('node:path');
const { DEFAULT_REGION } = require('./config.js');
const {
  resolveGcsStorage,
  resolveAccessToken,
  normalizeBucketName,
  isLocalUrl,
} = require('./deploy.js');
const { httpRequest, sleep } = require('../../shared/http.js');
const { readSceneText } = require('../../shared/scene.js');
const { splitFrameRange, resolveFrameRange } = require('../../shared/chunking.js');
const { computeProgress } = require('../../shared/progress.js');
const { parseCodec, isCancelled, defaultOutName } = require('../../shared/worker-core.js');
const { formatGsUri } = require('../../shared/gcs-client.js');
const { assertNonEmptyString, assertPositiveInt, assertOneOf, assertOptionalObject } = require('../../shared/validate.js');

const DEFAULT_FRAMES_PER_CLOUDRUN = 30;
const DEFAULT_CONCURRENCY = 4;
const DEFAULT_CRF = 18;
const DEFAULT_PIXEL_FORMAT = 'yuv420p';
const DEFAULT_AUDIO_CODEC = 'aac';
const DEFAULT_CODEC = 'h264';

function resolveBucket(options) {
  const bucket = options.gcsBucket || options.bucketName || options.gcsBucketName || options.bucket;
  if (!bucket) return null;
  return normalizeBucketName(bucket);
}

function sanitizeOutName(outName, codec) {
  const fallback = defaultOutName(codec);
  if (outName === undefined || outName === null) return fallback;
  const name = assertNonEmptyString('outName', outName);
  if (name.includes('..') || name.startsWith('/') || name.includes('\\')) throw new Error(`Invalid outName ${JSON.stringify(outName)}`);
  return name;
}

function normalizePrefix(prefix) {
  if (!prefix) return '';
  const s = String(prefix).replace(/^\/+/, '').replace(/\/+$/, '');
  return s ? `${s}/` : '';
}

function normalizeWebhook(webhook, webhookSecret) {
  if (webhook === undefined || webhook === null) return null;
  assertOptionalObject('webhook', webhook);
  const url = assertNonEmptyString('webhook.url', webhook.url);
  if (!/^https?:\/\//i.test(url)) throw new Error(`webhook.url must be an http(s) URL (got ${JSON.stringify(url)})`);
  const secret = webhook.secret !== undefined && webhook.secret !== null ? assertNonEmptyString('webhook.secret', webhook.secret) : webhookSecret !== undefined && webhookSecret !== null ? assertNonEmptyString('webhookSecret', webhookSecret) : null;
  return { url, secret, customData: webhook.customData === undefined ? null : webhook.customData };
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
      if (waiters.length > 0) waiters.shift()();
      else available++;
    },
  };
}

function trimSlash(url) {
  return String(url).replace(/\/+$/, '');
}

async function servicePost({ serviceUrl, path, body, token, timeoutMs = 180000 }) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  const payload = Buffer.from(JSON.stringify(body === undefined ? {} : body), 'utf8');
  const res = await httpRequest({
    method: 'POST',
    url: `${trimSlash(serviceUrl)}${path}`,
    headers,
    body: payload,
    timeoutMs,
  });
  let json = null;
  try {
    json = JSON.parse(res.body.toString('utf8'));
  } catch (err) {
    json = null;
  }
  if (res.statusCode < 200 || res.statusCode >= 300) {
    throw new Error(`Cloud Run service ${path} failed (${res.statusCode}): ${res.body.toString('utf8').slice(0, 600)}`);
  }
  return json;
}

async function fetchServiceProgress({ serviceUrl, bucketName, renderId, token }) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  const params = new URLSearchParams();
  params.set('renderId', renderId);
  if (bucketName) params.set('bucketName', bucketName);
  const res = await httpRequest({
    method: 'GET',
    url: `${trimSlash(serviceUrl)}/progress?${params.toString()}`,
    headers,
    timeoutMs: 30000,
  });
  if (res.statusCode < 200 || res.statusCode >= 300) {
    throw new Error(`Cloud Run service /progress failed (${res.statusCode}): ${res.body.toString('utf8').slice(0, 600)}`);
  }
  return JSON.parse(res.body.toString('utf8'));
}

function resolveServiceUrl(options) {
  const url = options.serviceUrl || options.cloudRunUri || options.serviceUri || null;
  return assertNonEmptyString('serviceUrl (or cloudRunUri)', url);
}

async function requireTokenForService({ options, serviceUrl }) {
  const token = await resolveAccessToken(options);
  if (!token && !isLocalUrl(serviceUrl)) {
    throw new Error(
      `Cloud Run ID token required for ${serviceUrl}: pass { getAuthToken: async () => ... } or { accessToken } (or set GOOGLE_OAUTH_ACCESS_TOKEN). ` +
        'Refusing to call a non-local Cloud Run endpoint without Authorization: Bearer <token>.'
    );
  }
  return token;
}

async function recordDispatchError(storage, bucketName, renderId, chunkIndex, err) {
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

async function renderMediaOnCloudrun(options = {}) {
  if (!options || typeof options !== 'object') throw new Error('renderMediaOnCloudrun: options object is required');
  const serviceUrl = resolveServiceUrl(options);
  const region = options.region ? assertNonEmptyString('region', options.region) : DEFAULT_REGION;
  const serveUrl = assertNonEmptyString('input (serveUrl)', options.input || options.serveUrl);
  const composition = assertNonEmptyString('composition', options.composition);
  const bucketName = resolveBucket(options);
  if (!bucketName) throw new Error('renderMediaOnCloudrun: gcsBucket (or bucketName) is required');
  const framesPerCloudRun = options.framesPerCloudRun !== undefined ? assertPositiveInt('framesPerCloudRun', options.framesPerCloudRun) : options.framesPerLambda !== undefined ? assertPositiveInt('framesPerLambda', options.framesPerLambda) : DEFAULT_FRAMES_PER_CLOUDRUN;
  const concurrency = options.concurrency !== undefined ? assertPositiveInt('concurrency', options.concurrency, { max: 1000 }) : options.maxConcurrency !== undefined ? assertPositiveInt('maxConcurrency', options.maxConcurrency, { max: 1000 }) : DEFAULT_CONCURRENCY;
  const codec = options.codec === undefined ? DEFAULT_CODEC : String(options.codec).toLowerCase();
  const crf = options.crf === undefined ? DEFAULT_CRF : options.crf;
  if (typeof crf !== 'number' || !Number.isFinite(crf) || crf < 0 || crf > 51) throw new Error(`crf must be a number between 0 and 51 (got ${JSON.stringify(options.crf)})`);
  const pixelFormat = options.pixelFormat === undefined ? DEFAULT_PIXEL_FORMAT : assertNonEmptyString('pixelFormat', options.pixelFormat);
  const audioCodec = options.audioCodec === undefined ? DEFAULT_AUDIO_CODEC : assertNonEmptyString('audioCodec', options.audioCodec);
  const muted = options.muted === undefined ? false : Boolean(options.muted);
  const privacy = options.privacy === undefined ? 'private' : assertOneOf('privacy', options.privacy, ['public', 'private']);
  const outName = sanitizeOutName(options.outName, codec);
  const outPrefix = normalizePrefix(options.outputPrefix || options.gcsOutputPrefix);
  const webhook = normalizeWebhook(options.webhook, options.webhookSecret);
  const memorySizeInMb = options.memorySizeInMb === undefined ? 2048 : assertPositiveInt('memorySizeInMb', options.memorySizeInMb, { min: 128, max: 32768 });
  const architecture = options.architecture || 'x86_64';
  parseCodec(codec, { crf, pixelFormat });

  const storage = resolveGcsStorage(options);
  const scene = await readSceneText(serveUrl, { gcsStorage: storage, localGcsDir: options.localGcsDir || options.localGcsRoot || null });
  const meta = scene.meta;
  const [frameStart, frameEnd] = resolveFrameRange({ frameRange: options.frameRange, durationInFrames: meta.durationInFrames });
  const chunks = splitFrameRange({ start: frameStart, end: frameEnd, framesPerLambda: framesPerCloudRun });
  const expectedChunks = chunks.length;
  if (expectedChunks < 1) throw new Error('frameRange produced zero chunks');

  const token = await requireTokenForService({ options, serviceUrl });
  const renderId = options.renderId || crypto.randomUUID();
  const startedAt = new Date().toISOString();
  const renderDoc = {
    schema: 'remotion-rattle.render.v1',
    renderId,
    type: 'media',
    createdAt: startedAt,
    startedAt,
    storageKind: 'gcs',
    region,
    serviceUrl,
    serviceName: options.serviceName || null,
    bucketName,
    serveUrl,
    composition,
    codec,
    crf,
    pixelFormat,
    audioCodec,
    muted,
    privacy,
    outName,
    outPrefix,
    frameRange: [frameStart, frameEnd],
    chunks,
    expectedChunks,
    framesPerCloudRun,
    framesPerLambda: framesPerCloudRun,
    concurrency,
    memorySizeInMb,
    architecture,
    width: meta.width,
    height: meta.height,
    fps: meta.fps,
    durationInFrames: meta.durationInFrames,
    webhook,
    deleteAfter: options.deleteAfter || null,
    inputProps: options.inputProps === undefined ? null : options.inputProps,
  };
  await storage.putJson(bucketName, `renders/${renderId}/render.json`, renderDoc);

  const sem = createSemaphore(concurrency);
  const dispatch = async () => {
    try {
      for (const chunk of chunks) {
        if (await isCancelled({ storage, bucketName, renderId }).catch(() => false)) break;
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
        const payload = {
          type: 'chunk',
          renderId,
          bucketName,
          gcsBucket: bucketName,
          region,
          serviceName: renderDoc.serviceName,
          chunkIndex: chunk.index,
          start: chunk.start,
          end: chunk.end,
          frames: chunk.frames,
          serveUrl,
          composition,
          codec,
          crf,
          pixelFormat,
          muted,
          expectedChunks,
          framesPerCloudRun,
          concurrency,
          memorySizeInMb,
          architecture,
        };
        Promise.resolve()
          .then(() =>
            servicePost({
              serviceUrl,
              path: '/render',
              body: payload,
              token,
            }).then((res) => {
              if (!res || res.ok !== true) throw new Error(`Cloud Run chunk ${chunk.index} returned unexpected response: ${JSON.stringify(res).slice(0, 300)}`);
              return res;
            })
          )
          .catch((err) => recordDispatchError(storage, bucketName, renderId, chunk.index, err))
          .finally(() => sem.release());
      }
    } catch (err) {
      await recordDispatchError(storage, bucketName, renderId, null, err);
    }
  };
  const background = dispatch();

  const result = {
    renderId,
    bucketName,
    gcsBucket: bucketName,
    region,
    serviceUrl,
    serviceName: renderDoc.serviceName,
    composition,
    codec,
    expectedChunks,
    framesPerCloudRun,
    concurrency,
    frameRange: [frameStart, frameEnd],
    durationInFrames: meta.durationInFrames,
    chunks,
    serveUrl,
    startedAt,
  };
  const waitOptions = {
    renderId,
    gcsBucket: bucketName,
    bucketName,
    region,
    storage,
    localGcsDir: options.localGcsDir || options.localGcsRoot || null,
    serviceUrl,
    accessToken: token,
    serviceName: renderDoc.serviceName,
  };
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
  Object.defineProperty(result, '_background', {
    enumerable: false,
    configurable: true,
    writable: false,
    value: background,
  });
  return result;
}

function attachLocalPath(progress, options, bucketName) {
  const localDir = options.localGcsDir || options.localGcsRoot || null;
  if (progress && localDir && bucketName && progress.outputKey) {
    progress.localPath = path.join(path.resolve(localDir), bucketName, progress.outputKey);
  } else if (progress) {
    progress.localPath = null;
  }
  return progress;
}

async function getRenderProgress(options = {}) {
  const renderId = assertNonEmptyString('renderId', options.renderId);
  const bucketName = resolveBucket(options);
  const hasLocalStorage = !!(options.localGcsDir || options.localGcsRoot || options.storage || options.gcsClient);
  if (bucketName && hasLocalStorage) {
    const storage = resolveGcsStorage(options);
    const progress = await computeProgress({
      storage,
      bucketName,
      storageKind: 'gcs',
      renderId,
      region: options.region || DEFAULT_REGION,
      serviceName: options.serviceName || null,
      memorySizeInMb: options.memorySizeInMb || null,
      architecture: options.architecture || null,
    });
    return attachLocalPath(progress, options, bucketName);
  }
  if (options.serviceUrl || options.cloudRunUri) {
    const serviceUrl = resolveServiceUrl(options);
    const token = await resolveAccessToken(options);
    if (token || isLocalUrl(serviceUrl)) {
      return fetchServiceProgress({ serviceUrl, bucketName, renderId, token });
    }
  }
  if (!bucketName) throw new Error('getRenderProgress: gcsBucket (or bucketName) is required when no serviceUrl is provided');
  const storage = resolveGcsStorage(options);
  const progress = await computeProgress({
    storage,
    bucketName,
    storageKind: 'gcs',
    renderId,
    region: options.region || DEFAULT_REGION,
    serviceName: options.serviceName || null,
    memorySizeInMb: options.memorySizeInMb || null,
    architecture: options.architecture || null,
  });
  return attachLocalPath(progress, options, bucketName);
}

async function waitForCompletion(options = {}) {
  const renderId = assertNonEmptyString('renderId', options.renderId);
  const pollIntervalMs = options.pollIntervalMs === undefined ? 100 : assertPositiveInt('pollIntervalMs', options.pollIntervalMs, { max: 10000 });
  const timeoutMs = options.timeoutMs === undefined ? 180000 : assertPositiveInt('timeoutMs', options.timeoutMs);
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const progress = await getRenderProgress({ ...options, renderId });
    if (typeof options.onProgress === 'function') {
      try {
        options.onProgress(progress);
      } catch (err) {
        // observer error ignored
      }
    }
    if (progress.done || progress.fatalErrorEncountered || progress.cancelled) return progress;
    if (Date.now() > deadline) {
      throw new Error(`Timed out waiting for Cloud Run render ${renderId} after ${timeoutMs}ms (overallProgress=${progress.overallProgress}, chunks=${progress.chunksCompleted}/${progress.expectedChunks})`);
    }
    await sleep(Math.min(pollIntervalMs, Math.max(1, deadline - Date.now())));
  }
}

async function cancelRender(options = {}) {
  const renderId = assertNonEmptyString('renderId', options.renderId);
  const bucketName = resolveBucket(options);
  const storageConfigured = !!(options.localGcsDir || options.localGcsRoot || options.storage || options.gcsClient);
  if (storageConfigured && bucketName) {
    const storage = resolveGcsStorage(options);
    const render = await storage.getJson(bucketName, `renders/${renderId}/render.json`);
    if (!render) throw new Error(`Render not found: ${renderId} in bucket ${bucketName}`);
    const progressDoc = await storage.getJson(bucketName, `renders/${renderId}/progress.json`);
    if (progressDoc && progressDoc.done === true) {
      return { renderId, bucketName, gcsBucket: bucketName, cancelled: false, alreadyDone: true, timeToCancelInMs: 0, reason: 'render-already-done' };
    }
    const existing = await storage.getJson(bucketName, `renders/${renderId}/cancel.json`);
    if (existing && existing.cancelled) {
      return { renderId, bucketName, gcsBucket: bucketName, cancelled: true, cancelledAt: existing.cancelledAt || null, timeToCancelInMs: existing.timeToCancelInMs === undefined ? null : existing.timeToCancelInMs, alreadyCancelled: true };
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
    return { renderId, bucketName, gcsBucket: bucketName, cancelled: true, cancelledAt: doc.cancelledAt, timeToCancelInMs };
  }
  if (options.serviceUrl || options.cloudRunUri) {
    const serviceUrl = resolveServiceUrl(options);
    const token = await requireTokenForService({ options, serviceUrl });
    if (!bucketName) throw new Error('cancelRender: gcsBucket (or bucketName) is required');
    const res = await servicePost({ serviceUrl, path: '/cancel', body: { renderId, bucketName, gcsBucket: bucketName }, token });
    return { renderId, bucketName, gcsBucket: bucketName, ...res };
  }
  throw new Error('cancelRender: provide localGcsDir/storage (GCS direct mode) or serviceUrl');
}

async function deleteRender(options = {}) {
  const renderId = assertNonEmptyString('renderId', options.renderId);
  const bucketName = resolveBucket(options);
  if (!bucketName) throw new Error('deleteRender: gcsBucket (or bucketName) is required');
  const storage = resolveGcsStorage(options);
  const render = await storage.getJson(bucketName, `renders/${renderId}/render.json`);
  if (!render) return { renderId, bucketName, gcsBucket: bucketName, deleted: 0, keys: [] };
  const progressDoc = await storage.getJson(bucketName, `renders/${renderId}/progress.json`);
  let cancelled = false;
  if (!(progressDoc && progressDoc.done === true)) {
    try {
      const cancelRes = await cancelRender({ ...options, renderId, bucketName, localGcsDir: options.localGcsDir, storage });
      cancelled = !!cancelRes.cancelled;
    } catch (err) {
      // best effort
    }
  }
  const prefixes = [`renders/${renderId}/`];
  if (render.outPrefix) prefixes.push(`${render.outPrefix}renders/${renderId}/`);
  // Delete render.json first (in-flight workers observe deletion) and cancel.json last.
  const metaKey = `renders/${renderId}/render.json`;
  const deletedKeys = [];
  await storage.deleteObject({ bucket: bucketName, key: metaKey }).catch(() => {});
  deletedKeys.push(metaKey);
  const keys = [];
  for (const prefix of prefixes) {
    const listed = await storage.listObjects({ bucket: bucketName, prefix });
    for (const obj of listed.objects || []) keys.push(obj.key);
  }
  const cancelKey = `renders/${renderId}/cancel.json`;
  const uniqueKeys = Array.from(new Set(keys)).filter((k) => k !== metaKey).sort((a, b) => (a === cancelKey ? 1 : b === cancelKey ? -1 : a < b ? -1 : a > b ? 1 : 0));
  for (const key of uniqueKeys) {
    await storage.deleteObject({ bucket: bucketName, key });
    deletedKeys.push(key);
  }
  return { renderId, bucketName, gcsBucket: bucketName, cancelled, deleted: deletedKeys.length, keys: deletedKeys };
}

async function renderStillOnCloudrun(options = {}) {
  const serviceUrl = resolveServiceUrl(options);
  const region = options.region ? assertNonEmptyString('region', options.region) : DEFAULT_REGION;
  const serveUrl = assertNonEmptyString('input (serveUrl)', options.input || options.serveUrl);
  const composition = assertNonEmptyString('composition', options.composition);
  const bucketName = resolveBucket(options);
  if (!bucketName) throw new Error('renderStillOnCloudrun: gcsBucket (or bucketName) is required');
  const frame = options.frame === undefined ? 0 : options.frame;
  if (!Number.isInteger(frame) || frame < 0) throw new Error(`frame must be a non-negative integer (got ${JSON.stringify(options.frame)})`);
  const rawFormat = String(options.imageFormat || options.codec || 'png').toLowerCase();
  const imageFormat = rawFormat === 'jpg' ? 'jpeg' : rawFormat;
  if (imageFormat !== 'png' && imageFormat !== 'jpeg') throw new Error(`renderStillOnCloudrun imageFormat must be "png" or "jpeg" (got ${JSON.stringify(rawFormat)})`);
  const storage = resolveGcsStorage(options);
  const scene = await readSceneText(serveUrl, { gcsStorage: storage, localGcsDir: options.localGcsDir || options.localGcsRoot || null });
  const meta = scene.meta;
  if (frame >= meta.durationInFrames) throw new Error(`frame ${frame} is outside composition duration (${meta.durationInFrames} frames)`);
  const token = await requireTokenForService({ options, serviceUrl });
  const renderId = options.renderId || crypto.randomUUID();
  const startedAt = new Date().toISOString();
  const renderDoc = {
    schema: 'remotion-rattle.render.v1',
    renderId,
    type: 'still',
    isStill: true,
    createdAt: startedAt,
    startedAt,
    storageKind: 'gcs',
    region,
    serviceUrl,
    serviceName: options.serviceName || null,
    bucketName,
    serveUrl,
    composition,
    frame,
    imageFormat,
    width: meta.width,
    height: meta.height,
    fps: meta.fps,
    durationInFrames: 1,
    frameRange: [frame, frame + 1],
    expectedChunks: 1,
    chunks: [],
    privacy: options.privacy || 'private',
    webhook: null,
  };
  await storage.putJson(bucketName, `renders/${renderId}/render.json`, renderDoc);
  const res = await servicePost({
    serviceUrl,
    path: '/render',
    body: {
      type: 'still',
      renderId,
      bucketName,
      gcsBucket: bucketName,
      region,
      serveUrl,
      composition,
      frame,
      imageFormat,
    },
    token,
  });
  if (!res || res.ok !== true) throw new Error(`renderStillOnCloudrun service returned unexpected response: ${JSON.stringify(res).slice(0, 400)}`);
  const progress = await getRenderProgress({
    ...options,
    renderId,
    gcsBucket: bucketName,
    bucketName,
    serviceUrl,
    accessToken: token,
  });
  return {
    renderId,
    bucketName,
    gcsBucket: bucketName,
    region,
    serviceUrl,
    composition,
    frame,
    imageFormat,
    outputFile: progress.outputFile,
    outputKey: progress.outputKey,
    url: progress.outputFile,
    gsUri: progress.outputFile,
    localPath: progress.localPath || null,
    width: progress.width,
    height: progress.height,
    bytes: res.bytes,
    sha256: res.sha256,
    progress,
  };
}

module.exports = {
  DEFAULT_FRAMES_PER_CLOUDRUN,
  renderMediaOnCloudrun,
  renderStillOnCloudrun,
  getRenderProgress,
  waitForCompletion,
  cancelRender,
  deleteRender,
  fetchServiceProgress,
  servicePost,
};
