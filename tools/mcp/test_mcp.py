#!/usr/bin/env python3
"""MCP server JSON-RPC stdio tests (newline + Content-Length framing)."""

from __future__ import annotations

import hashlib
import json
import queue
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

THIS = Path(__file__).resolve()
REPO_ROOT = THIS.parents[2]
SERVER = THIS.with_name("mcp_server.py")

PASSED = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        raise
    PASSED.append(name)
    print(f"PASS {name}")


class MCPClient:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self.q = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.q.put(json.loads(line))
            except json.JSONDecodeError:
                self.q.put({"__raw__": line})

    def send(self, obj):
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def request(self, obj, timeout=30):
        self.send(obj)
        return self.q.get(timeout=timeout)

    def recv(self, timeout=10):
        return self.q.get(timeout=timeout)

    def close(self):
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        rc = self.proc.wait(timeout=10)
        stderr = self.proc.stderr.read() if self.proc.stderr else ""
        return rc, stderr


def png_dims(data: bytes):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


SCENE = """# mcp test scene
RSCENE
CONFIG 80 46 30 6
BG 0 6 10 20 40 30 50 70
RECT 0 6 6 6 6 6 68 33 4 220 70 40 255 1
CIRCLE 0 6 40 22 40 22 10 10 120 80 240 200 2
TEXT 0 6 40 30 30 2 255 255 255 1 "MCP"
CAPTION 0 6 "MCP CAPTION"
AUDIO 0 4 220 440 2000 0 50
AUDIO_FILE 0 4 0 100 50 "a.wav"
SCORE 0 6 120 80
RENDER raw 5 20
LUT 0 6 1 25
NOISE 0 6 7 4 10 15 30 50 70 120 120
"""


