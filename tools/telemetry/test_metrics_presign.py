#!/usr/bin/env python3
"""Tests for tools/telemetry/metrics_observability.py.

Covers Prometheus exposition + HTTP /metrics server, render metrics
integration with OTel tracing, CloudWatch PutMetricData builder + mock
collector HTTP POST, and AWS SigV4 presigned S3 URLs (verification, tamper,
expiry, independent reference signer, and end-to-end mock S3 HTTP GET/PUT/403).

Writes /tmp/p1_metrics_presign_report.json.
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import math
import os
import re
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import metrics_observability as mo  # noqa: E402
import otel_trace as ot  # noqa: E402

RATTLE = os.path.join(REPO_ROOT, "build", "remotion-rattle")
SCENE_PATH = "/tmp/p1_metrics_scene.rscene"
REPORT_PATH = "/tmp/p1_metrics_presign_report.json"
RESULTS = []


def record(name: str, passed: bool, detail: dict) -> None:
    RESULTS.append({"name": name, "passed": bool(passed), "detail": detail})
    print(f"[{'PASS' if passed else 'FAIL'}] {name}: "
          f"{json.dumps(detail, default=str)[:750]}")


# ---------------------------------------------------------------------------
# Independent Prometheus exposition parser
# ---------------------------------------------------------------------------

_LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:\\.|[^"\\])*)"')
_SAMPLE_RE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)"
    r"(?:\{((?:[a-zA-Z_][a-zA-Z0-9_]*=\"(?:\\.|[^\"\\])*\""
    r"(?:,[a-zA-Z_][a-zA-Z0-9_]*=\"(?:\\.|[^\"\\])*\")*))\})?"
    r" (-?(?:[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)|NaN|\+Inf|-Inf)$")


def _unescape_label(v: str) -> str:
    out = []
    i = 0
    while i < len(v):
        if v[i] == "\\" and i + 1 < len(v):
            nxt = v[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == '"':
                out.append('"')
            elif nxt == "\\":
                out.append("\\")
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(v[i])
            i += 1
    return "".join(out)


def parse_prometheus_text(text: str):
    samples = []
    helps = {}
    types = {}
    errors = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if line.startswith("# HELP "):
            rest = line[len("# HELP "):]
            parts = rest.split(" ", 1)
            helps[parts[0]] = parts[1] if len(parts) > 1 else ""
            continue
        if line.startswith("# TYPE "):
            rest = line[len("# TYPE "):]
            parts = rest.split(" ", 1)
            if len(parts) == 2:
                types[parts[0]] = parts[1]
            else:
                errors.append((lineno, "bad TYPE line"))
            continue
        if line.startswith("#"):
            continue
        m = _SAMPLE_RE.match(line)
        if not m:
            errors.append((lineno, f"unparseable sample line: {line!r}"))
            continue
        name = m.group(1)
        labels = {}
        if m.group(2):
            for lm in _LABEL_RE.finditer(m.group(2)):
                labels[lm.group(1)] = _unescape_label(lm.group(2))
        raw_val = m.group(3)
        if raw_val == "NaN":
            value = math.nan
        elif raw_val == "+Inf":
            value = math.inf
        elif raw_val == "-Inf":
            value = -math.inf
        else:
            value = float(raw_val)
        samples.append({
            "name": name, "labels": labels, "value": value,
            "line": line,
        })
    return {"samples": samples, "helps": helps, "types": types,
            "errors": errors}


# ---------------------------------------------------------------------------
# Independent SigV4 reference implementation + mock S3 verifier
# ---------------------------------------------------------------------------

def _ref_quote(s: str) -> str:
    return urllib.parse.quote(s, safe="-_.~")


def ref_presign(*, bucket, key, region, access_key, secret_key,
                method="GET", expires_in=3600, endpoint=None,
                session_token=None, force_path_style=None, ts=1700000000.0):
    """Independent SigV4 presign implementation used only by the test."""
    key_clean = key.lstrip("/")
    enc_key = urllib.parse.quote(key_clean, safe="/-_.~")
    enc_bucket = _ref_quote(bucket)
    if endpoint is None:
        path_style = False if force_path_style is None else bool(
            force_path_style)
        scheme = "https"
        if path_style:
            host = f"s3.{region}.amazonaws.com"
            uri = f"/{enc_bucket}/{enc_key}"
        else:
            host = f"{bucket}.s3.{region}.amazonaws.com"
            uri = f"/{enc_key}"
    else:
        p = urllib.parse.urlsplit(endpoint.rstrip("/"))
        scheme = p.scheme
        path_style = True if force_path_style is None else bool(
            force_path_style)
        if path_style:
            host = p.netloc
            uri = f"/{enc_bucket}/{enc_key}"
        else:
            host = f"{bucket}.{p.netloc}"
            uri = f"/{enc_key}"
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    qp = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{access_key}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires_in),
        "X-Amz-SignedHeaders": "host",
    }
    if session_token:
        qp["X-Amz-Security-Token"] = session_token
    canonical_query = "&".join(
        _ref_quote(k) + "=" + _ref_quote(qp[k]) for k in sorted(qp))
    canonical_request = (
        method.upper() + "\n" + uri + "\n" + canonical_query + "\n" +
        "host:" + host + "\n\nhost\nUNSIGNED-PAYLOAD")
    string_to_sign = (
        "AWS4-HMAC-SHA256\n" + amz_date + "\n" + scope + "\n" +
        hashlib.sha256(canonical_request.encode()).hexdigest())
    k = hmac.new(("AWS4" + secret_key).encode(), date_stamp.encode(),
                 hashlib.sha256).digest()
    k = hmac.new(k, region.encode(), hashlib.sha256).digest()
    k = hmac.new(k, b"s3", hashlib.sha256).digest()
    k = hmac.new(k, b"aws4_request", hashlib.sha256).digest()
    sig = hmac.new(k, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{scheme}://{host}{uri}?{canonical_query}&X-Amz-Signature={sig}"


def ref_verify_with_host(method: str, host: str, raw_path: str,
                         raw_query: str, secret_key: str,
                         now: float) -> tuple:
    """Independent server-side SigV4 presigned URL verification."""
    pairs = urllib.parse.parse_qsl(raw_query, keep_blank_values=True)
    params = {}
    sig = None
    for k, v in pairs:
        if k == "X-Amz-Signature":
            sig = v
        else:
            params[k] = v
    if not sig:
        return False, "MissingSignature"
    try:
        cred = params["X-Amz-Credential"].split("/")
        access_key, date_stamp, region, service, term = cred
        if term != "aws4_request":
            return False, "MalformedCredential"
    except Exception:
        return False, "MalformedCredential"
    canonical_query = "&".join(
        _ref_quote(k) + "=" + _ref_quote(params[k]) for k in sorted(params))
    canonical_request = (
        method.upper() + "\n" + raw_path + "\n" + canonical_query + "\n" +
        "host:" + host + "\n\nhost\nUNSIGNED-PAYLOAD")
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        "AWS4-HMAC-SHA256\n" + params["X-Amz-Date"] + "\n" + scope + "\n" +
        hashlib.sha256(canonical_request.encode()).hexdigest())
    k = hmac.new(("AWS4" + secret_key).encode(), date_stamp.encode(),
                 hashlib.sha256).digest()
    k = hmac.new(k, region.encode(), hashlib.sha256).digest()
    k = hmac.new(k, service.encode(), hashlib.sha256).digest()
    k = hmac.new(k, b"aws4_request", hashlib.sha256).digest()
    expected = hmac.new(k, string_to_sign.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return False, "SignatureDoesNotMatch"
    try:
        issued = datetime.strptime(
            params["X-Amz-Date"], "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc).timestamp()
        expires = int(params["X-Amz-Expires"])
    except Exception:
        return False, "AccessDenied"
    if now > issued + expires:
        return False, "AccessDenied"
    return True, "ok"


# ---------------------------------------------------------------------------
# Mock servers
# ---------------------------------------------------------------------------

class CloudWatchMock(http.server.BaseHTTPRequestHandler):
    received = []

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n)
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:
            parsed = None
        CloudWatchMock.received.append({
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": parsed,
            "bytes": len(body),
        })
        resp = json.dumps({
            "ResponseMetadata": {"RequestId": "req-cw-mock-0001"}
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)

    def log_message(self, *args):
        return


class S3Mock(http.server.BaseHTTPRequestHandler):
    objects = {}
    secret_key = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    log = []

    def _verify(self, method: str) -> bool:
        parsed = urllib.parse.urlsplit(self.path)
        host = self.headers.get("Host", "")
        ok, reason = ref_verify_with_host(
            method, host, parsed.path, parsed.query, self.secret_key,
            time.time())
        if not ok:
            self.log.append({"method": method, "path": parsed.path,
                             "status": 403, "reason": reason})
            body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<Error><Code>SignatureDoesNotMatch</Code>"
                f"<Message>{reason}</Message></Error>").encode()
            self.send_response(403)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False
        return True

    def do_PUT(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if not self._verify("PUT"):
            return
        n = int(self.headers.get("Content-Length", "0"))
        data = self.rfile.read(n)
        S3Mock.objects[parsed.path] = data
        etag = '"' + hashlib.md5(data).hexdigest() + '"'
        self.log.append({"method": "PUT", "path": parsed.path,
                         "status": 200, "bytes": len(data)})
        self.send_response(200)
        self.send_header("ETag", etag)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if not self._verify("GET"):
            return
        if parsed.path not in S3Mock.objects:
            body = b"<Error><Code>NoSuchKey</Code></Error>"
            self.log.append({"method": "GET", "path": parsed.path,
                             "status": 404})
            self.send_response(404)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        data = S3Mock.objects[parsed.path]
        S3Mock.log.append({"method": "GET", "path": parsed.path,
                           "status": 200, "bytes": len(data)})
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        return


def start_server(handler):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t, srv.server_address[1]


def main() -> int:
    servers = []
    try:
        # ------------------------------------------------------------------
        # 1. Prometheus registry unit + exposition parsing + escaping
        # ------------------------------------------------------------------
        reg = mo.PrometheusRegistry()
        c = reg.counter("rr_requests_total", {"method": "GET", "path": "/x"},
                        help="Total HTTP requests")
        c.inc()
        c.inc(2)
        reg.counter("rr_requests_total", {"method": "POST", "path": "/y"},
                    help="Total HTTP requests").inc(5)
        reg.counter("rr_escaped_total",
                    {"weird": 'a"b\\c\nd'}).inc(1)
        reg.gauge("rr_queue_depth", help="Queue depth").set(7)
        reg.gauge("rr_queue_depth", {"worker": "w1"},
                  help="Queue depth").inc(2.5)
        hist = reg.histogram(
            "rr_chunk_duration_ms", {"codec": "h264"},
            buckets=[1, 5, 10, 25, 50], help="Chunk durations")
        for v in (0.5, 3.2, 12.0, 49.9, 100.0):
            hist.observe(v)
        text = reg.render_prometheus_text()
        parsed = parse_prometheus_text(text)
        samples = {(s["name"], tuple(sorted(s["labels"].items()))): s["value"]
                   for s in parsed["samples"]}
        expected_hist_sum = 0.5 + 3.2 + 12.0 + 49.9 + 100.0
        bucket_labels = [
            ("le", "1"), ("le", "5"), ("le", "10"), ("le", "25"),
            ("le", "50"), ("le", "+Inf"),
        ]
        bucket_vals = [
            samples[("rr_chunk_duration_ms_bucket",
                     tuple(sorted({"codec": "h264", "le": le}.items())))]
            for le in ["1", "5", "10", "25", "50", "+Inf"]
        ]
        hist_count = samples[(
            "rr_chunk_duration_ms_count",
            (("codec", "h264"),))]
        hist_sum = samples[(
            "rr_chunk_duration_ms_sum",
            (("codec", "h264"),))]
        # Verify ascending finite le order in raw text and +Inf last
        bucket_lines = [
            l for l in text.splitlines()
            if l.startswith("rr_chunk_duration_ms_bucket{")
        ]
        le_raw = [re.search(r'le="([^"]+)"', l).group(1)
                  for l in bucket_lines]
        prom_ok = (
            not parsed["errors"] and
            parsed["types"].get("rr_requests_total") == "counter" and
            parsed["types"].get("rr_queue_depth") == "gauge" and
            parsed["types"].get("rr_chunk_duration_ms") == "histogram" and
            "rr_requests_total" in parsed["helps"] and
            samples[("rr_requests_total",
                     (("method", "GET"), ("path", "/x")))] == 3.0 and
            samples[("rr_requests_total",
                     (("method", "POST"), ("path", "/y")))] == 5.0 and
            samples[("rr_escaped_total",
                     (("weird", 'a"b\\c\nd'),))] == 1.0 and
            samples[("rr_queue_depth", ())] == 7.0 and
            samples[("rr_queue_depth", (("worker", "w1"),))] == 2.5 and
            'weird="a\\"b\\\\c\\nd"' in text and
            le_raw == ["1", "5", "10", "25", "50", "+Inf"] and
            bucket_vals == [1, 2, 2, 3, 4, 5] and
            hist_count == 5 and
            abs(hist_sum - expected_hist_sum) < 1e-6 and
            bucket_vals[-1] == hist_count)
        record("prometheus_registry_exposition", prom_ok, {
            "sample_count": len(parsed["samples"]),
            "types": parsed["types"],
            "helps": parsed["helps"],
            "parser_errors": parsed["errors"],
            "histogram_bucket_le_order": le_raw,
            "histogram_bucket_values": bucket_vals,
            "histogram_count": hist_count,
            "histogram_sum": hist_sum,
            "expected_hist_sum": expected_hist_sum,
            "escaped_label_line": [
                l for l in text.splitlines()
                if "rr_escaped_total" in l and not l.startswith("#")],
        })

        # ------------------------------------------------------------------
        # 2. HTTP /metrics + /healthz server
        # ------------------------------------------------------------------
        reg_http = mo.PrometheusRegistry()
        reg_http.counter("rr_http_total", {"service": "rattle"}).inc(4)
        reg_http.gauge("rr_health_value").set(1)
        srv = mo.serve_metrics_http(reg_http)
        servers.append(srv)
        base = srv.url
        with urllib.request.urlopen(base + "/metrics", timeout=5) as resp:
            metrics_status = resp.status
            metrics_ct = resp.headers.get("Content-Type")
            metrics_body = resp.read().decode("utf-8")
        hp = parse_prometheus_text(metrics_body)
        with urllib.request.urlopen(base + "/healthz", timeout=5) as resp:
            health_status = resp.status
            health_ct = resp.headers.get("Content-Type")
            health_body = json.loads(resp.read().decode("utf-8"))
        notfound_status = None
        try:
            urllib.request.urlopen(base + "/nope", timeout=5)
        except urllib.error.HTTPError as exc:
            notfound_status = exc.code
        http_ok = (
            metrics_status == 200 and
            metrics_ct == "text/plain; version=0.0.4; charset=utf-8" and
            not hp["errors"] and
            any(s["name"] == "rr_http_total" and s["value"] == 4.0 and
                s["labels"] == {"service": "rattle"}
                for s in hp["samples"]) and
            health_status == 200 and
            health_ct == "application/json" and
            health_body.get("status") == "healthy" and
            notfound_status == 404)
        srv.stop()
        servers.remove(srv)
        record("metrics_http_endpoint", http_ok, {
            "metrics_status": metrics_status,
            "metrics_content_type": metrics_ct,
            "parsed_sample_lines": [
                s["line"] for s in hp["samples"]],
            "health_status": health_status,
            "health_body": health_body,
            "notfound_status": notfound_status,
            "parser_errors": hp["errors"],
        })

        # ------------------------------------------------------------------
        # 3. Real Rattle render -> OTel spans + Prometheus metrics together
        # ------------------------------------------------------------------
        half = 6
        with open(SCENE_PATH, "w") as f:
            f.write(
                "RSCENE\n"
                "CONFIG 64 36 30 12\n"
                f"BG 0 {half} 32 18 20 30 40 50\n"
                f"BG {half} {half} 16 9 60 90 120 200\n")
        tracer = ot.Tracer(service_name="remotion-rattle-metrics-test")
        reg_render = mo.PrometheusRegistry()
        render_res = ot.render_with_tracing(
            RATTLE, SCENE_PATH, chunks=4, asset_root="/tmp", tracer=tracer)
        rec_summary = mo.record_render_metrics(reg_render, render_res)
        render_text = reg_render.render_prometheus_text()
        rp = parse_prometheus_text(render_text)
        rs = {(s["name"], tuple(sorted(s["labels"].items()))): s["value"]
              for s in rp["samples"]}
        hist_count_r = rs[(
            "rr_render_chunk_duration_ms_count",
            (("codec", "raw-rgb24"),))]
        hist_sum_r = rs[(
            "rr_render_chunk_duration_ms_sum",
            (("codec", "raw-rgb24"),))]
        hist_inf_r = rs[(
            "rr_render_chunk_duration_ms_bucket",
            (("codec", "raw-rgb24"), ("le", "+Inf")))]
        chunk_dur_sum = sum(c["duration_ms"] for c in render_res["chunks"])
        spans_otlp = [s.to_otlp() for s in tracer.spans]
        render_metrics_ok = (
            render_res["total_bytes"] == 64 * 36 * 3 * 12 and
            len(spans_otlp) == 5 and
            all(s["traceId"] == tracer.trace_id for s in spans_otlp) and
            not rp["errors"] and
            rs[("rr_render_chunks_total", ())] == 4 and
            rs[("rr_render_frames_total", ())] == 12 and
            rs[("rr_render_bytes_total", (("codec", "raw-rgb24"),))] ==
            64 * 36 * 3 * 12 and
            abs(rs[("rr_render_duration_ms",
                    (("codec", "raw-rgb24"),))] -
                render_res["duration_ms"]) < 1e-6 and
            hist_count_r == 4 and hist_inf_r == 4 and
            abs(hist_sum_r - chunk_dur_sum) < 1e-6 and
            rs[("rr_last_render_trace_info",
                (("trace_id", tracer.trace_id),))] == 1)
        record("render_otel_and_prometheus_together", render_metrics_ok, {
            "render_chunks": rec_summary["chunks_recorded"],
            "render_frames": rec_summary["frames_recorded"],
            "render_bytes": rec_summary["bytes_recorded"],
            "otel_span_count": len(spans_otlp),
            "trace_id": tracer.trace_id,
            "histogram_count": hist_count_r,
            "histogram_plus_inf_bucket": hist_inf_r,
            "histogram_sum": hist_sum_r,
            "sum_of_chunk_durations_ms": chunk_dur_sum,
            "parsed_metric_sample_lines": [
                s["line"] for s in rp["samples"]],
        })

        # ------------------------------------------------------------------
        # 4. CloudWatch PutMetricData builder validation + shape
        # ------------------------------------------------------------------
        ts_iso = "2026-12-20T00:00:00Z"
        metrics = [
            {
                "MetricName": "rr_render_chunks_total",
                "Value": 4,
                "Unit": "Count",
                "Dimensions": [{"Name": "Service", "Value": "rattle"}],
                "Timestamp": ts_iso,
            },
            {
                "name": "rr_render_chunk_duration_ms",
                "StatisticValues": {
                    "SampleCount": 4, "Sum": 12.5,
                    "Minimum": 1.2, "Maximum": 5.6},
                "unit": "Milliseconds",
                "dimensions": [{"Name": "Service", "Value": "rattle"}],
            },
            {
                "MetricName": "rr_render_bytes_total",
                "Value": 82944,
                "Unit": "Bytes",
                "Timestamp": 1700000000.0,
            },
        ]
        cw_payload = mo.build_cloudwatch_put_metric_data("RR/Render", metrics)
        md = cw_payload["MetricData"]
        cw_shape_ok = (
            cw_payload["Namespace"] == "RR/Render" and
            len(md) == 3 and
            md[0]["MetricName"] == "rr_render_chunks_total" and
            md[0]["Value"] == 4.0 and md[0]["Unit"] == "Count" and
            md[0]["Dimensions"] == [{"Name": "Service", "Value": "rattle"}] and
            md[0]["Timestamp"] == ts_iso and
            md[1]["StatisticValues"] == {
                "SampleCount": 4.0, "Sum": 12.5,
                "Minimum": 1.2, "Maximum": 5.6} and
            md[1]["Unit"] == "Milliseconds" and
            isinstance(md[1]["Timestamp"], float) and
            md[2]["Value"] == 82944.0 and md[2]["Unit"] == "Bytes" and
            md[2]["Timestamp"] == 1700000000.0)

        def expect_valueerror(fn):
            try:
                fn()
                return False
            except ValueError:
                return True

        validation = {
            "dimensions_11_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "NS", [{
                        "MetricName": "m", "Value": 1,
                        "Dimensions": [
                            {"Name": f"D{i}", "Value": str(i)}
                            for i in range(11)]}])),
            "dimensions_10_accepted": mo.build_cloudwatch_put_metric_data(
                "NS", [{
                    "MetricName": "m", "Value": 1,
                    "Dimensions": [
                        {"Name": f"D{i}", "Value": str(i)}
                        for i in range(10)]}])["MetricData"][0]["Dimensions"]
            and len(mo.build_cloudwatch_put_metric_data(
                "NS", [{"MetricName": "m", "Value": 1, "Dimensions": [
                    {"Name": f"D{i}", "Value": str(i)}
                    for i in range(10)]}])["MetricData"][0]["Dimensions"])
            == 10,
            "bad_unit_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "NS", [{"MetricName": "m", "Value": 1, "Unit": "Watts"}])),
            "empty_namespace_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "", [{"MetricName": "m", "Value": 1}])),
            "long_namespace_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "N" * 256, [{"MetricName": "m", "Value": 1}])),
            "empty_metric_name_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "NS", [{"MetricName": "", "Value": 1}])),
            "missing_value_and_stat_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "NS", [{"MetricName": "m", "Unit": "Count"}])),
            "both_value_and_stat_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "NS", [{"MetricName": "m", "Value": 1,
                            "StatisticValues": {
                                "SampleCount": 1, "Sum": 1,
                                "Minimum": 1, "Maximum": 1}}])),
            "bad_timestamp_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "NS", [{"MetricName": "m", "Value": 1,
                            "Timestamp": "not-a-date"}])),
            "bad_stat_sample_count_rejected": expect_valueerror(
                lambda: mo.build_cloudwatch_put_metric_data(
                    "NS", [{"MetricName": "m", "StatisticValues": {
                        "SampleCount": -1, "Sum": 1,
                        "Minimum": 0, "Maximum": 1}}])),
        }
        record("cloudwatch_builder_validation_and_shape", (
            cw_shape_ok and validation["dimensions_11_rejected"] and
            validation["dimensions_10_accepted"] and
            validation["bad_unit_rejected"] and
            validation["empty_namespace_rejected"] and
            validation["long_namespace_rejected"] and
            validation["empty_metric_name_rejected"] and
            validation["missing_value_and_stat_rejected"] and
            validation["both_value_and_stat_rejected"] and
            validation["bad_timestamp_rejected"] and
            validation["bad_stat_sample_count_rejected"]), {
            "payload": cw_payload,
            "validation": validation,
        })

        # ------------------------------------------------------------------
        # 5. CloudWatch mock HTTP collector receive
        # ------------------------------------------------------------------
        CloudWatchMock.received = []
        cw_srv, cw_thread, cw_port = start_server(CloudWatchMock)
        servers.append(cw_srv)
        cw_url = f"http://127.0.0.1:{cw_port}/"
        cw_headers = {
            "X-Amz-Target": "GraniteServiceVersion20100801.PutMetricData",
            "Authorization": "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20261220/us-east-1/monitoring/aws4_request",
            "X-Amz-Date": "20261220T000000Z",
        }
        cw_resp = mo.send_cloudwatch_metrics(
            cw_url, "RR/Render", metrics, auth_token_or_sigv4_headers=cw_headers)
        time.sleep(0.05)
        rec = CloudWatchMock.received
        cw_http_ok = False
        cw_detail = {"received_count": len(rec)}
        if rec:
            r0 = rec[0]
            body = r0["body"] or {}
            md_r = body.get("MetricData", [])
            cw_http_ok = (
                cw_resp["status"] == 200 and
                isinstance(cw_resp["response"], dict) and
                cw_resp["response"].get("ResponseMetadata", {}).get(
                    "RequestId") == "req-cw-mock-0001" and
                len(rec) == 1 and len(md_r) == 3 and
                body.get("Namespace") == "RR/Render" and
                md_r[0]["MetricName"] == "rr_render_chunks_total" and
                md_r[0]["Unit"] == "Count" and
                md_r[0]["Value"] == 4.0 and
                md_r[1]["StatisticValues"]["SampleCount"] == 4.0 and
                md_r[1]["Unit"] == "Milliseconds" and
                md_r[2]["MetricName"] == "rr_render_bytes_total" and
                md_r[2]["Unit"] == "Bytes" and
                md_r[2]["Value"] == 82944.0 and
                r0["headers"].get("authorization") ==
                cw_headers["Authorization"] and
                r0["headers"].get("x-amz-date") == cw_headers["X-Amz-Date"] and
                r0["headers"].get("x-amz-target") == cw_headers["X-Amz-Target"] and
                cw_resp["bytes_sent"] == r0["bytes"])
            cw_detail.update({
                "status": cw_resp["status"],
                "response": cw_resp["response"],
                "received_namespace": body.get("Namespace"),
                "received_metric_names": [m["MetricName"] for m in md_r],
                "received_units": [m["Unit"] for m in md_r],
                "received_values": [
                    m.get("Value", m.get("StatisticValues")) for m in md_r],
                "received_headers": {
                    k: r0["headers"].get(k) for k in
                    ("authorization", "x-amz-date", "x-amz-target",
                     "content-type")},
                "bytes_sent": cw_resp["bytes_sent"],
            })
        # Also test string bearer token header
        cw_resp2 = mo.send_cloudwatch_metrics(
            cw_url, "RR/Render", [metrics[0]],
            auth_token_or_sigv4_headers="Bearer token-abc-123")
        time.sleep(0.05)
        token_ok = (
            len(CloudWatchMock.received) == 2 and
            CloudWatchMock.received[1]["headers"].get("authorization") ==
            "Bearer token-abc-123")
        cw_http_ok = cw_http_ok and token_ok
        cw_detail["string_auth_token_header"] = (
            CloudWatchMock.received[1]["headers"].get("authorization")
            if len(CloudWatchMock.received) > 1 else None)
        cw_srv.shutdown()
        cw_srv.server_close()
        servers.remove(cw_srv)
        record("cloudwatch_send_to_mock_collector", cw_http_ok, cw_detail)

        # ------------------------------------------------------------------
        # 6. Presigned URL verification, tamper, expiry, session token
        # ------------------------------------------------------------------
        FIXED_TS = 1700000000.0
        SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        AK = "AKIAIOSFODNN7EXAMPLE"
        url_vhost = mo.generate_presigned_url(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            timestamp_epoch=FIXED_TS)
        sp = urllib.parse.urlsplit(url_vhost)
        q = dict(urllib.parse.parse_qsl(sp.query))
        verify_ok, reason_ok = mo.verify_presigned_url_signature(
            url_vhost, SECRET, now_epoch=FIXED_TS + 10)
        # Tamper signature
        sig = q["X-Amz-Signature"]
        new_char = "1" if sig[0] != "1" else "2"
        tampered_sig_url = url_vhost.replace(
            "X-Amz-Signature=" + sig, "X-Amz-Signature=" + new_char + sig[1:])
        vs, rs2 = mo.verify_presigned_url_signature(
            tampered_sig_url, SECRET, now_epoch=FIXED_TS + 10)
        # Tamper expires param without re-signing
        tampered_exp_url = url_vhost.replace(
            "X-Amz-Expires=3600", "X-Amz-Expires=60")
        ve, re2 = mo.verify_presigned_url_signature(
            tampered_exp_url, SECRET, now_epoch=FIXED_TS + 10)
        expired_ok, expired_reason = mo.verify_presigned_url_signature(
            url_vhost, SECRET, now_epoch=FIXED_TS + 3600 + 1)
        boundary_ok, boundary_reason = mo.verify_presigned_url_signature(
            url_vhost, SECRET, now_epoch=FIXED_TS + 3600 - 5)
        # Session token + PUT + path-style + special chars
        url_tok = mo.generate_presigned_url(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-west-2", access_key=AK, secret_key=SECRET,
            session_token="FQoGZXIvYXdzE-example-token",
            timestamp_epoch=FIXED_TS)
        tok_verify, tok_reason = mo.verify_presigned_url_signature(
            url_tok, SECRET, now_epoch=FIXED_TS + 5)
        url_put = mo.generate_presigned_url(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            method="PUT", timestamp_epoch=FIXED_TS)
        put_verify_get, put_get_reason = mo.verify_presigned_url_signature(
            url_put, SECRET, now_epoch=FIXED_TS + 5)  # wrong method -> fail
        put_verify_put, put_put_reason = mo.verify_presigned_url_signature(
            url_put, SECRET, now_epoch=FIXED_TS + 5, method="PUT")
        url_special = mo.generate_presigned_url(
            bucket="test-bucket", key="folder/hello world+ü.txt",
            region="eu-west-1", access_key=AK, secret_key=SECRET,
            endpoint="http://127.0.0.1:9000",
            timestamp_epoch=FIXED_TS)
        spec_ok, spec_reason = mo.verify_presigned_url_signature(
            url_special, SECRET, now_epoch=FIXED_TS + 5)
        presign_verify_ok = (
            sp.scheme == "https" and
            sp.netloc == "test-bucket.s3.us-east-1.amazonaws.com" and
            sp.path == "/objects/hello.txt" and
            q["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256" and
            q["X-Amz-SignedHeaders"] == "host" and
            q["X-Amz-Expires"] == "3600" and
            verify_ok and reason_ok == "ok" and
            vs is False and rs2 == "signature_mismatch" and
            ve is False and re2 == "signature_mismatch" and
            expired_ok is False and expired_reason == "expired" and
            boundary_ok is True and boundary_reason == "ok" and
            url_tok.startswith(
                "https://test-bucket.s3.us-west-2.amazonaws.com/") and
            "X-Amz-Security-Token=" in url_tok and
            tok_verify is True and tok_reason == "ok" and
            put_verify_get is False and
            put_verify_put is True and put_put_reason == "ok" and
            url_special.startswith(
                "http://127.0.0.1:9000/test-bucket/folder/hello%20world%2B") and
            spec_ok is True and spec_reason == "ok")
        record("presigned_url_verify_tamper_expiry", presign_verify_ok, {
            "url_vhost": url_vhost,
            "verify_ok": [verify_ok, reason_ok],
            "tampered_signature": [vs, rs2],
            "tampered_expires_query": [ve, re2],
            "expired_check": [expired_ok, expired_reason],
            "before_expiry_check": [boundary_ok, boundary_reason],
            "session_token_verify": [tok_verify, tok_reason],
            "put_signed": {"verify_as_get": [put_verify_get, put_get_reason],
                           "verify_as_put": [put_verify_put, put_put_reason]},
            "special_char_path_style": {
                "url": url_special, "verify": [spec_ok, spec_reason]},
        })

        # ------------------------------------------------------------------
        # 7. Independent reference signer exact signature equality
        # ------------------------------------------------------------------
        ref_vhost = ref_presign(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET, ts=FIXED_TS)
        ref_path = ref_presign(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            endpoint="http://127.0.0.1:9000", ts=FIXED_TS)
        prod_path = mo.generate_presigned_url(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            endpoint="http://127.0.0.1:9000", timestamp_epoch=FIXED_TS)
        ref_tok = ref_presign(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            session_token="FQoGZXIvYXdzE-example-token", ts=FIXED_TS)
        prod_tok_aws = mo.generate_presigned_url(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            session_token="FQoGZXIvYXdzE-example-token",
            timestamp_epoch=FIXED_TS)
        ref_ok = (
            ref_vhost == url_vhost and ref_path == prod_path and
            ref_tok == prod_tok_aws)
        record("presigned_url_independent_reference_match", ref_ok, {
            "virtual_hosted_match": ref_vhost == url_vhost,
            "path_style_match": ref_path == prod_path,
            "session_token_match": ref_tok == prod_tok_aws,
            "signature_vshost": dict(urllib.parse.parse_qsl(
                urllib.parse.urlsplit(url_vhost).query))["X-Amz-Signature"],
            "signature_path": dict(urllib.parse.parse_qsl(
                urllib.parse.urlsplit(prod_path).query))["X-Amz-Signature"],
        })

        # ------------------------------------------------------------------
        # 8. End-to-end mock S3 HTTP: PUT upload, GET download, tamper 403
        # ------------------------------------------------------------------
        S3Mock.objects = {}
        S3Mock.log = []
        s3_srv, s3_thread, s3_port = start_server(S3Mock)
        servers.append(s3_srv)
        endpoint = f"http://127.0.0.1:{s3_port}"
        now = time.time()
        payload = b"hello-rattle-s3-object-payload\n"
        put_url = mo.generate_presigned_url(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            method="PUT", expires_in=3600, endpoint=endpoint,
            timestamp_epoch=now)
        req_put = urllib.request.Request(
            put_url, data=payload, method="PUT",
            headers={"Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req_put, timeout=5) as resp:
            put_status = resp.status
            put_etag = resp.headers.get("ETag")
        get_url = mo.generate_presigned_url(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            method="GET", expires_in=3600, endpoint=endpoint,
            timestamp_epoch=time.time())
        with urllib.request.urlopen(get_url, timeout=5) as resp:
            get_status = resp.status
            get_body = resp.read()
        # Tampered signature
        bad_sig = "0" if not get_url.endswith("0") else "1"
        tampered_url = get_url[:-1] + bad_sig
        if tampered_url == get_url:
            tampered_url = get_url[:-2] + ("a" if get_url[-2] != "a" else "b") \
                + get_url[-1]
        tamper_status = None
        tamper_body = ""
        try:
            urllib.request.urlopen(tampered_url, timeout=5)
        except urllib.error.HTTPError as exc:
            tamper_status = exc.code
            tamper_body = exc.read().decode("utf-8", "replace")
        # Tampered query param (X-Amz-Expires)
        tampered_exp_url = get_url.replace(
            "X-Amz-Expires=3600", "X-Amz-Expires=60")
        exp_tamper_status = None
        exp_tamper_body = ""
        try:
            urllib.request.urlopen(tampered_exp_url, timeout=5)
        except urllib.error.HTTPError as exc:
            exp_tamper_status = exc.code
            exp_tamper_body = exc.read().decode("utf-8", "replace")
        # Expired valid URL (issued 4000s ago, expires 3600s)
        expired_url = mo.generate_presigned_url(
            bucket="test-bucket", key="objects/hello.txt",
            region="us-east-1", access_key=AK, secret_key=SECRET,
            method="GET", expires_in=3600, endpoint=endpoint,
            timestamp_epoch=time.time() - 4000)
        expired_status = None
        expired_body = ""
        try:
            urllib.request.urlopen(expired_url, timeout=5)
        except urllib.error.HTTPError as exc:
            expired_status = exc.code
            expired_body = exc.read().decode("utf-8", "replace")

        e2e_ok = (
            put_status == 200 and bool(put_etag) and
            get_status == 200 and get_body == payload and
            S3Mock.objects.get("/test-bucket/objects/hello.txt") == payload and
            tamper_status == 403 and
            "<Code>SignatureDoesNotMatch</Code>" in tamper_body and
            exp_tamper_status == 403 and
            "<Code>SignatureDoesNotMatch</Code>" in exp_tamper_body and
            expired_status == 403 and
            "AccessDenied" in expired_body)
        record("presigned_url_mock_s3_http_e2e", e2e_ok, {
            "endpoint": endpoint,
            "put_status": put_status, "put_etag": put_etag,
            "get_status": get_status, "get_bytes": len(get_body),
            "roundtrip_payload_matches": get_body == payload,
            "tampered_signature_status": tamper_status,
            "tampered_signature_body": tamper_body[:160],
            "tampered_expires_status": exp_tamper_status,
            "tampered_expires_body": exp_tamper_body[:160],
            "expired_status": expired_status,
            "expired_body": expired_body[:160],
            "server_log": S3Mock.log,
        })
        s3_srv.shutdown()
        s3_srv.server_close()
        servers.remove(s3_srv)

    except Exception as exc:
        import traceback
        record("suite_exception", False, {
            "error": repr(exc), "trace": traceback.format_exc()[-800:]})
    finally:
        for s in servers:
            try:
                s.shutdown()
                s.server_close()
            except Exception:
                pass
        try:
            if os.path.exists(SCENE_PATH):
                os.unlink(SCENE_PATH)
        except OSError:
            pass

    all_ok = bool(RESULTS) and all(r["passed"] for r in RESULTS)
    report = {
        "suite": "tools/telemetry/test_metrics_presign.py",
        "all_passed": all_ok,
        "results": RESULTS,
    }
    with open(REPORT_PATH, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\n=== metrics_presign: {'ALL PASS' if all_ok else 'FAILURES'} "
          f"({sum(1 for r in RESULTS if r['passed'])}/{len(RESULTS)}) "
          f"report={REPORT_PATH} ===")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
