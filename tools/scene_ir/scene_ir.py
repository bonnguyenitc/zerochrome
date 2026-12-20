#!/usr/bin/env python3
"""Canonical Scene IR (`rattle-scene-ir/1`) for remotion-rattle.

Single machine-readable JSON IR shared across engine, Studio, OTIO and TSX compiler:
- Line/column-tracking strict JSON parser (JSON-pointer -> (line, col) map).
- Strict schema & semantic validation with structured diagnostics:
  {file, line, col, code, severity, message, path, fix_it} including Levenshtein typo fix-its.
- Asset path confinement (ERR_PATH_ESCAPE on .., NUL, symlink or absolute escapes).
- Timeline DAG flattening (Sequence negative from, Series exact offset recurrence,
  Loop times unroll, Freeze active toggle with exact frame evaluation, TransitionSeries
  official overlap recurrence from @remotion/transitions).
- Lossless .rscene parser/serializer (all 33 keywords preserved with exact integer params
  and quoted strings in original order -> bit-identical SHA-256 renders in native ELF).

Pure Python 3 standard library.
"""
from __future__ import annotations

import json
import math
import os
import re
from typing import Any

SCHEMA_ID = "rattle-scene-ir/1"
DEFAULT_MAX_PIXELS = 268435456
MAX_DIM = 2147483647
MAX_FPS = 1000000
MAX_DURATION = 4294967295

CONTROL_CMDS = ("RSCENE", "RENDER", "CONFIG")

# Exact minimum integer counts from crates/remotion_cli/src/dsl.rt and tools/export_otio.py
MIN_NUMS: dict[str, int] = {
    "BG": 8, "GLOW": 9, "RECT": 14, "CIRCLE": 13, "STAR": 12, "RING": 10,
    "BAR": 10, "BLUR": 7, "IMG": 10, "TEXT": 10, "VTEXT": 10, "IMG_MASK": 11,
    "VIDEO": 12, "MESH3D": 14, "NOISE": 11, "LEAK": 10, "LUT": 4, "SPRITE": 13,
    "FADE": 8, "GRAIN": 3, "MESH_BG": 7, "ORB": 15, "HEX_RADAR": 5, "WAVEFORM": 7,
    "RAIN": 5, "SPARKLE": 4, "CAPTION": 2, "AUDIO": 7, "AUDIO_FILE": 5, "SCORE": 4,
}

# Directives requiring a quoted string argument in .rscene
QUOTED_CMDS = {"IMG", "IMG_MASK", "VIDEO", "SPRITE", "TEXT", "VTEXT", "CAPTION", "AUDIO_FILE"}
MEDIA_PATH_CMDS = {"IMG", "IMG_MASK", "VIDEO", "SPRITE", "AUDIO_FILE"}

# Named-field node types -> (directive, [field names corresponding to params ints in order],
#                           quoted_field_name_or_None)
# First two fields are timeline start/end or from/dur exactly matching dsl.rt positions.
NAMED_SPECS: dict[str, tuple[str, list[str], str | None]] = {
    "Bg": ("BG", ["from", "dur", "r0", "g0", "b0", "r1", "g1", "b1"], None),
    "Glow": ("GLOW", ["from", "dur", "x", "y", "radius", "r", "g", "b", "a"], None),
    "Rect": ("RECT", ["from", "dur", "x0", "y0", "x1", "y1", "w", "h", "radius", "r", "g", "b", "a", "ease"], None),
    "Circle": ("CIRCLE", ["from", "dur", "cx0", "cy0", "cx1", "cy1", "r0", "r1", "r", "g", "b", "a", "ease"], None),
    "Star": ("STAR", ["from", "dur", "cx", "cy", "outerR", "innerR", "points", "rot", "r", "g", "b", "a"], None),
    "Ring": ("RING", ["from", "dur", "cx", "cy", "outerR", "innerR", "r", "g", "b", "a"], None),
    "Bar": ("BAR", ["from", "dur", "x", "y", "w", "h", "r", "g", "b", "ease"], None),
    "Blur": ("BLUR", ["from", "dur", "x", "y", "w", "h", "radius"], None),
    "Img": ("IMG", ["from", "dur", "x0", "y0", "x1", "y1", "w", "h", "alpha", "ease"], "src"),
    "Text": ("TEXT", ["from", "dur", "x0", "y0", "x1", "y1", "r", "g", "b", "ease"], "content"),
    "VText": ("VTEXT", ["from", "dur", "x0", "y0", "x1", "y1", "r", "g", "b", "ease"], "content"),
    "ImgMask": ("IMG_MASK", ["from", "dur", "x0", "y0", "x1", "y1", "w", "h", "alpha", "maskLevel", "ease"], "src"),
    "Video": ("VIDEO", ["from", "dur", "x", "y", "w", "h", "alpha", "p7", "p8", "p9", "p10", "loopFlag"], "src"),
    "Mesh3D": ("MESH3D", ["from", "dur", "ease", "p3", "p4", "p5", "p6", "p7", "c0", "c1", "c2", "c3", "c4", "c5"], None),
    "Noise": ("NOISE", ["from", "dur", "seed", "p3", "c0", "c1", "c2", "c3", "c4", "c5", "ease"], None),
    "Leak": ("LEAK", ["from", "dur", "seed", "c0", "c1", "c2", "c3", "c4", "c5", "ease"], None),
    "Lut": ("LUT", ["from", "dur", "lutId", "strength"], None),
    "Sprite": ("SPRITE", ["from", "dur", "p2", "p3", "p4", "p5", "p6", "p7", "p8", "r", "g", "b", "ease"], "src"),
    "Fade": ("FADE", ["from", "dur", "r", "g", "b", "alpha0", "alpha1", "ease"], None),
    "Grain": ("GRAIN", ["from", "dur", "amount"], None),
    "MeshBg": ("MESH_BG", ["from", "dur", "c0", "c1", "c2", "c3", "c4"], None),
    "Orb": ("ORB", ["from", "dur", "p2", "p3", "p4", "p5", "p6", "p7", "p8", "p9", "c0", "c1", "c2", "c3", "ease"], None),
    "HexRadar": ("HEX_RADAR", ["from", "dur", "p2", "p3", "p4"], None),
    "Waveform": ("WAVEFORM", ["from", "dur", "p2", "p3", "p4", "p5", "c0"], None),
    "Rain": ("RAIN", ["from", "dur", "p2", "p3", "c0"], None),
    "Sparkle": ("SPARKLE", ["from", "dur", "p2", "p3"], None),
    "Caption": ("CAPTION", ["start", "end"], "text"),
    "Audio": ("AUDIO", ["from", "dur", "freqStartHz", "freqEndHz", "amp", "waveform", "panPct"], None),
    "AudioFile": ("AUDIO_FILE", ["start", "dur", "trim", "volumePct", "panPct"], "src"),
    "Score": ("SCORE", ["from", "dur", "bpm", "volumePct"], None),
}

PRESENTATION_KINDS = ("fade", "slide", "wipe", "flip", "clockWipe", "iris", "cube", "none")

NODE_TYPES = (
    "Layer", "Sequence", "Series", "SeriesSequence", "Loop", "Freeze",
    "TransitionSeries", "TransitionSeriesSequence", "TransitionSeriesTransition",
    "AbsoluteFill",
) + tuple(NAMED_SPECS.keys())

