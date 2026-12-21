'use strict';
/**
 * @remotion-rattle/renderer
 *
 * Remotion-style programmatic rendering API backed by:
 *   - native/remotion_rattle.node  (N-API addon -> C-ABI bridge, in-process
 *     still rendering + PNG encoding)
 *   - the native `remotion-rattle` ELF and FFmpeg
 *   - optional CPU Skia previews for TSX stills, movies and PNG sequences.
 */

const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawn, spawnSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..', '..');
const BINARY = process.env.REMOTION_RATTLE_BIN || path.join(ROOT, 'build', 'remotion-rattle');
const tsxBridge = require(path.join(__dirname, 'tsx_bridge.js'));
const { RenderOutput, validateArtifactNames } = require('./render_output.js');
const formats = require('./preview_formats.js');

let nativeModule = null;
let nativeLoadError = null;
function loadNative() {
  if (nativeModule) return nativeModule;
  try {
    // eslint-disable-next-line global-require, import/no-dynamic-require
    nativeModule = require(path.join(__dirname, 'native', 'remotion_rattle.node'));
  } catch (err) {
    nativeLoadError = err;
    throw new Error(`Failed to load native addon remotion_rattle.node: ${err.message}`);
  }
  return nativeModule;
}

/* ------------------------------------------------------------------ */
/* Scene helpers                                                       */
/* ------------------------------------------------------------------ */

function parseRsceneConfig(sceneText) {
  let w = 640, h = 360, fps = 30, dur = 120;
  const lines = String(sceneText).split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.replace(/^[ \t]+/, '');
    if (!line || line.startsWith('#')) continue;
    const m = /^CONFIG(?:\s|$)(.*)$/.exec(line);
    if (!m) continue;
    const nums = m[1].trim().split(/\s+/).slice(0, 4).map((x) => (/^-?\d+$/.test(x) ? Number(x) : NaN));
    if (nums.length < 4 || nums.some((n) => !Number.isFinite(n) || n < 1)) continue;
    if (nums[0] > 2147483647 || nums[1] > 2147483647 || nums[2] > 1000000 || nums[3] > 4294967295) continue;
    [w, h, fps, dur] = nums;
  }
  return { width: w, height: h, fps, duration: dur };
}

function isDslDetectable(scene) {
  let p = 0;
  while (p < scene.length && /\s/.test(scene[p])) p++;
  if (p >= scene.length) return false;
  if (scene[p] === '#') return true;
  const rest = scene.slice(p);
  for (const kw of ['RSCENE', 'RENDER', 'CONFIG']) {
    if (rest.startsWith(kw)) {
      const next = rest[kw.length];
      if (next === undefined || /\s/.test(next)) return true;
    }
  }
  for (const pat of ['BG ', 'GLOW ', 'RECT ', 'CIRCLE ', 'STAR ', 'RING ', 'BAR ', 'BLUR ', 'IMG ',
    'MESH_BG ', 'SPRITE ', 'VTEXT ', 'CAPTION ', 'NOISE ']) {
    if (rest.startsWith(pat)) return true;
  }
  return false;
}

function buildSceneInput(sceneText, start, end) {
  const tail = `\nRENDER raw ${start} ${end}\n`;
  if (isDslDetectable(sceneText)) return sceneText + tail;
  return 'RSCENE\n' + sceneText + tail;
}

function buildAudioInput(sceneText) {
  const tail = '\nRENDER audio\n';
  if (isDslDetectable(sceneText)) return sceneText + tail;
  return 'RSCENE\n' + sceneText + tail;
}

function compositionsFromRscene(sceneText, id) {
  const cfg = parseRsceneConfig(sceneText);
  return [{
    id: id || 'main',
    width: cfg.width,
    height: cfg.height,
    fps: cfg.fps,
    durationInFrames: cfg.duration,
  }];
}

function compositionsFromJson(data, fallbackId) {
  const out = [];
  const pushComp = (c, idx) => {
    if (!c || typeof c !== 'object') return;
    out.push({
      id: String(c.id || (idx === 0 ? (data.id || fallbackId || 'main') : `composition-${idx}`)),
      width: Number(c.width || c.w || 640),
      height: Number(c.height || c.h || 360),
      fps: Number(c.fps || 30),
      durationInFrames: Number(c.durationInFrames || c.duration || c.duration_frames || 120),
    });
  };
  if (Array.isArray(data.compositions)) data.compositions.forEach((c, i) => pushComp(c, i));
  else if (Array.isArray(data.composition)) data.composition.forEach((c, i) => pushComp(c, i));
  else pushComp(data, 0);
  if (out.length === 0) pushComp({ id: data.id || fallbackId || 'main' }, 0);
  return out;
}

function wantsPreview(engine) {
  if (engine === undefined || engine === null || engine === 'rattle') return false;
  if (engine === 'skia-preview') return true;
  throw new Error('engine must be "rattle" or "skia-preview"');
}

