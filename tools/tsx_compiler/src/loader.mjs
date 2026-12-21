// TypeScript/TSX loader for Tier A.
//
// Uses the real `typescript` compiler API (`ts.transpileModule`) to transpile
// every `.tsx`/`.ts` module to CommonJS, then executes modules inside Node
// `vm.compileFunction` wrappers with a custom `require` that resolves:
//   - "react"             -> our React shim
//   - "react/jsx-runtime" -> classic-runtime bridge onto our createElement
//   - "remotion"          -> our Remotion API shim
//   - relative / absolute local files (.tsx, .ts, .jsx, .js, .mjs, .cjs, .json)
//   - node built-ins (path, crypto, ...)
//
// Nothing here launches a browser: Tier A is pure Node + TypeScript + Yoga.

import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { createRequire } from 'node:module';
import ts from 'typescript';
import { createRuntime, TRANSITION_MARKERS } from './runtime.mjs';
import { createLayoutUtilsShim } from './layout_utils.mjs';
import { createMediaUtilsShim } from './audio_reactive.mjs';
import { parseColor } from './color.mjs';
import { canvasAvailable } from '../preview/binding.mjs';
import { shaderAvailable, shaderNames } from '../shaders/webgl.mjs';
import { effectModule } from '../shaders/effects.mjs';

const nodeRequire = createRequire(import.meta.url);
// Keep the package allowlist explicit. Only these modules can be consumed
// directly without a browser, native React hooks or a Remotion provider.
const PURE_MODULES = new Set([
  '@remotion/animation-utils', '@remotion/captions', '@remotion/noise', '@remotion/paths',
]);

function shapeModule({ React, Remotion }) {
  const shapes = nodeRequire('@remotion/shapes');
  const api = { __esModule: true };
  for (const [key, make] of Object.entries(shapes)) {
    if (!key.startsWith('make')) continue;
    api[key] = make;
    // The package's React components depend on Studio context. Use the
    // same geometry factories and let Tier A paint the resulting SVG.
    api[key.slice(4)] = ({ style, className, pathStyle, from, durationInFrames, hidden, effects, effectsOutputSize,
      playbackRate, loop, loopBehavior, trimBefore, freeze, ...props }) => {
      if (hidden) return null;
      const { width, height, path, transformOrigin } = make(props);
      if (![width, height].every(Number.isFinite)) throw new Error(`Invalid ${key} dimensions`);
      const paint = { d: path, transformOrigin, style: pathStyle };
      for (const attr of ['fill', 'fillRule', 'fillOpacity', 'stroke', 'strokeWidth',
        'strokeOpacity', 'strokeDasharray', 'strokeDashoffset', 'strokeLinecap',
        'strokeLinejoin', 'opacity', 'transform']) {
        if (props[attr] !== undefined) paint[attr] = props[attr];
      }
      const svg = React.createElement('svg', {
        width, height, viewBox: `0 0 ${width} ${height}`, className, effects, effectsOutputSize,
        style: { overflow: 'visible', ...style },
      }, React.createElement('path', paint));
      if (from == null && durationInFrames == null) return svg;
      return React.createElement(Remotion.Sequence, {
        from, durationInFrames, playbackRate, loop, loopBehavior, trimBefore, freeze, layout: 'none',
      }, svg);
    };
  }
  return api;
}
const BUILTINS = new Set(nodeRequire('node:module').builtinModules);

const RESOLVE_EXTS = ['', '.tsx', '.ts', '.jsx', '.js', '.mjs', '.cjs', '.json'];
const SOURCE_EXTS = new Set(['.tsx', '.ts', '.jsx', '.js', '.mjs', '.cjs']);

function resolveLocal(spec, fromFile) {
  const baseDir = path.dirname(fromFile);
  const base = path.isAbsolute(spec) ? spec : path.resolve(baseDir, spec);
  for (const ext of RESOLVE_EXTS) {
    const cand = base + ext;
    try {
      if (fs.statSync(cand).isFile()) return cand;
    } catch {
      /* continue */
    }
  }
  try {
    if (fs.statSync(base).isDirectory()) {
      for (const idx of ['index.tsx', 'index.ts', 'index.jsx', 'index.js', 'index.mjs', 'index.cjs', 'index.json']) {
        const cand = path.join(base, idx);
        if (fs.existsSync(cand)) return cand;
      }
    }
  } catch {
    /* continue */
  }
  return null;
}

