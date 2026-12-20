#!/usr/bin/env python3
"""Strike E Verification Suite: Native C/AVX2 Audio-Visual DSP Engine & Tier A TSX Audio Hooks.

Covers:
  1. Native C/AVX2 library build, SIMD backend, and WAV PCM16/PCM32 reader
  2. Synthetic sine-wave FFT bin accuracy & 4-band isolation (80 Hz, 440 Hz, 8000 Hz) + K-weighted LUFS
  3. Synthetic kick-train BPM detection accuracy (120.0 BPM & 128.0 BPM) + beat_impulse / beat_phase
  4. Real ElevenLabs v3 124 BPM soundtrack lock, <25 ms C analysis latency, & MP4/AAC ffmpeg pipe fallback
  5. visualizeAudio() normalization (16..512 power-of-2 bins) & determinism in Python + Node
  6. End-to-end Zero-Chromium Tier A TSX BeatLockedShowcase.tsx still + 90-frame muxed H.264+AAC MP4

Run: python3 /home/antigravity/remotion-rattle/tools/av_sync/test_av_sync.py
"""

from __future__ import annotations

import array
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
TSX_CLI = REPO / "tools" / "tsx_compiler" / "cli.mjs"
NODE = shutil.which("node") or "/opt/nvm/current/bin/node"
DEMO_DIR = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/strike_e_demo")
ELEVEN_MP4 = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/eleven_v3_p13.mp4")
ELEVEN_WAV = DEMO_DIR / "eleven_v3_score.wav"
TELEMETRY_JSON = DEMO_DIR / "audio_telemetry.json"
SHOWCASE_TSX = DEMO_DIR / "BeatLockedShowcase.tsx"
SHOWCASE_PNG = DEMO_DIR / "beat_locked_f45.png"
SHOWCASE_MP4 = DEMO_DIR / "beat_locked_showcase.mp4"
OUT = Path("/tmp/av_sync_test_out")

sys.path.insert(0, str(HERE))
import av_sync  # noqa: E402

RESULTS = []
FAILURES = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    ok = bool(cond)
    RESULTS.append({"name": name, "ok": ok, "detail": str(detail)[:300]})
    print(
        f"  [{'PASS' if ok else 'FAIL'}] {name}"
        + (f" — {detail}" if detail and (not ok or os.environ.get("VERBOSE")) else ""),
        flush=True,
    )
    if not ok:
        FAILURES.append(f"{name}: {detail}")
    return ok


def setup_env():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    decoy = OUT / "decoy_bin"
    decoy.mkdir()
    marker = OUT / "browser_spy.marker"
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        p = decoy / name
        p.write_text(f'#!/bin/sh\necho "{name} $@" >> {marker}\nexit 127\n')
        p.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(decoy) + ":" + env.get("PATH", "")
    return env, marker


ENV, SPY_MARKER = setup_env()


def write_wav_pcm16(path: Path, samples_f32, sr: int = 44100, channels: int = 1):
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        raw = bytearray()
        for s in samples_f32:
            v = max(-1.0, min(1.0, float(s)))
            iv = int(round(v * 32767.0))
            if channels == 1:
                raw += struct.pack("<h", iv)
            else:
                raw += struct.pack("<hh", iv, iv)
        wf.writeframes(bytes(raw))


def write_wav_pcm32(path: Path, samples_f32, sr: int = 44100):
    n = len(samples_f32)
    data_bytes = n * 4
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_bytes,
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        1,  # mono
        sr,
        sr * 4,
        4,
        32,
        b"data",
        data_bytes,
    )
    body = bytearray(data_bytes)
    for i, s in enumerate(samples_f32):
        v = max(-1.0, min(1.0, float(s)))
        struct.pack_into("<i", body, i * 4, int(round(v * 2147483647.0)))
    path.write_bytes(header + bytes(body))


def synth_sine(freq_hz: float, dur_sec: float = 1.5, sr: int = 44100, amp: float = 0.9) -> array.array:
    n = int(round(dur_sec * sr))
    w = 2.0 * math.pi * freq_hz / sr
    return array.array("f", (amp * math.sin(w * i) for i in range(n)))


