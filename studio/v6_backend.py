#!/usr/bin/env python3
"""Studio v6 backend integration: GPU preview, 8ms AVX2 audio sync & AI Video Director.

Strictly confined to workspace/asset roots (ERR_PATH_ESCAPE on traversal/escape).
Integrates (read-only imports, zero edits to upstream tools):
  - tools/skia_gpu/gpu_rscene_runner.py (Vulkan WGSL GPU preview with clean CPU fallback)
  - tools/av_sync/av_sync.py + librr_av_sync.so (AVX2/FMA beat/BPM/LUFS/4-band analysis)
  - tools/director/{perceptual_audit,rscene_parser,self_heal}.py (AI Video Director)
"""

from __future__ import annotations

import collections
import ctypes
import io
import json
import re
import sys
import tempfile
import threading
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
AV_SYNC_DIR = TOOLS_DIR / "av_sync"
SKIA_GPU_DIR = TOOLS_DIR / "skia_gpu"

for _p in (str(TOOLS_DIR), str(AV_SYNC_DIR), str(SKIA_GPU_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from PIL import Image as _PILImage  # type: ignore

    HAS_PIL = True
except Exception:  # pragma: no cover
    _PILImage = None
    HAS_PIL = False

AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".flac", ".mp4", ".mov", ".mkv", ".webm", ".opus"}
)
VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"})
SCENE_EXTENSIONS: frozenset[str] = frozenset({".rscene"})
MEDIA_DIRECTIVES: frozenset[str] = frozenset({"IMG", "IMG_MASK", "VIDEO", "SPRITE", "AUDIO_FILE"})
_QUOTED_RE = re.compile(r'"([^"]*)"')

_GPU_LOCK = threading.Lock()
_GPU_MOD: Any = None
_GPU_MOD_CHECKED = False
_GPU_AVAILABLE: bool | None = None

_AV_SYNC_MOD: Any = None
_AV_SYNC_LOCK = threading.Lock()
_AV_CACHE_LOCK = threading.Lock()
_AV_MEM_CACHE: "collections.OrderedDict[tuple[Any, ...], dict[str, Any]]" = collections.OrderedDict()
_AV_MEM_CACHE_MAX = 16

_DIRECTOR_MODS: tuple[Any, Any, Any] | None = None
_DIRECTOR_LOCK = threading.Lock()


class V6PathError(Exception):
    """Structured workspace jail / validation error matching Studio v5 conventions."""

    def __init__(self, code: str, message: str, status: int = int(HTTPStatus.BAD_REQUEST)) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = int(status)


def normalize_allowed_roots(asset_root: Path | None, scenes_dir: Path | None) -> list[Path]:
    """Return deduplicated resolved workspace jail roots."""
    roots: list[Path] = []
    for cand in (asset_root, scenes_dir):
        if cand is not None:
            try:
                res = Path(cand).resolve()
                if res not in roots:
                    roots.append(res)
            except OSError:
                pass
    if not roots:
        roots.append(REPO_ROOT.resolve())
    return roots


def _is_within_any(resolved: Path, roots: list[Path]) -> bool:
    for root in roots:
        try:
            if resolved.is_relative_to(root):
                return True
        except (OSError, ValueError):
            continue
    return False


def _display_rel(resolved: Path, roots: list[Path]) -> str:
    for root in roots:
        try:
            if resolved.is_relative_to(root):
                return resolved.relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
    return resolved.name


