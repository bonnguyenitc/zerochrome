'use strict';

/**
 * AWS Signature Version 4 request signing + verification (zero dependencies).
 *
 * Canonicalisation rules implemented here (matching the AWS SigV4 spec for the
 * small set of services we use: s3, lambda, dynamodb):
 *   - `path` is the already URI-encoded request path (e.g. `/bucket/sites/a/scene.rscn`).
 *     Callers encode object keys with `encodeKeyPath()` before building URLs;
 *     signing and verification therefore operate on the exact wire path.
 *   - `query` is the raw query string (without `?`). Pairs are sorted by
 *     encoded key then encoded value.
 *   - Signed headers are lowercased, trimmed, sorted; `host` and `x-amz-date`
 *     are always signed, `x-amz-content-sha256` is sent and signed.
 *
 * Exported verification (`verifyAwsRequest`) is used by the local AWS mock
 * emulator to reject incorrectly signed requests (403) just like real AWS.
 */

const crypto = require('node:crypto');

const ALGORITHM = 'AWS4-HMAC-SHA256';
const EMPTY_SHA256 = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';

function sha256Hex(data) {
  return crypto.createHash('sha256').update(data === undefined || data === null ? Buffer.alloc(0) : data).digest('hex');
}

function hmacSha256(key, data) {
  return crypto.createHmac('sha256', key).update(data).digest();
}

function hmacSha256Hex(key, data) {
  return crypto.createHmac('sha256', key).update(data).digest('hex');
}

function getSigningKey({ secretAccessKey, dateStamp, region, service }) {
  const kDate = hmacSha256(`AWS4${secretAccessKey}`, dateStamp);
  const kRegion = hmacSha256(kDate, region);
  const kService = hmacSha256(kRegion, service);
  return hmacSha256(kService, 'aws4_request');
}

function uriEncode(str, encodeSlash = true) {
  const encoded = encodeURIComponent(String(str)).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);
  return encodeSlash ? encoded : encoded.replace(/%2F/g, '/');
}

function encodeKeyPath(key) {
  return String(key)
    .split('/')
    .map((seg) => uriEncode(seg, true))
    .join('/');
}

function canonicalQueryFromRaw(rawQuery) {
  if (!rawQuery) return '';
  const raw = String(rawQuery).replace(/^\?/, '');
  if (!raw) return '';
  const pairs = raw
    .split('&')
    .filter((p) => p.length > 0)
    .map((part) => {
      const idx = part.indexOf('=');
      if (idx === -1) return [part, ''];
      return [part.slice(0, idx), part.slice(idx + 1)];
    });
  pairs.sort((a, b) => {
    if (a[0] < b[0]) return -1;
    if (a[0] > b[0]) return 1;
    if (a[1] < b[1]) return -1;
    if (a[1] > b[1]) return 1;
    return 0;
  });
  return pairs.map(([k, v]) => `${k}=${v}`).join('&');
}

function canonicalHeadersFrom(headers, signedHeaders) {
  const lower = {};
  for (const [k, v] of Object.entries(headers || {})) {
    const key = String(k).toLowerCase();
    if (v === undefined || v === null) continue;
    lower[key] = String(v).trim().replace(/\s+/g, ' ');
  }
  return signedHeaders
    .map((name) => {
      if (!(name in lower)) throw new Error(`Missing signed header "${name}"`);
      return `${name}:${lower[name]}\n`;
    })
    .join('');
}

function createCanonicalRequest({ method, path, rawQuery = '', headers, signedHeaders, payloadHash }) {
  const canonicalUri = path && path.length > 0 ? (path.startsWith('/') ? path : `/${path}`) : '/';
  const canonicalQuery = canonicalQueryFromRaw(rawQuery);
  const canonicalHeaders = canonicalHeadersFrom(headers, signedHeaders);
  const signedHeadersString = signedHeaders.join(';');
  return [
    String(method).toUpperCase(),
    canonicalUri,
    canonicalQuery,
    canonicalHeaders,
    signedHeadersString,
    payloadHash,
  ].join('\n');
}

function createStringToSign({ canonicalRequest, amzDate, region, service }) {
  const dateStamp = amzDate.slice(0, 8);
  const scope = `${dateStamp}/${region}/${service}/aws4_request`;
  return {
    scope,
    stringToSign: [ALGORITHM, amzDate, scope, sha256Hex(canonicalRequest)].join('\n'),
  };
}

