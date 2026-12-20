#!/usr/bin/env python3
"""P0 tool verification for remotion-rattle:
  * tools/export_otio.py: unbounded CONFIG dims, all 33 v5 directives, OTIO schema
    placement (ExternalReference.1 / GeneratorReference.1 / Transition.1 / Audio
    tracks), lossless otio_to_rscene round-trip and CLI round-trip.
  * tools/tsx2rscene.py: unbounded <Composition> dims, native-resolution lossless
    RGBA .qoi image conversion (no 256 downscale, alpha preserved), VIDEO /
    OffthreadVideo emission and v5 tags.

Run on the devbox:
    python3 tests/p0/tools/test_tools_p0.py
"""

from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import export_otio  # noqa: E402
import tsx2rscene  # noqa: E402


# ---------------------------------------------------------------------------
# Independent helpers (do not rely on tool internals for validation)
# ---------------------------------------------------------------------------

ALL_33 = [
    "RSCENE", "RENDER", "CONFIG",
    "BG", "GLOW", "RECT", "CIRCLE", "STAR", "RING", "BAR", "BLUR",
    "IMG", "TEXT", "VTEXT", "IMG_MASK", "VIDEO", "MESH3D", "NOISE", "LEAK",
    "LUT", "CAPTION", "AUDIO", "AUDIO_FILE",
    "SPRITE", "FADE", "GRAIN", "MESH_BG", "ORB", "HEX_RADAR", "WAVEFORM",
    "RAIN", "SPARKLE", "SCORE",
]
CONTROL_33 = ["RSCENE", "RENDER", "CONFIG"]
CONTENT_30 = [d for d in ALL_33 if d not in CONTROL_33]

# Minimum integer args required by crates/remotion_cli/src/dsl.rt + quote requirement
DSL_SPECS: dict[str, tuple[int, bool]] = {
    "RSCENE": (0, False),
    "CONFIG": (4, False),
    "BG": (8, False),
    "GLOW": (9, False),
    "RECT": (14, False),
    "CIRCLE": (13, False),
    "STAR": (12, False),
    "RING": (10, False),
    "BAR": (10, False),
    "BLUR": (7, False),
    "IMG": (10, True),
    "TEXT": (10, True),
    "VTEXT": (10, True),
    "IMG_MASK": (11, True),
    "VIDEO": (12, True),
    "MESH3D": (14, False),
    "NOISE": (11, False),
    "LEAK": (10, False),
    "LUT": (4, False),
    "SPRITE": (13, True),
    "FADE": (8, False),
    "GRAIN": (3, False),
    "MESH_BG": (7, False),
    "ORB": (15, False),
    "HEX_RADAR": (5, False),
    "WAVEFORM": (7, False),
    "RAIN": (5, False),
    "SPARKLE": (4, False),
    "CAPTION": (2, True),
    "AUDIO": (7, False),
    "AUDIO_FILE": (5, True),
    "SCORE": (4, False),
}

ALL33_SCENE = """# All 33 v5 directives scene (unbounded 3840x2160 @ 120fps, 900 frames)
RSCENE 5
RENDER ppm 0 900
CONFIG 3840 2160 120 900
BG 0 900 10 12 30 4 6 18
GLOW 0 900 1920 1080 320 124 58 237 120
RECT 0 900 100 100 200 200 320 180 24 10 20 40 210 3
CIRCLE 0 900 400 400 500 450 60 80 30 60 90 220 2
STAR 0 900 600 300 80 40 5 3 250 204 21 220
RING 0 900 700 500 90 30 52 211 153 200
BAR 0 900 100 800 600 20 56 189 248 1
BLUR 0 900 1000 100 400 300 5
IMG 0 900 1200 100 1400 300 200 150 255 3 "assets/a.ppm"
IMG_MASK 0 900 1500 100 1700 300 200 150 240 1 3 "assets/m.ppm"
TEXT 0 900 1920 200 240 4 248 250 252 3 "HELLO WORLD"
VTEXT 0 900 1920 300 340 28 248 250 252 2 "VECTOR TEXT"
VIDEO 0 900 100 100 1280 720 255 0 0 100 900 1 "frames/vid"
MESH3D 0 900 2 1920 1080 120 5 5 124 58 237 56 189 248
NOISE 0 900 17 5 22 14 68 56 189 248 95
LEAK 0 900 11 255 156 76 56 189 248 115
LUT 0 900 2 22
SPRITE 0 900 200 200 400 300 100 120 10 255 180 0 3 45 "sprites/a.qoi"
FADE 0 30 0 0 0 255 0 1
GRAIN 0 900 14
MESH_BG 0 900 0 40 20 80 90
ORB 0 900 300 300 500 400 80 120 10 0 3 220 180 20 2
HEX_RADAR 0 900 960 540 240
WAVEFORM 0 900 960 800 600 160 1
RAIN 0 900 80 12 180
SPARKLE 0 900 0 220
CAPTION 12 120 "FIRST CAPTION LINE"
AUDIO 0 120 220 440 2800 0 50
AUDIO_FILE 0 120 0 100 50 "sound.wav"
SCORE 0 900 124 100
"""


def directive_lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def split_line_lite(line: str) -> tuple[str, list[int], str | None]:
    """Independent tiny tokenizer for a directive line: (CMD, ints, quoted)."""
    quoted: str | None = None
    m = re.search(r'"([^"]*)"', line)
    head = line
    if m:
        quoted = m.group(1)
        head = line[: m.start()]
    head = head.split("#", 1)[0]
    toks = head.strip().split()
    cmd = toks[0].upper() if toks else ""
    ints = [int(t) for t in toks[1:] if re.fullmatch(r"[+-]?\d+", t)]
    return cmd, ints, quoted


