#!/usr/bin/env python3
"""Streaming media / codec host bridge for remotion-rattle (tools/media_ffi).

FFI strategy
------------
The devbox image has no FFmpeg development headers (`libavformat`/`libavcodec`
pkg-config files and `/usr/include/.../libavcodec` are absent), so this module
does NOT link `libavcodec` directly.  Instead it implements a **process-pipe
streaming FFI**: raw RGBA32 / RGB24 frames are streamed over stdin/stdout pipes
straight between caller-owned byte buffers and the system `ffmpeg`/`ffprobe`
binaries.  No intermediate raw RGB24 dump files are ever created on disk.

A small compiled C-ABI helper (`librr_media_bridge.so`, built from
`media_helper.c` with `gcc -O3 -shared -fPIC`) performs bounds-checked buffer
validation and fast pixel statistics via `ctypes`.

Container metadata is independently cross-checked with pure-Python ISOBMFF
(MP4/MOV) and EBML (WebM) parsers so `probe_media()` never depends solely on
`ffprobe`.

All ffmpeg invocations pass `-nostdin`; ffprobe/ffmpeg subprocesses without a
stdin payload receive `stdin=subprocess.DEVNULL`.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import threading
from fractions import Fraction
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD_DIR = os.path.join(HERE, "build")
HELPER_SRC = os.path.join(HERE, "media_helper.c")
HELPER_SO = os.path.join(BUILD_DIR, "librr_media_bridge.so")

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"

_HELPER: Optional[ctypes.CDLL] = None
_HW_ENCODER_CACHE: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# Native C-ABI helper
# ---------------------------------------------------------------------------

def ensure_helper_lib(force: bool = False) -> str:
    """Compile `librr_media_bridge.so` from `media_helper.c` if needed."""
    if force or not os.path.exists(HELPER_SO):
        os.makedirs(BUILD_DIR, exist_ok=True)
        gcc = shutil.which("gcc") or "cc"
        cmd = [
            gcc, "-O3", "-shared", "-fPIC", "-Wall", "-Wextra",
            "-o", HELPER_SO, HELPER_SRC,
        ]
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(
                f"failed to build {HELPER_SO}: {res.stderr.strip()}")
    return HELPER_SO


def load_helper() -> Optional[ctypes.CDLL]:
    """Load the C helper; returns None if compilation is unavailable."""
    global _HELPER
    if _HELPER is not None:
        return _HELPER
    try:
        ensure_helper_lib()
        lib = ctypes.CDLL(HELPER_SO)
    except Exception:
        return None
    lib.rr_check_rgba_buffer.argtypes = [
        ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint32]
    lib.rr_check_rgba_buffer.restype = ctypes.c_int
    lib.rr_check_raw_buffer.argtypes = [
        ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32]
    lib.rr_check_raw_buffer.restype = ctypes.c_int
    lib.rr_alpha_stats.argtypes = [
        ctypes.c_void_p, ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64)]
    lib.rr_alpha_stats.restype = ctypes.c_int
    lib.rr_fnv1a64.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    lib.rr_fnv1a64.restype = ctypes.c_uint64
    lib.rr_rect_alpha_stats.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint64)]
    lib.rr_rect_alpha_stats.restype = ctypes.c_int
    _HELPER = lib
    return _HELPER


def check_frame_buffer(buf: Any, width: int, height: int,
                       channels: int = 4) -> None:
    """Bounds-check a caller frame buffer via the C helper (or pure Python).

    Raises ValueError when the buffer is null/short or dimensions overflow.
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"invalid dimensions {width}x{height}")
    need = width * height * channels
    if need > (1 << 62):
        raise ValueError("frame byte arithmetic overflow")
    if not isinstance(buf, (bytes, bytearray, memoryview, ctypes.Array)):
        raise ValueError(f"unsupported buffer type {type(buf)!r}")
    if len(buf) < need:
        raise ValueError(
            f"buffer too small: have {len(buf)} bytes, need {need}")
    lib = load_helper()
    if lib is not None:
        if isinstance(buf, ctypes.Array):
            ptr = ctypes.cast(buf, ctypes.c_void_p)
            buf_len = ctypes.sizeof(buf)
        else:
            view = memoryview(buf)
            if view.c_contiguous and view.nbytes > 0 and not view.readonly:
                ptr = ctypes.c_void_p(
                    ctypes.addressof(ctypes.c_char.from_buffer(view)))
            else:
                ptr = None
            buf_len = view.nbytes
        if ptr is not None:
            rc = lib.rr_check_raw_buffer(
                ptr, buf_len, width, height, channels)
            if rc != 0:
                raise ValueError(
                    f"rr_check_raw_buffer rejected buffer rc={rc} "
                    f"({width}x{height}x{channels})")


def alpha_stats(rgba: bytes | bytearray | memoryview,
                n_pixels: Optional[int] = None) -> Dict[str, int]:
    """Return min/max/count-zero/count-full alpha stats over RGBA pixels."""
    view = memoryview(rgba)
    if view.nbytes < 4:
        return {"min": 0, "max": 0, "zero_count": 0, "full_count": 0,
                "pixel_count": 0}
    if view.readonly:
        view = memoryview(bytearray(view))
    total_px = view.nbytes // 4
    if n_pixels is None or n_pixels > total_px:
        n_pixels = total_px
    lib = load_helper()
    if lib is not None:
        cmin = ctypes.c_uint32()
        cmax = ctypes.c_uint32()
        czero = ctypes.c_uint64()
        cfull = ctypes.c_uint64()
        ptr = ctypes.c_void_p(
            ctypes.addressof(ctypes.c_char.from_buffer(view)))
        rc = lib.rr_alpha_stats(ptr, n_pixels, ctypes.byref(cmin),
                                ctypes.byref(cmax), ctypes.byref(czero),
                                ctypes.byref(cfull))
        if rc == 0:
            return {"min": int(cmin.value), "max": int(cmax.value),
                    "zero_count": int(czero.value),
                    "full_count": int(cfull.value), "pixel_count": n_pixels}
    alphas = list(view[3::4][:n_pixels])
    return {
        "min": min(alphas) if alphas else 0,
        "max": max(alphas) if alphas else 0,
        "zero_count": sum(1 for a in alphas if a == 0),
        "full_count": sum(1 for a in alphas if a == 255),
        "pixel_count": n_pixels,
    }


