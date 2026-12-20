'use strict';

/**
 * Common object-storage interface implemented by:
 *   - S3Storage        (SigV4 HTTP -> AWS S3 or local S3 emulator/MinIO)
 *   - LocalGcsStorage  (filesystem emulation of gs://bucket/key)
 *   - GcsStorage       (GCS JSON API with OAuth bearer token)
 *
 * Methods:
 *   putObject({bucket, key, body, contentType, ifNoneMatch}) -> {etag, key}
 *   getObject({bucket, key}) -> {body: Buffer, contentType, etag}
 *   headObject({bucket, key}) -> {exists: boolean, size?, etag?, contentType?}
 *   deleteObject({bucket, key}) -> {}
 *   listObjects({bucket, prefix}) -> {objects: [{key, size}]}
 *
 * Missing objects raise an Error with `.code === 'NOT_FOUND'` (statusCode 404).
 * Conditional put with `ifNoneMatch: '*'` raises `.code === 'PRECONDITION_FAILED'`
 * (statusCode 412) when the object already exists. Both are used for atomic
 * finalize locking and cancel markers.
 */

class StorageError extends Error {
  constructor(message, code, statusCode) {
    super(message);
    this.name = 'StorageError';
    this.code = code;
    this.statusCode = statusCode || null;
  }
}

function isNotFound(err) {
  return !!err && (err.code === 'NOT_FOUND' || err.statusCode === 404);
}

function isPreconditionFailed(err) {
  return !!err && (err.code === 'PRECONDITION_FAILED' || err.statusCode === 412);
}

function guessContentType(key) {
  const lower = String(key).toLowerCase();
  if (lower.endsWith('.json')) return 'application/json';
  if (lower.endsWith('.mp4')) return 'video/mp4';
  if (lower.endsWith('.webm')) return 'video/webm';
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
  if (lower.endsWith('.wav')) return 'audio/wav';
  if (lower.endsWith('.rscn') || lower.endsWith('.rscene') || lower.endsWith('.txt')) return 'text/plain; charset=utf-8';
  if (lower.endsWith('.html')) return 'text/html; charset=utf-8';
  return 'application/octet-stream';
}

class StorageBase {
  async putJson(bucket, key, obj, opts = {}) {
    const body = Buffer.from(JSON.stringify(obj, null, 2), 'utf8');
    return this.putObject({ bucket, key, body, contentType: 'application/json', ...opts });
  }

  async getJson(bucket, key) {
    try {
      const res = await this.getObject({ bucket, key });
      const text = Buffer.isBuffer(res.body) ? res.body.toString('utf8') : String(res.body);
      return JSON.parse(text);
    } catch (err) {
      if (isNotFound(err)) return null;
      throw err;
    }
  }

  async exists(bucket, key) {
    const head = await this.headObject({ bucket, key });
    return !!(head && head.exists);
  }

  async listJson(bucket, prefix) {
    const listed = await this.listObjects({ bucket, prefix });
    const keys = (listed.objects || []).map((o) => o.key).filter((k) => k.endsWith('.json'));
    const out = [];
    for (const key of keys) {
      const obj = await this.getJson(bucket, key);
      if (obj !== null) out.push({ key, value: obj });
    }
    return out;
  }
}

module.exports = {
  StorageBase,
  StorageError,
  isNotFound,
  isPreconditionFailed,
  guessContentType,
};