def assert_dsl_valid_lines(text: str, context: str) -> None:
    for ln in directive_lines(text):
        cmd, ints, quoted = split_line_lite(ln)
        assert cmd in DSL_SPECS, f"{context}: unknown emitted directive {cmd!r} in line: {ln}"
        min_args, needs_quote = DSL_SPECS[cmd]
        assert len(ints) >= min_args, (
            f"{context}: {cmd} emitted {len(ints)} ints, dsl.rt requires >= {min_args}: {ln}"
        )
        if needs_quote:
            assert quoted is not None, f"{context}: {cmd} requires quoted string: {ln}"
        else:
            assert quoted is None, f"{context}: {cmd} unexpected quoted string: {ln}"


def walk_otio_objects(obj):
    """Recursively yield every dict with an OTIO_SCHEMA key."""
    if isinstance(obj, dict):
        if "OTIO_SCHEMA" in obj:
            yield obj
        for v in obj.values():
            yield from walk_otio_objects(v)
    elif isinstance(obj, list):
        for it in obj:
            yield from walk_otio_objects(it)


def otio_directives(doc: dict) -> list[str]:
    out: list[str] = []
    for obj in walk_otio_objects(doc):
        md = obj.get("metadata")
        if isinstance(md, dict):
            rr = md.get("remotion_rattle")
            if isinstance(rr, dict) and isinstance(rr.get("directive"), str):
                out.append(rr["directive"])
    return out


def run_tool(script_name: str, args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / script_name)] + args,
        capture_output=True,
        text=True,
        cwd=str(cwd) if cwd else None,
    )


# ---------------------------------------------------------------------------
# Independent pure-Python QOI decoder (reference for lossless RGBA checks)
# ---------------------------------------------------------------------------

def decode_qoi_reference(data: bytes) -> tuple[int, int, int, int, bytes]:
    if len(data) < 22 or data[:4] != b"qoif":
        raise ValueError("bad QOI magic/header")
    w, h, channels, colorspace = struct.unpack(">IIBB", data[4:14])
    if w <= 0 or h <= 0 or channels not in (3, 4):
        raise ValueError("bad QOI header values")
    if data[-8:] != b"\x00\x00\x00\x00\x00\x00\x00\x01":
        raise ValueError("bad QOI end marker")
    end = len(data) - 8
    p = 14
    index = [(0, 0, 0, 0)] * 64
    px = (0, 0, 0, 255)
    out = bytearray()
    total = w * h
    run = 0
    while len(out) < total * 4:
        if run > 0:
            run -= 1
        else:
            if p >= end:
                raise ValueError("truncated QOI stream")
            b1 = data[p]
            p += 1
            if b1 == 0xFE:
                px = (data[p], data[p + 1], data[p + 2], px[3])
                p += 3
            elif b1 == 0xFF:
                px = (data[p], data[p + 1], data[p + 2], data[p + 3])
                p += 4
            elif (b1 & 0xC0) == 0x00:
                px = index[b1 & 0x3F]
            elif (b1 & 0xC0) == 0x40:
                px = (
                    (px[0] + ((b1 >> 4) & 3) - 2) & 255,
                    (px[1] + ((b1 >> 2) & 3) - 2) & 255,
                    (px[2] + (b1 & 3) - 2) & 255,
                    px[3],
                )
            elif (b1 & 0xC0) == 0x80:
                b2 = data[p]
                p += 1
                vg = (b1 & 0x3F) - 32
                px = (
                    (px[0] + vg + ((b2 >> 4) & 0xF) - 8) & 255,
                    (px[1] + vg) & 255,
                    (px[2] + vg + (b2 & 0xF) - 8) & 255,
                    px[3],
                )
            else:
                run = b1 & 0x3F
            index[(px[0] * 3 + px[1] * 5 + px[2] * 7 + px[3] * 11) & 63] = px
        out.extend(px)
    if p != end:
        raise ValueError(f"QOI trailing bytes: pos={p} end={end}")
    if channels == 3:
        # Expand to RGBA for comparison
        rgba = bytearray()
        for i in range(0, len(out), 3):
            rgba.extend((out[i], out[i + 1], out[i + 2], 255))
        return w, h, channels, colorspace, bytes(rgba)
    return w, h, channels, colorspace, bytes(out)


# ---------------------------------------------------------------------------
# Tests: export_otio.py
# ---------------------------------------------------------------------------

