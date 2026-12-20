// Deterministic Tailwind utility-class resolver for Tier A.
//
// Maps className tokens into a camelCase React style object which is then
// merged with the inline `style` prop (inline style always wins) and handed
// to the layout engine. Pure lookup: no Tailwind runtime, no scanning, no config.

import { parseColor } from './color.mjs';

// Tailwind v3 default palette (core shades 50..950).
export const PALETTE = {
  slate: { 50: '#f8fafc', 100: '#f1f5f9', 200: '#e2e8f0', 300: '#cbd5e1', 400: '#94a3b8', 500: '#64748b', 600: '#475569', 700: '#334155', 800: '#1e293b', 900: '#0f172a', 950: '#020617' },
  gray: { 50: '#f9fafb', 100: '#f3f4f6', 200: '#e5e7eb', 300: '#d1d5db', 400: '#9ca3af', 500: '#6b7280', 600: '#4b5563', 700: '#374151', 800: '#1f2937', 900: '#111827', 950: '#030712' },
  zinc: { 50: '#fafafa', 100: '#f4f4f5', 200: '#e4e4e7', 300: '#d4d4d8', 400: '#a1a1aa', 500: '#71717a', 600: '#52525b', 700: '#3f3f46', 800: '#27272a', 900: '#18181b', 950: '#09090b' },
  neutral: { 50: '#fafafa', 100: '#f5f5f5', 200: '#e5e5e5', 300: '#d4d4d4', 400: '#a3a3a3', 500: '#737373', 600: '#525252', 700: '#404040', 800: '#262626', 900: '#171717', 950: '#0a0a0a' },
  stone: { 50: '#fafaf9', 100: '#f5f5f4', 200: '#e7e5e4', 300: '#d6d3d1', 400: '#a8a29e', 500: '#78716c', 600: '#57534e', 700: '#44403c', 800: '#292524', 900: '#1c1917', 950: '#0c0a09' },
  red: { 50: '#fef2f2', 100: '#fee2e2', 200: '#fecaca', 300: '#fca5a5', 400: '#f87171', 500: '#ef4444', 600: '#dc2626', 700: '#b91c1c', 800: '#991b1b', 900: '#7f1d1d', 950: '#450a0a' },
  orange: { 50: '#fff7ed', 100: '#ffedd5', 200: '#fed7aa', 300: '#fdba74', 400: '#fb923c', 500: '#f97316', 600: '#ea580c', 700: '#c2410c', 800: '#9a3412', 900: '#7c2d12', 950: '#431407' },
  amber: { 50: '#fffbeb', 100: '#fef3c7', 200: '#fde68a', 300: '#fcd34d', 400: '#fbbf24', 500: '#f59e0b', 600: '#d97706', 700: '#b45309', 800: '#92400e', 900: '#78350f', 950: '#451a03' },
  yellow: { 50: '#fefce8', 100: '#fef9c3', 200: '#fef08a', 300: '#fde047', 400: '#facc15', 500: '#eab308', 600: '#ca8a04', 700: '#a16207', 800: '#854d0e', 900: '#713f12', 950: '#422006' },
  lime: { 50: '#f7fee7', 100: '#ecfccb', 200: '#d9f99d', 300: '#bef264', 400: '#a3e635', 500: '#84cc16', 600: '#65a30d', 700: '#4d7c0f', 800: '#3f6212', 900: '#365314', 950: '#1a2e05' },
  green: { 50: '#f0fdf4', 100: '#dcfce7', 200: '#bbf7d0', 300: '#86efac', 400: '#4ade80', 500: '#22c55e', 600: '#16a34a', 700: '#15803d', 800: '#166534', 900: '#14532d', 950: '#052e16' },
  emerald: { 50: '#ecfdf5', 100: '#d1fae5', 200: '#a7f3d0', 300: '#6ee7b7', 400: '#34d399', 500: '#10b981', 600: '#059669', 700: '#047857', 800: '#065f46', 900: '#064e3b', 950: '#022c22' },
  teal: { 50: '#f0fdfa', 100: '#ccfbf1', 200: '#99f6e4', 300: '#5eead4', 400: '#2dd4bf', 500: '#14b8a6', 600: '#0d9488', 700: '#0f766e', 800: '#115e59', 900: '#134e4a', 950: '#042f2e' },
  cyan: { 50: '#ecfeff', 100: '#cffafe', 200: '#a5f3fc', 300: '#67e8f9', 400: '#22d3ee', 500: '#06b6d4', 600: '#0891b2', 700: '#0e7490', 800: '#155e75', 900: '#164e63', 950: '#083344' },
  sky: { 50: '#f0f9ff', 100: '#e0f2fe', 200: '#bae6fd', 300: '#7dd3fc', 400: '#38bdf8', 500: '#0ea5e9', 600: '#0284c7', 700: '#0369a1', 800: '#075985', 900: '#0c4a6e', 950: '#082f49' },
  blue: { 50: '#eff6ff', 100: '#dbeafe', 200: '#bfdbfe', 300: '#93c5fd', 400: '#60a5fa', 500: '#3b82f6', 600: '#2563eb', 700: '#1d4ed8', 800: '#1e40af', 900: '#1e3a8a', 950: '#172554' },
  indigo: { 50: '#eef2ff', 100: '#e0e7ff', 200: '#c7d2fe', 300: '#a5b4fc', 400: '#818cf8', 500: '#6366f1', 600: '#4f46e5', 700: '#4338ca', 800: '#3730a3', 900: '#312e81', 950: '#1e1b4b' },
  violet: { 50: '#f5f3ff', 100: '#ede9fe', 200: '#ddd6fe', 300: '#c4b5fd', 400: '#a78bfa', 500: '#8b5cf6', 600: '#7c3aed', 700: '#6d28d9', 800: '#5b21b6', 900: '#4c1d95', 950: '#2e1065' },
  purple: { 50: '#faf5ff', 100: '#f3e8ff', 200: '#e9d5ff', 300: '#d8b4fe', 400: '#c084fc', 500: '#a855f7', 600: '#9333ea', 700: '#7e22ce', 800: '#6b21a8', 900: '#581c87', 950: '#3b0764' },
  fuchsia: { 50: '#fdf4ff', 100: '#fae8ff', 200: '#f5d0fe', 300: '#f0abfc', 400: '#e879f9', 500: '#d946ef', 600: '#c026d3', 700: '#a21caf', 800: '#86198f', 900: '#701a75', 950: '#4a044e' },
  pink: { 50: '#fdf2f8', 100: '#fce7f3', 200: '#fbcfe8', 300: '#f9a8d4', 400: '#f472b6', 500: '#ec4899', 600: '#db2777', 700: '#be185d', 800: '#9d174d', 900: '#831843', 950: '#500724' },
  rose: { 50: '#fff1f2', 100: '#ffe4e6', 200: '#fecdd3', 300: '#fda4af', 400: '#fb7185', 500: '#f43f5e', 600: '#e11d48', 700: '#be123c', 800: '#9f1239', 900: '#881337', 950: '#4c0519' },
};

