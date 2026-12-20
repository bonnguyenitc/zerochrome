// AWS Lambda provided.al2023 custom runtime loop for @remotion-rattle/lambda.
//
// Implements the AWS Lambda Runtime API HTTP contract:
//   GET  http://${AWS_LAMBDA_RUNTIME_API}/2018-06-01/runtime/invocation/next
//        (long poll; response headers carry Lambda-Runtime-Aws-Request-Id,
//         Lambda-Runtime-Deadline-Ms, Lambda-Runtime-Invoked-Function-Arn,
//         Lambda-Runtime-Trace-Id)
//   POST .../invocation/<requestId>/response   with JSON result
//   POST .../invocation/<requestId>/error      with
//        Lambda-Runtime-Function-Error-Type header and JSON
//        { errorMessage, errorType, stackTrace }
//
// Tested locally by pointing AWS_LAMBDA_RUNTIME_API at a mock Runtime API
// server (cloud/shared/emulators/runtime-api.js) - no AWS account required.

import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { handler } = require('./handler.js');
const { httpRequest } = require('../../shared/http.js');

const runtimeApi = process.env.AWS_LAMBDA_RUNTIME_API;
if (!runtimeApi) {
  process.stderr.write('remotion-rattle runtime: AWS_LAMBDA_RUNTIME_API is not set\n');
  process.exit(1);
}
const base = `http://${runtimeApi}`;
let running = true;

process.on('SIGTERM', () => {
  running = false;
  process.exit(0);
});
process.on('SIGINT', () => {
  running = false;
  process.exit(0);
});

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function postJson(path, headers, body) {
  const payload = Buffer.from(JSON.stringify(body === undefined ? null : body), 'utf8');
  const res = await httpRequest({
    method: 'POST',
    url: `${base}${path}`,
    headers: { 'Content-Type': 'application/json', 'Content-Length': String(payload.length), ...headers },
    body: payload,
    timeoutMs: 30000,
  });
  return res;
}

while (running) {
  let next;
  try {
    next = await httpRequest({
      method: 'GET',
      url: `${base}/2018-06-01/runtime/invocation/next`,
      headers: {
        Accept: 'application/json',
        'Lambda-Runtime-API-Version': '2018-06-01',
        'User-Agent': 'remotion-rattle-lambda-runtime/1.0',
      },
      timeoutMs: 0,
    });
  } catch (err) {
    if (!running) break;
    await sleep(50);
    continue;
  }
  if (next.statusCode !== 200) {
    await sleep(20);
    continue;
  }
  const requestId = next.headers['lambda-runtime-aws-request-id'];
  if (!requestId) {
    process.stderr.write('remotion-rattle runtime: /next response missing Lambda-Runtime-Aws-Request-Id\n');
    continue;
  }
  let event;
  try {
    const text = next.body.toString('utf8');
    event = text.trim().length === 0 ? null : JSON.parse(text);
  } catch (err) {
    try {
      await postJson(
        `/2018-06-01/runtime/invocation/${encodeURIComponent(requestId)}/error`,
        { 'Lambda-Runtime-Function-Error-Type': 'Runtime.InvalidEventPayload' },
        { errorMessage: `Could not parse invocation JSON: ${err.message}`, errorType: 'SyntaxError', stackTrace: [] }
      );
    } catch (postErr) {
      // ignore
    }
    continue;
  }
  const deadlineMs = Number(next.headers['lambda-runtime-deadline-ms'] || 0);
  const context = {
    awsRequestId: requestId,
    functionName: next.headers['lambda-runtime-invoked-function-arn'] || process.env.AWS_LAMBDA_FUNCTION_NAME || null,
    invokedFunctionArn: next.headers['lambda-runtime-invoked-function-arn'] || null,
    getRemainingTimeInMillis: () => (deadlineMs ? Math.max(0, deadlineMs - Date.now()) : 30000),
    callbackWaitsForEmptyEventLoop: false,
  };
  try {
    const result = await handler(event, context);
    await postJson(`/2018-06-01/runtime/invocation/${encodeURIComponent(requestId)}/response`, {}, result === undefined ? null : result);
  } catch (err) {
    const message = String(err && err.message ? err.message : err);
    const errorType = (err && err.name) || 'Error';
    const stackTrace = String((err && err.stack) || '')
      .split('\n')
      .slice(0, 20);
    try {
      await postJson(
        `/2018-06-01/runtime/invocation/${encodeURIComponent(requestId)}/error`,
        { 'Lambda-Runtime-Function-Error-Type': err && err.runtimeErrorType ? err.runtimeErrorType : 'Runtime.HandlerError' },
        { errorMessage: message, errorType, stackTrace }
      );
    } catch (postErr) {
      // Runtime API unreachable: keep polling; AWS will time out the invocation.
    }
  }
}
