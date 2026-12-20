#!/usr/bin/env python3
"""Local Remotion Studio HTTP server with live native Rattle rendering endpoints.

Pure Python 3 stdlib (http.server, subprocess, json, tempfile, hmac, ipaddress).

Endpoints:
  GET  /                  Serves studio/index.html
  GET  /api/health        Returns JSON health status, binary path, and AnTT proof counts
  POST /api/render-props  Re-renders built-in showcase via ./scripts/render-video.sh --props
  POST /api/render-scene  Renders arbitrary .rscene DSL via ./scripts/render-scene.sh
"""

from __future__ import annotations

import argparse
import collections
import hmac
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

_STUDIO_DIR = Path(__file__).resolve().parent
if str(_STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(_STUDIO_DIR))

import v5_hmr  # noqa: E402
import v5_jobs  # noqa: E402
import v5_live  # noqa: E402
import v5_props  # noqa: E402
import v5_timeline  # noqa: E402
import v6_backend  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STUDIO_HTML = REPO_ROOT / "studio" / "index.html"
DEFAULT_BINARY = REPO_ROOT / "build" / "remotion-rattle"
DEFAULT_SPECS_DIR = REPO_ROOT / "specs" / "src"
DEFAULT_SCENES_DIR = REPO_ROOT / "examples"
RENDER_VIDEO_SCRIPT = REPO_ROOT / "scripts" / "render-video.sh"
RENDER_SCENE_SCRIPT = REPO_ROOT / "scripts" / "render-scene.sh"

DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024
# Backwards-compatible alias for the previous module-level body cap.
MAX_BODY_BYTES = DEFAULT_MAX_BODY_BYTES
RENDER_TIMEOUT_SEC = 180

DEFAULT_MAX_CONCURRENT_RENDERS = 2
DEFAULT_MAX_REQUEST_THREADS = 32
DEFAULT_MAX_SSE_CLIENTS = 8
TICKET_TTL_SEC = 60.0

# Canonical Studio v5 `.rscene` directive set (33 keywords total).
KNOWN_DIRECTIVES: frozenset[str] = frozenset(
    {
        # 3 control directives
        "RSCENE",
        "RENDER",
        "CONFIG",
        # 20 v3/v4 content directives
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
        # 10 v4.5/v5 content directives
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
    }
)

CONTROL_DIRECTIVES: frozenset[str] = frozenset({"RSCENE", "RENDER", "CONFIG"})
CONTENT_DIRECTIVES: frozenset[str] = KNOWN_DIRECTIVES - CONTROL_DIRECTIVES
MEDIA_PATH_DIRECTIVES: frozenset[str] = frozenset({"IMG", "IMG_MASK", "VIDEO", "SPRITE", "AUDIO_FILE"})

# Engine NDJSON error codes that indicate a user scene / asset problem (HTTP 400).
USER_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ERR_PATH_ESCAPE",
        "ERR_PARSE",
        "ERR_UNKNOWN_DIRECTIVE",
        "ERR_INVALID_CONFIG",
        "ERR_ASSET_OPEN",
    }
)

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str | None) -> bool:
    """Return True when *host* is a loopback bind address / name."""
    if not host:
        return False
    h = host.strip().strip("[]").lower()
    if h in ("localhost", "localhost."):
        return True
    try:
        return ipaddress.ip_address(h.split("%")[0]).is_loopback
    except ValueError:
        return False


def _is_loopback_addr(addr: str | None) -> bool:
    if not addr:
        return False
    a = addr.strip().strip("[]")
    if a.lower() in ("localhost", "localhost."):
        return True
    try:
        ip = ipaddress.ip_address(a.split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def strip_antt_comment(line: str) -> str:
    idx = line.find("--")
    return line if idx == -1 else line[:idx]


def count_antt_specs(specs_dir: Path) -> dict[str, int]:
    """Count AnTT declarations, theorems, and holes across specs/src/*.antt."""
    if not specs_dir.is_dir():
        return {"declarations": 0, "theorems": 0, "holes": 0, "modules": 0}

    re_record = re.compile(r"^(?:pub\s+)?record\s+[A-Za-z0-9_'\-]+")
    re_data = re.compile(r"^(?:pub\s+)?data\s+[A-Za-z0-9_'\-]+")
    re_abbrev = re.compile(r"^(?:abbrev\s+pub|pub\s+abbrev|abbrev)\s+[A-Za-z0-9_'\-]+")
    re_axiom = re.compile(r"^(?:pub\s+)?axiom\s+[A-Za-z0-9_'\-]+")
    re_theorem = re.compile(r"^(?:pub\s+)?([A-Za-z0-9_'\-]+)(\s*(?:\{[^}]*\}\s*)*:.*)$")
    re_skip = re.compile(r"^(?:from\b|import\b|open\b|pub\s+mod\b|mod\b|module\b)")
    re_hole = re.compile(r"(?<![A-Za-z0-9_'\-])\?(?![A-Za-z0-9_'\-])")

    declarations = 0
    theorems = 0
    holes = 0
    modules = 0

    for path in sorted(specs_dir.glob("*.antt")):
        if path.stem == "Lib":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        mod_decls = 0
        for raw_line in text.splitlines():
            code = strip_antt_comment(raw_line)
            holes += len(re_hole.findall(code))
            if not raw_line or raw_line[0].isspace():
                continue
            stripped = code.strip()
            if not stripped or re_skip.match(stripped):
                continue
            if re_record.match(stripped) or re_data.match(stripped) or re_abbrev.match(stripped) or re_axiom.match(stripped):
                mod_decls += 1
                continue
            m = re_theorem.match(stripped)
            if m:
                rest = m.group(2).strip()
                eq_pos = rest.find("=")
                colon_pos = rest.find(":")
                if colon_pos != -1 and (eq_pos == -1 or colon_pos < eq_pos):
                    mod_decls += 1
                    theorems += 1
        if mod_decls > 0:
            modules += 1
            declarations += mod_decls

    return {
        "declarations": declarations,
        "theorems": theorems,
        "holes": holes,
        "modules": modules,
    }


def parse_scene_config(scene_text: str) -> tuple[int, int, int, int]:
    """Parse CONFIG <w> <h> <fps> <duration> with unclamped upper bounds (min 1).

    Invalid non-integer fields are ignored, keeping the previous/default value.
    """
    width, height, fps, duration = 640, 360, 30, 120
    for raw in scene_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "CONFIG":
            try:
                width = max(1, int(parts[1]))
            except ValueError:
                pass
            try:
                height = max(1, int(parts[2]))
            except ValueError:
                pass
            try:
                fps = max(1, int(parts[3]))
            except ValueError:
                pass
            try:
                duration = max(1, int(parts[4]))
            except ValueError:
                pass
    return width, height, fps, duration


def parse_props_config(props: dict[str, Any]) -> tuple[int, int, int, int]:
    """Extract unclamped (width, height, fps, duration) from inputProps JSON."""

    def _positive(value: Any, default: int) -> int:
        if isinstance(value, bool) or value is None:
            return default
        try:
            iv = int(value)
        except (TypeError, ValueError):
            return default
        return max(1, iv)

    raw_duration: Any = None
    # Match engine props.rt duration key so X-Scene-Duration always equals actual render duration.
    for key in ("duration",):
        if key in props:
            raw_duration = props[key]
            break
    return (
        _positive(props.get("width"), 640),
        _positive(props.get("height"), 360),
        _positive(props.get("fps"), 30),
        _positive(raw_duration, 150),
    )


def validate_or_classify_scene(scene_text: str) -> dict[str, Any]:
    """Lightweight v5 scene summary: config, known/unknown directives, media paths, layers."""
    width, height, fps, duration = parse_scene_config(scene_text)
    directives = 0
    layers = 0
    captions = 0
    audio = 0
    media: list[str] = []
    known: list[str] = []
    unknown: list[str] = []

    for raw in scene_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if not parts:
            continue
        cmd = parts[0]
        directives += 1
        if cmd not in KNOWN_DIRECTIVES:
            unknown.append(cmd)
            continue
        known.append(cmd)
        if cmd in MEDIA_PATH_DIRECTIVES:
            media.append(cmd)
        if cmd == "CAPTION":
            captions += 1
        elif cmd in ("AUDIO", "AUDIO_FILE", "SCORE"):
            audio += 1
        elif cmd in CONTROL_DIRECTIVES:
            continue
        else:
            layers += 1

    return {
        "width": width,
        "height": height,
        "fps": fps,
        "duration": duration,
        "directives": directives,
        "known": known,
        "unknown": unknown,
        "media": media,
        "layers": layers,
        "captions": captions,
        "audio": audio,
    }


def classify_script_error(stderr: str) -> dict[str, Any] | None:
    """Return structured engine error dict if *stderr* signals a user scene/asset error."""
    if not stderr:
        return None
    parsed: list[dict[str, Any]] = []
    for line in stderr.splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("code"), str) and obj["code"]:
            parsed.append(obj)
    for obj in parsed:
        if obj["code"] in USER_ERROR_CODES:
            return obj
    for code in USER_ERROR_CODES:
        if code in stderr:
            return {"code": code}
    return None


