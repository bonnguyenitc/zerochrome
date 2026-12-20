#!/usr/bin/env python3
"""Composition registry, <Folder> hierarchy, <Still> targets, RootManifest and getRemotionEnvironment.

Implements blueprint Domain 1 requirements:
- Composition holds string `id`, dimensions/fps/duration invariants, `defaultProps`, JSON-Schema
  `propsSchema` (Zod-to-JSON-Schema contract), `<Folder>` path and `is_still` flag.
- <Still> registered as 1-frame image target (durationInFrames=1, isStill=True).
- select_composition merges defaultProps + inputProps, validates against propsSchema, and runs
  optional `calculateMetadata` hook to resolve dynamic dimensions/fps/duration.
- getRemotionEnvironment returns Remotion's exact 5-field shape.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Callable

MAX_DIM = 2147483647
MAX_FPS = 1000000
MAX_DURATION = 4294967295
DEFAULT_MAX_PIXELS = 268435456


def get_remotion_environment(mode: str = "native") -> dict[str, bool]:
    """Mirror official getRemotionEnvironment() 5-key return object."""
    m = (mode or "native").lower()
    return {
        "isStudio": m in ("studio", "studio-readonly", "studio_readonly"),
        "isRendering": m in ("rendering", "render", "lambda", "cloudrun"),
        "isPlayer": m in ("player", "<player>"),
        "isReadOnlyStudio": m in ("studio-readonly", "studio_readonly"),
        "isClientSideRendering": False,
    }


getRemotionEnvironment = get_remotion_environment


def validate_props_schema(props: Any, schema: dict | None, path: str = "$") -> list[str]:
    """Self-contained JSON Schema subset validator (types, required, properties, arrays, enums,
    numeric bounds, string patterns, color format, anyOf/oneOf). Returns list of error strings."""
    if not schema or not isinstance(schema, dict):
        return []
    errs: list[str] = []
    if "anyOf" in schema:
        if not any(not validate_props_schema(props, sub, path) for sub in schema["anyOf"]):
            errs.append(f"{path}: does not match any allowed anyOf schema")
    if "oneOf" in schema:
        matches = sum(1 for sub in schema["oneOf"] if not validate_props_schema(props, sub, path))
        if matches != 1:
            errs.append(f"{path}: matches {matches} oneOf schemas (expected exactly 1)")
    if "enum" in schema and props not in schema["enum"]:
        errs.append(f"{path}: value {props!r} not in enum {schema['enum']!r}")
    if "const" in schema and props != schema["const"]:
        errs.append(f"{path}: value {props!r} != const {schema['const']!r}")

    t = schema.get("type")
    if t:
        ok = True
        if t == "object":
            ok = isinstance(props, dict)
        elif t == "array":
            ok = isinstance(props, list)
        elif t == "string":
            ok = isinstance(props, str)
        elif t == "number":
            ok = isinstance(props, (int, float)) and not isinstance(props, bool)
        elif t == "integer":
            ok = isinstance(props, int) and not isinstance(props, bool)
        elif t == "boolean":
            ok = isinstance(props, bool)
        if not ok:
            return [f"{path}: expected type {t}, got {type(props).__name__}"]

    if isinstance(props, dict):
        for req in schema.get("required", []):
            if req not in props:
                errs.append(f"{path}.{req}: required property missing")
        props_def = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for k in props:
                if k not in props_def:
                    errs.append(f"{path}.{k}: additional property not allowed")
        for k, subschema in props_def.items():
            if k in props:
                errs.extend(validate_props_schema(props[k], subschema, f"{path}.{k}"))
    elif isinstance(props, list):
        if "minItems" in schema and len(props) < schema["minItems"]:
            errs.append(f"{path}: expected >= {schema['minItems']} items")
        if "maxItems" in schema and len(props) > schema["maxItems"]:
            errs.append(f"{path}: expected <= {schema['maxItems']} items")
        item_s = schema.get("items")
        if isinstance(item_s, dict):
            for i, v in enumerate(props):
                errs.extend(validate_props_schema(v, item_s, f"{path}[{i}]"))
    elif isinstance(props, str):
        if schema.get("format") == "color":
            if not (re.fullmatch(r"#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?([0-9a-fA-F]{2})?", props) or
                    re.fullmatch(r"(rgba?|hsla?)\([^)]+\)", props) or
                    props.lower() in ("red", "green", "blue", "white", "black", "transparent", "yellow", "cyan", "magenta", "orange", "purple")):
                errs.append(f"{path}: {props!r} is not a valid CSS/hex color (zColor)")
        if "pattern" in schema and not re.search(schema["pattern"], props):
            errs.append(f"{path}: string {props!r} does not match pattern {schema['pattern']!r}")
        if "minLength" in schema and len(props) < schema["minLength"]:
            errs.append(f"{path}: string shorter than minLength {schema['minLength']}")
    if isinstance(props, (int, float)) and not isinstance(props, bool):
        if "minimum" in schema and props < schema["minimum"]:
            errs.append(f"{path}: {props} < minimum {schema['minimum']}")
        if "maximum" in schema and props > schema["maximum"]:
            errs.append(f"{path}: {props} > maximum {schema['maximum']}")
    return errs


class CompositionRegistry:
    """Deterministic arena-backed-equivalent registry of compositions, stills, and folders."""

    def __init__(self, *, max_pixels: int = DEFAULT_MAX_PIXELS):
        self.max_pixels = int(max_pixels)
        self._entries: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._folders: list[str] = []  # canonical slash-separated folder paths in registration order

    def register_folder(self, name: str, parent: str | None = None) -> str:
        parts = [p for p in (name or "").split("/") if p]
        if not parts:
            raise ValueError("Folder name must be non-empty")
        clean = "/".join(parts)
        path = f"{parent}/{clean}" if parent else clean
        if path not in self._folders:
            self._folders.append(path)
        return path

    def _validate_dims(self, width: int, height: int, fps: int, duration: int, is_still: bool) -> None:
        for label, v in (("width", width), ("height", height), ("fps", fps), ("durationInFrames", duration)):
            if not isinstance(v, int) or isinstance(v, bool):
                raise ValueError(f"{label} must be an integer")
        if not (1 <= width <= MAX_DIM) or not (1 <= height <= MAX_DIM):
            raise ValueError(f"width/height must be in [1, {MAX_DIM}]")
        if width * height > self.max_pixels:
            raise ValueError(f"width*height ({width*height}) exceeds max_pixels budget ({self.max_pixels})")
        if not (1 <= fps <= MAX_FPS):
            raise ValueError(f"fps must be in [1, {MAX_FPS}]")
        if not (1 <= duration <= MAX_DURATION):
            raise ValueError("durationInFrames must be positive")

    def register_composition(self, id: str, width: int, height: int, fps: int,
                             durationInFrames: int, *,
                             component: Any = None,
                             defaultProps: dict | None = None,
                             propsSchema: dict | None = None,
                             folder: str | None = None,
                             calculateMetadata: Callable | None = None) -> dict:
        return self._register(id, width, height, fps, durationInFrames, is_still=False,
                              component=component, defaultProps=defaultProps,
                              propsSchema=propsSchema, folder=folder,
                              calculateMetadata=calculateMetadata)

    def register_still(self, id: str, width: int, height: int, *,
                       fps: int = 30,
                       component: Any = None,
                       defaultProps: dict | None = None,
                       propsSchema: dict | None = None,
                       folder: str | None = None,
                       frame: int = 0) -> dict:
        e = self._register(id, width, height, fps, 1, is_still=True,
                           component=component, defaultProps=defaultProps,
                           propsSchema=propsSchema, folder=folder,
                           calculateMetadata=None)
        self._entries[id]["defaultFrame"] = int(frame)
        return e

    def _register(self, id, width, height, fps, durationInFrames, *, is_still, component,
                  defaultProps, propsSchema, folder, calculateMetadata) -> dict:
        if not isinstance(id, str) or not id:
            raise ValueError("Composition id must be a non-empty string")
        if id in self._entries:
            raise ValueError(f"Composition with id '{id}' is already registered")
        self._validate_dims(width, height, fps, durationInFrames, is_still)
        if folder is not None:
            folder = self.register_folder(folder)
        if defaultProps is not None and not isinstance(defaultProps, dict):
            raise ValueError("defaultProps must be a dict")
        if propsSchema is not None:
            if not isinstance(propsSchema, dict):
                raise ValueError("propsSchema must be a JSON Schema dict")
            errs = validate_props_schema(defaultProps or {}, propsSchema)
            if errs:
                raise ValueError(f"defaultProps fails propsSchema validation: {errs}")

        entry = {
            "id": id,
            "type": "still" if is_still else "composition",
            "isStill": bool(is_still),
            "width": int(width),
            "height": int(height),
            "fps": int(fps),
            "durationInFrames": int(durationInFrames),
            "defaultProps": copy.deepcopy(defaultProps or {}),
            "propsSchema": copy.deepcopy(propsSchema) if propsSchema is not None else None,
            "folder": folder,
            "hasComponent": component is not None,
            "hasCalculateMetadata": calculateMetadata is not None,
        }
        # Non-serialized runtime callables kept side-band
        self._entries[id] = entry
        self._order.append(id)
        if component is not None:
            entry["_component"] = component
        if calculateMetadata is not None:
            entry["_calculateMetadata"] = calculateMetadata
        return self._public_entry(entry, input_props=None)

    def _public_entry(self, entry: dict, input_props: dict | None, *, resolved: bool = True) -> dict:
        out = {k: copy.deepcopy(v) for k, v in entry.items() if not k.startswith("_")}
        defaults = entry["defaultProps"]
        merged = {**copy.deepcopy(defaults), **copy.deepcopy(input_props or {})}
        out["props"] = merged if resolved else None
        return out

    def from_ir_dict(self, ir: dict, *, component: Any = None) -> dict:
        cid = ir.get("id") or "Scene"
        return self.register_composition(
            cid, int(ir["width"]), int(ir["height"]), int(ir["fps"]), int(ir["durationInFrames"]),
            component=component, defaultProps=ir.get("defaultProps"),
            propsSchema=ir.get("propsSchema"), folder=ir.get("folder"),
            calculateMetadata=ir.get("_calculateMetadata"),
        )

    def get_compositions(self, input_props: dict | None = None, *, include_stills: bool = True,
                         folder: str | None = None) -> list[dict]:
        out = []
        for cid in self._order:
            e = self._entries[cid]
            if not include_stills and e["isStill"]:
                continue
            if folder is not None and (e.get("folder") or "") != folder:
                continue
            resolved = self.select_composition(cid, input_props=input_props, validate_props=True)
            out.append(resolved)
        return out

    def select_composition(self, id: str, input_props: dict | None = None, *, validate_props: bool = True) -> dict:
        if id not in self._entries:
            available = ", ".join(self._order)
            raise KeyError(f"Composition with id '{id}' not found. Registered ids: [{available}]")
        entry = self._entries[id]
        merged = {**copy.deepcopy(entry["defaultProps"]), **copy.deepcopy(input_props or {})}
        schema = entry.get("propsSchema")
        if validate_props and schema:
            errs = validate_props_schema(merged, schema)
            if errs:
                raise ValueError(f"inputProps validation failed for composition '{id}': {errs}")

        width, height, fps, duration = entry["width"], entry["height"], entry["fps"], entry["durationInFrames"]
        if entry.get("_calculateMetadata") is not None and not entry["isStill"]:
            override = entry["_calculateMetadata"]({
                "props": copy.deepcopy(merged),
                "defaultProps": copy.deepcopy(entry["defaultProps"]),
                "width": width, "height": height, "fps": fps, "durationInFrames": duration,
            }) or {}
            width = int(override.get("width", width))
            height = int(override.get("height", height))
            fps = int(override.get("fps", fps))
            duration = int(override.get("durationInFrames", duration))
            self._validate_dims(width, height, fps, duration, False)
        pub = self._public_entry(entry, input_props=None)
        pub["width"], pub["height"], pub["fps"], pub["durationInFrames"] = width, height, fps, duration
        pub["props"] = merged
        if entry["isStill"] and "defaultFrame" in entry:
            pub["frame"] = entry["defaultFrame"]
        return pub

    def folder_tree(self) -> list[dict]:
        roots: dict[str, Any] = {}
        nodes_by_path: dict[str, dict] = {}
        ordered: list[dict] = []

        def ensure_node(path: str) -> dict:
            if path in nodes_by_path:
                return nodes_by_path[path]
            segs = path.split("/")
            if len(segs) > 1:
                parent_node = ensure_node("/".join(segs[:-1]))
                node = {"name": segs[-1], "path": path, "children": [], "compositions": []}
                parent_node["children"].append(node)
            else:
                node = {"name": segs[0], "path": path, "children": [], "compositions": []}
                ordered.append(node)
            nodes_by_path[path] = node
            return node

        all_paths = set(self._folders)
        for e in self._entries.values():
            if e.get("folder"):
                all_paths.add(e["folder"])
        for p in sorted(all_paths):
            ensure_node(p)
        for cid in self._order:
            e = self._entries[cid]
            item = self._public_entry(e, None)
            f = e.get("folder")
            if f:
                ensure_node(f)["compositions"].append(item)
            else:
                roots.setdefault("items", []).append(item)
        ordered.extend(nodes_by_path.values())
        # Return forest of top-level folder nodes with nested children
        return {"rootItems": roots.get("items", []), "folders": [n for n in nodes_by_path.values() if "/" not in n["path"]]}

    def to_manifest_dict(self) -> dict:
        comps = []
        for cid in self._order:
            e = self._entries[cid]
            comps.append({k: copy.deepcopy(v) for k, v in e.items() if not k.startswith("_")})
        return {
            "manifestVersion": 1,
            "folders": list(self._folders),
            "compositions": comps,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_manifest_dict(), sort_keys=True, indent=2, separators=(",", ": ")) + "\n"

    def manifest_sha256(self) -> str:
        import hashlib
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()

    @classmethod
    def from_manifest_dict(cls, m: dict, *, max_pixels: int = DEFAULT_MAX_PIXELS) -> "CompositionRegistry":
        reg = cls(max_pixels=max_pixels)
        for f in m.get("folders", []):
            reg.register_folder(f)
        for c in m.get("compositions", []):
            if c.get("isStill"):
                reg.register_still(c["id"], c["width"], c["height"], fps=c.get("fps", 30),
                                   defaultProps=c.get("defaultProps"), propsSchema=c.get("propsSchema"),
                                   folder=c.get("folder"), frame=c.get("defaultFrame", 0))
            else:
                reg.register_composition(c["id"], c["width"], c["height"], c["fps"], c["durationInFrames"],
                                         defaultProps=c.get("defaultProps"), propsSchema=c.get("propsSchema"),
                                         folder=c.get("folder"))
        return reg


def resolve_ir_prop_placeholders(ir: Any, props: dict) -> Any:
    """Substitute string placeholders `"$prop:<key>"` inside IR structure with merged props values."""
    if isinstance(ir, dict):
        return {k: resolve_ir_prop_placeholders(v, props) for k, v in ir.items()}
    if isinstance(ir, list):
        return [resolve_ir_prop_placeholders(v, props) for v in ir]
    if isinstance(ir, str) and ir.startswith("$prop:"):
        key = ir[len("$prop:"):]
        if key not in props:
            raise KeyError(f"IR placeholder {ir!r} missing key {key!r} in props")
        return props[key]
    return ir
