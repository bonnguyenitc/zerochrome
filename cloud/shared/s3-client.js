'use strict';

/**
 * Zero-dependency S3 client using SigV4-signed REST calls.
 *
 * Works against real AWS S3 (virtual-hosted style by default; path style when
 * `forcePathStyle` is true) and against local emulators / MinIO / LocalStack
 * when `endpoint` is set (e.g. `http://127.0.0.1:9000`, path-style default).
 *
 * Credentials resolve from constructor options, then AWS_ACCESS_KEY_ID /
 * AWS_SECRET_ACCESS_KEY / AWS_SESSION_TOKEN env vars. Without credentials a
 * request throws immediately (never sends an unsigned request to real AWS).
 */

const { URL } = require('node:url');
const { httpRequest } = require('./http.js');
const { signAwsRequest, encodeKeyPath, sha256Hex } = require('./sigv4.js');
const { StorageBase, StorageError, isNotFound, isPreconditionFailed, guessContentType } = require('./storage-base.js');

const XML_ENTITIES = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&apos;': "'" };

function decodeXml(s) {
  return String(s).replace(/&(amp|lt|gt|quot|apos);/g, (m) => XML_ENTITIES[m] || m);
}

function parseListObjectsXml(xml) {
  const objects = [];
  const contentsRe = /<Contents>([\s\S]*?)<\/Contents>/g;
  let m;
  while ((m = contentsRe.exec(xml)) !== null) {
    const block = m[1];
    const keyMatch = /<Key>([\s\S]*?)<\/Key>/.exec(block);
    const sizeMatch = /<Size>(\d+)<\/Size>/.exec(block);
    if (keyMatch) {
      objects.push({
        key: decodeXml(keyMatch[1]),
        size: sizeMatch ? Number(sizeMatch[1]) : 0,
      });
    }
  }
  return objects;
}

function resolveAwsCredentials(credentials) {
  if (credentials) {
    const accessKeyId = credentials.accessKeyId || credentials.accessKey || credentials.AWS_ACCESS_KEY_ID;
    const secretAccessKey = credentials.secretAccessKey || credentials.secretAccessKeyId || credentials.AWS_SECRET_ACCESS_KEY;
    const sessionToken = credentials.sessionToken || credentials.AWS_SESSION_TOKEN || undefined;
    if (accessKeyId && secretAccessKey) return { accessKeyId, secretAccessKey, sessionToken };
  }
  if (process.env.AWS_ACCESS_KEY_ID && process.env.AWS_SECRET_ACCESS_KEY) {
    return {
      accessKeyId: process.env.AWS_ACCESS_KEY_ID,
      secretAccessKey: process.env.AWS_SECRET_ACCESS_KEY,
      sessionToken: process.env.AWS_SESSION_TOKEN || undefined,
    };
  }
  return null;
}

class S3Storage extends StorageBase {
  constructor({ endpoint, region = 'us-east-1', credentials, forcePathStyle, bucket, now } = {}) {
    super();
    this.kind = 's3';
    this.region = region || 'us-east-1';
    this.endpoint = endpoint ? String(endpoint).replace(/\/+$/, '') : null;
    this.credentials = credentials || null;
    this.forcePathStyle = forcePathStyle === undefined ? Boolean(this.endpoint) : Boolean(forcePathStyle);
    this.defaultBucket = bucket || null;
    this.now = now || null;
  }

  _creds() {
    const creds = resolveAwsCredentials(this.credentials);
    if (!creds) {
      throw new Error('AWS credentials not configured: pass { credentials: { accessKeyId, secretAccessKey } } or set AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY');
    }
    return creds;
  }

  _buildUrl(bucket, key, query) {
    if (!bucket) throw new Error('S3Storage: bucket is required');
    const encodedKey = key ? encodeKeyPath(key) : '';
    let base;
    if (this.endpoint) {
      // Endpoint override always path-style: <endpoint>/<bucket>/<key>
      base = `${this.endpoint}/${encodeURIComponent(bucket)}`;
      const url = new URL(encodedKey ? `${base}/${encodedKey}` : base);
      if (query) url.search = query;
      return url.toString();
    }
    if (this.forcePathStyle) {
      const url = new URL(`https://s3.${this.region}.amazonaws.com/${encodeURIComponent(bucket)}${encodedKey ? `/${encodedKey}` : ''}`);
      if (query) url.search = query;
      return url.toString();
    }
    // Virtual-hosted style: <bucket>.s3.<region>.amazonaws.com/<key>
    const url = new URL(`https://${bucket}.s3.${this.region}.amazonaws.com/${encodedKey}`);
    if (query) url.search = query;
    return url.toString();
  }

