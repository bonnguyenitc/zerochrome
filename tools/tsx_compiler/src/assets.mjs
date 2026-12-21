// Asset pipeline for Tier A: images and transparent video -> lossless RGBA
// QOI, opaque video -> PPM, audio -> 44.1kHz stereo PCM. Uses ffmpeg/ffprobe with
// `-nostdin` and stdin ignored (devbox PTY safety).

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { pcmInfo } from './audio_timeline.mjs';
import { maskBounds, maskPixels } from './wipe_mask.mjs';

// ---------------------------------------------------------------------------
// QOI encoder — port of tools/tsx2rscene.py encode_qoi_rgba().
// Uses only QOI_OP_RGBA (0xFF r g b a) and QOI_OP_RUN (0xC0 | run-1) plus
// the 8-byte end marker, which remotion_media's qoi.rt decoder accepts.
// ---------------------------------------------------------------------------
export function encodeQoiRgba(width, height, rgba) {
  if (!(width > 0) || !(height > 0)) throw new Error('QOI dimensions must be positive');
  const total = width * height;
  const need = total * 4;
  if (rgba.length < need) throw new Error(`RGBA buffer too short: have ${rgba.length}, need ${need}`);
  const out = [];
  // Header: "qoif" + width BE + height BE + channels(4) + colorspace(0)
  out.push(0x71, 0x6f, 0x69, 0x66);
  out.push((width >>> 24) & 0xff, (width >>> 16) & 0xff, (width >>> 8) & 0xff, width & 0xff);
  out.push((height >>> 24) & 0xff, (height >>> 16) & 0xff, (height >>> 8) & 0xff, height & 0xff);
  out.push(4, 0);
  let prevR = 0;
  let prevG = 0;
  let prevB = 0;
  let prevA = 255;
  let run = 0;
  const chunks = [Buffer.from(out)];
  // Chunked buffer building for speed on larger images.
  let buf = Buffer.allocUnsafe(65536);
  let bp = 0;
  const flush = () => {
    if (bp > 0) {
      chunks.push(buf.subarray(0, bp));
      buf = Buffer.allocUnsafe(65536);
      bp = 0;
    }
  };
  const push = (b) => {
    if (bp >= buf.length) flush();
    buf[bp++] = b;
  };
  for (let i = 0; i < total; i++) {
    const off = i * 4;
    const r = rgba[off];
    const g = rgba[off + 1];
    const b = rgba[off + 2];
    const a = rgba[off + 3];
    if (r === prevR && g === prevG && b === prevB && a === prevA) {
      run++;
      if (run === 62) {
        push(0xc0 | (run - 1));
        run = 0;
      }
      continue;
    }
    if (run > 0) {
      push(0xc0 | (run - 1));
      run = 0;
    }
    push(0xff);
    push(r);
    push(g);
    push(b);
    push(a);
    prevR = r;
    prevG = g;
    prevB = b;
    prevA = a;
  }
  if (run > 0) push(0xc0 | (run - 1));
  const end = Buffer.from([0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01]);
  flush();
  return Buffer.concat([...chunks, end]);
}

export function readQoiSize(buf) {
  if (!buf || buf.length < 14) return null;
  if (!(buf[0] === 0x71 && buf[1] === 0x6f && buf[2] === 0x69 && buf[3] === 0x66)) return null;
  const width = buf.readUInt32BE(4);
  const height = buf.readUInt32BE(8);
  if (!width || !height) return null;
  return { width, height };
}

function run(bin, args, opts = {}) {
  const res = spawnSync(bin, args, {
    stdio: ['ignore', 'pipe', 'pipe'],
    encoding: opts.encoding,
    maxBuffer: opts.maxBuffer || 64 * 1024 * 1024,
    timeout: opts.timeout || 120000,
  });
  if (res.error) throw res.error;
  return res;
}

