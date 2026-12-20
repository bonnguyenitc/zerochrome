#!/usr/bin/env node
// End-to-end emulator test suite for @remotion-rattle/lambda and @remotion-rattle/cloudrun.
//
// Every test runs OFFLINE on 127.0.0.1 ephemeral ports against local mock HTTP
// servers (AWS S3 + Lambda + DynamoDB Signature V4 emulator, AWS Lambda Runtime
// API emulator, Cloud Run Admin API emulator, webhook receiver) and fans out
// to the REAL native Rattle ELF (build/remotion-rattle) + ffmpeg. No AWS or GCP
// credentials are used and no real cloud endpoint is ever contacted.
//
// Run:  node cloud/tests/run_cloud_tests.mjs

import assert from 'node:assert/strict';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..', '..');
const TEST_OUT = path.join(REPO_ROOT, 'cloud', 'lambda', 'test-out');
const RATTLE_BIN = path.join(REPO_ROOT, 'build', 'remotion-rattle');

const lambda = require('../lambda/src/index.js');
const cloudrun = require('../cloudrun/src/index.js');
const sharedHttp = require('../shared/http.js');
const sharedSigv4 = require('../shared/sigv4.js');
const { createAwsEmulator } = require('../shared/emulators/aws-emulator.js');
const { createRuntimeApiEmulator } = require('../shared/emulators/runtime-api.js');
const { createWebhookReceiver } = require('../shared/emulators/webhook-receiver.js');
const { createCloudRunAdminEmulator } = require('../shared/emulators/cloudrun-admin-emulator.js');
const { S3Storage } = require('../shared/s3-client.js');
const { createCloudRunService } = await import('../cloudrun/service-server.mjs');

const TEST_CREDS = { accessKeyId: 'AKIATESTCLOUDWORKER', secretAccessKey: 'test-secret-access-key-cloud-worker' };
const WEBHOOK_SECRET = 'whsec_remotion_rattle_test_secret_123';

const results = [];
let currentTest = null;
const ONLY = (process.env.CLOUD_TEST_ONLY || '')
  .split(',')
  .map((s) => s.trim().toLowerCase())
  .filter(Boolean);

async function test(name, fn) {
  if (ONLY.length > 0 && !ONLY.some((s) => name.toLowerCase().includes(s))) {
    console.log(`SKIP  ${name}`);
    return;
  }
  currentTest = name;
  const t0 = Date.now();
  try {
    await fn();
    results.push({ name, ok: true, ms: Date.now() - t0 });
    console.log(`PASS  ${name} (${Date.now() - t0} ms)`);
  } catch (err) {
    results.push({ name, ok: false, err, ms: Date.now() - t0 });
    console.log(`FAIL  ${name} (${Date.now() - t0} ms)`);
    console.log(String(err && err.stack ? err.stack : err).split('\n').slice(0, 14).join('\n'));
  } finally {
    currentTest = null;
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function sha256(buf) {
  return crypto.createHash('sha256').update(buf).digest('hex');
}

function runFfprobeVideo(file) {
  const r = spawnSync('ffprobe', ['-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries', 'stream=width,height,nb_read_frames,codec_name,r_frame_rate,pix_fmt', '-of', 'json', file], { encoding: 'utf8' });
  if (r.status !== 0) throw new Error(`ffprobe video failed for ${file}: ${r.stderr}`);
  const json = JSON.parse(r.stdout);
  return json.streams[0];
}

function runFfprobeAudio(file) {
  const r = spawnSync('ffprobe', ['-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=codec_name,duration', '-of', 'json', file], { encoding: 'utf8' });
  if (r.status !== 0) throw new Error(`ffprobe audio failed for ${file}: ${r.stderr}`);
  const json = JSON.parse(r.stdout);
  return (json.streams || [])[0] || null;
}

function runFfprobeImage(file) {
  const r = spawnSync('ffprobe', ['-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height,codec_name,pix_fmt', '-of', 'json', file], { encoding: 'utf8' });
  if (r.status !== 0) throw new Error(`ffprobe image failed for ${file}: ${r.stderr}`);
  return JSON.parse(r.stdout).streams[0];
}

function decodeFramesSha(file) {
  const r = spawnSync('ffmpeg', ['-nostdin', '-v', 'error', '-i', file, '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'], { maxBuffer: 512 * 1024 * 1024 });
  if (r.status !== 0) throw new Error(`ffmpeg decode failed for ${file}: ${r.stderr}`);
  return sha256(r.stdout);
}

/**
 * Independent SigV4 verifier written directly against node:crypto in this test
 * file (does NOT call shared/sigv4.js) to cryptographically re-derive the HMAC
 * over the exact bytes received by the mock AWS HTTP server.
 */
function independentVerifySigV4(reqRec, accessKeyMap) {
  const headers = {};
  for (const [k, v] of Object.entries(reqRec.headers || {})) headers[k.toLowerCase()] = Array.isArray(v) ? v.join(', ') : String(v);
  const auth = headers.authorization || '';
  const m = /^AWS4-HMAC-SHA256 Credential=([^,\s]+), SignedHeaders=([^,\s]+), Signature=([0-9a-f]+)$/.exec(auth);
  if (!m) return { valid: false, reason: 'missing_or_malformed_authorization' };
  const [accessKeyId, dateStamp, region, service, terminator] = m[1].split('/');
  const signedList = m[2].split(';');
  const providedSignature = m[3];
  const secret = accessKeyMap[accessKeyId];
  if (!secret || terminator !== 'aws4_request') return { valid: false, reason: 'bad_scope_or_key' };
  const body = Buffer.isBuffer(reqRec.body) ? reqRec.body : Buffer.from(reqRec.body || '');
  const payloadHash = crypto.createHash('sha256').update(body).digest('hex');
  const canonicalHeaders = signedList.map((name) => `${name}:${String(headers[name] || '').trim().replace(/\s+/g, ' ')}\n`).join('');
  const rawQuery = reqRec.rawQuery || '';
  const pairs = rawQuery
    .split('&')
    .filter(Boolean)
    .map((p) => {
      const i = p.indexOf('=');
      return i === -1 ? [p, ''] : [p.slice(0, i), p.slice(i + 1)];
    })
    .sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0));
  const canonicalQuery = pairs.map(([k, v]) => `${k}=${v}`).join('&');
  const canonicalRequest = [reqRec.method.toUpperCase(), reqRec.path, canonicalQuery, canonicalHeaders, signedList.join(';'), payloadHash].join('\n');
  const amzDate = headers['x-amz-date'];
  const scope = `${dateStamp}/${region}/${service}/aws4_request`;
  const stringToSign = ['AWS4-HMAC-SHA256', amzDate, scope, crypto.createHash('sha256').update(canonicalRequest).digest('hex')].join('\n');
  const hmac = (key, data) => crypto.createHmac('sha256', key).update(data).digest();
  const signingKey = hmac(hmac(hmac(hmac(`AWS4${secret}`, dateStamp), region), service), 'aws4_request');
  const expectedSignature = crypto.createHmac('sha256', signingKey).update(stringToSign).digest('hex');
  const payloadHeaderMatches = headers['x-amz-content-sha256'] === payloadHash;
  return {
    valid: expectedSignature === providedSignature && payloadHeaderMatches,
    expectedSignature,
    providedSignature,
    payloadHeaderMatches,
    service,
    region,
  };
}

function readZipInfo(zipPath) {
  const script = [
    'import json, sys, zipfile, hashlib',
    'z = zipfile.ZipFile(sys.argv[1])',
    'bad = z.testzip()',
    'info = {i.filename: {"size": i.file_size, "compress_size": i.compress_size, "mode": oct((i.external_attr >> 16) & 0o777), "crc": i.CRC} for i in z.infolist()}',
    'out = {"bad": bad, "names": sorted(z.namelist()), "info": info}',
    'if "bin/remotion-rattle" in info: out["bin_sha256"] = hashlib.sha256(z.read("bin/remotion-rattle")).hexdigest()',
    'if "bootstrap" in info: out["bootstrap_text"] = z.read("bootstrap").decode("utf-8", "replace")',
    'print(json.dumps(out))',
  ].join('\n');
  const r = spawnSync('python3', ['-c', script, zipPath], { encoding: 'utf8' });
  if (r.status !== 0) throw new Error(`python zipfile validation failed: ${r.stderr}`);
  return JSON.parse(r.stdout);
}

function sceneMain(width, height, fps, duration, opts = {}) {
  const lines = ['RSCENE', `CONFIG ${width} ${height} ${fps} ${duration}`, `BG 0 ${duration} 14 10 38 4 8 24`];
  if (width >= 160) {
    lines.push(`GLOW 0 ${duration} ${Math.round(width / 2)} 62 110 62 58 237 130`);
    lines.push(`RECT 0 ${duration} 20 20 40 40 120 60 12 10 24 38 190 3`);
    lines.push(`CIRCLE 0 ${duration} 80 90 110 100 30 40 124 58 237 130 2`);
    lines.push(`TEXT 0 ${duration} ${Math.round(width / 2)} 140 20 2 248 250 252 1 "RATTLE CLOUD"`);
    lines.push(`BAR 0 ${duration} 20 160 280 8 52 211 153 1`);
    if (opts.blur) lines.push(`BLUR 0 ${duration} 10 10 300 100 4`);
  } else {
    lines.push(`RECT 0 ${duration} 10 10 20 20 40 24 14 10 24 38 190 3`);
  }
  return `${lines.join('\n')}\n`;
}

fs.rmSync(TEST_OUT, { recursive: true, force: true });
fs.mkdirSync(TEST_OUT, { recursive: true });
const SCENE_DIR = path.join(TEST_OUT, 'scenes');
fs.mkdirSync(SCENE_DIR, { recursive: true });

const SCENE_48_PATH = path.join(SCENE_DIR, 'main48.rscene');
fs.writeFileSync(SCENE_48_PATH, sceneMain(320, 180, 30, 48), 'utf8');
const SCENE_8_PATH = path.join(SCENE_DIR, 'tiny8.rscene');
fs.writeFileSync(SCENE_8_PATH, sceneMain(64, 64, 24, 8), 'utf8');
const SCENE_240_PATH = path.join(SCENE_DIR, 'slow240.rscene');
fs.writeFileSync(SCENE_240_PATH, sceneMain(320, 180, 30, 240, { blur: true }), 'utf8');

const closeQueue = [];
function onClose(fn) {
  closeQueue.push(fn);
}
async function runCleanup() {
  while (closeQueue.length) {
    const fn = closeQueue.pop();
    try {
      await fn();
    } catch (err) {
      // ignore cleanup errors
    }
  }
}

