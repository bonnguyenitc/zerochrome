'use strict';

/**
 * Deployment + site storage control plane for @remotion-rattle/lambda.
 *
 *   deployFunction(...)   packages the custom runtime (provided.al2023) or
 *                         nodejs22.x zip and calls Lambda CreateFunction /
 *                         UpdateFunctionCode against an explicit endpoint
 *                         (real AWS only when endpoint + credentials are given),
 *                         an injected client, or dryRun.
 *   deploySite(...)       content-addressed site bundle under
 *                         s3://<bucket>/sites/<siteName>/ (manifest.json +
 *                         scene.rscene), returns a serveUrl workers fetch over
 *                         HTTP (public site bucket / emulator) or s3://,
 *                         or a local file path when local: true.
 *   getSites(...) / deleteSite(...)
 */

const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const {
  DEFAULT_REGION,
  REPO_ROOT,
  DEFAULT_DIST_DIR,
  DEFAULT_MEMORY_SIZE_IN_MB,
  DEFAULT_TIMEOUT_IN_SECONDS,
  CUSTOM_RUNTIME,
  NODEJS_RUNTIME,
  BOOTSTRAP_HANDLER,
  NODEJS_HANDLER,
  speculateFunctionName,
  validateDeployOptions,
} = require('./config.js');
const { buildLambdaZipBuffer } = require('./package.js');
const { LambdaClient } = require('./aws.js');
const { S3Storage } = require('../../shared/s3-client.js');
const { readSceneText } = require('../../shared/scene.js');
const { assertNonEmptyString } = require('../../shared/validate.js');

function sha256Hex(data) {
  return crypto.createHash('sha256').update(data).digest('hex');
}

function resolveS3Storage(options = {}, region = DEFAULT_REGION) {
  if (options.storage) return options.storage;
  if (options.emulator && options.emulator.storage) return options.emulator.storage;
  const endpoint = options.endpoint || options.emulatorUrl || options.awsEndpoint || (options.emulator && (options.emulator.url || options.emulator.endpoint)) || null;
  const credentials = options.credentials || (options.emulator && options.emulator.credentials) || null;
  const forcePathStyle = options.forcePathStyle !== undefined ? options.forcePathStyle : Boolean(endpoint);
  return new S3Storage({
    endpoint,
    region: options.region || region,
    credentials,
    forcePathStyle,
  });
}

function resultStatusCode(res) {
  if (!res) return 0;
  if (typeof res.statusCode === 'number') return res.statusCode;
  if (typeof res.status === 'number') return res.status;
  if (res.$metadata && typeof res.$metadata.httpStatusCode === 'number') return res.$metadata.httpStatusCode;
  return 200;
}

function resultBodyJson(res) {
  if (!res) return null;
  if (typeof res.json === 'function') {
    try {
      return res.json();
    } catch (err) {
      return null;
    }
  }
  if (res.body !== undefined && typeof res.body === 'string') {
    try {
      return JSON.parse(res.body);
    } catch (err) {
      return null;
    }
  }
  return res;
}

function resultBodyText(res) {
  if (!res) return '';
  if (typeof res.text === 'function') return res.text();
  if (Buffer.isBuffer(res.body)) return res.body.toString('utf8');
  if (typeof res.body === 'string') return res.body;
  try {
    return JSON.stringify(res);
  } catch (err) {
    return String(res);
  }
}

function stringifyEnv(env) {
  const out = {};
  for (const [k, v] of Object.entries(env || {})) {
    if (v === undefined || v === null) continue;
    out[k] = String(v);
  }
  return out;
}