async function resolveSceneSource(inputSpec, opts = {}) {
  if (typeof inputSpec !== 'string' || inputSpec.length === 0) {
    throw new Error('A composition input path, bundle directory, or scene string is required');
  }
  const looksLikeScene = !fs.existsSync(inputSpec) && /[\r\n]/.test(inputSpec);
  if (looksLikeScene) {
    return {
      kind: 'rscene',
      sceneText: inputSpec,
      scenePath: null,
      assetRoot: opts.assetRoot !== undefined ? opts.assetRoot : null,
      compositions: compositionsFromRscene(inputSpec, opts.id || 'main'),
      config: parseRsceneConfig(inputSpec),
    };
  }
  const abs = path.resolve(inputSpec);
  if (!fs.existsSync(abs)) {
    throw new Error(`Input path does not exist: ${abs}`);
  }
  const st = fs.statSync(abs);
  if (st.isDirectory()) {
    const manifestPath = path.join(abs, 'manifest.json');
    if (!fs.existsSync(manifestPath)) {
      throw new Error(`Bundle directory missing manifest.json: ${abs}`);
    }
    const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
    if (manifest.format === 'rattle-tsx-bundle' || manifest.kind === 'tsx') {
      const entryPoint = manifest.entryPoint ? path.resolve(String(manifest.entryPoint)) : null;
      if (!entryPoint || !fs.existsSync(entryPoint)) {
        throw new Error(`TSX bundle entryPoint missing: ${entryPoint || abs}`);
      }
      const inputProps = opts.inputProps && typeof opts.inputProps === 'object' ? opts.inputProps : {};
      const hasProps = Object.keys(inputProps).length > 0;
      let compositions = Array.isArray(manifest.compositions) ? manifest.compositions : [];
      if (hasProps || compositions.length === 0 || wantsPreview(opts.engine)) {
        if (tsxBridge.bridgeExists()) {
          const bridged = await tsxBridge.compositionsBridge({ ...opts, entry: entryPoint, inputProps });
          compositions = bridged.compositions;
        } else if (hasProps) {
          throw new Error('Cannot re-evaluate TSX compositions with inputProps: TSX compiler bridge not found');
        } else {
          throw new Error(
            'TSX bundle has no converted scene. Install tools/tsx_compiler or pass a .rscene/.json entry.');
        }
      }
      if (!Array.isArray(compositions) || compositions.length === 0) {
        throw new Error('TSX bundle manifest contains no compositions');
      }
      const c0 = compositions[0];
      return {
        kind: 'tsx',
        entryPoint,
        sceneText: null,
        scenePath: null,
        bundleDir: abs,
        manifest,
        assetRoot: opts.assetRoot !== undefined ? opts.assetRoot : path.dirname(entryPoint),
        compositions,
        config: {
          width: Number(c0.width || 640),
          height: Number(c0.height || 360),
          fps: Number(c0.fps || 30),
          duration: Number(c0.durationInFrames || 120),
        },
      };
    }
    let scenePath = manifest.scenePath && fs.existsSync(manifest.scenePath)
      ? manifest.scenePath
      : (manifest.entryPoint && fs.existsSync(manifest.entryPoint) ? manifest.entryPoint : null);
    if (!scenePath) throw new Error(`Bundle scene entry missing for ${abs}`);
    const ext = path.extname(scenePath).toLowerCase();
    const raw = fs.readFileSync(scenePath, 'utf8');
    const stem = path.basename(scenePath, ext);
    if (ext === '.json') {
      const data = JSON.parse(raw);
      const compositions = (Array.isArray(manifest.compositions) && manifest.compositions.length)
        ? manifest.compositions : compositionsFromJson(data, stem);
      return {
        kind: 'json',
        sceneText: raw,
        jsonData: data,
        scenePath,
        assetRoot: opts.assetRoot !== undefined ? opts.assetRoot : (manifest.assetRoot || path.dirname(scenePath)),
        compositions,
        config: {
          width: compositions[0].width,
          height: compositions[0].height,
          fps: compositions[0].fps,
          duration: compositions[0].durationInFrames,
        },
      };
    }
    const compositions = (Array.isArray(manifest.compositions) && manifest.compositions.length)
      ? manifest.compositions : compositionsFromRscene(raw, stem);
    return {
      kind: 'rscene',
      sceneText: raw,
      scenePath,
      assetRoot: opts.assetRoot !== undefined ? opts.assetRoot : (manifest.assetRoot || path.dirname(scenePath)),
      compositions,
      config: parseRsceneConfig(raw),
    };
  }
  const ext = path.extname(abs).toLowerCase();
  const raw = fs.readFileSync(abs, 'utf8');
  const stem = path.basename(abs, ext);
  if (ext === '.rscene') {
    return {
      kind: 'rscene',
      sceneText: raw,
      scenePath: abs,
      assetRoot: opts.assetRoot !== undefined ? opts.assetRoot : path.dirname(abs),
      compositions: compositionsFromRscene(raw, stem),
      config: parseRsceneConfig(raw),
    };
  }
  if (ext === '.json') {
    const data = JSON.parse(raw);
    const compositions = compositionsFromJson(data, stem);
    return {
      kind: 'json',
      sceneText: raw,
      jsonData: data,
      scenePath: abs,
      assetRoot: opts.assetRoot !== undefined ? opts.assetRoot : path.dirname(abs),
      compositions,
      config: {
        width: compositions[0].width,
        height: compositions[0].height,
        fps: compositions[0].fps,
        duration: compositions[0].durationInFrames,
      },
    };
  }
  if (ext === '.tsx' || ext === '.jsx' || ext === '.ts') {
    if (wantsPreview(opts.engine) || tsxBridge.bridgeExists()) {
      // Bundling would first resolve every composition using default props
      // and would put that work outside the caller's cancellation boundary.
      const { compositions } = await tsxBridge.compositionsBridge({ ...opts, entry: abs });
      return { kind: 'tsx', entryPoint: abs, compositions };
    }
    // Minimal native installations can still convert through tsx2rscene.py.
    const bundler = require(path.join(ROOT, 'packages', 'bundler', 'index.js'));
    const bundleDir = await bundler.bundle({ entryPoint: abs });
    return resolveSceneSource(bundleDir, opts);
  }
  throw new Error(`Unsupported composition input extension: ${ext}`);
}

function normalizeFrameRange(frameRange, duration) {
  let start = 0;
  let end = duration;
  if (Array.isArray(frameRange)) {
    start = Number(frameRange[0]);
    end = Number(frameRange[1]);
  } else if (typeof frameRange === 'string') {
    const m = /^(\d+)-(\d+)$/.exec(frameRange.trim());
    if (!m) throw new Error(`Invalid frameRange string: ${frameRange}`);
    start = Number(m[1]);
    end = Number(m[2]);
  } else if (frameRange && typeof frameRange === 'object') {
    start = Number(frameRange.start);
    end = Number(frameRange.end);
  }
  if (!Number.isFinite(start) || !Number.isFinite(end)) {
    throw new Error('Invalid frameRange: start/end must be numbers');
  }
  if (start < 0 || end <= start) {
    throw new Error(`Invalid frameRange [${start}, ${end}]: end must be > start >= 0`);
  }
  if (end > duration) {
    throw new Error(`frameRange end ${end} exceeds composition duration ${duration}`);
  }
  return [start, end];
}

/* ------------------------------------------------------------------ */
/* ffmpeg helpers                                                       */
/* ------------------------------------------------------------------ */

function pickEncoder(codec) {
  const map = {
    h264: { encoder: 'libx264', pixelFormat: 'yuv420p', codec: 'h264' },
    h265: { encoder: 'libx265', pixelFormat: 'yuv420p', codec: 'h265' },
    hevc: { encoder: 'libx265', pixelFormat: 'yuv420p', codec: 'h265' },
    vp9: { encoder: 'libvpx-vp9', pixelFormat: 'yuv420p', codec: 'vp9' },
    vp8: { encoder: 'libvpx', pixelFormat: 'yuv420p', codec: 'vp8' },
    prores: { encoder: 'prores_ks', pixelFormat: 'yuva444p10le', codec: 'prores' },
    av1: { encoder: 'libaom-av1', pixelFormat: 'yuv420p', codec: 'av1' },
  };
  const selected = map[String(codec || 'h264').toLowerCase()];
  if (!selected) throw new Error(`Unsupported codec: ${codec}`);
  const avail = formats.availableEncoders();
  if (avail.size > 0 && !avail.has(selected.encoder)) {
    if (selected.encoder === 'libx265') {
      console.warn(`[remotion-rattle] encoder ${selected.encoder} unavailable; falling back to libx264`);
      return map.h264;
    }
    throw new Error(`ffmpeg encoder not available: ${selected.encoder} (codec ${codec})`);
  }
  return selected;
}

