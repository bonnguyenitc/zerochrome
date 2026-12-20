'use strict';

/**
 * @remotion-rattle/cloudrun - Remotion-compatible Google Cloud Run control
 * plane for rendering .rscene compositions with the native Rattle engine.
 *
 * Zero runtime dependencies: Cloud Run Admin API v2 REST, GCS JSON API,
 * filesystem GCS emulation (localGcsDir), HMAC webhooks and .rscene parsing are
 * implemented with Node built-ins.
 */

const config = require('./config.js');
const deploy = require('./deploy.js');
const render = require('./render.js');
const sharedWebhook = require('../../shared/webhook.js');
const sharedChunking = require('../../shared/chunking.js');
const sharedScene = require('../../shared/scene.js');
const gcs = require('../../shared/gcs-client.js');
const sharedCost = require('../../shared/cost.js');

// Webhook helpers (same canonical HMAC-SHA256 format as @remotion-rattle/lambda)
const signWebhook = sharedWebhook.signWebhook;
const createWebhookSignature = sharedWebhook.createWebhookSignature;
const verifyWebhook = sharedWebhook.verifyWebhook;
const verifyCloudrunWebhook = sharedWebhook.verifyWebhook;
const sendWebhook = sharedWebhook.sendWebhook;
const WEBHOOK_SIGNATURE_HEADER = sharedWebhook.SIGNATURE_HEADER;

module.exports = {
  // Deployment
  deployService: deploy.deployService,
  speculateServiceName: config.speculateServiceName,
  normalizeServiceConfig: config.normalizeServiceConfig,
  buildServiceRequest: config.buildServiceRequest,
  deploySite: deploy.deploySite,
  getSites: deploy.getSites,
  deleteSite: deploy.deleteSite,
  // Rendering control plane
  renderMediaOnCloudrun: render.renderMediaOnCloudrun,
  renderStillOnCloudrun: render.renderStillOnCloudrun,
  getRenderProgress: render.getRenderProgress,
  fetchCloudRunProgress: render.fetchServiceProgress,
  waitForCompletion: render.waitForCompletion,
  cancelRender: render.cancelRender,
  deleteRender: render.deleteRender,
  // Webhooks
  signWebhook,
  createWebhookSignature,
  verifyWebhook,
  verifyCloudrunWebhook,
  sendWebhook,
  WEBHOOK_SIGNATURE_HEADER,
  // GCS storage + gs:// URI helpers
  parseGsUri: gcs.parseGsUri,
  formatGsUri: gcs.formatGsUri,
  LocalGcsStorage: gcs.LocalGcsStorage,
  GcsStorage: gcs.GcsStorage,
  resolveGcsStorage: deploy.resolveGcsStorage,
  // Helpers
  splitFrameRange: sharedChunking.splitFrameRange,
  resolveFrameRange: sharedChunking.resolveFrameRange,
  parseSceneConfig: sharedScene.parseSceneConfig,
  readSceneText: sharedScene.readSceneText,
  estimatePrice: sharedCost.estimatePrice,
  // Constants
  DEFAULT_REGION: config.DEFAULT_REGION,
  DEFAULT_CPU: config.DEFAULT_CPU,
  DEFAULT_MEMORY: config.DEFAULT_MEMORY,
  DEFAULT_CONCURRENCY: config.DEFAULT_CONCURRENCY,
  DEFAULT_TIMEOUT_IN_SECONDS: config.DEFAULT_TIMEOUT_IN_SECONDS,
  DEFAULT_FRAMES_PER_CLOUDRUN: render.DEFAULT_FRAMES_PER_CLOUDRUN,
  SUPPORTED_GPU_TYPES: config.SUPPORTED_GPU_TYPES,
};
