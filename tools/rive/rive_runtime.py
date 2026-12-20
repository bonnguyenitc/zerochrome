"""@remotion/rive equivalent runtime for Phase-1 vector artboards + linear animations.

Public API
----------
* ``load_riv(path_or_bytes) -> RiveFileIR`` (parses, compiles & caches RiveIR)
* ``get_rive_metadata(source) -> dict`` / ``get_artboard_size(source, name=None)``
* ``RiveAnimation`` — Remotion ``<Rive>``-style player (``render_at_frame``)
* ``render_still_png(riv_path, frame, out_png, ...)``
* ``render_video_mp4(riv_path, out_mp4, fps=None, duration_frames=None, ...)``
* ``rive_to_rscene_at_frame(riv_ir, frame_q16, ...) -> str`` (.rscene bridge)
* ``run_rscene_native(rscene_text, ...)`` — render ``.rscene`` in the native
  Rattle ELF (``build/remotion-rattle``) for cross-runtime checks.

Rendering uses the small C rasterizer in ``c/rive_raster.c`` (compiled on
demand to ``build/librive_raster.so`` with ``gcc -O3 -shared -fPIC``).
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import zlib
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from riv_reader import RivFile, RivFormatError, parse_riv
from rive_ir import (
    RiveIR,
    compile_riv,
    deserialize_ir,
    drawlist_canonical_json,
    drawlist_sha256,
    evaluate_artboard,
    serialize_ir,
    FORMAT_VERSION,
)

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD_DIR = os.path.join(HERE, "build")
C_SOURCE = os.path.join(HERE, "c", "rive_raster.c")
IR_CACHE_DIR = os.path.join(BUILD_DIR, "ir_cache")
DEFAULT_RATTLE_BIN = "/home/antigravity/remotion-rattle/build/remotion-rattle"
OUT_DIR = "/tmp/p3_rive_out"

_SOURCE_EXTS = (".riv", ".bin", ".data")


# ---------------------------------------------------------------------------
# Pixel-size helpers
# ---------------------------------------------------------------------------


def artboard_pixel_size(width: float, height: float) -> Tuple[int, int]:
    """Integer raster dimensions for an artboard (fractional artboards round up)."""
    w = int(math.ceil(float(width) - 1e-6))
    h = int(math.ceil(float(height) - 1e-6))
    return (max(1, w), max(1, h))


# ---------------------------------------------------------------------------
# Native rasterizer binding
# ---------------------------------------------------------------------------

_RASTER_LIB = None
_RASTER_PATH: Optional[str] = None


def _lib_filename() -> str:
    return "librive_raster.dylib" if sys.platform == "darwin" else "librive_raster.so"


def build_raster_lib(force: bool = False) -> str:
    """Compile c/rive_raster.c if stale, return path to the shared library."""
    global _RASTER_PATH
    os.makedirs(BUILD_DIR, exist_ok=True)
    lib_path = os.path.join(BUILD_DIR, _lib_filename())
    src_mtime = os.path.getmtime(C_SOURCE)
    if (
        force
        or not os.path.exists(lib_path)
        or os.path.getmtime(lib_path) < src_mtime
    ):
        cc = os.environ.get("CC", "gcc")
        cmd = [cc, "-O3", "-shared", "-fPIC", "-o", lib_path, C_SOURCE, "-lm"]
        if sys.platform == "darwin":
            # clang on macOS: -shared is unsupported; use -dynamiclib.
            cmd = [cc, "-O3", "-dynamiclib", "-fPIC", "-o", lib_path, C_SOURCE, "-lm"]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(
                f"failed to compile rive_raster.c: rc={res.returncode}\n{res.stderr}"
            )
    _RASTER_PATH = lib_path
    return lib_path


class _RcPaint(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_int),
        ("r", ctypes.c_float),
        ("g", ctypes.c_float),
        ("b", ctypes.c_float),
        ("a", ctypes.c_float),
        ("x0", ctypes.c_float),
        ("y0", ctypes.c_float),
        ("x1", ctypes.c_float),
        ("y1", ctypes.c_float),
        ("nstops", ctypes.c_int),
        ("stop_pos", ctypes.POINTER(ctypes.c_float)),
        ("stop_rgba", ctypes.POINTER(ctypes.c_float)),
    ]


class RiveRaster:
    """Thin ctypes wrapper around librive_raster."""

    def __init__(self) -> None:
        path = build_raster_lib()
        lib = ctypes.CDLL(path)
        lib.rc_create.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.rc_create.restype = ctypes.c_void_p
        lib.rc_destroy.argtypes = [ctypes.c_void_p]
        lib.rc_destroy.restype = None
        lib.rc_clear.argtypes = [ctypes.c_void_p, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float]
        lib.rc_clear.restype = None
        lib.rc_fill.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(_RcPaint),
        ]
        lib.rc_fill.restype = ctypes.c_int
        lib.rc_stroke.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_float,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(_RcPaint),
        ]
        lib.rc_stroke.restype = ctypes.c_int
        lib.rc_get_rgba8.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte)]
        lib.rc_get_rgba8.restype = ctypes.c_int
        lib.rc_get_rgb24.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte)]
        lib.rc_get_rgb24.restype = ctypes.c_int
        self.lib = lib

    # -- paint conversion --------------------------------------------------
    @staticmethod
    def _make_paint(paint: Dict[str, Any]) -> Tuple[_RcPaint, List[Any]]:
        keepalive: List[Any] = []
        if paint["type"] == "solid":
            rgba = paint["rgba"]
            p = _RcPaint()
            p.kind = 0
            p.r = float(rgba[0])
            p.g = float(rgba[1])
            p.b = float(rgba[2])
            p.a = float(rgba[3])
            p.x0 = p.y0 = p.x1 = p.y1 = 0.0
            p.nstops = 0
            p.stop_pos = None
            p.stop_rgba = None
            return p, keepalive
        stops = paint["stops"]
        n = len(stops)
        sp = (ctypes.c_float * max(1, n))()
        sr = (ctypes.c_float * max(4, 4 * n))()
        for i, (pos, rgba) in enumerate(stops):
            sp[i] = float(pos)
            for k in range(4):
                sr[i * 4 + k] = float(rgba[k])
        keepalive.extend([sp, sr])
        p = _RcPaint()
        p.kind = 1 if paint["type"] == "linear" else 2
        p.r = p.g = p.b = p.a = 0.0
        p.x0 = float(paint["x0"])
        p.y0 = float(paint["y0"])
        p.x1 = float(paint["x1"])
        p.y1 = float(paint["y1"])
        p.nstops = n
        p.stop_pos = ctypes.cast(sp, ctypes.POINTER(ctypes.c_float))
        p.stop_rgba = ctypes.cast(sr, ctypes.POINTER(ctypes.c_float))
        return p, keepalive

    def render_drawlist(
        self,
        drawlist: Dict[str, Any],
        background: Optional[Sequence[float]] = None,
        rgb24: bool = False,
    ) -> bytes:
        """Rasterize a DrawList -> RGBA8 (or RGB24) pixel bytes."""
        w, h = artboard_pixel_size(drawlist["width"], drawlist["height"])
        canvas = self.lib.rc_create(w, h)
        if not canvas:
            raise RuntimeError("rc_create failed")
        try:
            if background is not None:
                bg = list(background)
                if len(bg) == 3:
                    bg = [bg[0], bg[1], bg[2], 255]
                if max(bg[:4]) > 1.0:
                    bg = [c / 255.0 for c in bg[:4]]
                self.lib.rc_clear(
                    ctypes.c_void_p(canvas),
                    ctypes.c_float(bg[0]),
                    ctypes.c_float(bg[1]),
                    ctypes.c_float(bg[2]),
                    ctypes.c_float(bg[3]),
                )
            for item in drawlist["items"]:
                paint, _keep = self._make_paint(item["paint"])
                if item["kind"] == "fill":
                    contours = item["contours"]
                    if not contours:
                        continue
                    flat: List[float] = []
                    offs = [0]
                    for contour in contours:
                        for x, y in contour:
                            flat.append(float(x))
                            flat.append(float(y))
                        offs.append(offs[-1] + len(contour))
                    npts = offs[-1]
                    if npts < 3:
                        continue
                    arr = (ctypes.c_float * (2 * npts))(*flat)
                    off_arr = (ctypes.c_int * len(offs))(*offs)
                    rule = 1 if item.get("fill_rule") == "evenodd" else 0
                    rc = self.lib.rc_fill(
                        ctypes.c_void_p(canvas),
                        arr,
                        npts,
                        off_arr,
                        len(contours),
                        rule,
                        ctypes.byref(paint),
                    )
                    if rc != 0:
                        raise RuntimeError("rc_fill failed")
                else:  # stroke
                    closed = 1 if item.get("closed") else 0
                    thickness = float(item["thickness"])
                    cap = int(item.get("cap", 0))
                    join = int(item.get("join", 0))
                    for contour in item["contours"]:
                        npts = len(contour)
                        if npts < 2:
                            continue
                        flat = [coord for pt in contour for coord in (float(pt[0]), float(pt[1]))]
                        arr = (ctypes.c_float * (2 * npts))(*flat)
                        rc = self.lib.rc_stroke(
                            ctypes.c_void_p(canvas),
                            arr,
                            npts,
                            closed,
                            ctypes.c_float(thickness),
                            cap,
                            join,
                            ctypes.byref(paint),
                        )
                        if rc != 0:
                            raise RuntimeError("rc_stroke failed")
            nbytes = w * h * (3 if rgb24 else 4)
            out = (ctypes.c_ubyte * nbytes)()
            if rgb24:
                self.lib.rc_get_rgb24(ctypes.c_void_p(canvas), out)
            else:
                self.lib.rc_get_rgba8(ctypes.c_void_p(canvas), out)
            return bytes(out)
        finally:
            self.lib.rc_destroy(ctypes.c_void_p(canvas))


def _get_raster() -> RiveRaster:
    global _RASTER_LIB
    if _RASTER_LIB is None:
        _RASTER_LIB = RiveRaster()
    return _RASTER_LIB


# ---------------------------------------------------------------------------
# PNG helpers (pure stdlib, deterministic)
# ---------------------------------------------------------------------------


def write_png_rgba(path: str, rgba: bytes, width: int, height: int) -> None:
    if len(rgba) != width * height * 4:
        raise ValueError("rgba byte count does not match width*height*4")

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw = bytearray()
    row = width * 4
    for y in range(height):
        raw.append(0)
        raw += rgba[y * row : (y + 1) * row]
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + chunk(b"IEND", b"")
    )
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(png)


def read_png_size(path: str) -> Tuple[int, int]:
    with open(path, "rb") as fh:
        data = fh.read(24)
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    w, h = struct.unpack(">II", data[16:24])
    return (int(w), int(h))


# ---------------------------------------------------------------------------
# Load + cache + metadata
# ---------------------------------------------------------------------------


class RiveFileIR:
    """Compiled Rive file wrapper (cached by content SHA-256)."""

    def __init__(self, ir: RiveIR, sha256: str, source: str = "", riv: Optional[RivFile] = None):
        self.ir = ir
        self.sha256 = sha256
        self.source = source
        self.riv = riv

    # convenience ---------------------------------------------------------
    def resolve_artboard(self, name_or_idx: Any = None) -> Dict[str, Any]:
        return self.ir.resolve_artboard(name_or_idx)

    def metadata(self) -> Dict[str, Any]:
        return _metadata_from_ir(self.ir, self.sha256)

    def get_rive_metadata(self) -> Dict[str, Any]:
        return self.metadata()

    def get_artboard_size(self, artboard_name: Any = None) -> Tuple[float, float]:
        ab = self.ir.resolve_artboard(artboard_name)
        return (float(ab["width"]), float(ab["height"]))


_LOAD_CACHE: Dict[str, RiveFileIR] = {}


def _read_source_bytes(source: Any) -> Tuple[bytes, str]:
    if isinstance(source, (bytes, bytearray, memoryview)):
        return bytes(source), "<bytes>"
    if isinstance(source, (str, os.PathLike)):
        path = os.fspath(source)
        with open(path, "rb") as fh:
            return fh.read(), path
    raise TypeError(f"unsupported Rive source type {type(source).__name__}")


def load_riv(
    source: Union[str, os.PathLike, bytes, bytearray, RiveIR, RiveFileIR],
    *,
    use_disk_cache: bool = True,
    definitions_path: Optional[str] = None,
) -> RiveFileIR:
    """Parse + compile a ``.riv`` file (or bytes) into a cached RiveIR."""
    if isinstance(source, RiveFileIR):
        return source
    if isinstance(source, RiveIR):
        sha = source.source_sha256 or source.sha256()
        cached = _LOAD_CACHE.get(sha)
        if cached is not None:
            return cached
        wrap = RiveFileIR(source, sha, "<RiveIR>")
        _LOAD_CACHE[sha] = wrap
        return wrap
    data, label = _read_source_bytes(source)
    sha = hashlib.sha256(data).hexdigest()
    cached = _LOAD_CACHE.get(sha)
    if cached is not None:
        return cached
    if use_disk_cache:
        try:
            os.makedirs(IR_CACHE_DIR, exist_ok=True)
            cache_path = os.path.join(IR_CACHE_DIR, f"{sha[:40]}_irv{FORMAT_VERSION}.rivir")
            if os.path.exists(cache_path):
                with open(cache_path, "rb") as fh:
                    ir = deserialize_ir(fh.read())
                wrap = RiveFileIR(ir, sha, label, None)
                _LOAD_CACHE[sha] = wrap
                return wrap
        except Exception:
            pass
    riv = parse_riv(data)
    ir = compile_riv(riv)
    ir.source_sha256 = sha
    if use_disk_cache:
        try:
            os.makedirs(IR_CACHE_DIR, exist_ok=True)
            cache_path = os.path.join(IR_CACHE_DIR, f"{sha[:40]}_irv{FORMAT_VERSION}.rivir")
            tmp = cache_path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(serialize_ir(ir))
            os.replace(tmp, cache_path)
        except Exception:
            pass
    wrap = RiveFileIR(ir, sha, label, riv)
    _LOAD_CACHE[sha] = wrap
    return wrap


def _metadata_from_ir(ir: RiveIR, sha256: str = "") -> Dict[str, Any]:
    loop_names = {0: "oneShot", 1: "loop", 2: "pingPong"}
    artboards: List[Dict[str, Any]] = []
    for ab in ir.artboards:
        anims: List[Dict[str, Any]] = []
        for a in ab["animations"]:
            fps = int(a["fps"]) or 60  # LinearAnimation.fps default = 60
            dur = int(a["duration"])
            nkf = sum(len(t["frames"]) for t in a["tracks"])
            anims.append(
                {
                    "name": a["name"],
                    "duration_in_frames": dur,
                    "duration_in_seconds": dur / float(fps),
                    "fps": fps,
                    "loop": loop_names.get(int(a["loop_value"]), "oneShot"),
                    "loop_value": int(a["loop_value"]),
                    "speed": float(a["speed"]),
                    "work_start": int(a["work_start"]),
                    "work_end": int(a["work_end"]),
                    "enable_work_area": bool(a["enable_work_area"]),
                    "keyed_tracks": len(a["tracks"]),
                    "keyframes": nkf,
                }
            )
        pw, ph = artboard_pixel_size(ab["width"], ab["height"])
        artboards.append(
            {
                "name": ab["name"],
                "width": float(ab["width"]),
                "height": float(ab["height"]),
                "pixel_width": pw,
                "pixel_height": ph,
                "origin_x": float(ab["origin_x"]),
                "origin_y": float(ab["origin_y"]),
                # Artboard Core has no fps property; LinearAnimation.fps defaults to 60.
                "fps": 60,
                "animations": anims,
                "state_machines": list(ab["state_machines"]),
            }
        )
    default_idx = ir.default_artboard if 0 <= ir.default_artboard < len(artboards) else 0
    return {
        "artboards": artboards,
        "default_artboard": artboards[default_idx]["name"] if artboards else None,
        "major_version": ir.major,
        "minor_version": ir.minor,
        "file_id": ir.file_id,
        "sha256": sha256,
        "ir_sha256": ir.sha256(),
    }


def get_rive_metadata(source: Any) -> Dict[str, Any]:
    """Remotion ``getRiveMetadata`` equivalent."""
    if isinstance(source, RiveIR):
        return _metadata_from_ir(source, source.source_sha256)
    f = load_riv(source)
    return f.metadata()


def get_artboard_size(source: Any, artboard_name: Any = None) -> Tuple[float, float]:
    """Return the artboard's ``(width, height)`` (float artboard units)."""
    f = load_riv(source)
    return f.get_artboard_size(artboard_name)


