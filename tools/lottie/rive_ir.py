#!/usr/bin/env python3
"""Initial Rive `.riv` binary container inspector (honest, bounded scope).

Verified against the upstream rive-runtime format sources:
  include/rive/runtime_header.hpp   (RuntimeHeader::read)
  src/importers/runtime_object_reader.cpp (readRuntimeObject)
  src/core/field_types/*.cpp        (wire encoding of each field type)
  include/rive/core/reader.h        (LEB128 / float32 / uint32 LE decoders)

Header layout (major 7):
  "RIVE" (4 bytes)
  major version   : unsigned LEB128 varuint
  minor version   : unsigned LEB128 varuint
  fileId          : unsigned LEB128 varuint64 (>= 0)
  ToC property keys : unsigned LEB128 varuint list terminated by 0
  ToC field types   : 2 bits per ToC key packed into uint32le words, read when
                      a new word is needed after 4 entries (currentBit 8 -> new word)
Then a flat object stream:
  object := typeKey(varuint) (propertyKey(varuint) value)* 0(varuint)
  value encoding by field type id:
    0 uint/id/int : varuint
    1 string/bytes: varuint length + bytes
    2 double      : float32 LE (4 bytes)
    3 color       : uint32 LE (4 bytes)
    4 bool        : 1 byte

What this module implements (from real `.riv` bytes):
  - magic/version/fileId/ToC parsing with bounds + overflow checks
  - full object-stream walk using a generated runtime type/property registry
    (`rive_registry.json`, derived from rive-runtime generated headers +
     core_registry.hpp; 304 object types, 692 property field ids)
  - artboard metadata (name, width, height, origin), linear animation metadata
    (name, fps, duration, loop, work area), state machine names, object type
    counts, and a linear keyframe scaffold (KeyFrameDouble frame/value/type)
What this module does NOT implement (honest scope):
  - Rive scene-graph rendering, skeletal meshes, bones, constraints, clipping,
    state machine evaluation, blend states, audio, scripts, view models.
    Those require the `rive-cpp` runtime via FFI; no pixels are claimed here.
"""
from __future__ import annotations

import json
import struct
from collections import Counter
from pathlib import Path
from typing import Any

_MT = 0xFFFFFFFFFFFFFFFF


class RiveParseError(ValueError):
    """Raised when a `.riv` buffer is malformed / unsupported."""


class _Reader:
    __slots__ = ("buf", "pos", "n")

    def __init__(self, buf: bytes):
        self.buf = buf
        self.pos = 0
        self.n = len(buf)

    def remaining(self) -> int:
        return self.n - self.pos

    def eof(self) -> bool:
        return self.pos >= self.n

    def read_byte(self) -> int:
        if self.pos >= self.n:
            raise RiveParseError(f"unexpected EOF at offset {self.pos}")
        b = self.buf[self.pos]
        self.pos += 1
        return b

    def read_bytes(self, count: int) -> bytes:
        if count < 0 or self.pos + count > self.n:
            raise RiveParseError(f"truncated read of {count} bytes at offset {self.pos}")
        out = self.buf[self.pos:self.pos + count]
        self.pos += count
        return out

    def read_varuint(self) -> int:
        """Unsigned LEB128 up to 64 bits (mirrors decode_uint_leb validation)."""
        result = 0
        shift = 0
        start = self.pos
        while True:
            if self.pos >= self.n:
                raise RiveParseError(f"varuint EOF at offset {start}")
            b = self.buf[self.pos]
            self.pos += 1
            if shift >= 64:
                raise RiveParseError(f"varuint overflow at offset {start}")
            if shift == 63 and (b & 0x7E) != 0:
                raise RiveParseError(f"varuint overflow at offset {start}")
            result |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                return result
            shift += 7

    def read_u32(self) -> int:
        return struct.unpack("<I", self.read_bytes(4))[0]

    def read_f32(self) -> float:
        return struct.unpack("<f", self.read_bytes(4))[0]

    def read_string_len_bytes(self) -> bytes:
        n = self.read_varuint()
        if n > self.remaining():
            raise RiveParseError(f"string length {n} exceeds remaining {self.remaining()} at offset {self.pos}")
        return self.read_bytes(n)


_REGISTRY: dict | None = None


