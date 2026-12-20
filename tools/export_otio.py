#!/usr/bin/env python3
"""Export any remotion-rattle .rscene file to OpenTimelineIO (.otio) JSON,
and reconstruct all directive/control lines (params, quoted strings, order) from an exported .otio document (comments and blank lines are not emitted).

Reads v3, v4 and v5 .rscene directives (all 33 DSL keywords: CONFIG, RSCENE,
RENDER plus BG, GLOW, RECT, CIRCLE, STAR, RING, BAR, BLUR, IMG, IMG_MASK,
TEXT, VTEXT, VIDEO, MESH3D, NOISE, LEAK, LUT, SPRITE, FADE, GRAIN, MESH_BG,
ORB, HEX_RADAR, WAVEFORM, RAIN, SPARKLE, CAPTION, AUDIO, AUDIO_FILE, SCORE)
and builds a spec-compliant OpenTimelineIO Timeline.1 JSON document containing
Video, Transitions, Captions, and Audio Track.1 lanes with Clip.1, Gap.1,
Transition.1, TimeRange.1, RationalTime.1, ExternalReference.1 and
GeneratorReference.1 objects at the exact composition fps.

Every non-control directive is recorded in Clip.1 / Transition.1 metadata
under ``metadata.remotion_rattle`` with its exact original ``directive``,
``params`` (full original int list), ``quoted`` string (when present), and
original ``line`` / ``lineno`` so ``otio_to_rscene`` can reconstruct the
original directive lines byte-for-byte in their original order.

Pure Python 3 stdlib.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any


MESH_NAMES = {0: "Cube", 1: "Octahedron", 2: "Pyramid", 3: "Diamond", 4: "GridFloor"}
LUT_NAMES = {0: "None", 1: "CinematicTealOrange", 2: "LinearDark", 3: "CyberNeon", 4: "WarmFilm", 5: "NoirMono"}
WAVE_NAMES = {0: "Sine", 1: "Triangle", 2: "Saw", 3: "Noise"}

# 3 control directives
CONTROL_CMDS = {"RSCENE", "RENDER", "CONFIG"}

# 30 content directives (20 v3/v4 + 10 v4.5/v5)
VISUAL_NON_TRANSITION_CMDS = {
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
    "SPRITE",
    "GRAIN",
    "MESH_BG",
    "ORB",
    "HEX_RADAR",
    "WAVEFORM",
    "RAIN",
    "SPARKLE",
}
TRANSITION_CMDS = {"FADE"}
MEDIA_PATH_CMDS = {"IMG", "IMG_MASK", "VIDEO", "SPRITE"}
TEXT_CMDS = {"TEXT", "VTEXT"}
CAPTION_CMDS = {"CAPTION"}
AUDIO_CMDS = {"AUDIO", "AUDIO_FILE", "SCORE"}

VIDEO_CMDS = VISUAL_NON_TRANSITION_CMDS | TRANSITION_CMDS
ALL_CONTENT_CMDS = VIDEO_CMDS | CAPTION_CMDS | AUDIO_CMDS

# Minimum integer-argument counts accepted by dsl.rt for each content directive
# (matches the exact arg layouts in crates/remotion_cli/src/dsl.rt).
MIN_NUMS: dict[str, int] = {
    "BG": 8,
    "GLOW": 9,
    "RECT": 14,
    "CIRCLE": 13,
    "STAR": 12,
    "RING": 10,
    "BAR": 10,
    "BLUR": 7,
    "IMG": 10,
    "TEXT": 10,
    "VTEXT": 10,
    "IMG_MASK": 11,
    "VIDEO": 12,
    "MESH3D": 14,
    "NOISE": 11,
    "LEAK": 10,
    "LUT": 4,
    "SPRITE": 13,
    "FADE": 8,
    "GRAIN": 3,
    "MESH_BG": 7,
    "ORB": 15,
    "HEX_RADAR": 5,
    "WAVEFORM": 7,
    "RAIN": 5,
    "SPARKLE": 4,
    "CAPTION": 2,
    "AUDIO": 7,
    "AUDIO_FILE": 5,
    "SCORE": 4,
}

_INT_RE = re.compile(r"[+-]?\d+")


def rational_time(value: float | int, rate: float | int) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "RationalTime.1",
        "rate": float(rate),
        "value": float(value),
    }


def time_range(start_value: float | int, duration_value: float | int, rate: float | int) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "TimeRange.1",
        "start_time": rational_time(start_value, rate),
        "duration": rational_time(duration_value, rate),
    }


def make_gap(duration_frames: int, fps: int) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "Gap.1",
        "name": "",
        "metadata": {},
        "source_range": time_range(0, duration_frames, fps),
        "effects": [],
        "markers": [],
        "enabled": True,
    }


def _split_line(line: str) -> tuple[str, str | None]:
    """Split a directive line into (head before first quote/comment, quoted string)."""
    quoted: str | None = None
    in_q = False
    q_start = -1
    q_end = -1
    comment_pos = len(line)
    for idx, ch in enumerate(line):
        if ch == '"':
            if not in_q:
                in_q = True
                q_start = idx
            else:
                in_q = False
                q_end = idx
                break
        elif ch == "#" and not in_q:
            comment_pos = idx
            break

    if q_start != -1 and q_end > q_start:
        return (line[:q_start], line[q_start + 1 : q_end])
    return (line[:comment_pos], None)


def _tokenize_rscene_line(line: str) -> tuple[str, list[int], str | None]:
    """Parse `<CMD> <int ...> ["quoted text"]` from a single .rscene line."""
    head, quoted = _split_line(line)
    tokens = head.strip().split()
    if not tokens:
        return ("", [], None)
    cmd = tokens[0].upper()
    nums: list[int] = []
    for tok in tokens[1:]:
        if _INT_RE.fullmatch(tok):
            nums.append(int(tok))
    return (cmd, nums, quoted)


def _tokenize_line_words(line: str) -> tuple[str, list[str], str | None]:
    """Like _tokenize_rscene_line but also returns raw non-numeric tokens (e.g. RENDER mode)."""
    head, quoted = _split_line(line)
    tokens = head.strip().split()
    if not tokens:
        return ("", [], None)
    return (tokens[0].upper(), tokens[1:], quoted)


def parse_rscene_text(text: str, source_name: str = "scene.rscene") -> dict[str, Any]:
    """Parse an .rscene script into structured config, video, transition, caption and audio events."""
    width = 640
    height = 360
    fps = 30
    duration = 120

    video_events: list[dict[str, Any]] = []
    transition_events: list[dict[str, Any]] = []
    caption_events: list[dict[str, Any]] = []
    audio_events: list[dict[str, Any]] = []
    control_lines: list[dict[str, Any]] = []
    unknown_lines: list[dict[str, Any]] = []

    raw_lines = text.splitlines()

    # Pre-pass: find the last valid CONFIG (matches sequential dsl.rt parsing; no upper clamps).
    config_params: list[int] | None = None
    for raw_line in raw_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        cmd, nums, _quoted = _tokenize_rscene_line(stripped)
        if cmd == "CONFIG" and len(nums) >= 4:
            config_params = [nums[0], nums[1], nums[2], nums[3]]
    if config_params is not None:
        width = max(1, config_params[0])
        height = max(1, config_params[1])
        fps = max(1, config_params[2])
        duration = max(1, config_params[3])

    for lineno, raw_line in enumerate(raw_lines, start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        cmd, tokens, quoted = _tokenize_line_words(stripped)
        if not cmd:
            continue
        nums = [int(tok) for tok in tokens if _INT_RE.fullmatch(tok)]

        if cmd in CONTROL_CMDS:
            if cmd == "RSCENE":
                entry: dict[str, Any] = {
                    "directive": "RSCENE",
                    "line": lineno,
                    "lineno": lineno,
                    "params": nums[:1] if nums else [],
                }
                if quoted is not None:
                    entry["quoted"] = quoted
                control_lines.append(entry)
            elif cmd == "CONFIG":
                if len(nums) >= 4:
                    control_lines.append(
                        {
                            "directive": "CONFIG",
                            "line": lineno,
                            "lineno": lineno,
                            "params": nums[:4],
                        }
                    )
                else:
                    unknown_lines.append({"line": lineno, "raw": stripped})
            else:  # RENDER <raw|ppm|audio> [start end]
                mode = tokens[0] if tokens else ""
                entry = {
                    "directive": "RENDER",
                    "line": lineno,
                    "lineno": lineno,
                    "mode": mode,
                    "params": nums,
                }
                if quoted is not None:
                    entry["quoted"] = quoted
                control_lines.append(entry)
            continue

        if cmd not in ALL_CONTENT_CMDS:
            # Tolerate unknown directives: preserve raw line for lossless round-trip.
            unknown_lines.append({"line": lineno, "raw": stripped})
            continue

        if len(nums) < MIN_NUMS.get(cmd, 0):
            unknown_lines.append({"line": lineno, "raw": stripped})
            continue

        meta: dict[str, Any] = {
            "directive": cmd,
            "line": lineno,
            "lineno": lineno,
            "params": nums,
            "params_scope": "full",
        }
        if quoted is not None:
            meta["quoted"] = quoted

        if cmd in TRANSITION_CMDS:
            start = max(0, nums[0])
            dur = max(1, nums[1])
            extra = dict(meta)
            extra["color"] = nums[2:5]
            extra["alpha0"] = nums[5]
            extra["alpha1"] = nums[6]
            extra["ease"] = nums[7]
            transition_events.append(
                {
                    "cmd": cmd,
                    "name": "FADE",
                    "start": start,
                    "duration": dur,
                    "media_path": None,
                    "metadata": extra,
                }
            )
            continue

        if cmd == "CAPTION":
            start = max(0, nums[0])
            end = max(start + 1, nums[1])
            txt = quoted or ""
            extra = dict(meta)
            extra["text"] = txt
            caption_events.append(
                {
                    "cmd": "CAPTION",
                    "name": txt or f"Caption {start}-{end}",
                    "start": start,
                    "duration": end - start,
                    "media_path": None,
                    "metadata": extra,
                }
            )
            continue

        if cmd == "AUDIO":
            start = max(0, nums[0])
            dur = max(1, nums[1])
            wave_name = WAVE_NAMES.get(nums[5], "Noise")
            extra = dict(meta)
            extra["freq_start_hz"] = nums[2]
            extra["freq_end_hz"] = nums[3]
            extra["amp"] = nums[4]
            extra["waveform"] = wave_name
            extra["pan_pct"] = nums[6]
            audio_events.append(
                {
                    "cmd": "AUDIO",
                    "name": f"Synth {wave_name} ({nums[2]}->{nums[3]}Hz)",
                    "start": start,
                    "duration": dur,
                    "media_path": None,
                    "metadata": extra,
                }
            )
            continue

        if cmd == "AUDIO_FILE":
            start = max(0, nums[0])
            dur = max(1, nums[1])
            wav_path = quoted or ""
            extra = dict(meta)
            extra["path"] = wav_path
            extra["trim_frames"] = nums[2]
            extra["volume_pct"] = nums[3]
            extra["pan_pct"] = nums[4]
            audio_events.append(
                {
                    "cmd": "AUDIO_FILE",
                    "name": f"Audio: {Path(wav_path).name}" if wav_path else "AudioFile",
                    "start": start,
                    "duration": dur,
                    "media_path": wav_path,
                    "trim_frames": max(0, nums[2]),
                    "metadata": extra,
                }
            )
            continue

        if cmd == "SCORE":
            start = max(0, nums[0])
            raw_dur = nums[1]
            dur = raw_dur if raw_dur > 0 else max(1, duration - start)
            extra = dict(meta)
            extra["bpm"] = nums[2]
            extra["vol_pct"] = nums[3]
            extra["score_start"] = start
            extra["score_duration"] = raw_dur
            audio_events.append(
                {
                    "cmd": "SCORE",
                    "name": f"SCORE ({nums[2]} BPM)",
                    "start": start,
                    "duration": dur,
                    "media_path": None,
                    "metadata": extra,
                }
            )
            continue

        # Visual content directive (BG, GLOW, RECT, ..., SPRITE, GRAIN, ..., SPARKLE)
        start = max(0, nums[0])
        dur = max(1, nums[1])
        label = cmd
        media_path: str | None = None
        extra = dict(meta)

        if cmd in MEDIA_PATH_CMDS:
            media_path = quoted or ""
            extra["path"] = media_path
            if cmd == "IMG_MASK" and len(nums) >= 10:
                extra["mask"] = nums[9]
            label = f"{cmd}: {Path(media_path).name}" if media_path else cmd
        elif cmd in TEXT_CMDS:
            txt = quoted or ""
            extra["text"] = txt
            short = txt if len(txt) <= 28 else txt[:25] + "..."
            label = f'{cmd}: "{short}"'
        elif cmd == "MESH3D" and len(nums) >= 3:
            mesh_name = MESH_NAMES.get(nums[2], f"Kind({nums[2]})")
            extra["mesh_kind"] = mesh_name
            label = f"MESH3D: {mesh_name}"
        elif cmd == "LUT" and len(nums) >= 4:
            lut_name = LUT_NAMES.get(nums[2], f"Preset({nums[2]})")
            extra["lut_preset"] = lut_name
            extra["vignette_pct"] = nums[3]
            label = f"LUT: {lut_name}"
        elif cmd == "BG":
            label = "BG Gradient"
        elif cmd == "LEAK":
            label = "LightLeak"
        elif cmd == "NOISE":
            label = "Procedural Noise"
        elif cmd == "MESH_BG" and len(nums) >= 3:
            extra["mesh_preset"] = nums[2]

        video_events.append(
            {
                "cmd": cmd,
                "name": label,
                "start": start,
                "duration": dur,
                "media_path": media_path,
                "metadata": extra,
            }
        )

    control = {
        "lines": control_lines,
        "rscene": next((e for e in control_lines if e["directive"] == "RSCENE"), None),
        "configs": [e for e in control_lines if e["directive"] == "CONFIG"],
        "renders": [e for e in control_lines if e["directive"] == "RENDER"],
    }

    return {
        "source": source_name,
        "width": width,
        "height": height,
        "fps": fps,
        "duration": duration,
        "video": video_events,
        "transitions": transition_events,
        "captions": caption_events,
        "audio": audio_events,
        "control": control,
        "unknown_lines": unknown_lines,
    }


def _make_clip(ev: dict[str, Any], fps: int) -> dict[str, Any]:
    trim = int(ev.get("trim_frames", 0))
    dur = int(ev["duration"])
    media_path = ev.get("media_path")

    if media_path or (ev.get("cmd") in MEDIA_PATH_CMDS and media_path is not None):
        mp = media_path or ""
        target_url = mp if "://" in mp else f"file://{mp}"
        media_ref: dict[str, Any] = {
            "OTIO_SCHEMA": "ExternalReference.1",
            "name": Path(media_path).name,
            "metadata": {},
            "available_range": time_range(0, trim + dur, fps),
            "target_url": target_url,
        }
    else:
        media_ref = {
            "OTIO_SCHEMA": "GeneratorReference.1",
            "name": ev["name"],
            "metadata": {},
            "available_range": time_range(0, dur, fps),
            "generator_kind": f"remotion_rattle.{ev['cmd'].lower()}",
            "parameters": ev.get("metadata", {}),
        }

    return {
        "OTIO_SCHEMA": "Clip.1",
        "name": ev["name"],
        "metadata": {
            "remotion_rattle": {
                **ev.get("metadata", {}),
                "start_frame": int(ev["start"]),
                "end_frame": int(ev["start"]) + dur,
                "duration_frames": dur,
            }
        },
        "source_range": time_range(trim, dur, fps),
        "media_references": {"DEFAULT_MEDIA": media_ref},
        "active_media_reference_key": "DEFAULT_MEDIA",
        "effects": [],
        "markers": [],
        "enabled": True,
    }


def _make_transition(ev: dict[str, Any], fps: int) -> dict[str, Any]:
    dur = int(ev["duration"])
    return {
        "OTIO_SCHEMA": "Transition.1",
        "name": ev["name"],
        "metadata": {
            "remotion_rattle": {
                **ev.get("metadata", {}),
                "start_frame": int(ev["start"]),
                "end_frame": int(ev["start"]) + dur,
                "duration_frames": dur,
                "transition_type": "SMPTE_Dissolve",
            }
        },
        "source_range": None,
        "effects": [],
        "markers": [],
        "enabled": True,
        "in_offset": rational_time(0, fps),
        "out_offset": rational_time(0, fps),
        "transition_type": "SMPTE_Dissolve",
    }


def _pack_events_into_tracks(
    events: list[dict[str, Any]],
    *,
    base_name: str,
    track_kind: str,
    track_role: str,
    fps: int,
    ensure_at_least_one: bool = False,
) -> list[dict[str, Any]]:
    """Pack potentially overlapping events into minimal sequential OTIO Track.1 lanes."""
    sorted_evs = sorted(events, key=lambda e: (e["start"], -e["duration"], e["name"]))
    lanes: list[tuple[int, list[dict[str, Any]]]] = []  # (cursor_end_frame, children)

    for ev in sorted_evs:
        start = int(ev["start"])
        dur = int(ev["duration"])
        placed = False
        for lane_idx, (cursor, children) in enumerate(lanes):
            if start >= cursor:
                if start > cursor:
                    children.append(make_gap(start - cursor, fps))
                children.append(_make_clip(ev, fps))
                lanes[lane_idx] = (start + dur, children)
                placed = True
                break
        if not placed:
            children = []
            if start > 0:
                children.append(make_gap(start, fps))
            children.append(_make_clip(ev, fps))
            lanes.append((start + dur, children))

    if not lanes and ensure_at_least_one:
        lanes.append((0, []))

    tracks: list[dict[str, Any]] = []
    for idx, (_, children) in enumerate(lanes, start=1):
        name = base_name if len(lanes) == 1 else f"{base_name} {idx}"
        tracks.append(
            {
                "OTIO_SCHEMA": "Track.1",
                "name": name,
                "kind": track_kind,
                "metadata": {"remotion_rattle": {"role": track_role, "lane": idx}},
                "source_range": None,
                "children": children,
                "effects": [],
                "markers": [],
                "enabled": True,
            }
        )
    return tracks


def _pack_transitions_into_tracks(events: list[dict[str, Any]], fps: int) -> list[dict[str, Any]]:
    """Place FADE Transition.1 objects on a dedicated Video track named 'Transitions'."""
    if not events:
        return []
    sorted_evs = sorted(
        events,
        key=lambda e: (int(e["start"]), int(e.get("metadata", {}).get("line", 0)), e["name"]),
    )
    children = [_make_transition(ev, fps) for ev in sorted_evs]
    return [
        {
            "OTIO_SCHEMA": "Track.1",
            "name": "Transitions",
            "kind": "Video",
            "metadata": {"remotion_rattle": {"role": "transitions", "lane": 1}},
            "source_range": None,
            "children": children,
            "effects": [],
            "markers": [],
            "enabled": True,
        }
    ]


def rscene_to_otio(text: str, *, timeline_name: str | None = None, source_name: str = "scene.rscene") -> dict[str, Any]:
    """Convert .rscene DSL text into an OpenTimelineIO Timeline.1 dictionary."""
    parsed = parse_rscene_text(text, source_name=source_name)
    fps = parsed["fps"]
    name = timeline_name or Path(source_name).stem

    tracks: list[dict[str, Any]] = []
    tracks.extend(
        _pack_events_into_tracks(
            parsed["video"],
            base_name="Video",
            track_kind="Video",
            track_role="video",
            fps=fps,
            ensure_at_least_one=True,
        )
    )
    tracks.extend(_pack_transitions_into_tracks(parsed.get("transitions", []), fps))
    tracks.extend(
        _pack_events_into_tracks(
            parsed["captions"],
            base_name="Captions",
            track_kind="Video",
            track_role="captions",
            fps=fps,
            ensure_at_least_one=True,
        )
    )
    tracks.extend(
        _pack_events_into_tracks(
            parsed["audio"],
            base_name="Audio",
            track_kind="Audio",
            track_role="audio",
            fps=fps,
            ensure_at_least_one=True,
        )
    )

    timeline_meta: dict[str, Any] = {
        "exporter": "remotion-rattle/tools/export_otio.py",
        "exporter_version": 5,
        "source": source_name,
        "width": parsed["width"],
        "height": parsed["height"],
        "fps": fps,
        "duration_frames": parsed["duration"],
        "video_clips": len(parsed["video"]),
        "caption_clips": len(parsed["captions"]),
        "audio_clips": len(parsed["audio"]),
        "transition_clips": len(parsed.get("transitions", [])),
        "control": parsed.get("control", {}),
    }
    if parsed.get("unknown_lines"):
        timeline_meta["unknown_lines"] = parsed["unknown_lines"]

    return {
        "OTIO_SCHEMA": "Timeline.1",
        "name": name,
        "global_start_time": rational_time(0, fps),
        "metadata": {"remotion_rattle": timeline_meta},
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "name": "tracks",
            "metadata": {},
            "source_range": time_range(0, parsed["duration"], fps),
            "children": tracks,
            "effects": [],
            "markers": [],
            "enabled": True,
        },
    }


def _format_directive(directive: str, params: list[Any], quoted: Any) -> str:
    parts: list[str] = [directive]
    for p in params:
        if isinstance(p, bool):
            parts.append(str(int(p)))
        elif isinstance(p, (int, float)) and int(p) == p:
            parts.append(str(int(p)))
        else:
            parts.append(str(p))
    line = " ".join(parts)
    if quoted is not None:
        line = f'{line} "{quoted}"'
    return line


def otio_to_rscene(otio_doc: dict[str, Any], *, include_control: bool = True) -> str:
    """Reconstruct .rscene DSL text from an OpenTimelineIO Timeline.1 dictionary.

    Walks every Track.1 / Stack.1 / Clip.1 / Transition.1 under ``tracks`` and
    rebuilds each original directive line from ``metadata.remotion_rattle``
    (exact full ``params`` list, ``quoted`` string, and original ``line``
    number), sorted by original line number so the original directive ordering
    and byte content round-trip losslessly.
    """
    if not isinstance(otio_doc, dict):
        raise ValueError("OTIO document must be a JSON object")

    meta: dict[str, Any] = {}
    md = otio_doc.get("metadata")
    if isinstance(md, dict) and isinstance(md.get("remotion_rattle"), dict):
        meta = md["remotion_rattle"]

    records: list[tuple[int, int, str]] = []
    seq = 0

    def add_record(line_no: Any, text: str) -> None:
        nonlocal seq
        seq += 1
        if isinstance(line_no, bool) or not isinstance(line_no, (int, float)):
            key = 10**9 + seq
        else:
            key = int(line_no)
        records.append((key, seq, text))

    def reconstruct(rr: dict[str, Any]) -> str:
        directive = str(rr.get("directive", "")).upper()
        params = rr.get("params")
        if isinstance(params, list) and rr.get("params_scope") == "full":
            full_params: list[Any] = [int(p) for p in params]
        elif isinstance(params, list):
            # Legacy export stored params = nums[2:] (without from/dur for most directives)
            if directive == "CAPTION":
                full_params = [int(rr.get("start_frame", 0)), int(rr.get("end_frame", 1))]
            elif "start_frame" in rr and directive not in ("AUDIO", "AUDIO_FILE", "SCORE"):
                full_params = [int(rr.get("start_frame", 0)), int(rr.get("duration_frames", 1))]
                full_params.extend(int(p) for p in params)
            else:
                full_params = [int(p) for p in params]
        else:
            # Legacy format with no params list at all
            if directive == "CAPTION":
                full_params = [int(rr.get("start_frame", 0)), int(rr.get("end_frame", 1))]
            elif "start_frame" in rr:
                full_params = [int(rr.get("start_frame", 0)), int(rr.get("duration_frames", 1))]
                if directive == "AUDIO":
                    full_params += [
                        int(rr.get("freq_start_hz", 220)),
                        int(rr.get("freq_end_hz", 220)),
                        int(rr.get("amp", 2800)),
                        0,
                        int(rr.get("pan_pct", 50)),
                    ]
                elif directive == "AUDIO_FILE":
                    full_params += [
                        int(rr.get("trim_frames", 0)),
                        int(rr.get("volume_pct", 100)),
                        int(rr.get("pan_pct", 50)),
                    ]
            else:
                full_params = []

        quoted: Any = None
        if "quoted" in rr:
            quoted = rr["quoted"]
        elif directive in ("TEXT", "VTEXT", "CAPTION"):
            if "text" in rr:
                quoted = rr["text"]
        elif directive in ("IMG", "IMG_MASK", "VIDEO", "SPRITE", "AUDIO_FILE"):
            if "path" in rr:
                quoted = rr["path"]
        return _format_directive(directive, full_params, quoted)

    def visit(obj: Any) -> None:
        if isinstance(obj, dict):
            md2 = obj.get("metadata")
            rr = md2.get("remotion_rattle") if isinstance(md2, dict) else None
            if isinstance(rr, dict) and rr.get("directive"):
                line_no = rr.get("line", rr.get("lineno"))
                add_record(line_no, reconstruct(rr))
            children = obj.get("children")
            if isinstance(children, list):
                for ch in children:
                    visit(ch)
        elif isinstance(obj, list):
            for item in obj:
                visit(item)

    tracks_root = otio_doc.get("tracks")
    visit(tracks_root if tracks_root is not None else otio_doc)

    def emit_control_entry(entry: dict[str, Any]) -> None:
        directive = str(entry.get("directive", "")).upper()
        params = entry.get("params") if isinstance(entry.get("params"), list) else []
        line_no = entry.get("line", entry.get("lineno"))
        if directive == "RENDER":
            mode = entry.get("mode", "")
            line = "RENDER" + (f" {mode}" if mode else "")
            if params:
                line += " " + " ".join(str(int(p)) if isinstance(p, (int, float)) and not isinstance(p, bool) else str(p) for p in params)
            add_record(line_no, line)
        elif directive in ("RSCENE", "CONFIG"):
            add_record(line_no, _format_directive(directive, params, entry.get("quoted")))

    if include_control:
        control = meta.get("control")
        if isinstance(control, dict) and isinstance(control.get("lines"), list):
            for entry in control["lines"]:
                if isinstance(entry, dict):
                    emit_control_entry(entry)
        else:
            # Synthesize control lines from recorded fields / flat metadata.
            ctrl_entries: list[dict[str, Any]] = []
            if isinstance(control, dict):
                if isinstance(control.get("rscene"), dict):
                    ctrl_entries.append(control["rscene"])
                if isinstance(control.get("configs"), list):
                    ctrl_entries.extend(e for e in control["configs"] if isinstance(e, dict))
                elif isinstance(control.get("config"), dict):
                    ctrl_entries.append(control["config"])
                if isinstance(control.get("renders"), list):
                    ctrl_entries.extend(e for e in control["renders"] if isinstance(e, dict))
                elif isinstance(control.get("render"), dict):
                    ctrl_entries.append(control["render"])
            if ctrl_entries:
                for entry in ctrl_entries:
                    emit_control_entry(entry)
            else:
                if meta.get("rscene") or meta.get("rscene_version") is not None:
                    rv = meta.get("rscene_version")
                    rv_params = [int(rv)] if isinstance(rv, (int, float)) and not isinstance(rv, bool) else []
                    add_record(0, _format_directive("RSCENE", rv_params, None))
                if "width" in meta and "height" in meta:
                    cfg_params = [
                        int(meta.get("width", 640)),
                        int(meta.get("height", 360)),
                        int(meta.get("fps", 30)),
                        int(meta.get("duration_frames", 120)),
                    ]
                    add_record(1, _format_directive("CONFIG", cfg_params, None))
                render_meta = meta.get("render")
                if isinstance(render_meta, dict):
                    mode = render_meta.get("mode", "")
                    rparams = render_meta.get("params") if isinstance(render_meta.get("params"), list) else []
                    line = "RENDER" + (f" {mode}" if mode else "")
                    if rparams:
                        line += " " + " ".join(str(int(p)) for p in rparams)
                    add_record(2, line)

    unknown = meta.get("unknown_lines")
    if isinstance(unknown, list):
        for item in unknown:
            if isinstance(item, dict) and isinstance(item.get("raw"), str):
                add_record(item.get("line"), item["raw"])

    records.sort(key=lambda t: (t[0], t[1]))
    lines_out = [t[2] for t in records]
    if not lines_out:
        return ""
    return "\n".join(lines_out) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export a remotion-rattle .rscene file to OpenTimelineIO (.otio) JSON, "
        "or reconstruct .rscene from .otio with --from-otio."
    )
    parser.add_argument("positional_input", nargs="?", type=Path, help="Input .rscene file (or .otio with --from-otio)")
    parser.add_argument("--input", "-i", type=Path, default=None, help="Input file (.rscene, or .otio with --from-otio)")
    parser.add_argument("--out", "-o", type=Path, default=None, help="Output path (default: <input>.otio or <input>.rscene; '-' for stdout)")
    parser.add_argument("--name", type=str, default=None, help="Override OTIO timeline name")
    parser.add_argument("--from-otio", action="store_true", help="Reconstruct .rscene DSL text from an .otio JSON input")
    parser.add_argument("--rscene-out", type=Path, default=None, help="Also write reconstructed .rscene to this path during export")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    input_path = args.input or args.positional_input
    if input_path is None:
        print("error: specify an input .rscene file", file=sys.stderr)
        return 2
    if not input_path.is_file():
        print(f"error: scene file not found: {input_path}", file=sys.stderr)
        return 1

    if args.from_otio:
        try:
            otio_doc = json.loads(input_path.read_text(encoding="utf-8"))
            reconstructed = otio_to_rscene(otio_doc)
        except Exception as exc:
            print(f"error: failed to reconstruct .rscene from '{input_path}': {exc}", file=sys.stderr)
            return 1
        if args.out is not None and str(args.out) == "-":
            sys.stdout.write(reconstructed)
            return 0
        out_path = args.out if args.out is not None else input_path.with_suffix(".rscene")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(reconstructed, encoding="utf-8")
        n_directives = len([ln for ln in reconstructed.splitlines() if ln.strip()])
        print(f"==> Reconstructed .rscene from OTIO: {out_path} ({n_directives} directives)")
        return 0

    rscene_text = input_path.read_text(encoding="utf-8")
    otio_doc = rscene_to_otio(rscene_text, timeline_name=args.name, source_name=input_path.name)
    encoded = json.dumps(otio_doc, indent=2, ensure_ascii=False) + "\n"

    if args.rscene_out is not None:
        args.rscene_out.parent.mkdir(parents=True, exist_ok=True)
        args.rscene_out.write_text(otio_to_rscene(otio_doc), encoding="utf-8")

    if args.out is not None and str(args.out) == "-":
        sys.stdout.write(encoded)
        return 0

    out_path = args.out if args.out is not None else input_path.with_suffix(".otio")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(encoded, encoding="utf-8")

    meta = otio_doc["metadata"]["remotion_rattle"]
    track_count = len(otio_doc["tracks"]["children"])
    print(
        f"==> Exported OpenTimelineIO Timeline.1: {out_path} "
        f"({track_count} tracks, {meta['video_clips']} video, {meta['transition_clips']} transitions, "
        f"{meta['caption_clips']} captions, {meta['audio_clips']} audio @ {meta['fps']}fps)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