def test_all_33_parse_and_otio() -> None:
    parsed = export_otio.parse_rscene_text(ALL33_SCENE, source_name="all33.rscene")
    assert (parsed["width"], parsed["height"], parsed["fps"], parsed["duration"]) == (3840, 2160, 120, 900)
    assert len(parsed["video"]) == 25, f"expected 25 non-FADE visual clips, got {len(parsed['video'])}"
    assert len(parsed["transitions"]) == 1
    assert len(parsed["captions"]) == 1
    assert len(parsed["audio"]) == 3
    assert parsed["unknown_lines"] == []

    # Every content event preserves directive, full params (nums), quoted, lineno/line
    by_cmd: dict[str, dict] = {}
    for ev in parsed["video"] + parsed["transitions"] + parsed["captions"] + parsed["audio"]:
        md = ev["metadata"]
        assert "directive" in md and "params" in md and "line" in md and "lineno" in md
        assert md["line"] == md["lineno"]
        by_cmd[md["directive"]] = md
    assert set(by_cmd) == set(CONTENT_30), f"missing metadata directives: {set(CONTENT_30) - set(by_cmd)}"
    for dm in by_cmd.values():
        cmd, ints, quoted = split_line_lite(
            next(ln for ln in directive_lines(ALL33_SCENE) if ln.upper().split()[0] == dm["directive"])
        )
        assert dm["params"] == ints, f"{cmd}: params {dm['params']} != original nums {ints}"
        if quoted is not None:
            assert dm.get("quoted") == quoted, f"{cmd}: quoted mismatch"
    # Check specific preserved fields
    assert by_cmd["VIDEO"]["params"] == [0, 900, 100, 100, 1280, 720, 255, 0, 0, 100, 900, 1]
    assert by_cmd["VIDEO"]["quoted"] == "frames/vid"
    assert by_cmd["SPRITE"]["params"] == [0, 900, 200, 200, 400, 300, 100, 120, 10, 255, 180, 0, 3, 45]
    assert by_cmd["SPRITE"]["quoted"] == "sprites/a.qoi"
    assert by_cmd["FADE"]["params"] == [0, 30, 0, 0, 0, 255, 0, 1]
    assert by_cmd["CAPTION"]["params"] == [12, 120]
    assert by_cmd["CAPTION"]["quoted"] == "FIRST CAPTION LINE"
    assert by_cmd["SCORE"]["params"] == [0, 900, 124, 100]

    doc = export_otio.rscene_to_otio(ALL33_SCENE, source_name="all33.rscene")
    assert doc["OTIO_SCHEMA"] == "Timeline.1"
    assert doc["tracks"]["OTIO_SCHEMA"] == "Stack.1"
    meta = doc["metadata"]["remotion_rattle"]
    assert (meta["width"], meta["height"], meta["fps"], meta["duration_frames"]) == (3840, 2160, 120, 900)
    assert meta["video_clips"] == 25
    assert meta["transition_clips"] == 1
    assert meta["caption_clips"] == 1
    assert meta["audio_clips"] == 3
    assert meta["control"]["rscene"]["params"] == [5]
    assert meta["control"]["renders"][0]["mode"] == "ppm"
    assert meta["control"]["renders"][0]["params"] == [0, 900]
    assert doc["global_start_time"]["OTIO_SCHEMA"] == "RationalTime.1"
    assert doc["global_start_time"]["rate"] == 120.0
    sr = doc["tracks"]["source_range"]
    assert sr["OTIO_SCHEMA"] == "TimeRange.1"
    assert sr["duration"]["value"] == 900.0 and sr["duration"]["rate"] == 120.0

    objs = list(walk_otio_objects(doc))
    schemas = [o["OTIO_SCHEMA"] for o in objs]
    clips = [o for o in objs if o["OTIO_SCHEMA"] == "Clip.1"]
    assert len(clips) == 29, f"expected 29 Clip.1 (25 video + 1 caption + 3 audio), got {len(clips)}"
    ext = [o for o in objs if o["OTIO_SCHEMA"] == "ExternalReference.1"]
    gen = [o for o in objs if o["OTIO_SCHEMA"] == "GeneratorReference.1"]
    assert len(ext) == 5, f"expected 5 ExternalReference.1 (IMG/IMG_MASK/VIDEO/SPRITE/AUDIO_FILE), got {len(ext)}"
    assert len(gen) == 24, f"expected 24 GeneratorReference.1, got {len(gen)}"

    # All 30 content directives captured in OTIO metadata
    found_directives = set(otio_directives(doc))
    assert found_directives == set(CONTENT_30), f"missing in OTIO: {set(CONTENT_30) - found_directives}"

    # Media clips: ExternalReference.1 under DEFAULT_MEDIA with target_url matching path
    expected_media = {
        "IMG": "assets/a.ppm",
        "IMG_MASK": "assets/m.ppm",
        "VIDEO": "frames/vid",
        "SPRITE": "sprites/a.qoi",
        "AUDIO_FILE": "sound.wav",
    }
    seen_media: dict[str, str] = {}
    for clip in clips:
        rr = clip["metadata"]["remotion_rattle"]
        d = rr["directive"]
        assert clip["active_media_reference_key"] == "DEFAULT_MEDIA"
        assert list(clip["media_references"].keys()) == ["DEFAULT_MEDIA"]
        mref = clip["media_references"]["DEFAULT_MEDIA"]
        if d in expected_media:
            assert mref["OTIO_SCHEMA"] == "ExternalReference.1", f"{d} must use ExternalReference.1"
            assert mref["OTIO_SCHEMA"] == "ExternalReference.1"
            assert mref["target_url"] == f"file://{expected_media[d]}"
            assert mref["available_range"]["OTIO_SCHEMA"] == "TimeRange.1"
            assert mref["name"] == Path(expected_media[d]).name
            assert "metadata" in mref
            seen_media[d] = mref["target_url"]
            assert clip["source_range"]["OTIO_SCHEMA"] == "TimeRange.1"
        elif d not in ("CAPTION", "AUDIO", "SCORE"):
            assert mref["OTIO_SCHEMA"] == "GeneratorReference.1", f"{d} should use GeneratorReference.1"
            assert mref["generator_kind"] == f"remotion_rattle.{d.lower()}"
            assert mref["available_range"]["OTIO_SCHEMA"] == "TimeRange.1"
    assert seen_media == {k: f"file://{v}" for k, v in expected_media.items()}

    # FADE -> Transition.1 inside dedicated Video "Transitions" track
    transitions = [o for o in objs if o["OTIO_SCHEMA"] == "Transition.1"]
    assert len(transitions) == 1
    tr = transitions[0]
    tr_md = tr["metadata"]["remotion_rattle"]
    assert tr_md["directive"] == "FADE"
    assert tr_md["params"] == [0, 30, 0, 0, 0, 255, 0, 1]
    assert tr_md["start_frame"] == 0 and tr_md["duration_frames"] == 30 and tr_md["end_frame"] == 30
    assert tr["transition_type"] == "SMPTE_Dissolve"
    assert tr["in_offset"]["OTIO_SCHEMA"] == "RationalTime.1" and tr["in_offset"]["value"] == 0.0
    assert tr["out_offset"]["OTIO_SCHEMA"] == "RationalTime.1" and tr["out_offset"]["value"] == 0.0
    assert tr["in_offset"]["rate"] == 120.0
    assert "OTIO_SCHEMA" in tr and "metadata" in tr

    track_children = doc["tracks"]["children"]
    tr_tracks = [
        t for t in track_children
        if isinstance(t, dict) and (t.get("metadata", {}).get("remotion_rattle", {}) or {}).get("role") == "transitions"
    ]
    assert len(tr_tracks) == 1
    tr_track = tr_tracks[0]
    assert tr_track["OTIO_SCHEMA"] == "Track.1"
    assert tr_track["name"] == "Transitions"
    assert tr_track["kind"] == "Video"
    assert tr_track["children"] == [tr]
    assert all(c["OTIO_SCHEMA"] == "Transition.1" for c in tr_track["children"])

    # Captions track holds CAPTION clip with original start/end params + text
    cap_tracks = [t for t in track_children if t.get("metadata", {}).get("remotion_rattle", {}).get("role") == "captions"]
    assert len(cap_tracks) == 1
    cap_clips = [c for c in cap_tracks[0]["children"] if c["OTIO_SCHEMA"] == "Clip.1"]
    assert len(cap_clips) == 1
    cap_rr = cap_clips[0]["metadata"]["remotion_rattle"]
    assert cap_rr["directive"] == "CAPTION"
    assert cap_rr["params"] == [12, 120]
    assert cap_rr["quoted"] == "FIRST CAPTION LINE" and cap_rr["text"] == "FIRST CAPTION LINE"
    assert cap_rr["start_frame"] == 12 and cap_rr["duration_frames"] == 108
    assert cap_tracks[0]["kind"] == "Video"

    # Audio tracks hold AUDIO, AUDIO_FILE and SCORE
    audio_tracks = [t for t in track_children if t.get("kind") == "Audio"]
    assert len(audio_tracks) >= 1
    audio_dirs = set()
    for t in audio_tracks:
        assert t["OTIO_SCHEMA"] == "Track.1"
        for ch in t["children"]:
            if ch["OTIO_SCHEMA"] == "Clip.1":
                audio_dirs.add(ch["metadata"]["remotion_rattle"]["directive"])
    assert {"AUDIO", "AUDIO_FILE", "SCORE"} <= audio_dirs, f"audio track directives: {audio_dirs}"
    score_clips = [
        c for t in audio_tracks for c in t["children"]
        if c["OTIO_SCHEMA"] == "Clip.1" and c["metadata"]["remotion_rattle"]["directive"] == "SCORE"
    ]
    assert len(score_clips) == 1
    assert score_clips[0]["source_range"]["duration"]["value"] == 900.0
    assert score_clips[0]["metadata"]["remotion_rattle"]["params"] == [0, 900, 124, 100]

    # Every OTIO object has valid schema and Clip.1 / Transition.1 fields
    for clip in clips:
        assert "metadata" in clip and "name" in clip and "source_range" in clip
        assert "media_references" in clip and "enabled" in clip
        assert "line" in clip["metadata"]["remotion_rattle"]
        assert clip["metadata"]["remotion_rattle"]["params_scope"] == "full"


