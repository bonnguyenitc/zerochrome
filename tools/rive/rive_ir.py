"""Pointer-free flat ``RiveIR`` compiler and deterministic fixed-step evaluator.

Pipeline::

    .riv bytes --riv_reader.parse_riv--> RivFile (Core objects)
               --compile_riv--> RiveIR (flat tables: ints/floats/strings only)
               --evaluate_artboard(ir, artboard, anim, frame_q16)--> DrawList

Design notes
------------
* The evaluator is a **pure function** of ``frame_q16`` (Q16.16 fixed-point
  frame index at the animation's fps): no cross-frame state, no mutation of
  the IR, no wall clock.  Evaluating frames out of order produces bit
  identical draw lists and pixels.
* Every property read goes through ``eval_prop(obj_slot, prop_name)`` so a
  keyframe track can animate *any* property (node transform, opacity,
  rectangle width/height/corner radius, vertex x/y, gradient endpoints,
  gradient stop colour/position, stroke thickness, ...).  Geometry is built
  from evaluated property values, not baked at compile time.
* Fixed-point reference semantics follow the official Rive runtime:
  ``LinearAnimationInstance::advance`` (time in frames scaled by
  playbackRate * animation.speed, loop modes: 0 oneShot clamp, 1 loop modulo,
  2 pingPong triangle) and ``KeyedProperty::apply`` / ``KeyFrameDouble::
  applyInterpolation`` / ``KeyFrameColor::applyInterpolation`` (hold when
  ``interpolationType == 0``, cubic Bezier ease when an interpolator is
  referenced, linear otherwise; discrete keyframes hold).
* Paint rules: Fill/Stroke children of a Shape apply to all paths whose
  nearest enclosing Shape ancestor is that Shape; artboard-level paints
  paint the artboard rectangle.  Shape opacity multiplies down the transform
  ancestor chain and into its paints (matches ``TransformComponent::
  m_RenderOpacity`` / ``ShapePaint::propagateOpacity``).
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import struct
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from riv_reader import (
    Artboard,
    Definitions,
    LinearAnimation,
    RivFile,
    RivFormatError,
    load_definitions,
    parse_riv,
)

MAGIC = b"RIVIR1"
FORMAT_VERSION = 1

# ---------------------------------------------------------------------------
# Defaults (extracted from the generated *_base.hpp field initialisers)
# ---------------------------------------------------------------------------

_GENERIC_DEFAULTS: Dict[str, Any] = {
    "x": 0.0,
    "y": 0.0,
    "rotation": 0.0,
    "scaleX": 1.0,
    "scaleY": 1.0,
    "opacity": 1.0,
    "width": 0.0,
    "height": 0.0,
    "isClosed": False,
    "pathFlags": 0,
    "isHole": False,
    "radius": 0.0,
    "inRotation": 0.0,
    "inDistance": 0.0,
    "outRotation": 0.0,
    "outDistance": 0.0,
    "distance": 0.0,
    "cornerRadiusTL": 0.0,
    "cornerRadiusTR": 0.0,
    "cornerRadiusBL": 0.0,
    "cornerRadiusBR": 0.0,
    "linkCornerRadius": True,
    "fillRule": 0,
    "isVisible": True,
    "thickness": 1.0,
    "cap": 0,
    "join": 0,
    "transformAffectsStroke": True,
    "startX": 0.0,
    "startY": 0.0,
    "endX": 0.0,
    "endY": 0.0,
    "position": 0.0,
    "frame": 0,
    "interpolationType": 0,
    "interpolatorId": 0,
    "loopValue": 0,
    "workStart": 0,
    "workEnd": 0,
    "enableWorkArea": False,
    "fps": 60,
    "duration": 60,
    "speed": 1.0,
}


def default_prop(defs: Definitions, cls: str, name: str) -> Any:
    """Design-time default for a property (class aware where it matters)."""
    if name == "originX" or name == "originY":
        # ParametricPathBase: m_OriginX/Y = 0.5; ArtboardBase: 0.0
        if defs.is_a(cls, "ParametricPath"):
            return 0.5
        return 0.0
    if name == "colorValue":
        if defs.is_a(cls, "GradientStop"):
            return 0xFFFFFFFF
        return 0xFF747474  # SolidColorBase::m_ColorValue
    if name == "position":
        if defs.is_a(cls, "Stroke"):
            return 1  # StrokePosition::center
        return 0.0
    if name == "blendModeValue":
        if defs.is_a(cls, "ShapePaint"):
            return 127  # inherit
        return 3  # BlendMode::srcOver
    if name == "additiveAmount":
        return 255 if defs.is_a(cls, "ShapePaint") else 0
    if name == "elastic":
        return 0
    return _GENERIC_DEFAULTS.get(name, 0.0)


# ---------------------------------------------------------------------------
# Small math helpers (deterministic, libm only)
# ---------------------------------------------------------------------------


def _lround(v: float) -> int:
    """C++ std::lround (round half away from zero)."""
    if v >= 0:
        return int(math.floor(v + 0.5))
    return -int(math.floor(-v + 0.5))


def color_channels(argb: int) -> Tuple[int, int, int, int]:
    """Unpack 0xAARRGGBB -> (a, r, g, b)."""
    return (
        (argb >> 24) & 0xFF,
        (argb >> 16) & 0xFF,
        (argb >> 8) & 0xFF,
        argb & 0xFF,
    )


def color_pack(a: int, r: int, g: int, b: int) -> int:
    return ((a & 0xFF) << 24) | ((r & 0xFF) << 16) | ((g & 0xFF) << 8) | (b & 0xFF)


def color_lerp(from_argb: int, to_argb: int, mix: float) -> int:
    """Channel-wise ARGB lerp matching rive::colorLerp (std::lround + clamp)."""
    a0, r0, g0, b0 = color_channels(from_argb)
    a1, r1, g1, b1 = color_channels(to_argb)
    m = max(0.0, min(1.0, mix))

    def _ch(u: int, v: int) -> int:
        return int(max(0, min(255, _lround(u * (1.0 - m) + v * m))))

    return color_pack(_ch(a0, a1), _ch(r0, r1), _ch(g0, g1), _ch(b0, b1))


def cubic_bezier_component(t: float, a1: float, a2: float) -> float:
    """calcBezier(t, a1, a2) from cubic_interpolator_solver.cpp."""
    return (((1.0 - 3.0 * a2 + 3.0 * a1) * t + (3.0 * a2 - 6.0 * a1)) * t + 3.0 * a1) * t


def cubic_ease_factor(x1: float, y1: float, x2: float, y2: float, x: float) -> float:
    """Evaluate CSS-style cubic-bezier(x1,y1,x2,y2) at x (solve Bx(t)=x)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    # Bisection is monotone-safe for any monotonic x1/x2 and deterministic.
    for _ in range(52):
        mid = 0.5 * (lo + hi)
        v = cubic_bezier_component(mid, x1, x2)
        if v < x:
            lo = mid
        else:
            hi = mid
    t = 0.5 * (lo + hi)
    return cubic_bezier_component(t, y1, y2)


