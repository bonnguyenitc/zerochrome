#!/usr/bin/env python3
"""HTTP(S) content-addressed asset fetcher with ETag revalidation and dedup.

Blob layout: `<cache_dir>/sha256/<sha[:2]>/<sha>` (atomic temp + os.replace).
Sidecars:    `<cache_dir>/meta/<sha[:2]>/<sha>.meta.json`
Per-URL state: `<cache_dir>/urls/<sha256(url)>.json` for conditional GETs.

Security: only http/https URLs are allowed by default; `file://` is rejected
unless `allow_file_urls=True`, and all other schemes (ftp://, data:, etc.) raise
ValueError (SSRF-safe scheme allowlist).
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


class AssetTooLargeError(ValueError):
    """Raised when an asset exceeds the configured max_bytes budget."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(path))
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _read_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def validate_url_scheme(url: str, allow_file_urls: bool = False) -> str:
    """Validate URL scheme; returns normalized scheme or raises ValueError."""
    if not isinstance(url, str) or not url:
        raise ValueError("URL must be a non-empty string")
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme in ("http", "https"):
        if not parsed.netloc:
            raise ValueError(f"HTTP(S) URL missing host: {url!r}")
        return scheme
    if scheme == "file":
        if not allow_file_urls:
            raise ValueError("file:// URLs are disabled (pass allow_file_urls=True to opt in)")
        return scheme
    raise ValueError(f"Unsupported URL scheme {scheme!r}; only http/https are allowed")


def _blob_path(cache_dir: Path, sha: str) -> Path:
    return cache_dir / "sha256" / sha[:2] / sha


def _meta_path(cache_dir: Path, sha: str) -> Path:
    return cache_dir / "meta" / sha[:2] / f"{sha}.meta.json"


def _url_state_path(cache_dir: Path, url: str) -> Path:
    u = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return cache_dir / "urls" / f"{u}.json"


def _parse_headers(resp) -> dict:
    return {
        "etag": resp.headers.get("ETag"),
        "last_modified": resp.headers.get("Last-Modified"),
        "content_type": resp.headers.get("Content-Type"),
    }


def _fetch_file(url: str, cache_dir: Path, max_bytes: int, parsed) -> dict:
    local = Path(urllib.request.url2pathname(parsed.path))
    if not local.is_file():
        raise FileNotFoundError(f"file URL target missing: {local}")
    size = local.stat().st_size
    if size > max_bytes:
        raise AssetTooLargeError(f"asset {url} is {size} bytes > max_bytes {max_bytes}")
    body = local.read_bytes()
    if len(body) > max_bytes:
        raise AssetTooLargeError(f"asset {url} exceeds max_bytes {max_bytes}")
    sha = hashlib.sha256(body).hexdigest()
    bp = _blob_path(cache_dir, sha)
    existed = bp.exists()
    if not existed:
        _atomic_write(bp, body)
    fetched = _now_iso()
    meta = {
        "url": url,
        "etag": None,
        "last_modified": None,
        "sha256": sha,
        "fetched_at": fetched,
        "size": len(body),
        "status": 200,
        "content_type": None,
    }
    _atomic_write(_meta_path(cache_dir, sha), json.dumps(meta).encode())
    state = {
        "url": url,
        "etag": None,
        "last_modified": None,
        "sha256": sha,
        "size": len(body),
        "fetched_at": fetched,
    }
    _atomic_write(_url_state_path(cache_dir, url), json.dumps(state).encode())
    return {
        "url": url,
        "path": str(bp),
        "sha256": sha,
        "size": len(body),
        "status": 200,
        "cache_hit": existed,
        "revalidated": False,
        "etag": None,
        "last_modified": None,
        "content_type": None,
        "fetched_at": fetched,
        "blob_reused": existed,
    }


