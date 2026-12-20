#!/usr/bin/env python3
"""P1 DSP4 test suite: drift-free rates, Q16.16 FFT + visualizeAudio, mixer/limiter/
resamplers/WSOLA, and word-timed captions (SRT/VTT/TikTok pages).

Runs build/p1/dsp4_harness twice (ulimit -s 8192), checks deterministic SHA-256,
and parses the fixed binary stdout stream described in p1_harness/dsp4/main.rt.
"""
import hashlib
import math
import struct
import subprocess
import sys

BIN = "/home/antigravity/remotion-rattle/build/p1/dsp4_harness"
MAGIC = 0x44535034
TURN = 65536
Q16 = 65536


class Fail(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Fail(msg)


class Reader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, n):
        if self.pos + n > len(self.data):
            raise Fail("short output at %d needing %d (len %d)" % (self.pos, n, len(self.data)))
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def u32(self):
        return struct.unpack("<I", self.take(4))[0]

    def i64(self):
        return struct.unpack("<q", self.take(8))[0]

    def u64(self):
        return struct.unpack("<Q", self.take(8))[0]

    def i16s(self, n):
        return list(struct.unpack("<%dh" % n, self.take(2 * n)))

    def bytes(self, n):
        return self.take(n)


# ---- pure-Python exact Bhaskara sin/cos (mirrors remotion_animate::trig) ----
def _sin_q16(angle):
    rem = angle % TURN
    a = (rem + TURN) % TURN
    neg = a >= 32768
    u = a - 32768 if neg else a
    p = u * (32768 - u)
    num = 16 * p * Q16
    den = 5 * 32768 * 32768 - 4 * p
    mag = 0 if den == 0 else int(num / den)
    if mag < 0:
        mag = 0
    if mag > Q16:
        mag = Q16
    return -mag if neg else mag


def cos_q16(angle):
    a = angle % TURN
    return _sin_q16((a + 16384) % TURN)


def rattle_div(a, b):
    """Integer division truncating toward zero like Rust/Rattle."""
    q = abs(a) // abs(b)
    return -q if (a < 0) != (b < 0) else q


def hann_q16(n, i):
    angle = rattle_div(i * TURN, n - 1)
    c = cos_q16(angle)
    v = rattle_div(Q16 - c, 2)
    return max(0, min(Q16, v))


def fft_complex(xs):
    n = len(xs)
    a = [complex(v) for v in xs]
    j = 0
    i = 1
    while i < n:
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            a[i], a[j] = a[j], a[i]
        i += 1
    length = 2
    while length <= n:
        ang = -2.0 * math.pi / length
        wlen = complex(math.cos(ang), math.sin(ang))
        half = length >> 1
        start = 0
        while start < n:
            w = 1.0 + 0j
            k = 0
            while k < half:
                u = a[start + k]
                v = a[start + k + half] * w
                a[start + k] = u + v
                a[start + k + half] = u - v
                w *= wlen
                k += 1
            start += length
        length <<= 1
    return a


