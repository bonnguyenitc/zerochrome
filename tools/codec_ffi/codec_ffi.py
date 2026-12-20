#!/usr/bin/env python3
"""ctypes wrapper for tools/codec_ffi/build/librr_codec.so.

Provides:
  - VideoDecoder: in-process libavformat/libavcodec/swscale decode to RGBA32,
    exact-frame seek/GOP cache, forward fast path, and playbackRate helpers
    (including negative and variable playback rates).
  - AudioDecoder: in-process decode + swresample to interleaved s16 PCM at a
    requested sample rate/channel count with streaming chunks and buffer canaries.
  - WebP helpers: lossy/lossless decode, encode, and animated WebP demux/decode.
"""
from __future__ import annotations

import ctypes
import math
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_DEFAULT_LIB = _HERE / "build" / "librr_codec.so"


def _load_lib():
    path = os.environ.get("RR_CODEC_LIB", str(_DEFAULT_LIB))
    if not os.path.exists(path):
        raise ImportError(f"librr_codec.so not found at {path}; run tools/codec_ffi/build.sh")
    lib = ctypes.CDLL(path)
    lib.rr_video_open.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
    lib.rr_video_open.restype = ctypes.c_int64
    lib.rr_video_close.argtypes = [ctypes.c_int64]
    lib.rr_video_close.restype = ctypes.c_int
    lib.rr_video_info.argtypes = [ctypes.c_int64, ctypes.POINTER(ctypes.c_int32), ctypes.c_int]
    lib.rr_video_info.restype = ctypes.c_int
    lib.rr_video_codec_name.argtypes = [ctypes.c_int64, ctypes.c_char_p, ctypes.c_size_t]
    lib.rr_video_codec_name.restype = ctypes.c_int
    lib.rr_video_read_frame_rgba.argtypes = [ctypes.c_int64, ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
                                             ctypes.POINTER(ctypes.c_int64), ctypes.POINTER(ctypes.c_int)]
    lib.rr_video_read_frame_rgba.restype = ctypes.c_int
    lib.rr_video_seek_ms.argtypes = [ctypes.c_int64, ctypes.c_int64]
    lib.rr_video_seek_ms.restype = ctypes.c_int
    lib.rr_video_decode_at_frame_rgba.argtypes = [ctypes.c_int64, ctypes.c_int64, ctypes.c_int64, ctypes.c_int64,
                                                  ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t]
    lib.rr_video_decode_at_frame_rgba.restype = ctypes.c_int
    lib.rr_video_get_stats.argtypes = [ctypes.c_int64, ctypes.POINTER(ctypes.c_int64), ctypes.c_int]
    lib.rr_video_get_stats.restype = ctypes.c_int

    lib.rr_audio_open.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    lib.rr_audio_open.restype = ctypes.c_int64
    lib.rr_audio_close.argtypes = [ctypes.c_int64]
    lib.rr_audio_close.restype = ctypes.c_int
    lib.rr_audio_info.argtypes = [ctypes.c_int64, ctypes.POINTER(ctypes.c_int32), ctypes.c_int]
    lib.rr_audio_info.restype = ctypes.c_int
    lib.rr_audio_read_interleaved_i16.argtypes = [ctypes.c_int64, ctypes.POINTER(ctypes.c_int16),
                                                  ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    lib.rr_audio_read_interleaved_i16.restype = ctypes.c_int

    lib.rr_webp_info.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int32),
                                 ctypes.POINTER(ctypes.c_int32)]
    lib.rr_webp_info.restype = ctypes.c_int
    lib.rr_webp_decode_rgba.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint8),
                                        ctypes.c_size_t, ctypes.POINTER(ctypes.c_int32),
                                        ctypes.POINTER(ctypes.c_int32)]
    lib.rr_webp_decode_rgba.restype = ctypes.c_int
    lib.rr_webp_encode_rgba.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
                                        ctypes.c_float, ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
                                        ctypes.POINTER(ctypes.c_size_t)]
    lib.rr_webp_encode_rgba.restype = ctypes.c_int
    lib.rr_webp_anim_durations.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                                           ctypes.POINTER(ctypes.c_int32), ctypes.c_int32]
    lib.rr_webp_anim_durations.restype = ctypes.c_int
    lib.rr_webp_anim_decode_frame.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int32,
                                              ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
                                              ctypes.POINTER(ctypes.c_int32), ctypes.c_int32]
    lib.rr_webp_anim_decode_frame.restype = ctypes.c_int
    return lib


_lib = None


def get_lib():
    global _lib
    if _lib is None:
        _lib = _load_lib()
    return _lib