  async _request({ method, bucket, key, query, body = null, headers = {}, contentType }) {
    const creds = this._creds();
    const url = this._buildUrl(bucket, key, query);
    const bodyBuf = body === null || body === undefined ? null : Buffer.isBuffer(body) ? body : Buffer.from(body);
    const reqHeaders = { ...headers };
    if (contentType) reqHeaders['content-type'] = contentType;
    const signed = signAwsRequest({
      method,
      url,
      headers: reqHeaders,
      body: bodyBuf,
      region: this.region,
      service: 's3',
      accessKeyId: creds.accessKeyId,
      secretAccessKey: creds.secretAccessKey,
      sessionToken: creds.sessionToken,
      date: this.now ? this.now() : new Date(),
    });
    return httpRequest({ method, url, headers: signed.headers, body: bodyBuf, timeoutMs: 30000 });
  }

  async putObject({ bucket = this.defaultBucket, key, body, contentType, ifNoneMatch } = {}) {
    if (!key) throw new Error('S3Storage.putObject: key is required');
    const bodyBuf = Buffer.isBuffer(body) ? body : Buffer.from(body === undefined || body === null ? '' : typeof body === 'string' ? body : JSON.stringify(body), 'utf8');
    const headers = {};
    if (ifNoneMatch !== undefined) headers['if-none-match'] = String(ifNoneMatch);
    const res = await this._request({
      method: 'PUT',
      bucket,
      key,
      body: bodyBuf,
      headers,
      contentType: contentType || guessContentType(key),
    });
    if (res.statusCode === 412) throw new StorageError(`S3 PUT precondition failed for s3://${bucket}/${key}`, 'PRECONDITION_FAILED', 412);
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`S3 PUT failed (${res.statusCode}) for s3://${bucket}/${key}: ${res.body.toString('utf8').slice(0, 500)}`, 'HTTP_ERROR', res.statusCode);
    }
    return { key, etag: res.headers.etag || null, sha256: sha256Hex(bodyBuf) };
  }

  async getObject({ bucket = this.defaultBucket, key } = {}) {
    const res = await this._request({ method: 'GET', bucket, key });
    if (res.statusCode === 404) throw new StorageError(`S3 object not found: s3://${bucket}/${key}`, 'NOT_FOUND', 404);
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`S3 GET failed (${res.statusCode}) for s3://${bucket}/${key}: ${res.body.toString('utf8').slice(0, 500)}`, 'HTTP_ERROR', res.statusCode);
    }
    return {
      body: res.body,
      contentType: res.headers['content-type'] || guessContentType(key),
      etag: res.headers.etag || null,
      size: res.body.length,
    };
  }

  async headObject({ bucket = this.defaultBucket, key } = {}) {
    const res = await this._request({ method: 'HEAD', bucket, key });
    if (res.statusCode === 404) return { exists: false, size: 0, etag: null, contentType: null };
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`S3 HEAD failed (${res.statusCode}) for s3://${bucket}/${key}`, 'HTTP_ERROR', res.statusCode);
    }
    return {
      exists: true,
      size: Number(res.headers['content-length'] || 0),
      etag: res.headers.etag || null,
      contentType: res.headers['content-type'] || null,
    };
  }

  async deleteObject({ bucket = this.defaultBucket, key } = {}) {
    const res = await this._request({ method: 'DELETE', bucket, key });
    if (res.statusCode === 404) return { key, deleted: false };
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`S3 DELETE failed (${res.statusCode}) for s3://${bucket}/${key}: ${res.body.toString('utf8').slice(0, 500)}`, 'HTTP_ERROR', res.statusCode);
    }
    return { key, deleted: true };
  }

  async listObjects({ bucket = this.defaultBucket, prefix = '' } = {}) {
    const params = new URLSearchParams();
    params.set('list-type', '2');
    if (prefix) params.set('prefix', prefix);
    params.set('max-keys', '1000');
    const res = await this._request({ method: 'GET', bucket, key: '', query: params.toString() });
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw new StorageError(`S3 LIST failed (${res.statusCode}) for s3://${bucket}: ${res.body.toString('utf8').slice(0, 500)}`, 'HTTP_ERROR', res.statusCode);
    }
    const objects = parseListObjectsXml(res.body.toString('utf8'));
    return { objects, keys: objects.map((o) => o.key) };
  }
}

module.exports = {
  S3Storage,
  resolveAwsCredentials,
  parseListObjectsXml,
  isNotFound,
  isPreconditionFailed,
};
