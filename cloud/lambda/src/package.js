'use strict';

/**
 * Lambda deployment packaging:
 *   - detectElfArchitecture(buffer)   reads ELF e_machine (offset 18): 62=x86_64,
 *                                     183=arm64 (AArch64)
 *   - buildLambdaZipBuffer(...)       deterministic zip with:
 *                                       bootstrap              (mode 0755, provided.al2023)
 *                                       bin/remotion-rattle    (mode 0755, native ELF)
 *                                       index.js               (nodejs22.x handler shim)
 *                                       cloud/lambda/runtime/handler.js
 *                                       cloud/lambda/runtime/runtime.mjs
 *                                       cloud/shared/*.js
 *   - writeDeploymentArtifacts(...)   writes zips + manifests into build/lambda-dist
 *
 * Architecture safety: an x86-64 ELF is NEVER silently packaged as arm64.
 * buildLambdaZipBuffer throws an explicit error when the ELF e_machine does not
 * match the requested architecture (pass rattleBinaryPath / arm64Bin pointing
 * at a cross-compiled AArch64 Rattle binary to package arm64).
 */

const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const { createZip } = require('../../shared/zip.js');
const {
  REPO_ROOT,
  DEFAULT_DIST_DIR,
  DEFAULT_RATTLE_BIN,
  SUPPORTED_ARCHITECTURES,
  SUPPORTED_RUNTIME_MODES,
} = require('./config.js');

const SHARED_DIR = path.resolve(__dirname, '..', '..', 'shared');
const RUNTIME_DIR = path.resolve(__dirname, '..', 'runtime');

function sha256Hex(data) {
  return crypto.createHash('sha256').update(data).digest('hex');
}

/**
 * Parse the ELF header architecture byte (e_machine at offset 0x12).
 * @param {Buffer} buffer
 * @returns {{eMachine:number, architecture:'x86_64'|'arm64'|string, bits:32|64, endian:'little'|'big'}}
 */
function detectElfArchitecture(buffer) {
  if (!Buffer.isBuffer(buffer) || buffer.length < 20) {
    throw new Error('Not an ELF binary: file is too short (< 20 byte ELF header)');
  }
  if (!(buffer[0] === 0x7f && buffer[1] === 0x45 && buffer[2] === 0x4c && buffer[3] === 0x46)) {
    throw new Error('Not an ELF binary: bad magic (expected 0x7f ELF)');
  }
  const bits = buffer[4] === 2 ? 64 : buffer[4] === 1 ? 32 : null;
  if (!bits) throw new Error(`Invalid ELF class byte: ${buffer[4]}`);
  const endian = buffer[5] === 2 ? 'big' : 'little';
  const eMachine = endian === 'little' ? buffer.readUInt16LE(18) : buffer.readUInt16BE(18);
  let architecture;
  if (eMachine === 62) architecture = 'x86_64';
  else if (eMachine === 183) architecture = 'arm64';
  else architecture = `unknown(${eMachine})`;
  return { eMachine, architecture, bits, endian };
}

function listSharedRuntimeFiles() {
  const names = fs
    .readdirSync(SHARED_DIR, { withFileTypes: true })
    .filter((d) => d.isFile() && d.name.endsWith('.js') && !d.name.startsWith('.'))
    .map((d) => d.name)
    .sort();
  return names;
}

/**
 * Build the Lambda deployment zip in memory.
 *
 * @param {object} opts
 * @param {'x86_64'|'arm64'} [opts.architecture='x86_64']
 * @param {'custom'|'nodejs22.x'} [opts.runtimeMode='custom']
 * @param {string} [opts.rattleBinaryPath]  path to native Rattle ELF (default repo build/remotion-rattle)
 * @param {Buffer} [opts.rattleBinary]      raw ELF bytes (takes precedence over path; used by tests)
 * @returns {{zipBuffer:Buffer, codeSha256:string, zipSha256:string, files:Array, architecture:string, runtimeMode:string, runtime:string, handler:string, rattleBinary:object}}
 */
