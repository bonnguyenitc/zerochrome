// Type definitions for @remotion-rattle/cloudrun

export interface GcsOptions {
  /** GCS bucket name (without gs://). */
  gcsBucket?: string;
  bucketName?: string;
  /** Local filesystem root emulating GCS (tests / offline dev). */
  localGcsDir?: string;
  localGcsRoot?: string;
  /** Injected storage client (LocalGcsStorage / GcsStorage / custom). */
  storage?: any;
  gcsClient?: any;
  projectId?: string;
  /** OAuth access token for GCS JSON API (or set GOOGLE_OAUTH_ACCESS_TOKEN). */
  gcsAccessToken?: string;
  accessToken?: string;
  getAuthToken?: () => Promise<string> | string;
  getGcsToken?: () => Promise<string> | string;
  region?: string;
}

export interface GpuOptions {
  enabled: boolean;
  /** Default 'nvidia-l4'. Supported: 'nvidia-l4' | 'nvidia-rtx-pro-6000'. */
  type?: 'nvidia-l4' | 'nvidia-rtx-pro-6000';
  /** Must be 1 (Cloud Run supports 1 GPU per container instance). */
  count?: number;
}

export interface DeployServiceOptions {
  region?: string;
  projectId?: string;
  serviceName?: string;
  bucketName?: string;
  serviceAccount?: string;
  cpu?: number | string;
  memory?: number | string;
  concurrency?: number;
  timeoutInSeconds?: number;
  minInstances?: number;
  maxInstances?: number;
  gpu?: GpuOptions;
  image?: string;
  env?: Record<string, string> | Array<{ name: string; value: string }>;
  port?: number;
  ingress?: string;
  labels?: Record<string, string>;
  /** Cloud Run Admin API endpoint override (e.g. local mock http://127.0.0.1:PORT). */
  endpoint?: string;
  adminEndpoint?: string;
  accessToken?: string;
  getAuthToken?: () => Promise<string> | string;
  dryRun?: boolean;
  outDir?: string;
}

export interface DeployServiceResult {
  serviceName: string;
  serviceId: string;
  region: string;
  projectId: string;
  image: string;
  cpu: string;
  memory: string;
  concurrency: number;
  timeoutInSeconds: number;
  minInstances: number;
  maxInstances: number;
  gpu: { enabled: boolean; type: string | null; count: number };
  request: Record<string, any>;
  uri: string | null;
  serviceUrl: string | null;
  revision: string | null;
  latestReadyRevision: string | null;
  deployed: boolean;
  dryRun: boolean;
  action?: 'created' | 'updated';
  artifacts?: { outDir: string; serviceJsonPath: string; deployRequestPath: string; cloudbuildPath: string; dockerfilePath: string };
  response?: Record<string, any>;
}

export function deployService(options?: DeployServiceOptions): Promise<DeployServiceResult>;
export function speculateServiceName(options?: Record<string, any>): string;
export function normalizeServiceConfig(options?: Record<string, any>): Record<string, any>;
export function buildServiceRequest(options?: Record<string, any>): { config: any; parent: string; serviceId: string; fullServiceName: string; service: any };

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

export interface DeploySiteOptions extends GcsOptions {
  entryPoint?: string;
  siteDir?: string;
  siteName?: string;
  compositionId?: string;
  local?: boolean;
  outDir?: string;
}
export function deploySite(options: DeploySiteOptions): Promise<{ bucketName: string; gcsBucket: string; siteName: string; serveUrl: string; siteUrl: string; gcsUri: string; gcsKey: string; contentHash: string; manifest: SiteManifest; files: SiteManifest['files']; uploaded: boolean; local?: boolean; localDir?: string; localPath?: string }>;
export function getSites(options: GcsOptions): Promise<any[]>;
export function deleteSite(options: GcsOptions & { siteName?: string; serveUrl?: string }): Promise<{ bucketName: string; gcsBucket: string; siteName: string; deleted: number; keys: string[] }>;

export interface WebhookOptions {
  url: string;
  secret?: string;
  customData?: any;
}

export interface RenderMediaOnCloudrunOptions extends GcsOptions {
  serviceUrl?: string;
  cloudRunUri?: string;
  input?: string;
  serveUrl?: string;
  composition: string;
  codec?: string;
  inputProps?: Record<string, any>;
  frameRange?: [number, number];
  framesPerCloudRun?: number;
  framesPerLambda?: number;
  /** Max in-flight chunk HTTP requests to the Cloud Run service. */
  concurrency?: number;
  maxConcurrency?: number;
  crf?: number;
  pixelFormat?: string;
  audioCodec?: string;
  muted?: boolean;
  privacy?: 'public' | 'private';
  outName?: string;
  outputPrefix?: string;
  webhook?: WebhookOptions;
  webhookSecret?: string;
  deleteAfter?: string | null;
  memorySizeInMb?: number;
  architecture?: string;
  serviceName?: string;
  pollIntervalMs?: number;
}

export interface ChunkSpec {
  index: number;
  start: number;
  end: number;
  frames: number;
}

export interface RenderMediaOnCloudrunResult {
  renderId: string;
  bucketName: string;
  gcsBucket: string;
  region: string;
  serviceUrl: string;
  serviceName: string | null;
  composition: string;
  codec: string;
  expectedChunks: number;
  framesPerCloudRun: number;
  concurrency: number;
  frameRange: [number, number];
  durationInFrames: number;
  chunks: ChunkSpec[];
  serveUrl: string;
  startedAt: string;
  waitForCompletion(waitOptions?: WaitForCompletionOptions): Promise<RenderProgress>;
  wait(waitOptions?: WaitForCompletionOptions): Promise<RenderProgress>;
}

