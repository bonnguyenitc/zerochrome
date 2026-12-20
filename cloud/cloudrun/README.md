# `@remotion-rattle/cloudrun`

Remotion-compatible Google Cloud Run control plane, container renderer service, GCS storage abstraction (including offline filesystem GCS emulation), Dockerfile/cloudbuild config and HMAC webhooks for rendering `.rscene` compositions with the native **Rattle** engine.

Zero runtime dependencies (Node >= 18 built-ins only).

> **Safety:** real GCP deployment is opt-in. `deployService` refuses to call the live Cloud Run Admin API without an explicit OAuth bearer token (`accessToken` / `getAuthToken()` / `GOOGLE_OAUTH_ACCESS_TOKEN`); tests use a local mock Admin API endpoint + local filesystem GCS emulation. No `gcloud` auth or real GCP call is performed by tests.

## Exports (`src/index.js`, types in `src/index.d.ts`)

| Area | Exports |
|---|---|
| Deployment | `deployService`, `speculateServiceName`, `normalizeServiceConfig`, `buildServiceRequest`, `deploySite`, `getSites`, `deleteSite` |
| Rendering | `renderMediaOnCloudrun`, `renderStillOnCloudrun`, `getRenderProgress`, `fetchCloudRunProgress`, `waitForCompletion`, `cancelRender`, `deleteRender` |
| Webhooks | `signWebhook`, `createWebhookSignature`, `verifyWebhook`, `verifyCloudrunWebhook` (alias), `sendWebhook`, `WEBHOOK_SIGNATURE_HEADER` |
| GCS | `parseGsUri`, `formatGsUri`, `LocalGcsStorage`, `GcsStorage`, `resolveGcsStorage` |
| Helpers | `splitFrameRange`, `resolveFrameRange`, `parseSceneConfig`, `readSceneText`, `estimatePrice` |
| Constants | `DEFAULT_REGION` (`us-central1`), `DEFAULT_CPU` (`"2"`), `DEFAULT_MEMORY` (`"4Gi"`), `DEFAULT_CONCURRENCY` (`1`), `DEFAULT_TIMEOUT_IN_SECONDS` (`300`), `DEFAULT_FRAMES_PER_CLOUDRUN` (`30`), `SUPPORTED_GPU_TYPES` |

## `deployService(options)`

```js
const svc = await deployService({
  projectId: 'my-project',          // or GOOGLE_CLOUD_PROJECT / GCLOUD_PROJECT
  region: 'us-central1',            // default us-central1
  serviceName: undefined,           // default speculateServiceName(), Cloud Run regex ^[a-z]([a-z0-9-]{0,47}[a-z0-9])?$
  image: undefined,                 // default <region>-docker.pkg.dev/<project>/remotion-rattle/remotion-rattle-cloudrun:latest
  cpu: 2,                           // "2" (number or numeric string)
  memory: '4Gi',                    // "4Gi" / "512Mi" string, or number of MiB
  concurrency: 1,                   // maxInstanceRequestConcurrency
  timeoutInSeconds: 300,            // 1..3600 -> "<n>s"
  minInstances: 0, maxInstances: 2,
  serviceAccount: 'svc@my-project.iam.gserviceaccount.com',
  gpu: { enabled: true, type: 'nvidia-l4', count: 1 },
  env: { KEY: 'value' },
  endpoint: 'https://run.googleapis.com', // override (local mock http://127.0.0.1:PORT)
  accessToken: '…',                 // or getAuthToken: async () => '…'
  // dryRun: true, outDir: '…'      // write service.json + deploy-request.json + cloudbuild.yaml, no API call
});
// { serviceName, serviceId (short name), fullServiceName / resourceName ("projects/…/services/<name>"),
//   region, projectId, image, cpu, memory, concurrency, timeoutInSeconds,
//   minInstances, maxInstances, gpu, request, uri, serviceUrl, revision, latestReadyRevision, deployed, dryRun }
```