def resolve_confined_path(
    raw_path: Any,
    allowed_roots: list[Path],
    *,
    allowed_exts: frozenset[str] | None = None,
    must_exist: bool = True,
) -> tuple[str, Path]:
    """Strictly confine *raw_path* inside *allowed_roots*.

    Accepts either:
      - A relative path resolved against allowed_roots (rejects `..` escaping root)
      - An absolute path ONLY IF its resolved target lies strictly within allowed_roots
    Never includes resolved host paths in error messages.
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise V6PathError("ERR_INVALID_CONFIG", "path must be a non-empty string", HTTPStatus.BAD_REQUEST)
    raw = raw_path.strip().replace("\\", "/")
    if "\x00" in raw or re.match(r"^[A-Za-z]:", raw):
        raise V6PathError("ERR_PATH_ESCAPE", "path escapes allowed workspace root", HTTPStatus.BAD_REQUEST)
    if not allowed_roots:
        raise V6PathError("ERR_PATH_ESCAPE", "path escapes allowed workspace root", HTTPStatus.BAD_REQUEST)

    resolved: Path | None = None
    if raw.startswith("/"):
        try:
            cand = Path(raw).resolve(strict=False)
        except OSError:
            raise V6PathError("ERR_PATH_ESCAPE", "path escapes allowed workspace root", HTTPStatus.BAD_REQUEST)
        if not _is_within_any(cand, allowed_roots):
            raise V6PathError("ERR_PATH_ESCAPE", "path escapes allowed workspace root", HTTPStatus.BAD_REQUEST)
        resolved = cand
    else:
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts:
            raise V6PathError("ERR_INVALID_CONFIG", "path must not be empty", HTTPStatus.BAD_REQUEST)
        # First check for direct traversal attempts against all roots.
        first_valid: Path | None = None
        any_within = False
        for root in allowed_roots:
            try:
                cand = (root / raw).resolve(strict=False)
            except OSError:
                continue
            if cand.is_relative_to(root):
                any_within = True
                if cand.is_file():
                    resolved = cand
                    break
                if first_valid is None:
                    first_valid = cand
        if not any_within:
            raise V6PathError("ERR_PATH_ESCAPE", "path escapes allowed workspace root", HTTPStatus.BAD_REQUEST)
        if resolved is None:
            resolved = first_valid

    assert resolved is not None
    if not _is_within_any(resolved, allowed_roots):
        raise V6PathError("ERR_PATH_ESCAPE", "path escapes allowed workspace root", HTTPStatus.BAD_REQUEST)

    if allowed_exts is not None and resolved.suffix.lower() not in allowed_exts:
        raise V6PathError(
            "ERR_INVALID_CONFIG",
            f"unsupported file extension '{resolved.suffix or '(none)'}'",
            HTTPStatus.BAD_REQUEST,
        )

    if must_exist:
        if not resolved.is_file():
            raise V6PathError("ERR_NOT_FOUND", "requested file not found", HTTPStatus.NOT_FOUND)
    elif resolved.exists() and not resolved.is_file():
        raise V6PathError("ERR_INVALID_CONFIG", "target path is not a regular file", HTTPStatus.BAD_REQUEST)

    return _display_rel(resolved, allowed_roots), resolved


def validate_scene_media_paths(scene_text: str, allowed_roots: list[Path]) -> None:
    """Reject any quoted media path in `.rscene` directives that escapes *allowed_roots*."""
    if not scene_text or not allowed_roots:
        return
    for line_no, raw in enumerate(scene_text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split(None, 1)
        if not parts or parts[0] not in MEDIA_DIRECTIVES:
            continue
        m = _QUOTED_RE.search(stripped)
        if not m:
            continue
        media_ref = m.group(1).strip()
        if not media_ref:
            continue
        if "\x00" in media_ref or re.match(r"^[A-Za-z]:", media_ref):
            raise V6PathError(
                "ERR_PATH_ESCAPE",
                f"media path on line {line_no} escapes allowed workspace root",
                HTTPStatus.BAD_REQUEST,
            )
        if media_ref.startswith("/"):
            try:
                cand = Path(media_ref).resolve(strict=False)
            except OSError:
                raise V6PathError(
                    "ERR_PATH_ESCAPE",
                    f"media path on line {line_no} escapes allowed workspace root",
                    HTTPStatus.BAD_REQUEST,
                )
            if not _is_within_any(cand, allowed_roots):
                raise V6PathError(
                    "ERR_PATH_ESCAPE",
                    f"media path on line {line_no} escapes allowed workspace root",
                    HTTPStatus.BAD_REQUEST,
                )
        else:
            ok_any = False
            for root in allowed_roots:
                try:
                    cand = (root / media_ref).resolve(strict=False)
                except OSError:
                    continue
                if cand.is_relative_to(root):
                    ok_any = True
                    break
            if not ok_any:
                raise V6PathError(
                    "ERR_PATH_ESCAPE",
                    f"media path on line {line_no} escapes allowed workspace root",
                    HTTPStatus.BAD_REQUEST,
                )


def extract_first_audio_file_from_scene(scene_text: str) -> str | None:
    """Return the quoted path from the first AUDIO_FILE directive in *scene_text*, if any."""
    for raw in scene_text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("AUDIO_FILE "):
            m = _QUOTED_RE.search(s)
            if m and m.group(1).strip():
                return m.group(1).strip()
    return None


# ---------------------------------------------------------------------------
# 1. Vulkan / Skia GPU Preview Backend
# ---------------------------------------------------------------------------

def _load_gpu_module() -> Any:
    global _GPU_MOD, _GPU_MOD_CHECKED
    if _GPU_MOD_CHECKED:
        return _GPU_MOD
    with _GPU_LOCK:
        if _GPU_MOD_CHECKED:
            return _GPU_MOD
        try:
            import gpu_rscene_runner  # type: ignore

            _GPU_MOD = gpu_rscene_runner
        except Exception:
            _GPU_MOD = None
        _GPU_MOD_CHECKED = True
        return _GPU_MOD


def is_gpu_backend_available() -> bool:
    global _GPU_AVAILABLE
    if _GPU_AVAILABLE is not None:
        return _GPU_AVAILABLE
    mod = _load_gpu_module()
    if mod is None:
        _GPU_AVAILABLE = False
        return False
    with _GPU_LOCK:
        if _GPU_AVAILABLE is not None:
            return _GPU_AVAILABLE
        try:
            _GPU_AVAILABLE = bool(mod.is_gpu_available())
        except Exception:
            _GPU_AVAILABLE = False
        return _GPU_AVAILABLE


def render_gpu_preview_frame(
    scene_text: str,
    frame: int,
    out_w: int,
    out_h: int,
    fmt: str,
    *,
    asset_root: Path | None,
    allowed_roots: list[Path],
) -> tuple[bytes, dict[str, Any]]:
    """Render a single preview frame via Vulkan WGSL GPU (`gpu_rscene_runner.py`).

    Returns `(body_bytes, meta)` where `body_bytes` is PNG (`fmt == 'png'`) or
    exact `out_w * out_h * 3` RGB24 bytes (`fmt == 'raw'`).
    Raises V6PathError on media path escape or RuntimeError when GPU is unavailable.
    """
    validate_scene_media_paths(scene_text, allowed_roots)
    if not is_gpu_backend_available():
        raise RuntimeError("GPU backend unavailable")
    mod = _load_gpu_module()
    if mod is None:
        raise RuntimeError("GPU runner module unavailable")

    t0 = time.perf_counter()
    with _GPU_LOCK:
        rgba, native_w, native_h, gpu_ms = mod.render_still_gpu(
            scene_text,
            frame=int(frame),
            asset_root=str(asset_root) if asset_root is not None else None,
        )

    rgb = rgba[..., :3]
    if (out_w, out_h) != (int(native_w), int(native_h)):
        if HAS_PIL and _PILImage is not None:
            im = _PILImage.fromarray(rgb, mode="RGB").resize((int(out_w), int(out_h)), _PILImage.BILINEAR)
            if fmt == "png":
                buf = io.BytesIO()
                im.save(buf, format="PNG", compress_level=1)
                body = buf.getvalue()
            else:
                body = im.tobytes()
        else:
            # Pure-numpy nearest fallback if Pillow were absent
            import numpy as np

            ys = (np.linspace(0, rgb.shape[0] - 1, out_h)).astype(np.int32)
            xs = (np.linspace(0, rgb.shape[1] - 1, out_w)).astype(np.int32)
            resized = np.ascontiguousarray(rgb[ys][:, xs])
            if fmt == "png":
                body = mod.encode_png_rgba(resized)
            else:
                body = resized.tobytes()
    else:
        if fmt == "png":
            if HAS_PIL and _PILImage is not None:
                buf = io.BytesIO()
                _PILImage.fromarray(rgb, mode="RGB").save(buf, format="PNG", compress_level=1)
                body = buf.getvalue()
            else:
                body = mod.encode_png_rgba(rgba)
        else:
            body = rgb.tobytes() if rgb.flags["C_CONTIGUOUS"] else bytes(rgb.copy())

    total_ms = (time.perf_counter() - t0) * 1000.0
    return body, {
        "backend": "gpu",
        "mode": "gpu_vulkan_wgsl",
        "gpu_ms": round(float(gpu_ms), 2),
        "wall_ms": round(total_ms, 2),
        "native_w": int(native_w),
        "native_h": int(native_h),
    }


# ---------------------------------------------------------------------------
# 2. Native AVX2 Beat-Locked Audio Analysis & Telemetry
# ---------------------------------------------------------------------------

def _load_av_sync() -> Any:
    global _AV_SYNC_MOD
    if _AV_SYNC_MOD is not None:
        return _AV_SYNC_MOD
    with _AV_SYNC_LOCK:
        if _AV_SYNC_MOD is not None:
            return _AV_SYNC_MOD
        import av_sync  # type: ignore

        av_sync._load_lib()
        _AV_SYNC_MOD = av_sync
        return _AV_SYNC_MOD


def _extract_fast_wav_analysis(
    av_sync_mod: Any,
    audio_path: Path,
    *,
    fps: float,
    fft_size: int,
    spectrum_bins: int,
    include_spectrum: bool,
) -> dict[str, Any] | None:
    """Fast direct ctypes extraction through `av_sync._load_lib()` for WAV files.

    Avoids constructing 34k+ spectrum Python floats when `include_spectrum=False`,
    keeping cold end-to-end analysis + JSON build well under 15–20 ms.
    """
    lib = av_sync_mod._load_lib()
    cfg = av_sync_mod._make_config(lib, fps=fps, fft_size=fft_size, spectrum_bins=spectrum_bins)
    ptr = lib.rr_av_analyze_wav(str(audio_path).encode("utf-8"), ctypes.byref(cfg))
    if not ptr:
        return None
    try:
        a = ptr.contents
        n_frames = int(a.num_frames)
        bins = int(a.spectrum_bins)
        frames_ptr = a.frames
        wf_min_ptr = a.waveform_min
        wf_max_ptr = a.waveform_max
        spec_ptr = a.spectrum

        frames_out: list[dict[str, Any]] = []
        beat_frames: list[int] = []
        kick_frames: list[int] = []
        wf_min_arr: list[float] = []
        wf_max_arr: list[float] = []
        rms_arr: list[float] = []
        sub_arr: list[float] = []
        low_arr: list[float] = []
        vox_arr: list[float] = []
        air_arr: list[float] = []

        for f in range(n_frames):
            fr = frames_ptr[f]
            sb = round(float(fr.sub_bass), 4)
            lm = round(float(fr.low_mid), 4)
            vm = round(float(fr.vocal_mid), 4)
            pa = round(float(fr.presence_air), 4)
            rms_v = round(float(fr.rms), 4)
            wmin = round(float(wf_min_ptr[f]), 4)
            wmax = round(float(wf_max_ptr[f]), 4)
            is_b = bool(fr.is_beat)
            is_k = bool(fr.is_kick)
            if is_b:
                beat_frames.append(int(fr.frame_index))
            if is_k:
                kick_frames.append(int(fr.frame_index))
            wf_min_arr.append(wmin)
            wf_max_arr.append(wmax)
            rms_arr.append(rms_v)
            sub_arr.append(sb)
            low_arr.append(lm)
            vox_arr.append(vm)
            air_arr.append(pa)

            item: dict[str, Any] = {
                "frame": int(fr.frame_index),
                "time": round(float(fr.time_sec), 4),
                "sub_bass": sb,
                "low_mid": lm,
                "vocal_mid": vm,
                "presence_air": pa,
                "rms": rms_v,
                "peak": round(float(fr.peak), 4),
                "lufs": round(float(fr.lufs), 2),
                "onset_strength": round(float(fr.onset_strength), 4),
                "beat_phase": round(float(fr.beat_phase), 4),
                "beat_impulse": round(float(fr.beat_impulse), 4),
                "kick_impulse": round(float(fr.kick_impulse), 4),
                "dominant_freq_hz": round(float(fr.dominant_freq_hz), 1),
                "is_beat": is_b,
                "is_kick": is_k,
                "beat_index": int(fr.beat_index),
                "wf_min": wmin,
                "wf_max": wmax,
            }
            if include_spectrum:
                off = f * bins
                item["spectrum"] = [round(float(spec_ptr[off + b]), 4) for b in range(bins)]
            frames_out.append(item)

        return {
            "simd": lib.rr_av_simd_info().decode("utf-8"),
            "sampleRate": int(a.sample_rate),
            "sample_rate": int(a.sample_rate),
            "numberOfChannels": int(a.channels),
            "channels": int(a.channels),
            "numSamples": int(a.num_samples),
            "durationInSeconds": round(float(a.duration_sec), 4),
            "duration_sec": round(float(a.duration_sec), 4),
            "fps": float(a.fps),
            "fftSize": int(a.fft_size),
            "numFrames": n_frames,
            "num_frames": n_frames,
            "spectrumBins": bins,
            "bpm": round(float(a.bpm), 3),
            "bpmConfidence": round(float(a.bpm_confidence), 4),
            "bpm_confidence": round(float(a.bpm_confidence), 4),
            "beatOffsetSec": round(float(a.beat_offset_sec), 5),
            "beat_offset_sec": round(float(a.beat_offset_sec), 5),
            "integratedLufs": round(float(a.integrated_lufs), 3),
            "integrated_lufs": round(float(a.integrated_lufs), 3),
            "analysisMs": round(float(a.analysis_ms), 3),
            "analysis_ms": round(float(a.analysis_ms), 3),
            "numBeats": int(a.num_beats),
            "num_beats": int(a.num_beats),
            "numKicks": int(a.num_kicks),
            "num_kicks": int(a.num_kicks),
            "beat_frames": beat_frames,
            "kick_frames": kick_frames,
            "waveform": {"min": wf_min_arr, "max": wf_max_arr, "rms": rms_arr},
            "bands": {
                "sub_bass": sub_arr,
                "low_mid": low_arr,
                "vocal_mid": vox_arr,
                "presence_air": air_arr,
            },
            "frames": frames_out,
        }
    finally:
        lib.rr_av_free_analysis(ptr)


def _format_av_sync_result(raw: dict[str, Any], *, include_spectrum: bool) -> dict[str, Any]:
    raw_frames = raw.get("frames") or []
    beat_frames: list[int] = []
    kick_frames: list[int] = []
    wf_min_arr: list[float] = []
    wf_max_arr: list[float] = []
    rms_arr: list[float] = []
    sub_arr: list[float] = []
    low_arr: list[float] = []
    vox_arr: list[float] = []
    air_arr: list[float] = []
    frames_out: list[dict[str, Any]] = []

    for fr in raw_frames:
        fidx = int(fr.get("frame", 0))
        if fr.get("is_beat"):
            beat_frames.append(fidx)
        if fr.get("is_kick"):
            kick_frames.append(fidx)
        wf_min_arr.append(float(fr.get("wf_min", 0.0)))
        wf_max_arr.append(float(fr.get("wf_max", 0.0)))
        rms_arr.append(float(fr.get("rms", 0.0)))
        sub_arr.append(float(fr.get("sub_bass", 0.0)))
        low_arr.append(float(fr.get("low_mid", 0.0)))
        vox_arr.append(float(fr.get("vocal_mid", 0.0)))
        air_arr.append(float(fr.get("presence_air", 0.0)))
        if include_spectrum:
            frames_out.append(fr)
        else:
            trimmed = {k: v for k, v in fr.items() if k != "spectrum"}
            frames_out.append(trimmed)

    return {
        "simd": raw.get("simd", "AVX2+FMA"),
        "sampleRate": int(raw.get("sampleRate", 44100)),
        "sample_rate": int(raw.get("sampleRate", 44100)),
        "numberOfChannels": int(raw.get("numberOfChannels", 2)),
        "channels": int(raw.get("numberOfChannels", 2)),
        "numSamples": int(raw.get("numSamples", 0)),
        "durationInSeconds": float(raw.get("durationInSeconds", 0.0)),
        "duration_sec": float(raw.get("durationInSeconds", 0.0)),
        "fps": float(raw.get("fps", 30.0)),
        "fftSize": int(raw.get("fftSize", 2048)),
        "numFrames": int(raw.get("numFrames", len(frames_out))),
        "num_frames": int(raw.get("numFrames", len(frames_out))),
        "spectrumBins": int(raw.get("spectrumBins", 32)),
        "bpm": float(raw.get("bpm", 0.0)),
        "bpmConfidence": float(raw.get("bpmConfidence", 0.0)),
        "bpm_confidence": float(raw.get("bpmConfidence", 0.0)),
        "beatOffsetSec": float(raw.get("beatOffsetSec", 0.0)),
        "beat_offset_sec": float(raw.get("beatOffsetSec", 0.0)),
        "integratedLufs": float(raw.get("integratedLufs", -70.0)),
        "integrated_lufs": float(raw.get("integratedLufs", -70.0)),
        "analysisMs": float(raw.get("analysisMs", 0.0)),
        "analysis_ms": float(raw.get("analysisMs", 0.0)),
        "numBeats": int(raw.get("numBeats", len(beat_frames))),
        "num_beats": int(raw.get("numBeats", len(beat_frames))),
        "numKicks": int(raw.get("numKicks", len(kick_frames))),
        "num_kicks": int(raw.get("numKicks", len(kick_frames))),
        "beat_frames": beat_frames,
        "kick_frames": kick_frames,
        "waveform": {"min": wf_min_arr, "max": wf_max_arr, "rms": rms_arr},
        "bands": {
            "sub_bass": sub_arr,
            "low_mid": low_arr,
            "vocal_mid": vox_arr,
            "presence_air": air_arr,
        },
        "frames": frames_out,
    }


def analyze_audio_file(
    audio_path: Path,
    source_label: str,
    *,
    fps: float = 30.0,
    fft_size: int = 2048,
    spectrum_bins: int = 32,
    use_cache: bool = True,
    include_spectrum: bool = False,
) -> dict[str, Any]:
    """Analyze a confined audio/video file via native AVX2 `librr_av_sync.so`."""
    t0 = time.perf_counter()
    st = audio_path.stat()
    cache_key = (
        str(audio_path),
        st.st_mtime_ns,
        st.st_size,
        round(float(fps), 3),
        int(fft_size),
        int(spectrum_bins),
        bool(include_spectrum),
    )

    if use_cache:
        with _AV_CACHE_LOCK:
            hit = _AV_MEM_CACHE.get(cache_key)
            if hit is not None:
                _AV_MEM_CACHE.move_to_end(cache_key)
                out = dict(hit)
                out["cache"] = "hit"
                out["http_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
                return out

    av_sync_mod = _load_av_sync()
    result: dict[str, Any] | None = None
    if audio_path.suffix.lower() == ".wav":
        result = _extract_fast_wav_analysis(
            av_sync_mod,
            audio_path,
            fps=fps,
            fft_size=fft_size,
            spectrum_bins=spectrum_bins,
            include_spectrum=include_spectrum,
        )
    if result is None:
        raw = av_sync_mod.analyze_audio(
            audio_path,
            fps=fps,
            fft_size=fft_size,
            spectrum_bins=spectrum_bins,
            use_cache=use_cache,
        )
        result = _format_av_sync_result(raw, include_spectrum=include_spectrum)

    result["ok"] = True
    result["source"] = source_label
    result["cache"] = "miss"
    result["http_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

    if use_cache:
        with _AV_CACHE_LOCK:
            _AV_MEM_CACHE[cache_key] = dict(result)
            while len(_AV_MEM_CACHE) > _AV_MEM_CACHE_MAX:
                _AV_MEM_CACHE.popitem(last=False)

    return result


def analyze_wav_bytes(
    wav_bytes: bytes,
    source_label: str,
    *,
    fps: float = 30.0,
    fft_size: int = 2048,
    spectrum_bins: int = 32,
    include_spectrum: bool = False,
) -> dict[str, Any]:
    """Analyze synthesized WAV bytes (e.g. from active scene's audio mix)."""
    with tempfile.NamedTemporaryFile(prefix="studio-v6-audio-", suffix=".wav", delete=True) as tf:
        tf.write(wav_bytes)
        tf.flush()
        return analyze_audio_file(
            Path(tf.name),
            source_label,
            fps=fps,
            fft_size=fft_size,
            spectrum_bins=spectrum_bins,
            use_cache=False,
            include_spectrum=include_spectrum,
        )


# ---------------------------------------------------------------------------
# 3. Autonomous AI Video Director Integration
# ---------------------------------------------------------------------------

def _load_director() -> tuple[Any, Any, Any]:
    global _DIRECTOR_MODS
    if _DIRECTOR_MODS is not None:
        return _DIRECTOR_MODS
    with _DIRECTOR_LOCK:
        if _DIRECTOR_MODS is not None:
            return _DIRECTOR_MODS
        from director import perceptual_audit, rscene_parser, self_heal  # type: ignore

        _DIRECTOR_MODS = (perceptual_audit, rscene_parser, self_heal)
        return _DIRECTOR_MODS


def _sanitize_paths(obj: Any, allowed_roots: list[Path]) -> Any:
    """Replace any host absolute path inside allowed_roots with its clean relative label."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ("path", "patched_rscene_path") and isinstance(v, str) and v.startswith("/"):
                try:
                    out[k] = _display_rel(Path(v).resolve(strict=False), allowed_roots)
                except OSError:
                    out[k] = Path(v).name
            else:
                out[k] = _sanitize_paths(v, allowed_roots)
        return out
    if isinstance(obj, list):
        return [_sanitize_paths(x, allowed_roots) for x in obj]
    return obj


def director_check_layout(
    scene_text: str,
    *,
    asset_root: Path | None,
    allowed_roots: list[Path],
    safe_margin_ratio: float = 0.05,
    frame: int = 0,
) -> dict[str, Any]:
    """Run static layout, 5% title-safe margin, OOB clipping, and text overlap check."""
    validate_scene_media_paths(scene_text, allowed_roots)
    t0 = time.perf_counter()
    _audit_mod, parser_mod, _heal_mod = _load_director()
    report = parser_mod.check_layout(
        scene_text,
        asset_root=asset_root,
        safe_margin_ratio=safe_margin_ratio,
    )
    parsed = parser_mod.parse_rscene(scene_text, asset_root=asset_root)
    f_clamped = max(0, min(max(0, parsed.duration - 1), int(frame)))
    elems = parsed.elements_at(f_clamped)
    mx = parsed.width * safe_margin_ratio
    my = parsed.height * safe_margin_ratio
    elem_boxes = [
        {
            "line": el.line_no,
            "kind": el.kind,
            "bbox": [round(el.x0, 1), round(el.y0, 1), round(el.x1, 1), round(el.y1, 1)],
            "text": el.text or (Path(el.path).name if el.path else ""),
            "is_background": bool(el.is_background),
            "alpha": int(el.alpha),
        }
        for el in elems
        if el.kind in ("TEXT", "VTEXT", "RECT", "SPRITE")
    ]
    out = dict(report)
    out["ok"] = True
    out["width"] = parsed.width
    out["height"] = parsed.height
    out["fps"] = parsed.fps
    out["duration"] = parsed.duration
    out["safe_margin_ratio"] = safe_margin_ratio
    out["safe_rect"] = [round(mx, 1), round(my, 1), round(parsed.width - mx, 1), round(parsed.height - my, 1)]
    out["frame"] = f_clamped
    out["elements_at_frame"] = elem_boxes
    out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return out


def director_audit(
    *,
    video_path: Path | None = None,
    rscene_path: Path | None = None,
    rscene_text: str | None = None,
    asset_root: Path | None = None,
    allowed_roots: list[Path],
    max_frames: int = 36,
    scale_width: int = 640,
    binary_path: Path | None = None,
) -> dict[str, Any]:
    """Run full AI Video Director perceptual + WCAG + layout + temporal + EBU R128 audit."""
    if rscene_text is not None:
        validate_scene_media_paths(rscene_text, allowed_roots)
    elif rscene_path is not None:
        txt = rscene_path.read_text(encoding="utf-8", errors="replace")
        validate_scene_media_paths(txt, allowed_roots)
        rscene_text = txt

    t0 = time.perf_counter()
    audit_mod, parser_mod, _heal_mod = _load_director()

    frames_override = None
    # When auditing an .rscene without a video_path, render with the configured server binary_path.
    if video_path is None and rscene_text is not None and binary_path is not None:
        parsed = parser_mod.parse_rscene(rscene_text, asset_root=asset_root)
        step = max(1, (parsed.duration + max_frames - 1) // max(1, max_frames))
        wanted = list(range(0, parsed.duration, step))
        if parsed.duration > 0 and (parsed.duration - 1) not in wanted:
            wanted.append(parsed.duration - 1)
        frames_override, _ = audit_mod.render_rscene_frames_native(
            rscene_text,
            frames_to_render=wanted,
            asset_root=asset_root,
            binary=binary_path,
        )

    report = audit_mod.audit_video(
        video_path=video_path,
        rscene_path=rscene_path,
        rscene_text=rscene_text,
        asset_root=asset_root,
        max_frames=max_frames,
        scale_width=scale_width,
        frames_override=frames_override,
    )
    sanitized = _sanitize_paths(report, allowed_roots)
    sanitized["ok"] = True
    sanitized["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return sanitized


def director_self_heal(
    *,
    scene_text: str | None = None,
    scene_path: Path | None = None,
    out_rscene: Path | None = None,
    asset_root: Path | None = None,
    allowed_roots: list[Path],
    max_iterations: int = 3,
    binary_path: Path | None = None,
    use_demo_defective: bool = False,
) -> dict[str, Any]:
    """Run closed-loop autonomous `.rscene` self-healing and return full before/after proof."""
    t0 = time.perf_counter()
    _audit_mod, _parser_mod, heal_mod = _load_director()
    if scene_text is None and scene_path is None and use_demo_defective:
        scene_text = heal_mod.make_defective_demo_scene()
    if scene_text is not None:
        validate_scene_media_paths(scene_text, allowed_roots)
    elif scene_path is not None:
        txt = scene_path.read_text(encoding="utf-8", errors="replace")
        validate_scene_media_paths(txt, allowed_roots)
        scene_text = txt

    kwargs: dict[str, Any] = {
        "scene_text": scene_text,
        "scene_path": scene_path if scene_text is None else None,
        "asset_root": asset_root,
        "max_iterations": max(1, min(5, int(max_iterations))),
        "out_rscene": out_rscene,
    }
    if binary_path is not None:
        kwargs["binary"] = binary_path

    report = heal_mod.self_heal_rscene(**kwargs)
    sanitized = _sanitize_paths(report, allowed_roots)
    sanitized["ok"] = True
    sanitized["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return sanitized


def get_defective_demo_scene() -> str:
    _audit_mod, _parser_mod, heal_mod = _load_director()
    return str(heal_mod.make_defective_demo_scene())