class ScenePathError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class StudioServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying studio configuration and concurrency bounds."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        studio_html: Path = DEFAULT_STUDIO_HTML,
        binary_path: Path = DEFAULT_BINARY,
        specs_dir: Path = DEFAULT_SPECS_DIR,
        jobs: int = 4,
        asset_root: Path | str | None = REPO_ROOT,
        asset_root_explicit: bool = False,
        render_scene_script: Path | None = None,
        render_video_script: Path | None = None,
        allow_origins: list[str] | tuple[str, ...] | None = None,
        auth_token: str | None = None,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
        max_concurrent_renders: int = DEFAULT_MAX_CONCURRENT_RENDERS,
        max_request_threads: int = DEFAULT_MAX_REQUEST_THREADS,
        max_sse_clients: int = DEFAULT_MAX_SSE_CLIENTS,
        render_timeout_sec: int = RENDER_TIMEOUT_SEC,
        scenes_dir: Path | str | None = None,
        scene_path: Path | str | None = None,
    ) -> None:
        host = str(server_address[0]) if server_address else "127.0.0.1"
        token = (auth_token or "").strip() or None
        if not is_loopback_host(host) and not token:
            sys.stderr.write(
                "error: refusing to bind non-loopback host "
                f"'{host}' without authentication. Configure --auth-token or "
                "REMOTION_STUDIO_TOKEN (or bind 127.0.0.1).\n"
            )
            raise SystemExit(2)

        self.studio_html = Path(studio_html)
        self.binary_path = Path(binary_path)
        self.specs_dir = Path(specs_dir)
        self.jobs = max(1, int(jobs))
        self.asset_root = Path(asset_root) if asset_root not in (None, "") else None
        if self.asset_root is not None:
            try:
                self.asset_root_explicit = bool(asset_root_explicit) or (
                    self.asset_root.resolve() != REPO_ROOT.resolve()
                )
            except OSError:
                self.asset_root_explicit = bool(asset_root_explicit)
        else:
            self.asset_root_explicit = False
        self.render_scene_script = Path(render_scene_script) if render_scene_script else RENDER_SCENE_SCRIPT
        self.render_video_script = Path(render_video_script) if render_video_script else RENDER_VIDEO_SCRIPT
        self.auth_token = token
        self.max_body_bytes = max(1, int(max_body_bytes))
        self.max_concurrent_renders = max(1, int(max_concurrent_renders))
        self.max_request_threads = max(1, int(max_request_threads))
        self.render_timeout_sec = max(1, int(render_timeout_sec))
        self.render_semaphore = threading.BoundedSemaphore(self.max_concurrent_renders)
        self.request_semaphore = threading.BoundedSemaphore(self.max_request_threads)
        self.max_sse_clients = max(1, int(max_sse_clients))
        self.sse_semaphore = threading.BoundedSemaphore(self.max_sse_clients)

        # ---- Studio v5 state ----
        self.state_lock = threading.RLock()
        self.scenes_dir: Path | None = None
        if scenes_dir is not None and str(scenes_dir).strip() != "":
            sd = Path(scenes_dir).expanduser()
            if not sd.is_absolute():
                sd = (Path.cwd() / sd).resolve()
            self.scenes_dir = sd
        elif DEFAULT_SCENES_DIR.is_dir():
            self.scenes_dir = DEFAULT_SCENES_DIR
        elif self.asset_root is not None and self.asset_root.is_dir():
            self.scenes_dir = self.asset_root
        self.active_rel: str | None = None
        self.active_inline_scene: str | None = None
        self._default_scene_initialized = False
        self._active_cache: dict[str, Any] | None = None
        self.frame_cache = v5_live.FrameLRU(max_entries=64, max_bytes=128 * 1024 * 1024)
        self.audio_cache: "collections.OrderedDict[str, bytes]" = collections.OrderedDict()
        self.audio_cache_lock = threading.Lock()
        self.hmr = v5_hmr.HmrHub(self.scenes_dir)
        self.job_manager = v5_jobs.JobManager()
        self._tickets: dict[str, float] = {}
        self._tickets_lock = threading.Lock()
        self._stopping = threading.Event()
        # ---- Studio v6 state ----
        self.v6_lock = threading.RLock()
        self.audio_telemetry: dict[str, Any] | None = None
        self.director_audit_cache: dict[str, Any] | None = None

        if scene_path is not None and str(scene_path).strip() != "":
            sp = Path(scene_path).expanduser()
            if not sp.is_absolute() and self.scenes_dir is not None:
                sp = self.scenes_dir / sp
            try:
                sp_res = sp.resolve()
                if self.scenes_dir is not None and sp_res.is_relative_to(self.scenes_dir.resolve()):
                    self.active_rel = sp_res.relative_to(self.scenes_dir.resolve()).as_posix()
            except OSError:
                pass

        explicit_origins: list[str] = []
        for item in allow_origins or ():
            if isinstance(item, str):
                explicit_origins.extend(x.strip() for x in item.split(",") if x.strip())
        # Never allow wildcard origins.
        self._extra_allow_origins = [o for o in explicit_origins if o != "*"]

        super().__init__(server_address, StudioRequestHandler)

        # Compute loopback origins for the actually-bound port (handles port 0).
        bound_port = self.server_address[1]
        loopback_origins = [
            f"http://127.0.0.1:{bound_port}",
            f"http://localhost:{bound_port}",
        ]
        if is_loopback_host(host) and ":" in host:
            loopback_origins.append(f"http://[::1]:{bound_port}")
        merged: list[str] = []
        for origin in loopback_origins + self._extra_allow_origins:
            if origin and origin != "*" and origin not in merged:
                merged.append(origin)
        self.allow_origins: list[str] = merged

    def is_origin_allowed(self, origin: str | None) -> bool:
        if not origin:
            return False
        o = origin.strip()
        if not o or o == "*":
            return False
        return o in self.allow_origins

    def allowed_v6_roots(self) -> list[Path]:
        return v6_backend.normalize_allowed_roots(self.asset_root, self.scenes_dir)

    # ---- Studio v5 scene state / tickets ----

    def resolve_scene_rel(self, rel: Any, *, must_exist: bool = True) -> tuple[str, Path]:
        """Validate a Studio-relative `.rscene` path under scenes_dir."""
        if not isinstance(rel, str) or not rel.strip():
            raise ScenePathError("ERR_INVALID_CONFIG", "scene path must be a non-empty string")
        raw = rel.strip().replace("\\", "/")
        if "\x00" in raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
            raise ScenePathError("ERR_PATH_ESCAPE", "path escapes allowed scenes root")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            raise ScenePathError("ERR_PATH_ESCAPE", "path escapes allowed scenes root")
        norm = "/".join(parts)
        if not norm.endswith(".rscene"):
            raise ScenePathError("ERR_INVALID_CONFIG", "scene path must end with .rscene")
        if self.scenes_dir is None:
            raise ScenePathError("ERR_PATH_ESCAPE", "path escapes allowed scenes root")
        try:
            root = self.scenes_dir.resolve()
            candidate = (root / norm)
            resolved = candidate.resolve(strict=False)
        except OSError:
            raise ScenePathError("ERR_PATH_ESCAPE", "path escapes allowed scenes root")
        if not resolved.is_relative_to(root):
            raise ScenePathError("ERR_PATH_ESCAPE", "path escapes allowed scenes root")
        if must_exist and not resolved.is_file():
            raise ScenePathError("ERR_NOT_FOUND", "scene not found", HTTPStatus.NOT_FOUND)
        if not must_exist and resolved.exists() and not resolved.is_file():
            raise ScenePathError("ERR_INVALID_CONFIG", "scene path is not a regular file")
        return norm, resolved

    def active_scene_info(self) -> dict[str, Any]:
        with self.state_lock:
            cache = self._active_cache
            if self.active_rel is not None and self.scenes_dir is not None:
                try:
                    root = self.scenes_dir.resolve()
                    p = (root / self.active_rel).resolve()
                    if p.is_relative_to(root) and p.is_file():
                        st = p.stat()
                        if (
                            cache is not None
                            and cache.get("path_rel") == self.active_rel
                            and cache.get("mtime_ns") == st.st_mtime_ns
                            and cache.get("size") == st.st_size
                        ):
                            return cache
                        text = p.read_text(encoding="utf-8", errors="replace")
                        width, height, fps, duration = v5_timeline.parse_scene_config(text)
                        info = {
                            "text": text,
                            "sha": v5_timeline.sha256_text(text),
                            "path_rel": self.active_rel,
                            "path": p,
                            "mtime_ns": st.st_mtime_ns,
                            "size": st.st_size,
                            "width": width,
                            "height": height,
                            "fps": fps,
                            "duration": duration,
                        }
                        self._active_cache = info
                        return info
                except OSError:
                    pass
            if self.active_inline_scene is not None:
                text = self.active_inline_scene
                if cache is not None and cache.get("path_rel") is None and cache.get("text") == text:
                    return cache
                width, height, fps, duration = v5_timeline.parse_scene_config(text)
                info = {
                    "text": text,
                    "sha": v5_timeline.sha256_text(text),
                    "path_rel": None,
                    "path": None,
                    "mtime_ns": None,
                    "size": len(text),
                    "width": width,
                    "height": height,
                    "fps": fps,
                    "duration": duration,
                }
                self._active_cache = info
                return info
            # Lazy default: pick first .rscene under scenes_dir if none selected yet.
            if not self._default_scene_initialized and self.scenes_dir is not None:
                self._default_scene_initialized = True
                try:
                    scanned = v5_timeline.scan_compositions(self.scenes_dir).get("compositions", [])
                except Exception:
                    scanned = []
                if scanned:
                    preferred = next(
                        (c for c in scanned if c["path_rel"].endswith("rattle_mega_showcase.rscene")),
                        scanned[0],
                    )
                    rel, p = self.resolve_scene_rel(preferred["path_rel"])
                    try:
                        text = p.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        text = ""
                    self.active_rel = rel
                    width, height, fps, duration = v5_timeline.parse_scene_config(text)
                    info = {
                        "text": text,
                        "sha": v5_timeline.sha256_text(text),
                        "path_rel": rel,
                        "path": p,
                        "mtime_ns": None,
                        "size": len(text),
                        "width": width,
                        "height": height,
                        "fps": fps,
                        "duration": duration,
                    }
                    self._active_cache = info
                    return info
        text = ""
        return {
            "text": text,
            "sha": v5_timeline.sha256_text(text),
            "path_rel": None,
            "path": None,
            "mtime_ns": None,
            "size": 0,
            "width": 640,
            "height": 360,
            "fps": 30,
            "duration": 120,
        }

    def set_active_rel(self, rel: str) -> None:
        with self.state_lock:
            self.active_rel = rel
            self.active_inline_scene = None
            self._active_cache = None

    def set_active_inline(self, scene_text: str) -> None:
        with self.state_lock:
            self.active_rel = None
            self.active_inline_scene = scene_text
            self._active_cache = None

    def issue_ticket(self) -> str:
        now = time.time()
        token = secrets.token_urlsafe(18)
        with self._tickets_lock:
            for key in [k for k, exp in self._tickets.items() if exp <= now]:
                self._tickets.pop(key, None)
            # Bound stored tickets.
            while len(self._tickets) >= 256:
                oldest = next(iter(self._tickets))
                self._tickets.pop(oldest, None)
            self._tickets[token] = now + TICKET_TTL_SEC
        return token

    def consume_ticket(self, ticket: str | None, *, consume: bool = True) -> bool:
        if not ticket or not isinstance(ticket, str):
            return False
        now = time.time()
        with self._tickets_lock:
            exp = self._tickets.get(ticket)
            if exp is None or exp <= now:
                self._tickets.pop(ticket, None)
                return False
            if consume:
                self._tickets.pop(ticket, None)
            return True

    def server_close(self) -> None:
        self._stopping.set()
        try:
            self.job_manager.shutdown()
        except Exception:
            pass
        try:
            self.hmr.stop()
        except Exception:
            pass
        super().server_close()

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.request_semaphore.acquire(blocking=False):
            body = b'{"ok":false,"error":"server busy: request concurrency limit reached","code":"ERR_REQUEST_BUSY"}'
            response = (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                b"Retry-After: 1\r\n"
                b"Connection: close\r\n"
                b"\r\n" + body
            )
            try:
                request.sendall(response)
            except OSError:
                pass
            finally:
                try:
                    self.shutdown_request(request)
                except OSError:
                    pass
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.request_semaphore.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_semaphore.release()


