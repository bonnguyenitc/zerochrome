#!/usr/bin/env python3
"""Studio v6 comprehensive verification suite (Strike H).

Tests:
  1. Health & v6 capability advertisement (preserving v5 version contract)
  2. Live GPU / CPU preview backend toggle (/api/preview, /api/frame, /api/live-frame)
     with X-Render-Backend + X-Render-Ms + clean GPU->CPU fallback
  3. Real-time 8ms AVX2 audio beat timeline (/api/audio/analyze & /api/audio/telemetry)
     on flagship eleven_v3_score.wav (~124 BPM lock in <50ms HTTP round-trip)
  4. AI Video Director endpoints (/api/director/check-layout & /api/director/audit)
     on real flagship assets (eleven_v3_p13.rscene & eleven_v3_p13.mp4)
  5. Closed-loop HTTP self-healing (/api/director/self-heal) proving score jump
  6. Strict path-confinement security (400/403 ERR_PATH_ESCAPE), CORS, and Auth
     across all new Studio v6 endpoints
  7. End-to-end Playwright browser verification of Studio v6 frontend controls
     (GPU toggle, Beat-Grid & Energy Overlay, AI Director Drawer & Safe-Margin Overlay)
     + proof artifacts in /home/antigravity/eleven-v3-rattle/p13_flagship/strike_h_demo/
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
STUDIO_DIR = REPO_ROOT / "studio"
SERVER_PATH = STUDIO_DIR / "server.py"
BINARY_PATH = REPO_ROOT / "build" / "remotion-rattle"
SPECS_DIR = REPO_ROOT / "specs" / "src"

FLAGSHIP_ROOT = Path("/home/antigravity/eleven-v3-rattle/p13_flagship")
FLAGSHIP_WAV = FLAGSHIP_ROOT / "strike_e_demo" / "eleven_v3_score.wav"
FLAGSHIP_RSCENE = FLAGSHIP_ROOT / "eleven_v3_p13.rscene"
FLAGSHIP_MP4 = FLAGSHIP_ROOT / "eleven_v3_p13.mp4"
DEFECTIVE_RSCENE = FLAGSHIP_ROOT / "strike_f_demo" / "defective_before.rscene"
DEMO_OUT_DIR = FLAGSHIP_ROOT / "strike_h_demo"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


studio_server = load_module("studio_server_v6", SERVER_PATH)
v6_backend = sys.modules["v6_backend"]


def parse_png_dims(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"invalid PNG signature: {data[:16]!r}"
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
    timeout: float = 120.0,
) -> tuple[int, dict[str, str], bytes, float]:
    t0 = time.perf_counter()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        lower = {k.lower(): v for k, v in resp.getheaders()}
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return resp.status, lower, data, elapsed_ms
    finally:
        conn.close()


def start_server(**kwargs) -> tuple[Any, threading.Thread, int]:
    srv = studio_server.StudioServer(("127.0.0.1", 0), **kwargs)
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    th.start()
    return srv, th, srv.server_address[1]


def stop_server(srv: Any, th: threading.Thread) -> None:
    try:
        srv.shutdown()
    except Exception:
        pass
    try:
        srv.server_close()
    except Exception:
        pass
    th.join(timeout=5.0)


class StudioV6Tests(unittest.TestCase):
    server: Any
    thread: threading.Thread
    port: int
    metrics: dict[str, Any] = {}
    outside_secret: Path
    symlink_escape: Path

    @classmethod
    def setUpClass(cls) -> None:
        DEMO_OUT_DIR.mkdir(parents=True, exist_ok=True)
        cls.metrics = {"suite": "Studio v6 (Strike H)", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

        cls.outside_secret = Path(f"/tmp/studio_v6_outside_secret_{os.getpid()}.wav")
        cls.outside_secret.write_text("TOP_SECRET_V6_DO_NOT_LEAK", encoding="utf-8")

        # Create a temporary symlink inside DEMO_OUT_DIR pointing outside the workspace jail
        cls.symlink_escape = DEMO_OUT_DIR / f"_tmp_escape_symlink_{os.getpid()}.wav"
        try:
            if cls.symlink_escape.exists() or cls.symlink_escape.is_symlink():
                cls.symlink_escape.unlink()
            cls.symlink_escape.symlink_to(cls.outside_secret)
        except OSError:
            pass

        studio_server.StudioRequestHandler.log_message = lambda self, fmt, *args: None  # type: ignore[assignment]

        cls.server, cls.thread, cls.port = start_server(
            studio_html=STUDIO_DIR / "index.html",
            binary_path=BINARY_PATH,
            specs_dir=SPECS_DIR,
            jobs=4,
            asset_root=FLAGSHIP_ROOT,
            scenes_dir=FLAGSHIP_ROOT,
            scene_path=FLAGSHIP_RSCENE,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            stop_server(cls.server, cls.thread)
        finally:
            for p in (cls.symlink_escape, cls.outside_secret):
                try:
                    if p.exists() or p.is_symlink():
                        p.unlink()
                except OSError:
                    pass
            try:
                report_path = DEMO_OUT_DIR / "studio_v6_verification_report.json"
                report_path.write_text(json.dumps(cls.metrics, indent=2), encoding="utf-8")
            except OSError:
                pass

    def test_01_health_and_v6_status(self) -> None:
        st, _h, data, ms = http_request(self.port, "GET", "/api/health")
        self.assertEqual(st, 200)
        health = json.loads(data)
        self.assertTrue(health["ok"])
        self.assertEqual(health["version"], "5.0")  # P0 contract preserved
        self.assertTrue(health["studio_v6"])
        self.assertIn("gpu_preview", health["v6_features"])
        self.assertIn("avx2_audio_sync", health["v6_features"])
        self.assertIn("ai_video_director", health["v6_features"])

        st2, _h2, data2, ms2 = http_request(self.port, "GET", "/api/director/status")
        self.assertEqual(st2, 200)
        status = json.loads(data2)
        self.assertTrue(status["ok"])
        self.assertTrue(status["gpu_available"])
        self.metrics["health"] = {"http_ms": round(ms, 2), "status_ms": round(ms2, 2), "gpu_available": status["gpu_available"]}

    def test_02_gpu_and_cpu_preview_toggle(self) -> None:
        # 1. GET /api/preview?backend=gpu returns valid PNG with X-Render-Backend: gpu
        st, hdrs, data, ms_cold = http_request(self.port, "GET", "/api/preview?f=30&backend=gpu&nocache=1")
        self.assertEqual(st, 200, f"gpu preview failed: {data[:300]!r}")
        self.assertEqual(hdrs.get("content-type"), "image/png")
        self.assertEqual(hdrs.get("x-render-backend"), "gpu")
        self.assertIsNotNone(hdrs.get("x-render-ms"))
        self.assertIsNotNone(hdrs.get("x-gpu-ms"))
        w, h = parse_png_dims(data)
        self.assertEqual((w, h), (640, 360))
        (DEMO_OUT_DIR / "gpu_preview_f30.png").write_bytes(data)

        # Warm GPU render (different frame, nocache=1)
        st_w, hdrs_w, data_w, ms_warm = http_request(self.port, "GET", "/api/preview?f=60&backend=gpu&nocache=1")
        self.assertEqual(st_w, 200)
        self.assertEqual(hdrs_w.get("x-render-backend"), "gpu")
        self.assertEqual(parse_png_dims(data_w), (640, 360))

        # 2. GET /api/frame/45?backend=gpu&format=png
        st_f, hdrs_f, data_f, ms_frame = http_request(self.port, "GET", "/api/frame/45?backend=gpu&format=png")
        self.assertEqual(st_f, 200)
        self.assertEqual(hdrs_f.get("x-render-backend"), "gpu")
        self.assertEqual(parse_png_dims(data_f), (640, 360))

        # 3. GET /api/live-frame?f=30&backend=gpu returns raw RGB24
        st_r, hdrs_r, data_r, _ms_raw = http_request(self.port, "GET", "/api/live-frame?f=30&backend=gpu")
        self.assertEqual(st_r, 200)
        self.assertEqual(hdrs_r.get("x-render-backend"), "gpu")
        self.assertEqual(len(data_r), 640 * 360 * 3)

        # 4. GET /api/preview?backend=cpu returns valid PNG with X-Render-Backend: cpu
        st_c, hdrs_c, data_c, ms_cpu = http_request(self.port, "GET", "/api/preview?f=30&backend=cpu&nocache=1")
        self.assertEqual(st_c, 200)
        self.assertEqual(hdrs_c.get("content-type"), "image/png")
        self.assertEqual(hdrs_c.get("x-render-backend"), "cpu")
        self.assertEqual(parse_png_dims(data_c), (640, 360))

        # 5. Clean GPU -> CPU fallback when GPU unavailable
        orig_avail = v6_backend._GPU_AVAILABLE
        try:
            v6_backend._GPU_AVAILABLE = False
            st_fb, hdrs_fb, data_fb, _ms_fb = http_request(self.port, "GET", "/api/preview?f=30&backend=gpu&nocache=1")
            self.assertEqual(st_fb, 200)
            self.assertEqual(hdrs_fb.get("x-render-backend"), "cpu")
            self.assertEqual(hdrs_fb.get("x-render-fallback"), "gpu->cpu")
            self.assertEqual(parse_png_dims(data_fb), (640, 360))
        finally:
            v6_backend._GPU_AVAILABLE = orig_avail

        self.metrics["preview_backend"] = {
            "gpu_cold_http_ms": round(ms_cold, 2),
            "gpu_warm_http_ms": round(ms_warm, 2),
            "gpu_kernel_ms": float(hdrs_w.get("x-gpu-ms", "0")),
            "gpu_frame_route_ms": round(ms_frame, 2),
            "cpu_http_ms": round(ms_cpu, 2),
            "fallback_verified": True,
            "gpu_png_bytes": len(data),
        }

    def test_03_avx2_audio_beat_timeline(self) -> None:
        self.assertTrue(FLAGSHIP_WAV.is_file(), f"missing flagship WAV: {FLAGSHIP_WAV}")
        payload = json.dumps({"path": str(FLAGSHIP_WAV), "fps": 30.0, "use_cache": False}).encode("utf-8")
        st, hdrs, data, cold_http_ms = http_request(
            self.port,
            "POST",
            "/api/audio/analyze",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200, f"audio analyze failed: {data[:300]!r}")
        res = json.loads(data)
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["bpm"], 120.0)
        self.assertLessEqual(res["bpm"], 128.0)
        self.assertGreater(res["bpm_confidence"], 0.3)
        self.assertLess(res["integrated_lufs"], 0.0)
        self.assertGreaterEqual(res["num_beats"], 20)
        self.assertGreaterEqual(res["num_kicks"], 10)
        self.assertLess(res["analysis_ms"], 20.0, f"native AVX2 analysis too slow: {res['analysis_ms']}ms")
        self.assertLess(cold_http_ms, 50.0, f"cold HTTP audio analyze exceeded 50ms: {cold_http_ms:.2f}ms")

        # Validate 4-band energies, beat/kick markers, and waveform envelope
        for band in ("sub_bass", "low_mid", "vocal_mid", "presence_air"):
            self.assertIn(band, res["bands"])
            self.assertEqual(len(res["bands"][band]), res["num_frames"])
        self.assertIn("waveform", res)
        self.assertEqual(len(res["waveform"]["min"]), res["num_frames"])
        self.assertEqual(len(res["waveform"]["max"]), res["num_frames"])
        self.assertEqual(len(res["beat_frames"]), res["num_beats"])
        self.assertEqual(len(res["kick_frames"]), res["num_kicks"])
        self.assertGreater(len(res["frames"]), 100)
        self.assertIn("sub_bass", res["frames"][0])
        self.assertIn("presence_air", res["frames"][0])

        # Warm cached calls (median HTTP latency)
        warm_times: list[float] = []
        payload_warm = json.dumps({"path": str(FLAGSHIP_WAV), "fps": 30.0, "use_cache": True}).encode("utf-8")
        for _ in range(5):
            st_w, _h_w, data_w, ms_w = http_request(
                self.port,
                "POST",
                "/api/audio/analyze",
                body=payload_warm,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_w, 200)
            self.assertEqual(json.loads(data_w)["bpm"], res["bpm"])
            warm_times.append(ms_w)

        # GET /api/audio/telemetry returns the active loaded telemetry
        st_t, _h_t, data_t, tel_ms = http_request(self.port, "GET", "/api/audio/telemetry")
        self.assertEqual(st_t, 200)
        tel = json.loads(data_t)
        self.assertTrue(tel["ok"])
        self.assertTrue(tel["loaded"])
        self.assertEqual(tel["bpm"], res["bpm"])

        self.metrics["audio_sync"] = {
            "bpm": res["bpm"],
            "bpm_confidence": res["bpm_confidence"],
            "integrated_lufs": res["integrated_lufs"],
            "simd": res["simd"],
            "num_frames": res["num_frames"],
            "num_beats": res["num_beats"],
            "num_kicks": res["num_kicks"],
            "native_avx2_ms": res["analysis_ms"],
            "cold_http_ms": round(cold_http_ms, 2),
            "warm_http_median_ms": round(statistics.median(warm_times), 2),
            "telemetry_get_ms": round(tel_ms, 2),
        }

    def test_04_director_check_layout_and_audit_flagship(self) -> None:
        # 1. Layout check on flagship .rscene
        body_lay = json.dumps({"path": "eleven_v3_p13.rscene", "frame": 45}).encode("utf-8")
        st_l, _h_l, data_l, ms_l = http_request(
            self.port,
            "POST",
            "/api/director/check-layout",
            body=body_lay,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_l, 200, f"check-layout failed: {data_l[:300]!r}")
        lay = json.loads(data_l)
        self.assertTrue(lay["ok"])
        self.assertEqual(lay["width"], 1280)
        self.assertEqual(lay["height"], 720)
        self.assertEqual(lay["safe_rect"], [64.0, 36.0, 1216.0, 684.0])
        self.assertIsInstance(lay["layout_score"], (int, float))
        self.assertIsInstance(lay["elements_at_frame"], list)

        # 2. Full perceptual + WCAG + layout + EBU R128 audit on flagship mp4 + rscene
        body_aud = json.dumps(
            {
                "video_path": "eleven_v3_p13.mp4",
                "rscene_path": "eleven_v3_p13.rscene",
                "max_frames": 18,
                "scale_width": 640,
            }
        ).encode("utf-8")
        st_a, _h_a, data_a, ms_a = http_request(
            self.port,
            "POST",
            "/api/director/audit",
            body=body_aud,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_a, 200, f"director audit failed: {data_a[:300]!r}")
        aud = json.loads(data_a)
        self.assertTrue(aud["ok"])
        self.assertGreaterEqual(aud["quality_score"], 85.0)
        self.assertIn(aud["grade"], ("A+", "A", "A-"))
        for pillar in ("luminance", "contrast", "layout", "temporal", "audio"):
            self.assertIsNotNone(aud["pillar_scores"][pillar], f"missing pillar {pillar}")
        self.assertTrue(aud["audio"]["has_audio"])

        self.metrics["director_flagship"] = {
            "check_layout_http_ms": round(ms_l, 2),
            "layout_score": lay["layout_score"],
            "audit_http_ms": round(ms_a, 2),
            "quality_score": aud["quality_score"],
            "grade": aud["grade"],
            "pillar_scores": aud["pillar_scores"],
            "frames_sampled": aud["frames_sampled"],
        }

    def test_05_director_self_heal_closed_loop(self) -> None:
        self.assertTrue(DEFECTIVE_RSCENE.is_file(), f"missing defective demo scene: {DEFECTIVE_RSCENE}")
        # Scale down resolution copy for fast HTTP closed-loop self-heal OR test real defective_before.rscene
        # Use the real flagship Strike F defective_before.rscene directly over HTTP!
        out_rel = "strike_h_demo/healed_via_studio_v6.rscene"
        body = json.dumps(
            {
                "path": "strike_f_demo/defective_before.rscene",
                "out_path": out_rel,
                "max_iterations": 3,
                "apply": False,
            }
        ).encode("utf-8")
        st, _hdrs, data, ms_heal = http_request(
            self.port,
            "POST",
            "/api/director/self-heal",
            body=body,
            headers={"Content-Type": "application/json"},
            timeout=180.0,
        )
        self.assertEqual(st, 200, f"self-heal failed: {data[:400]!r}")
        heal = json.loads(data)
        self.assertTrue(heal["ok"])
        self.assertTrue(heal["improved"])
        self.assertLess(heal["score_before"], 75.0)
        self.assertGreaterEqual(heal["score_after"], 95.0)
        self.assertGreaterEqual(heal["score_delta"], 25.0)
        self.assertGreaterEqual(heal["patches_applied_count"], 4)
        self.assertTrue((FLAGSHIP_ROOT / out_rel).is_file())
        self.assertIn("FADE", heal["patched_scene"])

        self.metrics["director_self_heal"] = {
            "http_ms": round(ms_heal, 2),
            "score_before": heal["score_before"],
            "grade_before": heal["grade_before"],
            "score_after": heal["score_after"],
            "grade_after": heal["grade_after"],
            "score_delta": heal["score_delta"],
            "iterations": heal["iterations"],
            "patches_applied": heal["patches_applied_count"],
        }

    def test_06_path_escape_security_all_v6_endpoints(self) -> None:
        escape_paths = [
            "/etc/passwd",
            "../../../etc/passwd",
            str(self.outside_secret),
            f"strike_h_demo/{self.symlink_escape.name}",
        ]
        evil_scene = 'RSCENE\nCONFIG 64 36 30 10\nIMG 0 10 0 0 64 36 0 255 0 "/etc/passwd"\n'

        checks = 0
        for bad in escape_paths:
            # 1. GET /api/preview?backend=gpu&scene=...
            st, _h, data, _ms = http_request(self.port, "GET", f"/api/preview?backend=gpu&scene={bad}")
            self.assertIn(st, (400, 403), f"preview scene escape {bad} -> {st}: {data[:200]!r}")
            self.assertEqual(json.loads(data)["code"], "ERR_PATH_ESCAPE")
            self.assertNotIn(b"TOP_SECRET_V6", data)
            self.assertNotIn(str(FLAGSHIP_ROOT).encode(), data)
            checks += 1

            # 2. POST /api/audio/analyze
            st, _h, data, _ms = http_request(
                self.port,
                "POST",
                "/api/audio/analyze",
                body=json.dumps({"path": bad}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertIn(st, (400, 403), f"audio/analyze escape {bad} -> {st}: {data[:200]!r}")
            self.assertEqual(json.loads(data)["code"], "ERR_PATH_ESCAPE")
            self.assertNotIn(b"TOP_SECRET_V6", data)
            checks += 1

            # 3. GET /api/audio/telemetry?path=...
            st, _h, data, _ms = http_request(self.port, "GET", f"/api/audio/telemetry?path={bad}")
            self.assertIn(st, (400, 403), f"audio/telemetry escape {bad} -> {st}: {data[:200]!r}")
            self.assertEqual(json.loads(data)["code"], "ERR_PATH_ESCAPE")
            checks += 1

            # 4. POST /api/director/check-layout
            st, _h, data, _ms = http_request(
                self.port,
                "POST",
                "/api/director/check-layout",
                body=json.dumps({"path": bad}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertIn(st, (400, 403), f"check-layout escape {bad} -> {st}: {data[:200]!r}")
            self.assertEqual(json.loads(data)["code"], "ERR_PATH_ESCAPE")
            checks += 1

            # 5. POST /api/director/audit (both video_path and rscene_path)
            for field in ("video_path", "rscene_path"):
                st, _h, data, _ms = http_request(
                    self.port,
                    "POST",
                    "/api/director/audit",
                    body=json.dumps({field: bad}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertIn(st, (400, 403), f"audit {field} escape {bad} -> {st}: {data[:200]!r}")
                self.assertEqual(json.loads(data)["code"], "ERR_PATH_ESCAPE")
                checks += 1

            # 6. POST /api/director/self-heal (both path and out_path)
            for payload in ({"path": bad}, {"scene": "CONFIG 64 36 30 4\nBG 0 4 0 0 0 0 0 0\n", "out_path": bad}):
                st, _h, data, _ms = http_request(
                    self.port,
                    "POST",
                    "/api/director/self-heal",
                    body=json.dumps(payload).encode(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertIn(st, (400, 403), f"self-heal escape {payload} -> {st}: {data[:200]!r}")
                self.assertEqual(json.loads(data)["code"], "ERR_PATH_ESCAPE")
                checks += 1

        # 7. Inline .rscene media path escapes rejected on GPU preview, check-layout, audit, and self-heal
        for route in ("/api/preview", "/api/director/check-layout", "/api/director/audit", "/api/director/self-heal"):
            body = json.dumps({"scene": evil_scene, "backend": "gpu"}).encode()
            st, _h, data, _ms = http_request(
                self.port,
                "POST",
                route,
                body=body,
                headers={"Content-Type": "application/json"},
            )
            self.assertIn(st, (400, 403), f"inline media escape on {route} -> {st}: {data[:200]!r}")
            self.assertEqual(json.loads(data)["code"], "ERR_PATH_ESCAPE")
            checks += 1

        # 8. CORS disallowed origin & Auth token enforcement on Studio v6 endpoints
        evil_origin = "https://evil.example"
        for method, route, body in (
            ("GET", "/api/preview?backend=gpu", None),
            ("GET", "/api/audio/telemetry", None),
            ("POST", "/api/audio/analyze", b"{}"),
            ("POST", "/api/director/check-layout", b"{}"),
            ("POST", "/api/director/audit", b"{}"),
            ("POST", "/api/director/self-heal", b"{}"),
        ):
            hdrs = {"Origin": evil_origin}
            if body is not None:
                hdrs["Content-Type"] = "application/json"
            st, _h, data, _ms = http_request(self.port, method, route, body=body, headers=hdrs)
            self.assertEqual(st, 403, f"CORS {method} {route} -> {st}")
            self.assertEqual(json.loads(data)["code"], "ERR_CORS_ORIGIN")
            checks += 1

        # Auth-protected server rejects unauthenticated Studio v6 requests
        tsrv, tth, tport = start_server(
            studio_html=STUDIO_DIR / "index.html",
            binary_path=BINARY_PATH,
            specs_dir=SPECS_DIR,
            jobs=2,
            asset_root=FLAGSHIP_ROOT,
            scenes_dir=FLAGSHIP_ROOT,
            scene_path=FLAGSHIP_RSCENE,
            auth_token="v6-bearer-secret",
        )
        try:
            for method, route, body in (
                ("GET", "/api/preview?backend=gpu", None),
                ("GET", "/api/audio/telemetry", None),
                ("POST", "/api/audio/analyze", b"{}"),
                ("POST", "/api/director/check-layout", b"{}"),
            ):
                hdrs = {"Content-Type": "application/json"} if body is not None else {}
                st, _h, data, _ms = http_request(tport, method, route, body=body, headers=hdrs)
                self.assertEqual(st, 401, f"auth {method} {route} -> {st}")
                self.assertEqual(json.loads(data)["code"], "ERR_AUTH_REQUIRED")
                checks += 1
        finally:
            stop_server(tsrv, tth)

        self.metrics["security"] = {"total_security_assertions": checks, "all_rejected": True}

    def test_07_browser_e2e_v6_ui_playwright(self) -> None:
        from playwright.sync_api import sync_playwright

        shot_path = DEMO_OUT_DIR / "studio_v6_screenshot.png"
        page_errors: list[str] = []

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
                page.goto(f"http://127.0.0.1:{self.port}/", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => window.__STUDIO_V5__ && window.__STUDIO_V5__.getState().online && window.__STUDIO_V6__",
                    timeout=20000,
                )
                page.wait_for_selector("#btn-v6-backend", timeout=10000)
                page.wait_for_selector("#btn-v6-director", timeout=10000)
                page.wait_for_selector("#v6-bpm-badge", timeout=10000)

                # 1. Seek to frame 30 (hero title) & toggle GPU preview backend
                page.evaluate("window.__STUDIO_V5__.setFrame(30)")
                page.wait_for_function("() => window.__STUDIO_V5__.getState().lastRenderedFrame === 30", timeout=15000)
                page.click("#btn-v6-backend")
                page.wait_for_function(
                    "() => window.__STUDIO_V6__.getState().backend === 'gpu' && window.__STUDIO_V6__.getState().lastBackend === 'gpu'",
                    timeout=15000,
                )
                self.assertEqual(page.locator("#v6-backend-label").inner_text().strip(), "GPU")

                # 2. Open AI Director Drawer, run layout check & enable 5% Safe-Margin overlay
                page.click("#btn-v6-director")
                self.assertTrue(page.locator("#v6-director-drawer").is_visible())
                page.click("#btn-v6-check-layout")
                page.wait_for_function("() => window.__STUDIO_V6__.getState().layoutScore !== null", timeout=15000)
                page.click("#btn-v6-safe-overlay")
                self.assertTrue(page.locator("#v6-director-overlay").is_visible())

                # 3. Trigger AVX2 audio beat analysis on flagship WAV & verify Beat-Grid overlay
                page.fill("#v6-audio-path", "strike_e_demo/eleven_v3_score.wav")
                page.click("#btn-v6-drawer-audio")
                page.wait_for_function(
                    "() => window.__STUDIO_V6__.getState().hasAudioTelemetry && window.__STUDIO_V6__.getState().bpm > 120",
                    timeout=15000,
                )
                bpm_badge = page.locator("#v6-bpm-badge").inner_text()
                self.assertIn("BPM", bpm_badge)
                self.assertTrue(page.locator("#v6-beat-overlay").is_visible())
                self.assertGreaterEqual(page.locator(".v6-beat-tick").count(), 20)

                # Capture full Studio v6 proof screenshot (GPU active + Beat Grid + Safe 5% + AI Director Drawer)
                page.wait_for_timeout(300)
                page.screenshot(path=str(shot_path), full_page=True)
                self.assertTrue(shot_path.is_file() and shot_path.stat().st_size > 20000)
                v6_state = page.evaluate("window.__STUDIO_V6__.getState()")
                self.metrics["browser_ui_e2e"] = {
                    "screenshot": str(shot_path),
                    "screenshot_bytes": shot_path.stat().st_size,
                    "v6_state": v6_state,
                    "beat_ticks_rendered": page.locator(".v6-beat-tick").count(),
                    "page_errors": len(page_errors),
                }
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
        self.assertEqual(page_errors, [], f"uncaught page errors: {page_errors}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
