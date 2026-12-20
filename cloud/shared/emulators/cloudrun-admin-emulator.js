'use strict';

/**
 * Mock Google Cloud Run Admin API v2 server for testing deployService without
 * GCP credentials or network access.
 *
 * Routes:
 *   POST  /v2/projects/:project/locations/:region/services?serviceId=:id
 *   PATCH /v2/projects/:project/locations/:region/services/:name
 *   GET   /v2/projects/:project/locations/:region/services/:name
 *   GET   /v2/projects/:project/locations/:region/services
 *
 * Captures every request (method, path, query, headers, JSON body) and stores
 * created services; returns a realistic Cloud Run v2 Service resource with a
 * deterministic `uri` and `latestReadyRevision`.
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

function sendJson(res, statusCode, obj) {
  const body = Buffer.from(JSON.stringify(obj), 'utf8');
  res.writeHead(statusCode, { 'Content-Type': 'application/json', 'Content-Length': String(body.length) });
  res.end(body);
}

function createCloudRunAdminEmulator(options = {}) {
  const host = options.host || '127.0.0.1';
  const requiredToken = options.requiredToken || null;
  const projectId = options.projectId || 'rattle-test-project';
  const services = new Map(); // name -> Service resource
  const requests = [];
  const unauthorized = [];
  let revisionCounter = 0;

  const server = http.createServer(async (req, res) => {
    const rawUrl = req.url || '/';
    const qIdx = rawUrl.indexOf('?');
    const path = qIdx === -1 ? rawUrl : rawUrl.slice(0, qIdx);
    const rawQuery = qIdx === -1 ? '' : rawUrl.slice(qIdx + 1);
    const query = new URLSearchParams(rawQuery);
    const body = await readBody(req);
    let json = null;
    if (body.length > 0) {
      try {
        json = JSON.parse(body.toString('utf8'));
      } catch (err) {
        return sendJson(res, 400, { error: { code: 400, message: 'Invalid JSON body' } });
      }
    }
    const record = {
      method: req.method,
      path,
      query: Object.fromEntries(query.entries()),
      headers: { ...req.headers },
      body: json,
      at: new Date().toISOString(),
    };
    if (requiredToken) {
      const auth = req.headers.authorization || '';
      if (auth !== `Bearer ${requiredToken}`) {
        unauthorized.push(record);
        return sendJson(res, 401, { error: { code: 401, message: 'Unauthenticated: missing or invalid bearer token', status: 'UNAUTHENTICATED' } });
      }
    }
    requests.push(record);

    // Create service
    const createMatch = /^\/v2\/projects\/([^/]+)\/locations\/([^/]+)\/services$/.exec(path);
    if (createMatch && req.method === 'POST') {
      const project = decodeURIComponent(createMatch[1]);
      const region = decodeURIComponent(createMatch[2]);
      const serviceId = query.get('serviceId');
      if (!serviceId) return sendJson(res, 400, { error: { code: 400, message: 'serviceId query parameter is required' } });
      const fullName = `projects/${project}/locations/${region}/services/${serviceId}`;
      if (services.has(fullName)) {
        return sendJson(res, 409, { error: { code: 409, message: `Service ${serviceId} already exists`, status: 'ALREADY_EXISTS' } });
      }
      revisionCounter++;
      const revName = `${serviceId}-0000${String(revisionCounter).padStart(2, '0')}-abc`;
      const uri = `https://${serviceId}-${crypto.createHash('sha1').update(fullName).digest('hex').slice(0, 10)}-${region}.a.run.app`;
      const resource = {
        ...json,
        name: fullName,
        uid: crypto.randomUUID(),
        generation: '1',
        labels: json && json.labels ? json.labels : { 'remotion-rattle': 'true' },
        uri,
        latestReadyRevision: `${fullName}/revisions/${revName}`,
        latestCreatedRevision: `${fullName}/revisions/${revName}`,
        trafficStatuses: [{ type: 'TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST', percent: 100 }],
        reconciling: false,
        createTime: new Date().toISOString(),
      };
      services.set(fullName, resource);
      return sendJson(res, 200, { name: `${fullName}/operations/op-${crypto.randomUUID()}`, done: true, response: resource });
    }

    // Get / patch service
    const serviceMatch = /^\/v2\/projects\/([^/]+)\/locations\/([^/]+)\/services\/([^/]+)$/.exec(path);
    if (serviceMatch) {
      const fullName = `projects/${decodeURIComponent(serviceMatch[1])}/locations/${decodeURIComponent(serviceMatch[2])}/services/${decodeURIComponent(serviceMatch[3])}`;
      if (req.method === 'GET') {
        if (!services.has(fullName)) return sendJson(res, 404, { error: { code: 404, message: 'Service not found', status: 'NOT_FOUND' } });
        return sendJson(res, 200, services.get(fullName));
      }
      if (req.method === 'PATCH' || req.method === 'PUT') {
        const existing = services.get(fullName) || { name: fullName };
        revisionCounter++;
        const serviceId = fullName.split('/').pop();
        const revName = `${serviceId}-0000${String(revisionCounter).padStart(2, '0')}-def`;
        const updated = {
          ...existing,
          ...json,
          name: fullName,
          uri: existing.uri || `https://${serviceId}-${crypto.createHash('sha1').update(fullName).digest('hex').slice(0, 10)}.a.run.app`,
          generation: String(Number(existing.generation || '1') + 1),
          latestReadyRevision: `${fullName}/revisions/${revName}`,
          latestCreatedRevision: `${fullName}/revisions/${revName}`,
          reconciling: false,
        };
        services.set(fullName, updated);
        return sendJson(res, 200, { name: `${fullName}/operations/op-${crypto.randomUUID()}`, done: true, response: updated });
      }
      if (req.method === 'DELETE') {
        services.delete(fullName);
        return sendJson(res, 200, { name: `${fullName}/operations/op-${crypto.randomUUID()}`, done: true });
      }
    }

    // List services
    const listMatch = /^\/v2\/projects\/([^/]+)\/locations\/([^/]+)\/services$/.exec(path);
    if (listMatch && req.method === 'GET') {
      const prefix = `projects/${decodeURIComponent(listMatch[1])}/locations/${decodeURIComponent(listMatch[2])}/services/`;
      const items = Array.from(services.entries())
        .filter(([name]) => name.startsWith(prefix))
        .map(([, svc]) => svc);
      return sendJson(res, 200, { services: items });
    }

    return sendJson(res, 404, { error: { code: 404, message: `Unsupported Cloud Run Admin API route: ${req.method} ${path}` } });
  });

  return new Promise((resolve, reject) => {
    server.on('error', reject);
    server.listen(options.port || 0, host, () => {
      const addr = server.address();
      const url = `http://${host}:${addr.port}`;
      resolve({
        url,
        endpoint: url,
        projectId,
        server,
        services,
        requests,
        unauthorized,
        requiredToken,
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

module.exports = { createCloudRunAdminEmulator };
