// Native AUDIO_FILE has integer start, duration and trim fields. Preserve these
// for ordinary tracks, and bake only the windows that need fractional seeking
// or a speed change into a PCM asset before sending it to the native mixer.
import fs from 'node:fs';
import path from 'node:path';
import {createHash} from 'node:crypto';
import {mediaTime} from './media.mjs';

const sampleRate = 44100;
const headerSize = 44;
const stride = 4; // 16-bit stereo

export function validatePcm(header, size, expectedSamples) {
  const bytes = size - headerSize;
  if (header.length < headerSize || bytes <= 0 || bytes % stride ||
    header.toString('ascii',0,4) !== 'RIFF' || header.toString('ascii',8,16) !== 'WAVEfmt ' ||
    header.readUInt32LE(4) !== size - 8 || header.readUInt32LE(16) !== 16 ||
    header.readUInt16LE(20) !== 1 || header.readUInt16LE(22) !== 2 ||
    header.readUInt32LE(24) !== sampleRate || header.readUInt16LE(34) !== 16 ||
    header.toString('ascii',36,40) !== 'data' || header.readUInt32LE(40) !== bytes ||
    (expectedSamples != null && bytes !== expectedSamples * stride)) {
    throw new Error('Invalid or truncated WAV output. Expected 44.1 kHz stereo PCM16.');
  }
  return bytes / stride;
}

export function pcmInfo(file) {
  const fd = fs.openSync(file,'r');
  try {
    const header = Buffer.alloc(headerSize);
    fs.readSync(fd,header,0,headerSize,0);
    const samples = validatePcm(header,fs.fstatSync(fd).size);
    return {path:file, seconds:samples / sampleRate};
  } finally {
    fs.closeSync(fd);
  }
}

export function audioFrame(props, assets, frame) {
  if (props.hidden || props.muted || props.__frozen || props.freeze != null ||
      props.volume === 0 || props.__localFrame < (props.from ?? 0)) return null;
  const source = assets.resolveAudio(props.src ?? props.path, props.audioStreamIndex ?? 0,
    props.__embedded, props.__videoOrigin);
  if (!source) return null;
  const fps = props.__fps;
  const length = source.seconds * fps;
  const time = mediaTime(props, props.__videoDuration ?? length);
  if (!time || time.frame >= length || time.frame >= props.__videoDuration) return null;
  const gain = typeof props.volume === 'function' ? props.volume(time.callbackFrame) : props.volume ?? 1;
  if (!Number.isFinite(gain) || gain < 0) throw new Error('Audio volume must be a non-negative finite number');
  const volume = Math.min(200, Math.round(gain * 100));
  if (volume === 0) return null;
  const windows = time.windows();
  if (!windows.length) return null;
  if ((props.preservePitch && windows.some(w=>w.rate !== 1)) || (props.toneFrequency != null && props.toneFrequency !== 1)) {
    throw new Error('Tier A cannot preserve pitch or apply custom toneFrequency');
  }
  const op = {type:'audio_file', path:source.path, start:frame, dur:1, trim:time.frame, volume, pan:50};
  const first = windows[0];
  if (windows.length !== 1 || first.from !== 0 || first.end !== 1 || first.rate !== 1 ||
      !Number.isInteger(time.frame) || sampleRate % fps) {
    op.window = windows;
  }
  return op;
}

