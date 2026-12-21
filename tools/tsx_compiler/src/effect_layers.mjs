// Turn one already-laid-out subtree into a transparent source. Local clocks,
// assets and audio were resolved by the ordinary TSX pipeline before this pass.
import {canvasBinding} from '../preview/binding.mjs';
import {applyEffects,checkSurface,enabledEffects,synchronous} from '../shaders/effects.mjs';
import {paintLayer} from './project.mjs';

function customPaint(source,props,width,height) {
  const {onInit,onPaint,pixelDensity} = props;
  if (!onInit && !onPaint) return source;
  const canvas = canvasBinding().createCanvas(source.width,source.height);
  const ctx = canvas.getContext('2d');
  const element = {clientWidth:width,clientHeight:height,style:{}};
  ctx.drawElementImage = (image,...args)=>{
    if (typeof args.at(-1)==='object') args.pop();
    if (args.length===6) args.push(args[2],args[3]);
    ctx.drawImage(image===element ? source : image,...args);
    return ctx.getTransform();
  };
  const params = {canvas,element,elementImage:source,pixelDensity};
  const cleanup = synchronous(onInit?.(params),'onInit');
  if (onInit && typeof cleanup!=='function') throw new Error('onInit must return a cleanup function');
  try {
    if (onPaint) synchronous(onPaint(params),'onPaint');
    else ctx.drawImage(source,0,0);
  } finally {
    synchronous(cleanup?.(),'onInit cleanup');
  }
  return canvas;
}

// A captured layer must keep its own background. Promoting it to the
// scene background would reveal the original color through cleared pixels.
export function needsEffectLayer({tag,props:p}) {
  return tag==='rattle-capture' || (p && (p.effects?.some(e=>!e.params.disabled) || p.onCanvasUpdated ||
    (p.cropLeft??0)!==0 || (p.cropRight??0)!==0 || (p.cropTop??0)!==0 || (p.cropBottom??0)!==0));
}

export function effectLayer(node,geom,{capture,frame,fonts,assets,inlinePlanes,alpha}) {
  const p = node.props;
  const effects = enabledEffects(p.effects);
  const crop = [p.cropLeft??0,p.cropRight??0,p.cropTop??0,p.cropBottom??0];
  if (!crop.every(n=>Number.isFinite(n) && n>=0 && n<=1)) throw new Error('Canvas crop values must be ratios between 0 and 1');
  if (node.tag!=='rattle-capture' && !effects.length && !p.onCanvasUpdated && !crop.some(Boolean)) return null;
  const w = p.captureWidth ?? node.w, h = p.captureHeight ?? node.h;
  const pad = p.growBounds ?? 0;
  const density = p.pixelDensity ?? 1;
  const sw = Math.max(1,Math.round((w+2*pad)*density));
  const sh = Math.max(1,Math.round((h+2*pad)*density));
  checkSurface(sw,sh);
  const rawSize = p.effectsOutputSize;
  if (rawSize!=null) checkSurface(rawSize.width,rawSize.height);
  const width = rawSize ? Math.ceil(rawSize.width*(w+2*pad)/w) : sw;
  const height = rawSize ? Math.ceil(rawSize.height*(h+2*pad)/h) : sh;
  checkSurface(width,height);
  const x = pad*width/(w+2*pad), y = pad*height/(h+2*pad);
  const contentRect = {x,y,width:width-2*x,height:height-2*y};
  const source = {width:sw,height:sh,clipStack:[]};
  const ops = capture(source,pad,density,w,h);
  // The layer painter is pooled. Never hand its backing store to a
  // callback which can retain, resize or change the context for later frames.
  const painted = paintLayer(ops,source,frame,fonts,assets);
  const input = canvasBinding().createCanvas(sw,sh);
  input.getContext('2d').drawImage(painted,0,0);
  let output = customPaint(input,p,w,h);
  if (effects.length) output = applyEffects(output,effects,{width,height},contentRect);
  synchronous(p.onCanvasUpdated?.(output),'onCanvasUpdated');
  const pixels = output.getContext('2d').getImageData(0,0,sw,sh).data;
  if (crop.some(Boolean)) {
    // Apply the crop in output pixels. A callback can leave a transform or
    // clipping path on the canvas, which must not move the crop itself.
    const [left,right,top,bottom] = crop;
    const stride = sw*4;
    const first = Math.round(sh*top), end = Math.round(sh*(1-bottom));
    pixels.fill(0,0,first*stride);
    pixels.fill(0,end*stride);
    for (let row=first; row<end; row++) {
      const start = row*stride;
      if (left) pixels.fill(0,start,start+Math.round(sw*left)*4);
      if (right) pixels.fill(0,start+Math.round(sw*(1-right))*4,start+stride);
    }
  }
  const op = assets.projectedImage(sw,sh,pixels,inlinePlanes);
  const dx = pad*geom.bbox.w/w, dy = pad*geom.bbox.h/h;
  return Object.assign(op,{x:Math.round(geom.bbox.x-dx),y:Math.round(geom.bbox.y-dy),
    w:Math.max(1,Math.round(geom.bbox.w+2*dx)),h:Math.max(1,Math.round(geom.bbox.h+2*dy)),alpha});
}
