// Rattle clips to one rectangle at a time. Intersect scanlines of a convex
// viewport with nested native clips, preserving layer order and restoring the
// parent clip. Used by transformed SVG viewports and non-rectangular wipes.
export function clipConvexLayers(ops, first, corners, bounds, parentClip, assets) {
  const layers = ops.splice(first);
  if (!layers.length || bounds.w <= 0 || bounds.h <= 0) return;
  const ys = corners.map(([, y]) => y);
  const top = Math.max(bounds.y, Math.ceil(Math.min(...ys) - 0.5));
  const bottom = Math.min(bounds.y + bounds.h, Math.ceil(Math.max(...ys) - 0.5));
  const rows = [];
  for (let y = top; y < bottom; y++) {
    const scan = y + 0.5;
    const hits = [];
    for (let i = 0; i < corners.length; i++) {
      const [x1, y1] = corners[i];
      const [x2, y2] = corners[(i + 1) % corners.length];
      if ((y1 > scan) === (y2 > scan)) continue;
      hits.push(x1 + (scan - y1) * (x2 - x1) / (y2 - y1));
    }
    const left = Math.max(bounds.x, Math.ceil(Math.min(...hits) - 0.5));
    const right = Math.min(bounds.x + bounds.w, Math.ceil(Math.max(...hits) - 0.5));
    rows.push(right > left ? {left, right} : null);
  }

  let active = bounds;
  const contains = (row, x, right) => row && row.left <= x && row.right >= right;
  for (const op of layers) {
    // Nested CLIP commands already represent the intersection of their
    // ancestor boxes. Reapply that constraint when slicing each primitive.
    if (op.type === 'clip') {
      active = op;
      continue;
    }
    if (op.type === 'unclip') {
      active = bounds;
      continue;
    }
    const rect = op.type === 'rect' && !op.radius;
    const dot = op.type === 'circle';
    const image = op.type==='img' || op.type==='imgmask';
    const box = op.type==='rect' || image;
    const x0 = box ? op.x : dot ? op.cx - op.r : bounds.x;
    const x1 = box ? op.x + op.w : dot ? op.cx + op.r + 1 : bounds.x + bounds.w;
    const y0 = box ? op.y : dot ? op.cy - op.r : bounds.y;
    const y1 = box ? op.y + op.h : dot ? op.cy + op.r + 1 : bounds.y + bounds.h;
    if ((box || dot) && active.x<=x0 && active.y<=y0 && active.x+active.w>=x1 && active.y+active.h>=y1 &&
        contains(rows[y0 - top], x0, x1) && contains(rows[y1 - 1 - top], x0, x1)) {
      ops.push(op);
      continue;
    }
    const bands = [];
    const end = Math.min(y1, bottom, active.y+active.h);
    for (let y = Math.max(y0, top, active.y); y < end; y++) {
      const row = rows[y - top];
      if (!row) continue;
      const x = Math.max(row.left, x0, active.x);
      const w = Math.min(row.right, x1, active.x+active.w) - x;
      if (w <= 0) continue;
      const last = bands.at(-1);
      if (last && x === last.x && w === last.w && y === last.y + last.h) last.h++;
      else bands.push({x,y,w,h:1});
    }
    if (!bands.length) continue;
    if (rect) {
      for (const band of bands) ops.push({...op,...band});
    } else if (assets && bands.length>1 && (image || op.type==='sprite')) {
      // The native engine retains a decoded copy per IMG directive. Baking
      // one alpha mask avoids decoding the same picture once per scanline.
      ops.push(assets.maskImage(op,bands));
    } else {
      for (const band of bands) ops.push({type:'clip',...band},op);
      ops.push(parentClip ? {type:'clip',...parentClip} : {type:'unclip'});
    }
  }
}