def get_artboard_pixel_size(source: Any, artboard_name: Any = None) -> Tuple[int, int]:
    w, h = get_artboard_size(source, artboard_name)
    return artboard_pixel_size(w, h)


# ---------------------------------------------------------------------------
# RiveAnimation player
# ---------------------------------------------------------------------------


def _resolve_animation_name(ab: Dict[str, Any], animation: Any) -> Optional[str]:
    anims = ab["animations"]
    if animation is None:
        return None
    if animation == "__first__":
        return anims[0]["name"] if anims else None
    if isinstance(animation, int):
        if not (0 <= animation < len(anims)):
            raise RivFormatError(f"animation index {animation} out of range")
        return anims[animation]["name"]
    if isinstance(animation, str):
        for a in anims:
            if a["name"] == animation:
                return a["name"]
        raise RivFormatError(f"animation {animation!r} not found on artboard {ab['name']!r}")
    raise TypeError("animation must be a name, index or None")


class RiveAnimation:
    """Remotion ``<Rive>``-style deterministic fixed-step player."""

    def __init__(
        self,
        source: Any,
        artboard: Any = None,
        animation: Any = None,
        playback_rate: float = 1.0,
        loop: bool = True,
        background: Optional[Sequence[float]] = None,
    ) -> None:
        self.file = load_riv(source)
        self.artboard_name = self.file.resolve_artboard(artboard)["name"]
        ab = self.file.resolve_artboard(artboard)
        self.animation_name = _resolve_animation_name(ab, animation)
        self.playback_rate = float(playback_rate)
        self.playback_rate_q16 = int(round(self.playback_rate * 65536.0))
        self.should_loop = bool(loop)
        self.loop = bool(loop)
        self.background = background
        self._raster = _get_raster()
        self._ab = ab
        anim = self._anim_dict()
        self.fps = (int(anim["fps"]) or 60) if anim is not None else 60
        self.duration_in_frames = int(anim["duration"]) if anim is not None else 0
        self.width, self.height = ab["width"], ab["height"]
        self.pixel_width, self.pixel_height = artboard_pixel_size(self.width, self.height)

    def _anim_dict(self) -> Optional[Dict[str, Any]]:
        if self.animation_name is None:
            return None
        for a in self._ab["animations"]:
            if a["name"] == self.animation_name:
                return a
        return None

    def evaluate_q16(self, frame_q16: int) -> Dict[str, Any]:
        return evaluate_artboard(
            self.file.ir,
            self.artboard_name,
            self.animation_name,
            int(frame_q16),
            self.playback_rate_q16,
        )

    def render_q16(self, frame_q16: int) -> bytes:
        dl = self.evaluate_q16(frame_q16)
        return self._raster.render_drawlist(dl, background=self.background)

    def render_rgb24_q16(self, frame_q16: int, background: Optional[Sequence[float]] = (0, 0, 0)) -> bytes:
        dl = self.evaluate_q16(frame_q16)
        return self._raster.render_drawlist(dl, background=background, rgb24=True)

    def render_at_frame(self, frame: Union[int, float]) -> bytes:
        """Render RGBA8 bytes at ``frame`` (fixed-step, pure function)."""
        return self.render_q16(int(round(float(frame) * 65536.0)))

    def render_at_frame_rgb24(
        self, frame: Union[int, float], background: Optional[Sequence[float]] = (0, 0, 0)
    ) -> bytes:
        return self.render_rgb24_q16(int(round(float(frame) * 65536.0)), background)

    @property
    def size(self) -> Tuple[int, int]:
        return (self.pixel_width, self.pixel_height)


