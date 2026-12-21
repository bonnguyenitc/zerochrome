// Keep effect imports lazy. The ESM-only factories live in the optional
// shader package, while custom 2D effects only need the preview package.
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import {canvasBinding} from '../preview/binding.mjs';
import {drawWebGL,shaderSetup} from './webgl.mjs';

const require = createRequire(import.meta.url);
const modules = new Map();
const builtins = new WeakSet();

export function effectPackage() {
  try {
    return require('@remotion/effects/package.json');
  } catch {
    return null;
  }
}

export function effectModule(spec) {
  if (modules.has(spec)) return modules.get(spec);
  const pkg = effectPackage();
  if (!pkg) throw new Error('Cannot load '+spec+'. '+shaderSetup);
  const sub = spec.replace(/^@remotion\/effects/,'.');
  if (!/^\.(?:\/[a-z0-9-]+)?$/.test(sub) || !Object.hasOwn(pkg.exports,sub)) {
    throw new Error('Unsupported effect module '+spec);
  }
  // The package exports an import entry but no require entry. Resolve
  // against its public ESM map before the synchronous TSX loader runs it.
  const exports = require(fileURLToPath(import.meta.resolve(spec)));
  const api = {__esModule:true};
  for (const [name,value] of Object.entries(exports)) {
    api[name] = typeof value!=='function' ? value : (...args)=>{
      const descriptor = value(...args);
      if (descriptor?.definition) builtins.add(descriptor.definition);
      return descriptor;
    };
  }
  modules.set(spec,api);
  return api;
}

export function enabledEffects(effects) {
  if (effects==null) return [];
  if (!Array.isArray(effects)) throw new Error('effects must be an array');
  return effects.filter((effect,i)=>{
    if (!effect?.definition || !effect.params || typeof effect.definition.apply!=='function') {
      throw new Error('Invalid effects['+i+']. Use a Remotion effect factory');
    }
    return !effect.params.disabled;
  });
}

export function synchronous(result,name) {
  if (result?.then) {
    Promise.resolve(result).catch(()=>{});
    throw new Error(name+' must be synchronous in Tier A');
  }
  return result;
}

const ownerDocument = {
  createElement(tag) {
    if (tag!=='canvas') throw new Error('Effect requested a DOM element: '+tag);
    return canvasBinding().createCanvas(1,1);
  },
};

// Only synchronous calls into installed Remotion programs receive a
// temporary canvas factory for color parsing. Never leave a document in
// scope for rendering the TSX tree or for subsequent requests.
function withCanvasFactory(run) {
  if ('document' in globalThis) return run();
  Object.defineProperty(globalThis,'document',{value:ownerDocument,configurable:true});
  try {
    return run();
  } finally {
    delete globalThis.document;
  }
}

// Remotion's single-pass shaders query their canvas for the unpadded
// content area. Its own chain runner is asynchronous. Supply that same
// answer for this one synchronous draw, delegating all other queries.
let effectInternals;
function withContentRect(target,contentRect,draw) {
  if (!contentRect.x && !contentRect.y) return draw();
  effectInternals ??= require(fileURLToPath(import.meta.resolve('remotion'))).Internals;
  const read = effectInternals.getEffectChainLink;
  const link = {contentRect,final:true,precise:null,check:null};
  effectInternals.getEffectChainLink = canvas=>canvas===target ? link : read(canvas);
  try {
    return draw();
  } finally {
    effectInternals.getEffectChainLink = read;
  }
}

