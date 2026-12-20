# `cloud/shared`

Internal shared runtime + test infrastructure for `@remotion-rattle/lambda` and `@remotion-rattle/cloudrun` (not a published package).

| File | Purpose |
|---|---|
| `http.js` | zero-dependency HTTP(S) client (`agent: false`, timeouts, abort signals) |
| `sigv4.js` | AWS Signature Version 4 signing + verification (raw wire canonicalisation, constant-time compare) |
| `validate.js` | descriptive input validators shared by both control planes |
| `storage-base.js` | common object-storage interface (`putObject/getObject/headObject/deleteObject/listObjects`, `NOT_FOUND` / `PRECONDITION_FAILED` errors) |
| `s3-client.js` | `S3Storage`: SigV4 REST S3 client (real AWS path/virtual-host style or emulator/MinIO endpoint) |
| `gcs-client.js` | `parseGsUri`/`formatGsUri`, `LocalGcsStorage` (filesystem emulation), `GcsStorage` (GCS JSON API + metadata token) |
| `scene.js` | `.rscene` `CONFIG` parsing and scene source resolution (http/s3/gs/file/local) |
| `chunking.js` | deterministic balanced chunk partitioning + `frameRange` validation/clamping |
| `cost.js` | documented AWS Lambda / S3 / Cloud Run unit prices + `estimatePrice`, `lambdaComputeCost` |
| `webhook.js` | HMAC-SHA256 webhook signing / constant-time verification / retrying HTTP delivery |
| `worker-core.js` | shared worker: native Rattle + ffmpeg chunk encode, still, audio, finalize (concat `-c copy` + mux), cancel polling, progress writes |
| `progress.js` | Remotion-shaped progress aggregation from render/chunk/progress/cancel/error objects |
| `zip.js` | deterministic ZIP writer (fixed 2020-01-01 timestamps, Unix modes, CRC32) |
| `emulators/aws-emulator.js` | local S3 + Lambda + DynamoDB HTTP emulator with SigV4 verification + concurrency-bounded invocation pool |
| `emulators/runtime-api.js` | mock AWS Lambda Runtime API (`/invocation/next`, `/response`, `/error`) |
| `emulators/webhook-receiver.js` | webhook receiver recording raw bodies/signatures (supports forced failures for retry tests) |
| `emulators/cloudrun-admin-emulator.js` | mock Cloud Run Admin API v2 server with bearer token validation |

All shared files are bundled into the Lambda deployment zip under `cloud/shared/` so `runtime/handler.js` and `runtime.mjs` resolve them with the same relative paths as in the repository.