export function renderMediaOnCloudrun(options: RenderMediaOnCloudrunOptions): Promise<RenderMediaOnCloudrunResult>;

export interface RenderStillOnCloudrunOptions extends GcsOptions {
  serviceUrl?: string;
  cloudRunUri?: string;
  input?: string;
  serveUrl?: string;
  composition: string;
  frame?: number;
  imageFormat?: 'png' | 'jpeg' | 'jpg';
  codec?: 'png' | 'jpeg' | 'jpg';
  privacy?: 'public' | 'private';
  serviceName?: string;
}
export function renderStillOnCloudrun(options: RenderStillOnCloudrunOptions): Promise<{ renderId: string; bucketName: string; gcsBucket: string; region: string; serviceUrl: string; composition: string; frame: number; imageFormat: 'png' | 'jpeg'; outputFile: string; outputKey: string; url: string; gsUri: string; width: number; height: number; bytes: number; sha256: string; progress: RenderProgress }>;

export interface RenderProgress {
  renderId: string;
  bucketName: string;
  region: string | null;
  serviceName: string | null;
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
  framesPerCloudRun: number | null;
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

export interface WaitForCompletionOptions extends GcsOptions {
  renderId: string;
  serviceUrl?: string;
  cloudRunUri?: string;
  pollIntervalMs?: number;
  timeoutMs?: number;
  onProgress?: (progress: RenderProgress) => void;
}

export function renderMediaOnCloudrun(options: RenderMediaOnCloudrunOptions): Promise<RenderMediaOnCloudrunResult>;
export function getRenderProgress(options: GcsOptions & { renderId: string; serviceUrl?: string; cloudRunUri?: string; serviceName?: string }): Promise<RenderProgress>;
export function waitForCompletion(options: WaitForCompletionOptions): Promise<RenderProgress>;
export function cancelRender(options: GcsOptions & { renderId: string; serviceUrl?: string; cloudRunUri?: string }): Promise<{ renderId: string; bucketName?: string; gcsBucket?: string; cancelled: boolean; cancelledAt?: string | null; timeToCancelInMs: number | null; alreadyDone?: boolean; alreadyCancelled?: boolean }>;
export function deleteRender(options: GcsOptions & { renderId: string }): Promise<{ renderId: string; bucketName: string; gcsBucket: string; cancelled: boolean; deleted: number; keys: string[] }>;
export function fetchCloudRunProgress(opts: { serviceUrl: string; bucketName?: string; renderId: string; token?: string | null }): Promise<RenderProgress>;

// Webhooks (same HMAC-SHA256 canonical format as @remotion-rattle/lambda)
export function createWebhookSignature(bodyOrPayload: string | Buffer | object, secret: string): string;
export function signWebhook(opts: { payload: string | Buffer | object; secret: string }): { header: string; signature: string; headers: Record<string, string>; body: string };
export function verifyWebhook(opts: { body?: string | Buffer; payload?: string | Buffer | object; signature?: string; headers?: Record<string, any>; secret: string }): boolean;
export const verifyCloudrunWebhook: typeof verifyWebhook;
export const sendWebhook: (opts: any) => Promise<{ delivered: boolean; statusCode: number | null; attempts: number; error: string | null; signature: string | null }>;
export const WEBHOOK_SIGNATURE_HEADER: string;

// GCS helpers
export function parseGsUri(uri: string): { bucket: string; key: string };
export function formatGsUri(bucket: string, key: string): string;
export class LocalGcsStorage {
  constructor(opts: { rootDir: string; bucket?: string | null });
  putObject(opts: { bucket?: string; key: string; body: Buffer | string; contentType?: string; ifNoneMatch?: string }): Promise<any>;
  getObject(opts: { bucket?: string; key: string }): Promise<{ body: Buffer; contentType: string; etag: string | null; size: number }>;
  headObject(opts: { bucket?: string; key: string }): Promise<{ exists: boolean; size: number; etag: string | null; contentType: string | null }>;
  deleteObject(opts: { bucket?: string; key: string }): Promise<any>;
  listObjects(opts: { bucket?: string; prefix?: string }): Promise<{ objects: Array<{ key: string; size: number }>; keys: string[] }>;
  putJson(bucket: string, key: string, obj: any, opts?: any): Promise<any>;
  getJson(bucket: string, key: string): Promise<any | null>;
}
export class GcsStorage {
  constructor(opts?: { bucket?: string | null; token?: string | null; getToken?: (() => Promise<string>) | null; endpoint?: string; projectId?: string | null });
  putObject(opts: any): Promise<any>;
  getObject(opts: any): Promise<any>;
  headObject(opts: any): Promise<any>;
  deleteObject(opts: any): Promise<any>;
  listObjects(opts: any): Promise<any>;
  putJson(bucket: string, key: string, obj: any, opts?: any): Promise<any>;
  getJson(bucket: string, key: string): Promise<any | null>;
}
export function resolveGcsStorage(options?: GcsOptions): any;

export function splitFrameRange(opts: { start?: number; end: number; framesPerLambda: number }): ChunkSpec[];
export function resolveFrameRange(opts: { frameRange?: [number, number] | null; durationInFrames: number }): [number, number];
export function parseSceneConfig(sceneText: string): { width: number; height: number; fps: number; durationInFrames: number };
export function readSceneText(location: string, opts?: Record<string, any>): Promise<any>;
export function estimatePrice(opts?: Record<string, any>): any;

export const DEFAULT_REGION: string;
export const DEFAULT_CPU: string;
export const DEFAULT_MEMORY: string;
export const DEFAULT_CONCURRENCY: number;
export const DEFAULT_TIMEOUT_IN_SECONDS: number;
export const DEFAULT_FRAMES_PER_CLOUDRUN: number;
export const SUPPORTED_GPU_TYPES: string[];