function buildLambdaZipBuffer(opts = {}) {
  const architecture = opts.architecture || 'x86_64';
  const runtimeMode = opts.runtimeMode || 'custom';
  if (!SUPPORTED_ARCHITECTURES.includes(architecture)) {
    throw new Error(`Unsupported architecture ${JSON.stringify(architecture)}. Supported: ${SUPPORTED_ARCHITECTURES.join(', ')}`);
  }
  if (!SUPPORTED_RUNTIME_MODES.includes(runtimeMode)) {
    throw new Error(`Unsupported runtimeMode ${JSON.stringify(runtimeMode)}. Supported: ${SUPPORTED_RUNTIME_MODES.join(', ')}`);
  }

  let rattlePath = opts.rattleBinaryPath || DEFAULT_RATTLE_BIN;
  let binary;
  if (opts.rattleBinary) {
    binary = Buffer.isBuffer(opts.rattleBinary) ? opts.rattleBinary : Buffer.from(opts.rattleBinary);
  } else {
    if (!fs.existsSync(rattlePath)) {
      throw new Error(`Rattle binary not found at ${rattlePath}. Build it with ./scripts/build-stage0.sh or pass rattleBinaryPath.`);
    }
    binary = fs.readFileSync(rattlePath);
  }
  const elf = detectElfArchitecture(binary);
  if (elf.architecture !== architecture) {
    throw new Error(
      `ELF architecture mismatch: Rattle binary at ${opts.rattleBinary ? '<in-memory>' : rattlePath} is ${elf.architecture} (e_machine=${elf.eMachine}) ` +
        `but architecture "${architecture}" was requested (expected ${architecture === 'arm64' ? 'AArch64 e_machine=183' : 'x86-64 e_machine=62'}). ` +
        `Refusing to package a mismatched ELF (would fail with "Exec format error" on AWS Lambda). ` +
        `Pass rattleBinaryPath pointing to a ${architecture} build of remotion-rattle.`
    );
  }

  const bootstrap = fs.readFileSync(path.join(RUNTIME_DIR, 'bootstrap'));
  const runtimeMjs = fs.readFileSync(path.join(RUNTIME_DIR, 'runtime.mjs'));
  const handlerJs = fs.readFileSync(path.join(RUNTIME_DIR, 'handler.js'));

  const entries = [
    { name: 'bootstrap', data: bootstrap, mode: 0o755 },
    { name: 'bin/remotion-rattle', data: binary, mode: 0o755 },
    { name: 'cloud/lambda/runtime/handler.js', data: handlerJs, mode: 0o644 },
    { name: 'cloud/lambda/runtime/runtime.mjs', data: runtimeMjs, mode: 0o644 },
  ];
  if (runtimeMode === 'nodejs22.x') {
    const indexJs = Buffer.from("'use strict';\nexports.handler = require('./cloud/lambda/runtime/handler.js').handler;\n", 'utf8');
    entries.push({ name: 'index.js', data: indexJs, mode: 0o644 });
  }
  for (const name of listSharedRuntimeFiles()) {
    entries.push({
      name: `cloud/shared/${name}`,
      data: fs.readFileSync(path.join(SHARED_DIR, name)),
      mode: 0o644,
    });
  }

  const zipBuffer = createZip(entries);
  const codeSha256 = crypto.createHash('sha256').update(zipBuffer).digest('base64');
  const zipSha256 = sha256Hex(zipBuffer);
  const files = entries.map((e) => ({
    name: e.name,
    bytes: Buffer.isBuffer(e.data) ? e.data.length : Buffer.byteLength(String(e.data)),
    sha256: sha256Hex(Buffer.isBuffer(e.data) ? e.data : Buffer.from(String(e.data))),
    mode: '0' + e.mode.toString(8),
  }));
  return {
    zipBuffer,
    codeSha256,
    zipSha256,
    files,
    architecture,
    runtimeMode,
    runtime: runtimeMode === 'custom' ? 'provided.al2023' : 'nodejs22.x',
    handler: runtimeMode === 'custom' ? 'bootstrap' : 'index.handler',
    rattleBinary: {
      path: opts.rattleBinary ? null : rattlePath,
      bytes: binary.length,
      sha256: sha256Hex(binary),
      eMachine: elf.eMachine,
      architecture: elf.architecture,
      bits: elf.bits,
      endian: elf.endian,
    },
  };
}

/**
 * Build deployment artifacts on disk (zip + manifest) for one architecture /
 * runtime mode. Writes:
 *   <outDir>/remotion-rattle-lambda-<arch>[-nodejs].zip
 *   <outDir>/remotion-rattle-lambda-<arch>[-nodejs].manifest.json
 */
async function writeDeploymentArtifacts(opts = {}) {
  const outDir = path.resolve(opts.outDir || DEFAULT_DIST_DIR);
  const architecture = opts.architecture || 'x86_64';
  const runtimeMode = opts.runtimeMode || 'custom';
  await fsp.mkdir(outDir, { recursive: true });
  const suffix = runtimeMode === 'custom' ? '' : `-${runtimeMode.replace(/[^a-z0-9.]/gi, '-')}`;
  let built;
  try {
    built = buildLambdaZipBuffer(opts);
  } catch (err) {
    const manifest = {
      schema: 'remotion-rattle.lambda-artifact.v1',
      architecture,
      runtimeMode,
      runtime: runtimeMode === 'custom' ? 'provided.al2023' : 'nodejs22.x',
      status: 'error',
      reason: err.message,
      rattleBinaryPath: opts.rattleBinaryPath || (opts.rattleBinary ? '<in-memory>' : DEFAULT_RATTLE_BIN),
      generatedAt: new Date().toISOString(),
    };
    const manifestPath = path.join(outDir, `remotion-rattle-lambda-${architecture}${suffix}.manifest.json`);
    await fsp.writeFile(manifestPath, JSON.stringify(manifest, null, 2) + '\n', 'utf8');
    return { ok: false, manifestPath, error: err.message };
  }
  const zipPath = path.join(outDir, `remotion-rattle-lambda-${architecture}${suffix}.zip`);
  await fsp.writeFile(zipPath, built.zipBuffer);
  const manifest = {
    schema: 'remotion-rattle.lambda-artifact.v1',
    architecture: built.architecture,
    runtimeMode: built.runtimeMode,
    runtime: built.runtime,
    handler: built.handler,
    status: 'built',
    zipPath,
    bytes: built.zipBuffer.length,
    codeSha256: built.codeSha256,
    zipSha256: built.zipSha256,
    rattleBinary: built.rattleBinary,
    files: built.files,
    generatedAt: new Date().toISOString(),
  };
  const manifestPath = path.join(outDir, `remotion-rattle-lambda-${architecture}${suffix}.manifest.json`);
  await fsp.writeFile(manifestPath, JSON.stringify(manifest, null, 2) + '\n', 'utf8');
  return { ok: true, zipPath, manifestPath, manifest, zipBuffer: built.zipBuffer };
}

module.exports = {
  SHARED_DIR,
  RUNTIME_DIR,
  detectElfArchitecture,
  buildLambdaZipBuffer,
  writeDeploymentArtifacts,
};
