#!/usr/bin/env python3
"""Live single-frame preview rendering, proxy scaling, LRU cache and PNG/WAV helpers.

Uses the native `build/remotion-rattle` ELF via its stdin `RENDER raw s e`
protocol. Optional Pillow acceleration is used when installed (already present
on the devbox) with pure-stdlib / ffmpeg fallbacks so rendering never depends
on it.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from v5_timeline import parse_scene_config

try:  # optional acceleration only
    from PIL import Image as _PILImage  # type: ignore

    HAS_PIL = True
except Exception:  # pragma: no cover - fallback path
    _PILImage = None
    HAS_PIL = False

PREVIEW_MAX_DIM = 640
# Adaptive internal proxy pixel budgets. Native Rattle renders full-frame
# layers (FADE/GLOW/NOISE...) at a fixed per-pixel cost, so heavier scenes get
# a smaller native proxy frame which is bilinearly upscaled to preview dims.
SIMPLE_MAX_PIXELS = 9216    # 128x72 proxy for a 640x360 preview
GLOW_MAX_PIXELS = 8100      # 120x68 proxy (GLOW / BLUR present)
HEAVY_MAX_PIXELS = 6400     # 106x60 proxy (FADE / NOISE / LUT / MESH3D...)
PREVIEW_MAX_PIXELS = SIMPLE_MAX_PIXELS
DEFAULT_TIMEOUT_SEC = 60

_HEAVY_PREVIEW_DIRECTIVES = frozenset(
    {"FADE", "NOISE", "LEAK", "LUT", "MESH3D", "MESH_BG", "GRAIN", "RAIN", "SPARKLE", "ORB"}
)
_MEDIUM_PREVIEW_DIRECTIVES = frozenset({"GLOW", "BLUR", "WAVEFORM", "HEX_RADAR"})


def choose_preview_budget(scene_text: str) -> int:
    dirs: set[str] = set()
    for raw in scene_text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        dirs.add(s.split(None, 1)[0])
    if dirs & _HEAVY_PREVIEW_DIRECTIVES:
        return HEAVY_MAX_PIXELS
    if dirs & _MEDIUM_PREVIEW_DIRECTIVES:
        return GLOW_MAX_PIXELS
    return SIMPLE_MAX_PIXELS

_QUOTED_RE = re.compile(r'"([^"]*)"')
_INT_RE = re.compile(r"[+-]?\d+")

# Spatial params to scale per safe directive: (index, axis, round_nonzero_min)
# axis: x -> scale x, y -> scale y, r -> min(sx, sy)
SCALE_MAP: dict[str, list[tuple[int, str]]] = {
    "GLOW": [(2, "x"), (3, "y"), (4, "r")],
    "RECT": [(2, "x"), (3, "y"), (4, "x"), (5, "y"), (6, "x"), (7, "y"), (8, "r")],
    "CIRCLE": [(2, "x"), (3, "y"), (4, "x"), (5, "y"), (6, "r"), (7, "r")],
    "STAR": [(2, "x"), (3, "y"), (4, "r"), (5, "r")],
    "RING": [(2, "x"), (3, "y"), (4, "r"), (5, "r")],
    "BAR": [(2, "x"), (3, "y"), (4, "x"), (5, "y")],
    "BLUR": [(2, "x"), (3, "y"), (4, "x"), (5, "y"), (6, "r")],
    "IMG": [(2, "x"), (3, "y"), (4, "x"), (5, "y"), (6, "x"), (7, "y")],
    "IMG_MASK": [(2, "x"), (3, "y"), (4, "x"), (5, "y"), (6, "x"), (7, "y")],
    "TEXT": [(2, "x"), (3, "y"), (4, "y"), (5, "r")],
    "VTEXT": [(2, "x"), (3, "y"), (4, "y"), (5, "r")],
    "WAVEFORM": [(2, "x"), (3, "y"), (4, "x"), (5, "y")],
    "HEX_RADAR": [(2, "x"), (3, "y"), (4, "r")],
}
SAFE_KINDS: frozenset[str] = frozenset(SCALE_MAP) | frozenset(
    {
        "RSCENE",
        "CONFIG",
        "RENDER",
        "BG",
        "FADE",
        "GRAIN",
        "MESH_BG",
        "LUT",
        "CAPTION",
        "AUDIO",
        "AUDIO_FILE",
        "SCORE",
    }
)


class RenderError(Exception):
    def __init__(self, message: str, code: str = "ERR_RENDER", line: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.line = line


def parse_engine_error(stderr_text: str) -> dict[str, Any] | None:
    if not stderr_text:
        return None
    for line in stderr_text.splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("code"), str) and obj["code"]:
            return obj
    return None


def default_preview_dims(width: int, height: int) -> tuple[int, int]:
    width = max(1, int(width))
    height = max(1, int(height))
    scale = min(1.0, float(PREVIEW_MAX_DIM) / float(max(width, height)))
    w = max(2, int(round(width * scale)))
    h = max(2, int(round(height * scale)))
    w -= w % 2
    h -= h % 2
    return max(2, w), max(2, h)


def compute_proxy_dims(out_w: int, out_h: int, max_pixels: int | None = None) -> tuple[int, int]:
    pixels = max(1, out_w * out_h)
    budget = PREVIEW_MAX_PIXELS if max_pixels is None else max(1, int(max_pixels))
    if pixels <= budget:
        return out_w, out_h
    k = (float(budget) / float(pixels)) ** 0.5
    pw = max(2, int(round(out_w * k)))
    ph = max(2, int(round(out_h * k)))
    pw -= pw % 2
    ph -= ph % 2
    return max(2, pw), max(2, ph)


def transform_scene_to_dims(scene_text: str, src_w: int, src_h: int, dst_w: int, dst_h: int) -> str | None:
    """Scale scene geometry from (src_w, src_h) to (dst_w, dst_h).

    Returns None when the scene contains a directive whose geometry cannot be
    safely rescaled (caller then falls back to native-resolution rendering).
    """
    if src_w == dst_w and src_h == dst_h:
        # still normalize CONFIG / strip RENDER for our raw header
        pass
    sx = float(dst_w) / float(max(1, src_w))
    sy = float(dst_h) / float(max(1, src_h))
    sr = min(sx, sy)
    out_lines: list[str] = []
    for raw in scene_text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            out_lines.append(raw)
            continue
        qmatch = _QUOTED_RE.search(stripped)
        quoted = qmatch.group(1) if qmatch else None
        head = stripped[: qmatch.start()] if qmatch else stripped
        parts = head.split()
        if not parts:
            out_lines.append(raw)
            continue
        cmd = parts[0]
        if cmd == "RENDER":
            # Strip scene-level RENDER so our prepended `RENDER raw f f+1` wins.
            continue
        if cmd not in SAFE_KINDS:
            return None
        rest = head[len(cmd):]
        ints = [int(x) for x in _INT_RE.findall(rest)]
        if cmd == "CONFIG":
            if len(ints) < 4:
                return None
            ints[0] = max(1, int(dst_w))
            ints[1] = max(1, int(dst_h))
        elif cmd in SCALE_MAP:
            for idx, axis in SCALE_MAP[cmd]:
                if idx >= len(ints):
                    continue
                orig = ints[idx]
                factor = sx if axis == "x" else (sy if axis == "y" else sr)
                scaled = int(round(orig * factor))
                if orig != 0 and scaled == 0:
                    scaled = 1 if orig > 0 else -1
                ints[idx] = scaled
        line = cmd
        if ints:
            line += " " + " ".join(str(v) for v in ints)
        if quoted is not None:
            line += ' "' + quoted + '"'
        out_lines.append(line)
    return "\n".join(out_lines) + "\n"


def _run_elf_raw(
    binary_path: Path,
    asset_root: Path | None,
    scene_text: str,
    frame_idx: int,
    width: int,
    height: int,
    *,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    cwd: Path | None = None,
) -> bytes:
    payload = f"RENDER raw {int(frame_idx)} {int(frame_idx) + 1}\n".encode("utf-8") + scene_text.encode("utf-8")
    expected = int(width) * int(height) * 3
    cmd: list[str] = [str(binary_path)]
    if asset_root is not None:
        cmd.extend(["--asset-root", str(asset_root)])
    run_cwd = str(cwd or (asset_root if asset_root is not None else Path.cwd()))
    try:
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            timeout=timeout,
            check=False,
            cwd=run_cwd,
        )
    except subprocess.TimeoutExpired:
        raise RenderError(f"native render timed out after {timeout}s", "ERR_RENDER_TIMEOUT")
    if proc.returncode != 0:
        err = parse_engine_error(proc.stderr.decode("utf-8", "replace"))
        if err:
            raise RenderError(str(err.get("message") or err.get("code") or "render failed"), str(err.get("code") or "ERR_RENDER"), err.get("line"))
        raise RenderError(
            f"native render failed (rc={proc.returncode}): {proc.stderr.decode('utf-8', 'replace')[-400:]}",
            "ERR_RENDER_FAILED",
        )
    if len(proc.stdout) != expected:
        raise RenderError(
            f"native render returned {len(proc.stdout)} bytes, expected {expected} ({width}x{height} RGB24)",
            "ERR_RENDER_SIZE",
        )
    return proc.stdout


def compile_scene_for_output(scene_text: str, out_w: int, out_h: int) -> str:
    """Return scene transformed to output dims when possible (else original)."""
    nw, nh, _, _ = parse_scene_config(scene_text)
    if nw == out_w and nh == out_h:
        return scene_text
    transformed = transform_scene_to_dims(scene_text, nw, nh, out_w, out_h)
    if transformed is not None:
        return transformed
    return scene_text


def resize_rgb(data: bytes, src_w: int, src_h: int, dst_w: int, dst_h: int, *, bilinear: bool = True) -> bytes:
    if src_w == dst_w and src_h == dst_h:
        return data
    if HAS_PIL:
        im = _PILImage.frombytes("RGB", (src_w, src_h), data)
        resample = _PILImage.BILINEAR if bilinear else _PILImage.NEAREST
        return im.resize((dst_w, dst_h), resample).tobytes()
    # Pure python nearest-neighbour fallback
    out = bytearray(dst_w * dst_h * 3)
    for y in range(dst_h):
        syi = min(src_h - 1, (y * src_h) // dst_h)
        row = data[syi * src_w * 3:(syi + 1) * src_w * 3]
        base = y * dst_w * 3
        for x in range(dst_w):
            sxi = min(src_w - 1, (x * src_w) // dst_w)
            sp = sxi * 3
            dp = base + x * 3
            out[dp] = row[sp]
            out[dp + 1] = row[sp + 1]
            out[dp + 2] = row[sp + 2]
    return bytes(out)


def encode_png(raw: bytes, width: int, height: int, *, compress_level: int = 1) -> bytes:
    if HAS_PIL:
        import io

        im = _PILImage.frombytes("RGB", (width, height), raw)
        buf = io.BytesIO()
        im.save(buf, format="PNG", compress_level=compress_level)
        return buf.getvalue()
    # ffmpeg fallback (stdin rawvideo -> PNG)
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-i",
        "pipe:0",
        "-frames:v",
        "1",
        "-f",
        "image2",
        "-c:v",
        "png",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, input=raw, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RenderError(f"PNG encoder unavailable: {exc}", "ERR_PNG_ENCODE")
    if proc.returncode != 0 or not proc.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RenderError("PNG encoding failed", "ERR_PNG_ENCODE")
    return proc.stdout


def render_preview_frame(
    binary_path: Path,
    asset_root: Path | None,
    scene_text: str,
    frame_idx: int,
    out_w: int,
    out_h: int,
    *,
    allow_proxy: bool = True,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> tuple[bytes, dict[str, Any]]:
    """Render a frame at out_w x out_h, using the native proxy when safe.

    Returns (raw_rgb24_bytes, meta) where meta records internal render dims/mode.
    """
    native_w, native_h, _, _ = parse_scene_config(scene_text)
    proxy_w, proxy_h = (
        compute_proxy_dims(out_w, out_h, choose_preview_budget(scene_text))
        if allow_proxy
        else (out_w, out_h)
    )
    if allow_proxy and (proxy_w, proxy_h) != (out_w, out_h):
        transformed = transform_scene_to_dims(scene_text, native_w, native_h, proxy_w, proxy_h)
        if transformed is not None:
            raw = _run_elf_raw(binary_path, asset_root, transformed, frame_idx, proxy_w, proxy_h, timeout=timeout)
            out = resize_rgb(raw, proxy_w, proxy_h, out_w, out_h, bilinear=True)
            return out, {
                "mode": "proxy",
                "render_width": proxy_w,
                "render_height": proxy_h,
                "width": out_w,
                "height": out_h,
            }
    if out_w == native_w and out_h == native_h:
        raw = _run_elf_raw(binary_path, asset_root, scene_text, frame_idx, out_w, out_h, timeout=timeout)
        return raw, {
            "mode": "native",
            "render_width": native_w,
            "render_height": native_h,
            "width": out_w,
            "height": out_h,
        }
    transformed = transform_scene_to_dims(scene_text, native_w, native_h, out_w, out_h)
    if transformed is not None:
        raw = _run_elf_raw(binary_path, asset_root, transformed, frame_idx, out_w, out_h, timeout=timeout)
        return raw, {
            "mode": "scaled-native",
            "render_width": out_w,
            "render_height": out_h,
            "width": out_w,
            "height": out_h,
        }
    raw_native = _run_elf_raw(binary_path, asset_root, scene_text, frame_idx, native_w, native_h, timeout=timeout)
    out = resize_rgb(raw_native, native_w, native_h, out_w, out_h, bilinear=True)
    return out, {
        "mode": "native-resized",
        "render_width": native_w,
        "render_height": native_h,
        "width": out_w,
        "height": out_h,
    }


def render_scene_png(
    binary_path: Path,
    asset_root: Path | None,
    scene_text: str,
    frame_idx: int,
    out_w: int,
    out_h: int,
    *,
    allow_proxy: bool = True,
    compress_level: int = 1,
) -> tuple[bytes, dict[str, Any]]:
    raw, meta = render_preview_frame(
        binary_path, asset_root, scene_text, frame_idx, out_w, out_h, allow_proxy=allow_proxy
    )
    png = encode_png(raw, out_w, out_h, compress_level=compress_level)
    meta["raw_bytes"] = len(raw)
    meta["png_bytes"] = len(png)
    return png, meta


def render_audio_wav(binary_path: Path, asset_root: Path | None, scene_text: str, *, timeout: float = DEFAULT_TIMEOUT_SEC) -> bytes | None:
    payload = b"RENDER audio\n" + scene_text.encode("utf-8")
    cmd: list[str] = [str(binary_path)]
    if asset_root is not None:
        cmd.extend(["--asset-root", str(asset_root)])
    try:
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            timeout=timeout,
            check=False,
            cwd=str(asset_root if asset_root is not None else Path.cwd()),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    wav = proc.stdout
    if len(wav) <= 44 or not wav.startswith(b"RIFF") or wav[8:12] != b"WAVE":
        return None
    return wav


class FrameLRU:
    """Thread-safe bounded LRU of raw RGB24 frames keyed by (scene_sha, frame, w, h)."""

    def __init__(self, max_entries: int = 64, max_bytes: int = 128 * 1024 * 1024) -> None:
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1, int(max_bytes))
        self._lock = threading.Lock()
        self._data: "OrderedDict[tuple[Any, ...], bytes]" = OrderedDict()
        self._bytes = 0
        self.hits = 0
        self.misses = 0

    def get(self, key: tuple[Any, ...]) -> bytes | None:
        with self._lock:
            val = self._data.get(key)
            if val is None:
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return val

    def put(self, key: tuple[Any, ...], value: bytes) -> None:
        if len(value) > self.max_bytes:
            return
        with self._lock:
            old = self._data.pop(key, None)
            if old is not None:
                self._bytes -= len(old)
            self._data[key] = value
            self._bytes += len(value)
            while len(self._data) > self.max_entries or self._bytes > self.max_bytes:
                _k, v = self._data.popitem(last=False)
                self._bytes -= len(v)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"entries": len(self._data), "bytes": self._bytes, "hits": self.hits, "misses": self.misses}
