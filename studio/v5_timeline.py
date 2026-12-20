#!/usr/bin/env python3
"""Studio v5 timeline IR, composition scanner, and scene validation helpers.

Pure Python 3 stdlib. Parses `.rscene` files into a JSON-friendly intermediate
representation for the dynamic zoomable Studio timeline and composition
switcher. Never leaks absolute filesystem paths outside the configured scenes
root.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

STUDIO_VERSION = "5.0"

KNOWN_DIRECTIVES: frozenset[str] = frozenset(
    {
        "RSCENE",
        "RENDER",
        "CONFIG",
        "BG",
        "GLOW",
        "RECT",
        "CIRCLE",
        "STAR",
        "RING",
        "BAR",
        "BLUR",
        "IMG",
        "TEXT",
        "VTEXT",
        "IMG_MASK",
        "VIDEO",
        "MESH3D",
        "NOISE",
        "LEAK",
        "LUT",
        "CAPTION",
        "AUDIO",
        "AUDIO_FILE",
        "SPRITE",
        "FADE",
        "GRAIN",
        "MESH_BG",
        "ORB",
        "HEX_RADAR",
        "WAVEFORM",
        "RAIN",
        "SPARKLE",
        "SCORE",
    }
)
CONTROL_DIRECTIVES: frozenset[str] = frozenset({"RSCENE", "RENDER", "CONFIG"})
MEDIA_DIRECTIVES: frozenset[str] = frozenset({"IMG", "IMG_MASK", "VIDEO", "SPRITE", "AUDIO_FILE"})
TEXT_DIRECTIVES: frozenset[str] = frozenset({"TEXT", "VTEXT", "CAPTION"})
AUDIO_DIRECTIVES: frozenset[str] = frozenset({"AUDIO", "AUDIO_FILE", "SCORE"})
TRANSITION_DIRECTIVES: frozenset[str] = frozenset({"FADE"})
VIDEO_KINDS: frozenset[str] = frozenset(
    {
        "RECT",
        "CIRCLE",
        "STAR",
        "RING",
        "BAR",
        "BLUR",
        "IMG",
        "IMG_MASK",
        "VIDEO",
        "SPRITE",
        "TEXT",
        "VTEXT",
        "MESH3D",
        "ORB",
        "HEX_RADAR",
        "WAVEFORM",
    }
)
FX_KINDS: frozenset[str] = frozenset(
    {"BG", "GLOW", "NOISE", "LEAK", "LUT", "GRAIN", "MESH_BG", "RAIN", "SPARKLE"}
)

# RGB color parameter index per directive (into the parsed integer list).
COLOR_INDEX: dict[str, int] = {
    "BG": 2,
    "GLOW": 5,
    "RECT": 9,
    "CIRCLE": 8,
    "STAR": 8,
    "RING": 6,
    "BAR": 6,
    "TEXT": 6,
    "VTEXT": 6,
    "FADE": 2,
    "NOISE": 4,
    "LEAK": 3,
    "MESH3D": 8,
    "SPARKLE": 2,
    "MESH_BG": 2,
}

# Minimum / maximum integer argument counts per directive.
MIN_ARGS: dict[str, tuple[int, int | None]] = {
    "RSCENE": (0, 0),
    "RENDER": (0, None),  # custom validation
    "CONFIG": (4, 4),
    "BG": (8, 8),
    "GLOW": (9, 9),
    "RECT": (14, 14),
    "CIRCLE": (13, 13),
    "STAR": (12, 12),
    "RING": (10, 10),
    "BAR": (10, 10),
    "BLUR": (7, 7),
    "IMG": (10, 10),
    "TEXT": (10, 10),
    "VTEXT": (10, 10),
    "IMG_MASK": (11, 11),
    "VIDEO": (12, 12),
    "MESH3D": (14, 14),
    "NOISE": (11, 11),
    "LEAK": (10, 10),
    "LUT": (4, 4),
    "CAPTION": (2, 2),
    "AUDIO": (7, 7),
    "AUDIO_FILE": (5, 5),
    "SPRITE": (13, 14),
    "FADE": (8, 8),
    "GRAIN": (3, 3),
    "MESH_BG": (7, 7),
    "ORB": (15, 15),
    "HEX_RADAR": (5, 5),
    "WAVEFORM": (7, 7),
    "RAIN": (5, 5),
    "SPARKLE": (4, 4),
    "SCORE": (4, 4),
}

QUOTED_DIRECTIVES: frozenset[str] = frozenset(
    {"IMG", "TEXT", "VTEXT", "IMG_MASK", "VIDEO", "SPRITE", "CAPTION", "AUDIO_FILE"}
)

_INT_RE = re.compile(r"[+-]?\d+")
_QUOTED_RE = re.compile(r'"([^"]*)"')


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_scene_config(scene_text: str) -> tuple[int, int, int, int]:
    """Parse CONFIG <w> <h> <fps> <duration> with unclamped upper bounds (min 1)."""
    width, height, fps, duration = 640, 360, 30, 120
    for raw in scene_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "CONFIG":
            values = (width, height, fps, duration)
            parsed = []
            for idx, cur in enumerate(values):
                try:
                    parsed.append(max(1, int(parts[idx + 1])))
                except ValueError:
                    parsed.append(cur)
            width, height, fps, duration = parsed
    return width, height, fps, duration


def _clamp_u8(v: int) -> int:
    return 0 if v < 0 else (255 if v > 255 else v)


def _hex_color(ints: list[int], idx: int) -> str | None:
    if len(ints) <= idx + 2:
        return None
    return "#{:02x}{:02x}{:02x}".format(
        _clamp_u8(ints[idx]), _clamp_u8(ints[idx + 1]), _clamp_u8(ints[idx + 2])
    )


def parse_rscene_lines(scene_text: str) -> list[dict[str, Any]]:
    """Tokenize all non-comment, non-blank `.rscene` lines."""
    out: list[dict[str, Any]] = []
    for line_no, raw in enumerate(scene_text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        qmatch = _QUOTED_RE.search(stripped)
        quoted = qmatch.group(1) if qmatch else None
        head = stripped[: qmatch.start()] if qmatch else stripped
        parts = head.split()
        if not parts:
            continue
        cmd = parts[0]
        rest = head[len(cmd):]
        ints = [int(x) for x in _INT_RE.findall(rest)]
        out.append(
            {
                "cmd": cmd,
                "line": line_no,
                "ints": ints,
                "quoted": quoted,
                "raw": raw,
            }
        )
    return out


def _item_from_line(rec: dict[str, Any], duration: int) -> dict[str, Any]:
    cmd = rec["cmd"]
    ints: list[int] = rec["ints"]
    quoted: str | None = rec["quoted"]
    from_f, dur_f, end_f = 0, 0, 0
    if cmd == "CAPTION" and len(ints) >= 2:
        from_f = ints[0]
        end_f = max(from_f, ints[1])
        dur_f = end_f - from_f
    elif cmd in CONTROL_DIRECTIVES:
        from_f, dur_f, end_f = 0, 0, 0
    elif len(ints) >= 2:
        from_f = ints[0]
        dur_f = max(0, ints[1])
        end_f = from_f + dur_f
    item: dict[str, Any] = {
        "kind": cmd,
        "from": from_f,
        "dur": dur_f,
        "end": end_f,
        "params": ints,
        "line": rec["line"],
        "muted": False,
    }
    if quoted is not None:
        if cmd in TEXT_DIRECTIVES:
            item["text"] = quoted
        elif cmd in MEDIA_DIRECTIVES:
            item["path"] = quoted
        else:
            item["text"] = quoted
    color = None
    if cmd in COLOR_INDEX:
        color = _hex_color(ints, COLOR_INDEX[cmd])
    if color:
        item["color"] = color
    return item


def build_timeline(scene_text: str, path_rel: str | None = None) -> dict[str, Any]:
    width, height, fps, duration = parse_scene_config(scene_text)
    recs = parse_rscene_lines(scene_text)
    layers: list[dict[str, Any]] = []
    tracks_order: list[str] = []
    tracks_map: dict[str, dict[str, Any]] = {}

    def get_track(track_id: str, kind: str, label: str) -> dict[str, Any]:
        tr = tracks_map.get(track_id)
        if tr is None:
            tr = {"id": track_id, "kind": kind, "label": label, "items": []}
            tracks_map[track_id] = tr
            tracks_order.append(track_id)
        return tr

    for rec in recs:
        cmd = rec["cmd"]
        item = _item_from_line(rec, duration)
        known = cmd in KNOWN_DIRECTIVES
        layer = dict(item)
        layer["known"] = known
        layer["raw"] = rec["raw"]
        layers.append(layer)
        if cmd in CONTROL_DIRECTIVES:
            continue
        if not known:
            tr = get_track("misc:unknown", "effect", "Unknown")
            tr["items"].append(item)
            continue
        if cmd == "CAPTION":
            tr = get_track("captions", "caption", "Captions")
        elif cmd in AUDIO_DIRECTIVES:
            tr = get_track("audio", "audio", "Audio")
        elif cmd in TRANSITION_DIRECTIVES:
            tr = get_track("transitions", "transition", "Transitions")
        elif cmd in FX_KINDS:
            tr = get_track(f"fx:{cmd.lower()}", "effect", cmd)
        elif cmd in VIDEO_KINDS:
            tr = get_track(f"video:{cmd.lower()}", "video", cmd)
        else:
            tr = get_track("misc:other", "effect", "Other")
        tr["items"].append(item)

    tracks = [tracks_map[tid] for tid in tracks_order]
    return {
        "scene_sha": sha256_text(scene_text),
        "path_rel": path_rel,
        "width": width,
        "height": height,
        "fps": fps,
        "duration": duration,
        "directives_count": len(recs),
        "tracks": tracks,
        "layers": layers,
    }


def validate_scene_ir(scene_text: str) -> dict[str, Any]:
    """Parse-only validation pass mirroring the engine directive grammar."""
    errors: list[dict[str, Any]] = []
    before = len(errors)
    recs = parse_rscene_lines(scene_text)
    width, height, fps, duration = parse_scene_config(scene_text)
    if not scene_text.strip():
        errors.append(
            {
                "line": 1,
                "code": "ERR_PARSE",
                "message": "scene script is empty",
            }
        )
    for rec in recs:
        cmd = rec["cmd"]
        ints = rec["ints"]
        quoted = rec["quoted"]
        line = rec["line"]
        raw = rec["raw"].strip()
        if cmd not in KNOWN_DIRECTIVES:
            errors.append(
                {
                    "line": line,
                    "code": "ERR_UNKNOWN_DIRECTIVE",
                    "message": f"unknown directive '{cmd}'",
                }
            )
            continue
        if cmd == "RENDER":
            parts = raw.split()
            if len(parts) < 2 or parts[1] not in ("raw", "ppm", "audio"):
                errors.append(
                    {
                        "line": line,
                        "code": "ERR_PARSE_ARGS",
                        "message": "RENDER expects raw|ppm|audio [start end]",
                    }
                )
            elif parts[1] in ("raw", "ppm") and len(ints) < 2:
                errors.append(
                    {
                        "line": line,
                        "code": "ERR_PARSE_ARGS",
                        "message": "RENDER raw|ppm requires start and end frame",
                    }
                )
            continue
        min_a, max_a = MIN_ARGS.get(cmd, (0, None))
        if len(ints) < min_a or (max_a is not None and len(ints) > max_a):
            errors.append(
                {
                    "line": line,
                    "code": "ERR_PARSE_ARGS",
                    "message": f"{cmd} expects {min_a}..{max_a if max_a is not None else 'n'} integer arguments, got {len(ints)}",
                }
            )
            continue
        if cmd in QUOTED_DIRECTIVES and quoted is None:
            errors.append(
                {
                    "line": line,
                    "code": "ERR_QUOTE",
                    "message": f"{cmd} requires a quoted string argument",
                }
            )
            continue
        if cmd == "CONFIG":
            if any(ints[i] < 1 for i in range(4)):
                errors.append(
                    {
                        "line": line,
                        "code": "ERR_INVALID_CONFIG",
                        "message": "CONFIG width, height, fps and duration must be >= 1",
                    }
                )
    ok = len(errors) == before
    result = build_timeline(scene_text)
    result["valid"] = ok
    result["errors"] = errors
    result.pop("tracks", None)
    result.pop("layers", None)
    return result


def _safe_rel_under(root: Path, candidate: Path) -> str | None:
    try:
        resolved_root = root.resolve()
        resolved = candidate.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(resolved_root):
        return None
    rel = resolved.relative_to(resolved_root).as_posix()
    if not rel or rel.startswith(".."):
        return None
    return rel


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.stat().st_size > 1024 * 1024:
            return None
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def load_scene_meta(scene_path: Path) -> dict[str, Any]:
    """Load optional sidecar `<scene>.meta.json` / `<stem>.meta.json`."""
    for cand in (
        scene_path.with_name(scene_path.name + ".meta.json"),
        scene_path.with_suffix(".meta.json"),
    ):
        obj = _read_json_dict(cand)
        if obj is not None:
            return obj
    return {}


def scan_compositions(scenes_dir: Path | None, max_files: int = 500) -> dict[str, Any]:
    """Scan scenes_dir recursively for `.rscene` files and folder metadata."""
    comps: list[dict[str, Any]] = []
    if scenes_dir is None:
        return {"compositions": [], "folders": []}
    try:
        root = scenes_dir.resolve()
    except OSError:
        return {"compositions": [], "folders": []}
    if not root.is_dir():
        return {"compositions": [], "folders": []}
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "__pycache__")
        for name in sorted(filenames):
            if not name.endswith(".rscene"):
                continue
            p = Path(dirpath) / name
            if len(found) >= max_files:
                break
            try:
                if p.is_symlink() or not p.is_file():
                    continue
            except OSError:
                continue
            found.append(p)
        if len(found) >= max_files:
            break
    seen_ids: set[str] = set()
    for path in sorted(found):
        rel = _safe_rel_under(root, path)
        if rel is None:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        w, h, fps, dur = parse_scene_config(text)
        meta = load_scene_meta(path)
        stem = path.stem
        parent_rel = Path(rel).parent
        default_folder = "Scenes" if str(parent_rel) == "." else str(parent_rel).replace("/", " / ")
        folder = meta.get("folder")
        if not isinstance(folder, str) or not folder.strip():
            folder = default_folder
        label = meta.get("label")
        comp_id = meta.get("id")
        if not isinstance(comp_id, str) or not comp_id.strip():
            comp_id = stem
        if not isinstance(label, str) or not label.strip():
            label = comp_id
        comp_id_unique = comp_id
        n = 2
        while comp_id_unique in seen_ids:
            comp_id_unique = f"{comp_id}-{n}"
            n += 1
        seen_ids.add(comp_id_unique)
        comps.append(
            {
                "id": comp_id_unique,
                "label": label,
                "folder": folder,
                "path_rel": rel,
                "stem": stem,
                "width": w,
                "height": h,
                "fps": fps,
                "duration": dur,
            }
        )
    comps.sort(key=lambda c: (c["folder"].lower(), c["path_rel"]))
    folders_map: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for c in comps:
        f = c["folder"]
        if f not in folders_map:
            folders_map[f] = []
            order.append(f)
        folders_map[f].append(c)
    folders = [{"name": name, "children": folders_map[name]} for name in order]
    return {"compositions": comps, "folders": folders}
