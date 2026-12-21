// Tier A compiler API.
//
//   compileTsx(entryPath, options)      -> metadata + compositions (no render)
//   createSession(entryPath, options)   -> reusable compiler session (compiles once)
//   session.renderSceneIR(frame, comp, inputProps) -> Scene IR JSON
//   irToRscene(ir)                      -> .rscene directive text for that frame
//   session.buildFrameRscene(comp, {start, end}, inputProps) -> full multi-frame .rscene
//
// Supported entry idioms:
//   (a) registerRoot(Root) or `export const Root = () => <Composition .../>`
//       (`<Folder name="...">` nesting is walked and every composition listed)
//   (b) default export / named export(s) of composition config objects:
//       { id, component, width, height, fps, durationInFrames, defaultProps }

import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createLoader } from './loader.mjs';
import { createRuntime, discoverCompositions, renderCompositionTree, renderCompositionTreeAsync } from './runtime.mjs';
import { layoutHostTree } from './layout.mjs';
import { AssetManager, nativeImageBytes } from './assets.mjs';
import { assembleAudio } from './audio_timeline.mjs';
import { validateArtifactNames } from './artifacts.mjs';
import { createFontRegistry } from './ttf_metrics.mjs';
import { compileTsx } from './compile_entry.mjs';
import { zodToJsonSchema, formatZodIssues } from './zod_schema.mjs';

export { compileTsx };

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const COMPILER_DIR = path.resolve(HERE, '..');
export const REPO_ROOT = path.resolve(COMPILER_DIR, '..', '..');

