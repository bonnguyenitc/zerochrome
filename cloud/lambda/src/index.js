'use strict';

/**
 * @remotion-rattle/lambda - Remotion-compatible AWS Lambda control plane for
 * rendering .rscene compositions with the native Rattle engine.
 *
 * Zero runtime dependencies: SigV4 signing, S3/DynamoDB/Lambda REST calls,
 * deterministic zip packaging and HMAC webhooks are implemented with Node
 * built-ins. All network transports accept an explicit `endpoint` override so
 * the package can be exercised offline against local emulators.
 */

const config = require('./config.js');
const deploy = require('./deploy.js');
const render = require('./render.js');
const iam = require('./iam.js');
const pkg = require('./package.js');
const { startLambdaEmulator, createLambdaEmulator } = require('./emulator.js');
const { LambdaClient, DynamoDbClient, awsRequest } = require('./aws.js');
const sharedWebhook = require('../../shared/webhook.js');
const sharedCost = require('../../shared/cost.js');
const sharedChunking = require('../../shared/chunking.js');
const sharedScene = require('../../shared/scene.js');
const sharedS3 = require('../../shared/s3-client.js');
const { S3Storage } = require('../../shared/s3-client.js');

// Webhook helpers (Remotion-compatible HMAC-SHA256, header x-remotion-signature)
const signWebhook = sharedWebhook.signWebhook;
const createWebhookSignature = sharedWebhook.createWebhookSignature;
const verifyWebhook = sharedWebhook.verifyWebhook;
const sendWebhook = sharedWebhook.sendWebhook;
const WEBHOOK_SIGNATURE_HEADER = sharedWebhook.SIGNATURE_HEADER;

// Cost helpers
const PRICING = sharedCost.PRICING;
const estimatePrice = sharedCost.estimatePrice;
const lambdaComputeCost = sharedCost.lambdaComputeCost;

const speculateFunctionName = config.speculateFunctionName;
const lambdaPolicy = iam.lambdaPolicy;
const userPolicy = iam.userPolicy;
const trustPolicy = iam.trustPolicy;
const allPolicies = iam.allPolicies;

module.exports = {
  // Deployment & configuration
  deployFunction: deploy.deployFunction,
  speculateFunctionName,
  deploySite: deploy.deploySite,
  getSites: deploy.getSites,
  deleteSite: deploy.deleteSite,
  resolveS3Storage: deploy.resolveS3Storage,
  // Rendering control plane
  renderMediaOnLambda: render.renderMediaOnLambda,
  renderStillOnLambda: render.renderStillOnLambda,
  getRenderProgress: render.getRenderProgress,
  waitForCompletion: render.waitForCompletion,
  cancelRender: render.cancelRender,
  deleteRender: render.deleteRender,
  // Webhooks
  signWebhook,
  createWebhookSignature,
  verifyWebhook,
  sendWebhook,
  WEBHOOK_SIGNATURE_HEADER,
  // Cost estimation
  PRICING,
  estimatePrice,
  lambdaComputeCost,
  // IAM policies
  lambdaPolicy,
  userPolicy,
  trustPolicy,
  allPolicies,
  // Packaging helpers
  detectElfArchitecture: pkg.detectElfArchitecture,
  buildLambdaZipBuffer: pkg.buildLambdaZipBuffer,
  writeDeploymentArtifacts: pkg.writeDeploymentArtifacts,
  // Local emulator
  startLambdaEmulator,
  createLambdaEmulator,
  // Low-level clients / helpers
  LambdaClient,
  DynamoDbClient,
  awsRequest,
  S3Storage,
  splitFrameRange: sharedChunking.splitFrameRange,
  resolveFrameRange: sharedChunking.resolveFrameRange,
  parseSceneConfig: sharedScene.parseSceneConfig,
  readSceneText: sharedScene.readSceneText,
  // Constants
  DEFAULT_REGION: config.DEFAULT_REGION,
  DEFAULT_MEMORY_SIZE_IN_MB: config.DEFAULT_MEMORY_SIZE_IN_MB,
  DEFAULT_TIMEOUT_IN_SECONDS: config.DEFAULT_TIMEOUT_IN_SECONDS,
  DEFAULT_FRAMES_PER_LAMBDA: config.DEFAULT_FRAMES_PER_LAMBDA,
  DEFAULT_MAX_LAMBDA_CONCURRENCY: config.DEFAULT_MAX_LAMBDA_CONCURRENCY,
  CUSTOM_RUNTIME: config.CUSTOM_RUNTIME,
  NODEJS_RUNTIME: config.NODEJS_RUNTIME,
  SUPPORTED_ARCHITECTURES: config.SUPPORTED_ARCHITECTURES,
  SUPPORTED_RUNTIME_MODES: config.SUPPORTED_RUNTIME_MODES,
  DEFAULT_DIST_DIR: config.DEFAULT_DIST_DIR,
};