function videoOutputArgs({ codec, crf, pixelFormat, scale, totalFrames, fps, width, height }) {
  const enc = pickEncoder(codec);
  const args = [];
  if (enc.codec === 'prores') {
    args.push('-c:v', 'prores_ks', '-profile:v', '422');
    args.push('-pix_fmt', pixelFormat || 'yuva444p10le');
  } else {
    args.push('-c:v', enc.encoder);
    if (crf !== undefined && crf !== null) {
      args.push('-crf', String(crf));
      if (enc.encoder === 'libvpx-vp9' || enc.encoder === 'libvpx') args.push('-b:v', '0');
    }
    args.push('-pix_fmt', pixelFormat || enc.pixelFormat);
  }
  if (scale !== undefined && scale !== null && Number(scale) !== 1) {
    const sw = Math.max(1, Math.round(Number(width) * Number(scale)));
    const sh = Math.max(1, Math.round(Number(height) * Number(scale)));
    args.push('-vf', `scale=${sw}:${sh}`);
  }
  if (fps) args.push('-r', String(fps));
  if (totalFrames !== undefined && totalFrames !== null) args.push('-frames:v', String(totalFrames));
  return args;
}

function transcodeImage(pngBuf, width, height, format, scale, quality) {
  return new Promise((resolve, reject) => {
    let fmt = String(format || 'png').toLowerCase();
    if (fmt === 'jpg') fmt = 'jpeg';
    const args = ['-nostdin', '-y', '-loglevel', 'error', '-f', 'image2pipe', '-vcodec', 'png', '-i', '-', '-frames:v', '1'];
    if (scale !== undefined && scale !== null && Number(scale) !== 1) {
      const sw = Math.max(1, Math.round(width * Number(scale)));
      const sh = Math.max(1, Math.round(height * Number(scale)));
      args.push('-vf', `scale=${sw}:${sh}`);
    }
    let vcodec = 'png';
    if (fmt === 'jpeg') {
      vcodec = 'mjpeg';
      args.push('-q:v', String(quality !== undefined ? quality : 2));
    } else if (fmt === 'webp') {
      vcodec = 'libwebp';
      args.push('-q:v', String(quality !== undefined ? quality : 85));
    } else if (fmt !== 'png') {
      reject(new Error(`Unsupported imageFormat: ${format}`));
      return;
    }
    args.push('-f', 'image2pipe', '-vcodec', vcodec, 'pipe:1');
    const child = spawn('ffmpeg', args, { stdio: ['pipe', 'pipe', 'pipe'] });
    const chunks = [];
    let stderr = '';
    child.stdout.on('data', (c) => chunks.push(c));
    child.stderr.on('data', (c) => { stderr += c.toString(); });
    child.on('error', reject);
    child.on('close', (code) => {
      if (code !== 0) {
        reject(new Error(`ffmpeg image conversion failed (${code}): ${stderr.trim()}`));
      } else {
        resolve(Buffer.concat(chunks));
      }
    });
    child.stdin.on('error', () => {});
    child.stdin.end(pngBuf);
  });
}

function hasAudioDirectives(sceneText) {
  return /^[ \t]*(AUDIO|AUDIO_FILE|SCORE)(?:\s|$)/m.test(sceneText);
}

function renderAudioWavSync(sceneText, assetRoot) {
  const args = [];
  if (assetRoot) args.push('--asset-root', assetRoot);
  const res = spawnSync(BINARY, args, {
    input: buildAudioInput(sceneText),
    maxBuffer: 1024 * 1024 * 1024,
    timeout: 300000,
  });
  if (res.status !== 0 || !res.stdout || res.stdout.length < 44) {
    throw new Error(`audio render failed (${res.status}): ${(res.stderr || '').toString().trim()}`);
  }
  return res.stdout;
}

function abortError(message) {
  const err = new Error(message || 'The operation was aborted');
  err.name = 'AbortError';
  err.code = 'ERR_CANCELLED';
  err.cancelled = true;
  return err;
}

/* ------------------------------------------------------------------ */
/* Public API                                                          */
/* ------------------------------------------------------------------ */

async function getCompositions(bundlePathOrOptions, opts) {
  let input = bundlePathOrOptions;
  let inputProps;
  if (bundlePathOrOptions && typeof bundlePathOrOptions === 'object') {
    input = bundlePathOrOptions.serveUrl || bundlePathOrOptions.input
      || bundlePathOrOptions.entryPoint || bundlePathOrOptions.scenePath;
    inputProps = bundlePathOrOptions.inputProps;
  }
  if (inputProps === undefined && opts && typeof opts === 'object') {
    inputProps = opts.inputProps;
  }
  const engine = bundlePathOrOptions?.engine ?? opts?.engine;
  const preview = wantsPreview(engine);
  const cancelSignal = bundlePathOrOptions?.cancelSignal ?? bundlePathOrOptions?.signal
    ?? opts?.cancelSignal ?? opts?.signal;
  const src = await resolveSceneSource(input, { inputProps, engine, cancelSignal });
  if (preview && src.kind !== 'tsx') throw new Error('Skia previews require a TSX entry or bundle');
  return src.compositions;
}

async function selectComposition(options) {
  if (!options || typeof options !== 'object') {
    throw new Error('selectComposition requires an options object');
  }
  const input = options.serveUrl || options.input || options.entryPoint;
  if (!input) throw new Error('selectComposition requires serveUrl or input');
  const preview = wantsPreview(options.engine);
  const src = await resolveSceneSource(input, { ...renderSourceOptions(options), selectedId: options.id ?? null });
  if (preview && src.kind !== 'tsx') throw new Error('Skia previews require a TSX entry or bundle');
  const comps = src.compositions;
  let comp;
  if (options.id !== undefined && options.id !== null) {
    comp = comps.find((c) => c.id === String(options.id));
    if (!comp) {
      throw new Error(`Could not find composition with id "${options.id}" (available: ${comps.map((c) => c.id).join(', ')})`);
    }
  } else {
    comp = comps[0];
  }
  if (!comp) throw new Error('No compositions found in input');
  return comp;
}

