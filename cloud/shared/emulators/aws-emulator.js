'use strict';

/**
 * Local AWS mock emulator (single HTTP server on 127.0.0.1:<ephemeral>)
 * emulating the subset of AWS REST APIs used by @remotion-rattle/lambda:
 *
 *   - S3       path-style PUT/GET/HEAD/DELETE + ListObjectsV2 (XML)
 *              Anonymous GET/HEAD is allowed only under `sites/` to mimic a
 *              public Remotion site bucket / CloudFront serveUrl.
 *   - Lambda   CreateFunction, UpdateFunctionCode, UpdateFunctionConfiguration,
 *              GetFunctionConfiguration, Invoke (Event + RequestResponse)
 *   - DynamoDB PutItem / GetItem / DeleteItem / UpdateItem (X-Amz-Target JSON)
 *
 * Every API request MUST carry a valid SigV4 Authorization header; signatures
 * are verified from the raw received bytes using shared/sigv4.js and invalid
 * requests get 403 just like AWS. Invocations are executed in-process through
 * an injected invoker (see cloud/lambda/src/emulator.js which wires the REAL
 * runtime/handler.js) with a bounded concurrency queue (honours
 * `payload.maxLambdaConcurrency`, letting tests serialize chunk execution for
 * deterministic cancellation tests).
 */

const http = require('node:http');
const crypto = require('node:crypto');
const { verifyAwsRequest } = require('../sigv4.js');

const XML_HEADERS = { 'Content-Type': 'application/xml', 'Content-Length': null };

function xmlEscape(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&apos;');
}

function md5Hex(buf) {
  return crypto.createHash('md5').update(buf).digest('hex');
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(Buffer.concat(chunks)));
    req.on('error', reject);
  });
}

function send(res, statusCode, headers, body) {
  const h = { ...headers };
  let payload = body;
  if (payload === undefined || payload === null) payload = Buffer.alloc(0);
  if (!Buffer.isBuffer(payload)) payload = Buffer.from(typeof payload === 'string' ? payload : JSON.stringify(payload), 'utf8');
  const hasLen = Object.keys(h).some((k) => k.toLowerCase() === 'content-length');
  if (!hasLen) h['Content-Length'] = String(payload.length);
  res.writeHead(statusCode, h);
  if (payload.length > 0) res.write(payload);
  res.end();
}

function sendXml(res, statusCode, xml) {
  send(res, statusCode, { 'Content-Type': 'application/xml' }, xml);
}

function sendJson(res, statusCode, obj, extraHeaders = {}) {
  send(res, statusCode, { 'Content-Type': 'application/json', ...extraHeaders }, JSON.stringify(obj));
}

