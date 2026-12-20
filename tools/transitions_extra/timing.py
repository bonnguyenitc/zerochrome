#!/usr/bin/env python3
"""Exact Remotion-compatible linearTiming, springTiming, spring, measureSpring, and random.

Ported line-for-line from official Remotion CJS sources (remotion@4.0.550):
- spring/spring-utils.js `advance`, `springCalculation`, `defaultSpringConfig`
- spring/measure-spring.js `measureSpring`
- spring/index.js `spring`
- transitions/dist/timings/linear-timing.js & spring-timing.js

Python floats are IEEE-754 doubles like JS, so expressions evaluate to machine precision.
All public functions are pure/stateless (fresh local caches per call) -> bit-exact regardless
of evaluation order.
"""
from __future__ import annotations
import math

DEFAULT_SPRING_CONFIG = {
    "damping": 10,
    "mass": 1,
    "stiffness": 100,
    "overshootClamping": False,
}


def _to_int32(x) -> int:
    # JS ToInt32 truncation toward zero mod 2^32 signed
    n = int(float(x)) & 0xFFFFFFFF
    return n - 0x100000000 if n >= 0x80000000 else n


def _imul32(a, b) -> int:
    return _to_int32((_to_int32(a) * _to_int32(b)) & 0xFFFFFFFF)


def mulberry32(a):
    # Exact ref_random.js mulberry32
    t = _to_int32(a + 0x6D2B79F5)
    t = _imul32(t ^ ((t & 0xFFFFFFFF) >> 15), t | 1)
    t = _to_int32(t ^ _to_int32(t + _imul32(t ^ ((t & 0xFFFFFFFF) >> 7), t | 61)))
    out = (t ^ ((t & 0xFFFFFFFF) >> 14)) & 0xFFFFFFFF
    return out / 4294967296.0


def hash_code_js(s: str) -> int:
    # Java-style hash over UTF-16 code units (matches charCodeAt)
    h = 0
    b = s.encode("utf-16-le", errors="surrogatepass")
    for i in range(0, len(b), 2):
        code_unit = b[i] | (b[i + 1] << 8)
        h = _to_int32((h << 5) - h + code_unit)
    return h


def random_remotion(seed):
    if isinstance(seed, str):
        return mulberry32(hash_code_js(seed))
    if isinstance(seed, (int, float)) and not isinstance(seed, bool):
        return mulberry32(seed * 10000000000)
    raise ValueError("random() argument must be a number or a string")


def _advance(animation: dict, now: float, cfg: dict) -> dict:
    to_value = animation["toValue"]
    last_ts = animation["lastTimestamp"]
    current = animation["current"]
    velocity = animation["velocity"]
    delta_time = min(now - last_ts, 64.0)
    if cfg["damping"] <= 0:
        raise ValueError("Spring damping must be greater than 0")
    c = cfg["damping"]
    m = cfg["mass"]
    k = cfg["stiffness"]
    v0 = -velocity
    x0 = to_value - current
    zeta = c / (2.0 * math.sqrt(k * m))
    omega0 = math.sqrt(k / m)
    omega1 = omega0 * math.sqrt(max(0.0, 1.0 - zeta ** 2))
    t = delta_time / 1000.0
    if zeta < 1.0:
        sin1 = math.sin(omega1 * t)
        cos1 = math.cos(omega1 * t)
        under_env = math.exp(-zeta * omega0 * t)
        frag1 = under_env * (sin1 * ((v0 + zeta * omega0 * x0) / omega1) + x0 * cos1)
        pos = to_value - frag1
        vel = zeta * omega0 * frag1 - under_env * (cos1 * (v0 + zeta * omega0 * x0) - omega1 * x0 * sin1)
    else:
        env = math.exp(-omega0 * t)
        pos = to_value - env * (x0 + (v0 + omega0 * x0) * t)
        vel = env * (v0 * (t * omega0 - 1.0) + t * x0 * omega0 * omega0)
    return {"toValue": to_value, "prevPosition": current, "lastTimestamp": now, "current": pos, "velocity": vel}


def spring_calculation(frame: float, fps: float, config: dict | None = None) -> dict:
    cfg_in = config or {}
    cfg = {
        "damping": cfg_in.get("damping") if cfg_in.get("damping") is not None else DEFAULT_SPRING_CONFIG["damping"],
        "mass": cfg_in.get("mass") if cfg_in.get("mass") is not None else DEFAULT_SPRING_CONFIG["mass"],
        "stiffness": cfg_in.get("stiffness") if cfg_in.get("stiffness") is not None else DEFAULT_SPRING_CONFIG["stiffness"],
        "overshootClamping": cfg_in.get("overshootClamping") if cfg_in.get("overshootClamping") is not None else False,
    }
    cache: dict = {}
    def step(fr: float) -> dict:
        key = fr
        if key in cache:
            return cache[key]
        fc = max(0.0, fr)
        prev_frame = math.ceil(fc) - 1
        prev_anim = cache.get(prev_frame) if prev_frame >= 0 else None
        if prev_anim is not None:
            anim = dict(prev_anim)
            start_frame = prev_frame + 1
        else:
            anim = {"lastTimestamp": 0.0, "current": 0.0, "toValue": 1.0, "velocity": 0.0, "prevPosition": 0.0}
            start_frame = 0
        uneven = fc % 1.0
        f = int(start_frame)
        end_i = int(math.floor(fc))
        while f <= end_i:
            time_ms = (f / fps) * 1000.0
            anim = _advance(anim, time_ms, cfg)
            cache[float(f)] = anim
            f += 1
        if uneven > 0:
            anim = _advance(anim, (fc / fps) * 1000.0, cfg)
        cache[key] = anim
        return anim
    return step(frame)