# ---------------------------------------------------------------------------
# Stills + video
# ---------------------------------------------------------------------------


def render_still_png(
    riv_path: Any,
    frame: Union[int, float],
    out_png: str,
    artboard: Any = None,
    animation: Any = None,
    background: Optional[Sequence[float]] = None,
    playback_rate: float = 1.0,
) -> Dict[str, Any]:
    """Render one frame to ``out_png``; returns a summary dict."""
    anim = RiveAnimation(
        riv_path,
        artboard=artboard,
        animation=animation,
        playback_rate=playback_rate,
        background=background,
    )
    fq16 = int(round(float(frame) * 65536.0))
    dl = anim.evaluate_q16(fq16)
    rgba = anim._raster.render_drawlist(dl, background=background)
    w, h = artboard_pixel_size(dl["width"], dl["height"])
    write_png_rgba(out_png, rgba, w, h)
    return {
        "path": out_png,
        "width": w,
        "height": h,
        "frame": frame,
        "frame_q16": fq16,
        "artboard": anim.artboard_name,
        "animation": anim.animation_name,
        "rgba_sha256": hashlib.sha256(rgba).hexdigest(),
        "drawlist_sha256": drawlist_sha256(dl),
        "items": len(dl["items"]),
    }


def _ffmpeg_bin() -> str:
    return os.environ.get("FFMPEG", "ffmpeg")


