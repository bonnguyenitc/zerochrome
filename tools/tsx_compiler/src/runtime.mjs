// Tier A React + Remotion runtime.
//
// This is a deterministic, frame-oriented React renderer:
//   * `React.createElement` builds plain virtual nodes `{ $$vnode, type, props }`.
//   * Function components are invoked directly during a tree expansion pass.
//   * Hooks are pure per-invocation (each frame render expands a fresh tree):
//       useState / useReducer -> initial value + no-op setter
//       useMemo(fn)           -> fn()   (recomputed per frame, deterministic)
//       useRef(v)             -> { current: v } fresh per render
//       useEffect / useLayoutEffect -> no-op (documented deterministic choice:
//         frame renders are pure functions of frame; side effects never run)
//       useContext            -> reads the active <Context.Provider> stack
//   * Remotion components Sequence / Series / Loop / Freeze / AbsoluteFill /
//     Img / Video / Audio are mapped onto host nodes and a frame stack, so
//     `useCurrentFrame()` inside nested Sequence/Freeze/Loop composes exactly
//     like Remotion's SequenceContext math.
//   * Pure math (random, interpolate, Easing, spring, measureSpring) is the
//     official Remotion JS implementation re-exported from remotion_math.mjs.

import fs from 'node:fs';
import path from 'node:path';
import { audioClock } from './media.mjs';
import {
  remotionVersion,
  playbackState,
  playbackDuration,
  random,
  interpolate,
  interpolateColorsHelper,
  Easing,
  spring,
  measureSpring,
} from './remotion_math.mjs';

const FRAGMENT = Symbol.for('rattle.react.fragment');

// ---------------------------------------------------------------------------
// Built-in Remotion component markers
// ---------------------------------------------------------------------------
const mark = (name) => ({ $$remotion: name });
export const SequenceMarker = mark('Sequence');
export const SeriesSequenceMarker = mark('SeriesSequence');
export const SeriesMarker = mark('Series');
export const LoopMarker = mark('Loop');
export const FreezeMarker = mark('Freeze');
export const CompositionMarker = mark('Composition');
export const FolderMarker = mark('Folder');
export const ImgMarker = mark('Img');
export const VideoMarker = mark('Video');
export const OffthreadVideoMarker = mark('OffthreadVideo');
export const AudioMarker = mark('Audio');
export const Html5AudioMarker = mark('Html5Audio');
// Rattle-native extension tags (usable from "remotion" in Tier A).
export const StarMarker = mark('Star');
export const NoiseMarker = mark('Noise');
export const Mesh3DMarker = mark('Mesh3D');
export const GlowMarker = mark('Glow');
export const StillMarker = mark('Still');
export const TransitionSeriesMarker = mark('TransitionSeries');
export const TransitionSeriesSequenceMarker = mark('TransitionSeriesSequence');
export const TransitionSeriesTransitionMarker = mark('TransitionSeriesTransition');
TransitionSeriesMarker.Sequence = TransitionSeriesSequenceMarker;
TransitionSeriesMarker.Transition = TransitionSeriesTransitionMarker;
export const TRANSITION_MARKERS = {
  TransitionSeries: TransitionSeriesMarker,
  Sequence: TransitionSeriesSequenceMarker,
  Transition: TransitionSeriesTransitionMarker,
};

const ABSOLUTE_FILL_STYLE = {
  position: 'absolute',
  top: 0,
  left: 0,
  right: 0,
  bottom: 0,
  width: '100%',
  height: '100%',
  display: 'flex',
  flexDirection: 'column',
};

function mergeStyle(defaults, extra) {
  if (!extra) return { ...defaults };
  return { ...defaults, ...extra };
}