function extractFrameFromVideo(videoPath, outPath, imageFormat, scale, width, height, quality) {
  return new Promise((resolve, reject) => {
    const fmt = String(imageFormat || 'png').toLowerCase();
    const args = ['-nostdin', '-y', '-loglevel', 'error', '-i', videoPath, '-frames:v', '1'];
    if (scale !== undefined && scale !== null && Number(scale) !== 1) {
      const sw = Math.max(1, Math.round(Number(width) * Number(scale)));
      const sh = Math.max(1, Math.round(Number(height) * Number(scale)));
      args.push('-vf', `scale=${sw}:${sh}`);
    }
    if (fmt === 'jpeg' || fmt === 'jpg') {
      args.push('-c:v', 'mjpeg', '-q:v', String(quality !== undefined ? quality : 2));
    } else if (fmt === 'webp') {
      args.push('-c:v', 'libwebp', '-q:v', String(quality !== undefined ? quality : 85));
    } else if (fmt === 'png') {
      args.push('-c:v', 'png');
    } else {
      reject(new Error(`Unsupported imageFormat for TSX still: ${imageFormat}`));
      return;
    }
    args.push(outPath);
    const child = spawn('ffmpeg', args, { stdio: ['ignore', 'ignore', 'pipe'] });
    let stderr = '';
    child.stderr.on('data', (d) => { stderr += d.toString(); });
    child.on('error', reject);
    child.on('close', (code) => {
      if (code !== 0) reject(new Error(`ffmpeg frame extraction failed (${code}): ${stderr.trim()}`));
      else resolve();
    });
  });
}

function renderSourceOptions(options) {
  const specified = options.composition;
  // undefined requests all compositions, null selects the first.
  const selectedId = options.compositionId ?? options.comp ??
    (typeof specified === 'object' ? specified?.id : specified) ?? null;
  return { selectedId, inputProps: options.inputProps, engine: options.engine,
    assetRoot: options.assetRoot, cancelSignal: options.cancelSignal || options.signal };
}

function tsxComposition(options, src) {
  const comps = src.compositions || [];
  const id = renderSourceOptions(options).selectedId ?? comps[0]?.id;
  if (id == null || id === '') throw new Error('TSX rendering requires a composition id');
  const comp = comps.find(c => c.id === String(id));
  if (comp) return comp;
  if (!comps.length) return {id: String(id)};
  throw new Error(`Could not find composition with id "${id}" (available: ${comps.map(c => c.id).join(', ')})`);
}

async function renderStillTsx(options, src) {
  const preview = wantsPreview(options.engine);
  const cancelSignal = options.cancelSignal || options.signal;
  const frame = options.frame !== undefined ? Number(options.frame) : 0;
  if (!Number.isInteger(frame) || frame < 0) throw new Error('frame must be a non-negative integer');
  const comp = tsxComposition(options, src);
  const output = options.output || options.out || null;
  const imageFormat = preview ? formats.stillFormat(output,options.imageFormat) : String(options.imageFormat || 'png').toLowerCase();
  const scale = preview ? formats.scaleFactor(options.scale) : options.scale;
  if (preview) formats.imageQuality(imageFormat,options.quality);
  if (scale != null && (!Number.isFinite(Number(scale)) || Number(scale) <= 0)) {
    throw new Error('scale must be a positive number');
  }
  const tmpBase = fs.mkdtempSync(path.join(os.tmpdir(), 'remotion-rattle-tsx-still-'));
  let staged;
  try {
    const source = path.join(tmpBase, preview ? 'frame.'+imageFormat : 'frame.mp4');
    const result = await tsxBridge.renderMediaBridge({
      entry: src.entryPoint,
      id: comp.id,
      inputProps: options.inputProps || {},
      ...(preview ? {previewOutput:source,still:true,scale,quality:options.quality}
        : {outMp4:source,codec:'h264',crf:options.crf ?? 18}),
      cancelSignal,
      frameRange: [frame, frame + 1],
      muted: true,
      concurrency: 1,
    });
    if (!fs.existsSync(source) || fs.statSync(source).size === 0) {
      throw new Error('TSX bridge did not produce a frame');
    }
    const width = Number(result.width || (comp && comp.width) || 640);
    const height = Number(result.height || (comp && comp.height) || 360);
    const outW = !preview && scale !== undefined && scale !== null && Number(scale) !== 1
      ? Math.max(1, Math.round(width * Number(scale))) : width;
    const outH = !preview && scale !== undefined && scale !== null && Number(scale) !== 1
      ? Math.max(1, Math.round(height * Number(scale))) : height;
    const extMap = { png: 'png', jpeg: 'jpg', jpg: 'jpg', webp: 'webp' };
    const ext = extMap[imageFormat] || 'png';
    if (output) staged = new RenderOutput(String(output));
    const outTarget = staged ? staged.media : path.join(tmpBase, `still.${ext}`);
    if (preview) {
      fs.copyFileSync(source, outTarget);
    } else {
      await extractFrameFromVideo(source, outTarget, imageFormat, scale, width, height, options.quality);
    }
    if (cancelSignal?.aborted) throw abortError();
    const buf = fs.readFileSync(outTarget);
    const res = { width: outW, height: outH, bytes: buf.length };
    if (preview) Object.assign(res, {engine:result.engine,warnings:result.warnings,imageFormat});
    if (options.gl) res.gl = String(options.gl);
    // The source frame lives in a temporary directory. Preserve its files
    // next to the final still, or return their bytes for an in-memory render.
    const read = (a) => fs.readFileSync(path.join(result.artifactsDir, a.filename));
    if (staged) {
      staged.writeArtifacts(result.artifacts, read);
      return { output: staged.target, ...res, ...staged.publish() };
    }
    if (result.artifacts?.length) {
      validateArtifactNames(result.artifacts);
      res.artifacts = result.artifacts.map(a => ({ ...a, content: read(a) }));
    }
    return { data: buf, ...res };
  } finally {
    staged?.close();
    try { fs.rmSync(tmpBase, { recursive: true, force: true }); } catch (e) { /* ignore */ }
  }
}

async function renderPreviewExport(request, outputPath) {
  // The parent owns the final rename. A forced abort can kill the worker at
  // any point without leaving a partial movie or sidecar directory behind.
  const staged = new RenderOutput(outputPath);
  try {
    const result = await tsxBridge.renderMediaBridge({
      ...request,
      previewOutput: staged.media,
      onProgress: request.onProgress && (p => {
        if (p.progress < 1) request.onProgress(p);
      }),
    });
    if (request.cancelSignal?.aborted) throw abortError();
    staged.writeArtifacts(result.artifacts, a => fs.readFileSync(path.join(result.artifactsDir, a.filename)));
    const files = staged.publish({sequence:request.sequence,frames:result.frames});
    const total = result.frames;
    try {
      request.onProgress?.({renderedFrames:total,encodedFrames:total,totalFrames:total,progress:1});
    } catch { /* user callback errors never abort a render */ }
    return {...result, ...files};
  } finally {
    staged.close();
  }
}

