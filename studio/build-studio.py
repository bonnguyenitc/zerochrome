#!/usr/bin/env python3
"""Self-contained Remotion Studio v5 HTML generator for remotion-rattle.

Reads rendered artifacts from build/render/ (remotion-rattle.mp4, soundtrack.wav,
contact_sheet.png) and formal proof modules from specs/src/*.antt, and emits a
single offline-playable standalone HTML Studio with embedded base64 media.

Stdlib only (Python 3).
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import math
import re
import struct
import sys
import wave
from pathlib import Path
from typing import Any

_STUDIO_DIR = Path(__file__).resolve().parent
if str(_STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(_STUDIO_DIR))

import v5_frontend  # noqa: E402
import v6_frontend  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RENDER_DIR = REPO_ROOT / "build" / "render"
DEFAULT_SPECS_DIR = REPO_ROOT / "specs" / "src"
DEFAULT_CRATES_DIR = REPO_ROOT / "crates"
DEFAULT_OUT_HTML = REPO_ROOT / "studio" / "index.html"
DEFAULT_MEGA_SCENE = REPO_ROOT / "examples" / "rattle_mega_showcase.rscene"
DEFAULT_EXAMPLE_SCENE = REPO_ROOT / "examples" / "product_launch.rscene"
DEFAULT_SCENES_RT = REPO_ROOT / "crates" / "remotion_cli" / "src" / "scenes.rt"

MODULE_ORDER = ["Timeline", "Animate", "Layout", "Render", "Media", "ThreeD", "Effects"]

# Studio v5 `.rscene` directive vocabulary (33 keywords: 3 control + 30 content).
CONTROL_DIRECTIVES: frozenset[str] = frozenset({"RSCENE", "RENDER", "CONFIG"})
V4_CONTENT_DIRECTIVES: frozenset[str] = frozenset(
    {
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
    }
)
V5_CONTENT_DIRECTIVES: frozenset[str] = frozenset(
    {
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
CONTENT_DIRECTIVES: frozenset[str] = V4_CONTENT_DIRECTIVES | V5_CONTENT_DIRECTIVES
KNOWN_DIRECTIVES: frozenset[str] = CONTROL_DIRECTIVES | CONTENT_DIRECTIVES
MEDIA_PATH_DIRECTIVES: frozenset[str] = frozenset({"IMG", "IMG_MASK", "VIDEO", "SPRITE", "AUDIO_FILE"})

CRATE_ORDER = [
    "remotion_core",
    "remotion_animate",
    "remotion_render",
    "remotion_media",
    "remotion_3d",
    "remotion_fx",
    "remotion_cli",
]

CRATE_ROLES: dict[str, str] = {
    "remotion_core": "Timeline, Sequence/Loop/Freeze/Series, PRNG & Flexbox",
    "remotion_animate": "Q16.16 fixed-point interpolate, easings, springs & trig",
    "remotion_render": "2D vector compositor, blend modes, blur, captions & synth audio",
    "remotion_media": "QOI/BMP/PPM masked decoders, WAV mixer & <Video> timing",
    "remotion_3d": "Pure-Rattle 3D Q16.16 math, Lambert rasterizer & 3D meshes",
    "remotion_fx": "Noise, light leaks, LUTs, AA vector fonts & motion blur",
    "remotion_cli": "Native x86-64 CLI, v5 Scene Graph DSL runtime & showcase",
}

# Fallback 4-cue <Captions> track synced across the 150-frame flagship showcase
# (overridden automatically when CaptionCue entries are found in scenes.rt).
DEFAULT_CAPTION_CUES: list[dict[str, Any]] = [
    {
        "id": "cap1",
        "name": "REMOTION IN RATTLE VERIFIED VIDEO ENGINE",
        "from": 0,
        "duration": 38,
        "kind": "caption",
        "detail": "<Captions> frames 0–37 · live word-highlighted pill",
    },
    {
        "id": "cap2",
        "name": "SPRING PHYSICS AND FLEXBOX LAYOUT",
        "from": 38,
        "duration": 38,
        "kind": "caption",
        "detail": "<Captions> frames 38–75 · live word-highlighted pill",
    },
    {
        "id": "cap3",
        "name": "VECTOR TRANSFORMS BLEND MODES AND AUDIO",
        "from": 76,
        "duration": 38,
        "kind": "caption",
        "detail": "<Captions> frames 76–113 · live word-highlighted pill",
    },
    {
        "id": "cap4",
        "name": "FORMALLY PROVED IN ANTT ZERO UNDEFINED BEHAVIOR",
        "from": 114,
        "duration": 36,
        "kind": "caption",
        "detail": "<Captions> frames 114–149 · live word-highlighted pill",
    },
]

# Built-in Scene Graph DSL example used when examples/product_launch.rscene is absent.
DEFAULT_SCENE_DSL = """RSCENE
# Product Launch Demo — 640x360 @ 30fps (120 frames = 4.0s)
CONFIG 640 360 30 120

# Scene 1 (0..60): Hero launch card with external <Img>, frosted glass, and typography
BG 0 60 12 16 38 6 9 22
GLOW 0 60 320 140 210 124 58 237 115
GLOW 0 60 510 80 120 34 211 238 68
STAR 0 60 320 96 58 26 5 3 124 58 237 95
IMG 4 56 276 16 276 48 88 88 245 3 "/home/antigravity/remotion-rattle/examples/assets/logo.ppm"
BLUR 8 52 96 150 448 112 5
RECT 8 52 96 166 96 150 448 112 16 18 24 44 170 3
TEXT 10 50 320 190 172 3 248 250 252 3 "RATTLE STUDIO"
TEXT 16 44 320 232 218 2 34 211 238 2 "BUILT WITH SCENE DSL"

# Scene 2 (60..120): Metrics & capability showcase with animated bars
BG 60 60 10 22 40 5 10 20
GLOW 60 60 160 180 180 34 211 238 95
GLOW 60 60 500 180 170 16 185 129 85
BLUR 62 58 64 56 512 214 5
RECT 62 58 64 72 64 56 512 214 14 14 20 38 175 2
TEXT 64 56 320 74 74 2 248 250 252 1 "NATIVE X86-64 VIDEO ENGINE"
BAR 68 50 110 126 420 22 124 58 237 3
BAR 74 44 110 166 420 22 34 211 238 2
BAR 80 38 110 206 420 22 16 185 129 1
RING 64 56 530 92 22 15 34 211 238 190
CIRCLE 66 54 110 248 530 248 6 10 245 158 11 230 2

# Timed <Captions> track with word-level highlighting
CAPTION 0 30 "INTRODUCING REMOTION IN RATTLE"
CAPTION 30 60 "DECLARATIVE SCENE GRAPH WITH EXTERNAL MEDIA"
CAPTION 60 90 "FROSTED GLASS BLUR AND SMOOTH TYPOGRAPHY"
CAPTION 90 120 "ZERO ALLOCATION NATIVE FOUR CORE RENDERING"

# Multi-track 44.1kHz Stereo Synth + Whoosh Soundtrack
AUDIO 0 60 110 110 28 0 50
AUDIO 0 30 220 330 20 1 30
AUDIO 30 30 330 440 20 1 70
AUDIO 56 8 180 880 32 3 50
AUDIO 60 60 146 146 28 0 50
AUDIO 60 30 293 440 20 1 35
AUDIO 90 30 440 587 22 1 65
"""


def parse_caption_cues_from_scenes_rt(scenes_rt_path: Path) -> list[dict[str, Any]]:
    """Extract CaptionCue entries from scenes.rt if present, else use defaults."""
    if not scenes_rt_path.is_file():
        return [dict(c) for c in DEFAULT_CAPTION_CUES]

    text = scenes_rt_path.read_text(encoding="utf-8", errors="replace")
    struct_re = re.compile(
        r'CaptionCue\s*\{\s*start_frame\s*:\s*(\d+)\s*,\s*end_frame\s*:\s*(\d+)\s*,\s*text\s*:\s*b"([^"]+)"\s*,?\s*\}'
    )
    ctor_re = re.compile(
        r'CaptionCue::new\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*b"([^"]+)"\s*\)'
    )
    matches: list[tuple[int, int, str]] = []
    for m in struct_re.finditer(text):
        matches.append((int(m.group(1)), int(m.group(2)), m.group(3)))
    if not matches:
        for m in ctor_re.finditer(text):
            matches.append((int(m.group(1)), int(m.group(2)), m.group(3)))

    if not matches:
        return [dict(c) for c in DEFAULT_CAPTION_CUES]

    cues: list[dict[str, Any]] = []
    for idx, (start_f, end_f, cue_text) in enumerate(matches, start=1):
        dur = max(1, end_f - start_f)
        cues.append(
            {
                "id": f"cap{idx}",
                "name": cue_text,
                "from": start_f,
                "duration": dur,
                "kind": "caption",
                "detail": f"<Captions> frames {start_f}–{start_f + dur - 1} · live word-highlighted pill",
            }
        )
    return cues


def build_timeline_tracks(scenes_rt_path: Path = DEFAULT_SCENES_RT) -> list[dict[str, Any]]:
    """Build the 5-track Remotion Studio timeline (V1, V2, FX, C1 <Captions>, A1)."""
    caption_clips = parse_caption_cues_from_scenes_rt(scenes_rt_path)
    return [
        {
            "id": "v1",
            "label": "V1",
            "sublabel": "Video 1",
            "accent": "#7c3aed",
            "clips": [
                {
                    "id": "scene1",
                    "name": "Scene 1: Hero Title",
                    "from": 0,
                    "duration": 42,
                    "kind": "sequence",
                    "detail": "Gradient + starfield + spring emblem + SVG Bezier + smooth kinetic typography",
                },
                {
                    "id": "scene3",
                    "name": "Scene 3: Vector & Blend",
                    "from": 72,
                    "duration": 46,
                    "kind": "sequence",
                    "detail": "Transform2D rect + orbiting star + <Loop> rings + Screen/Add blend + synth spectrum",
                },
            ],
        },
        {
            "id": "v2",
            "label": "V2",
            "sublabel": "Video 2",
            "accent": "#22d3ee",
            "clips": [
                {
                    "id": "scene2",
                    "name": "Scene 2: Animate & Flex",
                    "from": 34,
                    "duration": 46,
                    "kind": "sequence",
                    "detail": "flex_col_item tracks (Linear, QuadOut, CubicIO, Spring) + frosted Bezier card",
                },
                {
                    "id": "scene4",
                    "name": "Scene 4: Verified Outro",
                    "from": 110,
                    "duration": 40,
                    "kind": "sequence",
                    "detail": "Frosted-glass flex_row_item spring badge cards + 100% verified AnTT + x86-64 banner",
                },
            ],
        },
        {
            "id": "fx",
            "label": "FX",
            "sublabel": "Transitions",
            "accent": "#f59e0b",
            "clips": [
                {
                    "id": "fx1",
                    "name": "SlideLeft",
                    "from": 34,
                    "duration": 8,
                    "kind": "transition",
                    "detail": "TransitionKind::SlideLeft · Easing::CubicInOut",
                },
                {
                    "id": "fx2",
                    "name": "WipeLeft",
                    "from": 72,
                    "duration": 8,
                    "kind": "transition",
                    "detail": "TransitionKind::WipeLeft · Easing::Smoothstep",
                },
                {
                    "id": "fx3",
                    "name": "IrisWipe",
                    "from": 110,
                    "duration": 8,
                    "kind": "transition",
                    "detail": "TransitionKind::IrisWipe · Easing::CubicOut",
                },
            ],
        },
        {
            "id": "c1",
            "label": "C1",
            "sublabel": "<Captions>",
            "accent": "#ec4899",
            "clips": caption_clips,
        },
        {
            "id": "a1",
            "label": "A1",
            "sublabel": "Audio PCM",
            "accent": "#10b981",
            "clips": [
                {
                    "id": "audio1",
                    "name": "Stereo Synth + Transition SFX",
                    "from": 0,
                    "duration": 150,
                    "kind": "audio",
                    "detail": "44.1kHz 16-bit Stereo PCM · Bass pad + arpeggio + transition sweeps",
                },
            ],
        },
    ]


def load_default_scene_dsl(scene_path: Path = DEFAULT_EXAMPLE_SCENE) -> tuple[str, str]:
    """Load examples/product_launch.rscene if present, else fall back to built-in example."""
    if scene_path.is_file():
        try:
            content = scene_path.read_text(encoding="utf-8").strip()
            if content:
                rel = scene_path.relative_to(REPO_ROOT) if scene_path.is_relative_to(REPO_ROOT) else scene_path
                return content + "\n", str(rel)
        except OSError:
            pass
    return DEFAULT_SCENE_DSL.strip() + "\n", "built-in example"


TIMELINE_TRACKS: list[dict[str, Any]] = build_timeline_tracks()

DEFAULT_PROPS: dict[str, Any] = {
    "title": "REMOTION",
    "subtitle": "IN RATTLE",
    "tagline": "VERIFIED NATIVE VIDEO ENGINE",
    "badge1": "ZERO UB",
    "badge2": "ANTT PROVED",
    "badge3": "X86-64 ELF",
    "accent_r": 124,
    "accent_g": 58,
    "accent_b": 237,
}


def strip_antt_comment(line: str) -> str:
    """Remove `-- ...` line comments while keeping code intact."""
    idx = line.find("--")
    return line if idx == -1 else line[:idx]


def count_holes_in_text(text: str) -> int:
    """Count standalone AnTT hole tokens `?` outside comments."""
    total = 0
    for raw_line in text.splitlines():
        code = strip_antt_comment(raw_line)
        total += len(re.findall(r"(?<![A-Za-z0-9_'\-])\?(?![A-Za-z0-9_'\-])", code))
    return total


def parse_antt_file(path: Path) -> dict[str, Any]:
    """Dynamically parse top-level AnTT declarations (records, specs, theorems)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    declarations: list[dict[str, Any]] = []

    re_record = re.compile(r"^(?:pub\s+)?record\s+([A-Za-z0-9_'\-]+)(.*)$")
    re_data = re.compile(r"^(?:pub\s+)?data\s+([A-Za-z0-9_'\-]+)(.*)$")
    re_abbrev = re.compile(r"^(?:abbrev\s+pub|pub\s+abbrev|abbrev)\s+([A-Za-z0-9_'\-]+)(.*)$")
    re_axiom = re.compile(r"^(?:pub\s+)?axiom\s+([A-Za-z0-9_'\-]+)(.*)$")
    re_theorem = re.compile(r"^(?:pub\s+)?([A-Za-z0-9_'\-]+)(\s*(?:\{[^}]*\}\s*)*:.*)$")
    re_skip_prefix = re.compile(r"^(?:from\b|import\b|open\b|pub\s+mod\b|mod\b|module\b)")

    starts: list[tuple[int, str, str, str, bool]] = []

    for idx, raw_line in enumerate(lines):
        if not raw_line or raw_line[0].isspace():
            continue
        code = strip_antt_comment(raw_line).strip()
        if not code or re_skip_prefix.match(code):
            continue

        m = re_record.match(code)
        if m:
            starts.append((idx, "record", m.group(1), m.group(2).strip(), False))
            continue

        m = re_data.match(code)
        if m:
            starts.append((idx, "data", m.group(1), m.group(2).strip(), False))
            continue

        m = re_abbrev.match(code)
        if m:
            starts.append((idx, "spec", m.group(1), m.group(2).strip(), False))
            continue

        m = re_axiom.match(code)
        if m:
            starts.append((idx, "axiom", m.group(1), m.group(2).strip(), True))
            continue

        m = re_theorem.match(code)
        if m:
            name = m.group(1)
            rest = m.group(2).strip()
            eq_pos = rest.find("=")
            colon_pos = rest.find(":")
            if colon_pos != -1 and (eq_pos == -1 or colon_pos < eq_pos):
                starts.append((idx, "theorem", name, rest, False))
                continue

    for s_idx, (line_idx, kind, name, sig_head, is_axiom) in enumerate(starts):
        next_line_idx = starts[s_idx + 1][0] if s_idx + 1 < len(starts) else len(lines)
        block_lines = lines[line_idx:next_line_idx]

        sig_parts: list[str] = []
        if kind in ("record", "data"):
            fields: list[str] = []
            for cont in block_lines[1:]:
                if not cont.strip():
                    continue
                if not cont[0].isspace():
                    break
                c = strip_antt_comment(cont).strip()
                if c:
                    fields.append(c)
            if fields:
                sig_text = f"{sig_head} {{ " + "; ".join(fields) + " }"
            else:
                sig_text = sig_head
        else:
            if sig_head:
                sig_parts.append(sig_head)
            for cont in block_lines[1:]:
                if not cont.strip():
                    break
                if not cont[0].isspace():
                    break
                c = strip_antt_comment(cont).strip()
                if c:
                    sig_parts.append(c)
            sig_text = " ".join(sig_parts).strip()
            if sig_text.startswith(":"):
                sig_text = sig_text[1:].strip()

        sig_text = re.sub(r"\s+", " ", sig_text)
        block_text = "\n".join(block_lines)
        holes = count_holes_in_text(block_text)

        declarations.append(
            {
                "module": path.stem,
                "file": f"specs/src/{path.name}",
                "name": name,
                "kind": kind,
                "signature": sig_text,
                "line": line_idx + 1,
                "holes": holes,
                "is_axiom": is_axiom,
                "verified": (holes == 0 and not is_axiom),
            }
        )

    return {
        "name": path.stem,
        "file": f"specs/src/{path.name}",
        "declarations": declarations,
        "count": len(declarations),
        "theorem_count": sum(1 for d in declarations if d["kind"] == "theorem"),
        "spec_count": sum(1 for d in declarations if d["kind"] in ("spec", "record", "data")),
        "holes": sum(d["holes"] for d in declarations),
        "axioms": sum(1 for d in declarations if d["is_axiom"]),
    }