function installUploads(gl,ImageBitmap) {
  const upload = gl.texImage2D.bind(gl);
  gl.texImage2D = (...args)=>{
    const image = args.at(-1);
    if (image?.getContext && typeof image.data==='function') {
      // ImageBitmap ignores WebGL's UNPACK flags. Skia already supplies
      // premultiplied RGBA, so only translate the row order when requested.
      const {width,height} = image;
      const raw = image.data();
      let bytes = raw;
      if (gl.getParameter(gl.UNPACK_FLIP_Y_WEBGL)) {
        bytes = Buffer.allocUnsafe(raw.byteLength);
        const stride = width*4;
        for (let y=0;y<height;y++) raw.copy(bytes,(height-1-y)*stride,y*stride,(y+1)*stride);
      }
      args[args.length-1] = new ImageBitmap(width,height,bytes);
    }
    // Outline initializes a transparent one-pixel texture with a typed
    // array. The software binding cannot premultiply ArrayBufferView data.
    if (ArrayBuffer.isView(image) && gl.getParameter(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL)) {
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,false);
      try { return upload(...args); }
      finally { gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,true); }
    }
    return upload(...args);
  };
}

function effectProgram(canvas,ImageBitmap) {
  const gl = canvas.getContext('webgl2');
  canvas.ownerDocument = ownerDocument;
  installUploads(gl,ImageBitmap);
  const states = new Map();
  // Multi-pass effects retain intermediate textures. Keep the working set
  // bounded even when a timeline alternates many different effects.
  const limit = Math.max(1,Math.min(6,Math.floor(8000000/(canvas.width*canvas.height))));
  const evict = impl=>{
    const state = states.get(impl);
    states.delete(impl);
    impl.cleanup(state);
  };
  return {
    draw({implementation,params}) {
      gl.bindFramebuffer(gl.FRAMEBUFFER,null);
      gl.bindVertexArray(null);
      gl.activeTexture(gl.TEXTURE0);
      gl.disable(gl.BLEND);
      gl.disable(gl.SCISSOR_TEST);
      gl.disable(gl.DEPTH_TEST);
      gl.colorMask(true,true,true,true);
      gl.viewport(0,0,canvas.width,canvas.height);
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,false);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,false);
      if (!states.has(implementation)) {
        if (states.size>=limit) evict(states.keys().next().value);
        states.set(implementation,withCanvasFactory(()=>implementation.setup(canvas)));
      }
      withCanvasFactory(()=>withContentRect(canvas,params.contentRect,()=>
        implementation.apply({...params,target:canvas,state:states.get(implementation),flipSourceY:true})));
    },
    cleanup() {
      for (const impl of states.keys()) evict(impl);
    },
  };
}

export function checkSurface(width,height) {
  if (![width,height].every(n=>Number.isSafeInteger(n) && n>0) || width*height>16*1024*1024) {
    throw new Error('Invalid effects surface. Use positive integer dimensions up to 16 megapixels');
  }
}

export function applyEffects(source,effects,size,contentRect) {
  const {width:outputWidth,height:outputHeight} = source;
  const {width,height} = size ?? source;
  checkSurface(width,height);
  const {createCanvas,ImageData} = canvasBinding();
  const resized = width!==outputWidth || height!==outputHeight;
  const scale = (canvas,w,h)=>{
    const result = createCanvas(w,h);
    result.getContext('2d').drawImage(canvas,0,0,w,h);
    return result;
  };
  let current = resized ? scale(source,width,height) : source;
  for (const {definition,params} of effects) {
    const input = {source:current,width,height,outputWidth,outputHeight,params,gpuDevice:null,
      contentRect:contentRect ?? {x:0,y:0,width,height}};
    const builtin = builtins.has(definition);
    const webgl = builtin && definition.implementations?.webgl2;
    const target = createCanvas(width,height);
    if (webgl) {
      const pixels = drawWebGL(effectProgram,definition.type,width,height,{implementation:webgl,params:input});
      target.getContext('2d').putImageData(new ImageData(pixels,width,height),0,0);
    } else {
      const impl = definition.implementations?.['2d'] ?? (definition.backend==='2d' ? definition : null);
      if (!impl) throw new Error('Unsupported effects backend for '+definition.type+'. Use a synchronous 2D effect');
      const state = synchronous(impl.setup(target),'Effect setup');
      try {
        synchronous(impl.apply({...input,target,state,flipSourceY:false}),'Effect application');
      } finally {
        synchronous(impl.cleanup(state),'Effect cleanup');
      }
    }
    current = target;
  }
  return resized ? scale(current,outputWidth,outputHeight) : current;
}
