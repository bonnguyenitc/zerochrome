'use strict';

/**
 * Static configuration, defaults and deterministic naming for
 * @remotion-rattle/lambda.
 */

const crypto = require('node:crypto');
const path = require('node:path');
const { assertNonEmptyString, assertOneOf, assertPositiveInt } = require('../../shared/validate.js');

const DEFAULT_REGION = 'us-east-1';
const DEFAULT_MEMORY_SIZE_IN_MB = 1024;
const DEFAULT_TIMEOUT_IN_SECONDS = 120;
const DEFAULT_FRAMES_PER_LAMBDA = 30;
const DEFAULT_MAX_LAMBDA_CONCURRENCY = 10;
const DEFAULT_CRF = 18;
const DEFAULT_PIXEL_FORMAT = 'yuv420p';
const DEFAULT_AUDIO_CODEC = 'aac';
const DEFAULT_CODEC = 'h264';
const DEFAULT_PRIVACY = 'private';
const MIN_MEMORY_SIZE_IN_MB = 128;
const MAX_MEMORY_SIZE_IN_MB = 10240;
const MIN_TIMEOUT_IN_SECONDS = 1;
const MAX_TIMEOUT_IN_SECONDS = 900;
const SUPPORTED_ARCHITECTURES = ['x86_64', 'arm64'];
const SUPPORTED_RUNTIME_MODES = ['custom', 'nodejs22.x'];
const CUSTOM_RUNTIME = 'provided.al2023';
const NODEJS_RUNTIME = 'nodejs22.x';
const BOOTSTRAP_HANDLER = 'bootstrap';
const NODEJS_HANDLER = 'index.handler';
const REPO_ROOT = path.resolve(__dirname, '..', '..', '..');
const DEFAULT_DIST_DIR = path.join(REPO_ROOT, 'build', 'lambda-dist');
const DEFAULT_RATTLE_BIN = path.join(REPO_ROOT, 'build', 'remotion-rattle');

/**
 * Deterministic Remotion-compatible Lambda function name.
 *
 * Rule (documented in README):
 *   sha256("v1|memory=<Mb>|timeout=<sec>|arch=<arch>|region=<region>|runtime=<runtime>")
 *   -> first 10 lowercase hex characters
 *   name = "remotion-render-<hash>"
 *
 * Pure function: identical config always yields the identical name; changing
 * memory, timeout, architecture, region or runtimeMode yields a new name.
 */
function speculateFunctionName(options = {}) {
  const memorySizeInMb = options.memorySizeInMb === undefined ? DEFAULT_MEMORY_SIZE_IN_MB : options.memorySizeInMb;
  const timeoutInSeconds = options.timeoutInSeconds === undefined ? DEFAULT_TIMEOUT_IN_SECONDS : options.timeoutInSeconds;
  const architecture = options.architecture || 'x86_64';
  const region = options.region || DEFAULT_REGION;
  const runtimeMode = options.runtimeMode || 'custom';
  assertPositiveInt('memorySizeInMb', memorySizeInMb, { min: MIN_MEMORY_SIZE_IN_MB, max: MAX_MEMORY_SIZE_IN_MB });
  assertPositiveInt('timeoutInSeconds', timeoutInSeconds, { min: MIN_TIMEOUT_IN_SECONDS, max: MAX_TIMEOUT_IN_SECONDS });
  assertOneOf('architecture', architecture, SUPPORTED_ARCHITECTURES);
  assertNonEmptyString('region', region);
  assertOneOf('runtimeMode', runtimeMode, SUPPORTED_RUNTIME_MODES);
  const runtime = runtimeMode === 'custom' ? CUSTOM_RUNTIME : NODEJS_RUNTIME;
  const canonical = `v1|memory=${memorySizeInMb}|timeout=${timeoutInSeconds}|arch=${architecture}|region=${region}|runtime=${runtime}`;
  const hash = crypto.createHash('sha256').update(canonical).digest('hex').slice(0, 10);
  return `remotion-render-${hash}`;
}

function validateDeployOptions(options = {}) {
  const region = options.region === undefined ? DEFAULT_REGION : assertNonEmptyString('region', options.region);
  const memorySizeInMb = options.memorySizeInMb === undefined ? DEFAULT_MEMORY_SIZE_IN_MB : options.memorySizeInMb;
  const timeoutInSeconds = options.timeoutInSeconds === undefined ? DEFAULT_TIMEOUT_IN_SECONDS : options.timeoutInSeconds;
  const architecture = options.architecture === undefined ? 'x86_64' : options.architecture;
  const runtimeMode = options.runtimeMode === undefined ? 'custom' : options.runtimeMode;
  assertPositiveInt('memorySizeInMb', memorySizeInMb, { min: MIN_MEMORY_SIZE_IN_MB, max: MAX_MEMORY_SIZE_IN_MB });
  assertPositiveInt('timeoutInSeconds', timeoutInSeconds, { min: MIN_TIMEOUT_IN_SECONDS, max: MAX_TIMEOUT_IN_SECONDS });
  assertOneOf('architecture', architecture, SUPPORTED_ARCHITECTURES);
  assertOneOf('runtimeMode', runtimeMode, SUPPORTED_RUNTIME_MODES);
  return { region, memorySizeInMb, timeoutInSeconds, architecture, runtimeMode };
}

module.exports = {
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
  MIN_MEMORY_SIZE_IN_MB,
  MAX_MEMORY_SIZE_IN_MB,
  MIN_TIMEOUT_IN_SECONDS,
  MAX_TIMEOUT_IN_SECONDS,
  SUPPORTED_ARCHITECTURES,
  SUPPORTED_RUNTIME_MODES,
  CUSTOM_RUNTIME,
  NODEJS_RUNTIME,
  BOOTSTRAP_HANDLER,
  NODEJS_HANDLER,
  REPO_ROOT,
  DEFAULT_DIST_DIR,
  DEFAULT_RATTLE_BIN,
  speculateFunctionName,
  validateDeployOptions,
};
