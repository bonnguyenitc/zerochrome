// @remotion-rattle/player -- timeline evaluation helpers shared with the WASM
// scene-IR compositor. Pure JS so it runs in browser and Node.
//
// Component-mode compositions can use Remotion-style hooks:
//   function MyComp(props) {
//     const frame = useCurrentFrame();
//     const { fps, width, height } = useVideoConfig();
//     return { ops: [ { kind: 'rect', x: interpolate(frame, [0, 30], [0, 100]), ... } ] };
//   }
//
// Timeline primitives (imperative, return shifted op arrays):
//   Sequence({ from, durationInFrames, children })  negative `from` supported
//   Series(sequences)                               sequential children
//   Loop({ durationInFrames, times, children })     repeat local frames
//   Freeze({ frame, active, children })             freeze at a frame
//   TransitionSeries(sequences, { width, height })  fade / slide / wipe overlaps
//
// Declarative scene descriptors (`<rattle-player>.scene = {...}`) are expanded
// by evaluateSceneDescriptor().

// ---------------------------------------------------------------------------
// Easing ids matching csrc/core_engine.c ease_q16()
// ---------------------------------------------------------------------------
export const EASE_IDS = {
  linear: 0,
  inQuad: 1,
  outQuad: 2,
  outCubic: 3,
  smoothstep: 4,
  inOutCubic: 5,
  inCubic: 6,
  sineInOut: 7,
  step: 8,
};

export const BLEND_IDS = {
  normal: 0,
  multiply: 1,
  screen: 2,
  add: 3,
  plus: 3,
  difference: 4,
};

// JavaScript mirror of the C integer ease_q16 (used for Freeze baking).
export function easeProgressFrames(easeName, t) {
  const x = Math.min(1, Math.max(0, t));
  switch (easeName) {
    case 'inQuad':
      return x * x;
    case 'outQuad':
      return 1 - (1 - x) * (1 - x);
    case 'outCubic':
      return 1 - (1 - x) ** 3;
    case 'smoothstep':
      return x * x * (3 - 2 * x);
    case 'inOutCubic':
      return x < 0.5 ? 4 * x * x * x : 1 - (-2 * x + 2) ** 3 / 2;
    case 'inCubic':
      return x * x * x;
    case 'sineInOut':
      return (1 - Math.cos(Math.PI * x)) / 2;
    case 'step':
      return x >= 0.5 ? 1 : 0;
    default:
      return x;
  }
}

// ---------------------------------------------------------------------------
// Frame context (Remotion-compatible hooks)
// ---------------------------------------------------------------------------
let _currentCtx = { frame: 0, fps: 30, width: 1920, height: 1080, durationInFrames: 1, compositionId: undefined };

export function useCurrentFrame() {
  return _currentCtx.frame;
}

export function useVideoConfig() {
  const c = _currentCtx;
  return {
    fps: c.fps,
    width: c.width,
    height: c.height,
    durationInFrames: c.durationInFrames,
    id: c.compositionId,
  };
}

export function getFrameContext() {
  return _currentCtx;
}

export function withFrameContext(patch, fn) {
  const prev = _currentCtx;
  _currentCtx = { ...prev, ...patch };
  try {
    return fn();
  } finally {
    _currentCtx = prev;
  }
}

function normalizeOps(result) {
  if (!result) return [];
  if (Array.isArray(result)) return result;
  if (Array.isArray(result.ops)) return result.ops;
  return [];
}

// Shift ops produced inside a window [from, from+durationInFrames) to global
// frames, clipping their animation length to the window.
export function shiftOpsToWindow(ops, from, durationInFrames) {
  const out = [];
  for (const raw of ops) {
    if (!raw) continue;
    const op = { ...raw };
    const relFrom = op.from ?? 0;
    const absFrom = relFrom + from;
    const remaining = from + durationInFrames - absFrom;
    if (remaining <= 0) continue;
    const dur = op.dur ?? Infinity;
    op.from = absFrom;
    op.dur = Math.min(dur, remaining);
    op._visFrom = from;
    op._visDur = durationInFrames;
    out.push(op);
  }
  return out;
}

// ---------------------------------------------------------------------------
// Timeline primitives
// ---------------------------------------------------------------------------

// Evaluate children with local frame = globalFrame - from, active iff
// from <= globalFrame < from + durationInFrames. `from` may be negative.
export function Sequence({ from = 0, durationInFrames, children }) {
  const frame = _currentCtx.frame;
  const dur = durationInFrames ?? Infinity;
  if (!(frame >= from && frame < from + dur)) return [];
  const local = frame - from;
  const res = withFrameContext({ frame: local }, () =>
    typeof children === 'function' ? children({ frame: local }) : children
  );
  return shiftOpsToWindow(normalizeOps(res), from, Number.isFinite(dur) ? dur : 1e9);
}