// ===========================================================================
// TEST 1: unit-level pure functions & validation
// ===========================================================================
await test('unit: naming, chunking, frameRange, cost, scene CONFIG, gs:// URI, ELF arch, validation, webhook HMAC', async () => {
  // deterministic function names
  const n1 = lambda.speculateFunctionName({ memorySizeInMb: 512, timeoutInSeconds: 60, architecture: 'x86_64', region: 'us-east-1', runtimeMode: 'custom' });
  const n2 = lambda.speculateFunctionName({ memorySizeInMb: 512, timeoutInSeconds: 60, architecture: 'x86_64', region: 'us-east-1', runtimeMode: 'custom' });
  const n3 = lambda.speculateFunctionName({ memorySizeInMb: 1024, timeoutInSeconds: 60, architecture: 'x86_64', region: 'us-east-1', runtimeMode: 'custom' });
  assert.equal(n1, n2);
  assert.match(n1, /^remotion-render-[0-9a-f]{10}$/);
  assert.notEqual(n1, n3);
  assert.ok(n1.length <= 64);

  // deterministic chunk partitioning (48 frames / 12 per lambda = 4 x 12)
  const chunks = lambda.splitFrameRange({ start: 0, end: 48, framesPerLambda: 12 });
  assert.equal(chunks.length, 4);
  assert.deepEqual(chunks, [
    { index: 0, start: 0, end: 12, frames: 12 },
    { index: 1, start: 12, end: 24, frames: 12 },
    { index: 2, start: 24, end: 36, frames: 12 },
    { index: 3, start: 36, end: 48, frames: 12 },
  ]);
  const uneven = lambda.splitFrameRange({ start: 2, end: 12, framesPerLambda: 4 });
  assert.deepEqual(uneven.map((c) => c.frames), [4, 3, 3]);
  assert.equal(uneven[0].start, 2);
  assert.equal(uneven[uneven.length - 1].end, 12);
  assert.equal(uneven.reduce((a, c) => a + c.frames, 0), 10);
  assert.throws(() => lambda.splitFrameRange({ start: 5, end: 5, framesPerLambda: 4 }), /non-empty/);
  assert.throws(() => lambda.splitFrameRange({ start: 0, end: 10, framesPerLambda: 0 }), /positive integer/);

  // frameRange validation / clamping
  assert.deepEqual(lambda.resolveFrameRange({ frameRange: undefined, durationInFrames: 48 }), [0, 48]);
  assert.deepEqual(lambda.resolveFrameRange({ frameRange: [6, 30], durationInFrames: 48 }), [6, 30]);
  assert.deepEqual(lambda.resolveFrameRange({ frameRange: [40, 999], durationInFrames: 48 }), [40, 48]);
  assert.throws(() => lambda.resolveFrameRange({ frameRange: [10, 10], durationInFrames: 48 }), /non-empty/);
  assert.throws(() => lambda.resolveFrameRange({ frameRange: [50, 60], durationInFrames: 48 }), /empty after clamping/);
  assert.throws(() => lambda.resolveFrameRange({ frameRange: [5, 3], durationInFrames: 48 }), /non-empty/);

  // scene CONFIG parsing
  const meta = lambda.parseSceneConfig('RSCENE\nCONFIG 320 180 30 48\nBG 0 48 14 10 38 4 8 24\n');
  assert.deepEqual(meta, { width: 320, height: 180, fps: 30, durationInFrames: 48 });
  assert.throws(() => lambda.parseSceneConfig('CONFIG 320 180 30\n'), /Malformed CONFIG/);

  // cost estimation scales with workers + memory and is positive
  const cost4 = lambda.estimatePrice({ memorySizeInMb: 1024, timeoutInSeconds: 10, expectedChunks: 4 });
  const cost8 = lambda.estimatePrice({ memorySizeInMb: 1024, timeoutInSeconds: 10, expectedChunks: 8 });
  const costMem = lambda.estimatePrice({ memorySizeInMb: 2048, timeoutInSeconds: 10, expectedChunks: 4 });
  assert.ok(cost4.estimatedTotalInUsd > 0 && cost4.lambdaUsd > 0);
  assert.ok(cost8.lambdaUsd > cost4.lambdaUsd);
  assert.ok(costMem.lambdaUsd > cost4.lambdaUsd);
  assert.ok(Math.abs(cost8.lambdaUsd / cost4.lambdaUsd - 2) < 0.05 || cost8.lambdaUsd > cost4.lambdaUsd * 1.9);
  assert.equal(cost4.currency, 'USD');
  assert.ok(lambda.lambdaComputeCost({ memorySizeInMb: 1024, durationMs: 1000 }) > 0);

  // gs:// helpers
  const gs = cloudrun.parseGsUri('gs://test-bucket/renders/abc-123/out.mp4');
  assert.deepEqual(gs, { bucket: 'test-bucket', key: 'renders/abc-123/out.mp4' });
  assert.equal(cloudrun.formatGsUri(gs.bucket, gs.key), 'gs://test-bucket/renders/abc-123/out.mp4');
  assert.equal(cloudrun.parseGsUri('gs://test-bucket/sites/s1/scene.rscene').key, 'sites/s1/scene.rscene');
  for (const bad of ['http://test-bucket/x', 's3://test-bucket/x', 'gs://test-bucket', 'gs://UPPER/key', 'gs://bucket/../escape', 'gs://bucket/a//b', 'gs://ab/key']) {
    assert.throws(() => cloudrun.parseGsUri(bad), /Invalid GCS/);
  }

  // ELF architecture detection on the real Rattle binary
  const realElf = fs.readFileSync(RATTLE_BIN);
  const elf = lambda.detectElfArchitecture(realElf);
  assert.equal(elf.eMachine, 62);
  assert.equal(elf.architecture, 'x86_64');
  assert.equal(elf.bits, 64);
  const armStub = Buffer.alloc(64);
  armStub[0] = 0x7f; armStub[1] = 0x45; armStub[2] = 0x4c; armStub[3] = 0x46;
  armStub[4] = 2; armStub[5] = 1;
  armStub.writeUInt16LE(183, 18);
  assert.equal(lambda.detectElfArchitecture(armStub).architecture, 'arm64');
  assert.throws(() => lambda.detectElfArchitecture(Buffer.from('not an elf')), /Not an ELF/);

  // Cloud Run service request JSON shape (CPU + GPU mapping)
  const cpuReq = cloudrun.buildServiceRequest({ projectId: 'p1', region: 'us-central1', serviceName: 'rattle-cpu', cpu: 2, memory: '4Gi', concurrency: 8, timeoutInSeconds: 300, minInstances: 0, maxInstances: 2, serviceAccount: 'svc@p1.iam.gserviceaccount.com', image: 'img:latest' });
  const c0 = cpuReq.service.template.containers[0];
  assert.equal(c0.image, 'img:latest');
  assert.equal(c0.resources.limits.cpu, '2');
  assert.equal(c0.resources.limits.memory, '4Gi');
  assert.equal(c0.resources.limits['nvidia.com/gpu'], undefined);
  assert.equal(cpuReq.service.template.maxInstanceRequestConcurrency, 8);
  assert.equal(cpuReq.service.template.timeout, '300s');
  assert.deepEqual(cpuReq.service.template.scaling, { minInstanceCount: 0, maxInstanceCount: 2 });
  assert.equal(cpuReq.service.template.serviceAccount, 'svc@p1.iam.gserviceaccount.com');
  assert.equal(cpuReq.service.template.nodeSelector, undefined);
  assert.equal(cpuReq.service.template.annotations, undefined);
  const gpuReq = cloudrun.buildServiceRequest({ projectId: 'p1', region: 'us-central1', serviceName: 'rattle-gpu', cpu: 4, memory: '16Gi', concurrency: 1, timeoutInSeconds: 600, gpu: { enabled: true, type: 'nvidia-l4', count: 1 } });
  const g0 = gpuReq.service.template.containers[0];
  assert.equal(g0.resources.limits.cpu, '4');
  assert.equal(g0.resources.limits.memory, '16Gi');
  assert.equal(g0.resources.limits['nvidia.com/gpu'], '1');
  assert.equal(gpuReq.service.template.nodeSelector['run.googleapis.com/accelerator'], 'nvidia-l4');
  assert.equal(gpuReq.service.template.annotations['run.googleapis.com/gpu-type'], 'nvidia-l4');
  assert.equal(gpuReq.service.template.annotations['run.googleapis.com/accelerator'], 'nvidia-l4');
  assert.ok(g0.env.some((e) => e.name === 'NVIDIA_DRIVER_CAPABILITIES' && e.value === 'compute,utility'));
  const gpuOff = cloudrun.buildServiceRequest({ projectId: 'p1', region: 'us-central1', serviceName: 'rattle-gpu-off', gpu: { enabled: false } });
  assert.equal(gpuOff.service.template.containers[0].resources.limits['nvidia.com/gpu'], undefined);
  assert.equal(gpuOff.service.template.nodeSelector, undefined);
  assert.throws(() => cloudrun.buildServiceRequest({ projectId: 'p1', cpu: 'abc' }), /Invalid cpu/);
  assert.throws(() => cloudrun.buildServiceRequest({ projectId: 'p1', memory: 'lots' }), /Invalid memory/);
  assert.throws(() => cloudrun.buildServiceRequest({ projectId: 'p1', gpu: { enabled: true, count: 2 } }), /gpu\.count/);
  const sname = cloudrun.speculateServiceName({ cpu: 2, memory: '4Gi', region: 'us-central1' });
  assert.equal(sname, cloudrun.speculateServiceName({ cpu: 2, memory: '4Gi', region: 'us-central1' }));
  assert.match(sname, /^remotion-rattle-[0-9a-f]{8}$/);
  assert.match(cloudrun.normalizeServiceConfig({ projectId: 'p1', memory: 4096 }).memory, /^4096Mi$/);

  // input validation on render entry points (no network touched)
  await assert.rejects(lambda.renderMediaOnLambda({ functionName: 'f', serveUrl: 'x', composition: '', bucketName: 'b' }), /composition/);
  await assert.rejects(lambda.renderMediaOnLambda({ functionName: 'f', serveUrl: '', composition: 'main', bucketName: 'b' }), /serveUrl/);
  await assert.rejects(lambda.renderMediaOnLambda({ functionName: 'f', serveUrl: 'x', composition: 'main', bucketName: 'b', framesPerLambda: 0 }), /framesPerLambda/);
  await assert.rejects(lambda.renderMediaOnLambda({ functionName: 'f', serveUrl: 'x', composition: 'main', bucketName: 'b', maxLambdaConcurrency: -1 }), /maxLambdaConcurrency/);
  await assert.rejects(lambda.renderMediaOnLambda({ functionName: 'f', serveUrl: 'x', composition: 'main', bucketName: 'b', codec: 'av1-unknown' }), /Unsupported codec/);
  await assert.rejects(lambda.deployFunction({}), /refusing to call live AWS|AWS credentials|no endpoint/i);
  await assert.rejects(cloudrun.deployService({ projectId: 'p1', region: 'us-central1' }), /access token|credentials/i);

  // HMAC webhook unit checks (constant-time verify)
  const payload = { type: 'success', payload: { renderId: 'r1', ok: true } };
  const signed = lambda.signWebhook({ payload, secret: 's3cret' });
  assert.equal(signed.header, 'x-remotion-signature');
  assert.equal(signed.signature, crypto.createHmac('sha256', 's3cret').update(JSON.stringify(payload)).digest('hex'));
  assert.equal(signed.signature.length, 64);
  assert.equal(lambda.verifyWebhook({ body: JSON.stringify(payload), signature: signed.signature, secret: 's3cret' }), true);
  assert.equal(lambda.verifyWebhook({ body: JSON.stringify(payload), headers: signed.headers, secret: 's3cret' }), true);
  assert.equal(lambda.verifyWebhook({ body: JSON.stringify(payload) + ' ', signature: signed.signature, secret: 's3cret' }), false);
  assert.equal(lambda.verifyWebhook({ body: JSON.stringify(payload), signature: signed.signature, secret: 'wrong' }), false);
  assert.equal(lambda.verifyWebhook({ body: JSON.stringify(payload), signature: signed.signature.toUpperCase(), secret: 's3cret' }), true);
  assert.equal(lambda.verifyWebhook({ body: JSON.stringify(payload), signature: '', secret: 's3cret' }), false);
  assert.equal(lambda.verifyWebhook({ body: JSON.stringify(payload), secret: 's3cret' }), false);
});

