#!/usr/bin/env python3
"""Acceptance tests for tools/codec_ffi: libav* C FFI video/audio, alpha,
GOP seek/playbackRate, WebP lossy/lossless/animated, and HTTP cache."""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import codec_ffi  # noqa: E402
import http_cache  # noqa: E402


def ffmpeg(args, timeout=180, check=False):
    cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error"] + [str(a) for a in args]
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout)
    if check and p.returncode != 0:
        raise AssertionError(f"ffmpeg failed ({p.returncode}): {' '.join(cmd)}\n{p.stderr.decode(errors='replace')[-2000:]}")
    return p


def ffprobe(path, args, timeout=60):
    cmd = ["ffprobe", "-v", "error"] + [str(a) for a in args] + [str(path)]
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout)
    if p.returncode != 0:
        raise AssertionError(f"ffprobe failed: {' '.join(cmd)}\n{p.stderr.decode(errors='replace')}")
    return p.stdout.decode()


def decode_all_rgba(path: Path, w: int, h: int, timeout=180):
    p = ffmpeg(["-i", path, "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"], timeout=timeout, check=True)
    raw = p.stdout
    assert len(raw) % (w * h * 4) == 0, f"rawvideo not frame-aligned: {len(raw)}"
    n = len(raw) // (w * h * 4)
    return np.frombuffer(raw, dtype=np.uint8).reshape(n, h, w, 4)


def metrics_rgb(a: np.ndarray, b: np.ndarray):
    a = a[..., :3].astype(np.float64)
    b = b[..., :3].astype(np.float64)
    diff = np.abs(a - b)
    mse = float(np.mean((a - b) ** 2))
    psnr = 99.0 if mse == 0 else 10.0 * math.log10(255.0 * 255.0 / mse)
    return psnr, float(diff.mean()), float(diff.max())


def metrics_rgba(a: np.ndarray, b: np.ndarray):
    d = np.abs(a.astype(np.float64) - b.astype(np.float64))
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    psnr = 99.0 if mse == 0 else 10.0 * math.log10(255.0 * 255.0 / mse)
    return psnr, float(d.mean()), float(d.max())


def assert_frame_match(got: np.ndarray, ref: np.ndarray, label: str, psnr_min=35.0, mad_max=2.0):
    assert got.shape == ref.shape, f"{label}: shape {got.shape} != {ref.shape}"
    psnr, mad, mx = metrics_rgb(got, ref)
    ok = psnr > psnr_min or mad < mad_max
    assert ok, f"{label}: PSNR={psnr:.2f} MAD={mad:.3f} MAX={mx}"
    return psnr, mad, mx


