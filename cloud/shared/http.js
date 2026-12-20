'use strict';

/**
 * Minimal zero-dependency HTTP client (Node >= 18 compatible, no reliance on
 * global fetch) used by the AWS SigV4 REST transport, GCS JSON client, worker
 * scene fetcher, webhook sender, Cloud Run service client and local emulators.
 *
 * Uses `agent: false` so each request gets a fresh socket that is closed after
 * the response. This keeps local emulator tests deterministic: closing a mock
 * server never hangs on lingering keep-alive sockets.
 */

const http = require('node:http');
const https = require('node:https');
const { URL } = require('node:url');

function normalizeHeaders(headers) {
  const out = {};
  if (!headers) return out;
  for (const [k, v] of Object.entries(headers)) {
    if (v === undefined || v === null) continue;
    out[String(k)] = Array.isArray(v) ? v.map(String).join(', ') : String(v);
  }
  return out;
}

function findHeader(headers, name) {
  if (!headers) return undefined;
  const lower = String(name).toLowerCase();
  for (const [k, v] of Object.entries(headers)) {
    if (String(k).toLowerCase() === lower) return v;
  }
  return undefined;
}

/**
 * Perform an HTTP(S) request.
 * @returns {Promise<{statusCode:number, headers:Object, body:Buffer}>}
 */
function httpRequest({ method = 'GET', url, headers = {}, body = null, timeoutMs = 30000, signal = null }) {
  return new Promise((resolve, reject) => {
    let parsed;
    try {
      parsed = new URL(url);
    } catch (err) {
      reject(new Error(`Invalid URL passed to httpRequest: ${url}`));
      return;
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      reject(new Error(`Unsupported protocol ${parsed.protocol} in ${url}`));
      return;
    }
    const lib = parsed.protocol === 'https:' ? https : http;
    let bodyBuf = null;
    if (body !== null && body !== undefined) {
      bodyBuf = Buffer.isBuffer(body) ? body : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body), 'utf8');
    }
    const reqHeaders = normalizeHeaders(headers);
    const hasContentLength = Object.keys(reqHeaders).some((k) => k.toLowerCase() === 'content-length');
    if (bodyBuf && !hasContentLength) reqHeaders['Content-Length'] = String(bodyBuf.length);

    let settled = false;
    const finish = (fn, value) => {
      if (settled) return;
      settled = true;
      fn(value);
    };

    let req;
    try {
      req = lib.request(
        {
          protocol: parsed.protocol,
          hostname: parsed.hostname,
          port: parsed.port || (parsed.protocol === 'https:' ? 443 : 80),
          path: parsed.pathname + parsed.search,
          method,
          headers: reqHeaders,
          agent: false,
        },
        (res) => {
          const chunks = [];
          res.on('data', (c) => chunks.push(c));
          res.on('error', (err) => finish(reject, err));
          res.on('end', () => {
            finish(resolve, {
              statusCode: res.statusCode || 0,
              headers: res.headers,
              body: Buffer.concat(chunks),
            });
          });
        }
      );
    } catch (err) {
      reject(err);
      return;
    }

    req.on('error', (err) => finish(reject, err));
    if (timeoutMs && timeoutMs > 0) {
      req.setTimeout(timeoutMs, () => {
        const err = new Error(`HTTP request timed out after ${timeoutMs}ms: ${method} ${parsed.href}`);
        err.code = 'ETIMEDOUT';
        req.destroy(err);
        finish(reject, err);
      });
    }
    if (signal) {
      if (signal.aborted) {
        const err = new Error('Request aborted');
        err.code = 'ABORTED';
        req.destroy(err);
        finish(reject, err);
        return;
      }
      const onAbort = () => {
        const err = new Error('Request aborted');
        err.code = 'ABORTED';
        req.destroy(err);
        finish(reject, err);
      };
      signal.addEventListener('abort', onAbort, { once: true });
      req.on('close', () => signal.removeEventListener('abort', onAbort));
    }
    if (bodyBuf) req.write(bodyBuf);
    req.end();
  });
}

function parseJsonBody(body) {
  if (!body || body.length === 0) return null;
  const text = Buffer.isBuffer(body) ? body.toString('utf8') : String(body);
  if (!text.trim()) return null;
  try {
    return JSON.parse(text);
  } catch (err) {
    const e = new Error(`Expected JSON response body but could not parse: ${text.slice(0, 200)}`);
    e.cause = err;
    throw e;
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

module.exports = {
  httpRequest,
  normalizeHeaders,
  findHeader,
  parseJsonBody,
  sleep,
};