def parse_all_specs(specs_dir: Path) -> dict[str, Any]:
    """Parse all *.antt files in specs_dir (skipping pure module index Lib.antt)."""
    if not specs_dir.is_dir():
        return {
            "modules": [],
            "total_declarations": 0,
            "total_theorems": 0,
            "total_specs": 0,
            "total_holes": 0,
            "total_axioms": 0,
        }

    antt_files = sorted(specs_dir.glob("*.antt"))

    def sort_key(p: Path) -> tuple[int, str]:
        try:
            return (MODULE_ORDER.index(p.stem), p.stem)
        except ValueError:
            return (len(MODULE_ORDER), p.stem)

    modules: list[dict[str, Any]] = []
    for path in sorted(antt_files, key=sort_key):
        if path.stem == "Lib":
            continue
        parsed = parse_antt_file(path)
        if parsed["count"] > 0:
            modules.append(parsed)

    return {
        "modules": modules,
        "total_declarations": sum(m["count"] for m in modules),
        "total_theorems": sum(m["theorem_count"] for m in modules),
        "total_specs": sum(m["spec_count"] for m in modules),
        "total_holes": sum(m["holes"] for m in modules),
        "total_axioms": sum(m["axioms"] for m in modules),
    }


def scan_workspace_crates(crates_dir: Path = DEFAULT_CRATES_DIR) -> list[dict[str, Any]]:
    """Dynamically discover all remotion_* Rattle crates, their .rt sources, and LOC."""
    if not crates_dir.is_dir():
        return []

    found_dirs = [d for d in crates_dir.iterdir() if d.is_dir() and d.name.startswith("remotion_")]

    def sort_key(p: Path) -> tuple[int, str]:
        try:
            return (CRATE_ORDER.index(p.name), p.name)
        except ValueError:
            return (len(CRATE_ORDER), p.name)

    crates: list[dict[str, Any]] = []
    for cdir in sorted(found_dirs, key=sort_key):
        src_dir = cdir / "src"
        rt_files = sorted(src_dir.glob("*.rt")) if src_dir.is_dir() else []
        total_lines = 0
        for rf in rt_files:
            try:
                total_lines += len(rf.read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                pass
        crates.append(
            {
                "name": cdir.name,
                "role": CRATE_ROLES.get(cdir.name, "Rattle video engine crate"),
                "files": [rf.name for rf in rt_files],
                "file_count": len(rt_files),
                "lines": total_lines,
            }
        )
    return crates


def parse_rscene_config(scene_text: str) -> tuple[int, int, int, int] | None:
    """Extract unclamped (width, height, fps, duration) from CONFIG in an .rscene file (min 1)."""
    result: tuple[int, int, int, int] | None = None
    for raw in scene_text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) >= 5 and parts[0].upper() == "CONFIG":
            try:
                w = max(1, int(parts[1]))
                h = max(1, int(parts[2]))
                f = max(1, int(parts[3]))
                d = max(1, int(parts[4]))
                result = (w, h, f, d)
            except ValueError:
                pass
    return result


def classify_scene_directives(scene_text: str) -> dict[str, Any]:
    """Classify `.rscene` directives using the full v5 33-keyword vocabulary."""
    cfg = parse_rscene_config(scene_text)
    width, height, fps, duration = cfg if cfg is not None else (640, 360, 30, 120)
    directives = 0
    layers = 0
    captions = 0
    audio = 0
    images = 0
    known: list[str] = []
    unknown: list[str] = []
    media: list[str] = []

    for raw in scene_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if not parts:
            continue
        cmd = parts[0]
        directives += 1
        if cmd not in KNOWN_DIRECTIVES:
            unknown.append(cmd)
            continue
        known.append(cmd)
        if cmd in MEDIA_PATH_DIRECTIVES:
            media.append(cmd)
        if cmd in CONTROL_DIRECTIVES:
            continue
        if cmd == "CAPTION":
            captions += 1
        elif cmd in ("AUDIO", "AUDIO_FILE", "SCORE"):
            audio += 1
        else:
            layers += 1
            if cmd in ("IMG", "IMG_MASK", "VIDEO", "SPRITE"):
                images += 1

    return {
        "width": width,
        "height": height,
        "fps": fps,
        "duration": duration,
        "directives": directives,
        "known": known,
        "unknown": unknown,
        "media": media,
        "layers": layers,
        "captions": captions,
        "audio": audio,
        "images": images,
    }


