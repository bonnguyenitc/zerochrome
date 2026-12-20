#!/usr/bin/env python3
"""Convert .srt, .vtt, or Whisper .json transcripts into .rscene CAPTION directives.

Supported input formats (auto-detected by extension or content):
  - SubRip (.srt):          HH:MM:SS,mmm --> HH:MM:SS,mmm
  - WebVTT (.vtt):          [HH:]MM:SS.mmm --> [HH:]MM:SS.mmm
  - Whisper JSON (.json):   {"segments": [{"start": ..., "end": ..., "text": ...}]}
                            {"chunks": [{"timestamp": [start, end], "text": ...}]}
                            {"transcription": [{"offsets": {"from": ms, "to": ms}, "text": ...}]}

Outputs clean, ready-to-append directives:
    CAPTION <start_frame> <end_frame> "<TEXT>"

Pure Python 3 stdlib.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any


TIMESTAMP_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
)
CUE_RANGE_RE = re.compile(
    r"^\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})"
)
TAG_RE = re.compile(r"<[^>]+>|\{\\[^}]+\}")


def parse_timestamp_sec(ts: str) -> float:
    m = TIMESTAMP_RE.search(ts.strip())
    if not m:
        raise ValueError(f"invalid timestamp: {ts!r}")
    hours = int(m.group(1)) if m.group(1) is not None else 0
    mins = int(m.group(2))
    secs = int(m.group(3))
    ms_str = m.group(4).ljust(3, "0")[:3]
    ms = int(ms_str)
    return hours * 3600.0 + mins * 60.0 + secs + ms / 1000.0


def clean_caption_text(raw: str, uppercase: bool = False) -> str:
    no_tags = TAG_RE.sub("", raw)
    no_quotes = no_tags.replace('"', "'").replace("\r", " ").replace("\n", " ")
    collapsed = re.sub(r"\s+", " ", no_quotes).strip()
    return collapsed.upper() if uppercase else collapsed


def parse_srt_or_vtt(content: str) -> list[tuple[float, float, str]]:
    """Parse SubRip (.srt) or WebVTT (.vtt) cues into (start_sec, end_sec, text)."""
    cues: list[tuple[float, float, str]] = []
    # Normalize BOM and CRLF
    normalized = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", normalized)

    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        head = lines[0].upper()
        if head.startswith("WEBVTT") or head.startswith("NOTE") or head.startswith("STYLE") or head.startswith("REGION"):
            continue

        range_idx = -1
        m_range = None
        for idx, ln in enumerate(lines):
            m = CUE_RANGE_RE.match(ln)
            if m:
                range_idx = idx
                m_range = m
                break
        if range_idx == -1 or m_range is None:
            continue

        start_s = parse_timestamp_sec(m_range.group(1))
        end_s = parse_timestamp_sec(m_range.group(2))
        text_lines = lines[range_idx + 1 :]
        text = " ".join(text_lines).strip()
        if text:
            cues.append((start_s, max(start_s, end_s), text))

    return cues


def parse_whisper_json(content: str) -> list[tuple[float, float, str]]:
    """Parse Whisper JSON transcripts (segments, chunks, or whisper.cpp transcription)."""
    data = json.loads(content)
    cues: list[tuple[float, float, str]] = []

    items: list[Any]
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        if isinstance(data.get("segments"), list):
            items = data["segments"]
        elif isinstance(data.get("chunks"), list):
            items = data["chunks"]
        elif isinstance(data.get("transcription"), list):
            items = data["transcription"]
        else:
            raise ValueError("Whisper JSON must contain 'segments', 'chunks', or 'transcription' list")
    else:
        raise ValueError("Whisper JSON root must be an object or list")

    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()
        if not text:
            continue

        if "start" in item and "end" in item:
            start_s = float(item["start"])
            end_s = float(item["end"]) if item["end"] is not None else start_s + 1.0
        elif "timestamp" in item and isinstance(item["timestamp"], (list, tuple)) and len(item["timestamp"]) >= 2:
            t0, t1 = item["timestamp"][0], item["timestamp"][1]
            start_s = float(t0) if t0 is not None else 0.0
            end_s = float(t1) if t1 is not None else start_s + 1.0
        elif "offsets" in item and isinstance(item["offsets"], dict):
            start_s = float(item["offsets"].get("from", 0)) / 1000.0
            end_s = float(item["offsets"].get("to", start_s * 1000.0 + 1000.0)) / 1000.0
        elif "timestamps" in item and isinstance(item["timestamps"], dict):
            start_s = parse_timestamp_sec(str(item["timestamps"].get("from", "00:00:00,000")))
            end_s = parse_timestamp_sec(str(item["timestamps"].get("to", "00:00:01,000")))
        else:
            continue

        cues.append((max(0.0, start_s), max(start_s, end_s), text))

    return cues


def convert_to_rscene_captions(
    content: str,
    *,
    fmt: str = "auto",
    fps: int = 30,
    offset_frames: int = 0,
    max_frame: int | None = None,
    uppercase: bool = False,
) -> list[str]:
    """Convert raw transcript text into `CAPTION <start> <end> "<text>"` lines."""
    detected = fmt.lower()
    if detected == "auto":
        stripped = content.lstrip("\ufeff").lstrip()
        if stripped.startswith("{") or stripped.startswith("["):
            detected = "json"
        else:
            detected = "srt"

    if detected in ("json", "whisper"):
        cues = parse_whisper_json(content)
    else:
        cues = parse_srt_or_vtt(content)

    directives: list[str] = []
    for start_s, end_s, raw_text in cues:
        text = clean_caption_text(raw_text, uppercase=uppercase)
        if not text:
            continue
        start_f = max(0, int(round(start_s * fps)) + offset_frames)
        end_f = max(start_f + 1, int(round(end_s * fps)) + offset_frames)
        if max_frame is not None:
            if start_f >= max_frame:
                continue
            end_f = min(end_f, max_frame)
            if end_f <= start_f:
                continue
        directives.append(f'CAPTION {start_f} {end_f} "{text}"')

    return directives


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert .srt, .vtt, or Whisper .json transcripts into .rscene CAPTION directives."
    )
    parser.add_argument("positional_input", nargs="?", type=Path, help="Input .srt, .vtt, or Whisper .json file")
    parser.add_argument("--input", "-i", type=Path, default=None, help="Input .srt, .vtt, or Whisper .json file")
    parser.add_argument("--fps", type=int, default=30, help="Target composition FPS (default: 30)")
    parser.add_argument("--offset", type=int, default=0, help="Frame offset added to all cues (default: 0)")
    parser.add_argument("--max-frame", type=int, default=None, help="Optional maximum frame clamp")
    parser.add_argument("--format", choices=("auto", "srt", "vtt", "json"), default="auto", help="Force input format")
    parser.add_argument("--uppercase", action="store_true", help="Convert caption text to uppercase")
    parser.add_argument("--out", "-o", type=Path, default=None, help="Write directives to file instead of stdout")
    parser.add_argument("--append", type=Path, default=None, help="Append directives directly to an existing .rscene file")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    input_path = args.input or args.positional_input
    if input_path is None:
        print("error: specify an input .srt, .vtt, or Whisper .json file", file=sys.stderr)
        return 2
    if not input_path.is_file():
        print(f"error: transcript file not found: {input_path}", file=sys.stderr)
        return 1
    if args.fps < 1 or args.fps > 120:
        print(f"error: --fps must be between 1 and 120 (got {args.fps})", file=sys.stderr)
        return 2

    fmt = args.format
    if fmt == "auto" and input_path.suffix.lower() in (".srt", ".vtt", ".json"):
        fmt = input_path.suffix.lower().lstrip(".")

    content = input_path.read_text(encoding="utf-8")
    try:
        lines = convert_to_rscene_captions(
            content,
            fmt=fmt,
            fps=args.fps,
            offset_frames=args.offset,
            max_frame=args.max_frame,
            uppercase=args.uppercase,
        )
    except Exception as exc:
        print(f"error: failed to parse '{input_path}': {exc}", file=sys.stderr)
        return 1

    output_text = ("\n".join(lines) + "\n") if lines else ""

    if args.append is not None:
        with args.append.open("a", encoding="utf-8") as f:
            f.write(f"\n# Imported captions from {input_path.name} @ {args.fps}fps\n")
            f.write(output_text)
        print(f"==> Appended {len(lines)} CAPTION directive(s) to {args.append}")
    elif args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output_text, encoding="utf-8")
        print(f"==> Wrote {len(lines)} CAPTION directive(s) to {args.out}")
    else:
        sys.stdout.write(output_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
