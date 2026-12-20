'use strict';

/**
 * AWS REST clients (SigV4 over shared/http.js):
 *   awsRequest()        generic signed request
 *   LambdaClient        CreateFunction / UpdateFunctionCode /
 *                       UpdateFunctionConfiguration / GetFunctionConfiguration /
 *                       Invoke (Event + RequestResponse) / DeleteFunction
 *   DynamoDbClient      PutItem / GetItem / DeleteItem / UpdateItem
 *
 * All clients accept an `endpoint` override so the exact same code path runs
 * against the local AWS mock emulator (see shared/emulators/aws-emulator.js)
 * or against real AWS when credentials + region are supplied. No request is
 * ever sent without credentials.
 */

const { httpRequest } = require('../../shared/http.js');
const { signAwsRequest } = require('../../shared/sigv4.js');
const { resolveAwsCredentials } = require('../../shared/s3-client.js');

function defaultEndpoint(service, region) {
  if (service === 'lambda') return `https://lambda.${region}.amazonaws.com`;
  if (service === 'dynamodb') return `https://dynamodb.${region}.amazonaws.com`;
  if (service === 's3') return `https://s3.${region}.amazonaws.com`;
  throw new Error(`Unknown AWS service ${service}`);
}

async function awsRequest({ service, region = 'us-east-1', endpoint, method = 'GET', path = '/', query = '', headers = {}, body = null, credentials, now = null, timeoutMs = 60000 }) {
  const creds = resolveAwsCredentials(credentials);
  if (!creds) {
    throw new Error('AWS credentials not configured: pass { credentials } or set AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY');
  }
  const base = String(endpoint || defaultEndpoint(service, region)).replace(/\/+$/, '');
  const url = `${base}${path}${query ? `?${query}` : ''}`;
  const bodyBuf = body === null || body === undefined ? null : Buffer.isBuffer(body) ? body : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body), 'utf8');
  const reqHeaders = { ...headers };
  if (bodyBuf !== null && !Object.keys(reqHeaders).some((k) => k.toLowerCase() === 'content-type')) {
    reqHeaders['content-type'] = 'application/json';
  }
  const signed = signAwsRequest({
    method,
    url,
    headers: reqHeaders,
    body: bodyBuf,
    region,
    service,
    accessKeyId: creds.accessKeyId,
    secretAccessKey: creds.secretAccessKey,
    sessionToken: creds.sessionToken,
    date: now ? now() : new Date(),
  });
  const res = await httpRequest({ method, url, headers: signed.headers, body: bodyBuf, timeoutMs });
  return {
    statusCode: res.statusCode,
    headers: res.headers,
    body: res.body,
    text: () => res.body.toString('utf8'),
    json: () => {
      if (res.body.length === 0) return null;
      try {
        return JSON.parse(res.body.toString('utf8'));
      } catch (err) {
        return null;
      }
    },
  };
}

class LambdaClient {
  constructor({ region = 'us-east-1', endpoint = null, credentials = null, now = null } = {}) {
    this.region = region;
    this.endpoint = endpoint;
    this.credentials = credentials;
    this.now = now;
  }

  _req(method, path, { body = null, headers = {}, query = '' } = {}) {
    return awsRequest({
      service: 'lambda',
      region: this.region,
      endpoint: this.endpoint,
      method,
      path,
      query,
      headers,
      body,
      credentials: this.credentials,
      now: this.now,
    });
  }

  createFunction(payload) {
    return this._req('POST', '/2015-03-31/functions', { body: payload });
  }

  updateFunctionCode({ functionName, zipFile, zipBase64, publish = false }) {
    const body = { Publish: publish };
    if (zipBase64 !== undefined) body.ZipFile = zipBase64;
    else if (zipFile !== undefined) body.ZipFile = Buffer.from(zipFile).toString('base64');
    return this._req('PUT', `/2015-03-31/functions/${encodeURIComponent(functionName)}/code`, { body });
  }

  updateFunctionConfiguration({ functionName, ...fields }) {
    const body = {};
    for (const key of ['Runtime', 'Role', 'Handler', 'Description', 'Timeout', 'MemorySize', 'Environment', 'VpcConfig']) {
      if (fields[key] !== undefined) body[key] = fields[key];
    }
    return this._req('PUT', `/2015-03-31/functions/${encodeURIComponent(functionName)}/configuration`, { body });
  }

  getFunctionConfiguration(functionName) {
    return this._req('GET', `/2015-03-31/functions/${encodeURIComponent(functionName)}/configuration`);
  }

  deleteFunction(functionName) {
    return this._req('DELETE', `/2015-03-31/functions/${encodeURIComponent(functionName)}`);
  }

  /**
   * Invoke a Lambda function.
   * @param {{functionName:string, payload:any, invocationType?:'Event'|'RequestResponse'}} opts
   */
  async invoke({ functionName, payload = null, invocationType = 'Event' }) {
    const res = await this._req('POST', `/2015-03-31/functions/${encodeURIComponent(functionName)}/invocations`, {
      body: payload === null || payload === undefined ? '' : payload,
      headers: { 'X-Amz-Invocation-Type': invocationType },
    });
    return res;
  }
}

class DynamoDbClient {
  constructor({ region = 'us-east-1', endpoint = null, credentials = null, now = null } = {}) {
    this.region = region;
    this.endpoint = endpoint;
    this.credentials = credentials;
    this.now = now;
  }

  _call(target, payload) {
    return awsRequest({
      service: 'dynamodb',
      region: this.region,
      endpoint: this.endpoint,
      method: 'POST',
      path: '/',
      headers: {
        'x-amz-target': `DynamoDB_20120810.${target}`,
        'content-type': 'application/x-amz-json-1.0',
      },
      body: payload,
      credentials: this.credentials,
      now: this.now,
    });
  }

  async putItem({ tableName, item }) {
    const res = await this._call('PutItem', { TableName: tableName, Item: item });
    if (res.statusCode < 200 || res.statusCode >= 300) throw new Error(`DynamoDB PutItem failed (${res.statusCode}): ${res.text().slice(0, 500)}`);
    return res.json() || {};
  }

  async getItem({ tableName, key }) {
    const res = await this._call('GetItem', { TableName: tableName, Key: key });
    if (res.statusCode < 200 || res.statusCode >= 300) throw new Error(`DynamoDB GetItem failed (${res.statusCode}): ${res.text().slice(0, 500)}`);
    const json = res.json() || {};
    return json.Item || null;
  }

  async deleteItem({ tableName, key }) {
    const res = await this._call('DeleteItem', { TableName: tableName, Key: key });
    if (res.statusCode < 200 || res.statusCode >= 300) throw new Error(`DynamoDB DeleteItem failed (${res.statusCode}): ${res.text().slice(0, 500)}`);
    return res.json() || {};
  }
}

module.exports = {
  awsRequest,
  LambdaClient,
  DynamoDbClient,
  resolveAwsCredentials,
};