// ---------------------------------------------------------------------------
// Runtime factory
// ---------------------------------------------------------------------------
export function createRuntime(opts = {}) {
  const state = {
    frameStack: [0],
    timelineOffset: 0,
    toCompositionTime: (frame) => frame,
    freezeDepth: 0,
    markers: [],
    videoConfig: null,
    inputProps: {},
    hookOwner: null,
    registeredRoot: null,
    warnings: [],
    warningsSet: new Set(),
    delays: new Map(),
    delaySeq: 1,
    contextStacks: new Map(),
    publicDir: opts.publicDir || null,
    entryDir: opts.entryDir || process.cwd(),
    idCounter: 0,
    registryMode: false,
    registry: [],
    folderStack: [],
  };

  const warn = (msg) => {
    if (!state.warningsSet.has(msg)) {
      state.warningsSet.add(msg);
      state.warnings.push(msg);
    }
  };

  // -------------------------------------------------------------------------
  // React hooks
  // -------------------------------------------------------------------------
  function ensureHook(name) {
    if (!state.hookOwner) {
      throw new Error(`Invalid hook call: ${name}() called outside of a component render`);
    }
  }
  function useState(initial) {
    ensureHook('useState');
    const value = typeof initial === 'function' ? initial() : initial;
    return [value, () => {}];
  }
  function useReducer(reducer, initialArg, init) {
    ensureHook('useReducer');
    const value = init ? init(initialArg) : initialArg;
    return [value, () => {}];
  }
  function useMemo(factory, _deps) {
    ensureHook('useMemo');
    return factory();
  }
  function useCallback(fn, _deps) {
    ensureHook('useCallback');
    return fn;
  }
  function useRef(initial) {
    ensureHook('useRef');
    return { current: initial };
  }
  function useEffect(_fn, _deps) {
    ensureHook('useEffect');
    // Deterministic no-op: Tier A evaluates components as pure functions of frame.
  }
  function useLayoutEffect(_fn, _deps) {
    ensureHook('useLayoutEffect');
  }
  function useImperativeHandle() {
    ensureHook('useImperativeHandle');
  }
  function useDebugValue() {}
  function useId() {
    ensureHook('useId');
    state.idCounter += 1;
    return `:r${state.idCounter}:`;
  }
  function createContext(defaultValue) {
    const ctx = { $$context: true, _defaultValue: defaultValue };
    ctx.Provider = { $$contextProvider: true, $$contextObj: ctx };
    ctx.Consumer = { $$contextConsumer: true, $$contextObj: ctx };
    return ctx;
  }
  function useContext(ctx) {
    ensureHook('useContext');
    const stack = state.contextStacks.get(ctx);
    if (stack && stack.length > 0) return stack[stack.length - 1];
    return ctx && ctx._defaultValue;
  }

  // -------------------------------------------------------------------------
  // React element API
  // -------------------------------------------------------------------------
  function createElement(type, config, ...children) {
    const props = {};
    let key = null;
    if (config != null) {
      for (const k of Object.keys(config)) {
        if (k === 'key') {
          key = config.key;
          continue;
        }
        if (k === 'ref') continue; // refs are no-ops in Tier A
        props[k] = config[k];
      }
    }
    if (children.length === 1) props.children = children[0];
    else if (children.length > 1) props.children = children;
    if (type && type.defaultProps) {
      for (const k of Object.keys(type.defaultProps)) {
        if (props[k] === undefined) props[k] = type.defaultProps[k];
      }
    }
    return { $$vnode: true, type, props, key };
  }

  function cloneElement(el, config, ...children) {
    if (!el || !el.$$vnode) throw new Error('cloneElement() expects a valid React element');
    const props = { ...el.props };
    if (config != null) {
      for (const k of Object.keys(config)) {
        if (k === 'key' || k === 'ref') continue;
        props[k] = config[k];
      }
    }
    if (children.length === 1) props.children = children[0];
    else if (children.length > 1) props.children = children;
    return { $$vnode: true, type: el.type, props, key: config && config.key !== undefined ? config.key : el.key };
  }

  function isValidElement(x) {
    return !!(x && typeof x === 'object' && x.$$vnode);
  }

  class Component {
    constructor(props) {
      this.props = props;
    }
    setState() {}
    forceUpdate() {}
  }
  Component.prototype.isReactComponent = true;
  class PureComponent extends Component {}

  function memo(component, _compare) {
    if (typeof component === 'function') {
      const wrapped = (props) => component(props);
      wrapped.displayName = component.displayName || component.name;
      wrapped.defaultProps = component.defaultProps;
      return wrapped;
    }
    return component;
  }
  function forwardRef(render) {
    return { $$forwardRef: true, render };
  }
  function StrictMode({ children }) {
    return children;
  }
  function Suspense({ children }) {
    return children;
  }
  const Children = {
    map(children, fn, thisArg) {
      if (children == null) return children;
      const arr = Array.isArray(children) ? children : [children];
      return arr.map((c, i) => fn.call(thisArg, c, i, arr));
    },
    forEach(children, fn, thisArg) {
      if (children == null) return;
      const arr = Array.isArray(children) ? children : [children];
      arr.forEach((c, i) => fn.call(thisArg, c, i, arr));
    },
    count(children) {
      if (children == null) return 0;
      if (Array.isArray(children)) return children.reduce((n, c) => n + Children.count(c), 0);
      return 1;
    },
    toArray(children) {
      const out = [];
      const walk = (c) => {
        if (c == null || typeof c === 'boolean') return;
        if (Array.isArray(c)) c.forEach(walk);
        else out.push(c);
      };
      walk(children);
      return out;
    },
    only(children) {
      if (!isValidElement(children)) throw new Error('React.Children.only expected a single React element');
      return children;
    },
  };

  const React = {
    createElement,
    cloneElement,
    isValidElement,
    Fragment: FRAGMENT,
    StrictMode,
    Suspense,
    Component,
    PureComponent,
    Children,
    useState,
    useReducer,
    useMemo,
    useCallback,
    useRef,
    useEffect,
    useLayoutEffect,
    useImperativeHandle,
    useDebugValue,
    useId,
    useContext,
    createContext,
    memo,
    forwardRef,
  };
  React.default = React;
  React.__esModule = true;

  // -------------------------------------------------------------------------
  // Remotion API
  // -------------------------------------------------------------------------
  function useCurrentFrame() {
    return state.frameStack[state.frameStack.length - 1];
  }
  function useVideoConfig() {
    if (!state.videoConfig) {
      throw new Error('useVideoConfig() can only be called inside a component registered as a composition');
    }
    return state.videoConfig;
  }
  function getInputProps() {
    return state.inputProps;
  }
  function staticFile(name) {
    if (!state.publicDir) throw new Error('staticFile(): no public directory configured');
    return path.join(state.publicDir, String(name).replace(/^\/+/, ''));
  }
  // Snapshot the public tree at first use. Repeated frames should not walk
  // the filesystem or share mutable descriptors with a previous render.
  let files;
  function getStaticFiles() {
    if (!state.publicDir) return [];
    if (!files) {
      const entries = [];
      const visit = (dir) => {
        for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
          const full = path.join(dir, item.name);
          if (item.isDirectory()) visit(full);
          if (!item.isFile()) continue;
          const name = path.relative(state.publicDir, full).split(path.sep).join('/');
          const stat = fs.statSync(full);
          entries.push({ name, src: staticFile(name), sizeInBytes: stat.size, lastModified: stat.mtimeMs });
        }
      };
      visit(state.publicDir);
      files = entries.sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
    }
    return files.map((file) => ({ ...file }));
  }
  function getRemotionEnvironment() {
    return {
      isRendering: true, isPlayer: false, isStudio: false,
      isReadOnlyStudio: false, isClientSideRendering: false,
    };
  }
  function canvasMedia({src, width, height, fit = 'fill', style, className, hidden, effects, onCanvasUpdated, onError,
    cropLeft, cropRight, cropTop, cropBottom, from, durationInFrames, trimBefore, loop,
    loopBehavior = 'loop', playbackRate, freeze}, animated) {
    if (hidden) return null;
    for (const [name,value] of Object.entries({width,height})) {
      if (value != null && (!Number.isSafeInteger(value) || value<=0)) {
        throw new Error('Canvas ' + name + ' must be a positive integer');
      }
    }
    if (!['fill','contain','cover'].includes(fit)) throw new Error('Invalid canvas fit: ' + fit);
    if (!['loop','pause-after-finish','clear-after-finish','repeat','extend'].includes(loopBehavior)) {
      throw new Error('Invalid AnimatedImage loopBehavior: ' + loopBehavior);
    }
    if (effects?.length || cropLeft || cropRight || cropTop || cropBottom || onCanvasUpdated) {
      throw new Error('Tier A does not support canvas effects, cropping or onCanvasUpdated');
    }
    // Resolve an implicit loop after the asset is mounted. Its period
    // depends on the decoded image, not the parent composition's duration.
    const intrinsicLoop = animated && loop && durationInFrames == null
      ? {trimBefore,playbackRate,freeze} : null;
    const canvas = createElement('rattle-canvas', {
      src, width, height, fit, style, className, animated, loopBehavior, onError, intrinsicLoop,
    });
    if (intrinsicLoop) return createElement(SequenceMarker,{from,layout:'none'},canvas);
    return createElement(SequenceMarker, {
      from, durationInFrames, trimBefore, loop, playbackRate, freeze, layout:'none',
      loopBehavior:loopBehavior==='extend' ? 'extend' : 'repeat',
    }, canvas);
  }

  function AnimatedImage(props) { return canvasMedia(props,true); }
  function CanvasImage(props) { return canvasMedia(props,false); }

  function Solid({ width, height, color = 'transparent', className, style, effects, hidden, from, durationInFrames,
    loop, loopBehavior, playbackRate, trimBefore, freeze, cropLeft, cropRight, cropTop, cropBottom }) {
    if (hidden) return null;
    if (![width, height].every((n) => Number.isInteger(n) && n > 0)) {
      throw new Error('<Solid> requires positive integer width and height');
    }
    if (effects?.length || cropLeft || cropRight || cropTop || cropBottom) {
      throw new Error('Tier A does not support Solid effects or cropping');
    }
    // A Solid's pixels sit on top of the canvas element's CSS background.
    const paint = createElement('rattle-solid-paint', { style: { ...ABSOLUTE_FILL_STYLE, backgroundColor: color } });
    const box = createElement('div', { className, style: { width, height, ...style } }, paint);
    return createElement(SequenceMarker, {
      from, durationInFrames, loop, loopBehavior, playbackRate, trimBefore, freeze, layout: 'none',
    }, box);
  }
  function Marker({ from, durationInFrames = 1, color = '#0b84f3', name, children }) {
    if (!Number.isFinite(from) || !Number.isInteger(durationInFrames) || durationInFrames <= 0) {
      throw new Error('<Marker> requires a finite from and positive integer durationInFrames');
    }
    if ([name, children, color].some(v => v != null && typeof v !== 'string')) {
      throw new Error('<Marker> name, text and color must be strings');
    }
    const start = state.toCompositionTime(state.timelineOffset + from);
    if (state.videoConfig && start >= 0 && start < state.videoConfig.durationInFrames) {
      const end = state.toCompositionTime(state.timelineOffset + from + durationInFrames);
      const span = (Number.isFinite(end) ? end : state.videoConfig.durationInFrames) - start;
      if (span > 0) state.markers.push({ from: start, durationInFrames: span, color, name, note: children });
    }
    return null;
  }
  function delayRender(label) {
    const handle = state.delaySeq++;
    state.delays.set(handle, label || `delayRender#${handle}`);
    return handle;
  }
  function continueRender(handle) {
    state.delays.delete(handle);
  }
  function cancelRender(err) {
    const e = err instanceof Error ? err : new Error(String(err));
    e.code = 'ERR_RENDER_CANCELLED';
    if (!String(e.message).includes('ERR_RENDER_CANCELLED')) {
      e.message = `ERR_RENDER_CANCELLED: ${e.message}`;
    }
    throw e;
  }
  function registerRoot(comp) {
    state.registeredRoot = comp;
  }

  function AbsoluteFill(props) {
    const { style, className, children, ...rest } = props || {};
    return createElement(
      'div',
      {
        ...rest,
        className,
        style: mergeStyle(ABSOLUTE_FILL_STYLE, style),
      },
      children,
    );
  }
  AbsoluteFill.displayName = 'AbsoluteFill';

  // Markers are plain objects consumed by the tree expander.
  const Sequence = SequenceMarker;
  const SeriesSequence = SeriesSequenceMarker;
  const Series = SeriesMarker;
  Series.Sequence = SeriesSequenceMarker;
  const Loop = LoopMarker;
  const Freeze = FreezeMarker;
  const Composition = CompositionMarker;
  const Folder = FolderMarker;
  const Img = ImgMarker;
  const Video = VideoMarker;
  const OffthreadVideo = OffthreadVideoMarker;
  const Audio = AudioMarker;
  const Html5Audio = Html5AudioMarker;
  const Star = StarMarker;
  const Noise = NoiseMarker;
  const Mesh3D = Mesh3DMarker;
  const Glow = GlowMarker;
  const Still = StillMarker;

  function interpolateColors(input, inputRange, outputRange, options) {
    return interpolateColorsHelper(input, inputRange, outputRange, options);
  }

  const Remotion = {
    VERSION: remotionVersion,
    Marker,
    Solid,
    AnimatedImage,
    CanvasImage,
    Html5Video: Video,
    getStaticFiles,
    getRemotionEnvironment,
    useRemotionEnvironment: getRemotionEnvironment,
    useDelayRender: () => ({ delayRender, continueRender, cancelRender }),
    // Tier A lays out at the composition's logical resolution.
    useCurrentScale: () => 1,
    usePixelDensity: () => 1,
    useIsInsideNonPremountFreeze: () => state.freezeDepth > 0,
    useCurrentFrame,
    useVideoConfig,
    getInputProps,
    staticFile,
    delayRender,
    continueRender,
    cancelRender,
    registerRoot,
    random,
    interpolate,
    interpolateColors,
    Easing,
    spring,
    measureSpring,
    Sequence,
    Series,
    Loop,
    Freeze,
    AbsoluteFill,
    Composition,
    Folder,
    Img,
    Video,
    OffthreadVideo,
    Audio,
    Html5Audio,
    Star,
    Noise,
    Mesh3D,
    Glow,
    Still,
    internals: {
      registerRoot,
    },
  };
  Remotion.default = Remotion;
  Remotion.__esModule = true;

  function assertDelaysCleared() {
    if (state.delays.size > 0) {
      const labels = [...state.delays.values()].join(', ');
      throw new Error(
        `delayRender() handle(s) still pending after synchronous render (${labels}). ` +
          'Tier A is synchronous: resolve assets without async delays or use Tier B for async DOM APIs.',
      );
    }
  }

  return { state, React, Remotion, warn, assertDelaysCleared, FRAGMENT };
}

