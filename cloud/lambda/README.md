# `@remotion-rattle/lambda`

Remotion-compatible AWS Lambda control plane, custom runtime (`provided.al2023`), worker handler, deterministic packaging, IAM policies and HMAC webhooks for rendering `.rscene` compositions with the native **Rattle** engine.

Zero runtime dependencies: AWS SigV4 signing, S3 / Lambda / DynamoDB REST calls, deterministic ZIP creation and HMAC-SHA256 webhooks are implemented with Node.js built-ins (`node:crypto`, `node:http`, `node:zlib`). Works on Node >= 18.

> **Safety:** real AWS deployment is opt-in. `deployFunction` refuses to call live AWS unless you pass an explicit transport (`endpoint` / `emulatorUrl` / `client`) or `dryRun: true`; S3/Lambda clients throw when AWS credentials are absent. Tests run exclusively against local emulators on `127.0.0.1`.

## Exports (`src/index.js`, types in `src/index.d.ts`)

| Area | Exports |
|---|---|
| Deployment | `deployFunction`, `speculateFunctionName`, `deploySite`, `getSites`, `deleteSite`, `resolveS3Storage` |
| Rendering | `renderMediaOnLambda`, `renderStillOnLambda`, `getRenderProgress`, `waitForCompletion`, `cancelRender`, `deleteRender` |
| Webhooks | `signWebhook`, `createWebhookSignature`, `verifyWebhook`, `sendWebhook`, `WEBHOOK_SIGNATURE_HEADER` |
| Cost | `PRICING`, `estimatePrice`, `lambdaComputeCost` |
| IAM | `lambdaPolicy`, `userPolicy`, `trustPolicy`, `allPolicies` |
| Packaging | `detectElfArchitecture`, `buildLambdaZipBuffer`, `writeDeploymentArtifacts` |
| Emulator | `startLambdaEmulator`, `createLambdaEmulator` |
| Low-level | `LambdaClient`, `DynamoDbClient`, `awsRequest`, `S3Storage`, `splitFrameRange`, `resolveFrameRange`, `parseSceneConfig`, `readSceneText` |
| Constants | `DEFAULT_REGION`, `DEFAULT_MEMORY_SIZE_IN_MB`, `DEFAULT_TIMEOUT_IN_SECONDS`, `DEFAULT_FRAMES_PER_LAMBDA`, `DEFAULT_MAX_LAMBDA_CONCURRENCY`, `CUSTOM_RUNTIME`, `NODEJS_RUNTIME`, `SUPPORTED_ARCHITECTURES`, `SUPPORTED_RUNTIME_MODES`, `DEFAULT_DIST_DIR` |

## `deployFunction(options)`

```js
const {
  deployFunction,
} = require('@remotion-rattle/lambda');

const fn = await deployFunction({
  region: 'us-east-1',            // default us-east-1
  memorySizeInMb: 1024,           // 128..10240, default 1024 (AWS_ENV AWS_LAMBDA_FUNCTION_MEMORY_SIZE)
  timeoutInSeconds: 120,          // 1..900, default 120
  architecture: 'x86_64',         // 'x86_64' | 'arm64'
  runtimeMode: 'custom',          // 'custom' -> provided.al2023, 'nodejs22.x' -> managed Node handler
  // transport (pick one):
  endpoint: 'http://127.0.0.1:PORT', credentials: { accessKeyId, secretAccessKey }, // SigV4 REST
  // client: <injected LambdaClient>,     // custom injected client
  // dryRun: true, outDir: '...',         // build zip + manifest only
  functionName: undefined,        // optional override, else deterministic speculateFunctionName()
  roleArn: undefined,
  env: {}, vpcConfig: undefined,
});
```

### Deterministic function name (`speculateFunctionName`)

Pure function of config:

```
hash = sha256("v1|memory=<Mb>|timeout=<sec>|arch=<arch>|region=<region>|runtime=<provided.al2023|nodejs22.x>")[:10]
name = "remotion-render-<hash>"
```

Identical config → identical name; changing memory/timeout/architecture/region/runtime yields a new name (≤ 64 chars, valid Lambda name).

### Runtime modes & deployment zip

