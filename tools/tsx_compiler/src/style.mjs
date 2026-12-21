// Normalizes React `style` objects + Tailwind class names into a canonical,
// layout-ready style description for the Flexbox + CSS Grid layout pass.

import { parseColor, parseLinearGradient, parseRadialGradient, mixColor } from './color.mjs';
import { resolveTailwind } from './tailwind.mjs';

export function parseLength(val, { allowAuto = false, allowPercent = true } = {}) {
  if (val == null) return undefined;
  // Support Number objects (e.g. fitText() result usable directly as a numeric style value).
  if (typeof val === 'object' && typeof val.valueOf === 'function') {
    const n = Number(val.valueOf());
    if (Number.isFinite(n)) return n;
  }
  if (typeof val === 'number') return Number.isFinite(val) ? val : undefined;
  const s = String(val).trim().toLowerCase();
  if (s === '') return undefined;
  if (s === 'auto') return allowAuto ? 'auto' : undefined;
  if (s.endsWith('%')) {
    if (!allowPercent) return undefined;
    const n = parseFloat(s);
    return Number.isFinite(n) ? `${n}%` : undefined;
  }
  if (s.endsWith('px')) {
    const n = parseFloat(s);
    return Number.isFinite(n) ? n : undefined;
  }
  if (s.endsWith('rem')) {
    const n = parseFloat(s);
    return Number.isFinite(n) ? n * 16 : undefined;
  }
  if (s.endsWith('em')) {
    const n = parseFloat(s);
    return Number.isFinite(n) ? n * 16 : undefined;
  }
  if (s.endsWith('vw') || s.endsWith('vh')) {
    const n = parseFloat(s);
    return Number.isFinite(n) ? `${n}%` : undefined;
  }
  if (/^-?[\d.]+$/.test(s)) return parseFloat(s);
  return undefined;
}

function parseBoxShorthand(val, opts) {
  if (typeof val === 'number') {
    const p = parseLength(val, opts);
    return p !== undefined ? [p, p, p, p] : null;
  }
  const parts = String(val).trim().split(/\s+/).map((tok) => parseLength(tok, opts)).filter((x) => x !== undefined);
  if (parts.length === 1) return [parts[0], parts[0], parts[0], parts[0]];
  if (parts.length === 2) return [parts[0], parts[1], parts[0], parts[1]];
  if (parts.length === 3) return [parts[0], parts[1], parts[2], parts[1]];
  if (parts.length >= 4) return [parts[0], parts[1], parts[2], parts[3]];
  return null;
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

function parseSingleBoxShadow(str) {
  let s = str.trim();
  if (!s) return null;
  let inset = false;
  if (/\binset\b/i.test(s)) {
    inset = true;
    s = s.replace(/\binset\b/gi, '').trim();
  }
  const colorMatch = s.match(/(rgba?\([^)]*\)|hsla?\([^)]*\)|#[0-9a-fA-F]{3,8})/);
  const color = colorMatch ? parseColor(colorMatch[1]) : [0, 0, 0, 64];
  const numsPart = colorMatch ? s.replace(colorMatch[1], '') : s;
  const nums = numsPart
    .trim()
    .split(/\s+/)
    .map((x) => parseFloat(x))
    .filter((x) => Number.isFinite(x));
  if (nums.length < 2) return null;
  return {
    dx: nums[0] || 0,
    dy: nums[1] || 0,
    blur: Math.max(0, nums[2] || 0),
    spread: nums[3] || 0,
    color: color || [0, 0, 0, 64],
    inset,
  };
}

function parseBoxShadow(val) {
  if (!val || val === 'none') return null;
  const raw = String(val).trim();
  if (!raw || raw.toLowerCase() === 'none') return null;
  const parts = splitTopLevelCommas(raw);
  const shadows = [];
  for (const p of parts) {
    const sh = parseSingleBoxShadow(p);
    if (sh) shadows.push(sh);
  }
  if (shadows.length === 0) return null;
  // Preserve backward compatibility with callers inspecting single shadow fields
  // while exposing `.layers` for multi-layer soft shadow rendering.
  const primary = shadows[0];
  return {
    ...primary,
    layers: shadows,
  };
}

function parseBackdropFilter(val) {
  if (!val || val === 'none') return null;
  const s = String(val).trim();
  const m = s.match(/blur\(\s*([\d.]+)(px|rem|em)?\s*\)/i);
  if (!m) return null;
  let px = parseFloat(m[1]);
  if (!Number.isFinite(px) || px <= 0) return null;
  if (m[2] === 'rem' || m[2] === 'em') px *= 16;
  return { blur: px };
}

// transform-origin coordinates refer to the transformed box itself. Keep
// percentages unresolved until Yoga has produced the border box dimensions.
function parseOrigin(value) {
  const parts = String(value).trim().toLowerCase().split(/\s+/);
  const length = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:px|%)?$/;
  if (parts.length>3 || (parts.length===3 && (!length.test(parts[2]) || parts[2].endsWith('%')))) return;
  let [x,y='center'] = parts;
  const horizontal = token=>token==='left' || token==='right';
  const vertical = token=>token==='top' || token==='bottom';
  if ((vertical(x) && (horizontal(y) || y==='center')) || (x==='center' && horizontal(y))) [x,y] = [y,x];
  function axis(token,start,end) {
    if (token===start) return 0;
    if (token==='center') return '50%';
    if (token===end) return '100%';
    if (length.test(token) && Number.isFinite(parseFloat(token))) return parseLength(token);
  }
  const left = axis(x,'left','right');
  const top = axis(y,'top','bottom');
  if (left!==undefined && top!==undefined) return [left,top];
}