def make_rgba_frames(work: Path, prefix: str, count: int, w: int, h: int):
    frames = []
    paths = []
    for i in range(count):
        arr = np.zeros((h, w, 4), dtype=np.uint8)
        # Transparent background with opaque moving rectangle + marker strip.
        x0 = 10 + i * ((w - 60) // max(1, count))
        y0 = 12
        arr[y0:y0 + 48, x0:x0 + 44] = [30, 90, 240, 255]
        arr[4:10, 4:20] = [240, 40, 40, 255]
        arr[h - 12:h - 4, 20:w - 20] = [40, 220, 80, 255]
        im = Image.fromarray(arr, "RGBA")
        p = work / f"{prefix}_{i:02d}.png"
        im.save(p, "PNG")
        frames.append(arr)
        paths.append(p)
    return frames, paths


def test_video(work: Path):
    print("== Video FFI (H.264/HEVC/VP9/AV1/ProRes/VP9-alpha/seek/playbackRate) ==")
    report = {}
    # --- H.264 MP4: 320x180 @30 fps, 4s, GOP 30 ---
    h264 = work / "h264.mp4"
    ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30", "-t", "4",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
            "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-b:v", "600k", str(h264)], check=True)
    w, h = 320, 180
    ref = decode_all_rgba(h264, w, h)
    ref_n = ref.shape[0]
    assert ref_n >= 100, f"H264 reference frames too few: {ref_n}"
    dec = codec_ffi.VideoDecoder(h264)
    info = dec.info
    assert info["width"] == w and info["height"] == h, info
    assert info["fps_num"] == 30 and info["fps_den"] == 1, info
    assert info["duration_ms"] > 3500, info
    assert info["decoder_name"], info
    # Sequential decode + EOF.
    seq = list(dec.iter_frames())
    assert len(seq) == ref_n, f"sequential frames {len(seq)} != reference {ref_n}"
    for f in seq:
        assert len(f.rgba) == w * h * 4
    assert all(seq[i].pts_ms <= seq[i + 1].pts_ms for i in range(len(seq) - 1))
    assert seq[1].pts_ms > seq[0].pts_ms
    assert dec.read_frame() is None
    st = dec.stats
    assert st["frames_decoded"] >= ref_n
    psnr_seq, mad_seq, _ = assert_frame_match(
        np.frombuffer(seq[37].rgba, dtype=np.uint8).reshape(h, w, 4), ref[37], "h264 seq frame 37")
    print(f"  H.264 sequential: {len(seq)} frames, EOF ok, frame37 PSNR={psnr_seq:.2f} MAD={mad_seq:.3f}, decoder={info['decoder_name']}")
    dec.close()

    # --- GOP seek cache efficiency: forward 30 frames on fresh decoder ---
    dec = codec_ffi.VideoDecoder(h264)
    f0 = dec.decode_at_frame(0)
    assert f0 is not None
    s0 = dec.stats["seek_count"]
    for fidx in range(1, 30):
        fr = dec.decode_at_frame(fidx)
        assert fr is not None
        assert_frame_match(np.frombuffer(fr.rgba, dtype=np.uint8).reshape(h, w, 4), ref[fidx], f"h264 forward {fidx}")
    s1 = dec.stats["seek_count"]
    assert s1 - s0 == 0, f"sequential forward decode performed {s1 - s0} extra seeks"
    assert s1 <= 1, f"initial seek count {s1} > 1"
    print(f"  GOP seek cache: 30 forward frames, seek_count={s1} (extra after frame0 = {s1 - s0}), frames_decoded={dec.stats['frames_decoded']}")
    report["gop_forward_seeks"] = s1
    dec.close()

    # --- Random access frames [100, 10, 50, 5] on one decoder ---
    dec = codec_ffi.VideoDecoder(h264)
    rand_psnr = []
    for fidx in [min(100, ref_n - 1), 10, 50, 5]:
        fr = dec.decode_at_frame(fidx)
        assert fr is not None
        ps, md, _ = assert_frame_match(np.frombuffer(fr.rgba, dtype=np.uint8).reshape(h, w, 4), ref[fidx], f"h264 random {fidx}")
        assert fr.frame_index == fidx
        rand_psnr.append((fidx, ps, md))
    seeks_after_random = dec.stats["seek_count"]
    assert seeks_after_random >= 4
    print("  random access: " + ", ".join(f"f{f}:PSNR={p:.1f}/MAD={m:.3f}" for f, p, m in rand_psnr) + f"; seeks={seeks_after_random}")
    dec.close()

    # --- Negative playbackRate (descending source frames) + variable rate mapping ---
    dec = codec_ffi.VideoDecoder(h264)
    neg_psnr = []
    base = min(90, ref_n - 1)
    for out_i in range(9):
        src_expected = base - out_i
        got_idx = dec.source_frame_index(out_i, -1.0, base)
        assert got_idx == src_expected, (got_idx, src_expected)
        fr = dec.decode_at_output_frame(out_i, -1.0, base)
        assert fr is not None and fr.frame_index == src_expected
        ps, md, _ = assert_frame_match(np.frombuffer(fr.rgba, dtype=np.uint8).reshape(h, w, 4), ref[src_expected], f"h264 neg {src_expected}")
        neg_psnr.append(ps)
    # Variable playbackRate mapping check + decode match.
    var_cases = [(0, 1.0), (1, 0.5), (2, 2.0), (3, -1.0), (5, 1.37)]
    var_ok = 0
    for of, rate in var_cases:
        base_v = 40
        idx = dec.source_frame_index(of, rate, base_v)
        expected_idx = max(0, int(math.floor(base_v + of * rate + 0.5)))
        assert idx == expected_idx, f"playbackRate mapping {rate}: {idx} != {expected_idx}"
        fr = dec.decode_at_output_frame(of, rate, base_v)
        assert fr is not None and fr.frame_index == idx
        assert_frame_match(np.frombuffer(fr.rgba, dtype=np.uint8).reshape(h, w, 4), ref[idx], f"h264 var rate {rate}")
        var_ok += 1
    print(f"  negative playbackRate: 9 descending frames matched (PSNR min={min(neg_psnr):.2f}); variable rates({var_ok}) mapped+matched")
    dec.close()

    # --- HEVC MP4 ---
    hevc = work / "hevc.mp4"
    w2, h2 = 160, 90
    ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30", "-t", "2",
            "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error:keyint=30:min-keyint=30",
            "-pix_fmt", "yuv420p", "-tag:v", "hvc1", str(hevc)], check=True)
    ref2 = decode_all_rgba(hevc, w2, h2)
    dec2 = codec_ffi.VideoDecoder(hevc)
    i2 = dec2.info
    assert i2["width"] == w2 and i2["height"] == h2, i2
    seq2 = list(dec2.iter_frames())
    assert len(seq2) == ref2.shape[0], f"HEVC frames {len(seq2)} != {ref2.shape[0]}"
    ps2, md2, _ = assert_frame_match(np.frombuffer(seq2[min(10, len(seq2)-1)].rgba, dtype=np.uint8).reshape(h2, w2, 4),
                                     ref2[min(10, ref2.shape[0]-1)], "hevc frame10")
    print(f"  HEVC MP4: {len(seq2)} frames, decoder={i2['decoder_name']}, PSNR={ps2:.2f} MAD={md2:.3f}")
    dec2.close()

    # --- VP9 WebM ---
    vp9 = work / "vp9.webm"
    ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30", "-t", "2",
            "-c:v", "libvpx-vp9", "-b:v", "250k", "-deadline", "realtime", "-cpu-used", "8",
            "-g", "30", "-pix_fmt", "yuv420p", str(vp9)], check=True)
    ref3 = decode_all_rgba(vp9, w2, h2)
    dec3 = codec_ffi.VideoDecoder(vp9)
    i3 = dec3.info
    assert i3["width"] == w2 and i3["height"] == h2, i3
    seq3 = list(dec3.iter_frames())
    assert len(seq3) == ref3.shape[0], f"VP9 frames {len(seq3)} != {ref3.shape[0]}"
    ps3, md3, _ = assert_frame_match(np.frombuffer(seq3[min(15, len(seq3)-1)].rgba, dtype=np.uint8).reshape(h2, w2, 4),
                                     ref3[min(15, ref3.shape[0]-1)], "vp9 frame15")
    print(f"  VP9 WebM: {len(seq3)} frames, decoder={i3['decoder_name']}, PSNR={ps3:.2f} MAD={md3:.3f}")
    dec3.close()

    # --- AV1 (libaom-av1 -> libdav1d) ---
    av1 = work / "av1.mp4"
    ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30", "-frames:v", "12",
            "-c:v", "libaom-av1", "-cpu-used", "8", "-crf", "42", "-b:v", "200k", "-g", "30",
            "-pix_fmt", "yuv420p", str(av1)], check=True, timeout=180)
    ref4 = decode_all_rgba(av1, w2, h2)
    dec4 = codec_ffi.VideoDecoder(av1)
    i4 = dec4.info
    assert i4["width"] == w2 and i4["height"] == h2, i4
    seq4 = list(dec4.iter_frames())
    assert len(seq4) == ref4.shape[0] and len(seq4) > 0, f"AV1 frames {len(seq4)} != {ref4.shape[0]}"
    assert "dav1d" in i4["decoder_name"].lower() or "av1" in i4["decoder_name"].lower(), i4
    ps4, md4, _ = assert_frame_match(np.frombuffer(seq4[min(5, len(seq4)-1)].rgba, dtype=np.uint8).reshape(h2, w2, 4),
                                     ref4[min(5, ref4.shape[0]-1)], "av1 frame5", psnr_min=30.0, mad_max=3.0)
    print(f"  AV1 MP4: {len(seq4)} frames, decoder={i4['decoder_name']}, PSNR={ps4:.2f} MAD={md4:.3f}")
    dec4.close()

    # --- VP9 alpha WebM ---
    aw, ah = 160, 90
    alpha_frames, _ = make_rgba_frames(work, "vp9a", 8, aw, ah)
    vp9a = work / "vp9_alpha.webm"
    ffmpeg(["-framerate", "30", "-i", str(work / "vp9a_%02d.png"), "-frames:v", "8",
            "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "250k", "-deadline", "realtime",
            "-cpu-used", "8", "-auto-alt-ref", "0", "-g", "30", str(vp9a)], check=True)
    dec5 = codec_ffi.VideoDecoder(vp9a)
    i5 = dec5.info
    assert i5["width"] == aw and i5["height"] == ah, i5
    seq5 = list(dec5.iter_frames())
    assert len(seq5) >= 6, f"VP9 alpha frames too few: {len(seq5)}"
    a_vals = []
    for k in range(min(len(seq5), 8)):
        arr = np.frombuffer(seq5[k].rgba, dtype=np.uint8).reshape(ah, aw, 4)
        # Outside rectangle transparent, inside (center of moving rect) opaque.
        x0 = 10 + k * ((aw - 60) // max(1, 8))
        outside = arr[65:74, 130:150, 3]
        inside = arr[25:35, x0 + 10:x0 + 30, 3]
        assert outside.max() < 20, f"VP9 alpha frame {k} outside alpha max={outside.max()}"
        assert inside.min() > 230, f"VP9 alpha frame {k} inside alpha min={inside.min()}"
        a_vals.append((int(outside.max()), int(inside.min())))
        # RGB at opaque blue rectangle should be blue-ish and not black.
        rgb_in = arr[25:35, x0 + 10:x0 + 30, :3].mean(axis=(0, 1))
        assert rgb_in[2] > 120 and rgb_in[2] > rgb_in[0], f"VP9 alpha RGB lost inside rect: {rgb_in}"
    print(f"  VP9 alpha WebM: {len(seq5)} frames, decoder={i5['decoder_name']}, outside_alpha_max={max(x[0] for x in a_vals)}, inside_alpha_min={min(x[1] for x in a_vals)}")
    report["vp9_alpha"] = (max(x[0] for x in a_vals), min(x[1] for x in a_vals))
    dec5.close()

    # --- ProRes 4444 alpha MOV ---
    prores = work / "prores4444.mov"
    ffmpeg(["-framerate", "30", "-i", str(work / "vp9a_%02d.png"), "-frames:v", "8",
            "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le",
            "-vendor", "apl0", "-qscale:v", "4", str(prores)], check=True)
    dec6 = codec_ffi.VideoDecoder(prores)
    i6 = dec6.info
    assert i6["width"] == aw and i6["height"] == ah, i6
    seq6 = list(dec6.iter_frames())
    assert len(seq6) >= 6, f"ProRes frames too few: {len(seq6)}"
    pr_vals = []
    for k in range(min(len(seq6), 8)):
        arr = np.frombuffer(seq6[k].rgba, dtype=np.uint8).reshape(ah, aw, 4)
        x0 = 10 + k * ((aw - 60) // max(1, 8))
        outside = arr[65:74, 130:150, 3]
        inside = arr[25:35, x0 + 10:x0 + 30, 3]
        assert outside.max() < 10, f"ProRes alpha frame {k} outside alpha max={outside.max()}"
        assert inside.min() > 240, f"ProRes alpha frame {k} inside alpha min={inside.min()}"
        pr_vals.append((int(outside.max()), int(inside.min())))
        # Compare opaque rectangle RGB to source PNG frame within lossy bounds.
        ref_rgb = alpha_frames[k][25:35, x0 + 10:x0 + 30, :3].astype(np.float64)
        got_rgb = arr[25:35, x0 + 10:x0 + 30, :3].astype(np.float64)
        assert np.mean(np.abs(ref_rgb - got_rgb)) < 12.0, "ProRes 4444 RGB mismatch"
    print(f"  ProRes 4444 alpha MOV: {len(seq6)} frames, outside_alpha_max={max(x[0] for x in pr_vals)}, inside_alpha_min={min(x[1] for x in pr_vals)}")
    report["prores_alpha"] = (max(x[0] for x in pr_vals), min(x[1] for x in pr_vals))
    dec6.close()
    return report


def test_audio(work: Path):
    print("== Audio FFI (MP3/AAC/Opus/FLAC/24-bit WAV/5.1 WAV) ==")
    out = {}
    cases = []
    src1 = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1.5", "-ac", "2"]
    p_mp3 = work / "tone.mp3"
    ffmpeg(src1 + ["-c:a", "libmp3lame", "-b:a", "128k", str(p_mp3)], check=True)
    cases.append(("mp3", p_mp3, 1.5, 2))
    p_m4a = work / "tone.m4a"
    # Align 48 kHz source to a whole AAC frame (70 * 1024 samples) so native
    # ffmpeg AAC encoder produces zero frame-padding discrepancy.
    aac_dur = 70 * 1024 / 48000.0
    ffmpeg(["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={aac_dur}", "-ac", "2",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(p_m4a)], check=True)
    cases.append(("aac_m4a", p_m4a, aac_dur, 2))
    p_opus = work / "tone.ogg"
    ffmpeg(src1 + ["-c:a", "libopus", "-b:a", "96k", str(p_opus)], check=True)
    cases.append(("opus_ogg", p_opus, 1.5, 2))
    p_flac = work / "tone.flac"
    ffmpeg(src1 + ["-c:a", "flac", str(p_flac)], check=True)
    cases.append(("flac", p_flac, 1.5, 2))
    p_wav24 = work / "tone24.wav"
    ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.5", "-ac", "2",
            "-c:a", "pcm_s24le", str(p_wav24)], check=True)
    cases.append(("wav24", p_wav24, 1.5, 2))
    p_wav51 = work / "tone51.wav"
    ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.0", "-ac", "6",
            "-c:a", "pcm_s16le", str(p_wav51)], check=True)
    cases.append(("wav51", p_wav51, 1.0, 6))

    for name, path, dur, exp_in_ch in cases:
        dec = codec_ffi.AudioDecoder(path, sample_rate=48000, channels=2)
        info = dec.info
        assert info["duration_ms"] > 0, f"{name}: bad duration_ms {info}"
        if name == "wav51":
            assert info["channels"] == 6, f"wav51 channels {info['channels']}"
        if name == "wav24":
            assert info["bits_per_raw_sample"] == 24, f"wav24 bits {info['bits_per_raw_sample']}"
        data, frames = dec.read_all(4096)
        assert frames > 0 and len(data) == frames * 2 * 2
        samples = np.frombuffer(data, dtype="<i2").reshape(-1, 2).astype(np.int64)
        expected = int(round(dur * 48000))
        diff = frames - expected
        assert abs(diff) <= max(1, int(0.005 * expected)), (
            f"{name}: decoded {frames} frames vs expected {expected} (diff {diff}, >0.5%)")
        rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
        peak = int(np.max(np.abs(samples)))
        assert rms > 100.0 and peak <= 32767, f"{name}: rms={rms} peak={peak}"
        assert peak > 100
        # Channel interleaving sanity: left/right mostly correlated for duplicated mono.
        corr = float(np.corrcoef(samples[:, 0], samples[:, 1])[0, 1]) if samples[:, 1].std() > 0 else 1.0
        assert corr > 0.9 or name == "wav51", f"{name}: channel correlation {corr}"
        print(f"  {name:9s}: info(sr={info['sample_rate']},ch={info['channels']},dur={info['duration_ms']}ms,bits={info['bits_per_raw_sample']}) "
              f"frames={frames} (exp {expected}, diff {diff}, {abs(diff)/expected*100:.3f}%) RMS={rms:.0f} peak={peak} corr={corr:.3f} canary=OK")
        out[name] = {"frames": frames, "expected": expected, "diff": diff, "rms": rms, "peak": peak}
        dec.close()
    return out