class StudioRequestHandler(BaseHTTPRequestHandler):
    server: StudioServer
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[studio-server] {self.address_string()} - {fmt % args}\n")

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        # High-frequency live preview/still requests are not logged (avoids stderr stalls).
        path = getattr(self, "path", "") or ""
        if (
            path.startswith("/api/live-frame")
            or path.startswith("/api/frame/")
            or path.startswith("/api/preview")
            or path.startswith("/api/render-still")
        ):
            return
        super().log_request(code, size)

    # ---- origin / auth helpers ----

    def _request_origin(self) -> str:
        return (self.headers.get("Origin") or "").strip()

    def _send_cors_headers(self) -> None:
        origin = self._request_origin()
        allowed = self.server.allow_origins
        emit: str | None = None
        if origin:
            if self.server.is_origin_allowed(origin):
                emit = origin
        elif allowed:
            emit = allowed[0]
        if emit and emit != "*":
            self.send_header("Access-Control-Allow-Origin", emit)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header(
            "Access-Control-Expose-Headers",
            "X-Render-Ms, X-Scene-Width, X-Scene-Height, X-Scene-Fps, X-Scene-Duration, "
            "Retry-After, X-Render-Queue, X-Frame-Width, X-Frame-Height, X-Frame-Index, "
            "X-Frame-Cache, X-Scene-Sha, X-Render-Mode, X-Render-Backend, X-Render-Fallback, X-Gpu-Ms",
        )

    def _reject_disallowed_origin(self) -> bool:
        origin = self._request_origin()
        if origin and not self.server.is_origin_allowed(origin):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": "origin not allowed", "code": "ERR_CORS_ORIGIN"},
            )
            return True
        return False

    def _extract_bearer_token(self) -> str | None:
        auth = self.headers.get("Authorization") or ""
        if len(auth) >= 7 and auth[:7].lower() == "bearer ":
            return auth[7:].strip()
        return None

    def _token_matches(self, candidate: str | None) -> bool:
        token = self.server.auth_token
        if not token:
            return True
        if candidate is None:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), token.encode("utf-8"))

    def _require_api_auth(self) -> bool:
        if not self.server.auth_token:
            return True
        provided = self._extract_bearer_token()
        if provided is None or not self._token_matches(provided):
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"ok": False, "error": "authentication required", "code": "ERR_AUTH_REQUIRED"},
                extra_headers={"WWW-Authenticate": "Bearer"},
            )
            return False
        return True

    def _is_loopback_client(self) -> bool:
        if getattr(self, "client_address", None):
            return _is_loopback_addr(self.client_address[0])
        return False

    def _require_get_api_auth(self, path: str, query: dict[str, list[str]], *, allow_ticket: bool = False, consume_ticket: bool = True) -> bool:
        """Auth guard for Studio v5 GET routes (never accepts `?token=`)."""
        if not self.server.auth_token:
            return True
        if allow_ticket:
            tickets = query.get("ticket") or []
            if tickets and self.server.consume_ticket(tickets[0], consume=consume_ticket):
                return True
        return self._require_api_auth()

    def _read_json_body(self) -> tuple[Any | None, bool]:
        body = self._read_body()
        if body is None:
            return None, False
        try:
            obj = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": f"Invalid JSON body: {exc}", "code": "ERR_INVALID_JSON"},
            )
            return None, False
        return obj, True

    def _acquire_sse_slot(self) -> bool:
        if self.server.sse_semaphore.acquire(blocking=False):
            return True
        self._send_json(
            HTTPStatus.TOO_MANY_REQUESTS,
            {"ok": False, "error": "too many concurrent SSE clients", "code": "ERR_SSE_BUSY"},
            extra_headers={"Retry-After": "1"},
        )
        return False

    def _send_sse_start(self) -> bool:
        self.send_response(HTTPStatus.OK)
        self._send_cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        try:
            self.connection.settimeout(15.0)
            self.wfile.write(b"retry: 1000\n\n")
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            return False

    def _sse_write(self, payload: bytes) -> bool:
        try:
            self.wfile.write(payload)
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            return False

    def _sse_json_event(self, event_name: str, obj: dict[str, Any]) -> bytes:
        data = json.dumps(obj, separators=(",", ":"))
        return f"event: {event_name}\ndata: {data}\n\n".encode("utf-8")

    # ---- response helpers ----

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _body_limit(self) -> int:
        return int(getattr(self.server, "max_body_bytes", DEFAULT_MAX_BODY_BYTES) or DEFAULT_MAX_BODY_BYTES)

    def _read_body(self) -> bytes | None:
        raw_len = self.headers.get("Content-Length", "")
        if not raw_len:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Missing Content-Length header", "code": "ERR_INVALID_CONTENT_LENGTH"},
            )
            return None
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Invalid Content-Length header", "code": "ERR_INVALID_CONTENT_LENGTH"},
            )
            return None
        if length < 0:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Negative Content-Length header", "code": "ERR_INVALID_CONTENT_LENGTH"},
            )
            return None
        if length == 0:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Request body must not be empty", "code": "ERR_INVALID_CONTENT_LENGTH"},
            )
            return None
        limit = self._body_limit()
        if length > limit:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {
                    "ok": False,
                    "error": f"Request body exceeds {limit} byte limit",
                    "code": "ERR_BODY_TOO_LARGE",
                    "limit": limit,
                },
            )
            return None

        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Truncated request body", "code": "ERR_TRUNCATED_BODY"},
                )
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _acquire_render_slot(self) -> bool:
        sem = self.server.render_semaphore
        if sem.acquire(blocking=False):
            return True
        self._send_json(
            HTTPStatus.TOO_MANY_REQUESTS,
            {"ok": False, "error": "render concurrency limit reached", "code": "ERR_RENDER_BUSY"},
            extra_headers={"Retry-After": "1", "X-Render-Queue": "busy"},
        )
        return False

    def _send_script_failure(self, label: str, proc: subprocess.CompletedProcess[str]) -> None:
        stderr_text = proc.stderr or ""
        stdout_text = proc.stdout or ""
        err_obj = classify_script_error(stderr_text)
        if proc.returncode != 0 and err_obj is not None:
            payload: dict[str, Any] = {
                "ok": False,
                "error": f"{label} failed",
                "returncode": proc.returncode,
                "code": err_obj["code"],
                "stderr": stderr_text[-2000:],
                "stdout": stdout_text[-1000:],
            }
            for key in ("line", "col", "message"):
                if key in err_obj:
                    payload[key] = err_obj[key]
            payload["detail"] = err_obj
            self._send_json(HTTPStatus.BAD_REQUEST, payload)
            return
        self._send_json(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            {
                "ok": False,
                "error": f"{label} failed",
                "returncode": proc.returncode,
                "stderr": stderr_text[-2000:],
                "stdout": stdout_text[-1000:],
            },
        )

    # ---- HTTP verbs ----

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self._reject_disallowed_origin():
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed_url = urlparse(self.path)
        path = parsed_url.path

        if path in ("/", "/index.html"):
            if self.server.auth_token and not self._is_loopback_client():
                token = self._extract_bearer_token()
                if not self._token_matches(token):
                    self._send_json(
                        HTTPStatus.UNAUTHORIZED,
                        {"ok": False, "error": "authentication required", "code": "ERR_AUTH_REQUIRED"},
                        extra_headers={"WWW-Authenticate": "Bearer"},
                    )
                    return
            studio_path = self.server.studio_html
            if not studio_path.is_file():
                msg = (
                    "Remotion Studio bundle not found.\n"
                    f"Expected: {studio_path}\n"
                    "Hint: run ./studio/build-studio.py --out studio/index.html first.\n"
                ).encode("utf-8")
                self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", msg)
                return
            self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", studio_path.read_bytes())
            return

        if path == "/api/health":
            specs = count_antt_specs(self.server.specs_dir)
            bin_path = self.server.binary_path
            bin_ok = bin_path.is_file() and os.access(bin_path, os.X_OK)
            health_payload = {
                    "ok": True,
                    "binary": str(bin_path),
                    "binary_ready": bin_ok,
                    "theorems": specs["declarations"],
                    "theorem_count": specs["theorems"],
                    "declarations": specs["declarations"],
                    "holes": specs["holes"],
                    "modules": specs["modules"],
                    "jobs": self.server.jobs,
                    "version": "5.0",
                    "studio_v6": True,
                    "v6_features": ["gpu_preview", "avx2_audio_sync", "ai_video_director"],
                    "directives": len(KNOWN_DIRECTIVES),
                    "content_directives": len(CONTENT_DIRECTIVES),
                    "max_body_bytes": self.server.max_body_bytes,
                    "auth_required": bool(self.server.auth_token),
                    "asset_root": str(self.server.asset_root) if self.server.asset_root is not None else None,
                    "max_concurrent_renders": self.server.max_concurrent_renders,
            }
            if not self._is_loopback_client():
                # Do not leak server filesystem paths to remote unauthenticated clients.
                health_payload.pop("binary", None)
                health_payload.pop("asset_root", None)
            self._send_json(HTTPStatus.OK, health_payload)
            return

        if path.startswith("/api/"):
            query = parse_qs(parsed_url.query, keep_blank_values=True)
            if self._reject_disallowed_origin():
                return
            # SSE routes support one-time tickets (EventSource cannot send auth headers).
            if path == "/api/hmr":
                if not self._require_get_api_auth(path, query, allow_ticket=True):
                    return
                self._handle_hmr_sse()
                return
            if path.startswith("/api/jobs/") and path.endswith("/events"):
                job_id = path[len("/api/jobs/") : -len("/events")].strip("/")
                if not job_id or "/" in job_id:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
                    return
                if not self._require_get_api_auth(path, query, allow_ticket=True):
                    return
                self._handle_job_events(job_id)
                return
            if path.startswith("/api/jobs/") and path.endswith("/output"):
                job_id = path[len("/api/jobs/") : -len("/output")].strip("/")
                if job_id and "/" not in job_id:
                    if not self._require_get_api_auth(path, query, allow_ticket=True, consume_ticket=False):
                        return
                    self._handle_job_output(job_id)
                    return
            if not self._require_get_api_auth(path, query):
                return
            if path == "/api/timeline":
                self._handle_timeline()
                return
            if path == "/api/scene":
                self._handle_get_scene()
                return
            if path == "/api/preview":
                self._handle_live_frame_get(query, path, default_fmt="png")
                return
            if path == "/api/live-frame" or path.startswith("/api/frame/"):
                self._handle_live_frame_get(query, path, default_fmt="raw")
                return
            if path == "/api/compositions":
                self._handle_compositions()
                return
            if path == "/api/props-schema":
                self._handle_props_schema(query)
                return
            if path == "/api/audio-mix":
                self._handle_audio_mix()
                return
            if path == "/api/audio/telemetry":
                self._handle_audio_telemetry_get(query)
                return
            if path == "/api/director/status":
                self._handle_director_status()
                return
            if path.startswith("/api/jobs/"):
                rest = path[len("/api/jobs/") :].strip("/")
                if rest and "/" not in rest:
                    self._handle_job_get(rest)
                    return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        if self._reject_disallowed_origin():
            return
        path = urlparse(self.path).path

        if path.startswith("/api/"):
            if not self._require_api_auth():
                return

        if path == "/api/render-props":
            self._handle_render_props()
            return

        if path == "/api/render-scene":
            self._handle_render_scene()
            return

        if path == "/api/scene":
            self._handle_post_scene()
            return

        if path == "/api/load-scene":
            self._handle_load_scene()
            return

        if path == "/api/props/validate":
            self._handle_props_validate()
            return

        if path == "/api/ir/validate":
            self._handle_ir_validate()
            return

        if path == "/api/jobs":
            self._handle_jobs_create()
            return

        if path == "/api/preview":
            self._handle_live_frame_post(path, default_fmt="png")
            return

        if path == "/api/live-frame" or path.startswith("/api/frame/") or path == "/api/preview-props":
            self._handle_live_frame_post(path, default_fmt="raw")
            return

        if path == "/api/render-still":
            self._handle_render_still()
            return

        if path == "/api/audio/analyze":
            self._handle_audio_analyze()
            return

        if path == "/api/director/check-layout":
            self._handle_director_check_layout()
            return

        if path == "/api/director/audit":
            self._handle_director_audit()
            return

        if path == "/api/director/self-heal":
            self._handle_director_self_heal()
            return

        if path == "/api/hmr-ticket":
            self._handle_hmr_ticket()
            return

        if path.startswith("/api/jobs/") and path.endswith("/cancel"):
            job_id = path[len("/api/jobs/") : -len("/cancel")].strip("/")
            if job_id and "/" not in job_id:
                self._handle_job_cancel(job_id)
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})

    def do_DELETE(self) -> None:  # noqa: N802
        if self._reject_disallowed_origin():
            return
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            if not self._require_api_auth():
                return
        if path.startswith("/api/jobs/"):
            rest = path[len("/api/jobs/") :].strip("/")
            if rest and "/" not in rest:
                self._handle_job_cancel(rest)
                return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})

    # ---- Studio v5 handlers ----

    def _send_scene_path_error(self, exc: ScenePathError) -> None:
        self._send_json(exc.status, {"ok": False, "error": exc.message, "code": exc.code})

    def _handle_timeline(self) -> None:
        info = self.server.active_scene_info()
        tl = v5_timeline.build_timeline(info["text"], info["path_rel"])
        tl["ok"] = True
        self._send_json(HTTPStatus.OK, tl)

    def _handle_get_scene(self) -> None:
        info = self.server.active_scene_info()
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "path_rel": info["path_rel"],
                "scene_sha": info["sha"],
                "scene": info["text"],
            },
        )

    def _handle_compositions(self) -> None:
        info = self.server.active_scene_info()
        scanned = v5_timeline.scan_compositions(self.server.scenes_dir)
        payload = {
            "ok": True,
            "compositions": scanned["compositions"],
            "folders": scanned["folders"],
            "active_path_rel": info["path_rel"],
        }
        self._send_json(HTTPStatus.OK, payload)

    def _loaded_props_schema(self, info: dict[str, Any]) -> dict[str, Any]:
        path = info.get("path")
        meta = v5_timeline.load_scene_meta(path) if isinstance(path, Path) else {}
        return v5_props.load_props_schema(path if isinstance(path, Path) else None, info["text"], meta)

    def _handle_props_schema(self, query: dict[str, list[str]]) -> None:
        rel_vals = query.get("scene")
        if rel_vals and rel_vals[0].strip():
            try:
                rel, p = self.server.resolve_scene_rel(rel_vals[0])
            except ScenePathError as exc:
                self._send_scene_path_error(exc)
                return
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "scene not found", "code": "ERR_NOT_FOUND"})
                return
            meta = v5_timeline.load_scene_meta(p)
            loaded = v5_props.load_props_schema(p, text, meta)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "path_rel": rel,
                    "scene_sha": v5_timeline.sha256_text(text),
                    "schema": loaded["schema"],
                    "defaults": loaded["defaults"],
                    "source": loaded["source"],
                },
            )
            return
        info = self.server.active_scene_info()
        loaded = self._loaded_props_schema(info)
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "path_rel": info["path_rel"],
                "scene_sha": info["sha"],
                "schema": loaded["schema"],
                "defaults": loaded["defaults"],
                "source": loaded["source"],
            },
        )

    def _handle_props_validate(self) -> None:
        obj, ok = self._read_json_body()
        if not ok:
            return
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        if "props" not in obj:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "missing 'props' field", "code": "ERR_INVALID_CONFIG"})
            return
        schema = obj.get("schema")
        if schema is None:
            info = self.server.active_scene_info()
            schema = self._loaded_props_schema(info)["schema"]
        elif not isinstance(schema, (dict, bool)):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "schema must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        result = v5_props.validate_props(obj["props"], schema)
        self._send_json(HTTPStatus.OK, {"ok": True, "valid": result["valid"], "errors": result["errors"]})

    def _handle_ir_validate(self) -> None:
        body = self._read_body()
        if body is None:
            return
        try:
            raw_text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Scene must be UTF-8 text: {exc}"})
            return
        scene_text = raw_text
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype or raw_text.lstrip().startswith("{"):
            try:
                obj = json.loads(raw_text)
                if isinstance(obj, dict):
                    if not isinstance(obj.get("scene"), str):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON payload requires string 'scene'", "code": "ERR_INVALID_CONFIG"})
                        return
                    scene_text = obj["scene"]
            except json.JSONDecodeError:
                pass
        result = v5_timeline.validate_scene_ir(scene_text)
        payload = {"ok": True}
        payload.update(result)
        self._send_json(HTTPStatus.OK, payload)

    def _handle_load_scene(self) -> None:
        obj, ok = self._read_json_body()
        if not ok:
            return
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        rel_raw = obj.get("path", obj.get("scene"))
        try:
            rel, path = self.server.resolve_scene_rel(rel_raw)
        except ScenePathError as exc:
            self._send_scene_path_error(exc)
            return
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "scene not found", "code": "ERR_NOT_FOUND"})
            return
        self.server.set_active_rel(rel)
        width, height, fps, duration = v5_timeline.parse_scene_config(text)
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "path_rel": rel,
                "scene_sha": v5_timeline.sha256_text(text),
                "scene": text,
                "width": width,
                "height": height,
                "fps": fps,
                "duration": duration,
            },
        )

    def _handle_post_scene(self) -> None:
        body = self._read_body()
        if body is None:
            return
        try:
            raw_text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Scene must be UTF-8 text: {exc}"})
            return
        scene_text = raw_text
        path_rel_raw: Any = None
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype or raw_text.lstrip().startswith("{"):
            try:
                obj = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON: {exc}", "code": "ERR_INVALID_JSON"})
                return
            if isinstance(obj, dict):
                if not isinstance(obj.get("scene"), str):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON payload requires string 'scene'", "code": "ERR_INVALID_CONFIG"})
                    return
                scene_text = obj["scene"]
                path_rel_raw = obj.get("path", obj.get("path_rel"))
        if not scene_text.strip():
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "scene script is empty", "code": "ERR_INVALID_CONFIG"})
            return
        sha = v5_timeline.sha256_text(scene_text)
        target_rel: str | None = None
        target_path: Path | None = None
        if path_rel_raw is not None:
            try:
                target_rel, target_path = self.server.resolve_scene_rel(path_rel_raw, must_exist=False)
            except ScenePathError as exc:
                self._send_scene_path_error(exc)
                return
        else:
            with self.server.state_lock:
                if self.server.active_rel is not None and self.server.scenes_dir is not None:
                    try:
                        target_rel, target_path = self.server.resolve_scene_rel(self.server.active_rel, must_exist=False)
                    except ScenePathError:
                        target_rel = None
                        target_path = None
        if target_path is not None and target_rel is not None:
            try:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(scene_text, encoding="utf-8")
                st = target_path.stat()
            except OSError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"failed to save scene: {exc}"})
                return
            self.server.set_active_rel(target_rel)
            self.server.hmr.notify_change(target_rel, sha, st.st_mtime_ns)
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "saved": True, "path_rel": target_rel, "scene_sha": sha, "mtime_ns": st.st_mtime_ns},
            )
            return
        self.server.set_active_inline(scene_text)
        self.server.hmr.notify_change(None, sha, None)
        self._send_json(HTTPStatus.OK, {"ok": True, "saved": False, "path_rel": None, "scene_sha": sha})

    def _handle_hmr_ticket(self) -> None:
        ticket = self.server.issue_ticket()
        self._send_json(HTTPStatus.OK, {"ok": True, "ticket": ticket, "expires_in": int(TICKET_TTL_SEC)})

    def _handle_hmr_sse(self) -> None:
        if not self._acquire_sse_slot():
            return
        q = None
        try:
            q = self.server.hmr.subscribe()
            if not self._send_sse_start():
                return
            info = self.server.active_scene_info()
            hello = {
                "type": "hello",
                "version": "5.0",
                "active_path_rel": info["path_rel"],
                "scene_sha": info["sha"],
            }
            if not self._sse_write(self._sse_json_event("hmr", hello)):
                return
            import queue as _queue

            last_ping = time.monotonic()
            while not self.server._stopping.is_set():
                try:
                    ev = q.get(timeout=1.0)
                except _queue.Empty:
                    if time.monotonic() - last_ping >= 10.0:
                        if not self._sse_write(b": ping\n\n"):
                            break
                        last_ping = time.monotonic()
                    continue
                if not isinstance(ev, dict) or ev.get("type") == "shutdown":
                    break
                if not self._sse_write(self._sse_json_event("hmr", ev)):
                    break
                last_ping = time.monotonic()
        finally:
            if q is not None:
                self.server.hmr.unsubscribe(q)
            self.server.sse_semaphore.release()
            self.close_connection = True

    def _handle_job_get(self, job_id: str) -> None:
        try:
            state = self.server.job_manager.get_state(job_id)
        except v5_jobs.JobNotFoundError:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "job not found", "code": "ERR_JOB_NOT_FOUND"})
            return
        payload = {"ok": True}
        payload.update(state)
        self._send_json(HTTPStatus.OK, payload)

    def _handle_job_cancel(self, job_id: str) -> None:
        try:
            state = self.server.job_manager.cancel(job_id)
        except v5_jobs.JobNotFoundError:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "job not found", "code": "ERR_JOB_NOT_FOUND"})
            return
        payload = {"ok": True}
        payload.update(state)
        self._send_json(HTTPStatus.OK, payload)

    def _handle_job_output(self, job_id: str) -> None:
        try:
            path, ctype = self.server.job_manager.output_info(job_id)
        except v5_jobs.JobNotFoundError:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "job not found", "code": "ERR_JOB_NOT_FOUND"})
            return
        except FileNotFoundError:
            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": "job output not available", "code": "ERR_JOB_NOT_READY"})
            return
        try:
            data = path.read_bytes()
        except OSError:
            self._send_json(HTTPStatus.CONFLICT, {"ok": False, "error": "job output not available", "code": "ERR_JOB_NOT_READY"})
            return
        self._send_bytes(
            HTTPStatus.OK,
            ctype,
            data,
            extra_headers={"Content-Disposition": f'inline; filename="{path.name}"', "X-Job-Id": job_id},
        )

    def _handle_job_events(self, job_id: str) -> None:
        try:
            self.server.job_manager.get(job_id)
        except v5_jobs.JobNotFoundError:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "job not found", "code": "ERR_JOB_NOT_FOUND"})
            return
        if not self._acquire_sse_slot():
            return
        q = None
        try:
            try:
                history, q = self.server.job_manager.subscribe(job_id)
            except v5_jobs.JobNotFoundError:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "job not found", "code": "ERR_JOB_NOT_FOUND"})
                return
            if not self._send_sse_start():
                return
            last_seq = 0
            terminal = False
            for ev in history:
                if not self._sse_write(self._sse_json_event(str(ev.get("type", "progress")), ev)):
                    return
                last_seq = max(last_seq, int(ev.get("seq", 0)))
                if ev.get("type") in ("done", "error", "cancelled"):
                    terminal = True
            if terminal:
                return
            import queue as _queue

            last_ping = time.monotonic()
            while not self.server._stopping.is_set():
                try:
                    ev = q.get(timeout=1.0)
                except _queue.Empty:
                    if time.monotonic() - last_ping >= 10.0:
                        if not self._sse_write(b": ping\n\n"):
                            break
                        last_ping = time.monotonic()
                    continue
                seq = int(ev.get("seq", 0))
                if seq <= last_seq:
                    continue
                if not self._sse_write(self._sse_json_event(str(ev.get("type", "progress")), ev)):
                    break
                last_ping = time.monotonic()
                last_seq = seq
                if ev.get("type") in ("done", "error", "cancelled"):
                    break
        finally:
            if q is not None:
                self.server.job_manager.unsubscribe(job_id, q)
            self.server.sse_semaphore.release()
            self.close_connection = True

    def _handle_jobs_create(self) -> None:
        if not self._check_binary():
            return
        obj, ok = self._read_json_body()
        if not ok:
            return
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        info = self.server.active_scene_info()
        base_scene = info["text"]
        if isinstance(obj.get("scene"), str) and obj["scene"].strip():
            base_scene = obj["scene"]
        props = obj.get("props")
        if props is not None and not isinstance(props, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "props must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        scene_eff = v5_props.apply_props_to_scene(base_scene, props or {})
        if not scene_eff.strip():
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "active scene is empty", "code": "ERR_INVALID_CONFIG"})
            return
        width, height, fps, duration = v5_timeline.parse_scene_config(scene_eff)
        ctx = {
            "binary_path": self.server.binary_path,
            "asset_root": self.server.asset_root,
            "scene_text": scene_eff,
            "width": width,
            "height": height,
            "fps": fps,
            "duration": duration,
        }
        try:
            job = self.server.job_manager.submit(obj, ctx)
        except v5_jobs.JobConfigError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc), "code": "ERR_INVALID_CONFIG"})
            return
        except v5_jobs.JobBusyError as exc:
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"ok": False, "error": str(exc), "code": "ERR_RENDER_BUSY"},
                extra_headers={"Retry-After": "1"},
            )
            return
        self._send_json(
            HTTPStatus.ACCEPTED,
            {"ok": True, "job_id": job.job_id, "status": "queued"},
        )

    def _handle_audio_mix(self) -> None:
        info = self.server.active_scene_info()
        scene_text = info["text"]
        sha = info["sha"]
        with self.server.audio_cache_lock:
            cached = self.server.audio_cache.get(sha)
            if cached is not None:
                self.server.audio_cache.move_to_end(sha)
                self._send_bytes(
                    HTTPStatus.OK,
                    "audio/wav",
                    cached,
                    extra_headers={"X-Render-Ms": "0.00", "X-Scene-Sha": sha, "X-Audio-Cache": "hit"},
                )
                return
        if not self._check_binary():
            return
        if not self._acquire_render_slot():
            return
        t0 = time.perf_counter()
        try:
            wav = v5_live.render_audio_wav(self.server.binary_path, self.server.asset_root, scene_text)
        finally:
            self.server.render_semaphore.release()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not wav:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "scene has no renderable audio", "code": "ERR_NO_AUDIO"})
            return
        with self.server.audio_cache_lock:
            self.server.audio_cache[sha] = wav
            while len(self.server.audio_cache) > 4:
                self.server.audio_cache.popitem(last=False)
        self._send_bytes(
            HTTPStatus.OK,
            "audio/wav",
            wav,
            extra_headers={"X-Render-Ms": f"{elapsed_ms:.2f}", "X-Scene-Sha": sha, "X-Audio-Cache": "miss"},
        )

    def _parse_query_dims(self, query: dict[str, list[str]], native_w: int, native_h: int) -> tuple[int, int]:
        rw = query.get("w") or query.get("width")
        rh = query.get("h") or query.get("height")
        if rw is None and rh is None:
            return v5_live.default_preview_dims(native_w, native_h)
        if not rw or not rh:
            raise ValueError("both width and height are required")
        w = int(rw[0])
        h = int(rh[0])
        if w < 1 or h < 1 or w > 8192 or h > 8192:
            raise ValueError("preview dimensions out of range")
        return w, h

    def _handle_live_frame_get(
        self,
        query: dict[str, list[str]],
        path: str,
        *,
        default_fmt: str = "raw",
    ) -> None:
        scene_override = (query.get("scene") or [""])[0].strip()
        if scene_override:
            try:
                rel, resolved = v6_backend.resolve_confined_path(
                    scene_override,
                    self.server.allowed_v6_roots(),
                    allowed_exts=v6_backend.SCENE_EXTENSIONS,
                    must_exist=True,
                )
            except v6_backend.V6PathError as exc:
                self._send_v6_path_error(exc)
                return
            try:
                text = resolved.read_text(encoding="utf-8", errors="replace")
            except OSError:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "scene not found", "code": "ERR_NOT_FOUND"})
                return
            w0, h0, fps0, dur0 = v5_timeline.parse_scene_config(text)
            info = {
                "text": text,
                "sha": v5_timeline.sha256_text(text),
                "path_rel": rel,
                "path": resolved,
                "width": w0,
                "height": h0,
                "fps": fps0,
                "duration": dur0,
            }
        else:
            try:
                info = self.server.active_scene_info()
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"failed to read active scene: {exc}"})
                return
        if path.startswith("/api/frame/"):
            raw = path[len("/api/frame/") :].strip("/")
            if not raw or "/" in raw:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {path}"})
                return
            try:
                frame = int(raw)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "frame must be an integer", "code": "ERR_INVALID_CONFIG"})
                return
        else:
            vals = query.get("f") or query.get("frame") or ["0"]
            try:
                frame = int(vals[0])
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "frame must be an integer", "code": "ERR_INVALID_CONFIG"})
                return
        if frame < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "frame must be >= 0", "code": "ERR_INVALID_CONFIG"})
            return
        native_w = int(info.get("width") or 640)
        native_h = int(info.get("height") or 360)
        try:
            out_w, out_h = self._parse_query_dims(query, native_w, native_h)
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc), "code": "ERR_INVALID_CONFIG"})
            return
        fmt = (query.get("format") or [default_fmt])[0].strip().lower()
        if fmt not in ("raw", "png"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "format must be raw or png", "code": "ERR_INVALID_CONFIG"})
            return
        backend = (query.get("backend") or ["cpu"])[0].strip().lower()
        if backend not in ("cpu", "gpu", "auto"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "backend must be cpu, gpu, or auto", "code": "ERR_INVALID_CONFIG"})
            return
        nocache = (query.get("nocache") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        allow_proxy = (query.get("native") or ["0"])[0].strip().lower() not in ("1", "true", "yes")
        self._serve_live_frame(info, frame, out_w, out_h, fmt, nocache, allow_proxy, None, backend=backend)

    def _handle_live_frame_post(self, path: str, *, default_fmt: str = "raw") -> None:
        obj, ok = self._read_json_body()
        if not ok:
            return
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        frame_raw = obj.get("frame", obj.get("f", 0))
        if isinstance(frame_raw, bool) or not isinstance(frame_raw, int) or frame_raw < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "frame must be a non-negative integer", "code": "ERR_INVALID_CONFIG"})
            return
        props = obj.get("props")
        if props is not None and not isinstance(props, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "props must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        scene_path_raw = obj.get("path", obj.get("rscene_path"))
        inline_scene = obj.get("scene")
        if scene_path_raw is not None:
            try:
                rel, resolved = v6_backend.resolve_confined_path(
                    scene_path_raw,
                    self.server.allowed_v6_roots(),
                    allowed_exts=v6_backend.SCENE_EXTENSIONS,
                    must_exist=True,
                )
            except v6_backend.V6PathError as exc:
                self._send_v6_path_error(exc)
                return
            text = resolved.read_text(encoding="utf-8", errors="replace")
            w0, h0, fps0, dur0 = v5_timeline.parse_scene_config(text)
            info = {
                "text": text,
                "sha": v5_timeline.sha256_text(text),
                "path_rel": rel,
                "path": resolved,
                "width": w0,
                "height": h0,
                "fps": fps0,
                "duration": dur0,
            }
        elif isinstance(inline_scene, str) and inline_scene.strip():
            w0, h0, fps0, dur0 = v5_timeline.parse_scene_config(inline_scene)
            info = {
                "text": inline_scene,
                "sha": v5_timeline.sha256_text(inline_scene),
                "path_rel": None,
                "path": None,
                "width": w0,
                "height": h0,
                "fps": fps0,
                "duration": dur0,
            }
        else:
            info = self.server.active_scene_info()
        native_w = int(info.get("width") or 640)
        native_h = int(info.get("height") or 360)
        has_w = "w" in obj or "width" in obj
        has_h = "h" in obj or "height" in obj
        if has_w or has_h:
            rw = obj.get("w", obj.get("width"))
            rh = obj.get("h", obj.get("height"))
            if isinstance(rw, bool) or isinstance(rh, bool) or not isinstance(rw, int) or not isinstance(rh, int):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "w and h must be integers", "code": "ERR_INVALID_CONFIG"})
                return
            if rw < 1 or rh < 1 or rw > 8192 or rh > 8192:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "preview dimensions out of range", "code": "ERR_INVALID_CONFIG"})
                return
            out_w, out_h = rw, rh
        else:
            out_w, out_h = v5_live.default_preview_dims(native_w, native_h)
        fmt = str(obj.get("format", default_fmt)).strip().lower()
        if fmt not in ("raw", "png"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "format must be raw or png", "code": "ERR_INVALID_CONFIG"})
            return
        backend = str(obj.get("backend", "cpu")).strip().lower()
        if backend not in ("cpu", "gpu", "auto"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "backend must be cpu, gpu, or auto", "code": "ERR_INVALID_CONFIG"})
            return
        nocache = bool(obj.get("nocache", False))
        allow_proxy = not bool(obj.get("native", False))
        self._serve_live_frame(info, frame_raw, out_w, out_h, fmt, nocache, allow_proxy, props, backend=backend)

    def _serve_live_frame(
        self,
        info: dict[str, Any],
        frame: int,
        out_w: int,
        out_h: int,
        fmt: str,
        nocache: bool,
        allow_proxy: bool,
        props: dict[str, Any] | None,
        *,
        backend: str = "cpu",
    ) -> None:
        scene_text = info["text"]
        if props:
            eff = v5_props.apply_props_to_scene(scene_text, props)
            eff_sha = v5_timeline.sha256_text(eff)
            native_w, native_h, fps, duration = v5_timeline.parse_scene_config(eff)
        else:
            eff = scene_text
            eff_sha = info["sha"]
            native_w = int(info.get("width") or 640)
            native_h = int(info.get("height") or 360)
            fps = int(info.get("fps") or 30)
            duration = int(info.get("duration") or 120)
        if frame >= duration:
            frame = max(0, duration - 1)
        want_gpu = backend in ("gpu", "auto")
        t0 = time.perf_counter()
        cache_backend = "gpu" if want_gpu else "cpu"
        cache_key = (eff_sha, frame, out_w, out_h, fmt, 1 if allow_proxy else 0, cache_backend)
        if not nocache:
            hit = self.server.frame_cache.get(cache_key)
            if hit is not None:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                content_type = "image/png" if fmt == "png" else "application/octet-stream"
                self._send_bytes(
                    HTTPStatus.OK,
                    content_type,
                    hit,
                    extra_headers={
                        "X-Frame-Width": str(out_w),
                        "X-Frame-Height": str(out_h),
                        "X-Frame-Index": str(frame),
                        "X-Render-Ms": f"{elapsed_ms:.2f}",
                        "X-Render-Backend": cache_backend,
                        "X-Frame-Cache": "hit",
                        "X-Scene-Width": str(native_w),
                        "X-Scene-Height": str(native_h),
                        "X-Scene-Fps": str(fps),
                        "X-Scene-Duration": str(duration),
                        "X-Scene-Sha": eff_sha,
                    },
                )
                return

        if not want_gpu and not self._check_binary():
            return
        if not self._acquire_render_slot():
            return

        actual_backend = "cpu"
        fallback_note: str | None = None
        gpu_ms_header: str | None = None
        meta: dict[str, Any] = {}
        body: bytes = b""
        content_type = "image/png" if fmt == "png" else "application/octet-stream"

        try:
            rendered_on_gpu = False
            if want_gpu:
                eff_asset_root = self.server.asset_root
                if eff_asset_root is None and isinstance(info.get("path"), Path):
                    eff_asset_root = info["path"].parent
                try:
                    body, meta = v6_backend.render_gpu_preview_frame(
                        eff,
                        frame,
                        out_w,
                        out_h,
                        fmt,
                        asset_root=eff_asset_root,
                        allowed_roots=self.server.allowed_v6_roots(),
                    )
                    actual_backend = "gpu"
                    gpu_ms_header = f"{float(meta.get('gpu_ms', 0.0)):.2f}"
                    rendered_on_gpu = True
                except v6_backend.V6PathError as exc:
                    self._send_v6_path_error(exc)
                    return
                except Exception:
                    fallback_note = "gpu->cpu"
                    rendered_on_gpu = False

            if not rendered_on_gpu:
                if not self._check_binary():
                    return
                if fmt == "png":
                    body, meta = v5_live.render_scene_png(
                        self.server.binary_path,
                        self.server.asset_root,
                        eff,
                        frame,
                        out_w,
                        out_h,
                        allow_proxy=allow_proxy,
                        compress_level=1,
                    )
                else:
                    body, meta = v5_live.render_preview_frame(
                        self.server.binary_path,
                        self.server.asset_root,
                        eff,
                        frame,
                        out_w,
                        out_h,
                        allow_proxy=allow_proxy,
                    )
                actual_backend = "cpu"
        except v5_live.RenderError as exc:
            status = HTTPStatus.GATEWAY_TIMEOUT if exc.code == "ERR_RENDER_TIMEOUT" else HTTPStatus.BAD_REQUEST
            payload: dict[str, Any] = {"ok": False, "error": exc.message, "code": exc.code}
            if exc.line is not None:
                payload["line"] = exc.line
            self._send_json(status, payload)
            return
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"live frame render failed: {exc}"})
            return
        finally:
            self.server.render_semaphore.release()

        if not nocache and actual_backend == cache_backend:
            self.server.frame_cache.put(cache_key, body)
        total_ms = (time.perf_counter() - t0) * 1000.0
        headers_out = {
            "X-Frame-Width": str(out_w),
            "X-Frame-Height": str(out_h),
            "X-Frame-Index": str(frame),
            "X-Render-Ms": f"{total_ms:.2f}",
            "X-Render-Backend": actual_backend,
            "X-Frame-Cache": "bypass" if nocache else "miss",
            "X-Render-Mode": str(meta.get("mode", "")),
            "X-Scene-Width": str(native_w),
            "X-Scene-Height": str(native_h),
            "X-Scene-Fps": str(fps),
            "X-Scene-Duration": str(duration),
            "X-Scene-Sha": eff_sha,
        }
        if fallback_note:
            headers_out["X-Render-Fallback"] = fallback_note
        if gpu_ms_header is not None:
            headers_out["X-Gpu-Ms"] = gpu_ms_header
        self._send_bytes(
            HTTPStatus.OK,
            content_type,
            body,
            extra_headers=headers_out,
        )

    # ---- Studio v6 handlers (Audio Beat Sync & AI Video Director) ----

    def _send_v6_path_error(self, exc: v6_backend.V6PathError) -> None:
        self._send_json(exc.status, {"ok": False, "error": exc.message, "code": exc.code})

    def _handle_audio_analyze(self) -> None:
        obj, ok = self._read_json_body()
        if not ok:
            return
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return

        info = self.server.active_scene_info()
        default_fps = float(info.get("fps") or 30.0)
        fps_raw = obj.get("fps", default_fps)
        if isinstance(fps_raw, bool) or not isinstance(fps_raw, (int, float)) or not (1.0 <= float(fps_raw) <= 240.0):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "fps must be between 1 and 240", "code": "ERR_INVALID_CONFIG"})
            return
        fps = float(fps_raw)

        fft_raw = obj.get("fft_size", 2048)
        if isinstance(fft_raw, bool) or not isinstance(fft_raw, int) or fft_raw not in (256, 512, 1024, 2048, 4096, 8192):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "fft_size must be a power of 2 in 256..8192", "code": "ERR_INVALID_CONFIG"})
            return

        bins_raw = obj.get("spectrum_bins", 32)
        if isinstance(bins_raw, bool) or not isinstance(bins_raw, int) or not (8 <= bins_raw <= 128):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "spectrum_bins must be an integer in 8..128", "code": "ERR_INVALID_CONFIG"})
            return

        include_spectrum = bool(obj.get("include_spectrum", False))
        use_cache = bool(obj.get("use_cache", True))
        allowed_roots = self.server.allowed_v6_roots()
        raw_path = obj.get("path", obj.get("audio_path"))

        try:
            if raw_path is not None and str(raw_path).strip() != "":
                rel_label, resolved = v6_backend.resolve_confined_path(
                    raw_path,
                    allowed_roots,
                    allowed_exts=v6_backend.AUDIO_EXTENSIONS,
                    must_exist=True,
                )
                result = v6_backend.analyze_audio_file(
                    resolved,
                    rel_label,
                    fps=fps,
                    fft_size=fft_raw,
                    spectrum_bins=bins_raw,
                    use_cache=use_cache,
                    include_spectrum=include_spectrum,
                )
            else:
                scene_audio = v6_backend.extract_first_audio_file_from_scene(info["text"])
                if scene_audio:
                    rel_label, resolved = v6_backend.resolve_confined_path(
                        scene_audio,
                        allowed_roots,
                        allowed_exts=v6_backend.AUDIO_EXTENSIONS,
                        must_exist=True,
                    )
                    result = v6_backend.analyze_audio_file(
                        resolved,
                        rel_label,
                        fps=fps,
                        fft_size=fft_raw,
                        spectrum_bins=bins_raw,
                        use_cache=use_cache,
                        include_spectrum=include_spectrum,
                    )
                else:
                    if not self._check_binary():
                        return
                    wav = v5_live.render_audio_wav(self.server.binary_path, self.server.asset_root, info["text"])
                    if not wav:
                        self._send_json(
                            HTTPStatus.NOT_FOUND,
                            {"ok": False, "error": "no audio path provided and active scene has no audio", "code": "ERR_NO_AUDIO"},
                        )
                        return
                    result = v6_backend.analyze_wav_bytes(
                        wav,
                        info.get("path_rel") or "active-scene-mix.wav",
                        fps=fps,
                        fft_size=fft_raw,
                        spectrum_bins=bins_raw,
                        include_spectrum=include_spectrum,
                    )
        except v6_backend.V6PathError as exc:
            self._send_v6_path_error(exc)
            return
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"audio analysis failed: {exc}"})
            return

        with self.server.v6_lock:
            self.server.audio_telemetry = result
        self._send_json(
            HTTPStatus.OK,
            result,
            extra_headers={
                "X-Render-Ms": f"{float(result.get('http_ms', 0.0)):.2f}",
                "X-Audio-Analysis-Ms": f"{float(result.get('analysis_ms', 0.0)):.2f}",
            },
        )

    def _handle_audio_telemetry_get(self, query: dict[str, list[str]]) -> None:
        raw_path = (query.get("path") or [""])[0].strip()
        include_spectrum = (query.get("spectrum") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        if raw_path:
            fps_vals = query.get("fps")
            fps = 30.0
            if fps_vals and fps_vals[0].strip():
                try:
                    fps = float(fps_vals[0])
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "fps must be numeric", "code": "ERR_INVALID_CONFIG"})
                    return
                if not (1.0 <= fps <= 240.0):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "fps must be between 1 and 240", "code": "ERR_INVALID_CONFIG"})
                    return
            try:
                rel_label, resolved = v6_backend.resolve_confined_path(
                    raw_path,
                    self.server.allowed_v6_roots(),
                    allowed_exts=v6_backend.AUDIO_EXTENSIONS,
                    must_exist=True,
                )
                result = v6_backend.analyze_audio_file(
                    resolved,
                    rel_label,
                    fps=fps,
                    include_spectrum=include_spectrum,
                )
            except v6_backend.V6PathError as exc:
                self._send_v6_path_error(exc)
                return
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"audio telemetry failed: {exc}"})
                return
            with self.server.v6_lock:
                self.server.audio_telemetry = result
            payload = dict(result)
            payload["loaded"] = True
            self._send_json(HTTPStatus.OK, payload, extra_headers={"X-Render-Ms": f"{float(result.get('http_ms', 0.0)):.2f}"})
            return

        with self.server.v6_lock:
            cached = self.server.audio_telemetry
        if cached is not None:
            payload = dict(cached)
            payload["loaded"] = True
            self._send_json(HTTPStatus.OK, payload)
            return

        auto = (query.get("auto") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        if auto:
            info = self.server.active_scene_info()
            scene_audio = v6_backend.extract_first_audio_file_from_scene(info["text"])
            if scene_audio:
                try:
                    rel_label, resolved = v6_backend.resolve_confined_path(
                        scene_audio,
                        self.server.allowed_v6_roots(),
                        allowed_exts=v6_backend.AUDIO_EXTENSIONS,
                        must_exist=True,
                    )
                    result = v6_backend.analyze_audio_file(
                        resolved,
                        rel_label,
                        fps=float(info.get("fps") or 30.0),
                        include_spectrum=include_spectrum,
                    )
                    with self.server.v6_lock:
                        self.server.audio_telemetry = result
                    payload = dict(result)
                    payload["loaded"] = True
                    self._send_json(HTTPStatus.OK, payload)
                    return
                except Exception:
                    pass
        self._send_json(HTTPStatus.OK, {"ok": True, "loaded": False, "telemetry": None})

    def _handle_director_status(self) -> None:
        with self.server.v6_lock:
            audit_cached = self.server.director_audit_cache
            audio_cached = self.server.audio_telemetry
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "gpu_available": v6_backend.is_gpu_backend_available(),
                "has_audit": audit_cached is not None,
                "last_audit_score": audit_cached.get("quality_score") if isinstance(audit_cached, dict) else None,
                "last_audit_grade": audit_cached.get("grade") if isinstance(audit_cached, dict) else None,
                "has_audio_telemetry": audio_cached is not None,
                "audio_bpm": audio_cached.get("bpm") if isinstance(audio_cached, dict) else None,
            },
        )

    def _resolve_director_scene_input(self, obj: dict[str, Any]) -> tuple[str | None, Path | None, Path | None]:
        """Resolve scene text, optional confined scene path, and effective asset root."""
        allowed_roots = self.server.allowed_v6_roots()
        raw_path = obj.get("rscene_path", obj.get("path"))
        inline = obj.get("scene", obj.get("rscene_text"))
        if raw_path is not None and str(raw_path).strip() != "":
            _rel, resolved = v6_backend.resolve_confined_path(
                raw_path,
                allowed_roots,
                allowed_exts=v6_backend.SCENE_EXTENSIONS,
                must_exist=True,
            )
            txt = resolved.read_text(encoding="utf-8", errors="replace")
            eff_root = self.server.asset_root if self.server.asset_root is not None else resolved.parent
            return txt, resolved, eff_root
        if isinstance(inline, str) and inline.strip():
            eff_root = self.server.asset_root
            return inline, None, eff_root
        return None, None, self.server.asset_root

    def _handle_director_check_layout(self) -> None:
        body = self._read_body()
        if body is None:
            return
        try:
            raw_text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Request must be UTF-8: {exc}"})
            return
        obj: dict[str, Any] = {}
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype or raw_text.lstrip().startswith("{"):
            try:
                parsed_obj = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON body: {exc}", "code": "ERR_INVALID_JSON"})
                return
            if not isinstance(parsed_obj, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
                return
            obj = parsed_obj
        else:
            obj = {"scene": raw_text}

        safe_raw = obj.get("safe_margin_ratio", 0.05)
        if isinstance(safe_raw, bool) or not isinstance(safe_raw, (int, float)) or not (0.01 <= float(safe_raw) <= 0.25):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "safe_margin_ratio must be in [0.01, 0.25]", "code": "ERR_INVALID_CONFIG"})
            return
        frame_raw = obj.get("frame", 0)
        if isinstance(frame_raw, bool) or not isinstance(frame_raw, int) or frame_raw < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "frame must be a non-negative integer", "code": "ERR_INVALID_CONFIG"})
            return

        allowed_roots = self.server.allowed_v6_roots()
        try:
            scene_text, _scene_path, eff_root = self._resolve_director_scene_input(obj)
            if scene_text is None:
                info = self.server.active_scene_info()
                scene_text = info["text"]
                if not scene_text.strip():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "active scene is empty", "code": "ERR_INVALID_CONFIG"})
                    return
            result = v6_backend.director_check_layout(
                scene_text,
                asset_root=eff_root,
                allowed_roots=allowed_roots,
                safe_margin_ratio=float(safe_raw),
                frame=frame_raw,
            )
        except v6_backend.V6PathError as exc:
            self._send_v6_path_error(exc)
            return
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"layout check failed: {exc}"})
            return

        self._send_json(HTTPStatus.OK, result, extra_headers={"X-Render-Ms": f"{float(result.get('elapsed_ms', 0.0)):.2f}"})

    def _handle_director_audit(self) -> None:
        obj, ok = self._read_json_body()
        if not ok:
            return
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return

        max_frames_raw = obj.get("max_frames", 36)
        if isinstance(max_frames_raw, bool) or not isinstance(max_frames_raw, int) or not (1 <= max_frames_raw <= 180):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "max_frames must be an integer in 1..180", "code": "ERR_INVALID_CONFIG"})
            return
        scale_w_raw = obj.get("scale_width", 640)
        if isinstance(scale_w_raw, bool) or not isinstance(scale_w_raw, int) or not (160 <= scale_w_raw <= 1920):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "scale_width must be an integer in 160..1920", "code": "ERR_INVALID_CONFIG"})
            return

        allowed_roots = self.server.allowed_v6_roots()
        video_path: Path | None = None
        try:
            raw_vid = obj.get("video_path")
            if raw_vid is not None and str(raw_vid).strip() != "":
                _vrel, video_path = v6_backend.resolve_confined_path(
                    raw_vid,
                    allowed_roots,
                    allowed_exts=v6_backend.VIDEO_EXTENSIONS,
                    must_exist=True,
                )
            scene_text, scene_path, eff_root = self._resolve_director_scene_input(obj)
            if video_path is None and scene_text is None:
                info = self.server.active_scene_info()
                scene_text = info["text"]
                if not scene_text.strip():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "active scene is empty", "code": "ERR_INVALID_CONFIG"})
                    return
            if scene_text is not None:
                v6_backend.validate_scene_media_paths(scene_text, allowed_roots)
        except v6_backend.V6PathError as exc:
            self._send_v6_path_error(exc)
            return

        if video_path is None and not self._check_binary():
            return
        if not self._acquire_render_slot():
            return
        try:
            result = v6_backend.director_audit(
                video_path=video_path,
                rscene_path=scene_path,
                rscene_text=scene_text,
                asset_root=eff_root,
                allowed_roots=allowed_roots,
                max_frames=max_frames_raw,
                scale_width=scale_w_raw,
                binary_path=self.server.binary_path,
            )
        except v6_backend.V6PathError as exc:
            self._send_v6_path_error(exc)
            return
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"director audit failed: {exc}"})
            return
        finally:
            self.server.render_semaphore.release()

        with self.server.v6_lock:
            self.server.director_audit_cache = result
        self._send_json(HTTPStatus.OK, result, extra_headers={"X-Render-Ms": f"{float(result.get('elapsed_ms', 0.0)):.2f}"})

    def _handle_director_self_heal(self) -> None:
        if not self._check_binary():
            return
        obj, ok = self._read_json_body()
        if not ok:
            return
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return

        max_iter_raw = obj.get("max_iterations", 3)
        if isinstance(max_iter_raw, bool) or not isinstance(max_iter_raw, int) or not (1 <= max_iter_raw <= 5):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "max_iterations must be an integer in 1..5", "code": "ERR_INVALID_CONFIG"})
            return
        apply_to_active = bool(obj.get("apply", False))
        use_demo_defective = bool(obj.get("use_demo_defective", False))
        allowed_roots = self.server.allowed_v6_roots()

        out_rscene: Path | None = None
        try:
            raw_out = obj.get("out_path", obj.get("out_rscene"))
            if raw_out is not None and str(raw_out).strip() != "":
                _orel, out_rscene = v6_backend.resolve_confined_path(
                    raw_out,
                    allowed_roots,
                    allowed_exts=v6_backend.SCENE_EXTENSIONS,
                    must_exist=False,
                )
            scene_text, scene_path, eff_root = self._resolve_director_scene_input(obj)
            if scene_text is None and not use_demo_defective:
                info = self.server.active_scene_info()
                scene_text = info["text"]
                if not scene_text.strip():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "active scene is empty", "code": "ERR_INVALID_CONFIG"})
                    return
            if scene_text is not None:
                v6_backend.validate_scene_media_paths(scene_text, allowed_roots)
        except v6_backend.V6PathError as exc:
            self._send_v6_path_error(exc)
            return

        if not self._acquire_render_slot():
            return
        try:
            result = v6_backend.director_self_heal(
                scene_text=scene_text,
                scene_path=scene_path,
                out_rscene=out_rscene,
                asset_root=eff_root,
                allowed_roots=allowed_roots,
                max_iterations=max_iter_raw,
                binary_path=self.server.binary_path,
                use_demo_defective=use_demo_defective,
            )
        except v6_backend.V6PathError as exc:
            self._send_v6_path_error(exc)
            return
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"self-heal failed: {exc}"})
            return
        finally:
            self.server.render_semaphore.release()

        applied = False
        patched_text = result.get("patched_scene")
        if apply_to_active and isinstance(patched_text, str) and patched_text.strip():
            sha = v5_timeline.sha256_text(patched_text)
            target_rel: str | None = None
            target_path: Path | None = None
            with self.server.state_lock:
                if self.server.active_rel is not None and self.server.scenes_dir is not None:
                    try:
                        target_rel, target_path = self.server.resolve_scene_rel(self.server.active_rel, must_exist=False)
                    except ScenePathError:
                        target_rel = None
                        target_path = None
            if target_path is not None and target_rel is not None:
                try:
                    target_path.write_text(patched_text, encoding="utf-8")
                    st = target_path.stat()
                    self.server.set_active_rel(target_rel)
                    self.server.hmr.notify_change(target_rel, sha, st.st_mtime_ns)
                    applied = True
                except OSError:
                    applied = False
            else:
                self.server.set_active_inline(patched_text)
                self.server.hmr.notify_change(None, sha, None)
                applied = True

        result["applied"] = applied
        with self.server.v6_lock:
            if isinstance(result.get("after_audit"), dict):
                self.server.director_audit_cache = result["after_audit"]
        self._send_json(HTTPStatus.OK, result, extra_headers={"X-Render-Ms": f"{float(result.get('elapsed_ms', 0.0)):.2f}"})

    def _handle_render_still(self) -> None:
        if not self._check_binary():
            return
        obj, ok = self._read_json_body()
        if not ok:
            return
        if not isinstance(obj, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "payload must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        info = self.server.active_scene_info()
        base_scene = info["text"]
        if isinstance(obj.get("scene"), str) and obj["scene"].strip():
            base_scene = obj["scene"]
        props = obj.get("props")
        if props is not None and not isinstance(props, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "props must be a JSON object", "code": "ERR_INVALID_CONFIG"})
            return
        scene_eff = v5_props.apply_props_to_scene(base_scene, props or {})
        if not scene_eff.strip():
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "scene script is empty", "code": "ERR_INVALID_CONFIG"})
            return
        native_w, native_h, fps, duration = v5_timeline.parse_scene_config(scene_eff)
        frame_raw = obj.get("frame", obj.get("f", 0))
        if isinstance(frame_raw, bool) or not isinstance(frame_raw, int) or frame_raw < 0 or frame_raw >= duration:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": f"frame must be an integer in [0, {duration})", "code": "ERR_INVALID_CONFIG"},
            )
            return
        has_w = "w" in obj or "width" in obj
        has_h = "h" in obj or "height" in obj
        if has_w or has_h:
            rw = obj.get("w", obj.get("width"))
            rh = obj.get("h", obj.get("height"))
            if isinstance(rw, bool) or isinstance(rh, bool) or not isinstance(rw, int) or not isinstance(rh, int):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "w and h must be integers", "code": "ERR_INVALID_CONFIG"})
                return
            if rw < 1 or rh < 1 or rw > 8192 or rh > 8192:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "still dimensions out of range", "code": "ERR_INVALID_CONFIG"})
                return
            out_w, out_h = rw, rh
        elif obj.get("scale") is not None:
            scale_raw = obj.get("scale")
            if isinstance(scale_raw, bool) or not isinstance(scale_raw, (int, float)) or not (0.1 <= float(scale_raw) <= 4.0):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "scale must be between 0.1 and 4.0", "code": "ERR_INVALID_CONFIG"})
                return
            out_w = max(2, int(round(native_w * float(scale_raw))))
            out_h = max(2, int(round(native_h * float(scale_raw))))
        else:
            out_w, out_h = v5_live.default_preview_dims(native_w, native_h)
        fmt = str(obj.get("format", "png")).strip().lower()
        if fmt not in ("png", "raw"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "format must be png or raw", "code": "ERR_INVALID_CONFIG"})
            return
        backend = str(obj.get("backend", "cpu")).strip().lower()
        if backend not in ("cpu", "gpu", "auto"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "backend must be cpu, gpu, or auto", "code": "ERR_INVALID_CONFIG"})
            return
        want_gpu = backend in ("gpu", "auto")
        if not self._acquire_render_slot():
            return
        actual_backend = "cpu"
        fallback_note: str | None = None
        gpu_ms_hdr: str | None = None
        content_type = "image/png" if fmt == "png" else "application/octet-stream"
        try:
            t0 = time.perf_counter()
            rendered_on_gpu = False
            if want_gpu:
                try:
                    body, meta = v6_backend.render_gpu_preview_frame(
                        scene_eff,
                        frame_raw,
                        out_w,
                        out_h,
                        fmt,
                        asset_root=self.server.asset_root,
                        allowed_roots=self.server.allowed_v6_roots(),
                    )
                    actual_backend = "gpu"
                    gpu_ms_hdr = f"{float(meta.get('gpu_ms', 0.0)):.2f}"
                    rendered_on_gpu = True
                except v6_backend.V6PathError as exc:
                    self._send_v6_path_error(exc)
                    return
                except Exception:
                    fallback_note = "gpu->cpu"
                    rendered_on_gpu = False
            if not rendered_on_gpu:
                if fmt == "png":
                    body, meta = v5_live.render_scene_png(
                        self.server.binary_path,
                        self.server.asset_root,
                        scene_eff,
                        frame_raw,
                        out_w,
                        out_h,
                        allow_proxy=True,
                        compress_level=1,
                    )
                else:
                    body, meta = v5_live.render_preview_frame(
                        self.server.binary_path,
                        self.server.asset_root,
                        scene_eff,
                        frame_raw,
                        out_w,
                        out_h,
                        allow_proxy=True,
                    )
                actual_backend = "cpu"
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except v5_live.RenderError as exc:
            status = HTTPStatus.GATEWAY_TIMEOUT if exc.code == "ERR_RENDER_TIMEOUT" else HTTPStatus.BAD_REQUEST
            payload_err: dict[str, Any] = {"ok": False, "error": exc.message, "code": exc.code}
            if exc.line is not None:
                payload_err["line"] = exc.line
            self._send_json(status, payload_err)
            return
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"still render failed: {exc}"})
            return
        finally:
            self.server.render_semaphore.release()
        still_headers = {
            "X-Render-Ms": f"{elapsed_ms:.2f}",
            "X-Render-Backend": actual_backend,
            "X-Frame-Width": str(out_w),
            "X-Frame-Height": str(out_h),
            "X-Frame-Index": str(frame_raw),
            "X-Render-Mode": str(meta.get("mode", "")),
            "X-Scene-Width": str(native_w),
            "X-Scene-Height": str(native_h),
            "X-Scene-Fps": str(fps),
            "X-Scene-Duration": str(duration),
            "X-Scene-Sha": v5_timeline.sha256_text(scene_eff),
        }
        if fallback_note:
            still_headers["X-Render-Fallback"] = fallback_note
        if gpu_ms_hdr is not None:
            still_headers["X-Gpu-Ms"] = gpu_ms_hdr
        self._send_bytes(
            HTTPStatus.OK,
            content_type,
            body,
            extra_headers=still_headers,
        )

    def _check_binary(self) -> bool:
        bin_path = self.server.binary_path
        if not (bin_path.is_file() and os.access(bin_path, os.X_OK)):
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {
                    "ok": False,
                    "error": f"Native Rattle binary not found or not executable: {bin_path}",
                    "hint": "Run ./scripts/build-stage0.sh first",
                },
            )
            return False
        return True

    def _handle_render_props(self) -> None:
        if not self._check_binary():
            return
        body = self._read_body()
        if body is None:
            return
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON inputProps: {exc}"})
            return
        if not isinstance(parsed, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "inputProps payload must be a JSON object"})
            return

        width, height, fps, duration = parse_props_config(parsed)
        props_str = json.dumps(parsed, separators=(",", ":"))
        if not self._acquire_render_slot():
            return
        t0 = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="remotion-props-") as tmpdir:
                cmd = [
                    str(self.server.render_video_script),
                    "--props",
                    props_str,
                    "--jobs",
                    str(self.server.jobs),
                    str(self.server.binary_path),
                    tmpdir,
                ]
                if self.server.asset_root is not None and self.server.asset_root_explicit:
                    cmd.extend(["--asset-root", str(self.server.asset_root)])
                try:
                    proc = subprocess.run(
                        cmd,
                        cwd=str(REPO_ROOT),
                        capture_output=True,
                        text=True,
                        timeout=self.server.render_timeout_sec,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    self._send_json(
                        HTTPStatus.GATEWAY_TIMEOUT,
                        {"ok": False, "error": f"Render timed out after {self.server.render_timeout_sec}s"},
                    )
                    return

                mp4_path = Path(tmpdir) / "remotion-rattle.mp4"
                if proc.returncode != 0 or not mp4_path.is_file():
                    self._send_script_failure("render-video.sh", proc)
                    return

                mp4_bytes = mp4_path.read_bytes()

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            self._send_bytes(
                HTTPStatus.OK,
                "video/mp4",
                mp4_bytes,
                extra_headers={
                    "X-Render-Ms": str(elapsed_ms),
                    "X-Scene-Width": str(width),
                    "X-Scene-Height": str(height),
                    "X-Scene-Fps": str(fps),
                    "X-Scene-Duration": str(duration),
                },
            )
        finally:
            self.server.render_semaphore.release()

    def _handle_render_scene(self) -> None:
        if not self._check_binary():
            return
        body = self._read_body()
        if body is None:
            return

        try:
            raw_text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Scene must be UTF-8 text: {exc}"})
            return

        content_type = (self.headers.get("Content-Type") or "").lower()
        scene_text = raw_text
        if "application/json" in content_type or raw_text.lstrip().startswith("{"):
            try:
                obj = json.loads(raw_text)
                if isinstance(obj, dict) and isinstance(obj.get("scene"), str):
                    scene_text = obj["scene"]
            except json.JSONDecodeError:
                pass

        if not scene_text.strip():
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Scene DSL script is empty"})
            return

        width, height, fps, duration = parse_scene_config(scene_text)
        if not self._acquire_render_slot():
            return
        t0 = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="remotion-scene-") as tmpdir:
                scene_file = Path(tmpdir) / "studio_scene.rscene"
                out_dir = Path(tmpdir) / "out"
                scene_file.write_text(scene_text, encoding="utf-8")

                cmd = [
                    str(self.server.render_scene_script),
                    str(scene_file),
                    str(out_dir),
                    "--jobs",
                    str(self.server.jobs),
                    "--bin",
                    str(self.server.binary_path),
                ]
                if self.server.asset_root is not None:
                    cmd.extend(["--asset-root", str(self.server.asset_root)])
                try:
                    proc = subprocess.run(
                        cmd,
                        cwd=str(REPO_ROOT),
                        capture_output=True,
                        text=True,
                        timeout=self.server.render_timeout_sec,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    self._send_json(
                        HTTPStatus.GATEWAY_TIMEOUT,
                        {"ok": False, "error": f"Scene render timed out after {self.server.render_timeout_sec}s"},
                    )
                    return

                mp4_path = out_dir / "scene.mp4"
                if proc.returncode != 0 or not mp4_path.is_file():
                    self._send_script_failure("render-scene.sh", proc)
                    return

                mp4_bytes = mp4_path.read_bytes()

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            self._send_bytes(
                HTTPStatus.OK,
                "video/mp4",
                mp4_bytes,
                extra_headers={
                    "X-Render-Ms": str(elapsed_ms),
                    "X-Scene-Width": str(width),
                    "X-Scene-Height": str(height),
                    "X-Scene-Fps": str(fps),
                    "X-Scene-Duration": str(duration),
                },
            )
        finally:
            self.server.render_semaphore.release()


def _split_env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the local Remotion Studio server with live native Rattle rendering endpoints."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Listen port (default: 8765)")
    parser.add_argument(
        "--studio",
        type=Path,
        default=DEFAULT_STUDIO_HTML,
        help=f"Path to studio HTML file (default: {DEFAULT_STUDIO_HTML})",
    )
    parser.add_argument(
        "--bin",
        type=Path,
        default=DEFAULT_BINARY,
        help=f"Path to native remotion-rattle binary (default: {DEFAULT_BINARY})",
    )
    parser.add_argument(
        "--specs-dir",
        type=Path,
        default=DEFAULT_SPECS_DIR,
        help=f"Path to AnTT specs directory (default: {DEFAULT_SPECS_DIR})",
    )
    parser.add_argument("--jobs", type=int, default=4, help="Parallel render worker count (default: 4)")
    parser.add_argument(
        "--allow-origin",
        action="append",
        default=None,
        metavar="ORIGIN",
        help=(
            "Allowed CORS origin (repeatable, comma-separated allowed). "
            "Loopback origins for the bound port are always allowed. "
            "Env: REMOTION_STUDIO_ALLOW_ORIGINS (comma-separated). Wildcard '*' is rejected."
        ),
    )
    parser.add_argument(
        "--auth-token",
        default=None,
        help="Require Authorization: Bearer <token> on /api/* POST routes (env: REMOTION_STUDIO_TOKEN; CLI overrides env).",
    )
    parser.add_argument(
        "--max-concurrent-renders",
        type=int,
        default=DEFAULT_MAX_CONCURRENT_RENDERS,
        help=f"Maximum concurrent render subprocesses (default: {DEFAULT_MAX_CONCURRENT_RENDERS}, min 1)",
    )
    parser.add_argument(
        "--max-request-threads",
        type=int,
        default=DEFAULT_MAX_REQUEST_THREADS,
        help=f"Maximum concurrent request handler threads (default: {DEFAULT_MAX_REQUEST_THREADS}, min 1)",
    )
    parser.add_argument(
        "--max-body-bytes",
        type=int,
        default=None,
        help=(
            f"Maximum POST body size in bytes (default: {DEFAULT_MAX_BODY_BYTES} = 16 MiB; "
            "env: REMOTION_STUDIO_MAX_BODY_BYTES)."
        ),
    )
    parser.add_argument(
        "--asset-root",
        default=None,
        metavar="DIR",
        help=(
            "Asset root passed to render-scene.sh via --asset-root (default: repo root; "
            "pass '' or --no-asset-root to omit the flag)."
        ),
    )
    parser.add_argument(
        "--no-asset-root",
        action="store_true",
        help="Do not pass --asset-root to render scripts (engine defaults to its CWD).",
    )
    parser.add_argument(
        "--render-scene-script",
        type=Path,
        default=None,
        help=f"Path to render-scene.sh (default: {RENDER_SCENE_SCRIPT})",
    )
    parser.add_argument(
        "--render-video-script",
        type=Path,
        default=None,
        help=f"Path to render-video.sh (default: {RENDER_VIDEO_SCRIPT})",
    )
    parser.add_argument(
        "--scenes-dir",
        type=Path,
        default=None,
        help="Directory scanned for .rscene compositions (default: repo examples/ when present)",
    )
    parser.add_argument(
        "--scene",
        type=Path,
        default=None,
        help="Initial active .rscene scene path (absolute or relative to --scenes-dir)",
    )
    parser.add_argument(
        "--max-sse-clients",
        type=int,
        default=DEFAULT_MAX_SSE_CLIENTS,
        help=f"Maximum concurrent SSE clients for /api/hmr and /api/jobs/*/events (default: {DEFAULT_MAX_SSE_CLIENTS})",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    allow_origins: list[str] = []
    for item in args.allow_origin or []:
        allow_origins.extend(x.strip() for x in item.split(",") if x.strip())
    allow_origins.extend(_split_env_list("REMOTION_STUDIO_ALLOW_ORIGINS"))
    if any(o == "*" for o in allow_origins):
        sys.stderr.write("error: wildcard CORS origin '*' is not allowed; pass explicit --allow-origin values.\n")
        raise SystemExit(2)

    auth_token = args.auth_token
    if auth_token is None:
        auth_token = os.environ.get("REMOTION_STUDIO_TOKEN", "")
    auth_token = (auth_token or "").strip() or None

    if not is_loopback_host(args.host) and not auth_token:
        sys.stderr.write(
            "error: refusing to bind non-loopback host "
            f"'{args.host}' without authentication. Configure --auth-token or "
            "REMOTION_STUDIO_TOKEN (auth token required for remote exposure).\n"
        )
        raise SystemExit(2)

    max_body_bytes = args.max_body_bytes
    if max_body_bytes is None:
        env_body = os.environ.get("REMOTION_STUDIO_MAX_BODY_BYTES", "").strip()
        if env_body:
            try:
                max_body_bytes = int(env_body)
            except ValueError:
                sys.stderr.write(f"error: REMOTION_STUDIO_MAX_BODY_BYTES must be an integer (got {env_body!r})\n")
                raise SystemExit(2)
        else:
            max_body_bytes = DEFAULT_MAX_BODY_BYTES
    if max_body_bytes < 1:
        sys.stderr.write("error: --max-body-bytes must be >= 1\n")
        raise SystemExit(2)

    if args.no_asset_root:
        asset_root: Path | None = None
        asset_root_explicit = False
    elif args.asset_root is None:
        asset_root = REPO_ROOT
        asset_root_explicit = False
    elif str(args.asset_root).strip() == "":
        asset_root = None
        asset_root_explicit = False
    else:
        ar = Path(args.asset_root).expanduser()
        if not ar.is_absolute():
            ar = (Path.cwd() / ar).resolve()
        asset_root = ar
        asset_root_explicit = True

    specs = count_antt_specs(args.specs_dir)
    bin_ready = args.bin.is_file() and os.access(args.bin, os.X_OK)

    server = StudioServer(
        (args.host, args.port),
        studio_html=args.studio,
        binary_path=args.bin,
        specs_dir=args.specs_dir,
        jobs=args.jobs,
        asset_root=asset_root,
        asset_root_explicit=asset_root_explicit,
        render_scene_script=args.render_scene_script,
        render_video_script=args.render_video_script,
        allow_origins=allow_origins,
        auth_token=auth_token,
        max_body_bytes=max_body_bytes,
        max_concurrent_renders=args.max_concurrent_renders,
        max_request_threads=args.max_request_threads,
        max_sse_clients=args.max_sse_clients,
        scenes_dir=args.scenes_dir,
        scene_path=args.scene,
    )

    bound_host, bound_port = server.server_address[0], server.server_address[1]
    print("==> Remotion in Rattle Studio Server (v5.0)")
    print(f"    URL          : http://{bound_host}:{bound_port}/")
    print(f"    Studio HTML  : {args.studio} ({'ready' if args.studio.is_file() else 'missing'})")
    print(f"    Rattle Binary: {args.bin} ({'executable' if bin_ready else 'missing'})")
    print(
        f"    AnTT Specs   : {specs['declarations']} declarations "
        f"({specs['theorems']} theorems, {specs['holes']} holes)"
    )
    print("    Endpoints    : GET /api/health, POST /api/render-props, POST /api/render-scene")
    print(f"    Workers      : {args.jobs} parallel native Rattle processes")
    print(f"    CORS Origins : {', '.join(server.allow_origins)}")
    print(f"    Auth Token   : {'enabled (Bearer required on /api/* POST)' if auth_token else 'disabled (loopback only)'}")
    print(
        f"    Limits       : max body {server.max_body_bytes} bytes, "
        f"max renders {server.max_concurrent_renders}, max threads {server.max_request_threads}"
    )
    print(f"    Asset Root   : {server.asset_root if server.asset_root is not None else '(omitted)'}")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n==> Shutting down Studio server.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
