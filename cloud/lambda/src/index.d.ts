// Type definitions for @remotion-rattle/lambda

export interface AwsCredentials {
  accessKeyId: string;
  secretAccessKey: string;
  sessionToken?: string;
}

export interface TransportOptions {
  region?: string;
  /** Explicit S3/Lambda endpoint override (e.g. local emulator http://127.0.0.1:PORT). */
  endpoint?: string;
  emulatorUrl?: string;
  credentials?: AwsCredentials;
  storage?: S3Storage;
  forcePathStyle?: boolean;
  /** Local Lambda emulator handle from startLambdaEmulator(). */
  emulator?: LambdaEmulator | { url?: string; credentials?: AwsCredentials; invokeWorker?: InvokeWorker };
  /** Injected async Lambda client ({ createFunction, updateFunctionCode, ... }). */
  client?: AnyLambdaClient;
  /** Direct worker invocation hook (local emulator mode). */
  invokeWorker?: InvokeWorker;
}

export type InvokeWorker = (payload: Record<string, any>) => Promise<any>;
export type AnyLambdaClient = {
  createFunction?: (payload: any) => Promise<any>;
  updateFunctionCode?: (opts: any) => Promise<any>;
  updateFunctionConfiguration?: (opts: any) => Promise<any>;
  getFunctionConfiguration?: (name: string) => Promise<any>;
  invoke?: (opts: { functionName: string; payload: any; invocationType?: 'Event' | 'RequestResponse' }) => Promise<any>;
};

export type Architecture = 'x86_64' | 'arm64';
export type RuntimeMode = 'custom' | 'nodejs22.x';

export interface SpeculateFunctionNameOptions {
  memorySizeInMb?: number;
  timeoutInSeconds?: number;
  architecture?: Architecture;
  region?: string;
  runtimeMode?: RuntimeMode;
}

/** Deterministic `remotion-render-<sha256(config)[:10]>` function name. */
export function speculateFunctionName(options?: SpeculateFunctionNameOptions): string;

export interface DeployFunctionOptions extends TransportOptions {
  memorySizeInMb?: number;
  timeoutInSeconds?: number;
  architecture?: Architecture;
  runtimeMode?: RuntimeMode;
  functionName?: string;
  roleArn?: string;
  accountId?: string;
  vpcConfig?: Record<string, any>;
  env?: Record<string, string>;
  description?: string;
  rattleBinaryPath?: string;
  rattleBinary?: Buffer;
  /** Build zip + manifest locally without calling AWS. */
  dryRun?: boolean;
  outDir?: string;
  manifestPath?: string;
}

export interface DeployFunctionResult {
  functionName: string;
  functionArn: string;
  region: string;
  architecture: Architecture;
  runtime: 'provided.al2023' | 'nodejs22.x';
  handler: 'bootstrap' | 'index.handler';
  runtimeMode: RuntimeMode;
  memorySizeInMb: number;
  timeoutInSeconds: number;
  codeSha256: string;
  codeSize: number;
  zipBytes: number;
  zipSha256: string;
  zipPath: string | null;
  manifestPath: string | null;
  files: string[];
  rattleBinary: { path: string | null; bytes: number; sha256: string; eMachine: number; architecture: string; bits: 32 | 64; endian: string };
  deployed: boolean;
  action: 'created' | 'updated' | 'dry-run';
  lambda: Record<string, any> | null;
}

export function deployFunction(options?: DeployFunctionOptions): Promise<DeployFunctionResult>;

export interface DeploySiteOptions extends TransportOptions {
  bucketName: string;
  entryPoint?: string;
  siteDir?: string;
  siteName?: string;
  compositionId?: string;
  /** Copy site locally and return a local file serveUrl. */
  local?: boolean;
  outDir?: string;
  dryRun?: boolean;
}

export interface SiteManifest {
  schema: 'remotion-rattle.site.v1';
  siteName: string;
  contentHash: string;
  createdAt: string;
  scene: string;
  compositionId: string;
  compositions: Array<{ id: string; file: string; width: number; height: number; fps: number; durationInFrames: number }>;
  files: Array<{ path: string; bytes: number; sha256: string }>;
}

export interface DeploySiteResult {
  bucketName: string;
  siteName: string;
  serveUrl: string;
  siteUrl: string;
  s3Key: string;
  contentHash: string;
  manifest: SiteManifest;
  files: SiteManifest['files'];
  uploaded: boolean;
  local?: boolean;
  localDir?: string;
  localPath?: string;
  dryRun?: boolean;
}

