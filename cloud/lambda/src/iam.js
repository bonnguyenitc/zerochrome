'use strict';

/**
 * Least-privilege IAM policy builders for the Lambda renderer.
 *
 * Separation mirrors Remotion Lambda:
 *   - RemotionLambdaFunctionPolicy: execution role assumed by renderer Lambdas
 *     (CloudWatch Logs write on the exact log group, S3 read on the sites
 *     prefix, S3 read/write/delete on the renders prefix, bucket list scoped
 *     by prefix condition, Lambda self-invoke scoped to the function ARN,
 *     optional DynamoDB progress table).
 *   - RemotionLambdaUserPolicy: the deploying user's role - manage the renderer
 *     function, pass the execution role, upload/delete sites, read logs.
 *   - RemotionLambdaTrustPolicy: lambda.amazonaws.com assume-role trust policy.
 *
 * No statement uses a wildcard Action or an unscoped `"*"` Resource.
 * Placeholders in deploy/iam-policies.json (${Region}, ${AccountId}, ...) are
 * substituted by the builders exported here.
 */

const fs = require('node:fs');
const path = require('node:path');

const TEMPLATE_PATH = path.resolve(__dirname, '..', 'deploy', 'iam-policies.json');

const DEFAULT_PARAMS = Object.freeze({
  Region: 'us-east-1',
  AccountId: '123456789012',
  FunctionName: 'remotion-render-*',
  RoleName: 'remotion-rattle-lambda-role',
  SiteBucket: 'remotion-rattle-sites',
  RenderBucket: 'remotion-rattle-renders',
  ProgressTableArn: 'arn:aws:dynamodb:us-east-1:123456789012:table/remotion-rattle-progress',
  LogGroupName: '/aws/lambda/remotion-render-*',
});

function substitute(value, params) {
  if (typeof value === 'string') {
    return value.replace(/\$\{([A-Za-z0-9_]+)\}/g, (match, key) => {
      if (!(key in params)) throw new Error(`Missing IAM policy parameter ${key}`);
      return String(params[key]);
    });
  }
  if (Array.isArray(value)) return value.map((v) => substitute(v, params));
  if (value && typeof value === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(value)) out[k] = substitute(v, params);
    return out;
  }
  return value;
}

function loadTemplates() {
  return JSON.parse(fs.readFileSync(TEMPLATE_PATH, 'utf8'));
}

function renderPolicy(name, params = {}) {
  const templates = loadTemplates();
  const policy = (templates.policies && templates.policies[name]) || (templates.trustPolicy && templates.trustPolicy[name]);
  if (!policy) throw new Error(`Unknown IAM policy template: ${name}`);
  const substituted = substitute(policy, params);
  // Optionally drop the DynamoDB statement when ProgressTableArn === '' / null.
  if (!params.ProgressTableArn && substituted.Statement) {
    substituted.Statement = substituted.Statement.filter((s) => !s.Sid || !s.Sid.toLowerCase().includes('dynamodb'));
  }
  return substituted;
}

function lambdaPolicy({ region, accountId, functionName, region: r, siteBucket, renderBucket, progressTableArn, logGroupName } = {}) {
  const params = {
    ...DEFAULT_PARAMS,
    ...(region !== undefined ? { Region: region } : {}),
    ...(accountId !== undefined ? { AccountId: accountId } : {}),
    ...(functionName !== undefined ? { FunctionName: functionName, LogGroupName: `/aws/lambda/${functionName}` } : {}),
    ...(siteBucket !== undefined ? { SiteBucket: siteBucket } : {}),
    ...(renderBucket !== undefined ? { RenderBucket: renderBucket } : {}),
    ...(logGroupName !== undefined ? { LogGroupName: logGroupName } : {}),
    ...(progressTableArn !== undefined ? { ProgressTableArn: progressTableArn } : {}),
  };
  return renderPolicy('RemotionLambdaFunctionPolicy', params);
}

function userPolicy({ region, accountId, functionName, roleName, siteBucket, renderBucket, logGroupName } = {}) {
  const params = {
    ...DEFAULT_PARAMS,
    ...(region !== undefined ? { Region: region } : {}),
    ...(accountId !== undefined ? { AccountId: accountId } : {}),
    ...(functionName !== undefined ? { FunctionName: functionName, LogGroupName: `/aws/lambda/${functionName}` } : {}),
    ...(roleName !== undefined ? { RoleName: roleName } : {}),
    ...(siteBucket !== undefined ? { SiteBucket: siteBucket } : {}),
    ...(renderBucket !== undefined ? { RenderBucket: renderBucket } : {}),
    ...(logGroupName !== undefined ? { LogGroupName: logGroupName } : {}),
  };
  return renderPolicy('RemotionLambdaUserPolicy', params);
}

function trustPolicy({ accountId } = {}) {
  const params = { ...DEFAULT_PARAMS, ...(accountId !== undefined ? { AccountId: accountId } : {}) };
  return renderPolicy('RemotionLambdaTrustPolicy', params);
}

function allPolicies(params = {}) {
  return {
    lambdaExecutionPolicy: lambdaPolicy(params),
    userPolicy: userPolicy(params),
    trustPolicy: trustPolicy(params),
  };
}

// Convenience: the exported builders are also JS objects exposing the default
// rendered policy (Version/Statement) so consumers can either call
// `lambdaPolicy({...})` or read `lambdaPolicy.Statement` directly.
Object.assign(lambdaPolicy, lambdaPolicy());
Object.assign(userPolicy, userPolicy());
Object.assign(trustPolicy, trustPolicy());

module.exports = {
  TEMPLATE_PATH,
  DEFAULT_PARAMS,
  loadTemplates,
  lambdaPolicy,
  userPolicy,
  trustPolicy,
  allPolicies,
};
