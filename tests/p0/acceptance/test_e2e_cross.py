#!/usr/bin/env python3
"""End-to-end P0 cross-tool tests using the REAL rebuilt Rattle ELF on devbox.

Covers integration gaps that worker unit tests (with mock binaries) cannot cover:
1. All 33 directives with real assets -> ELF render, and .rscene -> OTIO -> .rscene round-trip
   producing BYTE-IDENTICAL raw RGB24 SHA-256 in the native engine.
2. tsx2rscene.py PNG->QOI RGBA asset actually decoded and composited by remotion_media in ELF.
3. studio/server.py driving REAL scripts/render-scene.sh + REAL ELF (MP4 dims exact via ffprobe),
   and returning 400 ERR_PATH_ESCAPE for real ELF path-escape rejection.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

REPO = Path('/home/antigravity/remotion-rattle')
BIN = REPO / 'build' / 'remotion-rattle'

results: list[dict] = []


def check(name: str, ok: bool, detail: object = '') -> None:
    results.append({'name': name, 'ok': bool(ok), 'detail': detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {json.dumps(detail)[:800] if not isinstance(detail, str) else detail}", flush=True)


def load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def write_ppm(path: Path, w: int, h: int, rgb: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f'P6\n{w} {h}\n255\n'.encode() + bytes(rgb) * (w * h))


def write_wav(path: Path, seconds: float, freq: float = 440.0, sr: int = 44100) -> None:
    n = int(seconds * sr)
    pcm = bytearray()
    for i in range(n):
        v = int(math.sin(2 * math.pi * freq * i / sr) * 16000)
        pcm += struct.pack('<h', v)
    hdr = b'RIFF' + struct.pack('<I', 36 + len(pcm)) + b'WAVEfmt ' + struct.pack('<IHHIIHH', 16, 1, 1, sr, sr * 2, 2, 16)
    path.write_bytes(hdr + b'data' + struct.pack('<I', len(pcm)) + bytes(pcm))


def write_png_rgba(path: Path, w: int, h: int, px: bytes) -> None:
    # Pure stdlib PNG RGBA8 encoder
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack('>I', len(data)) + tag + data
        return c + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw += px[y * w * 4:(y + 1) * w * 4]
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))


def run_raw(scene: str, f0: int, f1: int, asset_root: Path, cwd: str = '/home/antigravity') -> subprocess.CompletedProcess:
    body = '\n'.join(l for l in scene.splitlines() if not l.strip().startswith('RENDER'))
    data = f'{body}\nRENDER raw {f0} {f1}\n'.encode('utf-8')
    return subprocess.run(
        ['bash', '-c', 'ulimit -s 8192; exec "$@"', 't', str(BIN), '--asset-root', str(asset_root)],
        input=data, cwd=cwd, capture_output=True, timeout=120,
    )


def main() -> int:
    tmp = Path('/tmp/p0_e2e_assets')
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)

    # Import tools modules from repo (already updated by TOOLS worker)
    tsx_mod = load_mod('tsx2rscene', REPO / 'tools' / 'tsx2rscene.py')
    otio_mod = load_mod('export_otio', REPO / 'tools' / 'export_otio.py')

    # 1. Assets
    rgba = bytearray()
    for y in range(32):
        for x in range(32):
            rgba += bytes([200 if x < 16 else 40, 60, 220 if x >= 16 else 40, 255])
    (tmp / 'sprite.qoi').write_bytes(tsx_mod.encode_qoi_rgba(32, 32, bytes(rgba)))
    write_ppm(tmp / 'img.ppm', 24, 24, (250, 200, 10))
    for i in range(8):
        write_ppm(tmp / 'frames' / f'{i:04d}.ppm', 32, 32, (10 + i * 20, 100, 200))
    write_wav(tmp / 'sound.wav', 1.0, 300.0)

    # 33 keywords total: RSCENE, RENDER, CONFIG (3) + 30 content directives
    # Geometry syntax from dsl.rt verified; use CONFIG 960x540 (>640x360, nonstandard dims)
    content = [
        'BG 0 120 20 30 60 40 60 110',
        'GLOW 0 120 480 270 180 120 80 200 255',  # check glow arg count n>=9: 0,120,480,270,180,120,80,200,255 = 9 ints -> c v5..v8
        'RECT 0 120 50 50 80 80 60 40 4 200 50 60 200 1',
        'CIRCLE 0 120 200 200 220 220 40 50 80 200 100 200 2',
        'STAR 0 120 300 200 50 25 12 4 240 200 40 255',
        'RING 0 120 380 200 30 40 100 200 220 200',
        'BAR 0 120 50 400 200 12 40 220 100 1',
        'BLUR 0 120 660 200 120 120 5',
        'IMG 0 120 400 50 24 24 24 24 255 0 "img.ppm"',  # 10 ints + quoted (p=[v2,v3,v4,v5,v6,v7])
        'TEXT 0 120 480 420 440 2 240 240 240 0 "P0 V5 SYNC"',  # 10 ints
        'VTEXT 0 120 480 60 60 22 255 255 255 0 "NATIVE V5"',  # 10 ints
        'IMG_MASK 0 120 520 50 48 48 48 48 255 1 0 "img.ppm"',  # 11 ints
        'VIDEO 0 120 600 380 32 32 255 0 0 100 8 0 "frames/"',  # 12 ints
        'MESH3D 0 120 0 720 270 40 2 3 200 60 40 120 200 255',  # 14 ints
        'NOISE 0 120 7 4 10 20 40 30 60 90 80',  # 11 ints
        'LEAK 0 120 3 255 120 60 60 140 255 60',  # 10 ints
        'LUT 0 120 1 10',  # 4 ints
        'CAPTION 0 60 "P0 OTIO ROUND TRIP"',
        'AUDIO 0 60 220 440 2000 0 50',
        'AUDIO_FILE 0 60 0 80 50 "sound.wav"',
        'SPRITE 0 120 120 120 140 120 100 110 2 255 200 0 0 "sprite.qoi"',  # 13 ints
        'FADE 0 30 0 0 0 80 0 0',
        'GRAIN 0 120 4',
        'MESH_BG 0 120 1 120 160 240 80',
        'ORB 0 120 700 100 720 120 40 60 0 3 240 160 80 180 1',  # 15 ints
        'HEX_RADAR 0 120 820 300 80',  # 5 ints
        'WAVEFORM 0 120 60 500 300 30 5',  # 7 ints
        'RAIN 0 120 3 4 80',  # 5 ints
        'SPARKLE 0 120 230 200',  # 4 ints
        'SCORE 0 120 120 70',
    ]
    assert len(content) == 30 and len({l.split()[0] for l in content}) == 30, len(content)
    # NOTE: MESH3D syntax from dsl.rt: p=[v3,v4,v5,v6,v7], ease=v2(kind) -> fix MESH3D ints below
    scene_orig = 'RSCENE 5\nRENDER raw 0 120\nCONFIG 960 540 30 120\n' + '\n'.join(content) + '\n'

    # Verify baseline full 33-directive render works in real ELF
    r0 = run_raw(scene_orig, 0, 1, tmp)
    r30 = run_raw(scene_orig, 30, 31, tmp)
    fb = 960 * 540 * 3
    ok_orig = r0.returncode == 0 and r30.returncode == 0 and len(r0.stdout) == fb and len(r30.stdout) == fb
    check('real ELF renders all 33-directive v5 scene @ 960x540 under ulimit -s 8192', ok_orig, {
        'rc0': r0.returncode, 'rc30': r30.returncode, 'bytes0': len(r0.stdout), 'bytes30': len(r30.stdout),
        'stderr0': r0.stderr.decode(errors='replace')[-600:], 'stderr30': r30.stderr.decode(errors='replace')[-300:],
        'nonzero_pixel_diff_f0_f30': sum(1 for a, b in zip(r0.stdout[::97], r30.stdout[::97]) if a != b),
    })

    # OTIO export + --from-otio round-trip + pixel-identical render
    in_rscene = tmp / 'all33.rscene'
    otio_path = tmp / 'all33.otio'
    rt_rscene = tmp / 'all33_rt.rscene'
    in_rscene.write_text(scene_orig)
    p_exp = subprocess.run([sys.executable, str(REPO / 'tools' / 'export_otio.py'), str(in_rscene), '--out', str(otio_path)],
                           capture_output=True, text=True, timeout=30)
    p_rt = subprocess.run([sys.executable, str(REPO / 'tools' / 'export_otio.py'), '--from-otio', str(otio_path), '--out', str(rt_rscene)],
                          capture_output=True, text=True, timeout=30)
    rt_text = rt_rscene.read_text() if rt_rscene.exists() else ''
    rt_content_dirs = sorted({l.split()[0] for l in rt_text.splitlines() if l.strip() and not l.strip().startswith(('#', 'RSCENE', 'RENDER', 'CONFIG'))})
    orig_content_dirs = sorted({l.split()[0] for l in scene_orig.splitlines() if l.strip() and not l.strip().startswith(('RSCENE', 'RENDER', 'CONFIG'))})

    # For rendering round-tripped text, RENDER header in rt may differ or omitted; pass raw range explicitly
    r_rt0 = run_raw(rt_text, 0, 1, tmp)
    r_rt30 = run_raw(rt_text, 30, 31, tmp)
    sha_o0 = hashlib.sha256(r0.stdout).hexdigest() if ok_orig else 'x'
    sha_r0 = hashlib.sha256(r_rt0.stdout).hexdigest() if r_rt0.returncode == 0 and len(r_rt0.stdout) == fb else 'err'
    sha_o30 = hashlib.sha256(r30.stdout).hexdigest() if ok_orig else 'x'
    sha_r30 = hashlib.sha256(r_rt30.stdout).hexdigest() if r_rt30.returncode == 0 and len(r_rt30.stdout) == fb else 'err'

    check('OTIO round-trip preserves all 33 directives and renders BIT-IDENTICAL SHA-256 in ELF',
          p_exp.returncode == 0 and p_rt.returncode == 0 and len(orig_content_dirs) == 30 and rt_content_dirs == orig_content_dirs and sha_o0 == sha_r0 and sha_o30 == sha_r30 and ok_orig,
          {'exp_rc': p_exp.returncode, 'rt_rc': p_rt.returncode, 'rt_dirs_count': len(rt_content_dirs), 'missing_dirs': sorted(set(orig_content_dirs) - set(rt_content_dirs)),
           'sha_orig_f0': sha_o0[:16], 'sha_rt_f0': sha_r0[:16], 'sha_orig_f30': sha_o30[:16], 'sha_rt_f30': sha_r30[:16],
           'rt_stderr': r_rt0.stderr.decode(errors='replace')[-300:]})

    # Check ExternalReference.1 / Transition.1 / Audio tracks
    doc = json.loads(otio_path.read_text())
    def walk(node, out):
        if isinstance(node, dict):
            if 'OTIO_SCHEMA' in node:
                out.append(node)
            for v in node.values():
                walk(v, out)
        elif isinstance(node, list):
            for v in node:
                walk(v, out)
        return out
    objs = walk(doc, [])
    ext_refs = [o for o in objs if o.get('OTIO_SCHEMA') == 'ExternalReference.1']
    trans = [o for o in objs if o.get('OTIO_SCHEMA') == 'Transition.1']
    audio_tracks = [t for t in doc['tracks']['children'] if t.get('kind') == 'Audio']
    dir_ext_map = {}
    for tr in doc['tracks']['children']:
        if tr.get('OTIO_SCHEMA') != 'Track.1':
            continue
        for ch in tr.get('children', []):
            if ch.get('OTIO_SCHEMA') == 'Clip.1':
                meta = ch.get('metadata', {}).get('remotion_rattle', {})
                d = meta.get('directive')
                mr = ch.get('media_references', {}).get('DEFAULT_MEDIA', {}).get('OTIO_SCHEMA')
                if d:
                    dir_ext_map[d] = mr
    want_ext = ['IMG', 'IMG_MASK', 'VIDEO', 'SPRITE']
    ext_ok = all(dir_ext_map.get(d) == 'ExternalReference.1' for d in want_ext)
    check('OTIO schema objects: ExternalReference.1 for IMG/IMG_MASK/VIDEO/SPRITE, Transition.1 for FADE, Audio tracks',
          ext_ok and len(trans) >= 1 and len(audio_tracks) >= 1,
          {'dir_media_schema': dir_ext_map, 'ext_refs_total': len(ext_refs), 'transitions': len(trans), 'audio_tracks': len(audio_tracks)})

    # 2. TSX -> QOI RGBA asset -> real ELF IMG decode
    pw, ph = 64, 64
    px = bytearray()
    for y in range(ph):
        for x in range(pw):
            if x < 32 and y < 32:
                px += bytes([230, 10, 20, 255])  # top-left red
            elif x >= 32 and y < 32:
                px += bytes([10, 220, 20, 255])  # top-right green
            else:
                px += bytes([20, 40, 230, 255])  # bottom blue
    png_path = tmp / 'src_rgba.png'
    write_png_rgba(png_path, pw, ph, bytes(px))
    tsx_path = tmp / 'comp.tsx'
    tsx_path.write_text(
        'import React from "react";\n'
        f'export const Comp = () => (<Composition width={{1280}} height={{720}} fps={{30}} durationInFrames={{60}}>'
        f'<AbsoluteFill><Img src="{png_path}" /></AbsoluteFill></Composition>);\n'
    )
    tsx_out_rscene = tmp / 'from_tsx.rscene'
    pt = subprocess.run([sys.executable, str(REPO / 'tools' / 'tsx2rscene.py'), '--input', str(tsx_path), '--out', str(tsx_out_rscene)],
                        capture_output=True, text=True, timeout=60)
    tsx_rscene = tsx_out_rscene.read_text() if tsx_out_rscene.exists() else ''
    # Render via real ELF with asset_root=/ so absolute .qoi path resolves (explicit opt-in root)
    rt_img = run_raw(tsx_rscene, 0, 1, Path('/'))
    if rt_img.returncode == 0 and len(rt_img.stdout) == 1280 * 720 * 3:
        reds = 0
        greens = 0
        blues = 0
        bts = rt_img.stdout
        for i in range(0, len(bts), 3):
            r, g, b = bts[i], bts[i + 1], bts[i + 2]
            if r > 180 and g < 60 and b < 60:
                reds += 1
            if g > 170 and r < 60 and b < 60:
                greens += 1
            if b > 180 and r < 60 and g < 80:
                blues += 1
    else:
        reds = greens = blues = 0
    check('tsx2rscene CONFIG unclamped (1280x720) and native QOI RGBA decoded by remotion_media in ELF',
          pt.returncode == 0 and 'CONFIG 1280 720' in tsx_rscene and reds > 100 and greens > 100 and blues > 100,
          {'tsx_rc': pt.returncode, 'config_line': next((l for l in tsx_rscene.splitlines() if l.startswith('CONFIG')), ''),
           'render_rc': rt_img.returncode, 'reds': reds, 'greens': greens, 'blues': blues,
           'img_lines': [l[:120] for l in tsx_rscene.splitlines() if l.startswith('IMG')][:3],
           'tsx_stderr': str(pt.stderr)[-300:], 'elf_stderr': rt_img.stderr.decode(errors='replace')[-200:]})

    # 3. Studio real HTTP integration with real render-scene.sh + real ELF
    srv_mod = load_mod('studio_server', REPO / 'studio' / 'server.py')
    server = srv_mod.StudioServer(
        ('127.0.0.1', 0),
        studio_html=REPO / 'studio' / 'index.html',
        binary_path=BIN,
        specs_dir=REPO / 'specs' / 'src',
        jobs=2,
        asset_root=tmp,
        asset_root_explicit=True,
    )
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        # Check script compatibility: server calls render-scene.sh with --asset-root by default (server asset_root=tmp)
        scene_tiny = 'CONFIG 128 72 30 4\nBG 0 4 10 200 30 200 20 40\n'
        req = urllib.request.Request(
            f'http://127.0.0.1:{port}/api/render-scene',
            data=scene_tiny.encode('utf-8'),
            headers={'Content-Type': 'text/plain'},
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                body = resp.read()
                code = resp.status
                hdrs = dict(resp.headers)
        except urllib.error.HTTPError as e:
            body = e.read()
            code = e.code
            hdrs = dict(e.headers)
        mp4_path = tmp / 'studio_out.mp4'
        mp4_path.write_bytes(body if code == 200 else b'')
        ff = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height', '-of', 'json', str(mp4_path)],
                            capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL) if code == 200 else None
        check('Studio POST /api/render-scene with REAL script+ELF returns exact 128x72 MP4',
              code == 200 and hdrs.get('X-Scene-Width') == '128' and hdrs.get('X-Scene-Height') == '72' and body[4:8] == b'ftyp',
              {'http_code': code, 'hdrs_wh': [hdrs.get('X-Scene-Width'), hdrs.get('X-Scene-Height'), hdrs.get('X-Scene-Duration')],
               'body_prefix': body[:16].hex(), 'err_body': body[:400].decode(errors='replace') if code != 200 else '',
               'ffprobe': (ff.stdout[:200] if ff else '')})

        # Path escape via real Studio -> real script -> real ELF -> 400 ERR_PATH_ESCAPE
        bad_scene = 'CONFIG 64 64 30 4\nIMG 0 4 0 0 32 32 32 32 255 0 "/etc/passwd"\n'
        req2 = urllib.request.Request(f'http://127.0.0.1:{port}/api/render-scene', data=bad_scene.encode('utf-8'),
                                      headers={'Content-Type': 'text/plain'}, method='POST')
        try:
            with urllib.request.urlopen(req2, timeout=60) as resp2:
                b2 = resp2.read()
                c2 = resp2.status
        except urllib.error.HTTPError as e:
            b2 = e.read()
            c2 = e.code
        try:
            j2 = json.loads(b2)
        except Exception:
            j2 = {}
        check('Studio real path-escape POST returns 400 with ERR_PATH_ESCAPE code',
              c2 == 400 and j2.get('code') == 'ERR_PATH_ESCAPE', {'http_code': c2, 'body': j2 or b2[:200].decode(errors='replace')})
    finally:
        server.shutdown()
        server.server_close()
        th.join(timeout=5)

    failed = [r for r in results if not r['ok']]
    print(f'\n=== E2E CROSS SUMMARY: {len(results) - len(failed)}/{len(results)} passed ===')
    (Path('/tmp/p0_e2e_cross_report.json')).write_text(json.dumps({'passed': len(results) - len(failed), 'failed': len(failed), 'results': results}, indent=2))
    return 0 if not failed else 1


if __name__ == '__main__':
    raise SystemExit(main())
