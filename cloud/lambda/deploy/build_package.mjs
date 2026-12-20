#!/usr/bin/env node
// Build deployable @remotion-rattle/lambda zip artifacts into
// build/lambda-dist/ (repo root) using the real native Rattle ELF.
//
//   node cloud/lambda/deploy/build_package.mjs
//   node cloud/lambda/deploy/build_package.mjs --out-dir /tmp/out --arm64-bin /path/to/arm64/remotion-rattle
//
// Produces:
//   remotion-rattle-lambda-x86_64.zip                 (custom provided.al2023 runtime)
//   remotion-rattle-lambda-x86_64.manifest.json
//   remotion-rattle-lambda-nodejs22-x86_64.zip        (nodejs22.x managed runtime)
//   remotion-rattle-lambda-nodejs22-x86_64.manifest.json
//   remotion-rattle-lambda-arm64.zip / .manifest.json when a valid AArch64 ELF
//   is supplied via --arm64-bin; otherwise an honest error manifest is written
//   (the repo's build/remotion-rattle is x86-64 ELF, e_machine=62).

import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import fs from 'node:fs';

const require = createRequire(import.meta.url);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const pkg = require('../src/package.js');

function arg(name, fallback = null) {
  const idx = process.argv.indexOf(name);
  if (idx === -1) return fallback;
  return process.argv[idx + 1] || fallback;
}

const outDir = path.resolve(arg('--out-dir', pkg.repoRoot ? path.join(pkg.repoRoot, 'build', 'lambda-dist') : path.resolve(__dirname, '..', '..', '..', 'build', 'lambda-dist')));
const arm64Bin = arg('--arm64-bin', null);
const rattleBin = arg('--rattle-bin', path.resolve(__dirname, '..', '..', '..', 'build', 'remotion-rattle'));

async function main() {
  fs.mkdirSync(outDir, { recursive: true });
  const results = [];
  results.push(await pkg.writeDeploymentArtifacts({ architecture: 'x86_64', runtimeMode: 'custom', rattleBinaryPath: rattleBin, outDir }));
  results.push(await pkg.writeDeploymentArtifacts({ architecture: 'x86_64', runtimeMode: 'nodejs22.x', rattleBinaryPath: rattleBin, outDir }));
  if (arm64Bin) {
    results.push(await pkg.writeDeploymentArtifacts({ architecture: 'arm64', runtimeMode: 'custom', rattleBinaryPath: arm64Bin, outDir }));
  } else {
    // No AArch64 Rattle binary available: write an explicit error manifest
    // instead of silently packaging an x86-64 ELF as arm64.
    results.push(await pkg.writeDeploymentArtifacts({ architecture: 'arm64', runtimeMode: 'custom', rattleBinaryPath: rattleBin, outDir }));
  }
  for (const r of results) {
    if (r.ok) {
      console.log(`built ${path.basename(r.zipPath)} (${r.manifest.bytes} bytes, ${r.manifest.files.length} files, codeSha256=${r.manifest.codeSha256})`);
      console.log(`      manifest: ${r.manifestPath}`);
    } else {
      console.log(`skipped ${path.basename(r.manifestPath)}: ${r.error}`);
    }
  }
}

main().catch((err) => {
  console.error(err && err.stack ? err.stack : err);
  process.exit(1);
});