def _ffprobe_bin() -> str:
    return os.environ.get("FFPROBE", "ffprobe")


def render_video_mp4(
    riv_path: Any,
    out_mp4: str,
    fps: Optional[int] = None,
    duration_frames: Optional[int] = None,
    artboard: Any = None,
    animation: Any = None,
    background: Optional[Sequence[float]] = (0, 0, 0),
    playback_rate: float = 1.0,
    crf: int = 16,
) -> Dict[str, Any]:
    """Render frames ``[0, duration_frames)`` at fixed step 1/fps to H.264 MP4."""
    anim = RiveAnimation(
        riv_path,
        artboard=artboard,
        animation=animation,
        playback_rate=playback_rate,
        background=background,
    )
    if animation is None and anim.animation_name is None and anim._ab["animations"]:
        # Convenience: default to the first animation when one exists.
        anim = RiveAnimation(
            riv_path,
            artboard=artboard,
            animation="__first__",
            playback_rate=playback_rate,
            background=background,
        )
    out_fps = int(fps) if fps else (anim.fps or 30)
    if duration_frames is None:
        duration_frames = max(1, anim.duration_in_frames)
    duration_frames = int(duration_frames)
    if duration_frames < 1:
        raise ValueError("duration_frames must be >= 1")
    if out_fps < 1:
        raise ValueError("fps must be >= 1")
    w, h = artboard_pixel_size(anim.width, anim.height)
    # libx264 + yuv420p requires even dimensions; pad odd artboards by 1px.
    enc_w = w + (w % 2)
    enc_h = h + (h % 2)
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    cmd = [
        _ffmpeg_bin(),
        "-nostdin",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{w}x{h}",
        "-r",
        str(out_fps),
        "-i",
        "pipe:0",
    ]
    if enc_w != w or enc_h != h:
        cmd += ["-vf", f"pad={enc_w}:{enc_h}:0:0:black"]
    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        out_mp4,
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stderr is not None
    write_failed = False
    try:
        for i in range(duration_frames):
            fq16 = int(round(i * 65536.0))
            rgb = anim.render_rgb24_q16(fq16, background=background)
            proc.stdin.write(rgb)
    except BrokenPipeError:
        write_failed = True
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
    err = proc.stderr.read()
    rc = proc.wait()
    if rc != 0 or write_failed:
        raise RuntimeError(
            f"ffmpeg failed rc={rc}: {err.decode('utf-8', 'replace')}"
        )
    return {
        "path": out_mp4,
        "fps": out_fps,
        "frames": duration_frames,
        "width": enc_w,
        "height": enc_h,
        "source_width": w,
        "source_height": h,
        "artboard": anim.artboard_name,
        "animation": anim.animation_name,
    }


