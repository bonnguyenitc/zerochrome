// Remotion pure-JS math for Tier A.
//
// The official `remotion` npm package (installed locally in tools/tsx_compiler/node_modules)
// ships its pure animation math as plain CommonJS files under `dist/cjs/`:
//   random.js, interpolate.js, easing.js, spring/index.js, interpolate-colors.js
// None of them touch the DOM / React, so we require them directly in Node and
// re-export them unchanged. This gives 100% exact Remotion behaviour for
// random(), interpolate(), Easing.*, spring() and measureSpring() without a browser.
//
// A small self-contained fallback (faithful ports of the same algorithms) is kept
// so the compiler still works if the `remotion` package is ever absent.

import { createRequire } from 'node:module';
import path from 'node:path';

const require = createRequire(import.meta.url);

// ---------------------------------------------------------------------------
// Fallback implementations (used only when `remotion` cannot be resolved).
// ---------------------------------------------------------------------------
function mulberry32(a) {
  let t = a + 0x6d2b79f5;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
}
function hashCode(str) {
  let hash = 0;
  for (let i = 0; i < str.length; i++) {
    hash = (hash << 5) - hash + str.charCodeAt(i);
    hash |= 0;
  }
  return hash;
}
function fallbackRandom(seed, dummy) {
  if (dummy !== undefined) throw new TypeError('random() takes only one argument');
  if (seed === null) return Math.random();
  if (typeof seed === 'string') return mulberry32(hashCode(seed));
  if (typeof seed === 'number') return mulberry32(seed * 10000000000);
  throw new Error('random() argument must be a number or a string');
}

function cubicBezierPoint(t, p1x, p1y, p2x, p2y) {
  const u = 1 - t;
  const x = 3 * u * u * t * p1x + 3 * u * t * t * p2x + t * t * t;
  const y = 3 * u * u * t * p1y + 3 * u * t * t * p2y + t * t * t;
  return [x, y];
}
function makeBezier(p1x, p1y, p2x, p2y) {
  return (t) => {
    if (t <= 0) return 0;
    if (t >= 1) return 1;
    // solve x(s) = t with binary search, then evaluate y(s)
    let lo = 0;
    let hi = 1;
    for (let i = 0; i < 40; i++) {
      const mid = (lo + hi) / 2;
      const [x] = cubicBezierPoint(mid, p1x, p1y, p2x, p2y);
      if (x < t) lo = mid;
      else hi = mid;
    }
    return cubicBezierPoint((lo + hi) / 2, p1x, p1y, p2x, p2y)[1];
  };
}
const fallbackEasing = {
  step0: (n) => (n > 0 ? 1 : 0),
  step1: (n) => (n >= 1 ? 1 : 0),
  linear: (t) => t,
  ease: makeBezier(0.42, 0, 1, 1),
  quad: (t) => t * t,
  cubic: (t) => t * t * t,
  poly: (n) => (t) => Math.pow(t, n),
  sin: (t) => 1 - Math.cos((t * Math.PI) / 2),
  circle: (t) => 1 - Math.sqrt(1 - t * t),
  exp: (t) => Math.pow(2, 10 * (t - 1)),
  in: (easing) => easing,
  out: (easing) => (t) => 1 - easing(1 - t),
  inOut: (easing) => (t) => (t < 0.5 ? easing(t * 2) / 2 : 1 - easing((1 - t) * 2) / 2),
  bezier: makeBezier,
  back: (s = 1.70158) => (t) => t * t * ((s + 1) * t - s),
  elastic: (bounciness = 1) => (t) => {
    if (t === 0 || t === 1) return t;
    const p = 1 / (1 - bounciness);
    return Math.pow(2, -10 * t) * Math.sin((t - bounciness / 4) * (2 * Math.PI) * p) + 1;
  },
  bounce: (t) => {
    if (t < 1 / 2.75) return 7.5625 * t * t;
    if (t < 2 / 2.75) {
      const u = t - 1.5 / 2.75;
      return 7.5625 * u * u + 0.75;
    }
    if (t < 2.5 / 2.75) {
      const u = t - 2.25 / 2.75;
      return 7.5625 * u * u + 0.9375;
    }
    const u = t - 2.625 / 2.75;
    return 7.5625 * u * u + 0.984375;
  },
};