// ---------------------------------------------------------------------------
// Host tree expansion
// ---------------------------------------------------------------------------
function makeHost(tag, props, runtime) {
  if (tag === 'video' || tag === '#audio' || tag === 'rattle-canvas') {
    const {frameStack, videoConfig, freezeDepth} = runtime.state;
    props = {...props, __localFrame:frameStack.at(-1), __fps:videoConfig.fps,
      __frozen:freezeDepth > 0, __audioClock:runtime.state.audioClock};
  }
  return { host: true, tag, props: props || {}, children: [] };
}

function pushElementChildren(hostNode, children, runtime) {
  flattenInto(children, runtime, hostNode.children);
}

function isWhitespaceText(n) {
  return n && n.host && n.tag === '#text' && String(n.text).trim() === '';
}

function flattenInto(node, runtime, out) {
  const { state } = runtime;
  if (node === null || node === undefined || typeof node === 'boolean') return;
  if (typeof node === 'string' || typeof node === 'number') {
    out.push({ host: true, tag: '#text', text: String(node) });
    return;
  }
  if (Array.isArray(node)) {
    for (const c of node) flattenInto(c, runtime, out);
    return;
  }
  if (typeof node !== 'object') return;

  // Context Consumer (render prop)
  if (node.$$vnode && node.type && node.type.$$contextConsumer) {
    const ctxObj = node.type.$$contextObj;
    const stack = state.contextStacks.get(ctxObj);
    const val = stack && stack.length ? stack[stack.length - 1] : ctxObj._defaultValue;
    if (typeof node.props.children === 'function') flattenInto(node.props.children(val), runtime, out);
    return;
  }

  if (!node.$$vnode) {
    // Some non-element object (e.g. Date) — ignore.
    return;
  }
  const { type, props } = node;
  const children = props ? props.children : undefined;

  if (type === runtime.FRAGMENT) {
    flattenInto(children, runtime, out);
    return;
  }
  if (typeof type === 'function') {
    let result;
    if (type.prototype && type.prototype.isReactComponent) {
      const inst = new type(props);
      inst.props = props;
      result = inst.render();
    } else {
      const prev = state.hookOwner;
      state.hookOwner = { name: type.displayName || type.name || 'Anonymous' };
      try {
        result = type(props);
      } finally {
        state.hookOwner = prev;
      }
    }
    flattenInto(result, runtime, out);
    return;
  }
  if (type && type.$$forwardRef) {
    const prev = state.hookOwner;
    state.hookOwner = { name: 'ForwardRef' };
    let result;
    try {
      result = type.render(props, null);
    } finally {
      state.hookOwner = prev;
    }
    flattenInto(result, runtime, out);
    return;
  }
  if (typeof type === 'string') {
    const host = makeHost(type, props, runtime);
    pushElementChildren(host, children, runtime);
    out.push(host);
    return;
  }
  if (type && type.$$contextProvider) {
    const ctxObj = type.$$contextObj;
    let stack = state.contextStacks.get(ctxObj);
    if (!stack) {
      stack = [];
      state.contextStacks.set(ctxObj, stack);
    }
    stack.push(props.value);
    try {
      flattenInto(children, runtime, out);
    } finally {
      stack.pop();
    }
    return;
  }
  if (type && type.$$remotion) {
    handleRemotion(type.$$remotion, props || {}, runtime, out);
    return;
  }
  throw new Error(`Unknown JSX element type: ${String(type)}`);
}

