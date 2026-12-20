#!/usr/bin/env python3
"""Generates fixtures/public/demo.png and demo.qoi (deterministic test asset)."""
from pathlib import Path
import struct

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "fixtures" / "public"
OUT.mkdir(parents=True, exist_ok=True)

W = H = 160
rgba = bytearray(W * H * 4)
for y in range(H):
    t = y / (H - 1)
    r = int(34 + (124 - 34) * t)
    g = int(211 + (58 - 211) * t)
    b = int(238 + (237 - 238) * t)
    for x in range(W):
        # rounded corner mask (radius 24)
        cx = min(x, W - 1 - x)
        cy = min(y, H - 1 - y)
        a = 255
        if cx < 24 and cy < 24:
            dx = 24 - cx
            dy = 24 - cy
            if dx * dx + dy * dy > 24 * 24:
                a = 0
        # white ring
        dx = x - 79.5
        dy = y - 79.5
        d = (dx * dx + dy * dy) ** 0.5
        pr, pg, pb = r, g, b
        if d <= 44:
            pr, pg, pb = 255, 255, 255
        if d <= 26:
            pr, pg, pb = 11, 16, 32
        if d <= 10:
            pr, pg, pb = 253, 224, 71
        off = (y * W + x) * 4
        rgba[off : off + 4] = bytes((pr, pg, pb, a))

try:
    from PIL import Image

    img = Image.frombytes("RGBA", (W, H), bytes(rgba))
    img.save(OUT / "demo.png")
    print("wrote", OUT / "demo.png")
except Exception as e:  # pragma: no cover
    print("PIL unavailable, skipping PNG:", e)


def encode_qoi_rgba(width, height, data):
    out = bytearray(b"qoif")
    out.extend(struct.pack(">IIBB", width, height, 4, 0))
    pr, pg, pb, pa = 0, 0, 0, 255
    run = 0
    for i in range(width * height):
        off = i * 4
        r, g, b, a = data[off], data[off + 1], data[off + 2], data[off + 3]
        if (r, g, b, a) == (pr, pg, pb, pa):
            run += 1
            if run == 62:
                out.append(0xC0 | (run - 1))
                run = 0
            continue
        if run > 0:
            out.append(0xC0 | (run - 1))
            run = 0
        out.append(0xFF)
        out.extend((r, g, b, a))
        pr, pg, pb, pa = r, g, b, a
    if run > 0:
        out.append(0xC0 | (run - 1))
    out.extend(b"\x00\x00\x00\x00\x00\x00\x00\x01")
    return bytes(out)


qoi = encode_qoi_rgba(W, H, rgba)
(OUT / "demo.qoi").write_bytes(qoi)
print("wrote", OUT / "demo.qoi", len(qoi), "bytes")