function fallbackInterpolate(input, inputRange, outputRange, options) {
  const easing = (options && options.easing) || ((t) => t);
  if (inputRange.length !== outputRange.length) {
    throw new Error('inputRange and outputRange must have the same length');
  }
  if (inputRange.length < 2) throw new Error('inputRange must have at least 2 elements');
  let i = 0;
  while (i < inputRange.length - 2 && input > inputRange[i + 1]) i++;
  const inMin = inputRange[i];
  const inMax = inputRange[i + 1];
  const outMin = outputRange[i];
  const outMax = outputRange[i + 1];
  let progress = inMax === inMin ? (input >= inMax ? 1 : 0) : (input - inMin) / (inMax - inMin);
  progress = Math.min(1, Math.max(0, progress));
  if (options && options.extrapolateLeft === 'identity' && input < inputRange[0]) return input;
  if (options && options.extrapolateRight === 'identity' && input > inputRange[inputRange.length - 1]) return input;
  if (options && options.extrapolateLeft === 'clamp' && input < inputRange[0]) progress = 0;
  if (options && options.extrapolateRight === 'clamp' && input > inputRange[inputRange.length - 1]) progress = 1;
  if (options && options.extrapolateLeft === 'wrap') progress = ((progress % 1) + 1) % 1;
  if (options && options.extrapolateRight === 'wrap') progress = ((progress % 1) + 1) % 1;
  const eased = easing(progress);
  return outMin + eased * (outMax - outMin);
}

// ---------------------------------------------------------------------------
// Official Remotion modules (preferred).
// ---------------------------------------------------------------------------
let official = null;
try {
  const entry = require.resolve('remotion');
  const cjsDir = path.dirname(entry);
  const tryReq = (rel) => {
    try {
      return require(path.join(cjsDir, rel));
    } catch {
      return null;
    }
  };
  const rand = tryReq('random.js');
  const interp = tryReq('interpolate.js');
  const easing = tryReq('easing.js');
  const spr = tryReq('spring/index.js');
  const interpColors = tryReq('interpolate-colors.js');
  if (rand && interp && easing && spr) {
    official = {
      random: rand.random,
      playback: tryReq('playback-rate.js'),
      interpolate: interp.interpolate,
      interpolateColors: interpColors ? interpColors.interpolateColors : null,
      Easing: easing.Easing,
      spring: spr.spring,
      measureSpring: spr.measureSpring,
      version: (() => {
        try {
          return require(path.join(cjsDir, '..', '..', 'package.json')).version;
        } catch {
          return 'unknown';
        }
      })(),
    };
  }
} catch {
  official = null;
}

export const remotionVersion = official?.version;

// Keep time in fractional source frames until the decoder selects a sample.
// The pinned pure-JS implementation also integrates rate callbacks over time.
export function playbackState(frame, rate = 1, duration = null, behavior = 'repeat') {
  if (typeof rate !== 'function' && (!Number.isFinite(rate) || rate <= 0)) {
    throw new Error('playbackRate must be a positive finite number or a function');
  }
  if (behavior !== 'repeat' && behavior !== 'extend') throw new Error('Invalid loopBehavior');
  if (official?.playback) {
    return official.playback.getPlaybackState({
      frame, playbackRate: rate, startsAt: 0, loopDuration: duration, behavior,
    });
  }
  if (typeof rate === 'function') throw new Error('Rate callbacks require the Remotion package');
  const position = frame * rate;
  const sourceFrame = duration == null ? position : position % duration;
  return {position, sourceFrame, callbackFrame: behavior === 'extend' ? frame : sourceFrame / rate};
}

export function playbackDuration(rate, distance, maxFrames) {
  if (typeof rate === 'number') return distance / rate;
  if (!official?.playback) throw new Error('Rate callbacks require the Remotion package');
  return official.playback.getPlaybackDuration(rate, distance, maxFrames);
}

