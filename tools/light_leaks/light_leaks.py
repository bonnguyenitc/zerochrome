#!/usr/bin/env python3
"""@remotion/light-leaks equivalent: multi-octave warped optical flares, seed, hueShift,
organic durationInFrames envelope, <TransitionSeries.Overlay> RGBA output, SkSL shader export.

Straight RGBA32 output (alpha = coverage). At envelope endpoints (frame <= 0 or frame >= duration)
alpha is exactly 0 so source-over leaves underlying scene pixels bit-identical.
"""
from __future__ import annotations
import ctypes
import hashlib
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# Reuse exact Remotion random port from our transitions_extra timing module if present, else inline
sys.path.insert(0, "/home/antigravity/remotion-rattle/tools/transitions_extra")
import timing_extra as _tx  # noqa: E402

_LIB = ctypes.CDLL(os.path.join(HERE, "build", "libleaks.so"))
_LIB.leak_render_rgba.argtypes = [
    ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_double, ctypes.c_double,
    ctypes.c_uint32, ctypes.c_double, ctypes.c_double, ctypes.c_int, ctypes.c_int,
]
_LIB.leak_render_rgba.restype = None
_LIB.composite_over_rgb24.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
_LIB.composite_over_rgb24.restype = None


def seed_to_u32(seed) -> int:
    """Deterministic 32-bit seed from string or number seed using Remotion-compatible hash/random."""
    if isinstance(seed, str):
        # Combine Java-style hash with first Mulberry32 step for well-mixed 32-bit seed
        r = _tx.random_remotion(seed)
        return (int(r * 4294967296.0) ^ _tx.hash_code_js(seed)) & 0xFFFFFFFF
    if isinstance(seed, (int, float)) and not isinstance(seed, bool):
        r = _tx.random_remotion(seed)
        return (int(r * 4294967296.0) ^ int(seed * 1009)) & 0xFFFFFFFF
    raise ValueError("seed must be string or number")


def render_light_leak_rgba(width: int, height: int, frame: float, duration_in_frames: float,
                           seed="leak", hue_shift_deg: float = 0.0, intensity: float = 1.0,
                           style: int = 0, envelope: bool = True) -> bytes:
    if width < 1 or height < 1:
        raise ValueError("width/height must be >= 1")
    out = ctypes.create_string_buffer(width * height * 4 + 16)
    ctypes.memset(ctypes.addressof(out) + width * height * 4, 0x5A, 16)
    _LIB.leak_render_rgba(out, width, height, float(frame), float(duration_in_frames),
                          ctypes.c_uint32(seed_to_u32(seed)), float(hue_shift_deg), float(intensity),
                          int(style), 1 if envelope else 0)
    raw = out.raw
    assert raw[width * height * 4:width * height * 4 + 16] == b"\x5a" * 16, "leak C kernel buffer overflow!"
    return raw[:width * height * 4]


def composite_over_rgb24(base_rgb24: bytes, leak_rgba: bytes, width: int, height: int, base_is_rgba: bool = False) -> bytes:
    bpp = 4 if base_is_rgba else 3
    if len(base_rgb24) != width * height * bpp or len(leak_rgba) != width * height * 4:
        raise ValueError("buffer size mismatch")
    out = ctypes.create_string_buffer(width * height * 3 + 16)
    ctypes.memset(ctypes.addressof(out) + width * height * 3, 0x5A, 16)
    _LIB.composite_over_rgb24(base_rgb24, leak_rgba, out, width, height, 1 if base_is_rgba else 0)
    raw = out.raw
    assert raw[width * height * 3:width * height * 3 + 16] == b"\x5a" * 16
    return raw[:width * height * 3]


def render_light_leak_png(width: int, height: int, frame: float, duration_in_frames: float, out_png: str, **kw) -> str:
    from PIL import Image
    rgba = render_light_leak_rgba(width, height, frame, duration_in_frames, **kw)
    img = Image.frombytes("RGBA", (width, height), rgba)
    img.save(out_png, format="PNG")
    return out_png