def measure_spring(fps: float, config: dict | None = None, threshold: float = 0.005) -> float:
    if threshold == 0:
        return math.inf
    if threshold == 1:
        return 0
    # Sequential steps reuse a shared cache for O(N) speed identical to Remotion's memoized loop
    cfg_in = config or {}
    cfg = {
        "damping": cfg_in.get("damping", DEFAULT_SPRING_CONFIG["damping"]),
        "mass": cfg_in.get("mass", DEFAULT_SPRING_CONFIG["mass"]),
        "stiffness": cfg_in.get("stiffness", DEFAULT_SPRING_CONFIG["stiffness"]),
        "overshootClamping": cfg_in.get("overshootClamping", False),
    }
    cache: dict[int, dict] = {}
    def calc(fr: int):
        if fr in cache:
            return cache[fr]
        prev = cache.get(fr - 1) if fr - 1 >= 0 else None
        if prev is not None:
            anim = _advance(prev, (fr / fps) * 1000.0, cfg)
        else:
            anim = _advance({"lastTimestamp": 0.0, "current": 0.0, "toValue": 1.0, "velocity": 0.0}, 0.0, cfg)
        cache[fr] = anim
        return anim

    frame = 0
    anim = calc(0)
    diff = abs(anim["current"] - anim["toValue"])
    guard = 0
    while diff >= threshold and guard < 1000000:
        frame += 1
        guard += 1
        anim = calc(frame)
        diff = abs(anim["current"] - anim["toValue"])
    finished = frame
    i = 0
    while i < 20:
        frame += 1
        anim = calc(frame)
        diff = abs(anim["current"] - anim["toValue"])
        if diff >= threshold:
            i = 0
            finished = frame + 1
        i += 1
    return finished


def spring(frame: float, fps: float, config: dict | None = None, *, from_value: float = 0.0, to_value: float = 1.0,
           duration_in_frames: float | None = None, duration_rest_threshold: float | None = None,
           delay: float = 0.0, reverse: bool = False) -> float:
    needs_nat = reverse or (duration_in_frames is not None)
    natural = measure_spring(fps, config, threshold=duration_rest_threshold if duration_rest_threshold is not None else 0.005) if needs_nat else None
    rev_processed = (duration_in_frames if duration_in_frames is not None else natural) - frame if reverse else frame
    delay_processed = rev_processed + (delay if reverse else -delay)
    duration_processed = delay_processed if duration_in_frames is None else delay_processed / (duration_in_frames / natural)
    if duration_in_frames and delay_processed > duration_in_frames:
        return to_value
    spr = spring_calculation(duration_processed, fps, config)["current"]
    inner = min(spr, 1.0) if (config or {}).get("overshootClamping", False) else spr
    return inner * (to_value - from_value) + from_value  # interpolate(inner, [0,1], [from, to]) default extend


# ---- @remotion/transitions linearTiming & springTiming ----

def linear_timing_duration_in_frames(duration_in_frames: float) -> float:
    return duration_in_frames


def linear_timing_progress(frame: float, duration_in_frames: float, easing=None) -> float:
    # getProgress uses interpolate(frame, [0, durationInFrames], [0, 1], { easing, extrapolateLeft: 'clamp', extrapolateRight: 'clamp' })
    d = duration_in_frames if duration_in_frames != 0 else 1.0
    t = (frame - 0.0) / d
    t = min(1.0, max(0.0, t))
    if easing is not None:
        t = easing(t)
    return t


def spring_timing_duration_in_frames(fps: float, *, duration_in_frames: float | None = None,
                                     config: dict | None = None, duration_rest_threshold: float | None = None) -> float:
    if duration_in_frames:
        return duration_in_frames
    return measure_spring(fps, config=config, threshold=duration_rest_threshold if duration_rest_threshold is not None else 0.005)


def spring_timing_progress(frame: float, fps: float, *, duration_in_frames: float | None = None,
                           config: dict | None = None, duration_rest_threshold: float | None = None,
                           reverse: bool = False) -> float:
    to_v = 0.0 if reverse else 1.0
    from_v = 1.0 if reverse else 0.0
    return spring(frame, fps, config=config, to_value=to_v, from_value=from_v,
                  duration_in_frames=duration_in_frames,
                  duration_rest_threshold=duration_rest_threshold,
                  reverse=reverse)
