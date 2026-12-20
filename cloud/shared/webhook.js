'use strict';

/**
 * Remotion-compatible HMAC-SHA256 webhooks.
 *
 * Canonical signing format (documented in both package READMEs):
 *   body       = UTF-8 bytes of JSON.stringify(event)
 *                event = { type: 'success' | 'error', payload: { ... } }
 *   signature  = lowercase hex of HMAC-SHA256(key = secret, message = body)
 *   header     = `x-remotion-signature: <signature>`
 *
 * Verification uses crypto.timingSafeEqual on equal-length buffers and is
 * case-insensitive on the hex signature. URL query strings are never included
 * in the signed body.
 */

const crypto = require('node:crypto');
const { httpRequest, sleep } = require('./http.js');

const SIGNATURE_HEADER = 'x-remotion-signature';

function toBodyBuffer(payloadOrBody) {
  if (Buffer.isBuffer(payloadOrBody)) return payloadOrBody;
  if (typeof payloadOrBody === 'string') return Buffer.from(payloadOrBody, 'utf8');
  if (payloadOrBody === undefined || payloadOrBody === null) return Buffer.from('', 'utf8');
  return Buffer.from(JSON.stringify(payloadOrBody), 'utf8');
}

function createWebhookSignature(payloadOrBody, secret) {
  if (typeof secret !== 'string' || secret.length === 0) {
    throw new Error('Webhook secret must be a non-empty string');
  }
  const body = toBodyBuffer(payloadOrBody);
  return crypto.createHmac('sha256', secret).update(body).digest('hex');
}

/**
 * Sign a webhook event payload.
 * @param {{payload: object|string|Buffer, secret: string}} opts
 * @returns {{header: string, signature: string, headers: object, body: string}}
 */
function signWebhook({ payload, secret }) {
  const body = toBodyBuffer(payload);
  const signature = createWebhookSignature(body, secret);
  return {
    header: SIGNATURE_HEADER,
    signature,
    headers: { [SIGNATURE_HEADER]: signature },
    body: body.toString('utf8'),
  };
}

function findSignatureHeader(headers) {
  if (!headers) return undefined;
  for (const [k, v] of Object.entries(headers)) {
    if (String(k).toLowerCase() === SIGNATURE_HEADER) return Array.isArray(v) ? v[0] : v;
  }
  return undefined;
}

/**
 * Verify a webhook signature in constant time.
 * Accepts either `{ body, signature, secret }` or `{ body, headers, secret }`
 * or `{ payload, signature, secret }`.
 * @returns {boolean}
 */
function verifyWebhook({ body, payload, signature, headers, secret } = {}) {
  if (typeof secret !== 'string' || secret.length === 0) return false;
  let sig = signature;
  if (sig === undefined || sig === null) sig = findSignatureHeader(headers);
  if (typeof sig !== 'string' || sig.length === 0) return false;
  let expected;
  try {
    expected = createWebhookSignature(body !== undefined ? body : payload, secret);
  } catch (err) {
    return false;
  }
  const a = Buffer.from(sig.trim().toLowerCase(), 'utf8');
  const b = Buffer.from(expected, 'utf8');
  if (a.length !== b.length || a.length === 0) return false;
  try {
    return crypto.timingSafeEqual(a, b);
  } catch (err) {
    return false;
  }
}

/**
 * Deliver a webhook event over HTTP POST with retries.
 * Never throws: returns delivery status so callers can persist it in progress.
 *
 * @param {object} opts
 * @param {string} opts.url
 * @param {string|null} [opts.secret]
 * @param {{type:'success'|'error', payload:object}} opts.event
 * @param {number} [opts.timeoutMs=5000]
 * @param {number} [opts.maxAttempts=3]
 * @param {number} [opts.backoffMs=100]
 * @returns {Promise<{delivered:boolean, statusCode:number|null, attempts:number, error:string|null, signature:string|null}>}
 */
async function sendWebhook({ url, secret, event, timeoutMs = 5000, maxAttempts = 3, backoffMs = 100 } = {}) {
  if (!url || typeof url !== 'string') throw new Error('sendWebhook: url is required');
  const body = Buffer.from(JSON.stringify(event), 'utf8');
  const headers = {
    'Content-Type': 'application/json',
    'Content-Length': String(body.length),
    'User-Agent': 'remotion-rattle-webhook/1.0',
  };
  let signature = null;
  if (secret) {
    signature = createWebhookSignature(body, secret);
    headers[SIGNATURE_HEADER] = signature;
  }
  let attempts = 0;
  let lastStatus = null;
  let lastError = null;
  let delivered = false;
  for (let i = 1; i <= maxAttempts; i++) {
    attempts = i;
    lastStatus = null;
    lastError = null;
    try {
      const res = await httpRequest({ method: 'POST', url, headers, body, timeoutMs });
      lastStatus = res.statusCode;
      if (res.statusCode >= 200 && res.statusCode < 300) {
        delivered = true;
        break;
      }
      lastError = `HTTP ${res.statusCode}: ${res.body.toString('utf8').slice(0, 200)}`;
    } catch (err) {
      lastError = err && err.message ? err.message : String(err);
    }
    if (i < maxAttempts) await sleep(backoffMs * i);
  }
  return {
    delivered,
    statusCode: lastStatus,
    attempts,
    error: delivered ? null : lastError,
    signature,
  };
}

module.exports = {
  SIGNATURE_HEADER,
  createWebhookSignature,
  signWebhook,
  verifyWebhook,
  sendWebhook,
  findSignatureHeader,
};
