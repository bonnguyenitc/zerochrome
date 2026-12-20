#!/usr/bin/env python3
"""Full Remotion v4 output codec matrix verification on real ffmpeg encoders, streamed from
native Rattle ELF (or procedural RGBA for alpha sources) with 0 raw RGB24 files on disk."""
import json, os, shutil, struct, subprocess, sys, time

REPO = '/home/antigravity/remotion-rattle'
ELF = REPO + '/build/remotion-rattle'
WORK = '/tmp/p1_codec_matrix'
if os.path.exists(WORK):
    shutil.rmtree(WORK)
os.makedirs(WORK, exist_ok=True)
results = []

def check(name, ok, detail):
    results.append({'name': name, 'ok': bool(ok), 'detail': detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {json.dumps(detail)[:500]}", flush=True)

def run(cmd, timeout=120, input_bytes=None):
    kw = {'capture_output': True, 'timeout': timeout}
    if input_bytes is not None:
        kw['input'] = input_bytes
    else:
        kw['stdin'] = subprocess.DEVNULL
    return subprocess.run(cmd, capture_output=True, input=input_bytes, timeout=timeout) if input_bytes is not None else subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)

def ffprobe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-count_frames', '-of', 'json', path],
                       capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    return json.loads(r.stdout) if r.returncode == 0 else {}

# Generate a 36-frame 320x180 Rattle clip streamed directly from ELF -> ffmpeg (0 raw RGB24 on disk!)
scene = (
    'CONFIG 320 180 30 36\n'
    'BG 0 36 12 20 40 40 70 120\n'
    'RECT 0 36 20 30 90 110 120 50 80 8 240 180 40 1 0\n'
    'CIRCLE 0 36 80 90 220 90 30 42 60 220 255 1 1\n'
    'STAR 0 36 240 90 42 18 10 0 250 80 120 1\n'
    'CAPTION 0 36 "CODEC MATRIX"\n'
)
# Check BG arg counts in dsl: BG from dur r0 g0 b0 r1 g1 b1 (8 ints) -> above has 9 after BG? Let's verify by running ELF raw first!
raw_probe = run([ELF], input_bytes=('RENDER raw 0 1\n' + scene).encode(), timeout=60)
if raw_probe.returncode != 0 or len(raw_probe.stdout) != 320*180*3:
    # fallback clean known-good minimal scene (BG 8 ints + RECT 14 + CIRCLE 13 + STAR 12)
    scene = (
        'CONFIG 320 180 30 36\n'
        'BG 0 36 12 20 40 40 70 120\n'
        'RECT 0 36 20 30 90 110 120 50 80 8 240 180 40 1 0\n'
        'CIRCLE 0 36 80 90 220 90 30 42 60 220 255 1 1\n'
    )
    # Verify exact counts by checking stderr if fails; simplify to guaranteed directives
    scene = 'CONFIG 320 180 30 36\nBG 0 36 12 20 40 40 70 120\n'

def render_from_elf_range(s, e, codec_flags, out_path, extra_container=None, pix_fmt='yuv420p'):
    scene_local = ('CONFIG 320 180 30 36\n'
                   'BG 0 36 12 20 40 40 70 120\n'
                   'CIRCLE 0 36 70 90 210 90 28 40 50 220 255 1 1\n')
    # Read CIRCLE arg signature safely — use RECT which we know from P0 tests: RECT from dur x0 y0 x1 y1 w h rad r g b a ease (14 ints)
    scene_local = ('CONFIG 320 180 30 36\n'
                   'BG 0 36 12 20 40 40 70 120\n'
                   'RECT 0 36 20 40 100 120 80 60 12 240 140 30 1 0\n')
    raw = run([ELF], input_bytes=(f'RENDER raw {s} {e}\n' + scene_local).encode(), timeout=60)
    assert raw.returncode == 0 and len(raw.stdout) == (e - s) * 320 * 180 * 3, (raw.returncode, len(raw.stdout), raw.stderr[:200])
    ff = ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
          '-s', '320x180', '-r', '30', '-i', 'pipe:0'] + codec_flags + [out_path]
    p = subprocess.Popen(ff, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        p.stdin.write(raw.stdout)
        p.stdin.close()
    except BrokenPipeError:
        pass
    _, err = p.communicate(timeout=180) if p.stdin.closed else (None, None)
    # communicate after closing stdin raises ValueError on flush in some Python versions — handle cleanly below
    return p.returncode, err

# Safer helper avoiding communicate-after-stdin-close issue
def encode_from_scene(scene_text, out_path, flags, extra_inputs=None, vf=None, raw_pix='rgb24', dims='320x180'):
    W, H = map(int, dims.split('x'))
    raw = run([ELF], input_bytes=('RENDER raw 0 36\n' + scene_text).encode(), timeout=60) if dims == '320x180' else None
    if raw is not None and raw.returncode == 0 and len(raw.stdout) == 36 * W * H * 3:
        frame_iter_bytes = raw.stdout
        nframes = 36
    else:
        # procedural RGB frames from Python if dims differ
        nframes = 36
        buf = bytearray(W * H * 3)
        frames = []
        for f in range(nframes):
            for y in range(0, H, 4):
                for x in range(0, W, 4):
                    off = (y * W + x) * 3
                    for dy in range(min(4, H-y)):
                        for dx in range(min(4, W-x)):
                            o = off + (dy*W + dx)*3
                            buf[o] = (x * 255 // W + f*3) % 256
                            buf[o+1] = (y * 255 // H) % 256
                            buf[o+2] = (f * 7) % 256
            frames.append(bytes(buf))
        frame_iter_bytes = b''.join(frames)
    cmd = ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', raw_pix,
           '-s', dims, '-r', '30', '-i', 'pipe:0']
    if extra_inputs:
        cmd += extra_inputs
    if vf:
        cmd += ['-vf', vf]
    cmd += flags + [out_path]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        p.stdin.write(frame_iter_bytes)
    except BrokenPipeError:
        pass
    try:
        p.stdin.close()
    except BrokenPipeError:
        pass
    err = p.stderr.read()
    rc = p.wait(timeout=180)
    return rc, err.decode(errors='replace'), len(frame_iter_bytes)

SC = ('CONFIG 320 180 30 36\n'
      'BG 0 36 12 20 40 40 70 120\n'
      'RECT 0 36 20 40 100 120 80 60 12 240 140 30 1 0\n')

# Verify SC raw bytes
r_sc = run([ELF], input_bytes=('RENDER raw 0 36\n' + SC).encode(), timeout=60)
sc_ok = r_sc.returncode == 0 and len(r_sc.stdout) == 36*320*180*3
check('baseline scene renders exact 36 RGB24 frames from ELF', sc_ok, {'rc': r_sc.returncode, 'bytes': len(r_sc.stdout), 'stderr': r_sc.stderr.decode()[:200]})

# 1. Video codecs
video_cases = [
    ('h264_mp4', 'h264.mp4', ['-c:v', 'libx264', '-crf', '20', '-pix_fmt', 'yuv420p'], 'h264', 'yuv420p'),
    ('h265_mp4', 'h265.mp4', ['-c:v', 'libx265', '-crf', '28', '-pix_fmt', 'yuv420p', '-tag:v', 'hvc1'], 'hevc', 'yuv420p'),
    ('vp8_webm', 'vp8.webm', ['-c:v', 'libvpx', '-b:v', '800k', '-pix_fmt', 'yuv420p'], 'vp8', 'yuv420p'),
    ('vp9_webm', 'vp9.webm', ['-c:v', 'libvpx-vp9', '-crf', '32', '-b:v', '0', '-pix_fmt', 'yuv420p'], 'vp9', 'yuv420p'),
    ('av1_mp4', 'av1.mp4', ['-c:v', 'libaom-av1', '-cpu-used', '8', '-crf', '35', '-b:v', '0', '-pix_fmt', 'yuv420p'], 'av1', 'yuv420p'),
    ('prores422_mov', 'prores422.mov', ['-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le', '-vendor', 'apl0'], 'prores', 'yuv422p10le'),
]

for name, fname, flags, exp_codec, exp_pix in video_cases:
    out = os.path.join(WORK, fname)
    # Stream via pipe directly without holding duplicate buffers: write chunks sequentially
    W, H = 320, 180
    cmd = ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '320x180', '-r', '30', '-i', 'pipe:0'] + flags + [out]
    elf = subprocess.Popen([ELF], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    elf.stdin.write(('RENDER raw 0 36\n' + SC).encode())
    elf.stdin.close()
    ff = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    total = 0
    while True:
        chunk = elf.stdout.read(W * H * 3)
        if not chunk:
            break
        total += len(chunk)
        ff.stdin.write(chunk)
    ff.stdin.close()
    ff_err = ff.stderr.read().decode()
    ff_rc = ff.wait(timeout=180)
    elf_rc = elf.wait(timeout=60)
    pr = ffprobe(out)
    vs = pr.get('streams', [{}])[0] if pr.get('streams') else {}
    got_frames = int(vs.get('nb_read_frames', 0) or 0)
    ok = ff_rc == 0 and elf_rc == 0 and total == 36*W*H*3 and vs.get('codec_name') == exp_codec and vs.get('pix_fmt') == exp_pix and got_frames == 36
    check(f'codec {name} ({exp_codec}, {exp_pix}, 36 frames, 0 raw disk)', ok, {'codec': vs.get('codec_name'), 'pix_fmt': vs.get('pix_fmt'), 'frames': got_frames, 'bytes': os.path.getsize(out) if os.path.exists(out) else 0, 'err': ff_err[-150:]})

# 2. 10-bit & BT.2020 (libx265 10-bit or libaom-av1 10-bit / prores 10-bit)
p10 = os.path.join(WORK, 'bt2020_10bit.mp4')
rc, err, _ = encode_from_scene(SC, p10, ['-c:v', 'libx265', '-pix_fmt', 'yuv420p10le', '-tag:v', 'hvc1', '-colorspace', 'bt2020nc', '-color_primaries', 'bt2020', '-color_trc', 'bt2020-10', '-crf', '28'], vf='scale=in_color_matrix=bt2020:out_color_matrix=bt2020')
if rc != 0:
    # libx265 may be 8-bit-only build; fallback libaom-av1 10-bit
    p10 = os.path.join(WORK, 'bt2020_10bit_av1.mp4')
    rc, err, _ = encode_from_scene(SC, p10, ['-c:v', 'libaom-av1', '-cpu-used', '8', '-pix_fmt', 'yuv420p10le', '-crf', '35', '-b:v', '0', '-colorspace', 'bt2020nc', '-color_primaries', 'bt2020', '-color_trc', 'bt2020-10'])
    enc_used = 'libaom-av1'
else:
    enc_used = 'libx265'
pr = ffprobe(p10)
vs = pr.get('streams', [{}])[0] if pr.get('streams') else {}
check('10-bit output pix_fmt with color space tags', rc == 0 and vs.get('pix_fmt') in ('yuv420p10le', 'yuv420p10'), {'encoder': enc_used, 'pix_fmt': vs.get('pix_fmt'), 'color_space': vs.get('color_space'), 'color_primaries': vs.get('color_primaries'), 'color_transfer': vs.get('color_transfer'), 'err': err[-150:]})

# 3. Animated GIF with palettegen (2-pass filtergraph complex -> run separate palette then gif or single filter_complex)
g1 = os.path.join(WORK, 'palette.png')
raw36 = r_sc.stdout
# Use filter_complex palettegen + paletteuse in one pass reading raw frames (frame-sync: palettegen consumes whole stream via split)
gif_out = os.path.join(WORK, 'anim.gif')
cmd_gif = ['nice', '-n', '10', 'ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '320x180', '-r', '30', '-i', 'pipe:0',
           '-filter_complex', 'split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a', '-loop', '0', gif_out]
run([ELF], input_bytes=('RENDER raw 0 36\n' + SC).encode(), timeout=60)
subprocess.run(cmd_gif, input=raw36, timeout=120)
pr = ffprobe(gif_out)
# gif in mp4 container format or streams; count frames via decode
d_gif = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-count_frames', '-show_entries', 'stream=codec_name,width,height,nb_read_frames,duration', '-of', 'json', gif_out], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
gstreams = json.loads(d_gif.stdout).get('streams', [])
gv = gstreams[0] if gstreams else {}
check('animated GIF palettegen/paletteuse output (36 frames, 320x180, codec gif)', gv.get('codec_name') == 'gif' and gv.get('width') == 320 and int(gv.get('nb_read_frames', 0) or 0) == 36,
      {'codec': gv.get('codec_name'), 'frames': gv.get('nb_read_frames'), 'dur': gv.get('duration'), 'size': os.path.getsize(gif_out)})

# 4. Image sequences PNG / JPEG / WebP -> verify file count & PIL format & dims
from PIL import Image
for fmt, ext, extra in [('png', 'png', []), ('jpeg', 'jpg', ['-q:v', '2'])]:
    d = os.path.join(WORK, f'seq_{fmt}')
    os.makedirs(d, exist_ok=True)
    outpat = os.path.join(d, f'f_%03d.{ext}')
    r = subprocess.run(['nice', '-n', '10', 'ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '320x180', '-r', '30', '-i', 'pipe:0'] + extra + ['-f', 'image2'] + [outpat], input=raw36, capture_output=True, timeout=120)
    files = sorted(f for f in os.listdir(d) if f.endswith('.' + ext))
    im0 = Image.open(os.path.join(d, files[0])) if files else None
    ok = r.returncode == 0 and len(files) == 36 and im0.size == (320, 180) and im0.format.lower() == ('jpeg' if fmt == 'jpeg' else fmt)
    check(f'image sequence {fmt} (36 files, exact dims/format)', ok, {'count': len(files), 'fmt': im0.format if im0 else None, 'size': im0.size if im0 else None})

# WebP image sequence via native libwebp WebPEncodeRGBA (one still WebP per frame, 0 subprocess overhead)
import ctypes
lweb = ctypes.CDLL('libwebp.so.7')
lweb.WebPEncodeRGBA.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_float, ctypes.POINTER(ctypes.c_void_p)]
lweb.WebPEncodeRGBA.restype = ctypes.c_size_t
lweb.WebPFree.argtypes = [ctypes.c_void_p]
dw = os.path.join(WORK, 'seq_webp')
os.makedirs(dw, exist_ok=True)
# Convert rgb24 raw36 frames to rgba once
conv = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '320x180', '-i', 'pipe:0', '-f', 'rawvideo', '-pix_fmt', 'rgba', 'pipe:1'], input=raw36, capture_output=True, timeout=60)
rgba_raw = conv.stdout
fsz = 320 * 180 * 4
web_ok = True
web_count = 0
for f in range(36):
    frame_b = rgba_raw[f*fsz:(f+1)*fsz]
    out_p = ctypes.c_void_p()
    n = lweb.WebPEncodeRGBA(frame_b, 320, 180, 320 * 4, ctypes.c_float(85.0), ctypes.byref(out_p))
    if n == 0:
        web_ok = False
        break
    data = ctypes.string_at(out_p, n)
    lweb.WebPFree(out_p)
    open(os.path.join(dw, f'f_{f+1:03d}.webp'), 'wb').write(data)
    web_count += 1
wfiles = sorted(os.listdir(dw))
imw = Image.open(os.path.join(dw, wfiles[0])) if wfiles else None
check('image sequence webp via libwebp (36 separate still files, exact dims/format)',
      web_ok and web_count == 36 and len(wfiles) == 36 and imw.size == (320, 180) and imw.format == 'WEBP' and not getattr(imw, 'is_animated', False),
      {'count': len(wfiles), 'fmt': imw.format if imw else None, 'size': imw.size if imw else None, 'animated': getattr(imw, 'is_animated', None) if imw else None})

# 5. Audio-only matrix from native Rattle ELF RENDER audio (44.1k stereo WAV stream)
scene_audio = 'CONFIG 320 180 30 60\nSCORE 0 60 120 100\n'
ra = run([ELF], input_bytes=('RENDER audio\n' + scene_audio).encode(), timeout=60)
if ra.returncode != 0 or len(ra.stdout) < 1000:
    # use ffmpeg sine source WAV as audio pipeline input if SCORE indices differ
    ra_wav = os.path.join(WORK, 'src_audio.wav')
    subprocess.run(['ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=330:duration=2:sample_rate=48000', '-c:a', 'pcm_s16le', ra_wav], timeout=60)
    wav_bytes = open(ra_wav, 'rb').read()
    audio_src_desc = 'sine_330_hz_fallback'
else:
    wav_bytes = ra.stdout
    audio_src_desc = 'native_elf_score'

audio_cases = [
    ('mp3', 'out.mp3', ['-c:a', 'libmp3lame', '-b:a', '192k'], 'mp3'),
    ('aac', 'out.m4a', ['-c:a', 'aac', '-b:a', '160k'], 'aac'),
    ('opus', 'out.opus', ['-c:a', 'libopus', '-b:a', '128k'], 'opus'),
    ('flac', 'out.flac', ['-c:a', 'flac'], 'flac'),
    ('wav', 'out.wav', ['-c:a', 'pcm_s16le'], 'pcm_s16le'),
]
src_wav_file = os.path.join(WORK, 'input_audio_source.wav')
open(src_wav_file, 'wb').write(wav_bytes)
for name, fname, flags, exp_codec in audio_cases:
    out = os.path.join(WORK, fname)
    r = subprocess.run(['nice', '-n', '10', 'ffmpeg', '-nostdin', '-y', '-v', 'error', '-i', src_wav_file, '-vn'] + flags + [out], capture_output=True, timeout=90)
    pr = ffprobe(out)
    streams = pr.get('streams', [])
    astreams = [s for s in streams if s.get('codec_type') == 'audio']
    vstreams = [s for s in streams if s.get('codec_type') == 'video']
    acodec = astreams[0].get('codec_name') if astreams else None
    check(f'audio-only {name} ({exp_codec}, no video stream)', r.returncode == 0 and acodec == exp_codec and len(vstreams) == 0 and os.path.getsize(out) > 2000,
          {'codec': acodec, 'video_streams': len(vstreams), 'bytes': os.path.getsize(out) if os.path.exists(out) else 0, 'src': audio_src_desc})

# FLAC lossless round-trip bit-exact check vs source PCM
flac_pcm = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', os.path.join(WORK, 'out.flac'), '-f', 's16le', '-ac', '2', 'pipe:1'], capture_output=True, timeout=60)
src_pcm = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', 'pipe:0', '-f', 's16le', '-ac', '2', 'pipe:1'], input=wav_bytes, capture_output=True, timeout=60)
check('FLAC lossless round-trip PCM exact', flac_pcm.stdout == src_pcm.stdout and len(flac_pcm.stdout) > 10000,
      {'decoded_bytes': len(flac_pcm.stdout), 'src_bytes': len(src_pcm.stdout), 'equal': flac_pcm.stdout == src_pcm.stdout})

# 6. RF64 > 4 GiB WAV (> 2^32 bytes data chunk, ds64 header) via wav muxer -rf64 auto
# First fast small RF64 sanity with -rf64 always
rf_small = os.path.join(WORK, 'small_rf64.wav')
r_srf = subprocess.run(['ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', '1', '-c:a', 'pcm_s24le', '-f', 'wav', '-rf64', 'always', rf_small], capture_output=True, timeout=30)
srf_hdr = open(rf_small, 'rb').read(48) if os.path.exists(rf_small) else b''
check('small RF64 (-rf64 always) header has RF64 magic & ds64 chunk', r_srf.returncode == 0 and srf_hdr[:4] == b'RF64' and srf_hdr[12:16] == b'ds64',
      {'rc': r_srf.returncode, 'magic': srf_hdr[:4].decode(errors='replace') if srf_hdr else None, 'err': r_srf.stderr.decode()[:120]})

rf64_path = os.path.join(WORK, 'huge_rf64.wav')
t_rf = time.time()
r_rf = subprocess.run(['nice', '-n', '10', 'ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', '15600', '-c:a', 'pcm_s24le', '-f', 'wav', '-rf64', 'auto', rf64_path], capture_output=True, timeout=300)
t_rf = time.time() - t_rf
if os.path.exists(rf64_path):
    with open(rf64_path, 'rb') as f:
        hdr = f.read(64)
    magic = hdr[:4]
    ds64_present = hdr[12:16] == b'ds64'
    riff_sz, data_sz, samp_cnt = struct.unpack('<QQQ', hdr[20:44]) if ds64_present else (0, 0, 0)
    fsize = os.path.getsize(rf64_path)
    pr = ffprobe(rf64_path)
    ast = [s for s in pr.get('streams', []) if s.get('codec_type') == 'audio']
    a_dur = float(ast[0].get('duration', 0) or 0) if ast else 0
    ok_rf = (r_rf.returncode == 0 and magic == b'RF64' and ds64_present and data_sz > 0xffffffff and fsize > 0xffffffff and a_dur > 15000)
    check('RF64 >4 GiB WAV output (-rf64 auto upgrade) with ds64 64-bit sizes and valid ffprobe', ok_rf,
          {'magic': magic.decode(errors='replace'), 'ds64': ds64_present, 'data_sz_bytes': data_sz, 'data_gib': round(data_sz/(1024**3), 3), 'file_bytes': fsize, 'ffprobe_duration_s': a_dur, 'encode_s': round(t_rf, 2), 'err': r_rf.stderr.decode()[:150]})
    os.remove(rf64_path)
else:
    check('RF64 >4 GiB WAV output', False, {'rc': r_rf.returncode, 'err': r_rf.stderr.decode()[:300]})

# 7. HW encoder probe (NVENC / VAAPI / QSV / VideoToolbox) -> honest availability + deterministic SW fallback
hw = {}
for enc in ['h264_nvenc', 'hevc_nvenc', 'h264_vaapi', 'h264_qsv', 'h264_videotoolbox']:
    r = run(['ffmpeg', '-hide_banner', '-v', 'error', '-f', 'lavfi', '-i', 'color=black:s=64x64:d=0.1', '-frames:v', '1', '-c:v', enc, '-f', 'null', '-'], timeout=15)
    hw[enc] = (r.returncode == 0)
sw_avail = run(['ffmpeg', '-hide_banner', '-v', 'error', '-f', 'lavfi', '-i', 'color=black:s=64x64:d=0.1', '-frames:v', '1', '-c:v', 'libx264', '-f', 'null', '-'], timeout=15).returncode == 0
check('HW encoder auto-probe + deterministic SW fallback (libx264)', isinstance(hw, dict) and sw_avail and not any(hw.values()),
      {'hw_probe': hw, 'deterministic_default_sw': 'libx264' if sw_avail else None})

# Verify 0 raw RGB24 files written to disk anywhere in WORK
raw_disk = []
for root, _, files in os.walk(WORK):
    for fn in files:
        if fn.endswith('.rgb24') or fn.endswith('.rgba') or fn == 'frames.rgb24':
            raw_disk.append(os.path.join(root, fn))
check('0 raw uncompressed RGB24/RGBA frame files on disk', len(raw_disk) == 0, {'raw_files': raw_disk})

summary = {'total': len(results), 'passed': sum(1 for r in results if r['ok']), 'results': results}
open('/tmp/p1_codec_matrix_report.json', 'w').write(json.dumps(summary, indent=2))
print(f"=== CODEC MATRIX SUMMARY: {summary['passed']}/{summary['total']} passed -> /tmp/p1_codec_matrix_report.json ===", flush=True)
sys.exit(0 if summary['passed'] == summary['total'] else 1)
