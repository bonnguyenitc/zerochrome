#!/usr/bin/env python3
"""Tests for the PyO3 native extension `remotion_rattle_py` (abi3-py39)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import remotion_rattle_py as m  # noqa: E402
from PIL import Image  # noqa: E402

PASSED = []

SCENE = """# pyo3 test scene
RSCENE
CONFIG 160 90 30 8
BG 0 8 10 20 40 30 50 70
RECT 0 8 12 12 12 12 136 66 8 220 70 40 255 1
CIRCLE 0 8 80 45 80 45 20 20 120 80 240 200 2
TEXT 0 8 80 60 60 2 255 255 255 1 "PYO3"
CAPTION 0 8 "NATIVE PYO3"
"""


def check(name, fn):
    try:
        fn()
    except Exception as exc:
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        raise
    PASSED.append(name)
    print(f"PASS {name}")


def test_version():
    v = m.version()
    assert isinstance(v, str) and "remotion-rattle-bridge" in v, v
    assert m.__abi__ == "abi3-py39"


def test_render_still_png_and_dims():
    png = m.render_still_png(SCENE)
    assert isinstance(png, (bytes, bytearray)), type(png)
    assert bytes(png[:8]) == b"\x89PNG\r\n\x1a\n"
    img = Image.open(io.BytesIO(png))
    assert img.size == (160, 90), img.size
    extrema = img.convert("RGB").getextrema()
    assert any(lo != hi for lo, hi in extrema), f"blank image: {extrema}"
    # frame arg + determinism
    png2 = m.render_still_png(SCENE, frame=2)
    assert png2[:8] == png[:8]
    assert Image.open(io.BytesIO(png2)).size == (160, 90)
    assert m.render_still_png(SCENE, 2) == png2
    # unknown frame raises cleanly
    raised = False
    try:
        m.render_still_png(SCENE, frame=999)
    except ValueError as exc:
        raised = "out of range" in str(exc)
    assert raised, "out-of-range frame should raise ValueError"


def test_render_still_raw():
    raw = m.render_still_raw(SCENE, frame=0)
    assert isinstance(raw, tuple) and len(raw) == 3, type(raw)
    w, h, data = raw
    assert (w, h) == (160, 90)
    assert isinstance(data, (bytes, bytearray)) and len(data) == 160 * 90 * 3
    assert any(b != 0 for b in data)


def test_get_compositions():
    comps = m.get_compositions(SCENE)
    assert isinstance(comps, list) and len(comps) == 1, comps
    c = comps[0]
    assert isinstance(c, dict)
    assert c["id"] == "main"
    assert (c["width"], c["height"], c["fps"], c["durationInFrames"]) == (160, 90, 30, 8), c


def test_invalid_scene_raises_python_exception():
    bad = "CONFIG 64 48 30 4\nBOGUS 1 2 3\n"
    caught = None
    try:
        m.render_still_png(bad)
    except Exception as exc:  # noqa: BLE001
        caught = exc
    assert caught is not None, "invalid scene must raise a Python exception"
    assert isinstance(caught, ValueError), type(caught)
    msg = str(caught)
    assert msg.strip() and ("ERR_" in msg or "error" in msg.lower()), msg
    # bridge remains healthy after error
    png = m.render_still_png("CONFIG 32 24 30 2\nBG 0 2 10 20 30 40 50 60\n")
    assert Image.open(io.BytesIO(png)).size == (32, 24)


def test_render_media():
    with tempfile.TemporaryDirectory(prefix="rr_pyo3_") as td:
        out = Path(td) / "out.mp4"
        res = m.render_media(SCENE, str(out), codec="h264", frame_range=(1, 5), muted=True)
        assert res == str(out)
        assert out.exists() and out.stat().st_size > 300
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                "-show_entries", "stream=width,height,nb_read_frames", "-of", "json", str(out),
            ],
            capture_output=True, text=True, timeout=30,
        )
        assert probe.returncode == 0, probe.stderr
        st = json.loads(probe.stdout)["streams"][0]
        assert st["width"] == 160 and st["height"] == 90, st
        assert int(st["nb_read_frames"]) == 4, st


def main():
    check("version", test_version)
    check("render_still_png_and_dims", test_render_still_png_and_dims)
    check("render_still_raw", test_render_still_raw)
    check("get_compositions", test_get_compositions)
    check("invalid_scene_raises_python_exception", test_invalid_scene_raises_python_exception)
    check("render_media", test_render_media)
    print(f"\nPyO3 tests: {len(PASSED)}/{len(PASSED)} passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print(f"\nPyO3 tests: {len(PASSED)} passed, FAILED")
        sys.exit(1)
