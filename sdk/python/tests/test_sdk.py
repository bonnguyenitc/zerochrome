#!/usr/bin/env python3
"""Python SDK + ctypes C bridge tests."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

THIS = Path(__file__).resolve()
REPO_ROOT = THIS.parents[3]
sys.path.insert(0, str(REPO_ROOT / "sdk" / "python"))

import remotion_rattle as rr  # noqa: E402

PASSED = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        raise
    PASSED.append(name)
    print(f"PASS {name}")


SCENE = """# python sdk test scene
RSCENE
CONFIG 160 90 30 12
BG 0 12 10 20 40 30 50 70
RECT 0 12 12 12 12 12 136 66 8 220 70 40 255 1
CIRCLE 0 12 80 45 80 45 20 20 120 80 240 200 2
TEXT 0 12 80 60 60 2 255 255 255 1 "PY TEST"
CAPTION 0 12 "HELLO SDK"
"""


def png_dims(png: bytes):
    assert png[:8] == b"\x89PNG\r\n\x1a\n", "bad PNG magic"
    w, h = struct.unpack(">II", png[16:24])
    return w, h


def test_version():
    v = rr.version()
    assert "remotion-rattle-bridge" in v, v


def test_still_png():
    png = rr.render_still(SCENE, frame=0)
    assert png_dims(png) == (160, 90)
    assert len(png) > 200
    # deterministic repeat
    png2 = rr.render_still(SCENE, frame=0)
    assert hashlib.sha256(png).hexdigest() == hashlib.sha256(png2).hexdigest()
    # different frame produces different bytes (captions/rect unchanged? RECT anim no motion though; caption; maybe same)
    raw0, w, h = rr.render_still_raw(SCENE, frame=0)
    assert (w, h) == (160, 90) and len(raw0) == 160 * 90 * 3
    assert any(b != 0 for b in raw0)
    reencoded = rr.encode_png(raw0, w, h)
    assert png_dims(reencoded) == (160, 90)


def test_still_file():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "sub" / "still.png"
        got = rr.render_still_file(SCENE, out, frame=1)
        assert got == out and out.exists()
        png = out.read_bytes()
        assert png_dims(png) == (160, 90)


def test_config_and_compositions():
    scene = "CONFIG 100 50 24 10\nCONFIG 320 180 30 20\nBG 0 5 0 0 0 0 0 0\n"
    comps = rr.get_compositions(scene)
    assert len(comps) == 1
    c = comps[0]
    assert (c["width"], c["height"], c["fps"], c["durationInFrames"]) == (320, 180, 30, 20), c
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "demo.rscene"
        p.write_text(scene)
        comps2 = rr.get_compositions(p)
        assert comps2[0]["id"] == "demo"
        sel = rr.select_composition(p, "demo")
        assert sel["width"] == 320
        try:
            rr.select_composition(p, "nope")
            raise AssertionError("expected error for bad composition id")
        except rr.RemotionRattleError:
            pass
        js = Path(td) / "comps.json"
        js.write_text(json.dumps({"compositions": [
            {"id": "a", "width": 100, "height": 50, "fps": 24, "durationInFrames": 10},
            {"id": "b", "width": 64, "height": 64, "fps": 30, "durationInFrames": 5},
        ]}))
        cj = rr.get_compositions(js)
        assert len(cj) == 2 and cj[1]["id"] == "b" and cj[1]["width"] == 64


def ffprobe_video(path: Path) -> dict:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-count_frames", "-show_entries",
            "stream=width,height,nb_frames,nb_read_frames,codec_name",
            "-of", "json", str(path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    streams = json.loads(res.stdout)["streams"]
    assert streams
    return streams[0]


def test_render_media_progress():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "out.mp4"
        events = []
        res = rr.render_media(
            SCENE, out, codec="h264", frame_range=(2, 8), muted=True,
            crf=28, on_progress=lambda e: events.append(dict(e)),
        )
        assert out.exists() and res["frames"] == 6
        assert res["width"] == 160 and res["height"] == 90
        st = ffprobe_video(out)
        assert st["width"] == 160 and st["height"] == 90
        assert int(st.get("nb_read_frames") or st.get("nb_frames")) == 6, st
        assert len(events) >= 3, events
        assert events[0]["renderedFrames"] == 0
        rfs = [e["renderedFrames"] for e in events]
        assert rfs == sorted(rfs), rfs
        assert rfs[-1] == 6 and events[-1]["progress"] == 1.0
        # no raw temp files in output dir
        assert not [p for p in Path(td).iterdir() if p.suffix == ".rgb24"]


def test_cancel_signal():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "cancelled.mp4"
        sig = rr.CancelSignal()
        seen = []

        def on_progress(ev):
            seen.append(ev)
            if ev["renderedFrames"] >= 1:
                sig.cancel()

        try:
            rr.render_media(SCENE, out, codec="h264", muted=True, on_progress=on_progress, cancel_signal=sig)
            raise AssertionError("expected RenderCancelledError")
        except rr.RenderCancelledError:
            pass
        assert sig.aborted and sig.is_cancelled()
        assert len(seen) >= 1
        assert not out.exists()


def test_frames_pipe_ctypes():
    lib = rr._load_lib()
    scene_bytes = SCENE.encode()
    frames = []

    @rr._FRAME_CB
    def on_frame(ptr, w, h, idx, _ud):
        data = rr.ctypes.string_at(ptr, w * h * 3)
        frames.append((idx, w, h, hashlib.sha256(data).hexdigest()))
        return 0

    @rr._CANCEL_CB
    def no_cancel(_ud):
        return 0

    err = rr.ctypes.create_string_buffer(4096)
    rc = lib.rr_render_frames_pipe(
        scene_bytes, len(scene_bytes), None, 1, 5, on_frame, no_cancel, None, err, len(err)
    )
    assert rc == 0, err.value
    assert [f[0] for f in frames] == [1, 2, 3, 4]
    assert all(f[1] == 160 and f[2] == 90 for f in frames)
    raw1, _, _ = rr.render_still_raw(SCENE, frame=1)
    assert frames[0][3] == hashlib.sha256(raw1).hexdigest()

    # cancellation callback aborts early
    calls = {"n": 0}

    @rr._CANCEL_CB
    def cancel_soon(_ud):
        calls["n"] += 1
        return 1 if calls["n"] >= 1 else 0

    @rr._FRAME_CB
    def count_frame(ptr, w, h, idx, _ud):
        return 0

    rc2 = lib.rr_render_frames_pipe(
        scene_bytes, len(scene_bytes), None, 0, 12, count_frame, cancel_soon, None, err, len(err)
    )
    assert rc2 == rr.ctypes.c_int(-7).value, rc2


def main():
    check("version", test_version)
    check("still_png", test_still_png)
    check("still_file", test_still_file)
    check("config_and_compositions", test_config_and_compositions)
    check("render_media_progress", test_render_media_progress)
    check("cancel_signal", test_cancel_signal)
    check("frames_pipe_ctypes", test_frames_pipe_ctypes)
    print(f"\nPython SDK tests: {len(PASSED)}/{len(PASSED)} passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print(f"\nPython SDK tests: {len(PASSED)} passed, FAILED")
        sys.exit(1)