function writeWindows(file, windows, fps, cacheDir) {
  const hash = createHash('sha256').update(JSON.stringify([file,fps,windows])).digest('hex').slice(0,24);
  const output = path.join(cacheDir,'timed-' + hash + '.wav');
  const samples = Math.floor(sampleRate / fps);
  const bytes = windows.length * samples * stride;
  if (fs.existsSync(output) && fs.statSync(output).size === headerSize + bytes) return output;
  const temp = fs.mkdtempSync(path.join(cacheDir,'timed-'));
  const staging = path.join(temp,'audio.wav');
  const input = fs.openSync(file,'r');
  let target;
  try {
    const header = Buffer.alloc(headerSize);
    fs.readSync(input,header,0,headerSize,0);
    const total = validatePcm(header,fs.fstatSync(input).size);
    header.writeUInt32LE(bytes+36,4);
    header.writeUInt32LE(bytes,40);
    target = fs.openSync(staging,'w');
    fs.writeFileSync(target,header);
    // Read a bounded window even for a long source or a late partial render.
    const block = Buffer.alloc(65536);
    let base = -1, through = -1;
    const read = (index, channel) => {
      if (index < 0 || index >= total) return 0;
      if (index < base || index >= through) {
        base = index;
        const n = fs.readSync(input,block,0,block.length,headerSize + index*stride);
        through = base + n/stride;
        if (n < stride) throw new Error('Truncated source WAV');
      }
      return block.readInt16LE((index-base)*stride + channel*2);
    };
    const pcm = Buffer.alloc(samples * stride);
    for (const spans of windows) {
      pcm.fill(0);
      for (const {from, end, source, rate, gain = 1} of spans) {
        const stop = Math.ceil(end*samples - 1e-9);
        for (let j=Math.ceil(from*samples - 1e-9); j<stop; j++) {
          const exact = (source + (j/samples - from)*rate) * sampleRate / fps;
          // Do not turn an integer seek into a fractional interpolation.
          // At half gain even tiny rounding errors can flip a PCM unit.
          const nearest = Math.round(exact);
          const position = Math.abs(exact-nearest) < 1e-8 ? nearest : exact;
          const i = Math.floor(position);
          const fraction = position - i;
          for (let c=0; c<2; c++) {
            const a = read(i,c);
            const b = read(i+1,c);
            const value = Math.round((a + (b-a)*fraction) * gain);
            pcm.writeInt16LE(Math.max(-32768, Math.min(32767, value)),j*stride+c*2);
          }
        }
      }
      fs.writeFileSync(target,pcm);
    }
    fs.closeSync(target);
    target = null;
    fs.renameSync(staging,output);
    return output;
  } finally {
    if (target != null) fs.closeSync(target);
    fs.closeSync(input);
    fs.rmSync(temp,{recursive:true,force:true});
  }
}

// The native mixer retains one input WAV per directive. Group chronological
// events into non-overlapping tracks so a fade or loop needs only one WAV.
// Concurrent occurrences of the same source still mix independently.
export function assembleAudio(events, fps, cacheDir) {
  const tracks = [];
  const sources = new Map();
  for (const event of events) {
    const key = JSON.stringify([event.path,event.pan]);
    if (!sources.has(key)) sources.set(key,[]);
    const lanes = sources.get(key);
    let track = lanes.find(t=>t.end<=event.start);
    if (!track) {
      track = {ops:[]};
      lanes.push(track);
      tracks.push(track);
    }
    const previous = track.ops.at(-1);
    if (previous && !event.window && !previous.window && previous.volume===event.volume &&
        track.end===event.start && previous.trim+previous.dur===event.trim) {
      previous.dur += event.dur;
    } else {
      track.ops.push({...event});
    }
    track.end = event.start + event.dur;
  }
  return tracks.map(({ops,end}) => {
    const {window,...first} = ops[0];
    if (ops.length===1 && !window) return first;
    const dur = end - first.start;
    const windows = new Array(dur).fill([]);
    const changingGain = ops.some(o=>o.volume!==first.volume);
    for (const op of ops) {
      for (let i=0;i<op.dur;i++) {
        const parts = op.window ?? [{from:0,end:1,source:op.trim+i,rate:1}];
        windows[op.start-first.start+i] = changingGain
          ? parts.map(part=>({...part,gain:op.volume/100})) : parts;
      }
    }
    return {...first, dur, trim:0, volume:changingGain ? 100 : first.volume,
      path:writeWindows(first.path,windows,fps,cacheDir)};
  });
}