// ===========================================================================
// TEST 2: SigV4 signing + AWS mock HTTP request shapes (Lambda/S3/DynamoDB)
// ===========================================================================
await test('SigV4 + AWS mock HTTP: deployFunction provided.al2023/nodejs22.x/arm64 validation/dryRun, deploySite HTTP fetch, S3/DynamoDB signed calls', async () => {
  const emu = await createAwsEmulator({ credentials: TEST_CREDS });
  onClose(() => emu.close());
  const creds = TEST_CREDS;

  // --- deployFunction default custom runtime (provided.al2023) ---
  const before = emu.requests.length;
  const fn = await lambda.deployFunction({
    region: 'us-east-1',
    memorySizeInMb: 512,
    timeoutInSeconds: 60,
    architecture: 'x86_64',
    runtimeMode: 'custom',
    endpoint: emu.url,
    credentials: creds,
  });
  assert.equal(fn.deployed, true);
  assert.equal(fn.action, 'created');
  assert.equal(fn.runtime, 'provided.al2023');
  assert.equal(fn.handler, 'bootstrap');
  assert.equal(fn.architecture, 'x86_64');
  assert.equal(fn.functionName, lambda.speculateFunctionName({ memorySizeInMb: 512, timeoutInSeconds: 60, architecture: 'x86_64', region: 'us-east-1', runtimeMode: 'custom' }));
  assert.equal(fn.functionArn, `arn:aws:lambda:us-east-1:123456789012:function:${fn.functionName}`);

  const createReq = emu.requests.slice(before).find((r) => r.service === 'lambda' && r.method === 'POST' && r.path === '/2015-03-31/functions');
  assert.ok(createReq, 'CreateFunction request captured');
  assert.match(createReq.headers.authorization, /^AWS4-HMAC-SHA256 Credential=AKIATESTCLOUDWORKER\/\d{8}\/us-east-1\/lambda\/aws4_request, SignedHeaders=[a-z0-9;-]+, Signature=[0-9a-f]{64}$/);
  const sigCheck = independentVerifySigV4(createReq, { [creds.accessKeyId]: creds.secretAccessKey });
  assert.equal(sigCheck.valid, true, `independent SigV4 verification failed: ${JSON.stringify(sigCheck)}`);
  assert.equal(sigCheck.service, 'lambda');
  assert.equal(createReq.bodyJson.Runtime, 'provided.al2023');
  assert.equal(createReq.bodyJson.Handler, 'bootstrap');
  assert.deepEqual(createReq.bodyJson.Architectures, ['x86_64']);
  assert.equal(createReq.bodyJson.MemorySize, 512);
  assert.equal(createReq.bodyJson.Timeout, 60);
  assert.equal(createReq.bodyJson.FunctionName, fn.functionName);
  assert.match(createReq.bodyJson.Role, /^arn:aws:iam::123456789012:role\//);
  assert.ok(createReq.bodyJson.Environment.Variables.REMOTION_RATTLE_RUNTIME_MODE === 'custom');

  // Verify zip payload independently with Python zipfile + SHA-256 of binary
  const zipBuf = Buffer.from(createReq.bodyJson.Code.ZipFile, 'base64');
  assert.equal(fn.codeSha256, crypto.createHash('sha256').update(zipBuf).digest('base64'));
  assert.equal(fn.zipBytes, zipBuf.length);
  const zipPath = path.join(TEST_OUT, 'deployed-x86_64.zip');
  fs.writeFileSync(zipPath, zipBuf);
  const zipInfo = readZipInfo(zipPath);
  assert.equal(zipInfo.bad, null);
  for (const member of ['bootstrap', 'bin/remotion-rattle', 'cloud/lambda/runtime/handler.js', 'cloud/lambda/runtime/runtime.mjs', 'cloud/shared/worker-core.js', 'cloud/shared/sigv4.js', 'cloud/shared/webhook.js', 'cloud/shared/s3-client.js']) {
    assert.ok(zipInfo.names.includes(member), `zip missing ${member}`);
  }
  assert.equal(zipInfo.info.bootstrap.mode, '0o755');
  assert.equal(zipInfo.info['bin/remotion-rattle'].mode, '0o755');
  assert.equal(zipInfo.bin_sha256, sha256(fs.readFileSync(RATTLE_BIN)));
  assert.match(zipInfo.bootstrap_text, /^#!\/bin\/sh/);
  // Mock Lambda map has the function entry with expected runtime/arch
  const storedFn = emu.functions.get(fn.functionName);
  assert.ok(storedFn, 'function entry stored in mock Lambda');
  assert.equal(storedFn.config.Runtime, 'provided.al2023');
  assert.deepEqual(storedFn.config.Architectures, ['x86_64']);
  assert.equal(storedFn.config.CodeSha256, fn.codeSha256);
  assert.equal(storedFn.zip.length, zipBuf.length);

  // --- redeploy same config: 409 -> UpdateFunctionCode + UpdateFunctionConfiguration ---
  const before2 = emu.requests.length;
  const fn2 = await lambda.deployFunction({
    region: 'us-east-1',
    memorySizeInMb: 768,
    timeoutInSeconds: 90,
    architecture: 'x86_64',
    runtimeMode: 'custom',
    functionName: fn.functionName,
    endpoint: emu.url,
    credentials: creds,
  });
  assert.equal(fn2.action, 'updated');
  const updateReqs = emu.requests.slice(before2);
  const codeReq = updateReqs.find((r) => r.method === 'PUT' && r.path.endsWith('/code'));
  const confReq = updateReqs.find((r) => r.method === 'PUT' && r.path.endsWith('/configuration'));
  assert.ok(codeReq && confReq, 'update code + configuration requests captured');
  assert.equal(independentVerifySigV4(codeReq, { [creds.accessKeyId]: creds.secretAccessKey }).valid, true);
  assert.equal(independentVerifySigV4(confReq, { [creds.accessKeyId]: creds.secretAccessKey }).valid, true);
  assert.equal(confReq.bodyJson.MemorySize, 768);
  assert.equal(confReq.bodyJson.Timeout, 90);
  assert.equal(emu.functions.get(fn.functionName).config.MemorySize, 768);

  // --- nodejs22.x managed runtime mode ---
  const fnNode = await lambda.deployFunction({ region: 'us-east-1', memorySizeInMb: 256, timeoutInSeconds: 30, runtimeMode: 'nodejs22.x', functionName: 'rattle-nodejs-test', endpoint: emu.url, credentials: creds });
  assert.equal(fnNode.runtime, 'nodejs22.x');
  assert.equal(fnNode.handler, 'index.handler');
  const nodeReq = emu.requests.find((r) => r.service === 'lambda' && r.path === '/2015-03-31/functions' && r.bodyJson && r.bodyJson.FunctionName === 'rattle-nodejs-test');
  assert.equal(nodeReq.bodyJson.Runtime, 'nodejs22.x');
  assert.equal(nodeReq.bodyJson.Handler, 'index.handler');
  const nodeZip = Buffer.from(nodeReq.bodyJson.Code.ZipFile, 'base64');
  const nodeZipPath = path.join(TEST_OUT, 'deployed-nodejs.zip');
  fs.writeFileSync(nodeZipPath, nodeZip);
  const nodeZipInfo = readZipInfo(nodeZipPath);
  assert.ok(nodeZipInfo.names.includes('index.js'));
  assert.match(nodeZipInfo.bootstrap_text, /runtime\.mjs/);
  assert.equal(emu.functions.get('rattle-nodejs-test').config.Runtime, 'nodejs22.x');
  // Extract the nodejs22.x zip and load its index.js handler -> proves the packaged layout resolves.
  const extractNodeDir = path.join(TEST_OUT, 'extracted-nodejs');
  fs.rmSync(extractNodeDir, { recursive: true, force: true });
  fs.mkdirSync(extractNodeDir, { recursive: true });
  const unzipNode = spawnSync('python3', ['-c', 'import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])', nodeZipPath, extractNodeDir], { encoding: 'utf8' });
  assert.equal(unzipNode.status, 0, unzipNode.stderr);
  const extractedIndex = require(path.join(extractNodeDir, 'index.js'));
  assert.equal(typeof extractedIndex.handler, 'function');
  // Extract the custom runtime zip and verify worker-core resolves the bundled Rattle ELF.
  const extractCustomDir = path.join(TEST_OUT, 'extracted-custom');
  fs.rmSync(extractCustomDir, { recursive: true, force: true });
  fs.mkdirSync(extractCustomDir, { recursive: true });
  const unzipCustom = spawnSync('python3', ['-c', 'import zipfile,sys; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])', zipPath, extractCustomDir], { encoding: 'utf8' });
  assert.equal(unzipCustom.status, 0, unzipCustom.stderr);
  // Python's extractall() does not restore Unix permission bits (unzip does; zip stores 0755 - asserted above).
  fs.chmodSync(path.join(extractCustomDir, 'bin', 'remotion-rattle'), 0o755);
  fs.chmodSync(path.join(extractCustomDir, 'bootstrap'), 0o755);
  const resolveProbe = spawnSync('node', ['-e', "const core=require('./cloud/shared/worker-core.js'); process.stdout.write(core.resolveRattleBinary());"], { cwd: extractCustomDir, encoding: 'utf8', env: { ...process.env, REMOTION_RATTLE_BIN: '' } });
  assert.equal(resolveProbe.status, 0, resolveProbe.stderr);
  assert.equal(resolveProbe.stdout, path.join(extractCustomDir, 'bin', 'remotion-rattle'));
  assert.equal(sha256(fs.readFileSync(resolveProbe.stdout)), sha256(fs.readFileSync(RATTLE_BIN)));

  // --- ARM64 validation: must reject x86-64 Rattle binary, accept valid AArch64 ELF stub ---
  await assert.rejects(
    lambda.deployFunction({ region: 'us-east-1', architecture: 'arm64', runtimeMode: 'custom', functionName: 'rattle-arm64-bad', endpoint: emu.url, credentials: creds }),
    /ELF architecture mismatch.*x86_64.*arm64.*e_machine=183/s
  );
  assert.equal(emu.functions.has('rattle-arm64-bad'), false);
  const armStub = Buffer.alloc(64);
  armStub[0] = 0x7f; armStub[1] = 0x45; armStub[2] = 0x4c; armStub[3] = 0x46;
  armStub[4] = 2; armStub[5] = 1;
  armStub.writeUInt16LE(183, 18);
  const fnArm = await lambda.deployFunction({ region: 'us-east-1', architecture: 'arm64', runtimeMode: 'custom', functionName: 'rattle-arm64-stub', rattleBinary: armStub, endpoint: emu.url, credentials: creds });
  assert.equal(fnArm.architecture, 'arm64');
  assert.equal(fnArm.rattleBinary.eMachine, 183);
  assert.deepEqual(emu.functions.get('rattle-arm64-stub').config.Architectures, ['arm64']);
  const armReq = emu.requests.find((r) => r.service === 'lambda' && r.path === '/2015-03-31/functions' && r.bodyJson && r.bodyJson.FunctionName === 'rattle-arm64-stub');
  const armZipInfo = readZipInfo((() => { const p = path.join(TEST_OUT, 'deployed-arm64.zip'); fs.writeFileSync(p, Buffer.from(armReq.bodyJson.Code.ZipFile, 'base64')); return p; })());
  assert.equal(armZipInfo.info['bin/remotion-rattle'].size, 64);

  // --- dryRun: builds artifacts + manifest without any API call ---
  const reqCountBeforeDry = emu.requests.length;
  const dry = await lambda.deployFunction({ region: 'us-east-1', memorySizeInMb: 512, timeoutInSeconds: 60, runtimeMode: 'custom', dryRun: true, outDir: path.join(TEST_OUT, 'dryrun'), functionName: 'rattle-dryrun-test' });
  assert.equal(dry.action, 'dry-run');
  assert.equal(dry.deployed, false);
  assert.ok(fs.existsSync(dry.zipPath) && fs.statSync(dry.zipPath).size === dry.zipBytes);
  assert.ok(fs.existsSync(dry.manifestPath));
  const dryManifest = JSON.parse(fs.readFileSync(dry.manifestPath, 'utf8'));
  assert.equal(dryManifest.dryRun, true);
  assert.equal(dryManifest.runtime, 'provided.al2023');
  assert.equal(dryManifest.codeSha256, dry.codeSha256);
  assert.equal(emu.requests.length, reqCountBeforeDry, 'dryRun must not call AWS');

  // --- deploySite -> content-addressed S3 keys + HTTP serveUrl fetched synchronously ---
  const site = await lambda.deploySite({ region: 'us-east-1', bucketName: 'rattle-sites', entryPoint: SCENE_48_PATH, endpoint: emu.url, credentials: creds });
  assert.equal(site.uploaded, true);
  assert.equal(site.siteName, `rattle-site-${site.contentHash.slice(0, 12)}`);
  assert.equal(site.contentHash.length, 64);
  assert.equal(site.serveUrl, `${emu.url}/rattle-sites/sites/${site.siteName}/scene.rscene`);
  assert.equal(site.manifest.compositions[0].width, 320);
  assert.equal(site.manifest.compositions[0].durationInFrames, 48);
  assert.ok(emu.s3Keys('rattle-sites').includes(`sites/${site.siteName}/scene.rscene`));
  assert.ok(emu.s3Keys('rattle-sites').includes(`sites/${site.siteName}/manifest.json`));
  const sitePut = [...emu.requests].reverse().find((r) => r.service === 's3' && r.method === 'PUT' && r.path.endsWith(`/sites/${site.siteName}/scene.rscene`));
  assert.ok(sitePut, 'signed S3 site PUT captured');
  assert.equal(independentVerifySigV4(sitePut, { [creds.accessKeyId]: creds.secretAccessKey }).valid, true);
  // Public site bucket GET (anonymous GET under sites/) - worker fetches scene over HTTP like Lambda
  const fetched = await sharedHttp.httpRequest({ method: 'GET', url: site.serveUrl });
  assert.equal(fetched.statusCode, 200);
  assert.equal(fetched.body.toString('utf8'), fs.readFileSync(SCENE_48_PATH, 'utf8'));
  assert.ok(emu.anonymousRequests.some((r) => r.path.endsWith(`/sites/${site.siteName}/scene.rscene`)));
  // Anonymous GET outside sites/ is rejected
  const denied = await sharedHttp.httpRequest({ method: 'GET', url: `${emu.url}/rattle-renders/renders/x/render.json` });
  assert.equal(denied.statusCode, 403);
  // getSites / deleteSite
  const sites = await lambda.getSites({ bucketName: 'rattle-sites', endpoint: emu.url, credentials: creds });
  assert.equal(sites.length, 1);
  assert.equal(sites[0].siteName, site.siteName);
  const scratch = await lambda.deploySite({ region: 'us-east-1', bucketName: 'rattle-sites', entryPoint: SCENE_8_PATH, siteName: 'scratch-site', endpoint: emu.url, credentials: creds });
  assert.equal(scratch.siteName, 'scratch-site');
  const delSite = await lambda.deleteSite({ bucketName: 'rattle-sites', siteName: 'scratch-site', endpoint: emu.url, credentials: creds });
  assert.equal(delSite.deleted, 2);
  assert.equal(emu.s3Get('rattle-sites', 'sites/scratch-site/scene.rscene'), null);

  // --- DynamoDB signed PutItem/GetItem ---
  const ddb = new lambda.DynamoDbClient({ region: 'us-east-1', endpoint: emu.url, credentials: creds });
  await ddb.putItem({ tableName: 'rattle-progress', item: { pk: { S: 'render#sigv4' }, status: { S: 'running' }, frames: { N: '48' } } });
  const got = await ddb.getItem({ tableName: 'rattle-progress', key: { pk: { S: 'render#sigv4' } } });
  assert.deepEqual(got, { pk: { S: 'render#sigv4' }, status: { S: 'running' }, frames: { N: '48' } });
  const ddbReq = [...emu.requests].reverse().find((r) => r.service === 'dynamodb' && r.headers['x-amz-target'] === 'DynamoDB_20120810.GetItem');
  assert.ok(ddbReq, 'DynamoDB GetItem request captured');
  const ddbSig = independentVerifySigV4(ddbReq, { [creds.accessKeyId]: creds.secretAccessKey });
  assert.equal(ddbSig.valid, true);
  assert.equal(ddbSig.service, 'dynamodb');
  assert.match(ddbReq.headers.authorization, /Credential=AKIATESTCLOUDWORKER\/\d{8}\/us-east-1\/dynamodb\/aws4_request/);

  // --- every captured signed request verified independently; zero unauthorized ---
  // (the only rejected request is the intentional anonymous GET outside sites/ above)
  assert.equal(emu.unauthorizedRequests.length, 1);
  assert.equal(emu.unauthorizedRequests[0].reason, 'missing_authorization');
  assert.equal(emu.unauthorizedRequests[0].path, '/rattle-renders/renders/x/render.json');
  let verified = 0;
  for (const r of emu.requests) {
    if (r.service === 'lambda' || r.service === 's3' || r.service === 'dynamodb') {
      const chk = independentVerifySigV4(r, { [creds.accessKeyId]: creds.secretAccessKey });
      assert.equal(chk.valid, true, `invalid SigV4 on ${r.service} ${r.method} ${r.path}: ${JSON.stringify(chk)}`);
      verified++;
    }
  }
  assert.ok(verified >= 8, `expected many signed requests verified, got ${verified}`);
  console.log(`      [sigv4] independently verified ${verified} captured AWS requests (Lambda/S3/DynamoDB); 0 unauthorized`);
});

// ===========================================================================
// TEST 3: provided.al2023 custom runtime loop against mock Lambda Runtime API
// ===========================================================================
await test('custom runtime provided.al2023: bootstrap/runtime.mjs polls /next, posts /response for chunk+finalize, /error with header for malformed event', async () => {
  const emu = await createAwsEmulator({ credentials: TEST_CREDS });
  const runtimeApi = await createRuntimeApiEmulator();
  let child = null;
  onClose(async () => {
    if (child && child.exitCode === null) {
      try { child.kill('SIGKILL'); } catch (e) {}
    }
    await runtimeApi.close();
    await emu.close();
  });

  // Prepare site + render metadata (2 chunks: frames 0..4 and 4..8 of 64x64@24 8-frame scene)
  const site = await lambda.deploySite({ region: 'us-east-1', bucketName: 'runtime-bucket', entryPoint: SCENE_8_PATH, endpoint: emu.url, credentials: TEST_CREDS });
  const storage = new S3Storage({ endpoint: emu.url, region: 'us-east-1', credentials: TEST_CREDS, forcePathStyle: true });
  const renderId = 'rt-render-001';
  const chunks = lambda.splitFrameRange({ start: 0, end: 8, framesPerLambda: 4 });
  const nowIso = new Date().toISOString();
  await storage.putJson('runtime-bucket', `renders/${renderId}/render.json`, {
    schema: 'remotion-rattle.render.v1',
    renderId,
    type: 'media',
    createdAt: nowIso,
    startedAt: nowIso,
    region: 'us-east-1',
    functionName: 'remotion-render-runtime',
    bucketName: 'runtime-bucket',
    storageKind: 's3',
    serveUrl: site.serveUrl,
    composition: 'main',
    codec: 'h264',
    crf: 18,
    pixelFormat: 'yuv420p',
    audioCodec: 'aac',
    muted: false,
    privacy: 'private',
    outName: 'out.mp4',
    outPrefix: '',
    frameRange: [0, 8],
    chunks,
    expectedChunks: 2,
    framesPerLambda: 4,
    memorySizeInMb: 256,
    timeoutInSeconds: 60,
    architecture: 'x86_64',
    width: 64,
    height: 64,
    fps: 24,
    durationInFrames: 8,
    webhook: null,
  });

  const workRoot = path.join(TEST_OUT, 'runtime-work');
  fs.mkdirSync(workRoot, { recursive: true });
  let childStdout = '';
  let childStderr = '';
  child = spawn(path.join(REPO_ROOT, 'cloud', 'lambda', 'runtime', 'bootstrap'), [], {
    env: {
      ...process.env,
      AWS_LAMBDA_RUNTIME_API: runtimeApi.hostPort,
      S3_ENDPOINT: emu.url,
      AWS_REGION: 'us-east-1',
      AWS_DEFAULT_REGION: 'us-east-1',
      AWS_ACCESS_KEY_ID: TEST_CREDS.accessKeyId,
      AWS_SECRET_ACCESS_KEY: TEST_CREDS.secretAccessKey,
      REMOTION_RATTLE_BIN: RATTLE_BIN,
      REMOTION_WORK_ROOT: workRoot,
      REMOTION_CANCEL_POLL_MS: '200',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', (d) => { if (childStdout.length < 65536) childStdout += d.toString(); });
  child.stderr.on('data', (d) => { if (childStderr.length < 65536) childStderr += d.toString(); });

  // Runtime starts by polling GET /invocation/next
  await runtimeApi.waitFor(() => runtimeApi.polls.length >= 1, { timeoutMs: 10000, label: 'first /next poll from bootstrap' });
  assert.equal(runtimeApi.polls[0].method, 'GET');
  assert.equal(runtimeApi.polls[0].path, '/2018-06-01/runtime/invocation/next');
  assert.match(String(runtimeApi.polls[0].headers.accept || ''), /application\/json/);
  assert.equal(child.exitCode, null, `runtime child should be alive; stderr=${childStderr}`);

  // Invocation 1: chunk 0 (not final)
  const ev0 = {
    type: 'chunk', renderId, bucketName: 'runtime-bucket', s3Bucket: 'runtime-bucket', region: 'us-east-1', functionName: 'remotion-render-runtime',
    chunkIndex: 0, start: 0, end: 4, serveUrl: site.serveUrl, composition: 'main', codec: 'h264', crf: 18, pixelFormat: 'yuv420p', muted: false,
    memorySizeInMb: 256, expectedChunks: 2, framesPerLambda: 4, maxLambdaConcurrency: 2,
  };
  runtimeApi.enqueue(ev0, { requestId: 'rt-req-0001' });
  await runtimeApi.waitFor(() => runtimeApi.responses.has('rt-req-0001'), { timeoutMs: 30000, label: 'chunk-0 /response' });
  const resp0 = runtimeApi.responses.get('rt-req-0001');
  assert.equal(resp0.requestId, 'rt-req-0001');
  assert.equal(resp0.json.ok, true);
  assert.equal(resp0.json.chunkIndex, 0);
  assert.equal(resp0.json.frames, 4);
  assert.equal(resp0.json.finalized, false);
  assert.equal(resp0.headers['content-type'], 'application/json');
  assert.ok(emu.s3Keys('runtime-bucket').some((k) => k.startsWith(`renders/${renderId}/chunks/chunk_000_0_4`)), 'chunk 0 mp4 uploaded to mock S3');

  // Invocation 2: chunk 1 -> auto-finalize (stills + audio mux + upload final)
  const ev1 = { ...ev0, chunkIndex: 1, start: 4, end: 8 };
  runtimeApi.enqueue(ev1, { requestId: 'rt-req-0002' });
  await runtimeApi.waitFor(() => runtimeApi.responses.has('rt-req-0002'), { timeoutMs: 30000, label: 'chunk-1 /response' });
  const resp1 = runtimeApi.responses.get('rt-req-0002');
  assert.equal(resp1.json.ok, true);
  assert.equal(resp1.json.chunkIndex, 1);
  assert.equal(resp1.json.finalized, true);

  // Progress + final output in mock S3, verified with ffprobe
  const progressDoc = await storage.getJson('runtime-bucket', `renders/${renderId}/progress.json`);
  assert.equal(progressDoc.done, true);
  assert.equal(progressDoc.outputFile, `s3://runtime-bucket/renders/${renderId}/out.mp4`);
  const outObj = await storage.getObject({ bucket: 'runtime-bucket', key: `renders/${renderId}/out.mp4` });
  const outPath = path.join(TEST_OUT, 'runtime-out.mp4');
  fs.writeFileSync(outPath, outObj.body);
  const v = runFfprobeVideo(outPath);
  assert.equal(v.width, 64);
  assert.equal(v.height, 64);
  assert.equal(String(v.nb_read_frames), '8');
  assert.equal(v.codec_name, 'h264');
  const a = runFfprobeAudio(outPath);
  assert.ok(a && a.codec_name === 'aac', 'audio muxed by finalize');

  // Runtime kept polling /next; all polls are GET with Accept header
  await runtimeApi.waitFor(() => runtimeApi.polls.length >= 3, { timeoutMs: 5000, label: 'third /next poll' });
  assert.ok(runtimeApi.polls.every((p) => p.method === 'GET' && p.path === '/2018-06-01/runtime/invocation/next' && /application\/json/.test(String(p.headers.accept || ''))));

  // Invocation 3: malformed event -> must POST /error with error type header
  runtimeApi.enqueue({ type: 'chunk', renderId: 'malformed-render' }, { requestId: 'rt-bad-0003' });
  await runtimeApi.waitFor(() => runtimeApi.errors.has('rt-bad-0003'), { timeoutMs: 15000, label: 'malformed /error' });
  const errEntry = runtimeApi.errors.get('rt-bad-0003');
  assert.equal(errEntry.requestId, 'rt-bad-0003');
  assert.ok(errEntry.headers['lambda-runtime-function-error-type'], 'Lambda-Runtime-Function-Error-Type header present');
  assert.equal(errEntry.headers['lambda-runtime-function-error-type'], 'Runtime.HandlerError');
  assert.match(errEntry.json.errorMessage, /Invalid chunk event/);
  assert.equal(runtimeApi.responses.has('rt-bad-0003'), false);
  assert.equal(runtimeApi.responses.size, 2);
  assert.deepEqual(Array.from(runtimeApi.responses.keys()).sort(), ['rt-req-0001', 'rt-req-0002']);
  assert.equal(runtimeApi.queued.every((q) => q.delivered), true);

  // Clean child shutdown
  child.kill('SIGTERM');
  await new Promise((resolve) => {
    const t = setTimeout(() => { try { child.kill('SIGKILL'); } catch (e) {} resolve(); }, 1500);
    child.once('exit', () => { clearTimeout(t); resolve(); });
  });
  assert.notEqual(child.exitCode, null);
  console.log(`      [runtime] polls=${runtimeApi.polls.length} responses=${runtimeApi.responses.size} errors=${runtimeApi.errors.size}; ffprobe 64x64 frames=${v.nb_read_frames} audio=${a.codec_name}; stderr=${JSON.stringify(childStderr.slice(0, 120))}`);
});

// ===========================================================================
// TEST 4: full fan-out render via local Lambda emulator (real Rattle + ffmpeg)
// ===========================================================================
let firstRenderEvidence = null;
await test('Lambda emulator E2E: renderMediaOnLambda fan-out (4 chunks), progress progression, ffprobe 48 frames, HMAC webhook, determinism, still PNG', async () => {
  const emu = await lambda.startLambdaEmulator({ credentials: TEST_CREDS, defaultLambdaConcurrency: 8 });
  const receiver = await createWebhookReceiver();
  onClose(async () => {
    await receiver.close();
    await emu.close();
  });
  const fn = await lambda.deployFunction({ region: 'us-east-1', memorySizeInMb: 512, timeoutInSeconds: 120, architecture: 'x86_64', runtimeMode: 'custom', endpoint: emu.url, credentials: TEST_CREDS });
  const site = await lambda.deploySite({ region: 'us-east-1', bucketName: 'rattle-sites', entryPoint: SCENE_48_PATH, endpoint: emu.url, credentials: TEST_CREDS });
  assert.match(site.serveUrl, new RegExp(`^${emu.url.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}/rattle-sites/sites/`));

  const baseOptions = {
    region: 'us-east-1',
    functionName: fn.functionName,
    serveUrl: site.serveUrl,
    composition: 'main',
    codec: 'h264',
    crf: 18,
    pixelFormat: 'yuv420p',
    audioCodec: 'aac',
    muted: false,
    privacy: 'private',
    framesPerLambda: 12,
    maxLambdaConcurrency: 4,
    concurrency: 1,
    memorySizeInMb: 512,
    timeoutInSeconds: 120,
    bucketName: 'rattle-renders',
    s3OutputBucket: 'rattle-renders',
    endpoint: emu.url,
    credentials: TEST_CREDS,
  };

  async function runRender(webhook, jobId) {
    const res = await lambda.renderMediaOnLambda({ ...baseOptions, webhook: { url: webhook.url, secret: WEBHOOK_SECRET, customData: { jobId } } });
    assert.equal(res.expectedChunks, 4);
    assert.deepEqual(res.chunks.map((c) => [c.start, c.end, c.frames]), [[0, 12, 12], [12, 24, 12], [24, 36, 12], [36, 48, 12]]);
    assert.equal(Object.keys(res).includes('waitForCompletion'), false, 'waitForCompletion must be non-enumerable');
    assert.equal(typeof res.waitForCompletion, 'function');
    assert.equal(typeof res.wait, 'function');
    const samples = [];
    const deadline = Date.now() + 90000;
    let final = null;
    while (Date.now() < deadline) {
      const p = await lambda.getRenderProgress({ renderId: res.renderId, bucketName: 'rattle-renders', endpoint: emu.url, credentials: TEST_CREDS });
      samples.push({ at: Date.now(), overallProgress: p.overallProgress, chunksCompleted: p.chunksCompleted, done: p.done });
      if (p.done || p.fatalErrorEncountered || p.cancelled) {
        final = p;
        break;
      }
      await sleep(2);
    }
    assert.ok(final, `render ${res.renderId} did not finish; samples=${JSON.stringify(samples.slice(-5))}`);
    return { res, final, samples };
  }

  // ---------- run 1 ----------
  const run1 = await runRender(receiver, 'test-1');
  const { res: r1, final: f1, samples: s1 } = run1;
  assert.equal(f1.done, true);
  assert.equal(f1.cancelled, false);
  assert.equal(f1.fatalErrorEncountered, false);
  assert.deepEqual(f1.errors, []);
  assert.equal(f1.overallProgress, 1);
  assert.equal(f1.progress, 1);
  assert.equal(f1.renderedFrames, 48);
  assert.equal(f1.encodedFrames, 48);
  assert.equal(f1.chunksCompleted, 4);
  assert.equal(f1.expectedChunks, 4);
  assert.equal(f1.framesPerLambda, 12);
  assert.equal(f1.outputFile, `s3://rattle-renders/renders/${r1.renderId}/out.mp4`);
  assert.equal(f1.timeToFinishInSeconds >= 0, true);
  assert.equal(f1.webhook.delivered, true);
  assert.equal(f1.webhook.statusCode, 200);
  assert.equal(f1.webhook.attempts, 1);
  assert.ok(f1.cost.accruedSoFarInUsd > 0, 'accrued cost positive');
  assert.ok(f1.cost.estimatedTotalInUsd >= f1.cost.accruedSoFarInUsd, 'estimated total >= accrued');
  assert.equal(f1.lambdasInvoked, 4);
  // progress monotonic non-decreasing, with an intermediate sample strictly between 0 and 1
  for (let i = 1; i < s1.length; i++) assert.ok(s1[i].overallProgress >= s1[i - 1].overallProgress - 1e-9, `progress went backwards at sample ${i}: ${JSON.stringify(s1.slice(i - 1, i + 1))}`);
  const intermediate = s1.find((s) => s.overallProgress > 0 && s.overallProgress < 1);
  assert.ok(intermediate, `expected intermediate progress sample in (0,1); samples=${JSON.stringify(s1.slice(0, 12))}`);
  assert.ok(s1[s1.length - 1].overallProgress === 1);

  // per-chunk SHA-256 + cost recorded
  const chunkKeys1 = emu.s3Keys('rattle-renders').filter((k) => k.startsWith(`renders/${r1.renderId}/chunks/`) && k.endsWith('.json'));
  assert.equal(chunkKeys1.length, 4);
  const chunkResults1 = chunkKeys1.sort().map((k) => JSON.parse(emu.s3Get('rattle-renders', k).toString('utf8')));
  for (const c of chunkResults1) {
    assert.match(c.sha256, /^[0-9a-f]{64}$/);
    assert.match(c.rawSha256, /^[0-9a-f]{64}$/);
    assert.ok(c.bytes > 0 && c.durationMs > 0);
    assert.ok(c.costPerWorker.accruedSoFarInUsd > 0);
  }
  assert.equal(new Set(chunkResults1.map((c) => c.sha256)).size, 4);

  // Let the finalizing invocation finish returning before inspecting its log status.
  await emu.idle();
  // emulator invocation log: 4 async chunk invocations with expected payload fields
  const eventInvocations1 = emu.invocations.filter((i) => i.functionName === fn.functionName && i.invocationType === 'Event');
  assert.equal(eventInvocations1.length, 4);
  assert.deepEqual(eventInvocations1.map((i) => i.payload.chunkIndex).sort(), [0, 1, 2, 3]);
  for (const inv of eventInvocations1) {
    assert.equal(inv.payload.type, 'chunk');
    assert.equal(inv.payload.renderId, r1.renderId);
    assert.equal(inv.payload.s3Bucket, 'rattle-renders');
    assert.equal(inv.payload.serveUrl, site.serveUrl);
    assert.equal(inv.payload.maxLambdaConcurrency, 4);
    assert.equal(inv.status, 'success');
  }
  // worker genuinely fetched the scene over HTTP from mock S3 (public sites/ prefix)
  assert.ok(emu.anonymousRequests.some((r) => r.method === 'GET' && r.path.includes(`/sites/${site.siteName}/scene.rscene`)), 'worker HTTP GET of site scene observed');

  // independent SigV4 verification of Lambda invoke + S3 chunk upload requests
  const invokeReqs = emu.requests.filter((r) => r.service === 'lambda' && r.method === 'POST' && r.path.includes('/invocations'));
  assert.ok(invokeReqs.length >= 4);
  assert.equal(independentVerifySigV4(invokeReqs[0], { [TEST_CREDS.accessKeyId]: TEST_CREDS.secretAccessKey }).valid, true);
  const chunkPut = emu.requests.find((r) => r.service === 's3' && r.method === 'PUT' && r.path.includes(`/renders/${r1.renderId}/chunks/chunk_`));
  assert.ok(chunkPut, 'chunk upload signed request captured');
  assert.equal(independentVerifySigV4(chunkPut, { [TEST_CREDS.accessKeyId]: TEST_CREDS.secretAccessKey }).valid, true);
  assert.equal(emu.unauthorizedRequests.length, 0);

  // download final output from mock S3 with signed GET and verify with ffprobe
  const storage = new S3Storage({ endpoint: emu.url, region: 'us-east-1', credentials: TEST_CREDS, forcePathStyle: true });
  const outObj1 = await storage.getObject({ bucket: 'rattle-renders', key: `renders/${r1.renderId}/out.mp4` });
  const out1Path = path.join(TEST_OUT, 'lambda-run1.mp4');
  fs.writeFileSync(out1Path, outObj1.body);
  const v1 = runFfprobeVideo(out1Path);
  assert.equal(v1.width, 320);
  assert.equal(v1.height, 180);
  assert.equal(String(v1.nb_read_frames), '48');
  assert.equal(v1.codec_name, 'h264');
  assert.equal(v1.pix_fmt, 'yuv420p');
  assert.equal(v1.r_frame_rate, '30/1');
  const a1 = runFfprobeAudio(out1Path);
  assert.ok(a1 && a1.codec_name === 'aac', 'audio stream aac present');

  // webhook signature verification
  const ev1 = await receiver.waitForEvent((e) => e.json && e.json.type === 'success' && e.json.payload && e.json.payload.renderId === r1.renderId, { timeoutMs: 5000, label: 'lambda success webhook' });
  assert.equal(ev1.json.type, 'success');
  assert.equal(ev1.json.payload.renderId, r1.renderId);
  assert.equal(ev1.json.payload.outputFile, f1.outputFile);
  assert.equal(ev1.json.payload.customData.jobId, 'test-1');
  const sigHeader = ev1.headers['x-remotion-signature'];
  assert.equal(sigHeader, lambda.createWebhookSignature(ev1.rawBody, WEBHOOK_SECRET));
  assert.equal(lambda.verifyWebhook({ body: ev1.rawBody, signature: sigHeader, secret: WEBHOOK_SECRET }), true);
  assert.equal(lambda.verifyWebhook({ headers: ev1.headers, body: ev1.rawBody, secret: WEBHOOK_SECRET }), true);
  // tamper by 1 byte -> verification fails
  const tampered = Buffer.from(ev1.rawBody);
  const pos = tampered.indexOf(Buffer.from('test-1'));
  assert.ok(pos > 0);
  tampered[pos] = tampered[pos] === 0x74 ? 0x54 : 0x74; // t <-> T
  assert.equal(lambda.verifyWebhook({ body: tampered, signature: sigHeader, secret: WEBHOOK_SECRET }), false);
  assert.equal(lambda.verifyWebhook({ body: ev1.rawBody, signature: sigHeader, secret: WEBHOOK_SECRET + 'x' }), false);
  assert.notEqual(lambda.signWebhook({ payload: ev1.json, secret: 'other-secret' }).signature, sigHeader);

  // ---------- run 2 (identical config -> deterministic chunks + decoded frames) ----------
  const run2 = await runRender(receiver, 'test-2');
  const { res: r2, final: f2 } = run2;
  assert.equal(f2.done, true);
  const chunkKeys2 = emu.s3Keys('rattle-renders').filter((k) => k.startsWith(`renders/${r2.renderId}/chunks/`) && k.endsWith('.json')).sort();
  const chunkResults2 = chunkKeys2.map((k) => JSON.parse(emu.s3Get('rattle-renders', k).toString('utf8')));
  assert.equal(chunkResults2.length, 4);
  for (let i = 0; i < 4; i++) {
    assert.equal(chunkResults2[i].rawSha256, chunkResults1[i].rawSha256, `chunk ${i} rawSha256 deterministic`);
    assert.equal(chunkResults2[i].sha256, chunkResults1[i].sha256, `chunk ${i} mp4 sha256 deterministic`);
  }
  const outObj2 = await storage.getObject({ bucket: 'rattle-renders', key: `renders/${r2.renderId}/out.mp4` });
  const out2Path = path.join(TEST_OUT, 'lambda-run2.mp4');
  fs.writeFileSync(out2Path, outObj2.body);
  const decoded1 = decodeFramesSha(out1Path);
  const decoded2 = decodeFramesSha(out2Path);
  assert.equal(decoded1, decoded2, 'decoded final frames SHA-256 identical across two identical runs');
  assert.equal(sha256(outObj1.body), sha256(outObj2.body), 'final MP4 bytes deterministic across identical runs');
  const ev2 = await receiver.waitForEvent((e) => e.json && e.json.type === 'success' && e.json.payload && e.json.payload.renderId === r2.renderId, { timeoutMs: 5000, label: 'second success webhook' });
  assert.equal(ev2.json.payload.customData.jobId, 'test-2');

  // ---------- renderStillOnLambda (PNG, sync RequestResponse invoke) ----------
  const still = await lambda.renderStillOnLambda({
    region: 'us-east-1',
    functionName: fn.functionName,
    serveUrl: site.serveUrl,
    composition: 'main',
    frame: 5,
    imageFormat: 'png',
    bucketName: 'rattle-renders',
    s3OutputBucket: 'rattle-renders',
    endpoint: emu.url,
    credentials: TEST_CREDS,
  });
  assert.equal(still.outputFile, `s3://rattle-renders/renders/${still.renderId}/still.png`);
  assert.equal(still.progress.done, true);
  assert.equal(still.progress.renderedFrames, 1);
  assert.equal(still.progress.overallProgress, 1);
  const stillObj = await storage.getObject({ bucket: 'rattle-renders', key: `renders/${still.renderId}/still.png` });
  const stillPath = path.join(TEST_OUT, 'lambda-still.png');
  fs.writeFileSync(stillPath, stillObj.body);
  const img = runFfprobeImage(stillPath);
  assert.equal(img.codec_name, 'png');
  assert.equal(img.width, 320);
  assert.equal(img.height, 180);
  await emu.idle();
  assert.ok(emu.invocations.some((i) => i.invocationType === 'RequestResponse' && i.status === 'success' && i.payload.type === 'still'));

  // ---------- explicit finalize event on completed render (idempotent) ----------
  const lc = new lambda.LambdaClient({ region: 'us-east-1', endpoint: emu.url, credentials: TEST_CREDS });
  const finRes = await lc.invoke({ functionName: fn.functionName, invocationType: 'RequestResponse', payload: { type: 'finalize', renderId: r1.renderId, bucketName: 'rattle-renders' } });
  assert.equal(finRes.statusCode, 200);
  const finJson = finRes.json();
  assert.equal(finJson.ok, true);
  assert.equal(finJson.alreadyFinalized, true);
  assert.equal(finJson.outputFile, f1.outputFile);

  // ---------- direct user payload { scene, frameRange } -> MP4 base64 ----------
  const directRes = await lc.invoke({ functionName: fn.functionName, invocationType: 'RequestResponse', payload: { scene: fs.readFileSync(SCENE_8_PATH, 'utf8'), frameRange: [0, 4], codec: 'h264' } });
  assert.equal(directRes.statusCode, 200);
  const directJson = directRes.json();
  assert.equal(directJson.ok, true);
  assert.equal(directJson.frames, 4);
  assert.equal(directJson.width, 64);
  assert.equal(directJson.height, 64);
  const directBuf = Buffer.from(directJson.videoBase64, 'base64');
  assert.ok(directBuf.length > 0);
  const directPath = path.join(TEST_OUT, 'lambda-direct.mp4');
  fs.writeFileSync(directPath, directBuf);
  const dv = runFfprobeVideo(directPath);
  assert.equal(dv.width, 64);
  assert.equal(dv.height, 64);
  assert.equal(String(dv.nb_read_frames), '4');

  firstRenderEvidence = {
    intermediate: intermediate.overallProgress,
    samples: s1.length,
    v: v1,
    audio: a1,
    still: img,
    webhookSigValid: true,
    decoded1,
  };
  console.log(`      [lambda] samples=${s1.length} intermediateProgress=${intermediate.overallProgress} (chunks=${intermediate.chunksCompleted}/4); ffprobe ${v1.width}x${v1.height} ${v1.codec_name} frames=${v1.nb_read_frames} audio=${a1.codec_name}; still ${img.codec_name} ${img.width}x${img.height}; decoded sha=${decoded1.slice(0, 16)}...`);
});

// ===========================================================================
// TEST 5: mid-render cancellation
// ===========================================================================
await test('Lambda emulator cancellation: cancelRender mid-render stops remaining chunks, cancelled=true, done=false, no success webhook', async () => {
  const emu = await lambda.startLambdaEmulator({ credentials: TEST_CREDS, defaultLambdaConcurrency: 4 });
  const receiver = await createWebhookReceiver();
  onClose(async () => {
    await receiver.close();
    await emu.close();
  });
  const fn = await lambda.deployFunction({ region: 'us-east-1', memorySizeInMb: 512, timeoutInSeconds: 120, architecture: 'x86_64', runtimeMode: 'custom', endpoint: emu.url, credentials: TEST_CREDS });
  const site = await lambda.deploySite({ region: 'us-east-1', bucketName: 'rattle-sites', entryPoint: SCENE_240_PATH, endpoint: emu.url, credentials: TEST_CREDS });
  const res = await lambda.renderMediaOnLambda({
    region: 'us-east-1',
    functionName: fn.functionName,
    serveUrl: site.serveUrl,
    composition: 'main',
    codec: 'h264',
    framesPerLambda: 10,
    maxLambdaConcurrency: 1,
    concurrency: 1,
    bucketName: 'rattle-cancel-renders',
    s3OutputBucket: 'rattle-cancel-renders',
    endpoint: emu.url,
    credentials: TEST_CREDS,
    memorySizeInMb: 512,
    webhook: { url: receiver.url, secret: WEBHOOK_SECRET, customData: { jobId: 'cancel-me' } },
  });
  assert.equal(res.expectedChunks, 24);

  // Wait until at least 1 chunk completes (serialized concurrency=1), then cancel.
  let observed = null;
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    const p = await lambda.getRenderProgress({ renderId: res.renderId, bucketName: 'rattle-cancel-renders', endpoint: emu.url, credentials: TEST_CREDS });
    if (p.chunksCompleted >= 1) {
      observed = p;
      break;
    }
    await sleep(10);
  }
  assert.ok(observed, 'observed at least one completed chunk before cancelling');
  assert.ok(observed.chunksCompleted < 24);
  const cancelRes = await lambda.cancelRender({ renderId: res.renderId, bucketName: 'rattle-cancel-renders', endpoint: emu.url, credentials: TEST_CREDS });
  assert.equal(cancelRes.cancelled, true);
  assert.equal(typeof cancelRes.timeToCancelInMs, 'number');
  assert.ok(cancelRes.timeToCancelInMs >= 0);

  const cancelledProgress = await res.waitForCompletion({ pollIntervalMs: 10, timeoutMs: 30000 });
  assert.equal(cancelledProgress.cancelled, true);
  assert.equal(cancelledProgress.done, false);
  assert.equal(cancelledProgress.fatalErrorEncountered, false);
  assert.equal(cancelledProgress.outputFile, null);
  assert.ok(cancelledProgress.overallProgress < 1);
  assert.ok(cancelledProgress.chunksCompleted >= 1);
  assert.ok(cancelledProgress.chunksCompleted < 24, `chunksCompleted (${cancelledProgress.chunksCompleted}) must be < 24`);
  assert.equal(typeof cancelledProgress.timeToCancelInMs, 'number');
  assert.equal(typeof cancelledProgress.cancelledAt, 'string');

  // Let queued invocations drain + grace period for any delayed webhook
  await emu.idle();
  await sleep(800);
  const after = await lambda.getRenderProgress({ renderId: res.renderId, bucketName: 'rattle-cancel-renders', endpoint: emu.url, credentials: TEST_CREDS });
  assert.equal(after.cancelled, true);
  assert.equal(after.done, false);
  assert.equal(after.chunksCompleted, cancelledProgress.chunksCompleted, 'no chunk results written after cancel');
  assert.ok(after.chunksCompleted < 24);
  // No success webhook (and no error webhook) fired
  const successEvents = receiver.events.filter((e) => e.json && e.json.type === 'success');
  assert.equal(successEvents.length, 0, `cancelled render must not send success webhook (got ${successEvents.length})`);
  const errorEvents = receiver.events.filter((e) => e.json && e.json.type === 'error');
  assert.equal(errorEvents.length, 0);
  // No final output uploaded
  assert.equal(emu.s3Get('rattle-cancel-renders', `renders/${res.renderId}/out.mp4`), null);
  assert.equal(emu.s3Keys('rattle-cancel-renders').filter((k) => k === `renders/${res.renderId}/out.mp4`).length, 0);
  // Queued invocations were skipped due to cancel marker
  const skips = emu.invocations.filter((i) => i.functionName === fn.functionName && i.result && i.result.skipped === true);
  const chunkResults = emu.s3Keys('rattle-cancel-renders').filter((k) => k.startsWith(`renders/${res.renderId}/chunks/`) && k.endsWith('.json'));
  assert.equal(chunkResults.length, cancelledProgress.chunksCompleted);
  assert.ok(skips.length > 0, 'remaining chunks were skipped (cancel flag honoured)');
  console.log(`      [cancel] chunksCompleted=${cancelledProgress.chunksCompleted}/24, skippedInvocations=${skips.length}, totalInvocations=${emu.invocations.filter((i) => i.functionName === fn.functionName).length}, timeToCancelInMs=${cancelledProgress.timeToCancelInMs}, successWebhooks=${successEvents.length}`);
});

// ===========================================================================
// TEST 6: deleteRender artifact cleanup (completed + in-progress)
// ===========================================================================
await test('Lambda emulator deleteRender: removes render/chunk/final objects from mock S3 (subsequent GET 404/NOT_FOUND), cancels in-progress first', async () => {
  const emu = await lambda.startLambdaEmulator({ credentials: TEST_CREDS, defaultLambdaConcurrency: 4 });
  onClose(() => emu.close());
  const fn = await lambda.deployFunction({ region: 'us-east-1', memorySizeInMb: 256, timeoutInSeconds: 60, architecture: 'x86_64', runtimeMode: 'custom', endpoint: emu.url, credentials: TEST_CREDS });
  const site = await lambda.deploySite({ region: 'us-east-1', bucketName: 'rattle-sites', entryPoint: SCENE_8_PATH, endpoint: emu.url, credentials: TEST_CREDS });
  const storage = new S3Storage({ endpoint: emu.url, region: 'us-east-1', credentials: TEST_CREDS, forcePathStyle: true });

  // completed render then delete
  const res = await lambda.renderMediaOnLambda({
    region: 'us-east-1', functionName: fn.functionName, serveUrl: site.serveUrl, composition: 'main', codec: 'h264',
    framesPerLambda: 4, maxLambdaConcurrency: 2, bucketName: 'rattle-delete-renders', s3OutputBucket: 'rattle-delete-renders',
    endpoint: emu.url, credentials: TEST_CREDS, memorySizeInMb: 256, muted: true,
  });
  assert.equal(res.expectedChunks, 2);
  const done = await res.waitForCompletion({ pollIntervalMs: 10, timeoutMs: 30000 });
  assert.equal(done.done, true);
  const outKey = `renders/${res.renderId}/out.mp4`;
  assert.ok(emu.s3Keys('rattle-delete-renders').includes(outKey));
  const del = await lambda.deleteRender({ renderId: res.renderId, bucketName: 'rattle-delete-renders', endpoint: emu.url, credentials: TEST_CREDS });
  assert.ok(del.deleted >= 6, `expected render.json + 2 chunk mp4 + 2 chunk json + progress + out.mp4 deleted, got ${del.deleted}`);
  assert.equal(del.cancelled, false);
  assert.equal(emu.s3Keys('rattle-delete-renders').filter((k) => k.startsWith(`renders/${res.renderId}/`)).length, 0);
  assert.equal(emu.s3Get('rattle-delete-renders', outKey), null);
  // S3 GET after delete -> 404 / NOT_FOUND (signed request via S3Storage + raw HTTP)
  await assert.rejects(storage.getObject({ bucket: 'rattle-delete-renders', key: outKey }), (err) => err.code === 'NOT_FOUND' && err.statusCode === 404);
  await assert.rejects(lambda.getRenderProgress({ renderId: res.renderId, bucketName: 'rattle-delete-renders', endpoint: emu.url, credentials: TEST_CREDS }), /Render not found/);

  // in-progress render: deleteRender cancels first, deletes artifacts, nothing resurrected
  const slowSite = await lambda.deploySite({ region: 'us-east-1', bucketName: 'rattle-sites', entryPoint: SCENE_240_PATH, endpoint: emu.url, credentials: TEST_CREDS });
  const res2 = await lambda.renderMediaOnLambda({
    region: 'us-east-1', functionName: fn.functionName, serveUrl: slowSite.serveUrl, composition: 'main', codec: 'h264',
    framesPerLambda: 20, maxLambdaConcurrency: 1, bucketName: 'rattle-delete-renders', s3OutputBucket: 'rattle-delete-renders',
    endpoint: emu.url, credentials: TEST_CREDS, memorySizeInMb: 256,
  });
  const del2 = await lambda.deleteRender({ renderId: res2.renderId, bucketName: 'rattle-delete-renders', endpoint: emu.url, credentials: TEST_CREDS });
  assert.equal(del2.cancelled, true, 'deleteRender must cancel an in-progress render before deleting');
  assert.ok(del2.deleted >= 1);
  await emu.idle();
  await sleep(300);
  assert.equal(emu.s3Keys('rattle-delete-renders').filter((k) => k.startsWith(`renders/${res2.renderId}/`)).length, 0, 'no artifacts resurrected after delete');
  console.log(`      [deleteRender] completedRenderDeleted=${del.deleted} keys; inProgressCancelled=${del2.cancelled} deleted=${del2.deleted}`);
});

// ===========================================================================
// TEST 7: Cloud Run deployService (mock Admin API) + local service E2E + cancel
// ===========================================================================
await test('Cloud Run: deployService v2 REST JSON shape (CPU/GPU/token) + local service E2E renderMedia/renderStill/progress/webhook/cancel/deleteRender', async () => {
  const admin = await createCloudRunAdminEmulator({ requiredToken: 'test-google-token' });
  const gcsRoot = path.join(TEST_OUT, 'gcs-root');
  const receiver = await createWebhookReceiver();
  onClose(async () => {
    await receiver.close();
    await admin.close();
  });

  // ---- deployService (CPU-only) ----
  const cpuDeploy = await cloudrun.deployService({
    projectId: 'rattle-test-project',
    region: 'us-central1',
    serviceName: 'rattle-render-cpu',
    cpu: 2,
    memory: '4Gi',
    concurrency: 8,
    timeoutInSeconds: 300,
    minInstances: 0,
    maxInstances: 2,
    serviceAccount: 'rattle-sa@rattle-test-project.iam.gserviceaccount.com',
    image: 'us-central1-docker.pkg.dev/rattle-test-project/remotion-rattle/remotion-rattle-cloudrun:latest',
    endpoint: admin.url,
    accessToken: 'test-google-token',
  });
  assert.equal(cpuDeploy.deployed, true);
  assert.equal(cpuDeploy.serviceName, 'rattle-render-cpu');
  assert.match(cpuDeploy.uri, /^https:\/\/rattle-render-cpu-/);
  assert.equal(cpuDeploy.serviceUrl, cpuDeploy.uri);
  assert.equal(cpuDeploy.region, 'us-central1');
  assert.equal(cpuDeploy.projectId, 'rattle-test-project');
  assert.ok(cpuDeploy.revision);
  assert.equal(admin.requests.length, 1);
  const cpuReq = admin.requests[0];
  assert.equal(cpuReq.method, 'POST');
  assert.equal(cpuReq.path, '/v2/projects/rattle-test-project/locations/us-central1/services');
  assert.equal(cpuReq.query.serviceId, 'rattle-render-cpu');
  assert.equal(cpuReq.headers.authorization, 'Bearer test-google-token');
  const cBody = cpuReq.body;
  const cContainer = cBody.template.containers[0];
  assert.equal(cContainer.image, 'us-central1-docker.pkg.dev/rattle-test-project/remotion-rattle/remotion-rattle-cloudrun:latest');
  assert.equal(cContainer.resources.limits.cpu, '2');
  assert.equal(cContainer.resources.limits.memory, '4Gi');
  assert.equal(cContainer.resources.limits['nvidia.com/gpu'], undefined);
  assert.equal(cBody.template.maxInstanceRequestConcurrency, 8);
  assert.equal(cBody.template.timeout, '300s');
  assert.deepEqual(cBody.template.scaling, { minInstanceCount: 0, maxInstanceCount: 2 });
  assert.equal(cBody.template.serviceAccount, 'rattle-sa@rattle-test-project.iam.gserviceaccount.com');
  assert.equal(cBody.template.nodeSelector, undefined);
  assert.equal(cBody.template.annotations, undefined);

  // ---- deployService (GPU enabled) ----
  const gpuDeploy = await cloudrun.deployService({
    projectId: 'rattle-test-project',
    region: 'us-central1',
    serviceName: 'rattle-render-gpu',
    cpu: 4,
    memory: '16Gi',
    concurrency: 1,
    timeoutInSeconds: 600,
    minInstances: 0,
    maxInstances: 2,
    gpu: { enabled: true, type: 'nvidia-l4', count: 1 },
    endpoint: admin.url,
    accessToken: 'test-google-token',
  });
  assert.equal(gpuDeploy.deployed, true);
  const gpuReq = admin.requests[admin.requests.length - 1];
  const gLimits = gpuReq.body.template.containers[0].resources.limits;
  assert.equal(gLimits.cpu, '4');
  assert.equal(gLimits.memory, '16Gi');
  assert.equal(gLimits['nvidia.com/gpu'], '1');
  assert.equal(gpuReq.body.template.nodeSelector['run.googleapis.com/accelerator'], 'nvidia-l4');
  assert.equal(gpuReq.body.template.annotations['run.googleapis.com/gpu-type'], 'nvidia-l4');
  assert.equal(gpuReq.body.template.annotations['run.googleapis.com/accelerator'], 'nvidia-l4');
  assert.ok(gpuReq.body.template.containers[0].env.some((e) => e.name === 'NVIDIA_DRIVER_CAPABILITIES' && e.value === 'compute,utility'));

  // ---- unauthorized token -> 401 from mock Admin API ----
  const unauthorizedBefore = admin.unauthorized.length;
  await assert.rejects(cloudrun.deployService({ projectId: 'rattle-test-project', region: 'us-central1', serviceName: 'rattle-render-unauth', endpoint: admin.url, accessToken: 'wrong-token' }), /401/);
  assert.equal(admin.unauthorized.length, unauthorizedBefore + 1);

  // ---- redeploy same service -> 409 -> PATCH update ----
  const updated = await cloudrun.deployService({ projectId: 'rattle-test-project', region: 'us-central1', serviceName: 'rattle-render-cpu', cpu: 2, memory: '4Gi', concurrency: 8, timeoutInSeconds: 300, endpoint: admin.url, accessToken: 'test-google-token' });
  assert.equal(updated.action, 'updated');
  assert.equal(admin.services.size, 2);

  // ---- dryRun writes deterministic artifacts ----
  const requestsBeforeDry = admin.requests.length;
  const dry = await cloudrun.deployService({ projectId: 'rattle-test-project', region: 'us-central1', serviceName: 'rattle-dry', gpu: { enabled: true }, cpu: 4, memory: '16Gi', dryRun: true, outDir: path.join(TEST_OUT, 'cloudrun-dryrun') });
  assert.equal(dry.dryRun, true);
  assert.equal(admin.requests.length, requestsBeforeDry);
  assert.ok(fs.existsSync(dry.artifacts.serviceJsonPath) && fs.existsSync(dry.artifacts.deployRequestPath) && fs.existsSync(dry.artifacts.cloudbuildPath));
  const dryService = JSON.parse(fs.readFileSync(dry.artifacts.serviceJsonPath, 'utf8'));
  assert.equal(dryService.template.containers[0].resources.limits['nvidia.com/gpu'], '1');

  // ---- local Cloud Run service with bearer auth + local GCS dir ----
  fs.mkdirSync(gcsRoot, { recursive: true });
  const svc = await createCloudRunService({ host: '127.0.0.1', port: 0, authToken: 'test-id-token', localGcsDir: gcsRoot, workRoot: path.join(TEST_OUT, 'cloudrun-work') });
  onClose(() => svc.close());
  assert.equal(svc.authToken, 'configured');

  // auth checks
  const health = await sharedHttp.httpRequest({ method: 'GET', url: `${svc.url}/healthz` });
  assert.equal(health.statusCode, 200);
  const noAuth = await sharedHttp.httpRequest({ method: 'POST', url: `${svc.url}/render`, headers: { 'Content-Type': 'application/json' }, body: '{}' });
  assert.equal(noAuth.statusCode, 401);
  const wrongAuth = await sharedHttp.httpRequest({ method: 'POST', url: `${svc.url}/render`, headers: { 'Content-Type': 'application/json', Authorization: 'Bearer nope' }, body: '{}' });
  assert.equal(wrongAuth.statusCode, 401);
  const noAuthProgress = await sharedHttp.httpRequest({ method: 'GET', url: `${svc.url}/progress?renderId=x&bucketName=b` });
  assert.equal(noAuthProgress.statusCode, 401);
  assert.ok(svc.unauthorizedRequests.length >= 3);

  // deploySite -> gs:// serveUrl + local file under gcsRoot
  const site = await cloudrun.deploySite({ gcsBucket: 'test-bucket', entryPoint: SCENE_48_PATH, localGcsDir: gcsRoot });
  assert.equal(site.serveUrl, `gs://test-bucket/sites/${site.siteName}/scene.rscene`);
  assert.ok(fs.existsSync(path.join(gcsRoot, 'test-bucket', 'sites', site.siteName, 'scene.rscene')));
  assert.ok(fs.existsSync(path.join(gcsRoot, 'test-bucket', 'sites', site.siteName, 'manifest.json')));
  const sites = await cloudrun.getSites({ gcsBucket: 'test-bucket', localGcsDir: gcsRoot });
  assert.equal(sites.length, 1);

  // ---- renderMediaOnCloudrun E2E ----
  const res = await cloudrun.renderMediaOnCloudrun({
    serviceUrl: svc.url,
    region: 'us-central1',
    serviceName: 'rattle-render-cpu',
    input: site.serveUrl,
    composition: 'main',
    codec: 'h264',
    frameRange: [0, 48],
    framesPerCloudRun: 12,
    concurrency: 2,
    gcsBucket: 'test-bucket',
    localGcsDir: gcsRoot,
    getAuthToken: async () => 'test-id-token',
    crf: 18,
    pixelFormat: 'yuv420p',
    muted: false,
    webhook: { url: receiver.url, secret: WEBHOOK_SECRET, customData: { jobId: 'cr-test-1' } },
  });
  assert.equal(res.expectedChunks, 4);
  assert.equal(Object.keys(res).includes('waitForCompletion'), false);
  assert.equal(typeof res.waitForCompletion, 'function');
  assert.equal(res.bucketName, 'test-bucket');
  const samples = [];
  const deadline = Date.now() + 90000;
  let final = null;
  while (Date.now() < deadline) {
    const p = await cloudrun.getRenderProgress({ renderId: res.renderId, gcsBucket: 'test-bucket', localGcsDir: gcsRoot });
    samples.push({ overallProgress: p.overallProgress, chunksCompleted: p.chunksCompleted, done: p.done });
    if (p.done || p.fatalErrorEncountered || p.cancelled) {
      final = p;
      break;
    }
    await sleep(3);
  }
  assert.ok(final, `Cloud Run render did not finish; samples=${JSON.stringify(samples.slice(-5))}`);
  assert.equal(final.done, true);
  assert.equal(final.cancelled, false);
  assert.equal(final.fatalErrorEncountered, false);
  assert.deepEqual(final.errors, []);
  assert.equal(final.overallProgress, 1);
  assert.equal(final.renderedFrames, 48);
  assert.equal(final.encodedFrames, 48);
  assert.equal(final.chunksCompleted, 4);
  assert.equal(final.framesPerCloudRun, 12);
  assert.equal(final.outputFile, `gs://test-bucket/renders/${res.renderId}/out.mp4`);
  assert.equal(final.webhook.delivered, true);
  assert.equal(final.webhook.statusCode, 200);
  assert.ok(final.cost.accruedSoFarInUsd > 0 && final.cost.estimatedTotalInUsd >= final.cost.accruedSoFarInUsd);
  for (let i = 1; i < samples.length; i++) {
    if (!(samples[i].overallProgress >= samples[i - 1].overallProgress - 1e-9)) {
      assert.fail(`Cloud Run progress not monotonic at sample ${i}/${samples.length}: previous=${JSON.stringify(samples[i - 1])} current=${JSON.stringify(samples[i])} window=${JSON.stringify(samples.slice(Math.max(0, i - 3), i + 3))}`);
    }
  }
  const intermediateSample = samples.find((s) => s.overallProgress > 0 && s.overallProgress < 1);
  assert.ok(intermediateSample, `expected intermediate Cloud Run progress sample; samples=${JSON.stringify(samples.slice(0, 10))}`);

  // local GCS file + ffprobe
  const crOutPath = path.join(gcsRoot, 'test-bucket', 'renders', res.renderId, 'out.mp4');
  assert.ok(fs.existsSync(crOutPath), 'final output exists under localGcsDir');
  assert.equal(final.localPath, crOutPath, 'progress exposes localPath alongside gs:// outputFile for localGcsDir verification');
  const crCopy = path.join(TEST_OUT, 'cloudrun-out.mp4');
  fs.copyFileSync(crOutPath, crCopy);
  const v = runFfprobeVideo(crCopy);
  assert.equal(v.width, 320);
  assert.equal(v.height, 180);
  assert.equal(String(v.nb_read_frames), '48');
  assert.equal(v.codec_name, 'h264');
  const a = runFfprobeAudio(crCopy);
  assert.ok(a && a.codec_name === 'aac', 'Cloud Run final audio aac');

  // service request log: bearer header + chunk payload fields
  const chunkReqs = svc.requests.filter((r) => r.path === '/render' && r.body && r.body.type === 'chunk' && r.body.renderId === res.renderId);
  assert.equal(chunkReqs.length, 4);
  assert.deepEqual(chunkReqs.map((r) => r.body.chunkIndex).sort((x, y) => x - y), [0, 1, 2, 3]);
  for (const cr of chunkReqs) {
    assert.equal(cr.headers.authorization, 'Bearer test-id-token');
    assert.equal(cr.body.bucketName, 'test-bucket');
    assert.equal(cr.body.serveUrl, site.serveUrl);
    assert.equal(cr.body.composition, 'main');
    assert.equal(cr.body.codec, 'h264');
    assert.equal(cr.body.framesPerCloudRun, 12);
    assert.ok(Number.isInteger(cr.body.start) && Number.isInteger(cr.body.end) && cr.body.end > cr.body.start);
  }
  const framesCovered = chunkReqs.flatMap((r) => Array.from({ length: r.body.end - r.body.start }, (_, i) => r.body.start + i)).sort((x, y) => x - y);
  assert.equal(framesCovered.length, 48);
  assert.equal(framesCovered[0], 0);
  assert.equal(framesCovered[47], 47);

  // /progress HTTP endpoint with bearer token matches storage-backed progress
  const progRes = await sharedHttp.httpRequest({ method: 'GET', url: `${svc.url}/progress?renderId=${encodeURIComponent(res.renderId)}&bucketName=test-bucket`, headers: { Authorization: 'Bearer test-id-token' } });
  assert.equal(progRes.statusCode, 200);
  const progJson = JSON.parse(progRes.body.toString('utf8'));
  assert.equal(progJson.done, true);
  assert.equal(progJson.chunksCompleted, 4);
  assert.equal(progJson.outputFile, final.outputFile);

  // webhook HMAC via verifyCloudrunWebhook
  const ev = await receiver.waitForEvent((e) => e.json && e.json.type === 'success' && e.json.payload && e.json.payload.renderId === res.renderId, { timeoutMs: 5000, label: 'cloudrun success webhook' });
  assert.equal(ev.json.type, 'success');
  assert.equal(ev.json.payload.outputFile, `gs://test-bucket/renders/${res.renderId}/out.mp4`);
  assert.equal(ev.json.payload.customData.jobId, 'cr-test-1');
  const sig = ev.headers['x-remotion-signature'];
  assert.equal(cloudrun.verifyCloudrunWebhook({ body: ev.rawBody, signature: sig, secret: WEBHOOK_SECRET }), true);
  assert.equal(cloudrun.verifyCloudrunWebhook({ body: ev.rawBody, signature: sig, secret: 'wrong-secret' }), false);
  const tampered = Buffer.from(ev.rawBody);
  const pIdx = tampered.indexOf(Buffer.from('cr-test-1'));
  assert.ok(pIdx > 0);
  tampered[pIdx] ^= 0x01;
  assert.equal(cloudrun.verifyCloudrunWebhook({ body: tampered, signature: sig, secret: WEBHOOK_SECRET }), false);

  // ---- renderStillOnCloudrun PNG ----
  const still = await cloudrun.renderStillOnCloudrun({
    serviceUrl: svc.url,
    input: site.serveUrl,
    composition: 'main',
    frame: 7,
    imageFormat: 'png',
    gcsBucket: 'test-bucket',
    localGcsDir: gcsRoot,
    getAuthToken: async () => 'test-id-token',
    region: 'us-central1',
  });
  assert.equal(still.outputFile, `gs://test-bucket/renders/${still.renderId}/still.png`);
  assert.equal(still.progress.done, true);
  const crStillPath = path.join(gcsRoot, 'test-bucket', 'renders', still.renderId, 'still.png');
  assert.ok(fs.existsSync(crStillPath));
  assert.equal(still.localPath, crStillPath);
  assert.equal(still.gsUri, still.outputFile);
  const stillCopy = path.join(TEST_OUT, 'cloudrun-still.png');
  fs.copyFileSync(crStillPath, stillCopy);
  const img = runFfprobeImage(stillCopy);
  assert.equal(img.codec_name, 'png');
  assert.equal(img.width, 320);
  assert.equal(img.height, 180);

  // ---- Cloud Run cancellation (slow 240-frame scene, concurrency 1) ----
  const slowSite = await cloudrun.deploySite({ gcsBucket: 'test-bucket', entryPoint: SCENE_240_PATH, localGcsDir: gcsRoot });
  const cancelReceiver = await createWebhookReceiver();
  onClose(() => cancelReceiver.close());
  const cancelRes = await cloudrun.renderMediaOnCloudrun({
    serviceUrl: svc.url,
    region: 'us-central1',
    input: slowSite.serveUrl,
    composition: 'main',
    codec: 'h264',
    frameRange: [0, 240],
    framesPerCloudRun: 10,
    concurrency: 1,
    gcsBucket: 'test-bucket',
    localGcsDir: gcsRoot,
    getAuthToken: async () => 'test-id-token',
    memorySizeInMb: 2048,
    webhook: { url: cancelReceiver.url, secret: WEBHOOK_SECRET, customData: { jobId: 'cr-cancel' } },
  });
  assert.equal(cancelRes.expectedChunks, 24);
  let crObserved = null;
  const crDeadline = Date.now() + 30000;
  while (Date.now() < crDeadline) {
    const p = await cloudrun.getRenderProgress({ renderId: cancelRes.renderId, gcsBucket: 'test-bucket', localGcsDir: gcsRoot });
    if (p.chunksCompleted >= 1) {
      crObserved = p;
      break;
    }
    await sleep(10);
  }
  assert.ok(crObserved, 'observed >=1 completed Cloud Run chunk before cancel');
  const crCancel = await cloudrun.cancelRender({ renderId: cancelRes.renderId, gcsBucket: 'test-bucket', localGcsDir: gcsRoot, serviceUrl: svc.url, accessToken: 'test-id-token' });
  assert.equal(crCancel.cancelled, true);
  const crCancelled = await cancelRes.waitForCompletion({ pollIntervalMs: 10, timeoutMs: 30000 });
  assert.equal(crCancelled.cancelled, true);
  assert.equal(crCancelled.done, false);
  assert.equal(crCancelled.fatalErrorEncountered, false);
  assert.equal(crCancelled.outputFile, null);
  assert.ok(crCancelled.chunksCompleted >= 1 && crCancelled.chunksCompleted < 24, `Cloud Run chunksCompleted=${crCancelled.chunksCompleted} must be 1..23`);
  assert.equal(typeof crCancelled.timeToCancelInMs, 'number');
  await sleep(800);
  const crRequests = svc.requests.filter((r) => r.path === '/render' && r.body && r.body.type === 'chunk' && r.body.renderId === cancelRes.renderId);
  assert.ok(crRequests.length < 24, `remaining chunk HTTP requests were not dispatched (${crRequests.length}/24)`);
  const crSuccess = cancelReceiver.events.filter((e) => e.json && e.json.type === 'success');
  assert.equal(crSuccess.length, 0, 'Cloud Run cancelled render must not send success webhook');
  assert.equal(fs.existsSync(path.join(gcsRoot, 'test-bucket', 'renders', cancelRes.renderId, 'out.mp4')), false, 'no final output for cancelled Cloud Run render');

  // ---- deleteRender (Cloud Run GCS) removes artifacts ----
  const crDel = await cloudrun.deleteRender({ renderId: still.renderId, gcsBucket: 'test-bucket', localGcsDir: gcsRoot });
  assert.ok(crDel.deleted >= 2, `expected render.json + still.png + progress.json deleted, got ${crDel.deleted}`);
  assert.equal(fs.existsSync(crStillPath), false);
  await assert.rejects(cloudrun.getRenderProgress({ renderId: still.renderId, gcsBucket: 'test-bucket', localGcsDir: gcsRoot }), /Render not found/);

  console.log(`      [cloudrun] deploy CPU cpu=${cContainer.resources.limits.cpu} mem=${cContainer.resources.limits.memory} conc=${cBody.template.maxInstanceRequestConcurrency}; GPU limits=${JSON.stringify(gLimits)} nodeSelector=${JSON.stringify(gpuReq.body.template.nodeSelector)}; render ffprobe ${v.width}x${v.height} frames=${v.nb_read_frames} audio=${a.codec_name}; intermediate=${intermediateSample.overallProgress}; chunkHTTP=${chunkReqs.length}; cancel chunks=${crCancelled.chunksCompleted}/24 chunkHTTP=${crRequests.length}`);
});

// ===========================================================================
// TEST 7b: webhook delivery retries + signature on every attempt / failure status
// ===========================================================================
await test('webhook delivery: retries up to 3 attempts with backoff on non-2xx, signed on each attempt, failure status reported', async () => {
  const flaky = await createWebhookReceiver({ failFirstN: 2 });
  const down = await createWebhookReceiver({ responseStatus: 500 });
  onClose(async () => {
    await flaky.close();
    await down.close();
  });
  const event = { type: 'success', payload: { renderId: 'retry-test', outputFile: 's3://bucket/renders/retry-test/out.mp4' } };
  const ok = await lambda.sendWebhook({ url: flaky.url, secret: WEBHOOK_SECRET, event, backoffMs: 20, maxAttempts: 3 });
  assert.equal(ok.delivered, true);
  assert.equal(ok.statusCode, 200);
  assert.equal(ok.attempts, 3);
  assert.equal(ok.error, null);
  assert.equal(flaky.requestLog.length, 3);
  for (const attempt of flaky.requestLog) {
    assert.equal(attempt.headers['x-remotion-signature'], lambda.createWebhookSignature(attempt.rawBody, WEBHOOK_SECRET));
    assert.equal(lambda.verifyWebhook({ body: attempt.rawBody, signature: attempt.headers['x-remotion-signature'], secret: WEBHOOK_SECRET }), true);
  }
  const failed = await lambda.sendWebhook({ url: down.url, secret: WEBHOOK_SECRET, event, backoffMs: 10, maxAttempts: 3 });
  assert.equal(failed.delivered, false);
  assert.equal(failed.statusCode, 500);
  assert.equal(failed.attempts, 3);
  assert.match(failed.error, /HTTP 500/);
  assert.equal(down.requestLog.length, 3);
  for (const attempt of down.requestLog) {
    assert.equal(lambda.verifyWebhook({ headers: attempt.headers, body: attempt.rawBody, secret: WEBHOOK_SECRET }), true);
  }
  // Cloud Run package shares the exact same helper
  const ok2 = await cloudrun.sendWebhook({ url: flaky.url, secret: WEBHOOK_SECRET, event: { type: 'error', payload: { renderId: 'retry-test', errors: [{ message: 'boom' }] } }, backoffMs: 5, maxAttempts: 2 });
  assert.equal(ok2.delivered, true);
  const last = flaky.events[flaky.events.length - 1];
  assert.equal(last.json.type, 'error');
  assert.equal(cloudrun.verifyCloudrunWebhook({ body: last.rawBody, signature: last.headers['x-remotion-signature'], secret: WEBHOOK_SECRET }), true);
  console.log(`      [webhook] flaky attempts=${ok.attempts} delivered=${ok.delivered}; down attempts=${failed.attempts} delivered=${failed.delivered} status=${failed.statusCode}`);
});

// ===========================================================================
// TEST 8: static Dockerfile + IAM validation
// ===========================================================================
await test('static validation: Dockerfile COPY context paths, non-root USER, static ELF PT_INTERP absent, IAM policy JSON least-privilege', async () => {
  const dockerfilePath = path.join(REPO_ROOT, 'cloud', 'cloudrun', 'Dockerfile');
  const dockerfile = fs.readFileSync(dockerfilePath, 'utf8');
  assert.match(dockerfile, /^FROM debian:bookworm-slim\s*$/m);
  assert.match(dockerfile, /apt-get install[^\n]*\\?\n?[\s\S]*ffmpeg[\s\S]*nodejs[\s\S]*ca-certificates|apt-get install[\s\S]*?ffmpeg/);
  assert.match(dockerfile, /USER 10001/);
  assert.match(dockerfile, /EXPOSE 8080/);
  assert.match(dockerfile, /CMD \["node", "\/app\/cloud\/cloudrun\/service-server\.mjs"\]/);
  assert.doesNotMatch(dockerfile, /USER root/);
  // Every COPY source must exist relative to the build context root (repo root).
  const copyLines = dockerfile.split('\n').filter((l) => /^\s*COPY\s+/.test(l));
  assert.ok(copyLines.length >= 4);
  const copiedSources = [];
  for (const line of copyLines) {
    const tokens = line.trim().split(/\s+/).slice(1).filter((t) => !t.startsWith('--'));
    const sources = tokens.slice(0, -1);
    for (const src of sources) {
      const abs = path.resolve(REPO_ROOT, src);
      assert.ok(fs.existsSync(abs), `Dockerfile COPY source missing relative to repo root context: ${src} (${abs})`);
      copiedSources.push(src);
    }
  }
  assert.ok(copiedSources.includes('build/remotion-rattle'));
  assert.ok(copiedSources.includes('cloud/cloudrun/service-server.mjs'));
  assert.ok(fs.existsSync(path.join(REPO_ROOT, 'cloud', 'cloudrun', '.dockerignore')));
  assert.ok(fs.existsSync(path.join(REPO_ROOT, 'cloud', 'cloudrun', 'Dockerfile.dockerignore')));
  const di = fs.readFileSync(path.join(REPO_ROOT, 'cloud', 'cloudrun', '.dockerignore'), 'utf8');
  assert.match(di, /build\/stage0-work/);
  assert.ok(fs.existsSync(path.join(REPO_ROOT, 'cloud', 'cloudrun', 'cloudbuild.yaml')));

  // Native Rattle binary is a static PIE (no PT_INTERP program header) -> runs on distroless/minimal images.
  const elf = fs.readFileSync(RATTLE_BIN);
  assert.equal(elf[0], 0x7f);
  const ePhoff = Number(elf.readBigUInt64LE(32));
  const ePhentsize = elf.readUInt16LE(54);
  const ePhnum = elf.readUInt16LE(56);
  const phTypes = [];
  for (let i = 0; i < ePhnum; i++) phTypes.push(elf.readUInt32LE(ePhoff + i * ePhentsize));
  const PT_INTERP = 3;
  assert.equal(phTypes.includes(PT_INTERP), false, 'Rattle ELF should be a static PIE (no PT_INTERP)');
  const binSize = fs.statSync(RATTLE_BIN).size;
  assert.ok(binSize < 5 * 1024 * 1024, `Rattle binary ${binSize} bytes fits Lambda zip limits easily`);

  // IAM policy JSON: parses, every statement scoped, no wildcard action, no Resource "*"
  const iamJsonPath = path.join(REPO_ROOT, 'cloud', 'lambda', 'deploy', 'iam-policies.json');
  const iamJson = JSON.parse(fs.readFileSync(iamJsonPath, 'utf8'));
  assert.ok(iamJson.policies.RemotionLambdaFunctionPolicy && iamJson.policies.RemotionLambdaUserPolicy);
  for (const [policyName, policy] of Object.entries(iamJson.policies)) {
    assert.equal(policy.Version, '2012-10-17');
    assert.ok(Array.isArray(policy.Statement) && policy.Statement.length > 0, `${policyName} has statements`);
    for (const st of policy.Statement) {
      assert.ok(st.Effect === 'Allow' || st.Effect === 'Deny');
      const actions = Array.isArray(st.Action) ? st.Action : [st.Action];
      assert.ok(actions.length > 0 && actions.every((a) => typeof a === 'string' && a.length > 0 && a !== '*'), `${policyName} ${st.Sid} action scoped`);
      assert.ok(st.Resource !== undefined, `${policyName} ${st.Sid} has Resource`);
      const resources = Array.isArray(st.Resource) ? st.Resource : [st.Resource];
      assert.ok(resources.length > 0 && resources.every((r) => typeof r === 'string' && r.length > 0 && r !== '*'), `${policyName} ${st.Sid} Resource scoped`);
      for (const r of resources) {
        assert.ok(r.startsWith('arn:') || r.startsWith('${'), `${policyName} ${st.Sid} resource looks like an ARN template: ${r}`);
      }
    }
  }
  for (const [name, trust] of Object.entries(iamJson.trustPolicy)) {
    assert.equal(name, 'RemotionLambdaTrustPolicy');
    for (const st of trust.Statement) {
      assert.deepEqual([].concat(st.Action), ['sts:AssumeRole']);
      assert.equal(st.Principal.Service, 'lambda.amazonaws.com');
    }
  }
  // JS builders substitute all placeholders and scope to concrete ARNs
  const built = lambda.allPolicies({
    region: 'us-west-2',
    accountId: '111122223333',
    functionName: 'remotion-render-abcdef0123',
    siteBucket: 'my-site-bucket',
    renderBucket: 'my-render-bucket',
    progressTableArn: 'arn:aws:dynamodb:us-west-2:111122223333:table/remotion-rattle-progress',
    logGroupName: '/aws/lambda/remotion-render-abcdef0123',
  });
  const builtJson = JSON.stringify(built);
  assert.equal(/\$\{/.test(builtJson), false, 'no unsubstituted placeholders');
  assert.ok(built.lambdaExecutionPolicy.Statement.some((s) => s.Sid === 'LambdaSelfInvokeFanout' && s.Resource === 'arn:aws:lambda:us-west-2:111122223333:function:remotion-render-abcdef0123'));
  assert.ok(built.lambdaExecutionPolicy.Statement.some((s) => s.Sid === 'S3RenderReadWrite' && s.Resource === 'arn:aws:s3:::my-render-bucket/renders/*'));
  assert.ok(built.lambdaExecutionPolicy.Statement.some((s) => s.Sid === 'DynamoDbProgressAccess'));
  const withoutDdb = lambda.lambdaPolicy({ region: 'us-east-1', progressTableArn: '' });
  assert.equal(withoutDdb.Statement.some((s) => s.Sid === 'DynamoDbProgressAccess'), false);
  assert.ok(built.userPolicy.Statement.some((s) => s.Sid === 'LambdaManageRenderer' && s.Resource.includes('remotion-render-abcdef0123')));
  assert.ok(built.trustPolicy.Statement[0].Condition.StringEquals['aws:SourceAccount'] === '111122223333');

  // package manifests + TS declarations present
  for (const pkgRel of ['cloud/lambda/package.json', 'cloud/cloudrun/package.json']) {
    const pkgJson = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, pkgRel), 'utf8'));
    assert.ok(pkgJson.name === '@remotion-rattle/lambda' || pkgJson.name === '@remotion-rattle/cloudrun');
    assert.ok(pkgJson.main && fs.existsSync(path.join(REPO_ROOT, path.dirname(pkgRel), pkgJson.main)));
    assert.ok(pkgJson.types && fs.existsSync(path.join(REPO_ROOT, path.dirname(pkgRel), pkgJson.types)));
  }
  console.log(`      [static] Dockerfile COPY sources=${copiedSources.length} (all exist); ELF static PIE phTypes=${JSON.stringify([...new Set(phTypes)])}; IAM statements validated`);
});

// ===========================================================================
// summary + cleanup
// ===========================================================================
await runCleanup();
// Safety: verify no lingering test servers holding ports (best effort)
await sleep(50);

const passed = results.filter((r) => r.ok);
const failed = results.filter((r) => !r.ok);
console.log('\n============================================================');
console.log(`Cloud test summary: ${passed.length}/${results.length} passed, ${failed.length} failed`);
if (failed.length) {
  for (const f of failed) console.log(`  FAILED: ${f.name}`);
}
if (firstRenderEvidence) {
  console.log(`Evidence: Lambda intermediate progress=${firstRenderEvidence.intermediate}; ffprobe=${JSON.stringify(firstRenderEvidence.v)}; audio=${JSON.stringify(firstRenderEvidence.audio)}; still=${JSON.stringify(firstRenderEvidence.still)}; decodedFramesSha=${firstRenderEvidence.decoded1}`);
}
process.exitCode = failed.length ? 1 : 0;