def extract_wav_waveform(wav_path: Path, num_bars: int = 150) -> dict[str, Any]:
    """Extract peak stereo waveform buckets from soundtrack.wav using stdlib wave."""
    if wav_path.is_file():
        try:
            with wave.open(str(wav_path), "rb") as wf:
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                sample_rate = wf.getframerate()
                total_frames = wf.getnframes()
                raw = wf.readframes(total_frames)

            duration_sec = round(total_frames / sample_rate, 2) if sample_rate > 0 else 0.0
            peaks_l: list[float] = []
            peaks_r: list[float] = []

            if sampwidth == 2 and total_frames > 0 and channels >= 1:
                total_samples = total_frames * channels
                samples = struct.unpack(f"<{total_samples}h", raw[: total_samples * 2])
                for b in range(num_bars):
                    start_f = int(b * total_frames / num_bars)
                    end_f = min(total_frames, max(start_f + 1, int((b + 1) * total_frames / num_bars)))
                    stride = max(1, (end_f - start_f) // 64)
                    max_l = 0
                    max_r = 0
                    for f in range(start_f, end_f, stride):
                        base = f * channels
                        vl = abs(samples[base])
                        vr = abs(samples[base + 1]) if channels > 1 else vl
                        if vl > max_l:
                            max_l = vl
                        if vr > max_r:
                            max_r = vr
                    peaks_l.append(round(min(1.0, max_l / 32768.0), 3))
                    peaks_r.append(round(min(1.0, max_r / 32768.0), 3))
            else:
                peaks_l = [0.25] * num_bars
                peaks_r = [0.25] * num_bars

            return {
                "present": True,
                "sample_rate": sample_rate,
                "channels": channels,
                "sample_width": sampwidth,
                "total_samples": total_frames,
                "duration_sec": duration_sec,
                "size_bytes": wav_path.stat().st_size,
                "peaks_l": peaks_l,
                "peaks_r": peaks_r,
            }
        except (wave.Error, OSError, struct.error):
            pass

    peaks_l = []
    peaks_r = []
    transition_centers = (37, 75, 113)
    for i in range(num_bars):
        base = 0.24 + 0.16 * abs(math.sin(i * 0.22)) + 0.10 * abs(math.cos(i * 0.57))
        sfx = sum(0.45 * math.exp(-((i - c) ** 2) / 10.0) for c in transition_centers)
        pl = round(min(0.95, base + sfx), 3)
        pr = round(min(0.95, base * 0.92 + 0.06 * abs(math.sin(i * 0.35 + 0.7)) + sfx), 3)
        peaks_l.append(pl)
        peaks_r.append(pr)

    return {
        "present": False,
        "sample_rate": 44100,
        "channels": 2,
        "sample_width": 2,
        "total_samples": 44100 * 5,
        "duration_sec": 5.0,
        "size_bytes": 0,
        "peaks_l": peaks_l,
        "peaks_r": peaks_r,
    }


def encode_file_data_uri(path: Path, mime: str) -> tuple[str, int]:
    """Read a binary file and return (data_uri, size_bytes)."""
    data = path.read_bytes()
    b64 = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{b64}", len(data)


def format_bytes(num_bytes: int) -> str:
    """Format byte size cleanly for UI metadata."""
    if num_bytes <= 0:
        return "0 B"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def format_clock_py(seconds: float) -> str:
    """Format seconds as MM:SS.CC."""
    clamped = max(0.0, seconds)
    mins = int(clamped // 60)
    secs = int(clamped % 60)
    hundredths = int(round((clamped - math.floor(clamped)) * 100))
    if hundredths >= 100:
        secs += 1
        hundredths = 0
    return f"{mins:02d}:{secs:02d}.{hundredths:02d}"


def safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for embedding inside an inline <script> tag."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("</", "<\\/").replace("<!--", "<\\!--")


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>REMOTION IN RATTLE // STUDIO</title>
  <meta name="description" content="Self-contained Remotion Studio player, interactive multi-track timeline, inputProps editor, and AnTT formal proofs inspector for remotion-rattle." />
  <style>
    :root {
      --bg-canvas: #0b0e14;
      --bg-panel: #121722;
      --bg-elevated: #171e2c;
      --bg-hover: #1d2638;
      --border: #222a3a;
      --border-strong: #2f3b52;
      --text-primary: #eef2ff;
      --text-secondary: #9aa7bf;
      --text-muted: #66758f;
      --accent-violet: #7c3aed;
      --accent-violet-hi: #8b5cf6;
      --accent-cyan: #22d3ee;
      --accent-emerald: #10b981;
      --accent-amber: #f59e0b;
      --accent-rose: #f43f5e;
      --font-sans: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      --font-mono: ui-monospace, "SFMono-Regular", "JetBrains Mono", "Fira Code", Menlo, Monaco, Consolas, monospace;
      --radius-sm: 6px;
      --radius-md: 10px;
      --radius-lg: 14px;
    }

    *, *::before, *::after {
      box-sizing: border-box;
    }

    html, body {
      margin: 0;
      padding: 0;
      width: 100%;
      height: 100%;
      background: var(--bg-canvas);
      color: var(--text-primary);
      font-family: var(--font-sans);
      font-size: 13px;
      line-height: 1.45;
      -webkit-font-smoothing: antialiased;
      overflow: hidden;
    }

    .studio-shell {
      display: grid;
      grid-template-rows: 52px minmax(0, 1fr) 276px;
      height: 100vh;
      width: 100vw;
      background: var(--bg-canvas);
    }

    /* ================= TOP BAR ================= */
    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      padding: 0 16px;
      background: var(--bg-panel);
      border-bottom: 1px solid var(--border);
      z-index: 20;
      min-width: 0;
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-shrink: 0;
    }

    .brand-icon {
      width: 28px;
      height: 28px;
      border-radius: 7px;
      background: linear-gradient(135deg, var(--accent-violet), #4f46e5 62%, var(--accent-cyan));
      display: grid;
      place-items: center;
      box-shadow: 0 0 0 1px rgba(255,255,255,0.12) inset, 0 4px 14px rgba(124,58,237,0.35);
      flex-shrink: 0;
    }

    .brand h1 {
      margin: 0;
      font-family: var(--font-mono);
      font-size: 12.5px;
      font-weight: 700;
      letter-spacing: 0.06em;
      color: var(--text-primary);
      white-space: nowrap;
    }

    .brand h1 .slash {
      color: var(--accent-cyan);
      margin: 0 4px;
    }

    .brand h1 .studio-tag {
      color: var(--text-secondary);
      font-weight: 600;
    }

    .comp-meta {
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 5px 12px;
      background: var(--bg-canvas);
      border: 1px solid var(--border);
      border-radius: 999px;
      font-family: var(--font-mono);
      font-size: 11.5px;
      color: var(--text-secondary);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .comp-meta .dot {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: var(--accent-cyan);
      box-shadow: 0 0 8px rgba(34,211,238,0.8);
      flex-shrink: 0;
    }

    .verified-badge {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 5px 11px;
      border-radius: 999px;
      background: rgba(16, 185, 129, 0.11);
      border: 1px solid rgba(16, 185, 129, 0.36);
      color: #6ee7b7;
      font-family: var(--font-mono);
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
      transition: background 0.16s ease, border-color 0.16s ease, transform 0.12s ease;
      flex-shrink: 0;
    }

    .verified-badge:hover {
      background: rgba(16, 185, 129, 0.18);
      border-color: rgba(16, 185, 129, 0.6);
      transform: translateY(-0.5px);
    }

    /* ================= WORKSPACE ================= */
    .workspace {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 432px;
      min-height: 0;
      overflow: hidden;
    }

    /* ================= VIEWPORT STAGE ================= */
    .stage-column {
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 14px;
      padding: 18px 22px 14px;
      min-width: 0;
      min-height: 0;
      position: relative;
      background:
        radial-gradient(ellipse 65% 55% at 50% 42%, rgba(124, 58, 237, 0.09), transparent 72%),
        radial-gradient(ellipse 45% 40% at 50% 60%, rgba(34, 211, 238, 0.05), transparent 75%),
        var(--bg-canvas);
    }

    .viewport-wrapper {
      position: relative;
      width: min(100%, 780px);
      max-height: calc(100% - 62px);
      aspect-ratio: var(--comp-aspect, 16 / 9);
      display: flex;
      align-items: center;
      justify-content: center;
      border-radius: var(--radius-lg);
      background: #06080d;
      border: 1px solid rgba(124, 58, 237, 0.32);
      box-shadow:
        0 0 0 1px rgba(34, 211, 238, 0.12) inset,
        0 20px 54px rgba(0, 0, 0, 0.68),
        0 0 36px rgba(124, 58, 237, 0.16);
      overflow: hidden;
    }

    #studio-video {
      width: 100%;
      height: 100%;
      display: block;
      object-fit: contain;
      background: #05070b;
      cursor: pointer;
    }

    .viewport-hud {
      position: absolute;
      inset: 0;
      pointer-events: none;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      padding: 10px 12px;
      transition: opacity 0.18s ease;
    }

    .viewport-hud.hidden {
      opacity: 0;
    }

    .hud-row {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 8px;
      flex-wrap: wrap;
    }

    .hud-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 8px;
      border-radius: 6px;
      background: rgba(11, 14, 20, 0.78);
      border: 1px solid rgba(255, 255, 255, 0.11);
      backdrop-filter: blur(8px);
      font-family: var(--font-mono);
      font-size: 11px;
      color: var(--text-primary);
      font-variant-numeric: tabular-nums;
    }

    .hud-pill .k {
      color: var(--text-muted);
    }

    .hud-pill .v {
      color: var(--accent-cyan);
      font-weight: 600;
    }

    .hud-pill.fx-active {
      border-color: rgba(245, 158, 11, 0.5);
      color: #fcd34d;
    }

    .hud-clips {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }

    /* ================= TRANSPORT BAR ================= */
    .transport-bar {
      width: min(100%, 780px);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 7px 12px;
      background: var(--bg-panel);
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      box-shadow: 0 8px 24px rgba(0, 0, 0, 0.32);
      flex-shrink: 0;
    }

    .transport-group {
      display: flex;
      align-items: center;
      gap: 5px;
    }

    .icon-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 5px;
      height: 30px;
      min-width: 30px;
      padding: 0 7px;
      border-radius: var(--radius-sm);
      border: 1px solid transparent;
      background: transparent;
      color: var(--text-secondary);
      font-family: var(--font-mono);
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
    }

    .icon-btn:hover {
      background: var(--bg-hover);
      color: var(--text-primary);
      border-color: var(--border);
    }

    .icon-btn:active {
      transform: scale(0.96);
    }

    .icon-btn.primary {
      background: var(--accent-violet);
      color: #ffffff;
      border-color: rgba(255, 255, 255, 0.12);
      padding: 0 11px;
      box-shadow: 0 2px 10px rgba(124, 58, 237, 0.38);
    }

    .icon-btn.primary:hover {
      background: var(--accent-violet-hi);
    }

    .icon-btn.active {
      background: rgba(34, 211, 238, 0.14);
      color: var(--accent-cyan);
      border-color: rgba(34, 211, 238, 0.36);
    }

    .timecode-box {
      display: flex;
      align-items: baseline;
      gap: 12px;
      padding: 4px 11px;
      border-radius: var(--radius-sm);
      background: var(--bg-canvas);
      border: 1px solid var(--border);
      font-family: var(--font-mono);
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }

    .timecode-frame {
      font-size: 12.5px;
      font-weight: 700;
      color: var(--text-primary);
      letter-spacing: 0.03em;
    }

    .timecode-frame .accent {
      color: var(--accent-cyan);
    }

    .timecode-clock {
      font-size: 11.5px;
      color: var(--text-secondary);
    }

    .speed-group {
      display: inline-flex;
      background: var(--bg-canvas);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      padding: 2px;
      gap: 2px;
    }

    .speed-btn {
      border: none;
      background: transparent;
      color: var(--text-muted);
      font-family: var(--font-mono);
      font-size: 10.5px;
      font-weight: 600;
      padding: 3px 6px;
      border-radius: 4px;
      cursor: pointer;
      transition: background 0.14s ease, color 0.14s ease;
    }

    .speed-btn:hover {
      color: var(--text-primary);
    }

    .speed-btn.active {
      background: var(--accent-violet);
      color: #ffffff;
    }

    .volume-slider {
      width: 58px;
      accent-color: var(--accent-cyan);
      cursor: pointer;
      height: 4px;
    }

    /* ================= RIGHT INSPECTOR ================= */
    .inspector {
      display: flex;
      flex-direction: column;
      background: var(--bg-panel);
      border-left: 1px solid var(--border);
      min-height: 0;
      overflow: hidden;
    }

    .inspector-tabs {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      border-bottom: 1px solid var(--border);
      background: #0f141e;
      flex-shrink: 0;
    }

    .tab-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 5px;
      padding: 10px 6px;
      background: transparent;
      border: none;
      border-bottom: 2px solid transparent;
      color: var(--text-secondary);
      font-family: var(--font-sans);
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
      transition: color 0.15s ease, background 0.15s ease, border-color 0.15s ease;
    }

    .tab-btn:hover {
      color: var(--text-primary);
      background: rgba(255, 255, 255, 0.02);
    }

    .tab-btn.active {
      color: var(--text-primary);
      border-bottom-color: var(--accent-cyan);
      background: var(--bg-panel);
    }

    .tab-count {
      padding: 1px 5px;
      border-radius: 999px;
      background: rgba(16, 185, 129, 0.14);
      border: 1px solid rgba(16, 185, 129, 0.32);
      color: #6ee7b7;
      font-family: var(--font-mono);
      font-size: 9.5px;
      font-weight: 700;
    }

    .tab-count.dsl {
      background: rgba(124, 58, 237, 0.18);
      border-color: rgba(124, 58, 237, 0.44);
      color: #c4b5fd;
    }

    .inspector-panel {
      display: none;
      flex-direction: column;
      gap: 12px;
      padding: 14px 16px 18px;
      overflow-y: auto;
      min-height: 0;
      flex: 1;
    }

    .inspector-panel.active {
      display: flex;
    }

    .inspector-panel::-webkit-scrollbar,
    .code-block::-webkit-scrollbar,
    .dsl-textarea::-webkit-scrollbar {
      width: 6px;
      height: 6px;
    }

    .inspector-panel::-webkit-scrollbar-thumb,
    .code-block::-webkit-scrollbar-thumb,
    .dsl-textarea::-webkit-scrollbar-thumb {
      background: var(--border-strong);
      border-radius: 999px;
    }

    /* ================= SCENE DSL & LIVE RENDER ================= */
    .dsl-summary {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
      padding: 7px 9px;
      border-radius: var(--radius-sm);
      background: var(--bg-canvas);
      border: 1px solid var(--border);
      font-family: var(--font-mono);
      font-size: 10.5px;
      color: var(--text-secondary);
    }

    .dsl-pill {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 2px 6px;
      border-radius: 4px;
      background: var(--bg-elevated);
      border: 1px solid var(--border);
      color: var(--text-primary);
      font-size: 10px;
      font-weight: 600;
    }

    .dsl-pill.ok {
      background: rgba(16, 185, 129, 0.14);
      border-color: rgba(16, 185, 129, 0.38);
      color: #6ee7b7;
    }

    .dsl-pill.warn {
      background: rgba(245, 158, 11, 0.14);
      border-color: rgba(245, 158, 11, 0.42);
      color: #fcd34d;
    }

    .dsl-textarea {
      width: 100%;
      min-height: 224px;
      padding: 10px 11px;
      border-radius: var(--radius-md);
      border: 1px solid var(--border);
      background: var(--bg-canvas);
      color: #e2e8f0;
      font-family: var(--font-mono);
      font-size: 11px;
      line-height: 1.5;
      tab-size: 2;
      resize: vertical;
      outline: none;
      white-space: pre;
      overflow-x: auto;
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }

    .dsl-textarea:focus {
      border-color: var(--accent-cyan);
      box-shadow: 0 0 0 2px rgba(34, 211, 238, 0.14);
    }

    .render-action-row {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }

    .render-live-btn {
      flex: 1;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 7px;
      padding: 8px 12px;
      border-radius: var(--radius-sm);
      border: 1px solid rgba(255, 255, 255, 0.16);
      background: linear-gradient(135deg, var(--accent-violet), #4f46e5 60%, #0891b2);
      color: #ffffff;
      font-family: var(--font-mono);
      font-size: 11.5px;
      font-weight: 700;
      cursor: pointer;
      box-shadow: 0 4px 14px rgba(124, 58, 237, 0.32);
      transition: filter 0.15s ease, transform 0.12s ease, opacity 0.15s ease;
    }

    .render-live-btn:hover:not(:disabled) {
      filter: brightness(1.12);
      transform: translateY(-0.5px);
    }

    .render-live-btn:disabled {
      opacity: 0.65;
      cursor: wait;
    }

    .live-status-banner {
      display: none;
      padding: 8px 10px;
      border-radius: var(--radius-sm);
      font-family: var(--font-mono);
      font-size: 10.5px;
      line-height: 1.45;
      word-break: break-word;
    }

    .live-status-banner.visible {
      display: block;
    }

    .live-status-banner.info {
      background: rgba(34, 211, 238, 0.1);
      border: 1px solid rgba(34, 211, 238, 0.32);
      color: #a5f3fc;
    }

    .live-status-banner.success {
      background: rgba(16, 185, 129, 0.12);
      border: 1px solid rgba(16, 185, 129, 0.38);
      color: #6ee7b7;
    }

    .live-status-banner.offline {
      background: rgba(245, 158, 11, 0.11);
      border: 1px solid rgba(245, 158, 11, 0.38);
      color: #fde68a;
    }

    .live-status-banner.error {
      background: rgba(244, 63, 94, 0.12);
      border: 1px solid rgba(244, 63, 94, 0.42);
      color: #fda4af;
    }

    .dsl-ref {
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      background: var(--bg-canvas);
      padding: 7px 10px;
      font-family: var(--font-mono);
      font-size: 10px;
      color: var(--text-secondary);
    }

    .dsl-ref summary {
      cursor: pointer;
      font-weight: 700;
      color: var(--text-muted);
      text-transform: uppercase;
      letter-spacing: 0.06em;
      user-select: none;
    }

    .dsl-ref-grid {
      margin-top: 8px;
      display: flex;
      flex-direction: column;
      gap: 4px;
      line-height: 1.4;
    }

    .dsl-ref-grid code {
      color: var(--accent-cyan);
    }

    .section-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }

    .section-title {
      font-family: var(--font-mono);
      font-size: 10.5px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--text-muted);
    }

    .subtle-btn {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 4px 8px;
      border-radius: 5px;
      border: 1px solid var(--border);
      background: var(--bg-elevated);
      color: var(--text-secondary);
      font-family: var(--font-mono);
      font-size: 10.5px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
    }

    .subtle-btn:hover {
      background: var(--bg-hover);
      color: var(--text-primary);
      border-color: var(--border-strong);
    }

    .subtle-btn.copied {
      background: rgba(16, 185, 129, 0.18);
      border-color: rgba(16, 185, 129, 0.5);
      color: #6ee7b7;
    }

    .props-form {
      display: flex;
      flex-direction: column;
      gap: 9px;
    }

    .field-row-2 {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 8px;
    }

    .field-row-3 {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 7px;
    }

    .field {
      display: flex;
      flex-direction: column;
      gap: 4px;
    }

    .field-label-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-family: var(--font-mono);
      font-size: 10.5px;
      color: var(--text-secondary);
    }

    .field-limit {
      font-size: 9.5px;
      color: var(--text-muted);
    }

    .text-input {
      width: 100%;
      padding: 6px 9px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--bg-canvas);
      color: var(--text-primary);
      font-family: var(--font-mono);
      font-size: 11.5px;
      outline: none;
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }

    .text-input:focus {
      border-color: var(--accent-cyan);
      box-shadow: 0 0 0 2px rgba(34, 211, 238, 0.14);
    }

    .color-row {
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 6px 9px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--bg-canvas);
    }

    .color-picker {
      width: 28px;
      height: 24px;
      padding: 0;
      border: 1px solid var(--border-strong);
      border-radius: 5px;
      background: transparent;
      cursor: pointer;
    }

    .color-hex {
      font-family: var(--font-mono);
      font-size: 11.5px;
      font-weight: 600;
      color: var(--text-primary);
    }

    .color-rgb {
      font-family: var(--font-mono);
      font-size: 10.5px;
      color: var(--text-muted);
      margin-left: auto;
    }

    .swatches {
      display: flex;
      align-items: center;
      gap: 6px;
      margin-top: 2px;
    }

    .swatch {
      width: 18px;
      height: 18px;
      border-radius: 50%;
      border: 1.5px solid rgba(255, 255, 255, 0.18);
      cursor: pointer;
      padding: 0;
      transition: transform 0.12s ease, border-color 0.12s ease;
    }

    .swatch:hover {
      transform: scale(1.14);
      border-color: #ffffff;
    }

    .code-card {
      display: flex;
      flex-direction: column;
      gap: 6px;
      padding: 10px;
      border-radius: var(--radius-md);
      background: var(--bg-canvas);
      border: 1px solid var(--border);
    }

    .code-block {
      margin: 0;
      font-family: var(--font-mono);
      font-size: 11px;
      line-height: 1.5;
      color: #cbd5e1;
      overflow-x: auto;
      white-space: pre-wrap;
      word-break: break-word;
    }

    .code-block .jk { color: #93c5fd; }
    .code-block .js { color: #6ee7b7; }
    .code-block .jn { color: #fcd34d; }
    .code-block .cmd-bin { color: var(--accent-cyan); font-weight: 600; }
    .code-block .cmd-flag { color: #c4b5fd; }

    /* ================= PROOFS TAB ================= */
    .proof-controls {
      display: flex;
      flex-direction: column;
      gap: 8px;
      position: sticky;
      top: 0;
      background: var(--bg-panel);
      padding-bottom: 8px;
      z-index: 5;
      border-bottom: 1px solid var(--border);
    }

    .crates-strip {
      display: flex;
      flex-wrap: wrap;
      gap: 4px;
    }

    .crate-pill {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 2px 6px;
      border-radius: 4px;
      background: rgba(34, 211, 238, 0.08);
      border: 1px solid rgba(34, 211, 238, 0.25);
      color: #a5f3fc;
      font-family: var(--font-mono);
      font-size: 9.5px;
      font-weight: 600;
    }

    .crate-pill .loc {
      color: var(--text-muted);
      font-weight: 500;
    }

    .proof-stats {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 5px;
    }

    .stat-pill {
      padding: 6px 8px;
      border-radius: var(--radius-sm);
      background: var(--bg-canvas);
      border: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      gap: 1px;
    }

    .stat-pill .num {
      font-family: var(--font-mono);
      font-size: 14px;
      font-weight: 700;
      color: var(--text-primary);
    }

    .stat-pill .num.ok {
      color: #34d399;
    }

    .stat-pill .lbl {
      font-family: var(--font-mono);
      font-size: 9.5px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--text-muted);
    }

    .chip-row {
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
    }

    .filter-chip {
      padding: 3px 8px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg-canvas);
      color: var(--text-secondary);
      font-family: var(--font-mono);
      font-size: 10.5px;
      cursor: pointer;
      transition: all 0.14s ease;
    }

    .filter-chip:hover {
      border-color: var(--border-strong);
      color: var(--text-primary);
    }

    .filter-chip.active {
      background: rgba(124, 58, 237, 0.2);
      border-color: rgba(124, 58, 237, 0.6);
      color: #ddd6fe;
    }

    .proof-modules {
      display: flex;
      flex-direction: column;
      gap: 10px;
    }

    .proof-module {
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--bg-canvas);
      overflow: hidden;
    }

    .proof-module-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 8px 10px;
      background: var(--bg-elevated);
      border-bottom: 1px solid var(--border);
      cursor: pointer;
      user-select: none;
    }

    .proof-module-title {
      display: flex;
      align-items: center;
      gap: 7px;
      font-family: var(--font-mono);
      font-size: 11.5px;
      font-weight: 700;
      color: var(--text-primary);
    }

    .proof-module-file {
      font-size: 10px;
      font-weight: 500;
      color: var(--text-muted);
    }

    .proof-list {
      display: flex;
      flex-direction: column;
    }

    .proof-module.collapsed .proof-list {
      display: none;
    }

    .proof-item {
      padding: 8px 10px;
      border-bottom: 1px solid rgba(34, 42, 58, 0.65);
      display: flex;
      flex-direction: column;
      gap: 4px;
    }

    .proof-item:last-child {
      border-bottom: none;
    }

    .proof-item-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      flex-wrap: wrap;
    }

    .proof-name-wrap {
      display: flex;
      align-items: center;
      gap: 6px;
      min-width: 0;
    }

    .kind-badge {
      padding: 1px 5px;
      border-radius: 4px;
      font-family: var(--font-mono);
      font-size: 9px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      flex-shrink: 0;
    }

    .kind-theorem {
      background: rgba(124, 58, 237, 0.22);
      color: #c4b5fd;
      border: 1px solid rgba(124, 58, 237, 0.42);
    }

    .kind-spec {
      background: rgba(34, 211, 238, 0.14);
      color: #67e8f9;
      border: 1px solid rgba(34, 211, 238, 0.34);
    }

    .kind-record, .kind-data {
      background: rgba(245, 158, 11, 0.14);
      color: #fcd34d;
      border: 1px solid rgba(245, 158, 11, 0.34);
    }

    .proof-name {
      font-family: var(--font-mono);
      font-size: 11.5px;
      font-weight: 600;
      color: var(--text-primary);
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .proof-status {
      padding: 1px 6px;
      border-radius: 4px;
      font-family: var(--font-mono);
      font-size: 9px;
      font-weight: 700;
      letter-spacing: 0.04em;
      background: rgba(16, 185, 129, 0.13);
      color: #6ee7b7;
      border: 1px solid rgba(16, 185, 129, 0.32);
      white-space: nowrap;
      flex-shrink: 0;
    }

    .proof-sig {
      font-family: var(--font-mono);
      font-size: 10.5px;
      color: var(--text-secondary);
      background: rgba(255, 255, 255, 0.02);
      border-left: 2px solid var(--border-strong);
      padding: 3px 7px;
      border-radius: 0 4px 4px 0;
      overflow-x: auto;
      white-space: pre-wrap;
      word-break: break-word;
    }

    .empty-proofs {
      padding: 20px;
      text-align: center;
      color: var(--text-muted);
      font-family: var(--font-mono);
      font-size: 11.5px;
      border: 1px dashed var(--border);
      border-radius: var(--radius-md);
    }

    /* ================= MULTI-TRACK TIMELINE ================= */
    .timeline-dock {
      display: flex;
      flex-direction: column;
      background: var(--bg-panel);
      border-top: 1px solid var(--border);
      min-height: 0;
      overflow: hidden;
    }

    .timeline-toolbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 6px 14px;
      background: #0f141e;
      border-bottom: 1px solid var(--border);
      flex-shrink: 0;
      min-height: 32px;
    }

    .timeline-left {
      display: flex;
      align-items: center;
      gap: 10px;
      min-width: 0;
      overflow: hidden;
    }

    .active-seq-strip {
      display: flex;
      align-items: center;
      gap: 6px;
      overflow-x: auto;
      white-space: nowrap;
    }

    .seq-pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 7px;
      border-radius: 4px;
      background: var(--bg-elevated);
      border: 1px solid var(--border);
      font-family: var(--font-mono);
      font-size: 10.5px;
      color: var(--text-secondary);
      font-variant-numeric: tabular-nums;
    }

    .seq-pill .lf {
      color: var(--accent-cyan);
      font-weight: 700;
    }

    .timeline-hint {
      font-family: var(--font-mono);
      font-size: 10.5px;
      color: var(--text-muted);
      white-space: nowrap;
      flex-shrink: 0;
    }

    .timeline-body {
      display: grid;
      grid-template-columns: 114px minmax(0, 1fr);
      flex: 1;
      min-height: 0;
      overflow: hidden;
    }

    .track-headers {
      display: grid;
      grid-template-rows: 26px repeat(5, 1fr);
      background: #0f141e;
      border-right: 1px solid var(--border);
    }

    .ruler-corner {
      display: flex;
      align-items: center;
      padding: 0 10px;
      font-family: var(--font-mono);
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.08em;
      color: var(--text-muted);
      border-bottom: 1px solid var(--border);
    }

    .track-header {
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 0 10px;
      border-bottom: 1px solid rgba(34, 42, 58, 0.72);
    }

    .track-header:last-child {
      border-bottom: none;
    }

    .track-code {
      width: 26px;
      height: 20px;
      border-radius: 4px;
      display: grid;
      place-items: center;
      font-family: var(--font-mono);
      font-size: 10px;
      font-weight: 700;
      color: #ffffff;
      flex-shrink: 0;
    }

    .track-name {
      font-size: 11px;
      font-weight: 600;
      color: var(--text-secondary);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .timeline-lanes-area {
      position: relative;
      display: grid;
      grid-template-rows: 26px repeat(5, 1fr);
      background: var(--bg-canvas);
      user-select: none;
      touch-action: none;
      cursor: crosshair;
      overflow: hidden;
    }

    .time-ruler {
      position: relative;
      background: #101521;
      border-bottom: 1px solid var(--border);
    }

    .ruler-tick {
      position: absolute;
      bottom: 0;
      width: 1px;
      background: var(--border-strong);
      pointer-events: none;
    }

    .ruler-tick.major {
      height: 11px;
      background: #475569;
    }

    .ruler-tick.minor {
      height: 5px;
      background: #283347;
    }

    .ruler-label {
      position: absolute;
      top: 3px;
      transform: translateX(-50%);
      font-family: var(--font-mono);
      font-size: 9.5px;
      color: var(--text-muted);
      pointer-events: none;
      white-space: nowrap;
    }

    .ruler-label.edge-left {
      transform: translateX(2px);
    }

    .ruler-label.edge-right {
      transform: translateX(-100%);
      padding-right: 4px;
    }

    .track-lane {
      position: relative;
      border-bottom: 1px solid rgba(34, 42, 58, 0.72);
      background:
        repeating-linear-gradient(
          to right,
          transparent 0,
          transparent calc(10% - 1px),
          rgba(34, 42, 58, 0.28) calc(10% - 1px),
          rgba(34, 42, 58, 0.28) 10%
        );
    }

    .track-lane:last-of-type {
      border-bottom: none;
    }

    .clip {
      position: absolute;
      top: 4px;
      bottom: 4px;
      border-radius: 6px;
      padding: 0 8px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 6px;
      overflow: hidden;
      cursor: pointer;
      border: 1px solid transparent;
      transition: filter 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease, background 0.14s ease;
    }

    .clip:hover {
      filter: brightness(1.14);
    }

    .clip.kind-sequence.track-v1 {
      background: rgba(124, 58, 237, 0.22);
      border-color: rgba(124, 58, 237, 0.5);
    }

    .clip.kind-sequence.track-v2 {
      background: rgba(34, 211, 238, 0.16);
      border-color: rgba(34, 211, 238, 0.44);
    }

    .clip.kind-transition {
      background: rgba(245, 158, 11, 0.2);
      border-color: rgba(245, 158, 11, 0.52);
      padding: 0 5px;
    }

    .clip.kind-caption {
      background: rgba(236, 72, 153, 0.16);
      border-color: rgba(236, 72, 153, 0.48);
    }

    .clip.kind-audio {
      background: rgba(16, 185, 129, 0.13);
      border-color: rgba(16, 185, 129, 0.42);
    }

    .clip.active {
      border-color: #ffffff;
      box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.25) inset, 0 0 14px rgba(34, 211, 238, 0.28);
      z-index: 3;
    }

    .clip.kind-sequence.track-v1.active {
      background: rgba(124, 58, 237, 0.42);
      border-color: #a78bfa;
    }

    .clip.kind-sequence.track-v2.active {
      background: rgba(34, 211, 238, 0.3);
      border-color: var(--accent-cyan);
    }

    .clip.kind-transition.active {
      background: rgba(245, 158, 11, 0.38);
      border-color: #fcd34d;
    }

    .clip.kind-caption.active {
      background: rgba(236, 72, 153, 0.34);
      border-color: #f472b6;
    }

    .clip.kind-audio.active {
      background: rgba(16, 185, 129, 0.22);
      border-color: #34d399;
    }

    .clip-label {
      position: relative;
      z-index: 2;
      font-size: 11px;
      font-weight: 600;
      color: var(--text-primary);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      text-shadow: 0 1px 3px rgba(0, 0, 0, 0.7);
    }

    .clip-local {
      position: relative;
      z-index: 2;
      display: none;
      padding: 1px 5px;
      border-radius: 4px;
      background: rgba(11, 14, 20, 0.85);
      border: 1px solid rgba(34, 211, 238, 0.5);
      color: var(--accent-cyan);
      font-family: var(--font-mono);
      font-size: 10px;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
      flex-shrink: 0;
    }

    .clip.active .clip-local {
      display: inline-flex;
    }

    .waveform-svg {
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      pointer-events: none;
      opacity: 0.72;
      z-index: 1;
    }

    /* ================= PLAYHEAD ================= */
    .playhead {
      position: absolute;
      top: 0;
      bottom: 0;
      left: 0%;
      width: 2px;
      background: var(--accent-cyan);
      box-shadow: 0 0 10px rgba(34, 211, 238, 0.85);
      pointer-events: none;
      z-index: 12;
      transform: translateX(-1px);
    }

    .playhead-head {
      position: absolute;
      top: 0;
      left: 50%;
      transform: translateX(-50%);
      width: 13px;
      height: 15px;
      background: var(--accent-cyan);
      clip-path: polygon(0 0, 100% 0, 100% 62%, 50% 100%, 0 62%);
      box-shadow: 0 2px 8px rgba(0, 0, 0, 0.5);
    }

    .playhead-tag {
      position: absolute;
      top: 17px;
      left: 6px;
      padding: 1px 5px;
      border-radius: 4px;
      background: rgba(11, 14, 20, 0.92);
      border: 1px solid var(--accent-cyan);
      color: var(--accent-cyan);
      font-family: var(--font-mono);
      font-size: 9.5px;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      opacity: 0;
      transition: opacity 0.12s ease;
      white-space: nowrap;
    }

    .timeline-lanes-area.scrubbing .playhead-tag {
      opacity: 1;
    }

    /* ================= RESPONSIVE ================= */
    @media (max-width: 1040px) {
      html, body {
        overflow: auto;
        height: auto;
      }
      .studio-shell {
        height: auto;
        min-height: 100vh;
        grid-template-rows: auto auto 286px;
      }
      .topbar {
        flex-wrap: wrap;
        padding: 10px 14px;
      }
      .workspace {
        grid-template-columns: 1fr;
        overflow: visible;
      }
      .inspector {
        border-left: none;
        border-top: 1px solid var(--border);
        max-height: 520px;
      }
      .viewport-wrapper {
        max-height: none;
      }
      .transport-bar {
        flex-wrap: wrap;
        justify-content: center;
      }
    }
  </style>
  <style>__V5_STYLES__</style>
  <style>__V6_STYLES__</style>
