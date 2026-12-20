#!/usr/bin/env python3
"""Studio v5 render jobs API + SSE event streams + cancellation.

Runs native `.rscene` renders through `build/remotion-rattle` piped directly
into `ffmpeg` (zero intermediate raw `.rgb24` files on disk), exposes bounded
queue/concurrency (`429 ERR_RENDER_BUSY`), frame-level progress events, and
process-group safe cancellation (SIGTERM -> 2s grace -> SIGKILL).
"""

from __future__ import annotations

import collections
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import v5_live

MAX_ACTIVE_JOBS = 1
MAX_QUEUED_JOBS = 16
EVENT_HISTORY_CAP = 2000
SUBSCRIBER_QUEUE_MAX = 64

ALLOWED_CODECS = {"h264", "vp9", "prores"}
ALLOWED_PIXEL_FORMATS = {
    "yuv420p",
    "yuv422p",
    "yuv444p",
    "yuv420p10le",
    "yuv422p10le",
    "yuv444p10le",
    "yuva420p",
    "rgb24",
    "rgba",
    "bgr24",
    "nv12",
    "gray",
    "gbrp",
}
ALLOWED_VIDEO_FORMATS = {"mp4", "webm", "mov"}
CONTENT_TYPES = {
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".png": "image/png",
}
ENCODER_BY_CODEC = {"h264": "libx264", "vp9": "libvpx-vp9", "prores": "prores_ks"}


class JobConfigError(Exception):
    pass


class JobNotFoundError(Exception):
    pass


class JobBusyError(Exception):
    pass


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _even_dim(v: float) -> int:
    iv = int(round(v))
    if iv < 2:
        return 2
    return iv - (iv % 2)


def validate_job_config(body: Any, width: int, height: int, fps: int, duration: int) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise JobConfigError("job payload must be a JSON object")
    mode = body.get("mode", "video")
    if not isinstance(mode, str) or mode not in ("video", "still"):
        raise JobConfigError("mode must be 'video' or 'still'")

    codec_raw = body.get("codec")
    if codec_raw is None:
        codec = "png" if mode == "still" else "h264"
    else:
        if not isinstance(codec_raw, str):
            raise JobConfigError("codec must be a string")
        codec = codec_raw.strip().lower()
    if mode == "video":
        if codec not in ALLOWED_CODECS:
            raise JobConfigError(f"unknown codec '{codec_raw}'; allowed: {sorted(ALLOWED_CODECS)}")
    else:
        if codec not in ("png", "h264", "vp9", "prores"):
            raise JobConfigError(f"unknown codec '{codec_raw}'")

    default_crf = {"h264": 23, "vp9": 32, "prores": 18, "png": 0}.get(codec, 23)
    crf_raw = body.get("crf", default_crf)
    if crf_raw is None:
        crf_raw = default_crf
    if not _is_int(crf_raw) or crf_raw < 0 or crf_raw > 63:
        raise JobConfigError("crf must be an integer between 0 and 63")
    crf = int(crf_raw)

    scale_raw = body.get("scale", 1.0)
    if not _is_num(scale_raw):
        raise JobConfigError("scale must be a number")
    scale = float(scale_raw)
    if not (0.1 <= scale <= 4.0):
        raise JobConfigError("scale must be between 0.1 and 4.0")

    muted = body.get("muted", False)
    if not isinstance(muted, bool):
        raise JobConfigError("muted must be a boolean")

    pixfmt_raw = body.get("pixelFormat", "yuv420p")
    if pixfmt_raw is None:
        pixfmt_raw = "yuv420p"
    if not isinstance(pixfmt_raw, str) or pixfmt_raw not in ALLOWED_PIXEL_FORMATS:
        raise JobConfigError(f"pixelFormat must be one of {sorted(ALLOWED_PIXEL_FORMATS)}")
    pixel_format = pixfmt_raw

    out_format_raw = body.get("outputFormat")
    if out_format_raw is not None:
        if not isinstance(out_format_raw, str):
            raise JobConfigError("outputFormat must be a string")
        out_format_raw = out_format_raw.strip().lower()
    if mode == "still":
        if out_format_raw is not None and out_format_raw != "png":
            raise JobConfigError("still jobs only support outputFormat 'png'")
        output_format = "png"
    else:
        if out_format_raw is None:
            output_format = {"h264": "mp4", "vp9": "webm", "prores": "mov"}[codec]
        else:
            if out_format_raw not in ALLOWED_VIDEO_FORMATS:
                raise JobConfigError(f"outputFormat must be one of {sorted(ALLOWED_VIDEO_FORMATS)}")
            compat = {
                "h264": {"mp4", "mov"},
                "vp9": {"webm", "mp4"},
                "prores": {"mov", "mp4"},
            }[codec]
            if out_format_raw not in compat:
                raise JobConfigError(f"outputFormat '{out_format_raw}' is incompatible with codec '{codec}'")
            output_format = out_format_raw

    frame_range = body.get("frameRange")
    start = 0
    end = duration
    if mode == "still":
        frame_raw = body.get("frame")
        if frame_raw is not None:
            if not _is_int(frame_raw) or frame_raw < 0 or frame_raw >= duration:
                raise JobConfigError(f"frame must be an integer in [0, {duration})")
            frame = int(frame_raw)
        elif frame_range is not None:
            if not isinstance(frame_range, (list, tuple)) or len(frame_range) != 2:
                raise JobConfigError("frameRange must be [start, end]")
            fs, fe = frame_range
            if not _is_int(fs) or not _is_int(fe):
                raise JobConfigError("frameRange entries must be integers")
            if fs < 0 or fs >= fe or fe > duration:
                raise JobConfigError(f"frameRange must satisfy 0 <= start < end <= duration ({duration})")
            frame = int(fs)
        else:
            frame = 0
        total = 1
        start = frame
        end = frame + 1
    else:
        frame = 0
        if frame_range is not None:
            if not isinstance(frame_range, (list, tuple)) or len(frame_range) != 2:
                raise JobConfigError("frameRange must be [start, end]")
            fs, fe = frame_range
            if not _is_int(fs) or not _is_int(fe):
                raise JobConfigError("frameRange entries must be integers")
            if fs < 0 or fs >= fe or fe > duration:
                raise JobConfigError(f"frameRange must satisfy 0 <= start < end <= duration ({duration})")
            start, end = int(fs), int(fe)
        total = end - start

    out_w = _even_dim(width * scale)
    out_h = _even_dim(height * scale)

    return {
        "mode": mode,
        "codec": codec,
        "crf": crf,
        "scale": scale,
        "muted": muted,
        "pixel_format": pixel_format,
        "output_format": output_format,
        "start": start,
        "end": end,
        "frame": frame,
        "total": total,
        "out_w": out_w,
        "out_h": out_h,
    }