`buildLambdaZipBuffer()` produces a **deterministic** zip (fixed 2020-01-01 DOS timestamp, sorted entries, deflate level 9) so the same config + binary always yields the same `CodeSha256`:

```
bootstrap                        0755  provided.al2023 custom runtime entry (execs node runtime.mjs)
bin/remotion-rattle              0755  native Rattle ELF copied from build/remotion-rattle
cloud/lambda/runtime/handler.js        worker handler (chunk / finalize / still / direct)
cloud/lambda/runtime/runtime.mjs       AWS Lambda Runtime API loop
cloud/shared/*.js                      shared worker core, SigV4, S3 client, webhook, scene, cost
index.js                               only for nodejs22.x: exports.handler shim
```

`runtimeMode: 'custom'` → `Runtime: "provided.al2023"`, `Handler: "bootstrap"`.
`runtimeMode: 'nodejs22.x'` → `Runtime: "nodejs22.x"`, `Handler: "index.handler"`.

**ELF architecture safety:** `detectElfArchitecture()` reads the ELF `e_machine` field (offset 18): `62` = x86-64, `183` = AArch64/arm64. `deployFunction` refuses to package an ELF whose architecture differs from the requested `architecture` (no silent `Exec format error`). The repo's `build/remotion-rattle` is a 2.49 MB static x86-64 PIE ELF, so `architecture: 'x86_64'` builds directly; `architecture: 'arm64'` requires a cross-compiled AArch64 Rattle binary (`rattleBinaryPath` / `build_package.mjs --arm64-bin`).

`deployFunction` request shape sent to Lambda `POST /2015-03-31/functions`:

```json
{
  "FunctionName": "remotion-render-…", "Runtime": "provided.al2023", "Role": "arn:aws:iam::…:role/…",
  "Handler": "bootstrap", "Code": { "ZipFile": "<base64 zip>" },
  "Timeout": 120, "MemorySize": 1024, "Architectures": ["x86_64"],
  "Environment": { "Variables": { "REMOTION_RATTLE_RUNTIME_MODE": "custom", … } },
  "Publish": false
}
```

If the function already exists the mock/AWS `409 ResourceConflictException` triggers `UpdateFunctionCode` + `UpdateFunctionConfiguration` (`action: "updated"`). Returns `{ functionName, functionArn, region, architecture, runtime, handler, runtimeMode, codeSha256, codeSize, zipBytes, zipSha256, zipPath, manifestPath, files, rattleBinary, deployed, action }`.

### Packaging CLI

```bash
node cloud/lambda/deploy/build_package.mjs
# -> build/lambda-dist/remotion-rattle-lambda-x86_64.zip (+ manifest)
# -> build/lambda-dist/remotion-rattle-lambda-nodejs22-x86_64.zip (+ manifest)
# -> build/lambda-dist/remotion-rattle-lambda-arm64.manifest.json  (honest error: x86-64 ELF, needs AArch64 binary)
# With a cross-compiled AArch64 binary:
node cloud/lambda/deploy/build_package.mjs --arm64-bin /path/to/arm64/remotion-rattle
```

### IAM (`deploy/iam-policies.json` + `src/iam.js`)

`iam-policies.json` defines `RemotionLambdaFunctionPolicy`, `RemotionLambdaUserPolicy` and `RemotionLambdaTrustPolicy` (`trustPolicy` key) with `${Region}`, `${AccountId}`, `${FunctionName}`, `${RoleName}`, `${SiteBucket}`, `${RenderBucket}`, `${ProgressTableArn}`, `${LogGroupName}` placeholders.

- `lambdaPolicy()` / `userPolicy()` / `trustPolicy()` substitute concrete ARNs; each exported builder is also a JS object exposing its default rendered policy (`lambdaPolicy.Version`, `lambdaPolicy.Statement`).
- Every permission statement has an explicit scoped `Resource` ARN and non-wildcard `Action` (no `Resource: "*"`, no `Action: "*"`).
- Function policy: CloudWatch Logs write on the exact log group, `s3:GetObject` on `sites/*`, `s3:GetObject/PutObject/DeleteObject` on `renders/*`, `s3:ListBucket` scoped by `s3:prefix` condition, `lambda:InvokeFunction` on the renderer function ARN, DynamoDB progress table (dropped when `progressTableArn: ''`).
- User policy: manage renderer function, `iam:PassRole` on the role, upload/delete sites, read logs.