def probe_video(path: str) -> Dict[str, Any]:
    """ffprobe a video (note: ffprobe is run WITHOUT -nostdin)."""
    cmd = [
        _ffprobe_bin(),
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-count_frames",
        "-show_entries",
        "stream=width,height,nb_read_frames,r_frame_rate,codec_name,pix_fmt",
        "-of",
        "json",
        path,
    ]
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {res.stderr}")
    info = json.loads(res.stdout)
    streams = info.get("streams", [])
    if not streams:
        raise RuntimeError("ffprobe: no video stream")
    st = streams[0]
    num, _, den = str(st.get("r_frame_rate", "0/1")).partition("/")
    fps = float(num) / float(den) if float(den or 0) != 0 else 0.0
    return {
        "width": int(st["width"]),
        "height": int(st["height"]),
        "nb_read_frames": int(st.get("nb_read_frames", 0)),
        "fps": fps,
        "codec_name": st.get("codec_name", ""),
        "pix_fmt": st.get("pix_fmt", ""),
    }


def decode_video_frame_rgb24(path: str, frame_index: int = 0) -> Tuple[int, int, bytes]:
    """Decode one frame of a video to RGB24 bytes via ffmpeg."""
    probe = probe_video(path)
    w, h = probe["width"], probe["height"]
    cmd = [
        _ffmpeg_bin(),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        path,
        "-vf",
        f"select=eq(n\\,{int(frame_index)})",
        "-vframes",
        "1",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True)
    if res.returncode != 0 or len(res.stdout) != w * h * 3:
        raise RuntimeError(
            f"ffmpeg frame decode failed rc={res.returncode} bytes={len(res.stdout)} expected={w*h*3} err={res.stderr.decode('utf-8','replace')}"
        )
    return w, h, res.stdout


