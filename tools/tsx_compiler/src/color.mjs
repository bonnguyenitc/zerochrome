// CSS colour parsing for the Tier A compiler.
// Output representation: [r, g, b, a] with each channel an integer in 0..255.

export const NAMED_COLORS = {
  transparent: [0, 0, 0, 0],
  black: [0, 0, 0, 255],
  white: [255, 255, 255, 255],
  red: [255, 0, 0, 255],
  green: [0, 128, 0, 255],
  lime: [0, 255, 0, 255],
  blue: [0, 0, 255, 255],
  yellow: [255, 255, 0, 255],
  cyan: [0, 255, 255, 255],
  aqua: [0, 255, 255, 255],
  magenta: [255, 0, 255, 255],
  fuchsia: [255, 0, 255, 255],
  orange: [255, 165, 0, 255],
  purple: [128, 0, 128, 255],
  pink: [255, 192, 203, 255],
  gray: [128, 128, 128, 255],
  grey: [128, 128, 128, 255],
  silver: [192, 192, 192, 255],
  maroon: [128, 0, 0, 255],
  olive: [128, 128, 0, 255],
  navy: [0, 0, 128, 255],
  teal: [0, 128, 128, 255],
  indigo: [75, 0, 130, 255],
  violet: [238, 130, 238, 255],
  gold: [255, 215, 0, 255],
  coral: [255, 127, 80, 255],
  salmon: [250, 128, 114, 255],
  tomato: [255, 99, 71, 255],
  skyblue: [135, 206, 235, 255],
  steelblue: [70, 130, 180, 255],
  slategray: [112, 128, 144, 255],
  slategrey: [112, 128, 144, 255],
  whitesmoke: [245, 245, 245, 255],
  currentcolor: [0, 0, 0, 255],
  rebeccapurple: [102, 51, 153, 255],
};

function clampByte(v) {
  if (!Number.isFinite(v)) return 0;
  const r = Math.round(v);
  if (r < 0) return 0;
  if (255 < r) return 255;
  return r;
}

function parseAlphaToken(tok) {
  if (tok === undefined) return 255;
  const s = String(tok).trim();
  if (s.endsWith('%')) return clampByte((parseFloat(s) / 100) * 255);
  return clampByte(parseFloat(s) * 255);
}

function hslToRgb(h, s, l) {
  h = ((h % 360) + 360) % 360;
  s = Math.max(0, Math.min(1, s));
  l = Math.max(0, Math.min(1, l));
  const c = (1 - Math.abs(2 * l - 1)) * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = l - c / 2;
  let r = 0;
  let g = 0;
  let b = 0;
  if (h < 60) [r, g, b] = [c, x, 0];
  else if (h < 120) [r, g, b] = [x, c, 0];
  else if (h < 180) [r, g, b] = [0, c, x];
  else if (h < 240) [r, g, b] = [0, x, c];
  else if (h < 300) [r, g, b] = [x, 0, c];
  else [r, g, b] = [c, 0, x];
  return [clampByte((r + m) * 255), clampByte((g + m) * 255), clampByte((b + m) * 255)];
}

/**
 * Parse a CSS colour string into [r, g, b, a] (0..255) or return null.
 */
export function parseColor(input) {
  if (input == null) return null;
  if (Array.isArray(input) && input.length >= 3) {
    return [clampByte(input[0]), clampByte(input[1]), clampByte(input[2]), clampByte(input[3] ?? 255)];
  }
  if (typeof input === 'object' && input.r !== undefined) {
    return [clampByte(input.r), clampByte(input.g), clampByte(input.b), clampByte((input.a ?? 1) * 255)];
  }
  const raw = String(input).trim().toLowerCase();
  if (!raw) return null;
  if (Object.prototype.hasOwnProperty.call(NAMED_COLORS, raw)) return NAMED_COLORS[raw].slice();

  if (raw.startsWith('#')) {
    const h = raw.slice(1);
    if (!/^[0-9a-f]+$/.test(h)) return null;
    if (h.length === 3 || h.length === 4) {
      const r = parseInt(h[0] + h[0], 16);
      const g = parseInt(h[1] + h[1], 16);
      const b = parseInt(h[2] + h[2], 16);
      const a = h.length === 4 ? parseInt(h[3] + h[3], 16) : 255;
      return [r, g, b, a];
    }
    if (h.length === 6 || h.length === 8) {
      const r = parseInt(h.slice(0, 2), 16);
      const g = parseInt(h.slice(2, 4), 16);
      const b = parseInt(h.slice(4, 6), 16);
      const a = h.length === 8 ? parseInt(h.slice(6, 8), 16) : 255;
      return [r, g, b, a];
    }
    return null;
  }

  const fnMatch = raw.match(/^(rgba?|hsla?)\(([^)]+)\)$/);
  if (fnMatch) {
    const fn = fnMatch[1];
    // Support both comma and space syntax (slash for alpha).
    const body = fnMatch[2].trim();
    const slashSplit = body.split('/');
    const parts = slashSplit[0].includes(',')
      ? slashSplit[0].split(',').map((s) => s.trim())
      : slashSplit[0].trim().split(/\s+/);
    const alphaTok = slashSplit[1] !== undefined ? slashSplit[1].trim() : parts[3];
    if (fn.startsWith('rgb')) {
      const chan = (tok) => (tok.endsWith('%') ? clampByte((parseFloat(tok) / 100) * 255) : clampByte(parseFloat(tok)));
      if (parts.length < 3) return null;
      return [chan(parts[0]), chan(parts[1]), chan(parts[2]), parseAlphaToken(alphaTok)];
    }
    // hsl
    if (parts.length < 3) return null;
    const h = parseFloat(parts[0]);
    const s = parseFloat(parts[1]) / 100;
    const l = parseFloat(parts[2]) / 100;
    const [r, g, b] = hslToRgb(h, s, l);
    return [r, g, b, parseAlphaToken(alphaTok)];
  }
  return null;
}

