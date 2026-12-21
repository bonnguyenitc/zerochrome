"""Remotion-Rattle Python SDK.

Thin Pythonic wrapper around the C-ABI bridge shared library
(``build/lib/libremotion_rattle.so``) and the native ``remotion-rattle`` ELF.

Public API:
    render_still(scene, frame=0, asset_root=None) -> bytes (PNG)
    render_still_file(scene, out_path, frame=0, asset_root=None) -> Path
    render_still_raw(scene, frame=0, asset_root=None) -> (rgb24, width, height)
    render_media(scene_or_path, out_path, codec='h264', frame_range=None, ...)
    get_compositions(scene_or_path) -> list[dict]
    select_composition(scene_or_path, composition_id=None) -> dict
    CancelSignal (thread-safe cancellation token)
    version() -> str
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

__all__ = [
    "CancelSignal",
    "RemotionRattleError",
    "RenderCancelledError",
    "render_still",
    "render_still_file",
    "render_still_raw",
    "render_media",
    "get_compositions",
    "select_composition",
    "version",
]

__version__ = "0.1.0"

_HERE = Path(__file__).resolve()
_REPO_ROOT = _HERE.parents[3]


class RemotionRattleError(RuntimeError):
    """Raised when the native engine or bridge reports an error."""

    def __init__(self, message: str, code: Optional[int] = None, kind: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.kind = kind


class RenderCancelledError(RemotionRattleError):
    """Raised when a render is aborted via CancelSignal."""

    def __init__(self, message: str = "render cancelled"):
        super().__init__(message, kind="cancelled")
        self.cancelled = True


class CancelSignal:
    """Thread-safe cancellation token checked by render_media per chunk."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def aborted(self) -> bool:
        return self._event.is_set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        return self._event.wait(timeout)

    def reset(self) -> None:
        self._event.clear()


# ---------------------------------------------------------------------------
# ctypes bridge loading
# ---------------------------------------------------------------------------

_lib: Optional[ctypes.CDLL] = None
_lib_lock = threading.Lock()

_FRAME_CB = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_uint8),
    ctypes.c_uint32,
    ctypes.c_uint32,
    ctypes.c_uint32,
    ctypes.c_void_p,
)
_CANCEL_CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


def _candidate_library_paths() -> Iterable[Path]:
    env = os.environ.get("REMOTION_RATTLE_LIB")
    if env:
        yield Path(env)
    yield _REPO_ROOT / "build" / "lib" / "libremotion_rattle.so"
    yield Path("/home/antigravity/remotion-rattle/build/lib/libremotion_rattle.so")
    yield _REPO_ROOT / "packages" / "renderer" / "build" / "libremotion_rattle.so"


def _load_lib() -> ctypes.CDLL:
    global _lib
    if _lib is not None:
        return _lib
    with _lib_lock:
        if _lib is not None:
            return _lib
        last_err: Optional[Exception] = None
        for cand in _candidate_library_paths():
            try:
                if not cand.exists():
                    continue
                lib = ctypes.CDLL(str(cand))
                _configure_lib(lib)
                _lib = lib
                return lib
            except Exception as exc:  # pragma: no cover - defensive
                last_err = exc
                continue
        raise RemotionRattleError(
            "could not load libremotion_rattle.so "
            f"(searched: {[str(p) for p in _candidate_library_paths()]}): {last_err}"
        )


def _configure_lib(lib: ctypes.CDLL) -> None:
    c = ctypes
    lib.rr_version.restype = c.c_char_p
    lib.rr_version.argtypes = []
    lib.rr_abi_version.restype = c.c_int
    lib.rr_abi_version.argtypes = []
    lib.rr_free.restype = None
    lib.rr_free.argtypes = [c.c_void_p]

    lib.rr_parse_config.restype = c.c_int
    lib.rr_parse_config.argtypes = [
        c.c_char_p,
        c.c_size_t,
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_uint32),
    ]

    lib.rr_render_still_raw.restype = c.c_int
    lib.rr_render_still_raw.argtypes = [
        c.c_char_p,
        c.c_size_t,
        c.c_char_p,
        c.c_uint32,
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_uint8),
        c.c_size_t,
        c.POINTER(c.c_size_t),
        c.c_char_p,
        c.c_size_t,
    ]

    lib.rr_render_still_alloc.restype = c.c_int
    lib.rr_render_still_alloc.argtypes = [
        c.c_char_p,
        c.c_size_t,
        c.c_char_p,
        c.c_uint32,
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_uint32),
        c.POINTER(c.POINTER(c.c_uint8)),
        c.POINTER(c.c_size_t),
        c.c_char_p,
        c.c_size_t,
    ]

    lib.rr_render_still_png.restype = c.c_int
    lib.rr_render_still_png.argtypes = [
        c.c_char_p,
        c.c_size_t,
        c.c_char_p,
        c.c_uint32,
        c.POINTER(c.POINTER(c.c_uint8)),
        c.POINTER(c.c_size_t),
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_uint32),
        c.c_char_p,
        c.c_size_t,
    ]

    lib.rr_render_still_png_file.restype = c.c_int
    lib.rr_render_still_png_file.argtypes = [
        c.c_char_p,
        c.c_size_t,
        c.c_char_p,
        c.c_uint32,
        c.c_char_p,
        c.POINTER(c.c_uint32),
        c.POINTER(c.c_uint32),
        c.c_char_p,
        c.c_size_t,
    ]

    lib.rr_encode_png_rgb24.restype = c.c_int
    lib.rr_encode_png_rgb24.argtypes = [
        c.POINTER(c.c_uint8),
        c.c_uint32,
        c.c_uint32,
        c.POINTER(c.POINTER(c.c_uint8)),
        c.POINTER(c.c_size_t),
        c.c_char_p,
        c.c_size_t,
    ]

    lib.rr_render_frames_pipe.restype = c.c_int
    lib.rr_render_frames_pipe.argtypes = [
        c.c_char_p,
        c.c_size_t,
        c.c_char_p,
        c.c_uint32,
        c.c_uint32,
        _FRAME_CB,
        _CANCEL_CB,
        c.c_void_p,
        c.c_char_p,
        c.c_size_t,
    ]


def _lib_version() -> str:
    lib = _load_lib()
    return lib.rr_version().decode("utf-8", "replace")


def version() -> str:
    """Return bridge/library version string."""
    return _lib_version()


_BINARY_DEFAULT = "/home/antigravity/remotion-rattle/build/remotion-rattle"
_mb_mod: Any = None
_mb_lock = threading.Lock()