def test_roundtrip_all_33() -> None:
    doc = export_otio.rscene_to_otio(ALL33_SCENE, source_name="all33.rscene")
    back = export_otio.otio_to_rscene(doc)
    original_lines = directive_lines(ALL33_SCENE)
    back_lines = directive_lines(back)
    assert back_lines == original_lines, (
        "lossless round-trip mismatch:\n"
        f"only original: {[l for l in original_lines if l not in back_lines]}\n"
        f"only back: {[l for l in back_lines if l not in original_lines]}"
    )

    # Every one of the 30 content directives appears with identical params + quoted
    orig_map = {}
    for ln in original_lines:
        cmd, ints, quoted = split_line_lite(ln)
        orig_map[cmd] = (ints, quoted)
    back_map = {}
    for ln in back_lines:
        cmd, ints, quoted = split_line_lite(ln)
        back_map[cmd] = (ints, quoted)
    assert set(CONTENT_30) <= set(back_map)
    for cmd in CONTENT_30:
        assert back_map[cmd] == orig_map[cmd], f"{cmd} mismatch: {back_map[cmd]} != {orig_map[cmd]}"
    assert "CONFIG 3840 2160 120 900" in back_lines

    # Parser reads reconstructed text back identically
    reparsed = export_otio.parse_rscene_text(back)
    assert (reparsed["width"], reparsed["height"], reparsed["fps"], reparsed["duration"]) == (3840, 2160, 120, 900)
    assert len(reparsed["video"]) == 25 and len(reparsed["transitions"]) == 1
    assert len(reparsed["captions"]) == 1 and len(reparsed["audio"]) == 3

    # include_control=False drops RSCENE/RENDER/CONFIG but keeps all 30 content lines
    back_no_ctrl = export_otio.otio_to_rscene(doc, include_control=False)
    lines_no_ctrl = directive_lines(back_no_ctrl)
    cmds_no_ctrl = {split_line_lite(ln)[0] for ln in lines_no_ctrl}
    assert not ({"RSCENE", "RENDER", "CONFIG"} & cmds_no_ctrl)
    orig_content = [ln for ln in original_lines if split_line_lite(ln)[0] in CONTENT_30]
    assert lines_no_ctrl == orig_content