function formatDiagnostics(diags, file) {
  const out = [];
  for (const d of diags || []) {
    if (d.category === ts.DiagnosticCategory.Error || d.category === ts.DiagnosticCategory.Warning) {
      const msg = ts.flattenDiagnosticMessageText(d.messageText, '\n');
      if (d.file && typeof d.start === 'number') {
        const { line, character } = d.file.getLineAndCharacterOfPosition(d.start);
        out.push({ file, line: line + 1, column: character + 1, message: msg, severity: d.category === ts.DiagnosticCategory.Error ? 'error' : 'warning' });
      } else {
        out.push({ file, line: 0, column: 0, message: msg, severity: d.category === ts.DiagnosticCategory.Error ? 'error' : 'warning' });
      }
    }
  }
  return out;
}

export function transpileTsx(source, fileName) {
  const result = ts.transpileModule(source, {
    fileName,
    reportDiagnostics: true,
    compilerOptions: {
      jsx: ts.JsxEmit.React,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
      allowJs: true,
      resolveJsonModule: true,
      isolatedModules: true,
      sourceMap: false,
    },
  });
  const diagnostics = formatDiagnostics(result.diagnostics, fileName);
  return { code: result.outputText, diagnostics };
}

// Build a fresh table per session so composition code cannot change another
// composition's imports. The compatibility report inspects this same table.
export function createPresentationModules(canProject = canvasAvailable, canShade = shaderAvailable) {
  const makePresentation = (kind, props = {}, approximatedWith) => ({
    __presentation: true,
    kind,
    props,
    direction: props.direction,
    ...(approximatedWith ? { approximatedWith } : {}),
  });
  const fade = (props = {}) => makePresentation('fade', props);
  const slide = (props = {}) => makePresentation('slide', { direction: 'from-left', ...props });
  const wipe = (props = {}) => makePresentation('wipe', { direction: 'from-left', ...props });
  const none = () => makePresentation('none');
  const flip = (props = {}) => canProject()
    ? {...makePresentation('flip',props),requiresSkia:true}
    : makePresentation('fade',{},'flip approximated as fade. Install the optional preview dependencies for 3D projection.');
  const cube = (props = {}) => ({...makePresentation('cube',props),requiresSkia:true,unavailable:!canProject()});
  const clockWipe = props => makePresentation('clockWipe',props);
  const iris = props => makePresentation('iris',props);
  // Use the pinned package for the same option validation as the editor.
  const pushCut = props => makePresentation('pushCut',nodeRequire('@remotion/transitions/push-cut').pushCut(props).props);
  const byName = {fade,slide,wipe,none,flip,clockWipe,iris,pushCut,cube};
  for (const name of shaderNames) {
    const id = name.replace(/[A-Z]/g,letter=>'-'+letter.toLowerCase());
    byName[name] = (props={})=>{
      const upstream = nodeRequire('@remotion/transitions/'+id)[name](props);
      return {...makePresentation(name,upstream.props),shader:upstream.canvas,
        requiresSkia:true,requiresWebGL:true,unavailable:!canProject() || !canShade()};
    };
  }
  const subpaths = Object.create(null);
  for (const [name,factory] of Object.entries(byName)) {
    const id = name.replace(/[A-Z]/g,letter=>'-'+letter.toLowerCase());
    subpaths[id] = {[name]:factory,default:factory,__esModule:true};
  }
  return {subpaths,byName};
}

