import {execFileSync,spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import {pipeline} from 'node:stream/promises';
import {assembleAudio} from '../src/audio_timeline.mjs';
import {RenderOutput,artifactBytes} from '../src/artifacts.mjs';
import {createPainter} from './paint.mjs';
import {canvasBinding} from './binding.mjs';
import formats from '../../../packages/renderer/preview_formats.js';

// The Skia binding runs on the Node host. Keep Windows drive paths intact
// instead of translating them to the Linux paths used by the Rattle binary.
export function previewDefaults(platform=process.platform) {
  const options = {wslPaths:false};
  if (platform==='darwin') {
    const dir = '/System/Library/Fonts/Supplemental';
    options.fonts = {
      sans: dir+'/Arial.ttf', sansBold: dir+'/Arial Bold.ttf',
      mono: dir+'/Courier New.ttf', monoBold: dir+'/Courier New Bold.ttf',
    };
  }
  return options;
}

async function encode(args,frames) {
  const proc = spawn('ffmpeg',['-nostdin','-v','error','-y',...args],{stdio:['pipe','ignore','pipe']});
  let stderr = '';
  proc.stderr.on('data',chunk=>{stderr = (stderr+chunk).slice(-3000);});
  let spawnError;
  proc.on('error',error=>{spawnError = error;});
  const done = new Promise(resolve=>proc.once('close',code=>resolve(code)));
  let feedError;
  try {
    await pipeline(frames,proc.stdin);
  } catch (error) {
    feedError = error;
    proc.kill();
  }
  const code = await done;
  if (spawnError) throw spawnError;
  if (feedError && feedError.code!=='EPIPE') throw feedError;
  if (code!==0 || feedError) throw new Error('Preview encoding failed. '+stderr.trim());
}

// Frame windows, gain curves, embedded audio and loop points are resolved
// only once by the same compiler path used by the native mixer.
function mux(video,destination,tracks,start,end,fps,audio) {
  const args = ['-nostdin','-v','error','-y','-i',video];
  const filters = [];
  const sample = frame=>Math.round(frame*44100/fps);
  for (const [i,t] of tracks.entries()) {
    if (t.type!=='audio_file' || t.pan!==50) throw new Error('Unsupported preview audio directive '+t.type);
    args.push('-i',t.path);
    filters.push('['+(i+1)+':a]atrim=start_sample='+sample(t.trim)+':end_sample='+sample(t.trim+t.dur)+
      ',asetpts=PTS-STARTPTS,volume='+(t.volume/100)+',adelay='+sample(t.start-start)+'S:all=1[a'+i+']');
  }
  const inputs = tracks.map((_,i)=>'[a'+i+']').join('');
  filters.push(inputs+'amix=inputs='+tracks.length+':normalize=0,apad,atrim=end_sample='+sample(end-start)+'[mix]');
  args.push('-filter_complex',filters.join(';'),'-map','0:v:0','-map','[mix]','-c:v','copy',
    '-c:a',audio==='opus'?'libopus':audio);
  if (audio!=='pcm_s16le') args.push('-b:a','160k');
  args.push(...formats.containerArgs(destination),destination);
  execFileSync('ffmpeg',args,{stdio:['ignore','ignore','pipe']});
}

export async function renderPreview({session,comp,props={},out,start=0,end,muted=false,delayRenderTimeoutMs,
  codec,crf,pixelFormat,quality,scale,onProgress,checkCancelled,sequence=false,
  still=!sequence && !!formats.imageType(out)}) {
  const {fps,durationInFrames} = comp;
  const {width,height} = formats.outputSize(comp.width,comp.height,scale);
  const imageFormat = still ? formats.stillFormat(out) : null;
  if (still || sequence) {
    if (codec!=null || crf!=null || pixelFormat!=null) throw new Error('codec, crf and pixelFormat are for video output');
  }
  if (!still && quality!=null) throw new Error('quality is only supported for JPEG or WebP');
  const imageQuality = still ? formats.imageQuality(imageFormat,quality) : null;
  const movie = still || sequence ? null : formats.videoFormat(out,codec);
  const plan = movie && formats.videoPlan({...movie,width,height,crf,pixelFormat});
  end ??= still ? start+1 : durationInFrames;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start<0 || start>=end ||
      (end>durationInFrames && !(still && comp.isStill)) || (still && end!==start+1)) {
    throw new Error('Invalid preview frame range ['+start+','+end+') outside composition '+comp.id);
  }
  checkCancelled?.();
  const paint = createPainter(comp.width,comp.height);
  const scaled = width!==comp.width || height!==comp.height ? canvasBinding().createCanvas(width,height) : null;
  const ctx = scaled?.getContext('2d');
  if (ctx) ctx.imageSmoothingQuality='high';
  const output = new RenderOutput(out);
  const warnings = new Set();
  const audioEvents = [];
  let barrierWaitMs = 0;
  let attempts = 1;
  let stillInfo;
  let encodedFormat;
  const draw = async f=>{
    checkCancelled?.();
    const ir = await session.renderSceneIRAsync(f,comp,props,{
      muted:muted || still || sequence,delayRenderTimeoutMs,audioEvents,inlinePlanes:true,
    });
    checkCancelled?.();
    for (const w of ir.warnings) warnings.add(w);
    barrierWaitMs += ir.barrierWaitMs || 0;
    attempts = Math.max(attempts,ir.attempts || 1);
    const canvas = paint(ir);
    output.writeArtifacts(ir.artifacts,artifact=>artifactBytes(artifact,format=>canvas.toBuffer('image/'+format)));
    // A thumbnail artifact always describes the original composition frame.
    if (scaled) {
      ctx.clearRect(0,0,width,height);
      ctx.drawImage(canvas,0,0,width,height);
      return scaled;
    }
    return canvas;
  };
  const {dir,media:staged} = output;
  let audio = false;
  try {
    let sequenceBytes = 0;
    if (sequence) {
      // One session, font registry, painter and decode cache for the whole range.
      fs.mkdirSync(staged);
      for (let f=start;f<end;f++) {
        const png = (await draw(f)).toBuffer('image/png');
        fs.writeFileSync(path.join(staged,'frame-'+String(f-start).padStart(5,'0')+'.png'),png);
        sequenceBytes += png.length;
        if (f+1<end) onProgress?.(f+1-start,end-start);
      }
    } else if (still) {
      const canvas = await draw(start);
      const bytes = imageFormat==='png' ? canvas.toBuffer('image/png') : canvas.toBuffer('image/'+imageFormat,imageQuality);
      fs.writeFileSync(staged,bytes);
      stillInfo = {frame:start,isStill:!!comp.isStill,imageFormat};
      if (imageFormat==='png') {
        const digest = data=>createHash('sha256').update(data).digest('hex');
        // canvas.data() holds premultiplied channels. PNG decoders return straight RGBA.
        const pixels = canvas.getContext('2d').getImageData(0,0,width,height).data;
        Object.assign(stillInfo,{raw_pixel_format:'rgba',raw_sha256:digest(pixels),
          png_bytes:bytes.length,png_sha256:digest(bytes)});
      }
    } else {
      const video = path.join(dir,'silent'+movie.extension);
      async function* frames() {
        for (let f=start;f<end;f++) {
          // Skia reuses the canvas while FFmpeg consumes the preceding frame.
          yield Buffer.from((await draw(f)).data());
          if (f+1<end) onProgress?.(f+1-start,end-start);
        }
      }
      await encode(['-f','rawvideo','-pixel_format','rgba','-video_size',width+'x'+height,
        '-framerate',String(fps),'-i','pipe:0','-an',...plan.args,...formats.containerArgs(video),video],frames());
      checkCancelled?.();
      const tracks = assembleAudio(audioEvents,fps,session.assets.cacheDir);
      audio = tracks.length>0;
      if (audio) mux(video,staged,tracks,start,end,fps,plan.audio);
      else fs.renameSync(video,staged);
      encodedFormat = formats.verifyVideo(staged,width,height,end-start,audio,plan);
    }
    const bytes = sequence ? sequenceBytes : fs.statSync(staged).size;
    if (!bytes) throw new Error('Preview output is empty');
    checkCancelled?.();
    const files = output.publish({sequence,frames:end-start});
    return {ok:true,engine:'skia-preview',comp:comp.id,out,width,height,fps,start,frames:end-start,audio,bytes,
      barrierWaitMs,attempts,...stillInfo,...(movie ? {codec:movie.codec,pixelFormat:encodedFormat} : {}),
      ...files,warnings:[...warnings]};
  } finally {
    output.close();
  }
}