async function renderMediaTsx(options, src) {
  const preview = wantsPreview(options.engine);
  const target = options.outputLocation || options.output;
  const movie = preview && formats.videoFormat(target,options.codec);
  const codec = preview ? movie.codec : String(options.codec || 'h264').toLowerCase();
  const outputPath = path.resolve(String(target || (preview ? 'out'+movie.extension : 'out.mp4')));
  if (!preview && codec !== 'h264' && codec !== 'vp9') {
    throw new Error(`TSX renderMedia supports codecs: h264, vp9 (got ${options.codec})`);
  }
  const cancelSignal = options.cancelSignal || options.signal || null;
  if (cancelSignal && cancelSignal.aborted) throw abortError();
  const comp = tsxComposition(options, src);
  const duration = Number((comp && comp.durationInFrames) || (src.config && src.config.duration) || 120);
  let frameRange = null;
  if (options.frameRange !== undefined && options.frameRange !== null) {
    frameRange = normalizeFrameRange(options.frameRange, duration);
  }
  if (preview && options.concurrency != null && Number(options.concurrency) !== 1) {
    throw new Error('Skia previews use a single rendering worker');
  }
  if (preview && options.crf!=null) formats.numeric(options.crf,'crf');
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  const request = {
    entry: src.entryPoint,
    id: String(comp.id),
    inputProps: options.inputProps || {},
    frameRange,
    codec,
    ...(preview ? {scale:formats.scaleFactor(options.scale),pixelFormat:options.pixelFormat} : {}),
    crf: options.crf !== undefined && options.crf !== null ? options.crf : null,
    muted: options.muted === true || options.muted === 'true',
    concurrency: options.concurrency || 1,
    onProgress: typeof options.onProgress === 'function' ? options.onProgress : undefined,
    cancelSignal,
  };
  const result = preview
    ? await renderPreviewExport(request, outputPath)
    : await tsxBridge.renderMediaBridge({...request, outMp4: outputPath});
  if (!fs.existsSync(outputPath) || fs.statSync(outputPath).size === 0) {
    throw new Error('TSX bridge reported success but output movie is missing or empty');
  }
  const sizeInBytes = fs.statSync(outputPath).size;
  const out = {
    outputPath,
    outputLocation: outputPath,
    sizeInBytes,
    frames: Number(result.frames),
    renderedFrames: Number(result.frames),
    width: Number(result.width || comp.width || (src.config && src.config.width) || 640),
    height: Number(result.height || comp.height || (src.config && src.config.height) || 360),
    fps: Number(result.fps || comp.fps || (src.config && src.config.fps) || 30),
    codec,
    sha256: result.sha256 || null,
    ...(preview ? {engine:result.engine,warnings:result.warnings,audio:result.audio,pixelFormat:result.pixelFormat} : {}),
    ...(result.artifacts ? { artifactsDir: result.artifactsDir, artifacts: result.artifacts } : {}),
  };
  if (options.gl) out.gl = String(options.gl);
  return out;
}

async function renderStill(options) {
  if (!options || typeof options !== 'object') {
    throw new Error('renderStill requires an options object');
  }
  let sceneText = typeof options.scene === 'string' ? options.scene : null;
  const preview = wantsPreview(options.engine);
  if ((options.cancelSignal || options.signal)?.aborted) throw abortError();
  let scenePath = null;
  let assetRoot = options.assetRoot;
  if (!sceneText) {
    const input = options.input || options.serveUrl || options.scenePath || options.entryPoint;
    if (!input) throw new Error('renderStill requires input/serveUrl, scenePath, or scene');
    const src = await resolveSceneSource(input, { ...renderSourceOptions(options), assetRoot });
    if (src.kind === 'tsx') {
      return renderStillTsx(options, src);
    }
    if (src.kind === 'json' && src.jsonData && typeof src.jsonData.scene === 'string') {
      sceneText = src.jsonData.scene;
    } else if (src.kind === 'json') {
      throw new Error('renderStill does not support raw props JSON; use a .rscene input');
    } else {
      sceneText = src.sceneText;
    }
    scenePath = src.scenePath;
    if (assetRoot === undefined) assetRoot = src.assetRoot;
  }
  if (preview) throw new Error('Skia previews require a TSX entry or bundle');
  if (assetRoot === undefined && scenePath) assetRoot = path.dirname(scenePath);

  const frame = options.frame !== undefined ? Number(options.frame) : 0;
  if (!Number.isInteger(frame) || frame < 0) throw new Error('frame must be a non-negative integer');
  const imageFormat = String(options.imageFormat || 'png').toLowerCase();
  const scale = options.scale;
  const native = loadNative();
  let outBuf;
  let width;
  let height;

  if (imageFormat === 'png' && (!scale || Number(scale) === 1)) {
    const r = native.nativeRenderStillPng(sceneText, frame, assetRoot || null);
    outBuf = r.data;
    width = r.width;
    height = r.height;
  } else if (imageFormat === 'raw') {
    const r = native.nativeRenderStillRaw(sceneText, frame, assetRoot || null);
    outBuf = r.data;
    width = r.width;
    height = r.height;
  } else {
    const r = native.nativeRenderStillPng(sceneText, frame, assetRoot || null);
    width = r.width;
    height = r.height;
    outBuf = await transcodeImage(r.data, width, height, imageFormat, scale, options.quality);
  }

  const output = options.output || options.out || null;
  const glMeta = options.gl ? { gl: String(options.gl) } : {};
  if (output) {
    const abs = path.resolve(String(output));
    fs.mkdirSync(path.dirname(abs), { recursive: true });
    fs.writeFileSync(abs, outBuf);
    return { output: abs, width, height, bytes: outBuf.length, ...glMeta };
  }
  return { data: outBuf, width, height, bytes: outBuf.length, ...glMeta };
}

async function renderMedia(options) {
  if (!options || typeof options !== 'object') {
    throw new Error('renderMedia requires an options object');
  }
  const earlyCancel = options.cancelSignal || options.signal || null;
  if (earlyCancel && earlyCancel.aborted) throw abortError();
  const preview = wantsPreview(options.engine);
  const input = options.serveUrl || options.input || options.inputPath || options.entryPoint;
  let src;
  if (input) {
    src = await resolveSceneSource(input, renderSourceOptions(options));
  } else if (typeof options.scene === 'string') {
    src = {
      kind: 'rscene',
      sceneText: options.scene,
      scenePath: null,
      assetRoot: options.assetRoot !== undefined ? options.assetRoot : null,
      compositions: compositionsFromRscene(options.scene, 'main'),
      config: parseRsceneConfig(options.scene),
    };
  } else {
    throw new Error('renderMedia requires input/serveUrl or scene');
  }
  if (src.kind === 'tsx') {
    return renderMediaTsx(options, src);
  }
  if (preview) throw new Error('Skia previews require a TSX entry or bundle');
  let sceneText = src.sceneText;
  if (src.kind === 'json') {
    if (src.jsonData && typeof src.jsonData.scene === 'string') sceneText = src.jsonData.scene;
    else throw new Error('renderMedia does not support raw props JSON; pass a .rscene input');
  }
  const comps = src.compositions && src.compositions.length
    ? src.compositions : compositionsFromRscene(sceneText, 'main');

  let comp = options.composition || null;
  if (comp && typeof comp === 'object' && (!comp.width || !comp.fps) && comp.id) {
    comp = comps.find((c) => c.id === String(comp.id)) || comp;
  }
  if (!comp) {
    if (options.compositionId !== undefined && options.compositionId !== null) {
      comp = comps.find((c) => c.id === String(options.compositionId));
      if (!comp) throw new Error(`Could not find composition with id "${options.compositionId}"`);
    } else {
      comp = comps[0];
    }
  }
  const cfg = parseRsceneConfig(sceneText);
  const width = Number((comp && comp.width) || cfg.width);
  const height = Number((comp && comp.height) || cfg.height);
  const fps = Number((comp && comp.fps) || cfg.fps);
  const duration = Number((comp && comp.durationInFrames) || cfg.duration);
  const [start, end] = options.frameRange
    ? normalizeFrameRange(options.frameRange, duration) : [0, duration];
  const totalFrames = end - start;
  if (!(width > 0 && height > 0 && fps > 0 && totalFrames > 0)) {
    throw new Error(`Invalid composition dimensions/frames: ${width}x${height} @${fps}, ${totalFrames} frames`);
  }
  const outputPath = path.resolve(String(options.outputLocation || options.output || 'out.mp4'));
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  const assetRoot = src.assetRoot || options.assetRoot || null;
  const codec = options.codec || 'h264';
  const staged = new RenderOutput(outputPath);
  try {
    return await streamScene({ options, sceneText, assetRoot, width, height, fps, start, end, codec, staged });
  } finally {
    staged.close();
  }
}

