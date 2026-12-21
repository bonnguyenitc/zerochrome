'use strict';

// The SDK and both CLI entry points must agree on which bytes belong in
// each container. A requested codec is never replaced by a different codec.
const path = require('node:path');
const {spawnSync,execFileSync} = require('node:child_process');

let encoderCache = null;
function availableEncoders() {
  if (encoderCache) return encoderCache;
  const set = new Set();
  try {
    const res = spawnSync('ffmpeg', ['-hide_banner', '-encoders'], { encoding: 'utf8' });
    const text = `${res.stdout || ''}\n${res.stderr || ''}`;
    for (const line of text.split(/\r?\n/)) {
      const m = /^\s*[VAS][A-Z.]{5}\s+(\S+)/.exec(line);
      if (m) set.add(m[1]);
    }
  } catch (err) {
    // Let the encoder invocation report its own diagnostic.
  }
  encoderCache = set;
  return set;
}

const containers = {h264:'.mp4',h265:'.mp4',vp8:'.webm',vp9:'.webm',av1:'.mp4',prores:'.mov'};
const images = {'.png':'png','.jpg':'jpeg','.jpeg':'jpeg','.webp':'webp'};
const imageType = file => images[path.extname(String(file)).toLowerCase()];

function stillFormat(file,format) {
  const type = file ? imageType(file) : undefined;
  const requested = String(format ?? type ?? 'png').toLowerCase();
  const name = requested==='jpg' ? 'jpeg' : requested;
  if (!Object.values(images).includes(name)) throw new Error('Unsupported image format: '+requested);
  if (file && name!==type) throw new Error('Expected a .'+name+' preview output');
  return name;
}

function videoFormat(file,requested,strict=true) {
  const ext = file ? path.extname(String(file)).toLowerCase() : '';
  const inferred = ext==='.webm' ? 'vp9' : ext==='.mov' ? 'prores' : 'h264';
  const name = String(requested ?? inferred).toLowerCase();
  const codec = name==='hevc' ? 'h265' : name;
  if (!Object.hasOwn(containers,codec)) throw new Error('Unsupported preview codec: '+codec);
  const extension = containers[codec];
  if (strict && file && ext!==extension) throw new Error('Expected a '+extension+' preview output for '+codec);
  return {codec,extension};
}

function numeric(value,name) {
  if ((typeof value!=='number' && typeof value!=='string') || String(value).trim()==='' || !Number.isFinite(Number(value))) {
    throw new Error(name+' must be a finite number');
  }
  return Number(value);
}

function scaleFactor(value) {
  const scale = numeric(value ?? 1,'scale');
  if (scale<=0) throw new Error('scale must be a positive number');
  return scale;
}

function outputSize(width,height,scale) {
  const factor = scaleFactor(scale);
  const w = Math.max(1,Math.round(width*factor)), h = Math.max(1,Math.round(height*factor));
  if (![width,height,w,h].every(n=>Number.isSafeInteger(n) && n>0 && n<=32768) ||
      Math.max(width*height,w*h)>33554432) throw new Error('Invalid preview dimensions. Use at most 32 megapixels');
  return {width:w,height:h};
}

function imageQuality(format,quality) {
  if (format==='png' && quality!=null) throw new Error('quality is only supported for JPEG or WebP');
  const value = numeric(quality ?? (format==='webp' ? 85 : 90),'quality');
  if (!Number.isInteger(value) || value<0 || value>100) throw new Error('quality must be an integer from 0 to 100');
  return value;
}

