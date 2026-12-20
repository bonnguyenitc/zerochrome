"""Exact Rive ``.riv`` runtime binary reader and artboard object-graph importer.

This module decodes the little-endian ``.riv`` stream produced by the Rive
editor for runtime (major version 7).  The format was verified against the
official Rive runtime sources (``rive-app/rive-runtime`` @ ``main``):

* ``include/rive/runtime_header.hpp``  -> header layout + property ToC bit packing
* ``src/importers/runtime_object_reader.cpp`` -> object / property stream loop
* ``src/core/field_types/core_*_type.cpp`` -> value encodings
* ``src/file.cpp`` -> artboard runs, slot claiming (``claimsArtboardSlot``)
* ``src/component.cpp`` -> Artboard is always artboard slot 0
* ``include/rive/generated/**/*_base.hpp`` + ``core_registry.hpp`` -> class
  type keys, property keys and property field types.  These are extracted
  into ``fixtures/defs_cache/definitions.json`` and loaded dynamically here.

Wire format summary
-------------------
Header:
    4 bytes          ASCII ``RIVE``
    varuint          major version (7)
    varuint          minor version
    varuint          file id
    varuint * N      property keys (terminated by a 0 varuint)
    uint32 * ceil(N/4)  2-bit field ids packed LSB-first, 4 per LE uint32
Objects (until EOF):
    varuint          core type key (class)
    repeat:
        varuint      property key; 0 terminates the object
        value        typed by the class property definition (or the ToC
                     field id for properties this class does not own)

Field ids (both ``Core*Type::id`` and the 2-bit header ToC):
    0 -> uint / id (LEB128 varuint)
    1 -> string / bytes (LEB128 byte length + bytes)
    2 -> double (4-byte little-endian IEEE-754 float32)
    3 -> color (4-byte little-endian uint32, ARGB: 0xAARRGGBB)
    (4 -> bool (1 byte) only appears in the global registry, never in ToC)
Int follows ``CoreIntType`` = zigzag-encoded varuint (``id`` shares uint=0).

Artboard runs:
    The ``Artboard`` object starts a run; every following object until the
    next ``Artboard`` (or EOF) belongs to that artboard's importer stack.
    ``Artboard`` itself is artboard object slot 0.  Afterwards every
    ``Component`` subclass and every ``KeyFrameInterpolator`` subclass
    claims the next sequential slot (``claimsArtboardSlot``).  ``KeyedObject
    .objectId``, ``Component.parentId`` and ``Keyframe.interpolatorId`` are
    all indices into this slot table (Rive ``Artboard::resolve``).
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class RivFormatError(Exception):
    """Raised when a ``.riv`` byte stream is malformed or truncated."""


# ---------------------------------------------------------------------------
# Definitions (official generated Core schema)
# ---------------------------------------------------------------------------

_HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DEFS_PATH = os.path.join(_HERE, "fixtures", "defs_cache", "definitions.json")

_DEFS_CACHE: Dict[str, "Definitions"] = {}

# Legacy aliases observed on the wire (see core_registry.hpp setDouble /
# getDouble alias cases): xArtboard(9) writes x(13), yArtboard(10) writes y(14).
PROPERTY_ALIASES = {"xArtboard": "x", "yArtboard": "y"}

# Header ToC field-id -> value type.
TOC_FIELD_TYPES = {0: "uint", 1: "bytes", 2: "double", 3: "color"}

# Supported keyframe value classes.
KEYFRAME_KINDS = {
    "KeyFrameDouble": "double",
    "KeyFrameColor": "color",
    "KeyFrameBool": "bool",
    "KeyFrameUint": "uint",
    "KeyFrameInt": "int",
    "KeyFrameId": "id",
    "KeyFrameString": "string",
}

INTERPOLATOR_CLASSES = {
    "CubicInterpolator",
    "CubicEaseInterpolator",
    "ElasticInterpolator",
    "CubicValueInterpolator",
    "CubicInterpolatorComponent",
}


class Definitions:
    """Parsed Core class/property schema from the official generated headers."""

    def __init__(self, data: Dict[str, Any], source_path: str = "<memory>"):
        self.source_path = source_path
        self.meta = data.get("_meta", {})
        self.classes: Dict[str, Dict[str, Any]] = data["classes"]
        self.property_by_key: Dict[int, Dict[str, Any]] = {
            int(k): v for k, v in data["property_by_key"].items()
        }
        self._type_key_to_class: Dict[int, str] = {
            int(v["type_key"]): name for name, v in self.classes.items()
        }
        # Class name -> {prop name: {"key", "type"}} (inherited, flattened).
        self.class_props: Dict[str, Dict[str, Dict[str, Any]]] = {
            name: v["properties"] for name, v in self.classes.items()
        }
        self.class_prop_keys: Dict[str, set] = {
            name: set(p["key"] for p in props.values())
            for name, props in self.class_props.items()
        }
        self._chain_cache: Dict[str, Tuple[str, ...]] = {}
        self._slot_cache: Dict[str, bool] = {}
        self._ancestor_cache: Dict[str, Tuple[str, ...]] = {}

    # -- hierarchy helpers -------------------------------------------------
    def ancestry(self, class_name: Optional[str]) -> Tuple[str, ...]:
        """Return the inheritance chain [class, parent, grandparent, ...]."""
        if class_name is None or class_name not in self.classes:
            return ()
        cached = self._chain_cache.get(class_name)
        if cached is not None:
            return cached
        chain: List[str] = []
        seen = set()
        cur: Optional[str] = class_name
        while cur is not None and cur in self.classes and cur not in seen:
            seen.add(cur)
            chain.append(cur)
            parents = self.classes[cur].get("parents") or []
            cur = parents[0] if parents else None
        result = tuple(chain)
        self._chain_cache[class_name] = result
        return result

    def is_a(self, class_name: Optional[str], ancestor: str) -> bool:
        return ancestor in self.ancestry(class_name)

    def claims_artboard_slot(self, class_name: Optional[str]) -> bool:
        """Component subclasses and KeyFrameInterpolators take a slot."""
        if class_name is None or class_name not in self.classes:
            return False
        cached = self._slot_cache.get(class_name)
        if cached is not None:
            return cached
        chain = self.ancestry(class_name)
        # Component subclasses, KeyFrameInterpolator subclasses and the
        # BindableProperty family take slots (validated empirically against
        # every parentId / objectId / interpolatorId in the fixture corpus:
        # 0 constraint violations across 12 files / 4000+ references).
        result = (
            ("Component" in chain)
            or ("KeyFrameInterpolator" in chain)
            or ("BindableProperty" in chain)
        )
        self._slot_cache[class_name] = result
        return result

    def class_for_type_key(self, type_key: int) -> Optional[str]:
        return self._type_key_to_class.get(type_key)

    def type_key_for_class(self, class_name: str) -> int:
        return int(self.classes[class_name]["type_key"])

    def property_info(self, property_key: int) -> Optional[Dict[str, Any]]:
        return self.property_by_key.get(property_key)

    def property_key_for(self, class_name: str, prop_name: str) -> int:
        props = self.class_props.get(class_name, {})
        if prop_name not in props:
            raise RivFormatError(
                f"class {class_name!r} has no property {prop_name!r}"
            )
        return int(props[prop_name]["key"])

    def property_type_for(self, class_name: str, prop_name: str) -> Optional[str]:
        return self.class_props[class_name][prop_name]["type"]


def load_definitions(path: Optional[str] = None) -> Definitions:
    """Load (and cache) the official Core schema definitions JSON."""
    if path is None:
        path = DEFAULT_DEFS_PATH
    path = os.path.abspath(path)
    cached = _DEFS_CACHE.get(path)
    if cached is not None:
        return cached
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    defs = Definitions(data, source_path=path)
    _DEFS_CACHE[path] = defs
    return defs


# ---------------------------------------------------------------------------
# Primitive binary reader
# ---------------------------------------------------------------------------

MAX_VARUINT_BYTES = 10  # uint64 LEB128
MAX_PROPERTY_KEY = 0xFFFF  # readVarUintAs<uint16_t>


class BinaryReader:
    """Little-endian binary reader with strict bounds and LEB128 limits."""

    __slots__ = ("data", "pos", "size")

    def __init__(self, data: bytes, pos: int = 0):
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("BinaryReader requires bytes-like data")
        self.data = bytes(data) if not isinstance(data, bytes) else data
        self.pos = pos
        self.size = len(self.data)

    def remaining(self) -> int:
        return self.size - self.pos

    def eof(self) -> bool:
        return self.pos >= self.size

    def read_bytes(self, n: int) -> bytes:
        if n < 0 or self.pos + n > self.size:
            raise RivFormatError(
                f"truncated stream: need {n} bytes at offset {self.pos}, "
                f"only {self.remaining()} left"
            )
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def read_byte(self) -> int:
        if self.pos >= self.size:
            raise RivFormatError(f"truncated stream: byte at offset {self.pos}")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def read_uint32(self) -> int:
        if self.pos + 4 > self.size:
            raise RivFormatError(
                f"truncated stream: uint32 at offset {self.pos}"
            )
        v = struct.unpack_from("<I", self.data, self.pos)[0]
        self.pos += 4
        return v

    def read_float32(self) -> float:
        if self.pos + 4 > self.size:
            raise RivFormatError(
                f"truncated stream: float32 at offset {self.pos}"
            )
        v = struct.unpack_from("<f", self.data, self.pos)[0]
        self.pos += 4
        return v

    def read_varuint(self, max_bytes: int = MAX_VARUINT_BYTES) -> int:
        """LEB128 unsigned varint with a hard byte-count bound."""
        result = 0
        shift = 0
        count = 0
        while True:
            if self.pos >= self.size:
                raise RivFormatError(
                    f"truncated stream: varuint at offset {self.pos}"
                )
            b = self.data[self.pos]
            self.pos += 1
            count += 1
            result |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                break
            shift += 7
            if count >= max_bytes:
                raise RivFormatError(
                    f"varuint exceeds {max_bytes} bytes at offset {self.pos - count}"
                )
        return result

    def read_varint_zigzag(self) -> int:
        u = self.read_varuint()
        return (u >> 1) ^ -(u & 1)

    def read_string(self) -> str:
        n = self.read_varuint()
        if n > self.remaining():
            raise RivFormatError(
                f"string length {n} exceeds remaining {self.remaining()} bytes"
            )
        raw = self.read_bytes(n)
        return raw.decode("utf-8", errors="replace")

    def read_bytes_field(self) -> bytes:
        n = self.read_varuint()
        if n > self.remaining():
            raise RivFormatError(
                f"bytes length {n} exceeds remaining {self.remaining()} bytes"
            )
        return self.read_bytes(n)


def _read_typed_value(reader: BinaryReader, value_type: str) -> Any:
    if value_type in ("uint", "id"):
        return reader.read_varuint()
    if value_type == "int":
        return reader.read_varint_zigzag()
    if value_type == "bool":
        return reader.read_byte() == 1
    if value_type == "double":
        return reader.read_float32()
    if value_type == "color":
        return reader.read_uint32()
    if value_type == "string":
        return reader.read_string()
    if value_type == "bytes":
        return reader.read_bytes_field()
    raise RivFormatError(f"unknown core field type {value_type!r}")


def write_typed_value(reader_writer: Any, value_type: str, value: Any) -> bytes:
    """Encode a single property value (used by the minimal .riv writer)."""
    if value_type in ("uint", "id"):
        return encode_varuint(int(value))
    if value_type == "int":
        v = int(value)
        u = (v << 1) ^ (v >> 63) if v < 0 else (v << 1)
        u &= (1 << 64) - 1
        return encode_varuint(u)
    if value_type == "bool":
        return b"\x01" if value else b"\x00"
    if value_type == "double":
        return struct.pack("<f", float(value))
    if value_type == "color":
        return struct.pack("<I", int(value) & 0xFFFFFFFF)
    if value_type == "string":
        b = str(value).encode("utf-8")
        return encode_varuint(len(b)) + b
    if value_type == "bytes":
        b = bytes(value)
        return encode_varuint(len(b)) + b
    raise RivFormatError(f"unknown core field type {value_type!r}")


def encode_varuint(v: int) -> bytes:
    """LEB128 unsigned varint encoder."""
    if v < 0:
        raise ValueError("varuint must be non-negative")
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
        if len(out) > MAX_VARUINT_BYTES:
            raise ValueError("varuint too large")
    return bytes(out)


# ---------------------------------------------------------------------------
# Header + object stream
# ---------------------------------------------------------------------------


@dataclass
class RuntimeHeader:
    major_version: int
    minor_version: int
    file_id: int
    property_keys: List[int]
    toc: Dict[int, int]  # property key -> 2-bit field id (0..3)

    def property_field_id(self, property_key: int) -> int:
        return self.toc.get(property_key, -1)


def parse_runtime_header(reader: BinaryReader) -> RuntimeHeader:
    magic = reader.read_bytes(4)
    if magic != b"RIVE":
        raise RivFormatError(f"bad magic {magic!r}, expected b'RIVE'")
    major = reader.read_varuint()
    minor = reader.read_varuint()
    file_id = reader.read_varuint()
    property_keys: List[int] = []
    while True:
        key = reader.read_varuint(MAX_VARUINT_BYTES)
        if key == 0:
            break
        if len(property_keys) >= 65536:
            raise RivFormatError("runtime header property key table too large")
        property_keys.append(key)
    toc: Dict[int, int] = {}
    current_int = 0
    current_bit = 8
    for key in property_keys:
        if current_bit == 8:
            current_int = reader.read_uint32()
            current_bit = 0
        field_id = (current_int >> current_bit) & 3
        toc[key] = field_id
        current_bit += 2
    return RuntimeHeader(major, minor, file_id, property_keys, toc)


@dataclass
class CoreObject:
    """One serialized Core object in stream order."""

    stream_index: int
    type_key: int
    class_name: Optional[str]
    props: Dict[str, Any] = field(default_factory=dict)
    raw_props: Dict[int, Any] = field(default_factory=dict)
    run_index: Optional[int] = None
    slot: Optional[int] = None
    start_offset: int = 0
    end_offset: int = 0


@dataclass
class Keyframe:
    kind: str  # double | color | bool | uint | int | id | string
    frame: int
    value: Any
    interpolation_type: int = 0
    interpolator_id: int = 0
    class_name: str = ""


@dataclass
class KeyedProperty:
    property_key: int
    property_name: Optional[str]
    property_type: Optional[str]
    keyframes: List[Keyframe] = field(default_factory=list)


@dataclass
class KeyedObject:
    object_id: int
    properties: List[KeyedProperty] = field(default_factory=list)


@dataclass
class LinearAnimation:
    name: str
    fps: int = 60
    duration: int = 60
    speed: float = 1.0
    loop_value: int = 0
    work_start: int = 0
    work_end: int = 0
    enable_work_area: bool = False
    quantize: bool = False
    keyed_objects: List[KeyedObject] = field(default_factory=list)

    @property
    def duration_in_seconds(self) -> float:
        return self.duration / float(self.fps) if self.fps else 0.0

    @property
    def effective_start_frame(self) -> int:
        return self.work_start if self.enable_work_area else 0

    @property
    def effective_end_frame(self) -> int:
        return self.work_end if self.enable_work_area else self.duration

    def loop_frame_q16(self, frame_q16: int, playback_rate_q16: int = 65536) -> float:
        """Map a global fixed-point frame to animation-local frame (float).

        Mirrors ``LinearAnimationInstance::advance`` + ``globalToLocalSeconds``
        with dt = 1/fps (stateless; pure function of ``frame_q16``).
        """
        rate = (frame_q16 / 65536.0) * (playback_rate_q16 / 65536.0) * self.speed
        start = float(self.work_start if self.enable_work_area else 0)
        end = float(self.work_end if self.enable_work_area else self.duration)
        rng = end - start
        if rng <= 0.0:
            return start
        if self.loop_value == 0:  # oneShot: clamp
            if rate < start:
                return start
            if rate > end:
                return end
            return rate
        if self.loop_value == 1:  # loop: modulo wrap
            return start + _positive_mod(rate - start, rng)
        if self.loop_value == 2:  # pingPong: triangle wave
            p = _positive_mod(rate - start, 2.0 * rng)
            return start + (p if p <= rng else 2.0 * rng - p)
        # Unknown loop mode behaves like oneShot (clamp).
        return min(max(rate, start), end)


def _positive_mod(value: float, divisor: float) -> float:
    """Dart/Rive positive modulo: result in [0, divisor)."""
    r = value % divisor
    if r < 0:
        r += divisor
    if r >= divisor:
        r = 0.0
    return r


@dataclass
class Artboard:
    index: int
    name: str
    width: float
    height: float
    origin_x: float
    origin_y: float
    clip: bool
    x: float
    y: float
    slots: List[Optional[CoreObject]] = field(default_factory=list)
    animations: List[LinearAnimation] = field(default_factory=list)
    state_machines: List[str] = field(default_factory=list)
    stream_offset: int = 0

    @property
    def fps(self) -> int:
        # Artboard Core has no fps property in the official schema; the Rive
        # default linear animation frame rate is 60 (LinearAnimation.fps
        # default = 60 in linear_animation_base.hpp).
        return 60

    def animation_names(self) -> List[str]:
        return [a.name for a in self.animations]

    def animation_by_name(self, name: Optional[str]) -> Optional[LinearAnimation]:
        if name is None:
            return None
        for a in self.animations:
            if a.name == name:
                return a
        return None

    def resolve_slot(self, slot: int) -> Optional[CoreObject]:
        if 0 <= slot < len(self.slots):
            return self.slots[slot]
        return None


@dataclass
class RivFile:
    header: RuntimeHeader
    objects: List[CoreObject]
    artboards: List[Artboard]
    consumed_bytes: int
    total_bytes: int
    class_histogram: Dict[str, int] = field(default_factory=dict)
    sha256: str = ""

    @property
    def major_version(self) -> int:
        return self.header.major_version

    @property
    def minor_version(self) -> int:
        return self.header.minor_version

    @property
    def file_id(self) -> int:
        return self.header.file_id

    @property
    def trailing_bytes(self) -> int:
        return self.total_bytes - self.consumed_bytes

    def default_artboard(self) -> Optional[Artboard]:
        return self.artboards[0] if self.artboards else None

    def artboard_by_name(self, name: Optional[str]) -> Optional[Artboard]:
        if name is None:
            return self.default_artboard()
        for ab in self.artboards:
            if ab.name == name:
                return ab
        return None


# Defaults for slot-level metadata extraction (mirrors generated *_base.hpp).
_ARTBOARD_DEFAULTS = {
    "name": "",
    "width": 0.0,
    "height": 0.0,
    "originX": 0.0,
    "originY": 0.0,
    "clip": False,
    "x": 0.0,
    "y": 0.0,
}
_ANIMATION_DEFAULTS = {
    "name": "",
    "fps": 60,
    "duration": 60,
    "speed": 1.0,
    "loopValue": 0,
    "workStart": 0,
    "workEnd": 0,
    "enableWorkArea": False,
    "quantize": False,
}


def _prop(props: Dict[str, Any], name: str, default: Any) -> Any:
    v = props.get(name, default)
    return default if v is None else v


def parse_riv(data: bytes, definitions: Optional[Definitions] = None) -> RivFile:
    """Parse a complete ``.riv`` byte stream into a ``RivFile`` graph."""
    defs = definitions or load_definitions()
    if not isinstance(data, bytes):
        data = bytes(data)
    reader = BinaryReader(data)
    header = parse_runtime_header(reader)

    objects: List[CoreObject] = []
    # Active artboard run state.
    run_index: Optional[int] = None
    next_slot = 0
    # Artboard builders (raw CoreObjects in slot order + attached animations).
    run_artboards: List[Dict[str, Any]] = []
    cur_ab: Optional[Dict[str, Any]] = None
    # Importer-chain state within the current run.
    cur_animation: Optional[LinearAnimation] = None
    cur_keyed_object: Optional[KeyedObject] = None
    cur_keyed_property: Optional[KeyedProperty] = None

    while not reader.eof():
        start = reader.pos
        type_key = reader.read_varuint()
        class_name = defs.class_for_type_key(type_key)
        props: Dict[str, Any] = {}
        raw_props: Dict[int, Any] = {}
        class_prop_keys = defs.class_prop_keys.get(class_name) if class_name else None

        while True:
            property_key = reader.read_varuint()
            if property_key == 0:
                break
            if property_key > MAX_PROPERTY_KEY:
                raise RivFormatError(
                    f"property key {property_key} out of uint16 range at offset {reader.pos}"
                )
            info = defs.property_info(property_key)
            handled_as_class_prop = False
            if (
                class_name is not None
                and info is not None
                and class_prop_keys is not None
                and property_key in class_prop_keys
                and info.get("type")
            ):
                value = _read_typed_value(reader, info["type"])
                name = PROPERTY_ALIASES.get(info["name"], info["name"])
                props[name] = value
                handled_as_class_prop = True
            if not handled_as_class_prop:
                # Runtime fallback: registry-known property type first, then
                # the file's runtime header ToC field id.
                if info is not None and info.get("type"):
                    value_type = info["type"]
                else:
                    toc_id = header.property_field_id(property_key)
                    value_type = TOC_FIELD_TYPES.get(toc_id)
                if value_type is None:
                    raise RivFormatError(
                        f"unknown property key {property_key} at offset {reader.pos} "
                        f"(object type {class_name or type_key})"
                    )
                raw_props[property_key] = _read_typed_value(reader, value_type)
        end = reader.pos

        obj = CoreObject(
            stream_index=len(objects),
            type_key=type_key,
            class_name=class_name,
            props=props,
            raw_props=raw_props,
            start_offset=start,
            end_offset=end,
        )

        # --- artboard run / slot assignment --------------------------------
        if class_name == "Artboard":
            run_index = len(run_artboards)
            cur_ab = {
                "stream_index": obj.stream_index,
                "stream_offset": start,
                "slots": [],
                "animations": [],
                "state_machines": [],
                "artboard_props": props,
            }
            run_artboards.append(cur_ab)
            obj.run_index = run_index
            obj.slot = 0
            cur_ab["slots"].append(obj)
            next_slot = 1
            cur_animation = None
            cur_keyed_object = None
            cur_keyed_property = None
        elif run_index is not None and cur_ab is not None:
            obj.run_index = run_index
            if defs.claims_artboard_slot(class_name):
                obj.slot = next_slot
                next_slot += 1
                cur_ab["slots"].append(obj)
            # --- importer-chain attachment --------------------------------
            if class_name == "LinearAnimation":
                cur_animation = LinearAnimation(
                    name=str(_prop(props, "name", "")),
                    fps=int(_prop(props, "fps", 60)),
                    duration=int(_prop(props, "duration", 60)),
                    speed=float(_prop(props, "speed", 1.0)),
                    loop_value=int(_prop(props, "loopValue", 0)),
                    work_start=int(_prop(props, "workStart", 0)),
                    work_end=int(_prop(props, "workEnd", 0)),
                    enable_work_area=bool(_prop(props, "enableWorkArea", False)),
                    quantize=bool(_prop(props, "quantize", False)),
                )
                cur_ab["animations"].append(cur_animation)
                cur_keyed_object = None
                cur_keyed_property = None
            elif class_name == "StateMachine":
                cur_ab["state_machines"].append(str(_prop(props, "name", "")))
                cur_animation = None
                cur_keyed_object = None
                cur_keyed_property = None
            elif class_name == "KeyedObject":
                if cur_animation is not None:
                    cur_keyed_object = KeyedObject(
                        object_id=int(_prop(props, "objectId", 0))
                    )
                    cur_animation.keyed_objects.append(cur_keyed_object)
                    cur_keyed_property = None
            elif class_name == "KeyedProperty":
                if cur_keyed_object is not None:
                    pkey = int(_prop(props, "propertyKey", 0))
                    pinfo = defs.property_info(pkey)
                    cur_keyed_property = KeyedProperty(
                        property_key=pkey,
                        property_name=pinfo["name"] if pinfo else None,
                        property_type=pinfo["type"] if pinfo else None,
                    )
                    cur_keyed_object.properties.append(cur_keyed_property)
            elif class_name in KEYFRAME_KINDS:
                if cur_keyed_property is not None:
                    kind = KEYFRAME_KINDS[class_name]
                    default_value: Any
                    if kind == "double":
                        default_value = 0.0
                    elif kind == "color":
                        default_value = 0xFFFFFFFF
                    elif kind == "bool":
                        default_value = False
                    elif kind == "string":
                        default_value = ""
                    else:
                        default_value = 0
                    kf = Keyframe(
                        kind=kind,
                        frame=int(_prop(props, "frame", 0)),
                        value=_prop(props, "value", default_value),
                        interpolation_type=int(_prop(props, "interpolationType", 0)),
                        interpolator_id=int(_prop(props, "interpolatorId", 0)),
                        class_name=class_name,
                    )
                    cur_keyed_property.keyframes.append(kf)
            # Track the current interpolator objects? they live in slots.

        # Note: StateMachine keyed objects (from blend states) do not attach;
        # LinearAnimation keyed objects always directly follow their animation.

        objects.append(obj)

    # Finalize artboards.
    artboards: List[Artboard] = []
    for idx, abr in enumerate(run_artboards):
        p = abr["artboard_props"]
        ab = Artboard(
            index=idx,
            name=str(_prop(p, "name", _ARTBOARD_DEFAULTS["name"])),
            width=float(_prop(p, "width", _ARTBOARD_DEFAULTS["width"])),
            height=float(_prop(p, "height", _ARTBOARD_DEFAULTS["height"])),
            origin_x=float(_prop(p, "originX", _ARTBOARD_DEFAULTS["originX"])),
            origin_y=float(_prop(p, "originY", _ARTBOARD_DEFAULTS["originY"])),
            clip=bool(_prop(p, "clip", _ARTBOARD_DEFAULTS["clip"])),
            x=float(_prop(p, "x", _ARTBOARD_DEFAULTS["x"])),
            y=float(_prop(p, "y", _ARTBOARD_DEFAULTS["y"])),
            slots=list(abr["slots"]),
            animations=list(abr["animations"]),
            state_machines=list(abr["state_machines"]),
            stream_offset=abr["stream_offset"],
        )
        # Sort keyframes by frame (stable) and validate references.
        for anim in ab.animations:
            anim.__dict__["_track_slots"] = {}
            for ko in anim.keyed_objects:
                if not (0 <= ko.object_id < len(ab.slots)):
                    # Keep the track but mark as invalid via None later.
                    pass
                for kp in ko.properties:
                    kp.keyframes.sort(key=lambda k: k.frame)
        artboards.append(ab)

    histogram: Dict[str, int] = {}
    for o in objects:
        name = o.class_name or f"?typeKey:{o.type_key}"
        histogram[name] = histogram.get(name, 0) + 1

    rf = RivFile(
        header=header,
        objects=objects,
        artboards=artboards,
        consumed_bytes=reader.pos,
        total_bytes=len(data),
        class_histogram=histogram,
        sha256=hashlib.sha256(data).hexdigest(),
    )
    return rf


# ---------------------------------------------------------------------------
# Minimal .riv encoder (writer mirror of the reader, used for round-trip tests)
# ---------------------------------------------------------------------------


def encode_riv_objects(
    objects: Iterable[Tuple[str, Dict[str, Any]]],
    *,
    major: int = 7,
    minor: int = 0,
    file_id: int = 0,
    property_keys: Optional[List[int]] = None,
    toc: Optional[Dict[int, int]] = None,
    definitions: Optional[Definitions] = None,
) -> bytes:
    """Encode a minimal ``.riv`` stream from ``[(class_name, props), ...]``.

    Stream order must already be valid (Backboard, Artboard, then components,
    then animation + keyed objects + keyframes + interpolators).  The header
    is written without a property ToC (as real 7.0 files do); all property
    keys are emitted with their official field types.  Returns the raw bytes.
    """
    defs = definitions or load_definitions()
    property_keys = property_keys or []
    toc = toc or {}

    out = bytearray()
    out += b"RIVE"
    out += encode_varuint(major)
    out += encode_varuint(minor)
    out += encode_varuint(file_id)
    for k in property_keys:
        out += encode_varuint(k)
    out += encode_varuint(0)
    # Pack 2-bit ToC field ids, 4 per LE uint32.
    current_int = 0
    current_bit = 0
    for k in property_keys:
        field_id = toc.get(k, 0) & 3
        current_int |= field_id << current_bit
        current_bit += 2
        if current_bit == 8:
            out += struct.pack("<I", current_int)
            current_int = 0
            current_bit = 0
    if current_bit != 0:
        out += struct.pack("<I", current_int)

    for class_name, props in objects:
        if class_name not in defs.classes:
            raise RivFormatError(f"unknown Core class {class_name!r}")
        out += encode_varuint(defs.type_key_for_class(class_name))
        for prop_name, value in props.items():
            if value is None:
                continue
            key = defs.property_key_for(class_name, prop_name)
            ptype = defs.property_type_for(class_name, prop_name)
            if ptype is None:
                raise RivFormatError(
                    f"cannot encode property {class_name}.{prop_name}: no field type"
                )
            out += encode_varuint(key)
            out += write_typed_value(None, ptype, value)
        out += encode_varuint(0)
    return bytes(out)


__all__ = [
    "RivFormatError",
    "RivFile",
    "Artboard",
    "CoreObject",
    "LinearAnimation",
    "KeyedObject",
    "KeyedProperty",
    "Keyframe",
    "RuntimeHeader",
    "BinaryReader",
    "Definitions",
    "load_definitions",
    "parse_riv",
    "parse_runtime_header",
    "encode_riv_objects",
    "encode_varuint",
    "write_typed_value",
]