Sends Cloud Run Admin API v2 `POST /v2/projects/<project>/locations/<region>/services?serviceId=<name>` with `Authorization: Bearer <token>`; a `409` retries via `PATCH /v2/projects/<project>/locations/<region>/services/<name>` (`action: 'updated'`). `speculateServiceName()` is deterministic: `remotion-rattle-<sha256("v1|service=…|region=…|cpu=…|memory=…|gpu=…")[:8]>`.

### Cloud Run v2 Service JSON mapping

| Field | Where |
|---|---|
| container image | `template.containers[0].image` |
| CPU | `template.containers[0].resources.limits.cpu` (string, e.g. `"2"`) |
| memory | `template.containers[0].resources.limits.memory` (e.g. `"4Gi"`) |
| port | `template.containers[0].ports[0].containerPort` = 8080 |
| env | `template.containers[0].env` = `[{name, value}]` |
| request concurrency | `template.maxInstanceRequestConcurrency` |
| timeout | `template.timeout` = `"<seconds>s"` |
| autoscaling | `template.scaling.minInstanceCount` / `maxInstanceCount` |
| runtime service account | `template.serviceAccount` |
| ingress | `ingress` (`INGRESS_TRAFFIC_ALL`) |

### GPU mapping (`gpu.enabled: true`)

```
template.containers[0].resources.limits["nvidia.com/gpu"]   = "1"          (count, must be 1)
template.nodeSelector["run.googleapis.com/accelerator"]     = "nvidia-l4"  (or "nvidia-rtx-pro-6000")
template.annotations["run.googleapis.com/accelerator"]      = "nvidia-l4"
template.annotations["run.googleapis.com/gpu-type"]         = "nvidia-l4"
template.containers[0].env += { name: "NVIDIA_DRIVER_CAPABILITIES", value: "compute,utility" }
```

`nodeSelector["run.googleapis.com/accelerator"]` is the Cloud Run v2 REST field gcloud maps from `--gpu`; the same key plus `run.googleapis.com/gpu-type` are also emitted as revision template annotations for Knative-era tooling compatibility. When `gpu.enabled` is false/absent, none of these fields or env vars are emitted. Cloud Run L4 GPUs require ≥ 4 CPU and ≥ 16 GiB memory and `maxInstanceCount <= 3` on real GCP — values are passed through (not silently clamped). Cloud Run injects NVIDIA drivers; no driver install is needed in the image.

## `deploySite` (GCS)

```js
const site = await deploySite({ gcsBucket: 'test-bucket', entryPoint: 'scene.rscene', localGcsDir: '/tmp/gcs-root' });
// { gcsBucket, bucketName, siteName, serveUrl: "gs://test-bucket/sites/<siteName>/scene.rscene",
//   gcsUri, gcsKey: "sites/<siteName>", contentHash, manifest, files, uploaded }
```

Site objects live under `gs://<bucket>/sites/<siteName>/scene.rscene` + `manifest.json` (+ extra `siteDir` files). Storage backend selection (`resolveGcsStorage`): injected `storage`/`gcsClient` → `localGcsDir` (`LocalGcsStorage`, filesystem emulation) → `GcsStorage` (GCS JSON API with bearer token from `token`/`getToken`/`GCS_ACCESS_TOKEN`/`GOOGLE_OAUTH_ACCESS_TOKEN` or GCP metadata server). `getSites` / `deleteSite` mirror the Lambda package.

## `renderMediaOnCloudrun(options)`