function formatAmzDate(date) {
  const d = date instanceof Date ? date : new Date(date);
  const iso = d.toISOString(); // 2026-12-20T12:34:56.789Z
  return `${iso.slice(0, 4)}${iso.slice(5, 7)}${iso.slice(8, 10)}T${iso.slice(11, 13)}${iso.slice(14, 16)}${iso.slice(17, 19)}Z`;
}

/**
 * Sign an AWS request. Returns the headers to send (including host,
 * x-amz-date, x-amz-content-sha256 and Authorization) plus signing trace for
 * debugging/tests.
 */
function signAwsRequest({
  method = 'GET',
  url,
  headers = {},
  body = null,
  region,
  service,
  accessKeyId,
  secretAccessKey,
  sessionToken,
  date = new Date(),
  signedHeaderNames,
  unsignedPayload = false,
}) {
  if (!region) throw new Error('signAwsRequest: region is required');
  if (!service) throw new Error('signAwsRequest: service is required');
  if (!accessKeyId || !secretAccessKey) {
    throw new Error('AWS credentials not configured (missing accessKeyId/secretAccessKey)');
  }
  const parsed = new URL(url);
  const bodyBuf = body === null || body === undefined ? Buffer.alloc(0) : Buffer.isBuffer(body) ? body : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body), 'utf8');
  const payloadHash = unsignedPayload ? 'UNSIGNED-PAYLOAD' : sha256Hex(bodyBuf);
  const amzDate = formatAmzDate(date);
  const dateStamp = amzDate.slice(0, 8);

  const lower = {};
  for (const [k, v] of Object.entries(headers || {})) {
    if (v === undefined || v === null) continue;
    lower[String(k).toLowerCase()] = String(v).trim();
  }
  // Host MUST match the actual Host header on the wire (includes non-default port).
  lower.host = parsed.host;
  lower['x-amz-date'] = amzDate;
  lower['x-amz-content-sha256'] = payloadHash;
  if (sessionToken) lower['x-amz-security-token'] = sessionToken;

  // Never sign hop-by-hop / auto-managed headers unless the caller asks.
  delete lower.authorization;
  delete lower['content-length'];
  delete lower.connection;

  let names = signedHeaderNames ? signedHeaderNames.map((n) => n.toLowerCase()) : Object.keys(lower);
  for (const required of ['host', 'x-amz-date', 'x-amz-content-sha256']) {
    if (!names.includes(required)) names.push(required);
  }
  if (sessionToken && !names.includes('x-amz-security-token')) names.push('x-amz-security-token');
  names = Array.from(new Set(names)).sort();

  const canonicalRequest = createCanonicalRequest({
    method,
    path: parsed.pathname,
    rawQuery: parsed.search.replace(/^\?/, ''),
    headers: lower,
    signedHeaders: names,
    payloadHash,
  });
  const { scope, stringToSign } = createStringToSign({ canonicalRequest, amzDate, region, service });
  const signingKey = getSigningKey({ secretAccessKey, dateStamp, region, service });
  const signature = hmacSha256Hex(signingKey, stringToSign);
  const authorization = `${ALGORITHM} Credential=${accessKeyId}/${scope}, SignedHeaders=${names.join(';')}, Signature=${signature}`;

  const outHeaders = { ...lower, authorization };
  // host is passed explicitly so the wire Host matches the signed host.
  return {
    headers: outHeaders,
    canonicalRequest,
    stringToSign,
    signature,
    scope,
    signedHeaders: names,
    payloadHash,
    amzDate,
  };
}

/**
 * Verify an incoming request's SigV4 Authorization header.
 * `secretLookup(accessKeyId)` returns the secret string (or `{secretAccessKey}`) or null.
 * @returns {{ok:boolean, reason?:string, accessKeyId?:string, region?:string, service?:string}}
 */