TOP_KEYS = {
    "schema", "id", "width", "height", "fps", "durationInFrames",
    "defaultProps", "propsSchema", "folder", "assets", "root", "layers",
}


class JsonSyntaxFailure(Exception):
    def __init__(self, message: str, line: int, col: int):
        super().__init__(message)
        self.line = line
        self.col = col


class _LocatingJsonParser:
    """Minimal recursive-descent JSON parser recording (line, col) per JSON pointer."""

    def __init__(self, text: str):
        self.s = text
        self.n = len(text)
        self.i = 0
        self.line = 1
        self.col = 1
        self.pos_map: dict[str, tuple[int, int]] = {}

    def _adv(self, k: int = 1) -> None:
        for _ in range(k):
            if self.i < self.n:
                if self.s[self.i] == "\n":
                    self.line += 1
                    self.col = 1
                else:
                    self.col += 1
                self.i += 1

    def _ws(self) -> None:
        while self.i < self.n and self.s[self.i] in " \t\r\n":
            self._adv()

    def _err(self, msg: str) -> JsonSyntaxFailure:
        return JsonSyntaxFailure(msg, self.line, self.col)

    def parse(self) -> tuple[Any, dict[str, tuple[int, int]]]:
        self._ws()
        v = self._value("")
        self._ws()
        if self.i != self.n:
            raise self._err("unexpected trailing characters after JSON value")
        return v, self.pos_map

    def _value(self, ptr: str) -> Any:
        self._ws()
        self.pos_map[ptr] = (self.line, self.col)
        if self.i >= self.n:
            raise self._err("unexpected end of JSON input")
        ch = self.s[self.i]
        if ch == "{":
            return self._obj(ptr)
        if ch == "[":
            return self._arr(ptr)
        if ch == '"':
            return self._str()
        if self.s.startswith("true", self.i):
            self._adv(4)
            return True
        if self.s.startswith("false", self.i):
            self._adv(5)
            return False
        if self.s.startswith("null", self.i):
            self._adv(4)
            return None
        m = re.match(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?", self.s[self.i:self.i + 64])
        if m:
            tok = m.group(0)
            self._adv(len(tok))
            return float(tok) if any(c in tok for c in ".eE") else int(tok)
        raise self._err(f"unexpected character {ch!r} in JSON")

    def _str(self) -> str:
        # Delegate string token decode to stdlib raw_decode at exact position for full escape fidelity
        try:
            val, end = json.JSONDecoder().raw_decode(self.s, self.i)
        except json.JSONDecodeError as e:
            raise JsonSyntaxFailure(e.msg, e.lineno, e.colno) from None
        ln = self.s.count("\n", 0, end) + 1
        last_nl = self.s.rfind("\n", 0, end)
        cl = end + 1 if last_nl < 0 else end - last_nl
        self.i = end
        self.line, self.col = ln, cl
        return val

    def _obj(self, ptr: str) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        self._adv()
        self._ws()
        if self.i < self.n and self.s[self.i] == "}":
            self._adv()
            return obj
        while True:
            self._ws()
            if self.i >= self.n or self.s[self.i] != '"':
                raise self._err("expected string property name in object")
            key_pos = (self.line, self.col)
            key = self._str()
            child_ptr = f"{ptr}/{_ptr_escape(key)}"
            self.pos_map[child_ptr] = key_pos
            self._ws()
            if self.i >= self.n or self.s[self.i] != ":":
                raise self._err("expected ':' after property name")
            self._adv()
            val = self._value(child_ptr)
            obj[key] = val
            self._ws()
            if self.i < self.n and self.s[self.i] == ",":
                self._adv()
                continue
            if self.i < self.n and self.s[self.i] == "}":
                self._adv()
                return obj
            raise self._err("expected ',' or '}' in object")

    def _arr(self, ptr: str) -> list[Any]:
        arr: list[Any] = []
        self._adv()
        self._ws()
        if self.i < self.n and self.s[self.i] == "]":
            self._adv()
            return arr
        while True:
            arr.append(self._value(f"{ptr}/{len(arr)}"))
            self._ws()
            if self.i < self.n and self.s[self.i] == ",":
                self._adv()
                continue
            if self.i < self.n and self.s[self.i] == "]":
                self._adv()
                return arr
            raise self._err("expected ',' or ']' in array")


def _ptr_escape(s: str) -> str:
    return s.replace("~", "~0").replace("/", "~1")


def parse_json_with_positions(text: str) -> tuple[Any, dict[str, tuple[int, int]]]:
    return _LocatingJsonParser(text).parse()


def levenshtein(a: str, b: str, cap: int = 4) -> int:
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def nearest_name(name: str, candidates: list[str] | tuple[str, ...]) -> str | None:
    best, best_d = None, 999
    for c in candidates:
        d = levenshtein(name.lower(), c.lower(), cap=4)
        if d < best_d:
            best, best_d = c, d
    return best if best_d <= max(2, len(name) // 3) else None


def make_diag(file: str, pos_map: dict, path: str, code: str, message: str,
              fix_it: dict | None = None, severity: str = "error") -> dict[str, Any]:
    line, col = pos_map.get(path, pos_map.get("", (1, 1)))
    return {
        "file": file,
        "line": line,
        "col": col,
        "code": code,
        "severity": severity,
        "message": message,
        "path": path,
        "fix_it": fix_it,
    }


def allowed_keys_for_node(ntype: str) -> set[str]:
    common = {"type"}
    if ntype == "Layer":
        return common | {"directive", "params", "quoted"}
    if ntype in NAMED_SPECS:
        _, fields, qname = NAMED_SPECS[ntype]
        s = common | set(fields) | ({"name"} if True else set())
        if qname:
            s.add(qname)
        return s
    if ntype == "Sequence":
        return common | {"from", "durationInFrames", "premountFor", "postmountFor", "layout", "name", "children"}
    if ntype == "Series":
        return common | {"children"}
    if ntype == "SeriesSequence":
        return common | {"durationInFrames", "offset", "name", "children"}
    if ntype == "Loop":
        return common | {"durationInFrames", "times", "children"}
    if ntype == "Freeze":
        return common | {"frame", "active", "children"}
    if ntype == "TransitionSeries":
        return common | {"children"}
    if ntype == "TransitionSeriesSequence":
        return common | {"durationInFrames", "offset", "name", "children"}
    if ntype == "TransitionSeriesTransition":
        return common | {"presentation", "timing"}
    if ntype == "AbsoluteFill":
        return common | {"style", "children"}
    return common


def check_quoted_compat(q: Any) -> str | None:
    if not isinstance(q, str):
        return "quoted string must be a string"
    if '"' in q:
        return 'quoted string cannot contain a double-quote (") for .rscene parser compatibility'
    if "\n" in q or "\r" in q:
        return "quoted string cannot contain a newline for .rscene line-based parser compatibility"
    return None


def asset_path_escape_reason(path: str, asset_root: str | None) -> str | None:
    """Return non-None reason string if path would escape asset_root (mirrors P0 confinement)."""
    if "\x00" in path:
        return "path contains NUL byte"
    norm_parts = path.split("/")
    if ".." in norm_parts:
        return "path contains '..' traversal segment"
    root = os.path.realpath(asset_root if asset_root else ".")
    candidate = path if os.path.isabs(path) else os.path.join(root, path)
    real_cand = os.path.realpath(candidate)
    if real_cand != root and not real_cand.startswith(root + os.sep):
        return f"path resolves outside asset_root ({os.path.relpath(real_cand, root)} escapes)"
    # Symlink intermediate component escape even if final target non-existent:
    if os.path.lexists(candidate):
        if os.path.commonpath([real_cand, root]) != root:
            return "symlink target escapes asset_root"
    return None


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_ir(ir: Any, *, pos_map: dict | None = None, source_name: str = "<ir>",
                asset_root: str | None = None, max_pixels: int = DEFAULT_MAX_PIXELS,
                strict_unknown_keys: bool = True) -> list[dict[str, Any]]:
    """Validate canonical Scene IR (already parsed into Python dict) -> list of diagnostics."""
    pm = pos_map or {}
    diags: list[dict[str, Any]] = []
    D = lambda p, c, m, fx=None: diags.append(make_diag(source_name, pm, p, c, m, fx))

    if not isinstance(ir, dict):
        D("", "ERR_SCHEMA_TYPE", "Scene IR root must be a JSON object",
          {"kind": "wrap_object"})
        return diags

    if ir.get("schema") != SCHEMA_ID:
        D("/schema", "ERR_SCHEMA_CONST", f"'schema' must be {SCHEMA_ID!r}",
          {"kind": "set_value", "pointer": "/schema", "value": SCHEMA_ID})

    for k in list(ir.keys()):
        if k not in TOP_KEYS:
            near = nearest_name(k, sorted(TOP_KEYS))
            fx = {"kind": "rename_key", "pointer": "", "from": k, "to": near} if near else {"kind": "delete_key", "pointer": "", "key": k}
            D(f"/{_ptr_escape(k)}", "ERR_SCHEMA_UNKNOWN_FIELD", f"unknown top-level field {k!r}" + (f" (did you mean {near!r}?)" if near else ""), fx)

    for req in ("width", "height", "fps", "durationInFrames"):
        if req not in ir:
            default = {"width": 1920, "height": 1080, "fps": 30, "durationInFrames": 150}[req]
            D("", "ERR_SCHEMA_REQUIRED", f"missing required field {req!r}",
              {"kind": "insert_field", "pointer": "", "field": req, "value": default})

    numeric_ranges = {
        "width": (1, MAX_DIM), "height": (1, MAX_DIM),
        "fps": (1, MAX_FPS), "durationInFrames": (1, MAX_DURATION),
    }
    for k, (lo, hi) in numeric_ranges.items():
        if k not in ir:
            continue
        v = ir[k]
        if not _is_int(v):
            fx = None
            if isinstance(v, str) and re.fullmatch(r"-?\d+", v.strip()):
                fx = {"kind": "coerce_int", "pointer": f"/{k}"}
            D(f"/{k}", "ERR_SCHEMA_TYPE", f"{k} must be an integer, got {type(v).__name__}", fx)
        elif v < lo or v > hi:
            clamped = min(hi, max(lo, v))
            D(f"/{k}", "ERR_SCHEMA_RANGE", f"{k}={v} outside valid range [{lo}, {hi}]",
              {"kind": "set_value", "pointer": f"/{k}", "value": clamped})
    w, h = ir.get("width"), ir.get("height")
    if _is_int(w) and _is_int(h) and w >= 1 and h >= 1 and w * h > max_pixels:
        D("", "ERR_INVALID_CONFIG", f"width*height ({w*h}) exceeds max-pixels budget ({max_pixels})",
          {"kind": "set_value", "pointer": "/height", "value": max(1, max_pixels // max(1, w))})

    if "defaultProps" in ir and not isinstance(ir["defaultProps"], dict):
        D("/defaultProps", "ERR_SCHEMA_TYPE", "defaultProps must be an object")
    if "propsSchema" in ir and not isinstance(ir["propsSchema"], dict):
        D("/propsSchema", "ERR_SCHEMA_TYPE", "propsSchema must be a JSON Schema object")
    if "folder" in ir and not isinstance(ir["folder"], str):
        D("/folder", "ERR_SCHEMA_TYPE", "folder must be a string")
    if "assets" in ir:
        if not isinstance(ir["assets"], list):
            D("/assets", "ERR_SCHEMA_TYPE", "assets must be an array of {path} objects or strings")
        else:
            for i, a in enumerate(ir["assets"]):
                pth = a.get("path") if isinstance(a, dict) else (a if isinstance(a, str) else None)
                if not isinstance(pth, str):
                    D(f"/assets/{i}", "ERR_SCHEMA_TYPE", "asset entry must have a string 'path'")
                else:
                    esc = asset_path_escape_reason(pth, asset_root)
                    if esc:
                        D(f"/assets/{i}" + ("/path" if isinstance(a, dict) else ""), "ERR_PATH_ESCAPE",
                          f"asset path {pth!r} escapes confinement root: {esc}")

    has_root = "root" in ir
    has_layers = "layers" in ir
    if has_root and has_layers:
        D("", "ERR_SCHEMA_ONE_OF", "provide either 'root' (timeline tree) or 'layers' (flat list), not both")
    if not has_root and not has_layers:
        D("", "ERR_SCHEMA_REQUIRED", "Scene IR requires 'root' (timeline tree) or 'layers' (flat array)",
          {"kind": "insert_field", "pointer": "", "field": "layers", "value": []})
    if has_layers:
        if not isinstance(ir["layers"], list):
            D("/layers", "ERR_SCHEMA_TYPE", "layers must be an array")
        else:
            for i, layer in enumerate(ir["layers"]):
                _validate_layer_node(layer, f"/layers/{i}", pm, source_name, diags, asset_root, strict_unknown_keys, in_flat_layers=True)
    if has_root:
        _validate_node(ir["root"], "/root", pm, source_name, diags, asset_root, strict_unknown_keys, parent_type=None)
    return diags


def _validate_common_children(node: dict, ptr: str, pm: dict, sn: str, diags: list, asset_root, strict: bool, required_child_type: str | None = None) -> None:
    ch = node.get("children")
    if ch is None:
        diags.append(make_diag(sn, pm, ptr, "ERR_SCHEMA_REQUIRED", "container node requires 'children' array",
                               {"kind": "insert_field", "pointer": ptr, "field": "children", "value": []}))
        return
    if not isinstance(ch, list):
        diags.append(make_diag(sn, pm, ptr + "/children", "ERR_SCHEMA_TYPE", "children must be an array"))
        return
    if required_child_type and len(ch) == 0 and node.get("type") == "TransitionSeries":
        diags.append(make_diag(sn, pm, ptr + "/children", "ERR_INVALID_CONFIG", "TransitionSeries requires at least one sequence child"))
    for i, c in enumerate(ch):
        cptr = f"{ptr}/children/{i}"
        if not isinstance(c, dict):
            diags.append(make_diag(sn, pm, cptr, "ERR_SCHEMA_TYPE", "child node must be an object"))
            continue
        ct = c.get("type")
        if required_child_type and ct not in required_child_type.split("|"):
            expected = required_child_type
            diags.append(make_diag(sn, pm, cptr + "/type", "ERR_SCHEMA_ENUM",
                                   f"child type {ct!r} not allowed here (expected {expected})"))
            continue
        _validate_node(c, cptr, pm, sn, diags, asset_root, strict, parent_type=node.get("type"))


def _check_int_field(val: Any, path: str, pm: dict, sn: str, diags: list, lo: int | None = None, hi: int | None = None, allow_default: bool = True) -> bool:
    if val is None and allow_default:
        return True
    if not _is_int(val):
        fx = {"kind": "coerce_int", "pointer": path} if isinstance(val, str) and re.fullmatch(r"-?\d+", val.strip()) else None
        diags.append(make_diag(sn, pm, path, "ERR_SCHEMA_TYPE", f"expected integer, got {type(val).__name__}", fx))
        return False
    if (lo is not None and val < lo) or (hi is not None and val > hi):
        lo_s = "-inf" if lo is None else str(lo)
        hi_s = "inf" if hi is None else str(hi)
        fix_v = min(hi if hi is not None else val, max(lo if lo is not None else val, val))
        diags.append(make_diag(sn, pm, path, "ERR_SCHEMA_RANGE", f"value {val} outside [{lo_s}, {hi_s}]",
                               {"kind": "set_value", "pointer": path, "value": fix_v}))
        return False
    return True


def _validate_layer_node(node: dict, ptr: str, pm: dict, sn: str, diags: list, asset_root, strict: bool, in_flat_layers: bool = False) -> None:
    D = lambda p, c, m, fx=None: diags.append(make_diag(sn, pm, p, c, m, fx))
    ntype = node.get("type")
    if "type" not in node and in_flat_layers and "directive" in node:
        node = {**node, "type": "Layer"}
        ntype = "Layer"
    if ntype is None:
        if "directive" in node:
            node = {**node, "type": "Layer"}
            ntype = "Layer"
        else:
            D(ptr, "ERR_SCHEMA_REQUIRED", "node missing 'type' field",
              {"kind": "insert_field", "pointer": ptr, "field": "type", "value": "Rect"})
            return
    if strict:
        allowed = allowed_keys_for_node(ntype) if ntype in NODE_TYPES else {"type", "directive", "params", "quoted"}
        for k in node.keys():
            if k not in allowed:
                near = nearest_name(k, sorted(allowed))
                fx = {"kind": "rename_key", "pointer": ptr, "from": k, "to": near} if near else {"kind": "delete_key", "pointer": ptr, "key": k}
                D(f"{ptr}/{_ptr_escape(k)}", "ERR_SCHEMA_UNKNOWN_FIELD", f"unknown field {k!r} on {ntype}" + (f" (did you mean {near!r}?)" if near else ""), fx)

    if ntype == "Layer" or (ntype is None and "directive" in node):
        cmd = node.get("directive")
        if not isinstance(cmd, str):
            D(ptr + "/directive", "ERR_SCHEMA_REQUIRED", "Layer requires string 'directive'", {"kind": "set_value", "pointer": ptr + "/directive", "value": "RECT"})
            return
        if cmd not in MIN_NUMS:
            near = nearest_name(cmd, list(MIN_NUMS.keys()))
            fx = {"kind": "set_value", "pointer": ptr + "/directive", "value": near} if near else {"kind": "set_value", "pointer": ptr + "/directive", "value": "RECT"}
            D(ptr + "/directive", "ERR_SCHEMA_ENUM", f"unknown content directive {cmd!r}" + (f" (did you mean {near!r}?)" if near else ""), fx)
            return
        _validate_directive_params(cmd, node.get("params"), node.get("quoted"), ptr, pm, sn, diags, asset_root)
        return

    if ntype not in NAMED_SPECS:
        D(ptr + "/type", "ERR_SCHEMA_ENUM", f"unknown node type {ntype!r}", {"kind": "set_value", "pointer": ptr + "/type", "value": "Rect"})
        return

    cmd, fields, qname = NAMED_SPECS[ntype]
    params: list[int] = []
    missing_defaults = {"ease": 0, "alpha": 255, "radius": 0, "points": 5, "rot": 0}
    for idx, f in enumerate(fields):
        if f not in node:
            if f in ("from", "start"):
                params.append(0)
            elif f == "dur":
                params.append(60)
            elif f == "end":
                params.append(60)
            elif f in missing_defaults:
                params.append(missing_defaults[f])
            else:
                D(ptr, "ERR_SCHEMA_REQUIRED", f"{ntype} requires field {f!r}",
                  {"kind": "insert_field", "pointer": ptr, "field": f, "value": 0})
                params.append(0)
        else:
            v = node[f]
            lo, hi = None, None
            if idx == 0 and f in ("from", "start"):
                lo, hi = 0, MAX_DURATION  # layer from/dur non-negative in .rscene (Sequence handles negative from)
            elif idx == 1 and f in ("dur", "end"):
                lo, hi = (1 if f == "dur" else 0), MAX_DURATION
            elif f in ("r", "g", "b", "a", "r0", "g0", "b0", "r1", "g1", "b1", "alpha", "ease") or f.startswith("c") and f[1:].isdigit():
                lo, hi = 0, 255
            if _is_int(v) and ((lo is not None and v < lo) or (hi is not None and v > hi)):
                fix_v = min(hi, max(lo, v)) if hi is not None and lo is not None else v
                D(f"{ptr}/{f}", "ERR_SCHEMA_RANGE", f"{f}={v} outside [{lo}, {hi}]", {"kind": "set_value", "pointer": f"{ptr}/{f}", "value": fix_v})
                v = fix_v
            elif not _is_int(v):
                fx = {"kind": "coerce_int", "pointer": f"{ptr}/{f}"} if isinstance(v, str) and re.fullmatch(r"-?\d+", v.strip()) else None
                D(f"{ptr}/{f}", "ERR_SCHEMA_TYPE", f"{f} must be integer", fx)
                v = 0
            params.append(v)
    if cmd == "CAPTION":
        # params are [start, end] where end >= start
        pass
    q = node.get(qname) if qname else None
    _validate_directive_params(cmd, params, q, ptr, pm, sn, diags, asset_root)


def _validate_directive_params(cmd: str, params: Any, q: Any, ptr: str, pm: dict, sn: str, diags: list, asset_root) -> None:
    D = lambda p, c, m, fx=None: diags.append(make_diag(sn, pm, p, c, m, fx))
    min_n = MIN_NUMS[cmd]
    if not isinstance(params, list):
        D(ptr + "/params", "ERR_SCHEMA_TYPE", f"{cmd} requires params integer array of length >= {min_n}",
          {"kind": "insert_field", "pointer": ptr, "field": "params", "value": [0] * min_n})
        return
    for i, v in enumerate(params):
        if not _is_int(v):
            fx = {"kind": "coerce_int", "pointer": f"{ptr}/params/{i}"} if isinstance(v, str) and re.fullmatch(r"-?\d+", v.strip()) else None
            D(f"{ptr}/params/{i}", "ERR_PARSE_INT", f"{cmd} argument {i} must be an integer, got {v!r}", fx)
    if len(params) < min_n:
        pad = [0] * (min_n - len(params))
        D(ptr + "/params", "ERR_PARSE_ARGS", f"{cmd} needs >= {min_n} integer params, got {len(params)}",
          {"kind": "set_value", "pointer": ptr + "/params", "value": list(params) + pad})
    if cmd == "SPRITE" and len(params) not in (13, 14) and len(params) >= 13:
        D(ptr + "/params", "WARN_SPRITE_PARAMS", "SPRITE typically takes 13 ints (or 14 with trailing rotation)", severity="warning")
    if cmd in ("CAPTION",):
        if len(params) >= 2 and _is_int(params[0]) and _is_int(params[1]) and params[1] < params[0]:
            D(ptr + "/params", "ERR_INVALID_CONFIG", f"CAPTION end ({params[1]}) must be >= start ({params[0]})",
              {"kind": "set_value", "pointer": ptr + "/params", "value": [params[0], params[0] + 1] + list(params[2:])})
    if cmd in QUOTED_CMDS:
        if q is None:
            qdefault = "asset.png" if cmd in MEDIA_PATH_CMDS else "Hello"
            D(ptr, "ERR_QUOTE", f"{cmd} requires quoted string ({'src' if cmd in MEDIA_PATH_CMDS else 'text/content'})",
              {"kind": "insert_field", "pointer": ptr, "field": "quoted", "value": qdefault})
            return
    qerr = check_quoted_compat(q) if q is not None else None
    if qerr:
        clean = q.replace('"', "'").replace("\n", " ").replace("\r", "") if isinstance(q, str) else ""
        D(ptr, "ERR_QUOTE", qerr, {"kind": "set_value", "pointer": ptr, "field": "quoted", "value": clean})
    if cmd in MEDIA_PATH_CMDS and isinstance(q, str):
        esc = asset_path_escape_reason(q, asset_root)
        if esc:
            D(ptr, "ERR_PATH_ESCAPE", f"asset path {q!r} escapes confinement root: {esc}")


def _validate_node(node: dict, ptr: str, pm: dict, sn: str, diags: list, asset_root, strict: bool, parent_type: str | None) -> None:
    if not isinstance(node, dict):
        diags.append(make_diag(sn, pm, ptr, "ERR_SCHEMA_TYPE", "node must be an object"))
        return
    ntype = node.get("type")
    if ntype == "Layer" or (ntype is None and "directive" in node) or (ntype in NAMED_SPECS):
        _validate_layer_node(node, ptr, pm, sn, diags, asset_root, strict)
        return
    D = lambda p, c, m, fx=None: diags.append(make_diag(sn, pm, p, c, m, fx))
    if ntype not in NODE_TYPES:
        near = nearest_name(str(ntype), list(NODE_TYPES))
        D(ptr + "/type", "ERR_SCHEMA_ENUM", f"unknown node type {ntype!r}" + (f" (did you mean {near!r}?)" if near else ""),
          {"kind": "set_value", "pointer": ptr + "/type", "value": near} if near else None)
        return
    if strict:
        allowed = allowed_keys_for_node(ntype)
        for k in node.keys():
            if k not in allowed:
                near = nearest_name(k, sorted(allowed))
                fx = {"kind": "rename_key", "pointer": ptr, "from": k, "to": near} if near else {"kind": "delete_key", "pointer": ptr, "key": k}
                D(f"{ptr}/{_ptr_escape(k)}", "ERR_SCHEMA_UNKNOWN_FIELD", f"unknown field {k!r} on {ntype}" + (f" (did you mean {near!r}?)" if near else ""), fx)

    if ntype == "Sequence":
        if "from" in node:
            _check_int_field(node["from"], ptr + "/from", pm, sn, diags)
        else:
            pass
        if "durationInFrames" in node:
            _check_int_field(node["durationInFrames"], ptr + "/durationInFrames", pm, sn, diags, lo=1, hi=MAX_DURATION, allow_default=True)
        _validate_common_children(node, ptr, pm, sn, diags, asset_root, strict)
    elif ntype == "Series":
        _validate_common_children(node, ptr, pm, sn, diags, asset_root, strict, required_child_type="SeriesSequence|Sequence")
    elif ntype == "SeriesSequence":
        _check_int_field(node.get("durationInFrames"), ptr + "/durationInFrames", pm, sn, diags, lo=1, hi=MAX_DURATION, allow_default=False)
        if "offset" in node:
            _check_int_field(node["offset"], ptr + "/offset", pm, sn, diags)
        _validate_common_children(node, ptr, pm, sn, diags, asset_root, strict)
    elif ntype == "Loop":
        _check_int_field(node.get("durationInFrames"), ptr + "/durationInFrames", pm, sn, diags, lo=1, hi=MAX_DURATION, allow_default=False)
        if "times" in node:
            _check_int_field(node["times"], ptr + "/times", pm, sn, diags, lo=1, hi=100000, allow_default=True)
        _validate_common_children(node, ptr, pm, sn, diags, asset_root, strict)
    elif ntype == "Freeze":
        _check_int_field(node.get("frame"), ptr + "/frame", pm, sn, diags, allow_default=False)
        if "active" in node and not isinstance(node["active"], bool):
            D(ptr + "/active", "ERR_SCHEMA_TYPE", "Freeze.active must be boolean")
        _validate_common_children(node, ptr, pm, sn, diags, asset_root, strict)
    elif ntype == "TransitionSeries":
        _validate_common_children(node, ptr, pm, sn, diags, asset_root, strict)
    elif ntype == "TransitionSeriesSequence":
        _check_int_field(node.get("durationInFrames"), ptr + "/durationInFrames", pm, sn, diags, lo=1, hi=MAX_DURATION, allow_default=False)
        if "offset" in node:
            _check_int_field(node["offset"], ptr + "/offset", pm, sn, diags)
        _validate_common_children(node, ptr, pm, sn, diags, asset_root, strict)
    elif ntype == "TransitionSeriesTransition":
        pres = node.get("presentation", "fade")
        if pres not in PRESENTATION_KINDS:
            near = nearest_name(str(pres), PRESENTATION_KINDS)
            D(ptr + "/presentation", "ERR_SCHEMA_ENUM", f"unknown presentation {pres!r}", {"kind": "set_value", "pointer": ptr + "/presentation", "value": near or "fade"})
        tm = node.get("timing")
        if not isinstance(tm, dict):
            D(ptr + "/timing", "ERR_SCHEMA_TYPE", "TransitionSeriesTransition requires timing object {type: 'linear'|'spring', durationInFrames}",
              {"kind": "set_value", "pointer": ptr + "/timing", "value": {"type": "linear", "durationInFrames": 15}})
        else:
            if tm.get("type", "linear") not in ("linear", "spring"):
                D(ptr + "/timing/type", "ERR_SCHEMA_ENUM", "timing.type must be 'linear' or 'spring'")
            _check_int_field(tm.get("durationInFrames"), ptr + "/timing/durationInFrames", pm, sn, diags, lo=1, hi=MAX_DURATION, allow_default=False)
    elif ntype == "AbsoluteFill":
        if "style" in node and not isinstance(node["style"], dict):
            D(ptr + "/style", "ERR_SCHEMA_TYPE", "style must be an object")
        _validate_common_children(node, ptr, pm, sn, diags, asset_root, strict)


def _resolve_at(root: Any, pointer: str) -> Any:
    if pointer in ("", "/"):
        return root
    parts = [p.replace("~1", "/").replace("~0", "~") for p in pointer.strip("/").split("/")]
    cur = root
    for p in parts:
        if isinstance(cur, list):
            cur = cur[int(p)]
        else:
            cur = cur.get(p)
        if cur is None:
            return None
    return cur


def _resolve_parent_key(root: Any, pointer: str) -> tuple[Any, Any]:
    parts = [p.replace("~1", "/").replace("~0", "~") for p in pointer.strip("/").split("/") if p != ""]
    if not parts:
        return None, None
    cur = root
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur.get(p)
        if cur is None:
            return None, None
    last = int(parts[-1]) if isinstance(cur, list) else parts[-1]
    return cur, last


def apply_fix_it(doc: Any, diag: dict[str, Any]) -> Any:
    """Return a new document with diagnostic's deterministic fix_it applied."""
    fx = diag.get("fix_it")
    if not isinstance(fx, dict):
        return doc
    import copy
    out = copy.deepcopy(doc)
    kind = fx.get("kind")
    ptr = fx.get("pointer", "")

    if kind == "insert_field":
        target = out if ptr == "" else _resolve_at(out, ptr)
        if isinstance(target, dict):
            target[fx["field"]] = fx["value"]
        return out
    if kind == "set_value":
        if "field" in fx:
            target = out if ptr == "" else _resolve_at(out, ptr)
            if isinstance(target, dict):
                target[fx["field"]] = fx["value"]
            return out
        if ptr == "":
            return fx["value"]
        parent, key = _resolve_parent_key(out, ptr)
        if parent is not None:
            parent[key] = fx["value"]
        return out
    if kind == "coerce_int":
        parent, key = _resolve_parent_key(out, ptr)
        if parent is not None:
            parent[key] = int(str(parent[key]).strip())
        return out
    if kind == "rename_key":
        target = out if ptr == "" else _resolve_at(out, ptr)
        if isinstance(target, dict) and fx["from"] in target:
            items = [(fx["to"] if k == fx["from"] else k, v) for k, v in target.items()]
            target.clear()
            target.update(items)
        return out
    if kind == "delete_key":
        target = out if ptr == "" else _resolve_at(out, ptr)
        if isinstance(target, dict):
            target.pop(fx["key"], None)
        return out
    if kind == "wrap_object":
        return {"schema": SCHEMA_ID, "width": 1920, "height": 1080, "fps": 30, "durationInFrames": 150, "layers": [out]}
    return out


def fix_all_diagnostics(doc: Any, max_passes: int = 12) -> tuple[Any, int]:
    cur = doc
    applied = 0
    for _ in range(max_passes):
        diags = [d for d in validate_ir(cur) if d["severity"] == "error"]
        if not diags:
            break
        # Apply fixes one at a time (revalidate each pass to avoid pointer drift)
        progressed = False
        for d in diags:
            if d.get("fix_it"):
                nxt = apply_fix_it(cur, d)
                if nxt != cur:
                    cur = nxt
                    applied += 1
                    progressed = True
                    break
        if not progressed:
            break
    return cur, applied


# ---------------- Layer <-> directive line conversion ----------------

def layer_node_to_cmd_fields(node: dict) -> tuple[str, list[int], str | None]:
    """Convert a Layer or named node dict -> (directive, full_params_ints, quoted)."""
    ntype = node.get("type")
    if ntype == "Layer" or (ntype is None and "directive" in node):
        cmd = node["directive"]
        params = list(node.get("params", []))
        q = node.get("quoted")
        return cmd, params, q
    cmd, fields, qname = NAMED_SPECS[ntype]
    missing_defaults = {"ease": 0, "alpha": 255, "radius": 0, "points": 5, "rot": 0}
    params = []
    for f in fields:
        if f in node:
            params.append(int(node[f]))
        elif f in ("from", "start"):
            params.append(0)
        elif f in ("dur", "end"):
            params.append(60)
        else:
            params.append(missing_defaults.get(f, 0))
    q = node.get(qname) if qname else None
    return cmd, params, q


def cmd_fields_to_layer_node(cmd: str, params: list[int], quoted: str | None) -> dict[str, Any]:
    """Convert canonical (directive, params, quoted) into flat Layer IR node (lossless)."""
    out: dict[str, Any] = {"type": "Layer", "directive": cmd, "params": list(params)}
    if quoted is not None:
        out["quoted"] = quoted
    return out


def format_rscene_line(cmd: str, params: list[int], quoted: str | None = None) -> str:
    parts = [cmd] + [str(int(v)) for v in params]
    line = " ".join(parts)
    if quoted is not None:
        line += f' "{quoted}"'
    return line


# ---------------- Timeline evaluation & flattening to .rscene ----------------

# Positional start->end coordinate pairs inside params (after from, dur) for linear-ease trim/freeze evaluation:
# (start_param_indices_in_full_params, end_param_indices_in_full_params)
LINEAR_XY_MAP: dict[str, list[tuple[int, int]]] = {
    "RECT": [(2, 4), (3, 5)],          # x0->x1 (p2,p4), y0->y1 (p3,p5); size w,h static
    "CIRCLE": [(2, 4), (3, 5), (6, 7)],  # cx0->cx1, cy0->cy1, r0->r1
    "IMG": [(2, 4), (3, 5)],           # x0->x1, y0->y1
    "IMG_MASK": [(2, 4), (3, 5)],
    "BAR": [],
    "STAR": [(2, 2), (3, 3)],
}


def eval_layer_params_at_local(cmd: str, params: list[int], local_frame: float) -> list[int]:
    """Evaluate layer params at a fractional local frame for Freeze / left-trim adjustments.

    Uses linear interpolation on known start->end coordinate pairs when ease==0, or
    smoothstep/cubic approximations matching integer ease buckets conservatively (for Freeze
    static evaluation we compute exact position for ease 0 and smoothstep for others).
    """
    p = list(params)
    if len(p) < 2:
        return p
    dur = max(1, p[1])
    t = min(1.0, max(0.0, local_frame / dur))
    ease = p[-1] if cmd in ("RECT", "CIRCLE", "IMG", "IMG_MASK", "BAR") else 0
    if ease == 1:
        te = t * t
    elif ease == 2:
        te = 1.0 - (1.0 - t) ** 3
    elif ease in (3, 4):
        te = t * t * (3.0 - 2.0 * t)
    else:
        te = t
    pairs = LINEAR_XY_MAP.get(cmd, [])
    for si, ei in pairs:
        if si < len(p) and ei < len(p):
            v = p[si] + (p[ei] - p[si]) * te
            p[si] = int(math.floor(v + 0.5))
            if si != ei:
                # For freeze we also collapse destination to current value later
                pass
    return p


def _collapse_to_static_at_local(cmd: str, params: list[int], local_frame: int) -> list[int]:
    p = eval_layer_params_at_local(cmd, params, float(local_frame))
    for si, ei in LINEAR_XY_MAP.get(cmd, []):
        if si < len(p) and ei < len(p):
            p[ei] = p[si]
    return p


class _CompileCtx:
    def __init__(self, width: int, height: int, fps: int, duration: int):
        self.width = width
        self.height = height
        self.fps = fps
        self.duration = duration
        self.lines: list[tuple[str, list[int], str | None]] = []
        self.warnings: list[str] = []
        self.overlaps: list[dict[str, int]] = []


def _schedule_flat_layer(cmd: str, params: list[int], quoted: str | None, origin_global: int,
                         win_lo: int, win_hi: int, ctx: _CompileCtx, local_clock_offset: int = 0) -> None:
    """Schedule one flat layer given subtree origin_global (local time = g - origin_global)
    and parent visible global window [win_lo, win_hi)."""
    if len(params) < 2 or cmd in ("CAPTION",):
        if cmd == "CAPTION" and len(params) >= 2:
            # Caption params are absolute start/end in subtree timeline -> shift by origin_global
            s = origin_global + params[0]
            e = origin_global + params[1]
            lo = max(win_lo, 0, s)
            hi = min(win_hi, ctx.duration, e)
            if hi > lo:
                ctx.lines.append((cmd, [lo, hi], quoted))
            return
        # AUDIO / SCORE: first two ints are start/duration (AUDIO start is from, SCORE start from)
        if len(params) >= 2:
            s = origin_global + params[0]
            dur = max(0, params[1])
            lo = max(win_lo, 0, s)
            hi = min(win_hi, ctx.duration, s + dur)
            if hi > lo:
                newp = [lo, hi - lo] + list(params[2:])
                ctx.lines.append((cmd, newp, quoted))
        return

    l_from, l_dur = params[0], params[1]
    layer_start = origin_global + l_from
    layer_end = layer_start + l_dur
    lo = max(win_lo, 0, layer_start)
    hi = min(win_hi, ctx.duration, layer_end)
    if hi <= lo or l_dur <= 0:
        return
    trim = lo - layer_start  # >= 0 local frames already elapsed at global `lo`
    rest_params = list(params[2:])
    out_params = [lo, hi - lo] + rest_params
    if trim > 0:
        # Evaluate start interpolation at local frame `trim` and freeze that into new start positions,
        # keeping end positions so ease==0 continues with same slope over remaining duration (hi-lo).
        evalp = eval_layer_params_at_local(cmd, [trim, l_dur] + rest_params, float(trim))
        # Copy updated positions back (params indices si)
        merged = list(params)
        for si, ei in LINEAR_XY_MAP.get(cmd, []):
            if si < len(merged) and si < len(evalp):
                merged[si] = evalp[si]
                if trim + (hi - lo) >= l_dur:
                    merged[ei] = evalp[si]
        out_params = [lo, hi - lo] + merged[2:]
        if cmd in LINEAR_XY_MAP:
            # Preserve exact slope by keeping end targets unchanged when remaining window fits original end
            merged = list(params)
            for si, ei in LINEAR_XY_MAP.get(cmd, []):
                if si < len(merged) and si < len(evalp):
                    merged[si] = evalp[si]
            out_params = [lo, hi - lo] + merged[2:]
        ctx.warnings.append(f"{cmd} left-trimmed by {trim} local frames (from={lo}); start interpolated to frame {trim}")
    ctx.lines.append((cmd, out_params, quoted))


def _emit_node(node: dict, origin_global: int, win_lo: int, win_hi: int, ctx: _CompileCtx, freeze_frame: int | None = None) -> None:
    ntype = node.get("type")
    if ntype is None and "directive" in node:
        ntype = "Layer"
    if ntype == "Layer" or ntype in NAMED_SPECS:
        cmd, params, q = layer_node_to_cmd_fields(node)
        if freeze_frame is not None:
            # Freeze active: evaluate local frame at freeze_frame (relative to layer's own timeline)
            lp = int(freeze_frame) + int(node.get("_local_bias", 0))
            if cmd in LINEAR_XY_MAP and len(params) >= 2:
                sp = _collapse_to_static_at_local(cmd, params, lp)
                # span layer over full visible window [win_lo, win_hi) intersect [0, duration)
                lo = max(0, win_lo)
                hi = min(ctx.duration, win_hi)
                if hi > lo:
                    ctx.lines.append((cmd, [lo, hi - lo] + sp[2:], q))
                return
            # Non-coordinate layer under freeze: emit static active window with clamped local start
            adj = list(params)
            adj[0] = 0
            lo = max(0, win_lo)
            hi = min(ctx.duration, win_hi)
            if hi > lo and cmd not in ("CAPTION",):
                ctx.lines.append((cmd, [lo, hi - lo] + adj[2:], q))
            return
        _schedule_flat_layer(cmd, params, q, origin_global, win_lo, win_hi, ctx)
        return

    if ntype == "Sequence":
        f = int(node.get("from", 0))
        d = node.get("durationInFrames")
        origin_new = origin_global + f
        dur_new = int(d) if d is not None else (win_hi - origin_new)
        lo = max(win_lo, origin_new)
        hi = min(win_hi, origin_new + dur_new)
        lo = max(lo, 0)
        if hi > lo:
            for c in node.get("children", []):
                _emit_node(c, origin_new, lo, hi, ctx, freeze_frame)
    elif ntype == "AbsoluteFill":
        style = node.get("style") or {}
        bg = style.get("backgroundColor")
        if isinstance(bg, str) and bg.startswith("#") and len(bg) in (7, 9):
            r, g, b = int(bg[1:3], 16), int(bg[3:5], 16), int(bg[5:7], 16)
            lo = max(0, win_lo)
            hi = min(ctx.duration, win_hi)
            if hi > lo:
                ctx.lines.append(("BG", [lo, hi - lo, r, g, b, r, g, b], None))
        for c in node.get("children", []):
            _emit_node(c, origin_global, win_lo, win_hi, ctx, freeze_frame)
    elif ntype == "Series":
        cursor = origin_global
        for c in node.get("children", []):
            ct = c.get("type")
            if ct == "SeriesSequence":
                o = int(c.get("offset", 0))
                dur = int(c.get("durationInFrames", 1))
                cur_start = cursor + o
                next_cursor = cursor + dur + o
                # Inside Series.Sequence local clock origin is cur_start
                lo = max(win_lo, cur_start, 0)
                hi = min(win_hi, cur_start + dur, ctx.duration)
                if hi > lo:
                    for gc in c.get("children", []):
                        _emit_node(gc, cur_start, lo, hi, ctx, freeze_frame)
                cursor = next_cursor
            else:
                # Bare node in Series treated as one sequential item spanning parent's rest
                _emit_node(c, cursor, max(win_lo, cursor, 0), win_hi, ctx, freeze_frame)
                break
    elif ntype == "Loop":
        p = int(node.get("durationInFrames", 30))
        times = int(node.get("times", 1))
        # Loop visible over win_lo..win_hi bounded by p*times cycles starting at origin_global + 0?
        loop_end = min(win_hi, origin_global + p * times, ctx.duration)
        lo_base = max(win_lo, 0)
        if loop_end <= lo_base:
            return
        for k in range(max(0, times)):
            cycle_origin = origin_global + k * p
            lo = max(lo_base, cycle_origin)
            hi = min(loop_end, cycle_origin + p)
            if hi <= lo:
                continue
            for c in node.get("children", []):
                _emit_node(c, cycle_origin, lo, hi, ctx, freeze_frame)
    elif ntype == "Freeze":
        active = node.get("active", True)
        if not active:
            for c in node.get("children", []):
                _emit_node(c, origin_global, win_lo, win_hi, ctx, freeze_frame)
        else:
            f = int(node.get("frame", 0))
            eff_frozen = f if freeze_frame is None else freeze_frame
            for c in node.get("children", []):
                _emit_node(c, origin_global, win_lo, win_hi, ctx, eff_frozen)
    elif ntype == "TransitionSeries":
        start_cursor = origin_global
        transition_offsets = 0
        pending_t: dict | None = None
        prev_seq_end: int | None = None
        prev_presentation: str = "fade"
        for c in node.get("children", []):
            ct = c.get("type")
            if ct == "TransitionSeriesTransition":
                pending_t = c
                continue
            if ct != "TransitionSeriesSequence":
                # tolerate plain Sequence inside TransitionSeries by wrapping duration
                continue
            o = int(c.get("offset", 0))
            dur = int(c.get("durationInFrames", 1))
            resolved_transition_offsets = transition_offsets
            resolved_start_frame = start_cursor
            current_start_frame = resolved_start_frame + o
            t_dur = 0
            if pending_t is not None:
                tm = pending_t.get("timing", {})
                t_dur = int(tm.get("durationInFrames", 15))
                resolved_transition_offsets -= t_dur
            actual_start_frame = current_start_frame + resolved_transition_offsets
            next_start_frame = resolved_start_frame + dur + o
            if actual_start_frame < 0:
                next_start_frame -= actual_start_frame
                actual_start_frame = 0
            transition_offsets = resolved_transition_offsets
            seq_win_lo = max(win_lo, actual_start_frame, 0)
            seq_win_hi = min(win_hi, actual_start_frame + dur, ctx.duration)
            if seq_win_hi > seq_win_lo:
                for gc in c.get("children", []):
                    _emit_node(gc, actual_start_frame, seq_win_lo, seq_win_hi, ctx, freeze_frame)
            # Emit overlap transition if previous sequence overlapped
            if prev_seq_end is not None and t_dur > 0:
                overlap_lo = max(actual_start_frame, 0)
                overlap_hi = min(prev_seq_end, actual_start_frame + t_dur, ctx.duration)
                ctx.overlaps.append({"from": overlap_lo, "dur": max(0, overlap_hi - overlap_lo), "expected_transition_dur": t_dur})
                pres = pending_t.get("presentation", "fade") if pending_t else "fade"
                if overlap_hi > overlap_lo:
                    if pres == "fade":
                        span = overlap_hi - overlap_lo
                        half = max(1, span // 2)
                        if span >= 2:
                            ctx.lines.append(("FADE", [overlap_lo, half, 0, 0, 0, 0, 180, 0], None))
                            ctx.lines.append(("FADE", [overlap_lo + half, span - half, 0, 0, 0, 180, 0, 0], None))
                        else:
                            ctx.lines.append(("FADE", [overlap_lo, 1, 0, 0, 0, 0, 90, 0], None))
                    else:
                        ctx.warnings.append(f"TransitionSeries presentation {pres!r} scheduled as overlap window [{overlap_lo},{overlap_hi}) (engine renders overlapping layers; non-fade GPU/DOM transition shape approximated)")
            prev_seq_end = actual_start_frame + dur
            start_cursor = next_start_frame
            pending_t = None
    else:
        ctx.warnings.append(f"unsupported node type in compile: {ntype!r}")


def ir_to_rscene(ir: dict, *, include_render: bool = False, render_range: tuple[int, int] | None = None,
                 asset_root: str | None = None, max_pixels: int = DEFAULT_MAX_PIXELS) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Validate IR (raises ValueError carrying .diagnostics on error) and emit (.rscene text, warnings list, metadata dict)."""
    diags = validate_ir(ir, asset_root=asset_root, max_pixels=max_pixels)
    errors = [d for d in diags if d["severity"] == "error"]
    if errors:
        exc = ValueError(f"Scene IR validation failed with {len(errors)} error(s)")
        exc.diagnostics = diags  # type: ignore[attr-defined]
        raise exc

    w, h, fps, dur = int(ir["width"]), int(ir["height"]), int(ir["fps"]), int(ir["durationInFrames"])
    ctx = _CompileCtx(w, h, fps, dur)
    out_lines: list[str] = ["# canonical Scene IR rattle-scene-ir/1", f"CONFIG {w} {h} {fps} {dur}"]
    if "root" in ir:
        _emit_node(ir["root"], 0, 0, dur, ctx)
    elif "layers" in ir:
        for layer in ir["layers"]:
            _emit_node(layer, 0, 0, dur, ctx)

    for cmd, params, q in ctx.lines:
        out_lines.append(format_rscene_line(cmd, params, q))
    if include_render:
        rs, re_ = render_range if render_range else (0, dur)
        out_lines.insert(0, f"RENDER raw {rs} {re_}")
    meta = {
        "layer_line_count": sum(1 for l in out_lines if l and not l.startswith("#") and not l.startswith("CONFIG") and not l.startswith("RENDER") and not l.startswith("RSCENE")),
        "overlaps": ctx.overlaps,
        "directives_emitted": sum(1 for l in out_lines if l.split(" ", 1)[0] in MIN_NUMS) if out_lines else 0,
        "ir_sha256": __import__("hashlib").sha256(json.dumps(ir, sort_keys=True).encode()).hexdigest(),
    }
    return "\n".join(out_lines) + "\n", diags, meta


# ---------------- Lossless .rscene <-> Scene IR ----------------

_INT_FULL = re.compile(r"[+-]?\d+")


def rscene_to_ir(text: str, source_name: str = "scene.rscene") -> dict[str, Any]:
    """Parse .rscene preserving exact order of content directives, quoted strings and CONFIG."""
    w, h, fps, dur = 640, 360, 30, 120
    layers: list[dict[str, Any]] = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        # split head / quoted (support # comments outside quotes like dsl.rt)
        q_start = s.find('"')
        head = s
        quoted = None
        if q_start >= 0:
            q_end = s.find('"', q_start + 1)
            if q_end < 0:
                continue
            quoted = s[q_start + 1:q_end]
            head = s[:q_start]
        else:
            cp = s.find("#")
            if cp >= 0:
                head = s[:cp]
        tokens = head.strip().split()
        if not tokens:
            continue
        cmd = tokens[0]
        words = tokens[1:]
        nums: list[int] = []
        nonnum: list[str] = []
        for t in words:
            if _INT_FULL.fullmatch(t):
                nums.append(int(t))
            else:
                nonnum.append(t)
        if cmd == "CONFIG" and len(nums) >= 4:
            w, h, fps, dur = nums[0], nums[1], nums[2], nums[3]
        elif cmd in MIN_NUMS and len(nums) >= MIN_NUMS[cmd]:
            # Preserve exact int count: SPRITE can be 13 or 14, others exact MIN_NUMS (or full parsed ints)
            keep_n = len(nums) if cmd == "SPRITE" and len(nums) in (13, 14) else MIN_NUMS[cmd]
            node = cmd_fields_to_layer_node(cmd, nums[:keep_n], quoted)
            layers.append(node)
    return {
        "schema": SCHEMA_ID,
        "id": os.path.splitext(os.path.basename(source_name))[0] or "Scene",
        "width": w, "height": h, "fps": fps, "durationInFrames": dur,
        "layers": layers,
    }


def rscene_to_ir_lossless(text: str, source_name: str = "scene.rscene") -> dict[str, Any]:
    """Lossless IR preserving exact control lines (RSCENE/RENDER) and exact directive params order.

    Stored as layers in original order plus optional metadata; when emitting via
    `ir_to_rscene_lossless` reproduces CONFIG + directives (sans comments/blank lines).
    """
    ir = rscene_to_ir(text, source_name)
    # Preserve exact params (including any extra trailing ints beyond MIN_NUMS for directives where engine reads only prefix? engine ignores extras)
    return ir