async function streamScene({ options, sceneText, assetRoot, width, height, fps, start, end, codec, staged }) {
  const outputPath = staged.target;
  const totalFrames = end - start;
  const muted = options.muted === true || options.muted === 'true';
  const onProgress = typeof options.onProgress === 'function' ? options.onProgress : null;
  const cancelSignal = options.cancelSignal || options.signal || null;
  if (cancelSignal && cancelSignal.aborted) throw abortError();

  const frameBytes = width * height * 3;
  const totalBytes = frameBytes * totalFrames;

  // Optional audio bed rendered to a temp WAV only when the scene has audio.
  let audioWavPath = null;
  if (!muted && hasAudioDirectives(sceneText)) {
    const wav = renderAudioWavSync(sceneText, assetRoot);
    audioWavPath = path.join(staged.dir, 'audio.wav');
    fs.writeFileSync(audioWavPath, wav);
  }

  const ffArgs = [
    '-nostdin', '-y', '-loglevel', 'error',
    '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', `${width}x${height}`, '-r', String(fps), '-i', 'pipe:0',
  ];
  if (audioWavPath) {
    if (start > 0) ffArgs.push('-ss', String(start / fps));
    ffArgs.push('-i', audioWavPath);
  }
  ffArgs.push(...videoOutputArgs({
    codec,
    crf: options.crf,
    pixelFormat: options.pixelFormat,
    scale: options.scale,
    totalFrames,
    fps,
    width,
    height,
  }));
  if (audioWavPath) ffArgs.push('-c:a', 'aac', '-b:a', '192k');
  else ffArgs.push('-an');
  ffArgs.push(staged.media);

  const args = [];
  if (assetRoot) args.push('--asset-root', assetRoot);
  const engine = spawn(BINARY, args, { stdio: ['pipe', 'pipe', 'pipe'] });
  let engineStderr = '';
  engine.stderr.on('data', (d) => { engineStderr += d.toString(); });
  engine.stdin.on('error', () => {});
  engine.stdin.end(buildSceneInput(sceneText, start, end));
  const ff = spawn('ffmpeg', ffArgs, { stdio: ['pipe', 'ignore', 'pipe'] });
  let ffStderr = '';
  ff.stderr.on('data', (d) => { ffStderr += d.toString(); });
  ff.stdin.on('error', () => {});

  return new Promise((resolve, reject) => {
    let finished = false;
    let renderedBytes = 0;
    let engineCode = null;
    let ffCode = null;
    let engineClosed = false;
    let lastReported = -1;

    const cleanup = () => {
      if (cancelSignal && typeof cancelSignal.removeEventListener === 'function') {
        cancelSignal.removeEventListener('abort', onAbort);
      }
    };

    const report = (forceFinal) => {
      if (!onProgress) return;
      const rf = forceFinal ? totalFrames : Math.min(totalFrames, Math.floor(renderedBytes / frameBytes));
      if (!forceFinal && rf === lastReported) return;
      lastReported = rf;
      const progress = totalBytes > 0 ? Math.min(1, renderedBytes / totalBytes) : (forceFinal ? 1 : 0);
      try {
        onProgress({
          renderedFrames: rf,
          encodedFrames: rf,
          progress: forceFinal ? 1 : progress,
          totalFrames,
        });
      } catch (cbErr) {
        // never let user progress callback crash rendering
      }
    };

    const finishError = (err) => {
      if (finished) return;
      finished = true;
      cleanup();
      try { engine.kill('SIGKILL'); } catch (e) { /* ignore */ }
      try { ff.kill('SIGKILL'); } catch (e) { /* ignore */ }
      reject(err);
    };

    const onAbort = () => {
      finishError(abortError('renderMedia aborted by cancelSignal'));
    };

    const finishSuccess = () => {
      if (finished) return;
      let sizeInBytes;
      try {
        sizeInBytes = fs.statSync(staged.media).size;
        staged.publish();
      } catch (err) {
        finishError(err);
        return;
      }
      finished = true;
      cleanup();
      report(true);
      resolve({
        outputPath,
        outputLocation: outputPath,
        sizeInBytes,
        frames: totalFrames,
        renderedFrames: totalFrames,
        width,
        height,
        fps,
        codec,
        ...(options.gl ? { gl: String(options.gl) } : {}),
      });
    };

    if (cancelSignal && typeof cancelSignal.addEventListener === 'function') {
      cancelSignal.addEventListener('abort', onAbort, { once: true });
    }

    engine.stdout.on('data', (chunk) => {
      if (finished) return;
      renderedBytes += chunk.length;
      report(false);
      if (!ff.stdin.destroyed) {
        let ok = true;
        try {
          ok = ff.stdin.write(chunk);
        } catch (e) {
          finishError(new Error(`failed writing to ffmpeg: ${e.message}`));
          return;
        }
        if (!ok) engine.stdout.pause();
      }
    });
    ff.stdin.on('drain', () => {
      if (!finished) engine.stdout.resume();
    });

    engine.on('error', (err) => {
      finishError(new Error(`failed to spawn renderer: ${err.message}`));
    });
    ff.on('error', (err) => {
      finishError(new Error(`failed to spawn ffmpeg: ${err.message}`));
    });

    engine.on('close', (code) => {
      if (finished) return;
      engineClosed = true;
      engineCode = code;
      if (code !== 0) {
        const detail = engineStderr.trim() || `renderer exited with code ${code}`;
        finishError(new Error(`Renderer failed: ${detail}`));
        return;
      }
      if (renderedBytes !== totalBytes) {
        finishError(new Error(`Truncated render: expected ${totalBytes} bytes, got ${renderedBytes}`));
        return;
      }
      report(false);
      try { ff.stdin.end(); } catch (e) { /* ignore */ }
    });

    ff.on('close', (code) => {
      if (finished) return;
      ffCode = code;
      if (!engineClosed || engineCode !== 0) {
        if (!engineClosed) {
          finishError(new Error(`ffmpeg exited early (${code}): ${ffStderr.trim()}`));
        }
        return;
      }
      if (code !== 0) {
        finishError(new Error(`ffmpeg failed (${code}): ${ffStderr.trim()}`));
        return;
      }
      finishSuccess();
    });

    // initial progress event (0 / total)
    if (onProgress) {
      try {
        onProgress({ renderedFrames: 0, encodedFrames: 0, progress: 0, totalFrames });
      } catch (e) { /* ignore */ }
    }
  });
}

