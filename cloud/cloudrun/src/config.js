'use strict';

/**
 * Configuration, defaults, deterministic service naming and Cloud Run Admin
 * API v2 request building for @remotion-rattle/cloudrun.
 *
 * Cloud Run v2 Service mapping (documented in README):
 *   template.containers[0].image            container image
 *   template.containers[0].resources.limits.cpu      e.g. "2"
 *   template.containers[0].resources.limits.memory   e.g. "4Gi"
 *   template.maxInstanceRequestConcurrency           request concurrency
 *   template.timeout                                 "<n>s"
 *   template.scaling.minInstanceCount / maxInstanceCount
 *   template.serviceAccount
 *   GPU (gpu.enabled === true):
 *     containers[0].resources.limits["nvidia.com/gpu"] = "<count>" (default "1")
 *     template.nodeSelector["run.googleapis.com/accelerator"] = "nvidia-l4"
 *     template.annotations["run.googleapis.com/accelerator"]  = "nvidia-l4"
 *     template.annotations["run.googleapis.com/gpu-type"]     = "nvidia-l4"
 *     container env NVIDIA_DRIVER_CAPABILITIES=compute,utility
 *   (Cloud Run L4 GPUs require >= 4 CPU and >= 16GiB memory and
 *    maxInstanceCount <= 3 on real GCP; values are passed through, not clamped.)
 */

const crypto = require('node:crypto');
const { assertNonEmptyString, assertPositiveInt, assertOneOf } = require('../../shared/validate.js');

const DEFAULT_REGION = 'us-central1';
const DEFAULT_CPU = '2';
const DEFAULT_MEMORY = '4Gi';
const DEFAULT_CONCURRENCY = 1;
const DEFAULT_TIMEOUT_IN_SECONDS = 300;
const DEFAULT_MIN_INSTANCES = 0;
const DEFAULT_MAX_INSTANCES = 2;
const DEFAULT_GPU_TYPE = 'nvidia-l4';
const DEFAULT_GPU_COUNT = 1;
const SUPPORTED_GPU_TYPES = ['nvidia-l4', 'nvidia-rtx-pro-6000'];
const CLOUD_RUN_API_ENDPOINT = 'https://run.googleapis.com';
const DEFAULT_REPO_NAME = 'remotion-rattle';
const DEFAULT_IMAGE_NAME = 'remotion-rattle-cloudrun';
const REPO_ROOT = require('node:path').resolve(__dirname, '..', '..', '..');

const SERVICE_NAME_RE = /^[a-z]([a-z0-9-]{0,47}[a-z0-9])?$/;
const MEMORY_RE = /^\d+(?:\.\d+)?(?:Mi|Gi|M|G)$/;
const CPU_RE = /^\d+(?:\.\d+)?$/;

function formatCpu(cpu) {
  if (typeof cpu === 'number') {
    if (!Number.isFinite(cpu) || cpu <= 0) throw new Error(`cpu must be positive (got ${cpu})`);
    return String(cpu);
  }
  if (typeof cpu === 'string' && CPU_RE.test(cpu.trim())) return cpu.trim();
  throw new Error(`Invalid cpu ${JSON.stringify(cpu)}: expected a number or numeric string like "2" / "0.5"`);
}

function formatMemory(memory) {
  if (typeof memory === 'number') {
    if (!Number.isFinite(memory) || memory <= 0) throw new Error(`memory must be positive (got ${memory})`);
    // Numbers are interpreted as MiB; prefer explicit strings like "4Gi".
    return `${Math.round(memory)}Mi`;
  }
  if (typeof memory === 'string' && MEMORY_RE.test(memory.trim())) return memory.trim();
  throw new Error(`Invalid memory ${JSON.stringify(memory)}: expected a string like "4Gi" / "512Mi" or a number of MiB`);
}

function formatDurationSeconds(seconds) {
  assertPositiveInt('timeoutInSeconds', seconds, { min: 1, max: 3600 });
  return `${seconds}s`;
}

