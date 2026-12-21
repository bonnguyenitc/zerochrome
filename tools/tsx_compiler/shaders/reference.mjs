// Independent reference runner. No ZeroChrome code, layout, Skia drawing or
// textures are shared with the render under test. Emit raw frames in order.
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import {createCanvas,ImageBitmap} from '@drawcall/webgl';
import {linearTiming} from '@remotion/transitions';

const require = createRequire(import.meta.url);
const {width,height,cases,frames} = JSON.parse(readFileSync(0,'utf8'));
const timing = linearTiming({durationInFrames:8});
const canvas = createCanvas(width,height);
const gl = canvas.getContext('webgl2',{premultipliedAlpha:true});
function bitmap(old) {
  const pixels = new Uint8Array(width*height*4);
  for (let y=0;y<height;y++) {
    for (let x=0;x<width;x++) {
      const rgb = old
        ? (x<32 && y<40 ? [231,196,91] : [25,63,132])
        : (x>=48 && y>=16 ? [98,217,183] : [195,55,81]);
      pixels.set([...rgb,255],(y*width+x)*4);
    }
  }
  return new ImageBitmap(width,height,pixels);
}
const nextImage = bitmap(true);
const prevImage = bitmap(false);
try {
  for (const [id,name,props] of cases) {
    const presentation = require('@remotion/transitions/'+id)[name](props);
    const instance = presentation.canvas(canvas);
    try {
      for (const frame of frames) {
        const time = timing.getProgress({frame:frame-4,fps:24});
        instance.draw({width,height,prevImage,nextImage,time,pixelRatio:1,
          presentationDurationInFrames:8,passedProps:presentation.props});
        const pixels = canvas.readPixels();
        if (gl.getError()!==gl.NO_ERROR) throw new Error(id+' reference draw failed');
        process.stdout.write(pixels);
      }
    } finally {
      instance.cleanup();
    }
  }
} finally {
  canvas.destroy();
}
