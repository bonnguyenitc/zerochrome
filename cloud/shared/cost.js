'use strict';

/**
 * Cost estimation for Lambda + S3 and Cloud Run workers.
 *
 * Unit prices are documented constants (public list prices, us-east-1, USD):
 *   Lambda (x86_64):   $0.0000166667 per GB-second  ($0.20 per 1M GB-s? -> 0.0000002 per GB-s? no)
 *     AWS Lambda pricing: $0.0000166667 per GB-second (x86_64), $0.0000133334 (arm64),
 *     $0.20 per 1M requests = $0.0000002 per request.
 *   S3 standard:       $0.005 per 1000 PUT requests, $0.0004 per 1000 GET requests,
 *                      $0.023 per GB-month of storage.
 *   Cloud Run:         $0.000024 per vCPU-second, $0.0000025 per GiB-second,
 *                      $0.0003 per NVIDIA L4 GPU-second (documented approximation).
 */

const PRICING = Object.freeze({
  currency: 'USD',
  lambda: Object.freeze({
    x86_64PerGbSecond: 0.0000166667,
    arm64PerGbSecond: 0.0000133334,
    requestPerMillion: 0.2,
  }),
  s3: Object.freeze({
    putPer1000: 0.005,
    getPer1000: 0.0004,
    storagePerGbMonth: 0.023,
  }),
  cloudrun: Object.freeze({
    vcpuPerSecond: 0.000024,
    gibPerSecond: 0.0000025,
    gpuL4PerSecond: 0.0003,
  }),
});

function roundUsd(value) {
  if (!Number.isFinite(value) || value <= 0) return 0;
  return Math.round(value * 1e10) / 1e10;
}

function lambdaPricePerGbSecond(architecture = 'x86_64') {
  return architecture === 'arm64' ? PRICING.lambda.arm64PerGbSecond : PRICING.lambda.x86_64PerGbSecond;
}

function lambdaComputeCost({ memorySizeInMb = 1024, durationMs = 0, architecture = 'x86_64' }) {
  const gb = Math.max(0, memorySizeInMb) / 1024;
  const seconds = Math.max(0, durationMs) / 1000;
  return roundUsd(gb * seconds * lambdaPricePerGbSecond(architecture));
}

function lambdaRequestCost(requests = 1) {
  return roundUsd((Math.max(0, requests) / 1_000_000) * PRICING.lambda.requestPerMillion);
}

function s3RequestCost({ puts = 0, gets = 0, storageBytes = 0, storageSeconds = 0 }) {
  const monthSeconds = 30 * 24 * 3600;
  const putCost = (Math.max(0, puts) / 1000) * PRICING.s3.putPer1000;
  const getCost = (Math.max(0, gets) / 1000) * PRICING.s3.getPer1000;
  const gb = Math.max(0, storageBytes) / (1024 ** 3);
  const storageCost = gb * PRICING.s3.storagePerGbMonth * (Math.max(0, storageSeconds) / monthSeconds);
  return roundUsd(putCost + getCost + storageCost);
}

/**
 * Estimate the price of a planned render.
 *
 * @param {object} opts
 * @param {number} [opts.memorySizeInMb=1024]
 * @param {number} [opts.timeoutInSeconds=120]       per-worker timeout
 * @param {number} [opts.expectedChunks=1]           number of Lambda/chunk workers
 * @param {number} [opts.averageChunkDurationMs]     measured average; defaults to timeoutInSeconds*1000 (pessimistic upper bound)
 * @param {string} [opts.architecture='x86_64']
 * @param {number} [opts.s3PutCount]                 defaults to expectedChunks + 2
 * @param {number} [opts.s3GetCount]                 defaults to expectedChunks * 2 + 1
 * @param {number} [opts.storageBytes=0]
 * @param {number} [opts.storageSeconds=0]
 * @returns {{currency:string, lambdaUsd:number, s3Usd:number, estimatedTotalInUsd:number, totalUsd:number, breakdown:object}}
 */
function estimatePrice(opts = {}) {
  const memorySizeInMb = opts.memorySizeInMb || 1024;
  const timeoutInSeconds = opts.timeoutInSeconds || 120;
  const expectedChunks = Number.isInteger(opts.expectedChunks) && opts.expectedChunks > 0 ? opts.expectedChunks : 1;
  const architecture = opts.architecture || 'x86_64';
  const averageChunkDurationMs = opts.averageChunkDurationMs === undefined ? timeoutInSeconds * 1000 : opts.averageChunkDurationMs;
  const chunkCost = lambdaComputeCost({ memorySizeInMb, durationMs: averageChunkDurationMs, architecture });
  const lambdaUsd = roundUsd(chunkCost * expectedChunks + lambdaRequestCost(expectedChunks));
  const puts = opts.s3PutCount === undefined ? expectedChunks + 2 : opts.s3PutCount;
  const gets = opts.s3GetCount === undefined ? expectedChunks * 2 + 1 : opts.s3GetCount;
  const s3Usd = s3RequestCost({ puts, gets, storageBytes: opts.storageBytes || 0, storageSeconds: opts.storageSeconds || 0 });
  const totalUsd = roundUsd(lambdaUsd + s3Usd);
  return {
    currency: 'USD',
    lambdaUsd,
    s3Usd,
    totalUsd,
    estimatedTotalInUsd: totalUsd,
    breakdown: {
      memorySizeInMb,
      architecture,
      expectedChunks,
      averageChunkDurationMs,
      gbSeconds: roundUsd((memorySizeInMb / 1024) * (averageChunkDurationMs / 1000) * expectedChunks),
      perChunkUsd: chunkCost,
      lambdaRequestCost: lambdaRequestCost(expectedChunks),
      s3PutCount: puts,
      s3GetCount: gets,
      pricing: PRICING,
    },
  };
}

function cloudRunComputeCost({ cpu = 2, memoryGiB = 4, durationMs = 0, gpuSeconds = 0 }) {
  const seconds = Math.max(0, durationMs) / 1000;
  const cpuCost = cpu * seconds * PRICING.cloudrun.vcpuPerSecond;
  const memCost = memoryGiB * seconds * PRICING.cloudrun.gibPerSecond;
  const gpuCost = gpuSeconds * PRICING.cloudrun.gpuL4PerSecond;
  return roundUsd(cpuCost + memCost + gpuCost);
}

module.exports = {
  PRICING,
  roundUsd,
  lambdaPricePerGbSecond,
  lambdaComputeCost,
  lambdaRequestCost,
  s3RequestCost,
  estimatePrice,
  cloudRunComputeCost,
};
