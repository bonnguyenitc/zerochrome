// Rattle clips to one rectangle at a time. Intersect scanlines of a convex
// viewport with nested native clips, preserving layer order and restoring the
// parent clip. Used by transformed SVG viewports and non-rectangular wipes.
export function clipConvexLayers(ops, first, corners, bounds, parentClip, assets, fonts) {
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
    rows.push(right > left ? [{left, right}] : []);
  }
  emitRows(ops,layers,rows,top,bounds,parentClip,assets,fonts,true);
}

// Skip scanlines that cannot intersect a glyph. Leave extra space for
// vector strokes, the built-in shadow and Skia's text baseline. The TTF
// renderer rejects clips outside the face's ascent and descent envelope.
function textRows(op,fonts) {
  if (!Number.isInteger(op.y) || !Number.isInteger(op.sizePx) || op.sizePx<1) return null;
  const pad = Math.ceil(op.sizePx/4)+4;
  if (op.type==='text') return [op.y-pad,op.y+op.sizePx+pad];
  if (op.type!=='ttftext' || !fonts?.enabled) return null;
  const face = [fonts.sans,fonts.sansBold,fonts.mono,fonts.monoBold].find(f=>f?.id===op.fontId);
  if (!face) return null;
  const height = face.ascentPx(op.sizePx)+face.descentPx(op.sizePx);
  return [op.y-pad,op.y+Math.max(height,op.sizePx)+pad+8];
}

function emitRows(ops,layers,rows,top,bounds,parentClip,assets,fonts,convex) {
  const bottom = top+rows.length;
  let active = bounds;
  const contains = (row, x, right) => row?.length===1 && row[0].left<=x && row[0].right>=right;
  if (convex && contains(rows[bounds.y-top],bounds.x,bounds.x+bounds.w) &&
      contains(rows[bounds.y+bounds.h-1-top],bounds.x,bounds.x+bounds.w)) {
    for (const op of layers) ops.push(op);
    return;
  }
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
    const dot = op.type==='circle';
    const radius = op.r;
    const text = op.type==='text' || op.type==='ttftext' ? textRows(op,fonts) : null;
    const image = op.type==='img' || op.type==='imgmask';
    const box = op.type==='rect' || image;
    const x0 = box ? op.x : dot ? op.cx-radius : bounds.x;
    const x1 = box ? op.x+op.w : dot ? op.cx+radius+1 : bounds.x+bounds.w;
    const y0 = box ? op.y : dot ? op.cy-radius : text ? text[0] : bounds.y;
    const y1 = box ? op.y+op.h : dot ? op.cy+radius+1 : text ? text[1] : bounds.y+bounds.h;
    if (convex && (box || dot) && active.x<=x0 && active.y<=y0 && active.x+active.w>=x1 && active.y+active.h>=y1 &&
        contains(rows[y0 - top], x0, x1) && contains(rows[y1 - 1 - top], x0, x1)) {
      ops.push(op);
      continue;
    }
    const bands = [];
    const end = Math.min(y1, bottom, active.y+active.h);
    for (let y = Math.max(y0, top, active.y); y < end; y++) {
      for (const row of rows[y-top]) {
        const x = Math.max(row.left, x0, active.x);
        const w = Math.min(row.right, x1, active.x+active.w) - x;
        if (w <= 0) continue;
        const last = bands.at(-1);
        if (last && x === last.x && w === last.w && y === last.y + last.h) last.h++;
        else bands.push({x,y,w,h:1});
      }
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

// Intersect a horizontal pixel row with the transformed circle. A clock wipe
// wider than half a turn can have two visible intervals on one scanline.
// Splitting at the hands keeps work proportional to height, even at 4K.
export function clipRadialLayers(ops,first,radial,m,[cx,cy],bounds,parentClip,assets,fonts) {
  const layers = ops.splice(first);
  const p = Math.min(1,Math.max(0,radial.progress));
  const {a,b,c,d} = m;
  const det = a*d-b*c;
  if (!layers.length || !p || !det || bounds.w<=0 || bounds.h<=0) return;
  const clock = radial.kind==='clockWipe';
  const radius = Math.hypot(radial.width,radial.height)/2*(clock ? 1 : p);
  const yScale2 = b*b+d*d;
  const extent = Math.sqrt(yScale2)*radius;
  const pixel = value=>Math.ceil(value-0.5);
  const top = Math.max(bounds.y,pixel(cy-extent));
  const end = Math.min(bounds.y+bounds.h,pixel(cy+extent));
  const sweep = p*2*Math.PI;
  const cos = Math.cos(sweep), sin = Math.sin(sweep);
  const rows = [];
  for (let y=top;y<end;y++) {
    const dy = y+0.5-cy;
    const middle = dy*(a*b+c*d)/yScale2;
    const half = Math.abs(det)*Math.sqrt(Math.max(0,extent*extent-dy*dy))/yScale2;
    const left = Math.max(bounds.x-cx,middle-half);
    const right = Math.min(bounds.x+bounds.w-cx,middle+half);
    const cuts = [left,right];
    const spans = [];
    rows.push(spans);
    if (left>=right) continue;
    const split = (num,den)=>{
      if (!den) return;
      const x = dy*num/den;
      if (x>left && x<right) cuts.push(x);
    };
    if (clock && p<1) {
      split(c,d);
      split(cos*c-sin*a,cos*d-sin*b);
      cuts.sort((u,v)=>u-v);
    }
    for (let i=1;i<cuts.length;i++) {
      const x0 = pixel(cx+cuts[i-1]), x1 = pixel(cx+cuts[i]);
      if (x0>=x1) continue;
      if (clock && p<1) {
        const x = (cuts[i-1]+cuts[i])/2;
        const u = (d*x-c*dy)/det, v = (a*dy-b*x)/det;
        const angle = Math.atan2(u,-v);
        if ((angle<0 ? angle+2*Math.PI : angle)>sweep) continue;
      }
      const last = spans.at(-1);
      if (last && last.right===x0) last.right = x1;
      else spans.push({left:x0,right:x1});
    }
  }
  emitRows(ops,layers,rows,top,bounds,parentClip,assets,fonts,!clock || p<=0.5 || p===1);
}
