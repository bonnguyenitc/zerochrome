#!/usr/bin/env node
// Static Dockerfile / build-context validation for @remotion-rattle/cloudrun.
//
// Build context for `docker build -f cloud/cloudrun/Dockerfile .` is the
// repository root. This script parses every COPY instruction in the Dockerfile
// and verifies each source path exists relative to the context directory,
// checks for a non-root USER, EXPOSE and CMD, and confirms the native Rattle
// binary is a static PIE ELF (no PT_INTERP) suitable for minimal images.
//
// Run: node cloud/cloudrun/check_context.mjs

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CONTEXT_ROOT = path.resolve(__dirname, '..', '..');
const DOCKERFILE = path.join(__dirname, 'Dockerfile');

const problems = [];
const dockerfile = fs.readFileSync(DOCKERFILE, 'utf8');
const lines = dockerfile.split('\n');

if (!/^FROM\s+\S+/m.test(dockerfile)) problems.push('Dockerfile has no FROM instruction');
if (!/^USER\s+(?!root\b)(\d+|\S+)/m.test(dockerfile)) problems.push('Dockerfile has no non-root USER');
if (!/^EXPOSE\s+\d+/m.test(dockerfile)) problems.push('Dockerfile has no EXPOSE');
if (!/^CMD\s+\[/m.test(dockerfile)) problems.push('Dockerfile has no exec-form CMD');
if (/^USER\s+root\b/m.test(dockerfile)) problems.push('Dockerfile must not run as USER root');

const copies = [];
for (const raw of lines) {
  const line = raw.trim();
  if (!/^COPY\s+/.test(line)) continue;
  const tokens = line.split(/\s+/).slice(1).filter((t) => !t.startsWith('--'));
  if (tokens.length < 2) {
    problems.push(`Malformed COPY line: ${line}`);
    continue;
  }
  const sources = tokens.slice(0, -1);
  for (const src of sources) {
    const abs = path.resolve(CONTEXT_ROOT, src);
    const exists = fs.existsSync(abs);
    copies.push({ src, abs, exists });
    if (!exists) problems.push(`COPY source missing relative to context root (${CONTEXT_ROOT}): ${src}`);
  }
}

// Static PIE ELF check (no PT_INTERP) for the native renderer.
const elfPath = path.join(CONTEXT_ROOT, 'build', 'remotion-rattle');
let elfInfo = null;
if (!fs.existsSync(elfPath)) {
  problems.push(`Native Rattle binary missing at ${elfPath}`);
} else {
  const elf = fs.readFileSync(elfPath);
  const ePhoff = Number(elf.readBigUInt64LE(32));
  const ePhentsize = elf.readUInt16LE(54);
  const ePhnum = elf.readUInt16LE(56);
  const phTypes = [];
  for (let i = 0; i < ePhnum; i++) phTypes.push(elf.readUInt32LE(ePhoff + i * ePhentsize));
  const hasInterp = phTypes.includes(3);
  elfInfo = { bytes: elf.length, eMachine: elf.readUInt16LE(18), staticPie: !hasInterp, phTypes: [...new Set(phTypes)] };
  if (hasInterp) problems.push('Rattle ELF has PT_INTERP (not static) — verify base image provides the loader/libs');
}

for (const ignoreName of ['.dockerignore', 'Dockerfile.dockerignore']) {
  if (!fs.existsSync(path.join(__dirname, ignoreName))) problems.push(`Missing ${ignoreName} next to Dockerfile`);
}

const report = {
  dockerfile: path.relative(CONTEXT_ROOT, DOCKERFILE),
  contextRoot: CONTEXT_ROOT,
  copies,
  elf: elfInfo,
  ok: problems.length === 0,
  problems,
};
console.log(JSON.stringify(report, null, 2));
if (!report.ok) process.exit(1);
