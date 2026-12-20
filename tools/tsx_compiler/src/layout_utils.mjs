// Deterministic implementation of `@remotion/layout-utils` for Tier A.
//
// The official package measures text with a browser canvas/DOM (unavailable in
// Node). Tier A instead measures with Rattle's native vector-font metrics
// (src/textmetrics.mjs: advance = round(size*0.76), glyph = round(size*0.66)),
// so measured widths match the widths Rattle actually rasterizes.
//
// Signatures follow the official `@remotion/layout-utils` v4 API while also
// accepting the alias keys requested by the blueprint/tooling:
//   measureText({ text, fontSize, letterSpacing? }) -> { width, height, ascender, descender, lineHeight }
//     (also positional measureText(text, fontSize))
//   fitText({ text, withinWidth | maxWidth, maxFontSize? | size?, ... }) -> number-like fontSize
//     Returns a Number object carrying `.fontSize` so BOTH `const fs = fitText(...)`
//     (numeric use) and `const { fontSize } = fitText(...)` (official destructuring) work.
//   fitTextOnNLines({ text, maxLines | lines | numberOfLines, maxBoxWidth | withinWidth | maxWidth,
//                     maxFontSize | size?, ... }) -> { fontSize, lines }
//   fillTextBox({ maxBoxWidth, maxLines }) -> { add(word) -> { exceedsBox, newLine } }

import { measureVtextWidth, defaultLineHeight, wrapText } from './textmetrics.mjs';

function num(v, fallback) {
  if (v === undefined || v === null) return fallback;
  const n = typeof v === 'number' ? v : parseFloat(String(v));
  return Number.isFinite(n) ? n : fallback;
}
function px(v) {
  if (v === undefined || v === null) return 0;
  if (typeof v === 'number') return Number.isFinite(v) ? v : 0;
  const n = parseFloat(String(v));
  return Number.isFinite(n) ? n : 0;
}
function applyTransform(text, tt) {
  if (tt === 'uppercase') return text.toUpperCase();
  if (tt === 'lowercase') return text.toLowerCase();
  if (tt === 'capitalize') return text.replace(/\b\w/g, (c) => c.toUpperCase());
  return text;
}
// Rattle's VTEXT directive renders at integer size_px; the layout pass rounds
// fontSize with Math.round(). Layout-utils uses the same effective size so
// measured widths exactly match the rasterized widths.
function effectiveFontSize(size) {
  const n = Number(size);
  if (!Number.isFinite(n) || n < 1) return 1;
  return Math.max(1, Math.round(n));
}

/**
 * Measure a single line of text with Rattle's vector-font metrics.
 */
export function measureText(arg1, arg2) {
  let opts;
  if (typeof arg1 === 'string' || typeof arg1 === 'number') {
    opts = { text: String(arg1), fontSize: arg2 };
  } else {
    opts = arg1 || {};
  }
  const rawText = String(opts.text ?? '');
  const text = applyTransform(rawText, opts.textTransform);
  const fontSize = effectiveFontSize(num(opts.fontSize, 16));
  const letterSpacing = px(opts.letterSpacing);
  const baseWidth = measureVtextWidth(text, fontSize);
  const spacing = text.length > 1 ? letterSpacing * (text.length - 1) : 0;
  const width = baseWidth + spacing;
  const height = defaultLineHeight(fontSize);
  return {
    width,
    height,
    ascender: Math.round(fontSize * 0.8),
    descender: Math.round(fontSize * 0.2),
    lineHeight: height,
  };
}

function makeFontSizeResult(fontSize) {
  // Number object so numeric usage and `{ fontSize }` destructuring both work.
  const n = new Number(fontSize);
  n.fontSize = fontSize;
  n.toString = () => String(fontSize);
  n.valueOf = () => fontSize;
  return n;
}

/**
 * Largest fontSize <= maxFontSize such that measureText(text, fontSize).width <= target.
 */
