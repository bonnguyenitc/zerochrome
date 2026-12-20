#!/usr/bin/env python3
"""Python ctypes binding for the native AVX2/FMA Audio-Visual DSP Engine (librr_av_sync.so).

Provides:
  - analyze_audio(path, fps=30.0, fft_size=2048, spectrum_bins=64, use_cache=True)
  - analyze_pcm(samples_f32, sample_rate=44100, channels=1, fps=30.0, ...)
  - visualize_audio(audio_data, frame, fps=None, number_of_samples=64, smoothing=False)
  - Automatic ffmpeg PCM float32 decode pipe fallback for MP3/AAC/M4A/MP4/OGG/FLAC.
"""

from __future__ import annotations

import array
import ctypes
import hashlib
import json
import math
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

HERE = Path(__file__).resolve().parent
LIB_PATH = HERE / "librr_av_sync.so"
DEFAULT_CACHE_DIR = HERE / ".cache"


class _RrAvConfig(ctypes.Structure):
    _fields_ = [
        ("fps", ctypes.c_double),
        ("fft_size", ctypes.c_int),
        ("spectrum_bins", ctypes.c_int),
        ("bpm_min", ctypes.c_double),
        ("bpm_max", ctypes.c_double),
        ("impulse_decay_sec", ctypes.c_double),
    ]


class _RrAvFrame(ctypes.Structure):
    _fields_ = [
        ("frame_index", ctypes.c_int),
        ("time_sec", ctypes.c_double),
        ("sub_bass", ctypes.c_float),
        ("low_mid", ctypes.c_float),
        ("vocal_mid", ctypes.c_float),
        ("presence_air", ctypes.c_float),
        ("rms", ctypes.c_float),
        ("peak", ctypes.c_float),
        ("lufs", ctypes.c_float),
        ("onset_strength", ctypes.c_float),
        ("beat_phase", ctypes.c_float),
        ("beat_impulse", ctypes.c_float),
        ("kick_impulse", ctypes.c_float),
        ("dominant_freq_hz", ctypes.c_float),
        ("is_beat", ctypes.c_int),
        ("is_kick", ctypes.c_int),
        ("beat_index", ctypes.c_int),
        ("frames_since_beat", ctypes.c_int),
        ("frames_since_kick", ctypes.c_int),
    ]


class _RrAvAnalysis(ctypes.Structure):
    _fields_ = [
        ("sample_rate", ctypes.c_int),
        ("channels", ctypes.c_int),
        ("num_samples", ctypes.c_int),
        ("duration_sec", ctypes.c_double),
        ("fps", ctypes.c_double),
        ("fft_size", ctypes.c_int),
        ("num_frames", ctypes.c_int),
        ("spectrum_bins", ctypes.c_int),
        ("bpm", ctypes.c_double),
        ("bpm_confidence", ctypes.c_double),
        ("beat_offset_sec", ctypes.c_double),
        ("integrated_lufs", ctypes.c_double),
        ("analysis_ms", ctypes.c_double),
        ("num_beats", ctypes.c_int),
        ("num_kicks", ctypes.c_int),
        ("frames", ctypes.POINTER(_RrAvFrame)),
        ("spectrum", ctypes.POINTER(ctypes.c_float)),
        ("waveform_min", ctypes.POINTER(ctypes.c_float)),
        ("waveform_max", ctypes.POINTER(ctypes.c_float)),
    ]


_LIB: Optional[ctypes.CDLL] = None
_MEM_CACHE: Dict[str, Dict[str, Any]] = {}


