#!/usr/bin/env python3
"""Test suite for tools/telemetry/otel_trace.py.

Validates:
  - Tracer span nesting, parent/child IDs, attributes, events, error status
  - OTLP/JSON export structure written to /tmp/p1_telemetry_trace.json
  - Real multi-chunk Rattle render wrapped in `render-media` -> 4
    `render-chunk` spans with width/height/fps/frames/duration_ms/sha256
  - Combined chunk sha256 equals a full single-pass Rattle render
  - OTLP HTTP POST received by a local 127.0.0.1 ephemeral-port HTTP server
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import otel_trace as ot  # noqa: E402

RATTLE = os.path.join(REPO_ROOT, "build", "remotion-rattle")
TRACE_JSON = "/tmp/p1_telemetry_trace.json"
SCENE_PATH = "/tmp/p1_telemetry_scene.rscene"
REPORT_PATH = "/tmp/p1_telemetry_report.json"

W, H, FPS, FRAMES = 64, 36, 30, 12
CHUNKS = 4

RESULTS = []


def record(name: str, passed: bool, detail: dict) -> None:
    RESULTS.append({"name": name, "passed": bool(passed), "detail": detail})
    print(f"[{'PASS' if passed else 'FAIL'}] {name}: "
          f"{json.dumps(detail, default=str)[:700]}")


class _Handler(http.server.BaseHTTPRequestHandler):
    received = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:
            parsed = None
        _Handler.received.append({
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "bytes": len(body),
            "body": parsed,
        })
        resp = b'{"partialSuccess":{}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)

    def log_message(self, *args):
        return


def attr_map(otlp_attrs):
    out = {}
    for item in otlp_attrs or []:
        val = item.get("value", {})
        if "stringValue" in val:
            out[item["key"]] = val["stringValue"]
        elif "intValue" in val:
            v = val["intValue"]
            out[item["key"]] = int(v) if isinstance(v, (int, str)) else v
        elif "doubleValue" in val:
            out[item["key"]] = float(val["doubleValue"])
        elif "boolValue" in val:
            out[item["key"]] = bool(val["boolValue"])
        else:
            out[item["key"]] = val
    return out


def main() -> int:
    server = None
    try:
        if not os.path.exists(RATTLE):
            raise RuntimeError(f"Rattle ELF missing: {RATTLE}")

        # ------------------------------------------------------------------
        # 1. Basic nested span API + exception status
        # ------------------------------------------------------------------
        t_basic = ot.Tracer(service_name="rr-basic-test",
                            resource_attributes={"env": "devbox"})
        with t_basic.start_span("parent", {"a": 1, "b": 2.5, "c": True,
                                           "d": "txt"}) as p:
            with t_basic.start_span("child", {"child_key": "v"}) as c:
                c.add_event("step", {"n": 3})
                time.sleep(0.001)
            try:
                with t_basic.start_span("failing", {"k": "v"}) as fsp:
                    raise ValueError("boom")
            except ValueError:
                pass
            time.sleep(0.001)
        spans_basic = [s.to_otlp() for s in t_basic.spans]
        by_name = {s["name"]: s for s in spans_basic}
        basic_ok = (
            len(spans_basic) == 3 and
            re.match(r"^[0-9a-f]{32}$", t_basic.trace_id) and
            all(re.match(r"^[0-9a-f]{16}$", s["spanId"])
                for s in spans_basic) and
            len({s["spanId"] for s in spans_basic}) == 3 and
            by_name["parent"]["parentSpanId"] == "" and
            by_name["child"]["parentSpanId"] == by_name["parent"]["spanId"] and
            by_name["failing"]["parentSpanId"] ==
            by_name["parent"]["spanId"] and
            by_name["parent"]["status"]["code"] == 1 and
            by_name["child"]["status"]["code"] == 1 and
            by_name["failing"]["status"]["code"] == 2 and
            any(ev["name"] == "exception" for ev in by_name["failing"]["events"]) and
            any(ev["name"] == "step" for ev in by_name["child"]["events"]) and
            (int(by_name["parent"]["endTimeUnixNano"]) >=
             int(by_name["parent"]["startTimeUnixNano"])) and
            attr_map(by_name["parent"]["attributes"]) ==
            {"a": 1, "b": 2.5, "c": True, "d": "txt"})
        record("tracer_nested_spans_and_status", basic_ok, {
            "span_count": len(spans_basic),
            "names": [s["name"] for s in spans_basic],
            "parent_span_id_links": {
                s["name"]: s["parentSpanId"] for s in spans_basic},
            "status_codes": {s["name"]: s["status"]["code"]
                             for s in spans_basic},
        })

        # ------------------------------------------------------------------
        # 2. Write test scene + start local OTLP HTTP server
        # ------------------------------------------------------------------
        half = FRAMES // 2
        with open(SCENE_PATH, "w") as f:
            f.write(
                "RSCENE\n"
                f"CONFIG {W} {H} {FPS} {FRAMES}\n"
                f"BG 0 {half} {W // 2} {H // 2} 20 30 40 50\n"
                f"BG {half} {FRAMES - half} {W // 3} {H // 3} 60 90 120 200\n")

        server = socketserver.ThreadingTCPServer(
            ("127.0.0.1", 0), _Handler)
        server.daemon_threads = True
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        otlp_url = f"http://127.0.0.1:{port}/v1/traces"

        # ------------------------------------------------------------------
        # 3. Real multi-chunk render with tracing + JSON + OTLP HTTP export
        # ------------------------------------------------------------------
        tracer = ot.Tracer(service_name="remotion-rattle-test",
                           resource_attributes={"deployment.environment": "devbox"},
                           service_version="p1")
        result = ot.render_with_tracing(
            RATTLE, SCENE_PATH, chunks=CHUNKS,
            asset_root="/tmp", tracer=tracer,
            export_json_path=TRACE_JSON, otlp_url=otlp_url,
            otlp_headers={"X-RR-Test": "telemetry-ok"})

        expected_chunk_bytes = W * H * 3 * (FRAMES // CHUNKS)
        expected_total = W * H * 3 * FRAMES

        # Independent single-pass render to compare combined sha256
        with open(SCENE_PATH, "r") as f:
            scene_text = f.read()
        body = "\n".join(l for l in scene_text.splitlines()
                         if not l.strip().upper().startswith("RENDER"))
        full = subprocess.run(
            [RATTLE, "--asset-root", "/tmp"],
            input=(f"RENDER raw 0 {FRAMES}\n" + body + "\n").encode(),
            capture_output=True, timeout=60)
        full_sha = hashlib.sha256(full.stdout).hexdigest()

        spans_otlp = [s.to_otlp() for s in tracer.spans]
        parents = [s for s in spans_otlp if s["name"] == "render-media"]
        children = [s for s in spans_otlp if s["name"] == "render-chunk"]
        parent = parents[0] if parents else None
        render_ok = (
            full.returncode == 0 and
            result["total_bytes"] == expected_total and
            full_sha == result["sha256"] and
            len(tracer.spans) == 1 + CHUNKS and
            len(parents) == 1 and len(children) == CHUNKS and
            all(c["bytes"] == expected_chunk_bytes for c in result["chunks"]) and
            all(s["traceId"] == tracer.trace_id for s in spans_otlp) and
            all(s["parentSpanId"] == parent["spanId"] for s in children) and
            parent["parentSpanId"] == "")
        chunk_events_ok = all(
            any(ev["name"] == "chunk-complete" and
                re.match(r"^[0-9a-f]{64}$",
                         attr_map(ev["attributes"]).get("sha256", ""))
                for ev in s["events"]) for s in children)
        parent_attrs = attr_map(parent["attributes"])
        parent_event_ok = any(
            ev["name"] == "render-complete" and
            attr_map(ev["attributes"]).get("sha256") == result["sha256"]
            for ev in parent["events"])
        durations_ok = all(
            int(s["endTimeUnixNano"]) >= int(s["startTimeUnixNano"])
            for s in spans_otlp) and parent_attrs.get("duration_ms", -1) >= 0
        record("render_with_tracing_spans", (
            render_ok and chunk_events_ok and parent_event_ok and
            durations_ok and
            parent_attrs.get("width") == W and
            parent_attrs.get("height") == H and
            int(parent_attrs.get("fps", 0)) == FPS and
            parent_attrs.get("frames") == FRAMES and
            parent_attrs.get("sha256") == full_sha and
            all(attr_map(s["attributes"]).get("frames") == FRAMES // CHUNKS
                for s in children)), {
            "total_bytes": result["total_bytes"],
            "expected_total_bytes": expected_total,
            "combined_sha256": result["sha256"],
            "full_render_sha256": full_sha,
            "span_count": len(spans_otlp),
            "parent_attrs": parent_attrs,
            "chunk_durations_ms": [c["duration_ms"]
                                   for c in result["chunks"]],
            "chunk_events_ok": chunk_events_ok,
            "parent_event_ok": parent_event_ok,
            "durations_ok": durations_ok,
            "trace_id": tracer.trace_id,
        })

        # ------------------------------------------------------------------
        # 4. Validate OTLP/JSON file on disk
        # ------------------------------------------------------------------
        with open(TRACE_JSON, "r") as f:
            payload = json.load(f)
        rs = payload.get("resourceSpans", [])
        scope_spans = rs[0].get("scopeSpans", []) if rs else []
        file_spans = scope_spans[0].get("spans", []) if scope_spans else []
        res_attrs = attr_map(rs[0]["resource"]["attributes"]) if rs else {}
        required_keys = {
            "traceId", "spanId", "parentSpanId", "name", "kind",
            "startTimeUnixNano", "endTimeUnixNano", "attributes", "status",
            "events"}
        json_ok = (
            len(rs) == 1 and len(scope_spans) == 1 and
            res_attrs.get("service.name") == "remotion-rattle-test" and
            scope_spans[0]["scope"]["name"] == "remotion-rattle.telemetry" and
            len(file_spans) == 1 + CHUNKS and
            all(required_keys.issubset(set(s.keys())) for s in file_spans) and
            all(s["traceId"] == tracer.trace_id for s in file_spans) and
            all(re.match(r"^[0-9a-f]{16}$", s["spanId"])
                for s in file_spans) and
            all(int(s["endTimeUnixNano"]) >= int(s["startTimeUnixNano"])
                for s in file_spans) and
            all(s["status"]["code"] == 1 for s in file_spans) and
            all(isinstance(s["attributes"], list) for s in file_spans) and
            all(all("key" in a and "value" in a for a in s["attributes"])
                for s in file_spans))
        record("export_json_otlp_structure", json_ok, {
            "trace_json": TRACE_JSON,
            "file_bytes": os.path.getsize(TRACE_JSON),
            "resource_attributes": res_attrs,
            "scope": scope_spans[0]["scope"] if scope_spans else None,
            "span_count": len(file_spans),
            "span_names": [s["name"] for s in file_spans],
        })

        # ------------------------------------------------------------------
        # 5. OTLP HTTP POST received by local test server
        # ------------------------------------------------------------------
        time.sleep(0.05)
        rec = _Handler.received
        http_ok = False
        http_detail = {"received_count": len(rec)}
        if rec:
            r0 = rec[0]
            rbody = r0["body"] or {}
            rr = (rbody.get("resourceSpans") or [])
            rspans = (rr[0].get("scopeSpans", [{}])[0].get("spans", [])
                      if rr else [])
            http_ok = (
                len(rec) == 1 and
                r0["path"] == "/v1/traces" and
                r0["headers"].get("content-type", "").startswith(
                    "application/json") and
                r0["headers"].get("x-rr-test") == "telemetry-ok" and
                len(rspans) == 1 + CHUNKS and
                all(s["traceId"] == tracer.trace_id for s in rspans) and
                res_attrs.get("service.name") == "remotion-rattle-test")
            http_detail.update({
                "path": r0["path"],
                "bytes": r0["bytes"],
                "content_type": r0["headers"].get("content-type"),
                "custom_header": r0["headers"].get("x-rr-test"),
                "expected_trace_id": tracer.trace_id,
                "received_span_count": len(rspans),
                "received_trace_ids": sorted({s["traceId"] for s in rspans}),
                "http_result": result.get("otlp_http"),
            })
        record("export_otlp_http_local_collector", http_ok, http_detail)

    except Exception as exc:
        record("suite_exception", False, {"error": repr(exc)})
    finally:
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        for p in (SCENE_PATH, TRACE_JSON):
            try:
                if p != TRACE_JSON and os.path.exists(p):
                    os.unlink(p)
            except OSError:
                pass

    all_ok = bool(RESULTS) and all(r["passed"] for r in RESULTS)
    report = {
        "suite": "tools/telemetry/test_telemetry.py",
        "all_passed": all_ok,
        "results": RESULTS,
    }
    with open(REPORT_PATH, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\n=== telemetry: {'ALL PASS' if all_ok else 'FAILURES'} "
          f"({sum(1 for r in RESULTS if r['passed'])}/{len(RESULTS)}) "
          f"report={REPORT_PATH} ===")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