def test_unbounded_config() -> None:
    for cfg, expected in [
        ("CONFIG 1080 1920 120 5000", (1080, 1920, 120, 5000)),
        ("CONFIG 3840 2160 120 900", (3840, 2160, 120, 900)),
        ("CONFIG 7680 4320 240 10000", (7680, 4320, 240, 10000)),
        ("CONFIG 16 16 1 1", (16, 16, 1, 1)),
    ]:
        p = export_otio.parse_rscene_text(cfg + "\nBG 0 10 1 2 3 4 5 6\n")
        assert (p["width"], p["height"], p["fps"], p["duration"]) == expected, f"{cfg}: {p['width']}x{p['height']}"
        doc = export_otio.rscene_to_otio(cfg + "\nBG 0 10 1 2 3 4 5 6\n", source_name="u.rscene")
        meta = doc["metadata"]["remotion_rattle"]
        assert (meta["width"], meta["height"], meta["fps"], meta["duration_frames"]) == expected
        back = export_otio.otio_to_rscene(doc)
        w, h, fps, dur = expected
        assert f"CONFIG {w} {h} {fps} {dur}" in directive_lines(back)
    # max(1, ...) floor only
    p0 = export_otio.parse_rscene_text("CONFIG 0 -5 0 0\n")
    assert (p0["width"], p0["height"], p0["fps"], p0["duration"]) == (1, 1, 1, 1)


def test_examples_export_and_roundtrip() -> None:
    cases = [
        ("product_launch.rscene", (640, 360, 30, 120)),
        ("rattle_mega_showcase.rscene", (640, 360, 30, 150)),
    ]
    tmpdir = Path(tempfile.mkdtemp(prefix="rr_p0_examples_"))
    try:
        for fname, dims in cases:
            path = REPO_ROOT / "examples" / fname
            assert path.is_file(), f"missing example {path}"
            text = path.read_text(encoding="utf-8")
            assert_dsl_valid_lines(text, fname)
            doc = export_otio.rscene_to_otio(text, source_name=fname)
            meta = doc["metadata"]["remotion_rattle"]
            assert (meta["width"], meta["height"], meta["fps"], meta["duration_frames"]) == dims, (
                f"{fname}: got {(meta['width'], meta['height'], meta['fps'], meta['duration_frames'])}, expected {dims}"
            )
            back = export_otio.otio_to_rscene(doc)
            assert directive_lines(back) == directive_lines(text), f"{fname}: round-trip mismatch"
            # CLI export run
            out_otio = tmpdir / (fname + ".otio")
            proc = run_tool("export_otio.py", [str(path), "--out", str(out_otio)])
            assert proc.returncode == 0, f"CLI export {fname} failed: {proc.stderr}"
            exported = json.loads(out_otio.read_text(encoding="utf-8"))
            emeta = exported["metadata"]["remotion_rattle"]
            assert (emeta["width"], emeta["height"], emeta["fps"], emeta["duration_frames"]) == dims
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_cli_roundtrip() -> None:
    tmpdir = Path(tempfile.mkdtemp(prefix="rr_p0_cli_"))
    try:
        scene_path = tmpdir / "all33.rscene"
        scene_path.write_text(ALL33_SCENE, encoding="utf-8")
        otio_path = tmpdir / "all33.otio"
        back_path = tmpdir / "back.rscene"

        proc = run_tool("export_otio.py", [str(scene_path), "--out", str(otio_path)])
        assert proc.returncode == 0, f"export CLI failed: {proc.stderr}\n{proc.stdout}"
        assert otio_path.is_file()
        doc = json.loads(otio_path.read_text(encoding="utf-8"))
        assert doc["OTIO_SCHEMA"] == "Timeline.1"
        meta = doc["metadata"]["remotion_rattle"]
        assert (meta["width"], meta["height"], meta["fps"], meta["duration_frames"]) == (3840, 2160, 120, 900)
        assert meta["transition_clips"] == 1

        proc = run_tool("export_otio.py", ["--from-otio", str(otio_path), "--out", str(back_path)])
        assert proc.returncode == 0, f"--from-otio CLI failed: {proc.stderr}\n{proc.stdout}"
        assert back_path.is_file()
        back = back_path.read_text(encoding="utf-8")
        assert directive_lines(back) == directive_lines(ALL33_SCENE)

        # Default --from-otio output path (<input>.rscene)
        proc = run_tool("export_otio.py", [str(otio_path), "--from-otio"])
        assert proc.returncode == 0, proc.stderr
        default_back = otio_path.with_suffix(".rscene")
        assert default_back.is_file()
        assert directive_lines(default_back.read_text(encoding="utf-8")) == directive_lines(ALL33_SCENE)

        # stdout '-' for both export and reconstruction
        proc = run_tool("export_otio.py", ["--input", str(scene_path), "--out", "-"])
        assert proc.returncode == 0
        doc_stdout = json.loads(proc.stdout)
        assert doc_stdout["OTIO_SCHEMA"] == "Timeline.1"
        assert doc_stdout["metadata"]["remotion_rattle"]["width"] == 3840

        proc = run_tool("export_otio.py", [str(otio_path), "--from-otio", "--out", "-"])
        assert proc.returncode == 0
        assert directive_lines(proc.stdout) == directive_lines(ALL33_SCENE)

        # --rscene-out also writes reconstructed scene during normal export
        rt_path = tmpdir / "rt.rscene"
        proc = run_tool(
            "export_otio.py",
            ["--input", str(scene_path), "--out", str(tmpdir / "x.otio"), "--rscene-out", str(rt_path)],
        )
        assert proc.returncode == 0, proc.stderr
        assert directive_lines(rt_path.read_text(encoding="utf-8")) == directive_lines(ALL33_SCENE)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_unknown_and_legacy_roundtrip() -> None:
    scene = (
        "RSCENE\n"
        "CONFIG 640 360 30 120\n"
        'FOO 1 2 bar "x"\n'
        "BG 0 30 1 2 3 4 5 6\n"
        "UNKNOWN_WORD\n"
    )
    parsed = export_otio.parse_rscene_text(scene)
    assert parsed["unknown_lines"] == [
        {"line": 3, "raw": 'FOO 1 2 bar "x"'},
        {"line": 5, "raw": "UNKNOWN_WORD"},
    ]
    assert len(parsed["video"]) == 1
    doc = export_otio.rscene_to_otio(scene, source_name="unknown.rscene")
    back = export_otio.otio_to_rscene(doc)
    assert directive_lines(back) == directive_lines(scene)

    # Legacy-style OTIO doc: old params (nums[2:]) + flat timeline metadata, no control block
    legacy = {
        "OTIO_SCHEMA": "Timeline.1",
        "name": "legacy",
        "metadata": {"remotion_rattle": {"width": 640, "height": 360, "fps": 30, "duration_frames": 120}},
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "children": [
                {
                    "OTIO_SCHEMA": "Track.1",
                    "name": "Video",
                    "kind": "Video",
                    "children": [
                        {
                            "OTIO_SCHEMA": "Clip.1",
                            "metadata": {"remotion_rattle": {
                                "directive": "BG", "line": 3,
                                "params": [10, 12, 30, 4, 6, 18],
                                "start_frame": 0, "duration_frames": 30,
                            }},
                        },
                        {
                            "OTIO_SCHEMA": "Clip.1",
                            "metadata": {"remotion_rattle": {
                                "directive": "TEXT", "line": 4,
                                "params": [320, 202, 180, 4, 248, 250, 252, 3],
                                "quoted": "HI",
                                "start_frame": 3, "duration_frames": 27,
                            }},
                        },
                    ],
                }
            ],
        },
    }
    legacy_back = export_otio.otio_to_rscene(legacy)
    assert directive_lines(legacy_back) == [
        "CONFIG 640 360 30 120",
        "BG 0 30 10 12 30 4 6 18",
        'TEXT 3 27 320 202 180 4 248 250 252 3 "HI"',
    ], directive_lines(legacy_back)


