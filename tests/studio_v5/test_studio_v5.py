#!/usr/bin/env python3
"""Studio v5 acceptance tests (live frame, timeline, props schema, HMR, jobs SSE, UI).

Run on the remote devbox from the repo root:
    python3 tests/studio_v5/test_studio_v5.py -v

Starts real StudioServer instances on 127.0.0.1 ephemeral ports against a
temporary workspace in /tmp/studio_v5_test_<pid>/ with the native
build/remotion-rattle ELF, cleans up all spawned servers/processes, and saves a
full-page screenshot to /tmp/studio_v5_out/studio_v5_screenshot_fixed.png.
"""

from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import os
import queue
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
STUDIO_DIR = REPO_ROOT / "studio"
SERVER_PATH = STUDIO_DIR / "server.py"
BUILD_STUDIO_PATH = STUDIO_DIR / "build-studio.py"
INDEX_HTML_PATH = STUDIO_DIR / "index.html"
P0_STUDIO_TEST = REPO_ROOT / "tests" / "p0" / "studio" / "test_studio_p0.py"
BINARY_PATH = REPO_ROOT / "build" / "remotion-rattle"
SPECS_DIR = REPO_ROOT / "specs" / "src"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


studio_server = load_module("studio_server_v5", SERVER_PATH)
v5_jobs = sys.modules.get("v5_jobs")
if v5_jobs is None:
    import v5_jobs  # type: ignore


MAIN_SCENE = """RSCENE
CONFIG 1280 720 30 240
BG 0 240 12 16 34 4 8 22
RECT 0 240 -140 120 260 260 280 140 24 124 58 237 210 1
RECT 30 180 800 160 980 300 200 120 24 56 189 248 200 2
CIRCLE 20 160 300 360 500 360 60 90 40 200 120 220 1
BAR 40 160 640 520 480 16 56 189 248 1
IMG 0 240 40 40 140 40 64 64 255 1 "assets/logo.ppm"
TEXT 0 120 640 110 90 5 248 250 252 1 "STUDIO V5 {{title}}"
TEXT 120 120 640 150 90 3 56 189 248 1 "LIVE PREVIEW"
CAPTION 20 100 "FIRST CAPTION"
CAPTION 130 90 "SECOND CAPTION"
AUDIO 0 120 220 440 2500 0 50
SCORE 0 240 120 80
"""

INTRO_SCENE = """RSCENE
CONFIG 640 360 30 900
BG 0 900 18 8 36 4 8 24
RECT 0 900 120 80 360 200 120 80 16 12 20 38 220 3
TEXT 0 300 320 180 160 5 248 250 252 1 "INTRO"
CAPTION 30 120 "INTRO CAPTION"
"""

SLOW_SCENE = """RSCENE
CONFIG 640 360 30 240
BG 0 240 8 12 24 2 4 12
NOISE 0 240 17 4 10 20 30 40 70 90 120
RECT 0 240 100 80 300 200 120 80 16 12 20 38 200 2
"""