function wrapAbsoluteFill(kids, style, className, runtime) {
  const host = makeHost(
    'div',
    {
      style: mergeStyle(ABSOLUTE_FILL_STYLE, style),
      className,
    },
    runtime,
  );
  host.children = kids;
  return host;
}

function handleRemotion(kind, props, runtime, out) {
  const { state } = runtime;
  switch (kind) {
    case 'Sequence': {
      const parentFrame = state.frameStack[state.frameStack.length - 1];
      const from = props.from ?? 0;
      const duration = props.durationInFrames ?? Infinity;
      const elapsed = parentFrame - from;
      if (props.hidden || elapsed < 0) return;
      const rate = props.playbackRate ?? 1;
      const trim = props.trimBefore ?? 0;
      const frozen = props.freeze != null;
      if (!(duration > 0) || typeof duration !== 'number' || !Number.isFinite(from) ||
        !Number.isFinite(trim) || trim < 0 || (frozen && !Number.isFinite(props.freeze))) {
        throw new Error('Invalid Sequence timing. Check from, durationInFrames, trimBefore and freeze.');
      }
      const period = props.loop ? (Number.isFinite(duration) ? duration : state.videoConfig.durationInFrames) : null;
      const timing = playbackState(elapsed, rate, period, props.loopBehavior);
      if (!props.loop && timing.position >= duration) return;
      const local = frozen ? props.freeze : trim + timing.sourceFrame;
      const parentTime = state.toCompositionTime;
      const parentEnd = state.clockEnd;
      const parentAudio = state.audioClock;
      const parentOffset = state.timelineOffset;
      const cycle = timing.position - timing.sourceFrame;
      // A marker is authored in local source time. Invert the current pass
      // before applying enclosing sequences, including negative start offsets.
      // A fast parent may contain many more local frames than the root.
      // Keep this lazy so normal frame renders never scan a whole rate curve.
      const window = () => Math.max(0, parentEnd() - parentOffset - from);
      const inverse = d => playbackDuration(rate, d, window);
      state.clockEnd = () => trim + Math.min(duration, playbackState(window(), rate).position);
      state.audioClock = audioClock(parentAudio, {from, rate, duration, period, trim, behavior:props.loopBehavior});
      state.toCompositionTime = (point) => {
        const distance = point - trim;
        const offset = period && props.loopBehavior !== 'extend' && cycle > 0
          ? Math.round(cycle / period) * inverse(period) + inverse(distance)
          : inverse(cycle + distance);
        return parentTime(parentOffset + from + offset);
      };
      state.timelineOffset = 0;
      const kids = [];
      state.frameStack.push(local);
      if (frozen) state.freezeDepth++;
      try {
        flattenInto(props.children, runtime, kids);
      } finally {
        if (frozen) state.freezeDepth--;
        state.toCompositionTime = parentTime;
        state.clockEnd = parentEnd;
        state.audioClock = parentAudio;
        state.timelineOffset = parentOffset;
        state.frameStack.pop();
      }
      if (props.layout === 'none') {
        for (const k of kids) out.push(k);
      } else {
        out.push(wrapAbsoluteFill(kids, props.style, props.className, runtime));
      }
      return;
    }
    case 'Freeze': {
      const frameToFreeze = props.frame;
      if (typeof frameToFreeze !== 'number' || !Number.isFinite(frameToFreeze)) {
        throw new Error(`<Freeze /> requires a finite numeric 'frame' prop, got ${String(frameToFreeze)}`);
      }
      const current = state.frameStack[state.frameStack.length - 1];
      let active = props.active ?? true;
      if (typeof active === 'function') active = active(current);
      const kids = [];
      state.frameStack.push(active ? frameToFreeze : current);
      if (active) state.freezeDepth++;
      try {
        flattenInto(props.children, runtime, kids);
      } finally {
        if (active) state.freezeDepth--;
        state.frameStack.pop();
      }
      for (const k of kids) out.push(k);
      return;
    }
    case 'Loop': {
      const duration = props.durationInFrames;
      if (typeof duration !== 'number' || duration <= 0) {
        throw new Error(`<Loop /> requires a positive numeric 'durationInFrames' prop, got ${String(duration)}`);
      }
      const times = props.times ?? Infinity;
      const current = state.frameStack[state.frameStack.length - 1];
      if (current < 0) return;
      if (times !== Infinity && current >= duration * times) return;
      const iteration = Math.floor(current / duration);
      const local = current - iteration * duration;
      const kids = [];
      const parentAudio = state.audioClock;
      state.audioClock = audioClock(parentAudio, {duration, period:duration, times});
      state.frameStack.push(local);
      state.timelineOffset += iteration * duration;
      try {
        flattenInto(props.children, runtime, kids);
      } finally {
        state.audioClock = parentAudio;
        state.timelineOffset -= iteration * duration;
        state.frameStack.pop();
      }
      if (props.layout === 'none') {
        for (const k of kids) out.push(k);
      } else {
        out.push(wrapAbsoluteFill(kids, props.style, props.className, runtime));
      }
      return;
    }
    case 'Series': {
      const current = state.frameStack[state.frameStack.length - 1];
      // Collect Series.Sequence children (flatten arrays / fragments / nulls)
      const seqs = [];
      const collect = (c) => {
        if (c === null || c === undefined || typeof c === 'boolean') return;
        if (Array.isArray(c)) {
          c.forEach(collect);
          return;
        }
        if (c && c.$$vnode) {
          if (c.type === runtime.FRAGMENT) {
            collect(c.props.children);
            return;
          }
          if (c.type && c.type.$$remotion === 'SeriesSequence') {
            seqs.push(c);
            return;
          }
          if (typeof c.type === 'function') {
            // Evaluate wrapper component that returns a Series.Sequence
            const prev = state.hookOwner;
            state.hookOwner = { name: c.type.name || 'SeriesChild' };
            let res;
            try {
              res = c.type(c.props);
            } finally {
              state.hookOwner = prev;
            }
            collect(res);
            return;
          }
          runtime.warn('Series: non-Series.Sequence child ignored');
        }
      };
      collect(props.children);
      let start = 0;
      for (const seq of seqs) {
        const sp = seq.props || {};
        const dur = sp.durationInFrames ?? 0;
        const offset = sp.offset ?? 0;
        const offsetFrom = start + offset;
        const active = current >= offsetFrom && current < offsetFrom + dur;
        if (active) {
          const kids = [];
          const parentAudio = state.audioClock;
          state.audioClock = audioClock(parentAudio, {from:offsetFrom, duration:dur});
          state.frameStack.push(current - offsetFrom);
          state.timelineOffset += offsetFrom;
          try {
            flattenInto(sp.children, runtime, kids);
          } finally {
            state.audioClock = parentAudio;
            state.timelineOffset -= offsetFrom;
            state.frameStack.pop();
          }
          out.push(wrapAbsoluteFill(kids, sp.style, sp.className, runtime));
        }
        start = start + dur + offset;
      }
      return;
    }
    case 'Img':
      out.push(makeHost('img', props, runtime));
      return;
    case 'Video':
    case 'OffthreadVideo':
      out.push(makeHost('video', props, runtime));
      return;
    case 'Audio':
    case 'Html5Audio':
      out.push(makeHost('#audio', props, runtime));
      return;
    case 'Star':
      out.push(makeHost('#star', props, runtime));
      return;
    case 'Noise':
      out.push(makeHost('#noise', props, runtime));
      return;
    case 'Mesh3D':
      out.push(makeHost('#mesh3d', props, runtime));
      return;
    case 'Glow':
      out.push(makeHost('#glow', props, runtime));
      return;
    case 'TransitionSeries': {
      handleTransitionSeries(props, runtime, out);
      return;
    }
    case 'TransitionSeriesSequence':
    case 'TransitionSeriesTransition':
      runtime.warn(`<TransitionSeries.${kind === 'TransitionSeriesSequence' ? 'Sequence' : 'Transition'}> must be a direct child of <TransitionSeries>; ignored`);
      return;
    case 'Composition':
    case 'Folder':
    case 'Still':
      // Registry-only markers; nothing rendered in frame mode.
      return;
    default:
      runtime.warn(`Unknown remotion component marker '${kind}' ignored`);
  }
}