export function withAlpha(color, alphaByte) {
  return [color[0], color[1], color[2], clampByte(alphaByte)];
}

export function mulAlpha(color, factor) {
  return [color[0], color[1], color[2], clampByte(color[3] * factor)];
}

export function mixColor(a, b, t) {
  return [
    clampByte(a[0] + (b[0] - a[0]) * t),
    clampByte(a[1] + (b[1] - a[1]) * t),
    clampByte(a[2] + (b[2] - a[2]) * t),
    clampByte(a[3] + (b[3] - a[3]) * t),
  ];
}

export function colorToCss(c) {
  if (!c) return 'transparent';
  return `rgba(${c[0]}, ${c[1]}, ${c[2]}, ${(c[3] / 255).toFixed(3)})`;
}

function splitTopLevelCommas(str) {
  const parts = [];
  let depth = 0;
  let cur = '';
  for (const ch of str) {
    if (ch === '(') depth++;
    if (ch === ')') depth--;
    if (ch === ',' && depth === 0) {
      parts.push(cur.trim());
      cur = '';
    } else cur += ch;
  }
  if (cur.trim()) parts.push(cur.trim());
  return parts;
}

function parseColorStops(stopTokens) {
  const stops = [];
  for (const p of stopTokens) {
    const trimmed = p.trim();
    const cm = trimmed.match(/^(rgba?\([^)]*\)|hsla?\([^)]*\)|#[0-9a-fA-F]+|[a-zA-Z]+)/);
    const col = parseColor(cm ? cm[1] : trimmed);
    if (col) {
      const rest = trimmed.slice((cm ? cm[1] : trimmed).length);
      const posMatch = rest.match(/(-?[\d.]+)%/);
      stops.push({ color: col, pos: posMatch ? parseFloat(posMatch[1]) / 100 : null });
    }
  }
  if (stops.length === 0) return [];
  if (stops.length === 1) {
    stops[0].pos = stops[0].pos ?? 0;
    return stops;
  }
  if (stops[0].pos === null) stops[0].pos = 0;
  if (stops[stops.length - 1].pos === null) stops[stops.length - 1].pos = 1;
  // Distribute missing intermediate stop positions linearly between known neighbors.
  let i = 0;
  while (i < stops.length) {
    if (stops[i].pos !== null) {
      i++;
      continue;
    }
    const startIdx = i - 1;
    let endIdx = i + 1;
    while (endIdx < stops.length && stops[endIdx].pos === null) endIdx++;
    const p0 = stops[startIdx].pos;
    const p1 = stops[endIdx].pos;
    const span = endIdx - startIdx;
    for (let k = startIdx + 1; k < endIdx; k++) {
      stops[k].pos = p0 + ((p1 - p0) * (k - startIdx)) / span;
    }
    i = endIdx + 1;
  }
  return stops;
}

/**
 * Sample an interpolated RGBA color from normalized gradient stops at t in [0, 1].
 */
export function sampleGradientStops(stops, t) {
  if (!stops || stops.length === 0) return [0, 0, 0, 0];
  if (stops.length === 1) return stops[0].color.slice();
  const u = t <= 0 ? 0 : t >= 1 ? 1 : t;
  if (u <= stops[0].pos) return stops[0].color.slice();
  const last = stops[stops.length - 1];
  if (u >= last.pos) return last.color.slice();
  for (let i = 0; i < stops.length - 1; i++) {
    const a = stops[i];
    const b = stops[i + 1];
    if (u >= a.pos && u <= b.pos) {
      const denom = b.pos - a.pos;
      const frac = denom > 1e-6 ? (u - a.pos) / denom : 0;
      return mixColor(a.color, b.color, frac);
    }
  }
  return last.color.slice();
}

