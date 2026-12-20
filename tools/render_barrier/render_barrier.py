#!/usr/bin/env python3
"""Host-level RenderBarrier (`delayRender`, `continueRender`, `cancelRender`) with configurable
timeout resolved BEFORE invoking the deterministic frame kernel.

Implements blueprint Domain 1 line 50:
- Handle state machine: Pending -> Resolved | Cancelled(err) | TimedOut.
- `wait_all(timeout_ms=...)` blocks on a Condition until all handles leave Pending (or timeout).
- Structured errors (ERR_RENDER_TIMEOUT, ERR_RENDER_CANCELLED) include offending handle IDs,
  labels and elapsed_ms so Studio diagnostics pinpoint unclosed `delayRender` calls.
- Leak-free: completed handles removed from active table (archived in bounded history ring).
"""
from __future__ import annotations
import threading
import time
from typing import Callable, Any


class RenderBarrierError(Exception):
    def __init__(self, code: str, message: str, handles: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.handles = handles or []

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "handles": self.handles}


class RenderBarrier:
    def __init__(self, default_timeout_ms: float = 30000.0, history_limit: int = 1024):
        self.default_timeout_ms = float(default_timeout_ms)
        self._cond = threading.Condition(threading.RLock())
        self._pending: dict[int, dict] = {}
        self._done_recent: list[dict] = []
        self._history_limit = int(history_limit)
        self._next_handle = 1
        self._cancelled_all: str | None = None
        self._cancelled_pending: list[dict] = []
        self.total_delayed = 0
        self.total_continued = 0
        self.total_cancelled = 0
        self.total_timed_out = 0

    def delay_render(self, label: str = "") -> int:
        """Registers a pending barrier handle; returns integer handle_id."""
        with self._cond:
            if self._cancelled_all is not None:
                raise RenderBarrierError("ERR_RENDER_CANCELLED", f"barrier already cancelled: {self._cancelled_all}")
            hid = self._next_handle
            self._next_handle += 1
            self._pending[hid] = {
                "handle_id": hid,
                "label": str(label or f"delayRender-{hid}"),
                "started_monotonic": time.monotonic(),
                "state": "Pending",
            }
            self.total_delayed += 1
            return hid

    def continue_render(self, handle_id: int) -> bool:
        """Resolves a pending handle. Returns True if resolved, False if unknown/already resolved."""
        with self._cond:
            info = self._pending.pop(int(handle_id), None)
            if info is None:
                return False
            info["state"] = "Resolved"
            info["finished_monotonic"] = time.monotonic()
            self._record_done(info)
            self.total_continued += 1
            self._cond.notify_all()
            return True

    def cancel_render(self, handle_id: int | None = None, error: str = "cancelRender() called") -> int:
        """Cancels a specific handle (or all pending handles when handle_id is None). Returns count cancelled."""
        with self._cond:
            n = 0
            if handle_id is None:
                ids = list(self._pending.keys())
                self._cancelled_all = str(error)
            else:
                ids = [int(handle_id)] if int(handle_id) in self._pending else []
            for hid in ids:
                info = self._pending.pop(hid)
                info["state"] = "Cancelled"
                info["error"] = str(error)
                info["finished_monotonic"] = time.monotonic()
                self._record_done(info)
                self._cancelled_pending.append(info)
                n += 1
            self.total_cancelled += n
            self._cond.notify_all()
            return n

    def _record_done(self, info: dict) -> None:
        self._done_recent.append(info)
        if len(self._done_recent) > self._history_limit:
            self._done_recent = self._done_recent[-self._history_limit:]

    def pending_count(self) -> int:
        with self._cond:
            return len(self._pending)

    def _active_handles_unlocked(self) -> list[dict]:
        now = time.monotonic()
        return [
            {
                "handle_id": h["handle_id"],
                "label": h["label"],
                "age_ms": round((now - h["started_monotonic"]) * 1000.0, 3),
                "state": h["state"],
            }
            for h in self._pending.values()
        ]

    def active_handles(self) -> list[dict]:
        with self._cond:
            return self._active_handles_unlocked()

    def wait_all(self, timeout_ms: float | None = None) -> dict:
        """Blocks until all current handles resolve. Raises RenderBarrierError on cancel or timeout.
        Once wait_all returns ok, no new handles can be added without a new frame scope (callers gate frame
        execution by snapshotting handle generation)."""
        t_limit = float(timeout_ms) if timeout_ms is not None else self.default_timeout_ms
        deadline = time.monotonic() + max(0.0, t_limit) / 1000.0
        with self._cond:
            while True:
                if self._cancelled_all is not None or self._cancelled_pending:
                    bad = list(self._cancelled_pending) or self.active_handles()
                    raise RenderBarrierError("ERR_RENDER_CANCELLED",
                                             f"Render cancelled: {self._cancelled_all or (self._cancelled_pending[-1].get('error', 'cancelled') if self._cancelled_pending else '')}",
                                             bad)
                if not self._pending:
                    return {"ok": True, "resolved_handles": self.total_continued, "pending_remaining": 0}
                now = time.monotonic()
                remaining_s = deadline - now
                if remaining_s <= 0:
                    timed_out = self._active_handles_unlocked()
                    for info in timed_out:
                        self._pending.pop(info["handle_id"], None)
                        info["state"] = "TimedOut"
                        self._record_done(info)
                    self.total_timed_out += len(timed_out)
                    self._cond.notify_all()
                    labels = ", ".join(f"#{h['handle_id']} ({h['label']})" for h in timed_out[:8])
                    raise RenderBarrierError("ERR_RENDER_TIMEOUT",
                                             f"delayRender timed out after {t_limit:.0f} ms on handles: {labels}",
                                             timed_out)
                self._cond.wait(timeout=min(remaining_s, 0.25))


def render_frame_with_barriers(barrier: RenderBarrier, frame_fn: Callable[[int], Any],
                              frame_q16: int, timeout_ms: float | None = None) -> Any:
    """Resolve all pending RenderBarrier handles first; invoke pure frame kernel ONLY when unblocked
    and un-cancelled. Raises RenderBarrierError without calling frame_fn on cancel/timeout."""
    barrier.wait_all(timeout_ms=timeout_ms)
    return frame_fn(int(frame_q16))