def _load_registry() -> dict:
    global _REGISTRY
    if _REGISTRY is None:
        p = Path(__file__).resolve().parent / "rive_registry.json"
        reg = json.loads(p.read_text(encoding="utf-8"))
        _REGISTRY = {
            "types": {int(k): v for k, v in reg.get("types", {}).items()},
            "props": {int(k): int(v) for k, v in reg.get("props", {}).items()},
        }
    return _REGISTRY


def _read_field_value(r: _Reader, field_id: int):
    if field_id in (0,):
        return r.read_varuint()
    if field_id == 1:
        return r.read_string_len_bytes()
    if field_id == 2:
        return r.read_f32()
    if field_id == 3:
        return r.read_u32()
    if field_id == 4:
        return r.read_byte() == 1
    raise RiveParseError(f"unknown field type id {field_id} at offset {r.pos}")


def _decode_text(v: Any) -> str:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return "" if v is None else str(v)


def parse_riv_header(data: bytes) -> dict:
    """Parse only the RIVE runtime header + ToC. Raises RiveParseError."""
    if not isinstance(data, (bytes, bytearray)):
        raise RiveParseError("expected bytes")
    data = bytes(data)
    if len(data) < 4:
        raise RiveParseError(f"file too short ({len(data)} bytes): missing RIVE magic")
    if data[:4] != b"RIVE":
        raise RiveParseError(f"bad magic {data[:4]!r} (expected b'RIVE')")
    r = _Reader(data)
    r.read_bytes(4)
    major = r.read_varuint()
    minor = r.read_varuint()
    file_id = r.read_varuint()
    prop_keys: list[int] = []
    while True:
        k = r.read_varuint()
        if k == 0:
            break
        prop_keys.append(k)
    toc: dict[int, int] = {}
    current = 0
    bit = 8
    for k in prop_keys:
        if bit == 8:
            current = r.read_u32()
            bit = 0
        toc[k] = (current >> bit) & 3
        bit += 2
    return {
        "magic": "RIVE",
        "major": major,
        "minor": minor,
        "fileId": file_id,
        "toc_keys": prop_keys,
        "toc": {str(k): v for k, v in toc.items()},
        "header_bytes": r.pos,
    }