def _load_lib() -> ctypes.CDLL:
    global _LIB
    if _LIB is not None:
        return _LIB
    if not LIB_PATH.exists():
        build_sh = HERE / "build.sh"
        subprocess.run(["bash", str(build_sh)], check=True, stdin=subprocess.DEVNULL)
    lib = ctypes.CDLL(str(LIB_PATH))
    lib.rr_av_default_config.argtypes = []
    lib.rr_av_default_config.restype = _RrAvConfig
    lib.rr_av_simd_info.argtypes = []
    lib.rr_av_simd_info.restype = ctypes.c_char_p
    lib.rr_av_analyze_wav.argtypes = [ctypes.c_char_p, ctypes.POINTER(_RrAvConfig)]
    lib.rr_av_analyze_wav.restype = ctypes.POINTER(_RrAvAnalysis)
    lib.rr_av_analyze_pcm_f32.argtypes = [
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(_RrAvConfig),
    ]
    lib.rr_av_analyze_pcm_f32.restype = ctypes.POINTER(_RrAvAnalysis)
    lib.rr_av_visualize_frame.argtypes = [
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_double,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_float),
    ]
    lib.rr_av_visualize_frame.restype = ctypes.c_int
    lib.rr_av_free_analysis.argtypes = [ctypes.POINTER(_RrAvAnalysis)]
    lib.rr_av_free_analysis.restype = None
    _LIB = lib
    return lib


def simd_info() -> str:
    return _load_lib().rr_av_simd_info().decode("utf-8")


def _analysis_to_dict(lib: ctypes.CDLL, ptr: ctypes.POINTER(_RrAvAnalysis)) -> Dict[str, Any]:
    a = ptr.contents
    n_frames = a.num_frames
    bins = a.spectrum_bins
    frames_out: List[Dict[str, Any]] = []
    spec_base = a.spectrum
    wf_min = a.waveform_min
    wf_max = a.waveform_max

    for f in range(n_frames):
        fr = a.frames[f]
        off = f * bins
        spec_row = [round(float(spec_base[off + b]), 5) for b in range(bins)]
        frames_out.append(
            {
                "frame": fr.frame_index,
                "time": round(float(fr.time_sec), 5),
                "sub_bass": round(float(fr.sub_bass), 5),
                "low_mid": round(float(fr.low_mid), 5),
                "vocal_mid": round(float(fr.vocal_mid), 5),
                "presence_air": round(float(fr.presence_air), 5),
                "rms": round(float(fr.rms), 5),
                "peak": round(float(fr.peak), 5),
                "lufs": round(float(fr.lufs), 3),
                "onset_strength": round(float(fr.onset_strength), 5),
                "beat_phase": round(float(fr.beat_phase), 5),
                "beat_impulse": round(float(fr.beat_impulse), 5),
                "kick_impulse": round(float(fr.kick_impulse), 5),
                "dominant_freq_hz": round(float(fr.dominant_freq_hz), 2),
                "is_beat": bool(fr.is_beat),
                "is_kick": bool(fr.is_kick),
                "beat_index": int(fr.beat_index),
                "frames_since_beat": int(fr.frames_since_beat),
                "frames_since_kick": int(fr.frames_since_kick),
                "wf_min": round(float(wf_min[f]), 5),
                "wf_max": round(float(wf_max[f]), 5),
                "spectrum": spec_row,
            }
        )

    out = {
        "simd": lib.rr_av_simd_info().decode("utf-8"),
        "sampleRate": int(a.sample_rate),
        "numberOfChannels": int(a.channels),
        "numSamples": int(a.num_samples),
        "durationInSeconds": round(float(a.duration_sec), 6),
        "fps": float(a.fps),
        "fftSize": int(a.fft_size),
        "numFrames": int(n_frames),
        "spectrumBins": int(bins),
        "bpm": round(float(a.bpm), 4),
        "bpmConfidence": round(float(a.bpm_confidence), 4),
        "beatOffsetSec": round(float(a.beat_offset_sec), 6),
        "integratedLufs": round(float(a.integrated_lufs), 3),
        "analysisMs": round(float(a.analysis_ms), 3),
        "numBeats": int(a.num_beats),
        "numKicks": int(a.num_kicks),
        "frames": frames_out,
    }
    lib.rr_av_free_analysis(ptr)
    return out