function handleTransitionSeries(props, runtime, out) {
  const { state } = runtime;
  const current = state.frameStack[state.frameStack.length - 1];
  const videoConfig = state.videoConfig || {};
  const fps = videoConfig.fps || 30;

  // Collect Sequence / Transition children in order (expanding fragments,
  // arrays, nulls and wrapper function components).
  const items = [];
  const collect = (c) => {
    if (c === null || c === undefined || typeof c === 'boolean') return;
    if (Array.isArray(c)) {
      c.forEach(collect);
      return;
    }
    if (typeof c === 'string' || typeof c === 'number') return;
    if (c && c.$$vnode) {
      if (c.type === runtime.FRAGMENT) {
        collect(c.props.children);
        return;
      }
      if (c.type && c.type.$$remotion === 'TransitionSeriesSequence') {
        items.push({ kind: 'seq', props: c.props || {} });
        return;
      }
      if (c.type && c.type.$$remotion === 'TransitionSeriesTransition') {
        items.push({ kind: 'trans', props: c.props || {} });
        return;
      }
      if (typeof c.type === 'function') {
        const prev = state.hookOwner;
        state.hookOwner = { name: c.type.name || 'TransitionSeriesChild' };
        let res;
        try {
          res = c.type(c.props);
        } finally {
          state.hookOwner = prev;
        }
        collect(res);
        return;
      }
      runtime.warn('TransitionSeries: unsupported child element ignored');
    }
  };
  collect(props.children);

  // Split into sequences and the transitions between them.
  const seqs = [];
  const transitions = []; // transitions[i] = transition between seqs[i] and seqs[i+1] (or null)
  let pendingTrans = null;
  for (const it of items) {
    if (it.kind === 'seq') {
      if (seqs.length > 0) {
        transitions.push(pendingTrans);
        pendingTrans = null;
      }
      seqs.push({ props: it.props, children: it.props.children });
    } else if (it.kind === 'trans') {
      pendingTrans = it.props;
    }
  }
  if (seqs.length === 0) return;

  const totalDuration = videoConfig.durationInFrames || Infinity;
  // Timeline recurrence (Remotion-style): sequences laid end-to-end, each
  // transition pulls the next sequence earlier by its duration.
  let cursor = 0;
  for (let i = 0; i < seqs.length; i++) {
    const sp = seqs[i].props;
    let dur = sp.durationInFrames;
    if (dur === undefined || dur === Infinity || !Number.isFinite(dur)) {
      dur = Math.max(0, (Number.isFinite(totalDuration) ? totalDuration : 150) - cursor);
    }
    const offset = sp.offset ?? 0;
    const start = cursor + offset;
    seqs[i].start = start;
    seqs[i].duration = dur;
    seqs[i].end = start + dur;
    cursor = start + dur;
    if (i < seqs.length - 1 && transitions[i]) {
      const tr = transitions[i];
      const timing = tr.timing || {};
      if (!timing || typeof timing.getProgress !== 'function' || typeof timing.getDurationInFrames !== 'function') {
        throw new Error('TransitionSeries.Transition requires a timing object with getDurationInFrames() and getProgress()');
      }
      const d = Math.max(0, Number(timing.getDurationInFrames({ fps })) || 0);
      tr.duration = d;
      tr.ovStart = cursor - d;
      cursor = cursor - d;
    }
  }

  const evaluateSeq = (seq, localFrame) => {
    const kids = [];
    const parentAudio = state.audioClock;
    state.audioClock = audioClock(parentAudio, {from:seq.start, duration:seq.duration});
    state.frameStack.push(localFrame);
    state.timelineOffset += seq.start;
    try {
      flattenInto(seq.children, runtime, kids);
    } finally {
      state.audioClock = parentAudio;
      state.timelineOffset -= seq.start;
      state.frameStack.pop();
    }
    return kids;
  };

  const clampNum = (v, lo, hi) => (v < lo ? lo : hi < v ? hi : v);

  // Check for an active transition overlap window.
  let activeTransIdx = -1;
  for (let i = 0; i < transitions.length; i++) {
    const tr = transitions[i];
    if (!tr || !(tr.duration > 0)) continue;
    if (current >= tr.ovStart && current < tr.ovStart + tr.duration) {
      activeTransIdx = i;
      break;
    }
  }

  if (activeTransIdx >= 0) {
    const tr = transitions[activeTransIdx];
    const outSeq = seqs[activeTransIdx];
    const inSeq = seqs[activeTransIdx + 1];
    const timing = tr.timing;
    const local = current - tr.ovStart;
    const t = clampNum(local / tr.duration, 0, 1);
    const timingDur = Number(timing.getDurationInFrames({ fps })) || tr.duration;
    let progress = Number(timing.getProgress({ frame: t * timingDur, fps }));
    if (!Number.isFinite(progress)) progress = t;
    progress = clampNum(progress, 0, 1);

    const outLocal = clampNum(current - outSeq.start, 0, Math.max(0, outSeq.duration - 1));
    const inLocal = clampNum(current - inSeq.start, 0, Math.max(0, inSeq.duration - 1));
    const kidsOut = evaluateSeq(outSeq, outLocal);
    const kidsIn = evaluateSeq(inSeq, inLocal);

    const presentation = tr.presentation || { kind: 'fade' };
    const kind = presentation.kind || 'fade';
    const direction = presentation.direction || 'from-left';
    if (presentation.approximatedWith) {
      runtime.warn(`TransitionSeries: presentation approximated (${presentation.approximatedWith})`);
    }
    const W = videoConfig.width || 640;
    const H = videoConfig.height || 360;

    switch (kind) {
      case 'fade': {
        // Source-over crossfade: outgoing drawn as-is, incoming drawn at alpha=progress.
        out.push(wrapAbsoluteFill(kidsOut, null, undefined, runtime));
        out.push(wrapAbsoluteFill(kidsIn, { opacity: progress }, undefined, runtime));
        return;
      }
      case 'slide': {
        let outX = 0;
        let outY = 0;
        let inX = 0;
        let inY = 0;
        switch (direction) {
          case 'from-left':
            outX = progress * W;
            inX = (progress - 1) * W;
            break;
          case 'from-right':
            outX = -progress * W;
            inX = (1 - progress) * W;
            break;
          case 'from-top':
            outY = progress * H;
            inY = (progress - 1) * H;
            break;
          case 'from-bottom':
            outY = -progress * H;
            inY = (1 - progress) * H;
            break;
          default:
            runtime.warn(`TransitionSeries slide: unknown direction '${direction}', defaulting to from-left`);
            outX = progress * W;
            inX = (progress - 1) * W;
        }
        const outStyle = outX || outY ? { transform: `translate(${outX}px, ${outY}px)` } : null;
        const inStyle = inX || inY ? { transform: `translate(${inX}px, ${inY}px)` } : null;
        out.push(wrapAbsoluteFill(kidsOut, outStyle, undefined, runtime));
        out.push(wrapAbsoluteFill(kidsIn, inStyle, undefined, runtime));
        return;
      }
      case 'wipe': {
        // Draw both scenes, then cover the unrevealed region with the outgoing
        // background colour (hard-edge directional wipe over solid backgrounds).
        out.push(wrapAbsoluteFill(kidsOut, null, undefined, runtime));
        out.push(wrapAbsoluteFill(kidsIn, null, undefined, runtime));
        out.push({
          host: true,
          tag: '#wipe-cover',
          props: { progress, direction, width: W, height: H },
          children: [],
        });
        return;
      }
      case 'none':
      default: {
        if (kind !== 'none') runtime.warn(`TransitionSeries: unknown presentation '${kind}', rendering without effect`);
        out.push(wrapAbsoluteFill(kidsOut, null, undefined, runtime));
        out.push(wrapAbsoluteFill(kidsIn, null, undefined, runtime));
      }
    }
    return;
  }

  // No transition active: render every sequence whose own window contains the frame.
  for (let i = 0; i < seqs.length; i++) {
    const seq = seqs[i];
    if (current >= seq.start && current < seq.end) {
      const local = clampNum(current - seq.start, 0, Math.max(0, seq.duration - 1));
      const kids = evaluateSeq(seq, local);
      out.push(wrapAbsoluteFill(kids, seq.props.style, seq.props.className, runtime));
    }
  }
}