def synth_kick_train(bpm: float, dur_sec: float = 10.0, sr: int = 44100) -> array.array:
    """Synthesize a punchy pitched kick-drum + hi-hat beat train at exact BPM."""
    n = int(round(dur_sec * sr))
    buf = [0.0] * n
    period = 60.0 / bpm
    kick_len = int(0.18 * sr)
    t_beat = 0.05
    beat_idx = 0
    while t_beat < dur_sec - 0.1:
        start = int(round(t_beat * sr))
        phase = 0.0
        for i in range(min(kick_len, n - start)):
            dt = i / sr
            # Classic 808/909 kick pitch sweep: 165 Hz -> 52 Hz
            freq = 52.0 + 113.0 * math.exp(-dt / 0.022)
            phase += 2.0 * math.pi * freq / sr
            env = math.exp(-dt / 0.065)
            # Crisp transient click for full-band spectral flux
            click = 0.35 * math.exp(-dt / 0.003) * math.sin(2.0 * math.pi * 2400.0 * dt)
            buf[start + i] += 0.85 * env * math.sin(phase) + click
        t_beat += period
        beat_idx += 1
    return array.array("f", (max(-0.99, min(0.99, x)) for x in buf))


def run_cmd(args, timeout=180):
    return subprocess.run(
        args,
        cwd=str(REPO),
        env=ENV,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def main():
    print("== 1. Native C/AVX2 Library & WAV Reader ==")
    check("native: librr_av_sync.so exists", (HERE / "librr_av_sync.so").is_file())
    check("native: rr_av_sync_cli exists", (HERE / "rr_av_sync_cli").is_file())
    simd = av_sync.simd_info()
    check("native: SIMD backend is AVX2+FMA", "AVX2" in simd, f"simd={simd}")

    # Test PCM32 WAV reader in addition to PCM16
    s440 = synth_sine(440.0, dur_sec=1.0, sr=44100, amp=0.8)
    wav32 = OUT / "sine440_pcm32.wav"
    write_wav_pcm32(wav32, s440, sr=44100)
    a32 = av_sync.analyze_audio(wav32, fps=30.0, spectrum_bins=512, use_cache=False)
    mid32 = a32["frames"][15]
    check(
        "native WAV PCM32 reader: 440 Hz dominant frequency accurate",
        abs(mid32["dominant_freq_hz"] - 440.0) <= 1.5,
        f"got={mid32['dominant_freq_hz']}Hz",
    )

    print("\n== 2. Synthetic Sine-Wave FFT Bin Accuracy & 4-Band Isolation ==")
    sr = 44100
    nyq = sr / 2.0
    lufs_by_freq = {}
    for freq, expected_band in [(80.0, "sub_bass"), (440.0, "vocal_mid"), (8000.0, "presence_air")]:
        samples = synth_sine(freq, dur_sec=1.2, sr=sr, amp=0.9)
        wav_p = OUT / f"sine_{int(freq)}.wav"
        write_wav_pcm16(wav_p, samples, sr=sr, channels=2)
        res = av_sync.analyze_audio(wav_p, fps=30.0, fft_size=2048, spectrum_bins=512, use_cache=False)
        fr = res["frames"][18]  # middle frame (0.6s)
        lufs_by_freq[freq] = fr["lufs"]

        # Parabolic dominant frequency check
        check(
            f"sine {int(freq)}Hz: dominant_freq_hz within ±1.5 Hz",
            abs(fr["dominant_freq_hz"] - freq) <= 1.5,
            f"got={fr['dominant_freq_hz']}Hz",
        )

        # Linear FFT bin accuracy via visualize_audio(number_of_samples=512)
        spec512 = av_sync.visualize_audio(res, frame=18, fps=30.0, number_of_samples=512)
        peak_bin = max(range(len(spec512)), key=lambda i: spec512[i])
        expected_bin = int(round(freq / (nyq / 512.0)))
        check(
            f"sine {int(freq)}Hz: visualizeAudio(512) peak bin {peak_bin} matches expected {expected_bin} (±1)",
            abs(peak_bin - expected_bin) <= 1 and spec512[peak_bin] > 0.70,
            f"peak_bin={peak_bin} expected={expected_bin} mag={spec512[peak_bin]:.3f}",
        )

        # 4-band energy isolation check
        other_bands = [b for b in ("sub_bass", "low_mid", "vocal_mid", "presence_air") if b != expected_band]
        max_other = max(fr[b] for b in other_bands)
        check(
            f"sine {int(freq)}Hz: {expected_band} isolated (>0.75, others <0.08)",
            fr[expected_band] > 0.75 and max_other < 0.08,
            f"{expected_band}={fr[expected_band]:.3f}, max_other={max_other:.4f}",
        )

    # K-weighting physical sanity: BS.1770 high-shelf boosts 8000 Hz by ~+4 dB vs 440 Hz
    check(
        "K-weighted LUFS: 8000 Hz high-shelf > 440 Hz by ~3-5 dB",
        2.5 <= (lufs_by_freq[8000.0] - lufs_by_freq[440.0]) <= 5.5,
        f"lufs(440)={lufs_by_freq[440.0]:.2f}, lufs(8000)={lufs_by_freq[8000.0]:.2f}",
    )

    print("\n== 3. Synthetic Kick-Train BPM Detection (120 BPM & 128 BPM) ==")
    for target_bpm in (120.0, 128.0):
        pcm = synth_kick_train(target_bpm, dur_sec=10.0, sr=44100)
        res = av_sync.analyze_pcm(pcm, sample_rate=44100, channels=1, fps=30.0, spectrum_bins=64)
        err = abs(res["bpm"] - target_bpm)
        check(
            f"kick-train {int(target_bpm)} BPM: detected within ±0.8 BPM",
            err <= 0.8 and res["bpmConfidence"] > 0.35,
            f"got={res['bpm']:.3f} BPM (err={err:.3f}), conf={res['bpmConfidence']:.3f}, beats={res['numBeats']}",
        )
        expected_beats = int(round(10.0 * target_bpm / 60.0))
        check(
            f"kick-train {int(target_bpm)} BPM: beat & kick triggers accurate",
            abs(res["numBeats"] - expected_beats) <= 2 and res["numKicks"] >= expected_beats - 3,
            f"beats={res['numBeats']} (exp~{expected_beats}), kicks={res['numKicks']}",
        )
        # Verify beat_impulse snaps to 1.0 on a beat frame and decays smoothly on subsequent frames
        beat_frames = [fr["frame"] for fr in res["frames"] if fr["is_beat"]]
        mid_bf = beat_frames[len(beat_frames) // 2]
        imp0 = res["frames"][mid_bf]["beat_impulse"]
        imp2 = res["frames"][mid_bf + 2]["beat_impulse"]
        imp5 = res["frames"][mid_bf + 5]["beat_impulse"]
        check(
            f"kick-train {int(target_bpm)} BPM: beat_impulse decays smoothly (1.0 -> {imp2:.2f} -> {imp5:.2f})",
            abs(imp0 - 1.0) < 1e-4 and imp0 > imp2 > imp5 > 0.05,
            f"imp0={imp0}, imp2={imp2}, imp5={imp5}",
        )
        phases_ok = all(0.0 <= fr["beat_phase"] < 1.0 for fr in res["frames"])
        check(f"kick-train {int(target_bpm)} BPM: beat_phase strictly in [0, 1)", phases_ok)

    print("\n== 4. Real ElevenLabs v3 124 BPM Soundtrack (<25 ms C Latency & BPM Lock) ==")
    check("eleven_v3_score.wav exists", ELEVEN_WAV.is_file())
    # Run 3 uncached native C WAV analyses and take median latency
    latencies = []
    real_res = None
    for _ in range(3):
        real_res = av_sync.analyze_audio(ELEVEN_WAV, fps=30.0, fft_size=2048, spectrum_bins=64, use_cache=False)
        latencies.append(real_res["analysisMs"])
    med_ms = sorted(latencies)[1]
    check(
        f"eleven_v3_score.wav: C/AVX2 analysis < 25 ms (median {med_ms:.2f} ms)",
        med_ms < 25.0,
        f"runs={latencies}",
    )
    check(
        f"eleven_v3_score.wav: BPM locked onto 124.0 ± 1.0 BPM (got {real_res['bpm']:.3f})",
        abs(real_res["bpm"] - 124.0) <= 1.0,
        f"bpm={real_res['bpm']}, conf={real_res['bpmConfidence']}, beats={real_res['numBeats']}, kicks={real_res['numKicks']}",
    )
    check(
        "eleven_v3_score.wav: realistic LUFS & beat/kick count",
        -40.0 < real_res["integratedLufs"] < -5.0 and 30 <= real_res["numBeats"] <= 44 and real_res["numKicks"] >= 20,
        f"lufs={real_res['integratedLufs']}, beats={real_res['numBeats']}, kicks={real_res['numKicks']}",
    )

    # Test automatic ffmpeg decode pipe fallback directly on MP4/AAC container
    mp4_res = av_sync.analyze_audio(ELEVEN_MP4, fps=30.0, fft_size=2048, spectrum_bins=64, use_cache=False)
    check(
        "ffmpeg pipe fallback on eleven_v3_p13.mp4 (AAC): locks onto 124.0 ± 1.0 BPM",
        abs(mp4_res["bpm"] - 124.0) <= 1.0 and mp4_res["numFrames"] >= 540,
        f"bpm={mp4_res['bpm']}, frames={mp4_res['numFrames']}",
    )

    # Verify saved audio_telemetry.json
    check("audio_telemetry.json exists", TELEMETRY_JSON.is_file())
    tjson = json.loads(TELEMETRY_JSON.read_text(encoding="utf-8"))
    check(
        "audio_telemetry.json valid schema (541 frames, 124±1 BPM)",
        tjson["numFrames"] >= 540 and abs(tjson["bpm"] - 124.0) <= 1.0 and len(tjson["frames"]) == tjson["numFrames"],
        f"frames={tjson['numFrames']}, bpm={tjson['bpm']}",
    )

    print("\n== 5. visualizeAudio() Normalization, Bin Powers-of-2 & Determinism (Python + Node) ==")
    real_512 = av_sync.analyze_audio(ELEVEN_WAV, fps=30.0, fft_size=2048, spectrum_bins=512, use_cache=False)
    for nbins in (16, 32, 64, 128, 256, 512):
        v1 = av_sync.visualize_audio(real_512, frame=159, fps=30.0, number_of_samples=nbins)
        v2 = av_sync.visualize_audio(real_512, frame=159, fps=30.0, number_of_samples=nbins)
        ok_norm = len(v1) == nbins and all(0.0 <= x <= 1.0 for x in v1) and max(v1) > 0.05
        check(
            f"python visualizeAudio({nbins}): normalized [0,1] & deterministic",
            ok_norm and v1 == v2,
            f"len={len(v1)}, max={max(v1):.4f}",
        )

    # Reject non-power-of-2 bin count
    bad_raised = False
    try:
        av_sync.visualize_audio(real_512, frame=159, number_of_samples=48)
    except ValueError:
        bad_raised = True
    check("python visualizeAudio(48): rejects non-power-of-2", bad_raised)

    # Node av_sync.mjs binding test (analyzeAudioSync + visualizeAudio determinism + cache hit)
    node_test = run_cmd(
        [
            NODE,
            "--input-type=module",
            "-e",
            f"""
            import {{ analyzeAudioSync, visualizeAudio }} from '{(HERE / "av_sync.mjs").as_posix()}';
            const a1 = analyzeAudioSync('{ELEVEN_WAV.as_posix()}', {{ fps: 30, spectrumBins: 128 }});
            const a2 = analyzeAudioSync('{ELEVEN_WAV.as_posix()}', {{ fps: 30, spectrumBins: 128 }});
            const s32 = visualizeAudio({{ fps: 30, frame: 159, audioData: a1, numberOfSamples: 32 }});
            const s256 = visualizeAudio({{ fps: 30, frame: 159, audioData: a1, numberOfSamples: 256 }});
            const s32b = visualizeAudio({{ fps: 30, frame: 159, audioData: a2, numberOfSamples: 32 }});
            console.log(JSON.stringify({{
              bpm: a1.bpm,
              ms: a1.analysisMs,
              s32_len: s32.length,
              s256_len: s256.length,
              s32_max: Math.max(...s32),
              s256_max: Math.max(...s256),
              in_range: s32.every(x => x >= 0 && x <= 1) && s256.every(x => x >= 0 && x <= 1),
              deterministic: JSON.stringify(s32) === JSON.stringify(s32b),
            }}));
            """,
        ]
    )
    check("node av_sync.mjs: exits 0", node_test.returncode == 0, node_test.stderr[:200])
    if node_test.returncode == 0:
        nj = json.loads(node_test.stdout.strip())
        check(
            "node av_sync.mjs: BPM=124±1, visualizeAudio(32 & 256) normalized & deterministic",
            abs(nj["bpm"] - 124.0) <= 1.0
            and nj["s32_len"] == 32
            and nj["s256_len"] == 256
            and nj["in_range"]
            and nj["deterministic"]
            and nj["s32_max"] > 0.05,
            str(nj),
        )

    print("\n== 6. End-to-End Zero-Chromium Tier A TSX BeatLockedShowcase.tsx ==")
    check("BeatLockedShowcase.tsx exists", SHOWCASE_TSX.is_file())
    val = run_cmd([NODE, str(TSX_CLI), "validate", str(SHOWCASE_TSX), "--json"])
    check("TSX validate BeatLockedShowcase.tsx exits 0", val.returncode == 0, val.stderr[:200])
    if val.returncode == 0:
        vj = json.loads(val.stdout)
        check("TSX validate: 0 warnings & 0 diagnostics", len(vj["warnings"]) == 0 and len(vj["diagnostics"]) == 0, str(vj))

    # Render frame 45 (exact kick hit) and frame 51 (off-beat decay valley) and verify visual reactivity
    png45 = OUT / "f45.png"
    png45_b = OUT / "f45_b.png"
    png51 = OUT / "f51.png"
    r45a = run_cmd([NODE, str(TSX_CLI), "still", str(SHOWCASE_TSX), "--comp", "BeatLockedShowcase", "--frame", "45", "--out", str(png45)])
    r45b = run_cmd([NODE, str(TSX_CLI), "still", str(SHOWCASE_TSX), "--comp", "BeatLockedShowcase", "--frame", "45", "--out", str(png45_b)])
    r51 = run_cmd([NODE, str(TSX_CLI), "still", str(SHOWCASE_TSX), "--comp", "BeatLockedShowcase", "--frame", "51", "--out", str(png51)])
    check("TSX still f45 & f51 render cleanly", r45a.returncode == 0 and r45b.returncode == 0 and r51.returncode == 0)

    if png45.is_file() and png45_b.is_file() and png51.is_file():
        h1 = hashlib.sha256(png45.read_bytes()).hexdigest()
        h2 = hashlib.sha256(png45_b.read_bytes()).hexdigest()
        check("TSX BeatLockedShowcase: bit-exact deterministic render (SHA-256 match)", h1 == h2, f"{h1[:12]}=={h2[:12]}")

        im45 = Image.open(png45).convert("RGB")
        im51 = Image.open(png51).convert("RGB")
        diff_mean = sum(ImageStat.Stat(ImageChops.difference(im45, im51)).mean) / 3.0
        check(
            f"TSX BeatLockedShowcase: kick hit (f45) vs valley (f51) visibly react (mean diff={diff_mean:.2f})",
            diff_mean > 1.5,
            f"diff_mean={diff_mean:.2f}",
        )

    # Verify flagship deliverables in strike_e_demo/
    check("flagship beat_locked_f45.png exists (1280x720)", SHOWCASE_PNG.is_file() and Image.open(SHOWCASE_PNG).size == (1280, 720))
    check("flagship beat_locked_showcase.mp4 exists", SHOWCASE_MP4.is_file() and SHOWCASE_MP4.stat().st_size > 100_000)

    if SHOWCASE_MP4.is_file():
        pr = run_cmd(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,codec_name,width,height,nb_frames,sample_rate,channels",
                "-show_entries",
                "format=duration,size",
                "-of",
                "json",
                str(SHOWCASE_MP4),
            ]
        )
        pj = json.loads(pr.stdout)
        vstreams = [s for s in pj.get("streams", []) if s.get("codec_type") == "video"]
        astreams = [s for s in pj.get("streams", []) if s.get("codec_type") == "audio"]
        vok = bool(vstreams and vstreams[0].get("codec_name") == "h264" and vstreams[0].get("width") == 1280 and vstreams[0].get("height") == 720 and int(vstreams[0].get("nb_frames", 0)) == 90)
        aok = bool(astreams and astreams[0].get("codec_name") == "aac")
        check("flagship MP4: 1280x720 H.264 90 frames verified via ffprobe", vok, str(vstreams))
        check("flagship MP4: real AAC audio stream muxed via ffprobe", aok, str(astreams))

    check("zero-browser spy: decoy chrome/chromium never invoked", not SPY_MARKER.exists())

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    print(f"\n==== AV-SYNC SUMMARY: {passed}/{total} checks passed, {len(FAILURES)} failed ====")
    if FAILURES:
        for f in FAILURES:
            print(f"  FAILURE: {f}")
        sys.exit(1)


if __name__ == "__main__":
    main()
