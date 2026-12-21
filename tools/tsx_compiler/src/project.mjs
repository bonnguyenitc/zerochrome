// Project one independently painted face. The compiler can use the same QOI
// image for a native scene, a nested clip, and a browser-free preview.
import {createPainter} from '../preview/paint.mjs';

const painters = new WeakMap();

export function faceTransform({kind,entering,direction,perspective,progress,pivot,showBack},box) {
  const vertical = direction==='from-top' || direction==='from-bottom';
  const length = vertical ? box.h : box.w;
  const base = vertical ? box.y : box.x;
  const other = vertical ? box.x : box.y;
  const breadth = vertical ? box.w : box.h;
  const sign = direction==='from-right' || direction==='from-bottom' ? 1 : -1;
  const remaining = (entering ? 1 : 0)-progress;
  const cube = kind==='cube';
  const angle = sign*remaining*(cube ? Math.PI/2 : Math.PI);
  // A flip hinges through the center. The two cube faces instead meet at
  // one moving edge. Both axes use increasing screen coordinates here.
  const center = base+length/2;
  const hinge = cube ? center+(entering ? -1 : 1)*sign*length/2 : base+(pivot ?? length/2);
  const offset = hinge-center+(cube ? remaining*sign*length : 0);
  const cosine = Math.cos(angle);
  const depth = -Math.sin(angle)/perspective;
  const determinant = cosine+offset*depth;
  return {vertical,base,length,other,breadth,center,hinge,offset,cosine,depth,determinant,showBack};
}

const visible = t=>(t.showBack ? Math.abs(t.determinant) : t.determinant)>1e-10;

// Inverse-map pixel centers into the source texture. The perspective
// denominator is constant down a screen column (row for vertical motion).
// Skia's canvas.data() is premultiplied. Interpolate those values first,
// then unpremultiply once for the straight-alpha QOI texture.
export function projectPixels(source,width,height,transform,srcWidth=width,srcHeight=height) {
  const {vertical,base,length,other,breadth,center,hinge,offset,cosine,depth,determinant} = transform;
  const pixels = new Uint8ClampedArray(width*height*4);
  if (!visible(transform)) return pixels;
  const along = vertical ? height : width;
  const across = vertical ? width : height;
  const srcAlong = vertical ? srcHeight : srcWidth;
  const srcAcross = vertical ? srcWidth : srcHeight;
  const stride = vertical ? 4*srcWidth : 4;
  const crossStride = vertical ? 4 : 4*srcWidth;
  const outStride = vertical ? 4*width : 4;
  const outCrossStride = vertical ? 4 : 4*width;
  const mid = other+breadth/2;
  if (!(length>0 && breadth>0)) return pixels;
  const scaleU = srcAlong/length;
  const scaleV = srcAcross/breadth;
  for (let i=0;i<along;i++) {
    const q = i+0.5-center;
    const divisor = cosine+q*depth;
    if (divisor*determinant<=0) continue;
    const src = hinge+(q-offset)/divisor;
    if (src<base || src>=base+length) continue;
    const w = determinant/divisor;
    const start = Math.max(0,Math.ceil(mid-breadth/2/w-0.5));
    const end = Math.min(across,Math.ceil(mid+breadth/2/w-0.5));
    const u = Math.max(0,Math.min(srcAlong-1,(src-base)*scaleU-0.5));
    const u0 = Math.floor(u);
    const fx = u-u0;
    const step = u0===srcAlong-1 ? 0 : stride;
    for (let j=start;j<end;j++) {
      const v = Math.max(0,Math.min(srcAcross-1,((j+0.5-mid)*w+breadth/2)*scaleV-0.5));
      const v0 = Math.floor(v);
      const fy = v-v0;
      const a = u0*stride+v0*crossStride;
      const b = a+step;
      const c = a+(v0===srcAcross-1 ? 0 : crossStride);
      const d = c+step;
      const wa = (1-fx)*(1-fy), wb = fx*(1-fy), wc = (1-fx)*fy, wd = fx*fy;
      const alpha = source[a+3]*wa + source[b+3]*wb + source[c+3]*wc + source[d+3]*wd;
      if (alpha<0.5) continue;
      const target = i*outStride+j*outCrossStride;
      pixels[target+3] = alpha;
      const unpremultiply = 255/alpha;
      for (let k=0;k<3;k++) {
        pixels[target+k] = (source[a+k]*wa + source[b+k]*wb + source[c+k]*wc + source[d+k]*wd)*unpremultiply;
      }
    }
  }
  return pixels;
}

export function projectLayers(ops,first,face,box,{width,height,source,frame,fonts,assets,inlinePlanes}) {
  if (first===ops.length) return;
  const transform = faceTransform(face,box);
  if (!visible(transform) || !box.w || !box.h) {
    ops.length = first;
    return;
  }
  if (width*height>16*1024*1024) throw new Error('3D transition layer exceeds 16 megapixels');
  const layer = paintLayer(ops.splice(first),source,frame,fonts,assets);
  const pixels = projectPixels(layer.data(),width,height,transform,source.width,source.height);
  ops.push(assets.projectedImage(width,height,pixels,inlinePlanes));
}

export function paintLayer(ops,source,frame,fonts,assets) {
  // Keep one source surface per compiler session and reuse it between
  // frames and sides. A session may switch between composition dimensions.
  const {width:sw,height:sh} = source;
  let surface = painters.get(assets);
  if (!surface || surface.width!==sw || surface.height!==sh) {
    surface = {width:sw,height:sh,paint:createPainter(sw,sh)};
    painters.set(assets,surface);
  }
  return surface.paint({ops,width:sw,height:sh,frame,fonts:fonts?.declarations({host:true})});
}
