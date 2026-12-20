'use strict';

/**
 * .rscene parsing + scene source resolution shared by clients, the Lambda
 * worker handler and the Cloud Run service.
 *
 * Supported scene locations:
 *   http(s)://...   plain HTTP GET (public site bucket / CloudFront / mock S3)
 *   s3://bucket/key signed GET through an S3Storage instance
 *   gs://bucket/key local GCS dir (emulator) or GCS JSON API client
 *   file:///abs/path or /absolute/path or relative path (directory =>
 *                   <dir>/scene.rscene)
 */

const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const { fileURLToPath } = require('node:url');
const { httpRequest } = require('./http.js');
const { parseGsUri } = require('./gcs-client.js');

const DEFAULT_SCENE_CONFIG = Object.freeze({ width: 640, height: 360, fps: 30, durationInFrames: 120 });

function parseSceneConfig(sceneText) {
  if (typeof sceneText !== 'string' || sceneText.length === 0) {
    throw new Error('Invalid scene: expected non-empty .rscene text');
  }
  let found = null;
  const lines = sceneText.split(/\r?\n/);
  for (const raw of lines) {
    const line = raw.trim();
    if (!line || line.startsWith('#')) continue;
    if (!/^CONFIG(?:\s|$)/.test(line)) continue;
    const m = /^CONFIG\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*$/.exec(line);
    if (!m) {
      throw new Error(`Malformed CONFIG directive (expected "CONFIG <width> <height> <fps> <duration>"): ${line}`);
    }
    found = { width: Number(m[1]), height: Number(m[2]), fps: Number(m[3]), durationInFrames: Number(m[4]) };
    break;
  }
  const meta = found || { ...DEFAULT_SCENE_CONFIG };
  for (const [k, v] of Object.entries(meta)) {
    if (!Number.isInteger(v) || v < 1) throw new Error(`Invalid scene CONFIG ${k}=${v}`);
  }
  return meta;
}

async function readLocalFile(location, maxBytes = 32 * 1024 * 1024) {
  const st = await fsp.stat(location).catch(() => null);
  if (!st) throw new Error(`Scene file not found: ${location}`);
  let target = location;
  if (st.isDirectory()) target = path.join(location, 'scene.rscene');
  const body = await fsp.readFile(target);
  if (body.length > maxBytes) throw new Error(`Scene file too large: ${target} (${body.length} bytes)`);
  return { text: body.toString('utf8'), resolvedPath: target };
}

/**
 * Read scene text from an http(s), s3://, gs://, file:// or local path.
 * @returns {Promise<{text:string, meta:object, location:string, resolvedPath?:string}>}
 */
async function readSceneText(location, { storage = null, gcsStorage = null, localGcsDir = null, timeoutMs = 30000 } = {}) {
  if (typeof location !== 'string' || location.trim().length === 0) {
    throw new Error('Scene location (serveUrl) must be a non-empty string');
  }
  const loc = location.trim();
  let text;
  let resolvedPath;

  if (/^https?:\/\//i.test(loc)) {
    let res;
    try {
      res = await httpRequest({ method: 'GET', url: loc, timeoutMs });
    } catch (err) {
      throw new Error(`Failed to fetch scene from ${loc}: ${err.message}`);
    }
    if (res.statusCode !== 200) {
      throw new Error(`Failed to fetch scene from ${loc}: HTTP ${res.statusCode} ${res.body.toString('utf8').slice(0, 200)}`);
    }
    text = res.body.toString('utf8');
  } else if (loc.startsWith('s3://')) {
    const rest = loc.slice(5);
    const slash = rest.indexOf('/');
    if (slash <= 0) throw new Error(`Invalid S3 location: ${loc}`);
    const bucket = rest.slice(0, slash);
    const key = rest.slice(slash + 1);
    if (!storage) throw new Error(`Cannot read ${loc}: no S3 storage configured`);
    const obj = await storage.getObject({ bucket, key });
    text = obj.body.toString('utf8');
  } else if (loc.startsWith('gs://')) {
    const { bucket, key } = parseGsUri(loc);
    if (localGcsDir) {
      const fp = path.join(path.resolve(localGcsDir), bucket, key);
      const body = await fsp.readFile(fp).catch(() => null);
      if (!body) throw new Error(`Scene not found in local GCS dir: ${loc} (${fp})`);
      text = body.toString('utf8');
    } else if (gcsStorage) {
      const obj = await gcsStorage.getObject({ bucket, key });
      text = obj.body.toString('utf8');
    } else {
      throw new Error(`Cannot read ${loc}: no GCS storage or localGcsDir configured`);
    }
  } else if (loc.startsWith('file://')) {
    const fp = fileURLToPath(loc);
    const r = await readLocalFile(fp);
    text = r.text;
    resolvedPath = r.resolvedPath;
  } else {
    const r = await readLocalFile(path.resolve(loc));
    text = r.text;
    resolvedPath = r.resolvedPath;
  }
  return { text, meta: parseSceneConfig(text), location: loc, resolvedPath };
}

module.exports = {
  DEFAULT_SCENE_CONFIG,
  parseSceneConfig,
  readSceneText,
  readLocalFile,
};
