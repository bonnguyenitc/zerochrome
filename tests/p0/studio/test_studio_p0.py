#!/usr/bin/env python3
"""P0 Studio v5 directive sync + server security hardening tests.

Run on the remote devbox from the repo root:
    python3 tests/p0/studio/test_studio_p0.py -v

Uses real StudioServer instances bound on 127.0.0.1 with ephemeral port 0 and
mock render-scene.sh / render-video.sh scripts in /tmp (no native binary needed).
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
STUDIO_DIR = REPO_ROOT / "studio"
SERVER_PATH = STUDIO_DIR / "server.py"
BUILD_STUDIO_PATH = STUDIO_DIR / "build-studio.py"
INDEX_HTML_PATH = STUDIO_DIR / "index.html"

V5_DIRECTIVES = (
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
)
ALL_DIRECTIVES = frozenset(
    {
        "RSCENE",
        "RENDER",
        "CONFIG",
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
        *V5_DIRECTIVES,
    }
)
MEDIA_DIRECTIVES = frozenset({"IMG", "IMG_MASK", "VIDEO", "SPRITE", "AUDIO_FILE"})

SMALL_SCENE = "CONFIG 64 36 30 10\nBG 0 10 0 0 0 0 0 0\n"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


studio_server = load_module("studio_server_p0", SERVER_PATH)


def write_mock_scene_script(directory: Path, *, name: str, log_name: str, sleep_sec: float = 0.0) -> tuple[Path, Path]:
    log_path = directory / log_name
    script = directory / name
    body = f"""#!/usr/bin/env bash
set -euo pipefail
printf 'CALL %s\\n' "$*" >> {shlex.quote(str(log_path))}
scene="$1"
out="$2"
shift 2
while [[ $# -gt 0 ]]; do
  case "$1" in
    --jobs|--bin|--asset-root)
      if [[ $# -ge 2 ]]; then shift 2; else shift; fi
      ;;
    --jobs=*|--bin=*|--asset-root=*)
      shift
      ;;
    *)
      shift
      ;;
  esac
done
if grep -q '/etc/passwd' "$scene"; then
  echo '{{"level":"error","code":"ERR_PATH_ESCAPE","line":2,"col":1,"message":"path escapes asset root"}}' >&2
  exit 4
fi
sleep {sleep_sec}
mkdir -p "$out"
size=$(stat -c%s "$scene")
printf 'MOCKMP4:%s' "$size" > "$out/scene.mp4"
"""
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    return script, log_path


def write_mock_video_script(directory: Path, *, name: str, log_name: str) -> tuple[Path, Path]:
    log_path = directory / log_name
    script = directory / name
    body = f"""#!/usr/bin/env bash
set -euo pipefail
printf 'VCALL %s\\n' "$*" >> {shlex.quote(str(log_path))}
props=""
pos=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --props)
      props="$2"
      shift 2
      ;;
    --jobs|--asset-root)
      shift 2
      ;;
    --props=*|--jobs=*|--asset-root=*)
      shift
      ;;
    *)
      pos+=("$1")
      shift
      ;;
  esac
