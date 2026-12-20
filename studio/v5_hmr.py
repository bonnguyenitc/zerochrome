#!/usr/bin/env python3
"""File-watcher HMR hub for Studio v5 (`GET /api/hmr` SSE)."""

from __future__ import annotations

import hashlib
import os
import queue
import threading
import time
from pathlib import Path
from typing import Any


class HmrHub:
    def __init__(self, scenes_dir: Path | None, *, poll_interval: float = 0.15, max_files: int = 500) -> None:
        self.scenes_dir = scenes_dir
        self.poll_interval = max(0.05, float(poll_interval))
        self.max_files = max(1, int(max_files))
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []
        self._snapshot: dict[str, tuple[int, int, str]] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last_event: dict[str, Any] | None = None
        self._seq = 0
        self._primed = False

    # ---- lifecycle ----

    def ensure_started(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            need_prime = not self._primed
            if need_prime:
                try:
                    # Prime synchronously so an edit immediately after subscribe is never lost.
                    self._scan_once()
                except Exception:
                    pass
            self._thread = threading.Thread(target=self._run, name="studio-v5-hmr", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            th = self._thread
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait({"type": "shutdown"})
            except queue.Full:
                pass
        if th is not None and th.is_alive():
            th.join(timeout=1.5)
        with self._lock:
            self._thread = None

    # ---- subscriptions ----

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        self.ensure_started()
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=32)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass

    def last_event(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_event) if self._last_event else None

    # ---- change detection ----

    def _iter_scene_files(self) -> list[tuple[str, Path]]:
        root = self.scenes_dir
        if root is None:
            return []
        try:
            root_res = root.resolve()
        except OSError:
            return []
        if not root_res.is_dir():
            return []
        found: list[tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(root_res, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "__pycache__")
            for name in sorted(filenames):
                if not name.endswith(".rscene"):
                    continue
                p = Path(dirpath) / name
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    rel = p.resolve().relative_to(root_res).as_posix()
                except (OSError, ValueError):
                    continue
                found.append((rel, p))
                if len(found) >= self.max_files:
                    return found
        return found

    @staticmethod
    def _file_sha(path: Path) -> str | None:
        try:
            data = path.read_bytes()
        except OSError:
            return None
        return hashlib.sha256(data).hexdigest()

    def _scan_once(self) -> list[dict[str, Any]]:
        files = self._iter_scene_files()
        current: dict[str, tuple[int, int, str]] = {}
        for rel, path in files:
            try:
                st = path.stat()
            except OSError:
                continue
            entry = self._snapshot.get(rel)
            if entry is not None and entry[0] == st.st_mtime_ns and entry[1] == st.st_size:
                current[rel] = entry
                continue
            sha = self._file_sha(path)
            if sha is None:
                continue
            current[rel] = (st.st_mtime_ns, st.st_size, sha)
        events: list[dict[str, Any]] = []
        if self._primed:
            for rel, val in current.items():
                old = self._snapshot.get(rel)
                if old is None or old != val:
                    events.append(
                        {
                            "type": "scene-changed",
                            "path_rel": rel,
                            "sha": val[2],
                            "mtime_ns": val[0],
                            "size": val[1],
                        }
                    )
            for rel, old in self._snapshot.items():
                if rel not in current:
                    events.append(
                        {
                            "type": "scene-changed",
                            "path_rel": rel,
                            "sha": old[2],
                            "mtime_ns": old[0],
                            "deleted": True,
                        }
                    )
        self._snapshot = current
        self._primed = True
        return events

    def _broadcast(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._seq += 1
            ev = dict(event)
            ev["seq"] = self._seq
            ev["ts"] = time.time()
            self._last_event = ev
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(ev)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    pass

    def notify_change(self, path_rel: str | None, sha: str | None = None, mtime_ns: int | None = None) -> dict[str, Any]:
        """Broadcast an immediate change event (e.g. from `POST /api/scene`)."""
        if path_rel is not None and self.scenes_dir is not None:
            try:
                p = (self.scenes_dir / path_rel)
                if p.is_file():
                    st = p.stat()
                    if mtime_ns is None:
                        mtime_ns = st.st_mtime_ns
                    if sha is None:
                        sha = self._file_sha(p)
                    with self._lock:
                        self._snapshot[path_rel] = (st.st_mtime_ns, st.st_size, sha or "")
            except OSError:
                pass
        ev = {
            "type": "scene-changed",
            "path_rel": path_rel,
            "sha": sha,
            "mtime_ns": mtime_ns,
            "source": "save",
        }
        self._broadcast(ev)
        return ev

    def _run(self) -> None:
        # Snapshot is primed synchronously in ensure_started(); the polling loop
        # must never discard a change that happened between subscribe and start.
        while not self._stop.wait(self.poll_interval):
            try:
                events = self._scan_once()
                for ev in events:
                    self._broadcast(ev)
            except Exception:
                # Watcher must never crash the server.
                pass