## `deploySite` / `getSites` / `deleteSite`

```js
const site = await deploySite({
  region: 'us-east-1',
  bucketName: 'rattle-sites',
  entryPoint: 'scene.rscene',      // or siteDir: 'path/to/site'
  siteName: undefined,             // default rattle-site-<contentHash[:12]>
  endpoint, credentials,           // S3 SigV4 REST (or storage:, local: true, dryRun: true)
});
// {
//   bucketName, siteName, serveUrl, siteUrl, s3Key: "sites/<siteName>",
//   contentHash, manifest: { schema:"remotion-rattle.site.v1", compositions:[{id,file,width,height,fps,durationInFrames}], files:[…] },
// }
```

Site objects are stored content-addressed under `sites/<siteName>/scene.rscene` + `sites/<siteName>/manifest.json` (+ extra `siteDir` files). With `endpoint` the `serveUrl` is `http://<endpoint>/<bucket>/sites/<siteName>/scene.rscene` (site bucket must be publicly readable under `sites/*` — the local emulator allows anonymous `GET` under `sites/` to mimic this; real S3/CloudFront needs a public-read bucket policy). Without an endpoint `serveUrl` is `s3://<bucket>/sites/...` (worker signs GET). With `local: true` files are copied to `outDir` and `serveUrl` is a local file path. `getSites({bucketName, ...})` lists uploaded manifests; `deleteSite({bucketName, siteName | serveUrl, ...})` deletes the site prefix.

## `renderMediaOnLambda(options)`

```js
const res = await renderMediaOnLambda({
  region, functionName, serveUrl, composition: 'main',
  codec: 'h264',                    // h264 | h265 | vp9
  frameRange: [0, 48],              // half-open [start, end); end clamped to duration; empty -> throws
  framesPerLambda: 30,              // default 30
  maxLambdaConcurrency: 10,         // bound on chunk invocations / emulator worker pool
  concurrency: 1,                   // per-worker frame concurrency metadata
  crf: 18, pixelFormat: 'yuv420p', audioCodec: 'aac', muted: false, privacy: 'private',
  bucketName / s3OutputBucket: 'rattle-renders', s3OutputPrefix: undefined, outName: 'out.mp4',
  webhook: { url, secret, customData }, webhookSecret,
  endpoint, credentials,            // or emulator / invokeWorker / client
});
// returns immediately:
// { renderId, bucketName, region, functionName, expectedChunks, chunks, framesPerLambda, frameRange, …,
//   waitForCompletion() /* non-enumerable */, wait() }
```

**Validation:** non-empty `serveUrl`/`composition`/`bucketName`/`functionName`; positive integer `framesPerLambda`, `maxLambdaConcurrency`, `concurrency`; `crf` 0..51; supported codec; `frameRange` `[start, end]` integers with `start < end`, clamped to `[0, durationInFrames]`; empty after clamping throws. Scene metadata is read from `serveUrl` (http/https, `s3://`, local path) via `parseSceneConfig(CONFIG w h fps duration)`.

**Chunk partitioning (pure, deterministic):**

```
len        = end - start
chunkCount = ceil(len / framesPerLambda)
base       = floor(len / chunkCount); remainder = len % chunkCount
chunk i    = base + (i < remainder ? 1 : 0) contiguous frames
```

For 48 frames and `framesPerLambda: 12` → 4 chunks `[0,12) [12,24) [24,36) [36,48)`.

**Dispatch:** writes `renders/<renderId>/render.json`, then invokes async Lambda (`X-Amz-Invocation-Type: Event`, SigV4 POST `/2015-03-31/functions/<fn>/invocations`) per chunk with payload `{ type: 'chunk', renderId, bucketName, s3Bucket, serveUrl, composition, codec, chunkIndex, start, end, frames, maxLambdaConcurrency, … }`. Local/test options: `emulator` from `startLambdaEmulator()` (dispatches through the same SigV4 Lambda Invoke HTTP endpoint into the emulator pool), `invokeWorker(payload)` (direct function calls bounded by `maxLambdaConcurrency`), or `client.invoke`.