async function deployFunction(options = {}) {
  const { region, memorySizeInMb, timeoutInSeconds, architecture, runtimeMode } = validateDeployOptions(options);
  const runtime = runtimeMode === 'custom' ? CUSTOM_RUNTIME : NODEJS_RUNTIME;
  const handler = runtimeMode === 'custom' ? BOOTSTRAP_HANDLER : NODEJS_HANDLER;
  const functionName = options.functionName
    ? assertNonEmptyString('functionName', options.functionName)
    : speculateFunctionName({ memorySizeInMb, timeoutInSeconds, architecture, region, runtimeMode });
  if (!/^[A-Za-z0-9-_]{1,64}$/.test(functionName)) {
    throw new Error(`Invalid Lambda functionName ${JSON.stringify(functionName)}: must match ^[A-Za-z0-9-_]{1,64}$`);
  }

  const pkg = buildLambdaZipBuffer({
    architecture,
    runtimeMode,
    rattleBinaryPath: options.rattleBinaryPath,
    rattleBinary: options.rattleBinary,
  });

  const accountId = options.accountId || process.env.AWS_ACCOUNT_ID || '123456789012';
  const roleArn = options.roleArn || `arn:aws:iam::${accountId}:role/remotion-rattle-lambda-role`;
  const envVars = stringifyEnv({
    REMOTION_RATTLE_RUNTIME_MODE: runtimeMode,
    REMOTION_RATTLE_ARCH: architecture,
    ...(options.env || {}),
  });

  const createPayload = {
    FunctionName: functionName,
    Runtime: runtime,
    Role: roleArn,
    Handler: handler,
    Code: { ZipFile: pkg.zipBuffer.toString('base64') },
    Description: options.description || `remotion-rattle ${runtimeMode} renderer (${architecture}, native Rattle)`,
    Timeout: timeoutInSeconds,
    MemorySize: memorySizeInMb,
    Publish: false,
    Architectures: [architecture],
    Environment: { Variables: envVars },
  };
  if (options.vpcConfig) createPayload.VpcConfig = options.vpcConfig;

  const endpoint = options.endpoint || options.emulatorUrl || null;
  const client = options.client || (endpoint ? new LambdaClient({ region, endpoint, credentials: options.credentials }) : null);

  let action = 'dry-run';
  let writtenZipPath = null;
  let manifestPath = null;
  let deployed = false;
  let finalConfig = null;

  if (client) {
    const createRes = await client.createFunction(createPayload);
    const status = resultStatusCode(createRes);
    if (status === 409 || status === 412) {
      const codeRes = await client.updateFunctionCode({ functionName, zipFile: pkg.zipBuffer, zipBase64: pkg.zipBuffer.toString('base64') });
      const codeStatus = resultStatusCode(codeRes);
      if (codeStatus < 200 || codeStatus >= 300) {
        throw new Error(`Lambda UpdateFunctionCode failed (${codeStatus}): ${resultBodyText(codeRes).slice(0, 500)}`);
      }
      const confRes = await client.updateFunctionConfiguration({
        functionName,
        Runtime: runtime,
        Role: roleArn,
        Handler: handler,
        Description: createPayload.Description,
        Timeout: timeoutInSeconds,
        MemorySize: memorySizeInMb,
        Environment: { Variables: envVars },
        ...(options.vpcConfig ? { VpcConfig: options.vpcConfig } : {}),
      });
      const confStatus = resultStatusCode(confRes);
      if (confStatus < 200 || confStatus >= 300) {
        throw new Error(`Lambda UpdateFunctionConfiguration failed (${confStatus}): ${resultBodyText(confRes).slice(0, 500)}`);
      }
      finalConfig = resultBodyJson(confRes);
      action = 'updated';
    } else if (status < 200 || status >= 300) {
      throw new Error(`Lambda CreateFunction failed (${status}): ${resultBodyText(createRes).slice(0, 500)}`);
    } else {
      finalConfig = resultBodyJson(createRes);
      action = 'created';
    }
    deployed = true;
  } else if (options.dryRun) {
    const outDir = path.resolve(options.outDir || DEFAULT_DIST_DIR);
    await fsp.mkdir(outDir, { recursive: true });
    writtenZipPath = path.join(outDir, `${functionName}.zip`);
    await fsp.writeFile(writtenZipPath, pkg.zipBuffer);
    manifestPath = options.manifestPath || path.join(outDir, `${functionName}.deploy-manifest.json`);
    await fsp.writeFile(
      manifestPath,
      JSON.stringify(
        {
          schema: 'remotion-rattle.lambda-deploy-manifest.v1',
          functionName,
          region,
          runtime,
          handler,
          architecture,
          runtimeMode,
          memorySizeInMb,
          timeoutInSeconds,
          codeSha256: pkg.codeSha256,
          zipSha256: pkg.zipSha256,
          zipPath: writtenZipPath,
          bytes: pkg.zipBuffer.length,
          files: pkg.files,
          rattleBinary: pkg.rattleBinary,
          dryRun: true,
          generatedAt: new Date().toISOString(),
        },
        null,
        2
      ) + '\n',
      'utf8'
    );
  } else {
    throw new Error(
      'deployFunction: refusing to call live AWS without an explicit transport. ' +
        'Pass { endpoint } / { emulatorUrl } / { client } (with credentials) to deploy, or { dryRun: true } to only build zip + manifest artifacts. ' +
        'No AWS credentials are required for dryRun or emulator mode.'
    );
  }

  return {
    functionName,
    functionArn: `arn:aws:lambda:${region}:${accountId}:function:${functionName}`,
    region,
    architecture,
    runtime,
    handler,
    runtimeMode,
    memorySizeInMb,
    timeoutInSeconds,
    codeSha256: pkg.codeSha256,
    codeSize: pkg.zipBuffer.length,
    zipBytes: pkg.zipBuffer.length,
    zipSha256: pkg.zipSha256,
    zipPath: writtenZipPath,
    manifestPath,
    files: pkg.files.map((f) => f.name),
    rattleBinary: pkg.rattleBinary,
    deployed,
    action,
    lambda: finalConfig
      ? {
          FunctionName: finalConfig.FunctionName,
          FunctionArn: finalConfig.FunctionArn,
          Runtime: finalConfig.Runtime,
          Handler: finalConfig.Handler,
          Architectures: finalConfig.Architectures,
          MemorySize: finalConfig.MemorySize,
          Timeout: finalConfig.Timeout,
          CodeSha256: finalConfig.CodeSha256,
          CodeSize: finalConfig.CodeSize,
        }
      : null,
  };
}

