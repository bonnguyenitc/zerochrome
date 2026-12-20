// Native Tier A Audio-Visual Reactivity & Physics Choreography Hooks.
//
// Exposes:
//   - @remotion/media-utils compatible:
//       getAudioData(src, opts?)
//       useAudioData(src, opts?)
//       visualizeAudio({ fps, frame, audioData, numberOfSamples, smoothing })
//       visualizeAudioWaveform({ fps, frame, audioData, numberOfSamples, windowInSeconds })
//   - Next-gen beat-locked & physics choreography hooks:
//       useAudioBands(audioDataOrSrc, opts?)
//       useBeatImpulse(audioDataOrSrc, opts?)
//       useSpringOnBeat(audioDataOrSrc, opts?)
//
// Backed by the native AVX2/FMA DSP engine in tools/av_sync/librr_av_sync.so
// via tools/av_sync/av_sync.mjs (pure deterministic, zero external DOM runtime).

import {
  analyzeAudioSync,
  resolveFrameEntry,
  visualizeAudio,
  visualizeAudioWaveform,
} from '../../av_sync/av_sync.mjs';
import { spring } from './remotion_math.mjs';

const EMPTY_BANDS = Object.freeze({
  subBass: 0,
  lowMid: 0,
  vocalMid: 0,
  presenceAir: 0,
  sub_bass: 0,
  low_mid: 0,
  vocal_mid: 0,
  presence_air: 0,
  rms: 0,
  peak: 0,
  lufs: -70,
  dominantFreqHz: 0,
  dominant_freq_hz: 0,
  onsetStrength: 0,
  onset_strength: 0,
  bpm: 0,
  integratedLufs: -70,
});

const EMPTY_BEAT = Object.freeze({
  impulse: 0,
  beatImpulse: 0,
  kickImpulse: 0,
  beatPhase: 0,
  isBeat: false,
  isKick: false,
  beatIndex: -1,
  framesSinceBeat: -1,
  framesSinceKick: -1,
  onsetStrength: 0,
  bpm: 0,
  bpmConfidence: 0,
  beat_phase: 0,
  beat_impulse: 0,
  kick_impulse: 0,
  is_beat: false,
  is_kick: false,
});

function computeBandNormalizers(audioData) {
  if (audioData.__bandNorms) return audioData.__bandNorms;
  const frames = audioData.frames || [];
  const keys = ['sub_bass', 'low_mid', 'vocal_mid', 'presence_air', 'rms'];
  const norms = {};
  for (const k of keys) {
    const vals = [];
    for (let i = 0; i < frames.length; i++) {
      const v = Number(frames[i][k] || 0);
      if (v > 1e-5) vals.push(v);
    }
    if (vals.length === 0) {
      norms[k] = 1.0;
    } else {
      vals.sort((a, b) => a - b);
      const p95 = vals[Math.min(vals.length - 1, Math.floor(vals.length * 0.95))];
      norms[k] = Math.max(0.015, p95);
    }
  }
  audioData.__bandNorms = norms;
  return norms;
}