```js
const res = await renderMediaOnCloudrun({
  serviceUrl: 'https://<service>-…a.run.app',   // or cloudRunUri; local emulator http://127.0.0.1:PORT
  region: 'us-central1',
  input: site.serveUrl,                // or serveUrl; gs://, http(s), local path
  composition: 'main',
  codec: 'h264',                       // h264 | h265 | vp9
  frameRange: [0, 48],                 // half-open; clamped; empty throws
  framesPerCloudRun: 30,               // chunk size (default 30; alias framesPerLambda)
  concurrency: 4,                      // max in-flight chunk HTTP requests (alias maxConcurrency)
  crf: 18, pixelFormat: 'yuv420p', audioCodec: 'aac', muted: false, privacy: 'private',
  gcsBucket: 'test-bucket', localGcsDir: '/tmp/gcs-root',   // GCS storage access
  getAuthToken: async () => 'id-token',                      // or accessToken
  webhook: { url, secret, customData }, webhookSecret,
});
// returns immediately: { renderId, bucketName, gcsBucket, region, serviceUrl, expectedChunks, chunks,
//   framesPerCloudRun, frameRange, durationInFrames, waitForCompletion() /* non-enumerable */, wait() }
```

1. Validates inputs, reads `CONFIG` from `input`, partitions deterministically (same algorithm as `@remotion-rattle/lambda`: `ceil(len/framesPerCloudRun)` balanced contiguous chunks), writes `renders/<renderId>/render.json` to GCS.
2. Fans out HTTP `POST <serviceUrl>/render` (chunk worker endpoint) with `Authorization: Bearer <token>` (injected via `getAuthToken()` / `accessToken`; omitted only for local 127.0.0.1 emulators when no token is supplied — non-local URLs without a token are rejected). Concurrency is bounded by `concurrency`; the dispatch loop checks the cancel marker before/after acquiring a slot, so cancelling stops further chunk requests.
3. The Cloud Run service (`service-server.mjs`) runs the shared worker core: native `RENDER raw start end` → ffmpeg chunk MP4 → GCS upload → chunk result JSON; the last chunk auto-finalizes (concat `-c copy` + audio mux + final upload + signed webhook).

### `service-server.mjs` endpoints

| Endpoint | Description |
|---|---|
| `GET /healthz` | liveness (no auth) |
| `POST /render` | `{ type: "chunk" \| "still" \| "finalize", renderId, bucketName, chunkIndex, start, end, serveUrl, codec, crf, … }` |
| `GET /progress?renderId=&bucketName=` | Remotion-shaped progress snapshot |
| `POST /cancel` | `{ renderId, bucketName }` → writes `renders/<id>/cancel.json` |

Auth: when `authToken` option (or `AUTH_TOKEN` env) is configured, all endpoints except `/healthz` require `Authorization: Bearer <token>` (constant-time compare) and return `401` otherwise. Runs locally on `127.0.0.1` ephemeral ports for tests and inside the container on `$HOST:$PORT` (`HOST=0.0.0.0`, `PORT=8080`).

### `getRenderProgress` / `waitForCompletion` / `cancelRender` / `deleteRender`

Same Remotion-shaped progress object as `@remotion-rattle/lambda` (`overallProgress`, `progress`, `renderedFrames`, `encodedFrames`, `done`, `cancelled`, `fatalErrorEncountered`, `errors`, `outputFile`, `chunksCompleted`, `chunks`, `lambdasInvoked`, `estimatedTimeRemainingInSeconds`, `timeToFinishInSeconds`, `doneAt`, `startedAt`, `timeToCancelInMs`, `webhook`, `cost`). `outputFile` is a `gs://<bucket>/renders/<id>/out.mp4` URI once done (null before).

- Storage-backed mode: pass `gcsBucket`/`bucketName` + `localGcsDir` (or `storage`/`gcsClient`/live GCS) to read `renders/<id>/{render.json,chunks/*.json,progress.json,cancel.json,errors/*.json}` directly. With `localGcsDir`, progress also exposes `localPath` (filesystem path of the `gs://` output object) for local verification while `outputFile` stays a `gs://` URI.
- Service mode: pass `serviceUrl` (+ token) with no local storage → calls `GET <serviceUrl>/progress`; `cancelRender` posts to `<serviceUrl>/cancel`.
- `waitForCompletion` resolves on `done || fatalErrorEncountered || cancelled`.
- `cancelRender` writes `renders/<id>/cancel.json` (unless done) with `timeToCancelInMs`; client dispatch loop + service worker (polling ~200 ms, killing ffmpeg/rattle on abort) stop remaining chunks; no `success` webhook is sent for cancelled renders; `cancelled: true, done: false, fatalErrorEncountered: false, outputFile: null`.
- `deleteRender` cancels in-progress renders first, deletes `render.json` first (prevents in-flight resurrection), then all remaining GCS objects under `renders/<id>/` (and cancel marker last).