export function SeriesSequence(durationInFrames, children) {
  return { durationInFrames, children };
}

// Series([ { durationInFrames, children }, ... ]) or Series([ [dur, fn], ... ])
export function Series(sequences) {
  const items = sequences.map((item) =>
    Array.isArray(item)
      ? { durationInFrames: item[0], children: item[1] }
      : item
  );
  let offset = 0;
  for (const item of items) {
    const dur = item.durationInFrames;
    if (durationInFramesCovered(offset, dur)) {
      return Sequence({ from: offset, durationInFrames: dur, children: item.children });
    }
    offset += dur;
  }
  return [];
}
function durationInFramesCovered(offset, dur) {
  const frame = _currentCtx.frame;
  return frame >= offset && frame < offset + dur;
}

// Loop: repeat children over local frames. `times` defaults to Infinity.
export function Loop({ durationInFrames, times = Infinity, children }) {
  const frame = _currentCtx.frame;
  const dur = durationInFrames;
  if (!(dur > 0) || frame < 0) return [];
  const iter = Math.floor(frame / dur);
  if (iter >= times) return [];
  const local = frame - iter * dur;
  const res = withFrameContext({ frame: local }, () =>
    typeof children === 'function' ? children({ frame: local }) : children
  );
  return shiftOpsToWindow(normalizeOps(res), iter * dur, dur);
}

// Bake an op's animation start/end values at a specific absolute frame.
function bakeOpAtFrame(raw, absFrame) {
  const op = { ...raw };
  const from = op.from ?? 0;
  const dur = op.dur ?? Infinity;
  const easeName = typeof op.ease === 'string' ? op.ease : 'linear';
  let t = 0;
  if (dur > 0 && Number.isFinite(dur)) t = Math.min(1, Math.max(0, (absFrame - from) / dur));
  const te = easeProgressFrames(easeName, t);
  const lerpField = (v) => {
    if (Array.isArray(v) && v.length === 2 && typeof v[0] === 'number') {
      return v[0] + (v[1] - v[0]) * te;
    }
    return v;
  };
  switch (op.kind) {
    case 'rect':
      op.x = lerpField(op.x);
      op.y = lerpField(op.y);
      if (Array.isArray(op.w)) op.w = lerpField(op.w);
      if (Array.isArray(op.h)) op.h = lerpField(op.h);
      op.x0 = op.x; op.y0 = op.y; op.x1 = op.x; op.y1 = op.y;
      break;
    case 'circle':
      op.cx = lerpField(op.cx ?? op.x);
      op.cy = lerpField(op.cy ?? op.y);
      op.r = lerpField(op.r);
      op.cx0 = op.cx; op.cy0 = op.cy; op.cx1 = op.cx; op.cy1 = op.cy;
      op.r0 = op.r; op.r1 = op.r;
      break;
    case 'star':
      op.cx = lerpField(op.cx);
      op.cy = lerpField(op.cy);
      op.outerR = lerpField(op.outerR ?? op.r);
      op.rot = lerpField(op.rot ?? 0);
      break;
    case 'line':
      op.x0 = lerpField(op.x0); op.y0 = lerpField(op.y0);
      op.x1 = lerpField(op.x1); op.y1 = lerpField(op.y1);
      break;
    default:
      break;
  }
  op.from = 0;
  op.dur = Infinity;
  return op;
}

// Freeze: when active, evaluate children at a fixed frame (even while parent
// frame advances). Equivalent to Remotion's <Freeze frame active>.
export function Freeze({ frame: freezeFrame = 0, active = true, children }) {
  const frame = _currentCtx.frame;
  if (!active) return [];
  const res = withFrameContext({ frame: freezeFrame }, () =>
    typeof children === 'function' ? children({ frame: freezeFrame }) : children
  );
  // Bake animated declarative ops at the freeze frame so they stay static.
  const ops = normalizeOps(res).map((op) => bakeOpAtFrame(op, freezeFrame));
  // Keep visibility tied to the actual composition frame (always active).
  return ops.map((op) => ({ ...op, from: 0, dur: Infinity }));
}

// ---------------------------------------------------------------------------
// TransitionSeries
// ---------------------------------------------------------------------------
// sequences: [{ durationInFrames, children, transition?: { type: 'fade'|'slide'|'wipe', durationInFrames, direction?: 'left'|'right' } }]
// The transition belongs to the incoming sequence (overlaps it with the
// previous one). Total duration = sum(durations) - sum(overlaps).
export function transitionSeriesDuration(sequences) {
  let total = 0;
  for (let i = 0; i < sequences.length; i++) {
    total += sequences[i].durationInFrames;
    if (i > 0) {
      const tr = sequences[i].transition;
      if (tr) total -= tr.durationInFrames;
    }
  }
  return total;
}

