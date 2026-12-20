"""Google Fonts manifest loader with SHA-256 verification and local caching.

Manifest schema:
{
  "fonts": [
    {
      "family": "DejaVu Sans",
      "style": "normal",
      "weight": 400,
      "url": "http://127.0.0.1:PORT/DejaVuSans.ttf",   # or file:// or omitted
      "sha256": "<hex>",
      "local_path": "/optional/local/file.ttf"         # offline source
    }
  ]
}

Resolution rules:
- Cache file name: `<cache_dir>/<family>-<weight>-<sha8>.ttf` where `sha8` is
  the first 8 hex characters of `sha256`.
- Cache hit: existing file whose SHA-256 matches the manifest is returned
  without touching the network.
- Cache miss with `offline=True`: raises RuntimeError (never touches network).
- Cache miss online: `local_path` is copied when it exists and `url` is absent,
  otherwise `url` is fetched (`http(s)://`, `file://`, or plain path) via
  urllib. A SHA-256 mismatch against the manifest raises ValueError and does
  NOT write the cache file.
- Returns a list of resolved local font paths in manifest order, usable by
  `text_renderer.render_text_image(font_path=...)`.
"""

import hashlib
import json
import os
import shutil
import urllib.parse
import urllib.request


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _cache_name(entry):
    family = str(entry.get("family", "font")).replace("/", "_")
    weight = int(entry.get("weight", 400))
    sha = str(entry.get("sha256", "")).lower()
    sha8 = sha[:8] if len(sha) >= 8 else "nohash"
    return "%s-%d-%s.ttf" % (family, weight, sha8)


def _fetch_url(url, timeout):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme in ("http", "https", "file", ""):
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.read()
    raise ValueError("unsupported url scheme: %r" % (url,))


def load_google_fonts_manifest(manifest_path_or_obj, cache_dir, offline=False, timeout=20.0):
    """Downloads/caches fonts described by a manifest and returns local paths."""
    if isinstance(manifest_path_or_obj, (str, os.PathLike)):
        with open(manifest_path_or_obj, "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
    else:
        manifest = manifest_path_or_obj
    entries = manifest.get("fonts", []) if isinstance(manifest, dict) else list(manifest)
    os.makedirs(cache_dir, exist_ok=True)
    resolved = []
    for entry in entries:
        family = str(entry.get("family", "font"))
        weight = int(entry.get("weight", 400))
        expected = entry.get("sha256")
        expected = str(expected).lower() if expected else None
        cache_path = os.path.join(cache_dir, _cache_name(entry))
        if os.path.exists(cache_path):
            with open(cache_path, "rb") as fh:
                data = fh.read()
            actual = _sha256_bytes(data)
            if expected is not None and actual != expected:
                # Corrupt/mismatched cache entry: reject rather than trust.
                raise ValueError(
                    "cached font SHA-256 mismatch for %s (weight %d): expected %s got %s"
                    % (family, weight, expected, actual)
                )
            resolved.append(cache_path)
            continue
        if offline:
            raise RuntimeError(
                "offline=True and font %s (weight %d) is not cached at %s"
                % (family, weight, cache_path)
            )
        data = None
        local_path = entry.get("local_path")
        url = entry.get("url")
        if local_path and os.path.exists(local_path) and not url:
            with open(local_path, "rb") as fh:
                data = fh.read()
        elif url:
            data = _fetch_url(url, timeout)
        elif local_path and os.path.exists(local_path):
            with open(local_path, "rb") as fh:
                data = fh.read()
        else:
            raise FileNotFoundError(
                "manifest entry %s has no reachable url or local_path" % family
            )
        actual = _sha256_bytes(data)
        if expected is not None and actual != expected:
            raise ValueError(
                "SHA-256 mismatch for %s (weight %d): expected %s got %s"
                % (family, weight, expected, actual)
            )
        tmp_path = cache_path + ".tmp.%d" % os.getpid()
        with open(tmp_path, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, cache_path)
        resolved.append(cache_path)
    return resolved