class CodecError(RuntimeError):
    pass


class AudioCanaryError(RuntimeError):
    pass


def _bytes_buf(data: bytes):
    return ctypes.create_string_buffer(data, len(data))


class VideoFrame:
    def __init__(self, width: int, height: int, rgba: bytes, pts_ms: int = -1,
                 keyframe: bool = False, has_alpha: bool = False, frame_index: int | None = None):
        self.width = width
        self.height = height
        self.rgba = rgba
        self.pts_ms = pts_ms
        self.keyframe = keyframe
        self.has_alpha = has_alpha
        self.frame_index = frame_index

    def __repr__(self):
        return (f"VideoFrame({self.width}x{self.height}, pts_ms={self.pts_ms}, "
                f"keyframe={self.keyframe}, has_alpha={self.has_alpha}, frame_index={self.frame_index})")


class VideoDecoder:
    """Open an in-process video decoder for `<Video>`/`<OffthreadVideo>` assets."""

    def __init__(self, path: str | os.PathLike[str]):
        self._lib = get_lib()
        self.path = str(path)
        err = ctypes.create_string_buffer(512)
        self._h = self._lib.rr_video_open(self.path.encode(), err, 512)
        if self._h <= 0:
            raise CodecError(f"rr_video_open({self.path}) failed ({self._h}): {err.value.decode(errors='replace')}")
        self._info = self._read_info()
        self._closed = False

    def _read_info(self) -> dict:
        arr = (ctypes.c_int32 * 12)()
        if self._lib.rr_video_info(self._h, arr, 12) != 0:
            raise CodecError("rr_video_info failed")
        name = ctypes.create_string_buffer(64)
        self._lib.rr_video_codec_name(self._h, name, 64)
        return {
            "width": int(arr[0]),
            "height": int(arr[1]),
            "fps_num": int(arr[2]),
            "fps_den": int(arr[3]),
            "fps": (int(arr[2]) / int(arr[3])) if int(arr[3]) else 0.0,
            "duration_ms": int(arr[4]),
            "nb_frames_est": int(arr[5]),
            "codec_id": int(arr[6]),
            "has_alpha": bool(arr[7]),
            "sample_aspect_num": int(arr[8]),
            "sample_aspect_den": int(arr[9]),
            "start_ts": int(arr[10]),
            "bits_per_raw_sample": int(arr[11]),
            "decoder_name": name.value.decode(errors="replace"),
        }

    @property
    def info(self) -> dict:
        self._info = self._read_info()
        return dict(self._info)

    @property
    def width(self) -> int:
        return self._info["width"]

    @property
    def height(self) -> int:
        return self._info["height"]

    @property
    def fps(self):
        return (self._info["fps_num"], self._info["fps_den"])

    @property
    def stats(self) -> dict:
        arr = (ctypes.c_int64 * 4)()
        if self._lib.rr_video_get_stats(self._h, arr, 4) != 0:
            raise CodecError("rr_video_get_stats failed")
        return {"seek_count": int(arr[0]), "frames_decoded": int(arr[1]),
                "packets_read": int(arr[2]), "seq_next_idx": int(arr[3])}

    def _buffer(self, size: int):
        buf = (ctypes.c_uint8 * size)()
        return buf, ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))

    def read_frame(self):
        """Read next sequential frame (returns VideoFrame or None on EOF)."""
        w, h = self.width, self.height
        if w <= 0 or h <= 0:
            raise CodecError("video has no dimensions")
        size = w * h * 4
        buf, ptr = self._buffer(size)
        pts = ctypes.c_int64(-1)
        flags = ctypes.c_int(0)
        rc = self._lib.rr_video_read_frame_rgba(self._h, ptr, size, ctypes.byref(pts), ctypes.byref(flags))
        if rc == 0:
            return None
        if rc < 0:
            raise CodecError(f"rr_video_read_frame_rgba failed: {rc}")
        data = bytes(buf)
        if flags.value & 2:
            self._info["has_alpha"] = True
        return VideoFrame(w, h, data, int(pts.value), bool(flags.value & 1), bool(flags.value & 2))

    def iter_frames(self):
        while True:
            f = self.read_frame()
            if f is None:
                return
            yield f

    def seek_ms(self, target_ms: int) -> None:
        rc = self._lib.rr_video_seek_ms(self._h, int(target_ms))
        if rc != 0:
            raise CodecError(f"rr_video_seek_ms failed: {rc}")

    def decode_at_frame(self, frame_index: int, fps_num: int | None = None, fps_den: int | None = None) -> VideoFrame:
        """Decode the source frame with exact CFR frame index (GOP-cached seek)."""
        if frame_index < 0:
            raise ValueError("frame_index must be >= 0")
        if fps_num is None:
            fps_num = self._info["fps_num"]
        if fps_den is None:
            fps_den = self._info["fps_den"]
        w, h = self.width, self.height
        size = w * h * 4
        buf, ptr = self._buffer(size)
        rc = self._lib.rr_video_decode_at_frame_rgba(
            self._h, int(frame_index), int(fps_num), int(fps_den), ptr, size)
        if rc <= 0:
            if rc == 0:
                return None
            raise CodecError(f"rr_video_decode_at_frame_rgba({frame_index}) failed: {rc}")
        data = bytes(buf)
        pts_ms = int(round(frame_index * 1000.0 * fps_den / fps_num)) if fps_num else -1
        return VideoFrame(w, h, data, pts_ms, False, bool(self._info["has_alpha"]), int(frame_index))

    def source_frame_index(self, output_frame: int, playback_rate: float, base_frame: int = 0) -> int:
        """Map an output frame to a CFR source frame for positive/negative/variable playbackRate."""
        pos = base_frame + output_frame * playback_rate
        idx = int(math.floor(pos + 0.5))
        return idx if idx >= 0 else 0

    def decode_at_output_frame(self, output_frame: int, playback_rate: float = 1.0, base_frame: int = 0):
        """Compute source index for `output_frame` via playbackRate and decode it."""
        src = self.source_frame_index(output_frame, playback_rate, base_frame)
        return self.decode_at_frame(src)

    def render_sequence(self, count: int, playback_rate: float = 1.0, base_frame: int = 0):
        return [self.decode_at_output_frame(f, playback_rate, base_frame) for f in range(count)]

    def close(self) -> None:
        if not self._closed and self._h > 0:
            self._lib.rr_video_close(self._h)
            self._h = 0
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class AudioDecoder:
    """Open an in-process audio decoder that resamples to S16 interleaved PCM."""

    def __init__(self, path: str | os.PathLike[str], sample_rate: int = 48000, channels: int = 2):
        self._lib = get_lib()
        self.path = str(path)
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self._h = self._lib.rr_audio_open(self.path.encode(), self.sample_rate, self.channels)
        if self._h <= 0:
            raise CodecError(f"rr_audio_open({self.path}) failed: {self._h}")
        arr = (ctypes.c_int32 * 8)()
        if self._lib.rr_audio_info(self._h, arr, 8) != 0:
            raise CodecError("rr_audio_info failed")
        self._info = {
            "sample_rate": int(arr[0]),
            "channels": int(arr[1]),
            "duration_ms": int(arr[2]),
            "codec_id": int(arr[3]),
            "bits_per_raw_sample": int(arr[4]),
        }
        self._closed = False

    @property
    def info(self) -> dict:
        return dict(self._info)

    def read_chunk(self, max_frames: int = 4096, guard_samples: int = 32, canary: int = 0x5A5A) -> bytes:
        """Read up to `max_frames` interleaved s16 frames; verifies guard canaries."""
        if max_frames <= 0:
            return b""
        ch = self.channels
        guard = max(0, int(guard_samples))
        total = guard * 2 + max_frames * ch
        arr = (ctypes.c_int16 * total)()
        for i in range(guard):
            arr[i] = canary
            arr[total - guard + i] = canary
        ptr = ctypes.cast(ctypes.byref(arr, guard * ctypes.sizeof(ctypes.c_int16)), ctypes.POINTER(ctypes.c_int16))
        got = ctypes.c_size_t(0)
        rc = self._lib.rr_audio_read_interleaved_i16(self._h, ptr, max_frames, ctypes.byref(got))
        if rc < 0:
            raise CodecError(f"rr_audio_read_interleaved_i16 failed: {rc}")
        for i in range(guard):
            if arr[i] != canary or arr[total - guard + i] != canary:
                raise AudioCanaryError(f"audio canary corrupted at guard index {i} (bound overrun)")
        if rc == 0 or got.value == 0:
            return b""
        n_samples = int(got.value) * ch
        if n_samples > max_frames * ch:
            raise AudioCanaryError("frames_read exceeds requested max_frames")
        raw = ctypes.string_at(ctypes.byref(arr, guard * ctypes.sizeof(ctypes.c_int16)), n_samples * 2)
        return raw

    def read_all(self, chunk_frames: int = 4096):
        chunks = []
        total_frames = 0
        ch = self.channels
        while True:
            data = self.read_chunk(chunk_frames)
            if not data:
                break
            chunks.append(data)
            total_frames += len(data) // (2 * ch)
        return b"".join(chunks), total_frames

    def close(self) -> None:
        if not self._closed and self._h > 0:
            self._lib.rr_audio_close(self._h)
            self._h = 0
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def decode_audio_file(path: str | os.PathLike[str], sample_rate: int = 48000, channels: int = 2,
                      chunk_frames: int = 4096):
    with AudioDecoder(path, sample_rate, channels) as dec:
        data, frames = dec.read_all(chunk_frames)
        return dec.info, data, frames


