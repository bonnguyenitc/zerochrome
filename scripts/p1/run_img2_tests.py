#!/usr/bin/env python3
"""End-to-end acceptance tests for remotion_img2 pure-Rattle kernels.

Covers:
  - JPEG baseline 4:4:4 / 4:2:2 / 4:2:0, grayscale, CMYK, progressive,
    optimized Huffman, restart markers, malformed no-crash, 1080p resolution,
    determinism, and Q16.16 IDCT precision vs float reference.
  - Byte-budgeted LRU AssetCache differential test against a Python reference
    model (200 randomized ops + explicit LRU-vs-FIFO + 8-image working set).
  - Bilinear / bicubic / Lanczos3 resampler shapes, constant-color preservation,
    and alpha-premultiplied halo test.
"""
from __future__ import annotations

import hashlib
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

REPO = Path(__file__).resolve().parents[2]
HARNESS = Path(os.environ.get("IMG2_HARNESS", str(REPO / "build" / "p1" / "img2_harness")))
SKIP_1080 = "--skip-1080p" in sys.argv


def run_harness(mode: str, data: bytes, timeout: float = 60.0):
    if not HARNESS.exists():
        raise SystemExit(f"harness binary missing: {HARNESS}")
    cmd = ["bash", "-c", 'ulimit -s 8192; exec "$1" "$2"', "_", str(HARNESS), mode]
    t0 = time.time()
    p = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout)
    return p.returncode, p.stdout, p.stderr, time.time() - t0


def results(passed, failed, name):
    print(f"[{'PASS' if passed else 'FAIL'}] {name}")


def rgba_array(raw: bytes) -> np.ndarray:
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, 4)


def rgb_metrics(a: np.ndarray, b: np.ndarray):
    a_rgb = a[:, :3].astype(np.float64)
    b_rgb = b[:, :3].astype(np.float64)
    diff = np.abs(a_rgb - b_rgb)
    mse = float(np.mean((a_rgb - b_rgb) ** 2))
    psnr = 99.0 if mse == 0 else 10.0 * math.log10(255.0 * 255.0 / mse)
    return psnr, float(diff.mean()), float(diff.max())