async function renderFramesTsx(options, src) {
  if (String(options.imageFormat || 'png').toLowerCase()!=='png') {
    throw new Error('renderFrames currently supports imageFormat="png"');
  }
  if (options.concurrency != null && Number(options.concurrency)!==1) {
    throw new Error('Skia previews use a single rendering worker');
  }
  const comp = tsxComposition(options,src);
  const frameRange = options.frameRange == null ? [0,comp.durationInFrames]
    : normalizeFrameRange(options.frameRange,comp.durationInFrames);
  const outputDir = path.resolve(String(options.outputDir || options.output || 'frames'));
  const result = await renderPreviewExport({
    entry:src.entryPoint,id:comp.id,inputProps:options.inputProps,frameRange,
    sequence:true,muted:true,scale:formats.scaleFactor(options.scale),cancelSignal:options.cancelSignal || options.signal,
    onProgress:typeof options.onProgress==='function' ? options.onProgress : undefined,
  },outputDir);
  const frames = Array.from({length:result.frames},(_,index)=>{
    const file = path.join(outputDir,'frame-'+String(index).padStart(5,'0')+'.png');
    try { options.onFrame?.({frame:frameRange[0]+index,index,output:file}); } catch { /* ignore callback errors */ }
    return file;
  });
  return {frames,outputDir,frameRange,width:result.width,height:result.height,fps:result.fps,
    engine:result.engine,warnings:result.warnings,
    ...(result.artifacts ? {artifactsDir:result.artifactsDir,artifacts:result.artifacts} : {})};
}

async function renderFrames(options) {
  if (!options || typeof options !== 'object') {
    throw new Error('renderFrames requires an options object');
  }
  const input = options.serveUrl || options.input || options.scenePath || options.entryPoint;
  let src;
  const preview = wantsPreview(options.engine);
  if ((options.cancelSignal || options.signal)?.aborted) throw abortError();
  if (input) src = await resolveSceneSource(input, renderSourceOptions(options));
  else if (typeof options.scene === 'string') {
    src = {
      kind: 'rscene', sceneText: options.scene, scenePath: null,
      assetRoot: options.assetRoot !== undefined ? options.assetRoot : null,
      compositions: compositionsFromRscene(options.scene, 'main'),
      config: parseRsceneConfig(options.scene),
    };
  } else {
    throw new Error('renderFrames requires input/serveUrl or scene');
  }
  if (preview) {
    if (src.kind !== 'tsx') throw new Error('Skia previews require a TSX entry or bundle');
    return renderFramesTsx(options,src);
  }
  if (src.kind === 'tsx') {
    throw new Error('TSX renderFrames requires engine: "skia-preview" and the optional preview package');
  }
  const sceneText = src.sceneText;
  const cfg = parseRsceneConfig(sceneText);
  const width = cfg.width;
  const height = cfg.height;
  const fps = cfg.fps;
  const duration = cfg.duration;
  const [start, end] = options.frameRange
    ? normalizeFrameRange(options.frameRange, duration) : [0, duration];
  const totalFrames = end - start;
  if (totalFrames <= 0) throw new Error('frameRange produces zero frames');
  const outputDir = path.resolve(String(options.outputDir || options.output || 'frames'));
  fs.mkdirSync(outputDir, { recursive: true });
  const imageFormat = String(options.imageFormat || 'png').toLowerCase();
  if (imageFormat !== 'png') throw new Error('renderFrames currently supports imageFormat="png"');
  const assetRoot = src.assetRoot || options.assetRoot || null;
  const onProgress = typeof options.onProgress === 'function' ? options.onProgress : null;
  const onFrame = typeof options.onFrame === 'function' ? options.onFrame : null;
  const cancelSignal = options.cancelSignal || options.signal || null;
  if (cancelSignal && cancelSignal.aborted) throw abortError();
  const native = loadNative();
  const frameBytes = width * height * 3;
  const args = [];
  if (assetRoot) args.push('--asset-root', assetRoot);

  return new Promise((resolve, reject) => {
    const engine = spawn(BINARY, args, { stdio: ['pipe', 'pipe', 'pipe'] });
    let stderr = '';
    let finished = false;
    let pending = Buffer.alloc(0);
    let seq = 0;
    let lastReported = -1;
    const files = [];
    engine.stderr.on('data', (d) => { stderr += d.toString(); });
    engine.stdin.on('error', () => {});
    engine.stdin.end(buildSceneInput(sceneText, start, end));

    const fail = (err) => {
      if (finished) return;
      finished = true;
      if (cancelSignal && typeof cancelSignal.removeEventListener === 'function') {
        cancelSignal.removeEventListener('abort', onAbort);
      }
      try { engine.kill('SIGKILL'); } catch (e) { /* ignore */ }
      reject(err);
    };
    const onAbort = () => {
      fail(abortError('renderFrames aborted by cancelSignal'));
    };
    if (cancelSignal && typeof cancelSignal.addEventListener === 'function') {
      cancelSignal.addEventListener('abort', onAbort, { once: true });
    }
    engine.on('error', (err) => fail(new Error(`failed to spawn renderer: ${err.message}`)));

    const emitFrame = (frameBuf, relIdx) => {
      const absIdx = start + relIdx;
      const png = native.nativeEncodePng(frameBuf, width, height);
      const name = `frame-${String(relIdx).padStart(5, '0')}.png`;
      const outPath = path.join(outputDir, name);
      fs.writeFileSync(outPath, png);
      files.push(outPath);
      if (onFrame) {
        try { onFrame({ frame: absIdx, index: relIdx, output: outPath }); } catch (e) { /* ignore */ }
      }
    };

    engine.stdout.on('data', (chunk) => {
      if (finished) return;
      if (cancelSignal && cancelSignal.aborted) {
        fail(abortError('renderFrames aborted by cancelSignal'));
        return;
      }
      pending = pending.length ? Buffer.concat([pending, chunk]) : chunk;
      while (pending.length >= frameBytes) {
        if (finished) return;
        if (seq >= totalFrames) {
          fail(new Error('Renderer produced more frames than requested'));
          return;
        }
        const frameBuf = pending.subarray(0, frameBytes);
        pending = pending.subarray(frameBytes);
        try {
          emitFrame(frameBuf, seq);
        } catch (err) {
          fail(err);
          return;
        }
        seq++;
        if (onProgress) {
          const progress = seq / totalFrames;
          if (seq !== lastReported) {
            lastReported = seq;
            try {
              onProgress({ renderedFrames: seq, encodedFrames: seq, progress, totalFrames });
            } catch (e) { /* ignore */ }
          }
        }
        if (finished) return;
      }
    });

    engine.on('close', (code) => {
      if (finished) return;
      if (code !== 0) {
        fail(new Error(`Renderer failed: ${stderr.trim() || `exited with code ${code}`}`));
        return;
      }
      if (pending.length !== 0 || seq !== totalFrames) {
        fail(new Error(`Truncated frame stream: expected ${totalFrames} frames, got ${seq}`));
        return;
      }
      finished = true;
      if (cancelSignal && typeof cancelSignal.removeEventListener === 'function') {
        cancelSignal.removeEventListener('abort', onAbort);
      }
      resolve({ frames: files, outputDir, width, height, fps, frameRange: [start, end] });
    });

    if (onProgress) {
      try { onProgress({ renderedFrames: 0, encodedFrames: 0, progress: 0, totalFrames }); } catch (e) { /* ignore */ }
    }
  });
}

