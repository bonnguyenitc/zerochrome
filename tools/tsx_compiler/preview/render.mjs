import {execFileSync,spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import {pipeline} from 'node:stream/promises';
import {assembleAudio} from '../src/audio_timeline.mjs';
import {RenderOutput,artifactBytes} from '../src/artifacts.mjs';
import {createPainter} from './paint.mjs';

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
function mux(video,destination,tracks,start,end,fps,webm) {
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
    '-c:a',webm?'libopus':'aac','-b:a','160k',destination);
  execFileSync('ffmpeg',args,{stdio:['ignore','ignore','pipe']});
}

function verify(file,width,height,count,audio) {
  const metadata = JSON.parse(execFileSync('ffprobe',['-v','error','-count_packets','-show_entries',
    'stream=codec_type,nb_read_packets,width,height','-of','json',file],{encoding:'utf8'}));
  const video = metadata.streams.find(s=>s.codec_type==='video');
  const hasAudio = metadata.streams.some(s=>s.codec_type==='audio' && Number(s.nb_read_packets)>0);
  if (video?.width!==width || video.height!==height || Number(video.nb_read_packets)!==count || hasAudio!==audio) {
    throw new Error('Incomplete preview. Check FFmpeg output and available disk space.');
  }
}

export async function renderPreview({session,comp,props={},out,start=0,end,muted=false,delayRenderTimeoutMs,
  crf,onProgress,checkCancelled,sequence=false}) {
  const ext = path.extname(out).toLowerCase();
  const still = !sequence && ext==='.png';
  const webm = ext==='.webm';
  if (!sequence && !still && !webm && ext!=='.mp4') throw new Error('Preview output must end in .png, .mp4 or .webm');
  const {width,height,fps,durationInFrames} = comp;
  end ??= still ? start+1 : durationInFrames;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start<0 || start>=end ||
      (end>durationInFrames && !(still && comp.isStill)) || (still && end!==start+1)) {
    throw new Error('Invalid preview frame range ['+start+','+end+') outside composition '+comp.id);
  }
  checkCancelled?.();
  const paint = createPainter(width,height);
  const output = new RenderOutput(out);
  const warnings = new Set();
  const audioEvents = [];
  let barrierWaitMs = 0;
  let attempts = 1;
  let stillInfo;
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
      const png = canvas.toBuffer('image/png');
      fs.writeFileSync(staged,png);
      const digest = data=>createHash('sha256').update(data).digest('hex');
      // canvas.data() holds premultiplied channels. PNG decoders return straight RGBA.
      const pixels = canvas.getContext('2d').getImageData(0,0,width,height).data;
      stillInfo = {frame:start,isStill:!!comp.isStill,png_bytes:png.length,
        raw_pixel_format:'rgba',raw_sha256:digest(pixels),png_sha256:digest(png)};
    } else {
      const video = path.join(dir,'silent'+ext);
      async function* frames() {
        for (let f=start;f<end;f++) {
          // Skia reuses the canvas while FFmpeg consumes the preceding frame.
          yield Buffer.from((await draw(f)).data());
          if (f+1<end) onProgress?.(f+1-start,end-start);
        }
      }
      const codec = webm ? ['-c:v','libvpx-vp9','-b:v','0','-crf',String(crf ?? 24),'-row-mt','1']
        : ['-c:v','libx264','-preset','veryfast','-crf',String(crf ?? 16)];
      await encode(['-f','rawvideo','-pixel_format','rgba','-video_size',width+'x'+height,
        '-framerate',String(fps),'-i','pipe:0','-an',...codec,'-threads','4','-pix_fmt',
        width%2 || height%2 ? 'yuv444p' : 'yuv420p',video],frames());
      checkCancelled?.();
      const tracks = assembleAudio(audioEvents,fps,session.assets.cacheDir);
      audio = tracks.length>0;
      if (audio) mux(video,staged,tracks,start,end,fps,webm);
      else fs.renameSync(video,staged);
      verify(staged,width,height,end-start,audio);
    }
    const bytes = sequence ? sequenceBytes : fs.statSync(staged).size;
    if (!bytes) throw new Error('Preview output is empty');
    checkCancelled?.();
    const files = output.publish({sequence,frames:end-start});
    return {ok:true,engine:'skia-preview',comp:comp.id,out,width,height,fps,start,frames:end-start,audio,bytes,
      barrierWaitMs,attempts,...stillInfo,...files,warnings:[...warnings]};
  } finally {
    output.close();
  }
}