## `renderStillOnCloudrun(options)`

Same options minus chunking, plus `frame` (default 0) and `imageFormat`/`codec` (`png` | `jpeg`). Posts `{ type: "still", … }` to `<serviceUrl>/render`, writes `renders/<id>/still.png` (+ progress `done: true`), returns `{ renderId, outputFile: "gs://<bucket>/renders/<id>/still.png", url, width, height, bytes, sha256, progress }`.

## Webhooks

Identical canonical HMAC-SHA256 format as `@remotion-rattle/lambda`: header `x-remotion-signature: <hex HMAC-SHA256(secret, JSON.stringify(event))>`, event `{ type: "success" | "error", payload: { renderId, bucketName, storageKind: "gcs", serviceName, outputFile: "gs://…", customData, … } }`. Use `verifyCloudrunWebhook({ body, signature, secret })` (alias of `verifyWebhook`, constant-time). Delivery uses 5 s timeout, 3 attempts with backoff; status persisted in `progress.json` `webhook`.

## Container image (`Dockerfile`, `.dockerignore`, `cloudbuild.yaml`)

Build context is the **repository root**:

```bash
docker build -f cloud/cloudrun/Dockerfile -t remotion-rattle-cloudrun .
docker run --rm -p 8080:8080 -e LOCAL_GCS_DIR=/tmp/gcs -v /tmp/gcs:/tmp/gcs remotion-rattle-cloudrun
```

- `FROM debian:bookworm-slim`; `apt-get install -y --no-install-recommends ffmpeg nodejs ca-certificates`.
- Copies `build/remotion-rattle` (static PIE x86-64 ELF with **no `PT_INTERP`** — verified by reading the ELF program headers) to `/app/bin/remotion-rattle` (mode 0755), `cloud/shared`, `cloud/cloudrun/service-server.mjs`, `cloud/cloudrun/src`, `cloud/cloudrun/package.json`.
- Non-root `USER 10001`; `EXPOSE 8080`; `HEALTHCHECK` hits `/healthz`; `CMD ["node", "/app/cloud/cloudrun/service-server.mjs"]`.
- Env: `PORT=8080`, `HOST=0.0.0.0`, `REMOTION_RATTLE_BIN=/app/bin/remotion-rattle`, `REMOTION_WORK_ROOT=/tmp/rattle-work`; optional `AUTH_TOKEN` (enables bearer check), `LOCAL_GCS_DIR` (filesystem GCS for local runs; unset on real Cloud Run → GCS JSON API + metadata token).
- `.dockerignore` (and BuildKit `Dockerfile.dockerignore`) exclude repo directories not needed by the image (only `build/remotion-rattle` + `cloud/shared` + `cloud/cloudrun` are kept).
- `cloudbuild.yaml` is a ready template (build → push to Artifact Registry → `gcloud run deploy` with `--allow-unauthenticated=false --no-cpu-throttling`). Not executed by tests.

(Debian bookworm ships Node.js 18; the JS uses only Node >= 18 built-ins and no global `fetch`.)

## Local emulation & tests

Cloud Run Admin API mock: `cloud/shared/emulators/cloudrun-admin-emulator.js` (validates bearer token, records request bodies). Local renderer service: `createCloudRunService({ host: '127.0.0.1', port: 0, authToken, localGcsDir })`; GCS emulation: `localGcsDir/<bucket>/<key>` filesystem layout. Full offline test suite: `node cloud/tests/run_cloud_tests.mjs` (from repo root).