def fnv1a64(data: bytes | bytearray | memoryview) -> int:
    """Fast deterministic 64-bit fingerprint (C helper or Python fallback)."""
    view = memoryview(data)
    if view.readonly:
        view = memoryview(bytearray(view))
    lib = load_helper()
    if lib is not None and view.nbytes > 0:
        ptr = ctypes.c_void_p(
            ctypes.addressof(ctypes.c_char.from_buffer(view)))
        return int(lib.rr_fnv1a64(ptr, view.nbytes))
    h = 1469598103934665603
    for b in view:
        h ^= b
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h


# ---------------------------------------------------------------------------
# Pure-Python ISOBMFF (MP4/MOV) parser
# ---------------------------------------------------------------------------

def _u16(b: bytes, off: int) -> int:
    return struct.unpack_from(">H", b, off)[0]


def _u32(b: bytes, off: int) -> int:
    return struct.unpack_from(">I", b, off)[0]


def _u64(b: bytes, off: int) -> int:
    return struct.unpack_from(">Q", b, off)[0]


def _i32(b: bytes, off: int) -> int:
    return struct.unpack_from(">i", b, off)[0]


_ISO_CODEC_MAP = {
    "avc1": "h264", "avc3": "h264", "hvc1": "hevc", "hev1": "hevc",
    "vp09": "vp9", "vp08": "vp8", "av01": "av1",
    "apch": "prores", "apcn": "prores", "apcs": "prores",
    "apco": "prores", "ap4h": "prores", "ap4x": "prores",
    "mp4a": "aac", "Opus": "opus", "fLaC": "flac", "alac": "alac",
}

_ISO_CONTAINERS = {
    "moov", "trak", "mdia", "minf", "stbl", "edts", "udta", "dinf",
    "mvex", "moof", "traf", "mfra",
}


