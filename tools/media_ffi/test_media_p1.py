#!/usr/bin/env python3
"""P1 alpha & codec verification tests for tools/media_ffi.

Generates deterministic procedural RGBA32 frames (fully transparent background,
opaque circle alpha=255, semi-transparent inner disc alpha=128), streams them
directly to the encoders (zero raw RGB24/RGBA dump files on disk), then
decodes and measures alpha planes for VP9 alpha WebM and ProRes 4444 MOV, plus
H.264 MP4, AV1 WebM, AAC streaming decode, audio mux, HW encoder probing and
pure-Python ISOBMFF/EBML container cross-checks against ffprobe.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import media_bridge as mb  # noqa: E402

W, H = 128, 128
N_FRAMES = 60
FPS_NUM, FPS_DEN = 30, 1
R_OUTER = 18
R_INNER = 8

REPORT_PATH = "/tmp/p1_media_report.json"
RESULTS = []


def record(name: str, passed: bool, detail: dict) -> None:
    RESULTS.append({"name": name, "passed": bool(passed), "detail": detail})
    print(f"[{'PASS' if passed else 'FAIL'}] {name}: "
          f"{json.dumps(detail, default=str)[:600]}")


def circle_center(frame_idx: int, nframes: int):
    t = frame_idx / float(max(1, nframes - 1))
    cx = int(round(22 + (W - 44) * t))
    cy = H // 2
    return cx, cy


def make_rgba_frame(w: int, h: int, frame_idx: int, nframes: int) -> bytearray:
    buf = bytearray(w * h * 4)  # fully transparent black background
    cx, cy = circle_center(frame_idx, nframes)
    r_out2 = R_OUTER * R_OUTER
    r_in2 = R_INNER * R_INNER
    for y in range(h):
        dy = y - cy
        row = y * w * 4
        for x in range(w):
            dx = x - cx
            d2 = dx * dx + dy * dy
            off = row + x * 4
            if d2 <= r_in2:
                buf[off] = 40
                buf[off + 1] = 200
                buf[off + 2] = 60
                buf[off + 3] = 128
            elif d2 <= r_out2:
                buf[off] = 220
                buf[off + 1] = 40
                buf[off + 2] = 40
                buf[off + 3] = 255
            # else alpha stays 0
    return buf


def frame_stream(nframes: int):
    for i in range(nframes):
        yield make_rgba_frame(W, H, i, nframes)


def region_alpha_stats(rgba: bytes | bytearray, frame_idx: int,
                       nframes: int) -> dict:
    """Classify pixels by the known procedural mask and measure alpha."""
    cx, cy = circle_center(frame_idx, nframes)
    r_out2 = R_OUTER * R_OUTER
    r_in2 = R_INNER * R_INNER
    bg2 = (R_OUTER + 4) * (R_OUTER + 4)
    regions = {
        "background_outside": [],
        "opaque_circle": [],
        "semi_disc": [],
    }
    for y in range(H):
        dy = y - cy
        row = y * W * 4
        for x in range(W):
            dx = x - cx
            d2 = dx * dx + dy * dy
            a = rgba[row + x * 4 + 3]
            if d2 <= r_in2:
                regions["semi_disc"].append(a)
            elif d2 <= r_out2:
                regions["opaque_circle"].append(a)
            elif d2 > bg2:
                regions["background_outside"].append(a)
    out = {}
    for k, vals in regions.items():
        if vals:
            out[k] = {
                "min": min(vals), "max": max(vals),
                "mean": round(sum(vals) / len(vals), 3),
                "count": len(vals),
            }
        else:
            out[k] = {"min": None, "max": None, "mean": None, "count": 0}
    return out


def decode_and_capture(path: str, keep_indices: set) -> tuple:
    captured = {}
    meta = {}

    def cb(idx, pts, view):
        if idx in keep_indices:
            captured[idx] = bytes(view)
        meta["last_idx"] = idx
        meta["last_pts"] = pts

    stats = mb.decode_video_frames(path, cb, width=W, height=H)
    return stats, captured


def ffprobe_raw(path: str) -> dict:
    res = subprocess.run(
        [mb.FFPROBE, "-v", "error", "-show_streams", "-show_format",
         "-of", "json", path],
        stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return json.loads(res.stdout or "{}")


def main() -> int:
    work = f"/tmp/p1_media_work_{os.getpid()}"
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(work, exist_ok=True)
    try:
        # ------------------------------------------------------------------
        # 0. Native helper + buffer bounds checks
        # ------------------------------------------------------------------
        so_path = mb.ensure_helper_lib(force=True)
        frame0 = make_rgba_frame(W, H, 0, N_FRAMES)
        bounds_ok = True
        bounds_detail = {"helper_so": so_path}
        try:
            mb.check_frame_buffer(frame0, W, H, 4)
            bounds_detail["accepts_exact_rgba"] = True
        except Exception as exc:
            bounds_ok = False
            bounds_detail["accepts_exact_rgba_error"] = str(exc)
        try:
            mb.check_frame_buffer(bytearray(W * H * 4 - 1), W, H, 4)
            bounds_ok = False
            bounds_detail["rejects_short"] = False
        except ValueError:
            bounds_detail["rejects_short"] = True
        try:
            mb.check_frame_buffer(frame0, 0, H, 4)
            bounds_ok = False
        except ValueError:
            bounds_detail["rejects_zero_dim"] = True
        st0 = mb.alpha_stats(frame0)
        bounds_detail["frame0_alpha_stats"] = st0
        bounds_detail["frame0_fnv1a64"] = mb.fnv1a64(frame0)
        expected_zero = (W * H) - sum(
            1 for i in range(W * H)
            if (i % W - circle_center(0, N_FRAMES)[0]) ** 2 +
            (i // W - circle_center(0, N_FRAMES)[1]) ** 2 <= R_OUTER ** 2)
        bounds_ok = bounds_ok and st0["min"] == 0 and st0["max"] == 255
        bounds_ok = bounds_ok and st0["zero_count"] == expected_zero
        bounds_detail["expected_zero_count"] = expected_zero
        bounds_detail["helper_loaded"] = mb.load_helper() is not None
        record("native_helper_and_buffer_bounds", bounds_ok, bounds_detail)

        # ------------------------------------------------------------------
        # 1. Hardware encoder probe
        # ------------------------------------------------------------------
        t0 = time.time()
        hw = mb.probe_hw_encoders(refresh=True)
        hw_elapsed = time.time() - t0
        hw_ok = (
            hw_elapsed < 10.0 and
            isinstance(hw.get("hardware"), dict) and
            all(k in hw["hardware"] for k in
                ("h264_nvenc", "hevc_nvenc", "h264_vaapi", "hevc_vaapi",
                 "h264_qsv", "hevc_qsv", "h264_videotoolbox")) and
            hw.get("deterministic_default") == "libx264" and
            hw.get("software_available", {}).get("libx264") is True and
            hw.get("software_available", {}).get("libvpx-vp9") is True and
            hw.get("prefer_hardware") is False)
        record("probe_hw_encoders", hw_ok,
               {"elapsed_s": round(hw_elapsed, 3), "probe": hw})

        # ------------------------------------------------------------------
        # 2. VP9 alpha WebM (yuva420p, -auto-alt-ref 0)
        # ------------------------------------------------------------------
        vp9_path = os.path.join(work, "vp9_alpha.webm")
        vp9_enc = mb.encode_video_stream(
            frame_stream(N_FRAMES), vp9_path,
            width=W, height=H, fps_num=FPS_NUM, fps_den=FPS_DEN,
            codec="vp9", pixel_format="yuva420p", crf=18, gop=12, muted=True)
        vp9_probe = mb.probe_media(vp9_path)
        vp9_raw = ffprobe_raw(vp9_path)
        vp9_stats, vp9_frames = decode_and_capture(
            vp9_path, {0, N_FRAMES // 2, N_FRAMES - 1})
        keep = [0, N_FRAMES // 2, N_FRAMES - 1]
        vp9_regions = {str(i): region_alpha_stats(
            vp9_frames[i], i, N_FRAMES) for i in keep if i in vp9_frames}
        vp9_fails = []
        if vp9_enc["frames_written"] != N_FRAMES:
            vp9_fails.append("frames_written")
        if vp9_stats["frames"] != N_FRAMES:
            vp9_fails.append(f"decoded_frames={vp9_stats['frames']}")
        if vp9_probe["video_codec"] != "vp9":
            vp9_fails.append(f"codec={vp9_probe['video_codec']}")
        if not vp9_probe["has_alpha"]:
            vp9_fails.append(f"has_alpha false pix_fmt={vp9_probe['pix_fmt']}")
        for i, stat in vp9_regions.items():
            if not (stat["background_outside"]["max"] < 12):
                vp9_fails.append(f"bg alpha max {stat['background_outside']}")
            if not (stat["opaque_circle"]["min"] > 230):
                vp9_fails.append(f"opaque alpha min {stat['opaque_circle']}")
            semi = stat["semi_disc"]
            if not (semi["min"] <= 160 and semi["max"] >= 96):
                vp9_fails.append(f"semi alpha {semi}")
        vs = vp9_raw.get("streams", [{}])[0]
        vp9_raw_pix_fmt = vs.get("pix_fmt")
        vp9_raw_tags = dict(vs.get("tags") or {})
        vp9_fmt_tags = dict(vp9_raw.get("format", {}).get("tags") or {})
        record("vp9_alpha_webm", not vp9_fails, {
            "output": vp9_path,
            "output_bytes": os.path.getsize(vp9_path),
            "ffprobe_codec_name": vs.get("codec_name"),
            "ffprobe_pix_fmt": vp9_raw_pix_fmt,
            "ffprobe_stream_tags": vp9_raw_tags,
            "ffprobe_format_tags": vp9_fmt_tags,
            "probe_has_alpha": vp9_probe["has_alpha"],
            "probe_pix_fmt": vp9_probe["pix_fmt"],
            "ebml_alpha_mode": (vp9_probe.get("ebml") or {}).get("alpha_mode"),
            "decoded_frames": vp9_stats["frames"],
            "decoded_bytes": vp9_stats["bytes"],
            "alpha_regions_by_frame": vp9_regions,
            "gop": vp9_enc["gop"],
            "failures": vp9_fails,
        })

        # ------------------------------------------------------------------
        # 3. ProRes 4444 MOV alpha (yuva444p10le)
        # ------------------------------------------------------------------
        pr_path = os.path.join(work, "prores4444_alpha.mov")
        pr_enc = mb.encode_video_stream(
            frame_stream(N_FRAMES), pr_path,
            width=W, height=H, fps_num=FPS_NUM, fps_den=FPS_DEN,
            codec="prores", pixel_format="yuva444p10le", gop=12, muted=True)
        pr_probe = mb.probe_media(pr_path)
        pr_raw = ffprobe_raw(pr_path)
        pr_stats, pr_frames = decode_and_capture(
            pr_path, {0, N_FRAMES // 2, N_FRAMES - 1})
        pr_regions = {str(i): region_alpha_stats(
            pr_frames[i], i, N_FRAMES) for i in keep if i in pr_frames}
        pr_fails = []
        if pr_enc["frames_written"] != N_FRAMES:
            pr_fails.append("frames_written")
        if pr_stats["frames"] != N_FRAMES:
            pr_fails.append(f"decoded_frames={pr_stats['frames']}")
        if pr_probe["video_codec"] != "prores":
            pr_fails.append(f"codec={pr_probe['video_codec']}")
        if not (pr_probe["pix_fmt"] or "").startswith("yuva444"):
            pr_fails.append(f"pix_fmt={pr_probe['pix_fmt']}")
        for i, stat in pr_regions.items():
            if not (stat["background_outside"]["max"] < 10):
                pr_fails.append(f"bg alpha max {stat['background_outside']}")
            if not (stat["opaque_circle"]["min"] > 240):
                pr_fails.append(f"opaque alpha min {stat['opaque_circle']}")
            semi = stat["semi_disc"]
            if not (semi["min"] >= 125 and semi["max"] <= 131):
                pr_fails.append(f"semi alpha near-lossless {semi}")
        ps = pr_raw.get("streams", [{}])[0]
        record("prores4444_alpha_mov", not pr_fails, {
            "output": pr_path,
            "output_bytes": os.path.getsize(pr_path),
            "ffprobe_codec_name": ps.get("codec_name"),
            "ffprobe_pix_fmt": ps.get("pix_fmt"),
            "ffprobe_profile": ps.get("profile"),
            "probe_pix_fmt": pr_probe["pix_fmt"],
            "probe_has_alpha": pr_probe["has_alpha"],
            "decoded_frames": pr_stats["frames"],
            "decoded_bytes": pr_stats["bytes"],
            "alpha_regions_by_frame": pr_regions,
            "failures": pr_fails,
        })

        # ------------------------------------------------------------------
        # 4. H.264 MP4 (yuv420p, no alpha)
        # ------------------------------------------------------------------
        h264_path = os.path.join(work, "h264.mp4")
        h264_enc = mb.encode_video_stream(
            frame_stream(N_FRAMES), h264_path,
            width=W, height=H, fps_num=FPS_NUM, fps_den=FPS_DEN,
            codec="h264", pixel_format="yuv420p", crf=20, gop=15,
            muted=True)
        h264_probe = mb.probe_media(h264_path)
        h264_stats, _ = decode_and_capture(h264_path, set())
        h264_ok = (
            h264_enc["frames_written"] == N_FRAMES and
            h264_stats["frames"] == N_FRAMES and
            h264_probe["video_codec"] == "h264" and
            h264_probe["pix_fmt"] == "yuv420p" and
            h264_probe["has_alpha"] is False)
        record("h264_mp4", h264_ok, {
            "output": h264_path,
            "output_bytes": os.path.getsize(h264_path),
            "probe_codec": h264_probe["video_codec"],
            "probe_pix_fmt": h264_probe["pix_fmt"],
            "has_alpha": h264_probe["has_alpha"],
            "decoded_frames": h264_stats["frames"],
            "nb_frames": h264_probe["nb_frames"],
            "duration": h264_probe["duration_in_seconds"],
        })

        # ------------------------------------------------------------------
        # 4b. Caller-buffer decode + frame range selection
        # ------------------------------------------------------------------
        sel_frames = 4
        sel_buf = bytearray(sel_frames * W * H * 4)
        sel_stats = mb.decode_video_frames(
            h264_path, sel_buf, start_frame=10, end_frame=14)
        sel_indices = [idx for idx, _pts, _v in mb.iter_video_frames(
            h264_path, start_frame=10, end_frame=14)]
        sel_ok = (
            sel_stats["frames"] == sel_frames and
            sel_stats["bytes"] == sel_frames * W * H * 4 and
            sel_indices == [10, 11, 12, 13] and
            mb.alpha_stats(sel_buf[:W * H * 4])["pixel_count"] == W * H)
        record("decode_range_and_caller_buffer", sel_ok, {
            "stats": sel_stats, "selected_indices": sel_indices,
            "caller_buffer_bytes": len(sel_buf),
        })

        # ------------------------------------------------------------------
        # 5. AV1 WebM (tiny 8 frames)
        # ------------------------------------------------------------------
        av1_frames = 8
        av1_path = os.path.join(work, "av1.webm")
        t0 = time.time()
        av1_enc = mb.encode_video_stream(
            frame_stream(av1_frames), av1_path,
            width=W, height=H, fps_num=FPS_NUM, fps_den=FPS_DEN,
            codec="av1", pixel_format="yuv420p", crf=32, gop=8,
            muted=True)
        av1_encode_s = round(time.time() - t0, 2)
        av1_probe = mb.probe_media(av1_path)
        av1_stats, _ = decode_and_capture(av1_path, set())
        av1_ok = (
            av1_enc["frames_written"] == av1_frames and
            av1_stats["frames"] == av1_frames and
            av1_probe["video_codec"] == "av1")
        record("av1_webm", av1_ok, {
            "output": av1_path,
            "output_bytes": os.path.getsize(av1_path),
            "encode_seconds": av1_encode_s,
            "probe_codec": av1_probe["video_codec"],
            "probe_pix_fmt": av1_probe["pix_fmt"],
            "decoded_frames": av1_stats["frames"],
        })

        # ------------------------------------------------------------------
        # 6. Container parser cross-checks (ISOBMFF + EBML vs ffprobe)
        # ------------------------------------------------------------------
        cross = {}
        cross_ok = True

        def check_iso(name: str, path: str, probe: dict,
                      expect_frames: int | None) -> bool:
            iso = probe.get("isobmff") or {}
            ok = (
                iso.get("width") == probe["width"] and
                iso.get("height") == probe["height"] and
                iso.get("video_codec") == probe["video_codec"] and
                iso.get("fps_num") == probe["fps_num"] and
                iso.get("fps_den") == probe["fps_den"])
            if expect_frames is not None:
                ok = ok and iso.get("nb_frames") == expect_frames
                ok = ok and probe["nb_frames"] == expect_frames
            if iso.get("duration_seconds") is not None:
                ok = ok and abs(iso["duration_seconds"] -
                                probe["duration_in_seconds"]) < 0.05
            cross[name] = {
                "ok": ok,
                "ffprobe": {
                    "width": probe["width"], "height": probe["height"],
                    "video_codec": probe["video_codec"],
                    "fps_num": probe["fps_num"], "fps_den": probe["fps_den"],
                    "nb_frames": probe["nb_frames"],
                    "duration": probe["duration_in_seconds"],
                },
                "isobmff": {
                    "major_brand": iso.get("major_brand"),
                    "width": iso.get("width"), "height": iso.get("height"),
                    "video_codec": iso.get("video_codec"),
                    "fps_num": iso.get("fps_num"), "fps_den": iso.get("fps_den"),
                    "nb_frames": iso.get("nb_frames"),
                    "duration": iso.get("duration_seconds"),
                    "sample_entry": None,
                },
            }
            return ok

        def check_ebml(name: str, path: str, probe: dict,
                       expect_frames: int | None) -> bool:
            eb = probe.get("ebml") or {}
            fps_ok = False
            if eb.get("fps_num") and probe["fps_num"] and probe["fps_den"]:
                fps_eb = eb["fps_num"] / float(eb["fps_den"])
                fps_ff = probe["fps_num"] / float(probe["fps_den"])
                fps_ok = abs(fps_eb - fps_ff) / fps_ff < 0.01
            dur_ok = (eb.get("duration_seconds") is not None and
                      abs(eb["duration_seconds"] -
                          probe["duration_in_seconds"]) < 0.1)
            ok = (
                eb.get("width") == probe["width"] and
                eb.get("height") == probe["height"] and
                eb.get("video_codec") == probe["video_codec"] and
                dur_ok and fps_ok and
                bool(eb.get("doc_type")))
            cross[name] = {
                "ok": ok,
                "ffprobe": {
                    "width": probe["width"], "height": probe["height"],
                    "video_codec": probe["video_codec"],
                    "fps_num": probe["fps_num"], "fps_den": probe["fps_den"],
                    "duration": probe["duration_in_seconds"],
                    "has_alpha": probe["has_alpha"],
                },
                "ebml": {
                    "doc_type": eb.get("doc_type"),
                    "width": eb.get("width"), "height": eb.get("height"),
                    "video_codec": eb.get("video_codec"),
                    "fps_num": eb.get("fps_num"), "fps_den": eb.get("fps_den"),
                    "duration": eb.get("duration_seconds"),
                    "alpha_mode": eb.get("alpha_mode"),
                    "timecode_scale": eb.get("timecode_scale"),
                },
            }
            return ok

        cross_ok &= check_iso("h264.mp4", h264_path, h264_probe, N_FRAMES)
        cross_ok &= check_iso("prores4444.mov", pr_path, pr_probe, None)
        cross_ok &= check_ebml("vp9_alpha.webm", vp9_path, vp9_probe, None)
        cross_ok &= check_ebml("av1.webm", av1_path, av1_probe, av1_frames)
        # VP9 alpha must be visible in EBML AlphaMode=1 or ffprobe alpha hint
        cross["vp9_alpha_ebml_or_ffprobe"] = {
            "ebml_alpha_mode": (vp9_probe.get("ebml") or {}).get("alpha_mode"),
            "ffprobe_has_alpha": vp9_probe["has_alpha"],
            "ffprobe_pix_fmt": vp9_probe["pix_fmt"],
        }
        record("container_cross_check_isobmff_ebml", cross_ok, cross)

        # ------------------------------------------------------------------
        # 7. Streaming audio demux (AAC .m4a -> s16le PCM)
        # ------------------------------------------------------------------
        m4a_path = os.path.join(work, "sine440.m4a")
        subprocess.run(
            [mb.FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
             "-y", "-f", "lavfi",
             "-i", "sine=frequency=440:sample_rate=48000:duration=1.0",
             "-c:a", "aac", "-b:a", "128k", m4a_path],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=True)
        chunks = list(mb.demux_audio_to_pcm(m4a_path, 48000, 2))
        total_bytes = sum(len(c) for c in chunks)
        max_chunk = max((len(c) for c in chunks), default=0)
        align_ok = all(len(c) % 4 == 0 for c in chunks)
        import struct as _struct
        pcm = b"".join(chunks)
        samples = _struct.unpack(f"<{len(pcm)//2}h", pcm)
        n_samples_per_ch = total_bytes // 4
        rms = math.sqrt(
            sum(float(s) * s for s in samples) /
            max(1, len(samples)))
        audio_ok = (
            total_bytes > 0 and max_chunk <= mb.AUDIO_PCM_MAX_CHUNK and
            align_ok and len(chunks) >= 2 and
            abs(n_samples_per_ch - 48000) <= 4096 and rms > 1000)
        record("audio_demux_aac_streaming", audio_ok, {
            "input": m4a_path,
            "chunks": len(chunks),
            "max_chunk_bytes": max_chunk,
            "chunk_limit": mb.AUDIO_PCM_MAX_CHUNK,
            "total_bytes": total_bytes,
            "frames_per_channel_at_48k": n_samples_per_ch,
            "rms": round(rms, 2),
            "aligned_4_bytes": align_ok,
        })

        # ------------------------------------------------------------------
        # 8. Audio mux (non-muted H.264 + WAV -> AAC)
        # ------------------------------------------------------------------
        wav_path = os.path.join(work, "sine440.wav")
        subprocess.run(
            [mb.FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
             "-y", "-f", "lavfi",
             "-i", "sine=frequency=440:sample_rate=48000:duration=2.0",
             "-ac", "2", "-c:a", "pcm_s16le", wav_path],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=True)
        mux_path = os.path.join(work, "h264_audio.mp4")
        mux_enc = mb.encode_video_stream(
            frame_stream(N_FRAMES), mux_path,
            width=W, height=H, fps_num=FPS_NUM, fps_den=FPS_DEN,
            codec="h264", pixel_format="yuv420p", crf=22, gop=15,
            muted=False, audio_wav_path=wav_path)
        mux_probe = mb.probe_media(mux_path)
        record("audio_mux_h264_aac", (
            mux_enc["frames_written"] == N_FRAMES and
            mux_probe["video_codec"] == "h264" and
            mux_probe["audio_codec"] == "aac" and
            mux_probe["sample_rate"] == 48000 and
            mux_probe["channels"] == 2), {
            "output": mux_path,
            "probe_audio_codec": mux_probe["audio_codec"],
            "probe_sample_rate": mux_probe["sample_rate"],
            "probe_channels": mux_probe["channels"],
            "probe_video_codec": mux_probe["video_codec"],
            "duration": mux_probe["duration_in_seconds"],
        })

        # ------------------------------------------------------------------
        # 9. Zero raw RGB dump files on disk
        # ------------------------------------------------------------------
        all_files = []
        for root_dir, _dirs, files in os.walk(work):
            for fn in files:
                all_files.append(os.path.relpath(
                    os.path.join(root_dir, fn), work))
        raw_exts = (".rgb24", ".rgb", ".rgba", ".raw")
        raw_hits = [f for f in all_files if f.lower().endswith(raw_exts)]
        raw_pipe_tmp = [f for f in all_files if "rawvideo" in f.lower()]
        record("zero_raw_dump_files_on_disk",
               len(raw_hits) == 0 and len(raw_pipe_tmp) == 0, {
                   "files_in_output_dir": sorted(all_files),
                   "raw_dump_files": raw_hits,
                   "rawvideo_named_files": raw_pipe_tmp,
                   "raw_files_created_reported_by_encoders": sum(
                       e["raw_dump_files_created"] for e in
                       (vp9_enc, pr_enc, h264_enc, av1_enc, mux_enc)),
               })
    finally:
        shutil.rmtree(work, ignore_errors=True)

    all_ok = all(r["passed"] for r in RESULTS)
    report = {
        "suite": "tools/media_ffi/test_media_p1.py",
        "ffi_mode": "ffmpeg/ffprobe subprocess rawvideo pipe FFI + ctypes "
                    "C-ABI helper (no libavcodec dev headers on devbox)",
        "all_passed": all_ok,
        "results": RESULTS,
    }
    with open(REPORT_PATH, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\n=== media_p1: {'ALL PASS' if all_ok else 'FAILURES'} "
          f"({sum(1 for r in RESULTS if r['passed'])}/{len(RESULTS)}) "
          f"report={REPORT_PATH} ===")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
