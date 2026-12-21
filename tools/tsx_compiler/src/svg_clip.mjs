// Rattle's CLIP is rectangular. Intersect each scanline of a transformed SVG
// viewport with the current clip. Preserve paint order, including for text.
export function clipRotatedSvg(ops, first, corners, bounds, parentClip) {
  const layers = ops.splice(first);
  if (!layers.length || bounds.w <= 0 || bounds.h <= 0) return;
  const ys = corners.map(([, y]) => y);
  const top = Math.max(bounds.y, Math.ceil(Math.min(...ys) - 0.5));
  const bottom = Math.min(bounds.y + bounds.h, Math.ceil(Math.max(...ys) - 0.5));
  const rows = [];
  for (let y = top; y < bottom; y++) {
    const scan = y + 0.5;
    const hits = [];
    for (let i = 0; i < 4; i++) {
      const [x1, y1] = corners[i];
      const [x2, y2] = corners[(i + 1) % 4];
      if ((y1 > scan) === (y2 > scan)) continue;
      hits.push(x1 + (scan - y1) * (x2 - x1) / (y2 - y1));
    }
    const left = Math.max(bounds.x, Math.ceil(Math.min(...hits) - 0.5));
    const right = Math.min(bounds.x + bounds.w, Math.ceil(Math.max(...hits) - 0.5));
    rows.push(right > left ? {left, right} : null);
  }
  const contains = (row, x, right) => row && row.left <= x && row.right >= right;
  for (const op of layers) {
    // Fills are emitted as spans. Intersect them directly to avoid repeated
    // clip commands. Keep the native primitive for partial dots and glyphs.
    const rect = op.type === 'rect' && !op.radius;
    const dot = op.type === 'circle';
    const x0 = rect ? op.x : dot ? op.cx - op.r : bounds.x;
    const x1 = rect ? op.x + op.w : dot ? op.cx + op.r + 1 : bounds.x + bounds.w;
    const y0 = rect ? op.y : dot ? op.cy - op.r : top;
    const y1 = rect ? op.y + op.h : dot ? op.cy + op.r + 1 : bottom;
    if (contains(rows[y0 - top], x0, x1) && contains(rows[y1 - 1 - top], x0, x1)) {
      ops.push(op);
      continue;
    }
    let band;
    for (let y = Math.max(y0, top); y < Math.min(y1, bottom); y++) {
      const row = rows[y - top];
      if (!row) continue;
      const x = Math.max(row.left, x0);
      const w = Math.min(row.right, x1) - x;
      if (w <= 0) continue;
      if (band && x === band.x && w === band.w && y === band.y + band.h) {
        band.h++;
        continue;
      }
      band = rect ? {...op, x, y, w, h: 1} : {type: 'clip', x, y, w, h: 1};
      ops.push(band);
      if (!rect) ops.push(op);
    }
    if (band && !rect) ops.push(parentClip ? {type: 'clip', ...parentClip} : {type: 'unclip'});
  }
}
