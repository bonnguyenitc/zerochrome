// Text measurement that mirrors Rattle's built-in vector font (remotion_fx/vfont.rt).
//   vchar_advance(size)  = max(1, round(size * 0.76))
//   glyph width          = max(1, round(size * 0.66))
//   measure(len, size)   = (len - 1) * adv + glyphW
// Glyph vertical span is exactly `size` pixels from the top y.

export function charAdvance(size) {
  const adv = Math.round((size * 76) / 100);
  return adv < 1 ? 1 : adv; // Rattle: ((size * 76 + 50) / 100) integer division
}

export function measureVtextWidth(text, size) {
  const len = String(text).length;
  if (len === 0 || size <= 0) return 0;
  const adv = charAdvance(size);
  const gw = Math.round((size * 66) / 100);
  const glyphW = gw < 1 ? 1 : gw;
  return (len - 1) * adv + glyphW;
}

export function measureTextWidth(text, size, font = null) {
  if (font && typeof font.measureWidth === 'function') {
    return font.measureWidth(text, size);
  }
  return measureVtextWidth(text, size);
}

export function defaultLineHeight(size) {
  return Math.max(1, Math.round(size * 1.2));
}

/**
 * Greedy word-wrap `text` to `maxWidth` px (0 / Infinity means no wrap).
 * Returns an array of lines (at least [""] for empty text).
 */
export function wrapText(text, size, maxWidth, font = null) {
  const str = String(text);
  const paragraphs = str.split('\n');
  const out = [];
  const fits = (s) => maxWidth <= 0 || !Number.isFinite(maxWidth) || measureTextWidth(s, size, font) <= maxWidth;
  for (const para of paragraphs) {
    if (para === '' || fits(para)) {
      out.push(para);
      continue;
    }
    const words = para.split(/\s+/).filter((w) => w.length > 0);
    let line = '';
    for (const word of words) {
      const candidate = line ? `${line} ${word}` : word;
      if (fits(candidate)) {
        line = candidate;
        continue;
      }
      if (line) {
        out.push(line);
        line = '';
      }
      if (fits(word)) {
        line = word;
      } else {
        // break a single over-long word character by character
        let chunk = '';
        for (const ch of word) {
          const next = chunk + ch;
          if (chunk && !fits(next)) {
            out.push(chunk);
            chunk = ch;
          } else {
            chunk = next;
          }
        }
        line = chunk;
      }
    }
    if (line) out.push(line);
    else if (out.length === 0) out.push('');
  }
  if (out.length === 0) out.push('');
  return out;
}

/**
 * Measure a text block for Yoga's measure function.
 * Returns {width, height}.
 */
export function measureTextBlock(text, size, maxWidth, lineHeightPx, font = null) {
  const lh = lineHeightPx && lineHeightPx > 0 ? lineHeightPx : defaultLineHeight(size);
  const lines = wrapText(text, size, maxWidth, font);
  let widest = 0;
  for (const line of lines) {
    const w = measureTextWidth(line, size, font);
    if (w > widest) widest = w;
  }
  return { width: widest, height: Math.max(lh, lines.length * lh) };
}