export function transitionSeriesStartOffsets(sequences) {
  const starts = [];
  let offset = 0;
  let totalOverlap = 0;
  for (let i = 0; i < sequences.length; i++) {
    if (i > 0 && sequences[i].transition) {
      totalOverlap += sequences[i].transition.durationInFrames;
    }
    starts.push(offset - totalOverlap);
    offset += sequences[i].durationInFrames;
  }
  return starts;
}

function scaleOpAlpha(op, k) {
  const out = { ...op };
  const color = out.color ?? out.colors;
  if (color) {
    if (Array.isArray(color)) {
      const c = color.slice();
      c[3] = Math.round((c[3] ?? 255) * k);
      out.color = c;
    }
  }
  if (out.alpha !== undefined) out.alpha = Math.round((out.alpha ?? 255) * k);
  if (out.kind === 'bg') {
    const a = Math.round((out.a ?? 255) * k);
    out.a = a;
  }
  if (out.kind === 'bg_gradient') {
    out.a = Math.round((out.a ?? 255) * k);
  }
  return out;
}

function translateOp(op, dx, dy) {
  const out = { ...op };
  const shift = (v) => (typeof v === 'number' ? v + dx : Array.isArray(v) ? [v[0] + dx, v[1] + dx] : v);
  const shiftY = (v) => (typeof v === 'number' ? v + dy : Array.isArray(v) ? [v[0] + dy, v[1] + dy] : v);
  switch (out.kind) {
    case 'rect':
      out.x = shift(out.x);
      out.y = shiftY(out.y);
      break;
    case 'circle':
      out.cx = shift(out.cx ?? out.x);
      out.cy = shiftY(out.cy ?? out.y);
      break;
    case 'star':
      out.cx = shift(out.cx);
      out.cy = shiftY(out.cy);
      break;
    case 'line':
      out.x0 = shift(out.x0); out.x1 = shift(out.x1);
      out.y0 = shiftY(out.y0); out.y1 = shiftY(out.y1);
      break;
    case 'image':
      out.x = shift(out.x);
      out.y = shiftY(out.y);
      break;
    default:
      break;
  }
  return out;
}

// Axis-aligned clip approximation for the 'wipe' presentation: rects and
// images are clipped exactly; other shapes are kept when their center lies
// inside the revealed region.
function clipOpsToRect(ops, clip) {
  const out = [];
  for (const op of ops) {
    if (op.kind === 'rect') {
      const x = typeof op.x === 'number' ? op.x : (op.x?.[0] ?? 0);
      const w = typeof op.w === 'number' ? op.w : (op.w?.[0] ?? 0);
      const x0 = Math.max(x, clip.x);
      const x1 = Math.min(x + w, clip.x + clip.w);
      if (x1 <= x0) continue;
      out.push({ ...op, x: x0, w: x1 - x0 });
      continue;
    }
    if (op.kind === 'image') {
      const x = op.x ?? 0;
      const w = op.w ?? 0;
      const x0 = Math.max(x, clip.x);
      const x1 = Math.min(x + w, clip.x + clip.w);
      if (x1 <= x0) continue;
      out.push({ ...op, x: x0, w: x1 - x0 });
      continue;
    }
    if (op.kind === 'circle' || op.kind === 'star' || op.kind === 'line') {
      const cx = op.kind === 'line' ? (op.x0 + op.x1) / 2 : (op.cx ?? op.x ?? 0);
      if (cx >= clip.x && cx <= clip.x + clip.w) out.push(op);
      continue;
    }
    out.push(op);
  }
  return out;
}

export function TransitionSeries(sequences, { width = 1920, height = 1080 } = {}) {
  const frame = _currentCtx.frame;
  const starts = transitionSeriesStartOffsets(sequences);
  const out = [];
  for (let i = 0; i < sequences.length; i++) {
    const seq = sequences[i];
    const start = starts[i];
    const dur = seq.durationInFrames;
    const local = frame - start;
    if (!(local >= 0 && local < dur)) continue;
    let ops = withFrameContext({ frame: local }, () =>
      typeof seq.children === 'function' ? seq.children({ frame: local }) : seq.children
    );
    ops = normalizeOps(ops);
    // Incoming transition (this seq overlaps the previous one).
    const trIn = i > 0 ? seq.transition : null;
    if (trIn) {
      const T = trIn.durationInFrames;
      const p = Math.min(1, Math.max(0, local / T));
      if (trIn.type === 'fade') {
        ops = ops.map((op) => scaleOpAlpha(op, p));
      } else if (trIn.type === 'slide') {
        const dir = trIn.direction === 'right' ? -1 : 1;
        const dx = (1 - p) * width * dir;
        ops = ops.map((op) => translateOp(op, dx, 0));
      } else if (trIn.type === 'wipe') {
        ops = clipOpsToRect(ops, { x: 0, y: 0, w: width * p, h: height });
        // wipe edge highlight
        if (p > 0 && p < 1) {
          ops = ops.concat([{ kind: 'rect', x: width * p - 3, y: 0, w: 6, h: height, color: [255, 255, 255, 230] }]);
        }
      }
    }
    // Outgoing transition (this seq fades/slides out during the next seq's
    // incoming transition window at the tail of this sequence).
    const next = i + 1 < sequences.length ? sequences[i + 1] : null;
    const trOut = next ? next.transition : null;
    if (trOut) {
      const T = trOut.durationInFrames;
      const outStart = dur - T;
      if (local >= outStart) {
        const p = Math.min(1, Math.max(0, (local - outStart) / T));
        if (trOut.type === 'fade') {
          ops = ops.map((op) => scaleOpAlpha(op, 1 - p));
        } else if (trOut.type === 'slide') {
          const dir = trOut.direction === 'right' ? -1 : 1;
          const dx = -p * width * dir;
          ops = ops.map((op) => translateOp(op, dx, 0));
        }
        // wipe: outgoing stays full underneath (incoming clipped on top)
      }
    }
    out.push(...shiftOpsToWindow(ops, start, dur));
  }
  return out;
}