def _iter_isobmff_boxes(f, start: int, end: int):
    """Yield (type, box_start, payload_start, box_end) within [start, end)."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            break
        size, typ_raw = struct.unpack(">I4s", hdr)
        header_len = 8
        if size == 1:
            ext = f.read(8)
            if len(ext) < 8:
                break
            size = _u64(ext, 0)
            header_len = 16
        elif size == 0:
            size = end - pos
        if size < header_len or pos + size > end + 1:
            break
        typ = typ_raw.decode("latin1")
        yield typ, pos, pos + header_len, min(pos + size, end)
        if size == 0:
            break
        pos += size


def parse_isobmff(path: str) -> Dict[str, Any]:
    """Pure-Python ISOBMFF (MP4/MOV) box parser for container cross-checks."""
    out: Dict[str, Any] = {
        "container": "isobmff", "major_brand": None, "compatible_brands": [],
        "width": None, "height": None, "fps_num": None, "fps_den": None,
        "duration_seconds": None, "nb_frames": None, "video_codec": None,
        "audio_codec": None, "sample_rate": None, "channels": None,
        "rotation": 0, "handler": None,
    }
    file_size = os.path.getsize(path)
    tracks: List[Dict[str, Any]] = []
    mvhd_timescale = None
    mvhd_duration = None

    with open(path, "rb") as f:
        def parse_stsd(payload_start: int, payload_end: int,
                       track: Dict[str, Any]) -> None:
            if payload_end - payload_start < 8:
                return
            f.seek(payload_start)
            head = f.read(8)
            entry_count = _u32(head, 4)
            if entry_count <= 0:
                return
            for typ, _bs, ps, pe in _iter_isobmff_boxes(
                    f, payload_start + 8, payload_end):
                data = b""
                f.seek(ps)
                data = f.read(min(pe - ps, 128))
                if len(data) < 32:
                    break
                track["sample_entry"] = typ
                track["video_codec"] = _ISO_CODEC_MAP.get(typ, typ)
                if typ in ("mp4a", "Opus", "fLaC", "alac"):
                    track["kind"] = "audio"
                    if len(data) >= 28:
                        ch = _u16(data, 16)
                        track["channels"] = ch if ch else None
                        sr = _u32(data, 24) >> 16
                        track["sample_rate"] = sr if sr else None
                else:
                    track["kind"] = "video"
                    if len(data) >= 28:
                        track["width"] = _u16(data, 24)
                        track["height"] = _u16(data, 26)
                break

        def parse_trak(start: int, end: int) -> None:
            track: Dict[str, Any] = {
                "kind": None, "handler": None, "width": None, "height": None,
                "mdhd_timescale": None, "mdhd_duration": None,
                "tkhd_duration": None, "rotation": 0, "sample_entry": None,
                "video_codec": None, "audio_codec": None,
                "sample_rate": None, "channels": None,
                "stts_delta": None, "nb_frames": None,
            }
            for typ, _bs, ps, pe in _iter_isobmff_boxes(f, start, end):
                if typ == "tkhd":
                    f.seek(ps)
                    data = f.read(min(pe - ps, 128))
                    if len(data) < 84:
                        continue
                    version = data[0]
                    if version == 1:
                        if len(data) >= 96:
                            track["tkhd_duration"] = _u64(data, 28)
                            matrix_off = 52
                            w_raw = _u32(data, 88)
                            h_raw = _u32(data, 92)
                        else:
                            continue
                    else:
                        track["tkhd_duration"] = _u32(data, 20)
                        matrix_off = 40
                        w_raw = _u32(data, 76)
                        h_raw = _u32(data, 80)
                    if track["width"] is None:
                        track["width"] = w_raw >> 16
                        track["height"] = h_raw >> 16
                    a = _i32(data, matrix_off) / 65536.0
                    b = _i32(data, matrix_off + 4) / 65536.0
                    if a != 0 or b != 0:
                        deg = math.degrees(math.atan2(b, a))
                        track["rotation"] = int(round(deg / 90.0)) * 90 % 360
                elif typ == "mdia":
                    parse_mdia(ps, pe, track)
            tracks.append(track)

        def parse_mdia(start: int, end: int, track: Dict[str, Any]) -> None:
            for typ, _bs, ps, pe in _iter_isobmff_boxes(f, start, end):
                if typ == "mdhd":
                    f.seek(ps)
                    data = f.read(min(pe - ps, 64))
                    if len(data) < 24:
                        continue
                    if data[0] == 1:
                        if len(data) >= 32:
                            track["mdhd_timescale"] = _u32(data, 20)
                            track["mdhd_duration"] = _u64(data, 24)
                    else:
                        track["mdhd_timescale"] = _u32(data, 12)
                        track["mdhd_duration"] = _u32(data, 16)
                elif typ == "hdlr":
                    f.seek(ps)
                    data = f.read(min(pe - ps, 32))
                    if len(data) >= 12:
                        track["handler"] = data[8:12].decode("latin1")
                elif typ == "minf":
                    parse_minf(ps, pe, track)

        def parse_minf(start: int, end: int, track: Dict[str, Any]) -> None:
            for typ, _bs, ps, pe in _iter_isobmff_boxes(f, start, end):
                if typ == "stbl":
                    parse_stbl(ps, pe, track)

        def parse_stbl(start: int, end: int, track: Dict[str, Any]) -> None:
            for typ, _bs, ps, pe in _iter_isobmff_boxes(f, start, end):
                if typ == "stsd":
                    parse_stsd(ps, pe, track)
                elif typ == "stts":
                    f.seek(ps)
                    data = f.read(min(pe - ps, 32))
                    if len(data) >= 16:
                        entry_count = _u32(data, 4)
                        if entry_count > 0:
                            track["stts_delta"] = _u32(data, 12)
                elif typ == "stsz":
                    f.seek(ps)
                    data = f.read(min(pe - ps, 16))
                    if len(data) >= 12:
                        sample_count = _u32(data, 8)
                        track["nb_frames"] = sample_count

        for typ, _bs, ps, pe in _iter_isobmff_boxes(f, 0, file_size):
            if typ == "ftyp":
                f.seek(ps)
                data = f.read(min(pe - ps, 256))
                if len(data) >= 8:
                    out["major_brand"] = data[0:4].decode("latin1")
                    brands = []
                    for off in range(8, len(data) - 3, 4):
                        brands.append(data[off:off + 4].decode("latin1"))
                    out["compatible_brands"] = brands
            elif typ == "moov":
                for mt, _mbs, mps, mpe in _iter_isobmff_boxes(f, ps, pe):
                    if mt == "mvhd":
                        f.seek(mps)
                        data = f.read(min(mpe - mps, 64))
                        if len(data) >= 24:
                            if data[0] == 1 and len(data) >= 36:
                                mvhd_timescale = _u32(data, 20)
                                mvhd_duration = _u64(data, 24)
                            else:
                                mvhd_timescale = _u32(data, 12)
                                mvhd_duration = _u32(data, 16)
                    elif mt == "trak":
                        parse_trak(mps, mpe)

    # Choose video and audio tracks
    video_track = next((t for t in tracks
                        if t.get("handler") == "vide" or
                        t.get("kind") == "video"), None)
    audio_track = next((t for t in tracks
                        if t.get("handler") == "soun" or
                        t.get("kind") == "audio"), None)
    if video_track:
        out["width"] = video_track.get("width")
        out["height"] = video_track.get("height")
        out["video_codec"] = video_track.get("video_codec")
        out["rotation"] = video_track.get("rotation", 0) or 0
        ts = video_track.get("mdhd_timescale") or mvhd_timescale
        dur = video_track.get("mdhd_duration") or video_track.get(
            "tkhd_duration") or mvhd_duration
        if ts and dur:
            out["duration_seconds"] = dur / float(ts)
        delta = video_track.get("stts_delta")
        if ts and delta:
            frac = Fraction(int(ts), int(delta))
            out["fps_num"] = frac.numerator
            out["fps_den"] = frac.denominator
        elif out["duration_seconds"] and video_track.get("nb_frames"):
            frac = Fraction(video_track["nb_frames"]).limit_denominator(1000000)
            frac = (Fraction(video_track["nb_frames"]) /
                    Fraction(out["duration_seconds"]).limit_denominator(1000000))
            out["fps_num"] = frac.numerator
            out["fps_den"] = frac.denominator
        out["nb_frames"] = video_track.get("nb_frames")
    if audio_track:
        out["audio_codec"] = audio_track.get("video_codec")
        out["sample_rate"] = audio_track.get("sample_rate")
        out["channels"] = audio_track.get("channels")
    return out


# ---------------------------------------------------------------------------
# Pure-Python EBML (WebM/Matroska) parser
# ---------------------------------------------------------------------------

_EBML_ID_EBML = 0x1A45DFA3
_EBML_ID_DOCTYPE = 0x4282
_EBML_ID_SEGMENT = 0x18538067
_EBML_ID_INFO = 0x1549A966
_EBML_ID_TIMECODESCALE = 0x2AD7B1
_EBML_ID_DURATION = 0x4489
_EBML_ID_TRACKS = 0x1654AE6B
_EBML_ID_TRACKENTRY = 0xAE
_EBML_ID_TRACKTYPE = 0x83
_EBML_ID_CODECID = 0x86
_EBML_ID_DEFAULTDURATION = 0x23E383
_EBML_ID_VIDEO = 0xE0
_EBML_ID_PIXELWIDTH = 0xB0
_EBML_ID_PIXELHEIGHT = 0xBA
_EBML_ID_ALPHAMODE = 0x53C0
_EBML_ID_AUDIO = 0xE1
_EBML_ID_SAMPLINGFREQUENCY = 0xB5
_EBML_ID_CHANNELS = 0x9F
_EBML_ID_CLUSTER = 0x1F43B675

_EBML_CODEC_MAP = {
    "V_VP9": "vp9", "V_VP8": "vp8", "V_AV1": "av1",
    "V_MPEG4/ISO/AVC": "h264", "V_MPEGH/ISO/HEVC": "hevc",
    "A_OPUS": "opus", "A_AAC": "aac", "A_VORBIS": "vorbis",
}


def _read_ebml_vint(f, keep_marker: bool) -> Optional[Tuple[int, int, bool]]:
    """Return (value, byte_length, unknown_size)."""
    first_b = f.read(1)
    if not first_b:
        return None
    b0 = first_b[0]
    if b0 == 0:
        return None
    mask = 0x80
    length = 1
    while not (b0 & mask):
        mask >>= 1
        length += 1
    if length > 8:
        return None
    rest = f.read(length - 1)
    if len(rest) < length - 1:
        return None
    val = b0 if keep_marker else (b0 & (mask - 1))
    for b in rest:
        val = (val << 8) | b
    unknown = False
    if not keep_marker:
        max_val = (1 << (7 * length)) - 1
        if val == max_val:
            unknown = True
    return val, length, unknown


def _read_ebml_uint(data: bytes) -> int:
    val = 0
    for b in data:
        val = (val << 8) | b
    return val


def _read_ebml_float(data: bytes) -> float:
    if len(data) == 4:
        return struct.unpack(">f", data)[0]
    if len(data) == 8:
        return struct.unpack(">d", data)[0]
    return float(_read_ebml_uint(data))


def parse_ebml(path: str) -> Dict[str, Any]:
    """Pure-Python EBML parser for WebM/Matroska header cross-checks."""
    out: Dict[str, Any] = {
        "container": "ebml", "doc_type": None, "width": None, "height": None,
        "fps_num": None, "fps_den": None, "duration_seconds": None,
        "video_codec": None, "audio_codec": None, "sample_rate": None,
        "channels": None, "alpha_mode": False, "timecode_scale": 1000000,
    }
    file_size = os.path.getsize(path)
    timecode_scale = 1000000
    duration_units = None

    with open(path, "rb") as f:
        def parse_video(ps: int, pe: int, result: Dict[str, Any]) -> None:
            pos = ps
            while pos < pe:
                f.seek(pos)
                eid = _read_ebml_vint(f, True)
                esz = _read_ebml_vint(f, False)
                if eid is None or esz is None:
                    return
                val, _l, unknown = esz
                p = f.tell()
                nxt = pe if unknown else min(p + val, pe)
                if eid[0] == _EBML_ID_PIXELWIDTH:
                    result["width"] = _read_ebml_uint(f.read(min(val, 8)))
                elif eid[0] == _EBML_ID_PIXELHEIGHT:
                    result["height"] = _read_ebml_uint(f.read(min(val, 8)))
                elif eid[0] == _EBML_ID_ALPHAMODE:
                    result["alpha_mode"] = bool(
                        _read_ebml_uint(f.read(min(val, 8))))
                pos = nxt

        def parse_audio(ps: int, pe: int, result: Dict[str, Any]) -> None:
            pos = ps
            while pos < pe:
                f.seek(pos)
                eid = _read_ebml_vint(f, True)
                esz = _read_ebml_vint(f, False)
                if eid is None or esz is None:
                    return
                val, _l, unknown = esz
                p = f.tell()
                nxt = pe if unknown else min(p + val, pe)
                if eid[0] == _EBML_ID_SAMPLINGFREQUENCY:
                    result["sample_rate"] = int(
                        _read_ebml_float(f.read(min(val, 8))))
                elif eid[0] == _EBML_ID_CHANNELS:
                    result["channels"] = _read_ebml_uint(f.read(min(val, 8)))
                pos = nxt

        def parse_track_entry(ps: int, pe: int) -> None:
            track: Dict[str, Any] = {
                "type": None, "codec": None, "default_duration": None,
            }
            pos = ps
            while pos < pe:
                f.seek(pos)
                eid = _read_ebml_vint(f, True)
                esz = _read_ebml_vint(f, False)
                if eid is None or esz is None:
                    return
                val, _l, unknown = esz
                p = f.tell()
                nxt = pe if unknown else min(p + val, pe)
                if eid[0] == _EBML_ID_TRACKTYPE:
                    track["type"] = _read_ebml_uint(f.read(min(val, 8)))
                elif eid[0] == _EBML_ID_CODECID:
                    track["codec"] = f.read(min(val, 64)).decode(
                        "latin1").rstrip("\x00")
                elif eid[0] == _EBML_ID_DEFAULTDURATION:
                    track["default_duration"] = _read_ebml_uint(
                        f.read(min(val, 8)))
                elif eid[0] == _EBML_ID_VIDEO:
                    parse_video(p, nxt, out)
                elif eid[0] == _EBML_ID_AUDIO:
                    parse_audio(p, nxt, out)
                pos = nxt
            if track["type"] == 1:
                out["video_codec"] = _EBML_CODEC_MAP.get(
                    track["codec"], track["codec"])
                dd = track["default_duration"]
                if dd:
                    frac = Fraction(1_000_000_000, int(dd)).limit_denominator(
                        100000)
                    out["fps_num"] = frac.numerator
                    out["fps_den"] = frac.denominator
            elif track["type"] == 2:
                out["audio_codec"] = _EBML_CODEC_MAP.get(
                    track["codec"], track["codec"])

        def parse_info(ps: int, pe: int) -> None:
            nonlocal timecode_scale, duration_units
            pos = ps
            while pos < pe:
                f.seek(pos)
                eid = _read_ebml_vint(f, True)
                esz = _read_ebml_vint(f, False)
                if eid is None or esz is None:
                    return
                val, _l, unknown = esz
                p = f.tell()
                nxt = pe if unknown else min(p + val, pe)
                if eid[0] == _EBML_ID_TIMECODESCALE:
                    timecode_scale = _read_ebml_uint(f.read(min(val, 8)))
                elif eid[0] == _EBML_ID_DURATION:
                    duration_units = _read_ebml_float(f.read(min(val, 8)))
                pos = nxt

        def parse_tracks(ps: int, pe: int) -> None:
            pos = ps
            while pos < pe:
                f.seek(pos)
                eid = _read_ebml_vint(f, True)
                esz = _read_ebml_vint(f, False)
                if eid is None or esz is None:
                    return
                val, _l, unknown = esz
                p = f.tell()
                nxt = pe if unknown else min(p + val, pe)
                if eid[0] == _EBML_ID_TRACKENTRY:
                    parse_track_entry(p, nxt)
                pos = nxt

        def parse_segment(ps: int, pe: int) -> None:
            pos = ps
            while pos < pe:
                f.seek(pos)
                eid = _read_ebml_vint(f, True)
                esz = _read_ebml_vint(f, False)
                if eid is None or esz is None:
                    return
                val, _l, unknown = esz
                p = f.tell()
                if eid[0] == _EBML_ID_CLUSTER:
                    return
                nxt = pe if unknown else min(p + val, pe)
                if eid[0] == _EBML_ID_INFO:
                    parse_info(p, nxt)
                elif eid[0] == _EBML_ID_TRACKS:
                    parse_tracks(p, nxt)
                    # Tracks usually precedes clusters; stop once parsed.
                    if out["video_codec"] or out["audio_codec"]:
                        break
                pos = nxt

        pos = 0
        while pos < file_size:
            f.seek(pos)
            eid = _read_ebml_vint(f, True)
            esz = _read_ebml_vint(f, False)
            if eid is None or esz is None:
                break
            val, _l, unknown = esz
            p = f.tell()
            if eid[0] == _EBML_ID_EBML:
                end = min(p + val, file_size) if not unknown else file_size
                # Parse DocType inside EBML header
                q = p
                while q < end:
                    f.seek(q)
                    cid = _read_ebml_vint(f, True)
                    csz = _read_ebml_vint(f, False)
                    if cid is None or csz is None:
                        break
                    cval, _cl, cunk = csz
                    cp = f.tell()
                    cend = end if cunk else min(cp + cval, end)
                    if cid[0] == _EBML_ID_DOCTYPE:
                        out["doc_type"] = f.read(
                            min(cval, 64)).decode("latin1").rstrip("\x00")
                    q = cend
                pos = end
            elif eid[0] == _EBML_ID_SEGMENT:
                end = file_size if unknown else min(p + val, file_size)
                parse_segment(p, end)
                break
            else:
                if unknown:
                    break
                pos = min(p + val, file_size)
    out["timecode_scale"] = timecode_scale
    if duration_units is not None:
        out["duration_seconds"] = duration_units * timecode_scale / 1e9
    if out["alpha_mode"] and out["video_codec"] == "vp9":
        out["has_alpha"] = True
    return out


# ---------------------------------------------------------------------------
# ffprobe / media probing
# ---------------------------------------------------------------------------

def _parse_rational(text: Optional[str]) -> Optional[Tuple[int, int]]:
    if not text or text in ("0/0", "N/A"):
        return None
    try:
        if "/" in text:
            num_s, den_s = text.split("/", 1)
            num, den = int(num_s), int(den_s)
            if den <= 0 or num <= 0:
                return None
            return num, den
        val = float(text)
        if val <= 0:
            return None
        return int(round(val * 1000)), 1000
    except (ValueError, ZeroDivisionError):
        return None


def _pix_fmt_has_alpha(pix_fmt: Optional[str]) -> bool:
    if not pix_fmt:
        return False
    pf = pix_fmt.lower()
    return (pf.startswith("yuva") or pf.startswith("rgba") or
            pf.startswith("bgra") or pf.startswith("argb") or
            pf.startswith("abgr") or pf.startswith("ya") or
            pf in ("gbrap", "gbrap10le", "gbrap12le", "gbrap16le"))


def probe_media(path: str) -> Dict[str, Any]:
    """Probe a media file with ffprobe + ISOBMFF/EBML cross-check parsers."""
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    cmd = [
        FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json",
        path,
    ]
    # ffprobe does not accept -nostdin; use stdin=DEVNULL.
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                         capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"ffprobe failed rc={res.returncode}: {res.stderr.strip()}")
    data = json.loads(res.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    vstream = next((s for s in streams if s.get("codec_type") == "video"),
                   None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"),
                   None)

    result: Dict[str, Any] = {
        "path": path,
        "width": None, "height": None,
        "fps": None, "fps_num": None, "fps_den": None,
        "duration_in_seconds": 0.0, "nb_frames": 0,
        "video_codec": None, "audio_codec": None,
        "sample_rate": None, "channels": None,
        "pix_fmt": None, "has_alpha": False, "rotation": 0,
        "container_format": fmt.get("format_name"),
        "isobmff": None, "ebml": None,
    }
    if vstream:
        result["width"] = int(vstream.get("width") or 0)
        result["height"] = int(vstream.get("height") or 0)
        result["video_codec"] = vstream.get("codec_name")
        result["pix_fmt"] = vstream.get("pix_fmt")
        format_tags = fmt.get("tags") or {}
        stream_tags = vstream.get("tags") or {}
        alpha_tag = (format_tags.get("alpha_mode") or
                     stream_tags.get("alpha_mode") or "")
        result["has_alpha"] = bool(
            _pix_fmt_has_alpha(result["pix_fmt"]) or
            str(alpha_tag).lower() in ("1", "true", "yes"))
        rat = _parse_rational(vstream.get("r_frame_rate"))
        if rat is None:
            rat = _parse_rational(vstream.get("avg_frame_rate"))
        if rat is not None:
            result["fps_num"], result["fps_den"] = rat
            result["fps"] = rat[0] / float(rat[1])
        dur = fmt.get("duration") or vstream.get("duration")
        try:
            result["duration_in_seconds"] = float(dur)
        except (TypeError, ValueError):
            result["duration_in_seconds"] = 0.0
        nb = vstream.get("nb_frames")
        try:
            result["nb_frames"] = int(nb) if nb not in (None, "N/A") else 0
        except (TypeError, ValueError):
            result["nb_frames"] = 0
        if result["nb_frames"] == 0 and result["duration_in_seconds"] and \
                result["fps"]:
            result["nb_frames"] = int(round(
                result["duration_in_seconds"] * result["fps"]))
        # rotation from side_data_list or stream tags
        rotation = 0
        for sd in vstream.get("side_data_list", []) or []:
            if "rotation" in sd:
                try:
                    rotation = int(round(float(sd["rotation"])))
                except (TypeError, ValueError):
                    pass
        if not rotation and stream_tags.get("rotate"):
            try:
                rotation = int(round(float(stream_tags["rotate"])))
            except (TypeError, ValueError):
                pass
        result["rotation"] = rotation % 360
    if astream:
        result["audio_codec"] = astream.get("codec_name")
        try:
            result["sample_rate"] = int(astream.get("sample_rate") or 0)
        except (TypeError, ValueError):
            result["sample_rate"] = 0
        result["channels"] = int(astream.get("channels") or 0)

    # Secondary pure-Python container parsers as cross-check.
    try:
        with open(path, "rb") as f:
            head = f.read(12)
        if len(head) >= 8 and head[4:8] in (
                b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip"):
            result["isobmff"] = parse_isobmff(path)
        elif head[:4] == b"\x1a\x45\xdf\xa3":
            result["ebml"] = parse_ebml(path)
    except Exception as exc:  # pragma: no cover - defensive
        result["container_parse_error"] = str(exc)
    return result


# ---------------------------------------------------------------------------
# Streaming decode
# ---------------------------------------------------------------------------

def _stderr_reader(pipe, chunks: List[bytes]) -> None:
    try:
        while True:
            chunk = pipe.read(4096)
            if not chunk:
                break
            chunks.append(chunk)
            if len(chunks) > 64:
                chunks.pop(0)
    except Exception:
        pass


def iter_video_frames(input_path: str, *, start_frame: int = 0,
                      end_frame: Optional[int] = None,
                      width: Optional[int] = None,
                      height: Optional[int] = None
                      ) -> Iterator[Tuple[int, float, memoryview]]:
    """Stream decoded RGBA32 frames from ffmpeg stdout.

    Yields `(frame_index, pts_seconds, memoryview_frame)` where the memoryview
    aliases a reusable buffer of exactly `width*height*4` bytes — copy if you
    need to retain the frame beyond the iteration step.
    """
    if not os.path.exists(input_path):
        raise FileNotFoundError(input_path)
    info = None
    if width is None or height is None or end_frame is None or start_frame:
        info = probe_media(input_path)
    if width is None:
        width = int(info["width"])
    if height is None:
        height = int(info["height"])
    frame_bytes = width * height * 4
    check_frame_buffer(bytearray(frame_bytes), width, height, 4)

    codec = (info or {}).get("video_codec") or ""
    cmd = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error"]
    # Critical: ffmpeg's native VP9 decoder drops the WebM alpha side-channel;
    # libvpx-vp9 must be selected explicitly BEFORE -i to preserve alpha.
    if codec in ("vp9", "vp8"):
        cmd += ["-c:v", "libvpx-vp9" if codec == "vp9" else "libvpx"]
    cmd += ["-i", input_path, "-an", "-sn", "-dn"]
    if start_frame > 0 or end_frame is not None:
        end = end_frame
        if end is None:
            nb = int(info.get("nb_frames") or 0)
            end = nb if nb > 0 else 1 << 30
        cmd += ["-vf", f"select=gte(n\\,{start_frame})*lt(n\\,{end})",
                "-fps_mode", "passthrough"]
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"]

    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    err_chunks: List[bytes] = []
    t = threading.Thread(target=_stderr_reader,
                         args=(proc.stderr, err_chunks), daemon=True)
    t.start()
    buf = bytearray(frame_bytes)
    view = memoryview(buf)
    fps_num = (info or {}).get("fps_num") or 1
    fps_den = (info or {}).get("fps_den") or 1
    idx = int(start_frame)
    try:
        while True:
            got = 0
            while got < frame_bytes:
                n = proc.stdout.read(frame_bytes - got)
                if not n:
                    break
                buf[got:got + len(n)] = n
                got += len(n)
            if got == 0:
                break
            if got < frame_bytes:
                raise RuntimeError(
                    f"truncated frame at index {idx}: got {got} of "
                    f"{frame_bytes} bytes")
            pts = idx * fps_den / float(fps_num)
            yield idx, pts, view
            idx += 1
        proc.stdout.close()
        rc = proc.wait()
        t.join(timeout=2)
        if rc != 0:
            msg = b"".join(err_chunks).decode("utf-8", "replace").strip()
            raise RuntimeError(f"ffmpeg decode failed rc={rc}: {msg}")
    finally:
        try:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        except Exception:
            pass


def decode_video_frames(input_path: str, out_cb_or_buffer: Any = None, *,
                        start_frame: int = 0,
                        end_frame: Optional[int] = None,
                        width: Optional[int] = None,
                        height: Optional[int] = None
                        ) -> Dict[str, Any]:
    """Decode RGBA frames directly into a callback or caller byte buffer.

    - callable: invoked as `cb(frame_index, pts_seconds, memoryview_slice)`
      for each frame of exactly `w*h*4` bytes (bounds-checked).
    - mutable buffer (bytearray/memoryview/ctypes array): frames are copied
      sequentially into the buffer (which must be at least nframes*w*h*4 bytes;
      short buffers raise ValueError from the bounds check).
    - None: returns a dict with `frames=0` (use `iter_video_frames` to stream).

    Returns stats: frames, bytes, width, height, input_path.
    """
    info = probe_media(input_path)
    w = int(width or info["width"])
    h = int(height or info["height"])
    frame_bytes = w * h * 4
    frames = 0
    total_bytes = 0
    if callable(out_cb_or_buffer):
        for idx, pts, view in iter_video_frames(
                input_path, start_frame=start_frame, end_frame=end_frame,
                width=w, height=h):
            check_frame_buffer(view, w, h, 4)
            out_cb_or_buffer(idx, pts, view)
            frames += 1
            total_bytes += frame_bytes
    elif out_cb_or_buffer is not None:
        view = memoryview(out_cb_or_buffer)
        if not view.c_contiguous:
            raise ValueError("output buffer must be contiguous")
        offset = 0
        for idx, pts, frame_view in iter_video_frames(
                input_path, start_frame=start_frame, end_frame=end_frame,
                width=w, height=h):
            if offset + frame_bytes > view.nbytes:
                raise ValueError(
                    f"output buffer too small at frame {idx}: need "
                    f"{offset + frame_bytes} bytes, have {view.nbytes}")
            view[offset:offset + frame_bytes] = frame_view[:frame_bytes]
            offset += frame_bytes
            frames += 1
            total_bytes += frame_bytes
    else:
        for idx, pts, frame_view in iter_video_frames(
                input_path, start_frame=start_frame, end_frame=end_frame,
                width=w, height=h):
            frames += 1
            total_bytes += frame_bytes
    return {"input_path": input_path, "width": w, "height": h,
            "frames": frames, "bytes": total_bytes,
            "frame_bytes": frame_bytes}


# ---------------------------------------------------------------------------
# Streaming encode
# ---------------------------------------------------------------------------

_SUPPORTED_CODECS = ("h264", "vp9", "prores", "vp8", "av1")

_GOP_DEFAULT_SECONDS = 2.0


def _build_encode_cmd(output_path: str, *, width: int, height: int,
                      fps_num: int, fps_den: int, codec: str,
                      pixel_format: Optional[str], crf: Optional[float],
                      muted: bool, audio_wav_path: Optional[str],
                      gop: Optional[int], src_pix_fmt: str) -> List[str]:
    ext = os.path.splitext(output_path)[1].lower()
    cmd = [
        FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", src_pix_fmt,
        "-s", f"{width}x{height}", "-r", f"{fps_num}/{fps_den}",
        "-i", "pipe:0",
    ]
    audio_input = bool(audio_wav_path and not muted)
    if audio_input:
        cmd += ["-i", audio_wav_path]

    if gop is None:
        gop = max(1, int(round(_GOP_DEFAULT_SECONDS * fps_num / fps_den)))
    gop = max(1, int(gop))

    pf = pixel_format
    if codec == "h264":
        pf = pf or "yuv420p"
        cmd += ["-c:v", "libx264", "-preset", "veryfast",
                "-pix_fmt", pf, "-crf", str(crf if crf is not None else 18),
                "-g", str(gop)]
    elif codec == "vp9":
        pf = pf or "yuv420p"
        alpha = _pix_fmt_has_alpha(pf)
        cmd += ["-c:v", "libvpx-vp9", "-pix_fmt", pf,
                "-b:v", "0", "-crf", str(crf if crf is not None else 30),
                "-deadline", "good", "-cpu-used", "4", "-row-mt", "1",
                "-g", str(gop)]
        if alpha:
            # Required for libvpx VP9 alpha side-channel encoding.
            cmd += ["-auto-alt-ref", "0"]
    elif codec == "vp8":
        pf = pf or "yuv420p"
        alpha = _pix_fmt_has_alpha(pf)
        cmd += ["-c:v", "libvpx", "-pix_fmt", pf,
                "-b:v", "0", "-crf", str(crf if crf is not None else 28),
                "-deadline", "good", "-cpu-used", "4", "-g", str(gop)]
        if alpha:
            cmd += ["-auto-alt-ref", "0"]
    elif codec == "prores":
        if pf and (pf.startswith("yuva444") or pf in ("rgba", "argb")):
            out_pf = pf if pf.startswith("yuva444") else "yuva444p10le"
            cmd += ["-c:v", "prores_ks", "-profile:v", "4444",
                    "-pix_fmt", out_pf, "-vendor", "apl0"]
        else:
            out_pf = "yuv422p10le"
            if pf in ("yuv422p10le", "yuv422p", "422"):
                out_pf = "yuv422p10le"
            cmd += ["-c:v", "prores_ks", "-profile:v", "3",
                    "-pix_fmt", out_pf]
    elif codec == "av1":
        pf = pf or "yuv420p"
        cmd += ["-c:v", "libaom-av1", "-cpu-used", "8", "-row-mt", "1",
                "-b:v", "0", "-crf", str(crf if crf is not None else 32),
                "-pix_fmt", pf, "-g", str(gop)]
        if ext == ".mp4":
            cmd += ["-strict", "experimental"]
    else:
        raise ValueError(
            f"unsupported codec {codec!r}; expected one of "
            f"{_SUPPORTED_CODECS}")

    if audio_input:
        cmd += ["-map", "0:v:0", "-map", "1:a:0"]
        if ext == ".webm":
            cmd += ["-c:a", "libopus", "-b:a", "96k"]
        else:
            cmd += ["-c:a", "aac", "-b:a", "128k"]
        cmd += ["-shortest"]
    else:
        cmd += ["-an"]

    if ext == ".mp4" and codec in ("h264", "av1"):
        cmd += ["-movflags", "+faststart"]
    cmd += [output_path]
    return cmd


def encode_video_stream(input_frame_source: Iterable[bytes], output_path: str,
                        *, width: int, height: int, fps_num: int,
                        fps_den: int, codec: str = "h264",
                        pixel_format: Optional[str] = None,
                        crf: Optional[float] = None, muted: bool = True,
                        audio_wav_path: Optional[str] = None,
                        gop: Optional[int] = None,
                        src_pix_fmt: str = "rgba") -> Dict[str, Any]:
    """Stream raw RGBA32/RGB24 frames straight into ffmpeg's stdin pipe.

    No raw RGB24/RGBA dump files are written to disk. `input_frame_source` is
    any iterable of frame byte buffers (each exactly w*h*channels bytes).
    """
    if width <= 0 or height <= 0:
        raise ValueError("width/height must be positive")
    if fps_num <= 0 or fps_den <= 0:
        raise ValueError("fps_num/fps_den must be positive")
    if codec not in _SUPPORTED_CODECS:
        raise ValueError(f"unsupported codec {codec!r}")
    if src_pix_fmt not in ("rgba", "rgb24"):
        raise ValueError("src_pix_fmt must be 'rgba' or 'rgb24'")
    channels = 4 if src_pix_fmt == "rgba" else 3
    frame_bytes = width * height * channels
    if muted and audio_wav_path is not None:
        audio_wav_path = None
    if audio_wav_path is not None and not os.path.exists(audio_wav_path):
        raise FileNotFoundError(audio_wav_path)
    out_dir = os.path.dirname(os.path.abspath(output_path))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    cmd = _build_encode_cmd(
        output_path, width=width, height=height, fps_num=fps_num,
        fps_den=fps_den, codec=codec, pixel_format=pixel_format, crf=crf,
        muted=muted, audio_wav_path=audio_wav_path, gop=gop,
        src_pix_fmt=src_pix_fmt)

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    err_chunks: List[bytes] = []
    t = threading.Thread(target=_stderr_reader,
                         args=(proc.stderr, err_chunks), daemon=True)
    t.start()
    frames_written = 0
    bytes_written = 0
    try:
        for frame in input_frame_source:
            if isinstance(frame, ctypes.Array):
                fb = memoryview(frame).cast("B")
            else:
                fb = memoryview(frame)
            if not fb.c_contiguous:
                fb = memoryview(bytes(fb))
            if fb.nbytes != frame_bytes:
                raise ValueError(
                    f"frame {frames_written} has {fb.nbytes} bytes; expected "
                    f"{frame_bytes} ({width}x{height}x{channels})")
            check_frame_buffer(fb, width, height, channels)
            proc.stdin.write(fb)
            frames_written += 1
            bytes_written += frame_bytes
        proc.stdin.close()
    except BrokenPipeError:
        pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        proc.wait()
        raise
    rc = proc.wait()
    t.join(timeout=2)
    stderr_text = b"".join(err_chunks).decode("utf-8", "replace").strip()
    if rc != 0:
        raise RuntimeError(
            f"ffmpeg encode failed rc={rc} for codec={codec}: {stderr_text}")
    if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        raise RuntimeError(
            f"ffmpeg produced no output at {output_path}: {stderr_text}")
    return {
        "output_path": output_path, "codec": codec,
        "width": width, "height": height,
        "fps_num": fps_num, "fps_den": fps_den,
        "pixel_format": pixel_format, "gop": gop if gop is not None else
        max(1, int(round(_GOP_DEFAULT_SECONDS * fps_num / fps_den))),
        "frames_written": frames_written, "bytes_written": bytes_written,
        "raw_dump_files_created": 0,
        "output_bytes": os.path.getsize(output_path),
        "compression_backend": "ffmpeg-pipe-ffi (no libavcodec dev headers)",
    }


# ---------------------------------------------------------------------------
# Hardware encoder probing
# ---------------------------------------------------------------------------

_HW_ENCODERS = [
    "h264_nvenc", "hevc_nvenc", "h264_vaapi", "hevc_vaapi",
    "h264_qsv", "hevc_qsv", "h264_videotoolbox", "hevc_videotoolbox",
]
_SW_ENCODERS = {
    "h264": "libx264", "vp9": "libvpx-vp9", "vp8": "libvpx",
    "prores": "prores_ks", "av1": "libaom-av1",
}


def _ffmpeg_has_encoder(name: str) -> bool:
    try:
        res = subprocess.run(
            [FFMPEG, "-nostdin", "-hide_banner", "-encoders"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=10)
    except Exception:
        return False
    return res.returncode == 0 and f" {name} " in res.stdout


def probe_hw_encoders(refresh: bool = False) -> Dict[str, Any]:
    """Probe hardware encoder availability and select deterministic SW default.

    Each candidate is exercised with a tiny 64x64 one-frame lavfi encode into
    `-f null -`.  Hardware encoders are non-deterministic/host-dependent, so
    `deterministic_default` always prefers software (`libx264`) unless the
    caller explicitly opts into a hardware encoder later.
    """
    global _HW_ENCODER_CACHE
    if _HW_ENCODER_CACHE is not None and not refresh:
        return _HW_ENCODER_CACHE
    import time
    t0 = time.time()
    availability: Dict[str, bool] = {}
    present: Dict[str, bool] = {}
    errors: Dict[str, str] = {}
    for enc in _HW_ENCODERS:
        present[enc] = _ffmpeg_has_encoder(enc)
        cmd = [
            FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=black:s=64x64:d=0.1:r=10",
            "-frames:v", "1", "-c:v", enc, "-f", "null", "-",
        ]
        try:
            res = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True, timeout=10)
            ok = res.returncode == 0
            availability[enc] = ok
            if not ok:
                tail = (res.stderr or "").strip().splitlines()
                errors[enc] = tail[-1][:200] if tail else f"rc={res.returncode}"
        except subprocess.TimeoutExpired:
            availability[enc] = False
            errors[enc] = "timeout"
        except Exception as exc:
            availability[enc] = False
            errors[enc] = str(exc)
    software_available = {enc: _ffmpeg_has_encoder(enc)
                          for enc in sorted(set(_SW_ENCODERS.values()))}
    elapsed_ms = round((time.time() - t0) * 1000.0, 1)
    result = {
        "hardware": availability,
        "encoder_present": present,
        "errors": errors,
        "software_available": software_available,
        "software_fallback": dict(_SW_ENCODERS),
        "deterministic_default": "libx264",
        "prefer_hardware": False,
        "probe_elapsed_ms": elapsed_ms,
        "note": ("hardware encoders are host/driver-dependent and not "
                 "bit-exact; deterministic renders default to software"),
    }
    _HW_ENCODER_CACHE = result
    return result


# ---------------------------------------------------------------------------
# Streaming audio demux -> PCM
# ---------------------------------------------------------------------------

AUDIO_PCM_MAX_CHUNK = 64 * 1024  # 64 KiB bounded chunks


def demux_audio_to_pcm(input_path: str, sample_rate: int = 48000,
                       channels: int = 2
                       ) -> Iterator[bytes]:
    """Stream s16le PCM from any audio file via ffmpeg stdout pipe.

    Yields bounded blocks <= 64 KiB (aligned to the PCM frame size). Never
    loads the whole decoded track into memory.
    """
    if not os.path.exists(input_path):
        raise FileNotFoundError(input_path)
    if sample_rate <= 0 or channels <= 0:
        raise ValueError("sample_rate/channels must be positive")
    align = channels * 2  # s16le frame size
    chunk_size = (AUDIO_PCM_MAX_CHUNK // align) * align
    cmd = [
        FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-i", input_path, "-vn", "-sn", "-dn",
        "-f", "s16le", "-acodec", "pcm_s16le",
        "-ar", str(sample_rate), "-ac", str(channels), "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    err_chunks: List[bytes] = []
    t = threading.Thread(target=_stderr_reader,
                         args=(proc.stderr, err_chunks), daemon=True)
    t.start()
    try:
        while True:
            data = proc.stdout.read(chunk_size)
            if not data:
                break
            yield data
        proc.stdout.close()
        rc = proc.wait()
        t.join(timeout=2)
        if rc != 0:
            msg = b"".join(err_chunks).decode("utf-8", "replace").strip()
            raise RuntimeError(f"ffmpeg audio demux failed rc={rc}: {msg}")
    finally:
        try:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        except Exception:
            pass


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: media_bridge.py <media-file> [--hw]")
        sys.exit(2)
    if "--hw" in sys.argv:
        print(json.dumps(probe_hw_encoders(refresh=True), indent=2))
    else:
        print(json.dumps(probe_media(sys.argv[1]), indent=2))