// ---------------------------------------------------------------------------
// Site deployment
// ---------------------------------------------------------------------------

async function walkFiles(dir, base = dir) {
  const entries = await fsp.readdir(dir, { withFileTypes: true });
  entries.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  const out = [];
  for (const entry of entries) {
    if (entry.name === '.git' || entry.name === 'node_modules' || entry.name.startsWith('._')) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...(await walkFiles(full, base)));
    } else if (entry.isFile()) {
      const rel = path.relative(base, full).split(path.sep).join('/');
      out.push({ relPath: rel, buffer: await fsp.readFile(full) });
    }
  }
  return out;
}

async function collectSiteFiles({ entryPoint, siteDir }) {
  if (siteDir) {
    const st = await fsp.stat(siteDir).catch(() => null);
    if (!st || !st.isDirectory()) throw new Error(`deploySite: siteDir not found or not a directory: ${siteDir}`);
    const files = await walkFiles(siteDir);
    if (files.length === 0) throw new Error(`deploySite: siteDir is empty: ${siteDir}`);
    let sceneFile = files.find((f) => f.relPath === 'scene.rscene');
    if (!sceneFile) sceneFile = files.find((f) => f.relPath.endsWith('.rscene') || f.relPath.endsWith('.rscn'));
    if (!sceneFile) throw new Error(`deploySite: siteDir ${siteDir} contains no .rscene composition`);
    return { files, sceneRel: sceneFile.relPath };
  }
  if (!entryPoint) throw new Error('deploySite: provide entryPoint (path to .rscene file) or siteDir');
  const st = await fsp.stat(entryPoint).catch(() => null);
  if (!st || !st.isFile()) throw new Error(`deploySite: entryPoint not found: ${entryPoint}`);
  const buffer = await fsp.readFile(entryPoint);
  return { files: [{ relPath: 'scene.rscene', buffer }], sceneRel: 'scene.rscene' };
}

function validateSiteName(name) {
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(name)) {
    throw new Error(`Invalid siteName ${JSON.stringify(name)}: must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`);
  }
  return name;
}

