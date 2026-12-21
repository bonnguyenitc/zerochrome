// Asset pipeline for Tier A: image -> lossless RGBA QOI, video -> PPM frame
// sequence, audio -> 44.1kHz stereo 16-bit WAV. Uses ffmpeg/ffprobe with
// `-nostdin` and stdin ignored (devbox PTY safety).

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { pcmInfo } from './audio_timeline.mjs';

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

function probeImageSize(absPath) {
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

function ppmFrames(dir) {
  return fs.readdirSync(dir).filter(name => /^\d+\.ppm$/i.test(name))
    .sort((a, b) => parseInt(a, 10) - parseInt(b, 10));
}

function ratio(value) {
  const [a, b] = String(value).split('/').map(Number);
  return b > 0 && a > 0 ? a / b : 0;
}

function videoTimeline(src) {
  const result = run('ffprobe', ['-v', 'error', '-select_streams', 'v:0', '-show_entries',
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

function extractVideo(src, dir) {
  const manifest = path.join(dir, 'timeline.json');
  if (fs.existsSync(manifest)) {
    const info = JSON.parse(fs.readFileSync(manifest, 'utf8'));
    const files = ppmFrames(dir);
    if (files.length === info.totalFrames && files.every((name,i) => name === String(i).padStart(4,'0')+'.ppm')) {
      return info;
    }
  }
  const info = videoTimeline(src);
  const tmp = fs.mkdtempSync(dir + '.');
  try {
    const res = run('ffmpeg', ['-nostdin', '-v', 'error', '-y', '-i', src, '-map', '0:v:0',
      '-fps_mode', 'passthrough', '-start_number', '0', path.join(tmp, '%04d.ppm')], {timeout:180000});
    if (res.status !== 0 || ppmFrames(tmp).length !== info.totalFrames) {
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

  resolveVideo(src) {
    if (!src) throw new Error('Missing video source');
    let raw = String(src).trim();
    if (raw.startsWith('file://')) raw = raw.slice(7);
    raw = raw.split('?')[0];
    if (this._videoCache.has(raw)) return this._videoCache.get(raw);
    let result = null;
    for (const cand of this._candidatePaths(raw)) {
      let st = null;
      try {
        st = fs.statSync(cand);
      } catch {
        continue;
      }
      if (st.isDirectory()) {
        const files = ppmFrames(cand);
        if (files.length) {
          result = { prefix: cand + path.sep, files, totalFrames: files.length,
            ...probeImageSize(path.join(cand, files[0])) };
          break;
        }
      } else if (st.isFile()) {
        const hash = crypto.createHash('sha1').update(JSON.stringify([cand,st.size,st.mtimeMs,'pts-v2'])).digest('hex').slice(0, 16);
        const framesDir = path.join(this.cacheDir, `${sanitizeStem(path.basename(cand, path.extname(cand)))}_frames_${hash}`);
        result = { prefix: framesDir + path.sep, ...extractVideo(cand, framesDir) };
        break;
      }
    }
    if (!result) throw new Error(`Video asset not found: '${raw}'. Tier A requires a local file or PPM directory.`);
    this._videoCache.set(raw, result);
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
