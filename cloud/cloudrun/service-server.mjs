// Cloud Run renderer service for @remotion-rattle/cloudrun.
//
// Runs BOTH:
//   - locally in emulator tests / dev (127.0.0.1 ephemeral port, no auth by
//     default or `authToken` option to require `Authorization: Bearer <token>`)
//   - inside the Cloud Run container (Dockerfile CMD node service-server.mjs,
//     listening $PORT on 0.0.0.0, optional AUTH_TOKEN env check, GCS backend)
//
// Endpoints:
//   GET  /healthz                       liveness
//   POST /render                        body: { type: 'chunk' | 'still' | 'finalize', ... }
//                                       chunk: renderId, bucketName, chunkIndex, start, end,
//                                              serveUrl, codec, crf, ... (runs native Rattle
//                                              + ffmpeg, uploads to GCS, auto-finalizes)
//                                       still: renderId, bucketName, serveUrl, frame, imageFormat
//                                       finalize: renderId, bucketName
//   GET  /progress?renderId=&bucketName= Remotion-shaped progress snapshot
//   POST /cancel                        body: { renderId, bucketName }
//
// Auth: when `authToken` option (or AUTH_TOKEN env) is set, every endpoint
// except /healthz requires `Authorization: Bearer <token>` and returns 401
// otherwise. Cloud Run IAM can additionally enforce ingress authentication.

import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import fsp from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const require = createRequire(import.meta.url);
const core = require('../shared/worker-core.js');
const { LocalGcsStorage, GcsStorage } = require('../shared/gcs-client.js');
const { computeProgress } = require('../shared/progress.js');

function sendJson(res, statusCode, obj, extraHeaders = {}) {
  const body = Buffer.from(JSON.stringify(obj), 'utf8');
  res.writeHead(statusCode, {
    'Content-Type': 'application/json',
    'Content-Length': String(body.length),
    ...extraHeaders,
  });
  res.end(body);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(Buffer.concat(chunks)));
    req.on('error', reject);
  });
}

function timingSafeEqualStrings(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  const ba = Buffer.from(a, 'utf8');
  const bb = Buffer.from(b, 'utf8');
  if (ba.length !== bb.length) return false;
  // crypto.timingSafeEqual via node:crypto (require ESM-compatible)
  const crypto = require('node:crypto');
  try {
    return crypto.timingSafeEqual(ba, bb);
  } catch (err) {
    return false;
  }
}

