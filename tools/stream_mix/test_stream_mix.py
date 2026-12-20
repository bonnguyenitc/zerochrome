#!/usr/bin/env python3
import json, math, os, struct, subprocess, sys, time, hashlib, wave

BIN = '/home/antigravity/remotion-rattle/tools/stream_mix/build/rr_stream_mix'
WORK = '/tmp/p1_stream_mix_test'
os.makedirs(WORK, exist_ok=True)
results = []

def check(name, ok, detail):
    results.append({'name': name, 'ok': bool(ok), 'detail': detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {json.dumps(detail)[:600]}", flush=True)

def run(cmd, timeout=180, **kw):
    kw.setdefault('stdin', subprocess.DEVNULL)
    return subprocess.run(cmd, capture_output=True, timeout=timeout, **kw)

def make_track(args, dur, name):
    p = os.path.join(WORK, name)
    if os.path.exists(p) and os.path.getsize(p) > 100000:
        return p
    cmd = ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-y', '-v', 'error'] + args + ['-t', str(dur), '-ar', '48000'] + codec_map(name) + [p]
    r = run(cmd, timeout=120)
    assert r.returncode == 0, (name, r.stderr.decode()[-300:])
    return p

def codec_map(name):
    if name.endswith('.mp3'): return ['-c:a', 'libmp3lame', '-q:a', '4']
    if name.endswith('.m4a'): return ['-c:a', 'aac', '-b:a', '192k']
    if name.endswith('24.wav'): return ['-c:a', 'pcm_s24le']
    return ['-c:a', 'pcm_s16le']

t0 = time.time()
# 4 overlapping formats: MP3 (220 Hz), AAC (440 Hz), 24-bit WAV (550 Hz), 16-bit WAV (660 Hz)
src1 = make_track(['-f', 'lavfi', '-i', 'sine=frequency=220:sample_rate=48000'], 32, 'src220.mp3')
src2 = make_track(['-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000'], 32, 'src440.m4a')
src3 = make_track(['-f', 'lavfi', '-i', 'sine=frequency=550:sample_rate=48000'], 32, 'src550_24.wav')
src4 = make_track(['-f', 'lavfi', '-i', 'sine=frequency=660:sample_rate=48000', '-ac', '2'], 32, 'src660.wav')
print(f'Generated 4 sources in {time.time()-t0:.2f}s', flush=True)

def read_wav_pcm(path):
    with open(path, 'rb') as f:
        hdr = f.read(44)
        assert hdr[:4] == b'RIFF' and hdr[8:12] == b'WAVE'
        n = struct.unpack('<I', hdr[40:44])[0]
        raw = f.read()
        assert len(raw) == n, (len(raw), n)
    import array
    arr = array.array('h')
    arr.frombytes(raw)
    return list(arr)  # interleaved L,R

def goertzel_power(samples, sr, freq):
    # Goertzel on mono-ified channel values
    N = len(samples)
    if N == 0: return 0.0
    k = int(0.5 + (N * freq) / sr)
    w = (2.0 * math.pi * k) / N
    cw = math.cos(w)
    coeff = 2.0 * cw
    s1 = s2 = 0.0
    # Hann window reduces spectral leakage
    for i, x in enumerate(samples):
        win = 0.5 * (1.0 - math.cos(2.0 * math.pi * i / max(1, N - 1)))
        s0 = x * win + coeff * s1 - s2
        s2 = s1; s1 = s0
    return (s1 * s1 + s2 * s2 - coeff * s1 * s2) / (N * N / 4.0)

def slice_ch(pcm, start_s, end_s, ch=None, sr=48000):
    a, b = int(start_s * sr), int(end_s * sr)
    seg = pcm[a * 2: b * 2]
    L = seg[0::2]
    R = seg[1::2]
    if ch == 'L': return L
    if ch == 'R': return R
    return [(l + r) * 0.5 for l, r in zip(L, R)]

# --- Test 1: 40s 4-track mix with offsets, end cutoff, media seek, pan, volume keyframe automation ---
def run_mix_40(out_wav):
    cmd = [
        'nice', '-n', '10', BIN,
        '--sample-rate', '48000', '--duration-ms', '40000', '--out', out_wav, '--stats-json', out_wav + '.stats.json',
        '--track', f'{src1}:0:0:0:0.45:0.0',
        '--track', f'{src2}:3000:0:0:0.45:-0.6',
        '--track', f'{src3}:6000:25000:0:0.45:0.6',
        '--track', f'{src4}:10000:0:5000:0.45:0.0',
        '--vol-key', '0:0:0.15', '--vol-key', '0:5000:1.2',
    ]
    # Measure child process peak RSS via os.wait4 on subprocess pid is easier via resource after subprocess.run
    import resource
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    r = run(cmd, timeout=120)
    after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    assert r.returncode == 0, (r.returncode, r.stderr.decode())
    stats = json.load(open(out_wav + '.stats.json'))
    stats['wait4_or_ru_maxrss_kib_observed'] = max(before, after)
    return stats

m1 = os.path.join(WORK, 'mix40_a.wav')
m2 = os.path.join(WORK, 'mix40_b.wav')
st1 = run_mix_40(m1)
st2 = run_mix_40(m2)
check('mix40 exact sample accounting & mixer RSS < 16 MiB', st1['samples_written'] == st1['expected_samples'] == 1920000 and st1['vmhwm_kib'] * 1024 < 16 * 1024 * 1024,
      {'samples': st1['samples_written'], 'vmhwm_kib': st1['vmhwm_kib'], 'vmhwm_mib': round(st1['vmhwm_kib']/1024, 2)})

b1 = open(m1, 'rb').read()
b2 = open(m2, 'rb').read()
check('mix40 bit-exact determinism & WAV file size exact', hashlib.sha256(b1).digest() == hashlib.sha256(b2).digest() and len(b1) == 1920000 * 4 + 44,
      {'sha256': hashlib.sha256(b1).hexdigest(), 'bytes': len(b1)})

pcm = read_wav_pcm(m1)
sr = 48000
P = lambda s, e, f, ch=None: goertzel_power(slice_ch(pcm, s, e, ch), sr, f)

pA = {f: P(1.0, 2.0, f) for f in (220, 440, 550, 660)}
pB = {f: P(12.0, 14.0, f) for f in (220, 440, 550, 660)}
pC = {f: P(28.0, 30.0, f) for f in (220, 440, 550, 660)}

only_220_in_A = all(pA[f] < 0.005 * max(1e-9, pA[220]) for f in (440, 550, 660))
check('pre-overlap window [1,2]s contains ONLY track 1 (220 Hz)', only_220_in_A and pA[220] > 10, {k: round(v, 2) for k, v in pA.items()})

all_4_in_B = min(pB.values()) > 0.05 * max(pB.values()) and min(pB.values()) > 5.0
check('overlap window [12,14]s contains ALL 4 tracks (220/440/550/660 Hz)', all_4_in_B, {k: round(v, 2) for k, v in pB.items()})

c_tr3_ratio = pC[550] / max(1e-9, pB[550])
others_retained = pC[220] > 0.3 * pB[220] and pC[440] > 0.3 * pB[440]
check('end cutoff at 25s stops track 3 (550 Hz) while others continue', c_tr3_ratio < 0.01 and others_retained, {'550_retained_ratio': round(c_tr3_ratio, 5), 'pC': {k: round(v, 2) for k, v in pC.items()}})

L550, R550 = P(12, 14, 550, 'L'), P(12, 14, 550, 'R')
L440, R440 = P(12, 14, 440, 'L'), P(12, 14, 440, 'R')  # track 2 is 440 AAC (t2 = src2 440 Hz!)
# Recompute track mapping: t1=220 (center), t2=440 (pan -0.6 left), t3=550 (pan +0.6 right), t4=660 (pan 0)
L550_t, R550_t = P(12, 14, 550, 'L'), P(12, 14, 550, 'R')
L660_t, R660_t = P(12, 14, 660, 'L'), P(12, 14, 660, 'R')
check('equal-power pan: t2 (440 Hz, pan -0.6) louder left; t3 (550 Hz, pan +0.6) louder right',
      L440 > 1.5 * R440 and R550_t > 1.5 * L550_t,
      {'440_L_over_R': round(L440/max(1e-9,R440), 2), '550_R_over_L': round(R550_t/max(1e-9,L550_t), 2)})

# Volume envelope on track 1 (220 Hz) ramps from gain 0.15 at 0s to 1.2 at 5s
v_early = P(0.4, 1.4, 220)
v_late = P(4.2, 5.0, 220)
check('keyframed volume automation increases track 1 loudness over 0..5s', v_late > 8.0 * v_early,
      {'early_power': round(v_early, 2), 'late_power': round(v_late, 2), 'ratio': round(v_late/max(1e-9,v_early), 1)})

vd = run(['ffmpeg', '-nostdin', '-i', m1, '-af', 'volumedetect', '-f', 'null', '-'], timeout=60)
vd_err = vd.stderr.decode(errors='replace')
check('ffmpeg volumedetect valid audio & limiter ceiling <= 0 dB', vd.returncode == 0 and 'max_volume:' in vd_err and 'mean_volume:' in vd_err and float([l for l in vd_err.splitlines() if 'max_volume:' in l][0].split('max_volume:')[1].strip().split()[0]) <= 0.0,
      {'volumedetect_tail': [l.strip() for l in vd_err.splitlines() if 'volume:' in l]})

# --- Test 2: Full 600-second (10-minute) 4-track MP3/AAC/WAV overlapping mix with 24fps and 29.97fps rational video ---
srcL1 = make_track(['-f', 'lavfi', '-i', 'sine=frequency=220:sample_rate=48000'], 605, 'long220.mp3')
srcL2 = make_track(['-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000'], 605, 'long440.m4a')
srcL3 = make_track(['-f', 'lavfi', '-i', 'sine=frequency=550:sample_rate=48000'], 605, 'long550_24.wav')
srcL4 = make_track(['-f', 'lavfi', '-i', 'sine=frequency=660:sample_rate=48000'], 605, 'long660.mp3')
print('Generated 4x605s long tracks', flush=True)

def run_mix_600(fps_str, frames, label):
    out_wav = os.path.join(WORK, f'mix600_{label}.wav')
    stats_p = out_wav + '.stats.json'
    cmd = [
        'nice', '-n', '10', BIN,
        '--sample-rate', '48000', '--fps', fps_str, '--frames', str(frames),
        '--out', out_wav, '--stats-json', stats_p,
        '--track', f'{srcL1}:0:0:0:0.3:0.0',
        '--track', f'{srcL2}:1000:0:0:0.3:-0.4',
        '--track', f'{srcL3}:2000:0:0:0.3:0.4',
        '--track', f'{srcL4}:3000:0:0:0.3:0.0',
    ]
    pid = os.fork()
    if pid == 0:
        fd_null = os.open('/dev/null', os.O_RDONLY)
        os.dup2(fd_null, 0)
        os.execvp(cmd[0], cmd)
        os._exit(127)
    tstart = time.time()
    import threading
    external_hwm_kib = [0]
    stop_mon = threading.Event()
    def monitor():
        status_p = f'/proc/{pid}/status'
        exe_link = f'/proc/{pid}/exe'
        while not stop_mon.is_set():
            try:
                if not os.readlink(exe_link).endswith('rr_stream_mix'):
                    time.sleep(0.0005)
                    continue
                with open(status_p, 'r') as f:
                    for line in f:
                        if line.startswith('VmHWM:'):
                            kb = int(line.split()[1])
                            if kb > external_hwm_kib[0]:
                                external_hwm_kib[0] = kb
            except Exception:
                break
            time.sleep(0.003)
    th = threading.Thread(target=monitor, daemon=True)
    th.start()
    _, status, rusage = os.wait4(pid, 0)
    stop_mon.set()
    th.join(timeout=1)
    wall = time.time() - tstart
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, (status, open(stats_p).read() if os.path.exists(stats_p) else 'no stats')
    stats = json.load(open(stats_p))
    stats['aggregate_rusage_maxrss_incl_ffmpeg_children_mib'] = round(rusage.ru_maxrss / 1024.0, 3)
    stats['external_proc_vmhwm_mib'] = round(external_hwm_kib[0] / 1024.0, 3)
    stats['mixer_child_vmhwm_mib'] = round(stats['vmhwm_kib'] / 1024.0, 3)
    stats['wall_s'] = round(wall, 2)
    num, den = map(int, fps_str.split('/'))
    exact_expected = (frames * sr * den) // num
    time_s = (frames * den) / num
    ideal_continuous = time_s * sr
    # Also compute naive int(sr/fps)*frames drift for comparison
    spf_naive = int(sr / (num / den))
    naive_total = spf_naive * frames
    naive_drift = naive_total - ideal_continuous
    out_bytes = os.path.getsize(out_wav)
    ok = (stats['samples_written'] == stats['expected_samples'] == exact_expected
          and stats['external_proc_vmhwm_mib'] < 16.0
          and stats['vmhwm_kib'] < 16 * 1024
          and out_bytes == exact_expected * 4 + 44
          and abs(exact_expected - ideal_continuous) < 1.0)
    check(f'600s 4-track MP3/AAC/WAV mix @ {fps_str} fps (<1 sample drift, <16 MiB RSS)', ok, {
        'fps': fps_str, 'frames': frames, 'duration_s': round(time_s, 4),
        'samples_written': stats['samples_written'], 'exact_rational_samples': exact_expected,
        'ideal_continuous_samples': ideal_continuous, 'abs_error_vs_continuous_samples': abs(exact_expected - ideal_continuous),
        'naive_int_spf_drift_samples_over_600s': round(naive_drift, 1),
        'external_proc_vmhwm_mib': stats['external_proc_vmhwm_mib'], 'aggregate_incl_ffmpeg_children_mib': stats['aggregate_rusage_maxrss_incl_ffmpeg_children_mib'], 'mixer_vmhwm_mib': stats['mixer_child_vmhwm_mib'],
        'wall_s': stats['wall_s'], 'output_wav_mib': round(out_bytes / (1024*1024), 2),
    })
    # Also verify audio non-silent & 4 tones present deep into 10-minute mix (around t=300s and t=590s) via ffmpeg slice decode
    for ts in (120, 300, 590):
        dec = run(['ffmpeg', '-nostdin', '-v', 'error', '-ss', str(ts), '-t', '2', '-i', out_wav, '-f', 's16le', '-ac', '2', '-ar', '48000', 'pipe:1'], timeout=60)
        assert dec.returncode == 0 and len(dec.stdout) == 2 * 2 * 48000 * 2
        vals = struct.unpack('<' + 'h' * (len(dec.stdout)//2), dec.stdout)
        mono = [(vals[i] + vals[i+1]) * 0.5 for i in range(0, len(vals), 2)]
        powers = {f: goertzel_power(mono, sr, f) for f in (220, 440, 550, 660)}
        check(f'{fps_str} mix @{ts}s all 4 tones still present & aligned after {ts}s', min(powers.values()) > 20.0,
              {k: round(v, 1) for k, v in powers.items()})
    os.remove(out_wav)  # free 115 MB immediately

run_mix_600('24/1', 14400, 'fps24')
run_mix_600('30000/1001', 17982, 'fps29_97')
run_mix_600('24000/1001', 14385, 'fps23_976')

summary = {'total': len(results), 'passed': sum(1 for r in results if r['ok']), 'results': results}
out_json = '/tmp/p1_stream_mix_report.json'
open(out_json, 'w').write(json.dumps(summary, indent=2))
print(f"=== STREAM MIX SUMMARY: {summary['passed']}/{summary['total']} passed -> {out_json} ===", flush=True)
sys.exit(0 if summary['passed'] == summary['total'] else 1)
