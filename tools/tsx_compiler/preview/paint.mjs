// Skia rasterizer for previews and the source textures of 3D transitions.
// Native-only primitives fail loudly if they are inside a projected layer.
import fs from 'node:fs';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {canvasBinding} from './binding.mjs';
import {probeImageSize} from '../src/assets.mjs';

const color = ([r,g,b,a=255]) => 'rgba('+[r,g,b,a/255].join(',')+')';
const tau = 2*Math.PI;
const capacity = 96*1024*1024;

// FFmpeg decodes QOI pictures and PPM movie frames. Share repeat pictures,
// evicting the oldest ones by decoded byte size as the timeline advances.
function imageCache() {
  const {createCanvas,ImageData} = canvasBinding();
  const cache = new Map();
  let bytes = 0;
  return file => {
    const stat = fs.statSync(file);
    const key = JSON.stringify([file,stat.mtimeMs,stat.size]);
    const hit = cache.get(key);
    if (hit) {
      cache.delete(key);
      cache.set(key,hit);
      return hit.canvas;
    }
    const size = probeImageSize(file);
    if (!size || !(size.width>0 && size.height>0)) throw new Error('Cannot read image dimensions for '+file);
    const {width,height} = size;
    const length = width*height*4;
    if (length>256*1024*1024) throw new Error('Picture exceeds preview decode limit of 256 MiB');
    while (cache.size && (bytes+length>capacity || cache.size>=64)) {
      const oldest = cache.keys().next().value;
      bytes -= cache.get(oldest).length;
      cache.delete(oldest);
    }
    const data = execFileSync('ffmpeg',['-nostdin','-v','error','-i',file,'-frames:v','1',
      '-pix_fmt','rgba','-f','rawvideo','-'],{maxBuffer:length+1024*1024});
    if (data.length!==length) throw new Error('Incomplete image data in '+file);
    const canvas = createCanvas(width,height);
    const pixels = new Uint8ClampedArray(data.buffer,data.byteOffset,data.length);
    canvas.getContext('2d').putImageData(new ImageData(pixels,width,height),0,0);
    if (length<=capacity) {
      cache.set(key,{canvas,length});
      bytes += length;
    }
    return canvas;
  };
}

function picture(ctx,op,image) {
  ctx.save();
  ctx.globalAlpha = (op.alpha ?? 255)/255;
  if (op.type==='sprite') {
    ctx.translate(op.cx,op.cy);
    ctx.rotate((op.rotDeg ?? 0)*Math.PI/180);
    const scale = (op.scalePct ?? 100)/100;
    ctx.scale(scale,scale);
    ctx.drawImage(image,-image.width/2,-image.height/2);
  } else {
    const {x,y,w,h} = op;
    if (op.type==='imgmask') {
      ctx.beginPath();
      if (op.mask===1) ctx.arc(x+w/2,y+h/2,Math.min(w,h)/2,0,tau);
      else ctx.roundRect(x,y,w,h,op.mask);
      ctx.clip();
    }
    ctx.imageSmoothingEnabled = !op.pixels && op.path.toLowerCase().endsWith('.ppm');
    ctx.drawImage(image,x,y,w,h);
  }
  ctx.restore();
}

function star(ctx,op) {
  const count = 2*op.pts;
  ctx.beginPath();
  for (let i=0;i<count;i++) {
    const radius = i%2 ? op.innerR : op.outerR;
    const angle = tau*i/count+(op.rot-90)*Math.PI/180;
    ctx.lineTo(op.cx+radius*Math.cos(angle),op.cy+radius*Math.sin(angle));
  }
  ctx.closePath();
  ctx.fill();
}

function blur(ctx,op,canvas) {
  // Copy before painting to avoid feeding the filtered region into itself.
  const back = canvasBinding().createCanvas(canvas.width,canvas.height);
  back.getContext('2d').drawImage(canvas,0,0);
  ctx.save();
  ctx.beginPath();
  ctx.rect(op.x,op.y,op.w,op.h);
  ctx.clip();
  ctx.filter = 'blur('+op.radius+'px)';
  ctx.drawImage(back,0,0);
  ctx.restore();
}