class Job:
    def __init__(self, job_id: str, config: dict[str, Any], ctx: dict[str, Any]) -> None:
        self.job_id = job_id
        self.config = config
        self.ctx = ctx
        self.status = "queued"
        self.progress = {"rendered": 0, "total": int(config["total"]), "percent": 0.0}
        self.error: str | None = None
        self.cancelled = False
        self.created_at = time.time()
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.output_file: Path | None = None
        self.output_url: str | None = None
        self.cancel_event = threading.Event()
        self.events: list[dict[str, Any]] = []
        self.seq = 0
        self.subscribers: list[queue.Queue[dict[str, Any]]] = []
        self.procs: list[subprocess.Popen[bytes]] = []
        self.pgids: list[int] = []
        self.kill_timer: threading.Timer | None = None
        self.thread: threading.Thread | None = None
        self.out_dir: Path | None = None
        self.partial_file: Path | None = None

    @property
    def terminal(self) -> bool:
        return self.status in ("done", "error", "cancelled")

    def state_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "mode": self.config["mode"],
            "progress": dict(self.progress),
            "output_url": self.output_url if self.status == "done" else None,
            "error": self.error,
            "cancelled": self.cancelled,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


def _read_exact(stream: Any, n: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        try:
            chunk = stream.read(remaining)
        except (OSError, ValueError):
            return None
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class JobManager:
    def __init__(self, *, max_active: int = MAX_ACTIVE_JOBS, max_queued: int = MAX_QUEUED_JOBS) -> None:
        self.max_active = max(1, int(max_active))
        self.max_queued = max(1, int(max_queued))
        self._lock = threading.RLock()
        self.jobs: dict[str, Job] = {}
        self.queue: collections.deque[str] = collections.deque()
        self._out_dir: Path | None = None
        self._shutdown = False

    # ---- storage ----

    def out_dir(self) -> Path:
        with self._lock:
            if self._out_dir is None:
                base = Path("/tmp")
                self._out_dir = Path(tempfile.mkdtemp(prefix="studio_v5_jobs_", dir=str(base if base.is_dir() else ".")))
            return self._out_dir

    def _job_dir(self, job: Job) -> Path:
        d = self.out_dir() / job.job_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ---- events ----

    def _emit_locked(self, job: Job, event_type: str, data: dict[str, Any]) -> None:
        job.seq += 1
        ev = dict(data)
        ev["type"] = event_type
        ev["seq"] = job.seq
        ev["ts"] = time.time()
        job.events.append(ev)
        if len(job.events) > EVENT_HISTORY_CAP:
            # Keep the head compact but never drop the latest terminal events.
            del job.events[: len(job.events) - EVENT_HISTORY_CAP]
        for q in list(job.subscribers):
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

    def _emit(self, job: Job, event_type: str, data: dict[str, Any]) -> None:
        with self._lock:
            self._emit_locked(job, event_type, data)

    def subscribe(self, job_id: str) -> tuple[list[dict[str, Any]], queue.Queue[dict[str, Any]]]:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=SUBSCRIBER_QUEUE_MAX)
            job.subscribers.append(q)
            history = list(job.events)
            return history, q

    def unsubscribe(self, job_id: str, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is not None:
                try:
                    job.subscribers.remove(q)
                except ValueError:
                    pass

    # ---- submit / cancel ----

    def submit(self, body: Any, ctx: dict[str, Any]) -> Job:
        cfg = validate_job_config(body, int(ctx["width"]), int(ctx["height"]), int(ctx["fps"]), int(ctx["duration"]))
        with self._lock:
            if self._shutdown:
                raise JobBusyError("server is shutting down")
            active = sum(1 for j in self.jobs.values() if j.status == "running")
            queued = sum(1 for jid in self.queue if jid in self.jobs and self.jobs[jid].status == "queued")
            if active >= self.max_active and queued >= self.max_queued:
                raise JobBusyError("render job queue is full")
            job = Job(secrets.token_hex(8), cfg, ctx)
            self.jobs[job.job_id] = job
            self._emit_locked(job, "queued", {"status": "queued", "progress": dict(job.progress)})
            if active < self.max_active:
                self._start_job_locked(job)
            else:
                job.status = "queued"
                self.queue.append(job.job_id)
            return job

    def _start_job_locked(self, job: Job) -> None:
        job.status = "running"
        job.started_at = time.time()
        th = threading.Thread(target=self._run_job, args=(job,), name=f"studio-v5-job-{job.job_id}", daemon=True)
        job.thread = th
        th.start()

    def _start_next_locked(self) -> None:
        if self._shutdown:
            return
        active = sum(1 for j in self.jobs.values() if j.status == "running")
        while active < self.max_active and self.queue:
            jid = self.queue.popleft()
            job = self.jobs.get(jid)
            if job is None or job.status != "queued" or job.cancel_event.is_set():
                continue
            self._start_job_locked(job)
            active += 1

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            return job

    def get_state(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            return job.state_dict()

    def _kill_job_procs(self, job: Job) -> None:
        procs = list(job.procs)
        pgids = list(job.pgids)
        for proc in procs:
            try:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        deadline = time.monotonic() + 1.5
        for proc in procs:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except Exception:
                pass
        for proc, pg in zip(procs, pgids):
            try:
                if proc.poll() is None:
                    os.killpg(pg, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        for proc in procs:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass

    def _force_kill(self, job_id: str) -> None:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None or job.terminal:
                return
            pgids = list(job.pgids)
            procs = list(job.procs)
        for proc, pg in zip(procs, pgids):
            try:
                if proc.poll() is None:
                    os.killpg(pg, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    def cancel(self, job_id: str) -> dict[str, Any]:
        from_lock_kill: list[tuple[subprocess.Popen[bytes], int]] = []
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            if job.terminal:
                return job.state_dict()
            job.cancel_event.set()
            if job.status == "queued":
                try:
                    self.queue.remove(job_id)
                except ValueError:
                    pass
                job.status = "cancelled"
                job.cancelled = True
                job.finished_at = time.time()
                self._emit_locked(
                    job,
                    "cancelled",
                    {"status": "cancelled", "cancelled": True, "progress": dict(job.progress)},
                )
                self._start_next_locked()
                return job.state_dict()
            from_lock_kill = list(zip(job.procs, job.pgids))
        for proc, pg in from_lock_kill:
            try:
                if proc.poll() is None:
                    os.killpg(pg, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        timer = threading.Timer(2.0, self._force_kill, args=(job_id,))
        timer.daemon = True
        with self._lock:
            job.kill_timer = timer
        timer.start()
        with self._lock:
            return job.state_dict()

    # ---- job runner ----

    def _run_job(self, job: Job) -> None:
        try:
            if job.config["mode"] == "still":
                self._run_still(job)
            else:
                self._run_video(job)
        except Exception as exc:  # pragma: no cover - defensive
            with self._lock:
                if job.cancel_event.is_set():
                    self._finalize_cancelled_locked(job)
                else:
                    self._finalize_error_locked(job, f"job runner error: {exc}")

    def _set_progress_locked(self, job: Job, rendered: int, total: int, emit: bool = True) -> None:
        pct = round((float(rendered) / float(max(1, total))) * 100.0, 2)
        if rendered >= total:
            pct = 100.0
        job.progress = {"rendered": int(rendered), "total": int(total), "percent": pct}
        if emit:
            self._emit_locked(job, "progress", {"status": job.status, "progress": dict(job.progress)})

    def _finalize_error_locked(self, job: Job, message: str) -> None:
        self._kill_job_procs(job)
        self._cleanup_job_files(job)
        job.status = "error"
        job.error = message
        job.finished_at = time.time()
        self._emit_locked(
            job,
            "error",
            {"status": "error", "error": message, "progress": dict(job.progress)},
        )
        self._start_next_locked()

    def _finalize_cancelled_locked(self, job: Job) -> None:
        self._kill_job_procs(job)
        if job.kill_timer is not None:
            job.kill_timer.cancel()
        self._cleanup_job_files(job)
        job.status = "cancelled"
        job.cancelled = True
        job.output_file = None
        job.output_url = None
        job.finished_at = time.time()
        self._emit_locked(
            job,
            "cancelled",
            {"status": "cancelled", "cancelled": True, "progress": dict(job.progress)},
        )
        self._start_next_locked()

    def _cleanup_job_files(self, job: Job) -> None:
        for p in (job.output_file, job.partial_file):
            if p is not None:
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass
        if job.out_dir is not None:
            try:
                wav = job.out_dir / "audio.wav"
                if wav.exists():
                    wav.unlink()
            except OSError:
                pass

    def _run_still(self, job: Job) -> None:
        cfg = job.config
        ctx = job.ctx
        job_dir = self._job_dir(job)
        job.out_dir = job_dir
        total = cfg["total"]
        with self._lock:
            if job.cancel_event.is_set():
                self._finalize_cancelled_locked(job)
                return
            self._set_progress_locked(job, 0, total, emit=True)
        scene_text = ctx["scene_text"]
        frame = int(cfg["frame"])
        out_w, out_h = int(cfg["out_w"]), int(cfg["out_h"])
        try:
            png, _meta = v5_live.render_scene_png(
                Path(ctx["binary_path"]),
                ctx.get("asset_root"),
                scene_text,
                frame,
                out_w,
                out_h,
                allow_proxy=False,
                compress_level=3,
            )
        except v5_live.RenderError as exc:
            with self._lock:
                if job.cancel_event.is_set():
                    self._finalize_cancelled_locked(job)
                else:
                    self._finalize_error_locked(job, f"{exc.code}: {exc.message}")
            return
        out_path = job_dir / "output.png"
        with self._lock:
            if job.cancel_event.is_set():
                self._finalize_cancelled_locked(job)
                return
        out_path.write_bytes(png)
        with self._lock:
            if job.cancel_event.is_set():
                self._finalize_cancelled_locked(job)
                return
            self._set_progress_locked(job, 1, 1, emit=True)
            job.output_file = out_path
            job.output_url = f"/api/jobs/{job.job_id}/output"
            job.status = "done"
            job.finished_at = time.time()
            self._emit_locked(
                job,
                "done",
                {
                    "status": "done",
                    "output_url": job.output_url,
                    "progress": dict(job.progress),
                },
            )
            self._start_next_locked()

    def _run_video(self, job: Job) -> None:
        cfg = job.config
        ctx = job.ctx
        job_dir = self._job_dir(job)
        job.out_dir = job_dir
        total = int(cfg["total"])
        start = int(cfg["start"])
        end = int(cfg["end"])
        native_w, native_h = int(ctx["width"]), int(ctx["height"])
        fps = int(ctx["fps"])
        out_w, out_h = int(cfg["out_w"]), int(cfg["out_h"])
        codec = cfg["codec"]
        pixfmt = cfg["pixel_format"]
        out_format = cfg["output_format"]
        scene_text = ctx["scene_text"]
        binary_path = Path(ctx["binary_path"])
        asset_root = ctx.get("asset_root")
        cwd = str(asset_root) if asset_root is not None else str(Path.cwd())
        job.error = None

        with self._lock:
            if job.cancel_event.is_set():
                self._finalize_cancelled_locked(job)
                return
            self._set_progress_locked(job, 0, total, emit=True)

        wav_path: Path | None = None
        if not cfg["muted"]:
            wav = v5_live.render_audio_wav(binary_path, asset_root, scene_text)
            if wav:
                wav_path = job_dir / "audio.wav"
                wav_path.write_bytes(wav)

        partial = job_dir / f"output.part.{out_format}"
        final_out = job_dir / f"output.{out_format}"
        job.partial_file = partial
        ff_err_path = job_dir / "ffmpeg.stderr.log"
        elf_err_path = job_dir / "elf.stderr.log"

        ff_cmd: list[str] = [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{native_w}x{native_h}",
            "-r",
            str(fps),
            "-i",
            "pipe:0",
        ]
        if wav_path is not None:
            ff_cmd.extend(["-ss", f"{start / float(fps):.6f}", "-i", str(wav_path)])
        if out_w != native_w or out_h != native_h:
            ff_cmd.extend(["-vf", f"scale={out_w}:{out_h}:flags=bilinear"])
        if codec == "h264":
            ff_cmd.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", str(cfg["crf"]), "-pix_fmt", pixfmt])
        elif codec == "vp9":
            ff_cmd.extend(
                [
                    "-c:v",
                    "libvpx-vp9",
                    "-crf",
                    str(cfg["crf"]),
                    "-b:v",
                    "0",
                    "-pix_fmt",
                    pixfmt,
                    "-row-mt",
                    "1",
                    "-deadline",
                    "good",
                    "-cpu-used",
                    "4",
                ]
            )
        else:  # prores
            prores_pix = pixfmt if pixfmt != "yuv420p" else "yuv422p10le"
            ff_cmd.extend(["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", prores_pix])
        if wav_path is not None:
            if out_format == "webm":
                ff_cmd.extend(["-c:a", "libopus", "-b:a", "96k"])
            else:
                ff_cmd.extend(["-c:a", "aac", "-b:a", "128k"])
            ff_cmd.extend(["-t", f"{total / float(fps):.6f}"])
        if out_format in ("mp4", "mov"):
            ff_cmd.extend(["-movflags", "+faststart"])
        ff_cmd.append(str(partial))

        elf_cmd: list[str] = [str(binary_path)]
        if asset_root is not None:
            elf_cmd.extend(["--asset-root", str(asset_root)])

        ff_err_file = open(ff_err_path, "wb")
        elf_err_file = open(elf_err_path, "wb")
        elf_proc: subprocess.Popen[bytes] | None = None
        ff_proc: subprocess.Popen[bytes] | None = None
        try:
            elf_proc = subprocess.Popen(
                elf_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=elf_err_file,
                cwd=cwd,
                start_new_session=True,
            )
            ff_proc = subprocess.Popen(
                ff_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=ff_err_file,
                cwd=cwd,
                start_new_session=True,
            )
            with self._lock:
                job.procs = [elf_proc, ff_proc]
                job.pgids = [elf_proc.pid, ff_proc.pid]
            assert elf_proc.stdin is not None and elf_proc.stdout is not None and ff_proc.stdin is not None
            payload = f"RENDER raw {start} {end}\n".encode("utf-8") + scene_text.encode("utf-8")
            try:
                elf_proc.stdin.write(payload)
                elf_proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass

            frame_bytes = native_w * native_h * 3
            step = max(1, total // 50)
            rendered = 0
            last_emit = 0
            while rendered < total:
                if job.cancel_event.is_set():
                    break
                chunk = _read_exact(elf_proc.stdout, frame_bytes)
                if chunk is None:
                    break
                if job.cancel_event.is_set():
                    break
                try:
                    ff_proc.stdin.write(chunk)
                except (BrokenPipeError, OSError):
                    break
                rendered += 1
                if rendered <= 2 or rendered == total or rendered % step == 0:
                    with self._lock:
                        if job.cancel_event.is_set():
                            break
                        self._set_progress_locked(job, rendered, total, emit=True)
                        last_emit = rendered
            try:
                ff_proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                if elf_proc.stdin and not elf_proc.stdin.closed:
                    elf_proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                elf_proc.stdout.close()
            except (OSError, ValueError):
                pass

            if job.cancel_event.is_set():
                with self._lock:
                    self._finalize_cancelled_locked(job)
                return

            elf_rc = elf_proc.wait(timeout=30)
            ff_rc = ff_proc.wait(timeout=120)
            if job.cancel_event.is_set():
                with self._lock:
                    self._finalize_cancelled_locked(job)
                return
            if elf_rc != 0:
                err_text = ""
                try:
                    err_text = elf_err_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    pass
                err = v5_live.parse_engine_error(err_text)
                msg = (
                    f"{err.get('code')}: {err.get('message')}"
                    if err
                    else f"native render failed (rc={elf_rc}): {err_text[-400:]}"
                )
                with self._lock:
                    self._finalize_error_locked(job, msg)
                return
            if ff_rc != 0 or not partial.is_file():
                err_text = ""
                try:
                    err_text = ff_err_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    pass
                with self._lock:
                    self._finalize_error_locked(job, f"ffmpeg failed (rc={ff_rc}): {err_text[-400:]}")
                return
            if rendered != total:
                with self._lock:
                    self._finalize_error_locked(job, f"frame count mismatch: rendered {rendered} of {total}")
                return
            if partial.stat().st_size <= 0:
                with self._lock:
                    self._finalize_error_locked(job, "ffmpeg produced an empty output file")
                return
            os.replace(partial, final_out)
            with self._lock:
                if job.cancel_event.is_set():
                    self._finalize_cancelled_locked(job)
                    return
                if job.kill_timer is not None:
                    job.kill_timer.cancel()
                self._cleanup_aux_files(job)
                job.output_file = final_out
                job.partial_file = None
                job.output_url = f"/api/jobs/{job.job_id}/output"
                job.status = "done"
                self._set_progress_locked(job, total, total, emit=False)
                job.finished_at = time.time()
                job.procs = []
                job.pgids = []
                self._emit_locked(
                    job,
                    "done",
                    {
                        "status": "done",
                        "output_url": job.output_url,
                        "progress": dict(job.progress),
                    },
                )
                self._start_next_locked()
        except Exception as exc:
            with self._lock:
                if job.cancel_event.is_set():
                    self._finalize_cancelled_locked(job)
                else:
                    self._finalize_error_locked(job, f"render pipeline error: {exc}")
        finally:
            try:
                ff_err_file.close()
            except OSError:
                pass
            try:
                elf_err_file.close()
            except OSError:
                pass
            # Ensure no child lingers on any path.
            for p in (elf_proc, ff_proc):
                if p is not None and p.poll() is None:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    try:
                        p.wait(timeout=2.0)
                    except Exception:
                        pass

    def _cleanup_aux_files(self, job: Job) -> None:
        if job.out_dir is None:
            return
        for name in ("audio.wav", "ffmpeg.stderr.log", "elf.stderr.log"):
            try:
                p = job.out_dir / name
                if p.exists():
                    p.unlink()
            except OSError:
                pass

    def output_info(self, job_id: str) -> tuple[Path, str]:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise JobNotFoundError(job_id)
            if job.status != "done" or job.output_file is None or not job.output_file.is_file():
                raise FileNotFoundError(job_id)
            path = job.output_file
            ctype = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
            return path, ctype

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            jobs = list(self.jobs.values())
        for job in jobs:
            if not job.terminal:
                try:
                    self.cancel(job.job_id)
                except Exception:
                    pass
        deadline = time.monotonic() + 4.0
        for job in jobs:
            th = job.thread
            if th is not None and th.is_alive():
                th.join(timeout=max(0.0, deadline - time.monotonic()))
        for job in jobs:
            if not job.terminal:
                with self._lock:
                    self._finalize_cancelled_locked(job)
            th = job.thread
            if th is not None and th.is_alive():
                th.join(timeout=0.5)
        with self._lock:
            od = self._out_dir
            self._out_dir = None
            self.jobs.clear()
        if od is not None:
            shutil.rmtree(od, ignore_errors=True)
