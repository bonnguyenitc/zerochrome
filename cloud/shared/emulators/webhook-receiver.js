'use strict';

/**
 * Local webhook receiver server for emulator tests.
 *
 * Records every POST as { rawBody (exact bytes), json, headers, at, path } so
 * tests can verify HMAC signatures on the original body, tamper with the body
 * by one byte and confirm verification fails, and assert that cancelled/error
 * renders never emit a `success` event.
 */

const http = require('node:http');

function createWebhookReceiver(options = {}) {
  const host = options.host || '127.0.0.1';
  const events = [];
  const waiters = [];
  const requestLog = [];
  let responseStatus = options.responseStatus || 200;
  let failFirstN = options.failFirstN || 0;
  let failuresRemaining = failFirstN;

  function notify() {
    const remaining = [];
    for (const w of waiters) {
      let ok = false;
      try {
        ok = !!w.predicate();
      } catch (err) {
        ok = false;
      }
      if (ok) {
        clearTimeout(w.timer);
        w.resolve();
      } else {
        remaining.push(w);
      }
    }
    waiters.length = 0;
    waiters.push(...remaining);
  }

  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      const rawBody = Buffer.concat(chunks);
      const rawUrl = req.url || '/';
      let json = null;
      try {
        json = JSON.parse(rawBody.toString('utf8'));
      } catch (err) {
        json = null;
      }
      const record = {
        method: req.method,
        path: rawUrl,
        headers: { ...req.headers },
        rawBody,
        bodyText: rawBody.toString('utf8'),
        json,
        at: new Date().toISOString(),
      };
      requestLog.push(record);
      let status = responseStatus;
      if (failuresRemaining > 0) {
        failuresRemaining--;
        status = 500;
      }
      if (req.method === 'POST') {
        events.push(record);
        notify();
      }
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: status < 400 }));
    });
  });

  return new Promise((resolve, reject) => {
    server.on('error', reject);
    server.listen(options.port || 0, host, () => {
      const addr = server.address();
      const baseUrl = `http://${host}:${addr.port}`;
      resolve({
        url: `${baseUrl}${options.path || '/webhook'}`,
        baseUrl,
        server,
        events,
        requestLog,
        setResponseStatus(status) {
          responseStatus = status;
        },
        waitForEvent(predicate = () => true, { timeoutMs = 15000, label = 'webhook event', fromIndex = 0 } = {}) {
          const check = () => {
            for (let i = fromIndex; i < events.length; i++) {
              if (predicate(events[i])) return events[i];
            }
            return null;
          };
          const existing = check();
          if (existing) return Promise.resolve(existing);
          return new Promise((res2, rej2) => {
            const waiter = {
              predicate: () => !!check(),
              resolve: () => res2(check()),
              timer: setTimeout(() => {
                const idx = waiters.indexOf(waiter);
                if (idx >= 0) waiters.splice(idx, 1);
                rej2(new Error(`Timed out waiting for ${label} after ${timeoutMs}ms (events=${events.length})`));
              }, timeoutMs),
            };
            if (typeof waiter.timer.unref === 'function') waiter.timer.unref();
            waiters.push(waiter);
          });
        },
        async close() {
          await new Promise((res2) => {
            server.close(() => res2());
            if (typeof server.closeAllConnections === 'function') server.closeAllConnections();
          });
        },
      });
    });
  });
}

module.exports = { createWebhookReceiver };