function directionToAngleDeg(dir) {
  const d = dir.trim().toLowerCase().replace(/\s+/g, ' ');
  const angleMatch = d.match(/^(-?[\d.]+)(deg|turn|rad)$/);
  if (angleMatch) {
    const n = parseFloat(angleMatch[1]);
    if (angleMatch[2] === 'turn') return n * 360;
    if (angleMatch[2] === 'rad') return (n * 180) / Math.PI;
    return n;
  }
  switch (d) {
    case 'to top': return 0;
    case 'to top right': case 'to right top': return 45;
    case 'to right': return 90;
    case 'to bottom right': case 'to right bottom': return 135;
    case 'to bottom': return 180;
    case 'to bottom left': case 'to left bottom': return 225;
    case 'to left': return 270;
    case 'to top left': case 'to left top': return 315;
    default: return 180;
  }
}

/**
 * Parse a CSS linear-gradient(...) into `{ type: 'linear', angleDeg, dx, dy, stops, top, bottom, avg, vertical }`.
 * Handles arbitrary angles, cardinal & diagonal `to ...` directions, and multi-stop lists.
 */
export function parseLinearGradient(value) {
  if (typeof value !== 'string') return null;
  const m = value.trim().match(/^linear-gradient\((.*)\)$/i);
  if (!m) return null;
  const parts = splitTopLevelCommas(m[1]);
  if (parts.length < 2) return null;
  let dir = 'to bottom';
  let idx = 0;
  if (/^(to\s+|-?[\d.]+(deg|turn|rad))/i.test(parts[0])) {
    dir = parts[0].toLowerCase();
    idx = 1;
  }
  const stops = parseColorStops(parts.slice(idx));
  if (stops.length === 0) return null;
  const angleDeg = ((directionToAngleDeg(dir) % 360) + 360) % 360;
  const rad = (angleDeg * Math.PI) / 180;
  // CSS angle convention: 0deg points up (0, -1), 90deg right (1, 0), 180deg down (0, 1).
  const dx = Math.sin(rad);
  const dy = -Math.cos(rad);
  const top = sampleGradientStops(stops, dy >= 0 ? 0 : 1);
  const bottom = sampleGradientStops(stops, dy >= 0 ? 1 : 0);
  const avg = sampleGradientStops(stops, 0.5);
  const vertical = Math.abs(dx) < 0.05;
  const horizontal = Math.abs(dy) < 0.05;
  return { type: 'linear', angleDeg, dx, dy, stops, top, bottom, avg, vertical, horizontal };
}

/**
 * Parse a CSS radial-gradient(...) into `{ type: 'radial', shape, cxPct, cyPct, stops, avg }`.
 */
export function parseRadialGradient(value) {
  if (typeof value !== 'string') return null;
  const m = value.trim().match(/^radial-gradient\((.*)\)$/i);
  if (!m) return null;
  const parts = splitTopLevelCommas(m[1]);
  if (parts.length < 2) return null;
  let idx = 0;
  let shape = 'ellipse';
  let cxPct = 0.5;
  let cyPct = 0.5;
  const first = parts[0].trim().toLowerCase();
  const isSpec =
    /\b(circle|ellipse|closest-side|closest-corner|farthest-side|farthest-corner)\b/.test(first) ||
    /\bat\b/.test(first);
  if (isSpec) {
    idx = 1;
    if (/\bcircle\b/.test(first)) shape = 'circle';
    const atMatch = first.match(/\bat\s+(.+)$/);
    if (atMatch) {
      const toks = atMatch[1].trim().split(/\s+/);
      const parsePos = (tok, axis) => {
        if (!tok) return 0.5;
        if (tok === 'center') return 0.5;
        if (tok === 'left' || tok === 'top') return 0;
        if (tok === 'right' || tok === 'bottom') return 1;
        if (tok.endsWith('%')) {
          const n = parseFloat(tok);
          return Number.isFinite(n) ? n / 100 : 0.5;
        }
        return 0.5;
      };
      if (toks.length === 1) {
        if (toks[0] === 'top' || toks[0] === 'bottom') {
          cyPct = parsePos(toks[0], 'y');
        } else {
          cxPct = parsePos(toks[0], 'x');
        }
      } else if (toks.length >= 2) {
        cxPct = parsePos(toks[0], 'x');
        cyPct = parsePos(toks[1], 'y');
      }
    }
  }
  const stops = parseColorStops(parts.slice(idx));
  if (stops.length === 0) return null;
  const avg = sampleGradientStops(stops, 0.5);
  return { type: 'radial', shape, cxPct, cyPct, stops, avg };
}