const NAMED_UTIL = {
  transparent: 'transparent',
  current: 'currentColor',
  black: '#000000',
  white: '#ffffff',
};

const FONT_SIZES = {
  xs: '12px', sm: '14px', base: '16px', lg: '18px', xl: '20px', '2xl': '24px',
  '3xl': '30px', '4xl': '36px', '5xl': '48px', '6xl': '60px', '7xl': '72px',
  '8xl': '96px', '9xl': '128px',
};

const FONT_WEIGHTS = {
  thin: '100', extralight: '200', light: '300', normal: '400', medium: '500',
  semibold: '600', bold: '700', extrabold: '800', black: '900',
};

const LEADING_NAMED = {
  none: '1',
  tight: '1.25',
  snug: '1.375',
  normal: '1.5',
  relaxed: '1.625',
  loose: '2',
};

const TRACKING_NAMED = {
  tighter: '-0.05em',
  tight: '-0.025em',
  normal: '0em',
  wide: '0.025em',
  wider: '0.05em',
  widest: '0.1em',
};

const MAX_WIDTH_NAMED = {
  none: 'none',
  xs: '320px',
  sm: '384px',
  md: '448px',
  lg: '512px',
  xl: '576px',
  '2xl': '672px',
  '3xl': '768px',
  '4xl': '896px',
  '5xl': '1024px',
  '6xl': '1152px',
  '7xl': '1280px',
  full: '100%',
  screen: '100%',
};

const RADII = {
  none: '0px', sm: '2px', '': '4px', md: '6px', lg: '8px', xl: '12px',
  '2xl': '16px', '3xl': '24px', full: '9999px',
};

const SHADOWS = {
  sm: '0 1px 2px 0 rgba(0,0,0,0.08)',
  '': '0 1px 3px 0 rgba(0,0,0,0.12), 0 1px 2px -1px rgba(0,0,0,0.12)',
  md: '0 4px 6px -1px rgba(0,0,0,0.18), 0 2px 4px -2px rgba(0,0,0,0.12)',
  lg: '0 10px 15px -3px rgba(0,0,0,0.22), 0 4px 6px -4px rgba(0,0,0,0.14)',
  xl: '0 20px 25px -5px rgba(0,0,0,0.28), 0 8px 10px -6px rgba(0,0,0,0.16)',
  '2xl': '0 25px 50px -12px rgba(0,0,0,0.42)',
};

const BACKDROP_BLURS = {
  none: 'blur(0px)',
  sm: 'blur(4px)',
  '': 'blur(8px)',
  md: 'blur(12px)',
  lg: 'blur(16px)',
  xl: 'blur(24px)',
  '2xl': 'blur(40px)',
  '3xl': 'blur(64px)',
};