def render_light_leak_overlay_video(scene_rscene_text: str, start_frame: int, end_frame: int, out_mp4: str,
                                    *, asset_root: str | None = None, duration_in_frames: float | None = None,
                                    seed="leak", hue_shift_deg: float = 0.0, intensity: float = 0.85, style: int = 0,
                                    elf_path: str = "/home/antigravity/remotion-rattle/build/remotion-rattle") -> dict:
    """Render native Rattle scene frames -> composite per-frame light leak RGBA over them in C ->
    stream RGB24 into ffmpeg MP4 (zero raw RGB24 files written to disk)."""
    lines = [ln for ln in scene_rscene_text.splitlines() if not ln.strip().startswith("RENDER ")]
    cfg = [ln for ln in lines if ln.strip().startswith("CONFIG ")][-1].split()
    w, h = int(cfg[1]), int(cfg[2])
    dur = int(cfg[4])
    if duration_in_frames is None:
        duration_in_frames = dur
    body = "\n".join(lines) + "\n"
    elf_inp = (f"RENDER raw {start_frame} {end_frame}\n" + body).encode()
    cmd_elf = [elf_path] + (["--asset-root", asset_root] if asset_root else [])
    elf = subprocess.Popen(cmd_elf, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    elf.stdin.write(elf_inp)
    elf.stdin.close()
    nframes = end_frame - start_frame
    ff = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{w}x{h}", "-r", str(int(cfg[3])), "-i", "pipe:0", "-c:v", "libx264", "-pix_fmt", "yuv420p", out_mp4],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    count = 0
    base_frame_bytes = w * h * 3
    for i in range(nframes):
        buf = bytearray()
        while len(buf) < base_frame_bytes:
            chunk = elf.stdout.read(base_frame_bytes - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        assert len(buf) == base_frame_bytes, f"short ELF frame at {i}: got {len(buf)}"
        leak = render_light_leak_rgba(w, h, i, duration_in_frames, seed=seed, hue_shift_deg=hue_shift_deg,
                                     intensity=intensity, style=style)
        comp = composite_over_rgb24(bytes(buf), leak, w, h)
        ff.stdin.write(comp)
        count += 1
    ff.stdin.close()
    err = ff.stderr.read()
    ff_rc = ff.wait(timeout=120)
    elf_rc = elf.wait(timeout=60)
    assert ff_rc == 0 and elf_rc == 0, (ff_rc, elf_rc, err.decode()[:300])
    return {"out_mp4": out_mp4, "frames": count, "width": w, "height": h,
            "sha256": hashlib.sha256(open(out_mp4, "rb").read()).hexdigest()}


def light_leak_sksl(hue_shift_deg: float = 0.0, intensity: float = 0.85) -> str:
    """Return a self-contained SkSL fragment shader implementing organic light-leak glow
    with hueShift rotation and iTime envelope (compatible with half4 main(float2 p))."""
    return f"""
uniform float2 iResolution;
uniform float iTime;
uniform float uIntensity = {float(intensity):.6f};
uniform float uHueShift = {float(hue_shift_deg):.6f};

float hash21(float2 p) {{
    float h = dot(p, float2(127.1, 311.7));
    return fract(sin(h) * 43758.5453);
}}

float vnoise(float2 p) {{
    float2 i = floor(p);
    float2 f = fract(p);
    float2 u = f * f * (3.0 - 2.0 * f);
    float a = hash21(i);
    float b = hash21(i + float2(1.0, 0.0));
    float c = hash21(i + float2(0.0, 1.0));
    float d = hash21(i + float2(1.0, 1.0));
    return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}}

float3 hueRotate(float3 col, float deg) {{
    float a = deg * 0.01745329252;
    float ca = cos(a);
    float sa = sin(a);
    float k = 0.57735026919;
    float kv = k * (col.x + col.y + col.z);
    float3 cr = float3(k * col.z - k * col.y, k * col.x - k * col.z, k * col.y - k * col.x);
    return max(col * ca + cr * sa + float3(kv, kv, kv) * (1.0 - ca), float3(0.0, 0.0, 0.0));
}}

half4 main(float2 p) {{
    float2 uv = p / iResolution;
    float t = clamp(iTime, 0.0, 1.0);
    float env = sin(3.14159265 * t);
    env = pow(max(env, 0.0), 1.35);
    float w = vnoise(uv * 4.0 + float2(t * 2.0, 0.0));
    float2 wp = uv + (w - 0.5) * 0.25;
    float d1 = length((wp - float2(0.3, 0.4)) * float2(1.0, 1.4));
    float d2 = length((wp - float2(0.7, 0.6)) * float2(1.2, 0.9));
    float g1 = exp(-d1 * d1 * 14.0);
    float g2 = exp(-d2 * d2 * 12.0);
    float3 c1 = hueRotate(float3(1.0, 0.55, 0.18), uHueShift);
    float3 c2 = hueRotate(float3(0.95, 0.25, 0.65), uHueShift + 40.0);
    float3 col = (c1 * g1 + c2 * g2) * env * uIntensity;
    float a = clamp((g1 + g2) * env * uIntensity, 0.0, 1.0);
    return half4(clamp(col, 0.0, 1.0), a);
}}
"""