def _make_config(
    lib: ctypes.CDLL,
    fps: float = 30.0,
    fft_size: int = 2048,
    spectrum_bins: int = 64,
    bpm_min: float = 65.0,
    bpm_max: float = 195.0,
    impulse_decay_sec: float = 0.14,
) -> _RrAvConfig:
    cfg = lib.rr_av_default_config()
    cfg.fps = float(fps)
    cfg.fft_size = int(fft_size)
    cfg.spectrum_bins = int(spectrum_bins)
    cfg.bpm_min = float(bpm_min)
    cfg.bpm_max = float(bpm_max)
    cfg.impulse_decay_sec = float(impulse_decay_sec)
    return cfg


def analyze_pcm(
    samples: Union[Sequence[float], bytes, bytearray, memoryview, "array.array"],
    sample_rate: int = 44100,
    channels: int = 1,
    fps: float = 30.0,
    fft_size: int = 2048,
    spectrum_bins: int = 64,
    bpm_min: float = 65.0,
    bpm_max: float = 195.0,
    impulse_decay_sec: float = 0.14,
) -> Dict[str, Any]:
    """Analyze mono float32 PCM samples directly in native C/AVX2."""
    lib = _load_lib()
    cfg = _make_config(lib, fps, fft_size, spectrum_bins, bpm_min, bpm_max, impulse_decay_sec)

    if isinstance(samples, (bytes, bytearray, memoryview)):
        raw = bytes(samples)
        n = len(raw) // 4
        buf = (ctypes.c_float * n).from_buffer_copy(raw[: n * 4])
    elif isinstance(samples, array.array) and samples.typecode == "f":
        n = len(samples)
        buf = (ctypes.c_float * n).from_buffer(samples)
    else:
        arr = array.array("f", samples)
        n = len(arr)
        buf = (ctypes.c_float * n).from_buffer(arr)

    ptr = lib.rr_av_analyze_pcm_f32(buf, n, int(sample_rate), int(channels), ctypes.byref(cfg))
    if not ptr:
        raise RuntimeError("rr_av_analyze_pcm_f32 failed")
    return _analysis_to_dict(lib, ptr)


def _decode_with_ffmpeg_f32(audio_path: Path, sample_rate: int = 44100) -> bytes:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(audio_path),
            "-vn",
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(
            f"ffmpeg decode failed for {audio_path}: {proc.stderr.decode('utf-8', 'replace').strip()}"
        )
    return proc.stdout