def make_pattern(w: int, h: int, seed: int = 0) -> Image.Image:
    yy, xx = np.mgrid[0:h, 0:w]
    r = (xx * 255 // max(1, w - 1)).astype(np.uint8)
    g = (yy * 255 // max(1, h - 1)).astype(np.uint8)
    b = ((xx + yy) * 255 // max(1, w + h - 2)).astype(np.uint8)
    block = (((xx // 17 + yy // 13 + seed) % 5) == 0)
    r[block] = 255; g[block] = 0; b[block] = 0
    stripe = (((xx // 23 + seed) % 7) == 0)
    r[stripe] = 0; g[stripe] = 0; b[stripe] = 255
    row = (((yy // 11 + seed) % 6) == 0)
    r[row] = 0; g[row] = 255; b[row] = 0
    arr = np.stack([r, g, b], axis=-1)
    im = Image.fromarray(arr, "RGB")
    dr = ImageDraw.Draw(im)
    dr.rectangle([w // 4, h // 4, w // 2, h // 2], fill=(255, 255, 0))
    if w >= 64 and h >= 32:
        dr.text((5, 5), "JPEG test 123", fill=(255, 255, 255))
    return im


def harness_jpeg(data: bytes, timeout: float = 60.0):
    rc, out, err, elapsed = run_harness("jpeg", data, timeout=timeout)
    if rc != 0:
        return {"rc": rc, "err": err.decode(errors="replace"), "elapsed": elapsed, "magic": None,
                "out": out, "header": None, "rgba": None}
    if len(out) < 20:
        return {"rc": rc, "err": err.decode(errors="replace"), "elapsed": elapsed, "magic": None,
                "out": out, "header": None, "rgba": None}
    magic, w, h, comps, e = struct.unpack("<4sIIII", out[:20])
    rgba = out[20:]
    return {"rc": rc, "err": err.decode(errors="replace"), "elapsed": elapsed, "magic": magic,
            "out": out, "header": (w, h, comps, e), "rgba": rgba}


def check_jpeg_against_pil(path: Path, mode: str, mae_limit=None, psnr_limit=None,
                           max_limit=None, timeout=60.0, extra=None):
    data = path.read_bytes()
    res = harness_jpeg(data, timeout=timeout)
    assert res["magic"] == b"JPG0", f"{path.name}: decode failed: {res}"
    w, h, comps, err = res["header"]
    pil = Image.open(path).convert("RGBA")
    assert pil.size == (w, h), f"{path.name}: size {pil.size} != {(w, h)}"
    assert err == 0
    assert len(res["rgba"]) == w * h * 4, f"{path.name}: bad RGBA length"
    ours = rgba_array(res["rgba"])
    ref = np.frombuffer(pil.tobytes(), dtype=np.uint8).reshape(-1, 4)
    psnr, mae, mx = rgb_metrics(ours, ref)
    assert np.all(ours[:, 3] == 255), f"{path.name}: alpha not 255"
    if mae_limit is not None:
        assert mae < mae_limit, f"{path.name}: MAE {mae:.4f} >= {mae_limit}"
    if psnr_limit is not None:
        assert psnr >= psnr_limit, f"{path.name}: PSNR {psnr:.2f} < {psnr_limit}"
    if max_limit is not None:
        assert mx <= max_limit, f"{path.name}: max diff {mx} > {max_limit}"
    if extra:
        extra(ours, ref, res)
    print(f"  {path.name}: {w}x{h} PSNR={psnr:.2f} dB MAE={mae:.4f} MAX={int(mx)}")
    return psnr, mae, mx, res


def test_jpeg(work: Path):
    print("== JPEG pure-Rattle decode ==")
    im = make_pattern(128, 96, 1)
    im2 = make_pattern(200, 140, 2)
    im_odd = make_pattern(201, 141, 3)

    cases = []
    for q in (75, 92, 100):
        p = work / f"base444_q{q}.jpg"
        im.save(p, "JPEG", quality=q, subsampling=0)
        cases.append((p, dict(mae_limit=1.0, max_limit=4)))
    p_odd = work / "base444_odd.jpg"
    im2.save(p_odd, "JPEG", quality=92, subsampling=0)
    cases.append((p_odd, dict(mae_limit=1.0, max_limit=4)))
    p_odd2 = work / "base444_201x141.jpg"
    im_odd.save(p_odd2, "JPEG", quality=90, subsampling=0)
    cases.append((p_odd2, dict(mae_limit=1.0, max_limit=4)))

    for ss, tag in ((1, "422"), (2, "420")):
        for q in (75, 92):
            p = work / f"base{tag}_q{q}.jpg"
            im.save(p, "JPEG", quality=q, subsampling=ss)
            cases.append((p, dict(psnr_limit=35.0, mae_limit=3.0)))
    p_gray = work / "gray.jpg"
    im.convert("L").save(p_gray, "JPEG", quality=88)

    def gray_check(ours, ref, res):
        assert np.array_equal(ours[:, 0], ours[:, 1]) and np.array_equal(ours[:, 1], ours[:, 2]), "gray not neutral"
    cases.append((p_gray, dict(psnr_limit=35.0, mae_limit=3.0, extra=gray_check)))

    for q in (85, 95):
        for ss in (0, 2):
            p = work / f"prog_q{q}_s{ss}.jpg"
            im.save(p, "JPEG", quality=q, subsampling=ss, progressive=True)
            cases.append((p, dict(psnr_limit=35.0, mae_limit=3.0)))
    p_podd = work / "prog_odd_s0.jpg"
    im2.save(p_podd, "JPEG", quality=88, subsampling=0, progressive=True)
    cases.append((p_podd, dict(psnr_limit=35.0, mae_limit=3.0)))
    p_podd420 = work / "prog_odd_s2.jpg"
    im2.save(p_podd420, "JPEG", quality=88, subsampling=2, progressive=True)
    cases.append((p_podd420, dict(psnr_limit=35.0, mae_limit=3.0)))

    p_opt = work / "opt.jpg"
    im.save(p_opt, "JPEG", quality=85, optimize=True, subsampling=0)
    cases.append((p_opt, dict(psnr_limit=35.0, mae_limit=3.0)))
    p_rst = work / "rst444.jpg"
    im.save(p_rst, "JPEG", quality=85, restart_marker_blocks=2, subsampling=0)
    cases.append((p_rst, dict(mae_limit=1.0, max_limit=4)))
    p_rst420 = work / "rst420.jpg"
    im2.save(p_rst420, "JPEG", quality=85, restart_marker_blocks=2, subsampling=2)
    cases.append((p_rst420, dict(psnr_limit=35.0, mae_limit=3.0)))

    p_cmyk = work / "cmyk.jpg"
    make_pattern(96, 72, 3).convert("CMYK").save(p_cmyk, "JPEG", quality=90)
    cases.append((p_cmyk, dict(psnr_limit=35.0, mae_limit=3.0)))
    p_cmykp = work / "cmyk_prog.jpg"
    make_pattern(96, 72, 3).convert("CMYK").save(p_cmykp, "JPEG", quality=90, progressive=True)
    cases.append((p_cmykp, dict(psnr_limit=35.0, mae_limit=3.0)))

    best = {}
    for p, kw in cases:
        stats = check_jpeg_against_pil(p, p.name, **kw)
        best[p.name] = stats

    # Determinism: two runs produce identical stdout SHA-256.
    p_det = work / "base444_q92.jpg"
    out1 = harness_jpeg(p_det.read_bytes(), timeout=60.0)["out"]
    out2 = harness_jpeg(p_det.read_bytes(), timeout=60.0)["out"]
    assert hashlib.sha256(out1).hexdigest() == hashlib.sha256(out2).hexdigest()
    print(f"  determinism: sha256={hashlib.sha256(out1).hexdigest()}")

    # ffmpeg mjpeg cross-check.
    ff = subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(p_det), "-f", "rawvideo",
         "-pix_fmt", "rgba", "pipe:1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert ff.returncode == 0, ff.stderr.decode()
    ours = rgba_array(harness_jpeg(p_det.read_bytes())["rgba"])
    ffv = np.frombuffer(ff.stdout, dtype=np.uint8).reshape(-1, 4)
    assert ffv.shape == ours.shape
    psnr_ff, mae_ff, mx_ff = rgb_metrics(ours, ffv)
    assert psnr_ff > 35.0 and mae_ff < 3.0, f"ffmpeg mjpeg cross-check failed: PSNR={psnr_ff} MAE={mae_ff}"
    print(f"  ffmpeg mjpeg cross-check: PSNR={psnr_ff:.2f} dB MAE={mae_ff:.4f} MAX={int(mx_ff)}")

    # IDCT precision vs float reference.
    rng = np.random.default_rng(12345)
    nblocks = 24
    blocks = rng.integers(-600, 601, size=(nblocks, 64), dtype=np.int32)
    blocks[0] = 0
    blocks[0, 0] = 1024
    blocks[1] = 0
    blocks[1, 0] = -1024
    blocks[2] = 0
    blocks[2, 1] = 500
    blocks[3] = 0
    blocks[3, 0] = 8
    blocks[4] = 0
    blocks[4, 63] = -300
    C = np.array([1.0 / math.sqrt(2.0)] + [1.0] * 7)
    x = np.arange(8)
    M = np.zeros((8, 8))
    for yy in range(8):
        for u in range(8):
            M[yy, u] = C[u] * math.cos((2 * yy + 1) * u * math.pi / 16.0)
    ref = np.zeros((nblocks, 64), dtype=np.int32)
    for bi in range(nblocks):
        F = blocks[bi].reshape(8, 8).astype(np.float64)
        out = 0.25 * (M @ F @ M.T) + 128.0
        out = np.floor(out + 0.5)
        out = np.clip(out, 0, 255).astype(np.int32)
        ref[bi] = out.reshape(64)
    payload = struct.pack("<I", nblocks) + blocks.astype("<i4").tobytes()
    rc, out, err, _ = run_harness("idct", payload, timeout=30.0)
    assert rc == 0 and out[:8] == b"IDCT0001", f"idct harness failed rc={rc} err={err[:200]}"
    got = np.frombuffer(out[8:], dtype=np.uint8).reshape(nblocks, 64).astype(np.int32)
    idct_diff = np.abs(got - ref)
    assert idct_diff.max() <= 2, f"IDCT max diff {idct_diff.max()} > 2"
    print(f"  IDCT precision: {nblocks} blocks max_abs_diff={int(idct_diff.max())} mean_abs_diff={idct_diff.mean():.4f}")

    # Malformed inputs: clean errors, never signal crash/hang.
    base_bytes = p_det.read_bytes()
    mal = {
        "trunc60": base_bytes[: int(len(base_bytes) * 0.6)],
        "trunc90": base_bytes[: int(len(base_bytes) * 0.9)],
        "garbage": b"nota jpeg file at all " * 8,
        "empty": b"",
    }
    idx_dqt = base_bytes.find(b"\xff\xdb")
    if idx_dqt >= 0:
        bad = bytearray(base_bytes)
        bad[idx_dqt + 2] = 0
        bad[idx_dqt + 3] = 1
        mal["baddqtlen"] = bytes(bad)
    idx_dht = base_bytes.find(b"\xff\xc4")
    if idx_dht >= 0:
        bad = bytearray(base_bytes)
        bad[idx_dht + 2] = 0
        bad[idx_dht + 3] = 1
        mal["baddhtlen"] = bytes(bad)
    for name, blob in mal.items():
        t0 = time.time()
        rc, out, err, elapsed = (0, b"", b"", 0)
        try:
            rc, out, err, elapsed = run_harness("jpeg", blob, timeout=15.0)
        except subprocess.TimeoutExpired:
            raise AssertionError(f"malformed {name} timed out (>15s)")
        assert rc >= 0, f"malformed {name}: crashed with signal rc={rc}"
        assert elapsed < 15.0
        if len(out) >= 20:
            magic = out[:4]
            assert magic in (b"JPG0", b"JPGF")
        print(f"  malformed {name}: rc={rc} magic={out[:4]!r} elapsed={elapsed:.3f}s")

    # 1080p non-capped resolution test (4:2:0, generous timeout).
    p_1080 = work / "hd1080.jpg"
    im1080 = make_pattern(1920, 1080, 4)
    im1080.save(p_1080, "JPEG", quality=85, subsampling=2)
    if not SKIP_1080:
        psnr_hd, mae_hd, mx_hd, res_hd = check_jpeg_against_pil(
            p_1080, "hd", psnr_limit=30.0, timeout=120.0)
        print(f"  1080p decode time: {res_hd['elapsed']:.2f}s")
    else:
        print("  1080p test skipped (--skip-1080p)")
    return best


# ---------------------------------------------------------------------------
# LRU AssetCache differential test
# ---------------------------------------------------------------------------

class RefCache:
    def __init__(self, n_slots, pool_cap):
        self.n = n_slots
        self.cap = pool_cap
        self.slots = [None] * n_slots
        self.bytes = 0
        self.hits = self.misses = self.evictions = self.puts = self.gets = 0

    def _evict(self, tick_unused=0):
        best = None
        for i, s in enumerate(self.slots):
            if s is not None and (best is None or s["tick"] < self.slots[best]["tick"]):
                best = i
        if best is None:
            return -1
        self.bytes -= self.slots[best]["len"]
        self.slots[best] = None
        self.evictions += 1
        return best

    def get(self, key, tick):
        self.gets += 1
        for i, s in enumerate(self.slots):
            if s is not None and s["key"] == key:
                s["tick"] = tick
                self.hits += 1
                return i
        self.misses += 1
        return -1

    def put(self, key, data, tick):
        ln = len(data)
        if ln > self.cap:
            return -1
        for i, s in enumerate(self.slots):
            if s is not None and s["key"] == key:
                self.bytes -= s["len"]
                self.slots[i] = None
                break
        target = -1
        for i, s in enumerate(self.slots):
            if s is None:
                target = i
                break
        if target < 0:
            target = self._evict()
        if target < 0:
            return -1
        ev = 0
        while self.bytes > self.cap - ln:
            if self._evict() < 0:
                return -1
            ev += 1
            if ev > self.n + 2:
                return -1
        # Compact live slots in ascending old-offset order.
        live = sorted((i for i in range(self.n) if self.slots[i] is not None),
                      key=lambda i: self.slots[i]["off"])
        wp = 0
        for i in live:
            self.slots[i]["off"] = wp
            wp += self.slots[i]["len"]
        self.slots[target] = {"key": key, "len": ln, "tick": tick, "off": wp, "data": data}
        self.bytes += ln
        self.puts += 1
        return target


def run_cache_harness(n_slots, pool_cap, ops):
    parts = [struct.pack("<4I", n_slots, pool_cap, len(ops), 0)]
    for op in ops:
        if op[0] == 0:
            _, key, data = op
            parts.append(struct.pack("<IQQ", 0, key, len(data)))
            parts.append(data)
        else:
            _, key = op
            parts.append(struct.pack("<IQQ", 1, key, 0))
    payload = b"".join(parts)
    rc, out, err, elapsed = run_harness("cache", payload, timeout=60.0)
    assert rc == 0, f"cache harness failed rc={rc} err={err.decode(errors='replace')[:400]}"
    assert out[:8] == b"CACH0001", f"cache bad magic {out[:8]!r}"
    pos = 8
    per_op = []
    for _ in range(len(ops)):
        res, used = struct.unpack_from("<qQ", out, pos)
        pos += 16
        per_op.append((res, used))
    stats = struct.unpack_from("<7Q", out, pos)
    pos += 56
    nslots_out, = struct.unpack_from("<Q", out, pos)
    pos += 8
    assert nslots_out == n_slots
    slots = []
    for _ in range(n_slots):
        used, key, blen, off, tick = struct.unpack_from("<5Q", out, pos)
        pos += 40
        data = b""
        if used:
            data = out[pos:pos + blen]
            pos += blen
        slots.append({"used": used, "key": key, "len": blen, "off": off, "tick": tick, "data": data})
    assert pos == len(out), f"cache trailing bytes {len(out) - pos}"
    return per_op, stats, slots, elapsed


def test_cache():
    print("== LRU AssetCache differential tests ==")
    # Explicit LRU-vs-FIFO check.
    n_slots, pool_cap = 4, 1000
    ops = [
        (0, 1, b"A" * 100), (0, 2, b"B" * 100), (0, 3, b"C" * 100), (0, 4, b"D" * 100),
        (1, 1),                      # make slot 0 most-recently-used
        (0, 5, b"E" * 200),          # must evict slot 1 (key 2), not slot 0 (key 1)
        (1, 1), (1, 2), (1, 5),
    ]
    per_op, stats, slots, _ = run_cache_harness(n_slots, pool_cap, ops)
    assert per_op[5][0] == 1, f"LRU eviction picked slot {per_op[5][0]}, expected 1 (LRU)"
    assert per_op[6][0] == 0, "key 1 should still be resident"
    assert per_op[7][0] == -1, "key 2 should have been evicted"
    assert per_op[8][0] == 1, "key 5 should hit in evicted slot"
    assert all(u <= pool_cap for _, u in per_op)
    print(f"  explicit LRU-vs-FIFO: evicted slot={per_op[5][0]} key1_hit={per_op[6][0]} key2_miss={per_op[7][0]}")

    # 8-image working set fits simultaneously.
    n_slots, pool_cap = 12, 8 * 512
    ops = []
    for k in range(8):
        ops.append((0, 100 + k, bytes([(k * 37 + j) % 256 for j in range(512)])))
    for _ in range(2):
        for k in range(8):
            ops.append((1, 100 + k))
    per_op, stats, slots, _ = run_cache_harness(n_slots, pool_cap, ops)
    assert all(per_op[8 + i][0] == i for i in range(8))
    assert all(per_op[16 + i][0] == i for i in range(8))
    assert stats[0] == 16 and stats[1] == 0 and stats[3] == pool_cap and stats[6] == 1
    live = [s for s in slots if s["used"]]
    assert len(live) == 8 and sum(s["len"] for s in live) == pool_cap
    print(f"  working set: 8/8 images cached, bytes_used={stats[3]} <= budget={pool_cap}")

    # Randomized differential test against reference model (200 ops).
    rng = np.random.default_rng(20261220)
    n_slots, pool_cap = 8, 1024
    ops = []
    ref = RefCache(n_slots, pool_cap)
    for i in range(200):
        tick = i + 1
        if rng.random() < 0.58:
            key = int(rng.integers(1, 13))
            if rng.random() < 0.05:
                size = pool_cap + int(rng.integers(1, 200))
            else:
                size = int(rng.integers(1, 520))
            data = bytes([(key * 131 + i * 17 + j * 7) & 255 for j in range(size)])
            ops.append((0, key, data))
        else:
            key = int(rng.integers(1, 13))
            ops.append((1, key))
    per_op, stats, slots, elapsed = run_cache_harness(n_slots, pool_cap, ops)
    # Replay reference model in parallel.
    exp_slots = [None] * n_slots
    ref_results = []
    ref_used = []
    for i, op in enumerate(ops):
        tick = i + 1
        if op[0] == 0:
            res = ref.put(op[1], op[2], tick)
        else:
            res = ref.get(op[1], tick)
        ref_results.append(res)
        ref_used.append(ref.bytes)
        assert ref.bytes <= pool_cap, f"budget violated at op {i}: {ref.bytes} > {pool_cap}"
    assert hashlib.sha256(b"".join(op[2] for op in ops if op[0] == 0)).digest()
    for i, ((res, used), ref_res) in enumerate(zip(per_op, ref_results)):
        assert res == ref_res, f"op {i} mismatch: got slot {res}, ref {ref_res}" + (f" op={ops[i][0]} key={ops[i][1]}" if True else "")
        assert used <= pool_cap, f"op {i} bytes_used {used} > budget"
        assert used == ref_used[i], f"op {i} bytes_used {used} != ref {ref_used[i]}"
    exp_stats = (ref.hits, ref.misses, ref.evictions, ref.bytes, ref.puts, ref.gets)
    assert stats[:6] == exp_stats, f"stats mismatch: {stats[:6]} vs {exp_stats}"
    assert stats[6] == 1, "cache_stats ok invariant false"
    for i in range(n_slots):
        s = slots[i]
        r = ref.slots[i]
        if r is None:
            assert s["used"] == 0, f"slot {i} should be unused"
        else:
            assert s["used"] == 1 and s["key"] == r["key"] and s["len"] == r["len"], f"slot {i} meta mismatch"
            assert s["off"] == r["off"] and s["tick"] == r["tick"], f"slot {i} off/tick mismatch"
            assert s["data"] == r["data"], f"slot {i} payload corrupted"
    print(f"  randomized differential: 200 ops exact match; hits={ref.hits} misses={ref.misses} "
          f"evictions={ref.evictions} puts={ref.puts} gets={ref.gets} final_bytes={ref.bytes}")
    return {"ops": 200, "hits": ref.hits, "misses": ref.misses, "evictions": ref.evictions}


# ---------------------------------------------------------------------------
# Resampler tests
# ---------------------------------------------------------------------------

def run_resample_harness(in_arr: np.ndarray, out_w: int, out_h: int, kernel: int):
    arr = np.ascontiguousarray(in_arr, dtype=np.uint8)
    in_h, in_w = arr.shape[0], arr.shape[1]
    payload = struct.pack("<5I", in_w, in_h, out_w, out_h, kernel) + arr.tobytes()
    rc, out, err, elapsed = run_harness("resample", payload, timeout=60.0)
    assert rc == 0, f"resample harness rc={rc} err={err[:200]}"
    assert len(out) >= 20, "resample short output"
    magic = out[:8]
    if magic == b"RSMPFAIL":
        return None, None
    assert magic == b"RSMP0001", f"resample bad magic {magic!r}"
    status, ow, oh = struct.unpack_from("<III", out, 8)
    assert status == 0 and ow == out_w and oh == out_h
    data = out[20:]
    assert len(data) == out_w * out_h * 4
    return np.frombuffer(data, dtype=np.uint8).reshape(out_h, out_w, 4), elapsed


def test_resample():
    print("== Resampler tests ==")
    kernels = {0: "bilinear", 1: "bicubic", 2: "lanczos3"}
    shapes = [(16, 12, 64, 48), (32, 24, 16, 12), (37, 29, 51, 40)]
    rng = np.random.default_rng(77)
    src = rng.integers(0, 256, size=(29, 37, 4), dtype=np.uint8)
    for kind, kname in kernels.items():
        for iw, ih, ow, oh in shapes:
            arr = np.ascontiguousarray(src[:ih, :iw]).copy()
            res, elapsed = run_resample_harness(arr, ow, oh, kind)
            assert res is not None, f"{kname} {iw}x{ih}->{ow}x{oh} failed"
            assert res.shape == (oh, ow, 4)
            # Constant opaque color preservation +-1.
            const = np.zeros((ih, iw, 4), dtype=np.uint8)
            const[:, :, 0] = 37; const[:, :, 1] = 123; const[:, :, 2] = 201; const[:, :, 3] = 255
            cres, _ = run_resample_harness(const, ow, oh, kind)
            assert cres is not None
            for c in range(4):
                exp = const[0, 0, c]
                assert np.all(np.abs(cres[:, :, c].astype(int) - int(exp)) <= 1), f"constant color drifted {kname}"
            # Alpha halo: transparent red left, opaque blue right.
            w2, h2 = 32, 8
            img = np.zeros((h2, w2, 4), dtype=np.uint8)
            img[:, : w2 // 2] = [255, 0, 0, 0]
            img[:, w2 // 2:] = [0, 0, 255, 255]
            for outw, outh in ((64, 16), (51, 12)):
                halo, _ = run_resample_harness(img, outw, outh, kind)
                assert halo is not None
                alpha = halo[:, :, 3].astype(int)
                mid = (alpha > 0) & (alpha < 255)
                assert mid.any(), f"{kname}: expected intermediate-alpha edge pixels"
                r_ch = halo[:, :, 0].astype(int)[mid]
                b_ch = halo[:, :, 2].astype(int)[mid]
                assert np.all(b_ch > 180) and np.all(r_ch < 40), (
                    f"{kname} alpha halo failure: maxR={r_ch.max()} minB={b_ch.min()} alpha={alpha[mid][:5]}")
            print(f"  {kname:8s} {iw}x{ih}->{ow}x{oh}: ok, const +-1, alpha halo blue edge maxR={int(r_ch.max())} minB={int(b_ch.min())}")
    # Invalid input -> clean fail response.
    payload = struct.pack("<5I", 0, 4, 4, 4, 0)
    rc, out, err, _ = run_harness("resample", payload, timeout=15.0)
    assert rc == 0 and out[:8] == b"RSMPFAIL", "invalid resample should fail cleanly"
    print("  invalid input: clean RSMPFAIL")


def main():
    skip = set(a for a in sys.argv[1:] if a.startswith("--skip-"))
    print(f"harness: {HARNESS}")
    work = Path(tempfile.mkdtemp(prefix="img2_rattle_"))
    try:
        jpeg_stats = {}
        cache_stats = {}
        if "--skip-jpeg" not in skip:
            jpeg_stats = test_jpeg(work)
        if "--skip-cache" not in skip:
            cache_stats = test_cache()
        if "--skip-resample" not in skip:
            test_resample()
        print("== SUMMARY ==")
        if jpeg_stats:
            print(f"JPEG cases: {len(jpeg_stats)} (+ IDCT, determinism, ffmpeg, malformed" + (", 1080p)" if not SKIP_1080 else ")"))
        if cache_stats:
            print(f"Cache differential ops: {cache_stats['ops']} exact match (hits={cache_stats['hits']}, "
                  f"misses={cache_stats['misses']}, evictions={cache_stats['evictions']})")
        print("ALL PURE-RATTLE IMG2 TESTS PASSED")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
