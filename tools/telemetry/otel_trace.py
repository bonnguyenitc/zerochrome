#!/usr/bin/env python3
"""OpenTelemetry-compatible tracing + render wrapper (tools/telemetry).

Pure Python stdlib implementation of an OTLP/JSON span pipeline:
  - `Tracer.start_span(name, attributes)` context manager -> spans with
    traceId (32 hex), spanId (16 hex), parentSpanId, name, kind,
    startTimeUnixNano / endTimeUnixNano (strings per OTLP/JSON proto3 int64
    JSON mapping), attributes [{key, value:{stringValue|intValue|doubleValue|
    boolValue}}], status {code} and events [...].
  - `export_json(path)` writes OTLP/JSON `{"resourceSpans":[...]}`.
  - `export_otlp_http(url, headers)` POSTs the payload to an OTLP HTTP/JSON
    collector endpoint using urllib.
  - `render_with_tracing(...)` runs a real multi-chunk Rattle render with a
    parent `render-media` span and per-chunk `render-chunk` child spans
    carrying width/height/fps/frames/duration_ms and sha256 completion events.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional

TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")

STATUS_UNSET = 0
STATUS_OK = 1
STATUS_ERROR = 2


def _encode_value(value: Any) -> Dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": bool(value)}
    if isinstance(value, int):
        # OTLP/JSON proto3 mapping encodes int64 as a JSON string.
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": float(value)}
    return {"stringValue": str(value)}


def encode_attributes(attributes: Optional[Dict[str, Any]]
                      ) -> List[Dict[str, Any]]:
    if not attributes:
        return []
    out = []
    for key in sorted(attributes.keys()):
        out.append({"key": str(key), "value": _encode_value(attributes[key])})
    return out


def _status_code(code: Any) -> int:
    if isinstance(code, int):
        return code
    if isinstance(code, str):
        c = code.upper()
        if c in ("OK", "STATUS_CODE_OK"):
            return STATUS_OK
        if c in ("ERROR", "STATUS_CODE_ERROR"):
            return STATUS_ERROR
        return STATUS_UNSET
    return STATUS_UNSET


class Span:
    """A single OTel span (OTLP/JSON-compatible)."""

    def __init__(self, tracer: "Tracer", name: str,
                 attributes: Optional[Dict[str, Any]] = None,
                 kind: str = "SPAN_KIND_INTERNAL",
                 parent_span_id: Optional[str] = None):
        self.tracer = tracer
        self.trace_id = tracer.trace_id
        self.span_id = secrets.token_hex(8)
        self.parent_span_id = parent_span_id
        self.name = name
        self.kind = kind
        self.start_time_ns = time.time_ns()
        self.end_time_ns: Optional[int] = None
        self.attributes: Dict[str, Any] = dict(attributes or {})
        self.status_code = STATUS_UNSET
        self.events: List[Dict[str, Any]] = []
        self._ended = False

    def set_attribute(self, key: str, value: Any) -> "Span":
        self.attributes[str(key)] = value
        return self

    def set_attributes(self, attrs: Dict[str, Any]) -> "Span":
        for k, v in attrs.items():
            self.attributes[str(k)] = v
        return self

    def set_status(self, code: Any) -> "Span":
        self.status_code = _status_code(code)
        return self

    def add_event(self, name: str,
                  attributes: Optional[Dict[str, Any]] = None,
                  time_ns: Optional[int] = None) -> "Span":
        self.events.append({
            "name": name,
            "timeUnixNano": str(int(time.time_ns() if time_ns is None
                                    else time_ns)),
            "attributes": encode_attributes(attributes),
        })
        return self

    def end(self, status_code: Any = None) -> "Span":
        if self._ended:
            return self
        if status_code is not None:
            self.set_status(status_code)
        self.end_time_ns = time.time_ns()
        self._ended = True
        self.tracer._register_span(self)
        return self

    def duration_ms(self) -> float:
        end = self.end_time_ns if self.end_time_ns is not None else \
            time.time_ns()
        return max(0.0, (end - self.start_time_ns) / 1_000_000.0)

    def to_otlp(self) -> Dict[str, Any]:
        end = self.end_time_ns if self.end_time_ns is not None else \
            time.time_ns()
        return {
            "traceId": self.trace_id,
            "spanId": self.span_id,
            "parentSpanId": self.parent_span_id or "",
            "name": self.name,
            "kind": self.kind,
            "startTimeUnixNano": str(int(self.start_time_ns)),
            "endTimeUnixNano": str(int(end)),
            "attributes": encode_attributes(self.attributes),
            "status": {"code": int(self.status_code)},
            "events": list(self.events),
        }


class Tracer:
    """Minimal OpenTelemetry-compatible tracer with OTLP/JSON export."""

    def __init__(self, service_name: str = "remotion-rattle",
                 resource_attributes: Optional[Dict[str, Any]] = None,
                 trace_id: Optional[str] = None,
                 scope_name: str = "remotion-rattle.telemetry",
                 scope_version: str = "1.0.0",
                 service_version: Optional[str] = None):
        if trace_id is None:
            trace_id = secrets.token_hex(16)
        if not TRACE_ID_RE.match(trace_id):
            raise ValueError("trace_id must be 32 lowercase hex characters")
        self.trace_id = trace_id
        self.service_name = service_name
        self.scope_name = scope_name
        self.scope_version = scope_version
        self.resource_attributes: Dict[str, Any] = dict(
            resource_attributes or {})
        self.resource_attributes.setdefault("service.name", service_name)
        self.resource_attributes.setdefault(
            "telemetry.sdk.name", "remotion-rattle-otel")
        self.resource_attributes.setdefault(
            "telemetry.sdk.language", "python")
        self.resource_attributes.setdefault(
            "telemetry.sdk.version", scope_version)
        if service_version is not None:
            self.resource_attributes.setdefault(
                "service.version", service_version)
        self.spans: List[Span] = []
        self._stack: List[Span] = []

    def _register_span(self, span: Span) -> None:
        if span not in self.spans:
            self.spans.append(span)

    def current_span(self) -> Optional[Span]:
        return self._stack[-1] if self._stack else None

    @contextmanager
    def start_span(self, name: str,
                   attributes: Optional[Dict[str, Any]] = None,
                   kind: str = "SPAN_KIND_INTERNAL",
                   parent: Optional[Span] = None):
        parent_span = parent if parent is not None else self.current_span()
        span = Span(
            self, name, attributes=attributes, kind=kind,
            parent_span_id=parent_span.span_id if parent_span else None)
        self._stack.append(span)
        try:
            yield span
        except BaseException as exc:
            span.add_event("exception", {
                "exception.type": type(exc).__name__,
                "exception.message": str(exc),
            })
            try:
                span.end(STATUS_ERROR)
            finally:
                if self._stack and self._stack[-1] is span:
                    self._stack.pop()
            raise
        else:
            if not span._ended:
                if span.status_code == STATUS_UNSET:
                    span.set_status(STATUS_OK)
                span.end()
            if self._stack and self._stack[-1] is span:
                self._stack.pop()

    def build_payload(self) -> Dict[str, Any]:
        return {
            "resourceSpans": [{
                "resource": {
                    "attributes": encode_attributes(self.resource_attributes),
                },
                "scopeSpans": [{
                    "scope": {
                        "name": self.scope_name,
                        "version": self.scope_version,
                    },
                    "spans": [s.to_otlp() for s in self.spans],
                }],
            }],
        }

    def export_json(self, path: str) -> Dict[str, Any]:
        payload = self.build_payload()
        d = os.path.dirname(os.path.abspath(path))
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, "w") as f:
            json.dump(payload, f, indent=2)
        return payload

    def export_otlp_http(self, url: str,
                         headers: Optional[Dict[str, str]] = None,
                         timeout: float = 10.0) -> Dict[str, Any]:
        payload = self.build_payload()
        body = json.dumps(payload).encode("utf-8")
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(
            url, data=body, headers=req_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = resp.status
                resp_body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            resp_body = exc.read().decode("utf-8", "replace")
            raise RuntimeError(
                f"OTLP HTTP export failed status={exc.code}: {resp_body}"
            ) from exc
        return {
            "url": url,
            "status": status,
            "bytes_sent": len(body),
            "response_body": resp_body,
            "span_count": len(self.spans),
        }


# ---------------------------------------------------------------------------
# Rattle multi-chunk render integration
# ---------------------------------------------------------------------------

_CONFIG_RE = re.compile(r"^\s*CONFIG\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)")
_RENDER_RE = re.compile(r"^\s*RENDER\b", re.IGNORECASE)


def _parse_scene_config(scene_text: str) -> Dict[str, int]:
    for line in scene_text.splitlines():
        m = _CONFIG_RE.match(line)
        if m:
            return {
                "width": int(m.group(1)),
                "height": int(m.group(2)),
                "fps": int(m.group(3)),
                "frames": int(m.group(4)),
            }
    raise ValueError("scene missing CONFIG line")


def _scene_body_without_render(scene_text: str) -> str:
    lines = [l for l in scene_text.splitlines() if not _RENDER_RE.match(l)]
    return "\n".join(lines)


def render_with_tracing(binary: str, scene_path: str, *,
                        chunks: int = 4,
                        asset_root: Optional[str] = None,
                        tracer: Optional[Tracer] = None,
                        export_json_path: Optional[str] = None,
                        otlp_url: Optional[str] = None,
                        otlp_headers: Optional[Dict[str, str]] = None,
                        timeout: float = 120.0,
                        max_pixels: Optional[int] = None) -> Dict[str, Any]:
    """Run a real multi-chunk Rattle render instrumented with OTel spans.

    Chunks are rendered via `RENDER raw <start> <end>` to stdout pipes (no raw
    dump files on disk). A parent `render-media` span contains one
    `render-chunk` child span per chunk; each child records
    `frame.start`/`frame.end`/`frames`/`width`/`height`/`fps` plus a
    `chunk-complete` event carrying `sha256`, `bytes`, `duration_ms` and the
    parent records `render-complete` with the combined `sha256`.
    """
    with open(scene_path, "r") as f:
        scene_text = f.read()
    cfg = _parse_scene_config(scene_text)
    width = cfg["width"]
    height = cfg["height"]
    fps_num = cfg["fps"]
    fps_den = 1
    total_frames = cfg["frames"]
    if chunks <= 0:
        raise ValueError("chunks must be >= 1")
    chunks = min(chunks, total_frames)
    own_tracer = tracer is None
    if tracer is None:
        tracer = Tracer(service_name="remotion-rattle")
    body = _scene_body_without_render(scene_text)
    frame_px_bytes = width * height * 3
    span_attrs = {
        "width": width, "height": height,
        "fps": float(fps_num) / fps_den,
        "fps_num": fps_num, "fps_den": fps_den,
        "frames": total_frames, "chunks": chunks,
        "codec": "raw-rgb24", "binary": binary,
    }
    chunks_out: List[Dict[str, Any]] = []
    combined = hashlib.sha256()
    total_bytes = 0
    t_render_start = time.perf_counter()

    with tracer.start_span("render-media", span_attrs) as parent:
        for i in range(chunks):
            start = (total_frames * i) // chunks
            end = (total_frames * (i + 1)) // chunks
            nframes = end - start
            chunk_attrs = {
                "chunk.index": i,
                "chunk.count": chunks,
                "frame.start": start,
                "frame.end": end,
                "frames": nframes,
                "width": width,
                "height": height,
                "fps": float(fps_num) / fps_den,
            }
            with tracer.start_span("render-chunk", chunk_attrs) as chunk_span:
                t0 = time.perf_counter()
                cmd = [binary]
                if max_pixels is not None:
                    cmd += ["--max-pixels", str(max_pixels)]
                if asset_root is not None:
                    cmd += ["--asset-root", asset_root]
                chunk_scene = (f"RENDER raw {start} {end}\n" + body + "\n")
                res = subprocess.run(
                    cmd, input=chunk_scene.encode("utf-8"),
                    capture_output=True, timeout=timeout)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if res.returncode != 0:
                    err_text = res.stderr.decode("utf-8", "replace")
                    chunk_span.add_event("chunk-error", {
                        "returncode": res.returncode,
                        "stderr_tail": err_text[-300:],
                    })
                    chunk_span.set_status(STATUS_ERROR)
                    raise RuntimeError(
                        f"chunk {i} render failed rc={res.returncode}: "
                        f"{err_text[-300:]}")
                out = res.stdout
                expected = frame_px_bytes * nframes
                if len(out) != expected:
                    chunk_span.add_event("chunk-size-mismatch", {
                        "expected_bytes": expected, "actual_bytes": len(out),
                    })
                    chunk_span.set_status(STATUS_ERROR)
                    raise RuntimeError(
                        f"chunk {i} produced {len(out)} bytes; expected "
                        f"{expected}")
                sha = hashlib.sha256(out).hexdigest()
                combined.update(out)
                total_bytes += len(out)
                chunk_span.set_attribute("bytes", len(out))
                chunk_span.set_attribute("sha256", sha)
                chunk_span.set_attribute(
                    "duration_ms", round(elapsed_ms, 3))
                chunk_span.add_event("chunk-complete", {
                    "sha256": sha,
                    "bytes": len(out),
                    "duration_ms": round(elapsed_ms, 3),
                    "frame.start": start,
                    "frame.end": end,
                    "frames": nframes,
                })
                chunk_span.set_status(STATUS_OK)
                chunks_out.append({
                    "index": i, "frame_start": start, "frame_end": end,
                    "frames": nframes, "bytes": len(out),
                    "sha256": sha,
                    "duration_ms": round(elapsed_ms, 3),
                })
        total_ms = (time.perf_counter() - t_render_start) * 1000.0
        full_sha = combined.hexdigest()
        parent.set_attribute("total_bytes", total_bytes)
        parent.set_attribute("sha256", full_sha)
        parent.set_attribute("duration_ms", round(total_ms, 3))
        parent.add_event("render-complete", {
            "sha256": full_sha,
            "bytes": total_bytes,
            "duration_ms": round(total_ms, 3),
            "frames": total_frames,
            "chunks": chunks,
        })
        parent.set_status(STATUS_OK)

    result: Dict[str, Any] = {
        "trace_id": tracer.trace_id,
        "span_count": len(tracer.spans),
        "width": width, "height": height,
        "fps_num": fps_num, "fps_den": fps_den,
        "frames": total_frames,
        "chunks": chunks_out,
        "total_bytes": total_bytes,
        "sha256": full_sha,
        "duration_ms": round(total_ms, 3),
    }
    if export_json_path:
        tracer.export_json(export_json_path)
        result["export_json_path"] = export_json_path
    if otlp_url:
        result["otlp_http"] = tracer.export_otlp_http(
            otlp_url, headers=otlp_headers)
    if own_tracer:
        result["tracer_owned"] = True
    return result


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 3:
        print("usage: otel_trace.py <rattle-binary> <scene.rscene> "
              "[chunks] [otlp-url]")
        sys.exit(2)
    nchunks = int(sys.argv[3]) if len(sys.argv) > 3 else 4
    url = sys.argv[4] if len(sys.argv) > 4 else None
    summary = render_with_tracing(
        sys.argv[1], sys.argv[2], chunks=nchunks,
        export_json_path="/tmp/rr_trace.json", otlp_url=url)
    print(json.dumps(summary, indent=2))