// ---------------------------------------------------------------------------
// Declarative scene descriptor evaluator
// ---------------------------------------------------------------------------
// scene = {
//   width, height, fps, durationInFrames,
//   ops: [
//     { kind: 'bg_gradient', r0,g0,b0, r1,g1,b1, dir, from?, dur?, ease? },
//     { kind: 'rect', x, y, w, h, color: '#rrggbb' | [r,g,b,a] | '@accentColor',
//       from?, dur?, ease?, alpha?, blend? },   // x/y may be [start, end]
//     { kind: 'circle', cx, cy, r, color, ... }, // cx/cy/r may be [start, end]
//     { kind: 'star', cx, cy, outerR, innerR, points, rot, color, ... },
//     { kind: 'line', x0,y0,x1,y1, width, color, ... },
//   ]
// }
export function parseColor(c, props) {
  if (Array.isArray(c)) {
    return [c[0] | 0, c[1] | 0, c[2] | 0, c[3] ?? 255];
  }
  if (typeof c === 'string') {
    let s = c.trim();
    if (s.startsWith('@')) {
      const key = s.slice(1);
      const val = props?.[key];
      if (typeof val === 'string') s = val.trim();
      else if (Array.isArray(val)) return [val[0] | 0, val[1] | 0, val[2] | 0, val[3] ?? 255];
      else s = '#ff0000';
    }
    if (s.startsWith('#')) {
      const hex = s.slice(1);
      if (hex.length === 3) {
        return [
          parseInt(hex[0] + hex[0], 16),
          parseInt(hex[1] + hex[1], 16),
          parseInt(hex[2] + hex[2], 16),
          255,
        ];
      }
      if (hex.length === 6 || hex.length === 8) {
        return [
          parseInt(hex.slice(0, 2), 16),
          parseInt(hex.slice(2, 4), 16),
          parseInt(hex.slice(4, 6), 16),
          hex.length === 8 ? parseInt(hex.slice(6, 8), 16) : 255,
        ];
      }
    }
    const m = s.match(/rgba?\(([^)]+)\)/);
    if (m) {
      const parts = m[1].split(',').map((x) => parseFloat(x));
      return [parts[0] | 0, parts[1] | 0, parts[2] | 0, parts[3] !== undefined ? Math.round(parts[3] * 255) : 255];
    }
  }
  return [255, 255, 255, 255];
}

export function evaluateSceneDescriptor(scene, frame, props = {}) {
  const out = [];
  for (const raw of scene.ops ?? []) {
    if (!raw) continue;
    const op = { ...raw };
    // resolve colors
    if (op.color !== undefined) op.color = parseColor(op.color, props);
    if (op.kind === 'bg' && op.color === undefined) {
      op.color = [op.r ?? 0, op.g ?? 0, op.b ?? 0, op.a ?? 255];
    }
    if (op.kind === 'bg_gradient') {
      if (typeof op.bg === 'string' || Array.isArray(op.fromColor) || typeof op.fromColor === 'string') {
        // fallthrough handled below if colors given as fromColor/toColor
      }
      if (op.color0 !== undefined) op.fromColor = op.color0;
      if (op.color1 !== undefined) op.toColor = op.color1;
      if (op.fromColor !== undefined) {
        const c0 = parseColor(op.fromColor, props);
        op.r0 = c0[0]; op.g0 = c0[1]; op.b0 = c0[2];
      }
      if (op.toColor !== undefined) {
        const c1 = parseColor(op.toColor, props);
        op.r1 = c1[0]; op.g1 = c1[1]; op.b1 = c1[2];
      }
    }
    out.push(op);
  }
  return out;
}