def analyze_audio(
    audio_path: Union[str, Path],
    fps: float = 30.0,
    fft_size: int = 2048,
    spectrum_bins: int = 64,
    bpm_min: float = 65.0,
    bpm_max: float = 195.0,
    impulse_decay_sec: float = 0.14,
    use_cache: bool = True,
    cache_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Analyze a WAV (native C mmap reader) or any MP3/AAC/M4A/MP4 (auto ffmpeg pipe)."""
    p = Path(audio_path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Audio file not found: {p}")

    st = p.stat()
    cache_key_str = f"{p}|{st.st_mtime_ns}|{st.st_size}|{fps}|{fft_size}|{spectrum_bins}|{bpm_min}|{bpm_max}|{impulse_decay_sec}"
    cache_hash = hashlib.sha256(cache_key_str.encode("utf-8")).hexdigest()[:24]

    if use_cache and cache_hash in _MEM_CACHE:
        return _MEM_CACHE[cache_hash]

    cdir = Path(cache_dir) if cache_dir else DEFAULT_CACHE_DIR
    cfile = cdir / f"{cache_hash}.json"
    if use_cache and cfile.is_file():
        data = json.loads(cfile.read_text(encoding="utf-8"))
        _MEM_CACHE[cache_hash] = data
        return data

    lib = _load_lib()
    cfg = _make_config(lib, fps, fft_size, spectrum_bins, bpm_min, bpm_max, impulse_decay_sec)

    if p.suffix.lower() == ".wav":
        ptr = lib.rr_av_analyze_wav(str(p).encode("utf-8"), ctypes.byref(cfg))
        if not ptr:
            # Fallback to ffmpeg if exotic WAV codec (e.g. ADPCM / compressed WAV)
            pcm = _decode_with_ffmpeg_f32(p, sample_rate=44100)
            result = analyze_pcm(
                pcm,
                sample_rate=44100,
                channels=2,
                fps=fps,
                fft_size=fft_size,
                spectrum_bins=spectrum_bins,
                bpm_min=bpm_min,
                bpm_max=bpm_max,
                impulse_decay_sec=impulse_decay_sec,
            )
        else:
            result = _analysis_to_dict(lib, ptr)
    else:
        pcm = _decode_with_ffmpeg_f32(p, sample_rate=44100)
        result = analyze_pcm(
            pcm,
            sample_rate=44100,
            channels=2,
            fps=fps,
            fft_size=fft_size,
            spectrum_bins=spectrum_bins,
            bpm_min=bpm_min,
            bpm_max=bpm_max,
            impulse_decay_sec=impulse_decay_sec,
        )

    result["sourcePath"] = str(p)
    if use_cache:
        cdir.mkdir(parents=True, exist_ok=True)
        cfile.write_text(json.dumps(result), encoding="utf-8")
        _MEM_CACHE[cache_hash] = result
    return result


def visualize_audio(
    audio_data: Dict[str, Any],
    frame: int,
    fps: Optional[float] = None,
    number_of_samples: int = 64,
    smoothing: bool = False,
) -> List[float]:
    """Remotion-compatible visualizeAudio() over analyzed telemetry (power-of-2 bins in 16..512)."""
    if number_of_samples < 16 or number_of_samples > 512 or (number_of_samples & (number_of_samples - 1)) != 0:
        raise ValueError(f"number_of_samples must be a power of 2 in [16, 512], got {number_of_samples}")

    frames = audio_data.get("frames") or []
    if not frames:
        return [0.0] * number_of_samples

    data_fps = float(audio_data.get("fps", 30.0))
    use_fps = float(fps) if fps else data_fps
    idx = int(round((float(frame) / use_fps) * data_fps)) if abs(use_fps - data_fps) > 1e-6 else int(frame)
    idx = max(0, min(len(frames) - 1, idx))

    def _rebin(raw_bins: List[float], target: int) -> List[float]:
        src_n = len(raw_bins)
        if src_n == target:
            return [max(0.0, min(1.0, float(v))) for v in raw_bins]
        if src_n > target and src_n % target == 0:
            g = src_n // target
            return [max(0.0, min(1.0, max(raw_bins[i * g : (i + 1) * g]))) for i in range(target)]
        out = []
        for i in range(target):
            pos = (i * (src_n - 1)) / max(1, target - 1)
            i0 = int(math.floor(pos))
            i1 = min(src_n - 1, i0 + 1)
            frac = pos - i0
            v = raw_bins[i0] * (1.0 - frac) + raw_bins[i1] * frac
            out.append(max(0.0, min(1.0, float(v))))
        return out

    cur = _rebin(frames[idx]["spectrum"], number_of_samples)
    if smoothing and idx > 0:
        prev = _rebin(frames[idx - 1]["spectrum"], number_of_samples)
        return [round(0.65 * c + 0.35 * p, 5) for c, p in zip(cur, prev)]
    return cur


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: av_sync.py <audio_file> [fps] [bins] [out.json]")
        sys.exit(2)
    src = sys.argv[1]
    fps_arg = float(sys.argv[2]) if len(sys.argv) > 2 else 30.0
    bins_arg = int(sys.argv[3]) if len(sys.argv) > 3 else 64
    res = analyze_audio(src, fps=fps_arg, spectrum_bins=bins_arg, use_cache=False)
    if len(sys.argv) > 4:
        Path(sys.argv[4]).write_text(json.dumps(res, indent=2), encoding="utf-8")
        print(f"Wrote {sys.argv[4]} (bpm={res['bpm']}, ms={res['analysisMs']}, beats={res['numBeats']})")
    else:
        print(json.dumps({k: v for k, v in res.items() if k != "frames"}, indent=2))