# ---------------------------------------------------------------------------
# .rscene bridge (coarse bounding-shape mapping -> native Rattle ELF check)
# ---------------------------------------------------------------------------


def _item_bbox(contours: Sequence[Sequence[Sequence[float]]]) -> Optional[Tuple[float, float, float, float]]:
    minx = miny = 1e30
    maxx = maxy = -1e30
    for contour in contours:
        for pt in contour:
            x, y = float(pt[0]), float(pt[1])
            if x < minx:
                minx = x
            if x > maxx:
                maxx = x
            if y < miny:
                miny = y
            if y > maxy:
                maxy = y
    if minx > maxx:
        return None
    return (minx, miny, maxx, maxy)


def _is_ellipse_contour(contour: Sequence[Sequence[float]]) -> bool:
    n = len(contour)
    if n < 24:
        return False
    box = _item_bbox([contour])
    if box is None:
        return False
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return False
    rx, ry = w * 0.5, h * 0.5
    cx, cy = x0 + rx, y0 + ry
    good = 0
    for pt in contour:
        nx = (float(pt[0]) - cx) / rx
        ny = (float(pt[1]) - cy) / ry
        r = math.sqrt(nx * nx + ny * ny)
        if abs(r - 1.0) <= 0.14:
            good += 1
    return good / float(n) >= 0.85