def test_qoi_encoder_unit() -> None:
    # Runs, boundaries at 62, initial (0,0,0,255), varied alpha, single pixel
    import random

    rng = random.Random(1234)
    cases = []
    cases.append((1, 1, bytes([255, 1, 254, 77])))
    cases.append((8, 8, bytes([0, 0, 0, 255]) * 64))
    rgba = bytearray()
    for i in range(128):
        rgba.extend((9, 8, 7, 255))
    rgba.extend((1, 2, 3, 4))
    for i in range(62):
        rgba.extend((1, 2, 3, 4))
    rgba.extend((200, 100, 50, 25))
    cases.append((32, 6, bytes(rgba)))  # 128 + 1 + 62 + 1 = 192 px
    rnd = bytearray()
    for _ in range(64 * 4):
        rnd.extend((rng.randrange(256), rng.randrange(256), rng.randrange(256), rng.randrange(256)))
    cases.append((16, 16, bytes(rnd)))

    for w, h, src in cases:
        enc = tsx2rscene.encode_qoi_rgba(w, h, src)
        assert enc[:4] == b"qoif"
        dw, dh, channels, colorspace, dec = decode_qoi_reference(enc)
        assert (dw, dh, channels, colorspace) == (w, h, 4, 0)
        assert dec == src, f"QOI unit mismatch for {w}x{h}"


# ---------------------------------------------------------------------------
# Tests: tsx2rscene.py
# ---------------------------------------------------------------------------

def _make_rgba_png(path: Path, w: int = 320, h: int = 180) -> bytes:
    from PIL import Image

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = img.load()
    for y in range(h):
        for x in range(w):
            if 20 <= x < w - 20 and 30 <= y < h - 30:
                px[x, y] = (
                    (x * 7) % 256,
                    (y * 5) % 256,
                    ((x + y) * 3) % 256,
                    128 + ((x + y) % 128),
                )
            elif x < 20:
                px[x, y] = (10, 20, 30, 0)
            else:
                px[x, y] = ((x * 3) % 256, 0, (y * 4) % 256, (x + y) % 64)
    px[w - 1, h - 1] = (255, 1, 254, 77)
    px[0, 0] = (1, 2, 3, 200)
    img.save(path, format="PNG")
    return img.tobytes()


LANDSCAPE_TSX = """import React from 'react';
import {
  Composition, AbsoluteFill, Img, Rect, Text, Video, OffthreadVideo,
  Sprite, Fade, Grain, MeshBg, Orb, HexRadar, Waveform, Rain, Sparkle, Score,
} from 'remotion';

export const Comp = () => (
  <Composition id="Landscape" width={1920} height={1080} fps={60} durationInFrames={900}>
    <AbsoluteFill style={{ background: 'linear-gradient(#0e0a26, #040818)' }}>
      <Rect x={100} y={100} width={300} height={150} radius={12} color="#7c3aed" />
      <Img src="img.png" width={320} height={180} x={400} y={200} />
      <Text color="#ffffff" x={960} y={300}>Hello Unbounded</Text>
      <Video src="frames/video" width={640} height={360} x={0} y={0} />
      <OffthreadVideo src="frames/clip2" width={320} height={180} x={10} y={10} loop />
      <Sprite src="img.png" x0={200} y0={200} x1={400} y1={300} s0={100} s1={120} spin={10} alpha0={255} alpha1={180} blend={0} ease={3} rot={45} />
      <Fade color="#000000" alphaFrom={255} alphaTo={0} />
      <Grain strength={18} />
      <MeshBg preset={0} color="#281450" intensity={90} />
      <Orb radius={120} />
      <HexRadar cx={960} cy={540} radius={240} />
      <Waveform width={600} height={160} />
      <Rain count={80} slant={12} alpha={180} />
      <Sparkle preset={0} alpha={220} />
      <Score bpm={128} volume={0.8} />
    </AbsoluteFill>
  </Composition>
);
"""