def main():
    work = Path(tempfile.mkdtemp(prefix="rr_mcp_test_"))
    scene_path = work / "scene.rscene"
    scene_path.write_text(SCENE)
    with wave.open(str(work / "a.wav"), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)
    client = MCPClient()
    state = {}

    def test_initialize():
        resp = client.request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}})
        assert resp["jsonrpc"] == "2.0" and resp["id"] == 1, resp
        res = resp["result"]
        assert res["protocolVersion"] == "2024-11-05", res
        assert "tools" in res["capabilities"], res
        assert res["serverInfo"]["name"] == "remotion-rattle-mcp" and res["serverInfo"]["version"] == "0.1.0", res

    def test_notification_and_ping():
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        resp = client.request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert resp["id"] == 2 and resp["result"] == {}, resp

    def test_tools_list():
        resp = client.request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = resp["result"]["tools"]
        names = sorted(t["name"] for t in tools)
        expected = [
            "director_audit_video",
            "director_check_layout",
            "director_diff_frames",
            "director_self_heal_rscene",
            "inspect_timeline",
            "list_compositions",
            "render_still",
            "render_video",
            "validate_scene",
        ]
        assert names == expected, names
        for t in tools:
            assert t["inputSchema"]["type"] == "object", t
            assert isinstance(t.get("description"), str) and t["description"], t

    def test_list_compositions():
        resp = client.request({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
            "name": "list_compositions", "arguments": {"input": str(scene_path)}}})
        res = resp["result"]
        assert not res.get("isError"), res
        data = json.loads(res["content"][0]["text"])
        comps = data["compositions"]
        assert len(comps) == 1 and comps[0]["width"] == 80 and comps[0]["height"] == 46 and comps[0]["durationInFrames"] == 6, comps

    def test_validate_scene():
        resp = client.request({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
            "name": "validate_scene", "arguments": {"scene": SCENE}}})
        res = resp["result"]
        assert not res.get("isError"), res
        data = json.loads(res["content"][0]["text"])
        # AUDIO_FILE asset "a.wav" does not exist -> preflight failure expected
        assert data["valid"] is False, data
        assert any(e.get("code") == "ERR_ASSET_OPEN" for e in data["errors"]), data

        # syntax error with exact line number (scene starts with # so not shifted)
        bad = "# comment\nCONFIG 64 48 30 4\nBOGUS 1 2 3\n"
        resp2 = client.request({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {
            "name": "validate_scene", "arguments": {"scene": bad}}})
        data2 = json.loads(resp2["result"]["content"][0]["text"])
        assert data2["valid"] is False, data2
        assert any(e.get("line") == 3 and e.get("code") for e in data2["errors"]), data2

        good = "CONFIG 64 48 30 4\nBG 0 4 10 20 30 40 50 60\nRECT 0 4 4 4 4 4 56 40 6 220 80 40 255 1\n"
        resp3 = client.request({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
            "name": "validate_scene", "arguments": {"scene": good}}})
        data3 = json.loads(resp3["result"]["content"][0]["text"])
        assert data3["valid"] is True and data3["errors"] == [], data3

    def test_render_still():
        out = work / "still.png"
        resp = client.request({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {
            "name": "render_still", "arguments": {"scene": SCENE, "frame": 1, "out": str(out), "asset_root": str(work)}}})
        res = resp["result"]
        assert not res.get("isError"), res
        data = json.loads(res["content"][0]["text"])
        assert Path(data["output"]) == out.resolve(), data
        assert out.exists()
        raw = out.read_bytes()
        assert len(raw) == data["bytes"]
        assert hashlib.sha256(raw).hexdigest() == data["sha256"]
        assert png_dims(raw) == (80, 46)
        assert data["width"] == 80 and data["height"] == 46 and data["frame"] == 1

    def test_render_video():
        out = work / "video.mp4"
        resp = client.request({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {
            "name": "render_video", "arguments": {
                "scene_path": str(scene_path), "out": str(out), "codec": "h264",
                "frame_range": [1, 4], "muted": True, "asset_root": str(work),
            }}})
        res = resp["result"]
        assert not res.get("isError"), res
        data = json.loads(res["content"][0]["text"])
        assert data["output"] == str(out.resolve())
        assert data["frames"] == 3 and data["width"] == 80 and data["height"] == 46, data
        assert out.exists() and out.stat().st_size == data["bytes"]
        assert hashlib.sha256(out.read_bytes()).hexdigest() == data["sha256"]
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
             "-show_entries", "stream=width,height,nb_read_frames", "-of", "json", str(out)],
            capture_output=True, text=True, timeout=30,
        )
        assert probe.returncode == 0, probe.stderr
        st = json.loads(probe.stdout)["streams"][0]
        assert st["width"] == 80 and st["height"] == 46 and int(st["nb_read_frames"]) == 3, st

    def test_inspect_timeline():
        resp = client.request({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {
            "name": "inspect_timeline", "arguments": {"scene": SCENE}}})
        data = json.loads(resp["result"]["content"][0]["text"])
        assert (data["width"], data["height"], data["fps"], data["duration"]) == (80, 46, 30, 6), data
        assert len(data["layers"]) == 6, data["layers"]  # BG, RECT, CIRCLE, TEXT, LUT, NOISE
        kinds = [l["kind"] for l in data["layers"]]
        assert "BG" in kinds and "RECT" in kinds and "CIRCLE" in kinds and "TEXT" in kinds, kinds
        assert "LUT" in kinds and "NOISE" in kinds, kinds
        for l in data["layers"]:
            assert "from" in l and "dur" in l and "params" in l, l
        bg = next(l for l in data["layers"] if l["kind"] == "BG")
        assert bg["from"] == 0 and bg["dur"] == 6
        text = next(l for l in data["layers"] if l["kind"] == "TEXT")
        assert text.get("text") == "MCP", text
        assert len(data["captions"]) == 1 and data["captions"][0]["text"] == "MCP CAPTION"
        assert data["captions"][0]["start_frame"] == 0 and data["captions"][0]["end_frame"] == 6
        assert len(data["audio"]) == 1 and data["audio"][0]["freq_start"] == 220
        assert len(data["audio_files"]) == 1 and data["audio_files"][0]["path"] == "a.wav"
        assert data["score"]["bpm"] == 120
        assert data["render"]["mode"] == "raw" and data["render"]["start"] == 5 and data["render"]["end"] == 20
        assert data["counts"]["unknown"] == 0, data["unknown"]

    def test_director_check_layout():
        bad_layout = """RSCENE 4
CONFIG 640 360 30 6
BG 0 6 12 16 28 20 26 42
TEXT 0 6 40 10 10 4 255 255 255 0 "CLIPPED LEFT TITLE"
TEXT 0 6 320 180 180 4 255 255 255 0 "LINE ONE"
TEXT 0 6 320 184 184 4 255 255 255 0 "LINE TWO"
"""
        resp = client.request({"jsonrpc": "2.0", "id": 101, "method": "tools/call", "params": {
            "name": "director_check_layout", "arguments": {"scene": bad_layout}}})
        res = resp["result"]
        assert not res.get("isError"), res
        data = json.loads(res["content"][0]["text"])
        assert data["passed"] is False, data
        assert len(data["out_of_bounds"]) >= 1, data
        assert len(data["text_overlaps"]) >= 1, data
        assert data["layout_score"] < 80.0, data

    def test_director_diff_frames():
        still_a = work / "still.png"
        still_b = work / "still_f2.png"
        # Render frame 2 so we have two real rendered PNGs
        r2 = client.request({"jsonrpc": "2.0", "id": 102, "method": "tools/call", "params": {
            "name": "render_still", "arguments": {"scene": SCENE, "frame": 2, "out": str(still_b), "asset_root": str(work)}}})
        assert not r2["result"].get("isError"), r2
        heat = work / "diff_heat.png"
        resp = client.request({"jsonrpc": "2.0", "id": 103, "method": "tools/call", "params": {
            "name": "director_diff_frames",
            "arguments": {"source_a": str(still_a), "source_b": str(still_b), "heatmap_out": str(heat), "amplify": 5.0},
        }})
        res = resp["result"]
        assert not res.get("isError"), res
        data = json.loads(res["content"][0]["text"])
        assert data["width"] == 80 and data["height"] == 46, data
        assert 0.0 <= data["ssim"] <= 1.0 and data["psnr_db"] > 0.0, data
        assert heat.exists() and png_dims(heat.read_bytes()) == (80, 46), data

    def test_director_audit_video():
        vid = work / "video.mp4"
        resp = client.request({"jsonrpc": "2.0", "id": 104, "method": "tools/call", "params": {
            "name": "director_audit_video",
            "arguments": {"video_path": str(vid), "rscene_path": str(scene_path), "max_frames": 6},
        }})
        res = resp["result"]
        assert not res.get("isError"), res
        data = json.loads(res["content"][0]["text"])
        assert 0.0 <= data["quality_score"] <= 100.0, data
        assert data["rscene_attached"] is True, data
        assert "luminance" in data and "wcag_contrast" in data and "layout" in data and "temporal" in data and "audio" in data, data

    def test_director_self_heal_rscene():
        defective = """RSCENE 4
CONFIG 640 360 30 8
BG 0 8 14 18 32 22 28 48
GLOW 0 8 320 180 340 255 255 255 255
RECT 0 8 100 100 100 100 440 160 12 20 24 38 245 0
TEXT 0 8 70 12 12 3 245 248 255 0 "EDGE CLIPPED TITLE"
TEXT 0 8 320 155 155 3 38 44 60 0 "DARK LOW CONTRAST"
TEXT 0 8 320 215 215 3 240 245 255 0 "COLLIDE A"
TEXT 0 8 320 220 220 3 125 211 252 0 "COLLIDE B"
"""
        ba_png = work / "mcp_heal_ba.png"
        resp = client.request({"jsonrpc": "2.0", "id": 105, "method": "tools/call", "params": {
            "name": "director_self_heal_rscene",
            "arguments": {"scene": defective, "max_iterations": 2, "before_after_png": str(ba_png)},
        }}, timeout=60)
        res = resp["result"]
        assert not res.get("isError"), res
        data = json.loads(res["content"][0]["text"])
        assert data["improved"] is True, data
        assert data["score_after"] > data["score_before"] + 20.0, data
        assert data["score_after"] >= 90.0, data
        assert data["patches_applied_count"] >= 4, data
        assert ba_png.exists(), data

    def test_errors():
        # unknown tool -> JSON-RPC error -32602
        resp = client.request({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {
            "name": "no_such_tool", "arguments": {}}})
        assert "error" in resp and resp["error"]["code"] == -32602, resp
        # unknown method -> -32601
        resp2 = client.request({"jsonrpc": "2.0", "id": 12, "method": "bogus/method"})
        assert resp2["error"]["code"] == -32601, resp2
        # tool failure -> isError result, server stays alive
        resp3 = client.request({"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {
            "name": "render_still", "arguments": {}}})
        assert resp3["result"]["isError"] is True, resp3
        # invalid JSON -> parse error -32700, id null
        client.proc.stdin.write("{not valid json\n")
        client.proc.stdin.flush()
        resp4 = client.recv(timeout=10)
        assert resp4.get("error", {}).get("code") == -32700 and resp4.get("id") is None, resp4
        # ping still works
        resp5 = client.request({"jsonrpc": "2.0", "id": 14, "method": "ping"})
        assert resp5["id"] == 14 and resp5["result"] == {}, resp5

    def test_eof_exit():
        rc, stderr = client.close()
        assert rc == 0, f"server exit rc={rc} stderr={stderr}"

    check("initialize", test_initialize)
    check("notification_and_ping", test_notification_and_ping)
    check("tools_list", test_tools_list)
    check("list_compositions", test_list_compositions)
    check("validate_scene", test_validate_scene)
    check("render_still", test_render_still)
    check("render_video", test_render_video)
    check("inspect_timeline", test_inspect_timeline)
    check("director_check_layout", test_director_check_layout)
    check("director_diff_frames", test_director_diff_frames)
    check("director_audit_video", test_director_audit_video)
    check("director_self_heal_rscene", test_director_self_heal_rscene)
    check("errors_isolated", test_errors)
    check("eof_exit_0", test_eof_exit)

    # Content-Length framed transport in an isolated process
    def test_content_length():
        body = json.dumps({"jsonrpc": "2.0", "id": 77, "method": "initialize", "params": {}}).encode()
        framed = f"Content-Length: {len(body)}\r\n\r\n".encode() + body
        res = subprocess.run(
            [sys.executable, str(SERVER)], input=framed, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=30,
        )
        assert res.returncode == 0, res.stderr
        out = res.stdout
        assert out.lower().startswith(b"content-length:"), out[:80]
        head, rest = out.split(b"\r\n\r\n", 1)
        length = int(head.split(b":", 1)[1].strip())
        payload = rest[:length]
        obj = json.loads(payload.decode())
        assert obj["id"] == 77 and obj["result"]["protocolVersion"] == "2024-11-05", obj

    check("content_length_framing", test_content_length)
    print(f"\nMCP tests: {len(PASSED)}/{len(PASSED)} passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print(f"\nMCP tests: {len(PASSED)} passed, FAILED")
        sys.exit(1)
