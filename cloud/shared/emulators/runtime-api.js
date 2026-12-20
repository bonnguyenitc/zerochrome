'use strict';

/**
 * Mock AWS Lambda Runtime API server used to test the custom
 * provided.al2023 runtime loop (`cloud/lambda/runtime/runtime.mjs` +
 * `bootstrap`) against the real AWS Runtime API HTTP contract:
 *
 *   GET  /2018-06-01/runtime/invocation/next
 *          -> long-polls until an event is queued, returns JSON event body and
 *             response headers:
 *               Lambda-Runtime-Aws-Request-Id
 *               Lambda-Runtime-Deadline-Ms
 *               Lambda-Runtime-Invoked-Function-Arn
 *               Lambda-Runtime-Trace-Id
 *   POST /2018-06-01/runtime/invocation/<requestId>/response  -> 202 {}
 *   POST /2018-06-01/runtime/invocation/<requestId>/error     -> 202 {}
 *
 * Records every poll (GET /next + headers), response and error so tests can
 * assert exact request IDs, header requirements and error report contents.
 */

const http = require('node:http');
const crypto = require('node:crypto');

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(Buffer.concat(chunks)));
    req.on('error', reject);
  });
}

function createRuntimeApiEmulator(options = {}) {
  const host = options.host || '127.0.0.1';
  const functionArn = options.functionArn || 'arn:aws:lambda:us-east-1:123456789012:function:remotion-render-test';
  const queue = [];
  const pendingPolls = []; // {res, timer}
  const queued = []; // events enqueued (for assertions)
  const polls = []; // GET /next request records
  const responses = new Map(); // requestId -> { requestId, body, json, headers, at }
  const errors = new Map(); // requestId -> { requestId, body, json, headers, at }
  const waiters = [];

  function notifyWaiters() {
    const remaining = [];
    for (const w of waiters) {
      let done = false;
      try {
        done = !!w.predicate();
      } catch (err) {
        done = false;
      }
      if (done) {
        clearTimeout(w.timer);
        w.resolve();
      } else {
        remaining.push(w);
      }
    }
    waiters.length = 0;
    waiters.push(...remaining);
  }

  function serveNext(pending) {
    if (queue.length === 0) return false;
    const item = queue.shift();
    const headers = {
      'Content-Type': 'application/json',
      'Lambda-Runtime-Aws-Request-Id': item.requestId,
      'Lambda-Runtime-Deadline-Ms': String(item.deadlineMs),
      'Lambda-Runtime-Invoked-Function-Arn': item.functionArn,
      'Lambda-Runtime-Trace-Id': `Root=1-${item.traceId}`,
    };
    const body = Buffer.from(JSON.stringify(item.event), 'utf8');
    pending.res.writeHead(200, { ...headers, 'Content-Length': String(body.length) });
    pending.res.end(body);
    item.delivered = true;
    item.deliveredAt = new Date().toISOString();
    notifyWaiters();
    return true;
  }

  function enqueue(event, opts = {}) {
    const requestId = opts.requestId || `req-${crypto.randomUUID()}`;
    const item = {
      requestId,
      event,
      deadlineMs: opts.deadlineMs || Date.now() + (opts.timeoutMs || 30000),
      functionArn: opts.functionArn || functionArn,
      traceId: crypto.randomBytes(8).toString('hex'),
      enqueuedAt: new Date().toISOString(),
      delivered: false,
    };
    queued.push(item);
    queue.push(item);
    // Satisfy a pending long-poll immediately if one is waiting.
    if (pendingPolls.length > 0) {
      const pending = pendingPolls.shift();
      clearTimeout(pending.timer);
      serveNext(pending);
    }
    notifyWaiters();
    return requestId;
  }

  async function listener(req, res) {
    const rawUrl = req.url || '/';
    const qIdx = rawUrl.indexOf('?');
    const path = qIdx === -1 ? rawUrl : rawUrl.slice(0, qIdx);

    if (path === '/2018-06-01/runtime/invocation/next' && req.method === 'GET') {
      const record = {
        method: 'GET',
        path,
        headers: { ...req.headers },
        at: new Date().toISOString(),
      };
      polls.push(record);
      notifyWaiters();
      const pending = { res, poll: record, timer: null };
      if (serveNext(pending)) return;
      pending.timer = setTimeout(() => {
        const idx = pendingPolls.indexOf(pending);
        if (idx >= 0) pendingPolls.splice(idx, 1);
        record.timedOut = true;
        try {
          res.writeHead(204, { 'Content-Length': '0' });
          res.end();
        } catch (err) {
          // client went away
        }
      }, options.longPollTimeoutMs || 250);
      if (typeof pending.timer.unref === 'function') pending.timer.unref();
      pendingPolls.push(pending);
      req.on('close', () => {
        const idx = pendingPolls.indexOf(pending);
        if (idx >= 0) pendingPolls.splice(idx, 1);
        if (pending.timer) clearTimeout(pending.timer);
      });
      return;
    }

    const respMatch = /^\/2018-06-01\/runtime\/invocation\/([^/]+)\/(response|error)$/.exec(path);
    if (respMatch && req.method === 'POST') {
      const requestId = decodeURIComponent(respMatch[1]);
      const kind = respMatch[2];
      const body = await readBody(req);
      let json = null;
      try {
        json = JSON.parse(body.toString('utf8'));
      } catch (err) {
        json = null;
      }
      const entry = {
        requestId,
        kind,
        body: body.toString('utf8'),
        json,
        headers: { ...req.headers },
        at: new Date().toISOString(),
      };
      if (kind === 'response') responses.set(requestId, entry);
      else errors.set(requestId, entry);
      notifyWaiters();
      res.writeHead(202, { 'Content-Type': 'application/json', 'Content-Length': '2' });
      res.end('{}');
      return;
    }

    const initErrMatch = /^\/2018-06-01\/runtime\/(init|spawn)\/error$/.exec(path);
    if (initErrMatch && req.method === 'POST') {
      await readBody(req);
      res.writeHead(202, { 'Content-Type': 'application/json', 'Content-Length': '2' });
      res.end('{}');
      return;
    }

    res.writeHead(404, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ error: `Unknown runtime API path: ${req.method} ${path}` }));
  }

  const server = http.createServer((req, res) => {
    listener(req, res).catch((err) => {
      try {
        res.writeHead(500, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: String(err && err.message ? err.message : err) }));
      } catch (e) {
        // ignore
      }
    });
  });

  return new Promise((resolve, reject) => {
    server.on('error', reject);
    server.listen(options.port || 0, host, () => {
      const addr = server.address();
      const runtimeApi = {
        url: `http://${host}:${addr.port}`,
        hostPort: `${host}:${addr.port}`,
        server,
        queued,
        polls,
        responses,
        errors,
        enqueue,
        waitFor(predicate, { timeoutMs = 15000, label = 'condition' } = {}) {
          if (predicate()) return Promise.resolve();
          return new Promise((res2, rej2) => {
            const waiter = {
              predicate,
              resolve: res2,
              timer: setTimeout(() => {
                const idx = waiters.indexOf(waiter);
                if (idx >= 0) waiters.splice(idx, 1);
                rej2(new Error(`Timed out waiting for ${label} after ${timeoutMs}ms (polls=${polls.length}, responses=${responses.size}, errors=${errors.size}, queued=${queued.length})`));
              }, timeoutMs),
            };
            if (typeof waiter.timer.unref === 'function') waiter.timer.unref();
            waiters.push(waiter);
          });
        },
        async close() {
          for (const p of pendingPolls.splice(0)) {
            if (p.timer) clearTimeout(p.timer);
            try {
              p.res.writeHead(204, { 'Content-Length': '0' });
              p.res.end();
            } catch (err) {
              // ignore
            }
          }
          await new Promise((res2) => {
            server.close(() => res2());
            if (typeof server.closeAllConnections === 'function') server.closeAllConnections();
          });
        },
      };
      resolve(runtimeApi);
    });
  });
}

module.exports = { createRuntimeApiEmulator };