export function deploySite(options: DeploySiteOptions): Promise<DeploySiteResult>;
export function getSites(options: TransportOptions & { bucketName: string }): Promise<Array<{ bucketName: string; siteName: string; serveUrl: string; siteUrl: string; s3Key: string; contentHash: string | null; manifest: SiteManifest }>>;
export function deleteSite(options: TransportOptions & { bucketName: string; siteName?: string; serveUrl?: string }): Promise<{ bucketName: string; siteName: string; deleted: number; keys: string[] }>;

export interface WebhookOptions {
  url: string;
  secret?: string;
  customData?: any;
}

export interface RenderMediaOnLambdaOptions extends TransportOptions {
  functionName: string;
  serveUrl: string;
  composition: string;
  codec?: 'h264' | 'h265' | 'vp9' | string;
  inputProps?: Record<string, any>;
  /** Half-open frame range [start, end]; end is clamped to durationInFrames. */
  frameRange?: [number, number];
  framesPerLambda?: number;
  concurrency?: number;
  maxLambdaConcurrency?: number;
  maxConcurrency?: number;
  crf?: number;
  imageFormat?: string;
  pixelFormat?: string;
  audioCodec?: string;
  muted?: boolean;
  privacy?: 'public' | 'private';
  outName?: string;
  s3OutputBucket?: string;
  bucketName?: string;
  s3OutputPrefix?: string;
  webhook?: WebhookOptions;
  webhookSecret?: string;
  deleteAfter?: string | null;
  downloadBehavior?: any;
  memorySizeInMb?: number;
  timeoutInSeconds?: number;
  architecture?: Architecture;
}

export interface ChunkSpec {
  index: number;
  start: number;
  end: number;
  frames: number;
}

export interface RenderMediaOnLambdaResult {
  renderId: string;
  bucketName: string;
  region: string;
  functionName: string;
  composition: string;
  codec: string;
  expectedChunks: number;
  framesPerLambda: number;
  maxLambdaConcurrency: number;
  frameRange: [number, number];
  durationInFrames: number;
  chunks: ChunkSpec[];
  serveUrl: string;
  startedAt: string;
  /** Convenience non-enumerable promise helper (also exported as waitForCompletion). */
  waitForCompletion(waitOptions?: WaitForCompletionOptions): Promise<RenderProgress>;
  wait(waitOptions?: WaitForCompletionOptions): Promise<RenderProgress>;
}

export function renderMediaOnLambda(options: RenderMediaOnLambdaOptions): Promise<RenderMediaOnLambdaResult>;

export interface RenderStillOnLambdaOptions extends TransportOptions {
  functionName: string;
  serveUrl: string;
  composition: string;
  frame?: number;
  imageFormat?: 'png' | 'jpeg' | 'jpg';
  codec?: 'png' | 'jpeg' | 'jpg';
  bucketName?: string;
  s3OutputBucket?: string;
  memorySizeInMb?: number;
  timeoutInSeconds?: number;
  architecture?: Architecture;
  privacy?: 'public' | 'private';
}

export interface RenderStillOnLambdaResult {
  renderId: string;
  bucketName: string;
  region: string;
  functionName: string;
  composition: string;
  frame: number;
  imageFormat: 'png' | 'jpeg';
  outputFile: string;
  outputKey: string;
  url: string;
  width: number;
  height: number;
  bytes: number;
  sha256: string;
  progress: RenderProgress;
}

export function renderStillOnLambda(options: RenderStillOnLambdaOptions): Promise<RenderStillOnLambdaResult>;