PROPS_SCHEMA = {
    "type": "object",
    "required": ["title"],
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 40, "default": "Studio V5"},
        "subtitle": {"type": "string", "x-zod-type": "zTextarea", "maxLength": 200, "default": "Live preview"},
        "accent": {"type": "string", "format": "color", "x-zod-type": "zColor", "default": "#7c3aed"},
        "count": {"type": "integer", "minimum": 0, "maximum": 10, "default": 4},
        "enabled": {"type": "boolean", "default": True},
        "mode": {"type": "string", "enum": ["fast", "quality", "preview"], "default": "fast"},
        "matrix": {
            "type": "array",
            "x-zod-type": "zMatrix",
            "items": {"type": "number"},
            "default": [1, 0, 0, 0, 1, 0, 0, 0, 1],
        },
        "nested": {
            "type": "object",
            "properties": {"opacity": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.8}},
            "required": ["opacity"],
            "additionalProperties": False,
            "default": {"opacity": 0.8},
        },
        "tags": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 0,
            "maxItems": 4,
            "default": ["v5"],
        },
    },
}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_png_dims(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "invalid PNG signature"
    assert data[12:16] == b"IHDR", "missing IHDR"
    w = int.from_bytes(data[16:20], "big")
    h = int.from_bytes(data[20:24], "big")
    return w, h


def http_request(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> tuple[int, dict[str, str], list[tuple[str, str]], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        raw_headers = resp.getheaders()
        lower = {k.lower(): v for k, v in raw_headers}
        return resp.status, lower, raw_headers, data
    finally:
        conn.close()


def raw_head(port: int, method: str, path: str, headers: dict[str, str] | None = None, body: bytes = b"", read_body: bool = False, timeout: float = 5.0) -> tuple[int, dict[str, str], bytes]:
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}", "Connection: close"]
        if body:
            lines.append(f"Content-Length: {len(body)}")
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        payload = ("\r\n".join(lines) + "\r\n\r\n").encode() + body
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            chunks.append(chunk)
            if not read_body and b"\r\n\r\n" in b"".join(chunks):
                break
        raw = b"".join(chunks)
        head, _, rest = raw.partition(b"\r\n\r\n")
        head_text = head.decode("latin1")
        first = head_text.split("\r\n", 1)[0]
        status = int(first.split()[1]) if len(first.split()) >= 2 else 0
        hdrs: dict[str, str] = {}
        for line in head_text.split("\r\n")[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        return status, hdrs, rest
    finally:
        sock.close()


class SSEClient:
    """Minimal raw-socket SSE reader for tests (threaded, non-blocking close)."""

    def __init__(self, port: int, path: str, headers: dict[str, str] | None = None, timeout: float = 5.0) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.sock.settimeout(0.2)
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self.body_prefix = b""
        self.events: list[dict] = []
        self.closed = threading.Event()
        self._cond = threading.Condition()
        self._stop = threading.Event()
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: 127.0.0.1:{port}",
            "Accept: text/event-stream",
            "Connection: close",
        ]
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _handle_line(self, line: bytes, cur: dict) -> bytes | None:
        if line == b"":
            if cur["event"] or cur["data"]:
                raw_data = "\n".join(cur["data"])
                parsed = None
                try:
                    parsed = json.loads(raw_data)
                except Exception:
                    pass
                ev = {"event": cur["event"] or "message", "data": raw_data, "json": parsed, "ts": time.time()}
                with self._cond:
                    self.events.append(ev)
                    self._cond.notify_all()
            return {"event": None, "data": []}
        s = line.decode("utf-8", "replace")
        if s.startswith(":"):
            return None
        if s.startswith("event:"):
            cur["event"] = s[6:].strip()
        elif s.startswith("data:"):
            cur["data"].append(s[5:].lstrip(" "))
        return None

    def _reader(self) -> None:
        buf = b""
        headers_done = False
        cur: dict = {"event": None, "data": []}
        try:
            while not self._stop.is_set():
                try:
                    chunk = self.sock.recv(8192)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                if not headers_done:
                    idx = buf.find(b"\r\n\r\n")
                    if idx != -1:
                        head = buf[:idx].decode("latin1")
                        buf = buf[idx + 4 :]
                        first = head.split("\r\n", 1)[0]
                        try:
                            self.status = int(first.split()[1])
                        except Exception:
                            self.status = 0
                        hdrs: dict[str, str] = {}
                        for ln in head.split("\r\n")[1:]:
                            if ":" in ln:
                                k, v = ln.split(":", 1)
                                hdrs[k.strip().lower()] = v.strip()
                        self.headers = hdrs
                        headers_done = True
                        with self._cond:
                            self._cond.notify_all()
                if headers_done and self.status == 200:
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        line = line.rstrip(b"\r")
                        res = self._handle_line(line, cur)
                        if res is not None:
                            cur = res
                elif headers_done and self.status != 200:
                    self.body_prefix += buf
                    buf = b""
        finally:
            self.closed.set()
            with self._cond:
                self._cond.notify_all()

    def wait_status(self, timeout: float = 5.0) -> int | None:
        deadline = time.time() + timeout
        with self._cond:
            while self.status is None and not self.closed.is_set():
                rem = deadline - time.time()
                if rem <= 0:
                    break
                self._cond.wait(timeout=min(0.1, rem))
            return self.status

    def wait_for(self, predicate, timeout: float = 5.0) -> dict | None:
        deadline = time.time() + timeout
        with self._cond:
            while True:
                for ev in self.events:
                    if predicate(ev):
                        return ev
                rem = deadline - time.time()
                if rem <= 0:
                    return None
                if self.closed.is_set() and not self.events:
                    return None
                self._cond.wait(timeout=min(0.1, rem))

    def close(self) -> None:
        self._stop.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def start_server(port: int = 0, **kwargs):
    srv = studio_server.StudioServer(("127.0.0.1", port), **kwargs)
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    th.start()
    return srv, th, srv.server_address[1]


def stop_server(srv, th) -> None:
    try:
        srv.shutdown()
    except Exception:
        pass
    try:
        srv.server_close()
    except Exception:
        pass
    th.join(timeout=5.0)


def percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = int(round((len(sorted_vals) - 1) * pct))
    return sorted_vals[max(0, min(len(sorted_vals) - 1, idx))]


def loadavg_text() -> str:
    try:
        return Path("/proc/loadavg").read_text(encoding="utf-8").strip()
    except OSError:
        return "?"


class StudioV5Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pid = os.getpid()
        cls.work_root = Path(f"/tmp/studio_v5_test_{cls.pid}")
        if cls.work_root.exists():
            shutil.rmtree(cls.work_root)
        cls.scenes_dir = cls.work_root / "scenes"
        cls.assets_dir = cls.work_root / "assets"
        (cls.scenes_dir / "promo").mkdir(parents=True)
        cls.assets_dir.mkdir(parents=True)

        # 32x32 P6 PPM asset
        buf = bytearray()
        for y in range(32):
            for x in range(32):
                buf.extend((x * 7 % 256, y * 7 % 256, (x + y) * 4 % 256))
        (cls.assets_dir / "logo.ppm").write_bytes(b"P6\n32 32\n255\n" + bytes(buf))

        cls.main_path = cls.scenes_dir / "main.rscene"
        cls.intro_path = cls.scenes_dir / "promo" / "intro.rscene"
        cls.slow_path = cls.scenes_dir / "slow.rscene"
        cls.main_path.write_text(MAIN_SCENE, encoding="utf-8")
        cls.intro_path.write_text(INTRO_SCENE, encoding="utf-8")
        cls.slow_path.write_text(SLOW_SCENE, encoding="utf-8")
        (cls.scenes_dir / "main.rscene.meta.json").write_text(
            json.dumps({"id": "Main", "folder": "Main", "label": "Main V5"}), encoding="utf-8"
        )
        (cls.scenes_dir / "promo" / "intro.rscene.meta.json").write_text(
            json.dumps({"id": "Intro", "folder": "Promo", "label": "Promo Intro"}), encoding="utf-8"
        )
        (cls.scenes_dir / "main.rscene.schema.json").write_text(json.dumps(PROPS_SCHEMA), encoding="utf-8")

        cls.secret_path = Path(f"/tmp/studio_v5_secret_{cls.pid}.txt")
        cls.secret_token = f"TOP_SECRET_STUDIO_V5_{cls.pid}_DO_NOT_LEAK"
        cls.secret_path.write_text(cls.secret_token, encoding="utf-8")

        # Quiet server request logging for the in-process test server.
        studio_server.StudioRequestHandler.log_message = lambda self, fmt, *args: None  # type: ignore[assignment]

        cls.server, cls.thread, cls.port = start_server(
            studio_html=STUDIO_DIR / "index.html",
            binary_path=BINARY_PATH,
            specs_dir=SPECS_DIR,
            jobs=4,
            asset_root=cls.work_root,
            scenes_dir=cls.scenes_dir,
            scene_path=cls.scenes_dir / "main.rscene",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            stop_server(cls.server, cls.thread)
        finally:
            try:
                if cls.secret_path.exists():
                    cls.secret_path.unlink()
            except OSError:
                pass
            try:
                if cls.work_root.exists():
                    shutil.rmtree(cls.work_root, ignore_errors=True)
            except Exception:
                pass

    # ---- 0. P0 baseline ----

    def test_00_p0_studio_suite_unmodified(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(P0_STUDIO_TEST), "-v"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        combined = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, f"P0 Studio suite failed:\n{combined[-2500:]}")
        self.assertIn("Ran 9 tests", combined)
        self.assertIn("OK", combined)

    # ---- 1. Security on new endpoints ----

    def test_01_security_new_endpoints(self) -> None:
        port = self.port
        evil = "https://evil.example"
        # Disallowed Origin on new GET and POST endpoints -> 403 ERR_CORS_ORIGIN.
        cases = [
            ("GET", "/api/live-frame?f=0", None),
            ("GET", "/api/timeline", None),
            ("POST", "/api/props/validate", json.dumps({"props": {"title": "x"}}).encode()),
            ("POST", "/api/jobs", json.dumps({"mode": "video", "codec": "h264"}).encode()),
        ]
        for method, path, body in cases:
            headers = {"Origin": evil}
            if body is not None:
                headers["Content-Type"] = "application/json"
            st, hdrs, _raw, data = http_request(port, method, path, body=body, headers=headers)
            self.assertEqual(st, 403, f"{method} {path} evil origin -> {st}: {data[:200]!r}")
            self.assertEqual(json.loads(data).get("code"), "ERR_CORS_ORIGIN")
            self.assertNotEqual(hdrs.get("access-control-allow-origin"), "*")

        # Allowed origin is reflected (never wildcard) on new GET route.
        allowed = f"http://127.0.0.1:{port}"
        st, hdrs, _raw, _data = http_request(port, "GET", "/api/timeline", headers={"Origin": allowed})
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("access-control-allow-origin"), allowed)
        self.assertNotEqual(hdrs.get("access-control-allow-origin"), "*")

        # Body > 16 MiB -> 413 ERR_BODY_TOO_LARGE (headers-only probe avoids sending 16 MiB).
        sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
        try:
            big_len = 16 * 1024 * 1024 + 1
            sock.sendall(
                (
                    "POST /api/props/validate HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    "Content-Type: application/json\r\n"
                    f"Content-Length: {big_len}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode()
            )
            sock.settimeout(5.0)
            chunks: list[bytes] = []
            while True:
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                chunks.append(chunk)
            raw = b"".join(chunks)
            self.assertIn(b" 413 ", raw.split(b"\r\n", 1)[0])
            self.assertIn(b"ERR_BODY_TOO_LARGE", raw)
            self.assertNotIn(b"access-control-allow-origin: *", raw.lower())
        finally:
            sock.close()

        # Path escape on /api/load-scene -> 400 ERR_PATH_ESCAPE, secret never leaked.
        for rel in (f"../../studio_v5_secret_{self.pid}.txt", "../../secret", "../promo/intro.rscene", "/etc/passwd"):
            st, _hdrs, _raw, data = http_request(
                port,
                "POST",
                "/api/load-scene",
                body=json.dumps({"path": rel}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 400, f"load-scene {rel!r} -> {st}: {data[:200]!r}")
            self.assertEqual(json.loads(data).get("code"), "ERR_PATH_ESCAPE", f"rel={rel!r} body={data[:200]!r}")
            self.assertNotIn(self.secret_token.encode(), data)
            self.assertNotIn(b"root:", data)
            self.assertNotIn(str(self.work_root).encode(), data)

        # Invalid job configs -> 400 ERR_INVALID_CONFIG.
        bad_jobs = [
            {"mode": "video", "codec": "bad"},
            {"mode": "video", "frameRange": [50, 20]},
            {"mode": "video", "frameRange": [0, 9999]},
            {"mode": "video", "frameRange": [-1, 10]},
            {"mode": "video", "crf": 99},
            {"mode": "video", "frameRange": [0, 10], "scale": "big"},
            {"mode": "video", "frameRange": [0, 10], "muted": "yes"},
            {"mode": "bogus"},
            {"mode": "video", "codec": "h264", "pixelFormat": "not-a-pixfmt"},
        ]
        for body in bad_jobs:
            st, _hdrs, _raw, data = http_request(
                port,
                "POST",
                "/api/jobs",
                body=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 400, f"bad job {body} -> {st}: {data[:200]!r}")
            payload = json.loads(data)
            self.assertFalse(payload.get("ok"))
            self.assertEqual(payload.get("code"), "ERR_INVALID_CONFIG", payload)

        # Nonexistent job -> 404.
        st, _hdrs, _raw, data = http_request(port, "GET", "/api/jobs/doesnotexist")
        self.assertEqual(st, 404)
        self.assertEqual(json.loads(data).get("code"), "ERR_JOB_NOT_FOUND")
        st, _hdrs, _raw, _data = http_request(port, "DELETE", "/api/jobs/doesnotexist")
        self.assertEqual(st, 404)

        # Auth token configured (still bound to 127.0.0.1): bearer required on protected routes.
        tok = "v5-secret-token"
        tsrv, tth, tport = start_server(
            studio_html=STUDIO_DIR / "index.html",
            binary_path=BINARY_PATH,
            specs_dir=SPECS_DIR,
            jobs=2,
            asset_root=self.work_root,
            scenes_dir=self.scenes_dir,
            scene_path=self.scenes_dir / "main.rscene",
            auth_token=tok,
        )
        try:
            st, _h, _r, _d = http_request(tport, "GET", "/api/health")
            self.assertEqual(st, 200)  # liveness always public

            for path in ("/api/timeline", "/api/live-frame?f=0", "/api/jobs/nope"):
                st, hdrs, _r, data = http_request(tport, "GET", path)
                self.assertEqual(st, 401, f"{path} no token -> {st}")
                self.assertEqual(json.loads(data).get("code"), "ERR_AUTH_REQUIRED")
                st, _h2, _r2, data2 = http_request(tport, "GET", path + ("&" if "?" in path else "?") + "token=" + tok)
                self.assertEqual(st, 401, f"{path} ?token= must be ignored -> {st}")
                self.assertEqual(json.loads(data2).get("code"), "ERR_AUTH_REQUIRED")

            st, _h, _r, data = http_request(tport, "GET", "/api/timeline", headers={"Authorization": f"Bearer {tok}"})
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(data)["duration"], 240)

            scene_body = json.dumps({"scene": "CONFIG 64 36 30 10\nBG 0 10 0 0 0 0 0 0\n"}).encode()
            for extra in ("", "?token=" + tok):
                st, _h, _r, data = http_request(
                    tport,
                    "POST",
                    "/api/ir/validate" + extra,
                    body=scene_body,
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 401, f"POST ir/validate {extra} -> {st}")
                self.assertEqual(json.loads(data).get("code"), "ERR_AUTH_REQUIRED")
            st, _h, _r, data = http_request(
                tport,
                "POST",
                "/api/ir/validate",
                body=scene_body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(data)["valid"])

            frame_body = json.dumps({"frame": 0, "w": 64, "h": 36}).encode()
            st, _h, _r, _d = http_request(tport, "POST", "/api/live-frame", body=frame_body, headers={"Content-Type": "application/json"})
            self.assertEqual(st, 401)
            st, _h, _r, data = http_request(
                tport,
                "POST",
                "/api/live-frame",
                body=frame_body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(len(data), 64 * 36 * 3)

            st, _h, _r, data = http_request(tport, "GET", "/api/hmr?token=" + tok)
            self.assertEqual(st, 401)

            # Ticket flow: POST /api/hmr-ticket requires bearer, SSE accepts one-time ticket.
            st, _h, _r, _d = http_request(tport, "POST", "/api/hmr-ticket")
            self.assertEqual(st, 401)
            st, _h, _r, data = http_request(
                tport, "POST", "/api/hmr-ticket", headers={"Authorization": f"Bearer {tok}"}
            )
            self.assertEqual(st, 200)
            ticket = json.loads(data)["ticket"]
            self.assertTrue(ticket)
            status, hdrs, prefix = raw_head(tport, "GET", "/api/hmr?ticket=" + ticket, read_body=True, timeout=1.0)
            self.assertEqual(status, 200, f"ticket SSE status {status}")
            self.assertIn("text/event-stream", hdrs.get("content-type", ""))
            self.assertIn(b"hello", prefix)
            # Ticket is single-use.
            status2, _h2, _p2 = raw_head(tport, "GET", "/api/hmr?ticket=" + ticket, timeout=2.0)
            self.assertEqual(status2, 401)
        finally:
            stop_server(tsrv, tth)

        # Bounded SSE clients: max 2 -> 3rd connection gets 429 ERR_SSE_BUSY.
        ssrv, sth, sport = start_server(
            studio_html=STUDIO_DIR / "index.html",
            binary_path=BINARY_PATH,
            specs_dir=SPECS_DIR,
            jobs=2,
            asset_root=self.work_root,
            scenes_dir=self.scenes_dir,
            scene_path=self.scenes_dir / "main.rscene",
            max_sse_clients=2,
        )
        c1 = c2 = None
        try:
            c1 = SSEClient(sport, "/api/hmr")
            c2 = SSEClient(sport, "/api/hmr")
            self.assertEqual(c1.wait_status(5.0), 200)
            self.assertEqual(c2.wait_status(5.0), 200)
            self.assertIsNotNone(c1.wait_for(lambda e: e["event"] == "hmr" and isinstance(e["json"], dict) and e["json"].get("type") == "hello", 5.0))
            self.assertIsNotNone(c2.wait_for(lambda e: e["event"] == "hmr" and isinstance(e["json"], dict) and e["json"].get("type") == "hello", 5.0))
            st, _h, body = raw_head(sport, "GET", "/api/hmr", read_body=True, timeout=3.0)
            self.assertEqual(st, 429, f"3rd SSE client expected 429, got {st}: {body[:200]!r}")
            self.assertIn(b"ERR_SSE_BUSY", body)
        finally:
            if c1 is not None:
                c1.close()
            if c2 is not None:
                c2.close()
            stop_server(ssrv, sth)

    # ---- 2. Timeline + compositions ----

    def test_02_timeline_and_compositions(self) -> None:
        port = self.port
        st, _h, _r, data = http_request(port, "GET", "/api/timeline")
        self.assertEqual(st, 200)
        tl = json.loads(data)
        self.assertEqual(tl["width"], 1280)
        self.assertEqual(tl["height"], 720)
        self.assertEqual(tl["fps"], 30)
        self.assertEqual(tl["duration"], 240)
        self.assertNotEqual(tl["duration"], 150)
        self.assertEqual(tl["path_rel"], "main.rscene")
        self.assertEqual(tl["scene_sha"], sha256_text(MAIN_SCENE))
        lines = [ln.strip() for ln in MAIN_SCENE.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        self.assertEqual(tl["directives_count"], len(lines))
        self.assertIsInstance(tl["tracks"], list)
        self.assertGreater(len(tl["tracks"]), 0)
        rect_items = []
        saw_caption = False
        saw_audio = False
        for tr in tl["tracks"]:
            self.assertIn("id", tr)
            self.assertIn("kind", tr)
            self.assertIn("label", tr)
            self.assertIn("items", tr)
            for it in tr["items"]:
                self.assertIn("from", it)
                self.assertIn("dur", it)
                self.assertEqual(it["end"], it["from"] + it["dur"])
                self.assertIsInstance(it["line"], int)
                if it["kind"] == "RECT":
                    rect_items.append(it)
                if tr["kind"] == "caption" and it["kind"] == "CAPTION":
                    saw_caption = True
                    self.assertEqual(it["text"], "FIRST CAPTION" if it["from"] == 20 else "SECOND CAPTION")
                if tr["kind"] == "audio" and it["kind"] in ("AUDIO", "SCORE"):
                    saw_audio = True
        self.assertGreaterEqual(len(rect_items), 2)
        self.assertTrue(any(it["from"] == 0 and it["dur"] == 240 and len(it["params"]) == 14 for it in rect_items))
        self.assertTrue(saw_caption)
        self.assertTrue(saw_audio)
        self.assertEqual(len(tl["layers"]), len(lines))
        self.assertTrue(any(l["kind"] == "CONFIG" and l["line"] == 2 for l in tl["layers"]))
        self.assertTrue(any(l["kind"] == "CAPTION" and l.get("text") == "FIRST CAPTION" for l in tl["layers"]))

        # Compositions scan + metadata + no absolute path leak.
        st, _h, _r, data = http_request(port, "GET", "/api/compositions")
        self.assertEqual(st, 200)
        comp_json = json.loads(data)
        comps = {c["path_rel"]: c for c in comp_json["compositions"]}
        self.assertIn("main.rscene", comps)
        self.assertIn("promo/intro.rscene", comps)
        intro = comps["promo/intro.rscene"]
        self.assertEqual(intro["id"], "Intro")
        self.assertEqual(intro["folder"], "Promo")
        self.assertEqual(intro["label"], "Promo Intro")
        self.assertEqual(intro["width"], 640)
        self.assertEqual(intro["height"], 360)
        self.assertEqual(intro["fps"], 30)
        self.assertEqual(intro["duration"], 900)
        self.assertEqual(comps["main.rscene"]["folder"], "Main")
        folder_names = [f["name"] for f in comp_json["folders"]]
        self.assertIn("Promo", folder_names)
        self.assertIn("Main", folder_names)
        promo_folder = next(f for f in comp_json["folders"] if f["name"] == "Promo")
        self.assertTrue(any(c["path_rel"] == "promo/intro.rscene" for c in promo_folder["children"]))
        self.assertNotIn(str(self.work_root), data.decode("utf-8"))
        for comp in comp_json["compositions"]:
            self.assertFalse(comp["path_rel"].startswith("/"))
            self.assertNotIn("..", comp["path_rel"])

        # Load scene switch -> timeline changes (900 not 150), then back.
        st, _h, _r, data = http_request(
            port,
            "POST",
            "/api/load-scene",
            body=json.dumps({"path": "promo/intro.rscene"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        loaded = json.loads(data)
        self.assertEqual(loaded["path_rel"], "promo/intro.rscene")
        self.assertEqual(loaded["duration"], 900)
        st, _h, _r, data = http_request(port, "GET", "/api/timeline")
        tl2 = json.loads(data)
        self.assertEqual(tl2["duration"], 900)
        self.assertEqual(tl2["width"], 640)
        self.assertEqual(tl2["path_rel"], "promo/intro.rscene")
        self.assertNotEqual(tl2["scene_sha"], tl["scene_sha"])
        # intro has no sidecar schema -> default schema source
        st, _h, _r, data = http_request(port, "GET", "/api/props-schema")
        sch = json.loads(data)
        self.assertEqual(sch["source"], "default")
        self.assertEqual(sch["schema"]["type"], "object")

        st, _h, _r, _d = http_request(
            port,
            "POST",
            "/api/load-scene",
            body=json.dumps({"path": "main.rscene"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        st, _h, _r, data = http_request(port, "GET", "/api/timeline")
        self.assertEqual(json.loads(data)["duration"], 240)

        # IR validation dry run.
        st, _h, _r, data = http_request(
            port,
            "POST",
            "/api/ir/validate",
            body=b"CONFIG 320 180 30 60\nBG 0 60 10 20 30 40 50 60\n",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(st, 200)
        res = json.loads(data)
        self.assertTrue(res["valid"])
        self.assertEqual(res["errors"], [])
        st, _h, _r, data = http_request(
            port,
            "POST",
            "/api/ir/validate",
            body=b"CONFIG 320 180 30 60\nBOGUS 1 2 3\n",
            headers={"Content-Type": "text/plain"},
        )
        res2 = json.loads(data)
        self.assertFalse(res2["valid"])
        self.assertEqual(res2["errors"][0]["code"], "ERR_UNKNOWN_DIRECTIVE")
        self.assertEqual(res2["errors"][0]["line"], 2)
        st, _h, _r, data = http_request(
            port,
            "POST",
            "/api/ir/validate",
            body=b"CONFIG 320 180 30 60\nRECT 0 10 1 2\n",
            headers={"Content-Type": "text/plain"},
        )
        res3 = json.loads(data)
        self.assertFalse(res3["valid"])
        self.assertEqual(res3["errors"][0]["code"], "ERR_PARSE_ARGS")

    # ---- 3. Live frame + still benchmark ----

    def _bench_get_live(self, frames, w, h, extra="", timeout=60.0):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        times: list[float] = []
        try:
            for f in frames:
                t0 = time.perf_counter()
                conn.request("GET", f"/api/live-frame?f={f}&w={w}&h={h}&nocache=1{extra}")
                resp = conn.getresponse()
                data = resp.read()
                dt = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(resp.status, 200, data[:200])
                self.assertEqual(len(data), w * h * 3)
                times.append(dt)
        finally:
            conn.close()
        return times

    def _bench_still(self, frames, w, h, timeout=60.0):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        times: list[float] = []
        try:
            for f in frames:
                t0 = time.perf_counter()
                conn.request(
                    "POST",
                    "/api/render-still",
                    body=json.dumps({"frame": f, "width": w, "height": h}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                data = resp.read()
                dt = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(resp.status, 200, data[:200])
                png_w, png_h = parse_png_dims(data)
                self.assertEqual((png_w, png_h), (w, h))
                times.append(dt)
        finally:
            conn.close()
        return times

    def test_03_live_frame_and_render_still(self) -> None:
        port = self.port
        # Basic live frame contract.
        st, hdrs, _raw, data = http_request(port, "GET", "/api/live-frame?f=10&w=640&h=360&nocache=1")
        self.assertEqual(st, 200)
        self.assertEqual(len(data), 640 * 360 * 3)
        self.assertEqual(hdrs.get("x-frame-width"), "640")
        self.assertEqual(hdrs.get("x-frame-height"), "360")
        self.assertEqual(hdrs.get("x-frame-index"), "10")
        self.assertEqual(hdrs.get("x-scene-width"), "1280")
        self.assertEqual(hdrs.get("x-scene-height"), "720")
        self.assertEqual(hdrs.get("x-scene-fps"), "30")
        self.assertEqual(hdrs.get("x-scene-duration"), "240")
        self.assertIn("application/octet-stream", hdrs.get("content-type", ""))
        self.assertNotEqual(hdrs.get("access-control-allow-origin"), "*")
        self.assertIsNotNone(hdrs.get("x-render-ms"))
        # non-blank pixels + moving frame differs
        nonzero = sum(1 for i in range(0, len(data), 3003) if data[i] or data[i + 1] or data[i + 2])
        self.assertGreater(nonzero, 50)
        self.assertLess(min(data), max(data))
        st2, _h2, _r2, data2 = http_request(port, "GET", "/api/live-frame?f=80&w=640&h=360&nocache=1")
        self.assertEqual(st2, 200)
        self.assertEqual(len(data2), 640 * 360 * 3)
        self.assertNotEqual(data, data2, "frames 10 and 80 should differ (animation moves)")

        # Path style endpoint
        st, hdrs, _r, data_path = http_request(port, "GET", "/api/frame/10?w=640&h=360")
        self.assertEqual(st, 200)
        self.assertEqual(len(data_path), 640 * 360 * 3)
        self.assertEqual(hdrs.get("x-frame-index"), "10")
        self.assertEqual(hdrs.get("x-frame-width"), "640")

        # format=png
        st, hdrs, _r, png = http_request(port, "GET", "/api/live-frame?f=10&w=640&h=360&format=png")
        self.assertEqual(st, 200)
        self.assertIn("image/png", hdrs.get("content-type", ""))
        self.assertEqual(parse_png_dims(png), (640, 360))

        # default preview dims for 1280x720 scene = 640x360
        st, hdrs, _r, data_def = http_request(port, "GET", "/api/live-frame?f=10&scene_sha=deadbeef")
        self.assertEqual(st, 200)
        self.assertEqual(len(data_def), 640 * 360 * 3)
        self.assertEqual(hdrs.get("x-frame-width"), "640")
        self.assertEqual(hdrs.get("x-frame-height"), "360")
        self.assertEqual(hdrs.get("x-scene-sha"), sha256_text(MAIN_SCENE))

        # POST /api/live-frame with props override changes text rendering & scene hash
        st, hdrs_props, _r, data_props = http_request(
            port,
            "POST",
            "/api/live-frame",
            body=json.dumps({"frame": 10, "props": {"title": "Hello V5"}, "w": 640, "h": 360, "nocache": True}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(data_props), 640 * 360 * 3)
        self.assertNotEqual(hdrs_props.get("x-scene-sha"), sha256_text(MAIN_SCENE))
        st, _h, _r, data_no_props = http_request(port, "GET", "/api/live-frame?f=10&w=640&h=360&nocache=1")
        self.assertNotEqual(data_props, data_no_props)
        st, _h, _r, data_err = http_request(
            port,
            "POST",
            "/api/live-frame",
            body=json.dumps({"frame": 10, "props": "bad"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 400)
        self.assertEqual(json.loads(data_err).get("code"), "ERR_INVALID_CONFIG")

        # ---- benchmark live-frame uncached distinct frames ----
        load_before = loadavg_text()
        t640 = self._bench_get_live(range(0, 30), 640, 360)
        s640 = sorted(t640)
        med640 = statistics.median(s640)
        p95_640 = percentile(s640, 0.95)
        print(
            f"\n[bench live-frame 640x360] n=30 median={med640:.2f}ms p95={p95_640:.2f}ms "
            f"min={s640[0]:.2f}ms max={s640[-1]:.2f}ms loadavg='{load_before}'"
        )
        self.assertLess(med640, 16.0, f"live-frame 640x360 median {med640:.2f}ms >= 16ms (p95 {p95_640:.2f})")

        t960 = self._bench_get_live(range(40, 50), 960, 540)
        s960 = sorted(t960)
        print(
            f"[bench live-frame 960x540] n=10 median={statistics.median(s960):.2f}ms p95={percentile(s960, 0.95):.2f}ms "
            f"min={s960[0]:.2f}ms max={s960[-1]:.2f}ms loadavg='{loadavg_text()}'"
        )
        t1080 = self._bench_get_live(range(60, 68), 1920, 1080)
        s1080 = sorted(t1080)
        print(
            f"[bench live-frame 1920x1080] n=8 median={statistics.median(s1080):.2f}ms p95={percentile(s1080, 0.95):.2f}ms "
            f"min={s1080[0]:.2f}ms max={s1080[-1]:.2f}ms loadavg='{loadavg_text()}'"
        )
        # Honest native-resolution reference (no proxy) at 640x360.
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        native_ts = []
        try:
            for f in range(0, 6):
                t0 = time.perf_counter()
                conn.request("GET", f"/api/live-frame?f={f}&w=640&h=360&native=1&nocache=1")
                resp = conn.getresponse()
                data = resp.read()
                dt = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(resp.status, 200)
                self.assertEqual(len(data), 640 * 360 * 3)
                native_ts.append(dt)
        finally:
            conn.close()
        print(
            f"[bench live-frame native=1 640x360] n=6 median={statistics.median(sorted(native_ts)):.2f}ms "
            f"p95={percentile(sorted(native_ts), 0.95):.2f}ms loadavg='{loadavg_text()}'"
        )

        # cached repeat request (same connection as browser keep-alive)
        st, hdrs_first, _r, _d = http_request(port, "GET", "/api/live-frame?f=10&w=640&h=360")
        self.assertEqual(st, 200)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        hit_times: list[float] = []
        try:
            for _ in range(10):
                t0 = time.perf_counter()
                conn.request("GET", "/api/live-frame?f=10&w=640&h=360")
                resp = conn.getresponse()
                data = resp.read()
                dt = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(resp.status, 200)
                self.assertEqual(len(data), 640 * 360 * 3)
                self.assertEqual(resp.getheader("X-Frame-Cache"), "hit")
                hit_times.append(dt)
        finally:
            conn.close()
        med_hit = statistics.median(sorted(hit_times))
        print(f"[bench live-frame cache-hit 640x360] n=10 median={med_hit:.2f}ms p95={percentile(sorted(hit_times), 0.95):.2f}ms loadavg='{loadavg_text()}'")
        self.assertLess(med_hit, 3.0, f"cached live-frame median {med_hit:.2f}ms >= 3ms")

        # render-still contract
        st, hdrs, _r, png = http_request(
            port,
            "POST",
            "/api/render-still",
            body=json.dumps({"frame": 10, "width": 640, "height": 360}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertIn("image/png", hdrs.get("content-type", ""))
        self.assertEqual(parse_png_dims(png), (640, 360))
        self.assertIsNotNone(hdrs.get("x-render-ms"))
        self.assertEqual(hdrs.get("x-frame-width"), "640")
        self.assertEqual(hdrs.get("x-frame-height"), "360")

        still_times = self._bench_still(range(0, 20), 640, 360)
        s_still = sorted(still_times)
        med_still = statistics.median(s_still)
        print(
            f"[bench render-still 640x360] n=20 median={med_still:.2f}ms p95={percentile(s_still, 0.95):.2f}ms "
            f"min={s_still[0]:.2f}ms max={s_still[-1]:.2f}ms loadavg='{loadavg_text()}'"
        )
        self.assertLess(med_still, 50.0, f"render-still 640x360 median {med_still:.2f}ms >= 50ms")
        still_1080 = self._bench_still(range(0, 5), 1920, 1080)
        s_s1080 = sorted(still_1080)
        print(
            f"[bench render-still 1920x1080] n=5 median={statistics.median(s_s1080):.2f}ms p95={percentile(s_s1080, 0.95):.2f}ms "
            f"loadavg='{loadavg_text()}'"
        )

        # Audio mix endpoint (WAV from native RENDER audio) for WebAudio scrubbing.
        st, hdrs, _r, wav = http_request(port, "GET", "/api/audio-mix")
        self.assertEqual(st, 200)
        self.assertIn("audio/wav", hdrs.get("content-type", ""))
        self.assertEqual(wav[:4], b"RIFF")
        self.assertEqual(wav[8:12], b"WAVE")
        self.assertGreater(len(wav), 1000)
        st, hdrs2, _r, wav2 = http_request(port, "GET", "/api/audio-mix")
        self.assertEqual(st, 200)
        self.assertEqual(wav2, wav)
        self.assertEqual(hdrs2.get("x-audio-cache"), "hit")

    # ---- 4. Props schema validation ----

    def test_04_props_schema_and_validation(self) -> None:
        port = self.port
        st, _h, _r, data = http_request(port, "GET", "/api/props-schema")
        self.assertEqual(st, 200)
        sch = json.loads(data)
        self.assertEqual(sch["source"], "sidecar")
        self.assertEqual(sch["path_rel"], "main.rscene")
        self.assertIn("title", sch["schema"]["properties"])
        self.assertEqual(sch["defaults"].get("title"), "Studio V5")
        self.assertEqual(sch["defaults"].get("matrix"), [1, 0, 0, 0, 1, 0, 0, 0, 1])

        def validate(props, schema=None):
            body = {"props": props}
            if schema is not None:
                body["schema"] = schema
            st, _h, _r, data = http_request(
                port, "POST", "/api/props/validate", body=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
            )
            self.assertEqual(st, 200)
            return json.loads(data)

        valid_props = {
            "title": "Hello",
            "subtitle": "line1\nline2",
            "accent": "#22d3ee",
            "count": 3,
            "enabled": True,
            "mode": "quality",
            "matrix": list(range(16)),
            "nested": {"opacity": 0.5},
            "tags": ["a", "b"],
        }
        res = validate(valid_props)
        self.assertTrue(res["valid"], res)
        self.assertEqual(res["errors"], [])
        self.assertTrue(validate({"title": "Minimal"})["valid"])

        def paths(res):
            return {e["path"] for e in res["errors"]}

        res = validate({"subtitle": "x"})
        self.assertFalse(res["valid"])
        self.assertIn("/title", paths(res))
        res = validate({"title": "x", "count": 99})
        self.assertIn("/count", paths(res))
        res = validate({"title": "x", "count": -1})
        self.assertIn("/count", paths(res))
        res = validate({"title": "x", "mode": "bogus"})
        self.assertIn("/mode", paths(res))
        res = validate({"title": "x", "accent": "notacolor"})
        self.assertIn("/accent", paths(res))
        self.assertTrue(validate({"title": "x", "accent": "rgb(1, 2, 3)"})["valid"])
        self.assertTrue(validate({"title": "x", "accent": "rebeccapurple"})["valid"])
        res = validate({"title": "x", "matrix": [1, 2, 3, 4]})
        self.assertIn("/matrix", paths(res))
        res = validate({"title": "x", "matrix": [1] * 9})
        self.assertTrue(res["valid"], res)
        res = validate({"title": "x", "nested": {"opacity": 2}})
        self.assertIn("/nested/opacity", paths(res))
        res = validate({"title": "x", "extra": 1})
        self.assertIn("/extra", paths(res))
        res = validate({"title": "x", "tags": [""]})
        self.assertIn("/tags/0", paths(res))
        res = validate({"title": "x", "tags": ["a", "b", "c", "d", "e"]})
        self.assertIn("/tags", paths(res))

        # anyOf / oneOf recursive semantics
        combo_schema = {
            "type": "object",
            "properties": {
                "val": {"anyOf": [{"type": "integer", "minimum": 5}, {"type": "string", "enum": ["ok"]}]},
                "choice": {"oneOf": [{"type": "number"}, {"type": "integer"}]},
            },
        }
        self.assertTrue(validate({"val": "ok", "choice": 2.5}, schema=combo_schema)["valid"])
        res = validate({"val": 3, "choice": "text"}, schema=combo_schema)
        self.assertFalse(res["valid"])
        self.assertIn("/val", paths(res))
        res = validate({"val": "ok", "choice": 1}, schema=combo_schema)
        self.assertFalse(res["valid"])
        self.assertIn("/choice", paths(res))
        res = validate({"val": "ok", "choice": 1.5}, schema=combo_schema)
        self.assertTrue(res["valid"], res)

    # ---- 5. HMR SSE ----

    def test_05_hmr_sse(self) -> None:
        port = self.port
        sse = SSEClient(port, "/api/hmr")
        try:
            self.assertEqual(sse.wait_status(5.0), 200)
            hello = sse.wait_for(lambda e: e["event"] == "hmr" and isinstance(e["json"], dict) and e["json"].get("type") == "hello", timeout=5.0)
            self.assertIsNotNone(hello, f"no hello event: {sse.events!r}")

            original = self.main_path.read_text(encoding="utf-8")
            modified = original.replace("BAR 40 160 640 520 480 16", "BAR 40 160 640 520 486 16")
            self.assertNotEqual(original, modified)
            new_sha = sha256_text(modified)
            t_write = time.time()
            self.main_path.write_text(modified, encoding="utf-8")
            ev = sse.wait_for(
                lambda e: e["event"] == "hmr" and isinstance(e["json"], dict)
                and e["json"].get("type") == "scene-changed"
                and e["json"].get("path_rel") == "main.rscene"
                and e["json"].get("sha") == new_sha,
                timeout=2.5,
            )
            t_recv = time.time()
            self.assertIsNotNone(ev, f"no scene-changed event; events={sse.events!r}")
            latency_ms = (t_recv - t_write) * 1000.0
            print(f"\n[HMR file-watch] scene-changed latency={latency_ms:.1f}ms loadavg='{loadavg_text()}'")
            self.assertLess(latency_ms, 1000.0, f"HMR latency {latency_ms:.1f}ms >= 1000ms")
            st, _h, _r, data = http_request(port, "GET", "/api/timeline")
            tl = json.loads(data)
            self.assertEqual(tl["scene_sha"], new_sha)
            bar_item = next(it for tr in tl["tracks"] for it in tr["items"] if it["kind"] == "BAR")
            self.assertEqual(bar_item["params"][4], 486)

            # POST /api/scene save -> immediate HMR event, restores original content.
            t_post = time.time()
            st, _h, _r, data = http_request(
                port,
                "POST",
                "/api/scene",
                body=json.dumps({"scene": original, "path": "main.rscene"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200, data[:200])
            res = json.loads(data)
            self.assertTrue(res.get("ok"))
            self.assertTrue(res.get("saved"))
            self.assertEqual(res["scene_sha"], sha256_text(original))
            orig_sha = sha256_text(original)
            ev2 = sse.wait_for(
                lambda e: e["event"] == "hmr" and isinstance(e["json"], dict)
                and e["json"].get("type") == "scene-changed"
                and e["json"].get("sha") == orig_sha,
                timeout=2.0,
            )
            t_recv2 = time.time()
            self.assertIsNotNone(ev2, f"no immediate HMR event for POST /api/scene; events={sse.events!r}")
            save_latency_ms = (t_recv2 - t_post) * 1000.0
            print(f"[HMR save-notify] scene-changed latency={save_latency_ms:.1f}ms loadavg='{loadavg_text()}'")
            self.assertLess(save_latency_ms, 1000.0, f"HMR save latency {save_latency_ms:.1f}ms >= 1000ms")
            self.assertEqual(self.main_path.read_text(encoding="utf-8"), original)
            st, _h, _r, data = http_request(port, "GET", "/api/timeline")
            self.assertEqual(json.loads(data)["scene_sha"], orig_sha)
        finally:
            sse.close()
            # Ensure original scene is restored even on failure.
            try:
                if self.main_path.read_text(encoding="utf-8") != MAIN_SCENE:
                    self.main_path.write_text(MAIN_SCENE, encoding="utf-8")
            except OSError:
                pass
        # Server thread survives HMR and health still responds.
        st, _h, _r, _d = http_request(port, "GET", "/api/health")
        self.assertEqual(st, 200)

    # ---- 6. Jobs API + SSE + cancel + busy limit ----

    def _job_get(self, job_id: str) -> dict:
        st, _h, _r, data = http_request(self.port, "GET", f"/api/jobs/{job_id}")
        self.assertEqual(st, 200, data[:200])
        return json.loads(data)

    def _wait_job_status(self, job_id: str, statuses: tuple[str, ...], timeout: float = 30.0) -> dict:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self._job_get(job_id)
            if last.get("status") in statuses:
                return last
            time.sleep(0.05)
        self.fail(f"job {job_id} did not reach {statuses}; last={last}")

    def _find_leaked_procs(self) -> list[str]:
        proc = subprocess.run(["ps", "-eo", "pid,ppid,args"], capture_output=True, text=True, check=False)
        leaks = []
        for line in proc.stdout.splitlines():
            if "ps -eo" in line:
                continue
            if ("remotion-rattle" in line or "ffmpeg" in line) and (
                "studio_v5_jobs_" in line or str(self.work_root) in line
            ):
                leaks.append(line.strip())
        return leaks

    def test_06_jobs_api_sse_and_cancel(self) -> None:
        port = self.port
        # Ensure main scene active.
        st, _h, _r, _d = http_request(port, "POST", "/api/load-scene", body=json.dumps({"path": "main.rscene"}).encode(), headers={"Content-Type": "application/json"})
        self.assertEqual(st, 200)

        # ---- small H.264 video job ----
        job_body = {
            "mode": "video",
            "codec": "h264",
            "crf": 28,
            "frameRange": [0, 16],
            "scale": 0.5,
            "muted": True,
            "pixelFormat": "yuv420p",
        }
        st, _h, _r, data = http_request(port, "POST", "/api/jobs", body=json.dumps(job_body).encode(), headers={"Content-Type": "application/json"})
        self.assertEqual(st, 202, data[:300])
        created = json.loads(data)
        self.assertIn("job_id", created)
        self.assertEqual(created.get("status"), "queued")
        job_id = created["job_id"]

        sse = SSEClient(port, f"/api/jobs/{job_id}/events")
        try:
            self.assertEqual(sse.wait_status(5.0), 200)
            done_ev = sse.wait_for(
                lambda e: isinstance(e["json"], dict) and e["json"].get("type") in ("done", "error", "cancelled"),
                timeout=120.0,
            )
            self.assertIsNotNone(done_ev, f"no terminal job event; events={sse.events[-5:]!r}")
            events = list(sse.events)
        finally:
            sse.close()
        prog_events = [e["json"] for e in events if isinstance(e["json"], dict) and e["json"].get("type") == "progress"]
        self.assertGreater(len(prog_events), 0, "expected progress events")
        rendered_seq = [int(pe["progress"]["rendered"]) for pe in prog_events]
        self.assertEqual(rendered_seq, sorted(rendered_seq), f"progress went backwards: {rendered_seq}")
        self.assertTrue(any(r == 16 for r in rendered_seq), rendered_seq)
        self.assertEqual(done_ev["json"].get("type"), "done", done_ev)
        self.assertEqual(done_ev["json"]["progress"]["percent"], 100.0)

        state = self._job_get(job_id)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["progress"]["rendered"], 16)
        self.assertEqual(state["progress"]["total"], 16)
        self.assertEqual(state["progress"]["percent"], 100.0)
        self.assertFalse(state["cancelled"])
        self.assertIsNone(state["error"])
        self.assertEqual(state["output_url"], f"/api/jobs/{job_id}/output")

        st, hdrs, _r, mp4 = http_request(port, "GET", state["output_url"])
        self.assertEqual(st, 200, mp4[:200])
        self.assertIn("video/mp4", hdrs.get("content-type", ""))
        self.assertGreater(len(mp4), 1000)
        self.assertIn(b"ftyp", mp4[:32])
        mp4_path = self.work_root / "out_video.mp4"
        mp4_path.write_bytes(mp4)
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-count_frames",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=nb_read_frames,width,height",
                "-of",
                "json",
                str(mp4_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        streams = json.loads(probe.stdout)["streams"]
        self.assertEqual(int(streams[0]["nb_read_frames"]), 16)
        self.assertEqual(int(streams[0]["width"]), 640)
        self.assertEqual(int(streams[0]["height"]), 360)

        # ---- still job ----
        st, _h, _r, data = http_request(
            port,
            "POST",
            "/api/jobs",
            body=json.dumps({"mode": "still", "frame": 12, "scale": 0.5}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 202, data[:300])
        still_id = json.loads(data)["job_id"]
        still_state = self._wait_job_status(still_id, ("done", "error", "cancelled"), timeout=30.0)
        self.assertEqual(still_state["status"], "done", still_state)
        self.assertEqual(still_state["progress"]["percent"], 100.0)
        self.assertEqual(still_state["output_url"], f"/api/jobs/{still_id}/output")
        st, hdrs, _r, png = http_request(port, "GET", still_state["output_url"])
        self.assertEqual(st, 200)
        self.assertIn("image/png", hdrs.get("content-type", ""))
        self.assertEqual(parse_png_dims(png), (640, 360))

        # ---- slow scene cancel + busy capacity ----
        st, _h, _r, _d = http_request(port, "POST", "/api/load-scene", body=json.dumps({"path": "slow.rscene"}).encode(), headers={"Content-Type": "application/json"})
        self.assertEqual(st, 200)
        try:
            slow_body = {
                "mode": "video",
                "codec": "h264",
                "crf": 30,
                "frameRange": [0, 240],
                "scale": 1,
                "muted": True,
            }
            st, _h, _r, data = http_request(port, "POST", "/api/jobs", body=json.dumps(slow_body).encode(), headers={"Content-Type": "application/json"})
            self.assertEqual(st, 202, data[:300])
            cancel_id = json.loads(data)["job_id"]
            csse = SSEClient(port, f"/api/jobs/{cancel_id}/events")
            try:
                self.assertEqual(csse.wait_status(5.0), 200)
                prog2 = csse.wait_for(
                    lambda e: isinstance(e["json"], dict)
                    and e["json"].get("type") == "progress"
                    and int(e["json"]["progress"]["rendered"]) >= 2,
                    timeout=30.0,
                )
                self.assertIsNotNone(prog2, f"slow job never reached rendered>=2: {csse.events[-4:]!r}")
                st, _h, _r, _d = http_request(port, "DELETE", f"/api/jobs/{cancel_id}")
                self.assertEqual(st, 200)
                cancelled_state = self._wait_job_status(cancel_id, ("cancelled",), timeout=10.0)
                self.assertTrue(cancelled_state["cancelled"])
                self.assertEqual(cancelled_state["status"], "cancelled")
                terr = csse.wait_for(
                    lambda e: isinstance(e["json"], dict) and e["json"].get("type") == "cancelled",
                    timeout=10.0,
                )
                self.assertIsNotNone(terr, f"no cancelled SSE terminal event; events={csse.events[-4:]!r}")
                self.assertTrue(terr["json"].get("cancelled"))
            finally:
                csse.close()
            st, _h, _r, data = http_request(port, "GET", f"/api/jobs/{cancel_id}/output")
            self.assertIn(st, (404, 409), f"cancelled output should not be served as success (got {st}: {data[:120]!r})")

            # Wait briefly for process reaping and verify zero orphan job processes.
            deadline = time.time() + 3.0
            leaks = self._find_leaked_procs()
            while leaks and time.time() < deadline:
                time.sleep(0.1)
                leaks = self._find_leaked_procs()
            self.assertEqual(leaks, [], f"orphan job processes after cancel: {leaks}")

            # Busy limit: active + MAX_QUEUED_JOBS capacity, then 429 ERR_RENDER_BUSY.
            accepted: list[str] = []
            total_capacity = v5_jobs.MAX_ACTIVE_JOBS + v5_jobs.MAX_QUEUED_JOBS
            for _ in range(total_capacity):
                st, _h, _r, data = http_request(
                    port, "POST", "/api/jobs", body=json.dumps(slow_body).encode(), headers={"Content-Type": "application/json"}, timeout=10.0
                )
                self.assertEqual(st, 202, f"capacity submit failed at {len(accepted)}: {st} {data[:200]!r}")
                accepted.append(json.loads(data)["job_id"])
            st, hdrs, _r, data = http_request(
                port, "POST", "/api/jobs", body=json.dumps(slow_body).encode(), headers={"Content-Type": "application/json"}, timeout=10.0
            )
            self.assertEqual(st, 429, f"expected 429 when saturated, got {st}: {data[:200]!r}")
            payload = json.loads(data)
            self.assertEqual(payload.get("code"), "ERR_RENDER_BUSY")
            self.assertIsNotNone(hdrs.get("retry-after"))

            # Cancel every job and confirm all reach cancelled and no processes remain.
            for jid in accepted:
                st, _h, _r, _d = http_request(port, "DELETE", f"/api/jobs/{jid}", timeout=10.0)
                self.assertEqual(st, 200)
            deadline = time.time() + 15.0
            pending = list(accepted)
            while pending and time.time() < deadline:
                still_pending = []
                for jid in pending:
                    jstate = self._job_get(jid)
                    if jstate["status"] not in ("cancelled", "error", "done") or jstate["status"] != "cancelled":
                        still_pending.append(jid)
                pending = still_pending
                if pending:
                    time.sleep(0.1)
            if pending:
                details = {jid: self._job_get(jid) for jid in pending}
                self.fail(f"jobs not cancelled in time: {details}")
            deadline = time.time() + 4.0
            leaks = self._find_leaked_procs()
            while leaks and time.time() < deadline:
                time.sleep(0.1)
                leaks = self._find_leaked_procs()
            self.assertEqual(leaks, [], f"orphan processes after busy cancel: {leaks}")
        finally:
            st, _h, _r, _d = http_request(port, "POST", "/api/load-scene", body=json.dumps({"path": "main.rscene"}).encode(), headers={"Content-Type": "application/json"})
            self.assertEqual(st, 200)

    # ---- 7. Static frontend integrity ----

    def test_07_frontend_static_integrity(self) -> None:
        before_hash = hashlib.sha256(INDEX_HTML_PATH.read_bytes()).hexdigest()
        proc1 = subprocess.run([sys.executable, str(BUILD_STUDIO_PATH)], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(proc1.returncode, 0, proc1.stderr[-1000:])
        hash1 = hashlib.sha256(INDEX_HTML_PATH.read_bytes()).hexdigest()
        proc2 = subprocess.run([sys.executable, str(BUILD_STUDIO_PATH)], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(proc2.returncode, 0, proc2.stderr[-1000:])
        hash2 = hashlib.sha256(INDEX_HTML_PATH.read_bytes()).hexdigest()
        self.assertEqual(hash1, hash2, "build-studio.py is not idempotent (shape differs between runs)")
        if hash1 != before_hash:
            print(f"\n[rebuild] index.html regenerated from build inputs ({before_hash[:12]} -> {hash1[:12]})")

        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        required_ids = [
            "studio-live-canvas",
            "render-modal",
            "props-inspector",
            "composition-switcher",
            "timeline-lanes",
            "timeline-zoom",
            "v5-duration-label",
            "studio-video",
            "btn-open-render",
            "render-start",
            "render-end",
            "render-start-btn",
            "render-cancel-btn",
            "render-download",
            "command-palette",
            "shortcuts-modal",
            "props-validation-summary",
            "v5-in-readout",
            "v5-out-readout",
            "btn-checker",
            "btn-hand",
            "btn-fit",
            "tc-total",
        ]
        for ident in required_ids:
            self.assertIn(f'id="{ident}"', html, f"missing id={ident} in studio/index.html")
        for fn in ("requestLiveFrame", "renderPropsInspector", "connectHmr", "startRenderJob", "playbackTick", "__STUDIO_V5__", "applyCanvasTransform", "validatePropsServer"):
            self.assertIn(fn, html, f"missing JS function {fn} in studio/index.html")
        self.assertNotIn("__V5_", html, "unreplaced v5 template placeholder token remains in index.html")

        scripts = re.findall(r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        self.assertGreaterEqual(len(scripts), 2, f"expected legacy + v5 inline scripts, found {len(scripts)}")
        check_dir = self.work_root / "js_check"
        check_dir.mkdir(parents=True, exist_ok=True)
        for idx, body in enumerate(scripts):
            js_path = check_dir / f"script_{idx}.js"
            js_path.write_text(body, encoding="utf-8")
            chk = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(chk.returncode, 0, f"node --check failed for inline script #{idx}:\n{chk.stderr[-1500:]}")
        print(f"\n[node --check] validated {len(scripts)} inline script blocks")

    # ---- 8. Real Chrome smoke via Playwright ----

    def test_08_browser_smoke_playwright(self) -> None:
        # Make sure active scene is main and no jobs are pending.
        st, _h, _r, _d = http_request(self.port, "POST", "/api/load-scene", body=json.dumps({"path": "main.rscene"}).encode(), headers={"Content-Type": "application/json"})
        self.assertEqual(st, 200)
        from playwright.sync_api import sync_playwright

        out_dir = Path("/tmp/studio_v5_out")
        out_dir.mkdir(parents=True, exist_ok=True)
        shot_path = out_dir / "studio_v5_screenshot_fixed.png"
        page_errors: list[str] = []
        console_errors: list[str] = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path="/usr/bin/google-chrome",
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--autoplay-policy=no-user-gesture-required"],
            )
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.set_default_timeout(20000)
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.goto(f"http://127.0.0.1:{self.port}/", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => window.__STUDIO_V5__ && window.__STUDIO_V5__.getState().online && window.__STUDIO_V5__.getState().lastRenderedFrame >= 0",
                    timeout=20000,
                )
                # Canvas receives non-blank pixels with variance.
                stats = page.wait_for_function(
                    """() => {
                      const c = document.getElementById('studio-live-canvas');
                      if (!c || !c.width || !c.height) return false;
                      try {
                        const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                        let nz = 0, sum = 0, sum2 = 0, n = 0;
                        const step = Math.max(4, Math.floor(d.length / 3000 / 4) * 4);
                        for (let i = 0; i < d.length; i += step) {
                          const v = d[i] + d[i + 1] + d[i + 2];
                          if (v > 0) nz++;
                          sum += v; sum2 += v * v; n++;
                        }
                        if (n === 0) return false;
                        const mean = sum / n;
                        const variance = sum2 / n - mean * mean;
                        if (nz > 20 && variance > 10) return { nz: nz, mean: mean, variance: variance, w: c.width, h: c.height };
                        return false;
                      } catch (e) { return false; }
                    }""",
                    timeout=20000,
                )
                self.assertTrue(stats, "live canvas never painted non-blank pixels")

                # ---- Regression 1: legacy transport bar tracks active scene duration/fps ----
                transport_text = page.locator(".timecode-box").inner_text()
                m_tr = re.search(r"FRAME\s+(\d+)\s*/\s*(\d+)", transport_text)
                self.assertIsNotNone(m_tr, f"transport frame text not found: {transport_text!r}")
                self.assertEqual(int(m_tr.group(2)), 240, f"transport total frames wrong: {transport_text!r}")
                self.assertNotIn("/ 150", transport_text)
                self.assertNotEqual(int(m_tr.group(2)), 150)
                self.assertIn("00:08.00", transport_text, f"transport total clock wrong: {transport_text!r}")
                clock_tot = re.search(r"/\s*(\d{2}:\d{2}\.\d{2})\s*$", transport_text.strip())
                self.assertIsNotNone(clock_tot, transport_text)
                self.assertEqual(clock_tot.group(1), "00:08.00")
                self.assertEqual(page.locator("#tc-total").inner_text().strip(), "240")
                self.assertIn("/ 240", page.locator("#hud-frame").inner_text())
                # Stale legacy <video> metadata/time events must not clobber live-mode transport labels.
                page.evaluate(
                    """() => {
                      const v = document.getElementById('studio-video');
                      if (!v) return;
                      try { v.currentTime = 2.0; } catch (e) {}
                      v.dispatchEvent(new Event('loadedmetadata'));
                      v.dispatchEvent(new Event('durationchange'));
                      v.dispatchEvent(new Event('timeupdate'));
                      v.dispatchEvent(new Event('seeked'));
                      v.dispatchEvent(new Event('play'));
                      v.dispatchEvent(new Event('pause'));
                    }"""
                )
                page.wait_for_timeout(120)
                transport_after_events = page.locator(".timecode-box").inner_text()
                self.assertIn("/ 240", transport_after_events)
                self.assertNotIn("/ 150", transport_after_events)
                self.assertIn("00:08.00", transport_after_events)
                self.assertIn("/ 240", page.locator("#hud-frame").inner_text())

                # ---- Regression 2: clean initial props load has zero validation errors ----
                page.wait_for_selector('#props-inspector [data-prop-path="/title"]', timeout=10000)
                page.wait_for_function("() => window.__STUDIO_V5__.getState().propsValidationCount >= 1", timeout=10000)
                init_props_state = page.evaluate("window.__STUDIO_V5__.getState()")
                self.assertTrue(init_props_state["propsValid"], init_props_state["propsErrors"])
                self.assertEqual(len(init_props_state["propsErrors"]), 0)
                self.assertEqual(page.locator("#props-validation-summary").inner_text().strip(), "valid")
                self.assertEqual(page.locator(".ps-error").count(), 0)
                st_pv, _h_pv, _r_pv, data_pv = http_request(
                    self.port,
                    "POST",
                    "/api/props/validate",
                    body=json.dumps({"props": init_props_state["currentProps"]}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st_pv, 200)
                pv = json.loads(data_pv)
                self.assertTrue(pv["valid"], pv)
                self.assertEqual(pv["errors"], [])

                # Dynamic timeline tracks + duration label = 240 (not hardcoded 150).
                self.assertGreater(page.locator("[data-track-id]").count(), 0)
                dur_text = page.locator("#v5-duration-label").inner_text()
                self.assertIn("240", dur_text)
                self.assertNotIn("150", dur_text)
                self.assertGreaterEqual(page.locator(".v5-clip").count(), 10)
                # Timeline zoom increases scrollWidth.
                sw_before = page.evaluate("document.getElementById('timeline-lanes').scrollWidth")
                page.evaluate(
                    """() => {
                      const s = document.getElementById('timeline-zoom');
                      s.value = '12';
                      s.dispatchEvent(new Event('input', { bubbles: true }));
                    }"""
                )
                page.wait_for_timeout(150)
                sw_after = page.evaluate("document.getElementById('timeline-lanes').scrollWidth")
                self.assertGreater(sw_after, sw_before, f"timeline zoom did not grow scrollWidth ({sw_before} -> {sw_after})")
                page.evaluate(
                    """() => {
                      const s = document.getElementById('timeline-zoom');
                      s.value = '4';
                      s.dispatchEvent(new Event('input', { bubbles: true }));
                    }"""
                )

                # Keyboard: ArrowRight advances frame & live canvas, I sets in-point, O sets out-point.
                page.evaluate("if (document.activeElement) document.activeElement.blur()")
                start_frame = page.evaluate("window.__STUDIO_V5__.getState().currentFrame")
                page.keyboard.press("ArrowRight")
                page.wait_for_function(
                    f"() => window.__STUDIO_V5__.getState().currentFrame === {start_frame + 1}", timeout=5000
                )
                page.wait_for_function(
                    f"() => window.__STUDIO_V5__.getState().lastRenderedFrame === {start_frame + 1}", timeout=10000
                )
                transport_step = page.locator(".timecode-box").inner_text()
                m_step = re.search(r"FRAME\s+(\d+)\s*/\s*(\d+)", transport_step)
                self.assertIsNotNone(m_step, transport_step)
                self.assertEqual(int(m_step.group(1)), start_frame + 1)
                self.assertEqual(int(m_step.group(2)), 240)
                self.assertNotIn("/ 150", transport_step)
                cur_sec = (start_frame + 1) / 30.0
                exp_cur = f"{int(cur_sec // 60):02d}:{int(cur_sec % 60):02d}.{int((cur_sec - int(cur_sec)) * 100 + 1e-4):02d}"
                self.assertIn(exp_cur + " / 00:08.00", transport_step)
                page.keyboard.press("i")
                page.wait_for_function(
                    f"() => window.__STUDIO_V5__.getState().inPoint === {start_frame + 1}", timeout=3000
                )
                self.assertEqual(page.locator("#v5-in-readout").inner_text().strip(), f"I {start_frame + 1}")
                self.assertTrue(page.locator("#v5-workarea-in").is_visible())
                page.keyboard.press("o")
                page.wait_for_timeout(100)
                st_after = page.evaluate("window.__STUDIO_V5__.getState()")
                self.assertIsNotNone(st_after["outPoint"])
                self.assertGreater(st_after["outPoint"], st_after["inPoint"])
                self.assertTrue(page.locator("#v5-workarea-out").is_visible())

                # Shortcut help modal (?), command palette (Ctrl+K), marker (Ctrl+M), Space play/pause.
                page.keyboard.press("?")
                page.wait_for_timeout(120)
                self.assertTrue(page.locator("#shortcuts-modal").is_visible())
                page.keyboard.press("Escape")
                page.wait_for_timeout(100)
                self.assertFalse(page.locator("#shortcuts-modal").is_visible())
                page.keyboard.press("Control+k")
                page.wait_for_timeout(120)
                self.assertTrue(page.locator("#command-palette").is_visible())
                page.keyboard.press("Escape")
                page.wait_for_timeout(100)
                self.assertFalse(page.locator("#command-palette").is_visible())
                page.keyboard.press("Control+m")
                page.wait_for_timeout(120)
                self.assertGreaterEqual(page.evaluate("window.__STUDIO_V5__.getState().markers.length"), 1)
                self.assertGreaterEqual(page.locator(".v5-marker").count(), 1)
                page.keyboard.press("Space")
                page.wait_for_function("() => window.__STUDIO_V5__.getState().playing === true", timeout=5000)
                page.wait_for_timeout(350)
                page.keyboard.press("Space")
                page.wait_for_function("() => window.__STUDIO_V5__.getState().playing === false", timeout=5000)

                # Render modal: open -> fields -> start -> progress -> done -> download -> close.
                page.click("#btn-open-render")
                self.assertTrue(page.locator("#render-modal").is_visible())
                page.fill("#render-start", "0")
                page.fill("#render-end", "8")
                page.select_option("#render-scale", "0.5")
                page.check("#render-muted")
                page.click("#render-start-btn")
                page.wait_for_function(
                    """() => {
                      const link = document.getElementById('render-download');
                      const pc = document.getElementById('render-percent');
                      return (link && !link.hidden && (link.getAttribute('href') || '').indexOf('/api/jobs/') === 0)
                        || (pc && pc.textContent.trim() === '100%');
                    }""",
                    timeout=90000,
                )
                page.wait_for_function(
                    """() => {
                      const link = document.getElementById('render-download');
                      return link && !link.hidden && (link.getAttribute('href') || '').indexOf('/api/jobs/') === 0;
                    }""",
                    timeout=20000,
                )
                dl_text = page.locator("#render-download").inner_text()
                self.assertIn("Download", dl_text)
                self.assertEqual(page.locator("#render-percent").inner_text().strip(), "100%")
                page.click("#render-close-btn")
                self.assertFalse(page.locator("#render-modal").is_visible())

                # Props inspector recursive controls from schema.
                page.wait_for_selector('#props-inspector [data-prop-path="/title"]', timeout=10000)
                self.assertGreaterEqual(page.locator('#props-inspector input[type="color"]').count(), 1)
                self.assertEqual(page.locator('#props-inspector .ps-matrix input').count(), 9)
                self.assertGreaterEqual(page.locator('#props-inspector input[type="checkbox"]').count(), 1)
                self.assertGreaterEqual(page.locator('#props-inspector select').count(), 1)
                self.assertGreaterEqual(page.locator('#props-inspector textarea').count(), 1)
                prev_preview = page.evaluate("window.__STUDIO_V5__.getState().propsPreviewCount")
                page.fill('#props-inspector [data-prop-path="/title"]', "Hello V5")
                page.wait_for_function(
                    f"() => window.__STUDIO_V5__.getState().propsPreviewCount >= {prev_preview + 1}",
                    timeout=10000,
                )
                page.wait_for_function(
                    "() => window.__STUDIO_V5__.getState().propsValidationCount >= 1", timeout=5000
                )
                prop_state = page.evaluate("window.__STUDIO_V5__.getState()")
                self.assertEqual(prop_state["currentProps"]["title"], "Hello V5")
                self.assertTrue(prop_state["propsValid"])
                self.assertEqual(len(prop_state["propsErrors"]), 0)
                # Invalid edit shows inline validation error without page errors.
                page.fill('#props-inspector [data-prop-path="/count"]', "99")
                page.wait_for_function("() => window.__STUDIO_V5__.getState().propsValid === false", timeout=5000)
                self.assertGreaterEqual(page.locator(".ps-error").count(), 1)
                bad_state = page.evaluate("window.__STUDIO_V5__.getState()")
                self.assertFalse(bad_state["propsValid"])
                self.assertGreaterEqual(len(bad_state["propsErrors"]), 1)
                badge_bad = page.locator("#props-validation-summary").inner_text().strip()
                self.assertEqual(badge_bad, f"{len(bad_state['propsErrors'])} error(s)")
                st_bv, _h_bv, _r_bv, data_bv = http_request(
                    self.port,
                    "POST",
                    "/api/props/validate",
                    body=json.dumps({"props": bad_state["currentProps"]}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st_bv, 200)
                bad_pv = json.loads(data_bv)
                self.assertFalse(bad_pv["valid"])
                self.assertEqual(len(bad_pv["errors"]), len(bad_state["propsErrors"]))
                # Restore valid values -> badge/errors return to 0 and server agrees.
                prev_val_count = page.evaluate("window.__STUDIO_V5__.getState().propsValidationCount")
                page.fill('#props-inspector [data-prop-path="/count"]', "4")
                page.fill('#props-inspector [data-prop-path="/title"]', "Studio V5")
                page.wait_for_function(
                    f"""() => {{
                      const s = window.__STUDIO_V5__.getState();
                      return s.propsValid === true && s.propsErrors.length === 0 && s.propsValidationCount > {prev_val_count};
                    }}""",
                    timeout=8000,
                )
                restored_state = page.evaluate("window.__STUDIO_V5__.getState()")
                self.assertTrue(restored_state["propsValid"])
                self.assertEqual(len(restored_state["propsErrors"]), 0)
                self.assertEqual(page.locator(".ps-error").count(), 0)
                self.assertEqual(page.locator("#props-validation-summary").inner_text().strip(), "valid")
                st_rv, _h_rv, _r_rv, data_rv = http_request(
                    self.port,
                    "POST",
                    "/api/props/validate",
                    body=json.dumps({"props": restored_state["currentProps"]}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st_rv, 200)
                rv = json.loads(data_rv)
                self.assertTrue(rv["valid"], rv)
                self.assertEqual(rv["errors"], [])

                # Close any modals, verify clean state, take full screenshot.
                page.keyboard.press("Escape")
                page.wait_for_timeout(350)
                final_transport = page.locator(".timecode-box").inner_text()
                self.assertIn("/ 240", final_transport)
                self.assertIn("00:08.00", final_transport)
                self.assertNotIn("/ 150", final_transport)
                self.assertEqual(page.locator("#props-validation-summary").inner_text().strip(), "valid")
                self.assertEqual(page.locator(".ps-error").count(), 0)
                page.screenshot(path=str(shot_path), full_page=True)
                self.assertTrue(shot_path.is_file() and shot_path.stat().st_size > 10000)
                print(f"\n[screenshot] {shot_path} ({shot_path.stat().st_size} bytes)")
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
        self.assertEqual(page_errors, [], f"uncaught page errors: {page_errors}")
        if console_errors:
            print(f"[browser console errors] {console_errors[:5]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
