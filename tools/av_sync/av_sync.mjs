// Node.js binding for the native AVX2/FMA Audio-Visual DSP Engine (tools/av_sync/).
// Invokes rr_av_sync_cli (linked to librr_av_sync.so) with automatic ffmpeg PCM f32
// pipe fallback for non-WAV formats (MP3/AAC/M4A/MP4/OGG/FLAC) + disk/memory JSON cache.

import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { execFileSync, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CLI_BIN = path.join(HERE, 'rr_av_sync_cli');
const BUILD_SH = path.join(HERE, 'build.sh');
const DEFAULT_CACHE_DIR = path.join(HERE, '.cache');

const memCache = new Map();

function ensureNativeBuilt() {
  if (fs.existsSync(CLI_BIN)) return;
  execFileSync('bash', [BUILD_SH], { stdio: 'inherit' });
}

function isPowerOfTwo(n) {
  return Number.isInteger(n) && n > 0 && (n & (n - 1)) === 0;
}

function decodeAudioToF32Pcm(filePath, sampleRate = 44100) {
  const res = spawnSync(
    'ffmpeg',
    [
      '-nostdin',
      '-v', 'error',
      '-i', filePath,
      '-vn',
      '-f', 'f32le',
      '-ac', '1',
      '-ar', String(sampleRate),
      'pipe:1',
    ],
    {
      stdio: ['ignore', 'pipe', 'pipe'],
      maxBuffer: 512 * 1024 * 1024,
    },
  );
  if (res.status !== 0 || !res.stdout || res.stdout.length === 0) {
    const errText = res.stderr ? res.stderr.toString('utf8').trim() : 'unknown error';
    throw new Error(`ffmpeg audio decode failed for "${filePath}": ${errText}`);
  }
  return res.stdout;
}

/**
 * Resolve an audio path relative to publicDir / entryDir / cwd.
 */
export function resolveAudioPath(src, opts = {}) {
  if (!src || typeof src !== 'string') {
    throw new Error(`Invalid audio source: ${String(src)}`);
  }
  const clean = src.startsWith('file://') ? src.slice(7) : src;
  if (path.isAbsolute(clean) && fs.existsSync(clean)) return clean;

  const candidates = [];
  if (opts.entryDir) candidates.push(path.resolve(opts.entryDir, clean));
  if (opts.publicDir) candidates.push(path.resolve(opts.publicDir, clean.replace(/^\/+/, '')));
  if (opts.cwd) candidates.push(path.resolve(opts.cwd, clean));
  candidates.push(path.resolve(process.cwd(), clean));

  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  throw new Error(`Audio file not found: "${src}" (checked: ${candidates.join(', ')})`);
}

/**
 * Analyze an audio file synchronously via native AVX2 C engine (with JSON disk & memory cache).
 */
export function analyzeAudioSync(src, opts = {}) {
  ensureNativeBuilt();
  const absPath = resolveAudioPath(src, opts);
  const fps = Number(opts.fps ?? 30);
  const fftSize = Number(opts.fftSize ?? 2048);
  const spectrumBins = Number(opts.spectrumBins ?? 128);
  const bpmMin = Number(opts.bpmMin ?? 65);
  const bpmMax = Number(opts.bpmMax ?? 195);
  const decaySec = Number(opts.impulseDecaySec ?? 0.14);
  const useCache = opts.useCache !== false;
  const cacheDir = opts.cacheDir || DEFAULT_CACHE_DIR;

  const st = fs.statSync(absPath);
  const keyRaw = `${absPath}|${st.mtimeMs}|${st.size}|${fps}|${fftSize}|${spectrumBins}|${bpmMin}|${bpmMax}|${decaySec}`;
  const hash = crypto.createHash('sha256').update(keyRaw).digest('hex').slice(0, 24);

  if (useCache && memCache.has(hash)) {
    return memCache.get(hash);
  }

  const cacheFile = path.join(cacheDir, `${hash}.json`);
  if (useCache && fs.existsSync(cacheFile)) {
    try {
      const parsed = JSON.parse(fs.readFileSync(cacheFile, 'utf8'));
      memCache.set(hash, parsed);
      return parsed;
    } catch {
      /* recompute on corrupt cache */
    }
  }

  const commonArgs = [
    '--fps', String(fps),
    '--fft', String(fftSize),
    '--bins', String(spectrumBins),
    '--bpm-min', String(bpmMin),
    '--bpm-max', String(bpmMax),
    '--decay', String(decaySec),
  ];

  let stdout;
  const isWav = path.extname(absPath).toLowerCase() === '.wav';
  if (isWav) {
    const res = spawnSync(CLI_BIN, [absPath, ...commonArgs], {
      stdio: ['ignore', 'pipe', 'pipe'],
      maxBuffer: 128 * 1024 * 1024,
    });
    if (res.status === 0 && res.stdout && res.stdout.length > 0) {
      stdout = res.stdout.toString('utf8');
    } else {
      const pcm = decodeAudioToF32Pcm(absPath, 44100);
      const res2 = spawnSync(CLI_BIN, ['--pcm-f32-stdin', '44100', '--channels', '2', ...commonArgs], {
        input: pcm,
        stdio: ['pipe', 'pipe', 'pipe'],
        maxBuffer: 128 * 1024 * 1024,
      });
      if (res2.status !== 0) {
        throw new Error(`rr_av_sync_cli failed: ${res2.stderr?.toString('utf8') || 'unknown'}`);
      }
      stdout = res2.stdout.toString('utf8');
    }
  } else {
    const pcm = decodeAudioToF32Pcm(absPath, 44100);
    const res = spawnSync(CLI_BIN, ['--pcm-f32-stdin', '44100', '--channels', '2', ...commonArgs], {
      input: pcm,
      stdio: ['pipe', 'pipe', 'pipe'],
      maxBuffer: 128 * 1024 * 1024,
    });
    if (res.status !== 0) {
      throw new Error(`rr_av_sync_cli failed: ${res.stderr?.toString('utf8') || 'unknown'}`);
    }
    stdout = res.stdout.toString('utf8');
  }

  const data = JSON.parse(stdout);
  data.sourcePath = absPath;
  data.isRemote = false;

  // Provide waveform compatibility array (channelWaveforms) matching @remotion/media-utils AudioData shape
  const wf = new Float32Array(data.frames.length);
  for (let i = 0; i < data.frames.length; i++) {
    const fr = data.frames[i];
    wf[i] = Math.abs(fr.wf_max) >= Math.abs(fr.wf_min) ? fr.wf_max : fr.wf_min;
  }
  data.channelWaveforms = [wf];

  if (useCache) {
    try {
      fs.mkdirSync(cacheDir, { recursive: true });
      fs.writeFileSync(cacheFile, JSON.stringify({ ...data, channelWaveforms: undefined }), 'utf8');
    } catch {
      /* ignore cache write errors */
    }
    memCache.set(hash, data);
  }
  return data;
}

/**
 * Re-bin a frame's spectrum to target power-of-2 bin count (16..512), preserving exact linear bin alignment.
 */
function rebinSpectrum(rawBins, target) {
  const srcN = rawBins.length;
  if (srcN === target) {
    const out = new Array(target);
    for (let i = 0; i < target; i++) {
      const v = Number(rawBins[i]);
      out[i] = v < 0 ? 0 : v > 1 ? 1 : v;
    }
    return out;
  }
  if (srcN > target && srcN % target === 0) {
    const group = srcN / target;
    const out = new Array(target);
    for (let i = 0; i < target; i++) {
      let mx = 0;
      const base = i * group;
      for (let j = 0; j < group; j++) {
        const v = Number(rawBins[base + j]);
        if (v > mx) mx = v;
      }
      out[i] = mx < 0 ? 0 : mx > 1 ? 1 : mx;
    }
    return out;
  }
  const out = new Array(target);
  const denom = Math.max(1, target - 1);
  for (let i = 0; i < target; i++) {
    const pos = (i * (srcN - 1)) / denom;
    const i0 = Math.floor(pos);
    const i1 = Math.min(srcN - 1, i0 + 1);
    const frac = pos - i0;
    const v = Number(rawBins[i0]) * (1 - frac) + Number(rawBins[i1]) * frac;
    out[i] = v < 0 ? 0 : v > 1 ? 1 : v;
  }
  return out;
}

/**
 * Resolve frame index for an audioData object, accounting for fps differences.
 */
export function resolveFrameEntry(audioData, frame, fps) {
  if (!audioData || !Array.isArray(audioData.frames) || audioData.frames.length === 0) {
    return null;
  }
  const dataFps = Number(audioData.fps || 30);
  const useFps = Number(fps || dataFps);
  const rawIdx = Math.abs(useFps - dataFps) > 1e-6
    ? Math.round((Number(frame) / useFps) * dataFps)
    : Math.round(Number(frame));
  const idx = Math.max(0, Math.min(audioData.frames.length - 1, rawIdx));
  return { idx, entry: audioData.frames[idx] };
}

/**
 * @remotion/media-utils compatible visualizeAudio({ fps, frame, audioData, numberOfSamples, smoothing })
 */
export function visualizeAudio({
  fps,
  frame,
  audioData,
  numberOfSamples = 64,
  smoothing = false,
} = {}) {
  const bins = Number(numberOfSamples);
  if (!isPowerOfTwo(bins) || bins < 16 || bins > 512) {
    throw new Error(`visualizeAudio(): numberOfSamples must be a power of 2 between 16 and 512, got ${numberOfSamples}`);
  }
  if (!audioData || !Array.isArray(audioData.frames) || audioData.frames.length === 0) {
    return new Array(bins).fill(0);
  }
  // If caller requests finer bin resolution than cached analysis, transparently re-analyze with exact bins
  let srcData = audioData;
  if (bins > Number(audioData.spectrumBins || 0) && audioData.sourcePath) {
    srcData = analyzeAudioSync(audioData.sourcePath, {
      fps: audioData.fps || fps || 30,
      fftSize: Math.max(2048, bins * 2),
      spectrumBins: 512,
    });
  }

  const resolved = resolveFrameEntry(srcData, frame, fps);
  if (!resolved) return new Array(bins).fill(0);
  const { idx, entry } = resolved;
  const cur = rebinSpectrum(entry.spectrum || [], bins);

  if (smoothing && idx > 0) {
    const prev = rebinSpectrum(srcData.frames[idx - 1].spectrum || [], bins);
    for (let i = 0; i < bins; i++) {
      cur[i] = Math.round((0.65 * cur[i] + 0.35 * prev[i]) * 1e5) / 1e5;
    }
  }
  return cur;
}

/**
 * @remotion/media-utils compatible visualizeAudioWaveform({ fps, frame, audioData, numberOfSamples, windowInSeconds })
 */
export function visualizeAudioWaveform({
  fps,
  frame,
  audioData,
  numberOfSamples = 64,
  windowInSeconds = 0.5,
} = {}) {
  const n = Math.max(1, Math.round(Number(numberOfSamples)));
  if (!audioData || !Array.isArray(audioData.frames) || audioData.frames.length === 0) {
    return new Array(n).fill(0);
  }
  const dataFps = Number(audioData.fps || 30);
  const useFps = Number(fps || dataFps);
  const centerSec = Number(frame) / useFps;
  const halfWin = Math.max(0.02, Number(windowInSeconds) * 0.5);
  const out = new Array(n);
  for (let i = 0; i < n; i++) {
    const t = centerSec - halfWin + (2 * halfWin * i) / Math.max(1, n - 1);
    const fIdx = Math.max(0, Math.min(audioData.frames.length - 1, Math.round(t * dataFps)));
    const fr = audioData.frames[fIdx];
    out[i] = Math.abs(fr.wf_max) >= Math.abs(fr.wf_min) ? fr.wf_max : fr.wf_min;
  }
  return out;
}
