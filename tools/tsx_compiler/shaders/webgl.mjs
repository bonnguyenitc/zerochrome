// The native WebGL binding is deliberately isolated from the compiler and
// Skia dependency trees. Ordinary TSX files never load it.
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);
let binding;
export function shaderAvailable() {
  if (binding === undefined) {
    try {
      binding = require('@drawcall/webgl');
    } catch {
      binding = null;
    }
  }
  return binding !== null;
}

export const shaderSetup = 'Install the preview and shader packages with Node 22.13+ using ' +
  'npm ci --prefix tools/tsx_compiler/preview && npm ci --prefix tools/tsx_compiler/shaders';

// Use the pinned presentation factories for both option validation and the
// original WebGL programs. Only these built-in effects have been tested.
export const shaderNames = [
  'blurSlide','bookFlip','crossZoom','crosswarp','dissolve','dreamyZoom',
  'filmBurn','linearBlur','ripple','swap','zoomBlur','zoomInOut',
];

// The software renderer supports one live context per process. Each draw
// is synchronous. Reuse its program across frames, including random seeks,
// and release all native state when the effect or target size changes.
let active;
export function releaseShader() {
  if (!active) return;
  const {instance,canvas} = active;
  active = null;
  try {
    instance.cleanup();
  } finally {
    canvas.destroy();
  }
}

function program(factory,width,height) {
  if (active?.factory===factory && active.canvas.width===width && active.canvas.height===height) return active;
  releaseShader();
  const canvas = binding.createCanvas(width,height);
  // Only destroy a context we successfully acquired. A caller might
  // already own the process's WebGL context outside this renderer.
  const gl = canvas.getContext('webgl2',{premultipliedAlpha:true});
  try {
    const instance = factory(canvas,binding.ImageBitmap);
    active = {factory,instance,canvas,gl};
    return active;
  } catch (err) {
    canvas.destroy();
    throw err;
  }
}

export function drawShader({presentation,progress,length},width,height,outgoing,incoming) {
  const {shader,kind,props} = presentation;
  const {effects,effectsOutputSize,...passedProps} = props;
  // TransitionSeries sends the exiting scene as nextImage. These names
  // are reversed from the timeline's chronological order.
  if (!shaderAvailable()) throw new Error(shaderSetup);
  return drawWebGL(shader,kind+' transition',width,height,{
    nextImage:new binding.ImageBitmap(width,height,outgoing),
    prevImage:new binding.ImageBitmap(width,height,incoming),
    width,height,time:progress,pixelRatio:1,presentationDurationInFrames:length,passedProps,
  });
}

export function drawWebGL(factory,label,width,height,request) {
  if (!shaderAvailable()) throw new Error(shaderSetup);
  try {
    const {instance,canvas,gl} = program(factory,width,height);
    instance.draw(request);
    const bytes = canvas.readPixels();
    const error = gl.getError();
    if (error!==gl.NO_ERROR) throw new Error('WebGL error 0x'+error.toString(16));
    // Both Skia's raw surface and the shader target use premultiplied RGBA.
    // QOI and ImageData instead need straight color channels.
    const pixels = new Uint8ClampedArray(bytes.buffer,bytes.byteOffset,bytes.byteLength);
    for (let i=0;i<pixels.length;i+=4) {
      const a = pixels[i+3];
      if (a===255) continue;
      const scale = a ? 255/a : 0;
      pixels[i] *= scale;
      pixels[i+1] *= scale;
      pixels[i+2] *= scale;
    }
    return pixels;
  } catch (err) {
    releaseShader();
    throw new Error(label+' failed: '+err.message,{cause:err});
  }
}
