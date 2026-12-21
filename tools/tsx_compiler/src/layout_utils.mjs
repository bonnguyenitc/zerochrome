// Deterministic implementation of `@remotion/layout-utils` for Tier A.
//
// Use the layout pass's font registry when a face or weight is requested.
// Positional calls and sessions without TTFs retain vector-font metrics.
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

import { measureTextWidth, defaultLineHeight, wrapText } from './textmetrics.mjs';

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
 * Measure a single line of text with the selected font's advances.
 */
export function measureText(arg1, arg2, font = null) {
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
  const baseWidth = measureTextWidth(text, fontSize, font);
  const spacing = letterSpacing ? letterSpacing * Math.max(0, [...text].length - 1) : 0;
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
export function fitText(opts = {}, font = null) {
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
  const widthAt = (size) => measureText({ ...opts, text, fontSize: size }, undefined, font).width;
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
export function fitTextOnNLines(opts = {}, font = null) {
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
  // Keep the original strings in the result while wrapping by the styled width.
  const metrics = {
    measureWidth: (line, size) => measureText({ ...opts, text: line, fontSize: size }, undefined, font).width,
  };
  const linesAt = (size) => wrapText(text, size, maxBoxWidth, metrics);
  const fits = (size) => {
    const lines = linesAt(size);
    if (lines.length > maxLines) return false;
    for (const line of lines) {
      if (metrics.measureWidth(line, size) > maxBoxWidth + 1e-6) {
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
export function fillTextBox(opts = {}, resolveFont = () => null) {
  const maxBoxWidth = num(opts.maxBoxWidth ?? opts.withinWidth ?? opts.maxWidth, NaN);
  const maxLines = Math.max(1, Math.round(num(opts.maxLines ?? opts.lines ?? 1, 1)));
  if (!Number.isFinite(maxBoxWidth) || maxBoxWidth <= 0) {
    throw new Error('fillTextBox(): maxBoxWidth must be a positive number');
  }
  let linesUsed = 0;
  let currentWidth = 0;
  return {
    add(word = {}) {
      const style = { ...opts, ...word, text: word.text ?? '' };
      const w = measureText(style, undefined, resolveFont(style)).width;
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

export function createLayoutUtilsShim(fonts) {
  const resolve = (style) => {
    if (!fonts || (!style?.fontFamily && style?.fontWeight == null)) return null;
    const weight = String(style.fontWeight).trim().toLowerCase();
    return fonts.resolveFont({
      fontFamily: style.fontFamily,
      fontWeight: weight === 'bold' || weight === 'bolder' ? 700 : Number(weight) || 400,
    });
  };
  const api = {
    measureText: (arg, size) => measureText(arg, size, resolve(arg)),
    fitText: (opts) => fitText(opts, resolve(opts)),
    fitTextOnNLines: (opts) => fitTextOnNLines(opts, resolve(opts)),
    fillTextBox: (opts) => fillTextBox(opts, resolve),
  };
  return { ...api, default: api, __esModule: true };
}
