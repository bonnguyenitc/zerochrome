#!/usr/bin/env python3
"""Master Phase P0 acceptance gates for remotion-rattle (runs on devbox).

Usage:
  python3 tests/p0/acceptance/run_p0_acceptance.py --sections build,cold,regress,security,diag,unbounded,blurgeom,scale900
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

REPO = Path('/home/antigravity/remotion-rattle')
BIN = REPO / 'build' / 'remotion-rattle'
BASELINE_BIN = REPO / 'build' / 'remotion-rattle.baseline'
WORK = REPO / 'build' / 'stage0-work'
ANTT = Path('/home/antigravity/rattle/antt/target/release/antt')
SPECS = REPO / 'specs' / 'src'
BENCH_SCENE = Path('/home/antigravity/eleven-v3-rattle/eleven_v3_pure_rattle.rscene')

RESULTS: list[dict] = []


def record(name: str, ok: bool, detail: dict | str = '') -> None:
    RESULTS.append({'name': name, 'ok': bool(ok), 'detail': detail})
    tag = 'PASS' if ok else 'FAIL'
    print(f'[{tag}] {name}: {json.dumps(detail)[:900] if isinstance(detail, dict) else str(detail)[:900]}', flush=True)


def run_with_stack(cmd: list[str], *, input_bytes: bytes | None = None, cwd: str = '/home/antigravity',
                   stack_kb: int = 8192, timeout: float = 300) -> subprocess.CompletedProcess:
    # Enforce exact stack ulimit inside child shell and assert it is in effect
    script = f'ulimit -s {stack_kb}; test "$(ulimit -s)" = "{stack_kb}" || exit 97; exec "$@"'
    full = ['bash', '-c', script, 'p0wrap'] + cmd
    return subprocess.run(full, input=input_bytes, cwd=cwd, capture_output=True, timeout=timeout)


def parse_json_errors(stderr: bytes) -> list[dict]:
    out = []
    for line in stderr.decode('utf-8', 'replace').splitlines():
        line = line.strip()
        if line.startswith('{') and line.endswith('}'):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict) and 'code' in obj:
                    out.append(obj)
            except json.JSONDecodeError:
                pass
    return out


def raw_range(scene: str, start: int, end: int, *, extra_args: list[str] | None = None,
              cwd: str = '/home/antigravity', stack_kb: int = 8192, timeout: float = 300) -> subprocess.CompletedProcess:
    data = f'RENDER raw {start} {end}\n{scene}'.encode('utf-8')
    return run_with_stack([str(BIN)] + (extra_args or []), input_bytes=data, cwd=cwd, stack_kb=stack_kb, timeout=timeout)


def ppm_to_png(raw_rgb: bytes, w: int, h: int, out_png: Path) -> bool:
    p = subprocess.run(
        ['ffmpeg', '-nostdin', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
         '-video_size', f'{w}x{h}', '-i', 'pipe:0', '-frames:v', '1', str(out_png)],
        input=raw_rgb, capture_output=True, timeout=60,
    )
    return p.returncode == 0 and out_png.is_file()


def write_wav(path: Path, seconds: float, freq: float = 440.0, sr: int = 44100, amp: float = 0.5) -> None:
    import math
    n = int(seconds * sr)
    pcm = bytearray()
    for i in range(n):
        v = int(math.sin(2.0 * math.pi * freq * i / sr) * 32767 * amp)
        pcm += struct.pack('<h', v)
    hdr = b'RIFF' + struct.pack('<I', 36 + len(pcm)) + b'WAVEfmt ' + struct.pack('<IHHIIHH', 16, 1, 1, sr, sr * 2, 2, 16)
    path.write_bytes(hdr + b'data' + struct.pack('<I', len(pcm)) + bytes(pcm))


def section_build() -> None:
    ok_bin = BIN.is_file() and os.access(BIN, os.X_OK) and BIN.read_bytes()[:4] == b'\x7fELF'
    size = BIN.stat().st_size if BIN.is_file() else 0
    record('ELF binary present & executable', ok_bin, {'bytes': size, 'path': str(BIN)})

    skipped_txt = (WORK / 'skipped').read_text(errors='replace') if (WORK / 'skipped').exists() else ''
    uncompiled_txt = (WORK / 'uncompiled').read_text(errors='replace') if (WORK / 'uncompiled').exists() else ''
    rem_skip = [l for l in skipped_txt.splitlines() if re.search(r'\bremotion_', l)]
    std_skip = [l for l in skipped_txt.splitlines() if re.search(r'\bstd::(arena|env|fs|sys)', l)]
    rem_unc = [l for l in uncompiled_txt.splitlines() if l.strip()]
    record('0 skipped items in remotion_* and new std modules', not rem_skip and not std_skip,
           {'remotion_skipped': rem_skip[:10], 'std_new_skipped': std_skip[:10], 'total_uncompiled_lines': len(rem_unc)})
    record('0 uncompiled functions overall', len(rem_unc) == 0, {'count': len(rem_unc), 'sample': rem_unc[:5]})

    core_mtime = (WORK / 'Crate_core').stat().st_mtime if (WORK / 'Crate_core').exists() else 0
    base_mtime = BASELINE_BIN.stat().st_mtime if BASELINE_BIN.exists() else 0
    record('stage0 core cache intact (Crate_core older than baseline binary)', core_mtime > 0 and core_mtime < base_mtime,
           {'core_mtime': core_mtime, 'baseline_bin_mtime': base_mtime})

    r = subprocess.run([str(ANTT), 'check', '--no-cache', str(SPECS)], capture_output=True, text=True, timeout=180)
    se = r.stderr + r.stdout
    m = re.search(r'(\d+) declaration\(s\) admitted, (\d+) not', se)
    admitted = int(m.group(1)) if m else 0
    rejected = int(m.group(2)) if m else -1
    holes_lines = [l for l in se.splitlines() if re.search(r'[1-9]\d* with holes', l)]
    record('AnTT check --no-cache: >=198 admitted, 0 rejected, 0 holes',
           r.returncode == 0 and admitted >= 198 and rejected == 0 and not holes_lines,
           {'rc': r.returncode, 'admitted': admitted, 'rejected': rejected, 'holes_lines': holes_lines, 'tail': se[-400:]})

    r2 = subprocess.run(['bash', str(REPO / 'scripts' / 'check-proofs.sh')], cwd=str(REPO), capture_output=True, text=True, timeout=120)
    record('./scripts/check-proofs.sh passes', r2.returncode == 0, {'rc': r2.returncode})

    r3 = run_with_stack([str(BIN), '--self-test'], stack_kb=8192, timeout=60)
    record('binary --self-test passes under ulimit -s 8192', r3.returncode == 0,
           {'rc': r3.returncode, 'stderr': r3.stderr.decode(errors='replace')[-500:]})

    r4 = subprocess.run([str(BIN), '--help'], capture_output=True, text=True, timeout=10)
    record('--help works', r4.returncode == 0 and 'remotion-rattle' in r4.stdout, {'rc': r4.returncode})


def section_cold(out_dir: Path) -> None:
    scene = 'CONFIG 1280 720 30 540\nBG 0 540 10 20 40 50 60 80\n'
    times = []
    for _ in range(8):
        t0 = time.perf_counter()
        r = raw_range(scene, 0, 1, cwd='/home/antigravity', stack_kb=8192)
        dt = (time.perf_counter() - t0) * 1000
        if r.returncode == 0:
            times.append(round(dt, 2))
    times_sorted = sorted(times)
    med = times_sorted[len(times_sorted) // 2] if times_sorted else 999999
    record('cold 1-frame latency measured (8 runs, no self-test overhead)', len(times) == 8, {
        'min_ms': times_sorted[0] if times_sorted else None, 'median_ms': med, 'all_ms': times,
    })

    # Also 1-frame of actual eleven-v3 benchmark scene
    if BENCH_SCENE.is_file():
        bt = BENCH_SCENE.read_text()
        t0 = time.perf_counter()
        rb = raw_range(bt, 5, 6, cwd='/home/antigravity', stack_kb=8192)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        record('cold 1-frame eleven_v3 720p benchmark latency', rb.returncode == 0, {'wall_ms': ms, 'sha256': hashlib.sha256(rb.stdout).hexdigest()[:16]})


def section_regress(out_dir: Path) -> None:
    if not BENCH_SCENE.is_file() or not BASELINE_BIN.is_file():
        record('bit-exact regression prerequisites', False, 'missing baseline or benchmark scene')
        return
    scene = BENCH_SCENE.read_text()
    all_match = True
    details = []
    for f in [0, 5, 100, 210, 400]:
        data = f'RENDER raw {f} {f + 1}\n{scene}'.encode()
        rb = run_with_stack([str(BASELINE_BIN)], input_bytes=data, cwd='/home/antigravity', stack_kb=65536, timeout=120)
        rn1 = run_with_stack([str(BIN)], input_bytes=data, cwd='/home/antigravity', stack_kb=8192, timeout=120)
        rn2 = run_with_stack([str(BIN)], input_bytes=data, cwd='/home/antigravity', stack_kb=8192, timeout=120)
        shb = hashlib.sha256(rb.stdout).hexdigest()
        sh1 = hashlib.sha256(rn1.stdout).hexdigest()
        sh2 = hashlib.sha256(rn2.stdout).hexdigest()
        match = rb.returncode == 0 and rn1.returncode == 0 and shb == sh1 and sh1 == sh2 and len(rn1.stdout) == 1280 * 720 * 3
        all_match = all_match and match
        details.append({'frame': f, 'match': match, 'base_sha': shb[:16], 'new_sha': sh1[:16], 'new_rc': rn1.returncode, 'base_rc': rb.returncode,
                        'new_stderr': rn1.stderr.decode(errors='replace')[-200:] if rn1.returncode != 0 else ''})
    record('bit-exact SHA-256 vs baseline ELF on 5 benchmark frames + repeat determinism (new @ ulimit 8192)', all_match, details)


def setup_asset_root() -> Path:
    root = Path('/tmp/p0_asset_root')
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    # Small 16x16 PPM
    w, h = 16, 16
    pix = bytes([200, 40, 30] * (w * h))
    (root / 'ok.ppm').write_bytes(f'P6\n{w} {h}\n255\n'.encode() + pix)
    (root / 'ok.wav').write_bytes(Path('/dev/null').read_bytes())
    write_wav(root / 'ok.wav', 0.2, 220.0)
    os.symlink('/etc/passwd', str(root / 'evil_link.ppm'))
    Path('/tmp/p0_secret_outside.txt').write_text('TOP SECRET OUTSIDE ROOT\n')
    return root


def section_security(out_dir: Path) -> None:
    root = setup_asset_root()
    cases = [
        ('IMG abs /etc/passwd', 'IMG 0 10 0 0 64 64 64 64 255 0 "/etc/passwd"', 4),
        ('IMG dotdot escape', 'IMG 0 10 0 0 64 64 64 64 255 0 "../../p0_secret_outside.txt"', 4),
        ('IMG nested dotdot', 'IMG 0 10 0 0 64 64 64 64 255 0 "sub/../../secret"', 4),
        ('IMG symlink escape', 'IMG 0 10 0 0 64 64 64 64 255 0 "evil_link.ppm"', 4),
        ('IMG dotdot rel', 'IMG 0 10 0 0 64 64 64 64 255 0 "../p0_secret_outside.txt"', 4),
        ('SPRITE traversal', 'SPRITE 0 10 32 32 32 32 100 100 0 255 255 0 0 "../../p0_secret_outside.txt"', 4),
        ('AUDIO_FILE traversal', 'AUDIO_FILE 0 10 0 100 50 "/etc/passwd"', 4),
        ('VIDEO traversal dotdot', 'VIDEO 0 10 0 0 64 64 255 0 0 100 10 1 "../../frames"', 4),
        ('VIDEO traversal abs', 'VIDEO 0 10 0 0 64 64 255 0 0 100 10 1 "/etc/passwd"', 4),
    ]
    all_ok = True
    det = []
    for name, line_text, expected_line in cases:
        scene = f'CONFIG 64 64 30 60\nBG 0 60 1 2 3 4 5 6\n{line_text}\n'
        r = raw_range(scene, 0, 1, extra_args=['--asset-root', str(root)], stack_kb=8192)
        errs = parse_json_errors(r.stderr)
        escape_errs = [e for e in errs if e.get('code') == 'ERR_PATH_ESCAPE']
        ok = (r.returncode != 0 and len(escape_errs) >= 1 and escape_errs[0].get('line') == expected_line
              and len(r.stdout) == 0)
        all_ok = all_ok and ok
        det.append({'case': name, 'ok': ok, 'rc': r.returncode, 'errors': errs[:2], 'stdout_bytes': len(r.stdout)})
    record('path traversal / LFI escapes fail non-zero with ERR_PATH_ESCAPE & empty stdout', all_ok, det)

    # Positive controls: relative inside root and absolute inside root
    for label, p in [('relative in-root', 'ok.ppm'), ('absolute in-root', str(root / 'ok.ppm'))]:
        scene = f'CONFIG 64 64 30 60\nBG 0 60 1 2 3 4 5 6\nIMG 0 60 0 0 32 32 32 32 255 0 "{p}"\n'
        r = raw_range(scene, 0, 1, extra_args=['--asset-root', str(root)], stack_kb=8192)
        record(f'positive control asset open ({label}) succeeds', r.returncode == 0 and len(r.stdout) == 64 * 64 * 3 and len(parse_json_errors(r.stderr)) == 0,
               {'rc': r.returncode, 'bytes': len(r.stdout), 'stderr': r.stderr.decode(errors='replace')[:300]})


def section_diag(out_dir: Path) -> None:
    cases = [
        ('unknown directive', 'CONFIG 64 64 30 60\n# c\nBG 0 60 1 2 3 4 5 6\nFOO 0 10 1 2 3\n', 'ERR_UNKNOWN_DIRECTIVE', 5),
        ('short RECT args', 'CONFIG 64 64 30 60\nRECT 0 10 5 5\n', 'ERR_PARSE_ARGS', 3),
        ('bad integer', 'CONFIG 64 64 30 60\nRECT 0 10 abc 5 10 10 10 1 2 3 4 0\n', 'ERR_PARSE_INT', 3),
        ('unclosed quote', 'CONFIG 64 64 30 60\nTEXT 0 10 32 20 20 2 255 255 255 0 "unclosed\n', 'ERR_QUOTE', 3),
        ('zero width CONFIG', 'CONFIG 0 100 30 60\n', 'ERR_INVALID_CONFIG', 2),
        ('zero fps CONFIG', 'CONFIG 100 100 0 60\n', 'ERR_INVALID_CONFIG', 2),
    ]
    ok_all = True
    det = []
    for name, scene, code, line in cases:
        r = raw_range(scene, 0, 1)
        errs = parse_json_errors(r.stderr)
        match = [e for e in errs if e.get('code') == code and e.get('line') == line and isinstance(e.get('col'), int)]
        ok = r.returncode != 0 and len(match) >= 1 and len(r.stdout) == 0
        ok_all = ok_all and ok
        det.append({'case': name, 'ok': ok, 'rc': r.returncode, 'errs': errs[:2]})
    record('malformed scenes emit structured JSON (code,line,col) non-zero & no partial stdout', ok_all, det)

    r_mp = raw_range('CONFIG 3840 2160 30 900\n', 0, 1, extra_args=['--max-pixels', '1000'])
    errs_mp = parse_json_errors(r_mp.stderr)
    record('--max-pixels guardrail rejects oversized scene cleanly', r_mp.returncode != 0 and any(e.get('code') == 'ERR_MAX_PIXELS' for e in errs_mp),
           {'rc': r_mp.returncode, 'errs': errs_mp[:2]})

    # Late error on line 260 after 250 valid layers -> must still fail before stdout
    late = 'CONFIG 64 64 30 60\n' + ''.join(f'RECT 0 60 {i} {i} 5 5 1 1 0 255 0 0 255 0\n' for i in range(250)) + 'BAD_DIRECTIVE 1 2\n'
    rl = raw_range(late, 0, 1)
    errs_l = parse_json_errors(rl.stderr)
    record('late parse error after 250 layers still fails pre-render with exact line', rl.returncode != 0 and len(rl.stdout) == 0
           and any(e.get('line') == 253 and e.get('code') == 'ERR_UNKNOWN_DIRECTIVE' for e in errs_l),
           {'rc': rl.returncode, 'errs': errs_l[:2]})


def build_stress_scene(root: Path, w: int = 160, h: int = 120) -> str:
    lines = ['CONFIG 160 120 120 2500', 'BG 0 2500 10 20 30 40 50 60']
    # 1.2 MB comments padding -> stdin > 1 MiB (old cap 16 KiB)
    pad_line = '# ' + ('x' * 200) + '\n'
    lines.append(pad_line * 6200)  # ~1.25 MB
    # 1200 RECT layers; last layer paints exact marker color at top-left pixel (0,0)
    for i in range(1199):
        lines.append(f'RECT 0 2500 {i % 100} {(i * 3) % 80} {i % 100} {(i * 3) % 80} 4 4 1 10 20 30 200 0')
    lines.append('RECT 0 2500 0 0 0 0 1 1 0 17 203 99 255 0')
    # 100 captions non-overlapping windows (caption #80 active at 401..405)
    for i in range(100):
        s = 400 + i * 5
        lines.append(f'CAPTION {s} {s + 5} "CAPTION NUMBER {i} LATE WINDOW"')
    # 30 synth AUDIO lines (>24 cap)
    for i in range(30):
        lines.append(f'AUDIO 0 40 {200 + i * 10} {300 + i * 10} 800 0 {i % 100}')
    # 10 distinct AUDIO_FILE lines (>4 WAV cap)
    for i in range(10):
        wp = root / f'tone_{i}.wav'
        write_wav(wp, 2.0, 220.0 + i * 37.0, amp=0.12)
        lines.append(f'AUDIO_FILE 0 40 0 60 50 "{wp.name}"')
    # Long strings >8 KiB pool cap (20 x 2 KiB strings = 40 KiB+ string pool)
    for i in range(20):
        long_s = ('S' * 1800) + str(i)
        lines.append(f'TEXT 0 2500 80 40 60 1 200 200 200 0 "{long_s}"')
    return '\n'.join(lines) + '\n'


def section_unbounded(out_dir: Path) -> None:
    root = setup_asset_root()
    scene = build_stress_scene(root)
    record('stress scene generated >1MiB', len(scene) > 1_200_000, {'bytes': len(scene), 'lines': scene.count('\n')})

    # Frame 0: last layer (#1200) marker pixel at (0,0) must be exact (17, 203, 99)
    r0 = raw_range(scene, 0, 1, extra_args=['--asset-root', str(root)], stack_kb=8192, timeout=120)
    fb = 160 * 120 * 3
    px00 = tuple(r0.stdout[0:3]) if len(r0.stdout) >= 3 else None
    record('>1200 layers + >1MiB stdin + 120fps + 2500f duration frame 0 exact marker pixel',
           r0.returncode == 0 and len(r0.stdout) == fb and px00 == (17, 203, 99) and len(parse_json_errors(r0.stderr)) == 0,
           {'rc': r0.returncode, 'bytes': len(r0.stdout), 'px00': px00, 'expected': [17, 203, 99],
            'errs': parse_json_errors(r0.stderr)[:2], 'stderr_tail': r0.stderr.decode(errors='replace')[-300:]})

    # Frame 401: caption #80 window active -> bottom caption bar drawn vs same scene without captions
    r_cap = raw_range(scene, 401, 402, extra_args=['--asset-root', str(root)], stack_kb=8192, timeout=120)
    scene_nocap = '\n'.join(l for l in scene.splitlines() if not l.startswith('CAPTION ')) + '\n'
    r_nc = raw_range(scene_nocap, 401, 402, extra_args=['--asset-root', str(root)], stack_kb=8192, timeout=120)
    cap_diff = sum(1 for a, b in zip(r_cap.stdout, r_nc.stdout) if a != b) if (len(r_cap.stdout) == fb and len(r_nc.stdout) == fb) else 0
    record('caption #80 (>16 cap) renders at its scheduled frame', r_cap.returncode == 0 and r_nc.returncode == 0 and cap_diff > 100,
           {'rc1': r_cap.returncode, 'rc2': r_nc.returncode, 'diff_bytes': cap_diff})

    # Last frame 2499 (>600 cap) renders exact frame size
    r_last = raw_range(scene, 2499, 2500, extra_args=['--asset-root', str(root)], stack_kb=8192, timeout=120)
    record('frame 2499 (duration 2500 >600 cap) renders exact bytes', r_last.returncode == 0 and len(r_last.stdout) == fb,
           {'rc': r_last.returncode, 'bytes': len(r_last.stdout)})

    # Audio mode with >4 external WAV files, fps=120 (>60), duration=2500 (>600) -> exact sample count & volumedetect
    ar = run_with_stack([str(BIN), '--asset-root', str(root)],
                        input_bytes=('RENDER audio\n' + scene).encode(), cwd='/home/antigravity', stack_kb=8192, timeout=180)
    spf = 44100 // 120
    expected_bytes = 44 + spf * 2500 * 4
    wav_path = out_dir / 'stress_audio.wav'
    wav_path.write_bytes(ar.stdout)
    vd = subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-i', str(wav_path), '-af', 'volumedetect', '-f', 'null', '-'],
                        capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    m_mean = re.search(r'mean_volume:\s*([-\d.]+) dB', vd.stderr)
    m_max = re.search(r'max_volume:\s*([-\d.]+) dB', vd.stderr)
    mean_db = float(m_mean.group(1)) if m_mean else -999
    max_db = float(m_max.group(1)) if m_max else -999
    record('audio >4 WAV files + 30 synth + 120fps + 2500f duration mixes non-silent with exact byte count',
           ar.returncode == 0 and len(ar.stdout) == expected_bytes and max_db > -40.0,
           {'rc': ar.returncode, 'bytes': len(ar.stdout), 'expected_bytes': expected_bytes, 'mean_db': mean_db, 'max_db': max_db,
            'stderr_tail': ar.stderr.decode(errors='replace')[-200:]})

    # External WAV >2 MiB read at offset beyond old 2 MiB boundary via trim_frames
    big_wav = root / 'big_long.wav'
    write_wav(big_wav, 32.0, 330.0, amp=0.5)  # ~2.82 MB stereo? mono: 44100*2*32 = 2.82 MB > 2 MiB
    big_sz = big_wav.stat().st_size
    # trim_frames = 600 frames @ 30fps = 20s into file -> byte offset 20*88200 (stereo mixer) beyond 2 MiB (11.88s)
    s_big = f'CONFIG 320 180 30 900\nBG 0 900 0 0 0 0 0 0\nAUDIO_FILE 0 900 600 100 50 "big_long.wav"\n'
    rb = run_with_stack([str(BIN), '--asset-root', str(root)], input_bytes=('RENDER audio\n' + s_big).encode(),
                        cwd='/home/antigravity', stack_kb=8192, timeout=120)
    bw_out = out_dir / 'big_trimmed.wav'
    bw_out.write_bytes(rb.stdout)
    # Measure volume in second half (t=15s..25s of output -> corresponds to 35..45s? big_wav is 32s; measure first 8s of output -> 20s..28s inside big wav)
    vd2 = subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-t', '8', '-i', str(bw_out), '-af', 'volumedetect', '-f', 'null', '-'],
                         capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    mm = re.search(r'mean_volume:\s*([-\d.]+) dB', vd2.stderr)
    mx = re.search(r'max_volume:\s*([-\d.]+) dB', vd2.stderr)
    mean2 = float(mm.group(1)) if mm else -999
    max2 = float(mx.group(1)) if mx else -999
    record('external WAV >2 MiB (2.82 MB) mixes audio beyond 2 MiB offset via trim (not truncated/silent)',
           rb.returncode == 0 and big_sz > 2_097_152 and max2 > -15.0 and mean2 > -30.0,
           {'big_wav_bytes': big_sz, 'rc': rb.returncode, 'out_bytes': len(rb.stdout), 'mean_db': mean2, 'max_db': max2})


def blur_roughness(buf: bytes, w: int, x0: int, y0: int, x1: int, y1: int) -> float:
    # Mean absolute horizontal channel difference (roughness of vertical stripes)
    total = 0
    cnt = 0
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1 - 1):
            i0 = row + x * 3
            i1 = i0 + 3
            total += abs(buf[i0] - buf[i1]) + abs(buf[i0 + 1] - buf[i1 + 1]) + abs(buf[i0 + 2] - buf[i1 + 2])
            cnt += 3
    return total / max(1, cnt)


def make_striped_scene(w: int, h: int, blur_x: int, blur_y: int, marker_r: tuple[int, int, int]) -> str:
    lines = [f'CONFIG {w} {h} 30 900', f'BG 0 900 20 30 50 40 60 90']
    # Sharp vertical stripes covering both test region and reference region
    sx = blur_x - 200
    ex = blur_x + 1000
    for i, x in enumerate(range(sx, ex, 8)):
        col = 255 if i % 2 == 0 else 0
        lines.append(f'RECT 0 900 {x} {blur_y - 80} 8 {blur_y - 80} 400 400 0 {col} {col} {col} 255 0')
    # Blur layer with large radius (>8 old cap) and position beyond 640x360
    lines.append(f'BLUR 0 900 {blur_x} {blur_y} 256 256 20')
    # Final marker layer to verify layer order preserved
    lines.append(f'RECT 0 900 4 4 4 4 12 12 0 {marker_r[0]} {marker_r[1]} {marker_r[2]} 255 0')
    return '\n'.join(lines) + '\n'


def section_blurgeom(out_dir: Path) -> None:
    # 4K BLUR at (1500, 1200) radius 20
    mk = (201, 77, 33)
    s4k = make_striped_scene(3840, 2160, 1500, 1200, mk)
    r4k = raw_range(s4k, 0, 1, stack_kb=8192, timeout=120)
    fb4 = 3840 * 2160 * 3
    if r4k.returncode == 0 and len(r4k.stdout) == fb4:
        rough_blur = blur_roughness(r4k.stdout, 3840, 1530, 1240, 1720, 1440)
        rough_ref = blur_roughness(r4k.stdout, 3840, 2120, 1240, 2310, 1440)
        mpx = tuple(r4k.stdout[(5 * 3840 + 5) * 3:(5 * 3840 + 5) * 3 + 3])
        png_ok = ppm_to_png(r4k.stdout, 3840, 2160, out_dir / 'p0_4k_blur_frame.png')
    else:
        rough_blur = rough_ref = -1
        mpx = None
        png_ok = False
    record('4K (3840x2160) BLUR at (1500,1200) radius 20 works beyond 640x360 and >8 radius',
           r4k.returncode == 0 and len(r4k.stdout) == fb4 and rough_ref > 20 and rough_blur < 0.3 * rough_ref and mpx == mk and png_ok,
           {'rc': r4k.returncode, 'bytes': len(r4k.stdout), 'blur_roughness': round(rough_blur, 2),
            'sharp_ref_roughness': round(rough_ref, 2), 'marker_px': mpx, 'expected_px': list(mk), 'png_saved': png_ok,
            'stderr': r4k.stderr.decode(errors='replace')[-200:]})

    # Portrait 1080x1920 with BLUR at (100, 1300) (y > 720) -> not crushed to 1080x720
    s9 = make_striped_scene(1080, 1920, 100, 1300, (33, 222, 111))
    # Adjust reference region inside portrait width (blur_x+1000 = 1100 > 1080) -> compute custom stripe reference
    s9 = s9.replace('range(sx, ex, 8)', 'range(sx, ex, 8)')  # ex capped inside loop below
    lines = [l for l in s9.splitlines() if not (l.startswith('RECT ') and '400 400' in l)]
    sx, ex = 40, 1040
    for i, x in enumerate(range(sx, ex, 8)):
        col = 255 if i % 2 == 0 else 0
        lines.insert(2 + i, f'RECT 0 900 {x} 1220 8 1220 560 560 0 {col} {col} {col} 255 0')
    s9 = '\n'.join(lines) + '\n'
    r9 = raw_range(s9, 0, 1, stack_kb=8192, timeout=120)
    fb9 = 1080 * 1920 * 3
    if r9.returncode == 0 and len(r9.stdout) == fb9:
        rb9 = blur_roughness(r9.stdout, 1080, 120, 1320, 330, 1500)
        rr9 = blur_roughness(r9.stdout, 1080, 500, 1320, 710, 1500)
        mpx9 = tuple(r9.stdout[(5 * 1080 + 5) * 3:(5 * 1080 + 5) * 3 + 3])
        png9 = ppm_to_png(r9.stdout, 1080, 1920, out_dir / 'p0_1080x1920_blur_frame.png')
    else:
        rb9 = rr9 = -1
        mpx9 = None
        png9 = False
    record('portrait 1080x1920 uncrushed + BLUR at y=1300 works',
           r9.returncode == 0 and len(r9.stdout) == fb9 and rr9 > 20 and rb9 < 0.3 * rr9 and mpx9 == (33, 222, 111) and png9,
           {'rc': r9.returncode, 'bytes': len(r9.stdout), 'blur_roughness': round(rb9, 2), 'ref_roughness': round(rr9, 2),
            'marker_px': mpx9, 'png_saved': png9, 'stderr': r9.stderr.decode(errors='replace')[-200:]})

    # Star points >8 unclamped
    bg = 'CONFIG 800 600 30 900\nBG 0 900 5 5 10 5 5 10\n'
    def star_sha(pts: int) -> str:
        r = raw_range(bg + f'STAR 0 900 400 300 180 90 {pts} 3 220 180 40 255\n', 0, 1, stack_kb=8192, timeout=60)
        return hashlib.sha256(r.stdout).hexdigest() if r.returncode == 0 else f'ERR{r.returncode}'
    s8 = star_sha(8)
    s9p = star_sha(9)
    s24 = star_sha(24)
    record('STAR points cap removed (8 != 9 != 24 point stars produce distinct renders)',
           len({s8, s9p, s24}) == 3 and not s8.startswith('ERR') and not s24.startswith('ERR'),
           {'sha8': s8[:12], 'sha9': s9p[:12], 'sha24': s24[:12]})


def stream_full_900(w: int, h: int, scene: str, out_mp4: Path, label: str) -> dict:
    """Render all 900 frames with 4 parallel ELF workers under ulimit -s 8192, streaming raw frames
    via per-worker reader threads (bounded queues, true 4-core parallelism) into ffmpeg (0 raw RGB24 on disk)."""
    import queue
    import threading
    fb = w * h * 3
    bounds = [(0, 225), (225, 450), (450, 675), (675, 900)]
    script = 'ulimit -s 8192; test "$(ulimit -s)" = "8192" || exit 97; exec "$@"'
    procs = []
    qs: list[queue.Queue] = []
    errs: list[bytes] = []
    t0 = time.perf_counter()

    for (s0, e0) in bounds:
        p = subprocess.Popen(['bash', '-c', script, 'p0s900', str(BIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd='/home/antigravity')
        data = f'RENDER raw {s0} {e0}\n{scene}'.encode('utf-8')
        p.stdin.write(data)
        p.stdin.close()
        procs.append(p)

    def reader(proc, q, err_list, idx):
        n_expected = bounds[idx][1] - bounds[idx][0]
        got = 0
        errb = b''
        try:
            while True:
                chunk = bytearray()
                while len(chunk) < fb:
                    piece = proc.stdout.read(fb - len(chunk))
                    if not piece:
                        break
                    chunk.extend(piece)
                if len(chunk) != fb:
                    q.put(None)
                    break
                q.put(bytes(chunk))
                got += 1
                if got >= n_expected:
                    q.put(None)
                    break
        except Exception:
            q.put(None)
        finally:
            # Drain remaining stdout so worker never blocks and close pipes
            try:
                while proc.stdout.read(65536):
                    pass
            except Exception:
                pass
            try:
                errb = proc.stderr.read()
            except Exception:
                pass
            err_list[idx] = errb

    for idx, proc in enumerate(procs):
        q = queue.Queue(maxsize=3)
        qs.append(q)
        errs.append(b'')
    threads = [threading.Thread(target=reader, args=(procs[i], qs[i], errs, i), daemon=True) for i in range(4)]
    for t in threads:
        t.start()

    ff = subprocess.Popen(
        ['ffmpeg', '-nostdin', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
         '-video_size', f'{w}x{h}', '-framerate', '30', '-i', 'pipe:0',
         '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '22', '-pix_fmt', 'yuv420p', '-threads', '2', str(out_mp4)],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    hsh = hashlib.sha256()
    total_bytes = 0
    ff_rc = -1
    write_err = ''
    try:
        for f in range(900):
            chunk = qs[f // 225].get(timeout=900)
            if chunk is None:
                raise RuntimeError(f'worker {f // 225} ended early at global frame {f}')
            hsh.update(chunk)
            total_bytes += len(chunk)
            ff.stdin.write(chunk)
        ff.stdin.close()
        ff_rc = ff.wait(timeout=300)
    except Exception as e:
        write_err = str(e)
        try:
            ff.kill()
        except Exception:
            pass
    finally:
        for t in threads:
            t.join(timeout=120)
        for p in procs:
            try:
                p.kill()
            except Exception:
                pass

    worker_results = []
    all_rc0 = True
    for i, p in enumerate(procs):
        rc = p.wait(timeout=60)
        errs_json = parse_json_errors(errs[i])
        if rc != 0 or errs_json:
            all_rc0 = False
        worker_results.append({'worker': i, 'rc': rc, 'json_errors': errs_json[:2], 'stderr_tail': errs[i].decode(errors='replace')[-200:]})
    dt = time.perf_counter() - t0

    probe = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-count_frames', '-show_entries',
         'stream=width,height,nb_read_frames,r_frame_rate', '-of', 'json', str(out_mp4)],
        capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
    )
    pjson = json.loads(probe.stdout or '{}')
    streams = pjson.get('streams', [])
    st0 = streams[0] if streams else {}
    ok = (all_rc0 and ff_rc == 0 and not write_err and total_bytes == 900 * fb and st0.get('width') == w
          and st0.get('height') == h and int(st0.get('nb_read_frames', 0)) == 900)
    return {
        'label': label,
        'ok': ok,
        'wall_s': round(dt, 2),
        'render_fps': round(900.0 / max(dt, 0.001), 2),
        'total_raw_bytes_streamed': total_bytes,
        'raw_sha256': hsh.hexdigest(),
        'ff_rc': ff_rc,
        'write_err': write_err,
        'workers': worker_results,
        'ffprobe': st0,
    }


def section_scale900(out_dir: Path) -> None:
    # Build 300-layer scenes with BLUR at (1500, 1200) and marker layer 300
    def make_300_scene(w: int, h: int, tag: str) -> str:
        lines = [f'CONFIG {w} {h} 30 900', f'BG 0 900 12 24 48 36 72 110']
        # 297 diverse layers (rects, circles, blur at (1500,1200), stars, noise) = total layers with BG + marker -> 300
        lines.append('BLUR 0 900 1500 1200 300 300 18')
        lines.append('STAR 0 900 600 600 120 60 20 5 200 80 40 220')
        lines.append('CIRCLE 0 900 400 400 700 700 60 120 40 180 220 200 1')
        # Now 4 layers; add 295 more RECTs -> 299; then final marker = 300 layers
        for i in range(295):
            x = (i * 37) % max(16, w - 80)
            y = (i * 53) % max(16, h - 80)
            lines.append(f'RECT 0 900 {x} {y} {x} {y} 28 20 4 {40 + (i % 200)} {80 + (i % 150)} {120 + (i % 120)} 160 0')
        # Final (300th) layer: opaque marker rect at (20,20)-(40,40) exact color
        mr = (15, 240, 90) if w == 1080 else (240, 40, 200)
        lines.append(f'RECT 0 900 20 20 20 20 20 20 0 {mr[0]} {mr[1]} {mr[2]} 255 0')
        assert len([l for l in lines if not l.startswith('CONFIG') and not l.startswith('#')]) == 300
        return '\n'.join(lines) + '\n', mr

    # First verify frame 899 parses & renders correctly with 300th layer marker pixel intact
    for w, h, tag in [(1080, 1920, '1080x1920'), (3840, 2160, '3840x2160')]:
        sc, mr = make_300_scene(w, h, tag)
        r_last = raw_range(sc, 899, 900, stack_kb=8192, timeout=120)
        fb = w * h * 3
        mpx = tuple(r_last.stdout[(30 * w + 30) * 3:(30 * w + 30) * 3 + 3]) if len(r_last.stdout) >= (30 * w + 31) * 3 else None
        record(f'{tag} 300-layer scene frame 899 (duration 900) renders exact dims & layer-300 marker',
               r_last.returncode == 0 and len(r_last.stdout) == fb and mpx == mr,
               {'rc': r_last.returncode, 'bytes': len(r_last.stdout), 'marker_px': mpx, 'expected_marker': mr,
                'stderr': r_last.stderr.decode(errors='replace')[-200:]})

    t1 = stream_full_900(1080, 1920, make_300_scene(1080, 1920, 'p')[0], out_dir / 'p0_1080x1920_900f.mp4', '1080x1920_900f')
    record('full 900-frame 1080x1920 render under ulimit -s 8192 (streamed, 0 raw disk)', t1['ok'], t1)
    t2 = stream_full_900(3840, 2160, make_300_scene(3840, 2160, 'p')[0], out_dir / 'p0_3840x2160_900f.mp4', '3840x2160_900f')
    record('full 900-frame 3840x2160 (4K) render under ulimit -s 8192 (streamed, 0 raw disk)', t2['ok'], t2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sections', default='build,cold,regress,security,diag,unbounded,blurgeom')
    ap.add_argument('--out', default='/tmp/p0_acceptance_out')
    ap.add_argument('--report', default='')
    a = ap.parse_args()
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    secs = [s.strip() for s in a.sections.split(',') if s.strip()]
    t0 = time.time()
    for s in secs:
        print(f'\n=== SECTION {s} ===', flush=True)
        if s == 'build':
            section_build()
        elif s == 'cold':
            section_cold(out_dir)
        elif s == 'regress':
            section_regress(out_dir)
        elif s == 'security':
            section_security(out_dir)
        elif s == 'diag':
            section_diag(out_dir)
        elif s == 'unbounded':
            section_unbounded(out_dir)
        elif s == 'blurgeom':
            section_blurgeom(out_dir)
        elif s == 'scale900':
            section_scale900(out_dir)
    failed = [r for r in RESULTS if not r['ok']]
    summary = {'total': len(RESULTS), 'passed': len(RESULTS) - len(failed), 'failed': len(failed), 'elapsed_s': round(time.time() - t0, 1),
               'sections': secs, 'results': RESULTS}
    rp = Path(a.report) if a.report else out_dir / f'report_{"_".join(secs)}.json'
    rp.write_text(json.dumps(summary, indent=2) + '\n')
    print(f'\n=== SUMMARY: {summary["passed"]}/{summary["total"]} passed, {failed.__len__()} failed in {summary["elapsed_s"]}s -> {rp} ===')
    return 0 if not failed else 1


if __name__ == '__main__':
    raise SystemExit(main())
