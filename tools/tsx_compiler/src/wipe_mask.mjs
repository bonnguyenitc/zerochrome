// Reproduce the native nearest-neighbor RGBA, masked, and bilinear sampling
// paths in crates/remotion_media/src/video.rt for a non-rectangular reveal.
// Only pixels inside the visible region need a destination buffer.
const clamp = (n,limit)=>Math.min(limit,Math.max(0,n));

function coverage(x,y,{w,h,mask}) {
  const r = mask===1 ? Math.min(w,h) : 2*Math.min(mask,Math.floor(w/2),Math.floor(h/2));
  const dx = Math.abs(2*x+1-w), dy = Math.abs(2*y+1-h);
  const u = mask===1 ? dx : Math.max(0,dx-w+r);
  const v = mask===1 ? dy : Math.max(0,dy-h+r);
  if (!r || (!u || !v) && mask!==1) return 255;
  return clamp(r*128+128-Math.floor(Math.hypot(u,v)*128),255);
}

function interpolate(src, sw, sh, u, v, dst, at) {
  const x = Math.floor(u), y = Math.floor(v);
  const fx = Math.floor((u-x)*256), fy = Math.floor((v-y)*256);
  const a = (y*sw+x)*4;
  const b = x+1<sw ? a+4 : a;
  const row = y+1<sh ? sw*4 : 0;
  for (let c=0;c<4;c++) {
    const top = src[a+c]*(256-fx) + src[b+c]*fx;
    const bottom = src[a+row+c]*(256-fx) + src[b+row+c]*fx;
    dst[at+c] = Math.floor((top*(256-fy)+bottom*fy+32768)/65536);
  }
}

export function maskBounds(bands) {
  let x = Infinity, right = -Infinity;
  for (const band of bands) {
    x = Math.min(x,band.x);
    right = Math.max(right,band.x+band.w);
  }
  const y = bands[0].y;
  return {x,y,w:right-x,h:bands.at(-1).y+bands.at(-1).h-y};
}

// Follow remotion_animate/trig.rt and the integer divisions used by
// draw_rgba_transformed. Small errors in a step accumulate across a sprite.
function sineQ16(turn) {
  const angle = (turn%65536+65536)%65536;
  const x = angle%32768;
  const p = x*(32768-x);
  const magnitude = Math.trunc(16*p*65536/(5*32768*32768-4*p));
  return angle>=32768 ? -magnitude : magnitude;
}

function spriteTransform(op,sw,sh) {
  const angle = Math.trunc(Math.round(op.rotDeg ?? 0)*65536/360);
  const scale = Math.trunc(Math.round(op.scalePct ?? 100)*65536/100);
  if (scale<=16) return null;
  const inverse = Math.trunc(65536*65536/scale);
  const cos = sineQ16(angle+16384), sin = sineQ16(angle);
  const step = value=>Math.trunc(value*inverse/16777216);
  const extent = (w,h)=>Math.trunc(Math.trunc(((Math.floor(w/2)+1)*Math.abs(cos)+
    (Math.floor(h/2)+1)*Math.abs(sin))/65536)*scale/65536)+2;
  return {c:step(cos),s:step(sin),bw:extent(sw,sh),bh:extent(sh,sw)};
}

export function maskPixels(op,bands,box,src,{width:sw,height:sh}) {
  const dst = Buffer.alloc(box.w*box.h*4);
  const sprite = op.type==='sprite';
  const ppm = op.type==='img' && op.path.toLowerCase().endsWith('.ppm');
  const transform = sprite ? spriteTransform(op,sw,sh) : null;
  if (sprite && !transform) return dst;
  for (const band of bands) {
    for (let y=band.y;y<band.y+band.h;y++) {
      for (let x=band.x;x<band.x+band.w;x++) {
        const i = ((y-box.y)*box.w+x-box.x)*4;
        if (sprite) {
          const {c,s,bw,bh} = transform;
          const dx = x-op.cx, dy = y-op.cy;
          if (Math.abs(dx)>bw || Math.abs(dy)>bh) continue;
          const u = (dx*c+dy*s+(sw-1)*128)/256;
          const v = (dy*c-dx*s+(sh-1)*128)/256;
          if (u>=0 && v>=0 && u<=sw-1 && v<=sh-1) {
            interpolate(src,sw,sh,u,v,dst,i);
            dst[i+3] = Math.floor((dst[i+3]*(op.alpha ?? 255)+127)/255);
          }
          continue;
        }
        const dx = x-op.x, dy = y-op.y;
        if (ppm) {
          const u = clamp((dx+0.5)*sw/op.w-0.5,sw-1);
          const v = clamp((dy+0.5)*sh/op.h-0.5,sh-1);
          interpolate(src,sw,sh,u,v,dst,i);
          continue;
        }
        const sx = Math.floor(dx*sw/op.w), sy = Math.floor(dy*sh/op.h);
        dst.writeUInt32LE(src.readUInt32LE((sy*sw+sx)*4),i);
        if (op.type==='imgmask') {
          const a = Math.floor(dst[i+3]*op.alpha/255);
          dst[i+3] = Math.floor(a*coverage(dx,dy,op)/255);
        }
      }
    }
  }
  return dst;
}
