#!/usr/bin/env node
// Tier B — OPT-IN headless Chromium RGBA layer plugin.
//
// Tier A (the default compiler path in src/ and cli.mjs) never launches a
// browser and contains no Chromium/Chrome code. Tier B is a separate, explicit
// escape hatch: rasterize an arbitrary HTML/CSS subtree (linear-gradient,
// border-radius, box-shadow, CSS transforms, filters, flex/grid, web fonts…)
// with system headless Chrome into a transparent RGBA PNG at exact dimensions.
// The PNG can then be converted to QOI and composited as a normal IMG/SPRITE
// layer through the native Rattle engine.
//
//   import { renderDomLayerToPng, renderDomLayerToQoi, detectChrome } from './tier_b.mjs'
//   checkTierB()
//
// CLI:
//   node tools/tsx_compiler/tier_b.mjs card.html --width 640 --height 360 --out card.png

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const IS_LINUX = process.platform === 'linux';

export function detectChrome(explicit) {
  const candidates = [
    explicit,
    process.env.CHROME_BIN,
    process.env.TIER_B_CHROME,
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
    '/snap/bin/chromium',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ].filter(Boolean);
  for (const c of candidates) {
    try {
      fs.accessSync(c, fs.constants.X_OK);
      if (fs.statSync(c).isFile()) return c;
    } catch {
      /* next */
    }
  }
  return null;
}

export function chromeVersion(chrome) {
  try {
    const res = spawnSync(chrome, ['--version'], { stdio: ['ignore', 'pipe', 'pipe'], timeout: 10000 });
    return String(res.stdout || '').trim();
  } catch {
    return '';
  }
}

function sha256(buf) {
  return crypto.createHash('sha256').update(buf).digest('hex');
}

function pngDims(file) {
  const buf = fs.readFileSync(file);
  if (buf.length < 24 || buf.readUInt32BE(0) !== 0x89504e47) throw new Error(`Tier B: output is not a PNG: ${file}`);
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

function buildArgs(chrome, { width, height, outPng, url, userDataDir, transparent, extraArgs }) {
  const versionStr = chromeVersion(chrome);
  const m = versionStr.match(/(\d+)\./);
  const major = m ? parseInt(m[1], 10) : 0;
  const headlessFlag = major >= 112 || major === 0 ? '--headless=new' : '--headless';
  const args = [
    headlessFlag,
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-gpu',
    '--disable-dev-shm-usage',
    '--disable-software-rasterizer',
    '--hide-scrollbars',
    '--force-device-scale-factor=1',
    '--run-all-compositor-stages-before-draw',
    '--virtual-time-budget=1000',
    `--user-data-dir=${userDataDir}`,
    `--window-size=${width},${height}`,
    `--screenshot=${outPng}`,
  ];
  if (transparent) args.push('--default-background-color=00000000');
  if (Array.isArray(extraArgs)) args.push(...extraArgs);
  args.push(url);
  return args;
}

/**
 * Render a COMPLETE HTML document string (or raw HTML snippet wrapped by the
 * caller) to a PNG at exactly `width` x `height` using system headless Chrome.
 *
 * Returns { outPng, width, height, bytes, sha256, chrome, chromeVersion, elapsedMs }.
 */
export function renderDomLayerToPng(html, width, height, outPng, opts = {}) {
  if (typeof html !== 'string' || !html.trim()) throw new Error('Tier B: html must be a non-empty string');
  if (!(width > 0) || !(height > 0)) throw new Error('Tier B: width/height must be positive');
  if (!outPng) throw new Error('Tier B: outPng is required');
  const chrome = detectChrome(opts.chrome);
  if (!chrome) {
    throw new Error('Tier B: headless Chrome not found (install google-chrome or set CHROME_BIN). Tier A does not need Chrome.');
  }
  const absOut = path.resolve(outPng);
  fs.mkdirSync(path.dirname(absOut), { recursive: true });
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'rattle-tierb-'));
  const htmlFile = path.join(tmpDir, 'layer.html');
  const userDataDir = path.join(tmpDir, 'profile');
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.writeFileSync(htmlFile, html, 'utf8');
  const url = 'file://' + htmlFile;
  if (fs.existsSync(absOut)) fs.unlinkSync(absOut);
  const args = buildArgs(chrome, {
    width, height, outPng: absOut, url, userDataDir,
    transparent: opts.transparent !== false,
    extraArgs: opts.extraArgs,
  });
  const t0 = Date.now();
  const res = spawnSync(chrome, args, {
    stdio: ['ignore', 'pipe', 'pipe'],
    timeout: opts.timeout || 45000,
    killSignal: 'SIGKILL',
    maxBuffer: 8 * 1024 * 1024,
  });
  const elapsedMs = Date.now() - t0;
  try {
    if (res.error) throw res.error;
    if (!fs.existsSync(absOut)) {
      const err = (res.stderr || Buffer.from('')).toString('utf8').trim().slice(-800);
      throw new Error(`Tier B: Chrome produced no screenshot (status=${res.status}, signal=${res.signal}): ${err}`);
    }
    const dims = pngDims(absOut);
    if (dims.width !== width || dims.height !== height) {
      throw new Error(`Tier B: screenshot dims ${dims.width}x${dims.height} != requested ${width}x${height}`);
    }
    const buf = fs.readFileSync(absOut);
    return {
      outPng: absOut,
      width: dims.width,
      height: dims.height,
      bytes: buf.length,
      sha256: sha256(buf),
      chrome,
      chromeVersion: chromeVersion(chrome),
      elapsedMs,
    };
  } finally {
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  }
}