export function createLoader(opts = {}) {
  const entryPath = path.resolve(opts.entryPath);
  const entryDir = path.dirname(entryPath);
  let publicDir = opts.publicDir;
  if (!publicDir) {
    const candidate = path.join(entryDir, 'public');
    try {
      if (fs.statSync(candidate).isDirectory()) publicDir = candidate;
    } catch {
      /* none */
    }
  }
  const runtime = createRuntime({ publicDir, entryDir });
  const media = { __esModule: true, Video: runtime.Remotion.Video, Audio: runtime.Remotion.Audio };
  let shapes;
  const cache = new Map();
  const diagnostics = [];

  // -------------------------------------------------------------------------
  // Ecosystem shims (all deterministic, zero DOM/browser)
  // -------------------------------------------------------------------------
  // "zod": the real zod@3 package installed in tools/tsx_compiler/node_modules.
  // Loaded lazily so compositions without schemas never require it.
  let _zodModule = null;
  function getZod() {
    if (_zodModule) return _zodModule;
    let rawZod;
    try {
      rawZod = nodeRequire('zod');
    } catch (e) {
      throw new Error(`zod package is required for composition schemas but could not be loaded: ${e.message}`);
    }
    const zMod = rawZod && rawZod.z ? rawZod.z : rawZod;
    _zodModule = { ...rawZod, z: zMod, default: zMod, __esModule: true };
    return _zodModule;
  }

  function isValidCssColor(v) {
    if (typeof v !== 'string') return false;
    const s = v.trim();
    if (!s || s.length > 64) return false;
    return parseColor(s) !== null;
  }
  let _zodTypesShim = null;
  function getZodTypesShim() {
    if (_zodTypesShim) return _zodTypesShim;
    const z = getZod().z;
    const zColor = () => {
      const schema = z.string().refine((v) => isValidCssColor(v), { message: 'Invalid color' });
      schema.__rattleColor = true;
      return schema;
    };
    const zTextarea = () => z.string();
    const zMatrix = () => z.array(z.number());
    _zodTypesShim = {
      zColor,
      zTextarea,
      zMatrix,
      default: { zColor, zTextarea, zMatrix },
      __esModule: true,
    };
    return _zodTypesShim;
  }

  const layoutUtilsShim = createLayoutUtilsShim(opts.fontRegistry);
  const mediaUtilsShim = createMediaUtilsShim({ runtime, entryDir, publicDir });
  Object.assign(runtime.Remotion, {
    useAudioData: mediaUtilsShim.useAudioData,
    getAudioData: mediaUtilsShim.getAudioData,
    visualizeAudio: mediaUtilsShim.visualizeAudio,
    visualizeAudioWaveform: mediaUtilsShim.visualizeAudioWaveform,
    useAudioBands: mediaUtilsShim.useAudioBands,
    useBeatImpulse: mediaUtilsShim.useBeatImpulse,
    useSpringOnBeat: mediaUtilsShim.useSpringOnBeat,
  });

  // "@remotion/transitions"
  const {linearTiming, springTiming} = nodeRequire('@remotion/transitions');
  const {subpaths:TRANSITION_SUBPATHS,byName} = createPresentationModules();
  const TransitionSeries = TRANSITION_MARKERS.TransitionSeries;
  const transitionsShim = {
    TransitionSeries,
    linearTiming,
    springTiming,
    ...byName,
    useTransitionProgress: () => {
      const entering = runtime.React.useContext(runtime.transitionContexts.entering);
      const exiting = runtime.React.useContext(runtime.transitionContexts.exiting);
      return {isInTransitionSeries:entering != null || exiting != null,
        entering:entering ?? 1, exiting:exiting ?? 0};
    },
    default: {TransitionSeries,linearTiming,springTiming,...byName},
    __esModule: true,
  };

  const jsxRuntime = {
    jsx(type, config, _key) {
      const { children, ...rest } = config || {};
      return runtime.React.createElement(type, rest, children);
    },
    jsxs(type, config, _key) {
      const { children, ...rest } = config || {};
      return runtime.React.createElement(type, rest, children);
    },
    Fragment: runtime.FRAGMENT,
  };
  jsxRuntime.default = jsxRuntime;

  function loadModule(absPath) {
    if (cache.has(absPath)) return cache.get(absPath).exports;
    const ext = path.extname(absPath).toLowerCase();
    const mod = { exports: {}, filename: absPath, id: absPath, loaded: false };
    cache.set(absPath, mod);

    if (ext === '.json') {
      mod.exports = JSON.parse(fs.readFileSync(absPath, 'utf8'));
      mod.loaded = true;
      return mod.exports;
    }
    const source = fs.readFileSync(absPath, 'utf8');
    let code = source;
    if (SOURCE_EXTS.has(ext)) {
      let res;
      try {
        res = transpileTsx(source, absPath);
      } catch (e) {
        const err = new Error(`TypeScript transpile failed for ${absPath}: ${e.message}`);
        err.file = absPath;
        throw err;
      }
      diagnostics.push(...res.diagnostics);
      code = res.code;
    }
    const localRequire = (spec) => {
      if (spec === 'react') return runtime.React;
      if (spec === 'react/jsx-runtime' || spec === 'react/jsx-dev-runtime') return jsxRuntime;
      if (spec === 'remotion' || spec === 'remotion-rattle') return runtime.Remotion;
      if (PURE_MODULES.has(spec)) return nodeRequire(spec);
      if (spec === '@remotion/shapes') return shapes ??= shapeModule(runtime);
      if (spec === '@remotion/media') return media;
      if (spec === '@remotion/effects' || spec.startsWith('@remotion/effects/')) {
        return effectModule(spec.replace(/\.js$/,''));
      }
      if (spec === 'zod') return getZod();
      if (spec === '@remotion/zod-types') return getZodTypesShim();
      if (spec === '@remotion/layout-utils') return layoutUtilsShim;
      if (spec === '@remotion/media-utils' || spec === '@remotion-rattle/audio') return mediaUtilsShim;
      if (spec === '@remotion/transitions') return transitionsShim;
      if (spec.startsWith('@remotion/transitions/')) {
        const sub = spec.slice('@remotion/transitions/'.length).replace(/\.js$/, '');
        if (TRANSITION_SUBPATHS[sub]) return TRANSITION_SUBPATHS[sub];
        throw new Error(`Cannot resolve '@remotion/transitions/${sub}' (supported subpaths: ${Object.keys(TRANSITION_SUBPATHS).join(', ')})`);
      }
      if (spec.startsWith('./') || spec.startsWith('../') || spec.startsWith('/') || spec.startsWith('file://')) {
        const clean = spec.startsWith('file://') ? spec.slice(7) : spec;
        const resolved = resolveLocal(clean, absPath);
        if (!resolved) throw new Error(`Cannot resolve module '${spec}' from ${absPath}`);
        return loadModule(resolved);
      }
      const bare = spec.startsWith('node:') ? spec.slice(5) : spec;
      if (BUILTINS.has(spec) || BUILTINS.has(bare)) {
        return nodeRequire(spec);
      }
      throw new Error(`Cannot resolve module '${spec}' from ${absPath} (Tier A provides 'react', 'remotion', 'zod', '@remotion/zod-types', '@remotion/layout-utils', '@remotion/media', '@remotion/media-utils', '@remotion/transitions', '@remotion/shapes', ${[...PURE_MODULES].join(', ')}, local modules and Node built-ins)`);
    };
    const wrapper = `var __filename = ${JSON.stringify(absPath)}; var __dirname = ${JSON.stringify(path.dirname(absPath))};\n${code}`;
    let fn;
    try {
      fn = vm.compileFunction(wrapper, ['exports', 'require', 'module', '__filename', '__dirname'], {
        filename: absPath,
      });
    } catch (e) {
      const err = new Error(`Syntax error compiling ${absPath}: ${e.message}`);
      err.file = absPath;
      throw err;
    }
    try {
      fn.call(mod.exports, mod.exports, localRequire, mod, absPath, path.dirname(absPath));
    } catch (e) {
      // Annotate with module location if missing.
      if (e && typeof e === 'object' && !e.moduleFile) e.moduleFile = absPath;
      throw e;
    }
    mod.loaded = true;
    return mod.exports;
  }

  let entryModule = null;
  let entryError = null;
  try {
    entryModule = loadModule(entryPath);
  } catch (e) {
    entryError = e;
  }

  return {
    entryPath,
    entryDir,
    publicDir,
    runtime,
    diagnostics,
    entryModule,
    entryError,
    loadModule,
  };
}
