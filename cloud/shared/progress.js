'use strict';

/**
 * Remotion-shaped render progress aggregation.
 *
 * Progress is race-safe by construction: chunk workers only ever write their
 * own immutable `renders/<id>/chunks/<idx>.json` + chunk object; finalize
 * writes `renders/<id>/progress.json` once (guarded by `finalize.lock`);
 * cancellation writes `renders/<id>/cancel.json`. `getRenderProgress` merges
 * these objects into a single Remotion-compatible snapshot.
 */

const { listChunkResults, listChunkErrors } = require('./worker-core.js');
const { lambdaComputeCost, s3RequestCost, roundUsd } = require('./cost.js');

function isoOrNull(value) {
  if (!value) return null;
  const t = Date.parse(value);
  return Number.isFinite(t) ? new Date(t).toISOString() : null;
}

async function computeProgress({ storage, bucketName, storageKind = 's3', renderId, region = null, functionName = null, serviceName = null, memorySizeInMb = null, architecture = null } = {}) {
  if (!storage) throw new Error('computeProgress: storage is required');
  if (!bucketName) throw new Error('computeProgress: bucketName is required');
  if (!renderId) throw new Error('computeProgress: renderId is required');

  const render = await storage.getJson(bucketName, `renders/${renderId}/render.json`);
  if (!render) {
    throw new Error(`Render not found: ${renderId} in bucket ${bucketName}`);
  }
  const progressDoc = await storage.getJson(bucketName, `renders/${renderId}/progress.json`);
  const cancelDoc = await storage.getJson(bucketName, `renders/${renderId}/cancel.json`);
  const chunkResults = await listChunkResults(storage, bucketName, renderId);
  const chunkErrors = await listChunkErrors(storage, bucketName, renderId);

  const expectedChunks = render.expectedChunks || (Array.isArray(render.chunks) ? render.chunks.length : 1) || 1;
  const isStill = render.type === 'still' || render.isStill === true || (progressDoc && progressDoc.isStill === true);
  const totalFrames = isStill
    ? 1
    : render.frameRange && Array.isArray(render.frameRange)
      ? Math.max(0, render.frameRange[1] - render.frameRange[0])
      : render.durationInFrames || 0;

  const completed = chunkResults.filter((c) => c && c.done !== false);
  const sumFrames = (field) => completed.reduce((acc, c) => acc + (Number.isFinite(c[field]) ? c[field] : Number.isFinite(c.frames) ? c.frames : 0), 0);
  let renderedFrames = Math.min(totalFrames, sumFrames('renderedFrames'));
  let encodedFrames = Math.min(totalFrames, sumFrames('encodedFrames'));

  const done = progressDoc ? progressDoc.done === true : false;
  if (isStill && done) {
    // Still renders write their single frame count directly into progress.json.
    renderedFrames = Number.isFinite(progressDoc.renderedFrames) ? progressDoc.renderedFrames : 1;
    encodedFrames = Number.isFinite(progressDoc.encodedFrames) ? progressDoc.encodedFrames : 1;
  }
  const cancelFlag = !!((cancelDoc && cancelDoc.cancelled) || (progressDoc && progressDoc.cancelled === true));
  const cancelled = cancelFlag && !done;
  const errors = [];
  for (const e of chunkErrors) {
    errors.push({
      message: String(e.message || e.error || 'Unknown worker error'),
      chunkIndex: Number.isInteger(e.chunkIndex) ? e.chunkIndex : null,
      at: e.at || null,
    });
  }
  if (progressDoc && Array.isArray(progressDoc.errors)) {
    for (const e of progressDoc.errors) errors.push(typeof e === 'string' ? { message: e } : e);
  }
  const fatalErrorEncountered = cancelled ? false : Boolean((progressDoc && progressDoc.fatalErrorEncountered === true) || errors.length > 0);

  let overallProgress;
  if (done) overallProgress = 1;
  else if (isStill) overallProgress = 0;
  else if (totalFrames > 0) overallProgress = Math.min(0.99, Math.max(0, encodedFrames / totalFrames));
  else overallProgress = 0;

  const startedAt = isoOrNull(render.startedAt || render.createdAt);
  const doneAt = done ? isoOrNull(progressDoc && progressDoc.doneAt) || new Date().toISOString() : null;
  const cancelledAt = cancelDoc && cancelDoc.cancelledAt ? isoOrNull(cancelDoc.cancelledAt) : progressDoc && progressDoc.cancelledAt ? isoOrNull(progressDoc.cancelledAt) : null;
  const timeToCancelInMs = cancelDoc && Number.isFinite(cancelDoc.timeToCancelInMs)
    ? cancelDoc.timeToCancelInMs
    : progressDoc && Number.isFinite(progressDoc.timeToCancelInMs)
      ? progressDoc.timeToCancelInMs
      : null;

  const elapsedSeconds = startedAt ? Math.max(0, (Date.now() - Date.parse(startedAt)) / 1000) : 0;
  let estimatedTimeRemainingInSeconds = null;
  if (done) estimatedTimeRemainingInSeconds = 0;
  else if (cancelled) estimatedTimeRemainingInSeconds = 0;
  else if (overallProgress > 0 && overallProgress < 1) {
    estimatedTimeRemainingInSeconds = Math.max(0, Math.round((elapsedSeconds * (1 - overallProgress)) / overallProgress));
  }

  const effMemory = memorySizeInMb || render.memorySizeInMb || 1024;
  const effArch = architecture || render.architecture || 'x86_64';
  let accruedLambda = 0;
  for (const c of completed) {
    if (c.costPerWorker && Number.isFinite(c.costPerWorker.accruedSoFarInUsd)) {
      accruedLambda += c.costPerWorker.accruedSoFarInUsd;
    } else {
      accruedLambda += lambdaComputeCost({ memorySizeInMb: effMemory, durationMs: Number.isFinite(c.durationMs) ? c.durationMs : 0, architecture: effArch });
    }
  }
  const avgChunkUsd = completed.length > 0 ? accruedLambda / completed.length : lambdaComputeCost({ memorySizeInMb: effMemory, durationMs: 1000, architecture: effArch });
  const remaining = Math.max(0, expectedChunks - completed.length);
  const s3Usd = s3RequestCost({ puts: expectedChunks + 2, gets: expectedChunks * 2 + 1 });
  const accruedSoFarInUsd = roundUsd(accruedLambda + s3RequestCost({ puts: completed.length + 1, gets: completed.length * 2 }));
  let estimatedLambda = accruedLambda + remaining * avgChunkUsd;
  if (!done && expectedChunks > 0) estimatedLambda = Math.max(estimatedLambda, avgChunkUsd * expectedChunks);
  const estimatedTotalInUsd = roundUsd(Math.max(estimatedLambda + s3Usd, accruedSoFarInUsd));

  const chunksSummary = completed.map((c) => ({
    index: c.chunkIndex,
    start: c.start,
    end: c.end,
    frames: c.frames,
    done: true,
    outputKey: c.outputKey || null,
    sha256: c.sha256 || null,
    rawSha256: c.rawSha256 || null,
    bytes: c.bytes || null,
    durationMs: c.durationMs || null,
  }));

  const outputFile = done && progressDoc && progressDoc.outputFile ? progressDoc.outputFile : null;
  const lambdasInvoked = completed.length + chunkErrors.length;

  return {
    schema: 'remotion-rattle.progress-shape.v1',
    renderId,
    bucketName,
    storageKind,
    region: region || render.region || null,
    functionName: functionName || render.functionName || null,
    serviceName: serviceName || render.serviceName || null,
    composition: render.composition || null,
    codec: render.codec || null,
    isStill,
    // Remotion-compatible core fields
    overallProgress,
    progress: overallProgress,
    renderedFrames,
    encodedFrames,
    done,
    cancelled,
    fatalErrorEncountered,
    errors,
    frameRange: render.frameRange || [0, render.durationInFrames || totalFrames],
    durationInFrames: render.durationInFrames || totalFrames,
    width: (progressDoc && progressDoc.width) || render.width || null,
    height: (progressDoc && progressDoc.height) || render.height || null,
    fps: render.fps || null,
    framesPerLambda: render.framesPerLambda === undefined ? null : render.framesPerLambda,
    framesPerCloudRun: render.framesPerCloudRun === undefined ? null : render.framesPerCloudRun,
    expectedChunks,
    chunksCompleted: completed.length,
    chunks: chunksSummary,
    lambdasInvoked,
    estimatedTimeRemainingInSeconds,
    timeToFinishInSeconds: done && doneAt && startedAt ? Math.max(0, (Date.parse(doneAt) - Date.parse(startedAt)) / 1000) : null,
    outputFile,
    outputKey: done && progressDoc ? progressDoc.outputKey || null : null,
    doneAt,
    startedAt,
    timeToCancelInMs,
    cancelledAt,
    webhook: progressDoc && progressDoc.webhook ? progressDoc.webhook : null,
    cost: {
      accruedSoFarInUsd,
      estimatedTotalInUsd,
      currency: 'USD',
    },
    privacy: render.privacy || null,
  };
}

module.exports = { computeProgress };