export function createMediaUtilsShim({ runtime, entryDir, publicDir }) {
  function currentFps(override) {
    if (typeof override === 'number' && Number.isFinite(override) && override > 0) return override;
    return runtime?.state?.videoConfig?.fps || 30;
  }

  function currentFrame(override, frameOffset = 0) {
    const base =
      typeof override === 'number' && Number.isFinite(override)
        ? override
        : runtime.Remotion.useCurrentFrame();
    return base + (Number(frameOffset) || 0);
  }

  function loadAudioSync(src, opts = {}) {
    if (!src) return null;
    if (typeof src === 'object' && Array.isArray(src.frames)) return src;
    return analyzeAudioSync(String(src), {
      entryDir,
      publicDir,
      fps: currentFps(opts.fps),
      fftSize: opts.fftSize ?? 2048,
      spectrumBins: opts.spectrumBins ?? 128,
      bpmMin: opts.bpmMin ?? 65,
      bpmMax: opts.bpmMax ?? 195,
      impulseDecaySec: opts.impulseDecaySec ?? 0.14,
      useCache: opts.useCache !== false,
    });
  }

  /**
   * @remotion/media-utils getAudioData(src): async Promise<AudioData>
   */
  async function getAudioData(src, opts = {}) {
    return loadAudioSync(src, opts);
  }

  /**
   * @remotion/media-utils useAudioData(src): synchronous deterministic Tier A hook.
   */
  function useAudioData(src, opts = {}) {
    if (!src) return null;
    return loadAudioSync(src, opts);
  }

  /**
   * Next-gen multi-band physical energy hook (subBass, lowMid, vocalMid, presenceAir, rms, peak, lufs).
   */
  function useAudioBands(audioDataOrSrc, opts = {}) {
    const data = loadAudioSync(audioDataOrSrc, opts);
    if (!data) return { ...EMPTY_BANDS };

    const fps = currentFps(opts.fps);
    const frame = currentFrame(opts.frame, opts.frameOffset);
    const resolved = resolveFrameEntry(data, frame, fps);
    if (!resolved) return { ...EMPTY_BANDS };
    const fr = resolved.entry;

    const gain = typeof opts.gain === 'number' ? opts.gain : 1.0;
    const clamp01 = (x) => (x < 0 ? 0 : x > 1 ? 1 : x);

    let sub = fr.sub_bass * gain;
    let low = fr.low_mid * gain;
    let voc = fr.vocal_mid * gain;
    let air = fr.presence_air * gain;
    let rms = fr.rms * gain;

    if (opts.normalize) {
      const norms = computeBandNormalizers(data);
      sub = (fr.sub_bass / norms.sub_bass) * gain;
      low = (fr.low_mid / norms.low_mid) * gain;
      voc = (fr.vocal_mid / norms.vocal_mid) * gain;
      air = (fr.presence_air / norms.presence_air) * gain;
      rms = (fr.rms / norms.rms) * gain;
    }

    sub = clamp01(sub);
    low = clamp01(low);
    voc = clamp01(voc);
    air = clamp01(air);
    rms = clamp01(rms);

    return {
      subBass: sub,
      lowMid: low,
      vocalMid: voc,
      presenceAir: air,
      sub_bass: sub,
      low_mid: low,
      vocal_mid: voc,
      presence_air: air,
      rms,
      peak: clamp01(fr.peak * gain),
      lufs: fr.lufs,
      dominantFreqHz: fr.dominant_freq_hz,
      dominant_freq_hz: fr.dominant_freq_hz,
      onsetStrength: fr.onset_strength,
      onset_strength: fr.onset_strength,
      bpm: data.bpm,
      integratedLufs: data.integratedLufs,
    };
  }

  /**
   * Next-gen beat-locked impulse & phase hook (exponential decay curve, kick & beat triggers).
   */
  function useBeatImpulse(audioDataOrSrc, opts = {}) {
    const data = loadAudioSync(audioDataOrSrc, opts);
    if (!data) return { ...EMPTY_BEAT };

    const fps = currentFps(opts.fps);
    const frame = currentFrame(opts.frame, opts.frameOffset);
    const resolved = resolveFrameEntry(data, frame, fps);
    if (!resolved) return { ...EMPTY_BEAT };
    const fr = resolved.entry;

    const dataFps = Number(data.fps || fps);
    const customDecay = typeof opts.decaySec === 'number' && opts.decaySec > 0.005 ? opts.decaySec : null;

    let beatImp = fr.beat_impulse;
    let kickImp = fr.kick_impulse;
    if (customDecay !== null) {
      beatImp = fr.frames_since_beat >= 0 ? Math.exp(-(fr.frames_since_beat / dataFps) / customDecay) : 0;
      kickImp = fr.frames_since_kick >= 0 ? Math.exp(-(fr.frames_since_kick / dataFps) / customDecay) : 0;
    }

    const mode = opts.mode || opts.trigger || 'beat';
    const primary = mode === 'kick' ? kickImp : beatImp;

    return {
      impulse: primary,
      beatImpulse: beatImp,
      kickImpulse: kickImp,
      beatPhase: fr.beat_phase,
      isBeat: !!fr.is_beat,
      isKick: !!fr.is_kick,
      beatIndex: fr.beat_index,
      framesSinceBeat: fr.frames_since_beat,
      framesSinceKick: fr.frames_since_kick,
      onsetStrength: fr.onset_strength,
      bpm: data.bpm,
      bpmConfidence: data.bpmConfidence,
      beat_phase: fr.beat_phase,
      beat_impulse: beatImp,
      kick_impulse: kickImp,
      is_beat: !!fr.is_beat,
      is_kick: !!fr.is_kick,
    };
  }

  /**
   * Next-gen physics choreography hook: triggers a real Remotion spring() on every beat or kick hit.
   * Defaults to from=1 -> to=0 so each beat kicks to 1.0 and physically springs back to 0.0.
   */
  function useSpringOnBeat(audioDataOrSrc, opts = {}) {
    const data = loadAudioSync(audioDataOrSrc, opts);
    const fromVal = opts.from !== undefined ? Number(opts.from) : 1;
    const toVal = opts.to !== undefined ? Number(opts.to) : 0;
    if (!data) return toVal;

    const fps = currentFps(opts.fps);
    const frame = currentFrame(opts.frame, opts.frameOffset);
    const resolved = resolveFrameEntry(data, frame, fps);
    if (!resolved) return toVal;
    const fr = resolved.entry;

    const trigger = opts.trigger || opts.mode || 'beat';
    const since = trigger === 'kick' ? fr.frames_since_kick : fr.frames_since_beat;
    if (since < 0) return toVal;

    const dataFps = Number(data.fps || fps);
    const scaledFrame = Math.abs(fps - dataFps) > 1e-6 ? (since / dataFps) * fps : since;
    const springCfg = {
      damping: 12,
      stiffness: 180,
      mass: 0.75,
      ...(opts.config || {}),
    };

    return spring({
      frame: scaledFrame,
      fps,
      from: fromVal,
      to: toVal,
      config: springCfg,
      durationInFrames: opts.durationInFrames,
    });
  }

  const shim = {
    getAudioData,
    useAudioData,
    visualizeAudio,
    visualizeAudioWaveform,
    useAudioBands,
    useBeatImpulse,
    useSpringOnBeat,
    __esModule: true,
  };
  shim.default = shim;
  return shim;
}