function normalizeGpu(gpu) {
  if (gpu === undefined || gpu === null) return { enabled: false, type: null, count: 0 };
  if (typeof gpu !== 'object' || Array.isArray(gpu)) throw new Error('gpu must be an object like { enabled: true, type: "nvidia-l4", count: 1 }');
  const enabled = Boolean(gpu.enabled);
  if (!enabled) return { enabled: false, type: null, count: 0 };
  const type = gpu.type || DEFAULT_GPU_TYPE;
  assertOneOf('gpu.type', type, SUPPORTED_GPU_TYPES);
  const count = gpu.count === undefined ? DEFAULT_GPU_COUNT : assertPositiveInt('gpu.count', gpu.count, { min: 1, max: 1 });
  return { enabled: true, type, count };
}

function normalizeEnv(env) {
  if (env === undefined || env === null) return [];
  if (Array.isArray(env)) {
    return env.map((item) => {
      if (!item || typeof item.name !== 'string') throw new Error('env array entries must be { name, value }');
      return { name: item.name, value: String(item.value === undefined ? '' : item.value) };
    });
  }
  if (typeof env !== 'object') throw new Error('env must be an object or array of { name, value }');
  return Object.entries(env)
    .filter(([, v]) => v !== undefined && v !== null)
    .map(([name, value]) => ({ name, value: String(value) }));
}

function resolveProjectId(options = {}) {
  const projectId = options.projectId || process.env.GOOGLE_CLOUD_PROJECT || process.env.GCLOUD_PROJECT || null;
  if (!projectId) throw new Error('projectId is required for Cloud Run deployService (pass { projectId } or set GOOGLE_CLOUD_PROJECT)');
  assertNonEmptyString('projectId', projectId);
  return projectId;
}

/**
 * Deterministic Cloud Run service name (pure function).
 * sha256("v1|service=<Name>|region=<region>|cpu=<cpu>|memory=<memory>|gpu=<type>:<count>")[:8]
 */
function speculateServiceName(options = {}) {
  const cpu = formatCpu(options.cpu === undefined ? DEFAULT_CPU : options.cpu);
  const memory = formatMemory(options.memory === undefined ? DEFAULT_MEMORY : options.memory);
  const gpu = normalizeGpu(options.gpu);
  const region = options.region || DEFAULT_REGION;
  const canonical = `v1|service=${options.serviceName || DEFAULT_IMAGE_NAME}|region=${region}|cpu=${cpu}|memory=${memory}|gpu=${gpu.enabled ? `${gpu.type}:${gpu.count}` : 'none'}`;
  const hash = crypto.createHash('sha256').update(canonical).digest('hex').slice(0, 8);
  return `remotion-rattle-${hash}`;
}

