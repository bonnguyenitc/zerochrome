#!/usr/bin/env python3
"""Observability helpers: Prometheus metrics, CloudWatch PutMetricData and
AWS SigV4 presigned S3 URLs (tools/telemetry, pure Python stdlib).

Public API:
  - PrometheusRegistry.counter / gauge / histogram -> inc / set / observe
  - PrometheusRegistry.render_prometheus_text() (text exposition 0.0.4)
  - serve_metrics_http(registry, host, port) -> running HTTP server with
    GET /metrics and GET /healthz
  - record_render_metrics(registry, render_result) -> records real Rattle
    render chunk/frame/duration metrics from render_with_tracing output
  - build_cloudwatch_put_metric_data(namespace, metrics) -> PutMetricData JSON
  - send_cloudwatch_metrics(endpoint_url, namespace, metrics, auth=...)
  - generate_presigned_url(...) -> SigV4 query-string presigned S3 URL
  - verify_presigned_url_signature(url, secret_key, ...) -> (bool, reason)
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------

_METRIC_NAME_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
_LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

DEFAULT_HISTOGRAM_BUCKETS = [
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0,
]


def _escape_label_value(value: Any) -> str:
    s = str(value)
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _escape_help(value: Any) -> str:
    s = str(value)
    return s.replace("\\", "\\\\").replace("\n", "\\n")


def _format_labels(labels: Dict[str, Any]) -> str:
    if not labels:
        return ""
    parts = []
    for k in sorted(labels.keys()):
        parts.append(f'{k}="{_escape_label_value(labels[k])}"')
    return "{" + ",".join(parts) + "}"


def _fmt_number(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    v = float(value)
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return repr(v)


class _MetricFamily:
    def __init__(self, name: str, kind: str, help_text: str):
        self.name = name
        self.kind = kind
        self.help_text = help_text
        self.series: Dict[Tuple[Tuple[str, str], ...], Any] = {}
        self.buckets: List[float] = []


class _SeriesHandle:
    def __init__(self, registry: "PrometheusRegistry", family: _MetricFamily,
                 series_key: Tuple[Tuple[str, str], ...]):
        self._registry = registry
        self._family = family
        self._key = series_key

    def _state(self):
        return self._family.series[self._key]


class _CounterChild(_SeriesHandle):
    def inc(self, amount: float = 1.0) -> "_CounterChild":
        amt = float(amount)
        if amt < 0:
            raise ValueError("counter increment must be non-negative")
        self._family.series[self._key] += amt
        return self

    @property
    def value(self) -> float:
        return self._family.series[self._key]


class _GaugeChild(_SeriesHandle):
    def set(self, value: float) -> "_GaugeChild":
        self._family.series[self._key] = float(value)
        return self

    def inc(self, amount: float = 1.0) -> "_GaugeChild":
        self._family.series[self._key] += float(amount)
        return self

    def dec(self, amount: float = 1.0) -> "_GaugeChild":
        self._family.series[self._key] -= float(amount)
        return self

    @property
    def value(self) -> float:
        return self._family.series[self._key]


class _HistogramState:
    __slots__ = ("bucket_counts", "count", "sum")

    def __init__(self, nbuckets: int):
        self.bucket_counts = [0] * nbuckets
        self.count = 0
        self.sum = 0.0


class _HistogramChild(_SeriesHandle):
    def observe(self, value: float) -> "_HistogramChild":
        v = float(value)
        st: _HistogramState = self._family.series[self._key]
        st.count += 1
        st.sum += v
        bounds = self._family.buckets
        for i, bound in enumerate(bounds):
            if v <= bound:
                st.bucket_counts[i] += 1
        return self

    @property
    def count(self) -> int:
        return self._family.series[self._key].count

    @property
    def sum(self) -> float:
        return self._family.series[self._key].sum


class PrometheusRegistry:
    """In-process Prometheus metric registry with text exposition output."""

    def __init__(self):
        self._families: Dict[str, _MetricFamily] = {}

    @staticmethod
    def _validate_name(name: str, pattern: re.Pattern, what: str) -> None:
        if not isinstance(name, str) or not pattern.match(name):
            raise ValueError(f"invalid Prometheus {what}: {name!r}")

    @staticmethod
    def _series_key(labels: Optional[Dict[str, Any]]
                    ) -> Tuple[Tuple[str, str], ...]:
        if not labels:
            return ()
        out = []
        for k in sorted(labels.keys()):
            if not isinstance(k, str) or not _LABEL_NAME_RE.match(k):
                raise ValueError(f"invalid Prometheus label name: {k!r}")
            out.append((k, str(labels[k])))
        return tuple(out)

    def _get_family(self, name: str, kind: str,
                    help_text: Optional[str]) -> _MetricFamily:
        self._validate_name(name, _METRIC_NAME_RE, "metric name")
        if name in self._families:
            fam = self._families[name]
            if fam.kind != kind:
                raise ValueError(
                    f"metric {name!r} already registered as {fam.kind}")
            return fam
        fam = _MetricFamily(
            name, kind, help_text if help_text is not None else f"{name} metric")
        self._families[name] = fam
        return fam

    def counter(self, name: str, labels: Optional[Dict[str, Any]] = None,
                help: Optional[str] = None) -> _CounterChild:
        fam = self._get_family(name, "counter", help)
        key = self._series_key(labels or {})
        if key not in fam.series:
            fam.series[key] = 0.0
        return _CounterChild(self, fam, key)

    def gauge(self, name: str, labels: Optional[Dict[str, Any]] = None,
              help: Optional[str] = None) -> _GaugeChild:
        fam = self._get_family(name, "gauge", help)
        key = self._series_key(labels or {})
        if key not in fam.series:
            fam.series[key] = 0.0
        return _GaugeChild(self, fam, key)

    def histogram(self, name: str, labels: Optional[Dict[str, Any]] = None,
                  buckets: Optional[List[float]] = None,
                  help: Optional[str] = None) -> _HistogramChild:
        fam = self._get_family(name, "histogram", help)
        if not fam.buckets:
            bounds = list(DEFAULT_HISTOGRAM_BUCKETS if buckets is None
                          else buckets)
            if not bounds:
                raise ValueError("histogram buckets must be non-empty")
            finite = []
            for b in bounds:
                bf = float(b)
                if math.isnan(bf):
                    raise ValueError("histogram bucket must not be NaN")
                if math.isinf(bf):
                    continue
                finite.append(bf)
            finite = sorted(set(finite))
            fam.buckets = finite + [math.inf]
        key = self._series_key(labels or {})
        if key not in fam.series:
            fam.series[key] = _HistogramState(len(fam.buckets))
        return _HistogramChild(self, fam, key)

    def render_prometheus_text(self) -> str:
        lines: List[str] = []
        for name in sorted(self._families.keys()):
            fam = self._families[name]
            lines.append(f"# HELP {name} {_escape_help(fam.help_text)}")
            lines.append(f"# TYPE {name} {fam.kind}")
            for key in sorted(fam.series.keys()):
                labels = dict(key)
                if fam.kind in ("counter", "gauge"):
                    value = fam.series[key]
                    lines.append(
                        f"{name}{_format_labels(labels)} "
                        f"{_fmt_number(value)}")
                else:
                    st: _HistogramState = fam.series[key]
                    for bound, count in zip(fam.buckets, st.bucket_counts):
                        lbls = dict(labels)
                        if math.isinf(bound):
                            lbls["le"] = "+Inf"
                        else:
                            lbls["le"] = _fmt_number(bound)
                        lines.append(
                            f"{name}_bucket{_format_labels(lbls)} "
                            f"{int(count)}")
                    lines.append(
                        f"{name}_count{_format_labels(labels)} "
                        f"{int(st.count)}")
                    lines.append(
                        f"{name}_sum{_format_labels(labels)} "
                        f"{_fmt_number(st.sum)}")
        return "\n".join(lines) + ("\n" if lines else "")


class _MetricsHTTPHandler(http.server.BaseHTTPRequestHandler):
    server_version = "rr-metrics/1.0"

    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        registry: PrometheusRegistry = self.server.registry  # type: ignore
        if path == "/metrics":
            body = registry.render_prometheus_text().encode("utf-8")
            self.send_response(200)
            self.send_header(
                "Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/healthz":
            body = b'{"status":"healthy"}\n'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            body = b'{"error":"not found"}\n'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


class MetricsHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, registry: PrometheusRegistry):
        self.registry = registry
        self._thread: Optional[threading.Thread] = None
        super().__init__(addr, _MetricsHTTPHandler)

    @property
    def host(self) -> str:
        return self.server_address[0]

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> "MetricsHTTPServer":
        self._thread = threading.Thread(
            target=self.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        try:
            self.shutdown()
        finally:
            self.server_close()
            if self._thread is not None:
                self._thread.join(timeout=2.0)


def serve_metrics_http(registry: PrometheusRegistry, host: str = "127.0.0.1",
                       port: int = 0) -> MetricsHTTPServer:
    """Start a threaded metrics HTTP server (GET /metrics, GET /healthz)."""
    return MetricsHTTPServer((host, port), registry).start()


def record_render_metrics(registry: PrometheusRegistry,
                          render_result: Dict[str, Any],
                          labels: Optional[Dict[str, Any]] = None
                          ) -> Dict[str, Any]:
    """Record Prometheus counters/gauge/histogram from render_with_tracing.

    Produces one render's OTel spans (via render_with_tracing) and its
    Prometheus metrics from the same render result dict.
    """
    base_labels = dict(labels or {})
    codec = render_result.get("codec", "raw-rgb24")
    chunks = render_result.get("chunks", []) or []
    frames = int(render_result.get("frames", 0))
    total_bytes = int(render_result.get("total_bytes", 0))
    duration_ms = float(render_result.get("duration_ms", 0.0))

    registry.counter(
        "rr_render_chunks_total",
        base_labels,
        help="Total render chunks completed by remotion-rattle").inc(
            len(chunks))
    c_frames = registry.counter(
        "rr_render_frames_total", base_labels,
        help="Total video frames rendered by remotion-rattle")
    c_frames.inc(frames)
    registry.counter(
        "rr_render_bytes_total",
        dict(base_labels, codec=codec),
        help="Total raw RGB24 bytes rendered").inc(total_bytes)
    registry.gauge(
        "rr_render_duration_ms", dict(base_labels, codec=codec),
        help="Most recent full render duration in milliseconds").set(
            duration_ms)
    hist = registry.histogram(
        "rr_render_chunk_duration_ms",
        dict(base_labels, codec=codec),
        buckets=[1, 5, 10, 25, 50, 100, 250, 500, 1000],
        help="Per-chunk render duration distribution in milliseconds")
    for ch in chunks:
        hist.observe(float(ch.get("duration_ms", 0.0)))
    if render_result.get("trace_id"):
        registry.gauge(
            "rr_last_render_trace_info",
            {"trace_id": render_result["trace_id"]},
            help="Trace id of the most recent traced render").set(1)
    return {
        "chunks_recorded": len(chunks),
        "frames_recorded": frames,
        "bytes_recorded": total_bytes,
        "duration_ms": duration_ms,
        "trace_id": render_result.get("trace_id"),
    }


# ---------------------------------------------------------------------------
# CloudWatch PutMetricData
# ---------------------------------------------------------------------------

CW_VALID_UNITS = {
    "Seconds", "Microseconds", "Milliseconds", "Bytes", "Kilobytes",
    "Megabytes", "Gigabytes", "Terabytes", "Bits", "Kilobits", "Megabits",
    "Gigabits", "Terabits", "Percent", "Count", "Bytes/Second",
    "Kilobytes/Second", "Megabytes/Second", "Gigabytes/Second",
    "Terabytes/Second", "Bits/Second", "Kilobits/Second",
    "Megabits/Second", "Gigabits/Second", "Terabits/Second",
    "Count/Second", "None",
}


def _pick(mapping: Dict[str, Any], *names: str, default: Any = None) -> Any:
    for n in names:
        if n in mapping:
            return mapping[n]
    return default


def _to_finite_float(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric, not bool")
    try:
        f = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be numeric: {value!r}") from exc
    if not math.isfinite(f):
        raise ValueError(f"{field} must be finite: {value!r}")
    return f


def _validate_timestamp(ts: Any) -> Any:
    if isinstance(ts, bool):
        raise ValueError("Timestamp must be epoch seconds or ISO8601 string")
    if isinstance(ts, (int, float)):
        f = float(ts)
        if not math.isfinite(f) or f < 0:
            raise ValueError(f"invalid Timestamp epoch: {ts!r}")
        return f
    if isinstance(ts, str):
        s = ts.strip()
        if not s:
            raise ValueError("Timestamp string must be non-empty")
        try:
            datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"invalid ISO8601 Timestamp: {ts!r}") from exc
        return ts
    raise ValueError("Timestamp must be epoch seconds or ISO8601 string")


def build_cloudwatch_put_metric_data(namespace: str,
                                     metrics: List[Dict[str, Any]]
                                     ) -> Dict[str, Any]:
    """Build and validate a CloudWatch PutMetricData JSON request body."""
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("Namespace must be a non-empty string")
    if len(namespace) > 255:
        raise ValueError("Namespace must be <= 255 characters")
    if not isinstance(metrics, list):
        raise ValueError("metrics must be a list of dicts")
    now = time.time()
    out_metrics: List[Dict[str, Any]] = []
    for idx, m in enumerate(metrics):
        if not isinstance(m, dict):
            raise ValueError(f"metric[{idx}] must be a dict")
        name = _pick(m, "MetricName", "metric_name", "name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"metric[{idx}] MetricName must be non-empty")
        dims_in = _pick(m, "Dimensions", "dimensions", default=[])
        if dims_in is None:
            dims_in = []
        if not isinstance(dims_in, (list, tuple)):
            raise ValueError(f"metric[{idx}] Dimensions must be a list")
        if len(dims_in) > 10:
            raise ValueError(
                f"metric[{idx}] has {len(dims_in)} Dimensions; AWS maximum "
                "is 10")
        dims: List[Dict[str, str]] = []
        for d in dims_in:
            if not isinstance(d, dict):
                raise ValueError(f"metric[{idx}] dimension must be a dict")
            dn = _pick(d, "Name", "name")
            dv = _pick(d, "Value", "value")
            if not isinstance(dn, str) or not dn.strip():
                raise ValueError(
                    f"metric[{idx}] dimension Name must be non-empty")
            if dv is None:
                raise ValueError(
                    f"metric[{idx}] dimension Value must be non-empty")
            dims.append({"Name": dn, "Value": str(dv)})

        value_present = "Value" in m or "value" in m
        stats_in = _pick(m, "StatisticValues", "statistic_values",
                         default=None)
        stats_present = stats_in is not None
        if value_present == stats_present:
            raise ValueError(
                f"metric[{idx}] must include exactly one of Value or "
                "StatisticValues")
        item: Dict[str, Any] = {"MetricName": name, "Dimensions": dims}
        if value_present:
            item["Value"] = _to_finite_float(
                _pick(m, "Value", "value"), f"metric[{idx}].Value")
        else:
            if not isinstance(stats_in, dict):
                raise ValueError(
                    f"metric[{idx}].StatisticValues must be a dict")
            sv = {}
            for canon, aliases in (
                    ("SampleCount", ("SampleCount", "sample_count")),
                    ("Sum", ("Sum", "sum")),
                    ("Minimum", ("Minimum", "minimum")),
                    ("Maximum", ("Maximum", "maximum"))):
                raw = _pick(stats_in, *aliases)
                if raw is None:
                    raise ValueError(
                        f"metric[{idx}].StatisticValues missing {canon}")
                sv[canon] = _to_finite_float(
                    raw, f"metric[{idx}].StatisticValues.{canon}")
            if sv["SampleCount"] < 0:
                raise ValueError("SampleCount must be non-negative")
            if sv["Minimum"] > sv["Maximum"]:
                raise ValueError("Minimum must be <= Maximum")
            item["StatisticValues"] = sv

        unit = _pick(m, "Unit", "unit", default="None")
        if unit is None:
            unit = "None"
        if not isinstance(unit, str) or unit not in CW_VALID_UNITS:
            raise ValueError(f"metric[{idx}] invalid CloudWatch Unit {unit!r}")
        item["Unit"] = unit

        ts_present = "Timestamp" in m or "timestamp" in m
        if ts_present:
            item["Timestamp"] = _validate_timestamp(
                _pick(m, "Timestamp", "timestamp"))
        else:
            item["Timestamp"] = now
        out_metrics.append(item)
    return {"Namespace": namespace, "MetricData": out_metrics}


def send_cloudwatch_metrics(endpoint_url: str, namespace: str,
                            metrics: List[Dict[str, Any]],
                            auth_token_or_sigv4_headers: Any = None,
                            timeout: float = 10.0) -> Dict[str, Any]:
    """POST validated PutMetricData JSON to an endpoint (real or mock)."""
    payload = build_cloudwatch_put_metric_data(namespace, metrics)
    body = json.dumps(payload).encode("utf-8")
    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if isinstance(auth_token_or_sigv4_headers, dict):
        for k, v in auth_token_or_sigv4_headers.items():
            headers[str(k)] = str(v)
    elif (isinstance(auth_token_or_sigv4_headers, str) and
          auth_token_or_sigv4_headers):
        headers["Authorization"] = auth_token_or_sigv4_headers
    req = urllib.request.Request(
        endpoint_url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(
            f"CloudWatch PutMetricData failed status={exc.code}: "
            f"{err_body}") from exc
    try:
        parsed = json.loads(raw) if raw.strip() else None
    except json.JSONDecodeError:
        parsed = raw
    return {
        "url": endpoint_url,
        "status": status,
        "request": payload,
        "response": parsed,
        "bytes_sent": len(body),
        "headers": headers,
    }


# ---------------------------------------------------------------------------
# S3 SigV4 presigned URLs
# ---------------------------------------------------------------------------

def _rfc3986(value: Any) -> str:
    return urllib.parse.quote(str(value), safe="-_.~")


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_signing_key(secret_key: str, date_stamp: str, region: str,
                       service: str) -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def _canonical_query(params: Dict[str, str]) -> str:
    return "&".join(
        f"{_rfc3986(k)}={_rfc3986(params[k])}"
        for k in sorted(params.keys())
    )


def generate_presigned_url(*, bucket: str, key: str, region: str,
                           access_key: str, secret_key: str,
                           method: str = "GET", expires_in: int = 3600,
                           endpoint: Optional[str] = None,
                           session_token: Optional[str] = None,
                           force_path_style: Optional[bool] = None,
                           timestamp_epoch: Optional[float] = None) -> str:
    """Generate an AWS SigV4 query-string presigned S3 URL (GET/PUT/...).

    Host style:
      - endpoint given + force_path_style default True (None): path-style
        `{scheme}://{host}/{bucket}/{key}` (local emulator friendly)
      - endpoint None (or force_path_style=False with endpoint): virtual-hosted
        `https://{bucket}.s3.{region}.amazonaws.com/{key}` (or
        `{scheme}://{bucket}.{endpoint_host}/{key}`)
    """
    if not bucket or not isinstance(bucket, str):
        raise ValueError("bucket must be non-empty string")
    if not isinstance(key, str):
        raise ValueError("key must be string")
    if not region or not isinstance(region, str):
        raise ValueError("region must be non-empty string")
    if not access_key or not isinstance(access_key, str):
        raise ValueError("access_key must be non-empty string")
    if not secret_key or not isinstance(secret_key, str):
        raise ValueError("secret_key must be non-empty string")
    if not isinstance(expires_in, int) or isinstance(expires_in, bool):
        raise ValueError("expires_in must be an integer number of seconds")
    if expires_in <= 0 or expires_in > 604800:
        raise ValueError("expires_in must be between 1 and 604800 seconds")
    method = method.upper()
    if not method:
        raise ValueError("method must be non-empty")

    key_clean = key.lstrip("/")
    encoded_bucket = _rfc3986(bucket)
    encoded_key = urllib.parse.quote(key_clean, safe="/-_.~")

    if endpoint is None:
        path_style = bool(force_path_style) if force_path_style is not None \
            else False
        if path_style:
            scheme = "https"
            host = f"s3.{region}.amazonaws.com"
            canonical_uri = f"/{encoded_bucket}/{encoded_key}"
        else:
            scheme = "https"
            host = f"{bucket}.s3.{region}.amazonaws.com"
            canonical_uri = f"/{encoded_key}"
    else:
        ep = endpoint.rstrip("/")
        parts = urllib.parse.urlsplit(ep)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"invalid endpoint URL: {endpoint!r}")
        if parts.path not in ("", "/"):
            raise ValueError(
                "endpoint must not include a path prefix; use bucket/key")
        scheme = parts.scheme
        base_netloc = parts.netloc
        path_style = bool(force_path_style) if force_path_style is not None \
            else True
        if path_style:
            host = base_netloc
            canonical_uri = f"/{encoded_bucket}/{encoded_key}"
        else:
            host = f"{bucket}.{base_netloc}"
            canonical_uri = f"/{encoded_key}"

    ts = time.time() if timestamp_epoch is None else float(timestamp_epoch)
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    scope = f"{date_stamp}/{region}/s3/aws4_request"

    params: Dict[str, str] = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{access_key}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires_in),
        "X-Amz-SignedHeaders": "host",
    }
    if session_token:
        params["X-Amz-Security-Token"] = session_token

    query = _canonical_query(params)
    canonical_headers = f"host:{host}\n"
    canonical_request = (
        f"{method}\n{canonical_uri}\n{query}\n{canonical_headers}\n"
        f"host\nUNSIGNED-PAYLOAD")
    string_to_sign = (
        "AWS4-HMAC-SHA256\n"
        f"{amz_date}\n{scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}")
    signing_key = _sigv4_signing_key(secret_key, date_stamp, region, "s3")
    signature = hmac.new(
        signing_key, string_to_sign.encode("utf-8"),
        hashlib.sha256).hexdigest()
    return f"{scheme}://{host}{canonical_uri}?{query}&X-Amz-Signature={signature}"


def verify_presigned_url_signature(url: str, secret_key: str, *,
                                   now_epoch: Optional[float] = None,
                                   region: str = "us-east-1",
                                   service: str = "s3",
                                   method: str = "GET"
                                   ) -> Tuple[bool, str]:
    """Verify a SigV4 presigned S3 URL's signature and expiry.

    Returns (True, "ok") or (False, reason) where reason is one of
    malformed_url / missing_signature / missing_parameter /
    unsupported_algorithm / malformed_credential / unsupported_signed_headers /
    invalid_date / signature_mismatch / invalid_expires / expired.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except Exception:
        return False, "malformed_url"
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False, "malformed_url"
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    params: Dict[str, str] = {}
    signature: Optional[str] = None
    for k, v in pairs:
        if k == "X-Amz-Signature":
            if signature is not None:
                return False, "malformed_url"
            signature = v
        else:
            if k in params:
                return False, "malformed_url"
            params[k] = v
    if not signature:
        return False, "missing_signature"
    for req in ("X-Amz-Algorithm", "X-Amz-Credential", "X-Amz-Date",
                "X-Amz-Expires", "X-Amz-SignedHeaders"):
        if req not in params:
            return False, "missing_parameter"
    if params["X-Amz-Algorithm"] != "AWS4-HMAC-SHA256":
        return False, "unsupported_algorithm"
    cred = params["X-Amz-Credential"].split("/")
    if len(cred) != 5 or cred[4] != "aws4_request" or not cred[0]:
        return False, "malformed_credential"
    _, date_stamp, cred_region, cred_service, _ = cred
    region_eff = cred_region or region
    service_eff = cred_service or service
    if params["X-Amz-SignedHeaders"] != "host":
        return False, "unsupported_signed_headers"
    try:
        issued_epoch = datetime.strptime(
            params["X-Amz-Date"], "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc).timestamp()
    except ValueError:
        return False, "invalid_date"
    try:
        expires = int(params["X-Amz-Expires"])
    except ValueError:
        return False, "invalid_expires"
    if expires <= 0 or expires > 604800:
        return False, "invalid_expires"

    canonical_uri = parts.path or "/"
    canonical_query = _canonical_query(params)
    canonical_headers = f"host:{parts.netloc}\n"
    canonical_request = (
        f"{method.upper()}\n{canonical_uri}\n{canonical_query}\n"
        f"{canonical_headers}\nhost\nUNSIGNED-PAYLOAD")
    scope = f"{date_stamp}/{region_eff}/{service_eff}/aws4_request"
    string_to_sign = (
        "AWS4-HMAC-SHA256\n"
        f"{params['X-Amz-Date']}\n{scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}")
    signing_key = _sigv4_signing_key(
        secret_key, date_stamp, region_eff, service_eff)
    expected = hmac.new(
        signing_key, string_to_sign.encode("utf-8"),
        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return False, "signature_mismatch"
    now = time.time() if now_epoch is None else float(now_epoch)
    if now > issued_epoch + expires:
        return False, "expired"
    return True, "ok"


if __name__ == "__main__":
    print(generate_presigned_url(
        bucket="test-bucket", key="objects/hello.txt", region="us-east-1",
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        timestamp_epoch=1700000000))