// ---------------------------------------------------------------------------
// Composition discovery (registry mode)
// ---------------------------------------------------------------------------
export function discoverCompositions(runtime, CandidateRoot) {
  const { state } = runtime;
  state.registry = [];
  state.folderStack = [];
  state.registryMode = true;
  state.videoConfig = null;
  state.frameStack = [0];
  state.contextStacks.clear();

  const addComposition = (props) => {
    const id = props.id;
    if (typeof id !== 'string' || !id) {
      throw new Error('<Composition> requires a non-empty string `id` prop');
    }
    if (typeof props.component !== 'function' && !(props.component && typeof props.component === 'object')) {
      throw new Error(`<Composition id="${id}"> requires a \`component\` prop`);
    }
    const width = props.width ?? 1920;
    const height = props.height ?? 1080;
    const fps = props.fps ?? 30;
    const durationInFrames = props.durationInFrames ?? 150;
    for (const [k, v] of [['width', width], ['height', height], ['fps', fps], ['durationInFrames', durationInFrames]]) {
      if (typeof v !== 'number' || !Number.isFinite(v) || v <= 0) {
        throw new Error(`<Composition id="${id}"> has invalid ${k}: ${String(v)}`);
      }
    }
    state.registry.push({
      id,
      width,
      height,
      fps,
      durationInFrames,
      defaultProps: props.defaultProps || {},
      component: props.component,
      folder: state.folderStack.join('/'),
      folders: state.folderStack.slice(),
      schema: props.schema || null,
      calculateMetadata: typeof props.calculateMetadata === 'function' ? props.calculateMetadata : null,
      isStill: false,
    });
  };

  const addStill = (props) => {
    const id = props.id;
    if (typeof id !== 'string' || !id) {
      throw new Error('<Still> requires a non-empty string `id` prop');
    }
    if (typeof props.component !== 'function' && !(props.component && typeof props.component === 'object')) {
      throw new Error(`<Still id="${id}"> requires a \`component\` prop`);
    }
    const width = props.width ?? 1920;
    const height = props.height ?? 1080;
    const fps = props.fps ?? 30;
    for (const [k, v] of [['width', width], ['height', height], ['fps', fps]]) {
      if (typeof v !== 'number' || !Number.isFinite(v) || v <= 0) {
        throw new Error(`<Still id="${id}"> has invalid ${k}: ${String(v)}`);
      }
    }
    state.registry.push({
      id,
      width,
      height,
      fps,
      durationInFrames: 1,
      defaultProps: props.defaultProps || {},
      component: props.component,
      folder: state.folderStack.join('/'),
      folders: state.folderStack.slice(),
      schema: props.schema || null,
      calculateMetadata: typeof props.calculateMetadata === 'function' ? props.calculateMetadata : null,
      isStill: true,
    });
  };

  const walk = (node) => {
    if (node === null || node === undefined || typeof node === 'boolean') return;
    if (typeof node === 'string' || typeof node === 'number') return;
    if (Array.isArray(node)) {
      for (const c of node) walk(c);
      return;
    }
    if (typeof node !== 'object') return;
    if (node.$$vnode) {
      const { type, props } = node;
      if (type === runtime.FRAGMENT) {
        walk(props.children);
        return;
      }
      if (type && type.$$remotion === 'Composition') {
        addComposition(props);
        return;
      }
      if (type && type.$$remotion === 'Still') {
        addStill(props);
        return;
      }
      if (type && type.$$remotion === 'Folder') {
        const name = props.name;
        if (typeof name !== 'string' || !name) throw new Error('<Folder> requires a non-empty string `name` prop');
        state.folderStack.push(name);
        try {
          walk(props.children);
        } finally {
          state.folderStack.pop();
        }
        return;
      }
      if (type && type.$$contextProvider) {
        const ctxObj = type.$$contextObj;
        let stack = state.contextStacks.get(ctxObj);
        if (!stack) {
          stack = [];
          state.contextStacks.set(ctxObj, stack);
        }
        stack.push(props.value);
        try {
          walk(props.children);
        } finally {
          stack.pop();
        }
        return;
      }
      if (typeof type === 'function') {
        const prev = state.hookOwner;
        state.hookOwner = { name: type.displayName || type.name || 'Root' };
        let result;
        try {
          result = type(props);
        } finally {
          state.hookOwner = prev;
        }
        walk(result);
        return;
      }
      if (type && type.$$forwardRef) {
        const prev = state.hookOwner;
        state.hookOwner = { name: 'ForwardRef' };
        let result;
        try {
          result = type.render(props, null);
        } finally {
          state.hookOwner = prev;
        }
        walk(result);
        return;
      }
      // Intrinsic element or other component in Root: walk children.
      if (typeof type === 'string') {
        walk(props.children);
        return;
      }
      return;
    }
  };

  if (CandidateRoot) {
    const rootEl = typeof CandidateRoot === 'function' || CandidateRoot.$$forwardRef
      ? runtime.React.createElement(CandidateRoot, {})
      : CandidateRoot;
    walk(rootEl);
  }
  state.registryMode = false;

  // Duplicate id check
  const seen = new Set();
  for (const c of state.registry) {
    if (seen.has(c.id)) throw new Error(`Duplicate composition id "${c.id}"`);
    seen.add(c.id);
  }
  return state.registry.slice();
}