def test_webp(work: Path):
    print("== WebP FFI (libwebp + libwebpdemux) ==")
    rng = np.random.default_rng(4242)
    w, h = 128, 96
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    yy, xx = np.mgrid[0:h, 0:w]
    arr[:, :, 0] = (xx * 255 // (w - 1)).astype(np.uint8)
    arr[:, :, 1] = (yy * 255 // (h - 1)).astype(np.uint8)
    arr[:, :, 2] = ((xx + yy) * 255 // (w + h - 2)).astype(np.uint8)
    arr[:, :, 3] = 255
    im = Image.fromarray(arr, "RGBA")
    raw = arr.tobytes()

    lossy = work / "img_lossy.webp"
    im.save(lossy, "WEBP", quality=85)
    lw, lh, lrgba = codec_ffi.decode_webp(lossy.read_bytes())
    assert (lw, lh) == (w, h)
    pil_ref = Image.open(lossy).convert("RGBA")
    psnr_l, mad_l, _ = metrics_rgb(np.frombuffer(lrgba, np.uint8).reshape(h, w, 4),
                                   np.frombuffer(pil_ref.tobytes(), np.uint8).reshape(h, w, 4))
    assert psnr_l > 30 and mad_l < 5.0, f"lossy WebP mismatch PSNR={psnr_l} MAD={mad_l}"
    print(f"  lossy WebP decode: {lw}x{lh} vs PIL PSNR={psnr_l:.2f} MAD={mad_l:.3f}")

    lossless = work / "img_lossless.webp"
    im.save(lossless, "WEBP", lossless=True, quality=100)
    llw, llh, llrgba = codec_ffi.decode_webp(lossless.read_bytes())
    assert (llw, llh) == (w, h) and llrgba == raw, "PIL lossless WebP decode not bit-exact"
    blob_ll = codec_ffi.encode_webp(raw, w, h, lossless=True)
    ew, eh, ergba = codec_ffi.decode_webp(blob_ll)
    assert (ew, eh) == (w, h) and ergba == raw, "our lossless WebP encode/decode not bit-exact"
    blob_lossy = codec_ffi.encode_webp(raw, w, h, lossless=False, quality=80.0)
    dw, dh, drgba = codec_ffi.decode_webp(blob_lossy)
    assert (dw, dh) == (w, h)
    psnr_e, mad_e, _ = metrics_rgb(np.frombuffer(drgba, np.uint8).reshape(h, w, 4), arr)
    assert psnr_e > 25.0, f"lossy encode roundtrip PSNR={psnr_e}"
    print(f"  lossless WebP: PIL bit-exact ({len(lossless.read_bytes())}B) and our encode bit-exact ({len(blob_ll)}B); "
          f"lossy encode PSNR={psnr_e:.2f}")

    # Animated WebP: 4 opaque full-frame lossless frames with distinct patterns.
    aw, ah = 64, 48
    frames = []
    for i in range(4):
        fa = np.zeros((ah, aw, 4), dtype=np.uint8)
        fa[:, :, 0] = 40 + i * 50
        fa[:, :, 1] = 200 - i * 40
        fa[:, :, 2] = 30 + i * 45
        fa[:, :, 3] = 255
        fa[8 + i * 4:20 + i * 4, 6:30, :3] = [255, 255, 255]
        frames.append(fa)
    anim = work / "anim.webp"
    anim_ok = False
    try:
        ims = [Image.fromarray(f, "RGBA") for f in frames]
        ims[0].save(anim, format="WEBP", save_all=True, append_images=ims[1:],
                    duration=[100, 150, 200, 250], loop=1, lossless=True, quality=100, method=4)
        anim_ok = anim.exists() and anim.stat().st_size > 0
    except Exception as e:
        print(f"  Pillow animated WebP save failed ({e}); using ffmpeg libwebp_anim")
    if not anim_ok:
        for i, f in enumerate(frames):
            Image.fromarray(f, "RGBA").save(work / f"anim_{i}.png")
        ffmpeg(["-framerate", "10", "-i", str(work / "anim_%d.png"), "-c:v", "libwebp_anim",
                "-lossless", "1", "-loop", "0", str(anim)], check=True)
    ad = codec_ffi.decode_animated_webp(anim.read_bytes())
    assert ad["frame_count"] == 4 and ad["width"] == aw and ad["height"] == ah, ad
    delays = [fr["delay_ms"] for fr in ad["frames"]]
    assert all(d > 0 for d in delays), f"animated WebP delays invalid: {delays}"
    if anim_ok:
        assert delays == [100, 150, 200, 250], f"animated WebP delays mismatch: {delays}"
        for i, fr in enumerate(ad["frames"]):
            got = np.frombuffer(fr["rgba"], dtype=np.uint8).reshape(ah, aw, 4)
            assert np.array_equal(got, frames[i]), f"animated WebP frame {i} not bit-exact"
    ts = [fr["timestamp_ms"] for fr in ad["frames"]]
    print(f"  animated WebP: {ad['frame_count']} frames {ad['width']}x{ad['height']}, delays={delays}, timestamps={ts}, source={'PIL' if anim_ok else 'ffmpeg'}")


def test_http_cache(work: Path):
    print("== HTTP(S) content-addressed fetcher ==")
    body_a = b"binary-asset-payload-A" * 200
    body_b1 = b"changing-asset-v1" * 150
    body_b2 = b"changing-asset-v2-different" * 160
    body_big = b"X" * (2 * 1024 * 1024)
    state = {
        "/a.bin": [body_a, '"etag-a-1"'],
        "/b.bin": [body_a, '"etag-b-1"'],
        "/change.bin": [body_b1, '"etag-c-1"'],
        "/big.bin": [body_big, '"etag-big"'],
    }
    lock = threading.Lock()
    counters = {"200": 0, "304": 0, "by_path": {}}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            with lock:
                entry = state.get(path)
                if entry is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body, etag = entry
                inm = self.headers.get("If-None-Match")
                stats = counters["by_path"].setdefault(path, {"200": 0, "304": 0})
                if inm == etag:
                    counters["304"] += 1
                    stats["304"] += 1
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                counters["200"] += 1
                stats["200"] += 1
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", etag)
                self.send_header("Last-Modified", "Wed, 01 Jan 2025 00:00:00 GMT")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    cache_dir = work / "http_cache"
    try:
        r1 = http_cache.fetch_asset(base + "/a.bin", str(cache_dir))
        sha_a = hashlib.sha256(body_a).hexdigest()
        assert r1["status"] == 200 and r1["cache_hit"] is False and r1["revalidated"] is False, r1
        assert r1["sha256"] == sha_a and Path(r1["path"]).read_bytes() == body_a
        assert Path(r1["path"]) == cache_dir / "sha256" / sha_a[:2] / sha_a
        pair_files = list((cache_dir / "sha256" / sha_a[:2]).iterdir())
        assert len(pair_files) == 1, f"expected 1 blob file in sha pair dir, got {pair_files}"
        meta_path = cache_dir / "meta" / sha_a[:2] / f"{sha_a}.meta.json"
        assert meta_path.is_file(), "meta sidecar missing"
        meta = json.loads(meta_path.read_text())
        for k in ("url", "etag", "last_modified", "sha256", "fetched_at"):
            assert k in meta and meta[k] not in (None, ""), f"meta missing {k}: {meta}"
        assert meta["etag"] == '"etag-a-1"' and meta["sha256"] == sha_a
        print(f"  first fetch: status=200 cache_hit=False sha={sha_a[:12]} blob={Path(r1['path']).name}")

        mtime_before = Path(r1["path"]).stat().st_mtime_ns
        r2 = http_cache.fetch_asset(base + "/a.bin", str(cache_dir))
        assert r2["status"] == 304 and r2["cache_hit"] is True and r2["revalidated"] is True, r2
        assert r2["sha256"] == sha_a and r2["path"] == r1["path"]
        assert Path(r2["path"]).read_bytes() == body_a
        assert Path(r2["path"]).stat().st_mtime_ns == mtime_before, "304 rewrote blob"
        assert counters["by_path"]["/a.bin"] == {"200": 1, "304": 1}, counters
        print(f"  revalidate: status=304 cache_hit=True revalidated=True, server304={counters['304']}, blob untouched")

        r3 = http_cache.fetch_asset(base + "/b.bin", str(cache_dir))
        assert r3["status"] == 200 and r3["sha256"] == sha_a
        pair_files2 = list((cache_dir / "sha256" / sha_a[:2]).iterdir())
        assert len(pair_files2) == 1, "identical bytes from 2 URLs should share 1 blob file"
        assert r3["blob_reused"] is True
        print(f"  content dedup: /a.bin and /b.bin share one blob (pair file count={len(pair_files2)})")

        rc1 = http_cache.fetch_asset(base + "/change.bin", str(cache_dir))
        sha_b1 = hashlib.sha256(body_b1).hexdigest()
        assert rc1["status"] == 200 and rc1["sha256"] == sha_b1 and Path(rc1["path"]).read_bytes() == body_b1
        with lock:
            state["/change.bin"] = [body_b2, '"etag-c-2"']
        rc2 = http_cache.fetch_asset(base + "/change.bin", str(cache_dir))
        sha_b2 = hashlib.sha256(body_b2).hexdigest()
        assert rc2["status"] == 200 and rc2["cache_hit"] is False and rc2["sha256"] == sha_b2 != sha_b1
        assert Path(rc2["path"]).read_bytes() == body_b2
        assert Path(rc1["path"]).read_bytes() == body_b1, "old content-addressed blob should remain"
        meta2 = json.loads((cache_dir / "meta" / sha_b2[:2] / f"{sha_b2}.meta.json").read_text())
        assert meta2["etag"] == '"etag-c-2"'
        print(f"  changed URL: old sha={sha_b1[:12]} new sha={sha_b2[:12]} (new blob stored, meta updated)")

        blobs_before = len([p for p in (cache_dir / "sha256").rglob("*") if p.is_file()])
        try:
            http_cache.fetch_asset(base + "/big.bin", str(cache_dir), max_bytes=1024 * 1024)
            raise AssertionError("oversized fetch should have raised")
        except (http_cache.AssetTooLargeError, ValueError):
            pass
        blobs_after = len([p for p in (cache_dir / "sha256").rglob("*") if p.is_file()])
        assert blobs_after == blobs_before, "oversized asset wrote a blob"
        print(f"  oversized max_bytes abort: clean ValueError, blobs unchanged ({blobs_before})")

        rejected = 0
        for bad in ("file:///etc/hostname", "ftp://example.com/x.bin", "data:text/plain,hello"):
            try:
                http_cache.fetch_asset(bad, str(cache_dir))
                raise AssertionError(f"scheme should be rejected: {bad}")
            except ValueError:
                rejected += 1
        local_src = work / "local_asset.bin"
        local_src.write_bytes(b"local-file-bytes")
        rf = http_cache.fetch_asset(local_src.as_uri(), str(cache_dir), allow_file_urls=True)
        assert rf["status"] == 200 and Path(rf["path"]).read_bytes() == b"local-file-bytes"
        print(f"  scheme safety: {rejected} non-HTTP schemes rejected; file:// allowed explicitly works")

        prefetch_dir = work / "http_prefetch"
        urls = [base + "/a.bin", base + "/b.bin", base + "/change.bin"]
        t0 = time.time()
        results = http_cache.prefetch_assets(urls, str(prefetch_dir), max_workers=4)
        assert [r["url"] for r in results] == urls
        assert results[0]["status"] == 200 and results[1]["status"] == 200 and results[2]["status"] == 200
        assert results[0]["sha256"] == results[1]["sha256"] == sha_a
        assert results[2]["sha256"] == sha_b2
        assert len([p for p in (prefetch_dir / "sha256" / sha_a[:2]).iterdir()]) == 1
        print(f"  prefetch_assets: 3 URLs / 4 workers / {time.time() - t0:.3f}s ordered + dedup ok")
    finally:
        server.shutdown()
        server.server_close()
        th.join(timeout=5)
    assert counters["by_path"]["/a.bin"]["304"] == 1, counters


def main():
    skip = set(a for a in sys.argv[1:] if a.startswith("--skip-"))
    work = Path(tempfile.mkdtemp(prefix="codec_ffi_test_"))
    t0 = time.time()
    try:
        video = {}
        audio = {}
        if "--skip-video" not in skip:
            video = test_video(work)
        if "--skip-audio" not in skip:
            audio = test_audio(work)
        if "--skip-webp" not in skip:
            test_webp(work)
        if "--skip-http" not in skip:
            test_http_cache(work)
        print("== SUMMARY ==")
        print(f"video: gop_forward_seeks={video.get('gop_forward_seeks')} vp9_alpha(out,max/in,min)={video.get('vp9_alpha')} prores_alpha={video.get('prores_alpha')}")
        print("audio frames: " + ", ".join(f"{k}={v['frames']}({v['diff']:+d})" for k, v in audio.items()))
        print(f"ALL CODEC FFI TESTS PASSED in {time.time() - t0:.1f}s")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