def _resolve_binary(engine_bin: Optional[str] = None, o3: bool = False) -> str:
    """Resolve the native remotion-rattle binary path.

    Priority:
      1. Explicit `engine_bin` parameter (must exist if provided)
      2. `REMOTION_RATTLE_BIN` environment variable
      3. When `o3=True` (or `REMOTION_RATTLE_O3=1`), `build/remotion-rattle-o3`
         if present and executable, falling back cleanly to `build/remotion-rattle`
      4. Default `build/remotion-rattle`
    """
    if engine_bin:
        p = Path(engine_bin)
        if not p.exists():
            raise RemotionRattleError(f"engine binary not found: {engine_bin}")
        return str(p)
    env_bin = os.environ.get("REMOTION_RATTLE_BIN")
    if env_bin:
        return env_bin
    want_o3 = bool(o3) or (os.environ.get("REMOTION_RATTLE_O3", "").strip().lower() in ("1", "true", "yes"))
    if want_o3:
        o3_cand = _REPO_ROOT / "build" / "remotion-rattle-o3"
        if o3_cand.is_file() and os.access(o3_cand, os.X_OK):
            return str(o3_cand)
    return str(_REPO_ROOT / "build" / "remotion-rattle")


def _binary_path() -> str:
    return _resolve_binary()