async function deploySite(options = {}) {
  const region = options.region || DEFAULT_REGION;
  const bucketName = assertNonEmptyString('bucketName', options.bucketName);
  const { files, sceneRel } = await collectSiteFiles(options);
  const sceneFile = files.find((f) => f.relPath === sceneRel);
  const sceneText = sceneFile.buffer.toString('utf8');
  const { parseSceneConfig } = require('../../shared/scene.js');
  const meta = parseSceneConfig(sceneText);

  const filesWithHashes = files.map((f) => ({
    relPath: f.relPath,
    buffer: f.buffer,
    bytes: f.buffer.length,
    sha256: sha256Hex(f.buffer),
  }));
  const contentHash = sha256Hex(
    filesWithHashes
      .slice()
      .sort((a, b) => (a.relPath < b.relPath ? -1 : a.relPath > b.relPath ? 1 : 0))
      .map((f) => `${f.relPath}:${f.sha256}`)
      .join('\n')
  );
  const siteName = validateSiteName(options.siteName || `rattle-site-${contentHash.slice(0, 12)}`);
  const compositionId = options.compositionId || options.composition || 'main';
  const manifest = {
    schema: 'remotion-rattle.site.v1',
    siteName,
    contentHash,
    createdAt: new Date().toISOString(),
    scene: sceneRel,
    compositionId,
    compositions: [
      {
        id: compositionId,
        file: sceneRel,
        width: meta.width,
        height: meta.height,
        fps: meta.fps,
        durationInFrames: meta.durationInFrames,
      },
    ],
    files: filesWithHashes.map((f) => ({ path: f.relPath, bytes: f.bytes, sha256: f.sha256 })),
  };
  const siteKey = `sites/${siteName}`;
  const localDirDefault = path.join(os.tmpdir(), 'remotion-rattle-sites', siteName);

  if (options.local === true) {
    const localDir = path.resolve(options.outDir || localDirDefault);
    for (const f of filesWithHashes) {
      const dest = path.join(localDir, f.relPath);
      await fsp.mkdir(path.dirname(dest), { recursive: true });
      await fsp.writeFile(dest, f.buffer);
    }
    await fsp.writeFile(path.join(localDir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n', 'utf8');
    const serveLocal = path.join(localDir, sceneRel);
    return {
      bucketName,
      siteName,
      serveUrl: serveLocal,
      siteUrl: serveLocal,
      localDir,
      localPath: serveLocal,
      s3Key: siteKey,
      contentHash,
      manifest,
      files: manifest.files,
      uploaded: false,
      local: true,
    };
  }

  const endpoint = options.endpoint || options.emulatorUrl || options.awsEndpoint || null;
  const storage = resolveS3Storage(options, region);
  const serveUrlS3 = `s3://${bucketName}/${siteKey}/${sceneRel}`;
  const serveUrlHttp = endpoint ? `${String(endpoint).replace(/\/+$/, '')}/${encodeURIComponent(bucketName)}/${siteKey.split('/').map(encodeURIComponent).join('/')}/${sceneRel.split('/').map(encodeURIComponent).join('/')}` : serveUrlS3;

  if (options.dryRun) {
    return {
      bucketName,
      siteName,
      serveUrl: serveUrlHttp,
      siteUrl: serveUrlHttp,
      s3Key: siteKey,
      contentHash,
      manifest,
      files: manifest.files,
      uploaded: false,
      dryRun: true,
    };
  }
  if (!endpoint && !options.storage && !options.credentials && !process.env.AWS_ACCESS_KEY_ID && !options.allowDefaultAws) {
    throw new Error('deploySite: no endpoint/storage/credentials provided. Pass { endpoint } (emulator/S3-compatible), { storage }, { local: true }, or { dryRun: true }.');
  }

  for (const f of filesWithHashes) {
    const key = `${siteKey}/${f.relPath}`;
    await storage.putObject({
      bucket: bucketName,
      key,
      body: f.buffer,
      contentType: f.relPath.endsWith('.json') ? 'application/json' : f.relPath.match(/\.rsc(en)?$/) ? 'text/plain; charset=utf-8' : undefined,
    });
  }
  await storage.putJson(bucketName, `${siteKey}/manifest.json`, manifest);

  return {
    bucketName,
    siteName,
    serveUrl: serveUrlHttp,
    siteUrl: serveUrlHttp,
    s3Key: siteKey,
    contentHash,
    manifest,
    files: manifest.files,
    uploaded: true,
  };
}

async function getSites(options = {}) {
  const bucketName = assertNonEmptyString('bucketName', options.bucketName);
  const region = options.region || DEFAULT_REGION;
  const storage = resolveS3Storage(options, region);
  const listed = await storage.listObjects({ bucket: bucketName, prefix: 'sites/' });
  const keys = (listed.objects || []).map((o) => o.key).filter((k) => k.endsWith('/manifest.json'));
  const endpoint = options.endpoint || options.emulatorUrl || null;
  const out = [];
  for (const key of keys.sort()) {
    const manifest = await storage.getJson(bucketName, key);
    if (!manifest) continue;
    const siteName = manifest.siteName || key.split('/')[1];
    const sceneRel = manifest.scene || 'scene.rscene';
    const serveUrl = endpoint
      ? `${String(endpoint).replace(/\/+$/, '')}/${encodeURIComponent(bucketName)}/sites/${encodeURIComponent(siteName)}/${sceneRel}`
      : `s3://${bucketName}/sites/${siteName}/${sceneRel}`;
    out.push({
      bucketName,
      siteName,
      serveUrl,
      siteUrl: serveUrl,
      s3Key: `sites/${siteName}`,
      contentHash: manifest.contentHash || null,
      manifest,
    });
  }
  return out;
}

async function deleteSite(options = {}) {
  const bucketName = assertNonEmptyString('bucketName', options.bucketName);
  const region = options.region || DEFAULT_REGION;
  const storage = resolveS3Storage(options, region);
  let siteName = options.siteName || null;
  if (!siteName) {
    const ref = options.serveUrl || options.siteUrl;
    if (typeof ref !== 'string') throw new Error('deleteSite: provide siteName or serveUrl');
    const m = /\/sites\/([^/]+)(?:\/|$)/.exec(ref.replace(/^s3:\/\//, '/'));
    if (!m) throw new Error(`deleteSite: cannot extract siteName from ${ref}`);
    siteName = decodeURIComponent(m[1]);
  }
  const prefix = `sites/${siteName}/`;
  const listed = await storage.listObjects({ bucket: bucketName, prefix });
  const keys = (listed.objects || []).map((o) => o.key);
  for (const key of keys) await storage.deleteObject({ bucket: bucketName, key });
  return { bucketName, siteName, deleted: keys.length, keys };
}

module.exports = {
  deployFunction,
  speculateFunctionName,
  deploySite,
  getSites,
  deleteSite,
  resolveS3Storage,
};