function parseTransform(val) {
  if (!val || typeof val !== 'string') return null;
  const ops = [];
  const re = /([a-zA-Z0-9]+)\(([^)]*)\)/g;
  let m;
  let matched = false;
  while ((m = re.exec(val)) !== null) {
    matched = true;
    const fn = m[1].toLowerCase();
    const args = m[2].split(',').map((s) => s.trim()).filter(Boolean);
    const len = (tok) => {
      if (!tok) return { value: 0, unit: 'px' };
      const t = tok.trim().toLowerCase();
      if (t.endsWith('%')) return { value: parseFloat(t), unit: '%' };
      if (t.endsWith('deg')) return { value: parseFloat(t), unit: 'deg' };
      if (t.endsWith('rad')) return { value: (parseFloat(t) * 180) / Math.PI, unit: 'deg' };
      if (t.endsWith('turn')) return { value: parseFloat(t) * 360, unit: 'deg' };
      return { value: parseFloat(t), unit: 'px' };
    };
    if (fn === 'translate' || fn === 'translate3d') {
      const x = len(args[0]);
      const y = args[1] !== undefined ? len(args[1]) : { value: 0, unit: 'px' };
      ops.push({ fn: 'translate', x, y });
    } else if (fn === 'translatex') {
      ops.push({ fn: 'translate', x: len(args[0]), y: { value: 0, unit: 'px' } });
    } else if (fn === 'translatey') {
      ops.push({ fn: 'translate', x: { value: 0, unit: 'px' }, y: len(args[0]) });
    } else if (fn === 'translatez') {
      // ignored (2D projection)
    } else if (fn === 'scale') {
      const sx = parseFloat(args[0]);
      const sy = args[1] !== undefined ? parseFloat(args[1]) : sx;
      if (Number.isFinite(sx)) ops.push({ fn: 'scale', x: sx, y: Number.isFinite(sy) ? sy : sx });
    } else if (fn === 'scalex') {
      const sx = parseFloat(args[0]);
      if (Number.isFinite(sx)) ops.push({ fn: 'scale', x: sx, y: 1 });
    } else if (fn === 'scaley') {
      const sy = parseFloat(args[0]);
      if (Number.isFinite(sy)) ops.push({ fn: 'scale', x: 1, y: sy });
    } else if (fn === 'rotate' || fn === 'rotatez') {
      const deg = (() => {
        const t = String(args[0] || '0').trim().toLowerCase();
        if (t.endsWith('rad')) return (parseFloat(t) * 180) / Math.PI;
        if (t.endsWith('turn')) return parseFloat(t) * 360;
        return parseFloat(t);
      })();
      if (Number.isFinite(deg)) ops.push({ fn: 'rotate', deg });
    }
  }
  return matched && ops.length > 0 ? ops : null;
}

