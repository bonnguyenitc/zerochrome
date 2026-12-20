'use strict';

/**
 * AWS Lambda worker handler for @remotion-rattle/lambda.
 *
 * Works in BOTH runtime modes:
 *   - provided.al2023 custom runtime: runtime.mjs polls the Lambda Runtime API
 *     and calls this handler(event, context)
 *   - nodejs22.x managed runtime: zip root index.js re-exports this handler
 *
 * Supported event types:
 *   { type: 'chunk', renderId, bucketName|s3Bucket, chunkIndex, start, end,
 *     serveUrl?, composition?, codec?, crf?, pixelFormat?, memorySizeInMb?,
 *     architecture?, maxLambdaConcurrency? }
 *       -> renders one frame-range chunk with native Rattle + ffmpeg, uploads
 *          chunk MP4 to S3, writes renders/<id>/chunks/<idx>.json, auto-
 *          finalizes when the last chunk completes.
 *   { type: 'finalize', renderId, bucketName|s3Bucket }
 *       -> explicitly finalizes a render whose chunks are all complete
 *          (idempotent via finalize.lock).
 *   { type: 'still', renderId, bucketName|s3Bucket, serveUrl, frame,
 *     imageFormat? } -> renders one PNG/JPEG frame and writes progress done.
 *   { scene: "<.rscene text>", frameRange: [start, end], codec? } (or
 *     type: 'direct') -> renders directly and returns MP4 base64.
 *
 * S3 configuration comes from the Lambda environment:
 *   S3_ENDPOINT / AWS_ENDPOINT_URL_S3   (optional; local emulator/MinIO)
 *   AWS_REGION, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_SESSION_TOKEN
 * Native binary: /var/task/bin/remotion-rattle (zip) or repo
 * build/remotion-rattle (local dev fallback), overridable via REMOTION_RATTLE_BIN.
 */

const os = require('node:os');
const { S3Storage } = require('../../shared/s3-client.js');
const core = require('../../shared/worker-core.js');

function createRuntimeStorage() {
  const endpoint = process.env.S3_ENDPOINT || process.env.AWS_ENDPOINT_URL_S3 || process.env.AWS_ENDPOINT_URL || undefined;
  const region = process.env.AWS_REGION || process.env.AWS_DEFAULT_REGION || 'us-east-1';
  const credentials = process.env.AWS_ACCESS_KEY_ID
    ? {
        accessKeyId: process.env.AWS_ACCESS_KEY_ID,
        secretAccessKey: process.env.AWS_SECRET_ACCESS_KEY,
        sessionToken: process.env.AWS_SESSION_TOKEN || undefined,
      }
    : undefined;
  const forcePathStyle = process.env.S3_FORCE_PATH_STYLE !== undefined ? process.env.S3_FORCE_PATH_STYLE === 'true' : Boolean(endpoint);
  return new S3Storage({ endpoint, region, credentials, forcePathStyle });
}

async function handler(event, context = {}) {
  const remaining = typeof context.getRemainingTimeInMillis === 'function' ? context.getRemainingTimeInMillis() : null;
  if (remaining !== null && remaining < 5000) {
    console.log(JSON.stringify({ level: 'warn', message: 'Lambda invocation approaching timeout', remainingTimeInMillis: remaining }));
  }
  if (!event || typeof event !== 'object' || Array.isArray(event)) {
    throw new Error('Invalid event: expected a JSON object');
  }
  const rattleBin = core.resolveRattleBinary();
  const ffmpegPath = core.resolveFfmpegPath();
  const workRoot = process.env.REMOTION_WORK_ROOT || undefined;
  const log = (message) => console.log(JSON.stringify({ level: 'info', message: String(message) }));

  if (!event.type) {
    if (typeof event.scene === 'string') {
      return core.handleDirectEvent(event, { rattleBin, ffmpegPath, workRoot });
    }
    throw new Error('Invalid event: missing "type" field');
  }

  const storage = createRuntimeStorage();
  const baseOpts = {
    storage,
    storageKind: 's3',
    rattleBin,
    ffmpegPath,
    workRoot,
    cancelPollMs: Number(process.env.REMOTION_CANCEL_POLL_MS || 200),
    workerId: context.awsRequestId || `${os.hostname()}-${process.pid}`,
    log,
  };

  switch (event.type) {
    case 'chunk': {
      const bucketName = event.bucketName || event.s3Bucket || process.env.RENDER_BUCKET;
      return core.handleChunkEvent({
        ...baseOpts,
        bucketName,
        renderId: event.renderId,
        chunkIndex: event.chunkIndex,
        start: event.start,
        end: event.end,
        serveUrl: event.serveUrl,
        composition: event.composition,
        codec: event.codec,
        crf: event.crf,
        pixelFormat: event.pixelFormat,
        memorySizeInMb: event.memorySizeInMb || Number(process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE) || 1024,
        architecture: event.architecture || 'x86_64',
      });
    }
    case 'finalize': {
      const bucketName = event.bucketName || event.s3Bucket || process.env.RENDER_BUCKET;
      return core.handleFinalizeEvent({ ...baseOpts, bucketName, renderId: event.renderId });
    }
    case 'still': {
      const bucketName = event.bucketName || event.s3Bucket || process.env.RENDER_BUCKET;
      return core.handleStillEvent({
        ...baseOpts,
        bucketName,
        renderId: event.renderId,
        serveUrl: event.serveUrl,
        composition: event.composition,
        frame: event.frame === undefined ? 0 : event.frame,
        imageFormat: event.imageFormat || 'png',
        startedAt: new Date().toISOString(),
      });
    }
    case 'direct':
      return core.handleDirectEvent(event, { rattleBin, ffmpegPath, workRoot });
    default:
      throw new Error(`Unsupported event type: ${JSON.stringify(event.type)}`);
  }
}

module.exports = { handler, createRuntimeStorage };