const GRADIENT_DIRS = {
  'gradient-to-t': 'to top',
  'gradient-to-tr': 'to top right',
  'gradient-to-r': 'to right',
  'gradient-to-br': 'to bottom right',
  'gradient-to-b': 'to bottom',
  'gradient-to-bl': 'to bottom left',
  'gradient-to-l': 'to left',
  'gradient-to-tl': 'to top left',
};

const FRACTIONS = {
  '1/2': '50%', '1/3': '33.3333%', '2/3': '66.6667%', '1/4': '25%', '3/4': '75%',
  '1/5': '20%', '2/5': '40%', '3/5': '60%', '4/5': '80%', '1/6': '16.6667%',
  '5/6': '83.3333%', '1/12': '8.3333%', '5/12': '41.6667%', '7/12': '58.3333%',
  '11/12': '91.6667%', '1/8': '12.5%', '3/8': '37.5%', '5/8': '62.5%', '7/8': '87.5%',
};

function parseOpacityModifier(opStr) {
  if (opStr == null || opStr === '') return null;
  let s = String(opStr).trim();
  if (s.startsWith('[') && s.endsWith(']')) {
    s = s.slice(1, -1).trim();
    if (s.endsWith('%')) {
      const n = parseFloat(s);
      return Number.isFinite(n) ? Math.max(0, Math.min(1, n / 100)) : null;
    }
    const n = parseFloat(s);
    if (!Number.isFinite(n)) return null;
    return n > 1 ? Math.max(0, Math.min(1, n / 100)) : Math.max(0, Math.min(1, n));
  }
  const n = parseFloat(s);
  return Number.isFinite(n) ? Math.max(0, Math.min(1, n / 100)) : null;
}

function applyOpacityToColor(colorStr, alphaFrac) {
  if (alphaFrac === null) return colorStr;
  const rgba = parseColor(colorStr);
  if (!rgba) return colorStr;
  const a = Math.round(alphaFrac * 255);
  return (
    '#' +
    rgba[0].toString(16).padStart(2, '0') +
    rgba[1].toString(16).padStart(2, '0') +
    rgba[2].toString(16).padStart(2, '0') +
    a.toString(16).padStart(2, '0')
  );
}

function splitSlashOutsideBrackets(tok) {
  let depth = 0;
  for (let i = 0; i < tok.length; i++) {
    const ch = tok[i];
    if (ch === '[') depth++;
    else if (ch === ']') depth = Math.max(0, depth - 1);
    else if (ch === '/' && depth === 0) {
      return [tok.slice(0, i), tok.slice(i + 1)];
    }
  }
  return [tok, null];
}

export function resolveColorToken(tok) {
  if (!tok) return null;
  const [baseTok, opTok] = splitSlashOutsideBrackets(tok);
  const alphaFrac = parseOpacityModifier(opTok);

  if (baseTok.startsWith('[') && baseTok.endsWith(']')) {
    const inner = baseTok.slice(1, -1).replace(/_/g, ' ');
    if (parseColor(inner)) {
      return applyOpacityToColor(inner, alphaFrac);
    }
    return null;
  }

  if (NAMED_UTIL[baseTok]) {
    if (baseTok === 'transparent' || baseTok === 'current') return NAMED_UTIL[baseTok];
    return applyOpacityToColor(NAMED_UTIL[baseTok], alphaFrac);
  }

  const m = baseTok.match(/^([a-z]+)-(\d{2,3})$/);
  if (m && PALETTE[m[1]] && PALETTE[m[1]][m[2]] !== undefined) {
    return applyOpacityToColor(PALETTE[m[1]][m[2]], alphaFrac);
  }
  return null;
}

function spacingValue(tok, negative) {
  if (tok === 'px') return negative ? '-1px' : '1px';
  if (tok === '0') return '0px';
  if (tok === 'auto') return 'auto';
  if (FRACTIONS[tok]) return FRACTIONS[tok];
  if (/^\[.+\]$/.test(tok)) {
    const v = tok.slice(1, -1).replace(/_/g, ' ');
    if (/^-?[\d.]+$/.test(v)) return `${negative ? -parseFloat(v) : parseFloat(v)}px`;
    return negative && !v.startsWith('-') ? `-${v}` : v;
  }
  if (/^\d+(\.\d+)?$/.test(tok)) {
    const px = parseFloat(tok) * 4;
    return `${negative ? -px : px}px`;
  }
  return null;
}

function sizeValue(tok, negative, isMaxW = false) {
  if (tok === 'auto') return 'auto';
  if (tok === 'full') return '100%';
  if (tok === 'screen') return '100%';
  if (tok === 'fit' || tok === 'min' || tok === 'max') return 'auto';
  if (isMaxW && MAX_WIDTH_NAMED[tok] !== undefined) return MAX_WIDTH_NAMED[tok];
  if (FRACTIONS[tok]) return FRACTIONS[tok];
  return spacingValue(tok, negative);
}

