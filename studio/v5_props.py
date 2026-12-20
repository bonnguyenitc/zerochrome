#!/usr/bin/env python3
"""Recursive JSON Schema validator + `@remotion/zod-types` parity helpers.

Pure Python 3 stdlib. Supports recursive object / array / scalar validation
with JSON-Pointer error paths, `anyOf`, `oneOf`, `allOf`, enums, consts and
zod widget hints (`format: "color"`, `x-zod-type: zColor|zTextarea|zMatrix`).
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

CSS_COLOR_NAMES: frozenset[str] = frozenset(
    """
    aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond
    blue blueviolet brown burlywood cadetblue chartreuse chocolate coral
    cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray
    darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid
    darkred darksalmon darkseagreen darkslateblue darkslategray darkslategrey
    darkturquoise darkviolet deeppink deepskyblue dimgray dimgrey dodgerblue
    firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod
    gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki
    lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
    lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon
    lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue
    lightyellow lime limegreen linen magenta maroon mediumaquamarine mediumblue
    mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen
    mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin
    navajowhite navy oldlace olive olivedrab orange orangered orchid
    palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru
    pink plum powderblue purple rebeccapurple red rosybrown royalblue saddlebrown
    salmon sandybrown seagreen seashell sienna silver skyblue slateblue slategray
    slategrey snow springgreen steelblue tan teal thistle tomato turquoise violet
    wheat white whitesmoke yellow yellowgreen transparent currentcolor
    """.split()
)

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB_RE = re.compile(
    r"^rgba?\(\s*[+-]?(?:\d+(?:\.\d+)?%?)\s*(?:,\s*[+-]?(?:\d+(?:\.\d+)?%?)\s*){2}"
    r"(?:,\s*[+-]?(?:\d*(?:\.\d+)?%?)\s*)?\)$",
    re.IGNORECASE,
)
_HSL_RE = re.compile(
    r"^hsla?\(\s*[+-]?\d+(?:\.\d+)?(?:deg|rad|grad|turn)?\s*(?:,\s*\d+(?:\.\d+)?%\s*){2}"
    r"(?:,\s*\d*(?:\.\d+)?%?\s*)?\)$",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"\{\{\s*(?:props\.)?([A-Za-z0-9_.\-]+)\s*\}\}")


def is_css_color(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    s = value.strip().lower()
    if not s:
        return False
    if s in CSS_COLOR_NAMES:
        return True
    if _HEX_COLOR_RE.match(s):
        return True
    if _RGB_RE.match(s):
        return True
    if _HSL_RE.match(s):
        return True
    return False


def _ptr_join(base: str, token: str) -> str:
    esc = str(token).replace("~", "~0").replace("/", "~1")
    return f"{base}/{esc}"


def _json_type_ok(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    if expected == "integer":
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return True
        if isinstance(value, float):
            return value.is_integer()
        return False
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return True


def _json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_list(schema_type: Any) -> list[str] | None:
    if isinstance(schema_type, str):
        return [schema_type]
    if isinstance(schema_type, list) and all(isinstance(t, str) for t in schema_type):
        return list(schema_type)
    return None


def _add(errors: list[dict[str, Any]], path: str, keyword: str, message: str) -> None:
    errors.append({"path": path, "keyword": keyword, "message": message})


def validate_value(value: Any, schema: Any, path: str = "", errors: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Recursively validate *value* against *schema*, collecting JSON-pointer errors."""
    if errors is None:
        errors = []
    if schema is True or schema is None:
        return errors
    if schema is False:
        _add(errors, path, "false", "value is not allowed")
        return errors
    if not isinstance(schema, dict):
        _add(errors, path, "schema", "schema must be an object or boolean")
        return errors

    # bool / scalar shortcuts
    if "const" in schema:
        if not _json_equal(value, schema["const"]):
            _add(errors, path, "const", f"must equal {schema['const']!r}")
    if "enum" in schema and isinstance(schema["enum"], list):
        if not any(_json_equal(value, item) for item in schema["enum"]):
            _add(errors, path, "enum", f"must be one of {schema['enum']!r}")

    # combinators
    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        ok_any = any(len(validate_value(value, sub, path, [])) == 0 for sub in schema["anyOf"])
        if not ok_any:
            _add(errors, path, "anyOf", "value does not match any allowed schema (anyOf)")
    if "oneOf" in schema and isinstance(schema["oneOf"], list):
        matches = sum(1 for sub in schema["oneOf"] if len(validate_value(value, sub, path, [])) == 0)
        if matches == 0:
            _add(errors, path, "oneOf", "value does not match any allowed schema (oneOf)")
        elif matches > 1:
            _add(errors, path, "oneOf", "value matches more than one schema (oneOf)")
    if "allOf" in schema and isinstance(schema["allOf"], list):
        for sub in schema["allOf"]:
            validate_value(value, sub, path, errors)
    if "not" in schema:
        if len(validate_value(value, schema["not"], path, [])) == 0:
            _add(errors, path, "not", "value must not match the 'not' schema")

    stypes = _type_list(schema.get("type"))
    if stypes is not None:
        if not any(_json_type_ok(value, t) for t in stypes):
            _add(errors, path, "type", f"must be of type {'|'.join(stypes)}")
            return errors

    zod_hint = schema.get("x-zod-type")
    fmt = schema.get("format")

    # numbers
    if _is_num(value):
        if "minimum" in schema and _is_num(schema["minimum"]):
            if value < schema["minimum"]:
                _add(errors, path, "minimum", f"must be >= {schema['minimum']}")
        if "maximum" in schema and _is_num(schema["maximum"]):
            if value > schema["maximum"]:
                _add(errors, path, "maximum", f"must be <= {schema['maximum']}")
        excl_min = schema.get("exclusiveMinimum")
        if _is_num(excl_min):
            if value <= excl_min:
                _add(errors, path, "exclusiveMinimum", f"must be > {excl_min}")
        elif excl_min is True and _is_num(schema.get("minimum")):
            if value <= schema["minimum"]:
                _add(errors, path, "exclusiveMinimum", f"must be > {schema['minimum']}")
        excl_max = schema.get("exclusiveMaximum")
        if _is_num(excl_max):
            if value >= excl_max:
                _add(errors, path, "exclusiveMaximum", f"must be < {excl_max}")
        elif excl_max is True and _is_num(schema.get("maximum")):
            if value >= schema["maximum"]:
                _add(errors, path, "exclusiveMaximum", f"must be < {schema['maximum']}")
        if "multipleOf" in schema and _is_num(schema["multipleOf"]) and schema["multipleOf"] != 0:
            q = value / schema["multipleOf"]
            if abs(q - round(q)) > 1e-9:
                _add(errors, path, "multipleOf", f"must be a multiple of {schema['multipleOf']}")
        if zod_hint == "zMatrix" and not isinstance(value, (list, dict)):
            # matrix scalar numbers are not valid matrices
            _add(errors, path, "x-zod-type", "zMatrix requires a numeric 3x3 or 4x4 array")

    # strings
    if isinstance(value, str):
        if "minLength" in schema and isinstance(schema["minLength"], int):
            if len(value) < schema["minLength"]:
                _add(errors, path, "minLength", f"must be at least {schema['minLength']} characters")
        if "maxLength" in schema and isinstance(schema["maxLength"], int):
            if len(value) > schema["maxLength"]:
                _add(errors, path, "maxLength", f"must be at most {schema['maxLength']} characters")
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            try:
                if re.search(pattern, value) is None:
                    _add(errors, path, "pattern", f"must match pattern {pattern!r}")
            except re.error:
                pass
        if fmt == "color" or zod_hint == "zColor":
            if not is_css_color(value):
                _add(errors, path, "format", "must be a valid hex or CSS color")
        elif fmt == "email":
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", value):
                _add(errors, path, "format", "must be a valid email address")
        elif fmt == "uri":
            if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", value):
                _add(errors, path, "format", "must be a valid URI")

    # arrays
    if isinstance(value, list):
        if zod_hint == "zMatrix":
            matrix_ok = False
            if all(_is_num(x) for x in value) and len(value) in (9, 16):
                matrix_ok = True
            elif len(value) in (3, 4) and all(isinstance(row, list) and len(row) == len(value) and all(_is_num(x) for x in row) for row in value):
                matrix_ok = True
            if not matrix_ok:
                _add(errors, path, "x-zod-type", "zMatrix must be a 3x3 (9) or 4x4 (16) numeric array")
        if "minItems" in schema and isinstance(schema["minItems"], int):
            if len(value) < schema["minItems"]:
                _add(errors, path, "minItems", f"must contain at least {schema['minItems']} items")
        if "maxItems" in schema and isinstance(schema["maxItems"], int):
            if len(value) > schema["maxItems"]:
                _add(errors, path, "maxItems", f"must contain at most {schema['maxItems']} items")
        if schema.get("uniqueItems") is True:
            for i in range(len(value)):
                for j in range(i + 1, len(value)):
                    if _json_equal(value[i], value[j]):
                        _add(errors, path, "uniqueItems", "array items must be unique")
                        i = len(value)
                        break
        items_schema = schema.get("items")
        if isinstance(items_schema, dict) or isinstance(items_schema, bool):
            for idx, item in enumerate(value):
                validate_value(item, items_schema, _ptr_join(path, str(idx)), errors)
        elif isinstance(items_schema, list):
            for idx, sub in enumerate(items_schema):
                if idx < len(value):
                    validate_value(value[idx], sub, _ptr_join(path, str(idx)), errors)
            if "additionalItems" in schema and len(value) > len(items_schema):
                validate_value(
                    value[len(items_schema):],
                    {"type": "array", "maxItems": 0} if schema["additionalItems"] is False else schema["additionalItems"],
                    path,
                    errors,
                )
        if "contains" in schema and isinstance(schema["contains"], dict):
            if not any(len(validate_value(item, schema["contains"], path, [])) == 0 for item in value):
                _add(errors, path, "contains", "array must contain at least one matching item")

    # objects
    if isinstance(value, dict):
        props = schema.get("properties")
        if isinstance(props, dict):
            for key, sub in props.items():
                if key in value:
                    validate_value(value[key], sub, _ptr_join(path, key), errors)
        if "required" in schema and isinstance(schema["required"], list):
            for req in schema["required"]:
                if isinstance(req, str) and req not in value:
                    _add(errors, _ptr_join(path, req), "required", f"required property '{req}' is missing")
        add_props = schema.get("additionalProperties", True)
        pattern_props = schema.get("patternProperties") if isinstance(schema.get("patternProperties"), dict) else {}
        known = set(props.keys()) if isinstance(props, dict) else set()
        for key in value:
            if key in known:
                continue
            matched_pattern = False
            for pat, sub in pattern_props.items():
                try:
                    if re.search(pat, key):
                        matched_pattern = True
                        validate_value(value[key], sub, _ptr_join(path, key), errors)
                except re.error:
                    pass
            if matched_pattern:
                continue
            if add_props is False:
                _add(errors, _ptr_join(path, key), "additionalProperties", f"unexpected property '{key}'")
            elif isinstance(add_props, dict):
                validate_value(value[key], add_props, _ptr_join(path, key), errors)
        if "minProperties" in schema and isinstance(schema["minProperties"], int):
            if len(value) < schema["minProperties"]:
                _add(errors, path, "minProperties", f"must have at least {schema['minProperties']} properties")
        if "maxProperties" in schema and isinstance(schema["maxProperties"], int):
            if len(value) > schema["maxProperties"]:
                _add(errors, path, "maxProperties", f"must have at most {schema['maxProperties']} properties")

    return errors