def _ease(interp: Optional[Dict[str, Any]], frac: float) -> float:
    if not interp:
        return frac
    if interp.get("kind") == "cubic":
        return cubic_ease_factor(
            float(interp.get("x1", 0.42)),
            float(interp.get("y1", 0.0)),
            float(interp.get("x2", 0.58)),
            float(interp.get("y2", 1.0)),
            frac,
        )
    # Elastic and other interpolator kinds are not part of the Phase-1
    # corpus; fall back to linear (documented limitation).
    return frac


def eval_keyframe_track(track: Dict[str, Any], t_frames: float) -> Any:
    """Evaluate one flat keyframe track at animation-local frame ``t``."""
    frames: List[int] = track["frames"]
    values: List[Any] = track["values"]
    n = len(frames)
    if n == 0:
        return None
    i = bisect.bisect_left(frames, t_frames)
    if i < n and frames[i] == t_frames:
        return values[i]
    if i == 0:
        return values[0]
    if i >= n:
        return values[-1]
    frm = i - 1
    typ = track.get("type")
    v0 = values[frm]
    v1 = values[i]
    interp_type = track["interp"][frm] if frm < len(track["interp"]) else 0
    if interp_type == 0:
        # Hold keyframe: KeyedProperty::apply -> fromFrame->apply(...)
        return v0
    span = float(frames[i] - frames[frm])
    frac = (t_frames - float(frames[frm])) / span if span > 0 else 1.0
    interp = track["interps"][frm] if frm < len(track["interps"]) else None
    if typ == "double":
        f = _ease(interp, frac)
        return float(v0) + (float(v1) - float(v0)) * f
    if typ == "color":
        f = _ease(interp, frac)
        return color_lerp(int(v0), int(v1), f)
    # Discrete property types (bool, uint, id, int, string) always hold at
    # the boundary keyframe (CoreRegistry::isInterpolatableUint is false for
    # the properties serialized in Phase-1 files).
    return v0


# ---------------------------------------------------------------------------
# IR compile
# ---------------------------------------------------------------------------


def _json_scalar(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return None  # opaque asset payloads are not needed for vector rendering
    return value


def compile_artboard(riv: RivFile, ab: Artboard, defs: Definitions) -> Dict[str, Any]:
    """Compile one parsed Artboard into flat, pointer-free tables."""
    objects: List[Dict[str, Any]] = []
    nslots = len(ab.slots)
    for slot_idx, obj in enumerate(ab.slots):
        if obj is None:
            objects.append({"cls": "Unknown", "parent": -1, "props": {}})
            continue
        cls = obj.class_name or "Unknown"
        props: Dict[str, Any] = {}
        for k, v in obj.props.items():
            jv = _json_scalar(v)
            if jv is not None:
                props[k] = jv
        parent = int(props.get("parentId", 0)) if cls != "Artboard" else -1
        if parent < 0 or parent >= nslots or parent == slot_idx:
            if cls != "Artboard" and not (0 <= parent < nslots):
                parent = 0
            if cls == "Artboard":
                parent = -1
            elif parent == slot_idx:
                parent = 0
        objects.append({"cls": cls, "parent": parent, "props": props})

    # Pre-resolve interpolator slots -> flat cubic param dicts.
    def interpolator_for(kf_interp_id: int) -> Optional[Dict[str, Any]]:
        if not kf_interp_id:
            return None
        if not (0 <= kf_interp_id < nslots):
            return None
        islot = ab.slots[kf_interp_id]
        if islot is None:
            return None
        icls = islot.class_name or ""
        ip = islot.props

        def iprop(name: str, dflt: float) -> float:
            v = ip.get(name, dflt)
            return dflt if v is None else float(v)

        if icls in ("CubicEaseInterpolator", "CubicInterpolator"):
            return {
                "kind": "cubic",
                "x1": iprop("x1", 0.42),
                "y1": iprop("y1", 0.0),
                "x2": iprop("x2", 0.58),
                "y2": iprop("y2", 1.0),
            }
        if icls == "ElasticInterpolator":
            return {
                "kind": "elastic",
                "easingValue": int(iprop("easingValue", 0)),
                "amplitude": iprop("amplitude", 1.0),
                "period": iprop("period", 0.5),
            }
        return None

    animations: List[Dict[str, Any]] = []
    for anim in ab.animations:
        tracks: List[Dict[str, Any]] = []
        for ko in anim.keyed_objects:
            target = int(ko.object_id)
            if not (0 <= target < nslots):
                continue
            for kp in ko.properties:
                if kp.property_name is None or kp.property_type is None:
                    continue
                if not kp.keyframes:
                    continue
                frames: List[int] = []
                values: List[Any] = []
                interp_types: List[int] = []
                interps: List[Optional[Dict[str, Any]]] = []
                for kf in kp.keyframes:
                    frames.append(int(kf.frame))
                    if kp.property_type == "double":
                        values.append(float(kf.value))
                    elif kp.property_type == "color":
                        values.append(int(kf.value))
                    elif kp.property_type == "bool":
                        values.append(bool(kf.value))
                    elif kp.property_type in ("uint", "id", "int"):
                        values.append(int(kf.value))
                    else:
                        values.append(str(kf.value))
                    interp_types.append(int(kf.interpolation_type))
                    interps.append(interpolator_for(int(kf.interpolator_id)))
                tracks.append(
                    {
                        "target": target,
                        "prop_key": int(kp.property_key),
                        "prop": kp.property_name,
                        "type": kp.property_type,
                        "frames": frames,
                        "values": values,
                        "interp": interp_types,
                        "interps": interps,
                    }
                )
        animations.append(
            {
                "name": anim.name,
                "fps": int(anim.fps),
                "duration": int(anim.duration),
                "speed": float(anim.speed),
                "loop_value": int(anim.loop_value),
                "work_start": int(anim.work_start),
                "work_end": int(anim.work_end),
                "enable_work_area": bool(anim.enable_work_area),
                "quantize": bool(anim.quantize),
                "tracks": tracks,
            }
        )

    return {
        "name": ab.name,
        "width": float(ab.width),
        "height": float(ab.height),
        "origin_x": float(ab.origin_x),
        "origin_y": float(ab.origin_y),
        "clip": bool(ab.clip),
        "objects": objects,
        "animations": animations,
        "state_machines": list(ab.state_machines),
    }


class RiveIR:
    """Flat compiled Rive file IR (all artboards)."""

    def __init__(
        self,
        artboards: List[Dict[str, Any]],
        *,
        major: int = 7,
        minor: int = 0,
        file_id: int = 0,
        source_sha256: str = "",
        default_artboard: int = 0,
    ):
        self.artboards = artboards
        self.major = int(major)
        self.minor = int(minor)
        self.file_id = int(file_id)
        self.source_sha256 = source_sha256
        self.default_artboard = default_artboard

    def artboard_names(self) -> List[str]:
        return [a["name"] for a in self.artboards]

    def resolve_artboard(self, artboard_name_or_idx: Any = None) -> Dict[str, Any]:
        if artboard_name_or_idx is None:
            idx = self.default_artboard
            if not (0 <= idx < len(self.artboards)):
                raise RivFormatError("RiveIR has no artboards")
            return self.artboards[idx]
        if isinstance(artboard_name_or_idx, int):
            if not (0 <= artboard_name_or_idx < len(self.artboards)):
                raise RivFormatError(f"artboard index {artboard_name_or_idx} out of range")
            return self.artboards[artboard_name_or_idx]
        for ab in self.artboards:
            if ab["name"] == artboard_name_or_idx:
                return ab
        raise RivFormatError(f"artboard {artboard_name_or_idx!r} not found")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "major": self.major,
            "minor": self.minor,
            "file_id": self.file_id,
            "source_sha256": self.source_sha256,
            "default_artboard": self.default_artboard,
            "artboards": self.artboards,
        }

    def canonical_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