def fetch_asset(url: str, cache_dir: str, headers: dict | None = None,
                max_bytes: int = 256 * 1024 * 1024, timeout: float = 15.0,
                allow_file_urls: bool = False) -> dict:
    """Fetch a URL into a content-addressed cache with ETag/Last-Modified revalidation."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be >= 0")
    scheme = validate_url_scheme(url, allow_file_urls=allow_file_urls)
    root = Path(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    parsed = urllib.parse.urlparse(url)
    if scheme == "file":
        return _fetch_file(url, root, max_bytes, parsed)

    base_headers = {"User-Agent": "remotion-rattle-img2/1.0"}
    if headers:
        base_headers.update({str(k): str(v) for k, v in headers.items()})
    state = _read_json(_url_state_path(root, url))
    cached_blob_ok = False
    if isinstance(state, dict) and isinstance(state.get("sha256"), str):
        cand = _blob_path(root, state["sha256"])
        cached_blob_ok = cand.is_file()
    merged = dict(base_headers)
    if cached_blob_ok and state:
        if state.get("etag") and not any(k.lower() == "if-none-match" for k in merged):
            merged["If-None-Match"] = state["etag"]
        if state.get("last_modified") and not any(k.lower() == "if-modified-since" for k in merged):
            merged["If-Modified-Since"] = state["last_modified"]

    req = urllib.request.Request(url, headers=merged, method="GET")
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            try:
                exc.close()
            except Exception:
                pass
            if not cached_blob_ok or not isinstance(state, dict):
                raise ValueError("server returned 304 but cached blob is missing")
            sha = state["sha256"]
            bp = _blob_path(root, sha)
            fetched = state.get("fetched_at")
            state["last_revalidated_at"] = _now_iso()
            _atomic_write(_url_state_path(root, url), json.dumps(state).encode())
            return {
                "url": url,
                "path": str(bp),
                "sha256": sha,
                "size": bp.stat().st_size if bp.exists() else int(state.get("size", 0)),
                "status": 304,
                "cache_hit": True,
                "revalidated": True,
                "etag": state.get("etag"),
                "last_modified": state.get("last_modified"),
                "content_type": None,
                "fetched_at": fetched,
                "blob_reused": True,
            }
        try:
            exc.close()
        except Exception:
            pass
        raise

    try:
        status = getattr(resp, "status", 200)
        if status == 304:
            if not cached_blob_ok or not isinstance(state, dict):
                raise ValueError("server returned 304 but cached blob is missing")
            sha = state["sha256"]
            bp = _blob_path(root, sha)
            state["last_revalidated_at"] = _now_iso()
            _atomic_write(_url_state_path(root, url), json.dumps(state).encode())
            return {
                "url": url, "path": str(bp), "sha256": sha,
                "size": bp.stat().st_size if bp.exists() else int(state.get("size", 0)),
                "status": 304, "cache_hit": True, "revalidated": True,
                "etag": state.get("etag"), "last_modified": state.get("last_modified"),
                "content_type": None, "fetched_at": state.get("fetched_at"), "blob_reused": True,
            }
        cl = resp.headers.get("Content-Length")
        if cl is not None:
            try:
                if int(cl) > max_bytes:
                    raise AssetTooLargeError(
                        f"asset {url} content-length {cl} exceeds max_bytes {max_bytes}")
            except ValueError as ve:
                if isinstance(ve, AssetTooLargeError):
                    raise
        chunks = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise AssetTooLargeError(f"asset {url} exceeds max_bytes {max_bytes}")
            chunks.append(chunk)
        body = b"".join(chunks)
        info = _parse_headers(resp)
        resp.close()
    finally:
        try:
            resp.close()
        except Exception:
            pass

    sha = hashlib.sha256(body).hexdigest()
    bp = _blob_path(root, sha)
    existed = bp.is_file()
    if not existed:
        _atomic_write(bp, body)
    fetched = _now_iso()
    meta = {
        "url": url,
        "etag": info["etag"],
        "last_modified": info["last_modified"],
        "sha256": sha,
        "fetched_at": fetched,
        "size": len(body),
        "status": 200,
        "content_type": info["content_type"],
    }
    _atomic_write(_meta_path(root, sha), json.dumps(meta).encode())
    state = {
        "url": url,
        "etag": info["etag"],
        "last_modified": info["last_modified"],
        "sha256": sha,
        "size": len(body),
        "fetched_at": fetched,
    }
    _atomic_write(_url_state_path(root, url), json.dumps(state).encode())
    return {
        "url": url,
        "path": str(bp),
        "sha256": sha,
        "size": len(body),
        "status": 200,
        "cache_hit": False,
        "revalidated": False,
        "etag": info["etag"],
        "last_modified": info["last_modified"],
        "content_type": info["content_type"],
        "fetched_at": fetched,
        "blob_reused": existed,
    }


def prefetch_assets(urls: list[str], cache_dir: str, max_workers: int = 4,
                    headers: dict | None = None, max_bytes: int = 256 * 1024 * 1024,
                    timeout: float = 15.0, allow_file_urls: bool = False) -> list[dict]:
    """Bounded-thread prefetch preserving input order in the result list."""
    if not urls:
        return []
    if max_workers <= 0:
        raise ValueError("max_workers must be positive")
    results: list[dict | None] = [None] * len(urls)

    def _work(i: int, u: str):
        results[i] = fetch_asset(u, cache_dir, headers=headers, max_bytes=max_bytes,
                                 timeout=timeout, allow_file_urls=allow_file_urls)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_work, i, u) for i, u in enumerate(urls)]
        for fut in futs:
            fut.result()
    return results  # type: ignore[return-value]
