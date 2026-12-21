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

export function effectLayer(node,geom,{capture,frame,fonts,assets,inlinePlanes,alpha}) {
  const p = node.props;
  const effects = enabledEffects(p.effects);
  const crop = [p.cropLeft??0,p.cropRight??0,p.cropTop??0,p.cropBottom??0];
  if (node.tag!=='rattle-capture' && !effects.length && !p.onCanvasUpdated && !crop.some(Boolean)) return null;
  if (!crop.every(n=>Number.isFinite(n) && n>=0 && n<=1)) throw new Error('Canvas crop values must be ratios between 0 and 1');
  const {w,h} = node;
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
  const ops = capture(source,pad,density);
  // The layer painter is pooled. Never hand its backing store to a
  // callback which can retain, resize or change the context for later frames.
  const painted = paintLayer(ops,source,frame,fonts,assets);
  const input = canvasBinding().createCanvas(sw,sh);
  input.getContext('2d').drawImage(painted,0,0);
  let output = customPaint(input,p,w,h);
  if (effects.length) output = applyEffects(output,effects,{width,height},contentRect);
  synchronous(p.onCanvasUpdated?.(output),'onCanvasUpdated');
  const ctx = output.getContext('2d');
  if (crop.some(Boolean)) {
    const [left,right,top,bottom] = crop;
    ctx.clearRect(0,0,sw*left,sh);
    ctx.clearRect(sw*(1-right),0,sw*right,sh);
    ctx.clearRect(0,0,sw,sh*top);
    ctx.clearRect(0,sh*(1-bottom),sw,sh*bottom);
  }
  const pixels = ctx.getImageData(0,0,sw,sh).data;
  const op = assets.projectedImage(sw,sh,pixels,inlinePlanes);
  return Object.assign(op,{x:Math.round(geom.bbox.x-pad*geom.sx),y:Math.round(geom.bbox.y-pad*geom.sy),
    w:Math.max(1,Math.round(geom.bbox.w+2*pad*geom.sx)),h:Math.max(1,Math.round(geom.bbox.h+2*pad*geom.sy)),alpha});
}