// Rattle's DSL allocates one cache slot per layer, even for repeated paths.
// QOI slots retain both the encoded file and the decoded RGBA plane.
export function nativeImageBytes(ops, sizes) {
  let bytes = 0;
  for (const op of ops) {
    if (!['img','imgmask','sprite'].includes(op.type)) continue;
    const file = op.path;
    if (!sizes.has(file)) {
      const raw = fs.statSync(file).size;
      const image = file.toLowerCase().endsWith('.qoi') ? probeImageSize(file) : null;
      sizes.set(file,raw + (image ? image.width*image.height*4 : 0));
    }
    bytes += sizes.get(file);
  }
  return bytes;
}

export function probeImageSize(absPath) {
  const lower = absPath.toLowerCase();
  if (lower.endsWith('.qoi')) {
    const fd = fs.openSync(absPath, 'r');
    try {
      const hdr = Buffer.alloc(14);
      fs.readSync(fd, hdr, 0, 14, 0);
      const sz = readQoiSize(hdr);
      if (sz) return sz;
    } finally {
      fs.closeSync(fd);
    }
  }
  if (lower.endsWith('.ppm')) {
    const fd = fs.openSync(absPath, 'r');
    try {
      const hdr = Buffer.alloc(64);
      const n = fs.readSync(fd, hdr, 0, 64, 0);
      const m = hdr.subarray(0, n).toString('latin1').match(/^P6\s+(?:#[^\n]*\n\s*)*(\d+)\s+(\d+)/);
      if (m) return { width: parseInt(m[1], 10), height: parseInt(m[2], 10) };
    } finally {
      fs.closeSync(fd);
    }
  }
  const res = run('ffprobe', ['-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height', '-of', 'csv=p=0', absPath], { encoding: 'utf8' });
  if (res.status !== 0) return null;
  const line = String(res.stdout).trim().split('\n')[0] || '';
  const [w, h] = line.split(',').map((x) => parseInt(x, 10));
  if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) return { width: w, height: h };
  return null;
}

function frameFiles(dir, extension = 'ppm') {
  const pattern = extension === 'qoi' ? /^\d+\.qoi$/i : /^\d+\.ppm$/i;
  return fs.readdirSync(dir).filter(name => pattern.test(name))
    .sort((a, b) => parseInt(a, 10) - parseInt(b, 10));
}

function ratio(value) {
  const [a, b] = String(value).split('/').map(Number);
  return b > 0 && a > 0 ? a / b : 0;
}

// Some demuxers expose a poster frame and auxiliary alpha as separate
// streams. Select the same color track for both the clock and the pixels.
function rgbaStreams(src, still) {
  const probe = run('ffprobe', ['-v','error','-select_streams','v','-show_entries',
    'stream=codec_name,nb_frames,width,height,pix_fmt:stream_tags=alpha_mode,title:format_tags=major_brand',
    '-of','json',src], {encoding:'utf8'});
  if (probe.status !== 0) throw new Error('Cannot probe image streams: ' + probe.stderr.slice(0,160));
  const {streams,format} = JSON.parse(probe.stdout);
  const brand = format?.tags?.major_brand;
  let color = 0;
  if (brand === 'avis' && !still) {
    color = streams.findIndex(s=>Number(s.nb_frames)>1 && s.tags?.title!=='Alpha');
    if (color<0) throw new Error('FFmpeg could not expose the animated AVIF track for ' + src);
  }
  const source = streams[color];
  if (!source) throw new Error('No image stream in ' + src);
  const next = streams[color+1];
  const separateAlpha = (brand==='avif' || brand==='avis') && next?.pix_fmt?.startsWith('gray') &&
    next.width===source.width && next.height===source.height && next.nb_frames===source.nb_frames;
  // Native VP8/9 decoders can silently drop WebM's BlockAdditional alpha.
  const hasAlpha = (source.tags?.alpha_mode ?? source.tags?.ALPHA_MODE) === '1';
  const codec = hasAlpha && ({vp9:'libvpx-vp9',vp8:'libvpx'})[source.codec_name];
  return {color, alpha:separateAlpha ? color+1 : null, codec, width:source.width, height:source.height};
}

function videoTimeline(src, color) {
  const result = run('ffprobe', ['-v', 'error', '-select_streams', 'v:'+color, '-show_entries',
    'stream=avg_frame_rate,time_base,width,height,duration:frame=best_effort_timestamp_time,duration_time,pkt_duration_time',
    '-of', 'json', src], { encoding: 'utf8' });
  if (result.status !== 0) throw new Error('Cannot read video timing: ' + result.stderr.slice(0, 160));
  const {streams, frames} = JSON.parse(result.stdout);
  const stream = streams?.[0];
  if (!stream || !frames?.length) throw new Error('No decodable video frames in ' + src);
  const fps = ratio(stream.avg_frame_rate);
  const tick = ratio(stream.time_base);
  const origin = Number(frames[0].best_effort_timestamp_time) || 0;
  const times = frames.map((frame, index) => {
    const seconds = Number(frame.best_effort_timestamp_time) - origin;
    if (!Number.isFinite(seconds) && !fps) throw new Error('Video frame has no timestamp');
    return Number.isFinite(seconds) ? seconds : index / fps;
  });
  // Containers such as Matroska commonly quantize a constant frame cadence
  // to milliseconds. Snap only when the *whole* stream fits that cadence.
  const regular = fps > 0 && times.every((time,i) => Math.abs(time - i / fps) <= tick / 2 + 1e-6);
  const last = frames.at(-1);
  const tail = Number(last.duration_time ?? last.pkt_duration_time) || (fps ? 1 / fps : 0);
  const seconds = regular ? times.length / fps : Number(stream.duration) || times.at(-1) + tail;
  if (!(seconds > 0) || times.some((v,i) => i > 0 && v < times[i-1])) throw new Error('Invalid video timestamps');
  return {width:stream.width, height:stream.height, seconds, origin, totalFrames:times.length,
    times:regular ? times.map((_,i) => i / fps) : times};
}

function canvasFilter(width, height, fit) {
  const scale = `format=rgba,scale=${width}:${height}`;
  if (fit === 'contain') {
    return scale + `:force_original_aspect_ratio=decrease,pad=${width}:${height}:(ow-iw)/2:(oh-ih)/2:color=black@0`;
  }
  if (fit === 'cover') {
    return scale + `:force_original_aspect_ratio=increase,crop=${width}:${height}`;
  }
  return scale;
}

function extractVideo(src, dir, {rgba, still, width, height, fit}) {
  const extension = rgba ? 'qoi' : 'ppm';
  const manifest = path.join(dir, 'timeline.json');
  if (fs.existsSync(manifest)) {
    const info = JSON.parse(fs.readFileSync(manifest, 'utf8'));
    const files = frameFiles(dir,extension);
    if (files.length === info.totalFrames && files.every((name,i) => name === String(i).padStart(4,'0')+'.'+extension)) {
      return info;
    }
  }
  const {color, alpha, codec, width:iw, height:ih} = rgba ? rgbaStreams(src,still) : {color:0};
  const input = still ? {width:iw, height:ih, totalFrames:1, times:[0]} : videoTimeline(src,color);
  if (!input.width || !input.height) throw new Error('Cannot determine media dimensions for ' + src);
  const info = {...input, extension, width:width ?? input.width, height:height ?? input.height};
  const resize = info.width !== input.width || info.height !== input.height
    ? canvasFilter(info.width,info.height,fit) : null;
  const args = codec ? ['-c:v',codec] : [];
  args.push('-i',src);
  if (alpha != null) {
    const filter = `[0:v:${color}]format=rgba[c];[0:v:${alpha}]format=gray[a];[c][a]alphamerge`;
    args.push('-filter_complex',filter + (resize ? ','+resize : '') + '[out]','-map','[out]');
  } else {
    args.push('-map','0:v:'+color);
    if (resize) args.push('-vf',resize);
  }
  if (still) args.push('-frames:v','1');
  if (rgba) args.push('-c:v','qoi','-pix_fmt','rgba');
  const tmp = fs.mkdtempSync(dir + '.');
  try {
    const res = run('ffmpeg', ['-nostdin', '-v', 'error', '-y',
      ...args, '-fps_mode', 'passthrough', '-start_number', '0', path.join(tmp, '%04d.'+extension)], {timeout:180000});
    if (res.status !== 0 || frameFiles(tmp,extension).length !== info.totalFrames) {
      throw new Error('Incomplete video extraction for ' + src + ': ' + String(res.stderr).slice(0,160));
    }
    // Publish the manifest last. Interrupted decodes cannot become cache hits.
    fs.mkdirSync(dir, {recursive:true});
    for (const file of fs.readdirSync(tmp)) fs.renameSync(path.join(tmp,file), path.join(dir,file));
    fs.writeFileSync(path.join(tmp, 'timeline.json'), JSON.stringify(info));
    fs.renameSync(path.join(tmp, 'timeline.json'), manifest);
    return info;
  } finally {
    fs.rmSync(tmp, {recursive:true,force:true});
  }
}

function sanitizeStem(name) {
  return String(name).replace(/[^a-zA-Z0-9_-]+/g, '_').slice(0, 48) || 'asset';
}

export class AssetManager {
  constructor(opts = {}) {
    this.entryDir = opts.entryDir || process.cwd();
    this.cwd = opts.cwd || process.cwd();
    this.publicDir = opts.publicDir || this._detectPublicDir();
    this.cacheDir = opts.cacheDir || path.join(this.entryDir, '.rattle-cache');
    this.warnings = [];
    this._imgCache = new Map();
    this._videoCache = new Map();
    this._audioCache = new Map();
    fs.mkdirSync(this.cacheDir, { recursive: true });
  }

  _detectPublicDir() {
    const cand = path.join(this.entryDir, 'public');
    try {
      if (fs.statSync(cand).isDirectory()) return cand;
    } catch {
      /* ignore */
    }
    return null;
  }

  warn(msg) {
    if (!this.warnings.includes(msg)) this.warnings.push(msg);
  }

  _candidatePaths(raw) {
    const out = [];
    if (path.isAbsolute(raw)) {
      out.push(raw);
      if (this.publicDir) out.push(path.join(this.publicDir, raw.replace(/^\/+/, '')));
      return out;
    }
    if (raw.startsWith('/')) {
      if (this.publicDir) out.push(path.join(this.publicDir, raw.replace(/^\/+/, '')));
    }
    out.push(path.resolve(this.entryDir, raw));
    out.push(path.resolve(this.cwd, raw));
    if (this.publicDir) out.push(path.join(this.publicDir, raw));
    return out;
  }

  _findFile(raw) {
    for (const p of this._candidatePaths(raw)) {
      try {
        if (fs.statSync(p).isFile()) return p;
      } catch {
        /* next */
      }
    }
    return null;
  }

  /** Convert any raster image to QOI in the cache dir; returns {path,width,height}. */
  convertToQoi(absPath) {
    const st = fs.statSync(absPath);
    const key = crypto.createHash('sha1').update(absPath).update(String(st.size)).update(String(st.mtimeMs)).digest('hex').slice(0, 10);
    const outPath = path.join(this.cacheDir, `${sanitizeStem(path.basename(absPath, path.extname(absPath)))}_${key}.qoi`);
    if (fs.existsSync(outPath)) {
      const sz = readQoiSize(fs.readFileSync(outPath));
      if (sz) return { path: outPath, width: sz.width, height: sz.height };
    }
    const dims = probeImageSize(absPath);
    if (!dims) throw new Error(`could not determine image dimensions for ${absPath}`);
    const { width, height } = dims;
    const need = width * height * 4;
    const res = run('ffmpeg', ['-nostdin', '-v', 'error', '-i', absPath, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'], { maxBuffer: need + 4 * 1024 * 1024 });
    if (res.status !== 0 || !res.stdout || res.stdout.length < need) {
      throw new Error(`ffmpeg failed converting image ${absPath} to RGBA: ${String(res.stderr || '').slice(0, 200)}`);
    }
    const rgba = res.stdout.subarray(0, need);
    const qoi = encodeQoiRgba(width, height, rgba);
    fs.writeFileSync(outPath, qoi);
    return { path: outPath, width, height };
  }

  /** Resolve an <Img>/<img> src (staticFile path, public path, relative or absolute). */
  resolveImage(src) {
    if (!src) return null;
    let raw = String(src).trim();
    raw = raw.replace(/^url\((['"]?)(.*?)\1\)$/, '$2');
    if (raw.startsWith('file://')) raw = raw.slice(7);
    raw = raw.split('?')[0].split('#')[0];
    if (this._imgCache.has(raw)) return this._imgCache.get(raw);
    let result = null;
    const abs = this._findFile(raw);
    if (abs) {
      try {
        if (abs.toLowerCase().endsWith('.qoi')) {
          const sz = readQoiSize(fs.readFileSync(abs));
          if (sz) result = { path: abs, width: sz.width, height: sz.height };
        } else {
          result = this.convertToQoi(abs);
        }
      } catch (e) {
        this.warn(`image asset '${raw}': ${e.message}`);
        result = null;
      }
    } else {
      this.warn(`image asset not found: '${raw}'`);
    }
    this._imgCache.set(raw, result);
    return result;
  }

  // Reuse identical results when a projected composition is rendered again.
  projectedImage(width,height,pixels,inline=false) {
    const op = {type:'img',x:0,y:0,w:width,h:height,alpha:255};
    if (!inline) return {...op,path:this.savePlane(width,height,pixels)};
    // A preview already has the pixels. Only materialize a QOI when a
    // nested mask or a native IR consumer actually requests its path.
    let file;
    Object.defineProperties(op,{
      pixels:{value:pixels},
      pixelWidth:{value:width},
      pixelHeight:{value:height},
      path:{enumerable:true,get:()=>file ??= this.savePlane(width,height,pixels)},
    });
    return op;
  }

  savePlane(width,height,pixels) {
    const qoi = encodeQoiRgba(width,height,pixels);
    const key = crypto.createHash('sha256').update(qoi).digest('hex').slice(0,24);
    const output = path.join(this.cacheDir,'plane-'+key+'.qoi');
    if (!fs.existsSync(output)) {
      const dir = fs.mkdtempSync(path.join(this.cacheDir,'plane-'));
      try {
        const staged = path.join(dir,'layer.qoi');
        fs.writeFileSync(staged,qoi);
        fs.renameSync(staged,output);
      } finally {
        fs.rmSync(dir,{recursive:true,force:true});
      }
    }
    return output;
  }

  // Multiple native IMG directives each retain a full decoded image.
  // Flatten a diagonal or rotated mask to one bounded, reusable QOI.
  maskImage(op,bands) {
    const st = fs.statSync(op.path);
    const hash = crypto.createHash('sha256').update(JSON.stringify(['mask-v3',op,st.size,st.mtimeMs,bands]))
      .digest('hex').slice(0,24);
    const output = path.join(this.cacheDir,'mask-'+hash+'.qoi');
    const box = maskBounds(bands);
    if (!fs.existsSync(output)) {
      const input = probeImageSize(op.path);
      if (!input) throw new Error('Cannot determine mask input size for ' + op.path);
      const size = input.width*input.height*4;
      const result = run('ffmpeg',['-nostdin','-v','error','-i',op.path,'-frames:v','1',
        '-f','rawvideo','-pix_fmt','rgba','-'], {maxBuffer:size+1024*1024});
      if (result.status!==0 || result.stdout.length!==size) {
        throw new Error('Cannot mask image ' + op.path + ': ' + String(result.stderr).slice(0,160));
      }
      const rgba = maskPixels(op,bands,box,result.stdout,input);
      const temp = fs.mkdtempSync(path.join(this.cacheDir,'mask-'));
      try {
        const staged = path.join(temp,'image.qoi');
        fs.writeFileSync(staged,encodeQoiRgba(box.w,box.h,rgba));
        fs.renameSync(staged,output);
      } finally {
        fs.rmSync(temp,{recursive:true,force:true});
      }
    }
    return {type:'img',...box,path:output,alpha:op.type==='img' ? op.alpha : 255};
  }

  resolveVideo(src, options = {}) {
    if (!src) throw new Error('Missing video source');
    let raw = String(src).trim();
    if (raw.startsWith('file://')) raw = raw.slice(7);
    raw = raw.split('?')[0];
    const key = JSON.stringify([raw,options]);
    if (this._videoCache.has(key)) return this._videoCache.get(key);
    let result = null;
    for (const cand of this._candidatePaths(raw)) {
      let st = null;
      try {
        st = fs.statSync(cand);
      } catch {
        continue;
      }
      if (st.isDirectory()) {
        if (options.fit) continue;
        const files = frameFiles(cand);
        if (files.length) {
          result = { prefix: cand + path.sep, files, totalFrames: files.length,
            ...probeImageSize(path.join(cand, files[0])) };
          break;
        }
      } else if (st.isFile()) {
        const hash = crypto.createHash('sha1').update(JSON.stringify([cand,st.size,st.mtimeMs,'pts-v3',options])).digest('hex').slice(0, 16);
        const framesDir = path.join(this.cacheDir, `${sanitizeStem(path.basename(cand, path.extname(cand)))}_frames_${hash}`);
        result = { prefix: framesDir + path.sep, ...extractVideo(cand, framesDir, options) };
        break;
      }
    }
    if (!result) throw new Error(`Video asset not found: '${raw}'. Tier A requires a local file or PPM directory.`);
    this._videoCache.set(key, result);
    return result;
  }

  resolveAudio(src, stream = 0, embedded = false, origin = 0) {
    if (!src) throw new Error('Missing audio source');
    if (!Number.isSafeInteger(stream) || stream < 0) throw new Error('Invalid audioStreamIndex');
    let raw = String(src).trim();
    if (raw.startsWith('file://')) raw = raw.slice(7);
    raw = raw.split('?')[0];
    const key = JSON.stringify([raw, stream, embedded, origin]);
    if (this._audioCache.has(key)) return this._audioCache.get(key);
    const abs = this._findFile(raw);
    if (!abs) throw new Error(`Audio asset not found: '${raw}'`);
    if (embedded) {
      const probe = run('ffprobe', ['-v','error','-select_streams','a:' + stream,
        '-show_entries','stream=index','-of','csv=p=0',abs], {encoding:'utf8'});
      if (probe.status !== 0) throw new Error('Cannot read embedded audio: ' + probe.stderr.slice(0,160));
      if (!probe.stdout.trim()) {
        if (stream > 0) throw new Error('No audio stream ' + stream + ' in ' + raw);
        this._audioCache.set(key,null);
        return null;
      }
    }
    const st = fs.statSync(abs);
    const hash = crypto.createHash('sha256').update(JSON.stringify(
      ['pcm-v2',abs,st.size,st.mtimeMs,stream,embedded,origin])).digest('hex').slice(0,24);
    const out = path.join(this.cacheDir, 'pcm-' + hash + '.wav');
    if (!fs.existsSync(out)) {
      const tmp = fs.mkdtempSync(path.join(this.cacheDir,'pcm-'));
      const wav = path.join(tmp,'audio.wav');
      try {
        // Keep container timestamps through demux, then align audio to the
        // first *video* sample. A late stream needs silence and an early one
        // must be trimmed before the component's own trim is applied.
        const align = embedded ? ['-af',`asetpts=PTS-(${origin})/TB,aresample=44100:async=1:first_pts=0`] : [];
        const res = run('ffmpeg', ['-nostdin','-v','error',...(embedded ? ['-copyts'] : []),
          '-i',abs,'-map','0:a:' + stream,'-map_metadata','-1','-map_chapters','-1',...align,
          '-ar','44100','-ac','2','-c:a','pcm_s16le','-bitexact','-f','wav',wav]);
        if (res.status !== 0) throw new Error('Audio conversion failed: ' + String(res.stderr).slice(0,160));
        pcmInfo(wav);
        fs.renameSync(wav,out);
      } finally {
        fs.rmSync(tmp,{recursive:true,force:true});
      }
    }
    const result = pcmInfo(out);
    this._audioCache.set(key, result);
    return result;
  }
}

export function defaultCacheDir(baseDir) {
  return path.join(baseDir || path.join(os.tmpdir(), 'rattle-tsx-cache'), 'assets');
}