**Worker (`runtime/handler.js` + `shared/worker-core.js`):** checks cancel marker → reads scene (HTTP/S3) → runs native `RENDER raw start end` fed to `ffmpeg -nostdin ... libx264 ... -bf 0` → validates raw byte count `frames * w * h * 3` → uploads `renders/<id>/chunks/chunk_<idx>_<start>_<end>.mp4` → writes `renders/<id>/chunks/<idx>.json` (`sha256` chunk MP4, `rawSha256` raw RGB stream, `bytes`, `durationMs`, `costPerWorker`). The **last** chunk to finish acquires `renders/<id>/finalize.lock` (`If-None-Match: *`) and finalizes: downloads chunk MP4s, ffmpeg concat demuxer `-f concat -safe 0 -i list.txt -c copy`, renders audio with native `RENDER audio` and muxes AAC unless `muted`, uploads final `renders/<id>/<outName>` (`renders/<id>/out.mp4`), writes `renders/<id>/progress.json` (`done: true, overallProgress: 1, outputFile: "s3://<bucket>/renders/<id>/out.mp4"`), sends the signed webhook.

`runtimeMode: 'custom'` uses `runtime/bootstrap` → `node runtime.mjs`, which polls `GET http://$AWS_LAMBDA_RUNTIME_API/2018-06-01/runtime/invocation/next` (with `Accept: application/json`), calls the handler and POSTs JSON to `/invocation/<requestId>/response` or `/invocation/<requestId>/error` with header `Lambda-Runtime-Function-Error-Type`.

## `getRenderProgress` / `waitForCompletion` / `cancelRender` / `deleteRender`

`getRenderProgress({ renderId, bucketName | s3OutputBucket, region, endpoint, credentials, storage })` merges `render.json`, chunk result JSONs, `progress.json`, `cancel.json` and `errors/*.json` into a Remotion-shaped snapshot:

```
renderId, bucketName, region, functionName, composition, codec,
overallProgress, progress (alias), renderedFrames, encodedFrames,
done, cancelled, fatalErrorEncountered, errors: [{message, chunkIndex, at}],
frameRange, durationInFrames, width, height, fps, framesPerLambda,
expectedChunks, chunksCompleted, chunks: [{index,start,end,frames,sha256,rawSha256,…}],
lambdasInvoked, estimatedTimeRemainingInSeconds, timeToFinishInSeconds,
outputFile (null until done; "s3://bucket/renders/<id>/out.mp4" when done),
outputKey, doneAt, startedAt, timeToCancelInMs, cancelledAt,
webhook: { delivered, statusCode, attempts, error } | null,
cost: { accruedSoFarInUsd, estimatedTotalInUsd, currency }
```

`overallProgress` is monotonic (completed frames / requested frames, capped at 0.99 until finalize writes `done: true` → 1).

`waitForCompletion({ renderId, bucketName, ... , pollIntervalMs=100, timeoutMs=180000, onProgress })` resolves when `done || fatalErrorEncountered || cancelled`. The object returned by `renderMediaOnLambda` exposes non-enumerable `waitForCompletion()` and `wait()` methods bound to the same options.

`cancelRender({ renderId, bucketName, ... })` writes `renders/<renderId>/cancel.json` with `timeToCancelInMs` (unless already done → `{ cancelled: false, alreadyDone: true }`). Workers poll this marker (~200 ms) before/during (child processes are killed on abort)/after rendering; cancelled chunks write nothing and return `{ ok: true, skipped: true, cancelled: true }`; finalize re-checks the marker before upload and before sending the success webhook, so a cancelled render reports `cancelled: true, done: false, fatalErrorEncountered: false, outputFile: null` and emits **no** `success` webhook.

`deleteRender({ renderId, bucketName, ... })` cancels first when the render is not done, deletes `render.json` first (so in-flight workers cannot resurrect artifacts), then deletes all chunk/error/progress/final objects and the cancel marker last.

## `renderStillOnLambda(options)`