def test_tsx2rscene_unbounded_qoi_alpha_video_v5() -> None:
    tmpdir = Path(tempfile.mkdtemp(prefix="rr_p0_tsx_"))
    try:
        png_path = tmpdir / "img.png"
        source_rgba = _make_rgba_png(png_path, 320, 180)
        tsx_path = tmpdir / "landscape.tsx"
        tsx_path.write_text(LANDSCAPE_TSX, encoding="utf-8")
        out_path = tmpdir / "landscape.rscene"

        proc = run_tool("tsx2rscene.py", [str(tsx_path), "--out", str(out_path)])
        assert proc.returncode == 0, f"tsx2rscene failed: {proc.stderr}\n{proc.stdout}"
        assert out_path.is_file()
        text = out_path.read_text(encoding="utf-8")

        # Unbounded Composition dims (no 640x360/60fps/600 clamp)
        lines = directive_lines(text)
        assert "CONFIG 1920 1080 60 900" in lines, f"CONFIG line wrong: {[l for l in lines if l.startswith('CONFIG')]}"
        assert "RSCENE" in lines

        # Every emitted directive must satisfy dsl.rt arg count requirements
        assert_dsl_valid_lines(text, "tsx landscape")

        # Image asset: native 320x180 lossless RGBA QOI (not downscaled to 256, alpha kept)
        qoi_path = tmpdir / "assets" / "img.qoi"
        assert qoi_path.is_file(), f"expected converted qoi at {qoi_path}; assets={list((tmpdir / 'assets').glob('*')) if (tmpdir / 'assets').is_dir() else []}"
        qoi_bytes = qoi_path.read_bytes()
        assert qoi_bytes[:4] == b"qoif"
        w, h, channels, colorspace, decoded = decode_qoi_reference(qoi_bytes)
        assert (w, h, channels) == (320, 180, 4), f"QOI header dims/channels wrong: {(w, h, channels)}"
        assert colorspace == 0
        assert decoded == source_rgba, "decoded QOI pixels (including alpha) do not match source PNG RGBA"

        # IMG directive points at the .qoi asset with 10 ints + quoted path
        parsed = {}
        parsed_list = []
        for ln in lines:
            cmd, ints, quoted = split_line_lite(ln)
            parsed.setdefault(cmd, []).append((ints, quoted))
            parsed_list.append((cmd, ints, quoted))

        img_entries = [e for e in parsed.get("IMG", []) if e[1] and e[1].lower().endswith(".qoi")]
        assert img_entries, f"no IMG directive referencing .qoi: {parsed.get('IMG')}"
        assert len(img_entries[0][0]) == 10
        assert Path(img_entries[0][1]).resolve() == qoi_path.resolve()
        assert img_entries[0][0] == [0, 900, 400, 200, 400, 200, 320, 180, 255, 3]

        # <Video> and <OffthreadVideo> both emit VIDEO (12 ints + quoted prefix), not dropped
        video_entries = parsed.get("VIDEO", [])
        assert len(video_entries) == 2, f"expected 2 VIDEO lines (Video + OffthreadVideo), got {video_entries}"
        v1_ints, v1_q = video_entries[0]
        assert v1_ints == [0, 900, 0, 0, 640, 360, 255, 0, 0, 100, 900, 0], f"VIDEO 1 ints: {v1_ints}"
        assert v1_q is not None and v1_q.endswith("frames/video")
        v2_ints, v2_q = video_entries[1]
        assert v2_ints == [0, 900, 10, 10, 320, 180, 255, 0, 0, 100, 900, 1], f"VIDEO 2 ints: {v2_ints}"
        assert v2_q is not None and v2_q.endswith("frames/clip2")
        assert "VIDEO" in otio_directives(export_otio.rscene_to_otio(text, source_name="landscape.rscene"))

        # <Sprite> emits SPRITE (>=13 ints + quoted .qoi path)
        sprite_entries = parsed.get("SPRITE", [])
        assert len(sprite_entries) == 1, f"expected SPRITE line, got {sprite_entries}"
        s_ints, s_q = sprite_entries[0]
        assert s_ints == [0, 900, 200, 200, 400, 300, 100, 120, 10, 255, 180, 0, 3, 45], f"SPRITE ints: {s_ints}"
        assert s_q is not None and s_q.lower().endswith(".qoi")
        assert Path(s_q).resolve() == qoi_path.resolve()

        # v5 directives emitted with exact valid arg layouts
        assert parsed["FADE"][0] == ([0, 900, 0, 0, 0, 255, 0, 1], None), parsed.get("FADE")
        assert parsed["GRAIN"][0] == ([0, 900, 18], None), parsed.get("GRAIN")
        assert parsed["MESH_BG"][0] == ([0, 900, 0, 40, 20, 80, 90], None), parsed.get("MESH_BG")
        assert parsed["HEX_RADAR"][0] == ([0, 900, 960, 540, 240], None), parsed.get("HEX_RADAR")
        assert parsed["WAVEFORM"][0] == ([0, 900, 960, 540, 600, 160, 0], None), parsed.get("WAVEFORM")
        assert parsed["RAIN"][0] == ([0, 900, 80, 12, 180], None), parsed.get("RAIN")
        assert parsed["SPARKLE"][0] == ([0, 900, 0, 220], None), parsed.get("SPARKLE")
        assert parsed["SCORE"][0] == ([0, 900, 128, 80], None), parsed.get("SCORE")
        assert len(parsed["ORB"][0][0]) == 15, parsed.get("ORB")
        assert parsed["BG"] and parsed["RECT"] and parsed["VTEXT"]
        assert parsed["VTEXT"][0][1] == "Hello Unbounded"

        # Compiled scene is itself valid input to export_otio and round-trips losslessly
        otio_doc = export_otio.rscene_to_otio(text, source_name="landscape.rscene")
        meta = otio_doc["metadata"]["remotion_rattle"]
        assert (meta["width"], meta["height"], meta["fps"], meta["duration_frames"]) == (1920, 1080, 60, 900)
        back = export_otio.otio_to_rscene(otio_doc)
        assert directive_lines(back) == lines, "compiled rscene does not round-trip via export_otio"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_tsx2rscene_portrait_unbounded_and_warning() -> None:
    tmpdir = Path(tempfile.mkdtemp(prefix="rr_p0_portrait_"))
    try:
        tsx = """import { Composition, AbsoluteFill, Rect, OffthreadVideo, Video, MysteryWidget } from 'remotion';
export const P = () => (
  <Composition id="Portrait" width={1080} height={1920} fps={120} durationInFrames={5000}>
    <AbsoluteFill style={{ backgroundColor: '#000000' }}>
      <MysteryWidget foo={1} />
      <Rect x={10} y={20} width={100} height={50} />
      <Video src="frames/p" width={1080} height={1920} durationInFrames={5000} />
    </AbsoluteFill>
  </Composition>
);
"""
        tsx_path = tmpdir / "portrait.tsx"
        tsx_path.write_text(tsx, encoding="utf-8")
        out_path = tmpdir / "portrait.rscene"
        proc = run_tool("tsx2rscene.py", ["--input", str(tsx_path), "--out", str(out_path)])
        assert proc.returncode == 0, f"portrait compile failed: {proc.stderr}"
        text = out_path.read_text(encoding="utf-8")
        lines = directive_lines(text)
        assert "CONFIG 1080 1920 120 5000" in lines, lines
        assert_dsl_valid_lines(text, "tsx portrait")
        parsed = {}
        for ln in lines:
            cmd, ints, quoted = split_line_lite(ln)
            parsed.setdefault(cmd, []).append((ints, quoted))
        assert parsed["VIDEO"][0] == ([0, 5000, 0, 0, 1080, 1920, 255, 0, 0, 100, 5000, 0], "frames/p")
        # Unmapped component produces a stderr warning instead of silent drop
        assert "unmapped JSX component <MysteryWidget>" in proc.stderr, proc.stderr
        # Still compiles and is valid DSL
        p = export_otio.parse_rscene_text(text)
        assert (p["width"], p["height"], p["fps"], p["duration"]) == (1080, 1920, 120, 5000)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_tsx2rscene_json_compile() -> None:
    tmpdir = Path(tempfile.mkdtemp(prefix="rr_p0_json_"))
    try:
        _make_rgba_png(tmpdir / "img.png", 64, 48)
        spec = {
            "config": {"width": 2560, "height": 1440, "fps": 90, "durationInFrames": 1800},
            "layers": [
                {"type": "bg", "from": 0, "durationInFrames": 1800, "top": "#000000", "bottom": "#101020"},
                {"type": "img", "from": 0, "durationInFrames": 300, "src": "img.png", "width": 64, "height": 48},
                {"type": "video", "from": 0, "durationInFrames": 100, "src": "frames/j", "width": 640, "height": 360},
                {"type": "sprite", "from": 0, "durationInFrames": 100, "src": "img.png"},
                {"type": "score", "bpm": 110, "volume": 50},
            ],
        }
        json_path = tmpdir / "comp.json"
        json_path.write_text(json.dumps(spec), encoding="utf-8")
        out_path = tmpdir / "comp.rscene"
        proc = run_tool("tsx2rscene.py", [str(json_path), "--out", str(out_path)])
        assert proc.returncode == 0, f"json compile failed: {proc.stderr}"
        text = out_path.read_text(encoding="utf-8")
        lines = directive_lines(text)
        assert "CONFIG 2560 1440 90 1800" in lines, lines
        assert_dsl_valid_lines(text, "tsx json")
        cmds = {split_line_lite(ln)[0] for ln in lines}
        assert {"BG", "IMG", "VIDEO", "SPRITE", "SCORE"} <= cmds, cmds
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