function directiveText(text, preserveSpace = false) {
  const s = String(text)
    .replace(/[\r\n\t]+/g, ' ')
    .replace(/[·•]/g, '-')
    .replace(/→/g, '->')
    .replace(/←/g, '<-')
    .replace(/[—–]/g, '-')
    .replace(/[’‘]/g, "'")
    .replace(/[“”]/g, "'")
    .replace(/…/g, '...')
    .replace(/×/g, 'x')
    .replace(/"/g, "'")
    .replace(/[^\x20-\x7E]/g, '?');
  return preserveSpace ? s : s.replace(/\s+/g, ' ').trim();
}
function directiveUtf8Text(text, preserveSpace = false) {
  const s = String(text)
    .replace(/[\r\n\t]+/g, ' ')
    .replace(/"/g, "'")
    .replace(/[\x00-\x1F\x7F]/g, '');
  return preserveSpace ? s : s.replace(/\s+/g, ' ').trim();
}
function directivePath(p) {
  return String(p).replace(/"/g, "'").replace(/[\r\n]/g, '');
}
function num(v, fallback = 0) {
  const n = Math.round(Number(v));
  return Number.isFinite(n) ? n : fallback;
}

/**
 * Convert a single-frame Scene IR into `.rscene` directive lines.
 */
export function irToRscene(ir, opts = {}) {
  const lines = [];
  const f = ir.frame;
  const dur = 1;
  if (opts.withConfig !== false) {
    lines.push(`# Tier A compiled scene IR (frame ${f}) — ${ir.compositionId || 'composition'}`);
    lines.push(`CONFIG ${num(ir.width, 1)} ${num(ir.height, 1)} ${num(ir.fps, 30)} ${num(ir.durationInFrames, 1)}`);
    for (const fd of ir.fonts || []) {
      lines.push(`FONT ${num(fd.id, 0)} "${directivePath(fd.path)}"`);
    }
  }
  const emitLayer = (op) => {
    const c = op.color || [255, 255, 255, 255];
    switch (op.type) {
      case 'clip':
        lines.push(`CLIP ${f} ${dur} ${num(op.x)} ${num(op.y)} ${num(op.w)} ${num(op.h)}`);
        break;
      case 'unclip':
        lines.push(`UNCLIP ${f} ${dur}`);
        break;
      case 'bg':
        lines.push(`BG ${f} ${dur} ${num(op.top[0])} ${num(op.top[1])} ${num(op.top[2])} ${num(op.bottom[0])} ${num(op.bottom[1])} ${num(op.bottom[2])}`);
        break;
      case 'rect':
        lines.push(
          `RECT ${f} ${dur} ${num(op.x)} ${num(op.y)} ${num(op.x)} ${num(op.y)} ${num(op.w)} ${num(op.h)} ${num(op.radius)} ` +
            `${num(c[0])} ${num(c[1])} ${num(c[2])} ${num(c[3], 255)} 0`,
        );
        break;
      case 'circle':
        lines.push(
          `CIRCLE ${f} ${dur} ${num(op.cx)} ${num(op.cy)} ${num(op.cx)} ${num(op.cy)} ${num(op.r)} ${num(op.r)} ` +
            `${num(c[0])} ${num(c[1])} ${num(c[2])} ${num(c[3], 255)} 0`,
        );
        break;
      case 'ttftext': {
        const t = directiveUtf8Text(op.text, !!op.preserveSpace);
        if (!t) break;
        lines.push(
          `TTFTEXT ${f} ${dur} ${num(op.fontId, 0)} ${num(op.x)} ${num(op.y)} ${Math.max(4, num(op.sizePx, 16))} ` +
            `${num(c[0])} ${num(c[1])} ${num(c[2])} ${num(c[3], 255)} ${num(op.align, 0)} "${t}"`,
        );
        break;
      }
      case 'text': {
        const t = directiveText(op.text, !!op.preserveSpace);
        if (!t) break;
        lines.push(
          `VTEXT ${f} ${dur} ${num(op.cx)} ${num(op.y)} ${num(op.y)} ${Math.max(1, num(op.sizePx, 16))} ` +
            `${num(c[0])} ${num(c[1])} ${num(c[2])} 0 "${t}"`,
        );
        break;
      }
      case 'img':
        lines.push(
          `IMG ${f} ${dur} ${num(op.x)} ${num(op.y)} ${num(op.x)} ${num(op.y)} ${num(op.w)} ${num(op.h)} ${num(op.alpha, 255)} 0 "${directivePath(op.path)}"`,
        );
        break;
      case 'imgmask':
        lines.push(
          `IMG_MASK ${f} ${dur} ${num(op.x)} ${num(op.y)} ${num(op.x)} ${num(op.y)} ${num(op.w)} ${num(op.h)} ${num(op.alpha, 255)} ${num(op.mask, 1)} 0 "${directivePath(op.path)}"`,
        );
        break;
      case 'sprite':
        lines.push(
          `SPRITE ${f} ${dur} ${num(op.cx)} ${num(op.cy)} ${num(op.cx)} ${num(op.cy)} ${num(op.scalePct, 100)} ${num(op.scalePct, 100)} 0 ` +
            `${num(op.alpha, 255)} ${num(op.alpha, 255)} 0 0 ${Math.round(op.rotDeg || 0)} "${directivePath(op.path)}"`,
        );
        break;
      case 'star':
        lines.push(
          `STAR ${f} ${dur} ${num(op.cx)} ${num(op.cy)} ${num(op.outerR)} ${num(op.innerR)} ${num(op.pts, 5)} ${num(op.rot, 0)} ` +
            `${num(c[0])} ${num(c[1])} ${num(c[2])} ${num(c[3], 255)}`,
        );
        break;
      case 'glow':
        lines.push(
          `GLOW ${f} ${dur} ${num(op.cx)} ${num(op.cy)} ${num(op.radius)} ${num(c[0])} ${num(c[1])} ${num(c[2])} ${num(c[3], 115)}`,
        );
        break;
      case 'blur':
        lines.push(
          `BLUR ${f} ${dur} ${num(op.x)} ${num(op.y)} ${Math.max(1, num(op.w, 1))} ${Math.max(1, num(op.h, 1))} ${Math.max(1, num(op.radius, 8))}`,
        );
        break;
      case 'ring':
        lines.push(
          `RING ${f} ${dur} ${num(op.cx)} ${num(op.cy)} ${Math.max(1, num(op.outerR, 1))} ${Math.max(0, num(op.innerR, 0))} ` +
            `${num(c[0])} ${num(c[1])} ${num(c[2])} ${num(c[3], 255)}`,
        );
        break;
      case 'noise':
        lines.push(
          `NOISE ${f} ${dur} ${num(op.seed, 42)} ${num(op.scaleShift, 4)} ` +
            `${num(op.c1[0])} ${num(op.c1[1])} ${num(op.c1[2])} ${num(op.c2[0])} ${num(op.c2[1])} ${num(op.c2[2])} ${num(op.alpha, 95)}`,
        );
        break;
      case 'mesh3d':
        lines.push(
          `MESH3D ${f} ${dur} ${num(op.kindId, 0)} ${num(op.cx)} ${num(op.cy)} ${num(op.scale, 82)} ${num(op.rx, 3)} ${num(op.ry, 5)} ` +
            `${num(op.base[0])} ${num(op.base[1])} ${num(op.base[2])} ${num(op.wire[0])} ${num(op.wire[1])} ${num(op.wire[2])}`,
        );
        break;
      case 'audio_file':
        lines.push(
          `AUDIO_FILE ${num(op.start)} ${num(op.dur)} ${num(op.trim)} ${num(op.volume, 100)} ${num(op.pan, 50)} "${directivePath(op.path)}"`,
        );
        break;
      case 'audio':
        lines.push(
          `AUDIO ${num(op.start)} ${num(op.dur)} ${num(op.freqStart)} ${num(op.freqEnd)} ${num(op.amp)} ${num(op.waveform, 0)} ${num(op.pan, 50)}`,
        );
        break;
      default:
        break;
    }
  };
  for (const op of ir.ops || []) emitLayer(op);
  for (const op of ir.audioOps || []) emitLayer(op);
  return lines.join('\n') + (lines.length ? '\n' : '');
}

/**
 * Resolve composition metadata for a given inputProps override:
 *   1. merge defaultProps + inputProps
 *   2. if the composition has a Zod `schema`, validate (safeParse) and apply
 *      parsed defaults; invalid props throw ERR_ZOD_VALIDATION
 *   3. if it has `calculateMetadata`, await it (sync or async) and apply
 *      returned width/height/fps/durationInFrames (and optional props)
 * Returns a resolved composition clone with `resolvedProps` and `propsSchema`.
 */
export async function resolveCompositionMetadata(comp, inputProps = {}) {
  const propsSchema = comp.propsSchema ?? (comp.schema ? zodToJsonSchema(comp.schema) : null);
  let merged = { ...(comp.defaultProps || {}), ...(inputProps || {}) };
  if (comp.schema && typeof comp.schema.safeParse === 'function') {
    const parsed = comp.schema.safeParse(merged);
    if (!parsed.success) {
      const err = new Error(
        `Zod validation failed for composition "${comp.id}": ${formatZodIssues(parsed.error)}`,
      );
      err.code = 'ERR_ZOD_VALIDATION';
      err.issues = Array.isArray(parsed.error.issues) ? parsed.error.issues : [];
      err.compositionId = comp.id;
      throw err;
    }
    merged = { ...merged, ...parsed.data };
  }
  const resolved = {
    ...comp,
    isStill: !!comp.isStill,
    propsSchema,
    schema: comp.schema || null,
    calculateMetadata: comp.calculateMetadata || null,
  };
  if (typeof comp.calculateMetadata === 'function') {
    const result = await comp.calculateMetadata({
      props: merged,
      defaultProps: { ...(comp.defaultProps || {}) },
      abortSignal: undefined,
    });
    if (result && typeof result === 'object') {
      if (result.props && typeof result.props === 'object' && !Array.isArray(result.props)) {
        merged = { ...merged, ...result.props };
      }
      for (const key of ['width', 'height', 'fps', 'durationInFrames']) {
        if (result[key] !== undefined) {
          const v = Number(result[key]);
          if (!Number.isFinite(v) || v <= 0) {
            throw new Error(
              `calculateMetadata() for composition "${comp.id}" returned invalid ${key}: ${String(result[key])}`,
            );
          }
          resolved[key] = v;
        }
      }
      // Still compositions always render a single frame.
      if (resolved.isStill) resolved.durationInFrames = 1;
    }
  }
  resolved.resolvedProps = merged;
  return resolved;
}

export function createSession(entryPath, options = {}) {
  // Layout utilities can run at module scope, before the first frame is rendered.
  const fonts = createFontRegistry(options);
  const compiled = compileTsx(entryPath, { ...options, fontRegistry: fonts });
  const { loader } = compiled;
  const assets = new AssetManager({
    entryDir: compiled.entryDir,
    publicDir: compiled.publicDir,
    cwd: options.cwd || process.cwd(),
    cacheDir: options.cacheDir || path.join(COMPILER_DIR, '.cache', 'assets'),
  });

  const compById = new Map(compiled.compositions.map((c) => [c.id, c]));

  function getComposition(id) {
    const comp = compById.get(id);
    if (!comp) {
      throw new Error(`Composition "${id}" not found. Available: ${[...compById.keys()].join(', ')}`);
    }
    return comp;
  }

  function finishIR(comp, frame, layout, treeOut, inputProps, events) {
    if (treeOut.artifacts?.length > 1) validateArtifactNames(treeOut.artifacts);
    if (events) events.push(...layout.audioOps);
    const warnings = [...new Set([...(treeOut.warnings || []), ...layout.warnings, ...assets.warnings])];
    return {
      compositionId: comp.id,
      width: comp.width,
      height: comp.height,
      fps: comp.fps,
      durationInFrames: comp.durationInFrames,
      frame,
      inputProps: inputProps || {},
      ops: layout.ops,
      audioOps: events ? [] : assembleAudio(layout.audioOps, comp.fps, assets.cacheDir),
      ...(treeOut.markers?.length ? { markers: treeOut.markers } : {}),
      ...(treeOut.artifacts?.length ? { artifacts: treeOut.artifacts } : {}),
      fonts: fonts.declarations(),
      warnings,
      barrierWaitMs: Number(treeOut.barrierWaitMs) || 0,
      attempts: Number(treeOut.attempts) || 1,
    };
  }

  /** Synchronous frame render (no delayRender barrier; throws if handles pending). */
  function renderSceneIR(frame, compOrId, inputProps = {}, opts = {}) {
    let comp = typeof compOrId === 'string' ? getComposition(compOrId) : compOrId;
    // Validate + apply schema defaults synchronously when not yet resolved.
    if (comp.schema && comp.resolvedProps == null && typeof comp.schema.safeParse === 'function') {
      const merged = { ...(comp.defaultProps || {}), ...(inputProps || {}) };
      const parsed = comp.schema.safeParse(merged);
      if (!parsed.success) {
        const err = new Error(`Zod validation failed for composition "${comp.id}": ${formatZodIssues(parsed.error)}`);
        err.code = 'ERR_ZOD_VALIDATION';
        err.issues = parsed.error.issues || [];
        throw err;
      }
      comp = { ...comp, resolvedProps: { ...merged, ...parsed.data } };
    }
    const runtime = loader.runtime;
    const treeOut = renderCompositionTree(runtime, comp, frame, inputProps);
    const layout = layoutHostTree(treeOut.nodes, {
      inlinePlanes: opts.inlinePlanes,
      muted: opts.muted,
      width: comp.width,
      height: comp.height,
      frame,
      assets,
      fonts,
      onWarning: (w) => {
        if (compiled.warningsSet) compiled.warningsSet.add(w);
        else if (Array.isArray(compiled.warnings) && !compiled.warnings.includes(w)) compiled.warnings.push(w);
      },
    });
    return finishIR(comp, frame, layout, treeOut, inputProps, opts.audioEvents);
  }

  /**
   * Asynchronous frame render: supports delayRender()/continueRender() barriers
   * (awaits and re-renders) and cancelRender() errors. Fast path = one expand.
   */
  async function renderSceneIRAsync(frame, compOrId, inputProps = {}, opts = {}) {
    let comp = typeof compOrId === 'string' ? getComposition(compOrId) : compOrId;
    if (comp.schema && comp.resolvedProps == null && typeof comp.schema.safeParse === 'function') {
      const merged = { ...(comp.defaultProps || {}), ...(inputProps || {}) };
      const parsed = comp.schema.safeParse(merged);
      if (!parsed.success) {
        const err = new Error(`Zod validation failed for composition "${comp.id}": ${formatZodIssues(parsed.error)}`);
        err.code = 'ERR_ZOD_VALIDATION';
        err.issues = parsed.error.issues || [];
        throw err;
      }
      comp = { ...comp, resolvedProps: { ...merged, ...parsed.data } };
    }
    const runtime = loader.runtime;
    const treeOut = await renderCompositionTreeAsync(runtime, comp, frame, inputProps, opts);
    const layout = layoutHostTree(treeOut.nodes, {
      inlinePlanes: opts.inlinePlanes,
      muted: opts.muted,
      width: comp.width,
      height: comp.height,
      frame,
      assets,
      fonts,
      onWarning: (w) => {
        if (compiled.warningsSet) compiled.warningsSet.add(w);
        else if (Array.isArray(compiled.warnings) && !compiled.warnings.includes(w)) compiled.warnings.push(w);
      },
    });
    return finishIR(comp, frame, layout, treeOut, inputProps, opts.audioEvents);
  }

  /**
   * Build a complete `.rscene` that renders frames [start, end) (end exclusive)
   * through the native Rattle engine. Each frame's React tree is evaluated with
   * the real frame number and emitted as `from=frame, dur=1` layers.
   */
  function buildFrameRscene(compOrId, range, inputProps = {}, opts = {}) {
    const comp = typeof compOrId === 'string' ? getComposition(compOrId) : compOrId;
    const start = Math.max(0, range.start ?? 0);
    const end = Math.max(start, range.end ?? comp.durationInFrames);
    const lines = [];
    lines.push(`# Tier A rscene — composition ${comp.id} frames [${start}, ${end})`);
    lines.push(`CONFIG ${comp.width} ${comp.height} ${comp.fps} ${Math.max(comp.durationInFrames, end)}`);
    lines.push(`RENDER raw ${start} ${end}`);
    for (const fd of fonts.declarations()) {
      lines.push(`FONT ${num(fd.id, 0)} "${directivePath(fd.path)}"`);
    }
    const audioEvents = [];
    const artifacts = [];
    const names = new Set();
    const warnings = new Set();
    for (let f = start; f < end; f++) {
      const ir = renderSceneIR(f, comp, inputProps, { ...opts, audioEvents });
      if (ir.artifacts) {
        validateArtifactNames(ir.artifacts,names);
        for (const artifact of ir.artifacts) artifacts.push(artifact);
      }
      for (const w of ir.warnings) warnings.add(w);
      const text = irToRscene(ir, { withConfig: false });
      if (text) lines.push(text.replace(/\n$/, ''));
    }
    const audioOps = assembleAudio(audioEvents, comp.fps, assets.cacheDir);
    if (audioOps.length) lines.push(irToRscene({audioOps}, {withConfig:false}).trimEnd());
    return {
      text: lines.join('\n') + '\n',
      start,
      end,
      frameCount: end - start,
      audioOps,
      ...(artifacts.length ? {artifacts} : {}),
      warnings: [...warnings, ...assets.warnings],
      composition: comp,
    };
  }

  /**
   * Async variant of buildFrameRscene: evaluates each frame through the async
   * render path (delayRender barrier support, cancelRender propagation).
   */
  async function buildFrameRsceneAsync(compOrId, range, inputProps = {}, opts = {}) {
    const comp = typeof compOrId === 'string' ? getComposition(compOrId) : compOrId;
    const start = Math.max(0, range.start ?? 0);
    let end = Math.max(start, range.end ?? comp.durationInFrames);
    const imageSizes = new Map();
    let imageBytes = 0;
    const lines = [];
    for (const fd of fonts.declarations()) {
      lines.push(`FONT ${num(fd.id, 0)} "${directivePath(fd.path)}"`);
    }
    const audioEvents = [];
    const artifacts = [];
    const names = new Set();
    const warnings = new Set();
    let barrierWaitMs = 0;
    let attempts = 1;
    for (let f = start; f < end; f++) {
      opts.checkCancelled?.();
      const ir = await renderSceneIRAsync(f, comp, inputProps, { ...opts, audioEvents });
      if (ir.artifacts) {
        validateArtifactNames(ir.artifacts,names);
        for (const artifact of ir.artifacts) artifacts.push(artifact);
      }
      for (const w of ir.warnings) warnings.add(w);
      barrierWaitMs += ir.barrierWaitMs || 0;
      attempts = Math.max(attempts, ir.attempts || 1);
      const text = irToRscene(ir, { withConfig: false });
      if (text) lines.push(text.replace(/\n$/, ''));
      // Stop at a frame boundary. Do not render a frame twice or split its
      // artifacts, audio windows, or delayRender lifecycle between workers.
      if (opts.imageBudgetBytes) {
        imageBytes += nativeImageBytes(ir.ops, imageSizes);
        if (imageBytes >= opts.imageBudgetBytes) {
          end = f + 1;
          break;
        }
      }
    }
    lines.unshift(
      `# Tier A rscene — composition ${comp.id} frames [${start}, ${end})`,
      `CONFIG ${comp.width} ${comp.height} ${comp.fps} ${Math.max(comp.durationInFrames, end)}`,
      `RENDER raw ${start} ${end}`,
    );
    // Mix original events across all workers once. Only bake per-worker
    // audio as well when the caller wants to save the individual scenes.
    if (opts.collectAudio) for (const event of audioEvents) opts.collectAudio.push(event);
    const audioOps = opts.deferAudio ? [] : assembleAudio(audioEvents, comp.fps, assets.cacheDir);
    if (audioOps.length) lines.push(irToRscene({audioOps}, {withConfig:false}).trimEnd());
    return {
      text: lines.join('\n') + '\n',
      start,
      end,
      frameCount: end - start,
      audioOps,
      ...(artifacts.length ? {artifacts} : {}),
      warnings: [...warnings, ...assets.warnings],
      composition: comp,
      barrierWaitMs,
      attempts,
      ...(opts.imageBudgetBytes ? {imageBytes} : {}),
    };
  }

  async function resolveCompositions(inputProps = {}) {
    return Promise.all(compiled.compositions.map((c) => resolveCompositionMetadata(c, inputProps)));
  }

  async function getResolvedComposition(id, inputProps = {}) {
    return resolveCompositionMetadata(getComposition(id), inputProps);
  }

  // Markers may be conditional or inside a Sequence. Walk the active trees
  // without invoking Yoga, reading video frames or starting an encoder.
  async function collectMarkers(id, inputProps = {}) {
    const comp = await getResolvedComposition(id, inputProps);
    const unique = new Map();
    for (let f = 0; f < comp.durationInFrames; f++) {
      const tree = await renderCompositionTreeAsync(loader.runtime, comp, f, inputProps);
      for (const marker of tree.markers) unique.set(JSON.stringify(marker), marker);
    }
    return [...unique.values()].sort((a, b) => a.from - b.from);
  }

  return {
    ...compiled,
    assets,
    getComposition,
    resolveCompositions,
    getResolvedComposition,
    collectMarkers,
    renderSceneIR,
    renderSceneIRAsync,
    buildFrameRscene,
    buildFrameRsceneAsync,
    irToRscene,
    warnings: compiled.warnings,
  };
}

export { createLoader, createRuntime, discoverCompositions };