function videoPlan({codec,width,height,pixelFormat,crf}) {
  const odd = width%2 || height%2;
  const formats = codec==='prores' ? ['yuv422p10le','yuv444p10le','yuva444p10le']
    : ['h264','h265','vp9'].includes(codec) ? ['yuv420p','yuv444p'] : ['yuv420p'];
  const format = pixelFormat ?? (odd && formats.includes('yuv444p') ? 'yuv444p' : formats[0]);
  if (!formats.includes(format)) throw new Error(codec+' pixelFormat must be '+formats.join(' or '));
  if (odd && format==='yuv420p' && (codec==='h264' || codec==='h265')) {
    throw new Error(codec+' with yuv420p requires even width and height');
  }
  const quality = (fallback,min=0,max=51)=>{
    const value = numeric(crf ?? fallback,'crf');
    if (!Number.isInteger(value) || value<min || value>max) throw new Error('crf must be an integer from '+min+' to '+max);
    return ['-crf',String(value)];
  };
  let args;
  switch (codec) {
    case 'h264':
      args=['-c:v','libx264','-preset','veryfast',...quality(16)];
      break;
    case 'h265':
      args=['-c:v','libx265','-preset','fast',...quality(20),'-x265-params',
        'pools=2:frame-threads=2:log-level=error','-tag:v','hvc1'];
      break;
    case 'vp9':
      args=['-c:v','libvpx-vp9','-b:v','0',...quality(24,0,63),'-row-mt','1'];
      break;
    case 'vp8':
      args=['-c:v','libvpx','-b:v','4M',...quality(10,4,63)];
      break;
    case 'av1': {
      const encoders = availableEncoders();
      if (encoders.has('libsvtav1') && width>=64 && height>=64) {
        args=['-c:v','libsvtav1','-svtav1-params','lp=2','-preset','10',...quality(28,0,63)];
      } else if (encoders.has('libaom-av1')) {
        args=['-c:v','libaom-av1','-cpu-used','6','-row-mt','1','-b:v','0',...quality(28,0,63)];
      } else throw new Error('AV1 needs FFmpeg with libaom-av1 or libsvtav1 (at least 64x64)');
      break;
    }
    case 'prores':
      if (crf!=null) throw new Error('ProRes does not use crf');
      args=['-c:v','prores_ks','-profile:v',format==='yuv422p10le' ? 'hq' : '4444'];
      break;
    default: throw new Error('Unsupported preview codec: '+codec);
  }
  const audio = codec==='prores' ? 'pcm_s16le' : codec==='vp8' || codec==='vp9' ? 'opus' : 'aac';
  return {args:[...args,'-threads','4','-pix_fmt',format],format,video:codec==='h265'?'hevc':codec,audio};
}

// FFmpeg normally chooses random WebM track IDs. Apply this at every
// final mux, including a second pass that adds an Opus soundtrack.
function containerArgs(file) {
  return path.extname(file).toLowerCase()==='.webm' ? ['-fflags','+bitexact'] : [];
}

function verifyVideo(file,width,height,count,audio,plan) {
  const metadata = JSON.parse(execFileSync('ffprobe',['-v','error','-count_packets','-show_entries',
    'stream=codec_type,codec_name,pix_fmt,nb_read_packets,width,height','-of','json',file],{encoding:'utf8'}));
  const video = metadata.streams.find(s=>s.codec_type==='video');
  const sound = metadata.streams.find(s=>s.codec_type==='audio');
  // FFmpeg feeds ProRes 4444 ten-bit planes but may report twelve-bit
  // decoded planes. Preserve the distinction between RGB and an alpha plane.
  const decoded = plan.video==='prores' ? plan.format.replace('444p10le','444p12le') : plan.format;
  if (video?.width!==width || video.height!==height || Number(video.nb_read_packets)!==count ||
      video.codec_name!==plan.video || ![plan.format,decoded].includes(video.pix_fmt) || !!sound!==audio ||
      (audio && (sound.codec_name!==plan.audio || !(Number(sound.nb_read_packets)>0)))) {
    throw new Error('Incomplete video. Check FFmpeg output and available disk space.');
  }
  return video.pix_fmt;
}

module.exports = {availableEncoders,imageType,stillFormat,videoFormat,numeric,scaleFactor,outputSize,imageQuality,videoPlan,containerArgs,verifyVideo};