def _polygon_area(contour: Sequence[Sequence[float]]) -> float:
    n = len(contour)
    if n < 3:
        return 0.0
    area2 = 0.0
    for i in range(n):
        x0, y0 = float(contour[i][0]), float(contour[i][1])
        x1, y1 = float(contour[(i + 1) % n][0]), float(contour[(i + 1) % n][1])
        area2 += x0 * y1 - x1 * y0
    return abs(area2) * 0.5


def _is_rect_contour(contour: Sequence[Sequence[float]]) -> bool:
    """Axis-aligned rectangle / rounded rectangle bounding approximation."""
    if len(contour) < 3:
        return False
    box = _item_bbox([contour])
    if box is None:
        return False
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return False
    area = _polygon_area(contour)
    # Rounded rects fill ~0.98 of their bbox; ellipses 0.785; triangles 0.5.
    return area >= 0.80 * w * h


def _paint_avg_rgba(paint: Dict[str, Any]) -> Tuple[int, int, int, int]:
    if paint["type"] == "solid":
        r, g, b, a = paint["rgba"]
        return (
            int(max(0, min(255, round(r * 255)))),
            int(max(0, min(255, round(g * 255)))),
            int(max(0, min(255, round(b * 255)))),
            int(max(0, min(255, round(a * 255)))),
        )
    stops = paint["stops"]
    n = max(1, len(stops))
    r = g = b = a = 0.0
    for _pos, rgba in stops:
        r += rgba[0]
        g += rgba[1]
        b += rgba[2]
        a += rgba[3]
    r /= n
    g /= n
    b /= n
    a /= n
    return (
        int(max(0, min(255, round(r * 255)))),
        int(max(0, min(255, round(g * 255)))),
        int(max(0, min(255, round(b * 255)))),
        int(max(0, min(255, round(a * 255)))),
    )


def rive_to_rscene_at_frame(
    riv_ir: Any,
    frame_q16: int = 0,
    *,
    artboard: Any = None,
    animation: Any = None,
    playback_rate_q16: int = 65536,
    max_layers: int = 48,
) -> str:
    """Map evaluated drawable bounding shapes at a frame to valid ``.rscene``.

    Coarse Phase-1 bridge: filled solid/gradient shapes become ``RECT`` /
    ``CIRCLE`` / ``STAR`` directives (bounding approximations) over a ``BG``.
    Returns the ``.rscene`` text (with ``RENDER raw`` for one frame).
    """
    if isinstance(riv_ir, RiveFileIR):
        ir = riv_ir.ir
    elif isinstance(riv_ir, RiveIR):
        ir = riv_ir
    else:
        ir = load_riv(riv_ir).ir

    ab_obj = ir.resolve_artboard(artboard)
    anim_name: Optional[str] = None
    if animation is not None:
        if animation == "__first__":
            anim_name = ab_obj["animations"][0]["name"] if ab_obj["animations"] else None
        elif isinstance(animation, int):
            anim_name = ab_obj["animations"][animation]["name"]
        else:
            anim_name = animation

    dl = evaluate_artboard(ir, ab_obj["name"], anim_name, int(frame_q16), int(playback_rate_q16))
    ab = ir.resolve_artboard(ab_obj["name"])
    W, H = artboard_pixel_size(ab["width"], ab["height"])

    fps = 30
    if anim_name is not None:
        for a in ab["animations"]:
            if a["name"] == anim_name:
                fps = int(a["fps"]) or 30
                break

    lines: List[str] = [
        "RSCENE",
        f"CONFIG {W} {H} {fps} 1",
        "RENDER raw 0 1",
    ]

    # Background: artboard-level fill if present, else dark neutral.
    bg_line: Optional[str] = None
    dir_lines: List[str] = []
    for item in dl["items"]:
        if item["kind"] != "fill":
            continue
        if not item["contours"]:
            continue
        box = _item_bbox(item["contours"])
        if box is None:
            continue
        x0, y0, x1, y1 = box
        bw, bh = x1 - x0, y1 - y0
        r, g, b, a = _paint_avg_rgba(item["paint"])
        if a <= 2 or bw <= 0.5 or bh <= 0.5:
            continue
        covers = (bw >= W - 2 and bh >= H - 2)
        if covers and item.get("shape_slot") == 0:
            if bg_line is None:
                # Vertical gradient from slightly brighter top to colour bottom.
                r2 = max(0, r - 6)
                g2 = max(0, g - 6)
                b2 = max(0, b - 8)
                bg_line = f"BG 0 1 {r} {g} {b} {r2} {g2} {b2}"
            continue
        if len(dir_lines) >= max_layers:
            continue
        # Classify each contour, falling back to overall bbox RECT.
        emitted = False
        for contour in item["contours"]:
            cbox = _item_bbox([contour])
            if cbox is None:
                continue
            cx0, cy0, cx1, cy1 = cbox
            cw, ch = cx1 - cx0, cy1 - cy0
            if cw < 0.5 or ch < 0.5:
                continue
            if _is_ellipse_contour(contour):
                cx = int(round((cx0 + cx1) * 0.5))
                cy = int(round((cy0 + cy1) * 0.5))
                rad = int(round((cw + ch) * 0.25))
                if rad < 1:
                    continue
                dir_lines.append(
                    f"CIRCLE 0 1 {cx} {cy} {cx} {cy} {rad} {rad} {r} {g} {b} {a} 0"
                )
                emitted = True
            elif _is_rect_contour(contour):
                ix0 = int(round(cx0))
                iy0 = int(round(cy0))
                iw = max(1, int(round(cw)))
                ih = max(1, int(round(ch)))
                dir_lines.append(
                    f"RECT 0 1 {ix0} {iy0} {ix0} {iy0} {iw} {ih} 0 {r} {g} {b} {a} 0"
                )
                emitted = True
            else:
                cx = int(round((cx0 + cx1) * 0.5))
                cy = int(round((cy0 + cy1) * 0.5))
                outer = max(2, int(round(max(cw, ch) * 0.5)))
                inner = max(1, int(round(outer * 0.45)))
                pts = max(3, min(8, len(contour)))
                dir_lines.append(
                    f"STAR 0 1 {cx} {cy} {outer} {inner} {pts} 0 {r} {g} {b} {a}"
                )
                emitted = True
            if len(dir_lines) >= max_layers:
                break
        if emitted:
            continue

    if bg_line is None:
        bg_line = "BG 0 1 10 12 20 4 5 10"
    lines.append(bg_line)
    lines.extend(dir_lines)
    return "\n".join(lines) + "\n"