def _load_motion_blur() -> Any:
    """Lazily import tools/motion_blur/motion_blur.py for AVX2 cinema motion blur."""
    global _mb_mod
    if _mb_mod is not None:
        return _mb_mod
    with _mb_lock:
        if _mb_mod is not None:
            return _mb_mod
        import importlib.util

        mb_path = _REPO_ROOT / "tools" / "motion_blur" / "motion_blur.py"
        if not mb_path.exists():
            raise RemotionRattleError(f"motion blur module missing: {mb_path}")
        spec = importlib.util.spec_from_file_location("_rr_motion_blur", str(mb_path))
        if spec is None or spec.loader is None:
            raise RemotionRattleError(f"could not load motion blur spec from {mb_path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _mb_mod = mod
        return mod


_gpu_mod: Any = None
_gpu_lock = threading.Lock()


def _load_gpu_runner() -> Any:
    """Lazily import tools/skia_gpu/gpu_rscene_runner.py for Vulkan WGSL rendering."""
    global _gpu_mod
    if _gpu_mod is not None:
        return _gpu_mod
    with _gpu_lock:
        if _gpu_mod is not None:
            return _gpu_mod
        import importlib.util

        gpu_path = _REPO_ROOT / "tools" / "skia_gpu" / "gpu_rscene_runner.py"
        if not gpu_path.exists():
            raise RemotionRattleError(f"GPU WGSL runner missing: {gpu_path}")
        spec = importlib.util.spec_from_file_location("_rr_gpu_rscene_runner", str(gpu_path))
        if spec is None or spec.loader is None:
            raise RemotionRattleError(f"could not load GPU runner spec from {gpu_path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _gpu_mod = mod
        return mod


def _resolve_backend(gpu: bool = False, backend: str = "cpu") -> str:
    """Resolve effective rendering backend ('cpu' or 'gpu') from gpu flag & backend choice."""
    b = str(backend or "cpu").strip().lower()
    if b not in ("cpu", "gpu", "auto"):
        raise RemotionRattleError(f"invalid backend {backend!r}; expected 'cpu', 'gpu', or 'auto'")
    if gpu or b == "gpu":
        runner = _load_gpu_runner()
        if not runner.is_gpu_available():
            raise RemotionRattleError("GPU backend requested, but Vulkan librr_wgpu.so is unavailable")
        return "gpu"
    if b == "auto":
        try:
            runner = _load_gpu_runner()
            if runner.is_gpu_available():
                return "gpu"
        except Exception:
            pass
        return "cpu"
    return "cpu"


def _scene_text_and_path(scene_or_path: Any) -> tuple[str, Optional[Path]]:
    if isinstance(scene_or_path, (bytes, bytearray)):
        return bytes(scene_or_path).decode("utf-8"), None
    if isinstance(scene_or_path, os.PathLike):
        p = Path(scene_or_path)
        return p.read_text(encoding="utf-8"), p.resolve()
    if isinstance(scene_or_path, str):
        if "\n" not in scene_or_path and "\r" not in scene_or_path and len(scene_or_path) < 4096:
            try:
                p = Path(scene_or_path)
                if p.is_file():
                    return p.read_text(encoding="utf-8"), p.resolve()
            except OSError:
                pass
        return scene_or_path, None
    raise TypeError("scene must be a string or path")


# ---------------------------------------------------------------------------
# .rscene parsing helpers
# ---------------------------------------------------------------------------

def parse_rscene_config(scene_text: str) -> dict:
    """Parse the last valid CONFIG line; defaults 640x360 @30, 120 frames."""
    w, h, fps, dur = 640, 360, 30, 120
    for raw_line in scene_text.splitlines():
        line = raw_line.lstrip(" \t")
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^CONFIG(?:\s|$)(.*)$", line)
        if not m:
            continue
        toks = m.group(1).split()[:4]
        try:
            vals = [int(t) for t in toks]
        except ValueError:
            continue
        if len(vals) < 4 or any(v < 1 for v in vals):
            continue
        if vals[0] > 2147483647 or vals[1] > 2147483647 or vals[2] > 1000000 or vals[3] > 4294967295:
            continue
        w, h, fps, dur = vals
    return {"width": w, "height": h, "fps": fps, "duration": dur}


def _is_dsl_detectable(scene: str) -> bool:
    s = scene.lstrip()
    if not s:
        return False
    if s[0] == "#":
        return True
    for kw in ("RSCENE", "RENDER", "CONFIG"):
        if s.startswith(kw):
            rest = s[len(kw):]
            if not rest or rest[0].isspace():
                return True
    for pat in (
        "BG ", "GLOW ", "RECT ", "CIRCLE ", "STAR ", "RING ", "BAR ", "BLUR ", "IMG ",
        "MESH_BG ", "SPRITE ", "VTEXT ", "CAPTION ", "NOISE ",
    ):
        if s.startswith(pat):
            return True
    return False


def _build_scene_input(scene: str, start: int, end: int) -> bytes:
    tail = f"\nRENDER raw {int(start)} {int(end)}\n"
    prefix = "" if _is_dsl_detectable(scene) else "RSCENE\n"
    return (prefix + scene + tail).encode("utf-8")


def _build_audio_input(scene: str) -> bytes:
    tail = "\nRENDER audio\n"
    prefix = "" if _is_dsl_detectable(scene) else "RSCENE\n"
    return (prefix + scene + tail).encode("utf-8")


def _compositions_from_json(data: Any, fallback_id: str) -> list[dict]:
    out: list[dict] = []

    def push(c: Any, idx: int) -> None:
        if not isinstance(c, dict):
            return
        out.append({
            "id": str(c.get("id") or (data.get("id") if isinstance(data, dict) and idx == 0 else None) or fallback_id or "main"),
            "width": int(c.get("width", c.get("w", 640)) or 640),
            "height": int(c.get("height", c.get("h", 360)) or 360),
            "fps": int(c.get("fps", 30) or 30),
            "durationInFrames": int(c.get("durationInFrames", c.get("duration", c.get("duration_frames", 120))) or 120),
        })

    if isinstance(data, dict) and isinstance(data.get("compositions"), list):
        for i, c in enumerate(data["compositions"]):
            push(c, i)
    elif isinstance(data, dict) and isinstance(data.get("composition"), list):
        for i, c in enumerate(data["composition"]):
            push(c, i)
    elif isinstance(data, dict):
        push(data, 0)
    if not out:
        out.append({"id": fallback_id or "main", "width": 640, "height": 360, "fps": 30, "durationInFrames": 120})
    return out


def get_compositions(scene_or_path: Any) -> list[dict]:
    """Return composition descriptors for a .rscene/.json/.tsx input or scene text."""
    text, path = _scene_text_and_path(scene_or_path)
    suffix = path.suffix.lower() if path is not None else ""

    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RemotionRattleError(f"invalid JSON input: {exc}") from exc
        stem = path.stem if path else "main"
        return _compositions_from_json(data, stem)

    if suffix in (".tsx", ".jsx", ".ts"):
        converter = _REPO_ROOT / "tools" / "tsx2rscene.py"
        if path is not None and converter.exists():
            try:
                res = subprocess.run(
                    [sys.executable, str(converter), str(path)],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except Exception as exc:
                raise RemotionRattleError(f"tsx conversion failed: {exc}") from exc
            if res.returncode == 0 and res.stdout.strip():
                text = res.stdout
            else:
                raise RemotionRattleError(
                    f"could not convert TSX input {path}: {res.stderr.strip()}"
                )
        else:
            raise RemotionRattleError(
                "TSX input requires tools/tsx2rscene.py or a prebuilt tools/tsx_compiler"
            )
    elif suffix and suffix not in (".rscene", ".txt", ""):
        raise RemotionRattleError(f"unsupported input extension: {suffix}")

    cfg = parse_rscene_config(text)
    comp_id = path.stem if path is not None else "main"
    return [{
        "id": comp_id,
        "width": cfg["width"],
        "height": cfg["height"],
        "fps": cfg["fps"],
        "durationInFrames": cfg["duration"],
    }]


def select_composition(scene_or_path: Any, composition_id: Optional[str] = None) -> dict:
    """Select a composition by id (or the first one when id is None)."""
    comps = get_compositions(scene_or_path)
    if composition_id is None:
        return comps[0]
    for c in comps:
        if c["id"] == str(composition_id):
            return c
    ids = ", ".join(c["id"] for c in comps)
    raise RemotionRattleError(f'composition id "{composition_id}" not found (available: {ids})')


# ---------------------------------------------------------------------------
# Still rendering via C bridge (ctypes)
# ---------------------------------------------------------------------------

def _render_subframes_subprocess(
    scene_text: str,
    start: int,
    end: int,
    expected_bytes: int,
    bin_args: list[str],
    cancel_signal: Optional[CancelSignal] = None,
    abort_event: Optional[threading.Event] = None,
    active_procs: Optional[set[subprocess.Popen]] = None,
    procs_lock: Optional[threading.Lock] = None,
) -> bytes:
    """Run one remotion-rattle worker for [start, end) and return raw RGB24 bytes."""
    if (cancel_signal is not None and cancel_signal.aborted) or (
        abort_event is not None and abort_event.is_set()
    ):
        raise RenderCancelledError("render aborted before worker start")

    proc = subprocess.Popen(
        bin_args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    if active_procs is not None and procs_lock is not None:
        with procs_lock:
            if (abort_event is not None and abort_event.is_set()) or (
                cancel_signal is not None and cancel_signal.aborted
            ):
                try:
                    proc.kill()
                except Exception:
                    pass
                proc.wait(timeout=5)
                raise RenderCancelledError("render aborted")
            active_procs.add(proc)

    err_chunks: list[bytes] = []

    def _drain_err() -> None:
        try:
            err_chunks.append(proc.stderr.read())
        except Exception:
            pass

    err_thread = threading.Thread(target=_drain_err, daemon=True)
    err_thread.start()

    try:
        payload = _build_scene_input(scene_text, start, end)
        try:
            mv = memoryview(payload)
            off = 0
            while off < len(mv):
                n = proc.stdin.write(mv[off:])
                if n is None or n <= 0:
                    break
                off += n
            proc.stdin.close()
        except BrokenPipeError:
            pass

        buf = bytearray()
        read_sz = max(65536, min(expected_bytes if expected_bytes > 0 else 1048576, 4 * 1024 * 1024))
        while True:
            if (cancel_signal is not None and cancel_signal.aborted) or (
                abort_event is not None and abort_event.is_set()
            ):
                try:
                    proc.kill()
                except Exception:
                    pass
                raise RenderCancelledError("render aborted by CancelSignal")
            chunk = proc.stdout.read(read_sz)
            if not chunk:
                break
            buf.extend(chunk)

        proc.stdout.close()
        rc = proc.wait()
        err_thread.join(timeout=5)
        err_txt = b"".join(err_chunks).decode("utf-8", "replace")
        if rc != 0:
            raise RemotionRattleError(
                f"renderer failed on frames [{start}, {end}) (exit {rc}): {err_txt.strip() or 'unknown error'}",
                code=rc,
                kind="engine",
            )
        if len(buf) != expected_bytes:
            raise RemotionRattleError(
                f"truncated worker render for [{start}, {end}): expected {expected_bytes} bytes, got {len(buf)}"
            )
        return bytes(buf)
    except BaseException:
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        err_thread.join(timeout=2)
        raise
    finally:
        if active_procs is not None and procs_lock is not None:
            with procs_lock:
                active_procs.discard(proc)


def _render_still_raw_motion_blur(
    text: str,
    path: Optional[Path],
    frame: int,
    asset_root: Optional[str],
    shutter_angle: float,
    motion_blur_samples: int,
    motion_blur_filter: str,
    engine_bin: Optional[str],
    o3: bool,
) -> tuple[bytes, int, int]:
    cfg = parse_rscene_config(text)
    width, height, duration = cfg["width"], cfg["height"], cfg["duration"]
    frame_bytes = width * height * 3
    mb = _load_motion_blur()
    ov_scene, scale_k = mb.oversample_rscene(
        text, shutter_angle=float(shutter_angle), samples=int(motion_blur_samples)
    )
    sub_s, sub_e = mb.subframe_window(int(frame), duration, scale_k, int(motion_blur_samples))
    n_sub = sub_e - sub_s
    eff_root = asset_root if asset_root is not None else (str(path.parent) if path is not None else None)
    binary = _resolve_binary(engine_bin=engine_bin, o3=o3)
    bin_args = [binary] + (["--asset-root", eff_root] if eff_root else [])
    packed = _render_subframes_subprocess(
        ov_scene, sub_s, sub_e, n_sub * frame_bytes, bin_args
    )
    rgb = mb.accumulate_packed(
        packed, n_sub, frame_bytes, filter_mode=motion_blur_filter
    )
    return rgb, width, height


def render_still(
    scene: Any,
    frame: int = 0,
    asset_root: Optional[str] = None,
    shutter_angle: float = 0.0,
    motion_blur_samples: int = 4,
    motion_blur_filter: str = "box",
    engine_bin: Optional[str] = None,
    o3: bool = False,
    gpu: bool = False,
    backend: str = "cpu",
    comp: Optional[str] = None,
    props: Optional[dict] = None,
) -> bytes:
    """Render a single frame as PNG bytes via the C bridge, Vulkan WGSL GPU, or AVX2 motion blur."""
    eff_backend = _resolve_backend(gpu=gpu, backend=backend)
    if eff_backend == "gpu":
        runner = _load_gpu_runner()
        try:
            rgba, _w, _h, _ms = runner.render_still_gpu(
                scene, frame=int(frame), asset_root=asset_root, comp=comp, props=props
            )
            return runner.encode_png_rgba(rgba)
        except Exception as exc:
            raise RemotionRattleError(f"GPU render_still failed: {exc}", kind="gpu") from exc
    if float(shutter_angle or 0.0) > 0.0 and int(motion_blur_samples or 1) > 1:
        rgb, w, h = render_still_raw(
            scene,
            frame=frame,
            asset_root=asset_root,
            shutter_angle=shutter_angle,
            motion_blur_samples=motion_blur_samples,
            motion_blur_filter=motion_blur_filter,
            engine_bin=engine_bin,
            o3=o3,
        )
        return encode_png(rgb, w, h)
    lib = _load_lib()
    text, _ = _scene_text_and_path(scene)
    scene_bytes = text.encode("utf-8")
    root_bytes = asset_root.encode("utf-8") if asset_root is not None else None
    out_png = ctypes.POINTER(ctypes.c_uint8)()
    out_len = ctypes.c_size_t(0)
    out_w = ctypes.c_uint32(0)
    out_h = ctypes.c_uint32(0)
    err = ctypes.create_string_buffer(8192)
    rc = lib.rr_render_still_png(
        scene_bytes,
        len(scene_bytes),
        root_bytes,
        int(frame),
        ctypes.byref(out_png),
        ctypes.byref(out_len),
        ctypes.byref(out_w),
        ctypes.byref(out_h),
        err,
        len(err),
    )
    if rc != 0:
        raise RemotionRattleError(err.value.decode("utf-8", "replace") or f"render_still failed ({rc})", code=rc)
    try:
        return ctypes.string_at(out_png, out_len.value)
    finally:
        lib.rr_free(ctypes.cast(out_png, ctypes.c_void_p))


def render_still_file(
    scene: Any,
    out_path: Any,
    frame: int = 0,
    asset_root: Optional[str] = None,
    shutter_angle: float = 0.0,
    motion_blur_samples: int = 4,
    motion_blur_filter: str = "box",
    engine_bin: Optional[str] = None,
    o3: bool = False,
    gpu: bool = False,
    backend: str = "cpu",
    comp: Optional[str] = None,
    props: Optional[dict] = None,
) -> Path:
    """Render a single frame to a PNG file via the C bridge, Vulkan WGSL GPU, or AVX2 motion blur."""
    eff_backend = _resolve_backend(gpu=gpu, backend=backend)
    if eff_backend == "gpu" or (float(shutter_angle or 0.0) > 0.0 and int(motion_blur_samples or 1) > 1):
        png = render_still(
            scene,
            frame=frame,
            asset_root=asset_root,
            shutter_angle=shutter_angle,
            motion_blur_samples=motion_blur_samples,
            motion_blur_filter=motion_blur_filter,
            engine_bin=engine_bin,
            o3=o3,
            gpu=gpu,
            backend=backend,
            comp=comp,
            props=props,
        )
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png)
        return out
    lib = _load_lib()
    text, _ = _scene_text_and_path(scene)
    scene_bytes = text.encode("utf-8")
    root_bytes = asset_root.encode("utf-8") if asset_root is not None else None
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out_bytes = str(out).encode("utf-8")
    out_w = ctypes.c_uint32(0)
    out_h = ctypes.c_uint32(0)
    err = ctypes.create_string_buffer(8192)
    rc = lib.rr_render_still_png_file(
        scene_bytes,
        len(scene_bytes),
        root_bytes,
        int(frame),
        out_bytes,
        ctypes.byref(out_w),
        ctypes.byref(out_h),
        err,
        len(err),
    )
    if rc != 0:
        raise RemotionRattleError(err.value.decode("utf-8", "replace") or f"render_still_file failed ({rc})", code=rc)
    return out


def render_still_raw(
    scene: Any,
    frame: int = 0,
    asset_root: Optional[str] = None,
    shutter_angle: float = 0.0,
    motion_blur_samples: int = 4,
    motion_blur_filter: str = "box",
    engine_bin: Optional[str] = None,
    o3: bool = False,
    gpu: bool = False,
    backend: str = "cpu",
    comp: Optional[str] = None,
    props: Optional[dict] = None,
) -> tuple[bytes, int, int]:
    """Render a single frame as raw RGB24 bytes plus (width, height)."""
    eff_backend = _resolve_backend(gpu=gpu, backend=backend)
    if eff_backend == "gpu":
        runner = _load_gpu_runner()
        try:
            rgba, w, h, _ms = runner.render_still_gpu(
                scene, frame=int(frame), asset_root=asset_root, comp=comp, props=props
            )
            return bytes(rgba[..., :3].tobytes()), int(w), int(h)
        except Exception as exc:
            raise RemotionRattleError(f"GPU render_still_raw failed: {exc}", kind="gpu") from exc
    text, path = _scene_text_and_path(scene)
    if float(shutter_angle or 0.0) > 0.0 and int(motion_blur_samples or 1) > 1:
        return _render_still_raw_motion_blur(
            text=text,
            path=path,
            frame=frame,
            asset_root=asset_root,
            shutter_angle=float(shutter_angle),
            motion_blur_samples=int(motion_blur_samples),
            motion_blur_filter=motion_blur_filter,
            engine_bin=engine_bin,
            o3=o3,
        )
    lib = _load_lib()
    scene_bytes = text.encode("utf-8")
    root_bytes = asset_root.encode("utf-8") if asset_root is not None else None
    out_ptr = ctypes.POINTER(ctypes.c_uint8)()
    out_len = ctypes.c_size_t(0)
    out_w = ctypes.c_uint32(0)
    out_h = ctypes.c_uint32(0)
    err = ctypes.create_string_buffer(8192)
    rc = lib.rr_render_still_alloc(
        scene_bytes,
        len(scene_bytes),
        root_bytes,
        int(frame),
        ctypes.byref(out_w),
        ctypes.byref(out_h),
        ctypes.byref(out_ptr),
        ctypes.byref(out_len),
        err,
        len(err),
    )
    if rc != 0:
        raise RemotionRattleError(err.value.decode("utf-8", "replace") or f"render_still_raw failed ({rc})", code=rc)
    try:
        return ctypes.string_at(out_ptr, out_len.value), out_w.value, out_h.value
    finally:
        lib.rr_free(ctypes.cast(out_ptr, ctypes.c_void_p))


def encode_png(rgb24: bytes, width: int, height: int) -> bytes:
    """Encode raw RGB24 bytes to PNG via the C bridge."""
    lib = _load_lib()
    if len(rgb24) < width * height * 3:
        raise RemotionRattleError("RGB buffer too small for given dimensions")
    buf = (ctypes.c_uint8 * len(rgb24)).from_buffer_copy(rgb24)
    out_png = ctypes.POINTER(ctypes.c_uint8)()
    out_len = ctypes.c_size_t(0)
    err = ctypes.create_string_buffer(4096)
    rc = lib.rr_encode_png_rgb24(
        buf,
        int(width),
        int(height),
        ctypes.byref(out_png),
        ctypes.byref(out_len),
        err,
        len(err),
    )
    if rc != 0:
        raise RemotionRattleError(err.value.decode("utf-8", "replace") or f"encode_png failed ({rc})", code=rc)
    try:
        return ctypes.string_at(out_png, out_len.value)
    finally:
        lib.rr_free(ctypes.cast(out_png, ctypes.c_void_p))


# ---------------------------------------------------------------------------
# Video rendering (streaming ELF -> ffmpeg, zero raw temp files)
# ---------------------------------------------------------------------------

_CODEC_MAP = {
    "h264": ("libx264", "yuv420p"),
    "h265": ("libx265", "yuv420p"),
    "hevc": ("libx265", "yuv420p"),
    "vp9": ("libvpx-vp9", "yuv420p"),
    "vp8": ("libvpx", "yuv420p"),
    "prores": ("prores_ks", "yuva444p10le"),
    "av1": ("libaom-av1", "yuv420p"),
}


def _available_encoders() -> set[str]:
    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception:
        return set()
    out = set()
    for line in (res.stdout + "\n" + res.stderr).splitlines():
        m = re.match(r"^\s*[VAS][A-Z.]{5}\s+(\S+)", line)
        if m:
            out.add(m.group(1))
    return out


_encoder_cache: Optional[set[str]] = None


def _pick_encoder(codec: str) -> tuple[str, str]:
    global _encoder_cache
    key = str(codec or "h264").lower()
    if key not in _CODEC_MAP:
        raise RemotionRattleError(f"unsupported codec: {codec}")
    encoder, pixfmt = _CODEC_MAP[key]
    if _encoder_cache is None:
        _encoder_cache = _available_encoders()
    if _encoder_cache and encoder not in _encoder_cache:
        if encoder == "libx265":
            print("[remotion-rattle] libx265 unavailable; falling back to libx264", file=sys.stderr)
            return _CODEC_MAP["h264"]
        raise RemotionRattleError(f"ffmpeg encoder not available: {encoder} (codec {codec})")
    return encoder, pixfmt


def _normalize_frame_range(frame_range: Any, duration: int) -> tuple[int, int]:
    if frame_range is None:
        return 0, duration
    if isinstance(frame_range, str):
        m = re.match(r"^(\d+)-(\d+)$", frame_range.strip())
        if not m:
            raise RemotionRattleError(f"invalid frame_range string: {frame_range}")
        start, end = int(m.group(1)), int(m.group(2))
    elif isinstance(frame_range, dict):
        start, end = int(frame_range["start"]), int(frame_range["end"])
    else:
        vals = list(frame_range)
        if len(vals) != 2:
            raise RemotionRattleError("frame_range must be [start, end]")
        start, end = int(vals[0]), int(vals[1])
    if start < 0 or end <= start:
        raise RemotionRattleError(f"invalid frame range [{start}, {end}]")
    if end > duration:
        raise RemotionRattleError(f"frame range end {end} exceeds duration {duration}")
    return start, end


def _has_audio_directives(scene: str) -> bool:
    return re.search(r"^[ \t]*(AUDIO|AUDIO_FILE|SCORE)(?:\s|$)", scene, re.MULTILINE) is not None


def _write_all(stream: Any, data: bytes | bytearray | memoryview) -> None:
    """Write every byte in `data` to an unbuffered binary stream."""
    mv = memoryview(data)
    off = 0
    total = len(mv)
    while off < total:
        n = stream.write(mv[off:])
        if n is None or n <= 0:
            raise BrokenPipeError("short/zero write to pipe")
        off += n


def _choose_chunk_frames(total_frames: int, concurrency: int, frame_bytes: int, requested: Optional[int]) -> int:
    if requested is not None and int(requested) > 0:
        return max(1, min(total_frames, int(requested)))
    # Target 8-12 frames per chunk for fine load balancing across variable-cost scenes,
    # while capping per-chunk RAM to <= 48 MiB even at 4K resolutions.
    target = max(2, min(12, total_frames // max(1, concurrency * 2)))
    ram_cap = max(1, (48 * 1024 * 1024) // max(1, frame_bytes))
    return max(1, min(target, ram_cap, total_frames))


def _stream_ordered_workers(
    work_items: list[Any],
    worker_fn: Callable[[Any, threading.Event, set[subprocess.Popen], threading.Lock], bytes],
    num_workers: int,
    max_in_flight: int,
    ff: subprocess.Popen,
    frame_bytes: int,
    cancel_signal: Optional[CancelSignal],
    on_bytes_written: Callable[[int], None],
) -> int:
    """Execute `work_items` across `num_workers` threads with bounded RAM and strict order.

    Deadlock freedom: workers acquire a `window_sem` permit BEFORE claiming the next
    sequential index. Since `max_in_flight >= num_workers` and the oldest unwritten
    item is always already claimed (holding its own permit) or claimable when the
    buffer drains, head-of-line deadlock is impossible.
    """
    n_items = len(work_items)
    eff_workers = max(1, min(num_workers, n_items))
    eff_window = max(eff_workers, max_in_flight)

    window_sem = threading.Semaphore(eff_window)
    state_lock = threading.Lock()
    ready_cond = threading.Condition(state_lock)
    completed: dict[int, bytes] = {}
    active_procs: set[subprocess.Popen] = set()
    procs_lock = threading.Lock()
    abort_event = threading.Event()
    first_error: list[BaseException] = []
    next_assign = [0]

    def _kill_all_workers() -> None:
        abort_event.set()
        with procs_lock:
            procs = list(active_procs)
        for p in procs:
            try:
                if p.poll() is None:
                    p.kill()
            except Exception:
                pass
        for _ in range(eff_workers + eff_window):
            try:
                window_sem.release()
            except Exception:
                pass
        with ready_cond:
            ready_cond.notify_all()

    def _worker_loop() -> None:
        while True:
            window_sem.acquire()
            if abort_event.is_set() or (cancel_signal is not None and cancel_signal.aborted):
                return
            with state_lock:
                idx = next_assign[0]
                if idx >= n_items:
                    return
                next_assign[0] = idx + 1
            try:
                data = worker_fn(work_items[idx], abort_event, active_procs, procs_lock)
            except BaseException as exc:
                if not abort_event.is_set():
                    with ready_cond:
                        if not first_error:
                            first_error.append(exc)
                    _kill_all_workers()
                return
            with ready_cond:
                if abort_event.is_set():
                    return
                completed[idx] = data
                ready_cond.notify_all()

    threads = [
        threading.Thread(target=_worker_loop, name=f"rr-worker-{i}", daemon=True)
        for i in range(eff_workers)
    ]
    for t in threads:
        t.start()

    rendered_bytes = 0
    assert ff.stdin is not None
    try:
        for write_idx in range(n_items):
            while True:
                if cancel_signal is not None and cancel_signal.aborted:
                    _kill_all_workers()
                    raise RenderCancelledError("render_media aborted by CancelSignal")
                with ready_cond:
                    if first_error:
                        raise first_error[0]
                    if write_idx in completed:
                        chunk_bytes = completed.pop(write_idx)
                        break
                    ready_cond.wait(timeout=0.05)

            # Release semaphore immediately once removed from reorder buffer
            window_sem.release()

            # Stream into ffmpeg frame-by-frame so progress & cancellation stay granular
            mv = memoryview(chunk_bytes)
            off = 0
            clen = len(mv)
            step = max(frame_bytes, 65536)
            while off < clen:
                if cancel_signal is not None and cancel_signal.aborted:
                    _kill_all_workers()
                    raise RenderCancelledError("render_media aborted by CancelSignal")
                end_off = min(clen, off + step)
                try:
                    _write_all(ff.stdin, mv[off:end_off])
                except BrokenPipeError:
                    _kill_all_workers()
                    break
                wrote = end_off - off
                rendered_bytes += wrote
                off = end_off
                on_bytes_written(rendered_bytes)

        for t in threads:
            t.join(timeout=10)
        if first_error:
            raise first_error[0]
        if cancel_signal is not None and cancel_signal.aborted:
            raise RenderCancelledError("render_media aborted by CancelSignal")
        return rendered_bytes
    except BaseException:
        _kill_all_workers()
        for t in threads:
            t.join(timeout=5)
        raise


def render_media(
    scene_or_path: Any,
    out_path: Any,
    codec: str = "h264",
    frame_range: Any = None,
    muted: bool = False,
    on_progress: Optional[Callable[[dict], None]] = None,
    asset_root: Optional[str] = None,
    crf: Optional[int] = None,
    pixel_format: Optional[str] = None,
    scale: Optional[float] = None,
    cancel_signal: Optional[CancelSignal] = None,
    concurrency: int = 1,
    engine_bin: Optional[str] = None,
    o3: bool = False,
    shutter_angle: float = 0.0,
    motion_blur_samples: int = 4,
    motion_blur_filter: str = "box",
    chunk_frames: Optional[int] = None,
    gpu: bool = False,
    backend: str = "cpu",
    comp: Optional[str] = None,
    props: Optional[dict] = None,
    **_extra: Any,
) -> dict:
    """Render a scene to video, streaming raw RGB24/RGBA straight into ffmpeg.

    When `gpu=True` or `backend='gpu'` (or `backend='auto'` when Vulkan
    `librr_wgpu.so` is available), renders `.rscene` or Zero-Chromium `.tsx`
    compositions via the WGSL GPU compositor (`ui_compositor.wgsl`) and pipes
    frames directly to `ffmpeg` `pipe:0` with zero raw temp files on disk.

    When `concurrency > 1` (and `total_frames >= concurrency * 2`), spawns
    parallel `remotion-rattle` worker subprocesses over bounded-memory
    ordered chunk windows, streaming bit-exact ordered raw RGB24 frames
    directly into `ffmpeg`'s `pipe:0` with zero `.rgb24` files on disk.

    When `shutter_angle > 0` and `motion_blur_samples > 1`, performs true
    sub-frame temporal oversampling of the `.rscene` and accumulates the
    sub-frames in gamma-correct linear-light RGB inside `librr_motion_blur.so`
    (AVX2+FMA) before piping directly to `ffmpeg`.

    `on_progress` receives dicts `{renderedFrames, encodedFrames, progress}`.
    `cancel_signal` is polled between frames/chunks; cancellation raises
    RenderCancelledError.
    """
    eff_backend = _resolve_backend(gpu=gpu, backend=backend)
    if eff_backend == "gpu":
        if cancel_signal is not None and cancel_signal.aborted:
            raise RenderCancelledError()
        # Normalize string/dict/tuple frame_range to (start, end) or None
        norm_range: Optional[tuple[int, int]] = None
        if frame_range is not None:
            if isinstance(frame_range, str):
                m = re.match(r"^(\d+)-(\d+)$", frame_range.strip())
                if not m:
                    raise RemotionRattleError(f"invalid frame_range string: {frame_range}")
                norm_range = (int(m.group(1)), int(m.group(2)))
            elif isinstance(frame_range, dict):
                norm_range = (int(frame_range["start"]), int(frame_range["end"]))
            else:
                vals = list(frame_range)
                if len(vals) != 2:
                    raise RemotionRattleError("frame_range must be [start, end]")
                norm_range = (int(vals[0]), int(vals[1]))
        runner = _load_gpu_runner()
        try:
            res = runner.render_media_gpu(
                scene_or_path,
                out_path,
                codec=codec,
                frame_range=norm_range,
                muted=muted,
                on_progress=on_progress,
                asset_root=asset_root,
                crf=crf,
                pixel_format=pixel_format,
                scale=scale,
                cancel_signal=cancel_signal,
                comp=comp,
                props=props,
            )
            res.setdefault("concurrency", 1)
            res.setdefault("shutterAngle", 0.0)
            res.setdefault("motionBlurSamples", 1)
            return res
        except InterruptedError as exc:
            raise RenderCancelledError(str(exc)) from exc
        except RemotionRattleError:
            raise
        except Exception as exc:
            raise RemotionRattleError(f"GPU render_media failed: {exc}", kind="gpu") from exc

    scene, path = _scene_text_and_path(scene_or_path)
    if path is None and isinstance(scene_or_path, (str, os.PathLike)):
        p = Path(str(scene_or_path))
        if p.suffix.lower() == ".json":
            raise RemotionRattleError("render_media does not support raw props JSON; pass a .rscene input")

    cfg = parse_rscene_config(scene)
    width, height, fps, duration = cfg["width"], cfg["height"], cfg["fps"], cfg["duration"]
    start, end = _normalize_frame_range(frame_range, duration)
    total_frames = end - start
    if total_frames <= 0:
        raise RemotionRattleError("frame range produces zero frames")

    out = Path(out_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if asset_root is None and path is not None:
        asset_root = str(path.parent)

    encoder, default_pixfmt = _pick_encoder(codec)
    is_prores = encoder == "prores_ks"
    frame_bytes = width * height * 3
    total_bytes = frame_bytes * total_frames
    binary = _resolve_binary(engine_bin=engine_bin, o3=o3)

    eff_conc = max(1, int(concurrency or 1))
    eff_shutter = float(shutter_angle or 0.0)
    eff_samples = int(motion_blur_samples or 1)
    if eff_shutter < 0.0 or eff_shutter > 360.0:
        raise RemotionRattleError(f"shutter_angle must be in [0, 360], got {eff_shutter}")
    use_motion_blur = eff_shutter > 0.0 and eff_samples > 1
    use_parallel = eff_conc > 1 and (use_motion_blur or total_frames >= eff_conc * 2)

    if cancel_signal is not None and cancel_signal.aborted:
        raise RenderCancelledError()

    audio_file: Optional[str] = None
    try:
        ff_args = [
            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0",
        ]
        bin_args = [binary] + (["--asset-root", asset_root] if asset_root else [])
        if not muted and _has_audio_directives(scene):
            ares = subprocess.run(
                bin_args,
                input=_build_audio_input(scene),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=300,
            )
            if ares.returncode != 0:
                detail = ares.stderr.decode("utf-8", "replace").strip()
                raise RemotionRattleError(
                    f"audio render failed (exit {ares.returncode}): {detail or 'unknown error'}",
                    code=ares.returncode, kind="engine",
                )
            wav = ares.stdout
            if len(wav) < 44 or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
                raise RemotionRattleError("audio renderer returned an invalid WAV header", kind="engine")
            # The engine writes a RIFF size excluding the first eight bytes,
            # with 0xffffffff for streams larger than the 32-bit size field.
            riff_size = int.from_bytes(wav[4:8], "little")
            if riff_size != 0xFFFFFFFF and len(wav) < riff_size + 8:
                raise RemotionRattleError(
                    f"truncated audio: expected {riff_size + 8} bytes, got {len(wav)}", kind="engine",
                )
            fd, audio_file = tempfile.mkstemp(prefix="remotion-rattle-audio-", suffix=".wav")
            with os.fdopen(fd, "wb") as af:
                af.write(wav)
            if start > 0:
                ff_args += ["-ss", str(start / fps)]
            ff_args += ["-i", audio_file]
        if is_prores:
            ff_args += ["-c:v", "prores_ks", "-profile:v", "422", "-pix_fmt", pixel_format or "yuva444p10le"]
        else:
            ff_args += ["-c:v", encoder]
            if crf is not None:
                ff_args += ["-crf", str(int(crf))]
                if encoder in ("libvpx-vp9", "libvpx"):
                    ff_args += ["-b:v", "0"]
            ff_args += ["-pix_fmt", pixel_format or default_pixfmt]
        if scale is not None and float(scale) != 1.0:
            sw = max(1, round(width * float(scale)))
            sh = max(1, round(height * float(scale)))
            ff_args += ["-vf", f"scale={sw}:{sh}"]
        ff_args += ["-r", str(fps), "-frames:v", str(total_frames)]
        if audio_file:
            ff_args += ["-c:a", "aac", "-b:a", "192k"]
        else:
            ff_args += ["-an"]
        ff_args.append(str(out))

        ff = subprocess.Popen(
            ff_args,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        assert ff.stdin is not None and ff.stderr is not None
        ff_err_chunks: list[bytes] = []

        def _drain_ff_stderr() -> None:
            try:
                ff_err_chunks.append(ff.stderr.read())
            except Exception:
                pass

        ff_err_thread = threading.Thread(target=_drain_ff_stderr, daemon=True)
        ff_err_thread.start()

        rendered_bytes = 0
        last_reported = -1
        progress_calls = 0

        def report(force: bool = False) -> None:
            nonlocal last_reported, progress_calls
            if on_progress is None:
                return
            rf = total_frames if force else min(total_frames, rendered_bytes // frame_bytes)
            if not force and rf == last_reported:
                return
            last_reported = rf
            progress_calls += 1
            try:
                on_progress({
                    "renderedFrames": rf,
                    "encodedFrames": rf,
                    "totalFrames": total_frames,
                    "progress": 1.0 if force else (rendered_bytes / total_bytes if total_bytes else 0.0),
                })
            except Exception:
                pass

        def _on_bytes(new_total: int) -> None:
            nonlocal rendered_bytes
            rendered_bytes = new_total
            report(force=False)

        report(force=False)

        try:
            if use_motion_blur:
                mb = _load_motion_blur()
                ov_scene, scale_k = mb.oversample_rscene(
                    scene, shutter_angle=eff_shutter, samples=eff_samples
                )
                weights = mb.compute_shutter_weights(eff_samples, motion_blur_filter)

                if scale_k == eff_samples:
                    # Full 360° shutter: contiguous sub-frames, batch multiple output frames per worker
                    csize = max(1, min(4, total_frames // max(1, eff_conc * 2)))
                    work_items = [
                        (f0, min(end, f0 + csize))
                        for f0 in range(start, end, csize)
                    ]

                    def _mb_batch_worker(
                        item: tuple[int, int],
                        abort_ev: threading.Event,
                        act_procs: set[subprocess.Popen],
                        plock: threading.Lock,
                    ) -> bytes:
                        f0, f1 = item
                        sub_s = f0 * eff_samples
                        sub_e = f1 * eff_samples
                        packed = _render_subframes_subprocess(
                            ov_scene,
                            sub_s,
                            sub_e,
                            (sub_e - sub_s) * frame_bytes,
                            bin_args,
                            cancel_signal=cancel_signal,
                            abort_event=abort_ev,
                            active_procs=act_procs,
                            procs_lock=plock,
                        )
                        out_buf = bytearray((f1 - f0) * frame_bytes)
                        stride = eff_samples * frame_bytes
                        mv = memoryview(packed)
                        for idx_f in range(f1 - f0):
                            acc = mb.accumulate_packed(
                                mv[idx_f * stride:(idx_f + 1) * stride],
                                eff_samples,
                                frame_bytes,
                                weights=weights,
                            )
                            out_buf[idx_f * frame_bytes:(idx_f + 1) * frame_bytes] = acc
                        return bytes(out_buf)

                    rendered_bytes = _stream_ordered_workers(
                        work_items=work_items,
                        worker_fn=_mb_batch_worker,
                        num_workers=eff_conc,
                        max_in_flight=eff_conc + 2,
                        ff=ff,
                        frame_bytes=frame_bytes,
                        cancel_signal=cancel_signal,
                        on_bytes_written=_on_bytes,
                    )
                else:
                    # Partial shutter angle (e.g. 180° -> K=8, S=4): render ONLY the exact S active sub-frames per output frame
                    work_items_f = list(range(start, end))

                    def _mb_frame_worker(
                        frame_idx: int,
                        abort_ev: threading.Event,
                        act_procs: set[subprocess.Popen],
                        plock: threading.Lock,
                    ) -> bytes:
                        sub_s, sub_e = mb.subframe_window(frame_idx, duration, scale_k, eff_samples)
                        n_sub = sub_e - sub_s
                        packed = _render_subframes_subprocess(
                            ov_scene,
                            sub_s,
                            sub_e,
                            n_sub * frame_bytes,
                            bin_args,
                            cancel_signal=cancel_signal,
                            abort_event=abort_ev,
                            active_procs=act_procs,
                            procs_lock=plock,
                        )
                        return mb.accumulate_packed(
                            packed, n_sub, frame_bytes, weights=weights
                        )

                    rendered_bytes = _stream_ordered_workers(
                        work_items=work_items_f,
                        worker_fn=_mb_frame_worker,
                        num_workers=eff_conc,
                        max_in_flight=eff_conc + 2,
                        ff=ff,
                        frame_bytes=frame_bytes,
                        cancel_signal=cancel_signal,
                        on_bytes_written=_on_bytes,
                    )
            elif use_parallel:
                csize = _choose_chunk_frames(total_frames, eff_conc, frame_bytes, chunk_frames)
                chunks = [
                    (c0, min(end, c0 + csize))
                    for c0 in range(start, end, csize)
                ]

                def _chunk_worker(
                    item: tuple[int, int],
                    abort_ev: threading.Event,
                    act_procs: set[subprocess.Popen],
                    plock: threading.Lock,
                ) -> bytes:
                    cs, ce = item
                    return _render_subframes_subprocess(
                        scene,
                        cs,
                        ce,
                        (ce - cs) * frame_bytes,
                        bin_args,
                        cancel_signal=cancel_signal,
                        abort_event=abort_ev,
                        active_procs=act_procs,
                        procs_lock=plock,
                    )

                rendered_bytes = _stream_ordered_workers(
                    work_items=chunks,
                    worker_fn=_chunk_worker,
                    num_workers=eff_conc,
                    max_in_flight=eff_conc + 2,
                    ff=ff,
                    frame_bytes=frame_bytes,
                    cancel_signal=cancel_signal,
                    on_bytes_written=_on_bytes,
                )
            else:
                engine = subprocess.Popen(
                    bin_args,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
                assert engine.stdin is not None and engine.stdout is not None and engine.stderr is not None
                engine_err_chunks: list[bytes] = []

                def _drain_engine_stderr() -> None:
                    try:
                        engine_err_chunks.append(engine.stderr.read())
                    except Exception:
                        pass

                engine_err_thread = threading.Thread(target=_drain_engine_stderr, daemon=True)
                engine_err_thread.start()
                try:
                    try:
                        _write_all(engine.stdin, _build_scene_input(scene, start, end))
                        engine.stdin.close()
                    except BrokenPipeError:
                        pass

                    chunk_size = max(65536, min(frame_bytes, 4 * 1024 * 1024))
                    cancelled = False
                    while True:
                        if cancel_signal is not None and cancel_signal.aborted:
                            cancelled = True
                            break
                        chunk = engine.stdout.read(chunk_size)
                        if not chunk:
                            break
                        rendered_bytes += len(chunk)
                        try:
                            _write_all(ff.stdin, chunk)
                        except BrokenPipeError:
                            break
                        report(force=False)
                    if cancelled or (cancel_signal is not None and cancel_signal.aborted):
                        raise RenderCancelledError("render_media aborted by CancelSignal")
                    engine.stdout.close()
                    engine_rc = engine.wait()
                    engine_err_thread.join(timeout=5)
                    engine_err = b"".join(engine_err_chunks).decode("utf-8", "replace")
                    if engine_rc != 0:
                        raise RemotionRattleError(
                            f"renderer failed (exit {engine_rc}): {engine_err.strip() or 'unknown error'}",
                            code=engine_rc,
                            kind="engine",
                        )
                except BaseException:
                    try:
                        if engine.poll() is None:
                            engine.kill()
                    except Exception:
                        pass
                    try:
                        engine.wait(timeout=5)
                    except Exception:
                        pass
                    engine_err_thread.join(timeout=2)
                    raise

            if rendered_bytes != total_bytes:
                raise RemotionRattleError(
                    f"truncated render: expected {total_bytes} bytes, got {rendered_bytes}"
                )
            try:
                ff.stdin.close()
            except BrokenPipeError:
                pass
            ff_rc = ff.wait()
            ff_err_thread.join(timeout=5)
            ff_err = b"".join(ff_err_chunks).decode("utf-8", "replace")
            if ff_rc != 0:
                raise RemotionRattleError(f"ffmpeg failed (exit {ff_rc}): {ff_err.strip()}", code=ff_rc, kind="ffmpeg")
        except BaseException:
            try:
                if ff.poll() is None:
                    ff.kill()
            except Exception:
                pass
            try:
                ff.wait(timeout=5)
            except Exception:
                pass
            ff_err_thread.join(timeout=2)
            if isinstance(sys.exc_info()[1], RenderCancelledError):
                try:
                    out.unlink()
                except OSError:
                    pass
            raise
        report(force=True)
    finally:
        if audio_file:
            try:
                os.unlink(audio_file)
            except OSError:
                pass

    size = out.stat().st_size if out.exists() else 0
    return {
        "output": str(out),
        "outputPath": str(out),
        "sizeInBytes": size,
        "frames": total_frames,
        "renderedFrames": total_frames,
        "width": width,
        "height": height,
        "fps": fps,
        "codec": str(codec).lower(),
        "concurrency": eff_conc if (use_parallel or use_motion_blur) else 1,
        "shutterAngle": eff_shutter if use_motion_blur else 0.0,
        "motionBlurSamples": eff_samples if use_motion_blur else 1,
        "engineBinary": binary,
    }