// ---------------------------------------------------------------------------
// Frame render: evaluate the composition tree into host nodes
// ---------------------------------------------------------------------------
function expandForFrame(runtime, comp, frame, inputProps) {
  const { state } = runtime;
  const mergedProps = comp.resolvedProps != null
    ? { ...comp.resolvedProps }
    : { ...(comp.defaultProps || {}), ...(inputProps || {}) };
  state.videoConfig = {
    id: comp.id,
    width: comp.width,
    height: comp.height,
    fps: comp.fps,
    durationInFrames: comp.durationInFrames,
    defaultProps: { ...(comp.defaultProps || {}) },
    props: mergedProps,
  };
  state.frameStack = [frame];
  state.clockEnd = () => comp.durationInFrames;
  state.audioClock = () => [{from:0, end:1, source:frame, rate:1}];
  state.timelineOffset = 0;
  state.freezeDepth = 0;
  state.markers = [];
  state.inputProps = mergedProps;
  state.delays.clear();
  state.contextStacks.clear();
  state.idCounter = 0;
  state.warnings = [];
  state.warningsSet.clear();
  state.hookOwner = null;

  const element = runtime.React.createElement(comp.component, mergedProps);
  const out = [];
  flattenInto(element, runtime, out);
  const nodes = out.filter((n) => !isWhitespaceText(n));
  return { nodes, markers: state.markers, warnings: state.warnings.slice() };
}

