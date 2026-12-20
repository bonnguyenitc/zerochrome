#!/usr/bin/env python3
"""Remotion-Rattle MCP server (Model Context Protocol over stdio).

Pure Python 3 stdlib.  Supports newline-delimited JSON-RPC 2.0 (primary) and
`Content-Length:` framed messages.  Exposes five tools:
  - list_compositions
  - validate_scene
  - render_still
  - render_video
  - inspect_timeline
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SDK_PATH = REPO_ROOT / "sdk" / "python"
TOOLS_PATH = REPO_ROOT / "tools"
for _p in (SDK_PATH, TOOLS_PATH):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

try:
    import remotion_rattle as rr
except Exception as _rr_import_error:  # pragma: no cover
    rr = None
    _RR_IMPORT_ERR = str(_rr_import_error)

try:
    import director as ai_director
except Exception as _dir_import_error:  # pragma: no cover
    ai_director = None
    _DIR_IMPORT_ERR = str(_dir_import_error)

SERVER_NAME = "remotion-rattle-mcp"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"

BINARY = os.environ.get("REMOTION_RATTLE_BIN") or str(REPO_ROOT / "build" / "remotion-rattle")

TIMED_LAYER_KINDS = {
    "BG", "GLOW", "RECT", "CIRCLE", "STAR", "RING", "BAR", "BLUR", "IMG",
    "IMG_MASK", "TEXT", "VTEXT", "VIDEO", "SPRITE", "FADE", "GRAIN", "MESH3D",
    "NOISE", "LEAK", "LUT", "MESH_BG", "ORB", "HEX_RADAR", "WAVEFORM", "RAIN",
    "SPARKLE",
}
ALL_DIRECTIVES = TIMED_LAYER_KINDS | {
    "RSCENE", "RENDER", "CONFIG", "CAPTION", "AUDIO", "AUDIO_FILE", "SCORE",
}


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    s = {"type": "object", "properties": properties, "additionalProperties": True}
    if required:
        s["required"] = required
    return s


TOOLS = [
    {
        "name": "list_compositions",
        "description": "List composition descriptors (id, width, height, fps, durationInFrames) for a .rscene/.json/.tsx input.",
        "inputSchema": _schema(
            {
                "input": {"type": "string", "description": "Path to a .rscene/.json/.tsx file or bundle directory"},
                "props": {"type": "object", "description": "Optional input props (accepted for Remotion compatibility)"},
            },
            ["input"],
        ),
    },
    {
        "name": "validate_scene",
        "description": "Validate .rscene DSL syntax and asset preflight by running the native engine parser (single discarding frame).",
        "inputSchema": _schema(
            {
                "scene": {"type": "string", "description": "Full .rscene source text"},
                "asset_root": {"type": "string", "description": "Optional asset root directory"},
            },
            ["scene"],
        ),
    },
    {
        "name": "render_still",
        "description": "Render a single frame from a .rscene scene to a PNG file via the C bridge.",
        "inputSchema": _schema(
            {
                "scene": {"type": "string", "description": ".rscene source text"},
                "scene_path": {"type": "string", "description": "Path to a .rscene file (alternative to scene)"},
                "frame": {"type": "integer", "minimum": 0, "default": 0},
                "out": {"type": "string", "description": "Output PNG path (temp file when omitted)"},
                "asset_root": {"type": "string"},
                "image_format": {"type": "string", "enum": ["png"], "default": "png"},
            },
            [],
        ),
    },
    {
        "name": "render_video",
        "description": "Render a .rscene file to video (streaming raw RGB24 into ffmpeg; zero raw temp files).",
        "inputSchema": _schema(
            {
                "scene_path": {"type": "string", "description": "Path to a .rscene file"},
                "out": {"type": "string", "description": "Output video path"},
                "codec": {"type": "string", "enum": ["h264", "h265", "vp9", "vp8", "prores", "av1"], "default": "h264"},
                "frame_range": {
                    "oneOf": [
                        {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
                        {"type": "string", "description": "START-END (end exclusive)"},
                    ],
                    "description": "Optional frame range [start, end)",
                },
                "asset_root": {"type": "string"},
                "crf": {"type": "integer"},
                "muted": {"type": "boolean", "default": True},
            },
            ["scene_path", "out"],
        ),
    },
    {
        "name": "inspect_timeline",
        "description": "Parse .rscene directives into a structured JSON timeline summary (layers, captions, audio, duration, fps).",
        "inputSchema": _schema(
            {
                "scene": {"type": "string", "description": "Full .rscene source text"},
            },
            ["scene"],
        ),
    },
    {
        "name": "director_audit_video",
        "description": "Run the AI Video Director perceptual, WCAG 2.1 contrast, layout safe-margin, temporal motion/flicker, and EBU R128 broadcast audio audit on any .mp4 and/or .rscene.",
        "inputSchema": _schema(
            {
                "video_path": {"type": "string", "description": "Path to rendered .mp4 video"},
                "rscene_path": {"type": "string", "description": "Optional path to companion .rscene file"},
                "scene": {"type": "string", "description": "Optional inline .rscene source text"},
                "asset_root": {"type": "string", "description": "Optional asset root directory for sprites"},
                "max_frames": {"type": "integer", "minimum": 1, "default": 90},
                "scale_width": {"type": "integer", "minimum": 64, "default": 640},
                "include_waveform": {"type": "boolean", "default": False},
            },
            [],
        ),
    },
    {
        "name": "director_self_heal_rscene",
        "description": "Closed-loop autonomous .rscene self-healing: render, audit defects (WCAG contrast, safe margins, overlaps, clipping, missing fade), patch .rscene, re-render, and verify quality score improvement.",
        "inputSchema": _schema(
            {
                "scene": {"type": "string", "description": "Inline .rscene source text"},
                "scene_path": {"type": "string", "description": "Path to .rscene file (alternative to scene)"},
                "asset_root": {"type": "string", "description": "Optional asset root directory"},
                "max_iterations": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2},
                "out_rscene": {"type": "string", "description": "Optional output path for patched .rscene"},
                "before_after_png": {"type": "string", "description": "Optional output path for Before vs. After annotated PNG"},
            },
            [],
        ),
    },
    {
        "name": "director_diff_frames",
        "description": "Compute exact PSNR, windowed SSIM, MAE, and optional 5x amplified diff heatmap PNG between two PNG images or MP4 video frames.",
        "inputSchema": _schema(
            {
                "source_a": {"type": "string", "description": "Path to reference PNG or MP4"},
                "source_b": {"type": "string", "description": "Path to candidate PNG or MP4"},
                "frame_a": {"type": "integer", "minimum": 0, "default": 0},
                "frame_b": {"type": "integer", "minimum": 0, "default": 0},
                "heatmap_out": {"type": "string", "description": "Optional output path for 5x amplified diff heatmap PNG"},
                "amplify": {"type": "number", "minimum": 1.0, "default": 5.0},
            },
            ["source_a", "source_b"],
        ),
    },
    {
        "name": "director_check_layout",
        "description": "Fast static safe-margin (5% title-safe), out-of-bounds clipping, and text-overlap collision check on an .rscene.",
        "inputSchema": _schema(
            {
                "scene": {"type": "string", "description": "Inline .rscene source text"},
                "scene_path": {"type": "string", "description": "Path to .rscene file (alternative to scene)"},
                "asset_root": {"type": "string", "description": "Optional asset root directory for QOI sprites"},
                "safe_margin_ratio": {"type": "number", "minimum": 0.0, "maximum": 0.25, "default": 0.05},
            },
            [],
        ),
    },
]

TOOL_NAMES = {t["name"] for t in TOOLS}


def _result(data: dict) -> dict:
    return {
        "content": [{"type": "text", "text": json.dumps(data)}],
        "structuredContent": data,
        "isError": False,
    }


def _tool_error(message: str, code: str = "ERR_TOOL") -> dict:
    payload = {"ok": False, "error": {"code": code, "message": message}}
    return {
        "content": [{"type": "text", "text": json.dumps(payload)}],
        "structuredContent": payload,
        "isError": True,
    }


def _parse_rscene_args(line: str) -> list:
    """Tokenize directive arguments: ints and quoted/bare strings."""
    tokens: list = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch in " \t\r":
            i += 1
            continue
        if ch == '"':
            i += 1
            buf = []
            while i < n:
                c = line[i]
                if c == "\\" and i + 1 < n:
                    nxt = line[i + 1]
                    escapes = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
                    buf.append(escapes.get(nxt, nxt))
                    i += 2
                    continue
                if c == '"':
                    i += 1
                    break
                buf.append(c)
                i += 1
            tokens.append({"type": "string", "value": "".join(buf)})
            continue
        j = i
        while j < n and line[j] not in " \t\r":
            j += 1
        word = line[i:j]
        i = j
        if re.fullmatch(r"-?\d+", word):
            try:
                tokens.append({"type": "int", "value": int(word)})
            except ValueError:
                tokens.append({"type": "word", "value": word})
        else:
            tokens.append({"type": "word", "value": word})
    return tokens


def _plain_params(tokens: list) -> list:
    return [t["value"] for t in tokens]


def inspect_timeline_scene(scene: str) -> dict:
    width, height, fps, duration = 640, 360, 30, 120
    layers = []
    captions = []
    audio = []
    audio_files = []
    score = None
    render = None
    directive_counts: dict[str, int] = {}
    unknown = []
    total = 0

    for line_no, raw in enumerate(scene.splitlines(), 1):
        line = raw.lstrip(" \t")
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        kw = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        total += 1
        directive_counts[kw] = directive_counts.get(kw, 0) + 1
        tokens = _parse_rscene_args(rest)
        ints = [t["value"] for t in tokens if t["type"] == "int"]
        strings = [t["value"] for t in tokens if t["type"] == "string"]

        if kw == "RSCENE":
            continue
        if kw == "CONFIG":
            if len(ints) >= 4 and all(v >= 1 for v in ints[:4]):
                width, height, fps, duration = ints[:4]
            continue
        if kw == "RENDER":
            words = [t["value"] for t in tokens if t["type"] in ("word", "string")]
            mode = words[0] if words else "ppm"
            render = {
                "mode": mode,
                "start": ints[0] if len(ints) >= 1 else None,
                "end": ints[1] if len(ints) >= 2 else None,
            }
            continue
        if kw == "CAPTION":
            captions.append({
                "line": line_no,
                "kind": "CAPTION",
                "start_frame": ints[0] if len(ints) > 0 else 0,
                "end_frame": ints[1] if len(ints) > 1 else 0,
                "text": strings[0] if strings else "",
            })
            continue
        if kw == "AUDIO":
            audio.append({
                "line": line_no,
                "kind": "AUDIO",
                "start_frame": ints[0] if len(ints) > 0 else 0,
                "duration_frames": ints[1] if len(ints) > 1 else 0,
                "freq_start": ints[2] if len(ints) > 2 else 0,
                "freq_end": ints[3] if len(ints) > 3 else 0,
                "amp": ints[4] if len(ints) > 4 else 0,
                "waveform": ints[5] if len(ints) > 5 else 0,
                "pan": ints[6] if len(ints) > 6 else 0,
                "params": _plain_params(tokens),
            })
            continue
        if kw == "AUDIO_FILE":
            audio_files.append({
                "line": line_no,
                "kind": "AUDIO_FILE",
                "start_frame": ints[0] if len(ints) > 0 else 0,
                "duration_frames": ints[1] if len(ints) > 1 else 0,
                "trim_frames": ints[2] if len(ints) > 2 else 0,
                "volume_pct": ints[3] if len(ints) > 3 else 100,
                "pan_pct": ints[4] if len(ints) > 4 else 50,
                "path": strings[0] if strings else "",
                "params": _plain_params(tokens),
            })
            continue
        if kw == "SCORE":
            score = {
                "line": line_no,
                "kind": "SCORE",
                "start_frame": ints[0] if len(ints) > 0 else 0,
                "duration_frames": ints[1] if len(ints) > 1 else 0,
                "bpm": ints[2] if len(ints) > 2 else 124,
                "volume_pct": ints[3] if len(ints) > 3 else 100,
                "params": _plain_params(tokens),
            }
            continue
        if kw in TIMED_LAYER_KINDS:
            entry = {
                "line": line_no,
                "kind": kw,
                "from": ints[0] if len(ints) > 0 else 0,
                "dur": ints[1] if len(ints) > 1 else 0,
                "params": _plain_params(tokens),
            }
            if strings:
                entry["text" if kw in ("TEXT", "VTEXT") else "path"] = strings[-1]
            layers.append(entry)
            continue
        unknown.append({"line": line_no, "keyword": kw})

    return {
        "width": width,
        "height": height,
        "fps": fps,
        "duration": duration,
        "durationInFrames": duration,
        "layers": layers,
        "captions": captions,
        "audio": audio,
        "audio_files": audio_files,
        "score": score,
        "render": render,
        "counts": {
            "layers": len(layers),
            "captions": len(captions),
            "audio": len(audio) + len(audio_files) + (1 if score else 0),
            "unknown": len(unknown),
            "directives_total": total,
        },
        "directive_counts": directive_counts,
        "unknown": unknown,
    }


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------

def tool_list_compositions(args: dict) -> dict:
    if rr is None:
        return _tool_error(f"Python SDK unavailable: {_RR_IMPORT_ERR}", "ERR_SDK")
    inp = args.get("input")
    if not isinstance(inp, str) or not inp:
        return _tool_error("list_compositions requires string 'input'", "ERR_INVALID_ARGS")
    if not Path(inp).exists() and "\n" not in inp:
        return _tool_error(f"input path not found: {inp}", "ERR_NOT_FOUND")
    comps = rr.get_compositions(inp)
    return _result({"compositions": comps})


def tool_validate_scene(args: dict) -> dict:
    scene = args.get("scene")
    if not isinstance(scene, str):
        return _tool_error("validate_scene requires string 'scene'", "ERR_INVALID_ARGS")
    asset_root = args.get("asset_root")
    prepended = False
    if rr is not None:
        dsl_detect = rr._is_dsl_detectable(scene)
        input_text = ("" if dsl_detect else "RSCENE\n") + scene + "\nRENDER raw 0 1\n"
        prepended = not dsl_detect
    else:
        input_text = scene + "\nRENDER raw 0 1\n"
    cmd = [BINARY]
    if asset_root:
        cmd += ["--asset-root", str(asset_root)]
    try:
        res = subprocess.run(
            cmd,
            input=input_text.encode("utf-8"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=120,
        )
    except Exception as exc:
        return _tool_error(f"failed to run validator: {exc}", "ERR_VALIDATOR")
    errors = []
    raw_err = res.stderr.decode("utf-8", "replace").strip()
    for line in raw_err.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if prepended and isinstance(obj.get("line"), int) and obj["line"] >= 1:
                obj["line"] = max(1, obj["line"] - 1)
            errors.append(obj)
        except json.JSONDecodeError:
            errors.append({"level": "error", "message": line})
    return _result({
        "valid": res.returncode == 0,
        "returncode": res.returncode,
        "errors": errors,
    })


def _png_dims(png: bytes) -> tuple[int, int]:
    if len(png) >= 24 and png[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
    return 0, 0


def tool_render_still(args: dict) -> dict:
    if rr is None:
        return _tool_error(f"Python SDK unavailable: {_RR_IMPORT_ERR}", "ERR_SDK")
    scene = args.get("scene")
    scene_path = args.get("scene_path")
    if not isinstance(scene, str) and not isinstance(scene_path, str):
        return _tool_error("render_still requires 'scene' text or 'scene_path'", "ERR_INVALID_ARGS")
    if not isinstance(scene, str):
        p = Path(scene_path)
        if not p.exists():
            return _tool_error(f"scene_path not found: {scene_path}", "ERR_NOT_FOUND")
        scene = p.read_text(encoding="utf-8")
    frame = args.get("frame", 0)
    if not isinstance(frame, int) or frame < 0:
        return _tool_error("frame must be a non-negative integer", "ERR_INVALID_ARGS")
    out = args.get("out")
    if not out:
        safe = hashlib.sha256(scene.encode()).hexdigest()[:12]
        out = str(Path(tempfile.gettempdir()) / f"remotion-rattle-mcp-still-{safe}-f{frame}.png")
    asset_root = args.get("asset_root")
    if asset_root is None and isinstance(scene_path, str):
        candidate = str(Path(scene_path).resolve().parent)
        asset_root = candidate if Path(candidate).is_dir() else None
    png = rr.render_still(scene, frame=int(frame), asset_root=asset_root)
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png)
    w, h = _png_dims(png)
    digest = hashlib.sha256(png).hexdigest()
    return _result({
        "ok": True,
        "output": str(out_path.resolve()),
        "frame": int(frame),
        "bytes": len(png),
        "sha256": digest,
        "width": w,
        "height": h,
    })


def tool_render_video(args: dict) -> dict:
    if rr is None:
        return _tool_error(f"Python SDK unavailable: {_RR_IMPORT_ERR}", "ERR_SDK")
    scene_path = args.get("scene_path")
    out = args.get("out")
    if not isinstance(scene_path, str) or not isinstance(out, str):
        return _tool_error("render_video requires 'scene_path' and 'out'", "ERR_INVALID_ARGS")
    p = Path(scene_path)
    if not p.exists():
        return _tool_error(f"scene_path not found: {scene_path}", "ERR_NOT_FOUND")
    codec = args.get("codec", "h264")
    frame_range = args.get("frame_range")
    if isinstance(frame_range, list) and len(frame_range) == 2:
        frame_range = (int(frame_range[0]), int(frame_range[1]))
    asset_root = args.get("asset_root")
    if asset_root is None:
        asset_root = str(p.resolve().parent)
    muted = args.get("muted", True)
    res = rr.render_media(
        str(p),
        out,
        codec=codec,
        frame_range=frame_range,
        muted=bool(muted),
        asset_root=asset_root,
        crf=args.get("crf"),
    )
    out_path = Path(res["output"])
    digest = hashlib.sha256(out_path.read_bytes()).hexdigest() if out_path.exists() else ""
    summary = {
        "ok": True,
        "output": res["output"],
        "outputPath": res["outputPath"],
        "bytes": res["sizeInBytes"],
        "frames": res["frames"],
        "width": res["width"],
        "height": res["height"],
        "fps": res["fps"],
        "codec": res["codec"],
        "sha256": digest,
    }
    return _result(summary)


def tool_inspect_timeline(args: dict) -> dict:
    scene = args.get("scene")
    if not isinstance(scene, str):
        return _tool_error("inspect_timeline requires string 'scene'", "ERR_INVALID_ARGS")
    return _result(inspect_timeline_scene(scene))


def tool_director_audit_video(args: dict) -> dict:
    if ai_director is None:
        return _tool_error(f"AI Director module unavailable: {_DIR_IMPORT_ERR}", "ERR_DIRECTOR")
    video_path = args.get("video_path")
    rscene_path = args.get("rscene_path")
    scene = args.get("scene")
    if not any(isinstance(v, str) and v for v in (video_path, rscene_path, scene)):
        return _tool_error("director_audit_video requires 'video_path', 'rscene_path', or 'scene'", "ERR_INVALID_ARGS")
    if isinstance(video_path, str) and not Path(video_path).exists():
        return _tool_error(f"video_path not found: {video_path}", "ERR_NOT_FOUND")
    if isinstance(rscene_path, str) and not Path(rscene_path).exists():
        return _tool_error(f"rscene_path not found: {rscene_path}", "ERR_NOT_FOUND")
    report = ai_director.audit_video(
        video_path=video_path,
        rscene_path=rscene_path,
        rscene_text=scene,
        asset_root=args.get("asset_root"),
        max_frames=int(args.get("max_frames", 90)),
        scale_width=int(args.get("scale_width", 640)) if args.get("scale_width") is not None else 640,
    )
    if not bool(args.get("include_waveform", False)):
        report["luminance"].pop("waveform", None)
        report["temporal"].pop("timeline", None)
    return _result(report)


def tool_director_self_heal_rscene(args: dict) -> dict:
    if ai_director is None:
        return _tool_error(f"AI Director module unavailable: {_DIR_IMPORT_ERR}", "ERR_DIRECTOR")
    scene = args.get("scene")
    scene_path = args.get("scene_path")
    if not isinstance(scene, str) and not isinstance(scene_path, str):
        return _tool_error("director_self_heal_rscene requires 'scene' or 'scene_path'", "ERR_INVALID_ARGS")
    if isinstance(scene_path, str) and not Path(scene_path).exists():
        return _tool_error(f"scene_path not found: {scene_path}", "ERR_NOT_FOUND")
    res = ai_director.self_heal_rscene(
        scene_text=scene,
        scene_path=scene_path,
        asset_root=args.get("asset_root"),
        max_iterations=int(args.get("max_iterations", 2)),
        out_rscene=args.get("out_rscene"),
        before_after_png=args.get("before_after_png"),
        binary=BINARY,
    )
    compact = {k: v for k, v in res.items() if k not in ("before_audit", "after_audit")}
    return _result(compact)


def tool_director_diff_frames(args: dict) -> dict:
    if ai_director is None:
        return _tool_error(f"AI Director module unavailable: {_DIR_IMPORT_ERR}", "ERR_DIRECTOR")
    src_a = args.get("source_a")
    src_b = args.get("source_b")
    if not isinstance(src_a, str) or not isinstance(src_b, str):
        return _tool_error("director_diff_frames requires 'source_a' and 'source_b'", "ERR_INVALID_ARGS")
    if not Path(src_a).exists():
        return _tool_error(f"source_a not found: {src_a}", "ERR_NOT_FOUND")
    if not Path(src_b).exists():
        return _tool_error(f"source_b not found: {src_b}", "ERR_NOT_FOUND")
    res = ai_director.diff_frames(
        source_a=src_a,
        source_b=src_b,
        frame_a=int(args.get("frame_a", 0)),
        frame_b=int(args.get("frame_b", 0)),
        heatmap_out=args.get("heatmap_out"),
        amplify=float(args.get("amplify", 5.0)),
    )
    return _result(res)


def tool_director_check_layout(args: dict) -> dict:
    if ai_director is None:
        return _tool_error(f"AI Director module unavailable: {_DIR_IMPORT_ERR}", "ERR_DIRECTOR")
    scene = args.get("scene")
    scene_path = args.get("scene_path")
    asset_root = args.get("asset_root")
    if not isinstance(scene, str):
        if not isinstance(scene_path, str):
            return _tool_error("director_check_layout requires 'scene' or 'scene_path'", "ERR_INVALID_ARGS")
        p = Path(scene_path)
        if not p.exists():
            return _tool_error(f"scene_path not found: {scene_path}", "ERR_NOT_FOUND")
        scene = p.read_text(encoding="utf-8")
        if asset_root is None:
            asset_root = str(p.resolve().parent)
    margin = float(args.get("safe_margin_ratio", 0.05))
    return _result(ai_director.check_layout(scene, asset_root=asset_root, safe_margin_ratio=margin))


TOOL_HANDLERS = {
    "list_compositions": tool_list_compositions,
    "validate_scene": tool_validate_scene,
    "render_still": tool_render_still,
    "render_video": tool_render_video,
    "inspect_timeline": tool_inspect_timeline,
    "director_audit_video": tool_director_audit_video,
    "director_self_heal_rscene": tool_director_self_heal_rscene,
    "director_diff_frames": tool_director_diff_frames,
    "director_check_layout": tool_director_check_layout,
}


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 transport
# ---------------------------------------------------------------------------

def _error_response(req_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_message(msg) -> dict | None:
    if not isinstance(msg, dict):
        return _error_response(None, -32600, "Invalid Request")
    has_id = "id" in msg
    req_id = msg.get("id")
    method = msg.get("method")
    if not isinstance(method, str):
        if not has_id:
            return None
        return _error_response(req_id, -32600, "Invalid Request: missing method")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    is_notification = (not has_id) or method.startswith("notifications/")
    if method == "notifications/initialized" or (method.startswith("notifications/") and not has_id):
        return None
    if is_notification:
        return None
    try:
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str):
                return _error_response(req_id, -32602, "Invalid params: missing tool name")
            if name not in TOOL_NAMES:
                return _error_response(req_id, -32602, f"Unknown tool: {name}")
            args = params.get("arguments")
            if args is None:
                args = {}
            if not isinstance(args, dict):
                return _error_response(req_id, -32602, "Invalid params: arguments must be an object")
            try:
                result = TOOL_HANDLERS[name](args)
            except Exception as exc:
                result = _tool_error(f"{name} failed: {exc}", "ERR_TOOL_EXCEPTION")
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        return _error_response(req_id, -32601, f"Method not found: {method}")
    except Exception as exc:  # pragma: no cover - defensive
        return _error_response(req_id, -32603, f"Internal error: {exc}")


def _write_message(out_stream, response: dict, framed: bool) -> None:
    payload = json.dumps(response, separators=(",", ":")).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
        out_stream.write(header)
        out_stream.write(payload)
    else:
        out_stream.write(payload + b"\n")
    out_stream.flush()


def serve(stdin=None, stdout=None) -> int:
    if stdin is None:
        stdin = sys.stdin.buffer
    if stdout is None:
        stdout = sys.stdout.buffer
    while True:
        try:
            line = stdin.readline()
        except (KeyboardInterrupt, BrokenPipeError):
            return 0
        if not line:
            return 0
        stripped = line.strip()
        if not stripped:
            continue
        framed = False
        try:
            if stripped.lower().startswith(b"content-length:"):
                framed = True
                headers_len = 0
                length = None
                hdr = stripped
                while True:
                    if b":" in hdr:
                        k, v = hdr.split(b":", 1)
                        if k.strip().lower() == b"content-length":
                            length = int(v.strip())
                    hdr = stdin.readline()
                    if not hdr:
                        return 0
                    if hdr in (b"\r\n", b"\n") or not hdr.strip():
                        break
                if length is None:
                    resp = _error_response(None, -32700, "Parse error: missing Content-Length")
                    _write_message(stdout, resp, True)
                    continue
                body = stdin.read(length)
                if len(body) < length:
                    return 0
                msg = json.loads(body.decode("utf-8"))
            else:
                msg = json.loads(stripped.decode("utf-8"))
        except json.JSONDecodeError:
            _write_message(stdout, _error_response(None, -32700, "Parse error"), framed)
            continue
        except Exception as exc:
            _write_message(stdout, _error_response(None, -32700, f"Parse error: {exc}"), framed)
            continue
        if isinstance(msg, list):
            # batch request
            responses = []
            for item in msg:
                res = handle_message(item)
                if res is not None:
                    responses.append(res)
            if responses:
                _write_message(stdout, responses if len(responses) > 1 else responses[0], framed)
            continue
        response = handle_message(msg)
        if response is not None:
            try:
                _write_message(stdout, response, framed)
            except (BrokenPipeError, OSError):
                return 0


def main() -> int:
    return serve()


if __name__ == "__main__":
    sys.exit(main())
