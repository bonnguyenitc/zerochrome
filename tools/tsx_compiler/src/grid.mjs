// CSS Grid track parser, track sizing, and auto-placement engine for Tier A.
//
// Supports:
//   - gridTemplateColumns / gridTemplateRows:
//       repeat(N, 1fr), repeat(N, minmax(0, 1fr)), repeat(N, 200px),
//       explicit px / % / fr / auto / minmax(min, max) track lists
//   - gridColumn / gridRow:
//       "span N", "span N / span N", "1 / -1", "start / end", "start / span N"
//   - gridColumnStart / gridColumnEnd / gridRowStart / gridRowEnd
//   - gap / columnGap / rowGap

function splitTopLevelTokens(str) {
  const out = [];
  let cur = '';
  let depth = 0;
  for (let i = 0; i < str.length; i++) {
    const ch = str[i];
    if (ch === '(') {
      depth++;
      cur += ch;
    } else if (ch === ')') {
      depth = Math.max(0, depth - 1);
      cur += ch;
    } else if (/\s/.test(ch) && depth === 0) {
      if (cur.trim()) {
        out.push(cur.trim());
        cur = '';
      }
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) out.push(cur.trim());
  return out;
}

function parseSingleTrack(tok) {
  const s = String(tok || '').trim().toLowerCase();
  if (!s || s === 'none') return null;

  // minmax(min, max) -> prefer max track if it's fr/px/%, else min
  const mm = s.match(/^minmax\((.+)\)$/);
  if (mm) {
    const inner = mm[1];
    let depth = 0;
    let comma = -1;
    for (let i = 0; i < inner.length; i++) {
      if (inner[i] === '(') depth++;
      else if (inner[i] === ')') depth--;
      else if (inner[i] === ',' && depth === 0) {
        comma = i;
        break;
      }
    }
    if (comma >= 0) {
      const minTrack = parseSingleTrack(inner.slice(0, comma));
      const maxTrack = parseSingleTrack(inner.slice(comma + 1));
      if (maxTrack) {
        if (minTrack && minTrack.unit === 'px') maxTrack.minPx = minTrack.value;
        return maxTrack;
      }
      if (minTrack) return minTrack;
    }
  }

  if (s === 'auto' || s === 'min-content' || s === 'max-content') {
    return { unit: 'auto', value: 1 };
  }
  if (s.endsWith('fr')) {
    const v = parseFloat(s);
    return Number.isFinite(v) && v > 0 ? { unit: 'fr', value: v } : { unit: 'fr', value: 1 };
  }
  if (s.endsWith('%')) {
    const v = parseFloat(s);
    return Number.isFinite(v) ? { unit: 'pct', value: v } : null;
  }
  if (s.endsWith('px')) {
    const v = parseFloat(s);
    return Number.isFinite(v) ? { unit: 'px', value: Math.max(0, v) } : null;
  }
  if (s.endsWith('rem') || s.endsWith('em')) {
    const v = parseFloat(s);
    return Number.isFinite(v) ? { unit: 'px', value: Math.max(0, v * 16) } : null;
  }
  if (/^[\d.]+$/.test(s)) {
    const v = parseFloat(s);
    return Number.isFinite(v) ? { unit: 'px', value: Math.max(0, v) } : null;
  }
  return { unit: 'fr', value: 1 };
}

/**
 * Parse a CSS grid-template-columns / grid-template-rows value into an array of tracks.
 */
export function parseGridTracks(template) {
  if (!template || typeof template !== 'string') return [];
  const raw = template.trim();
  if (!raw || raw.toLowerCase() === 'none') return [];

  const tokens = splitTopLevelTokens(raw);
  const tracks = [];
  for (const tok of tokens) {
    const rep = tok.match(/^repeat\(\s*(\d+)\s*,\s*(.+)\s*\)$/i);
    if (rep) {
      const count = Math.max(1, Math.min(64, parseInt(rep[1], 10)));
      const innerTokens = splitTopLevelTokens(rep[2].trim());
      const parsedInner = innerTokens.map(parseSingleTrack).filter(Boolean);
      for (let i = 0; i < count; i++) {
        for (const t of parsedInner) tracks.push({ ...t });
      }
      continue;
    }
    const single = parseSingleTrack(tok);
    if (single) tracks.push(single);
  }
  return tracks;
}

/**
 * Parse `gridColumn` / `gridRow` placement shorthand + start/end overrides.
 */
export function parseGridPlacement(shorthand, startProp, endProp) {
  let start = null;
  let end = null;
  let span = null;
  let full = false;

  const applyStartEnd = (sStr, eStr) => {
    if (sStr != null && sStr !== '' && sStr !== 'auto') {
      const s = String(sStr).trim().toLowerCase();
      const sm = s.match(/^span\s+(\d+)$/);
      if (sm) {
        span = Math.max(1, parseInt(sm[1], 10));
      } else if (/^-?\d+$/.test(s)) {
        start = parseInt(s, 10);
      }
    }
    if (eStr != null && eStr !== '' && eStr !== 'auto') {
      const e = String(eStr).trim().toLowerCase();
      const em = e.match(/^span\s+(\d+)$/);
      if (em) {
        span = Math.max(1, parseInt(em[1], 10));
      } else if (e === '-1') {
        end = -1;
      } else if (/^-?\d+$/.test(e)) {
        end = parseInt(e, 10);
      }
    }
  };

  if (shorthand != null && shorthand !== '' && shorthand !== 'auto') {
    const parts = String(shorthand).split('/').map((p) => p.trim());
    if (parts.length === 1) {
      applyStartEnd(parts[0], null);
    } else {
      applyStartEnd(parts[0], parts[1]);
    }
  }
  if (startProp != null) applyStartEnd(startProp, null);
  if (endProp != null) applyStartEnd(null, endProp);

  if (start === 1 && end === -1) {
    full = true;
  } else if (start !== null && end !== null && end > start) {
    span = end - start;
  }
  return {
    start, // 1-indexed CSS grid line or null
    end,
    span: span ?? 1,
    full,
  };
}

/**
 * Resolve track pixel sizes and offsets for a given available space and gap.
 */
export function resolveTrackSizes(tracks, available, gap = 0) {
  const n = tracks.length;
  if (n === 0) return { sizes: [], offsets: [], total: 0 };
  const g = Math.max(0, Number.isFinite(gap) ? gap : 0);
  const hasAvail = Number.isFinite(available) && available > 0;
  const sizes = new Array(n).fill(0);
  let fixedSum = 0;
  let flexWeight = 0;

  for (let i = 0; i < n; i++) {
    const t = tracks[i];
    if (t.unit === 'px') {
      sizes[i] = t.value;
      fixedSum += sizes[i];
    } else if (t.unit === 'pct' && hasAvail) {
      sizes[i] = (t.value / 100) * available;
      fixedSum += sizes[i];
    } else if (t.unit === 'fr' || t.unit === 'auto') {
      flexWeight += t.value > 0 ? t.value : 1;
    }
  }

  const totalGap = g * Math.max(0, n - 1);
  const remaining = hasAvail ? Math.max(0, available - fixedSum - totalGap) : 0;

  if (flexWeight > 0) {
    for (let i = 0; i < n; i++) {
      const t = tracks[i];
      if (t.unit === 'fr' || t.unit === 'auto') {
        const w = t.value > 0 ? t.value : 1;
        let px = hasAvail ? (remaining * w) / flexWeight : (t.minPx || 0);
        if (t.minPx && px < t.minPx) px = t.minPx;
        sizes[i] = px;
      }
    }
  }

  const offsets = new Array(n);
  let cursor = 0;
  for (let i = 0; i < n; i++) {
    offsets[i] = cursor;
    cursor += sizes[i] + (i < n - 1 ? g : 0);
  }
  return { sizes, offsets, total: cursor };
}

/**
 * Auto-place grid items into a grid with `numCols` columns.
 * Returns `{ placements: [{ node, col, colSpan, row, rowSpan }], numRows }`.
 */
export function placeGridItems(items, numCols) {
  const cols = Math.max(1, numCols);
  const occupied = [];
  const ensureRow = (r) => {
    while (occupied.length <= r) occupied.push(new Array(cols).fill(false));
  };
  const isFree = (r, c, rs, cs) => {
    if (c < 0 || c + cs > cols) return false;
    for (let rr = r; rr < r + rs; rr++) {
      ensureRow(rr);
      for (let cc = c; cc < c + cs; cc++) {
        if (occupied[rr][cc]) return false;
      }
    }
    return true;
  };
  const mark = (r, c, rs, cs) => {
    for (let rr = r; rr < r + rs; rr++) {
      ensureRow(rr);
      for (let cc = c; cc < c + cs; cc++) {
        occupied[rr][cc] = true;
      }
    }
  };

  const placements = [];
  let cursorRow = 0;
  let cursorCol = 0;

  for (const item of items) {
    const csSpec = item.colSpec || { start: null, span: 1, full: false };
    const rsSpec = item.rowSpec || { start: null, span: 1, full: false };

    let colSpan = csSpec.full ? cols : Math.max(1, Math.min(cols, csSpec.span || 1));
    let rowSpan = Math.max(1, rsSpec.span || 1);

    let placedRow = 0;
    let placedCol = 0;

    if (csSpec.full) {
      let r = rsSpec.start != null ? Math.max(0, rsSpec.start - 1) : cursorRow;
      while (!isFree(r, 0, rowSpan, cols)) r++;
      placedRow = r;
      placedCol = 0;
      cursorRow = r + rowSpan;
      cursorCol = 0;
    } else if (csSpec.start != null) {
      const targetCol = Math.max(0, Math.min(cols - 1, csSpec.start - 1));
      if (csSpec.end === -1) colSpan = cols - targetCol;
      colSpan = Math.max(1, Math.min(cols - targetCol, colSpan));
      let r = rsSpec.start != null ? Math.max(0, rsSpec.start - 1) : cursorRow;
      while (!isFree(r, targetCol, rowSpan, colSpan)) r++;
      placedRow = r;
      placedCol = targetCol;
      cursorRow = r;
      cursorCol = targetCol + colSpan;
      if (cursorCol >= cols) {
        cursorRow = r + 1;
        cursorCol = 0;
      }
    } else {
      let r = rsSpec.start != null ? Math.max(0, rsSpec.start - 1) : cursorRow;
      let c = rsSpec.start != null ? 0 : cursorCol;
      let found = false;
      while (!found) {
        if (c + colSpan > cols) {
          r++;
          c = 0;
        }
        if (isFree(r, c, rowSpan, colSpan)) {
          placedRow = r;
          placedCol = c;
          found = true;
        } else {
          c++;
        }
      }
      cursorRow = placedRow;
      cursorCol = placedCol + colSpan;
      if (cursorCol >= cols) {
        cursorRow = placedRow + 1;
        cursorCol = 0;
      }
    }

    mark(placedRow, placedCol, rowSpan, colSpan);
    placements.push({
      node: item.node,
      col: placedCol,
      colSpan,
      row: placedRow,
      rowSpan,
    });
  }

  return { placements, numRows: occupied.length };
}