function applyToken(token, style, opts) {
  if (!token) return;
  let neg = false;
  let t = token;
  if (t.startsWith('-')) {
    neg = true;
    t = t.slice(1);
  }
  // Arbitrary property syntax: [property:value]
  if (t.startsWith('[') && t.endsWith(']') && t.includes(':')) {
    const inner = t.slice(1, -1);
    const ci = inner.indexOf(':');
    const prop = inner.slice(0, ci).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
    const val = inner.slice(ci + 1).replace(/_/g, ' ');
    style[prop] = val;
    return;
  }

  // Exact keyword utilities
  switch (t) {
    case 'flex': style.display = 'flex'; return;
    case 'inline-flex': style.display = 'flex'; return;
    case 'grid': style.display = 'grid'; return;
    case 'inline-grid': style.display = 'grid'; return;
    case 'block': style.display = 'block'; return;
    case 'inline-block': style.display = 'inline-block'; return;
    case 'inline': style.display = 'inline'; return;
    case 'hidden': style.display = 'none'; return;
    case 'relative': style.position = 'relative'; return;
    case 'absolute': style.position = 'absolute'; return;
    case 'fixed': style.position = 'absolute'; return;
    case 'sticky': style.position = 'relative'; return;
    case 'flex-row': style.flexDirection = 'row'; return;
    case 'flex-row-reverse': style.flexDirection = 'row-reverse'; return;
    case 'flex-col': style.flexDirection = 'column'; return;
    case 'flex-col-reverse': style.flexDirection = 'column-reverse'; return;
    case 'flex-wrap': style.flexWrap = 'wrap'; return;
    case 'flex-nowrap': style.flexWrap = 'nowrap'; return;
    case 'flex-1': style.flexGrow = 1; style.flexShrink = 1; style.flexBasis = '0px'; return;
    case 'flex-auto': style.flexGrow = 1; style.flexShrink = 1; style.flexBasis = 'auto'; return;
    case 'flex-initial': style.flexGrow = 0; style.flexShrink = 1; style.flexBasis = 'auto'; return;
    case 'flex-none': style.flexGrow = 0; style.flexShrink = 0; style.flexBasis = 'auto'; return;
    case 'grow': style.flexGrow = 1; return;
    case 'grow-0': style.flexGrow = 0; return;
    case 'shrink': style.flexShrink = 1; return;
    case 'shrink-0': style.flexShrink = 0; return;
    case 'items-start': style.alignItems = 'flex-start'; return;
    case 'items-center': style.alignItems = 'center'; return;
    case 'items-end': style.alignItems = 'flex-end'; return;
    case 'items-stretch': style.alignItems = 'stretch'; return;
    case 'items-baseline': style.alignItems = 'baseline'; return;
    case 'justify-start': style.justifyContent = 'flex-start'; return;
    case 'justify-center': style.justifyContent = 'center'; return;
    case 'justify-end': style.justifyContent = 'flex-end'; return;
    case 'justify-between': style.justifyContent = 'space-between'; return;
    case 'justify-around': style.justifyContent = 'space-around'; return;
    case 'justify-evenly': style.justifyContent = 'space-evenly'; return;
    case 'justify-items-start': style.justifyItems = 'start'; return;
    case 'justify-items-center': style.justifyItems = 'center'; return;
    case 'justify-items-end': style.justifyItems = 'end'; return;
    case 'justify-items-stretch': style.justifyItems = 'stretch'; return;
    case 'place-items-center': style.alignItems = 'center'; style.justifyItems = 'center'; return;
    case 'place-items-start': style.alignItems = 'flex-start'; style.justifyItems = 'start'; return;
    case 'place-items-end': style.alignItems = 'flex-end'; style.justifyItems = 'end'; return;
    case 'place-items-stretch': style.alignItems = 'stretch'; style.justifyItems = 'stretch'; return;
    case 'place-content-center': style.alignItems = 'center'; style.justifyContent = 'center'; return;
    case 'self-auto': style.alignSelf = 'auto'; return;
    case 'self-start': style.alignSelf = 'flex-start'; return;
    case 'self-center': style.alignSelf = 'center'; return;
    case 'self-end': style.alignSelf = 'flex-end'; return;
    case 'self-stretch': style.alignSelf = 'stretch'; return;
    case 'text-left': style.textAlign = 'left'; return;
    case 'text-center': style.textAlign = 'center'; return;
    case 'text-right': style.textAlign = 'right'; return;
    case 'text-justify': style.textAlign = 'left'; return;
    case 'uppercase': style.textTransform = 'uppercase'; return;
    case 'lowercase': style.textTransform = 'lowercase'; return;
    case 'capitalize': style.textTransform = 'capitalize'; return;
    case 'normal-case': style.textTransform = 'none'; return;
    case 'italic': style.fontStyle = 'italic'; return;
    case 'not-italic': style.fontStyle = 'normal'; return;
    case 'underline': style.textDecoration = 'underline'; return;
    case 'no-underline': style.textDecoration = 'none'; return;
    case 'overflow-hidden': style.overflow = 'hidden'; return;
    case 'overflow-clip': style.overflow = 'hidden'; return;
    case 'overflow-visible': style.overflow = 'visible'; return;
    case 'truncate': style.overflow = 'hidden'; return;
    case 'border': style.borderWidth = '1px'; return;
    case 'border-0': style.borderWidth = '0px'; return;
    case 'border-2': style.borderWidth = '2px'; return;
    case 'border-4': style.borderWidth = '4px'; return;
    case 'border-8': style.borderWidth = '8px'; return;
    case 'rounded': style.borderRadius = RADII['']; return;
    case 'shadow': style.boxShadow = SHADOWS['']; return;
    case 'shadow-none': style.boxShadow = 'none'; return;
    case 'backdrop-blur': style.backdropFilter = BACKDROP_BLURS['']; return;
    case 'aspect-square': style.aspectRatio = '1 / 1'; return;
    case 'aspect-video': style.aspectRatio = '16 / 9'; return;
    case 'font-sans': case 'font-serif': case 'font-mono': return;
    case 'antialiased': case 'subpixel-antialiased': case 'select-none':
    case 'pointer-events-none': case 'tabular-nums': case 'whitespace-nowrap':
    case 'box-border': case 'transition': case 'transition-all': return;
  }

  let m;

  // CSS Grid utilities: grid-cols-*, grid-rows-*, col-span-*, col-start-*, col-end-*, row-span-*
  if ((m = t.match(/^grid-cols-(.+)$/))) {
    const key = m[1];
    if (key === 'none') {
      style.gridTemplateColumns = 'none';
      return;
    }
    if (/^\d+$/.test(key)) {
      const n = Math.max(1, Math.min(24, parseInt(key, 10)));
      style.gridTemplateColumns = `repeat(${n}, minmax(0, 1fr))`;
      return;
    }
    if (/^\[.+\]$/.test(key)) {
      style.gridTemplateColumns = key.slice(1, -1).replace(/_/g, ' ');
      return;
    }
  }
  if ((m = t.match(/^grid-rows-(.+)$/))) {
    const key = m[1];
    if (key === 'none') {
      style.gridTemplateRows = 'none';
      return;
    }
    if (/^\d+$/.test(key)) {
      const n = Math.max(1, Math.min(24, parseInt(key, 10)));
      style.gridTemplateRows = `repeat(${n}, minmax(0, 1fr))`;
      return;
    }
    if (/^\[.+\]$/.test(key)) {
      style.gridTemplateRows = key.slice(1, -1).replace(/_/g, ' ');
      return;
    }
  }
  if ((m = t.match(/^col-span-(.+)$/))) {
    const key = m[1];
    if (key === 'full') {
      style.gridColumn = '1 / -1';
      return;
    }
    if (/^\d+$/.test(key)) {
      style.gridColumn = `span ${parseInt(key, 10)} / span ${parseInt(key, 10)}`;
      return;
    }
    if (/^\[.+\]$/.test(key)) {
      style.gridColumn = `span ${key.slice(1, -1)} / span ${key.slice(1, -1)}`;
      return;
    }
  }
  if ((m = t.match(/^col-start-(.+)$/))) {
    style.gridColumnStart = m[1].startsWith('[') ? m[1].slice(1, -1) : m[1];
    return;
  }
  if ((m = t.match(/^col-end-(.+)$/))) {
    style.gridColumnEnd = m[1].startsWith('[') ? m[1].slice(1, -1) : m[1];
    return;
  }
  if ((m = t.match(/^row-span-(.+)$/))) {
    const key = m[1];
    if (key === 'full') {
      style.gridRow = '1 / -1';
      return;
    }
    if (/^\d+$/.test(key)) {
      style.gridRow = `span ${parseInt(key, 10)} / span ${parseInt(key, 10)}`;
      return;
    }
  }
  if ((m = t.match(/^row-start-(.+)$/))) {
    style.gridRowStart = m[1].startsWith('[') ? m[1].slice(1, -1) : m[1];
    return;
  }
  if ((m = t.match(/^row-end-(.+)$/))) {
    style.gridRowEnd = m[1].startsWith('[') ? m[1].slice(1, -1) : m[1];
    return;
  }

  // Backdrop blur utilities
  if ((m = t.match(/^backdrop-blur-(.+)$/))) {
    const key = m[1];
    if (BACKDROP_BLURS[key] !== undefined) {
      style.backdropFilter = BACKDROP_BLURS[key];
      return;
    }
    if (/^\[.+\]$/.test(key)) {
      const inner = key.slice(1, -1);
      style.backdropFilter = `blur(${/^-?[\d.]+$/.test(inner) ? `${inner}px` : inner})`;
      return;
    }
  }

  // Rounded-*
  if ((m = t.match(/^rounded-(.+)$/))) {
    const key = m[1];
    if (RADII[key] !== undefined) {
      style.borderRadius = RADII[key];
      return;
    }
    if (/^\[.+\]$/.test(key)) {
      const inner = key.slice(1, -1);
      style.borderRadius = /^-?[\d.]+$/.test(inner) ? `${inner}px` : inner;
      return;
    }
    // Corner/side variants (rounded-t-xl, rounded-b-lg, etc.): approximate as uniform radius
    const sideRad = key.match(/^(?:t|r|b|l|tl|tr|br|bl)(?:-(.+))?$/);
    if (sideRad) {
      const rk = sideRad[1] || '';
      if (RADII[rk] !== undefined) {
        style.borderRadius = RADII[rk];
        return;
      }
    }
  }

  // Shadow-* (size, arbitrary, or colored shadow tint)
  if ((m = t.match(/^shadow-(.+)$/))) {
    const key = m[1];
    if (SHADOWS[key] !== undefined) {
      style.boxShadow = SHADOWS[key];
      return;
    }
    if (/^\[.+\]$/.test(key)) {
      const inner = key.slice(1, -1).replace(/_/g, ' ');
      if (parseColor(inner)) {
        style.__shadowColor = inner;
      } else {
        style.boxShadow = inner;
      }
      return;
    }
    const scol = resolveColorToken(key);
    if (scol) {
      style.__shadowColor = scol;
      return;
    }
  }

  // Opacity-*
  if ((m = t.match(/^opacity-(\d+|\[[^\]]+\])$/))) {
    const v = m[1].startsWith('[')
      ? parseFloat(m[1].slice(1, -1).replace('%', '')) / (m[1].includes('%') ? 100 : 1)
      : parseFloat(m[1]) / 100;
    style.opacity = String(Math.max(0, Math.min(1, v)));
    return;
  }

  // Z-index
  if ((m = t.match(/^z-(-?\d+|\[[^\]]+\])$/))) {
    style.zIndex = m[1].startsWith('[') ? m[1].slice(1, -1) : m[1];
    return;
  }

  // Spacing: p/px/py/pt/pr/pb/pl, m/mx/my/mt/mr/mb/ml
  if ((m = t.match(/^(p|px|py|pt|pr|pb|pl|m|mx|my|mt|mr|mb|ml)-(.+)$/))) {
    const kind = m[1];
    const val = spacingValue(m[2], neg);
    if (val === null) return;
    const set = (prop) => { style[prop] = val; };
    switch (kind) {
      case 'p': set('padding'); break;
      case 'px': set('paddingLeft'); set('paddingRight'); break;
      case 'py': set('paddingTop'); set('paddingBottom'); break;
      case 'pt': set('paddingTop'); break;
      case 'pr': set('paddingRight'); break;
      case 'pb': set('paddingBottom'); break;
      case 'pl': set('paddingLeft'); break;
      case 'm': set('margin'); break;
      case 'mx': set('marginLeft'); set('marginRight'); break;
      case 'my': set('marginTop'); set('marginBottom'); break;
      case 'mt': set('marginTop'); break;
      case 'mr': set('marginRight'); break;
      case 'mb': set('marginBottom'); break;
      case 'ml': set('marginLeft'); break;
    }
    return;
  }

  // gap / gap-x / gap-y
  if ((m = t.match(/^(gap-x|gap-y|gap)-(.+)$/))) {
    const val = spacingValue(m[2], neg);
    if (val === null) return;
    if (m[1] === 'gap') style.gap = val;
    else if (m[1] === 'gap-x') style.columnGap = val;
    else style.rowGap = val;
    return;
  }

  // inset / top / right / bottom / left
  if ((m = t.match(/^(inset-x|inset-y|inset|top|right|bottom|left)-(.+)$/))) {
    if (m[2] === 'auto') return;
    const val = spacingValue(m[2], neg) ?? (m[2] === 'full' ? (neg ? '-100%' : '100%') : null);
    if (val === null) return;
    switch (m[1]) {
      case 'inset': style.top = val; style.right = val; style.bottom = val; style.left = val; break;
      case 'inset-x': style.left = val; style.right = val; break;
      case 'inset-y': style.top = val; style.bottom = val; break;
      default: style[m[1]] = val;
    }
    return;
  }

  // width / height / min / max / size
  if ((m = t.match(/^(w|h|min-w|max-w|min-h|max-h|size)-(.+)$/))) {
    const isMaxW = m[1] === 'max-w';
    const val = sizeValue(m[2], neg, isMaxW);
    if (val === null) return;
    if (m[1] === 'size') {
      style.width = val;
      style.height = val;
    } else if (val !== 'none') {
      const propMap = {
        w: 'width',
        h: 'height',
        'min-w': 'minWidth',
        'max-w': 'maxWidth',
        'min-h': 'minHeight',
        'max-h': 'maxHeight',
      };
      style[propMap[m[1]]] = val;
    }
    return;
  }

  // Standard Tailwind gradient color stops: from-*, via-*, to-*
  if (t.startsWith('from-')) {
    const rest = t.slice(5);
    if (/^\d+%$/.test(rest)) {
      style.__gradientFromPos = rest;
      return;
    }
    const c = resolveColorToken(rest);
    if (c) {
      style.__gradientFrom = c;
      return;
    }
  }
  if (t.startsWith('via-')) {
    const rest = t.slice(4);
    if (/^\d+%$/.test(rest)) {
      style.__gradientViaPos = rest;
      return;
    }
    const c = resolveColorToken(rest);
    if (c) {
      style.__gradientVia = c;
      return;
    }
  }
  if (t.startsWith('to-')) {
    const rest = t.slice(3);
    if (/^\d+%$/.test(rest)) {
      style.__gradientToPos = rest;
      return;
    }
    const c = resolveColorToken(rest);
    if (c) {
      style.__gradientTo = c;
      return;
    }
  }

  // Background color & gradients
  if (t.startsWith('bg-')) {
    const rest = t.slice(3);
    if (GRADIENT_DIRS[rest]) {
      style.__gradientDir = GRADIENT_DIRS[rest];
      return;
    }
    // Legacy prefixes kept for compatibility
    if (rest.startsWith('from-')) {
      const c = resolveColorToken(rest.slice(5));
      if (c) style.__gradientFrom = c;
      return;
    }
    if (rest.startsWith('via-')) {
      const c = resolveColorToken(rest.slice(4));
      if (c) style.__gradientVia = c;
      return;
    }
    if (rest.startsWith('to-')) {
      const c = resolveColorToken(rest.slice(3));
      if (c) style.__gradientTo = c;
      return;
    }
    // Arbitrary gradient: bg-[linear-gradient(...)] or bg-[radial-gradient(...)]
    if (/^\[(linear-gradient|radial-gradient)\(.+\)\]$/.test(rest)) {
      style.background = rest.slice(1, -1).replace(/_/g, ' ');
      return;
    }
    const col = resolveColorToken(rest);
    if (col) {
      style.background = col;
      style.backgroundColor = col;
    } else if (/^\[url\(/.test(rest) || rest === 'none') {
      // ignore
    } else {
      opts.warn?.(`tailwind: unsupported background utility '${t}'`);
    }
    return;
  }

  // Border color / width / sides
  if (t.startsWith('border-')) {
    const rest = t.slice(7);
    if (rest === 'solid' || rest === 'dashed' || rest === 'dotted' || rest === 'double' || rest === 'none') {
      if (rest === 'none') style.borderWidth = '0px';
      return;
    }
    if (/^\[[\d.]+(px|rem|em)?\]$/.test(rest)) {
      const inner = rest.slice(1, -1);
      style.borderWidth = /^-?[\d.]+$/.test(inner) ? `${inner}px` : inner;
      return;
    }
    const col = resolveColorToken(rest);
    if (col) {
      style.borderColor = col;
      if (style.borderWidth === undefined) style.borderWidth = '1px';
      return;
    }
    if (/^[trblxy]$/.test(rest)) {
      const map = {
        t: ['borderTopWidth'],
        r: ['borderRightWidth'],
        b: ['borderBottomWidth'],
        l: ['borderLeftWidth'],
        x: ['borderLeftWidth', 'borderRightWidth'],
        y: ['borderTopWidth', 'borderBottomWidth'],
      };
      for (const p of map[rest]) style[p] = '1px';
      return;
    }
    const sideMatch = rest.match(/^([trblxy])-(.+)$/);
    if (sideMatch) {
      const val = /^\d+$/.test(sideMatch[2]) ? `${sideMatch[2]}px` : spacingValue(sideMatch[2], false);
      if (val) {
        const map = {
          t: ['borderTopWidth'],
          r: ['borderRightWidth'],
          b: ['borderBottomWidth'],
          l: ['borderLeftWidth'],
          x: ['borderLeftWidth', 'borderRightWidth'],
          y: ['borderTopWidth', 'borderBottomWidth'],
        };
        for (const p of map[sideMatch[1]]) style[p] = val;
      }
      return;
    }
    return;
  }

  // Ring utilities (mapped onto border when border not explicitly set)
  if (t === 'ring' || t.startsWith('ring-')) {
    const rest = t === 'ring' ? '3' : t.slice(5);
    if (/^\d+$/.test(rest)) {
      if (style.borderWidth === undefined) style.borderWidth = `${rest}px`;
      return;
    }
    const col = resolveColorToken(rest);
    if (col && style.borderColor === undefined) {
      style.borderColor = col;
      if (style.borderWidth === undefined) style.borderWidth = '1px';
      return;
    }
    return;
  }

  // Text color / font size
  if (t.startsWith('text-')) {
    const rest = t.slice(5);
    if (FONT_SIZES[rest]) {
      style.fontSize = FONT_SIZES[rest];
      return;
    }
    if (/^\[.+\](?:\/\d+)?$/.test(rest)) {
      const col = resolveColorToken(rest);
      if (col) {
        style.color = col;
        return;
      }
      const inner = rest.slice(1, -1);
      style.fontSize = /^-?[\d.]+$/.test(inner) ? `${inner}px` : inner;
      return;
    }
    const col = resolveColorToken(rest);
    if (col) {
      style.color = col;
      return;
    }
    return;
  }

  // Font weight
  if (t.startsWith('font-')) {
    const rest = t.slice(5);
    if (FONT_WEIGHTS[rest]) {
      style.fontWeight = FONT_WEIGHTS[rest];
      return;
    }
    return;
  }

  // Leading (lineHeight)
  if ((m = t.match(/^leading-(.+)$/))) {
    const key = m[1];
    if (LEADING_NAMED[key] !== undefined) {
      style.lineHeight = LEADING_NAMED[key];
      return;
    }
    const v = spacingValue(key, false);
    if (v) style.lineHeight = v;
    return;
  }

  // Tracking (letterSpacing)
  if ((m = t.match(/^tracking-(.+)$/))) {
    const key = m[1];
    if (TRACKING_NAMED[key] !== undefined) {
      style.letterSpacing = TRACKING_NAMED[key];
      return;
    }
    if (/^\[.+\]$/.test(key)) {
      style.letterSpacing = key.slice(1, -1);
      return;
    }
    return;
  }

  // Transform helpers: translate-x/y, scale, rotate
  if ((m = t.match(/^translate-(x|y)-(.+)$/))) {
    const val = spacingValue(m[2], neg);
    if (val) {
      style.__transforms = style.__transforms || [];
      style.__transforms.push(m[1] === 'x' ? `translateX(${val})` : `translateY(${val})`);
    }
    return;
  }
  if ((m = t.match(/^scale-(\d+|\[[^\]]+\])$/))) {
    const v = m[1].startsWith('[') ? m[1].slice(1, -1) : String(parseFloat(m[1]) / 100);
    style.__transforms = style.__transforms || [];
    style.__transforms.push(`scale(${v})`);
    return;
  }
  if ((m = t.match(/^rotate-(\d+|\[[^\]]+\])$/))) {
    const v = m[1].startsWith('[') ? m[1].slice(1, -1) : `${neg ? -parseFloat(m[1]) : parseFloat(m[1])}deg`;
    style.__transforms = style.__transforms || [];
    style.__transforms.push(`rotate(${v})`);
    return;
  }

  opts.warn?.(`tailwind: unknown utility class '${token}' (ignored)`);
}