export function playbackSegments(parent, playbackRate, loopDuration, behavior) {
  if (official?.playback) {
    return official.playback.getPlaybackSegments({
      parent, playbackRate, startsAt: 0, loopDuration, behavior, clock: 'sequence',
    });
  }
  if (typeof playbackRate !== 'number' || loopDuration != null) {
    throw new Error('Looped audio and rate callbacks require the Remotion package');
  }
  return [{...parent, rate:parent.rate*playbackRate, sourceFrame:parent.source*playbackRate, iteration:0}];
}
export const mathSource = official ? `remotion@${official.version} (official dist/cjs pure JS modules)` : 'internal fallback port';

export const random = official ? official.random : fallbackRandom;
export const interpolate = official ? official.interpolate : fallbackInterpolate;
export const Easing = official ? official.Easing : fallbackEasing;
export const spring = official ? official.spring : function springFallback(opts) {
  // Exact closed-form damped harmonic oscillator matching Remotion's springCalculation.
  const { frame, fps = 30, config = {}, from = 0, to = 1, durationInFrames, delay = 0, reverse = false } = opts || {};
  const c = config.damping ?? 10;
  const m = config.mass ?? 1;
  const k = config.stiffness ?? 100;
  let f = frame;
  if (reverse) f = (durationInFrames ?? 60) - f;
  f -= delay;
  if (f <= 0) return from;
  const omega0 = Math.sqrt(k / m);
  const zeta = c / (2 * Math.sqrt(k * m));
  const evalAt = (t) => {
    let val;
    if (zeta < 1) {
      const omega1 = omega0 * Math.sqrt(1 - zeta * zeta);
      val = 1 - Math.exp(-zeta * omega0 * t) * (Math.cos(omega1 * t) + ((zeta * omega0) / omega1) * Math.sin(omega1 * t));
    } else {
      // Remotion clamps overdamped configs (e.g. damping: 200) to critical damping (zeta = 1).
      val = 1 - Math.exp(-omega0 * t) * (1 + omega0 * t);
    }
    if (config.overshootClamping && val > 1) val = 1;
    return val;
  };
  let t = f / fps;
  if (durationInFrames && durationInFrames > 0) {
    let settled = 0;
    for (let i = 1; i < 6000; i++) {
      if (Math.abs(evalAt(i / fps) - 1) < 0.005) {
        settled = i;
        break;
      }
    }
    if (settled > 0) t = ((f * settled) / durationInFrames) / fps;
  }
  return from + evalAt(t) * (to - from);
};
export const measureSpring = official ? official.measureSpring : function measureSpringFallback(opts = {}) {
  const fps = opts.fps ?? 30;
  const config = opts.config ?? {};
  const threshold = opts.threshold ?? 0.005;
  let f = 0;
  while (f < 6000) {
    const v = spring({ frame: f, fps, config });
    if (Math.abs(v - 1) < threshold) return f;
    f++;
  }
  return f;
};

// Simple string/array colour interpolation helper (used by interpolateColors shim).
export function interpolateColorsHelper(input, inputRange, colors, options) {
  if (official && official.interpolateColors) {
    try {
      return official.interpolateColors(input, inputRange, colors, options);
    } catch {
      /* fall through */
    }
  }
  const t = interpolate(input, inputRange, [0, 1], options);
  const parse = (c) => {
    const m = String(c).match(/^rgb?\(([^)]+)\)$/);
    if (m) {
      const p = m[1].split(',').map((x) => parseFloat(x));
      return p;
    }
    const h = String(c).replace('#', '');
    const full = h.length === 3 ? h.split('').map((x) => x + x).join('') : h;
    return [parseInt(full.slice(0, 2), 16), parseInt(full.slice(2, 4), 16), parseInt(full.slice(4, 6), 16)];
  };
  const a = parse(colors[0]);
  const b = parse(colors[colors.length - 1]);
  const r = Math.round(a[0] + (b[0] - a[0]) * t);
  const g = Math.round(a[1] + (b[1] - a[1]) * t);
  const bl = Math.round(a[2] + (b[2] - a[2]) * t);
  return `rgb(${r}, ${g}, ${bl})`;
}