def webp_info(data: bytes):
    lib = get_lib()
    buf = _bytes_buf(data)
    w = ctypes.c_int32(0)
    h = ctypes.c_int32(0)
    rc = lib.rr_webp_info(ctypes.cast(buf, ctypes.c_void_p), len(data), ctypes.byref(w), ctypes.byref(h))
    if rc != 0:
        raise CodecError(f"rr_webp_info failed: {rc}")
    return int(w.value), int(h.value)


def decode_webp(data: bytes):
    """Decode a (lossy/lossless) WebP blob to (width, height, rgba_bytes)."""
    lib = get_lib()
    w, h = webp_info(data)
    size = w * h * 4
    buf = (ctypes.c_uint8 * size)()
    out_w = ctypes.c_int32(0)
    out_h = ctypes.c_int32(0)
    src = _bytes_buf(data)
    rc = lib.rr_webp_decode_rgba(ctypes.cast(src, ctypes.c_void_p), len(data),
                                 ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8)), size,
                                 ctypes.byref(out_w), ctypes.byref(out_h))
    if rc != 0:
        raise CodecError(f"rr_webp_decode_rgba failed: {rc}")
    if int(out_w.value) != w or int(out_h.value) != h:
        raise CodecError("decoded WebP dimensions mismatch")
    return w, h, bytes(buf)


