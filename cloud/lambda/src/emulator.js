'use strict';

/**
 * Local Lambda emulator for offline development and tests.
 *
 * Starts a single mock AWS HTTP endpoint (S3 + Lambda + DynamoDB, SigV4
 * verified) and wires Lambda function invocations to the REAL
 * runtime/handler.js used in production - so local fan-out renders execute
 * the same worker code, native Rattle ELF, ffmpeg encoding, S3 uploads and
 * finalize/webhook pipeline as a deployed Lambda, with zero AWS credentials.
 *
 * Usage:
 *   const emu = await startLambdaEmulator();
 *   const fn = await deployFunction({ region: 'us-east-1', endpoint: emu.url, credentials: emu.credentials });
 *   await renderMediaOnLambda({ functionName: fn.functionName, serveUrl, composition: 'main',
 *     bucketName: 'rattle-renders', framesPerLambda: 12, maxLambdaConcurrency: 4, emulator: emu });
 */

const path = require('node:path');
const { createAwsEmulator } = require('../../shared/emulators/aws-emulator.js');

const EMULATOR_ENV_KEYS = ['S3_ENDPOINT', 'AWS_REGION', 'AWS_DEFAULT_REGION', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN'];

async function startLambdaEmulator(options = {}) {
  const handlerPath = path.resolve(__dirname, '..', 'runtime', 'handler.js');
  const aws = await createAwsEmulator(options);
  const previousEnv = {};
  for (const key of EMULATOR_ENV_KEYS) previousEnv[key] = process.env[key];
  process.env.S3_ENDPOINT = aws.url;
  process.env.AWS_REGION = aws.region;
  process.env.AWS_DEFAULT_REGION = aws.region;
  process.env.AWS_ACCESS_KEY_ID = aws.credentials.accessKeyId;
  process.env.AWS_SECRET_ACCESS_KEY = aws.credentials.secretAccessKey;
  delete process.env.AWS_SESSION_TOKEN;

  const { handler } = require(handlerPath);
  aws.setDefaultInvoker(async (functionName, payload, context) => {
    if (!payload || typeof payload !== 'object') throw new Error('Invalid Lambda invocation payload');
    return handler(payload, context);
  });

  const originalClose = aws.close.bind(aws);
  aws.restoreEnv = () => {
    for (const key of EMULATOR_ENV_KEYS) {
      if (previousEnv[key] === undefined) delete process.env[key];
      else process.env[key] = previousEnv[key];
    }
  };
  aws.close = async () => {
    try {
      await aws.idle();
    } catch (err) {
      // ignore
    }
    await originalClose();
    aws.restoreEnv();
  };
  aws.handlerPath = handlerPath;
  return aws;
}

module.exports = { startLambdaEmulator, createLambdaEmulator: startLambdaEmulator };