function frameSize(file) {
  const fd = fs.openSync(file,'r');
  const header = Buffer.alloc(24);
  try {
    if (fs.readSync(fd,header,0,24,0)!==24 ||
        header.subarray(0,16).toString('hex')!=='89504e470d0a1a0a0000000d49484452') {
      throw new Error('Incomplete PNG frame: '+file);
    }
    return {width:header.readUInt32BE(16),height:header.readUInt32BE(20)};
  } finally {
    fs.closeSync(fd);
  }
}

async function stitchFramesToVideo(options) {
  if (!options || typeof options !== 'object') {
    throw new Error('stitchFramesToVideo requires an options object');
  }
  const framesDir = path.resolve(String(options.framesDir || options.input || 'frames'));
  const signal = options.cancelSignal || options.signal;
  if (signal?.aborted) throw abortError();
  if (!fs.existsSync(framesDir)) throw new Error(`framesDir does not exist: ${framesDir}`);
  const fileNames = fs.readdirSync(framesDir).filter((f) => /^frame-\d+\.png$/.test(f)).sort();
  if (fileNames.length === 0) throw new Error(`No frame-*.png files found in ${framesDir}`);
  const nums = fileNames.map((f) => Number(/^frame-(\d+)\.png$/.exec(f)[1]));
  const startNumber = nums.reduce((first,n)=>Math.min(first,n),Infinity);
  const names = new Set(fileNames);
  for (let i=0;i<fileNames.length;i++) {
    const expected = 'frame-'+String(startNumber+i).padStart(5,'0')+'.png';
    if (!names.has(expected)) throw new Error('Missing frame in the PNG sequence: '+expected);
  }
  const fps = formats.numeric(options.fps ?? 30,'fps');
  if (fps<=0) throw new Error('fps must be positive');
  const target = options.outputLocation || options.output;
  // Generic stitching also supports muxers such as Matroska. Let FFmpeg
  // validate those instead of imposing the TSX preview filename rules.
  const {codec,extension} = formats.videoFormat(target,options.codec,wantsPreview(options.engine));
  const outputLocation = path.resolve(String(target || 'out'+extension));
  const first = path.join(framesDir,'frame-'+String(startNumber).padStart(5,'0')+'.png');
  const source = frameSize(first);
  const scale = formats.scaleFactor(options.scale);
  const width = scale===1 ? source.width : Number(options.width ?? source.width);
  const height = scale===1 ? source.height : Number(options.height ?? source.height);
  const size = formats.outputSize(width,height,scale);
  const plan = formats.videoPlan({codec,...size,crf:options.crf,pixelFormat:options.pixelFormat});
  fs.mkdirSync(path.dirname(outputLocation), { recursive: true });
  const args = [
    '-nostdin', '-y', '-loglevel', 'error',
    '-xerror', '-nostats', '-progress', 'pipe:1', '-framerate', String(fps),
    '-start_number', String(startNumber),
    '-i', path.join(framesDir.replaceAll('%','%%'), 'frame-%05d.png'),
  ];
  args.push(...plan.args);
  if (size.width!==source.width || size.height!==source.height) {
    args.push('-vf','scale='+size.width+':'+size.height);
  }
  args.push('-r',String(fps),'-frames:v',String(fileNames.length));
  const staged = new RenderOutput(outputLocation);
  try {
    args.push('-an',...formats.containerArgs(staged.media),staged.media);
    await new Promise((resolve, reject) => {
      const ff = spawn('ffmpeg', args, { stdio: ['ignore', 'pipe', 'pipe'] });
      let stderr = '';
      let progress = '';
      const abort = () => ff.kill('SIGKILL');
      signal?.addEventListener?.('abort',abort,{once:true});
      if (signal?.aborted) abort();
      ff.stdout.on('data', d => { progress = (progress+d).slice(-8192); });
      ff.stderr.on('data', d => { stderr = (stderr+d).slice(-4096); });
      ff.on('error', reject);
      ff.on('close', code => {
        signal?.removeEventListener?.('abort',abort);
        if (signal?.aborted) return reject(abortError());
        if (code !== 0) return reject(new Error(`ffmpeg stitch failed (${code}): ${stderr.trim()}`));
        const count = [...progress.matchAll(/^frame=\s*(\d+)/gm)].at(-1)?.[1];
        if (Number(count)!==fileNames.length) return reject(new Error('Incomplete stitched sequence'));
        resolve();
      });
    });
    if (signal?.aborted) throw abortError();
    const pixelFormat = formats.verifyVideo(staged.media,size.width,size.height,fileNames.length,false,plan);
    const sizeInBytes = fs.statSync(staged.media).size;
    staged.publish();
    return { outputLocation, outputPath:outputLocation,sizeInBytes,frames:fileNames.length,
      ...size,codec,pixelFormat };
  } finally {
    staged.close();
  }
}

module.exports = {
  getCompositions,
  selectComposition,
  renderStill,
  renderMedia,
  renderFrames,
  stitchFramesToVideo,
  version: () => {
    try { return loadNative().nativeVersion(); } catch (e) { return 'unavailable'; }
  },
  __internal: { parseRsceneConfig, compositionsFromRscene, compositionsFromJson },
};
