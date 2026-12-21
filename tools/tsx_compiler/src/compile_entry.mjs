// Entry compilation + composition discovery.
import path from 'node:path';
import { createLoader } from './loader.mjs';
import { discoverCompositions } from './runtime.mjs';
import { zodToJsonSchema } from './zod_schema.mjs';

function formatDiagnostics(diags) {
  return diags
    .map((d) => `${d.file}:${d.line}:${d.column} ${d.severity}: ${d.message}`)
    .join('\n');
}

/**
 * Compile an entry TSX/TS/JS file and return its composition metadata.
 * Does NOT render any frame.
 */
export function compileTsx(entryPath, options = {}) {
  const absEntry = path.resolve(options.cwd || process.cwd(), entryPath);
  const loader = createLoader({
    entryPath: absEntry, publicDir: options.publicDir, fontRegistry: options.fontRegistry,
  });
  const errorDiags = loader.diagnostics.filter((d) => d.severity === 'error');
  if (loader.entryError) {
    const err = loader.entryError;
    const e = new Error(`Failed to load entry ${absEntry}: ${err.message}`);
    e.cause = err;
    if (errorDiags.length) {
      e.diagnostics = errorDiags;
      e.message += `\n${formatDiagnostics(errorDiags)}`;
    }
    throw e;
  }
  if (errorDiags.length) {
    const e = new Error(`TypeScript diagnostics in ${absEntry}:\n${formatDiagnostics(errorDiags)}`);
    e.diagnostics = errorDiags;
    throw e;
  }

  const runtime = loader.runtime;
  const mod = loader.entryModule || {};
  const warnings = [];
  const warn = (m) => {
    if (!warnings.includes(m)) warnings.push(m);
  };

  let compositions = [];
  let registryError = null;

  const rootCandidates = [];
  if (runtime.state.registeredRoot) rootCandidates.push({ root: runtime.state.registeredRoot, source: 'registerRoot' });
  if (mod.Root) rootCandidates.push({ root: mod.Root, source: 'export Root' });
  const def = mod.default;
  if (def && (typeof def === 'function' || def.$$vnode || def.$$forwardRef)) rootCandidates.push({ root: def, source: 'default export' });

  for (const cand of rootCandidates) {
    const r = cand.root;
    if (typeof r === 'function' || (r && r.$$forwardRef) || (r && r.$$vnode)) {
      try {
        const list = discoverCompositions(runtime, r);
        if (list.length > 0) {
          compositions = list;
          break;
        }
      } catch (e) {
        registryError = e;
        break;
      }
    }
  }

  // Idiom (b): config-object exports.
  const addConfig = (obj, nameHint) => {
    if (!obj || typeof obj !== 'object' || Array.isArray(obj) || obj.$$vnode) return false;
    if (!obj.component || typeof obj.component !== 'function') return false;
    if (obj.width === undefined && obj.height === undefined && obj.durationInFrames === undefined && obj.fps === undefined && !obj.id) return false;
    if (compositions.some((c) => c.id === String(obj.id ?? nameHint))) return false;
    const isStill = !!obj.isStill;
    compositions.push({
      id: String(obj.id ?? nameHint ?? `Composition${compositions.length + 1}`),
      width: obj.width ?? 1920,
      height: obj.height ?? 1080,
      fps: obj.fps ?? 30,
      durationInFrames: isStill ? 1 : (obj.durationInFrames ?? 150),
      defaultProps: obj.defaultProps || {},
      component: obj.component,
      folder: '',
      folders: [],
      schema: obj.schema || null,
      calculateMetadata: typeof obj.calculateMetadata === 'function' ? obj.calculateMetadata : null,
      isStill,
    });
    return true;
  };
  const configCandidates = [];
  if (Array.isArray(def)) configCandidates.push(...def.map((o, i) => [o, `Composition${i + 1}`]));
  else if (def && typeof def === 'object') configCandidates.push([def, 'Composition']);
  if (Array.isArray(mod.compositions)) configCandidates.push(...mod.compositions.map((o, i) => [o, `Composition${i + 1}`]));
  if (mod.composition) configCandidates.push([mod.composition, 'Composition']);
  if (mod.config && mod.config.component) configCandidates.push([mod.config, 'Composition']);
  for (const k of Object.keys(mod)) {
    if (['default', 'Root', 'compositions', 'composition', 'config'].includes(k)) continue;
    const v = mod[k];
    if (v && typeof v === 'object' && v.component && typeof v.component === 'function') configCandidates.push([v, k]);
  }
  for (const [o, hint] of configCandidates) addConfig(o, hint);

  if (compositions.length === 0) {
    const exported = Object.keys(mod).filter((k) => k !== '__esModule').join(', ') || '(none)';
    let msg = `No compositions found in ${absEntry}.\n`;
    msg += 'Tier A supports: (a) a Root component returning <Composition id=... component={...} width=... height=... fps=... durationInFrames=.../> (registered with registerRoot(Root) or exported as `Root`), possibly wrapped in <Folder name="...">; ';
    msg += 'or (b) a default/named export object { id, component, width, height, fps, durationInFrames, defaultProps }.\n';
    msg += `Module exports: ${exported}`;
    if (registryError) msg += `\nRoot registry error: ${registryError.message}`;
    const e = new Error(msg);
    if (registryError) e.cause = registryError;
    throw e;
  }

  // Attach JSON Schema descriptions for Zod schemas (sync, no validation yet).
  for (const c of compositions) {
    c.isStill = !!c.isStill;
    c.schema = c.schema || null;
    c.calculateMetadata = typeof c.calculateMetadata === 'function' ? c.calculateMetadata : null;
    c.propsSchema = c.schema ? zodToJsonSchema(c.schema) : (c.propsSchema || null);
  }

  // Validate ids unique
  const seen = new Set();
  for (const c of compositions) {
    if (seen.has(c.id)) {
      throw new Error(`Duplicate composition id "${c.id}" in ${absEntry}`);
    }
    seen.add(c.id);
  }

  return {
    entryPath: absEntry,
    entryDir: loader.entryDir,
    publicDir: loader.publicDir,
    compositions,
    runtime,
    loader,
    diagnostics: loader.diagnostics,
    warnings,
  };
}