function normalizeServiceConfig(options = {}) {
  if (!options || typeof options !== 'object') throw new Error('deployService: options object is required');
  const region = assertNonEmptyString('region', options.region || DEFAULT_REGION);
  const projectId = resolveProjectId(options);
  const serviceName = options.serviceName || speculateServiceName({ ...options, region });
  assertNonEmptyString('serviceName', serviceName);
  if (!SERVICE_NAME_RE.test(serviceName)) {
    throw new Error(`Invalid serviceName ${JSON.stringify(serviceName)}: Cloud Run names must match ${SERVICE_NAME_RE}`);
  }
  const cpu = formatCpu(options.cpu === undefined ? DEFAULT_CPU : options.cpu);
  const memory = formatMemory(options.memory === undefined ? DEFAULT_MEMORY : options.memory);
  const concurrency = options.concurrency === undefined ? DEFAULT_CONCURRENCY : assertPositiveInt('concurrency', options.concurrency, { min: 1, max: 1000 });
  const timeoutInSeconds = options.timeoutInSeconds === undefined ? DEFAULT_TIMEOUT_IN_SECONDS : options.timeoutInSeconds;
  assertPositiveInt('timeoutInSeconds', timeoutInSeconds, { min: 1, max: 3600 });
  const minInstances = options.minInstances === undefined ? DEFAULT_MIN_INSTANCES : options.minInstances;
  const maxInstances = options.maxInstances === undefined ? DEFAULT_MAX_INSTANCES : options.maxInstances;
  if (!Number.isInteger(minInstances) || minInstances < 0 || minInstances > 1000) throw new Error(`minInstances must be an integer 0..1000 (got ${JSON.stringify(options.minInstances)})`);
  if (!Number.isInteger(maxInstances) || maxInstances < 1 || maxInstances > 1000) throw new Error(`maxInstances must be an integer 1..1000 (got ${JSON.stringify(options.maxInstances)})`);
  if (minInstances > maxInstances) throw new Error(`minInstances (${minInstances}) must be <= maxInstances (${maxInstances})`);
  const gpu = normalizeGpu(options.gpu);
  const image = options.image || `${region}-docker.pkg.dev/${projectId}/${DEFAULT_REPO_NAME}/${DEFAULT_IMAGE_NAME}:latest`;
  assertNonEmptyString('image', image);
  const serviceAccount = options.serviceAccount || null;
  const env = normalizeEnv(options.env);
  const port = options.port === undefined ? 8080 : assertPositiveInt('port', options.port, { min: 1, max: 65535 });
  return {
    region,
    projectId,
    serviceName,
    cpu,
    memory,
    concurrency,
    timeoutInSeconds,
    minInstances,
    maxInstances,
    gpu,
    image,
    serviceAccount,
    env,
    port,
    ingress: options.ingress || 'INGRESS_TRAFFIC_ALL',
    labels: options.labels || {},
  };
}

function buildServiceRequest(options) {
  const cfg = normalizeServiceConfig(options);
  const container = {
    image: cfg.image,
    ports: [{ containerPort: cfg.port }],
    resources: {
      limits: {
        cpu: cfg.cpu,
        memory: cfg.memory,
      },
    },
    env: [...cfg.env],
  };
  const template = {
    containers: [container],
    scaling: {
      minInstanceCount: cfg.minInstances,
      maxInstanceCount: cfg.maxInstances,
    },
    timeout: formatDurationSeconds(cfg.timeoutInSeconds),
    maxInstanceRequestConcurrency: cfg.concurrency,
  };
  if (cfg.serviceAccount) template.serviceAccount = cfg.serviceAccount;

  if (cfg.gpu.enabled) {
    container.resources.limits['nvidia.com/gpu'] = String(cfg.gpu.count);
    template.nodeSelector = {
      'run.googleapis.com/accelerator': cfg.gpu.type,
    };
    template.annotations = {
      'run.googleapis.com/accelerator': cfg.gpu.type,
      'run.googleapis.com/gpu-type': cfg.gpu.type,
    };
    container.env.push({ name: 'NVIDIA_DRIVER_CAPABILITIES', value: 'compute,utility' });
  }

  const service = {
    template,
    ingress: cfg.ingress,
    labels: {
      'managed-by': 'remotion-rattle-cloudrun',
      ...cfg.labels,
    },
  };
  const parent = `projects/${cfg.projectId}/locations/${cfg.region}`;
  return {
    config: cfg,
    parent,
    serviceId: cfg.serviceName,
    fullServiceName: `${parent}/services/${cfg.serviceName}`,
    service,
  };
}

module.exports = {
  DEFAULT_REGION,
  DEFAULT_CPU,
  DEFAULT_MEMORY,
  DEFAULT_CONCURRENCY,
  DEFAULT_TIMEOUT_IN_SECONDS,
  DEFAULT_MIN_INSTANCES,
  DEFAULT_MAX_INSTANCES,
  DEFAULT_GPU_TYPE,
  DEFAULT_GPU_COUNT,
  SUPPORTED_GPU_TYPES,
  CLOUD_RUN_API_ENDPOINT,
  REPO_ROOT,
  SERVICE_NAME_RE,
  formatCpu,
  formatMemory,
  formatDurationSeconds,
  normalizeGpu,
  normalizeEnv,
  resolveProjectId,
  speculateServiceName,
  normalizeServiceConfig,
  buildServiceRequest,
};