// Individual CSS transforms have a fixed composition order, independent
// of the order in which a component builds its style object.
function individualTransform(name,value) {
  const parts=String(value).trim().toLowerCase().split(/\s+/);
  if (name==='rotate' && parts[0]==='z') parts.shift();
  if (!parts.length || parts.length>(name==='rotate' ? 1 : 2)) return null;
  const tokens=parts.map(p=>p.match(/^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)([a-z]*|%)$/));
  if (!tokens.every(t=>t && Number.isFinite(Number(t[1])))) return null;
  if (name==='translate') {
    if (!tokens.every(t=>['','px','%','em','rem'].includes(t[2]))) return null;
    const axis=([,n,u])=>({value:Number(n)*(u.endsWith('em')?16:1),unit:u==='%'?'%':'px'});
    return {fn:name,x:axis(tokens[0]),y:tokens[1]?axis(tokens[1]):{value:0,unit:'px'}};
  }
  if (name==='rotate') {
    const [,n,u]=tokens[0];
    const scale={'':1,deg:1,turn:360,rad:180/Math.PI,grad:0.9}[u];
    return typeof scale==='number'?{fn:name,deg:Number(n)*scale}:null;
  }
  if (!tokens.every(t=>t[2]===''||t[2]==='%')) return null;
  const [x,y=x]=tokens.map(([,n,u])=>Number(n)/(u==='%'?100:1));
  return {fn:name,x,y};
}

function parseBorderShorthand(val) {
  const s = String(val).trim();
  const widthMatch = s.match(/([\d.]+)(px)?/);
  const colorMatch =
    s.match(/(rgba?\([^)]*\)|hsla?\([^)]*\)|#[0-9a-fA-F]{3,8})/) ||
    s.match(/\b([a-z]+)\b(?!\s*solid|solid|dashed|dotted|double|none)/i);
  let width = 1;
  if (widthMatch) {
    const n = parseFloat(widthMatch[1]);
    if (Number.isFinite(n)) width = n;
  }
  let color = null;
  if (colorMatch) color = parseColor(colorMatch[1]);
  return { width, color };
}