function verifyAwsRequest({ method, path, rawQuery = '', headers, body = null, secretLookup, maxClockSkewMs = 15 * 60 * 1000, now = Date.now() }) {
  let auth;
  if (headers) {
    for (const [k, v] of Object.entries(headers)) {
      if (String(k).toLowerCase() === 'authorization') {
        auth = Array.isArray(v) ? v[0] : v;
        break;
      }
    }
  }
  if (!auth || typeof auth !== 'string') return { ok: false, reason: 'missing_authorization' };
  const m = /^AWS4-HMAC-SHA256\s+Credential=([^,\s]+),\s*SignedHeaders=([^,\s]+),\s*Signature=([0-9a-fA-F]+)$/.exec(auth.trim());
  if (!m) return { ok: false, reason: 'malformed_authorization' };
  const credential = m[1];
  const signedHeaders = m[2].split(';').map((s) => s.toLowerCase());
  const providedSignature = m[3].toLowerCase();
  const credParts = credential.split('/');
  if (credParts.length !== 5 || credParts[4] !== 'aws4_request') return { ok: false, reason: 'malformed_credential_scope' };
  const [accessKeyId, dateStamp, region, service] = credParts;

  const secretRaw = secretLookup ? secretLookup(accessKeyId) : null;
  const secretAccessKey = typeof secretRaw === 'string' ? secretRaw : secretRaw && secretRaw.secretAccessKey;
  if (!secretAccessKey) return { ok: false, reason: 'unknown_access_key' };

  const lower = {};
  for (const [k, v] of Object.entries(headers || {})) {
    if (v === undefined || v === null) continue;
    lower[String(k).toLowerCase()] = Array.isArray(v) ? v.join(', ') : String(v);
  }
  const amzDate = lower['x-amz-date'];
  if (!amzDate) return { ok: false, reason: 'missing_x_amz_date' };
  if (amzDate.slice(0, 8) !== dateStamp) return { ok: false, reason: 'date_scope_mismatch' };
  if (maxClockSkewMs > 0 && now > 0) {
    const iso = `${amzDate.slice(0, 4)}-${amzDate.slice(4, 6)}-${amzDate.slice(6, 8)}T${amzDate.slice(9, 11)}:${amzDate.slice(11, 13)}:${amzDate.slice(13, 15)}Z`;
    const ts = Date.parse(iso);
    if (!Number.isFinite(ts)) return { ok: false, reason: 'malformed_x_amz_date' };
    if (Math.abs(now - ts) > maxClockSkewMs) return { ok: false, reason: 'request_time_too_skewed' };
  }

  const bodyBuf = body === null || body === undefined ? Buffer.alloc(0) : Buffer.isBuffer(body) ? body : Buffer.from(body);
  const payloadHash = sha256Hex(bodyBuf);
  const claimedHash = lower['x-amz-content-sha256'];
  if (claimedHash && claimedHash !== 'UNSIGNED-PAYLOAD' && claimedHash !== payloadHash) {
    return { ok: false, reason: 'payload_hash_mismatch' };
  }
  if (!signedHeaders.includes('host') || !signedHeaders.includes('x-amz-date')) {
    return { ok: false, reason: 'required_headers_not_signed' };
  }
  let canonicalRequest;
  try {
    canonicalRequest = createCanonicalRequest({
      method,
      path,
      rawQuery,
      headers: lower,
      signedHeaders,
      payloadHash: claimedHash === 'UNSIGNED-PAYLOAD' ? 'UNSIGNED-PAYLOAD' : payloadHash,
    });
  } catch (err) {
    return { ok: false, reason: `canonicalisation_failed:${err.message}` };
  }
  const { stringToSign } = createStringToSign({ canonicalRequest, amzDate, region, service });
  const signingKey = getSigningKey({ secretAccessKey, dateStamp, region, service });
  const expectedSignature = hmacSha256Hex(signingKey, stringToSign);
  const a = Buffer.from(providedSignature, 'utf8');
  const b = Buffer.from(expectedSignature, 'utf8');
  if (a.length !== b.length || a.length === 0 || !crypto.timingSafeEqual(a, b)) {
    return { ok: false, reason: 'signature_mismatch' };
  }
  return { ok: true, accessKeyId, region, service, signature: expectedSignature };
}

module.exports = {
  ALGORITHM,
  EMPTY_SHA256,
  sha256Hex,
  hmacSha256,
  hmacSha256Hex,
  getSigningKey,
  uriEncode,
  encodeKeyPath,
  canonicalQueryFromRaw,
  canonicalHeadersFrom,
  createCanonicalRequest,
  createStringToSign,
  formatAmzDate,
  signAwsRequest,
  verifyAwsRequest,
};