def encode_webp(rgba: bytes, width: int, height: int, lossless: bool = False, quality: float = 85.0) -> bytes:
    """Encode RGBA32 bytes to WebP (lossy quality 0..100 or lossless)."""
    lib = get_lib()
    if len(rgba) < width * height * 4:
        raise ValueError("rgba buffer too small")
    src = _bytes_buf(rgba)
    out_len = ctypes.c_size_t(0)
    # Query output size (passing null buffer returns -3 with out_len set).
    rc = lib.rr_webp_encode_rgba(ctypes.cast(src, ctypes.c_void_p), width, height, 1 if lossless else 0,
                                 float(quality), None, 0, ctypes.byref(out_len))
    if rc != -3 or out_len.value == 0:
        raise CodecError(f"rr_webp_encode_rgba size query failed: rc={rc} len={out_len.value}")
    buf = (ctypes.c_uint8 * out_len.value)()
    rc = lib.rr_webp_encode_rgba(ctypes.cast(src, ctypes.c_void_p), width, height, 1 if lossless else 0,
                                 float(quality), ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8)),
                                 out_len.value, ctypes.byref(out_len))
    if rc != 0:
        raise CodecError(f"rr_webp_encode_rgba failed: {rc}")
    return bytes(buf[:out_len.value])


def decode_animated_webp(data: bytes) -> dict:
    """Decode an animated WebP via libwebpdemux, returning frames and delays."""
    lib = get_lib()
    src = _bytes_buf(data)
    sp = ctypes.cast(src, ctypes.c_void_p)
    frame_count = lib.rr_webp_anim_durations(sp, len(data), None, 0)
    if frame_count <= 0:
        raise CodecError(f"rr_webp_anim_durations failed: {frame_count}")
    delays = (ctypes.c_int32 * frame_count)()
    n2 = lib.rr_webp_anim_durations(sp, len(data), delays, frame_count)
    if n2 != frame_count:
        raise CodecError("animation frame count mismatch")
    frames = []
    canvas_w = canvas_h = 0
    for idx in range(frame_count):
        w, h = webp_info(data)
        size = w * h * 4
        buf = (ctypes.c_uint8 * size)()
        meta = (ctypes.c_int32 * 6)()
        rc = lib.rr_webp_anim_decode_frame(sp, len(data), idx,
                                           ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8)), size,
                                           meta, 6)
        if rc != 0:
            raise CodecError(f"rr_webp_anim_decode_frame({idx}) failed: {rc}")
        canvas_w = int(meta[0])
        canvas_h = int(meta[1])
        frames.append({
            "index": idx,
            "timestamp_ms": int(meta[3]),
            "delay_ms": int(delays[idx]),
            "rgba": bytes(buf),
        })
    return {
        "width": canvas_w,
        "height": canvas_h,
        "frame_count": frame_count,
        "frames": frames,
    }