function createAwsEmulator(options = {}) {
  const region = options.region || 'us-east-1';
  const credentials = options.credentials || { accessKeyId: 'test-access-key', secretAccessKey: 'test-secret-key' };
  const accessKeyMap = { [credentials.accessKeyId]: credentials.secretAccessKey };
  if (options.accessKeys) Object.assign(accessKeyMap, options.accessKeys);
  const accountId = options.accountId || '123456789012';
  const defaultLambdaConcurrency = options.defaultLambdaConcurrency || 8;
  const allowAnonymousSiteGet = options.allowAnonymousSiteGet !== false;
  const host = options.host || '127.0.0.1';

  const s3 = new Map(); // `${bucket}/${key}` -> {body, contentType, etag, lastModified}
  const s3Buckets = new Set();
  const functions = new Map(); // name -> { config, zip }
  const invocations = []; // invocation log
  const requests = []; // all authenticated requests (raw)
  const unauthorizedRequests = [];
  const anonymousRequests = [];
  const dynamo = new Map(); // table -> [item]
  let defaultInvoker = null;
  const invokers = new Map();

  // ---- concurrency pool (shared for Lambda invocations) ----
  const queue = [];
  let running = 0;
  const idleWaiters = [];
  function checkIdle() {
    if (running === 0 && queue.length === 0) {
      while (idleWaiters.length) idleWaiters.shift()();
    }
  }
  function pump() {
    while (queue.length > 0 && running < queue[0].concurrency) {
      const item = queue.shift();
      running++;
      Promise.resolve()
        .then(() => item.task())
        .then(
          (value) => {
            item.resolve(value);
          },
          (err) => {
            item.reject(err);
          }
        )
        .finally(() => {
          running--;
          pump();
          checkIdle();
        });
    }
  }
  function schedule(task, concurrency) {
    return new Promise((resolve, reject) => {
      queue.push({ task, concurrency: Math.max(1, concurrency || defaultLambdaConcurrency), resolve, reject });
      pump();
    });
  }

  function nextRevisionId() {
    return crypto.randomUUID();
  }

  function makeFunctionConfig(name, fields, zipSize, codeSha256, existing) {
    return {
      FunctionName: name,
      FunctionArn: `arn:aws:lambda:${region}:${accountId}:function:${name}`,
      Runtime: fields.Runtime,
      Role: fields.Role,
      Handler: fields.Handler,
      CodeSize: zipSize,
      CodeSha256: codeSha256,
      Description: fields.Description || '',
      Timeout: fields.Timeout,
      MemorySize: fields.MemorySize,
      Architectures: fields.Architectures || ['x86_64'],
      Environment: fields.Environment || { Variables: {} },
      ...(fields.VpcConfig ? { VpcConfig: fields.VpcConfig } : {}),
      State: 'Active',
      LastUpdateStatus: 'Successful',
      PackageType: 'Zip',
      RevisionId: nextRevisionId(),
      LastModified: new Date().toISOString(),
      Version: '$LATEST',
      ...(existing ? { __existing: true } : {}),
    };
  }

  function publicConfig(config) {
    const copy = { ...config };
    delete copy.__existing;
    return copy;
  }

  function recordRequest(req, rawPath, rawQuery, body, auth) {
    let bodyJson = null;
    const ct = String(req.headers['content-type'] || '');
    if (ct.includes('json') && body.length > 0 && body.length < 8 * 1024 * 1024) {
      try {
        bodyJson = JSON.parse(body.toString('utf8'));
      } catch (err) {
        bodyJson = null;
      }
    }
    const entry = {
      service: auth.service,
      region: auth.region,
      accessKeyId: auth.accessKeyId,
      method: req.method,
      path: rawPath,
      rawQuery,
      headers: { ...req.headers },
      body: Buffer.from(body),
      bodyJson,
      bodySize: body.length,
      auth,
      at: new Date().toISOString(),
    };
    requests.push(entry);
    return entry;
  }

  async function handleS3(req, res, rawPath, rawQuery, body, bucket, key, parsedQuery, anonymous) {
    const fullKey = key ? `${bucket}/${key}` : bucket;
    if (req.method === 'PUT' && !key) {
      s3Buckets.add(bucket);
      return send(res, 200, {}, '');
    }
    if (req.method === 'PUT') {
      if (String(req.headers['if-none-match'] || '') === '*' && s3.has(fullKey)) {
        return sendXml(res, 412, `<?xml version="1.0" encoding="UTF-8"?><Error><Code>PreconditionFailed</Code><Message>At least one of the pre-conditions you specified did not hold</Message><Condition>If-None-Match</Condition></Error>`);
      }
      const entry = {
        body: Buffer.from(body),
        contentType: req.headers['content-type'] || 'application/octet-stream',
        etag: `"${md5Hex(body)}"`,
        lastModified: new Date().toISOString(),
      };
      s3.set(fullKey, entry);
      s3Buckets.add(bucket);
      return send(res, 200, { ETag: entry.etag, 'Content-Type': 'text/plain' }, '');
    }
    if (req.method === 'GET' || req.method === 'HEAD') {
      const listType = parsedQuery.get('list-type');
      if (req.method === 'GET' && (listType === '2' || !key)) {
        const prefix = parsedQuery.get('prefix') || '';
        const items = [];
        for (const [k, v] of s3.entries()) {
          if (!k.startsWith(`${bucket}/`)) continue;
          const objKey = k.slice(bucket.length + 1);
          if (prefix && !objKey.startsWith(prefix)) continue;
          items.push({ key: objKey, size: v.body.length, etag: v.etag, lastModified: v.lastModified });
        }
        items.sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
        const contents = items
          .map((it) => `<Contents><Key>${xmlEscape(it.key)}</Key><LastModified>${it.lastModified}</LastModified><ETag>${xmlEscape(it.etag)}</ETag><Size>${it.size}</Size><StorageClass>STANDARD</StorageClass></Contents>`)
          .join('');
        const xml = `<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>${xmlEscape(bucket)}</Name><Prefix>${xmlEscape(prefix)}</Prefix><KeyCount>${items.length}</KeyCount><MaxKeys>1000</MaxKeys><IsTruncated>false</IsTruncated>${contents}</ListBucketResult>`;
        return sendXml(res, 200, xml);
      }
      const entry = s3.get(fullKey);
      if (!entry) {
        return sendXml(res, 404, `<?xml version="1.0" encoding="UTF-8"?><Error><Code>NoSuchKey</Code><Message>The specified key does not exist.</Message><Key>${xmlEscape(key || '')}</Key></Error>`);
      }
      if (req.method === 'HEAD') {
        res.writeHead(200, {
          'Content-Type': entry.contentType,
          'Content-Length': String(entry.body.length),
          ETag: entry.etag,
          'Last-Modified': new Date(entry.lastModified).toUTCString(),
        });
        return res.end();
      }
      return send(res, 200, { 'Content-Type': entry.contentType, ETag: entry.etag, 'Last-Modified': new Date(entry.lastModified).toUTCString() }, entry.body);
    }
    if (req.method === 'DELETE') {
      s3.delete(fullKey);
      return send(res, 204, {}, '');
    }
    return sendXml(res, 405, `<?xml version="1.0" encoding="UTF-8"?><Error><Code>MethodNotAllowed</Code></Error>`);
  }

  async function handleLambda(req, res, rawPath, body) {
    let json = null;
    const text = body.toString('utf8');
    if (text.trim().length > 0) {
      try {
        json = JSON.parse(text);
      } catch (err) {
        return sendJson(res, 400, { __type: 'InvalidRequestContentException', message: 'Could not parse request body into json' });
      }
    }
    const fnBase = `arn:aws:lambda:${region}:${accountId}:function`;

    if (rawPath === '/2015-03-31/functions' && req.method === 'POST') {
      if (!json || !json.FunctionName) return sendJson(res, 400, { __type: 'InvalidParameterValueException', message: 'FunctionName is required' });
      if (functions.has(json.FunctionName)) {
        return sendJson(res, 409, { __type: 'ResourceConflictException', message: `Function already exist: ${json.FunctionName}` });
      }
      for (const required of ['Runtime', 'Role', 'Handler', 'Code']) {
        if (!json[required]) return sendJson(res, 400, { __type: 'InvalidParameterValueException', message: `${required} is required` });
      }
      const zipB64 = json.Code && json.Code.ZipFile;
      if (!zipB64) return sendJson(res, 400, { __type: 'InvalidParameterValueException', message: 'Code.ZipFile is required' });
      const zip = Buffer.from(zipB64, 'base64');
      const codeSha256 = crypto.createHash('sha256').update(zip).digest('base64');
      const config = makeFunctionConfig(json.FunctionName, json, zip.length, codeSha256, false);
      functions.set(json.FunctionName, { config, zip });
      return sendJson(res, 201, publicConfig(config));
    }

    const m = /^\/2015-03-31\/functions\/([^/]+)(?:\/(code|configuration|invocations))?$/.exec(rawPath);
    if (!m) return sendJson(res, 404, { __type: 'ResourceNotFoundException', message: `Unknown lambda path ${rawPath}` });
    const functionName = decodeURIComponent(m[1]);
    const sub = m[2] || '';
    const fn = functions.get(functionName);

    if (sub === 'code' && req.method === 'PUT') {
      if (!fn) return sendJson(res, 404, { __type: 'ResourceNotFoundException', message: `Function not found: ${fnBase}:${functionName}` });
      const zipB64 = json && json.ZipFile;
      if (!zipB64) return sendJson(res, 400, { __type: 'InvalidParameterValueException', message: 'ZipFile is required' });
      const zip = Buffer.from(zipB64, 'base64');
      const codeSha256 = crypto.createHash('sha256').update(zip).digest('base64');
      fn.zip = zip;
      fn.config.CodeSize = zip.length;
      fn.config.CodeSha256 = codeSha256;
      fn.config.RevisionId = nextRevisionId();
      fn.config.LastModified = new Date().toISOString();
      return sendJson(res, 200, publicConfig(fn.config));
    }

    if (sub === 'configuration' && req.method === 'GET') {
      if (!fn) return sendJson(res, 404, { __type: 'ResourceNotFoundException', message: `Function not found: ${fnBase}:${functionName}` });
      return sendJson(res, 200, publicConfig(fn.config));
    }

    if (sub === 'configuration' && req.method === 'PUT') {
      if (!fn) return sendJson(res, 404, { __type: 'ResourceNotFoundException', message: `Function not found: ${fnBase}:${functionName}` });
      for (const field of ['Runtime', 'Role', 'Handler', 'Description', 'Timeout', 'MemorySize', 'Environment', 'VpcConfig']) {
        if (json && json[field] !== undefined) fn.config[field] = json[field];
      }
      fn.config.RevisionId = nextRevisionId();
      fn.config.LastModified = new Date().toISOString();
      return sendJson(res, 200, publicConfig(fn.config));
    }

    if (sub === 'invocations' && req.method === 'POST') {
      if (!fn) return sendJson(res, 404, { __type: 'ResourceNotFoundException', message: `Function not found: ${fnBase}:${functionName}` });
      const invocationType = String(req.headers['x-amz-invocation-type'] || 'RequestResponse');
      const payload = json === null ? null : json;
      const invoker = invokers.get(functionName) || defaultInvoker;
      const concurrencyHint = payload && Number.isInteger(payload.maxLambdaConcurrency) ? payload.maxLambdaConcurrency : defaultLambdaConcurrency;
      const invocation = {
        functionName,
        payload,
        invocationType,
        concurrencyHint,
        status: 'queued',
        startedAt: null,
        finishedAt: null,
        error: null,
        result: null,
        at: new Date().toISOString(),
      };
      invocations.push(invocation);
      const runTask = async () => {
        invocation.status = 'running';
        invocation.startedAt = new Date().toISOString();
        try {
          if (!invoker) throw new Error(`No invoker registered for function ${functionName}`);
          const result = await invoker(functionName, payload, { awsRequestId: crypto.randomUUID(), functionName, invokedFunctionArn: fn.config.FunctionArn });
          invocation.status = 'success';
          invocation.result = result === undefined ? null : result;
          invocation.finishedAt = new Date().toISOString();
          return invocation.result;
        } catch (err) {
          invocation.status = 'error';
          invocation.error = String(err && err.message ? err.message : err);
          invocation.finishedAt = new Date().toISOString();
          throw err;
        }
      };
      const concurrency = invocationType === 'Event' ? concurrencyHint : Math.max(1, concurrencyHint);
      if (invocationType === 'Event') {
        schedule(runTask, concurrency).catch(() => {});
        return sendJson(res, 202, { StatusCode: 202 }, { 'x-amzn-requestid': crypto.randomUUID() });
      }
      try {
        const result = await schedule(runTask, concurrency);
        return sendJson(res, 200, result, { 'x-amz-executed-version': '$LATEST', 'x-amzn-requestid': crypto.randomUUID() });
      } catch (err) {
        return sendJson(
          res,
          200,
          {
            errorMessage: String(err && err.message ? err.message : err),
            errorType: (err && err.name) || 'Error',
            stackTrace: String((err && err.stack) || '')
              .split('\n')
              .slice(0, 10),
          },
          { 'x-amz-function-error': 'Unhandled', 'x-amzn-requestid': crypto.randomUUID() }
        );
      }
    }

    if (!sub && req.method === 'GET') {
      if (!fn) return sendJson(res, 404, { __type: 'ResourceNotFoundException', message: `Function not found: ${fnBase}:${functionName}` });
      return sendJson(res, 200, { Configuration: publicConfig(fn.config), Code: { RepositoryType: 'S3', Location: `https://awslambda-${region}-tasks.s3.${region}.amazonaws.com/${functionName}` } });
    }
    if (!sub && req.method === 'DELETE') {
      functions.delete(functionName);
      return send(res, 204, {}, '');
    }
    return sendJson(res, 404, { __type: 'ResourceNotFoundException', message: `Unsupported lambda route ${req.method} ${rawPath}` });
  }

  function dynamoTable(name) {
    if (!dynamo.has(name)) dynamo.set(name, []);
    return dynamo.get(name);
  }

  function itemMatchesKey(item, key) {
    if (!key) return false;
    for (const [k, v] of Object.entries(key)) {
      const iv = item && item[k];
      if (JSON.stringify(iv) !== JSON.stringify(v)) return false;
    }
    return true;
  }

  async function handleDynamo(req, res, body) {
    const target = String(req.headers['x-amz-target'] || '');
    const op = target.split('.').pop();
    let json;
    try {
      json = JSON.parse(body.toString('utf8') || '{}');
    } catch (err) {
      return sendJson(res, 400, { __type: 'com.amazon.coral.service#SerializationException', message: 'Invalid JSON' });
    }
    const tableName = json.TableName;
    if (!tableName) return sendJson(res, 400, { __type: 'ValidationException', message: 'TableName is required' });
    const table = dynamoTable(tableName);
    const outHeaders = { 'Content-Type': 'application/x-amz-json-1.0', 'x-amzn-requestid': crypto.randomUUID() };
    if (op === 'PutItem') {
      const existingIdx = table.findIndex((it) => itemMatchesKey(it, pickTableKey(table, json.Item)));
      if (existingIdx >= 0) table[existingIdx] = json.Item;
      else table.push(json.Item);
      return send(res, 200, outHeaders, '{}');
    }
    if (op === 'GetItem') {
      const found = table.find((it) => itemMatchesKey(it, json.Key));
      return send(res, 200, outHeaders, JSON.stringify(found ? { Item: found } : {}));
    }
    if (op === 'DeleteItem') {
      const idx = table.findIndex((it) => itemMatchesKey(it, json.Key));
      if (idx >= 0) table.splice(idx, 1);
      return send(res, 200, outHeaders, '{}');
    }
    if (op === 'UpdateItem') {
      const idx = table.findIndex((it) => itemMatchesKey(it, json.Key));
      if (idx >= 0) table[idx] = { ...table[idx], ...(json.AttributeUpdates || {}) };
      else table.push({ ...(json.Key || {}), ...(json.AttributeUpdates || {}) });
      return send(res, 200, outHeaders, '{}');
    }
    return sendJson(res, 400, { __type: 'UnknownOperationException', message: `Unsupported DynamoDB operation ${op}` });
  }

  // Key schema is not registered in this lightweight emulator; derive the key
  // attributes from the item's own key fields (all string/number/bool fields
  // present in both Key and Item). PutItem callers include the same key attrs.
  function pickTableKey(table, item) {
    if (!item) return {};
    if (item.pk && item.sk) return { pk: item.pk, sk: item.sk };
    if (item.pk) return { pk: item.pk };
    const keys = Object.keys(item);
    if (keys.length === 0) return {};
    return { [keys[0]]: item[keys[0]] };
  }

  async function requestListener(req, res) {
    const rawUrl = req.url || '/';
    const qIdx = rawUrl.indexOf('?');
    const rawPath = qIdx === -1 ? rawUrl : rawUrl.slice(0, qIdx);
    const rawQuery = qIdx === -1 ? '' : rawUrl.slice(qIdx + 1);
    let body;
    try {
      body = await readBody(req);
    } catch (err) {
      return sendJson(res, 400, { message: 'Failed to read body' });
    }
    const parsedQuery = new URLSearchParams(rawQuery);

    // Public site bucket simulation: anonymous GET/HEAD under /<bucket>/sites/...
    const authHeader = req.headers.authorization;
    const siteMatch = /^\/([^/]+)\/sites\/.+/.test(rawPath);
    if (!authHeader && allowAnonymousSiteGet && siteMatch && (req.method === 'GET' || req.method === 'HEAD')) {
      const stripped = rawPath.replace(/^\//, '');
      const slash = stripped.indexOf('/');
      const bucket = decodeURIComponent(stripped.slice(0, slash));
      const key = stripped.slice(slash + 1).split('/').map(decodeURIComponent).join('/');
      anonymousRequests.push({ method: req.method, path: rawPath, at: new Date().toISOString() });
      return handleS3(req, res, rawPath, rawQuery, body, bucket, key, parsedQuery, true);
    }

    const auth = verifyAwsRequest({
      method: req.method,
      path: rawPath,
      rawQuery,
      headers: req.headers,
      body,
      secretLookup: (ak) => accessKeyMap[ak] || null,
    });
    if (!auth.ok) {
      unauthorizedRequests.push({ method: req.method, path: rawPath, rawQuery, reason: auth.reason, at: new Date().toISOString() });
      return sendJson(res, 403, { message: 'SignatureDoesNotMatch', reason: auth.reason });
    }

    if (auth.service === 'lambda') {
      recordRequest(req, rawPath, rawQuery, body, auth);
      return handleLambda(req, res, rawPath, body);
    }
    if (auth.service === 'dynamodb') {
      recordRequest(req, rawPath, rawQuery, body, auth);
      return handleDynamo(req, res, body);
    }
    if (auth.service === 's3') {
      recordRequest(req, rawPath, rawQuery, body, auth);
      const stripped = rawPath.replace(/^\//, '');
      if (!stripped) {
        const buckets = Array.from(s3Buckets);
        const xml = `<?xml version="1.0" encoding="UTF-8"?><ListAllMyBucketsResult><Buckets>${buckets.map((b) => `<Bucket><Name>${xmlEscape(b)}</Name></Bucket>`).join('')}</Buckets></ListAllMyBucketsResult>`;
        return sendXml(res, 200, xml);
      }
      const slash = stripped.indexOf('/');
      let bucket;
      let key;
      if (slash === -1) {
        bucket = decodeURIComponent(stripped);
        key = '';
      } else {
        bucket = decodeURIComponent(stripped.slice(0, slash));
        key = stripped
          .slice(slash + 1)
          .split('/')
          .map((s) => decodeURIComponent(s))
          .join('/');
      }
      return handleS3(req, res, rawPath, rawQuery, body, bucket, key, parsedQuery, false);
    }
    return sendJson(res, 400, { message: `Unsupported AWS service ${auth.service}` });
  }

  const server = http.createServer((req, res) => {
    requestListener(req, res).catch((err) => {
      try {
        sendJson(res, 500, { message: String(err && err.message ? err.message : err) });
      } catch (e) {
        // ignore
      }
    });
  });

  return new Promise((resolve, reject) => {
    server.on('error', reject);
    server.listen(options.port || 0, host, () => {
      const addr = server.address();
      const url = `http://${host}:${addr.port}`;
      const emulator = {
        url,
        endpoint: url,
        s3Endpoint: url,
        lambdaEndpoint: url,
        dynamoEndpoint: url,
        region,
        accountId,
        credentials,
        accessKeyMap,
        server,
        functions,
        invocations,
        requests,
        unauthorizedRequests,
        anonymousRequests,
        s3Store: s3,
        s3Buckets,
        dynamoSchema: dynamo,
        setDefaultInvoker(fn) {
          defaultInvoker = fn;
        },
        setInvoker(functionName, fn) {
          invokers.set(functionName, fn);
        },
        s3Get(bucket, key) {
          const entry = s3.get(`${bucket}/${key}`);
          return entry ? Buffer.from(entry.body) : null;
        },
        s3Keys(bucket) {
          const prefix = bucket ? `${bucket}/` : '';
          return Array.from(s3.keys())
            .filter((k) => k.startsWith(prefix))
            .map((k) => (bucket ? k.slice(bucket.length + 1) : k))
            .sort();
        },
        async idle() {
          if (running === 0 && queue.length === 0) return;
          await new Promise((res2) => idleWaiters.push(res2));
        },
        async close() {
          await new Promise((res2) => {
            server.close(() => res2());
            if (typeof server.closeAllConnections === 'function') server.closeAllConnections();
          });
        },
      };
      resolve(emulator);
    });
  });
}

module.exports = { createAwsEmulator };