def compile_riv(riv: RivFile, defs: Optional[Definitions] = None) -> RiveIR:
    """Compile every artboard of a parsed RivFile into a RiveIR."""
    defs = defs or load_definitions()
    artboards = [compile_artboard(riv, ab, defs) for ab in riv.artboards]
    return RiveIR(
        artboards,
        major=riv.major_version,
        minor=riv.minor_version,
        file_id=riv.file_id,
        source_sha256=riv.sha256 if hasattr(riv, "sha256") else "",
    )


# ---------------------------------------------------------------------------
# Binary serialization (RIVIR1) - deterministic struct packing
# ---------------------------------------------------------------------------

_TAG_NONE = 0
_TAG_BOOL = 1
_TAG_INT = 2
_TAG_FLOAT = 3
_TAG_STR = 4
_TAG_BYTES = 5


class _BinWriter:
    def __init__(self) -> None:
        self.buf = bytearray()

    def raw(self, b: bytes) -> None:
        self.buf += b

    def u8(self, v: int) -> None:
        self.buf += struct.pack("<B", int(v) & 0xFF)

    def u32(self, v: int) -> None:
        self.buf += struct.pack("<I", int(v) & 0xFFFFFFFF)

    def i32(self, v: int) -> None:
        self.buf += struct.pack("<i", int(v))

    def i64(self, v: int) -> None:
        self.buf += struct.pack("<q", int(v))

    def f64(self, v: float) -> None:
        self.buf += struct.pack("<d", float(v))

    def string(self, s: str) -> None:
        b = s.encode("utf-8")
        self.u32(len(b))
        self.raw(b)

    def value(self, v: Any) -> None:
        if v is None:
            self.u8(_TAG_NONE)
        elif isinstance(v, bool):
            self.u8(_TAG_BOOL)
            self.u8(1 if v else 0)
        elif isinstance(v, int):
            self.u8(_TAG_INT)
            self.i64(v)
        elif isinstance(v, float):
            self.u8(_TAG_FLOAT)
            self.f64(v)
        elif isinstance(v, (bytes, bytearray)):
            self.u8(_TAG_BYTES)
            self.u32(len(v))
            self.raw(bytes(v))
        elif isinstance(v, str):
            self.u8(_TAG_STR)
            self.string(v)
        else:
            raise RivFormatError(f"cannot serialize IR value of type {type(v).__name__}")