TESTS = [
    ("all 33 directives: parse + OTIO schema placement", test_all_33_parse_and_otio),
    ("all 33 directives: lossless otio_to_rscene round-trip", test_roundtrip_all_33),
    ("CONFIG unbounded dims/fps/duration", test_unbounded_config),
    ("examples export + preserve CONFIG + round-trip", test_examples_export_and_roundtrip),
    ("export_otio CLI round-trip (--out, --from-otio, -, --rscene-out)", test_cli_roundtrip),
    ("unknown lines + legacy OTIO tolerance/round-trip", test_unknown_and_legacy_roundtrip),
    ("QOI RGBA encoder unit (runs + alpha)", test_qoi_encoder_unit),
    ("tsx2rscene unbounded + lossless RGBA QOI + VIDEO + v5 tags", test_tsx2rscene_unbounded_qoi_alpha_video_v5),
    ("tsx2rscene portrait 1080x1920@120/5000 + unmapped warning", test_tsx2rscene_portrait_unbounded_and_warning),
    ("tsx2rscene JSON compile (unbounded + video/sprite/score)", test_tsx2rscene_json_compile),
]


def main() -> int:
    passed = 0
    failed = 0
    for name, fn in TESTS:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
        else:
            passed += 1
            print(f"PASS  {name}")
    print(f"\n==> tests/p0/tools: {passed} passed, {failed} failed, {len(TESTS)} total")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