done
out=""
if [[ ${{#pos[@]}} -ge 2 ]]; then
  out="${{pos[1]}}"
elif [[ ${{#pos[@]}} -ge 1 ]]; then
  out="${{pos[0]}}"
fi
mkdir -p "$out"
printf 'MOCKVIDEO:%s' "$props" > "$out/remotion-rattle.mp4"
"""
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    return script, log_path


def http_request(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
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


def raw_http(port: int, payload: bytes, timeout: float = 10.0) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(payload)
        sock.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)


class StudioP0Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="studio-p0-")
        self.tmpdir = Path(self._tmp.name)
        self.bin_path = self.tmpdir / "remotion-rattle"
        self.bin_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.bin_path.chmod(0o755)
        self._servers: list[tuple[object, threading.Thread, int]] = []
        self._idx = 0

    def tearDown(self) -> None:
        for srv, thread, _port in self._servers:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
            thread.join(timeout=5.0)
            self.assertFalse(thread.is_alive(), "server serve_forever thread did not stop")
        self._servers.clear()
        self._tmp.cleanup()

    def start_server(self, *, scene_script: Path | None = None, video_script: Path | None = None, **kwargs):
        self._idx += 1
        if scene_script is None:
            scene_script, log_path = write_mock_scene_script(
                self.tmpdir,
                name=f"mock-render-scene-{self._idx}.sh",
                log_name=f"scene-calls-{self._idx}.log",
            )
        else:
            log_path = self.tmpdir / f"scene-calls-explicit-{self._idx}.log"
        if video_script is None:
            video_script, video_log = write_mock_video_script(
                self.tmpdir,
                name=f"mock-render-video-{self._idx}.sh",
                log_name=f"video-calls-{self._idx}.log",
            )
        else:
            video_log = self.tmpdir / f"video-calls-explicit-{self._idx}.log"
        server_kwargs = dict(
            studio_html=STUDIO_DIR / "index.html",
            binary_path=self.bin_path,
            specs_dir=REPO_ROOT / "specs" / "src",
            jobs=1,
            render_scene_script=scene_script,
            render_video_script=video_script,
        )
        server_kwargs.update(kwargs)
        srv = studio_server.StudioServer(("127.0.0.1", 0), **server_kwargs)
        thread = threading.Thread(
            target=srv.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        thread.start()
        port = srv.server_address[1]
        self._servers.append((srv, thread, port))
        return srv, port, log_path, video_log

    # ---- 1. parse_scene_config unclamped ----

    def test_01_parse_scene_config_unclamped_and_v5_constants(self) -> None:
        self.assertEqual(studio_server.parse_scene_config("CONFIG 3840 2160 120 900"), (3840, 2160, 120, 900))
        self.assertEqual(studio_server.parse_scene_config("CONFIG 1080 1920 30 1200"), (1080, 1920, 30, 1200))
        self.assertEqual(studio_server.parse_scene_config("CONFIG 1 1 1 1"), (1, 1, 1, 1))
        self.assertEqual(studio_server.parse_scene_config("RSCENE\nBG 0 10 1 2 3 4 5 6\n"), (640, 360, 30, 120))
        self.assertEqual(studio_server.parse_scene_config("CONFIG abc 2160 120 900"), (640, 2160, 120, 900))

        self.assertEqual(len(studio_server.KNOWN_DIRECTIVES), 33)
        self.assertEqual(set(studio_server.KNOWN_DIRECTIVES), set(ALL_DIRECTIVES))
        self.assertEqual(len(studio_server.CONTENT_DIRECTIVES), 30)
        self.assertEqual(set(studio_server.MEDIA_PATH_DIRECTIVES), set(MEDIA_DIRECTIVES))
        for d in V5_DIRECTIVES:
            self.assertIn(d, studio_server.KNOWN_DIRECTIVES)
            self.assertIn(d, studio_server.CONTENT_DIRECTIVES)

        summary = studio_server.validate_or_classify_scene("RSCENE\nCONFIG 1080 1920 30 1200\nBG 0 10 1 2 3 4 5 6\n")
        self.assertEqual(summary["width"], 1080)
        self.assertEqual(summary["height"], 1920)
        self.assertEqual(summary["unknown"], [])
        self.assertEqual(summary["layers"], 1)

    # ---- 2. CORS hardening ----

    def test_02_cors_hardening(self) -> None:
        _srv, port, log_path, _vlog = self.start_server()
        allowed = f"http://127.0.0.1:{port}"
        evil = "https://evil.example"

        st, hdrs, _raw, data = http_request(port, "GET", "/api/health")
        self.assertEqual(st, 200)
        self.assertNotEqual(hdrs.get("access-control-allow-origin"), "*")
        self.assertIn(hdrs.get("access-control-allow-origin"), (None, allowed))
        health = json.loads(data)
        self.assertEqual(health["version"], "5.0")
        self.assertEqual(health["directives"], 33)
        self.assertEqual(health["content_directives"], 30)
        self.assertEqual(health["max_body_bytes"], studio_server.DEFAULT_MAX_BODY_BYTES)
        self.assertEqual(studio_server.DEFAULT_MAX_BODY_BYTES, 16 * 1024 * 1024)

        st, hdrs, _raw, _data = http_request(port, "GET", "/")
        self.assertEqual(st, 200)
        self.assertNotEqual(hdrs.get("access-control-allow-origin"), "*")

        st, hdrs, _raw, _data = http_request(port, "GET", "/", headers={"Origin": evil})
        self.assertEqual(st, 200)
        acao = hdrs.get("access-control-allow-origin")
        self.assertNotEqual(acao, "*")
        self.assertNotEqual(acao, evil)

        # OPTIONS preflight from disallowed origin -> 403.
        st, hdrs, _raw, data = http_request(
            port,
            "OPTIONS",
            "/api/render-scene",
            headers={"Origin": evil, "Access-Control-Request-Method": "POST"},
        )
        self.assertEqual(st, 403)
        self.assertNotEqual(hdrs.get("access-control-allow-origin"), "*")
        self.assertEqual(json.loads(data)["code"], "ERR_CORS_ORIGIN")

        # OPTIONS preflight from allowed origin -> 204 and exact origin echoed.
        st, hdrs, _raw, _data = http_request(
            port,
            "OPTIONS",
            "/api/render-scene",
            headers={"Origin": allowed, "Access-Control-Request-Method": "POST"},
        )
        self.assertEqual(st, 204)
        self.assertEqual(hdrs.get("access-control-allow-origin"), allowed)
        self.assertIn("origin", hdrs.get("vary", "").lower())
        self.assertIn("authorization", hdrs.get("access-control-allow-headers", "").lower())

        # POST from disallowed origin -> 403 and mock render never invoked.
        st, hdrs, _raw, data = http_request(
            port,
            "POST",
            "/api/render-scene",
            body=SMALL_SCENE.encode(),
            headers={"Origin": evil, "Content-Type": "text/plain"},
        )
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(data)["code"], "ERR_CORS_ORIGIN")
        self.assertFalse(log_path.exists(), "render-scene.sh must not be invoked for disallowed origin")

        # POST from allowed origin -> 200, exact origin echoed.
        st, hdrs, _raw, data = http_request(
            port,
            "POST",
            "/api/render-scene",
            body=SMALL_SCENE.encode(),
            headers={"Origin": allowed, "Content-Type": "text/plain"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("access-control-allow-origin"), allowed)
        self.assertIn("origin", hdrs.get("vary", "").lower())
        self.assertTrue(data.startswith(b"MOCKMP4:"))
        self.assertTrue(log_path.exists(), "mock render-scene.sh should have been invoked")

        # Explicit --allow-origin addition keeps loopback and echoes the new origin.
        _srv2, port2, _log2, _vlog2 = self.start_server(allow_origins=["https://app.example"])
        st, hdrs, _raw, _data = http_request(
            port2, "GET", "/api/health", headers={"Origin": "https://app.example"}
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("access-control-allow-origin"), "https://app.example")
        st, hdrs, _raw, data = http_request(
            port2,
            "POST",
            "/api/render-scene",
            body=SMALL_SCENE.encode(),
            headers={"Origin": "https://other.example", "Content-Type": "text/plain"},
        )
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(data)["code"], "ERR_CORS_ORIGIN")

    # ---- 3. Auth bearer token + non-loopback refusal ----

    def test_03_auth_token_and_non_loopback_refusal(self) -> None:
        _srv, port, log_path, _vlog = self.start_server(auth_token="secret123")
        allowed = f"http://127.0.0.1:{port}"

        # Health is public for liveness.
        st, _hdrs, _raw, _data = http_request(port, "GET", "/api/health")
        self.assertEqual(st, 200)

        # Loopback GET / is allowed without token.
        st, _hdrs, _raw, _data = http_request(port, "GET", "/")
        self.assertEqual(st, 200)

        # POST without token -> 401.
        st, _hdrs, _raw, data = http_request(
            port,
            "POST",
            "/api/render-scene",
            body=SMALL_SCENE.encode(),
            headers={"Origin": allowed, "Content-Type": "text/plain"},
        )
        self.assertEqual(st, 401)
        self.assertEqual(json.loads(data)["code"], "ERR_AUTH_REQUIRED")
        self.assertFalse(log_path.exists())

        # POST with wrong token -> 401.
        st, _hdrs, _raw, data = http_request(
            port,
            "POST",
            "/api/render-scene",
            body=SMALL_SCENE.encode(),
            headers={"Origin": allowed, "Content-Type": "text/plain", "Authorization": "Bearer wrong-token"},
        )
        self.assertEqual(st, 401)
        self.assertEqual(json.loads(data)["code"], "ERR_AUTH_REQUIRED")
        self.assertFalse(log_path.exists())

        # POST with correct token -> 200 and mock ran.
        st, _hdrs, _raw, data = http_request(
            port,
            "POST",
            "/api/render-scene",
            body=SMALL_SCENE.encode(),
            headers={"Origin": allowed, "Content-Type": "text/plain", "Authorization": "Bearer secret123"},
        )
        self.assertEqual(st, 200)
        self.assertTrue(data.startswith(b"MOCKMP4:"))
        self.assertTrue(log_path.exists())

        # Non-loopback bind without token refuses to start before serving.
        env = {k: v for k, v in os.environ.items() if k != "REMOTION_STUDIO_TOKEN"}
        proc = subprocess.run(
            [
                sys.executable,
                str(SERVER_PATH),
                "--host",
                "0.0.0.0",
                "--port",
                "0",
                "--bin",
                str(self.bin_path),
                "--studio",
                str(STUDIO_DIR / "index.html"),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0, f"non-loopback server should refuse without token: {proc.stdout} {proc.stderr}")
        combined = (proc.stderr + proc.stdout).lower()
        self.assertIn("auth", combined)
        self.assertIn("token", combined)

    # ---- 4. Body limits and large scenes ----

    def test_04_body_limits_and_large_scene(self) -> None:
        _srv, port, log_path, _vlog = self.start_server()
        allowed = f"http://127.0.0.1:{port}"

        # 40 KiB .rscene (well above old 16 KiB cap, under 16 MiB default) is accepted intact.
        lines = ["CONFIG 320 180 30 60"]
        while len("\n".join(lines)) < 42000:
            lines.append("# " + "x" * 80)
        big_body = ("\n".join(lines) + "\n").encode("utf-8")
        self.assertGreater(len(big_body), 40960)
        self.assertLess(len(big_body), 16 * 1024 * 1024)

        st, _hdrs, _raw, data = http_request(
            port,
            "POST",
            "/api/render-scene",
            body=big_body,
            headers={"Origin": allowed, "Content-Type": "text/plain"},
        )
        self.assertEqual(st, 200, f"expected 200 for 40KiB body, got {st}: {data[:200]!r}")
        self.assertEqual(data, b"MOCKMP4:" + str(len(big_body)).encode("ascii"))
        self.assertTrue(log_path.exists())

        # Server with a small max_body_bytes -> 413 with structured code and no render.
        _srv2, port2, log2, _vlog2 = self.start_server(max_body_bytes=4096)
        oversized = b"#" * 8192
        st, _hdrs, _raw, data = http_request(
            port2,
            "POST",
            "/api/render-scene",
            body=oversized,
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(st, 413)
        payload = json.loads(data)
        self.assertEqual(payload["code"], "ERR_BODY_TOO_LARGE")
        self.assertEqual(payload["limit"], 4096)
        self.assertFalse(log2.exists(), "mock must not be invoked for oversized body")

        # Malformed / negative Content-Length -> 400.
        for bad_cl in ("abc", "-5"):
            raw = raw_http(
                port2,
                (
                    "POST /api/render-scene HTTP/1.1\r\n"
                    "Host: 127.0.0.1\r\n"
                    f"Content-Length: {bad_cl}\r\n"
                    "\r\n"
                ).encode("ascii"),
            )
            first_line = raw.split(b"\r\n", 1)[0]
            self.assertIn(b" 400 ", first_line, f"bad Content-Length {bad_cl!r} -> {first_line!r}")

        # Truncated body -> 400.
        trunc = raw_http(
            port2,
            (
                "POST /api/render-scene HTTP/1.1\r\n"
                "Host: 127.0.0.1\r\n"
                "Content-Length: 100\r\n"
                "\r\n"
                "CONFIG 64"
            ).encode("ascii"),
        )
        self.assertIn(b" 400 ", trunc.split(b"\r\n", 1)[0])
        self.assertFalse(log2.exists())

    # ---- 5. Render concurrency limit ----

    def test_05_render_concurrency_limit(self) -> None:
        scene_script, log_path = write_mock_scene_script(
            self.tmpdir,
            name="mock-scene-slow.sh",
            log_name="scene-slow.log",
            sleep_sec=1.0,
        )
        _srv, port, _unused_log, _vlog = self.start_server(
            scene_script=scene_script,
            max_concurrent_renders=1,
        )
        allowed = f"http://127.0.0.1:{port}"
        barrier = threading.Barrier(2)
        results: list[tuple[int, dict[str, str], bytes]] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                barrier.wait(timeout=5)
                st, hdrs, _raw, data = http_request(
                    port,
                    "POST",
                    "/api/render-scene",
                    body=SMALL_SCENE.encode(),
                    headers={"Origin": allowed, "Content-Type": "text/plain"},
                    timeout=20,
                )
                results.append((st, hdrs, data))
            except BaseException as exc:  # pragma: no cover - surfaced by assertion below
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        statuses = sorted(r[0] for r in results)
        self.assertEqual(statuses, [200, 429], f"expected one 200 and one 429, got {statuses}")
        busy = [r for r in results if r[0] == 429][0]
        self.assertEqual(json.loads(busy[2])["code"], "ERR_RENDER_BUSY")
        self.assertIsNotNone(busy[1].get("retry-after"))
        ok = [r for r in results if r[0] == 200][0]
        self.assertTrue(ok[2].startswith(b"MOCKMP4:"))
        self.assertTrue(log_path.exists())

    # ---- 6. v5 directives in build-studio.py + index.html, path escape, headers, asset-root ----

    def test_06_v5_directives_build_studio_and_index_html(self) -> None:
        build_mod = load_module("studio_build_studio_p0", BUILD_STUDIO_PATH)
        self.assertEqual(set(build_mod.KNOWN_DIRECTIVES), set(ALL_DIRECTIVES))
        self.assertEqual(len(build_mod.KNOWN_DIRECTIVES), 33)
        self.assertEqual(len(build_mod.CONTENT_DIRECTIVES), 30)
        self.assertEqual(set(build_mod.MEDIA_PATH_DIRECTIVES), set(MEDIA_DIRECTIVES))
        for d in V5_DIRECTIVES:
            self.assertIn(d, build_mod.KNOWN_DIRECTIVES)
            self.assertIn(d, build_mod.CONTENT_DIRECTIVES)
        for d in MEDIA_DIRECTIVES:
            self.assertIn(d, build_mod.MEDIA_PATH_DIRECTIVES)

        scene = "\n".join(
            [
                "RSCENE",
                "CONFIG 1080 1920 30 1200",
                'SPRITE 0 30 100 100 64 64 0 255 255 0 0 0 0 "/tmp/a.ppm"',
                "FADE 0 30 0 0 0 255 255 1",
                "GRAIN 0 30 12",
                "MESH_BG 0 30 10 20 30 40 50",
                "ORB 0 30 100 100 20 20 10 10 1 2 3 4 5 6",
                "HEX_RADAR 0 30 100 100 20",
                "WAVEFORM 0 30 10 10 100 40 200",
                "RAIN 0 30 100 100 50",
                "SPARKLE 0 30 255 255",
                "SCORE 0 60 120 60",
                'VIDEO 0 30 0 0 640 360 0 255 0 0 0 0 "/tmp/a.mp4"',
                'IMG 0 10 0 0 64 36 0 255 0 "/tmp/a.ppm"',
                'IMG_MASK 0 10 0 0 64 36 0 255 0 1 "/tmp/a.ppm"',
                'AUDIO_FILE 0 10 0 100 50 "/tmp/a.wav"',
            ]
        )
        summary = build_mod.classify_scene_directives(scene)
        self.assertEqual(summary["unknown"], [], f"v5 directives misclassified as unknown: {summary['unknown']}")
        for d in V5_DIRECTIVES:
            self.assertIn(d, summary["known"])
        for d in ("VIDEO", "SPRITE", "IMG", "IMG_MASK", "AUDIO_FILE"):
            self.assertIn(d, summary["media"])
        self.assertEqual(summary["width"], 1080)
        self.assertEqual(summary["height"], 1920)

        self.assertEqual(build_mod.parse_rscene_config("CONFIG 3840 2160 120 900"), (3840, 2160, 120, 900))
        self.assertEqual(build_mod.parse_rscene_config("CONFIG 1080 1920 30 1200"), (1080, 1920, 30, 1200))

        html_text = INDEX_HTML_PATH.read_text(encoding="utf-8")
        for d in V5_DIRECTIVES:
            self.assertIn(d, html_text, f"{d} missing from studio/index.html")
            self.assertIn(f"{d}: true", html_text, f"{d} not in KNOWN_DSL_CMDS in studio/index.html")
        self.assertNotIn("Math.min(640,", html_text)
        self.assertNotIn("Math.min(360,", html_text)
        self.assertIn("MEDIA_DSL_CMDS", html_text)
        self.assertIn("DSL_CMD_CATEGORIES", html_text)

    def test_07_path_escape_structured_error_and_headers_asset_root(self) -> None:
        _srv, port, log_path, _vlog = self.start_server()
        evil_scene = 'CONFIG 64 36 30 10\nIMG 0 10 0 0 64 36 0 255 0 "/etc/passwd"\n'
        st, _hdrs, _raw, data = http_request(
            port,
            "POST",
            "/api/render-scene",
            body=evil_scene.encode("utf-8"),
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(st, 400)
        payload = json.loads(data)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], "ERR_PATH_ESCAPE")
        self.assertEqual(payload["line"], 2)
        self.assertTrue(log_path.exists(), "mock render did run and exited 4 with NDJSON error")

        # Unclamped scene config headers + default asset root forwarded to render-scene.sh.
        _srv2, port2, log2, _vlog2 = self.start_server()
        scene2 = "CONFIG 1080 1920 30 1200\nBG 0 10 0 0 0 0 0 0\n"
        st, hdrs, _raw, data = http_request(
            port2,
            "POST",
            "/api/render-scene",
            body=scene2.encode("utf-8"),
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("x-scene-width"), "1080")
        self.assertEqual(hdrs.get("x-scene-height"), "1920")
        self.assertEqual(hdrs.get("x-scene-fps"), "30")
        self.assertEqual(hdrs.get("x-scene-duration"), "1200")
        logged = log2.read_text(encoding="utf-8")
        self.assertIn("--asset-root", logged)
        self.assertIn(str(REPO_ROOT), logged)

        # asset_root=None omits --asset-root for mock scripts / older pipelines.
        _srv3, port3, log3, _vlog3 = self.start_server(asset_root=None)
        st, _hdrs, _raw, _data = http_request(
            port3,
            "POST",
            "/api/render-scene",
            body=SMALL_SCENE.encode("utf-8"),
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(st, 200)
        self.assertNotIn("--asset-root", log3.read_text(encoding="utf-8"))

    def test_08_render_props_headers(self) -> None:
        _srv, port, _log, vlog = self.start_server()
        body = json.dumps({"width": 1280, "height": 720, "fps": 60, "duration": 300, "title": "p0"}).encode(
            "utf-8"
        )
        st, hdrs, _raw, data = http_request(
            port,
            "POST",
            "/api/render-props",
            body=body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertTrue(data.startswith(b"MOCKVIDEO:"))
        self.assertEqual(hdrs.get("x-scene-width"), "1280")
        self.assertEqual(hdrs.get("x-scene-height"), "720")
        self.assertEqual(hdrs.get("x-scene-fps"), "60")
        self.assertEqual(hdrs.get("x-scene-duration"), "300")
        self.assertTrue(vlog.exists())

    def test_09_server_shutdown_closes_port(self) -> None:
        srv, port, _log, _vlog = self.start_server()
        st, _hdrs, _raw, _data = http_request(port, "GET", "/api/health")
        self.assertEqual(st, 200)
        entry_idx = next(i for i, entry in enumerate(self._servers) if entry[0] is srv)
        thread = self._servers[entry_idx][1]
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5.0)
        self.assertFalse(thread.is_alive(), "serve_forever thread did not exit")
        del self._servers[entry_idx]  # tearDown should not double-close
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(2.0)
        try:
            rc = sock.connect_ex(("127.0.0.1", port))
        finally:
            sock.close()
        self.assertNotEqual(rc, 0, "server socket should be closed after shutdown()/server_close()")


if __name__ == "__main__":
    unittest.main(verbosity=2)
