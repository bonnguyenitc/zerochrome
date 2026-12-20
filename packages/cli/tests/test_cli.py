#!/usr/bin/env python3
"""Unified `remotion-rattle` CLI end-to-end tests."""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

THIS = Path(__file__).resolve()
REPO_ROOT = THIS.parents[3]
CLI = REPO_ROOT / "packages" / "cli" / "bin" / "remotion-rattle"

PASSED = []


def env_no_engines():
    env = dict(os.environ)
    env.pop("OPENAI_API_KEY", None)
    env.pop("WHISPER_MODEL", None)
    return env


def run(args, cwd=None, timeout=300, env=None, input_text=None):
    return subprocess.run(
        [sys.executable, str(CLI)] + list(args),
        cwd=str(cwd) if cwd is not None else None,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def check(name, fn):
    try:
        fn()
    except Exception as exc:
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        raise
    PASSED.append(name)
    print(f"PASS {name}")


def png_dims(data: bytes):
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    return struct.unpack(">II", data[16:24])


def png_non_blank(data: bytes) -> bool:
    pos = 8
    idat = b""
    w, h = png_dims(data)
    while pos + 8 <= len(data):
        ln = int.from_bytes(data[pos:pos + 4], "big")
        typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IDAT":
            idat += body
        pos += 12 + ln
    raw = zlib.decompress(idat)
    stride = 1 + w * 3
    return any(b != 0 for b in raw[:stride * h])


def ffprobe_video(path: Path) -> dict:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
            "-show_entries", "stream=width,height,nb_frames,nb_read_frames,codec_name",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)["streams"][0]


SCENE_160 = """RSCENE
CONFIG 160 90 30 12
BG 0 12 10 20 40 30 50 70
RECT 0 12 12 12 12 12 136 66 8 220 70 40 255 1
CIRCLE 0 12 80 45 80 45 20 20 120 80 240 200 2
TEXT 0 12 80 60 60 2 255 255 255 1 "CLI TEST"
CAPTION 0 12 "HELLO CLI"
"""

SCENE_320 = """RSCENE
CONFIG 320 180 30 12
BG 0 12 12 24 44 20 30 60
RECT 0 12 20 20 20 20 280 140 10 200 60 40 255 1
CIRCLE 0 12 160 90 160 90 36 36 80 200 240 180 2
TEXT 0 12 160 120 120 2 255 255 255 1 "RENDER"
"""

TINY_SCENE = """CONFIG 64 48 30 4
BG 0 4 10 20 30 40 50 60
RECT 0 4 4 4 4 4 56 40 6 220 80 40 255 1
"""