Renders a single frame (`frame`, default 0) to `renders/<renderId>/still.png|jpg` via synchronous Lambda invoke (`InvocationType: RequestResponse`) or `invokeWorker`; returns `{ renderId, outputFile, outputKey, url, width, height, bytes, sha256, progress }` and writes `progress.json` with `done: true, renderedFrames: 1, overallProgress: 1`.

## Webhooks (HMAC-SHA256, Remotion-compatible)

Canonical format:

- Event body: UTF-8 `JSON.stringify({ type: "success" | "error", payload: { … } })`
- Signature: lowercase hex HMAC-SHA256 with key = `webhook.secret` (or top-level `webhookSecret`) over the exact body bytes
- Header: `x-remotion-signature: <hex>`
- Success payload: `{ renderId, bucketName, storageKind, region, functionName, composition, outputFile, outputKey, overallProgress: 1, renderedFrames, encodedFrames, durationInFrames, customData, deleteAfter }`
- Error payload: `{ renderId, bucketName, region, functionName, composition, fatalErrorEncountered: true, errors: [{message}], customData }`

Helpers: `createWebhookSignature(bodyOrPayload, secret)`, `signWebhook({ payload, secret })` → `{ header, signature, headers, body }`, `verifyWebhook({ body | payload, signature | headers, secret })` (constant-time `crypto.timingSafeEqual` on equal-length buffers, case-insensitive hex), `sendWebhook({ url, secret, event })` → `{ delivered, statusCode, attempts, error, signature }` with 5 s timeout, up to 3 attempts, linear backoff, never throwing. Delivery status is persisted in `progress.json` as `webhook`. A `success` webhook is never sent for cancelled or failed renders (an `error` webhook is sent on fatal finalize errors when configured).

## Cost estimation

Unit prices (USD, `PRICING`):

| Item | Price |
|---|---|
| Lambda x86_64 | `$0.0000166667` per GB-second |
| Lambda arm64 | `$0.0000133334` per GB-second |
| Lambda requests | `$0.20` per 1M requests |
| S3 PUT / GET | `$0.005` / `$0.0004` per 1000 requests |
| S3 storage | `$0.023` per GB-month |

`estimatePrice({ memorySizeInMb, timeoutInSeconds, expectedChunks, averageChunkDurationMs, architecture, s3PutCount, s3GetCount, storageBytes, storageSeconds })` returns `{ currency, lambdaUsd, s3Usd, totalUsd, estimatedTotalInUsd, breakdown }`. `lambdaComputeCost({ memorySizeInMb, durationMs, architecture })` returns per-worker actual cost. `getRenderProgress().cost.accruedSoFarInUsd` sums completed chunk GB-seconds (+ S3 request estimate); `estimatedTotalInUsd` extrapolates by average chunk cost × expected chunks (positive and scaling with memory, duration and worker count).

## Local emulator (`startLambdaEmulator`)

```js
const emu = await startLambdaEmulator({ credentials: { accessKeyId: 'test', secretAccessKey: 'test' } });
const fn = await deployFunction({ region: 'us-east-1', endpoint: emu.url, credentials: emu.credentials });
const site = await deploySite({ bucketName: 'rattle-sites', entryPoint: 'scene.rscene', endpoint: emu.url, credentials: emu.credentials });
const res = await renderMediaOnLambda({
  region: 'us-east-1', functionName: fn.functionName, serveUrl: site.serveUrl, composition: 'main',
  framesPerLambda: 12, maxLambdaConcurrency: 4, bucketName: 'rattle-renders', endpoint: emu.url, credentials: emu.credentials,
});
const progress = await res.waitForCompletion();
await emu.close();
```

The emulator is one local HTTP server implementing S3 (path-style PUT/GET/HEAD/DELETE/ListObjectsV2 + conditional `If-None-Match: *`), Lambda (CreateFunction, UpdateFunctionCode, UpdateFunctionConfiguration, GetFunctionConfiguration, Invoke Event/RequestResponse) and a subset of DynamoDB — every request must carry a valid SigV4 signature (re-verified from raw bytes, 403 on mismatch). Lambda invocations run the real `runtime/handler.js` in-process in a concurrency-bounded queue honouring `payload.maxLambdaConcurrency`.

Run tests: `node cloud/tests/run_cloud_tests.mjs` (see `cloud/tests` for the full offline suite).