/** Wrap a body HTML fragment + CSS into a complete transparent document of exact size. */
export function wrapHtmlFragment({ html = '', css = '', width, height, bodyStyle = '' }) {
  return `<!doctype html>
<html>
<head>
<meta charset="utf-8">
<style>
  html, body { margin: 0; padding: 0; width: ${width}px; height: ${height}px; overflow: hidden; background: transparent; }
  *, *::before, *::after { box-sizing: border-box; }
  ${css}
</style>
</head>
<body style="${bodyStyle}">
${html}
</body>
</html>
`;
}

/** Render an HTML fragment to a full document PNG (convenience over renderDomLayerToPng). */
export function renderHtmlFragmentToPng({ html, css = '', width, height, outPng, bodyStyle, ...opts }) {
  const doc = wrapHtmlFragment({ html, css, width, height, bodyStyle });
  return renderDomLayerToPng(doc, width, height, outPng, opts);
}

/**
 * Tier B -> Rattle layer bridge: rasterize HTML/CSS and convert the RGBA PNG to
 * lossless QOI (using the Tier A QOI encoder). Returns { outQoi, width, height, ... }.
 */
export async function renderDomLayerToQoi(html, width, height, outQoi, opts = {}) {
  const { encodeQoiRgba } = await import('./src/assets.mjs');
  const tmpPng = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'rattle-tierb-qoi-')), 'layer.png');
  try {
    const res = renderDomLayerToPng(html, width, height, tmpPng, opts);
    const need = width * height * 4;
    const ff = spawnSync(
      'ffmpeg',
      ['-nostdin', '-v', 'error', '-i', tmpPng, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'],
      { stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: need + 8 * 1024 * 1024, timeout: 60000 },
    );
    if (ff.status !== 0 || !ff.stdout || ff.stdout.length < need) {
      throw new Error(`Tier B: ffmpeg RGBA extraction failed: ${String(ff.stderr || '').slice(0, 300)}`);
    }
    const qoi = encodeQoiRgba(width, height, ff.stdout.subarray(0, need));
    fs.mkdirSync(path.dirname(path.resolve(outQoi)), { recursive: true });
    fs.writeFileSync(outQoi, qoi);
    return { outQoi: path.resolve(outQoi), width, height, qoiBytes: qoi.length, ...res, outPng: tmpPng };
  } finally {
    try {
      fs.rmSync(path.dirname(tmpPng), { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  }
}

export function checkTierB(opts = {}) {
  const chrome = detectChrome(opts.chrome);
  return {
    available: !!chrome,
    chrome,
    chromeVersion: chrome ? chromeVersion(chrome) : null,
    platform: process.platform,
  };
}

// ---------------------------------------------------------------------------
// CLI (optional demo / test entry)
// ---------------------------------------------------------------------------
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2);
  if (args.includes('--check')) {
    console.log(JSON.stringify(checkTierB(), null, 2));
    process.exit(0);
  }
  const htmlPath = args.find((a) => !a.startsWith('--') && !args[args.indexOf(a) - 1]?.startsWith('--'));
  const getFlag = (name, def) => {
    const i = args.indexOf(`--${name}`);
    return i >= 0 && i + 1 < args.length ? args[i + 1] : def;
  };
  const width = parseInt(getFlag('width', '640'), 10);
  const height = parseInt(getFlag('height', '360'), 10);
  const out = getFlag('out', 'tier_b.png');
  const html = htmlPath ? fs.readFileSync(htmlPath, 'utf8') : '<!doctype html><body style="margin:0;background:#0b1020"></body>';
  try {
    const res = renderDomLayerToPng(html, width, height, out);
    console.log(JSON.stringify({ ok: true, engine: 'tier-b', ...res }));
  } catch (e) {
    console.error(`error: ${e.message}`);
    process.exit(1);
  }
}