def main():
    work = Path(tempfile.mkdtemp(prefix="rr_cli_test_"))
    scene160 = work / "s160.rscene"
    scene320 = work / "s320.rscene"
    scene160.write_text(SCENE_160)
    scene320.write_text(SCENE_320)
    tiny = work / "tiny.rscene"
    tiny.write_text(TINY_SCENE)

    def test_help():
        r = run(["--help"])
        assert r.returncode == 0, r.stderr
        for sub in ["studio", "render", "still", "compositions", "benchmark", "transcribe", "export-otio", "verify", "test"]:
            assert sub in r.stdout, f"missing subcommand {sub} in help"
            rh = run([sub, "--help"])
            assert rh.returncode == 0, f"{sub} --help failed: {rh.stderr}"

    def test_compositions():
        r = run(["compositions", str(scene320)])
        assert r.returncode == 0, r.stderr
        comps = json.loads(r.stdout)
        assert len(comps) == 1
        c = comps[0]
        assert (c["width"], c["height"], c["fps"], c["durationInFrames"]) == (320, 180, 30, 12), c
        jpath = work / "props.json"
        jpath.write_text(json.dumps({"id": "demo", "width": 640, "height": 360, "fps": 30, "duration": 15}))
        r2 = run(["compositions", str(jpath)])
        assert r2.returncode == 0, r2.stderr
        cj = json.loads(r2.stdout)[0]
        assert cj["id"] == "demo" and cj["width"] == 640 and cj["durationInFrames"] == 15, cj

    def test_still():
        out = work / "still.png"
        r = run(["still", str(scene160), str(out), "--frame", "2"])
        assert r.returncode == 0, r.stderr
        data = out.read_bytes()
        assert png_dims(data) == (160, 90)
        assert png_non_blank(data)
        # --gl compatibility flag accepted (Remotion-compatible backend hint)
        out_gl = work / "still_gl.png"
        rg = run(["still", str(scene160), str(out_gl), "--frame", "1", "--gl", "swangle"])
        assert rg.returncode == 0, rg.stderr
        assert "--gl swangle" in rg.stderr and "gl=swangle" in rg.stdout, (rg.stdout, rg.stderr)
        assert png_dims(out_gl.read_bytes()) == (160, 90)
        assert png_non_blank(out_gl.read_bytes())
        # jpeg
        out_jpg = work / "still.jpg"
        rj = run(["still", str(scene160), str(out_jpg), "--frame", "0", "--image-format", "jpeg"])
        assert rj.returncode == 0, rj.stderr
        assert out_jpg.read_bytes()[:2] == b"\xff\xd8"
        # scaled png
        out_half = work / "still_half.png"
        rs = run(["still", str(scene160), str(out_half), "--scale", "0.5"])
        assert rs.returncode == 0, rs.stderr
        assert png_dims(out_half.read_bytes()) == (80, 45), png_dims(out_half.read_bytes())

    def test_render_h264_frames():
        out = work / "render.mp4"
        r = run(["render", str(scene320), str(out), "--frames", "2-8", "--codec", "h264", "--muted", "--gl", "angle"])
        assert r.returncode == 0, r.stderr
        assert "rendered " in r.stdout and "/6 frames" in r.stdout or "rendered 6/6 frames" in r.stdout, r.stdout
        assert "Rendered 6 frames" in r.stdout, r.stdout
        assert "gl=angle" in r.stdout and "--gl angle" in r.stderr, (r.stdout, r.stderr)
        assert out.exists() and out.stat().st_size > 500
        st = ffprobe_video(out)
        assert st["width"] == 320 and st["height"] == 180, st
        assert int(st.get("nb_read_frames") or st.get("nb_frames")) == 6, st
        raw_left = list(work.glob("*.rgb24")) + list(work.glob("*.raw"))
        assert raw_left == [], raw_left

    def test_render_h264_scale():
        out = work / "render_scaled.mp4"
        r = run(["render", str(scene320), str(out), "--frames", "0-4", "--scale", "0.5", "--muted"])
        assert r.returncode == 0, r.stderr
        st = ffprobe_video(out)
        assert st["width"] == 160 and st["height"] == 90, st
        assert int(st.get("nb_read_frames") or st.get("nb_frames")) == 4, st

    def test_benchmark():
        r = run(["benchmark", str(tiny), "--frames", "4", "--runs", "3", "--gl", "angle"])
        assert r.returncode == 0, r.stderr
        data = json.loads(r.stdout)
        assert data.get("gl") == "angle", data
        assert "--gl angle" in r.stderr, r.stderr
        for k in ["fps", "cold_ms_median", "cold_ms_min", "runs"]:
            assert k in data, data
        assert data["runs"] == 3
        assert isinstance(data["fps"], (int, float)) and data["fps"] > 0
        assert isinstance(data["cold_ms_min"], (int, float)) and data["cold_ms_min"] > 0
        assert data["cold_ms_min"] <= data["cold_ms_median"] + 1e-6

    def test_verify_and_test():
        r = run(["verify"], timeout=600)
        assert r.returncode == 0, f"rc={r.returncode} stdout={r.stdout} stderr={r.stderr}"
        data = json.loads(r.stdout.strip().splitlines()[-1])
        assert data["ok"] is True and data["proofs_ok"] and data["self_test_ok"] and data["deterministic"], data
        rt = run(["test"])
        assert rt.returncode == 0, rt.stderr
        assert "ok" in rt.stdout

    def test_export_otio():
        otio = work / "scene.otio"
        r = run(["export-otio", str(scene160), "--out", str(otio)])
        assert r.returncode == 0, r.stderr
        text = otio.read_text()
        assert "Timeline.1" in text and "OTIO_SCHEMA" in text, text[:200]
        back = work / "back.rscene"
        r2 = run(["export-otio", str(otio), "--from-otio", "--out", str(back)])
        assert r2.returncode == 0, r2.stderr
        btext = back.read_text()
        assert "CONFIG 160 90 30 12" in btext and "RECT" in btext, btext[:200]

    def test_transcribe():
        # help
        rh = run(["transcribe", "--help"])
        assert rh.returncode == 0
        assert "--engine" in rh.stdout and "--srt-input" in rh.stdout
        # missing engine error (exit 2)
        dummy = work / "dummy.wav"
        dummy.write_bytes(b"RIFF" + b"\x00" * 40)
        r = run(["transcribe", str(dummy)], env=env_no_engines())
        if r.returncode == 0:
            # a real whisper binary + model must be installed in env; acceptable
            assert Path(r.stdout.strip() or work / "dummy.srt").suffix == ".srt"
        else:
            assert r.returncode == 2, f"rc={r.returncode} stderr={r.stderr}"
            assert "No transcription engine available" in r.stderr, r.stderr
        # srt-input roundtrip
        src_srt = work / "source.srt"
        src_srt.write_text(
            "1\r\n00:00:00,000 --> 00:00:01,500\r\nHello world\r\n\r\n"
            "2\r\n00:00:02,000 --> 00:00:03,250\r\nSecond cue\r\n"
        )
        out_srt = work / "normalized.srt"
        rs = run(["transcribe", "--srt-input", str(src_srt), "--out", str(out_srt)])
        assert rs.returncode == 0, rs.stderr
        content = out_srt.read_text()
        assert "\r" not in content and content.endswith("\n")
        assert "Hello world" in content and "00:00:02,000 --> 00:00:03,250" in content
        summary = json.loads(rs.stdout.strip().splitlines()[-1])
        assert summary["engine"] == "srt-input-passthrough" and summary["cues"] == 2, summary
        # local honest energy fallback
        wav = work / "tone.wav"
        gen = subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=1", "-ar", "16000", "-ac", "1", str(wav)],
            capture_output=True, text=True, timeout=60,
        )
        if gen.returncode == 0 and wav.exists():
            local_out = work / "local.srt"
            rl = run(["transcribe", str(wav), "--engine", "local", "--out", str(local_out)])
            assert rl.returncode == 0, rl.stderr
            assert local_out.exists() and "-->" in local_out.read_text()
            assert "energy-segments-fallback" in rl.stderr, rl.stderr

    def test_tsx_mock_bridge():
        mock = REPO_ROOT / "packages" / "renderer" / "test" / "mock_tsx_bridge.js"
        assert mock.exists(), f"mock bridge missing: {mock}"
        fixture = work / "HelloSpring.tsx"
        fixture.write_text("// mock tsx fixture\nexport const HelloSpring = () => null;\n")
        bad_fixture = work / "bad.tsx"
        bad_fixture.write_text("// bad fixture\n")
        env_tsx = dict(os.environ)
        env_tsx["REMOTION_TSX_BRIDGE_CLI"] = str(mock)
        # compositions (real Tier A bridge protocol via mock)
        rc = run(["compositions", str(fixture)], env=env_tsx)
        assert rc.returncode == 0, rc.stderr
        comps = json.loads(rc.stdout)
        assert any(c["id"] == "HelloSpring" and c["width"] == 160 for c in comps), comps
        rcp = run(["compositions", str(fixture), "--props", json.dumps({"scale": 2})], env=env_tsx)
        assert rcp.returncode == 0, rcp.stderr
        assert json.loads(rcp.stdout)[0]["width"] == 320
        rbad = run(["compositions", str(bad_fixture)], env=env_tsx)
        assert rbad.returncode != 0 and "mock compositions failure" in rbad.stderr, rbad.stderr
        # still via bridge render-media 1 frame + ffmpeg extraction
        out_png = work / "tsx_still.png"
        rs = run(["still", str(fixture), str(out_png), "--comp", "HelloSpring", "--frame", "2", "--gl", "swangle"], env=env_tsx)
        assert rs.returncode == 0, rs.stderr
        assert "--gl swangle" in rs.stderr and "gl=swangle" in rs.stdout, (rs.stdout, rs.stderr)
        data = out_png.read_bytes()
        assert png_dims(data) == (160, 90), png_dims(data)
        # render via bridge render-media with progress lines
        out_mp4 = work / "tsx_render.mp4"
        rr = run(["render", str(fixture), str(out_mp4), "--comp", "HelloSpring", "--frames", "0-5", "--gl", "angle", "--muted"], env=env_tsx)
        assert rr.returncode == 0, rr.stderr
        assert "rendered " in rr.stdout and "/5 frames" in rr.stdout, rr.stdout
        assert "Rendered 5 frames" in rr.stdout and "gl=angle" in rr.stdout, rr.stdout
        assert "--gl angle" in rr.stderr, rr.stderr
        st = ffprobe_video(out_mp4)
        assert st["width"] == 160 and st["height"] == 90, st
        assert int(st.get("nb_read_frames") or st.get("nb_frames")) == 5, st

    def test_installed_wrappers():
        for p in [REPO_ROOT / "build" / "remotion-rattle-cli", Path.home() / ".local" / "bin" / "remotion-rattle"]:
            assert p.exists(), f"missing wrapper {p}"
            assert os.access(p, os.X_OK), f"not executable {p}"
        r = subprocess.run([str(REPO_ROOT / "build" / "remotion-rattle-cli"), "--help"], capture_output=True, text=True)
        assert r.returncode == 0 and "render" in r.stdout

    check("help_all_subcommands", test_help)
    check("compositions", test_compositions)
    check("still_png_jpeg_scale", test_still)
    check("render_h264_frames", test_render_h264_frames)
    check("render_h264_scale", test_render_h264_scale)
    check("benchmark_json", test_benchmark)
    check("verify_and_test", test_verify_and_test)
    check("export_otio_roundtrip", test_export_otio)
    check("transcribe_behavior", test_transcribe)
    check("tsx_mock_bridge", test_tsx_mock_bridge)
    check("installed_wrappers", test_installed_wrappers)

    shutil.rmtree(work, ignore_errors=True)
    print(f"\nCLI tests: {len(PASSED)}/{len(PASSED)} passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print(f"\nCLI tests: {len(PASSED)} passed, FAILED")
        sys.exit(1)