export function fitText(opts = {}) {
  const text = String(opts.text ?? '');
  const withinWidthRaw = opts.withinWidth ?? opts.maxWidth ?? opts.width;
  const target = num(withinWidthRaw, NaN);
  if (!Number.isFinite(target) || target <= 0) {
    throw new Error(`fitText(): withinWidth/maxWidth must be a positive number, got ${String(withinWidthRaw)}`);
  }
  const maxFontSizeRaw = opts.maxFontSize ?? opts.size ?? opts.maxSize ?? 200;
  const maxFontSize = num(maxFontSizeRaw, 200);
  if (!Number.isFinite(maxFontSize) || maxFontSize <= 0) {
    throw new Error(`fitText(): maxFontSize/size must be a positive number, got ${String(maxFontSizeRaw)}`);
  }
  const maxInt = Math.max(1, Math.floor(maxFontSize));
  if (text.length === 0) return makeFontSizeResult(maxInt);
  const letterSpacing = opts.letterSpacing;
  const widthAt = (size) => measureText({ text, fontSize: size, letterSpacing }).width;
  if (widthAt(maxInt) <= target) return makeFontSizeResult(maxInt);
  // Binary search the largest integer font size that fits (Rattle renders at integer sizes).
  let lo = 1;
  let hi = maxInt;
  let best = 1;
  while (lo <= hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (widthAt(mid) <= target) {
      best = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return makeFontSizeResult(best);
}

/**
 * Fit text into at most maxLines lines inside maxBoxWidth, maximizing fontSize.
 */
export function fitTextOnNLines(opts = {}) {
  const text = String(opts.text ?? '');
  const maxLinesRaw = opts.maxLines ?? opts.lines ?? opts.numberOfLines ?? 1;
  const maxLines = Math.max(1, Math.round(num(maxLinesRaw, 1)));
  const boxWidthRaw = opts.maxBoxWidth ?? opts.withinWidth ?? opts.maxWidth ?? opts.width;
  const maxBoxWidth = num(boxWidthRaw, NaN);
  if (!Number.isFinite(maxBoxWidth) || maxBoxWidth <= 0) {
    throw new Error(`fitTextOnNLines(): maxBoxWidth must be a positive number, got ${String(boxWidthRaw)}`);
  }
  const maxFontSizeRaw = opts.maxFontSize ?? opts.size ?? opts.maxSize ?? 2000;
  const maxFontSize = num(maxFontSizeRaw, 2000);
  if (!Number.isFinite(maxFontSize) || maxFontSize <= 0) {
    throw new Error(`fitTextOnNLines(): maxFontSize must be a positive number, got ${String(maxFontSizeRaw)}`);
  }
  const maxInt = Math.max(1, Math.floor(maxFontSize));
  if (text.length === 0) return { fontSize: maxInt, lines: [''] };
  const linesAt = (size) => wrapText(text, Math.max(1, Math.round(size)), maxBoxWidth);
  const fits = (size) => {
    const intSize = Math.max(1, Math.round(size));
    const lines = wrapText(text, intSize, maxBoxWidth);
    if (lines.length > maxLines) return false;
    for (const line of lines) {
      if (measureVtextWidth(line, intSize) + (px(opts.letterSpacing) * Math.max(0, line.length - 1)) > maxBoxWidth + 1e-6) {
        return false;
      }
    }
    return true;
  };
  // Binary search the largest integer font size that fits within maxLines.
  let lo = 1;
  let hi = maxInt;
  let best = 1;
  while (lo <= hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (fits(mid)) {
      best = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  const lines = linesAt(best).map((l) => l.trimEnd());
  return { fontSize: best, lines };
}

/**
 * Greedy text box filler (official `fillTextBox` API).
 */
export function fillTextBox(opts = {}) {
  const maxBoxWidth = num(opts.maxBoxWidth ?? opts.withinWidth ?? opts.maxWidth, NaN);
  const maxLines = Math.max(1, Math.round(num(opts.maxLines ?? opts.lines ?? 1, 1)));
  if (!Number.isFinite(maxBoxWidth) || maxBoxWidth <= 0) {
    throw new Error('fillTextBox(): maxBoxWidth must be a positive number');
  }
  let linesUsed = 0;
  let currentWidth = 0;
  return {
    add(word = {}) {
      const text = String(word.text ?? '');
      const fontSize = Math.max(0.001, num(word.fontSize, 16));
      const w = measureText({ text, fontSize, letterSpacing: word.letterSpacing }).width;
      if (linesUsed === 0) {
        linesUsed = 1;
        currentWidth = w;
        return { exceedsBox: w > maxBoxWidth, newLine: false };
      }
      if (currentWidth + w <= maxBoxWidth) {
        currentWidth += w;
        return { exceedsBox: false, newLine: false };
      }
      if (linesUsed >= maxLines) {
        return { exceedsBox: true, newLine: false };
      }
      linesUsed += 1;
      if (w > maxBoxWidth) {
        return { exceedsBox: true, newLine: true };
      }
      currentWidth = w;
      return { exceedsBox: false, newLine: true };
    },
  };
}

export function createLayoutUtilsShim() {
  return {
    measureText,
    fitText,
    fitTextOnNLines,
    fillTextBox,
    default: { measureText, fitText, fitTextOnNLines, fillTextBox },
    __esModule: true,
  };
}