export function createPainter(width,height) {
  const {createCanvas,GlobalFonts,ImageData} = canvasBinding();
  let plane;
  const canvas = createCanvas(width,height);
  const ctx = canvas.getContext('2d');
  const image = imageCache();
  const fonts = new Map();
  return ir=>{
    if (ir.width!==width || ir.height!==height) throw new Error('Preview canvas size changed within a composition');
    ctx.clearRect(0,0,width,height);
    ctx.save();
    try {
      for (const op of ir.ops) {
        if (op.color) ctx.fillStyle = color(op.color);
        switch (op.type) {
          case 'clip':
          case 'unclip':
            // Each IR clip replaces the previous box. Layout has already
            // intersected ancestor boxes and emits the restoration explicitly.
            ctx.restore();
            ctx.save();
            if (op.type==='clip') {
              ctx.beginPath();
              ctx.rect(op.x,op.y,op.w,op.h);
              ctx.clip();
            }
            break;
          case 'bg': {
            const gradient = ctx.createLinearGradient(0,0,0,height);
            gradient.addColorStop(0,color(op.top));
            gradient.addColorStop(1,color(op.bottom));
            ctx.fillStyle = gradient;
            ctx.fillRect(0,0,width,height);
            break;
          }
          case 'rect':
            if (op.radius>0) {
              ctx.beginPath();
              ctx.roundRect(op.x,op.y,op.w,op.h,op.radius);
              ctx.fill();
            } else ctx.fillRect(op.x,op.y,op.w,op.h);
            break;
          case 'glow': {
            if (!(op.radius>0)) break;
            const glow = ctx.createRadialGradient(op.cx,op.cy,0,op.cx,op.cy,op.radius);
            glow.addColorStop(0,color(op.color));
            glow.addColorStop(1,color([...op.color.slice(0,3),0]));
            ctx.fillStyle = glow;
            ctx.fillRect(op.cx-op.radius,op.cy-op.radius,op.radius*2,op.radius*2);
            break;
          }
          case 'circle':
          case 'ring':
            ctx.beginPath();
            ctx.arc(op.cx,op.cy,op.r ?? op.outerR,0,tau);
            if (op.innerR>0) {
              ctx.moveTo(op.cx+op.innerR,op.cy);
              ctx.arc(op.cx,op.cy,op.innerR,0,tau,true);
            }
            ctx.fill();
            break;
          case 'img':
          case 'imgmask':
          case 'sprite':
            if (op.pixels) {
              const w = op.pixelWidth ?? width, h = op.pixelHeight ?? height;
              if (plane?.width!==w || plane.height!==h) plane = createCanvas(w,h);
              plane.getContext('2d').putImageData(new ImageData(op.pixels,w,h),0,0);
              picture(ctx,op,plane);
            } else picture(ctx,op,image(op.path));
            break;
          case 'ttftext':
          case 'text': {
            const ttf = op.type==='ttftext';
            let font = 'monospace';
            if (ttf) {
              const file = ir.fonts?.find(f=>f.id===op.fontId)?.path;
              if (!file) throw new Error('Missing preview font '+op.fontId);
              if (!fonts.has(file)) {
                const name = 'ZeroChrome'+createHash('sha256').update(file).digest('hex').slice(0,16);
                if (!GlobalFonts.registerFromPath(file,name)) throw new Error('Cannot load font '+file);
                fonts.set(file,name);
              }
              font = fonts.get(file);
            }
            ctx.font = op.sizePx+'px '+font;
            ctx.textAlign = ttf ? ['left','center','right'][op.align] : 'center';
            ctx.textBaseline = 'top';
            ctx.fillText(op.text,ttf ? op.x : op.cx,op.y);
            break;
          }
          case 'star': star(ctx,op); break;
          case 'blur': blur(ctx,op,canvas); break;
          default: throw new Error('Preview does not support '+op.type+' at frame '+ir.frame+'. Use the native renderer.');
        }
      }
    } finally {
      ctx.restore();
    }
    return canvas;
  };
}