class _BinReader:
    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise RivFormatError("truncated RIVIR1 stream")
        b = self.data[self.pos : self.pos + n]
        self.pos += n
        return b

    def u8(self) -> int:
        return self.take(1)[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def i64(self) -> int:
        return struct.unpack("<q", self.take(8))[0]

    def f64(self) -> float:
        return struct.unpack("<d", self.take(8))[0]

    def string(self) -> str:
        n = self.u32()
        return self.take(n).decode("utf-8")

    def value(self) -> Any:
        tag = self.u8()
        if tag == _TAG_NONE:
            return None
        if tag == _TAG_BOOL:
            return self.u8() == 1
        if tag == _TAG_INT:
            return self.i64()
        if tag == _TAG_FLOAT:
            return self.f64()
        if tag == _TAG_STR:
            return self.string()
        if tag == _TAG_BYTES:
            return self.take(self.u32())
        raise RivFormatError(f"unknown RIVIR1 value tag {tag}")


def serialize_ir(ir: RiveIR) -> bytes:
    """Deterministic binary serialization of a RiveIR (magic RIVIR1)."""
    w = _BinWriter()
    w.raw(MAGIC)
    w.u32(FORMAT_VERSION)
    w.u32(ir.major)
    w.u32(ir.minor)
    w.i64(ir.file_id)
    w.string(ir.source_sha256)
    w.u32(ir.default_artboard)
    w.u32(len(ir.artboards))
    for ab in ir.artboards:
        w.string(ab["name"])
        w.f64(ab["width"])
        w.f64(ab["height"])
        w.f64(ab["origin_x"])
        w.f64(ab["origin_y"])
        w.u8(1 if ab["clip"] else 0)
        w.u32(len(ab["objects"]))
        for obj in ab["objects"]:
            w.string(obj["cls"])
            w.i32(obj["parent"])
            w.u32(len(obj["props"]))
            for k in sorted(obj["props"].keys()):
                w.string(k)
                w.value(obj["props"][k])
        w.u32(len(ab["animations"]))
        for anim in ab["animations"]:
            w.string(anim["name"])
            w.u32(anim["fps"])
            w.u32(anim["duration"])
            w.f64(anim["speed"])
            w.u32(anim["loop_value"])
            w.u32(anim["work_start"])
            w.u32(anim["work_end"])
            w.u8(1 if anim["enable_work_area"] else 0)
            w.u8(1 if anim["quantize"] else 0)
            w.u32(len(anim["tracks"]))
            for tr in anim["tracks"]:
                w.i32(tr["target"])
                w.u32(tr["prop_key"])
                w.string(tr["prop"] or "")
                w.string(tr["type"] or "")
                w.u32(len(tr["frames"]))
                for i, fr in enumerate(tr["frames"]):
                    w.u32(fr)
                    w.u32(tr["interp"][i])
                    w.value(tr["values"][i])
                    interp = tr["interps"][i]
                    if interp is None:
                        w.u8(0)
                    else:
                        w.u8(1)
                        w.string(interp["kind"])
                        if interp["kind"] == "cubic":
                            w.f64(interp["x1"])
                            w.f64(interp["y1"])
                            w.f64(interp["x2"])
                            w.f64(interp["y2"])
                        elif interp["kind"] == "elastic":
                            w.i64(int(interp.get("easingValue", 0)))
                            w.f64(float(interp.get("amplitude", 1.0)))
                            w.f64(float(interp.get("period", 0.5)))
        w.u32(len(ab["state_machines"]))
        for sm in ab["state_machines"]:
            w.string(sm)
    return bytes(w.buf)


def deserialize_ir(data: bytes) -> RiveIR:
    """Inverse of :func:`serialize_ir`."""
    r = _BinReader(data)
    if r.take(len(MAGIC)) != MAGIC:
        raise RivFormatError("bad RIVIR1 magic")
    ver = r.u32()
    if ver != FORMAT_VERSION:
        raise RivFormatError(f"unsupported RIVIR1 version {ver}")
    major = r.u32()
    minor = r.u32()
    file_id = r.i64()
    source_sha256 = r.string()
    default_artboard = r.u32()
    artboards: List[Dict[str, Any]] = []
    for _ in range(r.u32()):
        ab: Dict[str, Any] = {
            "name": r.string(),
            "width": r.f64(),
            "height": r.f64(),
            "origin_x": r.f64(),
            "origin_y": r.f64(),
            "clip": r.u8() == 1,
        }
        objects = []
        for _ in range(r.u32()):
            cls = r.string()
            parent = r.i32()
            props = {}
            for _ in range(r.u32()):
                k = r.string()
                props[k] = r.value()
            objects.append({"cls": cls, "parent": parent, "props": props})
        ab["objects"] = objects
        animations = []
        for _ in range(r.u32()):
            anim: Dict[str, Any] = {
                "name": r.string(),
                "fps": r.u32(),
                "duration": r.u32(),
                "speed": r.f64(),
                "loop_value": r.u32(),
                "work_start": r.u32(),
                "work_end": r.u32(),
                "enable_work_area": r.u8() == 1,
                "quantize": r.u8() == 1,
            }
            tracks = []
            for _ in range(r.u32()):
                target = r.i32()
                prop_key = r.u32()
                prop = r.string()
                typ = r.string()
                n = r.u32()
                frames: List[int] = []
                interp: List[int] = []
                values: List[Any] = []
                interps: List[Optional[Dict[str, Any]]] = []
                for _ in range(n):
                    frames.append(r.u32())
                    interp.append(r.u32())
                    values.append(r.value())
                    has = r.u8() == 1
                    if not has:
                        interps.append(None)
                    else:
                        kind = r.string()
                        if kind == "cubic":
                            interps.append(
                                {
                                    "kind": "cubic",
                                    "x1": r.f64(),
                                    "y1": r.f64(),
                                    "x2": r.f64(),
                                    "y2": r.f64(),
                                }
                            )
                        elif kind == "elastic":
                            interps.append(
                                {
                                    "kind": "elastic",
                                    "easingValue": r.i64(),
                                    "amplitude": r.f64(),
                                    "period": r.f64(),
                                }
                            )
                        else:
                            raise RivFormatError(f"unknown interpolator kind {kind!r}")
                tracks.append(
                    {
                        "target": target,
                        "prop_key": prop_key,
                        "prop": prop or None,
                        "type": typ or None,
                        "frames": frames,
                        "values": values,
                        "interp": interp,
                        "interps": interps,
                    }
                )
            anim["tracks"] = tracks
            animations.append(anim)
        ab["animations"] = animations
        ab["state_machines"] = [r.string() for _ in range(r.u32())]
        artboards.append(ab)
    if r.pos != len(data):
        raise RivFormatError(f"trailing bytes in RIVIR1 stream: {len(data) - r.pos}")
    return RiveIR(
        artboards,
        major=major,
        minor=minor,
        file_id=file_id,
        source_sha256=source_sha256,
        default_artboard=default_artboard,
    )


# ---------------------------------------------------------------------------
# Path geometry construction (evaluated property values -> flattened polygons)
# ---------------------------------------------------------------------------

CIRCLE_CONSTANT = 0.5522847498
CUBIC_SUBDIVISIONS = 12


def _cubic_points(
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    p3: Tuple[float, float],
    steps: int = CUBIC_SUBDIVISIONS,
) -> List[Tuple[float, float]]:
    """Flatten a cubic bezier, returning steps points exclusive of p0."""
    out: List[Tuple[float, float]] = []
    x0, y0 = p0
    x1, y1 = p1
    x2, y2 = p2
    x3, y3 = p3
    for s in range(1, steps + 1):
        t = s / float(steps)
        mt = 1.0 - t
        a = mt * mt * mt
        b = 3.0 * mt * mt * t
        c = 3.0 * mt * t * t
        d = t * t * t
        out.append((a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3))
    return out


def _compute_ideal_control_point_distance(
    to_prev: Tuple[float, float], to_next: Tuple[float, float], radius: float
) -> float:
    cross = to_prev[0] * to_next[1] - to_prev[1] * to_next[0]
    dot = to_prev[0] * to_next[0] + to_prev[1] * to_next[1]
    angle = abs(math.atan2(cross, dot))
    if angle <= 0.0:
        return radius
    denom = 2.0 * ((2.0 * math.pi) / angle)
    if denom == 0.0:
        return radius
    tan_term = math.tan(math.pi / denom)
    factor = (1.0 + math.cos(angle)) if angle < math.pi / 2.0 else (2.0 - math.sin(angle))
    ideal = (4.0 / 3.0) * tan_term * radius * factor
    return min(radius, ideal)


def _normalize(dx: float, dy: float) -> Tuple[float, float, float]:
    length = math.hypot(dx, dy)
    if length == 0.0:
        return (0.0, 0.0, 0.0)
    return (dx / length, dy / length, length)


class _PathBuilder:
    """Collects flatten primitives in path-local coordinates."""

    def __init__(self) -> None:
        self.points: List[Tuple[float, float]] = []
        self.closed = False

    def move(self, p: Tuple[float, float]) -> None:
        self.points = [p]

    def line(self, p: Tuple[float, float]) -> None:
        if not self.points:
            self.points.append(p)
        else:
            self.points.append(p)

    def cubic(self, p1: Tuple[float, float], p2: Tuple[float, float], p3: Tuple[float, float]) -> None:
        if not self.points:
            self.points.append(p3)
            return
        p0 = self.points[-1]
        self.points.extend(_cubic_points(p0, p1, p2, p3))


def _build_points_path_geometry(
    vertices: Sequence[Dict[str, Any]],
    is_closed: bool,
    vertex_data: Sequence[Dict[str, Any]],
) -> Tuple[List[Tuple[float, float]], bool]:
    """Translate rive::Path::buildPath + flatten at 12 subdivisions/cubic.

    ``vertices`` is the list of vertex slots; ``vertex_data[i]`` holds the
    evaluated values: kind ('straight' | 'cubic'), x, y, in, out, radius.
    """
    n = len(vertices)
    if n < 2:
        return ([], is_closed)
    pb = _PathBuilder()
    # Build per-vertex computed fields.
    vd: List[Dict[str, Any]] = []
    for i in range(n):
        d = dict(vertex_data[i])
        if d["kind"] == "straight":
            d.setdefault("radius", 0.0)
        vd.append(d)

    def render_out(v: Dict[str, Any]) -> Tuple[float, float]:
        return v["out"] if v["kind"] == "cubic" else (v["x"], v["y"])

    def render_in(v: Dict[str, Any]) -> Tuple[float, float]:
        return v["in"] if v["kind"] == "cubic" else (v["x"], v["y"])

    def render_translation(v: Dict[str, Any]) -> Tuple[float, float]:
        return (v["x"], v["y"])

    first = vd[0]
    prev_is_cubic = False
    start: Tuple[float, float]
    start_in: Tuple[float, float]
    start_is_cubic = False
    out: Tuple[float, float]

    if first["kind"] == "cubic":
        start_is_cubic = prev_is_cubic = True
        start = render_translation(first)
        start_in = render_in(first)
        out = render_out(first)
        pb.move(start)
    else:
        radius = float(first.get("radius", 0.0))
        pos = render_translation(first)
        if radius != 0.0:
            prev = vd[n - 1]
            nxt = vd[1] if n > 1 else vd[0]
            pv = render_out(prev)
            tp = (pv[0] - pos[0], pv[1] - pos[1])
            tpx, tpy, tplen = _normalize(tp[0], tp[1])
            nv = render_in(nxt)
            tn = (nv[0] - pos[0], nv[1] - pos[1])
            tnx, tny, tnlen = _normalize(tn[0], tn[1])
            render_radius = min(tplen / 2.0, tnlen / 2.0, abs(radius))
            ideal = _compute_ideal_control_point_distance((tpx, tpy), (tnx, tny), render_radius)
            start_in = start = (pos[0] + tpx * render_radius, pos[1] + tpy * render_radius)
            pb.move(start)
            out_ctrl = (pos[0] + tpx * (render_radius - ideal), pos[1] + tpy * (render_radius - ideal))
            in_ctrl = (pos[0] + tnx * (render_radius - ideal), pos[1] + tny * (render_radius - ideal))
            out = (pos[0] + tnx * render_radius, pos[1] + tny * render_radius)
            pb.cubic(out_ctrl, in_ctrl, out)
            prev_is_cubic = False
        else:
            start_in = start = out = pos
            pb.move(out)

    for i in range(1, n):
        v = vd[i]
        if v["kind"] == "cubic":
            in_pt = render_in(v)
            trans = render_translation(v)
            pb.cubic(out, in_pt, trans)
            prev_is_cubic = True
            out = render_out(v)
        else:
            pos = render_translation(v)
            radius = float(v.get("radius", 0.0))
            if radius != 0.0:
                prev = vd[i - 1]
                nxt = vd[(i + 1) % n]
                pv = render_out(prev)
                tpx, tpy, tplen = _normalize(pv[0] - pos[0], pv[1] - pos[1])
                nv = render_in(nxt)
                tnx, tny, tnlen = _normalize(nv[0] - pos[0], nv[1] - pos[1])
                render_radius = min(tplen / 2.0, tnlen / 2.0, abs(radius))
                ideal = _compute_ideal_control_point_distance((tpx, tpy), (tnx, tny), render_radius)
                trans = (pos[0] + tpx * render_radius, pos[1] + tpy * render_radius)
                if prev_is_cubic:
                    pb.cubic(out, trans, trans)
                else:
                    pb.line(trans)
                out_ctrl = (pos[0] + tpx * (render_radius - ideal), pos[1] + tpy * (render_radius - ideal))
                in_ctrl = (pos[0] + tnx * (render_radius - ideal), pos[1] + tny * (render_radius - ideal))
                out = (pos[0] + tnx * render_radius, pos[1] + tny * render_radius)
                pb.cubic(out_ctrl, in_ctrl, out)
                prev_is_cubic = False
            elif prev_is_cubic:
                pb.cubic(out, pos, pos)
                prev_is_cubic = False
                out = pos
            else:
                out = pos
                pb.line(out)
    if is_closed:
        if prev_is_cubic or start_is_cubic:
            pb.cubic(out, start_in, start)
        else:
            pb.line(start)
        # Drop duplicated closing point (rasterizer closes implicitly).
        if len(pb.points) > 1 and pb.points[-1] == pb.points[0]:
            pb.points.pop()
    pb.closed = is_closed
    return (pb.points, is_closed)


# 2D affine matrices: (a, b, c, d, tx, ty) with x' = a*x + c*y + tx, y' = b*x + d*y + ty
_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(m: Tuple[float, ...], n: Tuple[float, ...]) -> Tuple[float, ...]:
    """Mat2D::multiply (Rive layout)."""
    a0, a1, a2, a3, a4, a5 = m
    b0, b1, b2, b3, b4, b5 = n
    return (
        a0 * b0 + a2 * b1,
        a1 * b0 + a3 * b1,
        a0 * b2 + a2 * b3,
        a1 * b2 + a3 * b3,
        a0 * b4 + a2 * b5 + a4,
        a1 * b4 + a3 * b5 + a5,
    )


def mat_map(m: Tuple[float, ...], x: float, y: float) -> Tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


# ---------------------------------------------------------------------------
# Evaluator
# ---------------------------------------------------------------------------


class _EvalContext:
    def __init__(
        self,
        ir: RiveIR,
        ab: Dict[str, Any],
        anim: Optional[Dict[str, Any]],
        frame_q16: int,
        playback_rate_q16: int,
        defs: Definitions,
    ):
        self.ir = ir
        self.ab = ab
        self.defs = defs
        self.objects: List[Dict[str, Any]] = ab["objects"]
        self.n = len(self.objects)
        self.anim = anim
        self.frame_q16 = int(frame_q16)
        self.playback_rate_q16 = int(playback_rate_q16)
        self.local_frame = 0.0
        self.tracks: Dict[Tuple[int, str], Dict[str, Any]] = {}
        if anim is not None:
            self.local_frame = _loop_frame(
                anim,
                self.frame_q16,
                self.playback_rate_q16,
            )
            for tr in anim["tracks"]:
                if tr["prop"] is None:
                    continue
                key = (int(tr["target"]), tr["prop"])
                self.tracks[key] = tr
        self._world_cache: Dict[int, Tuple[float, ...]] = {}
        self._opacity_cache: Dict[int, float] = {}
        self._prop_cache: Dict[Tuple[int, str], Any] = {}
        self._visiting: set = set()

    # -- object helpers ----------------------------------------------------
    def cls(self, slot: int) -> str:
        return self.objects[slot]["cls"]

    def parent(self, slot: int) -> int:
        return int(self.objects[slot]["parent"])

    def is_a(self, slot: int, ancestor: str) -> bool:
        return self.defs.is_a(self.cls(slot), ancestor)

    def eval_prop(self, slot: int, name: str) -> Any:
        key = (slot, name)
        cached = self._prop_cache.get(key, _MISSING)
        if cached is not _MISSING:
            return cached
        obj = self.objects[slot]
        cls = obj["cls"]
        base = obj["props"].get(name, _MISSING)
        if base is _MISSING:
            base = default_prop(self.defs, cls, name)
        tr = self.tracks.get(key)
        value = base
        if tr is not None:
            ev = eval_keyframe_track(tr, self.local_frame)
            if ev is not None:
                value = ev
        self._prop_cache[key] = value
        return value

    def local_matrix(self, slot: int) -> Tuple[float, ...]:
        rot = float(self.eval_prop(slot, "rotation"))
        sx = float(self.eval_prop(slot, "scaleX"))
        sy = float(self.eval_prop(slot, "scaleY"))
        x = float(self.eval_prop(slot, "x"))
        y = float(self.eval_prop(slot, "y"))
        if rot != 0.0:
            c = math.cos(rot)
            s = math.sin(rot)
        else:
            c = 1.0
            s = 0.0
        return (c * sx, s * sx, -s * sy, c * sy, x, y)

    def world_matrix(self, slot: int) -> Tuple[float, ...]:
        cached = self._world_cache.get(slot)
        if cached is not None:
            return cached
        obj = self.objects[slot]
        if slot == 0 or obj["cls"] == "Artboard":
            m = _IDENTITY
            self._world_cache[slot] = m
            return m
        if not self.defs.is_a(obj["cls"], "TransformComponent"):
            # Containers without transforms (e.g. vertex) contribute identity.
            self._world_cache[slot] = _IDENTITY
            return _IDENTITY
        local = self.local_matrix(slot)
        parent = self.parent(slot)
        if 0 <= parent < self.n and parent != slot and self.defs.is_a(self.cls(parent), "WorldTransformComponent"):
            pm = self.world_matrix(parent)
            m = mat_mul(pm, local)
        else:
            m = local
        self._world_cache[slot] = m
        return m

    def chain_opacity(self, slot: int) -> float:
        cached = self._opacity_cache.get(slot)
        if cached is not None:
            return cached
        obj = self.objects[slot]
        if slot == 0 or obj["cls"] == "Artboard":
            op = float(self.eval_prop(slot, "opacity"))
            self._opacity_cache[slot] = op
            return op
        if not self.defs.is_a(obj["cls"], "WorldTransformComponent"):
            parent = self.parent(slot)
            op = self.chain_opacity(parent) if 0 <= parent < self.n and parent != slot else 1.0
            self._opacity_cache[slot] = op
            return op
        op = float(self.eval_prop(slot, "opacity"))
        parent = self.parent(slot)
        if 0 <= parent < self.n and parent != slot and self.defs.is_a(
            self.cls(parent), "WorldTransformComponent"
        ):
            op *= self.chain_opacity(parent)
        self._opacity_cache[slot] = op
        return op

    def nearest_shape_ancestor(self, slot: int) -> Optional[int]:
        cur = self.parent(slot)
        steps = 0
        while 0 <= cur < self.n and cur != slot and steps < self.n:
            cls = self.cls(cur)
            if self.defs.is_a(cls, "Shape"):
                return cur
            if cls == "Artboard":
                return None
            cur = self.parent(cur)
            steps += 1
        return None

    # -- geometry ----------------------------------------------------------
    def vertex_values(self, vslot: int) -> Dict[str, Any]:
        cls = self.cls(vslot)
        x = float(self.eval_prop(vslot, "x"))
        y = float(self.eval_prop(vslot, "y"))
        if self.defs.is_a(cls, "CubicDetachedVertex"):
            ir = float(self.eval_prop(vslot, "inRotation"))
            idist = float(self.eval_prop(vslot, "inDistance"))
            orot = float(self.eval_prop(vslot, "outRotation"))
            odist = float(self.eval_prop(vslot, "outDistance"))
            return {
                "kind": "cubic",
                "x": x,
                "y": y,
                "in": (x + math.cos(ir) * idist, y + math.sin(ir) * idist),
                "out": (x + math.cos(orot) * odist, y + math.sin(orot) * odist),
            }
        if self.defs.is_a(cls, "CubicMirroredVertex"):
            rot = float(self.eval_prop(vslot, "rotation"))
            dist = float(self.eval_prop(vslot, "distance"))
            dx = math.cos(rot) * dist
            dy = math.sin(rot) * dist
            return {
                "kind": "cubic",
                "x": x,
                "y": y,
                "in": (x - dx, y - dy),
                "out": (x + dx, y + dy),
            }
        if self.defs.is_a(cls, "CubicAsymmetricVertex"):
            rot = float(self.eval_prop(vslot, "rotation"))
            idist = float(self.eval_prop(vslot, "inDistance"))
            odist = float(self.eval_prop(vslot, "outDistance"))
            return {
                "kind": "cubic",
                "x": x,
                "y": y,
                "in": (x - math.cos(rot) * idist, y - math.sin(rot) * idist),
                "out": (x + math.cos(rot) * odist, y + math.sin(rot) * odist),
            }
        return {
            "kind": "straight",
            "x": x,
            "y": y,
            "radius": float(self.eval_prop(vslot, "radius")),
        }

    def flatten_path_local(self, pslot: int) -> Tuple[List[Tuple[float, float]], bool]:
        """Flatten a Path (path-local coordinates)."""
        cls = self.cls(pslot)
        if cls == "Rectangle" or self.defs.is_a(cls, "Rectangle"):
            w = float(self.eval_prop(pslot, "width"))
            h = float(self.eval_prop(pslot, "height"))
            ox = float(self.eval_prop(pslot, "originX"))
            oy = float(self.eval_prop(pslot, "originY"))
            x0 = -ox * w
            y0 = -oy * h
            tl = float(self.eval_prop(pslot, "cornerRadiusTL"))
            link = bool(self.eval_prop(pslot, "linkCornerRadius"))
            tr = tl if link else float(self.eval_prop(pslot, "cornerRadiusTR"))
            bl = tl if link else float(self.eval_prop(pslot, "cornerRadiusBL"))
            br = tl if link else float(self.eval_prop(pslot, "cornerRadiusBR"))
            corners = [
                # pos, toPrev, toNext, radius
                ((x0, y0), (0.0, 1.0), (1.0, 0.0), tl),
                ((x0 + w, y0), (-1.0, 0.0), (0.0, 1.0), tr),
                ((x0 + w, y0 + h), (0.0, -1.0), (-1.0, 0.0), br),
                ((x0, y0 + h), (1.0, 0.0), (0.0, -1.0), bl),
            ]
            max_radius = min(w, h) * 0.5
            if max_radius < 0:
                max_radius = 0.0
            if tl == 0.0 and tr == 0.0 and br == 0.0 and bl == 0.0:
                pts = [(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]
                return pts, True
            pb = _PathBuilder()
            start_pt: Optional[Tuple[float, float]] = None
            for idx, (pos, to_prev, to_next, radius) in enumerate(corners):
                if radius != 0.0:
                    radius = min(abs(radius), max_radius)
                    ideal = _compute_ideal_control_point_distance(to_prev, to_next, radius)
                    enter = (pos[0] + to_prev[0] * radius, pos[1] + to_prev[1] * radius)
                    if idx == 0:
                        start_pt = enter
                        pb.move(enter)
                    else:
                        pb.line(enter)
                    out_ctrl = (
                        pos[0] + to_prev[0] * (radius - ideal),
                        pos[1] + to_prev[1] * (radius - ideal),
                    )
                    in_ctrl = (
                        pos[0] + to_next[0] * (radius - ideal),
                        pos[1] + to_next[1] * (radius - ideal),
                    )
                    exit_pt = (pos[0] + to_next[0] * radius, pos[1] + to_next[1] * radius)
                    pb.cubic(out_ctrl, in_ctrl, exit_pt)
                elif idx == 0:
                    start_pt = pos
                    pb.move(pos)
                else:
                    pb.line(pos)
            if start_pt is not None:
                pb.line(start_pt)
                if len(pb.points) > 1 and pb.points[-1] == pb.points[0]:
                    pb.points.pop()
            return pb.points, True

        if cls == "Ellipse" or self.defs.is_a(cls, "Ellipse"):
            w = float(self.eval_prop(pslot, "width"))
            h = float(self.eval_prop(pslot, "height"))
            ox = float(self.eval_prop(pslot, "originX"))
            oy = float(self.eval_prop(pslot, "originY"))
            rx = w / 2.0
            ry = h / 2.0
            cx = -ox * w + rx
            cy = -oy * h + ry
            k = CIRCLE_CONSTANT
            verts = [
                {
                    "kind": "cubic",
                    "x": cx,
                    "y": cy - ry,
                    "in": (cx - rx * k, cy - ry),
                    "out": (cx + rx * k, cy - ry),
                },
                {
                    "kind": "cubic",
                    "x": cx + rx,
                    "y": cy,
                    "in": (cx + rx, cy - k * ry),
                    "out": (cx + rx, cy + k * ry),
                },
                {
                    "kind": "cubic",
                    "x": cx,
                    "y": cy + ry,
                    "in": (cx + rx * k, cy + ry),
                    "out": (cx - rx * k, cy + ry),
                },
                {
                    "kind": "cubic",
                    "x": cx - rx,
                    "y": cy,
                    "in": (cx - rx, cy + k * ry),
                    "out": (cx - rx, cy - k * ry),
                },
            ]
            return _build_points_path_geometry(verts, True, verts)

        if cls == "Triangle" or self.defs.is_a(cls, "Triangle"):
            w = float(self.eval_prop(pslot, "width"))
            h = float(self.eval_prop(pslot, "height"))
            ox = float(self.eval_prop(pslot, "originX"))
            oy = float(self.eval_prop(pslot, "originY"))
            x0 = -ox * w
            y0 = -oy * h
            return (
                [(x0 + w / 2.0, y0), (x0 + w, y0 + h), (x0, y0 + h)],
                True,
            )

        # PointsPath / generic Path: gather vertex children in slot order.
        vslots = self.child_slots(pslot, lambda s: self.defs.is_a(self.cls(s), "Vertex"))
        if len(vslots) < 2:
            return ([], False)
        vdata = [self.vertex_values(s) for s in vslots]
        is_closed = bool(self.eval_prop(pslot, "isClosed"))
        return _build_points_path_geometry(vslots, is_closed, vdata)

    def child_slots(self, parent_slot: int, pred) -> List[int]:
        return [
            s
            for s in range(self.n)
            if s != parent_slot and self.parent(s) == parent_slot and pred(s)
        ]

    def path_world_matrix(self, pslot: int) -> Tuple[float, ...]:
        return self.world_matrix(pslot)

    def to_pixels(self, m: Tuple[float, ...], pts: Sequence[Tuple[float, float]]) -> List[List[float]]:
        w = self.ab["width"]
        h = self.ab["height"]
        pivx = w * self.ab["origin_x"]
        pivy = h * self.ab["origin_y"]
        out: List[List[float]] = []
        a0, a1, a2, a3, a4, a5 = m
        for x, y in pts:
            X = a0 * x + a2 * y + a4 + pivx
            Y = a1 * x + a3 * y + a5 + pivy
            out.append([X, Y])
        return out


_MISSING = object()


def _loop_frame(anim: Dict[str, Any], frame_q16: int, playback_rate_q16: int) -> float:
    """Stateless mapping of global frame_q16 to animation-local frame."""
    rate = (frame_q16 / 65536.0) * (playback_rate_q16 / 65536.0) * float(anim["speed"])
    start = float(anim["work_start"] if anim["enable_work_area"] else 0)
    end = float(anim["work_end"] if anim["enable_work_area"] else anim["duration"])
    rng = end - start
    if rng <= 0.0:
        return start
    loopv = int(anim["loop_value"])
    if loopv == 0:  # oneShot: clamp
        return min(max(rate, start), end)
    if loopv == 1:  # loop: positive modulo
        r = (rate - start) % rng
        if r < 0.0:
            r += rng
        if r >= rng:
            r = 0.0
        return start + r
    if loopv == 2:  # pingPong: triangle wave
        p = (rate - start) % (2.0 * rng)
        if p < 0.0:
            p += 2.0 * rng
        return start + (p if p <= rng else 2.0 * rng - p)
    return min(max(rate, start), end)


def _build_paint_spec(ctx: _EvalContext, paint_slot: int, shape_opacity: float) -> Optional[Dict[str, Any]]:
    """Resolve the paint mutator child of a Fill/Stroke into a flat paint."""
    mutator: Optional[int] = None
    for s in ctx.child_slots(
        paint_slot,
        lambda s: ctx.defs.is_a(ctx.cls(s), "SolidColor")
        or ctx.defs.is_a(ctx.cls(s), "LinearGradient"),
    ):
        mutator = s
        break
    if mutator is None:
        return None
    mcls = ctx.cls(mutator)
    if ctx.defs.is_a(mcls, "SolidColor"):
        argb = int(ctx.eval_prop(mutator, "colorValue"))
        a, r, g, b = color_channels(argb)
        alpha = (a / 255.0) * shape_opacity
        if alpha <= 0.0:
            return None
        return {
            "type": "solid",
            "rgba": [r / 255.0, g / 255.0, b / 255.0, alpha],
        }
    # LinearGradient / RadialGradient
    grad_opacity = float(ctx.eval_prop(mutator, "opacity"))
    alpha_mult = shape_opacity * grad_opacity
    stops: List[Tuple[float, List[float]]] = []
    for s in ctx.child_slots(mutator, lambda s: ctx.defs.is_a(ctx.cls(s), "GradientStop")):
        argb = int(ctx.eval_prop(s, "colorValue"))
        a, r, g, b = color_channels(argb)
        pos = float(ctx.eval_prop(s, "position"))
        pos = max(0.0, min(1.0, pos))
        stops.append((pos, [r / 255.0, g / 255.0, b / 255.0, (a / 255.0) * alpha_mult]))
    if not stops:
        return None
    stops.sort(key=lambda t: t[0])
    # Gradient coordinates live in the shape's local space; map via shape world.
    # Find the shape container (grandparent of gradient: paint's parent shape).
    paint_parent = ctx.parent(paint_slot)
    shape_world = ctx.world_matrix(paint_parent) if 0 <= paint_parent < ctx.n else _IDENTITY
    sx = float(ctx.eval_prop(mutator, "startX"))
    sy = float(ctx.eval_prop(mutator, "startY"))
    ex = float(ctx.eval_prop(mutator, "endX"))
    ey = float(ctx.eval_prop(mutator, "endY"))
    pivx = ctx.ab["width"] * ctx.ab["origin_x"]
    pivy = ctx.ab["height"] * ctx.ab["origin_y"]
    p0 = mat_map(shape_world, sx, sy)
    p1 = mat_map(shape_world, ex, ey)
    is_radial = ctx.defs.is_a(mcls, "RadialGradient")
    return {
        "type": "radial" if is_radial else "linear",
        "x0": p0[0] + pivx,
        "y0": p0[1] + pivy,
        "x1": p1[0] + pivx,
        "y1": p1[1] + pivy,
        "stops": [[pos, rgba] for pos, rgba in stops],
    }


def evaluate_artboard(
    ir: RiveIR,
    artboard_name_or_idx: Any = None,
    anim_name_or_idx: Any = None,
    frame_q16: int = 0,
    playback_rate_q16: int = 65536,
    *,
    defs: Optional[Definitions] = None,
) -> Dict[str, Any]:
    """Evaluate a compiled artboard at a fixed-point frame -> DrawList.

    Pure function: the result depends only on the arguments (no mutable
    state survives across calls).
    """
    defs = defs or load_definitions()
    ab = ir.resolve_artboard(artboard_name_or_idx)

    anim: Optional[Dict[str, Any]] = None
    if anim_name_or_idx is not None:
        anims = ab["animations"]
        if isinstance(anim_name_or_idx, int):
            if not (0 <= anim_name_or_idx < len(anims)):
                raise RivFormatError(f"animation index {anim_name_or_idx} out of range")
            anim = anims[anim_name_or_idx]
        elif isinstance(anim_name_or_idx, str):
            for a in anims:
                if a["name"] == anim_name_or_idx:
                    anim = a
                    break
            if anim is None:
                raise RivFormatError(f"animation {anim_name_or_idx!r} not found on artboard {ab['name']!r}")
        else:
            raise RivFormatError("animation selector must be name, index or None")

    ctx = _EvalContext(ir, ab, anim, frame_q16, playback_rate_q16, defs)
    items: List[Dict[str, Any]] = []

    w = float(ab["width"])
    h = float(ab["height"])
    artboard_rect_px = [
        [0.0, 0.0],
        [w, 0.0],
        [w, h],
        [h * 0.0 + 0.0, h],
    ]

    # Precompute paths grouped by nearest Shape ancestor and in slot order.
    paths_by_shape: Dict[int, List[int]] = {}
    for s in range(1, ctx.n):
        if defs.is_a(ctx.cls(s), "Path"):
            shape = ctx.nearest_shape_ancestor(s)
            if shape is not None:
                paths_by_shape.setdefault(shape, []).append(s)

    # 1) Artboard-level paints (background).
    artboard_paints = ctx.child_slots(0, lambda s: defs.is_a(ctx.cls(s), "ShapePaint"))
    for paint_slot in artboard_paints:
        if not bool(ctx.eval_prop(paint_slot, "isVisible")):
            continue
        paint = _build_paint_spec(ctx, paint_slot, ctx.chain_opacity(0))
        if paint is None:
            continue
        if defs.is_a(ctx.cls(paint_slot), "Fill"):
            rule = "evenodd" if int(ctx.eval_prop(paint_slot, "fillRule")) == 1 else "nonzero"
            items.append(
                {
                    "kind": "fill",
                    "fill_rule": rule,
                    "contours": [artboard_rect_px],
                    "paint": paint,
                    "shape_slot": 0,
                    "paint_slot": paint_slot,
                }
            )
        else:
            thickness = float(ctx.eval_prop(paint_slot, "thickness"))
            if thickness <= 0:
                continue
            items.append(
                {
                    "kind": "stroke",
                    "contours": [artboard_rect_px],
                    "closed": True,
                    "thickness": thickness,
                    "cap": int(ctx.eval_prop(paint_slot, "cap")),
                    "join": int(ctx.eval_prop(paint_slot, "join")),
                    "paint": paint,
                    "shape_slot": 0,
                    "paint_slot": paint_slot,
                }
            )

    # 2) Shapes in reverse slot order: Rive builds m_Drawables in object
    # order then draws from the last entry backwards (`m_FirstDrawable =
    # lastDrawable`, walking `prev`), so the last serialized drawable is the
    # rearmost (background) and the first is the frontmost.
    for shape_slot in range(ctx.n - 1, 0, -1):
        if not defs.is_a(ctx.cls(shape_slot), "Shape"):
            continue
        shape_opacity = ctx.chain_opacity(shape_slot)
        if shape_opacity <= 0.0:
            continue
        pslots = paths_by_shape.get(shape_slot, [])
        if not pslots:
            continue
        paints = ctx.child_slots(shape_slot, lambda s: defs.is_a(ctx.cls(s), "ShapePaint"))
        for paint_slot in paints:
            if not bool(ctx.eval_prop(paint_slot, "isVisible")):
                continue
            is_fill = defs.is_a(ctx.cls(paint_slot), "Fill")
            paint = _build_paint_spec(ctx, paint_slot, shape_opacity)
            if paint is None:
                continue
            if is_fill:
                contours: List[List[List[float]]] = []
                for pslot in pslots:
                    pts, _closed = ctx.flatten_path_local(pslot)
                    if len(pts) < 3:
                        continue
                    px = ctx.to_pixels(ctx.path_world_matrix(pslot), pts)
                    if len(px) >= 3:
                        contours.append(px)
                if not contours:
                    continue
                rule = "evenodd" if int(ctx.eval_prop(paint_slot, "fillRule")) == 1 else "nonzero"
                items.append(
                    {
                        "kind": "fill",
                        "fill_rule": rule,
                        "contours": contours,
                        "paint": paint,
                        "shape_slot": shape_slot,
                        "paint_slot": paint_slot,
                    }
                )
            else:
                thickness = float(ctx.eval_prop(paint_slot, "thickness"))
                if thickness <= 0.0:
                    continue
                cap = int(ctx.eval_prop(paint_slot, "cap"))
                join = int(ctx.eval_prop(paint_slot, "join"))
                affects = bool(ctx.eval_prop(paint_slot, "transformAffectsStroke"))
                for pslot in pslots:
                    pts, closed = ctx.flatten_path_local(pslot)
                    if len(pts) < 2:
                        continue
                    m = ctx.path_world_matrix(pslot)
                    det = abs(m[0] * m[3] - m[1] * m[2])
                    scale = math.sqrt(det) if det > 0 else 1.0
                    width_px = thickness * (scale if affects else 1.0)
                    if width_px <= 0.0:
                        continue
                    px = ctx.to_pixels(m, pts)
                    items.append(
                        {
                            "kind": "stroke",
                            "contours": [px],
                            "closed": closed,
                            "thickness": width_px,
                            "cap": cap,
                            "join": join,
                            "paint": paint,
                            "shape_slot": shape_slot,
                            "paint_slot": paint_slot,
                        }
                    )

    anim_name = anim["name"] if anim is not None else None
    return {
        "artboard": ab["name"],
        "animation": anim_name,
        "frame_q16": int(frame_q16),
        "playback_rate_q16": int(playback_rate_q16),
        "local_frame": ctx.local_frame,
        "width": w,
        "height": h,
        "items": items,
    }


def drawlist_canonical_json(drawlist: Dict[str, Any]) -> str:
    return json.dumps(drawlist, sort_keys=True, separators=(",", ":"))


def drawlist_sha256(drawlist: Dict[str, Any]) -> str:
    return hashlib.sha256(drawlist_canonical_json(drawlist).encode("utf-8")).hexdigest()


__all__ = [
    "RiveIR",
    "compile_riv",
    "compile_artboard",
    "serialize_ir",
    "deserialize_ir",
    "evaluate_artboard",
    "eval_keyframe_track",
    "color_lerp",
    "cubic_ease_factor",
    "drawlist_canonical_json",
    "drawlist_sha256",
    "default_prop",
    "mat_mul",
    "mat_map",
]