export interface RenderProgress {
  renderId: string;
  bucketName: string;
  region: string | null;
  functionName: string | null;
  composition: string | null;
  codec: string | null;
  overallProgress: number;
  progress: number;
  renderedFrames: number;
  encodedFrames: number;
  done: boolean;
  cancelled: boolean;
  fatalErrorEncountered: boolean;
  errors: Array<{ message: string; chunkIndex?: number | null; at?: string | null }>;
  frameRange: [number, number];
  durationInFrames: number;
  width: number | null;
  height: number | null;
  fps: number | null;
  framesPerLambda: number | null;
  expectedChunks: number;
  chunksCompleted: number;
  chunks: Array<{ index: number; start: number; end: number; frames: number; done: boolean; outputKey: string | null; sha256: string | null; rawSha256: string | null; bytes: number | null; durationMs: number | null }>;
  lambdasInvoked: number;
  estimatedTimeRemainingInSeconds: number | null;
  timeToFinishInSeconds: number | null;
  outputFile: string | null;
  outputKey: string | null;
  doneAt: string | null;
  startedAt: string | null;
  timeToCancelInMs: number | null;
  cancelledAt: string | null;
  webhook: { delivered: boolean; statusCode: number | null; attempts: number; error: string | null } | null;
  cost: { accruedSoFarInUsd: number; estimatedTotalInUsd: number; currency: string };
}

export interface WaitForCompletionOptions extends TransportOptions {
  renderId: string;
  bucketName?: string;
  s3OutputBucket?: string;
  pollIntervalMs?: number;
  timeoutMs?: number;
  onProgress?: (progress: RenderProgress) => void;
}

export function getRenderProgress(options: TransportOptions & { renderId: string; bucketName?: string; s3OutputBucket?: string }): Promise<RenderProgress>;
export function waitForCompletion(options: WaitForCompletionOptions): Promise<RenderProgress>;
export function cancelRender(options: TransportOptions & { renderId: string; bucketName?: string; s3OutputBucket?: string }): Promise<{ renderId: string; bucketName: string; cancelled: boolean; cancelledAt?: string | null; timeToCancelInMs: number | null; alreadyDone?: boolean; alreadyCancelled?: boolean; reason?: string }>;
export function deleteRender(options: TransportOptions & { renderId: string; bucketName?: string; s3OutputBucket?: string }): Promise<{ renderId: string; bucketName: string; cancelled: boolean; deleted: number; keys: string[] }>;

// Webhooks
export interface SignedWebhook {
  header: string;
  signature: string;
  headers: Record<string, string>;
  body: string;
}
export function createWebhookSignature(bodyOrPayload: string | Buffer | object, secret: string): string;
export function signWebhook(opts: { payload: string | Buffer | object; secret: string }): SignedWebhook;
export function verifyWebhook(opts: { body?: string | Buffer; payload?: string | Buffer | object; signature?: string; headers?: Record<string, any>; secret: string }): boolean;
export function sendWebhook(opts: { url: string; secret?: string | null; event: { type: 'success' | 'error'; payload: Record<string, any> }; timeoutMs?: number; maxAttempts?: number; backoffMs?: number }): Promise<{ delivered: boolean; statusCode: number | null; attempts: number; error: string | null; signature: string | null }>;
export const WEBHOOK_SIGNATURE_HEADER: string;

// Cost
export const PRICING: Record<string, any>;
export function lambdaComputeCost(opts: { memorySizeInMb?: number; durationMs?: number; architecture?: string }): number;
export function estimatePrice(opts?: { memorySizeInMb?: number; timeoutInSeconds?: number; expectedChunks?: number; averageChunkDurationMs?: number; architecture?: Architecture; s3PutCount?: number; s3GetCount?: number; storageBytes?: number; storageSeconds?: number }): { currency: string; lambdaUsd: number; s3Usd: number; totalUsd: number; estimatedTotalInUsd: number; breakdown: Record<string, any> };

// IAM
export function lambdaPolicy(opts?: Record<string, any>): { Version: string; Statement: any[] };
export function userPolicy(opts?: Record<string, any>): { Version: string; Statement: any[] };
export function trustPolicy(opts?: Record<string, any>): { Version: string; Statement: any[] };
export function allPolicies(opts?: Record<string, any>): { lambdaExecutionPolicy: any; userPolicy: any; trustPolicy: any };

// Packaging
export function detectElfArchitecture(buffer: Buffer): { eMachine: number; architecture: string; bits: 32 | 64; endian: string };
export function buildLambdaZipBuffer(opts?: { architecture?: Architecture; runtimeMode?: RuntimeMode; rattleBinaryPath?: string; rattleBinary?: Buffer }): { zipBuffer: Buffer; codeSha256: string; zipSha256: string; files: any[]; architecture: Architecture; runtimeMode: RuntimeMode; runtime: string; handler: string; rattleBinary: any };
export function writeDeploymentArtifacts(opts?: { architecture?: Architecture; runtimeMode?: RuntimeMode; rattleBinaryPath?: string; rattleBinary?: Buffer; outDir?: string }): Promise<any>;