def parse_rscene_config(rscene_text: str) -> Dict[str, Any]:
    cfg = {"width": 640, "height": 360, "fps": 30, "duration": 120}
    for line in rscene_text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 5 and parts[0] == "CONFIG":
            cfg = {
                "width": int(parts[1]),
                "height": int(parts[2]),
                "fps": int(parts[3]),
                "duration": int(parts[4]),
            }
            break
    return cfg


def run_rscene_native(
    rscene_text: str,
    *,
    binary: Optional[str] = None,
    workdir: str = OUT_DIR,
    timeout: float = 120.0,
    max_pixels: int = 268435456,
) -> Dict[str, Any]:
    """Render a ``.rscene`` with the native Rattle ELF and return raw bytes.

    Runs under ``ulimit -s 8192``.  Returns dict with ``rc``, ``stdout``
    (bytes), ``stderr`` (str), ``width``, ``height``, ``frames``.
    """
    bin_path = binary or os.environ.get("RATTLE_BIN") or DEFAULT_RATTLE_BIN
    if not os.path.exists(bin_path):
        raise FileNotFoundError(f"native Rattle binary not found: {bin_path}")
    os.makedirs(workdir, exist_ok=True)
    scene_path = os.path.join(workdir, "bridge.rscene")
    with open(scene_path, "w", encoding="utf-8") as fh:
        fh.write(rscene_text)
    cfg = parse_rscene_config(rscene_text)
    shell = 'ulimit -s 8192; exec "$1" --max-pixels "$2" "$3"'
    res = subprocess.run(
        ["bash", "-c", shell, "rscene", bin_path, str(int(max_pixels)), scene_path],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )
    return {
        "rc": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr.decode("utf-8", "replace"),
        "width": cfg["width"],
        "height": cfg["height"],
        "frames": cfg["duration"],
        "scene_path": scene_path,
    }


__all__ = [
    "RiveFileIR",
    "RiveAnimation",
    "RiveRaster",
    "load_riv",
    "get_rive_metadata",
    "get_artboard_size",
    "get_artboard_pixel_size",
    "artboard_pixel_size",
    "render_still_png",
    "render_video_mp4",
    "probe_video",
    "decode_video_frame_rgb24",
    "write_png_rgba",
    "read_png_size",
    "rive_to_rscene_at_frame",
    "run_rscene_native",
    "build_raster_lib",
]