function tintShadowString(shadowStr, colorStr) {
  const col = parseColor(colorStr);
  if (!col) return shadowStr;
  const rgbaCss = `rgba(${col[0]},${col[1]},${col[2]},${(col[3] / 255).toFixed(3)})`;
  return shadowStr.replace(/rgba?\([^)]*\)|hsla?\([^)]*\)|#[0-9a-fA-F]{3,8}/g, rgbaCss);
}

/**
 * Resolve a Tailwind className string into a camelCase React style object.
 */
export function resolveTailwind(className, opts = {}) {
  const style = {};
  if (!className) return style;
  const tokens = String(className).split(/\s+/).filter(Boolean);
  for (const tok of tokens) {
    try {
      applyToken(tok, style, opts);
    } catch (e) {
      opts.warn?.(`tailwind: failed to resolve '${tok}': ${e.message}`);
    }
  }

  // Compose gradient utilities into a CSS linear-gradient string.
  if (style.__gradientDir || style.__gradientFrom || style.__gradientVia || style.__gradientTo) {
    const dir = style.__gradientDir || 'to bottom';
    const stops = [];
    const fromCol = style.__gradientFrom || '#000000';
    stops.push(style.__gradientFromPos ? `${fromCol} ${style.__gradientFromPos}` : fromCol);
    if (style.__gradientVia) {
      stops.push(style.__gradientViaPos ? `${style.__gradientVia} ${style.__gradientViaPos}` : style.__gradientVia);
    }
    const toCol = style.__gradientTo || (style.__gradientVia ? 'transparent' : fromCol);
    stops.push(style.__gradientToPos ? `${toCol} ${style.__gradientToPos}` : toCol);
    style.background = `linear-gradient(${dir}, ${stops.join(', ')})`;
    delete style.backgroundColor;
    delete style.__gradientDir;
    delete style.__gradientFrom;
    delete style.__gradientVia;
    delete style.__gradientTo;
    delete style.__gradientFromPos;
    delete style.__gradientViaPos;
    delete style.__gradientToPos;
  }

  // Apply colored shadow modifier (e.g. `shadow-xl shadow-violet-500/30`).
  if (style.__shadowColor) {
    if (style.boxShadow && style.boxShadow !== 'none') {
      style.boxShadow = tintShadowString(style.boxShadow, style.__shadowColor);
    }
    delete style.__shadowColor;
  }

  // Compose transform utilities.
  if (style.__transforms && style.__transforms.length) {
    style.transform = style.__transforms.join(' ');
    delete style.__transforms;
  }

  return style;
}