def validate_props(props: Any, schema: Any) -> dict[str, Any]:
    errors = validate_value(props, schema, "", [])
    return {"valid": len(errors) == 0, "errors": errors}


def _read_json(path: Path, max_bytes: int = 1024 * 1024) -> Any:
    try:
        if not path.is_file() or path.stat().st_size > max_bytes:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def derive_defaults(schema: Any) -> dict[str, Any]:
    """Extract defaults declared in a JSON Schema into an initial props object."""
    if not isinstance(schema, dict):
        return {}
    if isinstance(schema.get("default"), dict):
        return copy.deepcopy(schema["default"])
    out: dict[str, Any] = {}
    props = schema.get("properties")
    if isinstance(props, dict):
        for key, sub in props.items():
            if isinstance(sub, dict) and "default" in sub:
                out[key] = copy.deepcopy(sub["default"])
            else:
                nested = derive_defaults(sub)
                if nested:
                    out[key] = nested
    return out


def load_props_schema(scene_path: Path | None, scene_text: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load a composition's props schema from sidecars or generate a default."""
    meta = meta or {}
    candidates: list[tuple[str, Path]] = []
    if scene_path is not None:
        candidates.extend(
            [
                ("sidecar", scene_path.with_name(scene_path.name + ".schema.json")),
                ("sidecar", scene_path.with_suffix(".schema.json")),
                ("sidecar", scene_path.with_name(scene_path.name + ".props.schema.json")),
                ("sidecar", scene_path.with_suffix(".props.schema.json")),
                ("sidecar", scene_path.with_name(scene_path.name + ".props.json")),
                ("sidecar", scene_path.with_suffix(".props.json")),
            ]
        )
    for source, path in candidates:
        obj = _read_json(path)
        if obj is None:
            continue
        schema = None
        defaults = None
        if isinstance(obj, dict) and isinstance(obj.get("schema"), dict):
            schema = obj["schema"]
            if isinstance(obj.get("defaults"), dict):
                defaults = obj["defaults"]
        elif isinstance(obj, dict) and (
            "type" in obj or "properties" in obj or "$schema" in obj or "anyOf" in obj or "oneOf" in obj or "allOf" in obj
        ):
            schema = obj
        if schema is not None:
            derived = derive_defaults(schema)
            if isinstance(defaults, dict):
                merged = dict(derived)
                merged.update(defaults)
                derived = merged
            return {"schema": schema, "defaults": derived, "source": source}

    # Inline schema embedded in sidecar .meta.json
    if isinstance(meta.get("propsSchema"), dict):
        schema = meta["propsSchema"]
        defaults = derive_defaults(schema)
        if isinstance(meta.get("defaultProps"), dict):
            defaults.update(meta["defaultProps"])
        return {"schema": schema, "defaults": defaults, "source": "meta"}

    # Generated fallback: derive top-level property names from {{tokens}}.
    tokens = sorted({m.group(1).split(".")[0] for m in _TOKEN_RE.finditer(scene_text)})
    props: dict[str, Any] = {tok: {} for tok in tokens}
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": props,
        "additionalProperties": True,
    }
    defaults = {}
    if isinstance(meta.get("defaultProps"), dict):
        defaults.update(meta["defaultProps"])
    return {"schema": schema, "defaults": defaults, "source": "default"}


def apply_props_to_scene(scene_text: str, props: Any) -> str:
    """Replace `{{ prop.path }}` tokens in a scene with values from *props*."""
    if not isinstance(props, dict) or not props:
        return scene_text

    def resolve(token: str) -> Any:
        if token in props:
            return props[token]
        cur: Any = props
        for part in token.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return None
        return cur

    def fmt(v: Any) -> str:
        if isinstance(v, bool):
            return "1" if v else "0"
        if isinstance(v, (int, float)):
            return str(v)
        if isinstance(v, str):
            return v.replace('"', "'").replace("\n", " ").replace("\r", " ")
        if isinstance(v, (list, dict)):
            return json.dumps(v, separators=(",", ":")).replace('"', "'")
        return str(v)

    def repl(match: re.Match[str]) -> str:
        token = match.group(1)
        val = resolve(token)
        if val is None:
            return match.group(0)
        return fmt(val)

    return _TOKEN_RE.sub(repl, scene_text)


def scene_prop_tokens(scene_text: str) -> list[str]:
    return sorted({m.group(1) for m in _TOKEN_RE.finditer(scene_text)})
