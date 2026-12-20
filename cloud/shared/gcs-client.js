'use strict';

/**
 * Google Cloud Storage helpers:
 *   - parseGsUri / formatGsUri   gs://bucket/key URI handling
 *   - LocalGcsStorage            filesystem emulation rooted at localGcsDir
 *   - GcsStorage                 GCS JSON API over HTTP with OAuth bearer token
 *
 * Both storage classes implement the same interface as S3Storage (see
 * storage-base.js) so the shared render worker core runs unchanged on Lambda
 * + S3 and Cloud Run + GCS.
 */

const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const { httpRequest } = require('./http.js');
const { StorageBase, StorageError, isNotFound, isPreconditionFailed, guessContentType } = require('./storage-base.js');

const GCS_BUCKET_RE = /^(?!goog)(?!gcs)[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$/;

function parseGsUri(uri) {
  if (typeof uri !== 'string' || !uri.startsWith('gs://')) {
    throw new Error(`Invalid GCS URI: expected gs://<bucket>/<key>, got ${JSON.stringify(uri)}`);
  }
  const rest = uri.slice('gs://'.length);
  const slash = rest.indexOf('/');
  if (slash <= 0) throw new Error(`Invalid GCS URI (missing object key): ${JSON.stringify(uri)}`);
  const bucket = rest.slice(0, slash);
  const key = rest.slice(slash + 1);
  // Validate bucket naming (3..63 chars, lowercase GCS rules).
  if (!GCS_BUCKET_RE.test(bucket)) {
    throw new Error(`Invalid GCS bucket name in URI: ${JSON.stringify(bucket)}`);
  }
  if (!key || key.startsWith('/') || key.endsWith('/')) {
    throw new Error(`Invalid GCS object key in URI: ${JSON.stringify(key)}`);
  }
  const segments = key.split('/');
  if (segments.some((seg) => seg === '' || seg === '.' || seg === '..')) {
    throw new Error(`Invalid GCS object key (empty or dot segment) in URI: ${JSON.stringify(uri)}`);
  }
  return { bucket, key };
}

function formatGsUri(bucket, key) {
  if (!bucket || typeof bucket !== 'string') throw new Error('formatGsUri: bucket is required');
  if (!key || typeof key !== 'string') throw new Error('formatGsUri: key is required');
  return `gs://${bucket}/${String(key).replace(/^\/+/, '')}`;
}

function assertSafeObjectPath(bucket, key) {
  if (!bucket || typeof bucket !== 'string' || bucket.includes('/') || bucket.includes('\\') || bucket === '.' || bucket === '..') {
    throw new Error(`Invalid GCS bucket: ${JSON.stringify(bucket)}`);
  }
  if (!key || typeof key !== 'string') throw new Error('GCS key is required');
  const cleanKey = key.replace(/^\/+/, '');
  const segments = cleanKey.split('/');
  if (segments.some((seg) => seg === '' || seg === '.' || seg === '..')) {
    throw new Error(`Invalid GCS object key: ${JSON.stringify(key)}`);
  }
  return cleanKey;
}

class LocalGcsStorage extends StorageBase {
  constructor({ rootDir, bucket } = {}) {
    super();
    if (!rootDir) throw new Error('LocalGcsStorage: rootDir is required');
    this.kind = 'local-gcs';
    this.rootDir = path.resolve(rootDir);
    this.defaultBucket = bucket || null;
  }

  _filePath(bucket, key) {
    const b = bucket || this.defaultBucket;
    const clean = assertSafeObjectPath(b, key);
    const full = path.resolve(this.rootDir, b, clean);
    const base = path.resolve(this.rootDir, b);
    if (full !== base && !full.startsWith(base + path.sep)) {
      throw new Error(`Refusing path escape outside local GCS root: ${key}`);
    }
    return full;
  }

  async putObject({ bucket = this.defaultBucket, key, body, contentType, ifNoneMatch } = {}) {
    const filePath = this._filePath(bucket, key);
    const bodyBuf = Buffer.isBuffer(body) ? body : Buffer.from(body === undefined || body === null ? '' : typeof body === 'string' ? body : JSON.stringify(body), 'utf8');
    if (ifNoneMatch === '*') {
      let exists = true;
      try {
        await fsp.access(filePath);
      } catch (err) {
        exists = false;
      }
      if (exists) throw new StorageError(`GCS object already exists: gs://${bucket}/${key}`, 'PRECONDITION_FAILED', 412);
    }
    await fsp.mkdir(path.dirname(filePath), { recursive: true });
    const tmp = `${filePath}.tmp.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2)}`;
    await fsp.writeFile(tmp, bodyBuf);
    await fsp.rename(tmp, filePath);
    return {
      key,
      etag: crypto.createHash('md5').update(bodyBuf).digest('hex'),
      sha256: crypto.createHash('sha256').update(bodyBuf).digest('hex'),
      contentType: contentType || guessContentType(key),
    };
  }

  async getObject({ bucket = this.defaultBucket, key } = {}) {
    const filePath = this._filePath(bucket, key);
    try {
      const body = await fsp.readFile(filePath);
      return { body, contentType: guessContentType(key), etag: crypto.createHash('md5').update(body).digest('hex'), size: body.length };
    } catch (err) {
      if (err && err.code === 'ENOENT') throw new StorageError(`GCS object not found: gs://${bucket}/${key}`, 'NOT_FOUND', 404);
      throw err;
    }
  }

  async headObject({ bucket = this.defaultBucket, key } = {}) {
    const filePath = this._filePath(bucket, key);
    try {
      const st = await fsp.stat(filePath);
      if (!st.isFile()) return { exists: false, size: 0, etag: null, contentType: null };
      return { exists: true, size: st.size, etag: null, contentType: guessContentType(key) };
    } catch (err) {
      if (err && err.code === 'ENOENT') return { exists: false, size: 0, etag: null, contentType: null };
      throw err;
    }
  }

  async deleteObject({ bucket = this.defaultBucket, key } = {}) {
    const filePath = this._filePath(bucket, key);
    try {
      await fsp.unlink(filePath);
      return { key, deleted: true };
    } catch (err) {
      if (err && err.code === 'ENOENT') return { key, deleted: false };
      throw err;
    }
  }

  async listObjects({ bucket = this.defaultBucket, prefix = '' } = {}) {
    const b = bucket || this.defaultBucket;
    const cleanPrefix = String(prefix || '').replace(/^\/+/, '');
    if (cleanPrefix.split('/').some((seg) => seg === '..')) throw new Error(`Invalid prefix: ${prefix}`);
    const dir = path.resolve(this.rootDir, b);
    const out = [];
    async function walk(current, rel) {
      let entries;
      try {
        entries = await fsp.readdir(current, { withFileTypes: true });
      } catch (err) {
        if (err && err.code === 'ENOENT') return;
        throw err;
      }
      entries.sort((a, b2) => (a.name < b2.name ? -1 : a.name > b2.name ? 1 : 0));
      for (const entry of entries) {
        const relPath = rel ? `${rel}/${entry.name}` : entry.name;
        const full = path.join(current, entry.name);
        if (entry.isDirectory()) {
          await walk(full, relPath);
        } else if (entry.isFile()) {
          if (!cleanPrefix || relPath.startsWith(cleanPrefix)) {
            try {
              const st = await fsp.stat(full);
              out.push({ key: relPath, size: st.size });
            } catch (err) {
              // A concurrent atomic rename (tmp file -> final) can remove an entry
              // between readdir and stat; ignore vanished files.
              if (!err || err.code !== 'ENOENT') throw err;
            }
          }
        }
      }
    }
    await walk(dir, '');
    return { objects: out, keys: out.map((o) => o.key) };
  }
}

let cachedMetadataToken = null;

async function fetchMetadataToken({ metadataHost = 'http://metadata.google.internal' } = {}) {
  // Only used on real GCP (Cloud Run / GCE) where the metadata server is reachable.
  try {
    const res = await httpRequest({
      method: 'GET',
      url: `${metadataHost}/computeMetadata/v1/instance/service-accounts/default/token`,
      headers: { 'Metadata-Flavor': 'Google' },
      timeoutMs: 3000,
    });
    if (res.statusCode === 200) {
      const json = JSON.parse(res.body.toString('utf8'));
      if (json.access_token) return json.access_token;
    }
  } catch (err) {
    // fall through
  }
  return null;
}

class GcsStorage extends StorageBase {
  constructor({ bucket, token, getToken, endpoint = 'https://storage.googleapis.com', projectId, fetchToken } = {}) {
    super();
    this.kind = 'gcs';
    this.defaultBucket = bucket || null;
    this.token = token || null;
    this.getToken = getToken || null;
    this.endpoint = String(endpoint).replace(/\/+$/, '');
    this.projectId = projectId || process.env.GOOGLE_CLOUD_PROJECT || null;
    this.fetchToken = fetchToken || fetchMetadataToken;
  }

  async _accessToken() {
    if (this.token) return this.token;
    if (this.getToken) {
      const t = await this.getToken();
      if (t) return t;
    }
    const envToken = process.env.GCS_ACCESS_TOKEN || process.env.GOOGLE_OAUTH_ACCESS_TOKEN || process.env.GOOGLE_ACCESS_TOKEN;
    if (envToken) return envToken;
    if (!cachedMetadataToken) cachedMetadataToken = await this.fetchToken();
    if (cachedMetadataToken) return cachedMetadataToken;
    throw new Error('GCS credentials not configured: pass { token } / { getToken } or set GCS_ACCESS_TOKEN / GOOGLE_OAUTH_ACCESS_TOKEN (or run on GCP with metadata server access)');
  }

  async _request({ method, url, body = null, headers = {}, timeoutMs = 30000 }) {
    const token = await this._accessToken();
    return httpRequest({
      method,
      url,
      headers: { Authorization: `Bearer ${token}`, ...headers },
      body,
      timeoutMs,
    });
  }

  _objectUrl(bucket, key) {
    return `${this.endpoint}/storage/v1/b/${encodeURIComponent(bucket)}/o/${encodeURIComponent(key)}`;
  }

  async putObject({ bucket = this.defaultBucket, key, body, contentType, ifNoneMatch } = {}) {
    const bodyBuf = Buffer.isBuffer(body) ? body : Buffer.from(body === undefined || body === null ? '' : typeof body === 'string' ? body : JSON.stringify(body), 'utf8');
    const params = new URLSearchParams();
    params.set('uploadType', 'media');
    params.set('name', key);
    if (ifNoneMatch === '*') params.set('ifGenerationMatch', '0');
    const url = `${this.endpoint}/upload/storage/v1/b/${encodeURIComponent(bucket)}/o?${params.toString()}`;
    const res = await this._request({
      method: 'POST',
      url,
      body: bodyBuf,
      headers: { 'Content-Type': contentType || guessContentType(key), 'Content-Length': String(bodyBuf.length) },
    });
    if (res.statusCode === 412) throw new StorageError(`GCS PUT precondition failed for gs://${bucket}/${key}`, 'PRECONDITION_FAILED', 412);
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`GCS upload failed (${res.statusCode}) for gs://${bucket}/${key}: ${res.body.toString('utf8').slice(0, 500)}`, 'HTTP_ERROR', res.statusCode);
    }
    let parsed = null;
    try {
      parsed = JSON.parse(res.body.toString('utf8'));
    } catch (err) {
      parsed = null;
    }
    return {
      key,
      etag: parsed && (parsed.etag || parsed.md5Hash) ? parsed.etag || parsed.md5Hash : null,
      sha256: crypto.createHash('sha256').update(bodyBuf).digest('hex'),
    };
  }

  async getObject({ bucket = this.defaultBucket, key } = {}) {
    const url = `${this._objectUrl(bucket, key)}?alt=media`;
    const res = await this._request({ method: 'GET', url });
    if (res.statusCode === 404) throw new StorageError(`GCS object not found: gs://${bucket}/${key}`, 'NOT_FOUND', 404);
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`GCS GET failed (${res.statusCode}) for gs://${bucket}/${key}: ${res.body.toString('utf8').slice(0, 500)}`, 'HTTP_ERROR', res.statusCode);
    }
    return { body: res.body, contentType: res.headers['content-type'] || guessContentType(key), etag: res.headers.etag || null, size: res.body.length };
  }

  async headObject({ bucket = this.defaultBucket, key } = {}) {
    const res = await this._request({ method: 'GET', url: this._objectUrl(bucket, key) });
    if (res.statusCode === 404) return { exists: false, size: 0, etag: null, contentType: null };
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`GCS metadata failed (${res.statusCode}) for gs://${bucket}/${key}`, 'HTTP_ERROR', res.statusCode);
    }
    let json = {};
    try {
      json = JSON.parse(res.body.toString('utf8'));
    } catch (err) {
      json = {};
    }
    return { exists: true, size: Number(json.size || 0), etag: json.etag || null, contentType: json.contentType || null };
  }

  async deleteObject({ bucket = this.defaultBucket, key } = {}) {
    const res = await this._request({ method: 'DELETE', url: this._objectUrl(bucket, key) });
    if (res.statusCode === 404) return { key, deleted: false };
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`GCS DELETE failed (${res.statusCode}) for gs://${bucket}/${key}`, 'HTTP_ERROR', res.statusCode);
    }
    return { key, deleted: true };
  }

  async listObjects({ bucket = this.defaultBucket, prefix = '' } = {}) {
    const objects = [];
    let pageToken = null;
    do {
      const params = new URLSearchParams();
      if (prefix) params.set('prefix', prefix);
      params.set('maxResults', '1000');
      if (pageToken) params.set('pageToken', pageToken);
      const url = `${this.endpoint}/storage/v1/b/${encodeURIComponent(bucket)}/o?${params.toString()}`;
      const res = await this._request({ method: 'GET', url });
      if (res.statusCode < 200 || res.statusCode >= 300) {
        throw new StorageError(`GCS LIST failed (${res.statusCode}) for gs://${bucket}: ${res.body.toString('utf8').slice(0, 500)}`, 'HTTP_ERROR', res.statusCode);
      }
      let json = {};
      try {
        json = JSON.parse(res.body.toString('utf8'));
      } catch (err) {
        json = {};
      }
      for (const item of json.items || []) {
        objects.push({ key: item.name, size: Number(item.size || 0) });
      }
      pageToken = json.nextPageToken || null;
    } while (pageToken);
    return { objects, keys: objects.map((o) => o.key) };
  }
}

module.exports = {
  parseGsUri,
  formatGsUri,
  LocalGcsStorage,
  GcsStorage,
  fetchMetadataToken,
  isNotFound,
  isPreconditionFailed,
};