def parse_riv(data: bytes, strict: bool = False, max_objects: int = 200000) -> dict:
    """Parse a `.riv` container: header, ToC, object stream and artboard/animation metadata.

    On stream errors after a valid header, returns header info plus
    `stream_error` unless strict=True (then raises).
    """
    header = parse_riv_header(data)
    reg = _load_registry()
    type_names: dict[int, str] = reg["types"]
    prop_fields: dict[int, int] = reg["props"]
    toc = {int(k): v for k, v in header["toc"].items()}

    r = _Reader(bytes(data))
    r.pos = header["header_bytes"]

    type_counts: Counter = Counter()
    objects_parsed = 0
    artboards: list[dict] = []
    current_artboard: dict | None = None
    kf_double_samples: list[dict] = []
    kf_double_count = 0
    kf_color_count = 0
    keyed_object_count = 0
    keyed_property_count = 0
    unknown_type_keys: Counter = Counter()
    stream_error: str | None = None
    warnings: list[str] = []

    if header["major"] != 7:
        warnings.append(
            f"header major version {header['major']}.{header['minor']} parsed with the "
            "Rive 7.x runtime layout; later major versions may differ"
        )

    try:
        while not r.eof():
            if objects_parsed >= max_objects:
                raise RiveParseError(f"object count exceeds limit {max_objects}")
            obj_start = r.pos
            tk = r.read_varuint()
            tname = type_names.get(tk)
            if tname is None:
                unknown_type_keys[tk] += 1
                tname = f"?{tk}"
            type_counts[tname] += 1
            props: dict[int, Any] = {}
            while True:
                pk = r.read_varuint()
                if pk == 0:
                    break
                fid = prop_fields.get(pk)
                if fid is None:
                    fid = toc.get(pk)
                    if fid is None:
                        raise RiveParseError(
                            f"unknown property key {pk} for object {tname} "
                            f"(typeKey {tk}) at offset {r.pos} (object @{obj_start})"
                        )
                props[pk] = _read_field_value(r, fid)
            objects_parsed += 1

            if tk == 1:  # Artboard
                current_artboard = {
                    "name": _decode_text(props.get(4)),
                    "width": float(props.get(7, 0.0)),
                    "height": float(props.get(8, 0.0)),
                    "originX": float(props.get(11, 0.0)),
                    "originY": float(props.get(12, 0.0)),
                    "animations": [],
                    "state_machines": [],
                }
                artboards.append(current_artboard)
            elif tk == 31:  # LinearAnimation (name key 55 from AnimationBase)
                anim = {
                    "name": _decode_text(props.get(55, props.get(4))),
                    "fps": float(props.get(56, 60.0)),
                    "duration": int(props.get(57, 0)),
                    "speed": float(props.get(58, 1.0)),
                    "loop": int(props.get(59, 0)),
                    "workStart": int(props.get(60, 0)),
                    "workEnd": int(props.get(61, 0)),
                    "enableWorkArea": bool(props.get(62, 0)),
                }
                if current_artboard is not None:
                    current_artboard["animations"].append(anim)
            elif tk == 53:  # StateMachine (name key 55 from AnimationBase)
                sm = {"name": _decode_text(props.get(55, props.get(4)))}
                if current_artboard is not None:
                    current_artboard["state_machines"].append(sm)
            elif tk == 30:  # KeyFrameDouble
                kf_double_count += 1
                if len(kf_double_samples) < 8:
                    kf_double_samples.append({
                        "frame": int(props.get(67, 0)),
                        "interpolationType": int(props.get(68, 0)),
                        "value": float(props.get(70, 0.0)),
                    })
            elif tk == 37:  # KeyFrameColor
                kf_color_count += 1
            elif tk == 25:
                keyed_object_count += 1
            elif tk == 26:
                keyed_property_count += 1
    except RiveParseError as exc:
        stream_error = str(exc)
        if strict:
            raise

    result = dict(header)
    result.update({
        "objects_parsed": objects_parsed,
        "bytes_total": len(data),
        "bytes_consumed": r.pos,
        "stream_complete": stream_error is None and r.eof(),
        "stream_error": stream_error,
        "artboards": artboards,
        "object_type_counts": dict(sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "unknown_type_keys": {str(k): v for k, v in sorted(unknown_type_keys.items())},
        "keyframes": {
            "KeyFrameDouble": kf_double_count,
            "KeyFrameColor": kf_color_count,
            "KeyedObject": keyed_object_count,
            "KeyedProperty": keyed_property_count,
            "double_samples": kf_double_samples,
        },
        "warnings": warnings,
        "supported": {
            "header": True,
            "toc": True,
            "object_stream": stream_error is None,
            "artboard_metadata": True,
            "linear_animation_metadata": True,
            "state_machine_names": True,
            "linear_keyframe_scaffold": True,
            "scene_rendering": False,
            "skeletal_animation": False,
            "state_machine_evaluation": False,
        },
        "unsupported_scope": [
            "scene graph rasterization / vector shape drawing",
            "bones, meshes, skinning, IK/constraints, clipping",
            "state machine evaluation, blend states, transitions, events",
            "audio, scripts, view models, data binding",
            "full keyed timeline evaluation (requires rive-cpp FFI)",
        ],
    })
    return result


def parse_riv_file(path: str | Path, strict: bool = False) -> dict:
    return parse_riv(Path(path).read_bytes(), strict=strict)


# ---------------------------------------------------------------------------
# Linear keyframe IR scaffold (for a future Rive evaluator)
# ---------------------------------------------------------------------------

class RiveLinearKeyframe:
    """Minimal pointer-free keyframe record scaffold (mirrors the Rive scaffold)."""
    __slots__ = ("frame", "value", "interpolation_type")

    def __init__(self, frame: int, value: float, interpolation_type: int = 1):
        self.frame = int(frame)
        self.value = float(value)
        self.interpolation_type = int(interpolation_type)

    def as_tuple(self) -> tuple[int, float, int]:
        return (self.frame, self.value, self.interpolation_type)

    def to_dict(self) -> dict:
        return {"frame": self.frame, "value": self.value,
                "interpolation_type": self.interpolation_type}


def linear_keyframe_scaffold(parsed: dict) -> list[RiveLinearKeyframe]:
    """Return the parsed KeyFrameDouble samples as scaffold records (honest: samples only)."""
    kfs = (parsed.get("keyframes") or {}).get("double_samples") or []
    return [RiveLinearKeyframe(k.get("frame", 0), k.get("value", 0.0),
                               k.get("interpolationType", 1)) for k in kfs]


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: rive_ir.py <file.riv>")
        raise SystemExit(2)
    info = parse_riv_file(sys.argv[1])
    print(json.dumps(info, indent=2))
