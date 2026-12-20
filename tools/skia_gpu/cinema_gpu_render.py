#!/usr/bin/env python3
"""GPU-Native Cinema WGSL Shader Pipeline Driver (wgpu Vulkan) for ElevenLabs v3.

Drives the real Rust `wgpu` Vulkan compute shaders (`cinema_mesh_bg.wgsl`,
`cinema_orb.wgsl`, `cinema_fx.wgsl`) compiled into `wgpu_backend/target/release/librr_wgpu.so`
and `rr_wgpu_cli`.

Supports:
  - JSON cinema frame descriptors -> RGBA8 frames / PNG stills
  - `.rscene` cinema subset parsing (`MESH_BG`, `ORB`, `HEX_RADAR`, `WAVEFORM`,
    `RAIN`, `SPARKLE`, `BLUR` -> analytic SDF frosted glass card, `FADE`, `GRAIN`)
  - Resolution-independent rendering from 720p (1280x720) to native 4K UHD (3840x2160)
  - Zero-temp-file piped H.264 MP4 streaming via `ffmpeg` (0 raw .rgb24 files on disk)
  - CPU Rattle (`build/remotion-rattle`) vs. WGSL GPU PSNR / SSIM parity evaluation
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
WGPU_LIB_PATH = os.path.join(HERE, "wgpu_backend", "target", "release", "librr_wgpu.so")
WGPU_CLI_PATH = os.path.join(HERE, "wgpu_backend", "target", "release", "rr_wgpu_cli")
RATTLE_BIN = os.path.join(REPO_ROOT, "build", "remotion-rattle")


# ---------------------------------------------------------------------------
# Metrics: PSNR & Windowed Gaussian SSIM (Wang et al., 2004)
# ---------------------------------------------------------------------------

def psnr_rgb(a: np.ndarray, b: np.ndarray) -> float:
    aa = np.asarray(a)[..., :3].astype(np.float64)
    bb = np.asarray(b)[..., :3].astype(np.float64)
    mse = float(np.mean((aa - bb) ** 2))
    if mse <= 0.0:
        return float("inf")
    return 10.0 * math.log10((255.0 * 255.0) / mse)


def _gaussian_1d(win_size: int = 11, sigma: float = 1.5) -> np.ndarray:
    half = win_size // 2
    x = np.arange(-half, half + 1, dtype=np.float64)
    k = np.exp(-(x * x) / (2.0 * sigma * sigma))
    return k / np.sum(k)


def _convolve_sep_2d(img: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    pad = len(kernel) // 2
    h, w = img.shape
    padded_h = np.pad(img, ((0, 0), (pad, pad)), mode="edge")
    tmp = np.zeros_like(img)
    for i, kv in enumerate(kernel):
        tmp += kv * padded_h[:, i : i + w]
    padded_v = np.pad(tmp, ((pad, pad), (0, 0)), mode="edge")
    out = np.zeros_like(img)
    for i, kv in enumerate(kernel):
        out += kv * padded_v[i : i + h, :]
    return out


def ssim_rgb(a: np.ndarray, b: np.ndarray, win_size: int = 11, sigma: float = 1.5) -> float:
    """Mean windowed Gaussian SSIM over RGB channels (range [0, 255])."""
    aa = np.asarray(a)[..., :3].astype(np.float64)
    bb = np.asarray(b)[..., :3].astype(np.float64)
    k = _gaussian_1d(win_size, sigma)
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    vals = []
    for ch in range(3):
        x = aa[:, :, ch]
        y = bb[:, :, ch]
        mu_x = _convolve_sep_2d(x, k)
        mu_y = _convolve_sep_2d(y, k)
        mu_x2 = mu_x * mu_x
        mu_y2 = mu_y * mu_y
        mu_xy = mu_x * mu_y
        sig_x2 = np.maximum(0.0, _convolve_sep_2d(x * x, k) - mu_x2)
        sig_y2 = np.maximum(0.0, _convolve_sep_2d(y * y, k) - mu_y2)
        sig_xy = _convolve_sep_2d(x * y, k) - mu_xy
        num = (2.0 * mu_xy + c1) * (2.0 * sig_xy + c2)
        den = (mu_x2 + mu_y2 + c1) * (sig_x2 + sig_y2 + c2)
        vals.append(float(np.mean(num / den)))
    return float(np.mean(vals))


def sha256_bytes(arr: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()


# ---------------------------------------------------------------------------
# ctypes binding to librr_wgpu.so
# ---------------------------------------------------------------------------

class CinemaGpuRenderer:
    """In-process Vulkan WGSL cinema renderer using cached pipelines in librr_wgpu.so."""

    def __init__(self, lib_path: str = WGPU_LIB_PATH):
        if not os.path.exists(lib_path):
            raise FileNotFoundError(
                f"librr_wgpu.so not found at {lib_path}; build wgpu_backend with cargo build --release"
            )
        self.lib = ctypes.CDLL(lib_path)
        self.lib.rr_gpu_init.restype = ctypes.c_int32
        self.lib.rr_gpu_info_json.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self.lib.rr_gpu_info_json.restype = ctypes.c_int32
        self.lib.rr_gpu_cinema_validate.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self.lib.rr_gpu_cinema_validate.restype = ctypes.c_int32
        self.lib.rr_gpu_cinema_render_json.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_size_t,
        ]
        self.lib.rr_gpu_cinema_render_json.restype = ctypes.c_int32
        self.lib.rr_gpu_shutdown.restype = None

        rc = self.lib.rr_gpu_init()
        if rc != 1:
            raise RuntimeError(f"rr_gpu_init failed (rc={rc})")

    def info(self) -> Dict[str, Any]:
        buf = ctypes.create_string_buffer(2048)
        n = self.lib.rr_gpu_info_json(buf, len(buf))
        if n <= 0:
            raise RuntimeError("rr_gpu_info_json failed")
        return json.loads(buf.value.decode("utf-8"))

    def validate(self) -> Dict[str, Any]:
        buf = ctypes.create_string_buffer(4096)
        n = self.lib.rr_gpu_cinema_validate(buf, len(buf))
        if n <= 0:
            raise RuntimeError(f"rr_gpu_cinema_validate failed (rc={n})")
        return json.loads(buf.value.decode("utf-8"))

    def render_frame(self, desc: Dict[str, Any]) -> Tuple[np.ndarray, float]:
        w = int(desc.get("width", 1280))
        h = int(desc.get("height", 720))
        payload = json.dumps(desc, separators=(",", ":")).encode("utf-8")
        out_arr = np.empty((h, w, 4), dtype=np.uint8)
        out_ptr = out_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8))
        t0 = time.perf_counter()
        rc = self.lib.rr_gpu_cinema_render_json(payload, len(payload), out_ptr, out_arr.nbytes)
        ms = (time.perf_counter() - t0) * 1000.0
        if rc != 0:
            raise RuntimeError(f"rr_gpu_cinema_render_json failed (rc={rc})")
        return out_arr, ms

    def save_png(self, rgba: np.ndarray, out_path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        Image.fromarray(rgba[..., :3], "RGB").save(out_path)

    def render_mp4(
        self,
        frame_descs: Sequence[Dict[str, Any]],
        out_mp4: str,
        fps: int = 30,
        crf: int = 16,
    ) -> Dict[str, Any]:
        """Stream GPU-rendered RGBA frames directly into ffmpeg H.264 MP4 (0 raw files on disk)."""
        if not frame_descs:
            raise ValueError("frame_descs must be non-empty")
        w = int(frame_descs[0].get("width", 1280))
        h = int(frame_descs[0].get("height", 720))
        os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgba",
            "-s",
            f"{w}x{h}",
            "-r",
            str(fps),
            "-i",
            "pipe:0",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            out_mp4,
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None
        frame_times: List[float] = []
        t_start = time.perf_counter()
        try:
            for fd in frame_descs:
                rgba, ms = self.render_frame(fd)
                frame_times.append(ms)
                proc.stdin.write(np.ascontiguousarray(rgba).tobytes())
            proc.stdin.close()
        except Exception:
            proc.kill()
            proc.wait()
            raise
        stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        rc = proc.wait()
        total_s = time.perf_counter() - t_start
        if rc != 0:
            raise RuntimeError(f"ffmpeg failed rc={rc}: {stderr}")
        return {
            "out_mp4": out_mp4,
            "frames": len(frame_descs),
            "width": w,
            "height": h,
            "fps": fps,
            "avg_gpu_ms": float(np.mean(frame_times)),
            "min_gpu_ms": float(np.min(frame_times)),
            "max_gpu_ms": float(np.max(frame_times)),
            "total_wall_s": total_s,
            "size_bytes": os.path.getsize(out_mp4),
        }


# ---------------------------------------------------------------------------
# .rscene Cinema Subset Parser (matches crates/remotion_cli/src/dsl.rt)
# ---------------------------------------------------------------------------

def _eval_ease(local: int, dur: int, ease_id: int) -> float:
    span = max(dur - 1, 1)
    t = max(0.0, min(1.0, float(local) / float(span)))
    if ease_id == 1:  # QuadOut
        return 1.0 - (1.0 - t) * (1.0 - t)
    if ease_id == 2:  # CubicInOut
        return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0
    if ease_id == 3:  # Snappy spring approximation
        if t <= 0.0:
            return 0.0
        if t >= 1.0:
            return 1.0
        return 1.0 - math.exp(-7.5 * t) * math.cos(10.5 * t)
    if ease_id == 4:  # Smoothstep
        return t * t * (3.0 - 2.0 * t)
    return t


def parse_rscene_text(text: str) -> Dict[str, Any]:
    cfg = {"width": 1280, "height": 720, "fps": 30, "frames": 540}
    layers: List[Dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        cmd = parts[0]
        if cmd == "CONFIG" and len(parts) >= 5:
            cfg = {
                "width": int(parts[1]),
                "height": int(parts[2]),
                "fps": int(parts[3]),
                "frames": int(parts[4]),
            }
        elif cmd == "MESH_BG" and len(parts) >= 8:
            layers.append({
                "cmd": "MESH_BG",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "preset": int(parts[3]),
                "tint": [int(parts[4]), int(parts[5]), int(parts[6])],
                "intensity": int(parts[7]),
            })
        elif cmd == "ORB" and len(parts) >= 16:
            layers.append({
                "cmd": "ORB",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "x0": int(parts[3]),
                "y0": int(parts[4]),
                "x1": int(parts[5]),
                "y1": int(parts[6]),
                "r0": int(parts[7]),
                "r1": int(parts[8]),
                "rot_speed": int(parts[9]),
                "rot_init": int(parts[10]),
                "palette": int(parts[11]),
                "a0": int(parts[12]),
                "a1": int(parts[13]),
                "soft_edge": int(parts[14]),
                "ease": int(parts[15]),
            })
        elif cmd == "HEX_RADAR" and len(parts) >= 6:
            layers.append({
                "cmd": "HEX_RADAR",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "cx": int(parts[3]),
                "cy": int(parts[4]),
                "radius": int(parts[5]),
            })
        elif cmd == "WAVEFORM" and len(parts) >= 8:
            layers.append({
                "cmd": "WAVEFORM",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "cx": int(parts[3]),
                "cy": int(parts[4]),
                "width": int(parts[5]),
                "max_h": int(parts[6]),
                "mode": int(parts[7]),
            })
        elif cmd == "RAIN" and len(parts) >= 6:
            layers.append({
                "cmd": "RAIN",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "count": int(parts[3]),
                "slant": int(parts[4]),
                "alpha": int(parts[5]),
            })
        elif cmd == "SPARKLE" and len(parts) >= 5:
            layers.append({
                "cmd": "SPARKLE",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "preset": int(parts[3]),
                "alpha": int(parts[4]),
            })
        elif cmd == "BLUR" and len(parts) >= 8:
            layers.append({
                "cmd": "BLUR",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "x": int(parts[3]),
                "y": int(parts[4]),
                "w": int(parts[5]),
                "h": int(parts[6]),
                "radius": int(parts[7]),
            })
        elif cmd == "FADE" and len(parts) >= 9:
            layers.append({
                "cmd": "FADE",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "r": int(parts[3]),
                "g": int(parts[4]),
                "b": int(parts[5]),
                "a0": int(parts[6]),
                "a1": int(parts[7]),
                "ease": int(parts[8]),
            })
        elif cmd == "GRAIN" and len(parts) >= 4:
            layers.append({
                "cmd": "GRAIN",
                "from": int(parts[1]),
                "dur": int(parts[2]),
                "strength": int(parts[3]),
            })
    return {"config": cfg, "layers": layers}


def rscene_to_cinema_desc(
    scene: Dict[str, Any],
    frame: int,
    width: Optional[int] = None,
    height: Optional[int] = None,
    include_grain: bool = True,
) -> Dict[str, Any]:
    cfg = scene["config"]
    ref_w = int(cfg["width"])
    ref_h = int(cfg["height"])
    w = int(width or ref_w)
    h = int(height or ref_h)
    mesh_bg = {"preset": 0, "local": 0, "tint": [0, 0, 0], "intensity": 0, "grain": 0.0}
    passes: List[Dict[str, Any]] = []
    fade = [0, 0, 0, 0]
    grain = 0.0

    for l in scene["layers"]:
        if l["dur"] <= 0 or frame < l["from"] or frame >= l["from"] + l["dur"]:
            continue
        local = frame - l["from"]
        cmd = l["cmd"]
        if cmd == "MESH_BG":
            mesh_bg = {
                "preset": l["preset"],
                "local": local,
                "tint": l["tint"],
                "intensity": l["intensity"],
                "grain": 0.0,
            }
        elif cmd == "ORB":
            t = _eval_ease(local, l["dur"], l["ease"])
            tq = int(t * 65536.0)
            cx = l["x0"] + int(((l["x1"] - l["x0"]) * tq) / 65536)
            cy = l["y0"] + int(((l["y1"] - l["y0"]) * tq) / 65536)
            rad = l["r0"] + int(((l["r1"] - l["r0"]) * tq) / 65536)
            alpha = l["a0"] + int(((l["a1"] - l["a0"]) * tq) / 65536)
            ang_tenths = l["rot_init"] * 10 + local * l["rot_speed"]
            rot_q16 = int((ang_tenths * 65536) / 3600)
            passes.append({
                "type": "orb",
                "cx": cx,
                "cy": cy,
                "radius": rad,
                "rot_q16": rot_q16,
                "palette": l["palette"],
                "alpha": max(0, min(255, alpha)),
                "soft_edge": l["soft_edge"],
            })
        elif cmd == "BLUR":
            passes.append({
                "type": "frosted_card",
                "x": l["x"],
                "y": l["y"],
                "w": l["w"],
                "h": l["h"],
                "radius": 22.0,
                "sigma": float(l["radius"]),
                "tint": [18, 14, 32, 138],
                "rim_alpha": 0.78,
                "shadow_alpha": 0.45,
                "ui_style": 1,
            })
        elif cmd == "HEX_RADAR":
            passes.append({
                "type": "hex_radar",
                "cx": l["cx"],
                "cy": l["cy"],
                "radius": l["radius"],
                "local": local,
            })
        elif cmd == "WAVEFORM":
            passes.append({
                "type": "waveform",
                "cx": l["cx"],
                "cy": l["cy"],
                "width": l["width"],
                "max_h": l["max_h"],
                "local": local,
                "mode": l["mode"],
            })
        elif cmd == "RAIN":
            passes.append({
                "type": "rain",
                "count": l["count"],
                "slant": l["slant"],
                "alpha": l["alpha"],
                "local": local,
            })
        elif cmd == "SPARKLE":
            passes.append({
                "type": "sparkle",
                "preset": l["preset"],
                "alpha": l["alpha"],
                "local": local,
            })
        elif cmd == "FADE":
            t = _eval_ease(local, l["dur"], l["ease"])
            a = l["a0"] + (l["a1"] - l["a0"]) * t
            fade = [l["r"], l["g"], l["b"], max(0.0, min(255.0, a))]
        elif cmd == "GRAIN" and include_grain:
            grain = float(l["strength"])

    return {
        "width": w,
        "height": h,
        "ref_width": ref_w,
        "ref_height": ref_h,
        "frame": frame,
        "grain": grain,
        "fade": fade,
        "mesh_bg": mesh_bg,
        "passes": passes,
    }


# ---------------------------------------------------------------------------
# Six Flagship ElevenLabs v3 Cinema Scenes (720p & Native 4K UHD)
# ---------------------------------------------------------------------------

SCENE_METADATA = [
    ("scene_a", "Scene A: V3 Crimson-Cyan Hero Mesh (f=120)"),
    ("scene_b", "Scene B: 3-Orb Pleated Pearl Split (f=285)"),
    ("scene_c", "Scene C: SDF Frosted Glass Card over Orbs (f=155)"),
    ("scene_d", "Scene D: 3D Hex Radar (f=345)"),
    ("scene_e", "Scene E: Rain + Audio Waveform (f=488)"),
    ("scene_f", "Scene F: Feathered Pastel Pearl Outro (f=520)"),
]


def build_showcase_scene(
    scene_key: str,
    width: int = 1280,
    height: int = 720,
    t_anim: float = 0.0,
    grain: float = 2.0,
) -> Dict[str, Any]:
    """Build one of the 6 flagship ElevenLabs v3 scenes at arbitrary resolution."""
    base: Dict[str, Any] = {
        "width": width,
        "height": height,
        "ref_width": 1280,
        "ref_height": 720,
        "frame": int(round(t_anim * 30)),
        "grain": grain,
        "fade": [0, 0, 0, 0],
    }

    if scene_key == "scene_a":
        # V3 Crimson-Cyan Hero Mesh (f=120 -> local=44 on MESH_BG preset 1)
        local = 44.0 + t_anim * 22.0
        base["frame"] = 120 + int(round(t_anim * 30))
        base["mesh_bg"] = {"preset": 1, "local": local, "tint": [0, 0, 0], "intensity": 0, "grain": 0.0}
        base["passes"] = [
            {"type": "sparkle", "preset": 2, "alpha": 64, "local": local * 0.6},
            {
                "type": "v3_glass",
                "cx": 640.0,
                "cy": 360.0,
                "scale": 1.08 + 0.04 * math.sin(t_anim * 2.5),
                "alpha": 240.0,
                "sigma": 7.5,
            },
            {"type": "sparkle", "preset": 0, "alpha": 165, "local": local},
        ]
        return base

    if scene_key == "scene_b":
        # 3-Orb Pleated Pearl Split (f=285 in eleven_v3_p13.rscene)
        local_bg = 37.0 + t_anim * 18.0
        dt = t_anim * 15.0
        base["frame"] = 285 + int(round(t_anim * 30))
        base["mesh_bg"] = {"preset": 3, "local": local_bg, "tint": [0, 0, 0], "intensity": 0, "grain": 0.0}
        base["passes"] = [
            {
                "type": "orb",
                "cx": 444.0 - 12.0 * math.sin(t_anim * 2.1),
                "cy": 342.0 + 10.0 * math.cos(t_anim * 1.9),
                "radius": 108.0 + 4.0 * math.sin(t_anim * 2.6),
                "rot_deg": 240.0 - 2.8 * (5.0 + dt),
                "palette": 1,
                "alpha": 255,
                "soft_edge": 0,
            },
            {
                "type": "orb",
                "cx": 763.0 + 12.0 * math.cos(t_anim * 1.8),
                "cy": 250.0 - 8.0 * math.sin(t_anim * 2.3),
                "radius": 110.0 + 4.0 * math.cos(t_anim * 2.4),
                "rot_deg": 300.0 + 3.2 * (5.0 + dt),
                "palette": 2,
                "alpha": 255,
                "soft_edge": 0,
            },
            {
                "type": "orb",
                "cx": 685.0 + 10.0 * math.sin(t_anim * 2.0),
                "cy": 517.0 + 8.0 * math.sin(t_anim * 1.7),
                "radius": 109.0 + 3.0 * math.sin(t_anim * 2.2),
                "rot_deg": 20.0 + 3.6 * (5.0 + dt),
                "palette": 0,
                "alpha": 255,
                "soft_edge": 0,
            },
        ]
        return base

    if scene_key == "scene_c":
        # Analytic SDF Frosted Glass Card over Orbs (f=155)
        local = 25.0 + t_anim * 18.0
        base["frame"] = 155 + int(round(t_anim * 30))
        base["mesh_bg"] = {"preset": 2, "local": local, "tint": [0, 0, 0], "intensity": 0, "grain": 0.0}
        base["passes"] = [
            {
                "type": "orb",
                "cx": 310.0 + 28.0 * math.sin(t_anim * 2.2),
                "cy": 250.0 + 18.0 * math.cos(t_anim * 1.8),
                "radius": 142.0,
                "rot_deg": 40.0 + t_anim * 58.0,
                "palette": 0,
                "alpha": 245,
                "soft_edge": 0,
            },
            {
                "type": "orb",
                "cx": 965.0 - 24.0 * math.cos(t_anim * 2.0),
                "cy": 470.0 - 20.0 * math.sin(t_anim * 2.1),
                "radius": 152.0,
                "rot_deg": 180.0 - t_anim * 46.0,
                "palette": 2,
                "alpha": 245,
                "soft_edge": 0,
            },
            {
                "type": "orb",
                "cx": 655.0 + 20.0 * math.sin(t_anim * 1.5),
                "cy": 225.0 + 14.0 * math.sin(t_anim * 2.4),
                "radius": 112.0,
                "rot_deg": 95.0 + t_anim * 62.0,
                "palette": 3,
                "alpha": 235,
                "soft_edge": 0,
            },
            {
                "type": "frosted_card",
                "x": 242.0,
                "y": 196.0 + 6.0 * math.sin(t_anim * 2.0),
                "w": 796.0,
                "h": 328.0,
                "radius": 24.0,
                "sigma": 10.5,
                "tint": [18, 13, 34, 142],
                "rim_alpha": 0.85,
                "shadow_alpha": 0.50,
                "ui_style": 1,
            },
        ]
        return base

    if scene_key == "scene_d":
        # 3D Hex Radar (f=345)
        local = t_anim * 30.0
        base["frame"] = 345 + int(round(local))
        base["mesh_bg"] = {"preset": 0, "local": local, "tint": [142, 46, 218], "intensity": 88, "grain": 0.0}
        base["passes"] = [
            {"type": "hex_radar", "cx": 640.0, "cy": 360.0, "radius": 205.0, "local": local},
            {"type": "sparkle", "preset": 1, "alpha": 135, "local": local},
        ]
        return base

    if scene_key == "scene_e":
        # Rain + Audio Waveform (f=488 -> local=20)
        local = 20.0 + t_anim * 30.0
        base["frame"] = 488 + int(round(t_anim * 30))
        base["mesh_bg"] = {"preset": 4, "local": local, "tint": [0, 0, 0], "intensity": 0, "grain": 0.0}
        base["passes"] = [
            {"type": "rain", "count": 120, "slant": 26, "alpha": 185, "local": local},
            {"type": "waveform", "cx": 640.0, "cy": 360.0, "width": 900.0, "max_h": 290.0, "local": local, "mode": 1},
        ]
        return base

    if scene_key == "scene_f":
        # Feathered Pastel Pearl Outro (f=520 -> local=25 on MESH_BG preset 5 + soft_edge=1 orb)
        local = 25.0 + t_anim * 24.0
        base["frame"] = 520 + int(round(t_anim * 30))
        base["mesh_bg"] = {"preset": 5, "local": local, "tint": [0, 0, 0], "intensity": 0, "grain": 0.0}
        base["passes"] = [
            {
                "type": "orb",
                "cx": 640.0,
                "cy": 320.0,
                "radius": 220.0 + 6.0 * math.sin(t_anim * 2.4),
                "rot_deg": 30.0 + 2.4 * local,
                "palette": 4,
                "alpha": 255,
                "soft_edge": 1,
            },
            {"type": "sparkle", "preset": 1, "alpha": 220, "local": local},
        ]
        return base

    raise ValueError(f"unknown scene_key: {scene_key}")


def build_showcase_reel_frames(
    n_frames: int = 90,
    width: int = 1280,
    height: int = 720,
) -> List[Dict[str, Any]]:
    """90-frame smooth animated WGSL showcase spanning all 6 ElevenLabs v3 cinema scenes."""
    keys = [k for k, _ in SCENE_METADATA]
    per_scene = max(1, n_frames // len(keys))
    frames: List[Dict[str, Any]] = []
    for idx in range(n_frames):
        seg = min(len(keys) - 1, idx // per_scene)
        local_f = idx - seg * per_scene
        t_anim = float(local_f) / 15.0
        desc = build_showcase_scene(keys[seg], width=width, height=height, t_anim=t_anim, grain=2.0)
        # Subtle 2-frame cinema fade-in/out between scene cuts
        fade_col = [244, 245, 252] if keys[seg] == "scene_f" else [6, 3, 14]
        if local_f == 0 and idx > 0:
            desc["fade"] = [fade_col[0], fade_col[1], fade_col[2], 140]
        elif local_f == 1 and idx > 0:
            desc["fade"] = [fade_col[0], fade_col[1], fade_col[2], 55]
        elif local_f == per_scene - 1 and idx < n_frames - 1:
            desc["fade"] = [fade_col[0], fade_col[1], fade_col[2], 110]
        frames.append(desc)
    return frames


# ---------------------------------------------------------------------------
# CPU Rattle vs. WGSL GPU Parity Harness
# ---------------------------------------------------------------------------

def render_cpu_rattle_rscene(rscene_text: str, frame: int, width: int, height: int) -> Tuple[np.ndarray, float]:
    """Execute the native Rattle CPU ELF (read-only) to produce an RGB24 reference frame."""
    if not os.path.exists(RATTLE_BIN):
        raise FileNotFoundError(f"native remotion-rattle ELF missing at {RATTLE_BIN}")
    stdin_data = f"RENDER raw {frame} {frame + 1}\n{rscene_text}".encode("utf-8")
    t0 = time.perf_counter()
    p = subprocess.run(
        [RATTLE_BIN],
        input=stdin_data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
        cwd=REPO_ROOT,
    )
    ms = (time.perf_counter() - t0) * 1000.0
    expected = width * height * 3
    if p.returncode != 0 or len(p.stdout) != expected:
        raise RuntimeError(
            f"remotion-rattle failed rc={p.returncode} got={len(p.stdout)} expected={expected} "
            f"stderr={p.stderr.decode(errors='replace')[:300]}"
        )
    rgb = np.frombuffer(p.stdout, dtype=np.uint8).reshape(height, width, 3).copy()
    return rgb, ms


def run_parity_suite(renderer: CinemaGpuRenderer, width: int = 1280, height: int = 720) -> Dict[str, Any]:
    """Measure CPU Rattle vs. WGSL GPU PSNR & SSIM across mesh_bg and orb cinema scenes."""
    cases = [
        (
            "mesh_v3_hero_f120",
            f"RSCENE 4\nCONFIG {width} {height} 30 200\nMESH_BG 76 54 1 0 0 0 0\n",
            120,
        ),
        (
            "mesh_purple_f155",
            f"RSCENE 4\nCONFIG {width} {height} 30 200\nMESH_BG 130 118 2 0 0 0 0\n",
            155,
        ),
        (
            "mesh_pearl_outro_f520",
            f"RSCENE 4\nCONFIG {width} {height} 30 540\nMESH_BG 495 27 5 0 0 0 0\n",
            520,
        ),
        (
            "orb_3split_f285",
            (
                f"RSCENE 4\nCONFIG {width} {height} 30 300\n"
                "MESH_BG 248 47 3 0 0 0 0\n"
                "ORB 280 15 448 338 438 348 106 110 -28 240 1 255 255 0 0\n"
                "ORB 280 15 760 254 768 244 108 112 32 300 2 255 255 0 0\n"
                "ORB 280 15 688 514 680 522 108 110 36 20 0 255 255 0 0\n"
            ),
            285,
        ),
        (
            "orb_pearl_soft_f520",
            (
                f"RSCENE 4\nCONFIG {width} {height} 30 540\n"
                "MESH_BG 495 27 5 0 0 0 0\n"
                "ORB 495 27 640 296 640 296 205 222 24 30 4 255 255 1 1\n"
            ),
            520,
        ),
    ]

    results: Dict[str, Any] = {}
    for name, rscene_txt, frame in cases:
        cpu_rgb, cpu_ms = render_cpu_rattle_rscene(rscene_txt, frame, width, height)
        parsed = parse_rscene_text(rscene_txt)
        desc = rscene_to_cinema_desc(parsed, frame, width=width, height=height, include_grain=False)
        gpu_rgba, gpu_ms = renderer.render_frame(desc)
        gpu_rgb = gpu_rgba[..., :3]
        psnr = psnr_rgb(cpu_rgb, gpu_rgb)
        ssim = ssim_rgb(cpu_rgb, gpu_rgb)
        diff = np.abs(cpu_rgb.astype(np.int16) - gpu_rgb.astype(np.int16))
        results[name] = {
            "width": width,
            "height": height,
            "frame": frame,
            "psnr_db": round(psnr, 2) if math.isfinite(psnr) else 999.0,
            "ssim": round(ssim, 5),
            "mean_abs_diff": round(float(diff.mean()), 3),
            "max_abs_diff": int(diff.max()),
            "cpu_ms": round(cpu_ms, 2),
            "gpu_ms": round(gpu_ms, 2),
        }
    return results


# ---------------------------------------------------------------------------
# Contact Sheet Builder
# ---------------------------------------------------------------------------

def build_contact_sheet(
    panels: Sequence[Tuple[str, np.ndarray]],
    out_path: str,
    cols: int = 3,
    tile_w: int = 640,
    tile_h: int = 360,
    pad: int = 10,
) -> None:
    rows = (len(panels) + cols - 1) // cols
    banner_h = 34
    sheet_w = cols * tile_w + (cols + 1) * pad
    sheet_h = rows * (tile_h + banner_h) + (rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (12, 10, 20))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 16)
    except Exception:
        font = ImageFont.load_default()

    for idx, (label, rgba) in enumerate(panels):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tile_w + pad)
        y0 = pad + r * (tile_h + banner_h + pad)
        img = Image.fromarray(rgba[..., :3], "RGB").resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        sheet.paste(img, (x0, y0 + banner_h))
        draw.rectangle([x0, y0, x0 + tile_w, y0 + banner_h], fill=(22, 18, 36))
        draw.text((x0 + 10, y0 + 8), label, fill=(242, 240, 255), font=font)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path)


# ---------------------------------------------------------------------------
# Full Strike C Demo Generator
# ---------------------------------------------------------------------------

def build_strike_c_demo(out_dir: str) -> Dict[str, Any]:
    os.makedirs(out_dir, exist_ok=True)
    renderer = CinemaGpuRenderer()
    val = renderer.validate()
    adapter = renderer.info()

    # Warmup once so shader/buffer allocation doesn't distort steady-state timings
    _warm_rgba, _ = renderer.render_frame(build_showcase_scene("scene_a", 1280, 720))

    # 1) Render all 6 flagship scenes at 720p (1280x720)
    panels_720p: List[Tuple[str, np.ndarray]] = []
    timings_720p: Dict[str, float] = {}
    hashes_720p: Dict[str, str] = {}
    for key, label in SCENE_METADATA:
        desc = build_showcase_scene(key, width=1280, height=720, t_anim=0.0, grain=2.0)
        rgba, ms = renderer.render_frame(desc)
        timings_720p[key] = round(ms, 2)
        hashes_720p[key] = sha256_bytes(rgba)
        renderer.save_png(rgba, os.path.join(out_dir, f"gpu_{key}_720p.png"))
        panels_720p.append((f"{label}  [{ms:.0f}ms]", rgba))

    contact_path = os.path.join(out_dir, "gpu_cinema_contact_sheet.png")
    build_contact_sheet(panels_720p, contact_path)

    # 2) Repeat determinism check on GPU (bit-exact SHA-256 across repeated runs)
    det_desc = build_showcase_scene("scene_b", width=1280, height=720, t_anim=0.0, grain=2.0)
    rgba_r1, ms_r1 = renderer.render_frame(det_desc)
    rgba_r2, ms_r2 = renderer.render_frame(det_desc)
    sha_r1 = sha256_bytes(rgba_r1)
    sha_r2 = sha256_bytes(rgba_r2)
    assert sha_r1 == sha_r2, f"GPU non-determinism detected: {sha_r1} != {sha_r2}"

    # 3) Native 4K UHD (3840x2160) renders (warmup 4K buffer pool once, then time all 6 scenes)
    _warm_4k, _ = renderer.render_frame(build_showcase_scene("scene_b", width=3840, height=2160, t_anim=0.0, grain=1.5))
    timings_4k: Dict[str, float] = {}
    hashes_4k: Dict[str, str] = {}
    for key, _label in SCENE_METADATA:
        desc_4k = build_showcase_scene(key, width=3840, height=2160, t_anim=0.0, grain=1.5)
        rgba_4k, ms_4k = renderer.render_frame(desc_4k)
        timings_4k[key] = round(ms_4k, 2)
        hashes_4k[key] = sha256_bytes(rgba_4k)
        if key == "scene_b":
            renderer.save_png(rgba_4k, os.path.join(out_dir, "gpu_cinema_4k_orbs.png"))
        elif key == "scene_c":
            renderer.save_png(rgba_4k, os.path.join(out_dir, "gpu_cinema_4k_glass_card.png"))

    # 4K bit-exact repeat determinism check on Scene B
    desc_4k_b = build_showcase_scene("scene_b", width=3840, height=2160, t_anim=0.0, grain=1.5)
    rgba_4k_rep, _ = renderer.render_frame(desc_4k_b)
    sha_4k_r1 = hashes_4k["scene_b"]
    sha_4k_r2 = sha256_bytes(rgba_4k_rep)
    assert sha_4k_r1 == sha_4k_r2, f"4K GPU non-determinism: {sha_4k_r1} != {sha_4k_r2}"

    # 4) CPU Rattle vs. WGSL GPU PSNR / SSIM parity proofs
    parity = run_parity_suite(renderer, width=1280, height=720)

    # 5) 90-frame smooth animated WGSL showcase MP4 (720p, zero raw files on disk)
    reel_frames = build_showcase_reel_frames(n_frames=90, width=1280, height=720)
    mp4_path = os.path.join(out_dir, "gpu_cinema_720p.mp4")
    mp4_stats = renderer.render_mp4(reel_frames, mp4_path, fps=30, crf=16)

    summary = {
        "adapter": adapter,
        "validation": val,
        "note": (
            "Executed on real Vulkan SPIR-V compute pipelines via Mesa llvmpipe "
            "(CPU-emulated Vulkan because /dev/dri is absent on this VM). "
            "The identical WGSL/SPIR-V pipeline runs natively on L4/A100/RTX/Apple GPUs with zero code changes."
        ),
        "timings_720p_ms": timings_720p,
        "timings_4k_ms": timings_4k,
        "determinism": {
            "720p_scene_b_run1_sha256": sha_r1,
            "720p_scene_b_run2_sha256": sha_r2,
            "720p_bit_exact": sha_r1 == sha_r2,
            "4k_scene_b_run1_sha256": sha_4k_r1,
            "4k_scene_b_run2_sha256": sha_4k_r2,
            "4k_bit_exact": sha_4k_r1 == sha_4k_r2,
        },
        "cpu_vs_gpu_parity": parity,
        "mp4": mp4_stats,
        "outputs": {
            "contact_sheet": contact_path,
            "4k_orbs_png": os.path.join(out_dir, "gpu_cinema_4k_orbs.png"),
            "4k_glass_card_png": os.path.join(out_dir, "gpu_cinema_4k_glass_card.png"),
            "mp4": mp4_path,
        },
    }
    metrics_path = os.path.join(out_dir, "strike_c_metrics.json")
    with open(metrics_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    return summary


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="GPU-Native ElevenLabs v3 Cinema WGSL Shader Pipeline")
    ap.add_argument("--validate", action="store_true", help="Compile & validate all cinema WGSL shaders on Vulkan")
    ap.add_argument("--json", type=str, help="Render a JSON cinema frame descriptor")
    ap.add_argument("--rscene", type=str, help="Render a frame from a .rscene file")
    ap.add_argument("--scene", type=str, choices=[k for k, _ in SCENE_METADATA], help="Render a built-in flagship scene")
    ap.add_argument("--frame", type=int, default=0, help="Frame index for --rscene")
    ap.add_argument("--width", type=int, default=1280, help="Output width")
    ap.add_argument("--height", type=int, default=720, help="Output height")
    ap.add_argument("--out", type=str, help="Output PNG path")
    ap.add_argument("--build-strike-c-demo", type=str, help="Generate all Strike C demo deliverables in DIR")
    args = ap.parse_args(argv)

    if args.build_strike_c_demo:
        summary = build_strike_c_demo(args.build_strike_c_demo)
        print(json.dumps(summary, indent=2))
        return 0

    renderer = CinemaGpuRenderer()
    if args.validate:
        print(json.dumps(renderer.validate(), indent=2))
        return 0

    if args.json:
        with open(args.json, "r", encoding="utf-8") as f:
            desc = json.load(f)
        rgba, ms = renderer.render_frame(desc)
        if args.out:
            renderer.save_png(rgba, args.out)
        print(json.dumps({"ok": True, "width": rgba.shape[1], "height": rgba.shape[0], "ms": round(ms, 2), "sha256": sha256_bytes(rgba)}))
        return 0

    if args.rscene:
        with open(args.rscene, "r", encoding="utf-8") as f:
            parsed = parse_rscene_text(f.read())
        desc = rscene_to_cinema_desc(parsed, args.frame, width=args.width, height=args.height)
        rgba, ms = renderer.render_frame(desc)
        if args.out:
            renderer.save_png(rgba, args.out)
        print(json.dumps({"ok": True, "frame": args.frame, "width": rgba.shape[1], "height": rgba.shape[0], "ms": round(ms, 2), "sha256": sha256_bytes(rgba)}))
        return 0

    if args.scene:
        desc = build_showcase_scene(args.scene, width=args.width, height=args.height)
        rgba, ms = renderer.render_frame(desc)
        if args.out:
            renderer.save_png(rgba, args.out)
        print(json.dumps({"ok": True, "scene": args.scene, "width": rgba.shape[1], "height": rgba.shape[0], "ms": round(ms, 2), "sha256": sha256_bytes(rgba)}))
        return 0

    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