export async function createCloudRunService(options = {}) {
  const host = options.host || process.env.HOST || '127.0.0.1';
  const port = options.port === undefined ? Number(process.env.PORT || 8080) : options.port;
  const authToken = options.authToken !== undefined ? options.authToken : process.env.AUTH_TOKEN ? process.env.AUTH_TOKEN : null;
  const localGcsDir = options.localGcsDir !== undefined ? options.localGcsDir : process.env.LOCAL_GCS_DIR || null;
  const workRoot = options.workRoot !== undefined ? options.workRoot : process.env.REMOTION_WORK_ROOT || undefined;
  const rattleBin = options.rattleBin || core.resolveRattleBinary();
  const ffmpegPath = options.ffmpegPath || core.resolveFfmpegPath();
  const cancelPollMs = options.cancelPollMs || Number(process.env.REMOTION_CANCEL_POLL_MS || 200);
  const log = options.log || ((message) => console.log(JSON.stringify({ level: 'info', service: 'remotion-rattle-cloudrun', message: String(message) })));
  const region = options.region || process.env.CLOUD_RUN_REGION || null;
  const serviceName = options.serviceName || process.env.K_SERVICE || null;

  const requests = [];
  const unauthorizedRequests = [];

  function makeStorage() {
    if (localGcsDir) return new LocalGcsStorage({ rootDir: localGcsDir });
    return new GcsStorage({ projectId: process.env.GOOGLE_CLOUD_PROJECT || options.projectId || null });
  }

  async function cancelViaStorage(storage, bucketName, renderId) {
    const render = await storage.getJson(bucketName, `renders/${renderId}/render.json`);
    if (!render) return { status: 404, body: { ok: false, error: `Render not found: ${renderId}` } };
    const progressDoc = await storage.getJson(bucketName, `renders/${renderId}/progress.json`);
    if (progressDoc && progressDoc.done === true) {
      return { status: 200, body: { ok: true, renderId, cancelled: false, alreadyDone: true, timeToCancelInMs: 0 } };
    }
    const existing = await storage.getJson(bucketName, `renders/${renderId}/cancel.json`);
    if (existing && existing.cancelled) {
      return { status: 200, body: { ok: true, renderId, cancelled: true, cancelledAt: existing.cancelledAt || null, timeToCancelInMs: existing.timeToCancelInMs === undefined ? null : existing.timeToCancelInMs, alreadyCancelled: true } };
    }
    const startedAtMs = Date.parse(render.startedAt || render.createdAt || '') || Date.now();
    const doc = {
      schema: 'remotion-rattle.cancel.v1',
      renderId,
      bucketName,
      cancelled: true,
      cancelledAt: new Date().toISOString(),
      timeToCancelInMs: Math.max(0, Date.now() - startedAtMs),
    };
    await storage.putJson(bucketName, `renders/${renderId}/cancel.json`, doc);
    return { status: 200, body: { ok: true, renderId, cancelled: true, cancelledAt: doc.cancelledAt, timeToCancelInMs: doc.timeToCancelInMs } };
  }

  async function handler(req, res) {
    const rawUrl = req.url || '/';
    const qIdx = rawUrl.indexOf('?');
    const pathname = qIdx === -1 ? rawUrl : rawUrl.slice(0, qIdx);
    const query = new URLSearchParams(qIdx === -1 ? '' : rawUrl.slice(qIdx + 1));

    if (pathname === '/healthz' && req.method === 'GET') {
      return sendJson(res, 200, { ok: true, service: 'remotion-rattle-cloudrun', rattleBinary: path.basename(rattleBin) });
    }

    if (authToken) {
      const auth = req.headers.authorization || '';
      if (!timingSafeEqualStrings(auth, `Bearer ${authToken}`)) {
        unauthorizedRequests.push({ method: req.method, path: pathname, authorization: auth ? 'present-invalid' : null, at: new Date().toISOString() });
        return sendJson(res, 401, { ok: false, error: 'unauthorized', message: 'Missing or invalid Authorization: Bearer <token>' });
      }
    }

    if (pathname === '/render' && req.method === 'POST') {
      const bodyBuf = await readBody(req);
      let body = null;
      try {
        body = JSON.parse(bodyBuf.toString('utf8') || '{}');
      } catch (err) {
        return sendJson(res, 400, { ok: false, error: 'Invalid JSON body' });
      }
      requests.push({
        method: req.method,
        path: pathname,
        headers: { ...req.headers },
        body,
        at: new Date().toISOString(),
      });
      const storage = makeStorage();
      const bucketName = body.bucketName || body.gcsBucket;
      const type = body.type || 'chunk';
      const baseOpts = {
        storage,
        storageKind: 'gcs',
        bucketName,
        rattleBin,
        ffmpegPath,
        workRoot,
        cancelPollMs,
        gcsStorage: storage,
        localGcsDir,
        workerId: `cloudrun-${os.hostname()}-${process.pid}`,
        log,
      };
      try {
        if (type === 'chunk') {
          const out = await core.handleChunkEvent({
            ...baseOpts,
            renderId: body.renderId,
            chunkIndex: body.chunkIndex,
            start: body.start,
            end: body.end,
            serveUrl: body.serveUrl,
            composition: body.composition,
            codec: body.codec,
            crf: body.crf,
            pixelFormat: body.pixelFormat,
            memorySizeInMb: body.memorySizeInMb || 2048,
            architecture: body.architecture || 'x86_64',
          });
          return sendJson(res, 200, out);
        }
        if (type === 'still') {
          const out = await core.handleStillEvent({
            ...baseOpts,
            renderId: body.renderId,
            serveUrl: body.serveUrl,
            composition: body.composition,
            frame: body.frame === undefined ? 0 : body.frame,
            imageFormat: body.imageFormat || 'png',
            startedAt: new Date().toISOString(),
          });
          return sendJson(res, 200, out);
        }
        if (type === 'finalize') {
          const out = await core.handleFinalizeEvent({
            ...baseOpts,
            renderId: body.renderId,
          });
          return sendJson(res, 200, out);
        }
        return sendJson(res, 400, { ok: false, error: `Unsupported render request type: ${JSON.stringify(type)}` });
      } catch (err) {
        const message = String(err && err.message ? err.message : err);
        const status = /^Invalid /.test(message) ? 400 : 500;
        return sendJson(res, status, { ok: false, error: message });
      }
    }

    if (pathname === '/progress' && req.method === 'GET') {
      requests.push({ method: req.method, path: pathname, query: Object.fromEntries(query.entries()), headers: { ...req.headers }, at: new Date().toISOString() });
      const renderId = query.get('renderId');
      const bucketName = query.get('bucketName') || query.get('gcsBucket');
      if (!renderId || !bucketName) return sendJson(res, 400, { ok: false, error: 'renderId and bucketName query parameters are required' });
      try {
        const progress = await computeProgress({
          storage: makeStorage(),
          bucketName,
          storageKind: 'gcs',
          renderId,
          region,
          serviceName,
        });
        if (localGcsDir && progress.outputKey) {
          progress.localPath = path.join(path.resolve(localGcsDir), bucketName, progress.outputKey);
        }
        return sendJson(res, 200, progress);
      } catch (err) {
        const message = String(err && err.message ? err.message : err);
        return sendJson(res, /not found/i.test(message) ? 404 : 500, { ok: false, error: message });
      }
    }

    if (pathname === '/cancel' && req.method === 'POST') {
      const bodyBuf = await readBody(req);
      let body = null;
      try {
        body = JSON.parse(bodyBuf.toString('utf8') || '{}');
      } catch (err) {
        return sendJson(res, 400, { ok: false, error: 'Invalid JSON body' });
      }
      requests.push({ method: req.method, path: pathname, headers: { ...req.headers }, body, at: new Date().toISOString() });
      const renderId = body.renderId;
      const bucketName = body.bucketName || body.gcsBucket;
      if (!renderId || !bucketName) return sendJson(res, 400, { ok: false, error: 'renderId and bucketName are required' });
      try {
        const out = await cancelViaStorage(makeStorage(), bucketName, renderId);
        return sendJson(res, out.status, out.body);
      } catch (err) {
        return sendJson(res, 500, { ok: false, error: String(err && err.message ? err.message : err) });
      }
    }

    return sendJson(res, 404, { ok: false, error: `Not found: ${req.method} ${pathname}` });
  }

  const server = http.createServer((req, res) => {
    handler(req, res).catch((err) => {
      try {
        sendJson(res, 500, { ok: false, error: String(err && err.message ? err.message : err) });
      } catch (e) {
        // ignore
      }
    });
  });
  server.requestTimeout = 0;
  server.headersTimeout = 0;

  return new Promise((resolve, reject) => {
    server.on('error', reject);
    server.listen(port, host, () => {
      const addr = server.address();
      const browserHost = host === '0.0.0.0' || host === '::' ? '127.0.0.1' : host;
      const url = `http://${browserHost}:${addr.port}`;
      resolve({
        server,
        url,
        host,
        port: addr.port,
        authToken: authToken ? 'configured' : null,
        localGcsDir,
        rattleBin,
        requests,
        unauthorizedRequests,
        async close() {
          await new Promise((res2) => {
            server.close(() => res2());
            if (typeof server.closeAllConnections === 'function') server.closeAllConnections();
          });
        },
      });
    });
  });
}

const isMain = process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href;
if (isMain) {
  const svc = await createCloudRunService({
    host: process.env.HOST || '0.0.0.0',
    port: Number(process.env.PORT || 8080),
  });
  console.log(JSON.stringify({ level: 'info', message: 'remotion-rattle cloudrun service listening', url: svc.url, port: svc.port, auth: svc.authToken ? 'bearer' : 'none', localGcsDir: svc.localGcsDir }));
  const shutdown = async () => {
    try {
      await svc.close();
    } catch (err) {
      // ignore
    }
    process.exit(0);
  };
  process.on('SIGTERM', shutdown);
  process.on('SIGINT', shutdown);
}