</head>
<body>
  <div class="studio-shell">
    <!-- TOP BAR -->
    <header class="topbar">
      <div class="brand">
        <div class="brand-icon" aria-hidden="true">
          <svg width="15" height="15" viewBox="0 0 16 16" fill="none">
            <path d="M4.2 2.7L13.2 8L4.2 13.3V2.7Z" fill="#ffffff"/>
          </svg>
        </div>
        <h1>REMOTION IN RATTLE<span class="slash">//</span><span class="studio-tag">STUDIO</span></h1>
      </div>

      <div class="comp-meta" id="comp-meta" title="Native Rattle x86-64 H.264+AAC composition (__VIDEO_SIZE_LABEL__ embedded)">
        <span class="dot" aria-hidden="true"></span>
        <span>__META_SUMMARY__</span>
      </div>

      __V5_TOPBAR_HTML__

      <button type="button" class="verified-badge" id="open-proofs-btn" title="Jump to AnTT Formal Proofs Inspector">
        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="M8 1.5L13.5 3.8V7.8C13.5 11.2 11.1 13.8 8 14.8C4.9 13.8 2.5 11.2 2.5 7.8V3.8L8 1.5Z" stroke="#34d399" stroke-width="1.4"/>
          <path d="M5.5 8.1L7.2 9.8L10.7 6.3" stroke="#34d399" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
        <span id="verified-badge-label">__PROOF_BADGE_TEXT__</span>
      </button>
    </header>

    <!-- MIDDLE WORKSPACE -->
    <main class="workspace">
      <!-- CENTER VIEWPORT + TRANSPORT -->
      <section class="stage-column" aria-label="Video Viewport">
        <div class="viewport-wrapper">
          <video id="studio-video" playsinline preload="auto" loop__POSTER_ATTR____VIDEO_SRC_ATTR__></video>
          __V5_VIEWPORT_HTML__
          <div class="viewport-hud" id="viewport-hud" aria-live="off">
            <div class="hud-row">
              <div class="hud-pill">
                <span class="k">FRAME</span>
                <span class="v" id="hud-frame">000 / __DURATION_FRAMES__</span>
                <span class="k">·</span>
                <span id="hud-time">00:00.00</span>
              </div>
              <div class="hud-pill" id="hud-fx-pill" style="display:none;"></div>
            </div>
            <div class="hud-row">
              <div class="hud-clips" id="hud-clips"></div>
            </div>
          </div>
        </div>

        <!-- TRANSPORT CONTROLS -->
        <div class="transport-bar" role="toolbar" aria-label="Playback Transport Controls">
          <div class="transport-group">
            <button type="button" class="icon-btn" id="btn-start" title="Jump to Start (Home)" aria-label="Jump to Start">
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                <rect x="2.5" y="3" width="2" height="10" rx="0.6" fill="currentColor"/>
                <path d="M13 3.2L5.8 8L13 12.8V3.2Z" fill="currentColor"/>
              </svg>
            </button>
            <button type="button" class="icon-btn" id="btn-prev" title="Step Back 1 Frame (←)" aria-label="Step Back 1 Frame">
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                <path d="M10.5 3.3L4.5 8L10.5 12.7V3.3Z" fill="currentColor"/>
                <rect x="11.5" y="3.5" width="1.6" height="9" rx="0.5" fill="currentColor"/>
              </svg>
            </button>
            <button type="button" class="icon-btn primary" id="btn-play" title="Play / Pause (Space)" aria-label="Play or Pause">
              <svg id="icon-play" width="14" height="14" viewBox="0 0 16 16" fill="none">
                <path d="M4.2 2.7L13.2 8L4.2 13.3V2.7Z" fill="currentColor"/>
              </svg>
              <svg id="icon-pause" width="14" height="14" viewBox="0 0 16 16" fill="none" style="display:none;">
                <rect x="3.5" y="2.8" width="3.2" height="10.4" rx="0.8" fill="currentColor"/>
                <rect x="9.3" y="2.8" width="3.2" height="10.4" rx="0.8" fill="currentColor"/>
              </svg>
            </button>
            <button type="button" class="icon-btn" id="btn-next" title="Step Forward 1 Frame (→)" aria-label="Step Forward 1 Frame">
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                <rect x="2.9" y="3.5" width="1.6" height="9" rx="0.5" fill="currentColor"/>
                <path d="M5.5 3.3L11.5 8L5.5 12.7V3.3Z" fill="currentColor"/>
              </svg>
            </button>
            <button type="button" class="icon-btn active" id="btn-loop" title="Toggle Loop (L)" aria-label="Toggle Loop" aria-pressed="true">
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                <path d="M11.8 4.2H4.8C3.5 4.2 2.5 5.2 2.5 6.5V7.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
                <path d="M10.2 2.5L12.3 4.2L10.2 5.9" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
                <path d="M4.2 11.8H11.2C12.5 11.8 13.5 10.8 13.5 9.5V8.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
                <path d="M5.8 10.1L3.7 11.8L5.8 13.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
              </svg>
            </button>
          </div>

          <div class="timecode-box" aria-label="Frame and Timecode Readout">
            <span class="timecode-frame">FRAME <span class="accent" id="tc-frame">000</span> / <span id="tc-total">__DURATION_FRAMES__</span></span>
            <span class="timecode-clock" id="tc-clock">00:00.00 / __DURATION_CLOCK__</span>
          </div>

          <div class="transport-group">
            <button type="button" class="icon-btn active" id="btn-hud" title="Toggle Frame Overlay HUD (H)" aria-pressed="true">HUD</button>
            <div class="speed-group" role="group" aria-label="Playback Speed">
              <button type="button" class="speed-btn" data-speed="0.5">0.5×</button>
              <button type="button" class="speed-btn active" data-speed="1">1×</button>
              <button type="button" class="speed-btn" data-speed="1.5">1.5×</button>
              <button type="button" class="speed-btn" data-speed="2">2×</button>
            </div>
            <button type="button" class="icon-btn" id="btn-mute" title="Mute / Unmute (M)" aria-label="Mute or Unmute">
              <svg id="icon-vol-on" width="14" height="14" viewBox="0 0 16 16" fill="none">
                <path d="M2.5 6.2H5.2L8.8 3.2V12.8L5.2 9.8H2.5V6.2Z" fill="currentColor"/>
                <path d="M11 5.6C11.9 6.3 12.4 7.1 12.4 8C12.4 8.9 11.9 9.7 11 10.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>
                <path d="M12.7 3.9C14 5 14.7 6.4 14.7 8C14.7 9.6 14 11 12.7 12.1" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>
              </svg>
              <svg id="icon-vol-off" width="14" height="14" viewBox="0 0 16 16" fill="none" style="display:none;">
                <path d="M2.5 6.2H5.2L8.8 3.2V12.8L5.2 9.8H2.5V6.2Z" fill="currentColor"/>
                <path d="M11 6L14.2 10M14.2 6L11 10" stroke="#f43f5e" stroke-width="1.5" stroke-linecap="round"/>
              </svg>
            </button>
            <input type="range" id="volume-slider" class="volume-slider" min="0" max="1" step="0.05" value="0.85" aria-label="Audio Volume" />
          </div>
        </div>
      </section>

      <!-- RIGHT INSPECTOR SIDEBAR -->
      <aside class="inspector" aria-label="Studio Inspector">
        <div class="inspector-tabs" role="tablist">
          <button type="button" class="tab-btn active" id="tab-btn-props" role="tab" aria-selected="true" aria-controls="panel-props">
            <span>inputProps</span>
          </button>
          <button type="button" class="tab-btn" id="tab-btn-proofs" role="tab" aria-selected="false" aria-controls="panel-proofs">
            <span>Proofs (AnTT)</span>
            <span class="tab-count">__TOTAL_DECLS__</span>
          </button>
          <button type="button" class="tab-btn" id="tab-btn-dsl" role="tab" aria-selected="false" aria-controls="panel-dsl">
            <span>Scene DSL</span>
            <span class="tab-count dsl">.rscene</span>
          </button>
        </div>

        <!-- TAB 1: INPUT PROPS EDITOR -->
        <div class="inspector-panel active" id="panel-props" role="tabpanel" aria-labelledby="tab-btn-props">
          <div class="section-header">
            <span class="section-title">Composition inputProps</span>
            <button type="button" class="subtle-btn" id="btn-reset-props">Reset Defaults</button>
          </div>

          <div class="props-form">
            <div class="field-row-2">
              <label class="field">
                <span class="field-label-row"><span>title</span><span class="field-limit" id="len-title">8/32</span></span>
                <input type="text" class="text-input" id="prop-title" maxlength="32" value="REMOTION" />
              </label>
              <label class="field">
                <span class="field-label-row"><span>subtitle</span><span class="field-limit" id="len-subtitle">9/32</span></span>
                <input type="text" class="text-input" id="prop-subtitle" maxlength="32" value="IN RATTLE" />
              </label>
            </div>

            <label class="field">
              <span class="field-label-row"><span>tagline</span><span class="field-limit" id="len-tagline">28/40</span></span>
              <input type="text" class="text-input" id="prop-tagline" maxlength="40" value="VERIFIED NATIVE VIDEO ENGINE" />
            </label>

            <div class="field-row-3">
              <label class="field">
                <span class="field-label-row"><span>badge1</span><span class="field-limit" id="len-badge1">7/16</span></span>
                <input type="text" class="text-input" id="prop-badge1" maxlength="16" value="ZERO UB" />
              </label>
              <label class="field">
                <span class="field-label-row"><span>badge2</span><span class="field-limit" id="len-badge2">11/16</span></span>
                <input type="text" class="text-input" id="prop-badge2" maxlength="16" value="ANTT PROVED" />
              </label>
              <label class="field">
                <span class="field-label-row"><span>badge3</span><span class="field-limit" id="len-badge3">10/16</span></span>
                <input type="text" class="text-input" id="prop-badge3" maxlength="16" value="X86-64 ELF" />
              </label>
            </div>

            <div class="field">
              <span class="field-label-row"><span>accent</span><span class="field-limit">accent_r / g / b</span></span>
              <div class="color-row">
                <input type="color" class="color-picker" id="prop-accent" value="#7c3aed" aria-label="Accent Color" />
                <span class="color-hex" id="accent-hex">#7c3aed</span>
                <span class="color-rgb" id="accent-rgb">rgb(124, 58, 237)</span>
              </div>
              <div class="swatches" aria-label="Accent Color Presets">
                <button type="button" class="swatch" data-color="#7c3aed" style="background:#7c3aed;" title="Rattle Violet (#7c3aed)"></button>
                <button type="button" class="swatch" data-color="#22d3ee" style="background:#22d3ee;" title="Studio Cyan (#22d3ee)"></button>
                <button type="button" class="swatch" data-color="#10b981" style="background:#10b981;" title="Verified Emerald (#10b981)"></button>
                <button type="button" class="swatch" data-color="#f59e0b" style="background:#f59e0b;" title="Signal Amber (#f59e0b)"></button>
                <button type="button" class="swatch" data-color="#f43f5e" style="background:#f43f5e;" title="Cinema Rose (#f43f5e)"></button>
              </div>
            </div>
          </div>

          <div class="render-action-row">
            <button type="button" class="render-live-btn" id="btn-render-props">Render Live (Local Server)</button>
            <button type="button" class="subtle-btn" id="btn-restore-video-props" style="display:none;">Restore Default</button>
          </div>
          <div class="live-status-banner" id="props-render-status" role="status" aria-live="polite"></div>

          <div class="code-card">
            <div class="section-header">
              <span class="section-title">Live inputProps JSON</span>
              <button type="button" class="subtle-btn" id="btn-copy-json">Copy JSON</button>
            </div>
            <pre class="code-block" id="props-json-preview"></pre>
          </div>

          <div class="code-card">
            <div class="section-header">
              <span class="section-title">Re-Render Natively (Rattle Binary)</span>
              <button type="button" class="subtle-btn" id="btn-copy-cli">Copy CLI</button>
            </div>
            <pre class="code-block" id="props-cli-preview"></pre>
          </div>

          __V5_PROPS_HTML__
        </div>

        <!-- TAB 2: FORMAL PROOFS (ANTT) & CRATES -->
        <div class="inspector-panel" id="panel-proofs" role="tabpanel" aria-labelledby="tab-btn-proofs">
          <div class="proof-controls">
            <div class="proof-stats" id="proof-stats"></div>
            <div class="crates-strip" id="crates-strip"></div>
            <input type="search" class="text-input" id="proof-search" placeholder="Filter theorems, specs, types..." aria-label="Filter AnTT declarations" />
            <div class="chip-row" id="proof-module-chips"></div>
          </div>
          <div class="proof-modules" id="proof-modules"></div>
        </div>

        <!-- TAB 3: SCENE GRAPH DSL EDITOR -->
        <div class="inspector-panel" id="panel-dsl" role="tabpanel" aria-labelledby="tab-btn-dsl">
          <div class="section-header">
            <span class="section-title">Scene Graph DSL (.rscene v5)</span>
            <div style="display:flex;gap:5px;flex-wrap:wrap;">
              <button type="button" class="subtle-btn" id="btn-export-otio" title="Export OpenTimelineIO Timeline.1 (.otio)">Export .otio</button>
              <button type="button" class="subtle-btn" id="btn-download-dsl" title="Save as my_video.rscene">Save .rscene</button>
              <button type="button" class="subtle-btn" id="btn-reset-dsl">Reset</button>
            </div>
          </div>

          <div class="dsl-summary" id="dsl-summary"></div>

          <textarea id="dsl-editor" class="dsl-textarea" spellcheck="false" aria-label="Scene Graph DSL Editor"></textarea>

          <div class="render-action-row">
            <button type="button" class="render-live-btn" id="btn-render-dsl">Render Live (Local Server)</button>
            <button type="button" class="subtle-btn" id="btn-restore-video-dsl" style="display:none;">Restore Default</button>
          </div>
          <div class="live-status-banner" id="dsl-render-status" role="status" aria-live="polite"></div>

          <div class="code-card">
            <div class="section-header">
              <span class="section-title">Render Custom Scene (4-Core Native)</span>
              <div style="display:flex;gap:6px;">
                <button type="button" class="subtle-btn" id="btn-copy-dsl-cli">Copy CLI</button>
                <button type="button" class="subtle-btn" id="btn-copy-dsl-full" title="Copy heredoc + render command">Copy Full</button>
              </div>
            </div>
            <pre class="code-block" id="dsl-cli-preview"></pre>
          </div>

          <details class="dsl-ref">
            <summary>.rscene v5 Directive Reference (33 commands)</summary>
            <div class="dsl-ref-grid">
              <div><code>RSCENE</code> header marker</div>
              <div><code>RENDER</code> raw|ppm start end | audio</div>
              <div><code>CONFIG</code> w h fps duration</div>
              <div><code>BG</code> from dur r1 g1 b1 r2 g2 b2</div>
              <div><code>GLOW</code> from dur cx cy radius r g b a</div>
              <div><code>RECT</code> from dur x0 y0 x1 y1 w h rad r g b a ease</div>
              <div><code>CIRCLE</code> from dur cx0 cy0 cx1 cy1 r0 r1 r g b a ease</div>
              <div><code>STAR</code> from dur cx cy outerR innerR pts rot r g b a</div>
              <div><code>RING</code> from dur cx cy outerR innerR r g b a</div>
              <div><code>BAR</code> from dur x y w h r g b ease</div>
              <div><code>BLUR</code> from dur x y w h radius</div>
              <div><code>IMG</code> from dur x0 y0 x1 y1 w h alpha ease &quot;path.ppm&quot;</div>
              <div><code>IMG_MASK</code> from dur x0 y0 x1 y1 w h alpha mask ease &quot;path.(ppm|bmp|qoi)&quot;</div>
              <div><code>TEXT</code> from dur cx y0 y1 scale r g b ease &quot;text&quot;</div>
              <div><code>VTEXT</code> from dur cx y0 y1 size_px r g b ease &quot;vector text&quot;</div>
              <div><code>VIDEO</code> from dur x0 y0 x1 y1 alpha fit x y w h loop &quot;path.mp4&quot;</div>
              <div><code>MESH3D</code> from dur kind cx cy scale rx ry r g b wr wg wb</div>
              <div><code>NOISE</code> from dur seed scale_shift r1 g1 b1 r2 g2 b2 alpha</div>
              <div><code>LEAK</code> from dur seed r1 g1 b1 r2 g2 b2 intensity</div>
              <div><code>LUT</code> from dur preset vignette_pct</div>
              <div><code>CAPTION</code> start end &quot;timed caption words&quot;</div>
              <div><code>AUDIO</code> start dur f0 f1 amp wave pan</div>
              <div><code>AUDIO_FILE</code> start dur trim vol_pct pan_pct &quot;path.wav&quot;</div>
              <div><code>SPRITE</code> from dur p0 p1 p2 p3 p4 p5 p6 r g b ease [rot0] &quot;path.(ppm|bmp|qoi)&quot;</div>
              <div><code>FADE</code> from dur r1 g1 b1 r2 g2 ease</div>
              <div><code>GRAIN</code> from dur strength</div>
              <div><code>MESH_BG</code> from dur r1 g1 b1 r2 g2</div>
              <div><code>ORB</code> from dur x0 y0 x1 y1 rx ry ax ay r g b a ease</div>
              <div><code>HEX_RADAR</code> from dur cx cy radius</div>
              <div><code>WAVEFORM</code> from dur x y w h color</div>
              <div><code>RAIN</code> from dur x y amount</div>
              <div><code>SPARKLE</code> from dur r g</div>
              <div><code>SCORE</code> start dur bpm volume_pct</div>
            </div>
          </details>
        </div>
      </aside>
    </main>

    <!-- BOTTOM MULTI-TRACK TIMELINE -->
    <section class="timeline-dock" aria-label="Interactive Multi-Track Timeline">
      <div class="timeline-toolbar">
        <div class="timeline-left">
          <span class="section-title">Timeline</span>
          <div class="active-seq-strip" id="active-seq-strip"></div>
        </div>
        __V5_TIMELINE_TOOLBAR_HTML__
        <span class="timeline-hint">Click clip to seek · Drag to scrub @ __FPS__ fps · Space / ← / → / Home</span>
      </div>

      <div class="timeline-body">
        <div class="track-headers" id="track-headers">
          <div class="ruler-corner">FRAMES</div>
        </div>
        <div class="timeline-lanes-area" id="timeline-lanes">
          <div class="time-ruler" id="time-ruler"></div>
          <div class="playhead" id="playhead">
            <div class="playhead-head"></div>
            <div class="playhead-tag" id="playhead-tag">F 000</div>
          </div>
        </div>
      </div>
    </section>
  </div>

  __V5_MODALS_HTML__

  <script>
  (function () {
    "use strict";

    const DATA = __DATA_JSON__;
    const COMP = DATA.composition;
    const FPS = COMP.fps;
    const TOTAL_FRAMES = COMP.durationInFrames;
    const MAX_FRAME = Math.max(0, TOTAL_FRAMES - 1);

    const video = document.getElementById("studio-video");
    const btnStart = document.getElementById("btn-start");
    const btnPrev = document.getElementById("btn-prev");
    const btnPlay = document.getElementById("btn-play");
    const btnNext = document.getElementById("btn-next");
    const btnLoop = document.getElementById("btn-loop");
    const btnMute = document.getElementById("btn-mute");
    const btnHud = document.getElementById("btn-hud");
    const volumeSlider = document.getElementById("volume-slider");
    const iconPlay = document.getElementById("icon-play");
    const iconPause = document.getElementById("icon-pause");
    const iconVolOn = document.getElementById("icon-vol-on");
    const iconVolOff = document.getElementById("icon-vol-off");
    const tcFrame = document.getElementById("tc-frame");
    const tcClock = document.getElementById("tc-clock");
    const hudEl = document.getElementById("viewport-hud");
    const hudFrame = document.getElementById("hud-frame");
    const hudTime = document.getElementById("hud-time");
    const hudFxPill = document.getElementById("hud-fx-pill");
    const hudClips = document.getElementById("hud-clips");
    const activeSeqStrip = document.getElementById("active-seq-strip");
    const trackHeadersEl = document.getElementById("track-headers");
    const timelineLanesEl = document.getElementById("timeline-lanes");
    const timeRulerEl = document.getElementById("time-ruler");
    const playheadEl = document.getElementById("playhead");
    const playheadTagEl = document.getElementById("playhead-tag");

    let currentFrame = 0;
    let isScrubbing = false;
    let wasPlayingBeforeScrub = false;
    let clipEls = [];

    function pad(n, width) {
      return String(Math.max(0, Math.floor(n))).padStart(width, "0");
    }

    function formatClock(seconds) {
      const clamped = Math.max(0, seconds);
      const mins = Math.floor(clamped / 60);
      const secs = Math.floor(clamped % 60);
      const hundredths = Math.floor((clamped - Math.floor(clamped)) * 100 + 1e-4);
      return pad(mins, 2) + ":" + pad(secs, 2) + "." + pad(hundredths, 2);
    }

    const totalClockStr = formatClock(TOTAL_FRAMES / FPS);

    function clampFrame(frame) {
      return Math.max(0, Math.min(MAX_FRAME, Math.round(frame)));
    }

    // Remotion Sequence::local_frame(global_frame) exact semantics
    function localFrameOf(clip, globalFrame) {
      if (globalFrame >= clip.from && globalFrame < clip.from + clip.duration) {
        return globalFrame - clip.from;
      }
      return null;
    }

    function escapeHtml(str) {
      return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function seekToFrame(frame, syncVideo) {
      const f = clampFrame(frame);
      currentFrame = f;
      if (syncVideo !== false && video && video.readyState >= 1) {
        const maxDur = Number.isFinite(video.duration) && video.duration > 0
          ? video.duration
          : TOTAL_FRAMES / FPS;
        // Offset slightly past the frame boundary so H.264 decoders land cleanly on frame f
        const targetTime = Math.min(Math.max(0, (f + 0.15) / FPS), Math.max(0, maxDur - 0.001));
        if (Math.abs(video.currentTime - targetTime) > 0.001) {
          video.currentTime = targetTime;
        }
      }
      renderFrameState(f);
    }

    function renderFrameState(frame) {
      // Studio v5 live mode owns transport labels; never let legacy MP4/time math clobber them.
      if (document.documentElement.classList.contains("v5-live-active")) return;
      const f = clampFrame(frame);
      const sec = f / FPS;
      const pct = ((f + 0.5) / TOTAL_FRAMES) * 100;

      tcFrame.textContent = pad(f, 3);
      tcClock.textContent = formatClock(sec) + " / " + totalClockStr;
      hudFrame.textContent = pad(f, 3) + " / " + TOTAL_FRAMES;
      hudTime.textContent = formatClock(sec);

      playheadEl.style.left = pct.toFixed(4) + "%";
      playheadTagEl.textContent = "F " + pad(f, 3);
      if (pct > 86) {
        playheadTagEl.style.left = "auto";
        playheadTagEl.style.right = "6px";
      } else {
        playheadTagEl.style.left = "6px";
        playheadTagEl.style.right = "auto";
      }

      const activeSummary = [];
      let activeFx = null;

      for (let i = 0; i < clipEls.length; i++) {
        const entry = clipEls[i];
        const lf = localFrameOf(entry.clip, f);
        if (lf !== null) {
          entry.el.classList.add("active");
          if (entry.clip.kind === "transition") {
            const prog = Math.round(((lf + 1) / entry.clip.duration) * 100);
            entry.localEl.textContent = prog + "%";
            activeFx = entry.clip.name + " · lf " + pad(lf, 2) + "/" + entry.clip.duration + " (" + prog + "%)";
          } else if (entry.clip.kind === "caption") {
            const words = entry.clip.name.trim().split(/\s+/).filter(Boolean);
            const wordIdx = words.length > 0
              ? Math.min(words.length - 1, Math.floor((lf * words.length) / Math.max(1, entry.clip.duration)))
              : 0;
            entry.localEl.textContent = "w " + (wordIdx + 1) + "/" + Math.max(1, words.length);
          } else {
            entry.localEl.textContent = "lf " + pad(lf, 2) + "/" + entry.clip.duration;
          }
          activeSummary.push({
            track: entry.trackLabel,
            name: entry.clip.name,
            lf: lf,
            dur: entry.clip.duration,
            kind: entry.clip.kind,
          });
        } else {
          entry.el.classList.remove("active");
        }
      }

      if (activeFx) {
        hudFxPill.style.display = "inline-flex";
        hudFxPill.className = "hud-pill fx-active";
        hudFxPill.textContent = "FX · " + activeFx;
      } else {
        hudFxPill.style.display = "none";
      }

      hudClips.innerHTML = "";
      activeSeqStrip.innerHTML = "";
      for (let i = 0; i < activeSummary.length; i++) {
        const item = activeSummary[i];
        const pill = document.createElement("span");
        pill.className = "seq-pill";
        const shortName = item.kind === "caption"
          ? ('"' + (item.name.length > 22 ? item.name.slice(0, 22) + "…" : item.name) + '"')
          : item.name.split(":")[0];
        pill.innerHTML =
          '<span>' + escapeHtml(item.track) + '</span>'
          + '<span>' + escapeHtml(shortName) + '</span>'
          + '<span class="lf">local=' + pad(item.lf, 2) + '</span>';
        activeSeqStrip.appendChild(pill);

        if (item.kind !== "audio") {
          const hp = document.createElement("span");
          hp.className = "hud-pill";
          hp.innerHTML =
            '<span class="k">' + escapeHtml(item.track) + '</span>'
            + '<span>' + escapeHtml(item.kind === "caption" ? ('"' + item.name + '"') : item.name) + '</span>'
            + '<span class="v">local_frame=' + item.lf + '</span>';
          hudClips.appendChild(hp);
        }
      }
    }

    // ================= BUILD MULTI-TRACK TIMELINE =================
    function buildWaveformSvg(leftPeaks, rightPeaks) {
      const n = Math.max(1, leftPeaks.length);
      const ns = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(ns, "svg");
      svg.setAttribute("class", "waveform-svg");
      svg.setAttribute("viewBox", "0 0 " + n + " 40");
      svg.setAttribute("preserveAspectRatio", "none");

      const mid = 20;
      let pathTop = "";
      let pathBot = "";
      for (let i = 0; i < n; i++) {
        const l = Math.max(0.06, Math.min(1, leftPeaks[i] || 0));
        const r = Math.max(0.06, Math.min(1, rightPeaks[i] || l));
        const hl = l * 17.5;
        const hr = r * 17.5;
        const x = (i + 0.5).toFixed(2);
        pathTop += "M" + x + " " + mid + "V" + (mid - hl).toFixed(2);
        pathBot += "M" + x + " " + mid + "V" + (mid + hr).toFixed(2);
      }

      const p1 = document.createElementNS(ns, "path");
      p1.setAttribute("d", pathTop);
      p1.setAttribute("stroke", "#34d399");
      p1.setAttribute("stroke-width", "0.7");
      p1.setAttribute("stroke-linecap", "round");

      const p2 = document.createElementNS(ns, "path");
      p2.setAttribute("d", pathBot);
      p2.setAttribute("stroke", "#22d3ee");
      p2.setAttribute("stroke-width", "0.7");
      p2.setAttribute("stroke-linecap", "round");

      const centerLine = document.createElementNS(ns, "line");
      centerLine.setAttribute("x1", "0");
      centerLine.setAttribute("y1", String(mid));
      centerLine.setAttribute("x2", String(n));
      centerLine.setAttribute("y2", String(mid));
      centerLine.setAttribute("stroke", "rgba(52,211,153,0.28)");
      centerLine.setAttribute("stroke-width", "0.4");

      svg.appendChild(centerLine);
      svg.appendChild(p1);
      svg.appendChild(p2);
      return svg;
    }

    function buildTimeline() {
      const rowSpec = "26px repeat(" + Math.max(1, DATA.tracks.length) + ", 1fr)";
      trackHeadersEl.style.gridTemplateRows = rowSpec;
      timelineLanesEl.style.gridTemplateRows = rowSpec;

      for (let f = 0; f <= TOTAL_FRAMES; f += 5) {
        const pct = (f / TOTAL_FRAMES) * 100;
        const isMajor = f % 15 === 0;
        const tick = document.createElement("div");
        tick.className = "ruler-tick " + (isMajor ? "major" : "minor");
        tick.style.left = pct + "%";
        timeRulerEl.appendChild(tick);

        if (isMajor) {
          const lbl = document.createElement("span");
          lbl.className = "ruler-label" + (f === 0 ? " edge-left" : (f === TOTAL_FRAMES ? " edge-right" : ""));
          lbl.style.left = pct + "%";
          const isSec = f > 0 && f % FPS === 0;
          lbl.textContent = isSec ? (f + " (" + (f / FPS) + "s)") : String(f);
          timeRulerEl.appendChild(lbl);
        }
      }

      DATA.tracks.forEach(function (track) {
        const header = document.createElement("div");
        header.className = "track-header";
        header.innerHTML =
          '<span class="track-code" style="background:' + track.accent + ';">' + escapeHtml(track.label) + '</span>'
          + '<span class="track-name">' + escapeHtml(track.sublabel) + '</span>';
        trackHeadersEl.appendChild(header);

        const lane = document.createElement("div");
        lane.className = "track-lane";

        track.clips.forEach(function (clip) {
          const clipEl = document.createElement("div");
          clipEl.className = "clip kind-" + clip.kind + " track-" + track.id;
          const leftPct = (clip.from / TOTAL_FRAMES) * 100;
          const widthPct = (clip.duration / TOTAL_FRAMES) * 100;
          clipEl.style.left = leftPct.toFixed(4) + "%";
          clipEl.style.width = widthPct.toFixed(4) + "%";
          const endFrame = clip.from + clip.duration - 1;
          clipEl.title = clip.name + " (" + clip.from + "–" + endFrame + ") — " + clip.detail + " [Click to jump]";

          if (clip.kind === "audio") {
            clipEl.appendChild(buildWaveformSvg(DATA.waveform.left, DATA.waveform.right));
          }

          const labelEl = document.createElement("span");
          labelEl.className = "clip-label";
          if (clip.kind === "audio") {
            labelEl.textContent = clip.name + " (" + clip.from + "–" + endFrame + " · " + COMP.sampleRateKhz + " PCM)";
          } else if (clip.kind === "transition") {
            labelEl.textContent = clip.name;
          } else if (clip.kind === "caption") {
            labelEl.textContent = '"' + clip.name + '"';
          } else {
            labelEl.textContent = clip.name + " (" + clip.from + "–" + endFrame + ")";
          }

          const localEl = document.createElement("span");
          localEl.className = "clip-local";

          clipEl.appendChild(labelEl);
          clipEl.appendChild(localEl);

          clipEl.addEventListener("pointerdown", function (ev) {
            ev.stopPropagation();
            if (!video.paused) {
              video.pause();
            }
            seekToFrame(clip.from, true);
          });

          clipEl.addEventListener("dblclick", function (ev) {
            ev.stopPropagation();
            seekToFrame(clip.from, true);
            video.play().catch(function () {});
          });

          lane.appendChild(clipEl);
          clipEls.push({
            trackLabel: track.label,
            clip: clip,
            el: clipEl,
            localEl: localEl,
          });
        });

        timelineLanesEl.insertBefore(lane, playheadEl);
      });
    }

    // ================= PLAYHEAD SCRUBBING =================
    function frameFromPointerEvent(ev) {
      const rect = timelineLanesEl.getBoundingClientRect();
      const rel = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      return clampFrame(Math.floor(rel * TOTAL_FRAMES));
    }

    timelineLanesEl.addEventListener("pointerdown", function (ev) {
      isScrubbing = true;
      wasPlayingBeforeScrub = !video.paused;
      if (wasPlayingBeforeScrub) {
        video.pause();
      }
      timelineLanesEl.classList.add("scrubbing");
      try {
        timelineLanesEl.setPointerCapture(ev.pointerId);
      } catch (_) {}
      seekToFrame(frameFromPointerEvent(ev), true);
    });

    timelineLanesEl.addEventListener("pointermove", function (ev) {
      if (!isScrubbing) return;
      seekToFrame(frameFromPointerEvent(ev), true);
    });

    function endScrub(ev) {
      if (!isScrubbing) return;
      isScrubbing = false;
      timelineLanesEl.classList.remove("scrubbing");
      try {
        timelineLanesEl.releasePointerCapture(ev.pointerId);
      } catch (_) {}
      if (wasPlayingBeforeScrub) {
        video.play().catch(function () {});
      }
    }

    timelineLanesEl.addEventListener("pointerup", endScrub);
    timelineLanesEl.addEventListener("pointercancel", endScrub);

    // ================= TRANSPORT & VIDEO SYNC =================
    function updatePlayPauseUI() {
      const playing = !video.paused && !video.ended;
      iconPlay.style.display = playing ? "none" : "block";
      iconPause.style.display = playing ? "block" : "none";
    }

    function updateMuteUI() {
      const muted = video.muted || video.volume === 0;
      iconVolOn.style.display = muted ? "none" : "block";
      iconVolOff.style.display = muted ? "block" : "none";
      btnMute.classList.toggle("active", muted);
    }

    function togglePlay() {
      if (video.paused || video.ended) {
        if (currentFrame >= MAX_FRAME && !video.loop) {
          seekToFrame(0, true);
        }
        video.play().catch(function () {});
      } else {
        video.pause();
      }
    }

    function stepFrame(delta) {
      if (!video.paused) {
        video.pause();
      }
      let next = currentFrame + delta;
      if (video.loop) {
        next = ((next % TOTAL_FRAMES) + TOTAL_FRAMES) % TOTAL_FRAMES;
      } else {
        next = clampFrame(next);
      }
      seekToFrame(next, true);
    }

    btnPlay.addEventListener("click", togglePlay);
    video.addEventListener("click", togglePlay);
    btnStart.addEventListener("click", function () {
      seekToFrame(0, true);
    });
    btnPrev.addEventListener("click", function () {
      stepFrame(-1);
    });
    btnNext.addEventListener("click", function () {
      stepFrame(1);
    });

    btnLoop.addEventListener("click", function () {
      video.loop = !video.loop;
      btnLoop.classList.toggle("active", video.loop);
      btnLoop.setAttribute("aria-pressed", String(video.loop));
    });

    btnHud.addEventListener("click", function () {
      const hidden = hudEl.classList.toggle("hidden");
      const visible = !hidden;
      btnHud.classList.toggle("active", visible);
      btnHud.setAttribute("aria-pressed", String(visible));
    });

    btnMute.addEventListener("click", function () {
      video.muted = !video.muted;
      if (!video.muted && video.volume === 0) {
        video.volume = 0.8;
        volumeSlider.value = "0.8";
      }
      updateMuteUI();
    });

    volumeSlider.addEventListener("input", function () {
      const v = parseFloat(volumeSlider.value);
      video.volume = v;
      video.muted = v === 0;
      updateMuteUI();
    });

    document.querySelectorAll(".speed-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const rate = parseFloat(btn.getAttribute("data-speed") || "1");
        video.playbackRate = rate;
        document.querySelectorAll(".speed-btn").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
      });
    });

    video.volume = 0.85;
    video.addEventListener("play", updatePlayPauseUI);
    video.addEventListener("pause", updatePlayPauseUI);
    video.addEventListener("ended", updatePlayPauseUI);
    video.addEventListener("volumechange", updateMuteUI);

    function syncFromVideo() {
      if (!document.documentElement.classList.contains("v5-live-active") && !isScrubbing && !video.paused && !video.ended) {
        const f = Math.min(MAX_FRAME, Math.max(0, Math.floor(video.currentTime * FPS + 1e-4)));
        if (f !== currentFrame) {
          currentFrame = f;
          renderFrameState(f);
        }
      }
      window.requestAnimationFrame(syncFromVideo);
    }
    window.requestAnimationFrame(syncFromVideo);

    document.addEventListener("keydown", function (ev) {
      const tag = (ev.target && ev.target.tagName) ? ev.target.tagName.toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (ev.metaKey || ev.ctrlKey || ev.altKey) return;

      if (ev.code === "Space") {
        ev.preventDefault();
        togglePlay();
      } else if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        stepFrame(-1);
      } else if (ev.key === "ArrowRight") {
        ev.preventDefault();
        stepFrame(1);
      } else if (ev.key === "Home") {
        ev.preventDefault();
        seekToFrame(0, true);
      } else if (ev.key === "l" || ev.key === "L") {
        btnLoop.click();
      } else if (ev.key === "m" || ev.key === "M") {
        btnMute.click();
      } else if (ev.key === "h" || ev.key === "H") {
        btnHud.click();
      }
    });

    // ================= INSPECTOR TABS =================
    const tabBtnProps = document.getElementById("tab-btn-props");
    const tabBtnProofs = document.getElementById("tab-btn-proofs");
    const tabBtnDsl = document.getElementById("tab-btn-dsl");
    const panelProps = document.getElementById("panel-props");
    const panelProofs = document.getElementById("panel-proofs");
    const panelDsl = document.getElementById("panel-dsl");
    const openProofsBtn = document.getElementById("open-proofs-btn");

    function setActiveTab(tab) {
      const isProps = tab === "props";
      const isProofs = tab === "proofs";
      const isDsl = tab === "dsl";

      tabBtnProps.classList.toggle("active", isProps);
      tabBtnProps.setAttribute("aria-selected", String(isProps));
      panelProps.classList.toggle("active", isProps);

      tabBtnProofs.classList.toggle("active", isProofs);
      tabBtnProofs.setAttribute("aria-selected", String(isProofs));
      panelProofs.classList.toggle("active", isProofs);

      tabBtnDsl.classList.toggle("active", isDsl);
      tabBtnDsl.setAttribute("aria-selected", String(isDsl));
      panelDsl.classList.toggle("active", isDsl);
    }

    tabBtnProps.addEventListener("click", function () { setActiveTab("props"); });
    tabBtnProofs.addEventListener("click", function () { setActiveTab("proofs"); });
    tabBtnDsl.addEventListener("click", function () { setActiveTab("dsl"); });
    openProofsBtn.addEventListener("click", function () { setActiveTab("proofs"); });

    // ================= INPUT PROPS EDITOR =================
    const propInputs = {
      title: document.getElementById("prop-title"),
      subtitle: document.getElementById("prop-subtitle"),
      tagline: document.getElementById("prop-tagline"),
      badge1: document.getElementById("prop-badge1"),
      badge2: document.getElementById("prop-badge2"),
      badge3: document.getElementById("prop-badge3"),
      accent: document.getElementById("prop-accent"),
    };

    const lenBadges = {
      title: [document.getElementById("len-title"), 32],
      subtitle: [document.getElementById("len-subtitle"), 32],
      tagline: [document.getElementById("len-tagline"), 40],
      badge1: [document.getElementById("len-badge1"), 16],
      badge2: [document.getElementById("len-badge2"), 16],
      badge3: [document.getElementById("len-badge3"), 16],
    };

    const accentHexEl = document.getElementById("accent-hex");
    const accentRgbEl = document.getElementById("accent-rgb");
    const jsonPreviewEl = document.getElementById("props-json-preview");
    const cliPreviewEl = document.getElementById("props-cli-preview");
    const btnCopyJson = document.getElementById("btn-copy-json");
    const btnCopyCli = document.getElementById("btn-copy-cli");
    const btnResetProps = document.getElementById("btn-reset-props");

    function hexToRgb(hex) {
      const clean = String(hex || "#7c3aed").replace("#", "");
      if (clean.length !== 6) return { r: 124, g: 58, b: 237 };
      return {
        r: parseInt(clean.slice(0, 2), 16) || 0,
        g: parseInt(clean.slice(2, 4), 16) || 0,
        b: parseInt(clean.slice(4, 6), 16) || 0,
      };
    }

    function rgbToHex(r, g, b) {
      return "#" + [r, g, b].map(function (c) {
        return Math.max(0, Math.min(255, c)).toString(16).padStart(2, "0");
      }).join("");
    }

    function getCurrentPropsObject() {
      const rgb = hexToRgb(propInputs.accent.value);
      return {
        title: propInputs.title.value,
        subtitle: propInputs.subtitle.value,
        tagline: propInputs.tagline.value,
        badge1: propInputs.badge1.value,
        badge2: propInputs.badge2.value,
        badge3: propInputs.badge3.value,
        accent_r: rgb.r,
        accent_g: rgb.g,
        accent_b: rgb.b,
      };
    }

    function highlightJson(obj) {
      const lines = ["{"];
      const keys = Object.keys(obj);
      keys.forEach(function (k, idx) {
        const v = obj[k];
        const comma = idx < keys.length - 1 ? "," : "";
        const valHtml = typeof v === "number"
          ? '<span class="jn">' + v + '</span>'
          : '<span class="js">' + escapeHtml(JSON.stringify(v)) + '</span>';
        lines.push('  <span class="jk">"' + escapeHtml(k) + '"</span>: ' + valHtml + comma);
      });
      lines.push("}");
      return lines.join("\n");
    }

    function buildCliCommand(obj) {
      const compact = JSON.stringify(obj);
      const shellEscaped = compact.replace(/'/g, "'\\''");
      return "./scripts/render-video.sh --props '" + shellEscaped + "'";
    }

    let latestJsonPretty = "";
    let latestCliCmd = "";

    function updatePropsPreview() {
      Object.keys(lenBadges).forEach(function (k) {
        const el = lenBadges[k][0];
        const max = lenBadges[k][1];
        el.textContent = propInputs[k].value.length + "/" + max;
      });

      const obj = getCurrentPropsObject();
      const hex = propInputs.accent.value.toLowerCase();
      accentHexEl.textContent = hex;
      accentRgbEl.textContent = "rgb(" + obj.accent_r + ", " + obj.accent_g + ", " + obj.accent_b + ")";

      latestJsonPretty = JSON.stringify(obj, null, 2);
      latestCliCmd = buildCliCommand(obj);

      jsonPreviewEl.innerHTML = highlightJson(obj);
      const compactEscaped = escapeHtml(JSON.stringify(obj).replace(/'/g, "'\\''"));
      cliPreviewEl.innerHTML =
        '<span class="cmd-bin">./scripts/render-video.sh</span> '
        + '<span class="cmd-flag">--props</span> '
        + '<span class="js">\'' + compactEscaped + '\'</span>';
    }

    Object.keys(propInputs).forEach(function (k) {
      propInputs[k].addEventListener("input", updatePropsPreview);
    });

    document.querySelectorAll(".swatch").forEach(function (sw) {
      sw.addEventListener("click", function () {
        const color = sw.getAttribute("data-color");
        if (color) {
          propInputs.accent.value = color;
          updatePropsPreview();
        }
      });
    });

    btnResetProps.addEventListener("click", function () {
      const d = DATA.defaultProps;
      propInputs.title.value = d.title;
      propInputs.subtitle.value = d.subtitle;
      propInputs.tagline.value = d.tagline;
      propInputs.badge1.value = d.badge1;
      propInputs.badge2.value = d.badge2;
      propInputs.badge3.value = d.badge3;
      propInputs.accent.value = rgbToHex(d.accent_r, d.accent_g, d.accent_b);
      updatePropsPreview();
    });

    function copyText(text, btn, idleLabel) {
      function flash() {
        btn.classList.add("copied");
        btn.textContent = "Copied!";
        setTimeout(function () {
          btn.classList.remove("copied");
          btn.textContent = idleLabel;
        }, 1400);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(flash).catch(function () {
          fallbackCopy(text);
          flash();
        });
      } else {
        fallbackCopy(text);
        flash();
      }
    }

    function fallbackCopy(text) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
      } catch (_) {}
      document.body.removeChild(ta);
    }

    btnCopyJson.addEventListener("click", function () {
      copyText(latestJsonPretty, btnCopyJson, "Copy JSON");
    });
    btnCopyCli.addEventListener("click", function () {
      copyText(latestCliCmd, btnCopyCli, "Copy CLI");
    });

    // ================= FORMAL PROOFS (ANTT) & CRATES =================
    const proofStatsEl = document.getElementById("proof-stats");
    const cratesStripEl = document.getElementById("crates-strip");
    const proofSearchEl = document.getElementById("proof-search");
    const proofChipsEl = document.getElementById("proof-module-chips");
    const proofModulesEl = document.getElementById("proof-modules");

    let activeModuleFilter = "ALL";
    let searchQuery = "";

    function renderProofStats() {
      const s = DATA.specs;
      const crateCount = Array.isArray(DATA.crates) ? DATA.crates.length : 0;
      proofStatsEl.innerHTML =
        '<div class="stat-pill"><span class="num">' + crateCount + '</span><span class="lbl">Crates</span></div>'
        + '<div class="stat-pill"><span class="num">' + s.total_declarations + '</span><span class="lbl">AnTT Decls</span></div>'
        + '<div class="stat-pill"><span class="num">' + s.total_theorems + '</span><span class="lbl">Theorems</span></div>'
        + '<div class="stat-pill"><span class="num ok">' + s.total_holes + ' / ' + s.total_axioms + '</span><span class="lbl">Holes / Ax</span></div>';
    }

    function renderCratesStrip() {
      if (!cratesStripEl) return;
      cratesStripEl.innerHTML = "";
      const crates = Array.isArray(DATA.crates) ? DATA.crates : [];
      crates.forEach(function (c) {
        const pill = document.createElement("span");
        pill.className = "crate-pill";
        pill.title = c.name + ": " + c.role + " (" + c.file_count + " .rt files, " + c.lines + " lines)";
        pill.innerHTML = '<span>' + escapeHtml(c.name) + '</span><span class="loc">' + c.file_count + 'f</span>';
        cratesStripEl.appendChild(pill);
      });
    }

    function renderProofChips() {
      proofChipsEl.innerHTML = "";
      const allChip = document.createElement("button");
      allChip.type = "button";
      allChip.className = "filter-chip" + (activeModuleFilter === "ALL" ? " active" : "");
      allChip.textContent = "All (" + DATA.specs.total_declarations + ")";
      allChip.addEventListener("click", function () {
        activeModuleFilter = "ALL";
        renderProofChips();
        renderProofModules();
      });
      proofChipsEl.appendChild(allChip);

      DATA.specs.modules.forEach(function (mod) {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "filter-chip" + (activeModuleFilter === mod.name ? " active" : "");
        chip.textContent = mod.name + " (" + mod.count + ")";
        chip.addEventListener("click", function () {
          activeModuleFilter = mod.name;
          renderProofChips();
          renderProofModules();
        });
        proofChipsEl.appendChild(chip);
      });
    }

    function renderProofModules() {
      proofModulesEl.innerHTML = "";
      const q = searchQuery.trim().toLowerCase();
      let renderedCount = 0;

      DATA.specs.modules.forEach(function (mod) {
        if (activeModuleFilter !== "ALL" && mod.name !== activeModuleFilter) return;

        const matching = mod.declarations.filter(function (d) {
          if (!q) return true;
          return d.name.toLowerCase().indexOf(q) !== -1
            || d.signature.toLowerCase().indexOf(q) !== -1
            || d.kind.toLowerCase().indexOf(q) !== -1
            || mod.name.toLowerCase().indexOf(q) !== -1;
        });

        if (matching.length === 0) return;
        renderedCount += matching.length;

        const card = document.createElement("div");
        card.className = "proof-module";

        const head = document.createElement("div");
        head.className = "proof-module-head";
        head.innerHTML =
          '<div class="proof-module-title"><span>' + escapeHtml(mod.name) + '</span>'
          + '<span class="proof-module-file">' + escapeHtml(mod.file) + '</span></div>'
          + '<span class="tab-count">' + matching.length + '</span>';
        head.addEventListener("click", function () {
          card.classList.toggle("collapsed");
        });

        const list = document.createElement("div");
        list.className = "proof-list";

        matching.forEach(function (d) {
          const item = document.createElement("div");
          item.className = "proof-item";
          const statusLabel = d.verified ? "ADMITTED · 0 HOLES" : (d.is_axiom ? "AXIOM" : (d.holes + " HOLES"));
          item.innerHTML =
            '<div class="proof-item-top">'
            + '<div class="proof-name-wrap">'
            + '<span class="kind-badge kind-' + escapeHtml(d.kind) + '">' + escapeHtml(d.kind) + '</span>'
            + '<span class="proof-name" title="Line ' + d.line + '">' + escapeHtml(d.name) + '</span>'
            + '</div>'
            + '<span class="proof-status">' + escapeHtml(statusLabel) + '</span>'
            + '</div>'
            + '<div class="proof-sig">' + escapeHtml(d.signature || "Type 0") + '</div>';
          list.appendChild(item);
        });

        card.appendChild(head);
        card.appendChild(list);
        proofModulesEl.appendChild(card);
      });

      if (renderedCount === 0) {
        const empty = document.createElement("div");
        empty.className = "empty-proofs";
        empty.textContent = 'No AnTT declarations match "' + searchQuery + '".';
        proofModulesEl.appendChild(empty);
      }
    }

    proofSearchEl.addEventListener("input", function () {
      searchQuery = proofSearchEl.value;
      renderProofModules();
    });

    // ================= SCENE DSL EDITOR & LIVE SERVER =================
    const dslEditorEl = document.getElementById("dsl-editor");
    const dslSummaryEl = document.getElementById("dsl-summary");
    const dslCliPreviewEl = document.getElementById("dsl-cli-preview");
    const dslStatusEl = document.getElementById("dsl-render-status");
    const propsStatusEl = document.getElementById("props-render-status");
    const btnRenderDsl = document.getElementById("btn-render-dsl");
    const btnRenderProps = document.getElementById("btn-render-props");
    const btnResetDsl = document.getElementById("btn-reset-dsl");
    const btnDownloadDsl = document.getElementById("btn-download-dsl");
    const btnExportOtio = document.getElementById("btn-export-otio");
    const btnCopyDslCli = document.getElementById("btn-copy-dsl-cli");
    const btnCopyDslFull = document.getElementById("btn-copy-dsl-full");
    const btnRestoreDsl = document.getElementById("btn-restore-video-dsl");
    const btnRestoreProps = document.getElementById("btn-restore-video-props");

    const KNOWN_DSL_CMDS = {
      RSCENE: true,
      RENDER: true,
      CONFIG: true,
      BG: true,
      GLOW: true,
      RECT: true,
      CIRCLE: true,
      STAR: true,
      RING: true,
      BAR: true,
      BLUR: true,
      IMG: true,
      IMG_MASK: true,
      VIDEO: true,
      TEXT: true,
      VTEXT: true,
      MESH3D: true,
      NOISE: true,
      LEAK: true,
      LUT: true,
      CAPTION: true,
      AUDIO: true,
      AUDIO_FILE: true,
      SPRITE: true,
      FADE: true,
      GRAIN: true,
      MESH_BG: true,
      ORB: true,
      HEX_RADAR: true,
      WAVEFORM: true,
      RAIN: true,
      SPARKLE: true,
      SCORE: true,
    };

    const MEDIA_DSL_CMDS = {
      IMG: true,
      IMG_MASK: true,
      VIDEO: true,
      SPRITE: true,
      AUDIO_FILE: true,
    };

    const DSL_CMD_CATEGORIES = {
      RSCENE: "control",
      RENDER: "control",
      CONFIG: "control",
      BG: "background",
      MESH_BG: "background",
      NOISE: "background",
      LEAK: "background",
      LUT: "background",
      GRAIN: "background",
      FADE: "background",
      RECT: "shape",
      CIRCLE: "shape",
      STAR: "shape",
      RING: "shape",
      BAR: "shape",
      BLUR: "shape",
      GLOW: "shape",
      MESH3D: "shape",
      ORB: "shape",
      HEX_RADAR: "shape",
      WAVEFORM: "shape",
      IMG: "media",
      IMG_MASK: "media",
      VIDEO: "media",
      SPRITE: "media",
      TEXT: "text",
      VTEXT: "text",
      CAPTION: "text",
      RAIN: "fx",
      SPARKLE: "fx",
      AUDIO: "audio",
      AUDIO_FILE: "audio",
      SCORE: "audio",
    };

    const VIDEO_DSL_CMDS = {
      BG: true,
      GLOW: true,
      RECT: true,
      CIRCLE: true,
      STAR: true,
      RING: true,
      BAR: true,
      BLUR: true,
      IMG: true,
      IMG_MASK: true,
      VIDEO: true,
      TEXT: true,
      VTEXT: true,
      MESH3D: true,
      NOISE: true,
      LEAK: true,
      LUT: true,
      SPRITE: true,
      FADE: true,
      GRAIN: true,
      MESH_BG: true,
      ORB: true,
      HEX_RADAR: true,
      WAVEFORM: true,
      RAIN: true,
      SPARKLE: true,
    };

    const DEFAULT_VIDEO_SRC = video.getAttribute("src") || "";
    const DEFAULT_META_HTML = document.getElementById("comp-meta").innerHTML;
    let activeBlobUrl = null;
    let localServerOnline = false;

    function showStatus(el, kind, message) {
      el.className = "live-status-banner visible " + kind;
      el.textContent = message;
    }

    function setRestoreButtonsVisible(visible) {
      const disp = visible ? "inline-flex" : "none";
      btnRestoreDsl.style.display = disp;
      btnRestoreProps.style.display = disp;
    }

    function restoreDefaultVideo() {
      if (activeBlobUrl) {
        URL.revokeObjectURL(activeBlobUrl);
        activeBlobUrl = null;
      }
      if (DEFAULT_VIDEO_SRC) {
        video.src = DEFAULT_VIDEO_SRC;
        video.load();
      }
      document.getElementById("comp-meta").innerHTML = DEFAULT_META_HTML;
      setRestoreButtonsVisible(false);
      showStatus(dslStatusEl, "info", "Restored embedded flagship showcase video.");
      showStatus(propsStatusEl, "info", "Restored embedded flagship showcase video.");
    }

    btnRestoreDsl.addEventListener("click", restoreDefaultVideo);
    btnRestoreProps.addEventListener("click", restoreDefaultVideo);

    function analyzeSceneDsl(text) {
      const lines = String(text || "").split(/\r?\n/);
      let cfgW = 640;
      let cfgH = 360;
      let cfgFps = 30;
      let cfgDur = 120;
      let layers = 0;
      let captions = 0;
      let audio = 0;
      let images = 0;
      let directives = 0;
      const warnings = [];

      for (let i = 0; i < lines.length; i++) {
        const trimmed = lines[i].trim();
        if (!trimmed || trimmed.charAt(0) === "#") continue;
        directives += 1;

        const quoteCount = (trimmed.match(/"/g) || []).length;
        if (quoteCount % 2 !== 0) {
          warnings.push("Line " + (i + 1) + ": unclosed quote");
        }

        const parts = trimmed.split(/\s+/);
        const cmd = parts[0];
        if (!KNOWN_DSL_CMDS[cmd]) {
          warnings.push("Line " + (i + 1) + ": unknown '" + cmd + "'");
          continue;
        }
        if (cmd === "CONFIG" && parts.length >= 5) {
          const w = parseInt(parts[1], 10);
          const h = parseInt(parts[2], 10);
          const f = parseInt(parts[3], 10);
          const d = parseInt(parts[4], 10);
          if (!Number.isNaN(w)) cfgW = Math.max(1, w);
          if (!Number.isNaN(h)) cfgH = Math.max(1, h);
          if (!Number.isNaN(f)) cfgFps = Math.max(1, f);
          if (!Number.isNaN(d)) cfgDur = Math.max(1, d);
        } else if (cmd === "CAPTION") {
          captions += 1;
        } else if (cmd === "AUDIO" || cmd === "AUDIO_FILE" || cmd === "SCORE") {
          audio += 1;
        } else if (cmd === "IMG" || cmd === "IMG_MASK" || cmd === "VIDEO" || cmd === "SPRITE") {
          images += 1;
          layers += 1;
        } else if (cmd !== "RSCENE" && cmd !== "RENDER") {
          layers += 1;
        }
      }

      return {
        lineCount: lines.length,
        directives: directives,
        width: cfgW,
        height: cfgH,
        fps: cfgFps,
        duration: cfgDur,
        layers: layers,
        captions: captions,
        audio: audio,
        images: images,
        warnings: warnings,
      };
    }

    function buildOtioFromRscene(text, timelineName) {
      const lines = String(text || "").split(/\r?\n/);
      let w = 640;
      let h = 360;
      let fps = 30;
      let dur = 120;
      const videoEvs = [];
      const transitionEvs = [];
      const captionEvs = [];
      const audioEvs = [];
      const controlLines = [];

      function rt(val, rate) {
        return { OTIO_SCHEMA: "RationalTime.1", rate: Number(rate), value: Number(val) };
      }
      function tr(start, len, rate) {
        return { OTIO_SCHEMA: "TimeRange.1", start_time: rt(start, rate), duration: rt(len, rate) };
      }
      function makeGap(len, rate) {
        return {
          OTIO_SCHEMA: "Gap.1",
          name: "",
          metadata: {},
          source_range: tr(0, len, rate),
          effects: [],
          markers: [],
          enabled: true,
        };
      }
      function clipMeta(ev) {
        return {
          directive: ev.cmd,
          params: ev.params || [],
          params_scope: "full",
          line: ev.line,
          lineno: ev.line,
          quoted: ev.hasQuoted ? ev.quoted : undefined,
          category: DSL_CMD_CATEGORIES[ev.cmd] || "layer",
          start_frame: ev.start,
          end_frame: ev.start + ev.duration,
          duration_frames: ev.duration,
          text: ev.text || undefined,
          path: ev.mediaPath || undefined,
        };
      }
      function makeClip(ev, rate) {
        const useExt = !!ev.isMedia || !!ev.mediaPath;
        const mp = ev.mediaPath || "";
        const mediaRef = useExt
          ? {
              OTIO_SCHEMA: "ExternalReference.1",
              name: mp.split("/").pop() || ev.name,
              metadata: {},
              available_range: tr(0, (ev.trim || 0) + ev.duration, rate),
              target_url: mp.indexOf("://") !== -1 ? mp : ("file://" + mp),
            }
          : {
              OTIO_SCHEMA: "GeneratorReference.1",
              name: ev.name,
              metadata: {},
              available_range: tr(0, ev.duration, rate),
              generator_kind: "remotion_rattle." + ev.cmd.toLowerCase(),
              parameters: { directive: ev.cmd },
            };
        return {
          OTIO_SCHEMA: "Clip.1",
          name: ev.name,
          metadata: { remotion_rattle: clipMeta(ev) },
          source_range: tr(ev.trim || 0, ev.duration, rate),
          media_references: { DEFAULT_MEDIA: mediaRef },
          active_media_reference_key: "DEFAULT_MEDIA",
          effects: [],
          markers: [],
          enabled: true,
        };
      }
      function makeTransition(ev, rate) {
        return {
          OTIO_SCHEMA: "Transition.1",
          name: ev.name || "FADE",
          metadata: { remotion_rattle: Object.assign({}, clipMeta(ev), { transition_type: "SMPTE_Dissolve" }) },
          source_range: null,
          effects: [],
          markers: [],
          enabled: true,
          in_offset: rt(0, rate),
          out_offset: rt(0, rate),
          transition_type: "SMPTE_Dissolve",
        };
      }
      function packTracks(events, baseName, kind, role, rate) {
        const sorted = events.slice().sort(function (a, b) {
          return a.start - b.start || b.duration - a.duration;
        });
        const lanes = [];
        sorted.forEach(function (ev) {
          let placed = false;
          for (let i = 0; i < lanes.length; i++) {
            if (ev.start >= lanes[i].cursor) {
              if (ev.start > lanes[i].cursor) {
                lanes[i].children.push(makeGap(ev.start - lanes[i].cursor, rate));
              }
              lanes[i].children.push(makeClip(ev, rate));
              lanes[i].cursor = ev.start + ev.duration;
              placed = true;
              break;
            }
          }
          if (!placed) {
            const children = [];
            if (ev.start > 0) children.push(makeGap(ev.start, rate));
            children.push(makeClip(ev, rate));
            lanes.push({ cursor: ev.start + ev.duration, children: children });
          }
        });
        if (lanes.length === 0) lanes.push({ cursor: 0, children: [] });
        return lanes.map(function (lane, idx) {
          return {
            OTIO_SCHEMA: "Track.1",
            name: lanes.length === 1 ? baseName : (baseName + " " + (idx + 1)),
            kind: kind,
            metadata: { remotion_rattle: { role: role, lane: idx + 1 } },
            source_range: null,
            children: lane.children,
            effects: [],
            markers: [],
            enabled: true,
          };
        });
      }

      for (let i = 0; i < lines.length; i++) {
        const lineNo = i + 1;
        const raw = lines[i].trim();
        if (!raw || raw.charAt(0) === "#") continue;
        const qMatch = raw.match(/"([^"]*)"/);
        const hasQ = qMatch !== null;
        const quoted = hasQ ? qMatch[1] : "";
        const head = qMatch ? raw.slice(0, qMatch.index) : raw.split("#")[0];
        const parts = head.trim().split(/\s+/);
        if (!parts.length || !parts[0]) continue;
        const cmd = parts[0].toUpperCase();
        const nums = [];
        for (let k = 1; k < parts.length; k++) {
          if (/^[+-]?\d+$/.test(parts[k])) nums.push(parseInt(parts[k], 10));
        }
        const isMediaCmd = cmd === "IMG" || cmd === "IMG_MASK" || cmd === "VIDEO" || cmd === "SPRITE" || cmd === "AUDIO_FILE";

        if (cmd === "CONFIG" && nums.length >= 4) {
          w = Math.max(1, nums[0]);
          h = Math.max(1, nums[1]);
          fps = Math.max(1, nums[2]);
          dur = Math.max(1, nums[3]);
          controlLines.push({ directive: "CONFIG", line: lineNo, lineno: lineNo, params: nums.slice(0, 4) });
        } else if (cmd === "RSCENE") {
          controlLines.push({ directive: "RSCENE", line: lineNo, lineno: lineNo, params: nums.length ? [nums[0]] : [], quoted: hasQ ? quoted : undefined });
        } else if (cmd === "RENDER") {
          controlLines.push({ directive: "RENDER", line: lineNo, lineno: lineNo, mode: parts[1] || "", params: nums });
        } else if (cmd === "FADE" && nums.length >= 8) {
          transitionEvs.push({
            cmd: "FADE", name: "FADE", start: Math.max(0, nums[0]), duration: Math.max(1, nums[1]),
            trim: 0, params: nums, line: lineNo, hasQuoted: hasQ, quoted: quoted,
          });
        } else if (VIDEO_DSL_CMDS[cmd] && nums.length >= 2) {
          const isMedia = cmd === "IMG" || cmd === "IMG_MASK" || cmd === "VIDEO" || cmd === "SPRITE";
          const isTxt = cmd === "TEXT" || cmd === "VTEXT";
          const label = isMedia && quoted
            ? (cmd + ": " + quoted.split("/").pop())
            : (isTxt && quoted ? (cmd + ': "' + quoted.slice(0, 26) + '"') : cmd);
          videoEvs.push({
            cmd: cmd, name: label, start: Math.max(0, nums[0]), duration: Math.max(1, nums[1]),
            trim: 0, mediaPath: isMedia ? quoted : "", isMedia: isMedia, text: isTxt ? quoted : "",
            params: nums, line: lineNo, hasQuoted: hasQ, quoted: quoted,
          });
        } else if (cmd === "CAPTION" && nums.length >= 2) {
          const cs = Math.max(0, nums[0]);
          const ce = Math.max(cs + 1, nums[1]);
          captionEvs.push({
            cmd: "CAPTION", name: quoted || ("Caption " + cs + "-" + ce), start: cs, duration: ce - cs,
            trim: 0, mediaPath: "", text: quoted, params: nums, line: lineNo, hasQuoted: true, quoted: quoted,
          });
        } else if (cmd === "AUDIO" && nums.length >= 7) {
          audioEvs.push({
            cmd: "AUDIO", name: "Synth (" + nums[2] + "->" + nums[3] + "Hz)", start: Math.max(0, nums[0]), duration: Math.max(1, nums[1]),
            trim: 0, mediaPath: "", text: "", params: nums, line: lineNo, hasQuoted: false, quoted: "",
          });
        } else if (cmd === "AUDIO_FILE" && nums.length >= 5) {
          audioEvs.push({
            cmd: "AUDIO_FILE", name: quoted ? ("Audio: " + quoted.split("/").pop()) : "AudioFile", start: Math.max(0, nums[0]), duration: Math.max(1, nums[1]),
            trim: Math.max(0, nums[2]), mediaPath: quoted, isMedia: isMediaCmd, text: "", params: nums, line: lineNo, hasQuoted: hasQ, quoted: quoted,
          });
        } else if (cmd === "SCORE" && nums.length >= 4) {
          audioEvs.push({
            cmd: "SCORE", name: "Score (" + nums[2] + " BPM)", start: Math.max(0, nums[0]), duration: Math.max(1, nums[1]),
            trim: 0, mediaPath: "", text: "", params: nums, line: lineNo, hasQuoted: false, quoted: "",
          });
        }
      }

      const transitionTracks = transitionEvs.length
        ? [{
            OTIO_SCHEMA: "Track.1",
            name: "Transitions",
            kind: "Video",
            metadata: { remotion_rattle: { role: "transitions", lane: 1 } },
            source_range: null,
            children: transitionEvs.slice().sort(function (a, b) { return a.start - b.start || a.line - b.line; }).map(function (ev) { return makeTransition(ev, fps); }),
            effects: [],
            markers: [],
            enabled: true,
          }]
        : [];
      const tracks = []
        .concat(packTracks(videoEvs, "Video", "Video", "video", fps))
        .concat(transitionTracks)
        .concat(packTracks(captionEvs, "Captions", "Video", "captions", fps))
        .concat(packTracks(audioEvs, "Audio", "Audio", "audio", fps));

      return {
        OTIO_SCHEMA: "Timeline.1",
        name: timelineName || "remotion_rattle_scene",
        global_start_time: rt(0, fps),
        metadata: {
          remotion_rattle: {
            exporter: "remotion-rattle/studio",
            exporter_version: 5,
            width: w,
            height: h,
            fps: fps,
            duration_frames: dur,
            video_clips: videoEvs.length,
            transition_clips: transitionEvs.length,
            caption_clips: captionEvs.length,
            audio_clips: audioEvs.length,
            control: { lines: controlLines },
          },
        },
        tracks: {
          OTIO_SCHEMA: "Stack.1",
          name: "tracks",
          metadata: {},
          source_range: tr(0, dur, fps),
          children: tracks,
          effects: [],
          markers: [],
          enabled: true,
        },
      };
    }

    const DSL_CLI_CMD = "./scripts/render-scene.sh my_video.rscene";

    function buildDslFullSnippet(sceneText) {
      const clean = String(sceneText || "").replace(/\s+$/, "");
      return "cat <<'EOF' > my_video.rscene\n" + clean + "\nEOF\n" + DSL_CLI_CMD;
    }

    function updateDslPreview() {
      const info = analyzeSceneDsl(dslEditorEl.value);
      const sec = (info.duration / Math.max(1, info.fps)).toFixed(2);
      const statusHtml = info.warnings.length === 0
        ? '<span class="dsl-pill ok">VALID .rscene v5</span>'
        : '<span class="dsl-pill warn" title="' + escapeHtml(info.warnings.join("; ")) + '">' + info.warnings.length + ' warning(s)</span>';

      dslSummaryEl.innerHTML =
        statusHtml
        + '<span class="dsl-pill">' + info.width + '×' + info.height + ' @ ' + info.fps + 'fps · ' + info.duration + 'f (' + sec + 's)</span>'
        + '<span class="dsl-pill">' + info.lineCount + ' lines</span>'
        + '<span class="dsl-pill">' + info.layers + ' layers · ' + info.captions + ' captions · ' + info.audio + ' audio</span>';

      dslCliPreviewEl.innerHTML =
        '<span class="cmd-bin">./scripts/render-scene.sh</span> '
        + '<span class="js">my_video.rscene</span>';
    }

    dslEditorEl.value = DATA.defaultSceneDsl || "";
    dslEditorEl.addEventListener("input", updateDslPreview);

    btnResetDsl.addEventListener("click", function () {
      dslEditorEl.value = DATA.defaultSceneDsl || "";
      updateDslPreview();
    });

    btnDownloadDsl.addEventListener("click", function () {
      const blob = new Blob([dslEditorEl.value], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "my_video.rscene";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    });

    if (btnExportOtio) {
      btnExportOtio.addEventListener("click", function () {
        const otio = buildOtioFromRscene(dslEditorEl.value, "my_video");
        const jsonText = JSON.stringify(otio, null, 2) + "\n";
        const blob = new Blob([jsonText], { type: "application/json;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "my_video.otio";
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
        const meta = otio.metadata.remotion_rattle;
        showStatus(
          dslStatusEl,
          "success",
          "Exported OpenTimelineIO Timeline.1 (my_video.otio): "
            + otio.tracks.children.length + " tracks ("
            + meta.video_clips + " video, " + meta.caption_clips + " captions, "
            + meta.audio_clips + " audio @ " + meta.fps + "fps)."
        );
      });
    }

    btnCopyDslCli.addEventListener("click", function () {
      copyText(DSL_CLI_CMD, btnCopyDslCli, "Copy CLI");
    });

    btnCopyDslFull.addEventListener("click", function () {
      copyText(buildDslFullSnippet(dslEditorEl.value), btnCopyDslFull, "Copy Full");
    });

    function isHttpOrigin() {
      return window.location.protocol === "http:" || window.location.protocol === "https:";
    }

    function probeLocalServer() {
      if (!isHttpOrigin() || typeof window.fetch !== "function") {
        localServerOnline = false;
        return;
      }
      window.fetch("/api/health", { cache: "no-store" })
        .then(function (res) { return res.ok ? res.json() : null; })
        .then(function (json) {
          if (json && json.ok) {
            localServerOnline = true;
            showStatus(
              dslStatusEl,
              "info",
              "Local Studio server connected (" + json.theorems + " AnTT declarations · " + (json.jobs || 4) + " workers). Click Render Live to compile & play."
            );
          }
        })
        .catch(function () {
          localServerOnline = false;
        });
    }

    function swapVideoWithBlob(blob, label) {
      if (activeBlobUrl) {
        URL.revokeObjectURL(activeBlobUrl);
      }
      activeBlobUrl = URL.createObjectURL(blob);
      video.src = activeBlobUrl;
      video.load();
      video.play().catch(function () {});
      document.getElementById("comp-meta").innerHTML =
        '<span class="dot" aria-hidden="true"></span><span>' + escapeHtml(label) + '</span>';
      setRestoreButtonsVisible(true);
    }

    function renderLiveScene() {
      if (!isHttpOrigin() || typeof window.fetch !== "function") {
        showStatus(
          dslStatusEl,
          "offline",
          "Static offline mode detected. Run `./studio/server.py` and open http://127.0.0.1:8765 for live rendering, or run: " + DSL_CLI_CMD
        );
        return;
      }

      const sceneText = dslEditorEl.value;
      if (!sceneText.trim()) {
        showStatus(dslStatusEl, "error", "Scene DSL editor is empty.");
        return;
      }

      btnRenderDsl.disabled = true;
      btnRenderDsl.textContent = "Rendering via Rattle (4 cores)...";
      showStatus(dslStatusEl, "info", "Invoking native ./scripts/render-scene.sh on local Studio server...");

      window.fetch("/api/render-scene", {
        method: "POST",
        headers: { "Content-Type": "text/plain; charset=utf-8" },
        body: sceneText,
      })
        .then(function (res) {
          if (!res.ok) {
            return res.text().then(function (txt) {
              throw new Error("HTTP " + res.status + ": " + txt.slice(0, 260));
            });
          }
          const fallbackCfg = analyzeSceneDsl(sceneText);
          const renderMs = res.headers.get("X-Render-Ms") || "?";
          const sw = res.headers.get("X-Scene-Width") || String(fallbackCfg.width);
          const sh = res.headers.get("X-Scene-Height") || String(fallbackCfg.height);
          const sfps = res.headers.get("X-Scene-Fps") || String(fallbackCfg.fps);
          const sdur = res.headers.get("X-Scene-Duration") || String(fallbackCfg.duration);
          return res.blob().then(function (blob) {
            return { blob: blob, renderMs: renderMs, label: "LIVE SCENE · " + sw + "×" + sh + " · " + sfps + " fps · " + sdur + " frames" };
          });
        })
        .then(function (result) {
          swapVideoWithBlob(result.blob, result.label);
          showStatus(
            dslStatusEl,
            "success",
            "Rendered custom .rscene natively in " + result.renderMs + " ms (" + Math.round(result.blob.size / 1024) + " KB MP4)."
          );
        })
        .catch(function (err) {
          if (!localServerOnline) {
            showStatus(
              dslStatusEl,
              "offline",
              "Local Studio server not reachable. Start `./studio/server.py` (http://127.0.0.1:8765), or render via CLI: " + DSL_CLI_CMD
            );
          } else {
            showStatus(dslStatusEl, "error", "Live render failed: " + (err && err.message ? err.message : String(err)));
          }
        })
        .finally(function () {
          btnRenderDsl.disabled = false;
          btnRenderDsl.textContent = "Render Live (Local Server)";
        });
    }

    function renderLiveProps() {
      if (!isHttpOrigin() || typeof window.fetch !== "function") {
        showStatus(
          propsStatusEl,
          "offline",
          "Static offline mode detected. Start `./studio/server.py` (http://127.0.0.1:8765) for live rendering, or copy the CLI command below."
        );
        return;
      }

      const payload = getCurrentPropsObject();
      btnRenderProps.disabled = true;
      btnRenderProps.textContent = "Rendering via Rattle (4 cores)...";
      showStatus(propsStatusEl, "info", "Invoking native ./scripts/render-video.sh --props on local Studio server...");

      window.fetch("/api/render-props", {
        method: "POST",
        headers: { "Content-Type": "application/json; charset=utf-8" },
        body: JSON.stringify(payload),
      })
        .then(function (res) {
          if (!res.ok) {
            return res.text().then(function (txt) {
              throw new Error("HTTP " + res.status + ": " + txt.slice(0, 260));
            });
          }
          const renderMs = res.headers.get("X-Render-Ms") || "?";
          return res.blob().then(function (blob) {
            return { blob: blob, renderMs: renderMs };
          });
        })
        .then(function (result) {
          swapVideoWithBlob(result.blob, "LIVE PROPS · " + COMP.width + "×" + COMP.height + " · " + COMP.fps + " fps · " + COMP.durationInFrames + " frames");
          showStatus(
            propsStatusEl,
            "success",
            "Re-rendered showcase with live inputProps in " + result.renderMs + " ms (" + Math.round(result.blob.size / 1024) + " KB MP4)."
          );
        })
        .catch(function (err) {
          if (!localServerOnline) {
            showStatus(
              propsStatusEl,
              "offline",
              "Local Studio server not reachable. Start `./studio/server.py` (http://127.0.0.1:8765), or copy the CLI command below."
            );
          } else {
            showStatus(propsStatusEl, "error", "Live render failed: " + (err && err.message ? err.message : String(err)));
          }
        })
        .finally(function () {
          btnRenderProps.disabled = false;
          btnRenderProps.textContent = "Render Live (Local Server)";
        });
    }

    btnRenderDsl.addEventListener("click", renderLiveScene);
    btnRenderProps.addEventListener("click", renderLiveProps);

    const viewportWrapperEl = document.querySelector(".viewport-wrapper");

    function applyViewportAspect() {
      if (!viewportWrapperEl || !(COMP.width > 0) || !(COMP.height > 0)) return;
      const ar = COMP.width / COMP.height;
      viewportWrapperEl.style.aspectRatio = String(ar);
      if (Math.abs(ar - (16 / 9)) <= 0.01) {
        viewportWrapperEl.style.width = "";
        viewportWrapperEl.style.height = "";
        return;
      }
      const stage = viewportWrapperEl.parentElement;
      if (!stage) return;
      const availW = Math.max(160, Math.min(780, stage.clientWidth - 44));
      const availH = Math.max(120, stage.clientHeight - 76);
      let w = availW;
      let h = w / ar;
      if (h > availH) {
        h = availH;
        w = h * ar;
      }
      viewportWrapperEl.style.width = Math.round(w) + "px";
      viewportWrapperEl.style.height = Math.round(h) + "px";
    }

    window.addEventListener("resize", applyViewportAspect);

    // ================= INITIALIZE =================
    applyViewportAspect();
    buildTimeline();
    updatePropsPreview();
    updateDslPreview();
    renderProofStats();
    renderCratesStrip();
    renderProofChips();
    renderProofModules();
    updatePlayPauseUI();
    updateMuteUI();
    renderFrameState(0);
    probeLocalServer();
  })();
  </script>
  <script>__V5_JS__</script>
  <script>__V6_JS__</script>
</body>
</html>
"""


def render_studio_html(
    *,
    video_data_uri: str,
    video_bytes: int,
    poster_data_uri: str,
    width: int,
    height: int,
    fps: int,
    duration_frames: int,
    audio_info: dict[str, Any],
    specs_info: dict[str, Any],
    crates_info: list[dict[str, Any]] | None = None,
    tracks: list[dict[str, Any]] | None = None,
    default_scene_dsl: str | None = None,
    scene_dsl_source: str = "built-in example",
) -> str:
    """Assemble the complete standalone Remotion Studio HTML document."""
    duration_sec = duration_frames / fps if fps > 0 else 5.0
    sample_rate_khz = f"{audio_info['sample_rate'] / 1000:.1f}kHz"
    channel_label = "Stereo" if audio_info["channels"] >= 2 else "Mono"
    total_decls = specs_info["total_declarations"]
    total_holes = specs_info["total_holes"]
    total_axioms = specs_info["total_axioms"]
    active_crates = crates_info if crates_info is not None else scan_workspace_crates()
    crate_count = len(active_crates)

    active_tracks = tracks if tracks is not None else build_timeline_tracks()
    scene_text = default_scene_dsl if default_scene_dsl is not None else DEFAULT_SCENE_DSL.strip() + "\n"

    studio_data = {
        "composition": {
            "width": width,
            "height": height,
            "fps": fps,
            "durationInFrames": duration_frames,
            "durationSec": round(duration_sec, 2),
            "sampleRate": audio_info["sample_rate"],
            "channels": audio_info["channels"],
            "channelLabel": channel_label,
            "sampleRateKhz": sample_rate_khz,
            "videoBytes": video_bytes,
            "videoSizeLabel": format_bytes(video_bytes),
            "wavBytes": audio_info["size_bytes"],
            "wavPresent": audio_info["present"],
        },
        "tracks": active_tracks,
        "waveform": {
            "left": audio_info["peaks_l"],
            "right": audio_info["peaks_r"],
        },
        "defaultProps": DEFAULT_PROPS,
        "defaultSceneDsl": scene_text,
        "sceneDslSource": scene_dsl_source,
        "specs": specs_info,
        "crates": active_crates,
    }

    poster_attr = f' poster="{poster_data_uri}"' if poster_data_uri else ""
    video_src_attr = f' src="{video_data_uri}"' if video_data_uri else ""
    crate_prefix = f"{crate_count} Crates · " if crate_count > 0 else ""
    proof_badge_text = (
        f"{crate_prefix}{total_decls} AnTT Verified · {total_holes} Holes"
        if total_holes == 0 and total_axioms == 0
        else f"{crate_prefix}{total_decls} AnTT Decls · {total_holes} Holes"
    )
    meta_summary = (
        f"{width}×{height} · {fps} fps · {duration_frames} frames · "
        f"{duration_sec:.2f}s · {channel_label} {sample_rate_khz}"
    )

    replacements = {
        "__VIDEO_SIZE_LABEL__": html.escape(format_bytes(video_bytes)),
        "__META_SUMMARY__": html.escape(meta_summary),
        "__PROOF_BADGE_TEXT__": html.escape(proof_badge_text),
        "__POSTER_ATTR__": poster_attr,
        "__VIDEO_SRC_ATTR__": video_src_attr,
        "__DURATION_FRAMES__": str(duration_frames),
        "__DURATION_CLOCK__": format_clock_py(duration_sec),
        "__TOTAL_DECLS__": str(total_decls),
        "__FPS__": str(fps),
        "__DATA_JSON__": safe_json_for_script(studio_data),
        "__V5_STYLES__": v5_frontend.V5_STYLES,
        "__V6_STYLES__": v6_frontend.V6_STYLES,
        "__V5_TOPBAR_HTML__": v5_frontend.V5_TOPBAR_HTML,
        "__V5_VIEWPORT_HTML__": v5_frontend.V5_VIEWPORT_HTML,
        "__V5_PROPS_HTML__": v5_frontend.V5_PROPS_HTML,
        "__V5_TIMELINE_TOOLBAR_HTML__": v5_frontend.V5_TIMELINE_TOOLBAR_HTML,
        "__V5_MODALS_HTML__": v5_frontend.V5_MODALS_HTML,
        "__V5_JS__": v5_frontend.V5_JS,
        "__V6_JS__": v6_frontend.V6_JS,
    }

    out = HTML_TEMPLATE
    for token, value in replacements.items():
        out = out.replace(token, value)
    return out


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a self-contained offline Remotion Studio v5 HTML bundle for remotion-rattle."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT_HTML,
        help=f"Output HTML file path (default: {DEFAULT_OUT_HTML})",
    )
    parser.add_argument(
        "--render-dir",
        type=Path,
        default=DEFAULT_RENDER_DIR,
        help=f"Directory containing rendered artifacts (default: {DEFAULT_RENDER_DIR})",
    )
    parser.add_argument(
        "--specs-dir",
        type=Path,
        default=DEFAULT_SPECS_DIR,
        help=f"Directory containing AnTT proof modules (default: {DEFAULT_SPECS_DIR})",
    )
    parser.add_argument(
        "--crates-dir",
        type=Path,
        default=DEFAULT_CRATES_DIR,
        help=f"Directory containing Rattle crates (default: {DEFAULT_CRATES_DIR})",
    )
    parser.add_argument(
        "--scene",
        type=Path,
        default=None,
        help="Path to .rscene composition to pre-populate in Scene DSL tab (defaults to rattle_mega_showcase.rscene or product_launch.rscene)",
    )
    parser.add_argument("--mp4", type=Path, default=None, help="Override path to rendered MP4")
    parser.add_argument("--wav", type=Path, default=None, help="Override path to soundtrack.wav")
    parser.add_argument("--poster", type=Path, default=None, help="Override path to contact_sheet.png")
    parser.add_argument("--width", type=int, default=None, help="Composition width (default: 640 or scene CONFIG)")
    parser.add_argument("--height", type=int, default=None, help="Composition height (default: 360 or scene CONFIG)")
    parser.add_argument("--fps", type=int, default=None, help="Frames per second (default: 30 or scene CONFIG)")
    parser.add_argument("--duration", type=int, default=None, help="Total duration in frames (default: 150 or scene CONFIG)")
    return parser.parse_args(argv)


def _resolve_mp4_path(render_dir: Path, explicit_mp4: Path | None) -> Path:
    if explicit_mp4 is not None:
        return explicit_mp4
    for candidate in ("remotion-rattle.mp4", "scene.mp4", "output.mp4"):
        p = render_dir / candidate
        if p.is_file():
            return p
    return render_dir / "remotion-rattle.mp4"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    mp4_path = _resolve_mp4_path(args.render_dir, args.mp4)
    wav_path = args.wav if args.wav is not None else args.render_dir / "soundtrack.wav"
    poster_path = args.poster if args.poster is not None else args.render_dir / "contact_sheet.png"

    if not mp4_path.is_file():
        print(f"error: rendered MP4 not found: {mp4_path}", file=sys.stderr)
        print("hint: run ./scripts/render-video.sh or ./scripts/render-scene.sh first", file=sys.stderr)
        return 1

    if args.scene is not None:
        if not args.scene.is_file():
            print(f"error: --scene file not found: {args.scene}", file=sys.stderr)
            return 1
        scene_path = args.scene
    elif DEFAULT_MEGA_SCENE.is_file():
        scene_path = DEFAULT_MEGA_SCENE
    else:
        scene_path = DEFAULT_EXAMPLE_SCENE

    scene_dsl_text, scene_dsl_source = load_default_scene_dsl(scene_path)

    # Derive width/height/fps/duration from explicit CLI flags, or from --scene CONFIG
    # when embedding a scene render (scene.mp4 / output.mp4), else flagship defaults.
    width = args.width if args.width is not None else 640
    height = args.height if args.height is not None else 360
    fps = args.fps if args.fps is not None else 30
    duration = args.duration if args.duration is not None else 150

    if args.scene is not None and mp4_path.name != "remotion-rattle.mp4":
        cfg = parse_rscene_config(scene_dsl_text)
        if cfg is not None:
            if args.width is None:
                width = cfg[0]
            if args.height is None:
                height = cfg[1]
            if args.fps is None:
                fps = cfg[2]
            if args.duration is None:
                duration = cfg[3]

    video_data_uri, video_bytes = encode_file_data_uri(mp4_path, "video/mp4")

    poster_data_uri = ""
    poster_bytes = 0
    if poster_path.is_file():
        poster_data_uri, poster_bytes = encode_file_data_uri(poster_path, "image/png")

    audio_info = extract_wav_waveform(wav_path, num_bars=duration)
    specs_info = parse_all_specs(args.specs_dir)
    crates_info = scan_workspace_crates(args.crates_dir)
    tracks = build_timeline_tracks(DEFAULT_SCENES_RT)

    html_doc = render_studio_html(
        video_data_uri=video_data_uri,
        video_bytes=video_bytes,
        poster_data_uri=poster_data_uri,
        width=width,
        height=height,
        fps=fps,
        duration_frames=duration,
        audio_info=audio_info,
        specs_info=specs_info,
        crates_info=crates_info,
        tracks=tracks,
        default_scene_dsl=scene_dsl_text,
        scene_dsl_source=scene_dsl_source,
    )

    out_path: Path = args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_doc, encoding="utf-8")

    out_bytes = out_path.stat().st_size
    mod_summary = ", ".join(f"{m['name']}={m['count']}" for m in specs_info["modules"])
    crate_names = ", ".join(c["name"] for c in crates_info)
    caption_count = next((len(t["clips"]) for t in tracks if t["id"] == "c1"), 0)
    print(f"==> Generated Remotion Studio v5: {out_path} ({format_bytes(out_bytes)})")
    print(f"    Embedded MP4 : {mp4_path} ({format_bytes(video_bytes)})")
    if poster_bytes > 0:
        print(f"    Poster PNG   : {poster_path} ({format_bytes(poster_bytes)})")
    print(
        f"    Audio Track  : {'WAV parsed (' + format_bytes(audio_info['size_bytes']) + ')' if audio_info['present'] else 'Synthetic preview'} "
        f"({audio_info['sample_rate']} Hz, {audio_info['channels']}ch)"
    )
    print(f"    Timeline     : {len(tracks)} tracks (V1, V2, FX, C1 <Captions> [{caption_count} cues], A1)")
    print(f"    Scene DSL    : preloaded from {scene_dsl_source} ({len(scene_dsl_text.splitlines())} lines)")
    print(f"    Crates ({len(crates_info)})   : {crate_names}")
    print(
        f"    AnTT Specs   : {specs_info['total_declarations']} declarations "
        f"({specs_info['total_theorems']} theorems, {specs_info['total_holes']} holes) [{mod_summary}]"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