/**
 * Synchronous frame render (existing API). Throws immediately if any
 * delayRender() handle is still pending after tree expansion.
 */
export function renderCompositionTree(runtime, comp, frame, inputProps) {
  const out = expandForFrame(runtime, comp, frame, inputProps);
  runtime.assertDelaysCleared();
  return { ...out, barrierWaitMs: 0, attempts: 1 };
}

export const DEFAULT_DELAY_RENDER_TIMEOUT_MS = 1000;
export const DEFAULT_MAX_DELAY_RENDER_ATTEMPTS = 10;

export async function waitForDelays(runtime, timeoutMs = DEFAULT_DELAY_RENDER_TIMEOUT_MS) {
  const { state } = runtime;
  const start = Date.now();
  while (state.delays.size > 0) {
    if (Date.now() - start > timeoutMs) {
      const labels = [...state.delays.values()].join(', ');
      const err = new Error(`delayRender() timed out after ${timeoutMs}ms with unresolved handle(s): ${labels}`);
      err.code = 'ERR_DELAY_RENDER_TIMEOUT';
      throw err;
    }
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
}

/**
 * Asynchronous frame render with real delayRender()/continueRender() barrier.
 * Expands the tree; if delayRender handles are pending, awaits continueRender()
 * (or cancelRender() error) and then re-expands the tree (up to maxAttempts).
 * Components with no pending handles complete in a single synchronous pass.
 */
export async function renderCompositionTreeAsync(runtime, comp, frame, inputProps, opts = {}) {
  const { state } = runtime;
  const envTimeout = Number(process.env.RATTLE_DELAY_RENDER_TIMEOUT_MS);
  const timeoutMs = opts.delayRenderTimeoutMs ?? (Number.isFinite(envTimeout) && envTimeout > 0 ? envTimeout : DEFAULT_DELAY_RENDER_TIMEOUT_MS);
  const maxAttempts = opts.maxDelayRenderAttempts ?? DEFAULT_MAX_DELAY_RENDER_ATTEMPTS;
  let barrierWaitMs = 0;
  let attempts = 0;
  const warnings = new Set();
  for (attempts = 1; attempts <= maxAttempts; attempts++) {
    const out = expandForFrame(runtime, comp, frame, inputProps);
    for (const w of out.warnings) warnings.add(w);
    if (state.delays.size === 0) {
      return {
        nodes: out.nodes,
        markers: out.markers,
        warnings: [...warnings],
        barrierWaitMs: Math.round(barrierWaitMs),
        attempts,
      };
    }
    const t0 = Date.now();
    try {
      await waitForDelays(runtime, timeoutMs);
    } catch (e) {
      e.barrierWaitMs = Math.round(barrierWaitMs + (Date.now() - t0));
      throw e;
    }
    barrierWaitMs += Date.now() - t0;
  }
  const err = new Error(
    `delayRender() did not settle after ${maxAttempts} render attempts (a component keeps calling delayRender() on every render without an externally cached result)`,
  );
  err.code = 'ERR_DELAY_RENDER_TIMEOUT';
  err.barrierWaitMs = Math.round(barrierWaitMs);
  throw err;
}

export { isWhitespaceText, FRAGMENT };
