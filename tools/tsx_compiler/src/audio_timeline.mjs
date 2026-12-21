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
  const source = assets.resolveAudio(props.src ?? props.path, props.audioStreamIndex ?? 0, props.__embedded);
  if (!source) return null;
  const fps = props.__fps;
  const length = source.seconds * fps;
  const time = mediaTime(props, props.__videoDuration ?? length);
  if (!time || time.frame >= length) return null;
  const gain = typeof props.volume === 'function' ? props.volume(time.callbackFrame) : props.volume ?? 1;
  if (!Number.isFinite(gain) || gain < 0) throw new Error('Audio volume must be a non-negative finite number');
  const volume = Math.min(200, Math.round(gain * 100));
  if (volume === 0) return null;
  const rate = time.step();
  if ((props.preservePitch && rate !== 1) || (props.toneFrequency != null && props.toneFrequency !== 1)) {
    throw new Error('Tier A cannot preserve pitch or apply custom toneFrequency');
  }
  const op = {type:'audio_file', path:source.path, start:frame, dur:1, trim:time.frame, volume, pan:50};
  if (rate !== 1 || !Number.isInteger(time.frame) || sampleRate % fps || time.frame + rate > time.end) {
    op.window = {start:time.frame, rate, end:time.end, wrap:time.wrap};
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
    for (const {start, rate, end, wrap} of windows) {
      for (let j=0; j<samples; j++) {
        let at = start + j * rate / samples;
        if (at >= end && wrap != null) at = wrap + (at - wrap) % (end - wrap);
        if (at >= end) {
          pcm.writeInt32LE(0,j*stride);
          continue;
        }
        const position = at * sampleRate / fps;
        const i = Math.floor(position);
        const fraction = position - i;
        for (let c=0; c<2; c++) {
          const a = read(i,c);
          const b = read(i+1,c);
          pcm.writeInt16LE(Math.round(a + (b-a)*fraction),j*stride+c*2);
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

// Separate identical clips that overlap in the same frame. Each occurrence
// can extend at most one matching span from the preceding frame.
export function assembleAudio(events, fps, cacheDir) {
  const ranges = [];
  const tails = new Map();
  for (const event of events) {
    const {window, ...op} = event;
    // Index by the next expected start and trim. A gain curve can change
    // every frame, so never scan the entire history looking for a match.
    const key = n => JSON.stringify([op.path,op.volume,op.pan,op.start+n,window ? 'timed' : op.trim+n]);
    const previous = tails.get(key(0))?.pop();
    const next = key(op.dur);
    if (previous) {
      previous.dur += op.dur;
      if (window) previous.windows.push(window);
    } else {
      if (window) op.windows = [window];
      ranges.push(op);
    }
    if (!tails.has(next)) tails.set(next,[]);
    tails.get(next).push(previous ?? op);
  }
  return ranges.map(({windows,...op}) => windows
    ? {...op, path:writeWindows(op.path,windows,fps,cacheDir),trim:0}
    : op);
}