function normalizeRaw(raw, warn) {
  const o = {};
  if (!raw || typeof raw !== 'object') return o;

  let borderWidth = undefined;
  let borderColor = null;
  const borderSides = { Top: undefined, Right: undefined, Bottom: undefined, Left: undefined };

  const keys = Object.keys(raw);
  for (const key of keys) {
    const val = raw[key];
    if (val === undefined || val === null) continue;
    switch (key) {
      case 'padding': {
        const box = parseBoxShorthand(val, { allowPercent: true });
        if (box) {
          o.paddingTop = box[0];
          o.paddingRight = box[1];
          o.paddingBottom = box[2];
          o.paddingLeft = box[3];
        }
        break;
      }
      case 'paddingHorizontal': {
        const parsed = parseLength(val, { allowPercent: true });
        if (parsed !== undefined) { o.paddingLeft = parsed; o.paddingRight = parsed; }
        break;
      }
      case 'paddingVertical': {
        const parsed = parseLength(val, { allowPercent: true });
        if (parsed !== undefined) { o.paddingTop = parsed; o.paddingBottom = parsed; }
        break;
      }
      case 'paddingTop': case 'paddingRight': case 'paddingBottom': case 'paddingLeft': {
        const parsed = parseLength(val, { allowPercent: true });
        if (parsed !== undefined) o[key] = parsed;
        break;
      }
      case 'margin': {
        const box = parseBoxShorthand(val, { allowAuto: true, allowPercent: true });
        if (box) {
          o.marginTop = box[0];
          o.marginRight = box[1];
          o.marginBottom = box[2];
          o.marginLeft = box[3];
        }
        break;
      }
      case 'marginHorizontal': {
        const parsed = parseLength(val, { allowAuto: true, allowPercent: true });
        if (parsed !== undefined) { o.marginLeft = parsed; o.marginRight = parsed; }
        break;
      }
      case 'marginVertical': {
        const parsed = parseLength(val, { allowAuto: true, allowPercent: true });
        if (parsed !== undefined) { o.marginTop = parsed; o.marginBottom = parsed; }
        break;
      }
      case 'marginTop': case 'marginRight': case 'marginBottom': case 'marginLeft': {
        const parsed = parseLength(val, { allowAuto: true, allowPercent: true });
        if (parsed !== undefined) o[key] = parsed;
        break;
      }
      case 'gap':
      case 'rowGap':
      case 'columnGap': {
        const parsed = parseLength(val, { allowPercent: true });
        if (parsed !== undefined) o[key] = parsed;
        break;
      }
      case 'width': case 'height': case 'minWidth': case 'maxWidth': case 'minHeight': case 'maxHeight': {
        const parsed = parseLength(val, { allowAuto: key === 'width' || key === 'height', allowPercent: true });
        if (parsed !== undefined) o[key] = parsed;
        break;
      }
      case 'top': case 'right': case 'bottom': case 'left': {
        const parsed = parseLength(val, { allowAuto: true, allowPercent: true });
        if (parsed !== undefined) o[key] = parsed;
        break;
      }
      case 'flexBasis': {
        const parsed = parseLength(val, { allowAuto: true, allowPercent: true });
        if (parsed !== undefined) o.flexBasis = parsed;
        break;
      }
      case 'flex': {
        if (typeof val === 'number') {
          o.flexGrow = val;
          o.flexShrink = 1;
          o.flexBasis = 0;
        } else if (val === 'none') {
          o.flexGrow = 0; o.flexShrink = 0; o.flexBasis = 'auto';
        } else if (val === 'auto') {
          o.flexGrow = 1; o.flexShrink = 1; o.flexBasis = 'auto';
        } else if (typeof val === 'string') {
          const parts = val.trim().split(/\s+/);
          if (parts.length === 3) {
            o.flexGrow = parseFloat(parts[0]);
            o.flexShrink = parseFloat(parts[1]);
            const b = parseLength(parts[2], { allowAuto: true, allowPercent: true });
            if (b !== undefined) o.flexBasis = b;
          }
        }
        break;
      }
      case 'flexGrow': case 'flexShrink': case 'opacity': case 'zIndex': case 'aspectRatio': {
        if (key === 'aspectRatio' && typeof val === 'string' && val.includes('/')) {
          const [a, b] = val.split('/').map((x) => parseFloat(x));
          if (Number.isFinite(a) && Number.isFinite(b) && b !== 0) o.aspectRatio = a / b;
        } else {
          const n = typeof val === 'number' ? val : parseFloat(val);
          if (Number.isFinite(n)) o[key] = n;
        }
        break;
      }
      case 'fontSize': {
        const parsed = parseLength(val, { allowPercent: false });
        if (parsed !== undefined && typeof parsed === 'number') o.fontSize = parsed;
        break;
      }
      case 'lineHeight': {
        if (typeof val === 'number') o.lineHeight = val;
        else {
          const s = String(val).trim().toLowerCase();
          if (/^[\d.]+$/.test(s)) o.lineHeight = parseFloat(s);
          else {
            const p = parseLength(val, { allowPercent: false });
            if (typeof p === 'number') o.lineHeight = p;
          }
        }
        break;
      }
      case 'fontWeight': {
        if (typeof val === 'number') o.fontWeight = val;
        else {
          const map = { normal: 400, bold: 700, lighter: 300, bolder: 700 };
          const s = String(val).trim().toLowerCase();
          if (map[s]) o.fontWeight = map[s];
          else if (/^\d+$/.test(s)) o.fontWeight = parseInt(s, 10);
        }
        break;
      }
      case 'color': {
        const c = parseColor(val);
        if (c) o.color = c;
        break;
      }
      case 'background': case 'backgroundColor': case 'backgroundImage': {
        const s = String(val).trim();
        if (/^linear-gradient\(/i.test(s)) {
          const g = parseLinearGradient(s);
          if (g) {
            o.backgroundGradient = g;
            o.backgroundColor = null;
          } else warn?.(`style: unsupported gradient '${s.slice(0, 48)}...'`);
        } else if (/^radial-gradient\(/i.test(s)) {
          const g = parseRadialGradient(s);
          if (g) {
            o.backgroundGradient = g;
            o.backgroundColor = null;
          } else warn?.(`style: unsupported radial gradient '${s.slice(0, 48)}...'`);
        } else if (key !== 'backgroundImage') {
          const c = parseColor(val);
          if (c) {
            o.backgroundColor = c;
            o.backgroundGradient = null;
          } else if (s !== 'none') {
            warn?.(`style: unsupported background value '${s}'`);
          }
        }
        break;
      }
      case 'borderRadius': {
        const parsed = parseLength(val, { allowPercent: true });
        if (typeof parsed === 'string' && parsed.endsWith('%')) {
          o.borderRadius = { percent: parseFloat(parsed) };
        } else if (typeof parsed === 'number') {
          o.borderRadius = { px: parsed };
        }
        break;
      }
      case 'border': {
        const b = parseBorderShorthand(val);
        borderWidth = b.width;
        if (b.color) borderColor = b.color;
        break;
      }
      case 'borderWidth': {
        const p = parseLength(val, { allowPercent: false });
        if (typeof p === 'number') borderWidth = p;
        break;
      }
      case 'borderColor': {
        const c = parseColor(val);
        if (c) borderColor = c;
        break;
      }
      case 'borderTopWidth': case 'borderRightWidth': case 'borderBottomWidth': case 'borderLeftWidth': {
        const p = parseLength(val, { allowPercent: false });
        if (typeof p === 'number') borderSides[key.replace('border', '').replace('Width', '')] = p;
        break;
      }
      case 'boxShadow': {
        o.boxShadow = parseBoxShadow(val);
        break;
      }
      case 'backdropFilter': case 'WebkitBackdropFilter': {
        o.backdropFilter = parseBackdropFilter(val);
        break;
      }
      case 'transformOrigin': {
        const origin = parseOrigin(val);
        if (origin) o.transformOrigin = origin;
        else warn?.(`style: unsupported transformOrigin '${val}', using center`);
        break;
      }
      case 'translate': case 'rotate': case 'scale': {
        const op=individualTransform(key,val);
        if (op || val==='none') o[key]=op;
        else warn?.(`style: unsupported ${key} '${val}'`);
        break;
      }
      case 'clipPath': {
        const value=String(val).trim();
        if (value.toLowerCase()==='none') {
          o.insetCrop=null;
          break;
        }
        const inset=value.match(/^inset\(([^()]+)\)$/i);
        const parts=inset?.[1].trim().split(/\s+/);
        if (parts?.length<=4 && parts.every(p=>p==='0' ||
            (/^(?:\d+(?:\.\d*)?|\.\d+)(?:e-\d+)?%$/i.test(p) && Number.isFinite(parseFloat(p))))) {
          const [top,right=top,bottom=top,left=right]=parts.map(p=>parseFloat(p)/100);
          // CSS scales opposing insets proportionally when their sum exceeds 100%.
          const h=Math.max(1,left+right), v=Math.max(1,top+bottom);
          o.insetCrop={top:top/v,right:right/h,bottom:bottom/v,left:left/h};
        }
        break;
      }
      case 'transform': {
        const t = parseTransform(val);
        if (t) o.transform = t;
        break;
      }
      case 'display': {
        const s = String(val);
        if (['flex', 'inline-flex', 'block', 'inline-block', 'none', 'grid', 'inline-grid', 'inline', 'contents'].includes(s)) {
          if (s === 'inline-flex') o.display = 'flex';
          else if (s === 'inline-grid') o.display = 'grid';
          else o.display = s;
        }
        break;
      }
      case 'gridTemplateColumns': case 'gridTemplateRows':
      case 'gridColumn': case 'gridRow':
      case 'gridColumnStart': case 'gridColumnEnd':
      case 'gridRowStart': case 'gridRowEnd':
      case 'justifyItems': case 'placeItems': {
        o[key] = String(val);
        break;
      }
      case 'position': {
        const s = String(val);
        if (s === 'absolute' || s === 'fixed') o.position = 'absolute';
        else if (s === 'relative' || s === 'sticky') o.position = 'relative';
        else if (s === 'static') o.position = 'relative';
        break;
      }
      case 'flexDirection': {
        if (['row', 'row-reverse', 'column', 'column-reverse'].includes(val)) o.flexDirection = val;
        break;
      }
      case 'flexWrap': {
        if (val === 'wrap' || val === 'wrap-reverse') o.flexWrap = 'wrap';
        else if (val === 'nowrap') o.flexWrap = 'nowrap';
        break;
      }
      case 'justifyContent': {
        const map = {
          'flex-start': 'flex-start', start: 'flex-start', left: 'flex-start',
          center: 'center', 'flex-end': 'flex-end', end: 'flex-end', right: 'flex-end',
          'space-between': 'space-between', 'space-around': 'space-around', 'space-evenly': 'space-evenly',
        };
        if (map[val]) o.justifyContent = map[val];
        break;
      }
      case 'alignItems': case 'alignSelf': {
        const map = {
          'flex-start': 'flex-start', start: 'flex-start', center: 'center',
          'flex-end': 'flex-end', end: 'flex-end', stretch: 'stretch', baseline: 'baseline',
          auto: 'auto',
        };
        if (map[val]) o[key] = map[val];
        break;
      }
      case 'textAlign': {
        if (['left', 'center', 'right'].includes(val)) o.textAlign = val;
        break;
      }
      case 'textTransform': {
        if (['uppercase', 'lowercase', 'capitalize', 'none'].includes(val)) o.textTransform = val;
        break;
      }
      case 'overflow': case 'overflowX': case 'overflowY': {
        if (val === 'hidden' || val === 'clip') o.overflow = 'hidden';
        else if (key === 'overflow' && val === 'visible') o.overflow = 'visible';
        break;
      }
      case 'className': case 'class': case 'children': case 'key': case 'ref':
      case 'whiteSpace': {
        if (val != null) o.whiteSpace = String(val).trim().toLowerCase();
        break;
      }
      case 'fontFamily': {
        if (val != null) o.fontFamily = String(val).trim();
        break;
      }
      case 'src': case 'style': case 'alt': case 'letterSpacing':
      case 'fontStyle': case 'textDecoration': case 'cursor':
      case 'userSelect': case 'pointerEvents': case 'filter':
      case 'mixBlendMode': case 'WebkitLineClamp': case 'objectFit':
        break;
      default: {
        break;
      }
    }
  }

  // Border resolution
  if (
    borderWidth !== undefined ||
    borderSides.Top !== undefined ||
    borderSides.Right !== undefined ||
    borderSides.Bottom !== undefined ||
    borderSides.Left !== undefined
  ) {
    const w = borderWidth ?? 0;
    o.borderTopWidth = borderSides.Top ?? w;
    o.borderRightWidth = borderSides.Right ?? w;
    o.borderBottomWidth = borderSides.Bottom ?? w;
    o.borderLeftWidth = borderSides.Left ?? w;
    o.borderColor = borderColor || [0, 0, 0, 255];
  }
  return o;
}

/**
 * Resolve React props (`className`, `style`) into a canonical style object.
 * Inline `style` overrides `className` utilities (standard CSS cascade).
 */
export function resolveStyle(props, warn) {
  const out = {};
  const className = props && (props.className ?? props.class);
  if (className) {
    const tw = resolveTailwind(className, { warn });
    const normTw = normalizeRaw(tw, warn);
    Object.assign(out, normTw);
  }
  let inline = props && props.style;
  if (Array.isArray(inline)) inline = Object.assign({}, ...inline.filter(Boolean));
  if (inline && typeof inline === 'object') {
    const normInline = normalizeRaw(inline, warn);
    Object.assign(out, normInline);
  }
  const individual=[out.translate,out.rotate,out.scale].filter(Boolean);
  if (individual.length) out.transform=[...individual,...(out.transform ?? [])];
  return out;
}

export function getInheritedText(inherited, style) {
  return {
    color: style.color ?? inherited.color ?? [0, 0, 0, 255],
    fontSize: style.fontSize ?? inherited.fontSize ?? 16,
    textAlign: style.textAlign ?? inherited.textAlign ?? 'left',
    textTransform: style.textTransform ?? inherited.textTransform ?? 'none',
    lineHeight: style.lineHeight ?? inherited.lineHeight ?? null,
    fontWeight: style.fontWeight ?? inherited.fontWeight ?? 400,
    fontFamily: style.fontFamily ?? inherited.fontFamily ?? 'sans-serif',
    whiteSpace: style.whiteSpace ?? inherited.whiteSpace ?? 'normal',
  };
}

export const DEFAULT_INHERITED_TEXT = {
  color: [0, 0, 0, 255],
  fontSize: 16,
  textAlign: 'left',
  textTransform: 'none',
  lineHeight: null,
  fontWeight: 400,
  fontFamily: 'sans-serif',
  whiteSpace: 'normal',
};

export { mixColor };