def ref_fft_mags(pcm, hann):
    n = len(pcm)
    xs = []
    for i, s in enumerate(pcm):
        w = hann_q16(n, i) if hann else Q16
        xs.append(float(rattle_div(s * w, n)))
    X = fft_complex(xs)
    return [abs(X[k]) for k in range(n // 2)]


def dominant_freq(samples, sr, start=0, count=None):
    """Dominant frequency via windowed FFT peak interpolation (quadratic)."""
    if count is None:
        count = len(samples) - start
    n = count
    # power-of-two length for speed; pad/trim
    while n & (n - 1):
        n -= 1
    xs = []
    for i in range(n):
        s = samples[start + i]
        w = 0.5 - 0.5 * math.cos(2.0 * math.pi * i / (n - 1))
        xs.append(s * w)
    X = fft_complex(xs)
    half = n // 2
    best_k = 1
    best = abs(X[1])
    for k in range(2, half):
        m = abs(X[k])
        if m > best:
            best = m
            best_k = k
    # quadratic interpolation on log magnitudes for sub-bin accuracy
    k0 = best_k
    if 1 <= k0 < half - 1:
        a = math.log(abs(X[k0 - 1]) + 1e-12)
        b = math.log(abs(X[k0]) + 1e-12)
        c = math.log(abs(X[k0 + 1]) + 1e-12)
        denom = a - 2 * b + c
        delta = 0.5 * (a - c) / denom if abs(denom) > 1e-12 else 0.0
        if abs(delta) > 1.0:
            delta = 0.0
        fk = k0 + delta
    else:
        fk = float(k0)
    return fk * sr / n


# ---- blocks ----
def assert_rates(r, report):
    nums = [24000, 24, 30000, 25, 30]
    dens = [1001, 1, 1001, 1, 1]
    srs = [48000, 44100]
    for idx in range(10):
        num = nums[idx // 2]
        den = dens[idx // 2]
        sr = srs[idx % 2]
        f = [r.i64() for _ in range(12)]
        check(f[0] == num and f[1] == den and f[2] == sr,
              "rates config header mismatch %r" % (f[:3],))
        frames = f[3]
        expect_frames = (600 * num + den - 1) // den
        check(frames == expect_frames, "frames %d != %d" % (frames, expect_frames))
        exact = (frames * sr * den) // num
        # rational cumulative boundary must match floor exactly (zero drift)
        check(f[4] == exact, "boundary %d != exact %d for %d/%d@%d" % (f[4], exact, num, den, sr))
        check(abs(f[4] - exact) == 0, "drift nonzero")
        check(f[5] == f[4], "sum_counts %d != boundary %d" % (f[5], f[4]))
        # per-frame counts: floor(step) or ceil(step), differ by <= 1
        step_floor = (sr * den) // num
        step_ceil = (sr * den + num - 1) // num
        check(step_floor <= f[6] and f[7] <= step_ceil,
              "min/max %d..%d outside %d..%d" % (f[6], f[7], step_floor, step_ceil))
        check(f[7] - f[6] <= 1, "per-frame spread > 1: %d..%d" % (f[6], f[7]))
        # signed boundary at -1 is floor(-sr*den/num) = -ceil(sr*den/num)
        exp_neg1 = -((sr * den + num - 1) // num)
        check(f[8] == exp_neg1, "signed(-1) %d != %d" % (f[8], exp_neg1))
        check(f[9] == sr, "ms_to_sample(1000) %d != %d" % (f[9], sr))
        exp_toms = (48000 * 1000) // sr
        check(f[10] == exp_toms, "sample_to_ms %d != %d" % (f[10], exp_toms))
        exp_fq = (48000 * num * Q16) // (sr * den)
        check(f[11] == exp_fq, "sample_to_frame_q16 %d != %d" % (f[11], exp_fq))
        # naive drift comparison (sum floor(sr/fps) * frames)
        fps_float = num / den
        naive = int(sr // fps_float) * frames
        if idx in (0, 2, 4, 6):
            report.append("rates %d/%d @%d: frames=%d total=%d min=%d max=%d exact=%d naive=%d drift=%d"
                          % (num, den, sr, frames, f[4], f[6], f[7], exact, naive, naive - exact))


def assert_fft(r, report):
    cases = [(256, 16, 1, 0), (256, 16, 1, 1), (1024, 373, 10, 1), (4096, 256, 1, 1)]
    max_err = 0.0
    pcm0 = None
    for ci, (n, k0n, k0d, hann) in enumerate(cases):
        meta = [r.i64() for _ in range(4)]
        check(meta == [n, k0n, k0d, hann], "fft meta mismatch %r" % (meta,))
        pcm = r.i16s(n)
        if ci == 0:
            pcm0 = pcm
        mags = [r.i64() for _ in range(n // 2)]
        check(all(m >= 0 for m in mags), "negative magnitude")
        ref = ref_fft_mags(pcm, hann == 1)
        peak_our = max(range(len(mags)), key=lambda k: mags[k])
        peak_ref = max(range(len(ref)), key=lambda k: ref[k])
        k0f = k0n / float(k0d)
        if k0d == 1:
            check(peak_our == k0n, "N=%d peak bin %d != %d" % (n, peak_our, k0n))
            check(peak_ref == k0n, "N=%d ref peak %d != %d" % (n, peak_ref, k0n))
        else:
            check(abs(peak_our - k0f) <= 1.0, "N=%d off-bin peak bin %d far from %.1f" % (n, peak_our, k0f))
        # compare normalized spectra (normalize by our/ref peak -> shape error)
        po = float(mags[peak_our])
        pr = float(ref[peak_ref])
        check(po > 0 and pr > 0, "zero peak magnitude")
        rel_peak = abs(po - pr) / pr
        # normalized absolute shape error (peak-normalized)
        shape = 0.0
        for k in range(len(mags)):
            d = abs(mags[k] / po - ref[k] / pr)
            if d > shape:
                shape = d
        max_err = max(max_err, rel_peak, shape)
        check(shape <= 0.04, "N=%d normalized shape error %.4f > 0.04" % (n, shape))
        check(rel_peak <= 0.03, "N=%d peak magnitude error %.4f > 0.03" % (n, rel_peak))
        report.append("fft N=%d k0=%.4g hann=%d peak_bin=%d peak=%d ref_peak=%.1f rel_err=%.5f shape_err=%.5f"
                      % (n, k0f, hann, peak_our, mags[peak_our], pr, rel_peak, shape))
    # unit Q16.16 cosine test: one full cycle -> bin 1, magnitude 0.5 (32768)
    ub = r.i64()
    uv = r.i64()
    u16 = r.i64()
    check(ub == 1, "unit cos best bin %d != 1" % ub)
    check(abs(uv - 32768) <= 512, "unit cos peak %d not ~32768 (0.5 Q16.16)" % uv)
    check(abs(u16) <= 128, "unit cos mags[16] %d not ~0" % u16)
    report.append("fft unit_cos bin=%d mag=%d (expect ~32768, 0.5 Q16.16)" % (ub, uv))
    report.append("fft max normalized error = %.5f" % max_err)
    # visualize block
    bins = r.i64()
    check(bins == 64, "visualize bins %d" % bins)
    o1 = [r.i64() for _ in range(64)]
    o2 = [r.i64() for _ in range(64)]
    peaks = [r.i64() for _ in range(16)]
    avg = [r.i64() for _ in range(16)]
    check(all(0 <= v <= Q16 for v in o1 + o2), "visualize out of 0..65536")
    check(max(o1) > 1000, "visualize all zero")
    # smoothing: second call with same input and s=0.5 -> out2 = (out1*0.5 + cur*0.5), cur = 2*out1
    for i in range(64):
        expect2 = (o1[i] * 32768 + min(Q16, o1[i] * 2) * 32768) // Q16
        check(abs(o2[i] - expect2) <= 2, "visualize smoothing mismatch at %d: %d vs %d" % (i, o2[i], expect2))
        check(abs(o2[i] - o1[i]) <= 33000, "visualize jump too large")
    # waveform peaks / avg-abs from 256-sample FFT case 0 PCM
    exp_peaks = []
    exp_avg = []
    block = 256 // 16
    for b in range(16):
        seg = pcm0[b * block:(b + 1) * block]
        mx = max(abs(x) for x in seg)
        exp_peaks.append(min(mx, 32767))
        sm = sum(abs(x) for x in seg)
        exp_avg.append(min((sm // block) * 2, Q16))
    check(peaks == exp_peaks, "waveform_peaks %r != %r" % (peaks[:4], exp_peaks[:4]))
    check(avg == exp_avg, "waveform_avg_abs_q16 %r != %r" % (avg[:4], exp_avg[:4]))
    report.append("visualize bins=%d max_o1=%d max_o2=%d waveform_peaks/avg OK"
                  % (bins, max(o1), max(o2)))
    return peaks, avg


def assert_mixer(r, report):
    pans = [(-65536, 1), (-32768, None), (0, None), (32768, None), (65536, 1)]
    prev = {}
    for pan, _ in pans:
        l = r.i64()
        rgt = r.i64()
        exp_l = math.sqrt((1.0 - pan / 65536.0) / 2.0) * 65536.0
        exp_r = math.sqrt((1.0 + pan / 65536.0) / 2.0) * 65536.0
        check(abs(l - exp_l) <= 2 and abs(rgt - exp_r) <= 2,
              "pan %d gains (%d,%d) expected ~(%f,%f)" % (pan, l, rgt, exp_l, exp_r))
        energy = l * l + rgt * rgt
        check(abs(energy - Q16 * Q16) <= 300000, "pan energy %d != 2^32" % energy)
        prev[pan] = (l, rgt)
    check(prev[-65536][0] == 65536 and prev[-65536][1] == 0, "hard left pan wrong")
    check(prev[65536][0] == 0 and prev[65536][1] == 65536, "hard right pan wrong")
    curve = [0, 65536, 131072]
    exp_vol = [0, 32768, 65536, 98304, 131072]
    for e in exp_vol:
        v = r.i64()
        check(abs(v - e) <= 1, "volume interp %d != %d" % (v, e))
    # mix exact two tracks
    bus = [r.i64() for _ in range(256)]
    for i in range(128):
        l = bus[2 * i]
        rr = bus[2 * i + 1]
        if i < 64:
            check(l == 1000 * 256, "mix L[%d]=%d" % (i, l))
            check(rr == 2000 * 256, "mix R[%d]=%d" % (i, rr))
        else:
            check(l == 0, "mix L tail[%d]=%d" % (i, l))
            check(rr == 2000 * 256, "mix R tail[%d]=%d" % (i, rr))
    # playback rate 2x
    b2 = [r.i64() for _ in range(64)]
    for i in range(32):
        check(b2[2 * i] == i * 200 * 256, "rate2 L[%d]=%d" % (i, b2[2 * i]))
        check(b2[2 * i + 1] == 0, "rate2 R[%d]=%d" % (i, b2[2 * i + 1]))
    # fractional 1.5x
    b3 = [r.i64() for _ in range(16)]
    for i in range(8):
        check(b3[2 * i] == i * 150 * 256, "rate1.5 L[%d]=%d" % (i, b3[2 * i]))
        check(b3[2 * i + 1] == 0, "rate1.5 R[%d]=%d" % (i, b3[2 * i + 1]))
    report.append("mixer pan/volume/mix/rate checks OK")
    # limiter
    threshold = r.i64()
    amp_in = r.i64()
    max_in = r.i64()
    max_bus = r.i64()
    peak_i16 = r.i64()
    samples = r.i16s(1024)
    check(threshold == 25000 * 256, "limiter threshold %d" % threshold)
    check(max_in > threshold, "hot input not above threshold: %d" % max_in)
    check(max_bus <= 32767 * 256, "limiter bus max %d exceeds full scale %d" % (max_bus, 32767 * 256))
    check(peak_i16 <= 32767, "limiter i16 peak %d > 32767" % peak_i16)
    check(peak_i16 > 1000, "limiter output silent")
    check(all(-32768 <= s <= 32767 for s in samples), "limiter sample outside i16")
    # steady-state distortion residual after fitting 440 Hz fundamental
    # (1024 interleaved samples = 512 stereo frames; use left channel frame i)
    nframes = len(samples) // 2
    c = ssum = 0.0
    start = 16
    m = nframes - 2 * start
    for i in range(start, nframes - start):
        x = samples[2 * i]
        ph = 2.0 * math.pi * 440.0 * i / 48000.0
        c += x * math.cos(ph)
        ssum += x * math.sin(ph)
    a = 2.0 * c / m
    b = 2.0 * ssum / m
    resid = 0.0
    sig = 0.0
    for i in range(start, nframes - start):
        x = samples[2 * i]
        ph = 2.0 * math.pi * 440.0 * i / 48000.0
        fit = a * math.cos(ph) + b * math.sin(ph)
        resid += (x - fit) ** 2
        sig += x ** 2
    thd = math.sqrt(resid / sig) if sig > 0 else 0.0
    check(thd < 0.75, "limiter THD proxy too high: %.3f" % thd)
    report.append("limiter threshold=%d amp_in=%d max_in=%d max_bus=%d peak_i16=%d residual_ratio=%.3f"
                  % (threshold, amp_in, max_in, max_bus, peak_i16, thd))
    # resampler
    in_len = r.i64()
    pcm_in = r.i16s(in_len)
    lin_len = r.i64()
    lin_out = r.i16s(lin_len)
    sinc_len = r.i64()
    sinc_out = r.i16s(sinc_len)
    check(in_len == 512 and lin_len == 256 and sinc_len == 1024, "resampler lengths")
    f_lin = dominant_freq(lin_out, 16000)
    f_sinc = dominant_freq(sinc_out, 16000)
    check(abs(f_lin - 880.0) <= 12.0, "linear downsample pitch %.1f not ~880" % f_lin)
    check(abs(f_sinc - 220.0) <= 8.0, "sinc8 upsample pitch %.1f not ~220" % f_sinc)
    # sinc reconstruction quality vs ideal 220 Hz cosine (fit amplitude/phase)
    c = ss = 0.0
    for i in range(256, 768):
        ph = 2.0 * math.pi * 220.0 * i / 16000.0
        c += sinc_out[i] * math.cos(ph)
        ss += sinc_out[i] * math.sin(ph)
    a = 2.0 * c / 512
    b = 2.0 * ss / 512
    err = sig = 0.0
    for i in range(256, 768):
        ph = 2.0 * math.pi * 220.0 * i / 16000.0
        fit = a * math.cos(ph) + b * math.sin(ph)
        err += (sinc_out[i] - fit) ** 2
        sig += sinc_out[i] ** 2
    snr = 10.0 * math.log10(sig / max(err, 1e-9))
    check(snr > 18.0, "sinc8 SNR %.1f dB < 18" % snr)
    report.append("resampler linear_peak=%.2fHz sinc8_peak=%.2fHz sinc_snr=%.1fdB" % (f_lin, f_sinc, snr))
    # WSOLA
    ws_in = r.i64()
    ws_out = r.i64()
    ws_samples = r.i16s(ws_out)
    check(ws_in == 8000, "wsola in_len %d" % ws_in)
    check(ws_out == 16000, "wsola out_len %d != 16000 (2x duration)" % ws_out)
    f_ws = dominant_freq(ws_samples, 16000, 2048, 8192)
    check(abs(f_ws - 440.0) <= 15.0, "wsola 2x pitch %.1f Hz not ~440 (pitch not preserved!)" % f_ws)
    # energy near 880 should be negligible vs 440
    report.append("wsola in=%d out=%d measured_pitch=%.2fHz (expect 440 +-15)" % (ws_in, ws_out, f_ws))
    return samples


def read_caption_result(r):
    count = r.i64()
    pool_len = r.i64()
    ok = r.i64()
    toks = []
    for _ in range(count):
        st = r.i64()
        en = r.i64()
        off = r.i64()
        ln = r.i64()
        conf = r.i64()
        toks.append((st, en, off, ln, conf))
    pool = r.bytes(pool_len)
    words = []
    for (st, en, off, ln, conf) in toks:
        words.append(pool[off:off + ln].decode("utf-8", "replace"))
    return {"count": count, "pool_len": pool_len, "ok": ok, "toks": toks, "pool": pool, "words": words}


def assert_captions(r, report):
    # tricky SRT
    c = read_caption_result(r)
    check(c["ok"] == 1 and c["count"] == 2, "tricky SRT count/ok %r" % (c["count"],))
    check(c["toks"][0][0] == 500 and c["toks"][0][1] == 2250, "tricky tok0 times %r" % (c["toks"][0],))
    check(c["toks"][1][0] == 2000 and c["toks"][1][1] == 3000, "tricky tok1 times %r" % (c["toks"][1],))
    check(c["words"] == ["Hello <i>world</i>\nsecond line", "Text two"], "tricky text %r" % (c["words"],))
    ser_len = r.i64()
    ser = r.bytes(ser_len)
    expected_ser = (b"1\n00:00:00,500 --> 00:00:02,250\nHello <i>world</i>\nsecond line\n\n"
                    b"2\n00:00:02,000 --> 00:00:03,000\nText two\n\n")
    check(ser == expected_ser, "serialize_srt mismatch:\n%r\nexpected\n%r" % (ser, expected_ser))
    c2 = read_caption_result(r)
    check(c2["count"] == 2 and c2["ok"] == 1, "reparse count")
    check(c2["toks"][0][:2] == (500, 2250) and c2["toks"][1][:2] == (2000, 3000), "reparse times")
    check(c2["words"] == c["words"], "reparse text mismatch %r" % (c2["words"],))
    report.append("captions tricky SRT + serialize round-trip OK (serialized %d bytes)" % ser_len)
    # 50 cues
    c50 = read_caption_result(r)
    check(c50["count"] == 50 and c50["ok"] == 1, "50-cue count %d ok %d" % (c50["count"], c50["ok"]))
    for i in range(50):
        st, en = c50["toks"][i][0], c50["toks"][i][1]
        check(st == i * 1000 and en == i * 1000 + 800, "50-cue times[%d] %d,%d" % (i, st, en))
        check(c50["words"][i] == ("cue %d" % i), "50-cue text[%d] %r" % (i, c50["words"][i]))
    # 400 cues (no 16-caption cap)
    c400 = read_caption_result(r)
    check(c400["count"] == 400 and c400["ok"] == 1, "400-cue count %d ok %d" % (c400["count"], c400["ok"]))
    check(c400["toks"][399][0] == 399000 and c400["toks"][399][1] == 399800, "400-cue last times")
    check(c400["words"][399] == "cue 399", "400-cue last text %r" % (c400["words"][399],))
    report.append("captions 50-cue and 400-cue parse OK (no 16-cap)")
    # VTT inline word timings
    v = read_caption_result(r)
    check(v["count"] == 3 and v["ok"] == 1, "vtt inline count %d ok %d" % (v["count"], v["ok"]))
    check(v["words"] == ["Hello", "world", "again"], "vtt words %r" % (v["words"],))
    exp_times = [(1000, 1500), (1500, 2250), (2250, 3000)]
    for i, (st, en) in enumerate(exp_times):
        check((v["toks"][i][0], v["toks"][i][1]) == (st, en),
              "vtt word %d times %r != %r" % (i, v["toks"][i][:2], (st, en)))
    active = [r.i64() for _ in range(8)]
    exp_active = [-1, 0, 0, 1, 1, 2, 2, -1]
    check(active == exp_active, "vtt active_token %r != %r" % (active, exp_active))
    v2 = read_caption_result(r)
    check(v2["count"] == 3 and v2["ok"] == 1, "vtt tags count %d ok %d" % (v2["count"], v2["ok"]))
    check(v2["words"] == ["alpha", "beta", "gamma"], "vtt tags words %r" % (v2["words"],))
    for i, (st, en) in enumerate([(1000, 1500), (1500, 2250), (2250, 3000)]):
        check((v2["toks"][i][0], v2["toks"][i][1]) == (st, en), "vtt2 times[%d]" % i)
    report.append("captions VTT inline word timestamps honored: %r" % active)
    # Whisper word table
    w = read_caption_result(r)
    check(w["count"] == 3 and w["ok"] == 1, "word table count %d ok %d" % (w["count"], w["ok"]))
    check(w["words"] == ["one", "two", "three"], "word table words %r" % (w["words"],))
    for i, (st, en) in enumerate([(100, 500), (600, 900), (950, 1200)]):
        check((w["toks"][i][0], w["toks"][i][1]) == (st, en), "word table times[%d]" % i)
    act = [r.i64() for _ in range(8)]
    check(act == [-1, 0, 0, -1, 1, -1, 2, -1], "word table active %r" % (act,))
    # TikTok pages
    pc = r.i64()
    pok = r.i64()
    pages = []
    for _ in range(8):
        pages.append((r.i64(), r.i64(), r.i64(), r.i64()))
    check(pc == 4 and pok == 1, "tiktok pages count %d ok %d" % (pc, pok))
    exp_pages = [(0, 950, 0, 3), (1050, 2000, 3, 3), (2100, 3050, 6, 3), (3150, 3400, 9, 1)]
    for i in range(4):
        check(pages[i] == exp_pages[i], "tiktok page %d %r != %r" % (i, pages[i], exp_pages[i]))
        if i > 0:
            check(pages[i - 1][1] <= pages[i][0], "tiktok pages overlap %d" % i)
    act_pages = [r.i64() for _ in range(9)]
    check(act_pages == [0, -1, -1, 1, -1, -1, 3, -1, -1], "active_page %r" % (act_pages,))
    q0 = [r.i64() for _ in range(6)]
    q1 = [r.i64() for _ in range(6)]
    check(q0 == [0, 0, -1, 1, 2, -1], "active_token_in_page p0 %r" % (q0,))
    check(q1 == [3, 3, -1, 4, 5, -1], "active_token_in_page p1 %r" % (q1,))
    report.append("captions TikTok pages=%d non-overlap OK active_page=%r" % (pc, act_pages))


def parse_and_verify(data):
    r = Reader(data)
    check(r.u32() == MAGIC, "bad magic")
    report = []
    assert_rates(r, report)
    assert_fft(r, report)
    assert_mixer(r, report)
    assert_captions(r, report)
    check(r.pos == len(data), "trailing unparsed bytes: %d of %d" % (len(data) - r.pos, len(data)))
    return report


def run_once():
    cmd = "ulimit -s 8192; exec %s" % BIN
    p = subprocess.run(["bash", "-c", cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise Fail("harness exit %d stderr=%r" % (p.returncode, p.stderr[:500]))
    return p.stdout


def main():
    data1 = run_once()
    data2 = run_once()
    h1 = hashlib.sha256(data1).hexdigest()
    h2 = hashlib.sha256(data2).hexdigest()
    check(h1 == h2, "nondeterministic stdout: %s != %s" % (h1, h2))
    check(len(data1) > 1000, "output too small")
    report = parse_and_verify(data1)
    print("PASS DSP4 all checks (stdout %d bytes, sha256=%s)" % (len(data1), h1))
    for line in report:
        print("  " + line)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Fail as e:
        print("FAIL DSP4: %s" % e, file=sys.stderr)
        sys.exit(1)