// Local emulator
export interface LambdaEmulator {
  url: string;
  endpoint: string;
  s3Endpoint: string;
  lambdaEndpoint: string;
  region: string;
  credentials: AwsCredentials;
  functions: Map<string, any>;
  invocations: any[];
  requests: any[];
  unauthorizedRequests: any[];
  anonymousRequests: any[];
  s3Store: Map<string, any>;
  s3Get(bucket: string, key: string): Buffer | null;
  s3Keys(bucket?: string): string[];
  idle(): Promise<void>;
  close(): Promise<void>;
}
export function startLambdaEmulator(options?: { port?: number; host?: string; credentials?: AwsCredentials; region?: string; defaultLambdaConcurrency?: number }): Promise<LambdaEmulator>;
export const createLambdaEmulator: typeof startLambdaEmulator;

// Low-level clients / helpers
export class S3Storage {
  constructor(opts?: { endpoint?: string | null; region?: string; credentials?: AwsCredentials | null; forcePathStyle?: boolean; bucket?: string | null });
  putObject(opts: { bucket?: string; key: string; body: Buffer | string; contentType?: string; ifNoneMatch?: string }): Promise<{ key: string; etag: string | null; sha256: string }>;
  getObject(opts: { bucket?: string; key: string }): Promise<{ body: Buffer; contentType: string; etag: string | null; size: number }>;
  headObject(opts: { bucket?: string; key: string }): Promise<{ exists: boolean; size: number; etag: string | null; contentType: string | null }>;
  deleteObject(opts: { bucket?: string; key: string }): Promise<{ key: string; deleted: boolean }>;
  listObjects(opts: { bucket?: string; prefix?: string }): Promise<{ objects: Array<{ key: string; size: number }>; keys: string[] }>;
  putJson(bucket: string, key: string, obj: any, opts?: any): Promise<any>;
  getJson(bucket: string, key: string): Promise<any | null>;
  exists(bucket: string, key: string): Promise<boolean>;
}
export class LambdaClient {
  constructor(opts?: { region?: string; endpoint?: string | null; credentials?: AwsCredentials | null });
  createFunction(payload: any): Promise<any>;
  updateFunctionCode(opts: { functionName: string; zipFile?: Buffer; zipBase64?: string; publish?: boolean }): Promise<any>;
  updateFunctionConfiguration(opts: Record<string, any>): Promise<any>;
  getFunctionConfiguration(functionName: string): Promise<any>;
  deleteFunction(functionName: string): Promise<any>;
  invoke(opts: { functionName: string; payload?: any; invocationType?: 'Event' | 'RequestResponse' }): Promise<any>;
}
export class DynamoDbClient {
  constructor(opts?: { region?: string; endpoint?: string | null; credentials?: AwsCredentials | null });
  putItem(opts: { tableName: string; item: any }): Promise<any>;
  getItem(opts: { tableName: string; key: any }): Promise<any | null>;
  deleteItem(opts: { tableName: string; key: any }): Promise<any>;
}
export function awsRequest(opts: any): Promise<any>;
export function splitFrameRange(opts: { start?: number; end: number; framesPerLambda: number }): ChunkSpec[];
export function resolveFrameRange(opts: { frameRange?: [number, number] | null; durationInFrames: number }): [number, number];
export function parseSceneConfig(sceneText: string): { width: number; height: number; fps: number; durationInFrames: number };
export function readSceneText(location: string, opts?: Record<string, any>): Promise<{ text: string; meta: { width: number; height: number; fps: number; durationInFrames: number }; location: string }>;

export const DEFAULT_REGION: string;
export const DEFAULT_MEMORY_SIZE_IN_MB: number;
export const DEFAULT_TIMEOUT_IN_SECONDS: number;
export const DEFAULT_FRAMES_PER_LAMBDA: number;
export const DEFAULT_MAX_LAMBDA_CONCURRENCY: number;
export const CUSTOM_RUNTIME: 'provided.al2023';
export const NODEJS_RUNTIME: 'nodejs22.x';
export const SUPPORTED_ARCHITECTURES: Architecture[];
export const SUPPORTED_RUNTIME_MODES: RuntimeMode[];
export const DEFAULT_DIST_DIR: string;
