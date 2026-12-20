#!/usr/bin/env python3
"""
ElevenLabs "Eleven v3 (alpha)" P1-P3 Flagship Asset Builder.
ZERO Pillow ImageFont calls — ALL text shaping and glyph rasterization runs
through our verified HarfBuzz 8.3 + FreeType + Fontconfig C FFI bridge
(`tools/fonts_ffi/librr_fonts.so`), including Polish, Greek, Catalan,
Japanese CJK, and true RTL Arabic!
Glass UI cards use translucent frosted alpha (188/255) so Rattle's P0 PageArena
`BLUR` backdrop physically blurs the animated purple mesh behind every card.
"""
import os
import struct
import sys

sys.path.insert(0, "/home/antigravity/remotion-rattle/tools/fonts_ffi")
import text_renderer as hb_fonts  # HarfBuzz + FreeType + Fontconfig C bridge
from PIL import Image, ImageChops, ImageDraw, ImageFilter

OUT = "/home/antigravity/eleven-v3-rattle/p13_flagship/sprites"
os.makedirs(OUT, exist_ok=True)

F_BOLD = "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"
F_REG = "/usr/share/fonts/truetype/freefont/FreeSans.ttf"
F_CJK = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
F_ARABIC = "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf"


def write_qoi(path: str, img: Image.Image) -> None:
    im = img.convert("RGBA")
    w, h = im.size
    raw = im.tobytes()
    out = bytearray(b"qoif" + struct.pack(">IIBB", w, h, 4, 0))
    idx = [(0, 0, 0, 0)] * 64
    pr, pg, pb, pa = 0, 0, 0, 255
    run = 0
    tot = w * h
    for i in range(tot):
        o = i * 4
        r, g, b, a = raw[o], raw[o + 1], raw[o + 2], raw[o + 3]
        if r == pr and g == pg and b == pb and a == pa:
            run += 1
            if run == 62 or i + 1 == tot:
                out.append(0xC0 | (run - 1))
                run = 0
        else:
            if run > 0:
                out.append(0xC0 | (run - 1))
                run = 0
            hv = (r * 3 + g * 5 + b * 7 + a * 11) & 63
            if idx[hv] == (r, g, b, a):
                out.append(hv)
            else:
                idx[hv] = (r, g, b, a)
                if a == pa:
                    vr = (r - pr) & 0xFF
                    vr = vr - 256 if vr > 127 else vr
                    vg = (g - pg) & 0xFF
                    vg = vg - 256 if vg > 127 else vg
                    vb = (b - pb) & 0xFF
                    vb = vb - 256 if vb > 127 else vb
                    vgr, vgb = vr - vg, vb - vg
                    if -2 <= vr <= 1 and -2 <= vg <= 1 and -2 <= vb <= 1:
                        out.append(0x40 | ((vr + 2) << 4) | ((vg + 2) << 2) | (vb + 2))
                    elif -32 <= vg <= 31 and -8 <= vgr <= 7 and -8 <= vgb <= 7:
                        out.append(0x80 | (vg + 32))
                        out.append(((vgr + 8) << 4) | (vgb + 8))
                    else:
                        out.extend((0xFE, r, g, b))
                else:
                    out.extend((0xFF, r, g, b, a))
            pr, pg, pb, pa = r, g, b, a
    out.extend(b"\x00\x00\x00\x00\x00\x00\x00\x01")
    with open(path, "wb") as f:
        f.write(out)
    print(f"wrote {os.path.basename(path)} ({w}x{h}, {len(out)} B)")


def clean_edges(img: Image.Image, fill_rgb=(255, 255, 255)) -> Image.Image:
    im = img.convert("RGBA")
    _, _, _, a = im.split()
    bg = Image.new("RGB", im.size, fill_rgb)
    mask = a.point(lambda v: 255 if v > 0 else 0)
    rgb = Image.composite(im.convert("RGB"), bg, mask)
    rgb.putalpha(a)
    return rgb


def hb_measure(text: str, font_path: str, size: float, direction: str = "auto") -> tuple[float, int, int]:
    """Shape text via HarfBuzz C bridge; returns (advance_px, ascent_px, descent_px)."""
    glyphs = hb_fonts.shape_text(text, font_path=font_path, size=size, direction=direction)
    adv = sum(g["x_advance"] for g in glyphs)
    m = hb_fonts.font_metrics(font_path, 0, size)
    return adv, m["ascent"], m["descent"]


def hb_render_mask(text: str, font_path: str, size: float, pad: int = 8, direction: str = "auto") -> tuple[Image.Image, float, int]:
    """Render white glyph alpha mask via HarfBuzz + FreeType C bridge."""
    adv, asc, desc = hb_measure(text, font_path, size, direction=direction)
    w = max(2, int(adv + 0.999) + pad * 2)
    h = max(2, asc + desc + pad * 2)
    _, _, raw = hb_fonts.render_text_bytes(
        text,
        font_path=font_path,
        size=size,
        width=w,
        height=h,
        color=(255, 255, 255, 255),
        direction=direction,
        baseline_y=float(pad + asc),
        fallback=(font_path is None),
    )
    rgba = Image.frombytes("RGBA", (w, h), raw)
    # FreeType renders starting at pen_x=0; shift right by pad so left overhangs stay clean
    shifted = Image.new("L", (w, h), 0)
    shifted.paste(rgba.split()[3], (pad, 0))
    return shifted, adv, pad + asc


def hb_draw_text(
    canvas: Image.Image,
    x: float,
    y_top: float,
    text: str,
    font_path: str,
    size: float,
    color: tuple[int, int, int, int],
    direction: str = "auto",
) -> float:
    """Composite HarfBuzz+FreeType shaped text directly onto an RGBA canvas."""
    mask, adv, _ = hb_render_mask(text, font_path, size, pad=6, direction=direction)
    mw, mh = mask.size
    col_layer = Image.new("RGBA", (mw, mh), (color[0], color[1], color[2], 0))
    if color[3] < 255:
        a_scaled = mask.point(lambda v: (v * color[3]) // 255)
        col_layer.putalpha(a_scaled)
    else:
        col_layer.putalpha(mask)
    canvas.alpha_composite(col_layer, (int(round(x)) - 6, int(round(y_top)) - 6))
    return adv


def make_gradient_text_mask(mask: Image.Image, c_left, c_right, glow_rgb=None, glow_strength=0.45) -> Image.Image:
    w, h = mask.size
    strip = Image.new("RGB", (w, 1))
    spx = strip.load()
    for x in range(w):
        t = x / max(1, w - 1)
        spx[x, 0] = (
            int(c_left[0] * (1 - t) + c_right[0] * t),
            int(c_left[1] * (1 - t) + c_right[1] * t),
            int(c_left[2] * (1 - t) + c_right[2] * t),
        )
    grad = strip.resize((w, h)).convert("RGBA")
    grad.putalpha(mask)
    if glow_rgb is not None and glow_strength > 0:
        gm = mask.filter(ImageFilter.GaussianBlur(radius=24)).point(lambda v: int(v * glow_strength))
        gl = Image.new("RGBA", (w, h), (*glow_rgb, 0))
        gl.putalpha(gm)
        return Image.alpha_composite(gl, grad)
    return grad


def render_inline_glow_phrase(filename: str, w: int, h: int, segments: list, sz_1x: int, edge_rgb=(255, 255, 255)) -> None:
    SW, SH = w * 2, h * 2
    sz = sz_1x * 2
    metas = [hb_measure(s[0], F_BOLD, sz) for s in segments]
    total_w = sum(m[0] for m in metas)
    asc, desc = metas[0][1], metas[0][2]
    y_top = (SH - (asc + desc)) // 2
    cx = (SW - total_w) / 2.0

    canvas = Image.new("RGBA", (SW, SH), (*edge_rgb, 0))
    for (txt, c0, c1, grgb, gs), (tw, _, _) in zip(segments, metas):
        seg_mask, _, _ = hb_render_mask(txt, F_BOLD, sz, pad=10)
        full_m = Image.new("L", (SW, SH), 0)
        full_m.paste(seg_mask, (int(round(cx)) - 10, y_top - 10))
        canvas = Image.alpha_composite(canvas, make_gradient_text_mask(full_m, c0, c1, grgb, gs))
        cx += tw

    write_qoi(os.path.join(OUT, filename), clean_edges(canvas.resize((w, h), Image.LANCZOS), edge_rgb))


def render_two_line_glow(filename: str, w: int, h: int, line1_segs: list, line2_segs: list, sz1: int, sz2: int, gap_1x: int = 16, edge_rgb=(255, 255, 255)) -> None:
    SW, SH = w * 2, h * 2
    canvas = Image.new("RGBA", (SW, SH), (*edge_rgb, 0))
    m1 = [hb_measure(s[0], F_BOLD, sz1 * 2) for s in line1_segs]
    m2 = [hb_measure(s[0], F_BOLD, sz2 * 2) for s in line2_segs]
    h1 = m1[0][1] + m1[0][2]
    h2 = m2[0][1] + m2[0][2]
    tot_h = h1 + gap_1x * 2 + h2
    top_y = (SH - tot_h) // 2

    for segs, metas, sz, y_top in [(line1_segs, m1, sz1 * 2, top_y), (line2_segs, m2, sz2 * 2, top_y + h1 + gap_1x * 2)]:
        cx = (SW - sum(m[0] for m in metas)) / 2.0
        for (txt, c0, c1, grgb, gs), (tw, _, _) in zip(segs, metas):
            seg_mask, _, _ = hb_render_mask(txt, F_BOLD, sz, pad=10)
            full_m = Image.new("L", (SW, SH), 0)
            full_m.paste(seg_mask, (int(round(cx)) - 10, y_top - 10))
            canvas = Image.alpha_composite(canvas, make_gradient_text_mask(full_m, c0, c1, grgb, gs))
            cx += tw

    write_qoi(os.path.join(OUT, filename), clean_edges(canvas.resize((w, h), Image.LANCZOS), edge_rgb))


def _build_v3_masks(SW: int, SH: int):
    mv_m, vw, _ = hb_render_mask("V", F_BOLD, 830, pad=20)
    m3_m, tw, _ = hb_render_mask("3", F_BOLD, 855, pad=20)
    vb = mv_m.getbbox()
    tb = m3_m.getbbox()
    vc = mv_m.crop(vb)
    tc = m3_m.crop(tb)
    gap = 34
    tot = vc.width + gap + tc.width
    v_left = (SW - tot) // 2
    mv_raw = Image.new("L", (SW, SH), 0)
    mv_raw.paste(vc, (v_left, (SH - vc.height) // 2 + 6))
    mv = Image.new("L", (SW, SH), 0)
    for dx in range(-12, 13, 3):
        mv = ImageChops.lighter(mv, ImageChops.offset(mv_raw, dx, 0))
    m3 = Image.new("L", (SW, SH), 0)
    m3.paste(tc, (v_left + vc.width + gap, (SH - tc.height) // 2 - 4))
    m3 = m3.filter(ImageFilter.MaxFilter(15))
    return mv, m3, v_left, vc.width


def make_v3_sprites() -> None:
    W, H = 720, 480
    SW, SH = W * 2, H * 2
    mv, m3, v_left, vw = _build_v3_masks(SW, SH)
    both = ImageChops.lighter(mv, m3)

    # 1. Hairline outline V3
    edge = ImageChops.subtract(both, both.filter(ImageFilter.MinFilter(9)))
    glow = edge.filter(ImageFilter.GaussianBlur(radius=18)).point(lambda v: int(v * 0.7))
    gl = Image.new("RGBA", (SW, SH), (235, 248, 255, 0)); gl.putalpha(glow)
    el = Image.new("RGBA", (SW, SH), (255, 255, 255, 0)); el.putalpha(edge)
    write_qoi(os.path.join(OUT, "v3_outline.qoi"), clean_edges(Image.alpha_composite(gl, el).resize((W, H), Image.LANCZOS), (255, 255, 255)))

    # 2. Directional frosted glass hero V3 matching maxresdefault.jpg
    glow_m = both.filter(ImageFilter.GaussianBlur(radius=38)).point(lambda v: int(v * 0.44))
    gl2 = Image.new("RGBA", (SW, SH), (242, 248, 255, 0)); gl2.putalpha(glow_m)
    strip_v = Image.new("RGBA", (SW, 1))
    spx = strip_v.load()
    for x in range(SW):
        t = max(0.0, min(1.0, (x - (v_left + vw * 0.22)) / max(1.0, vw * 0.68)))
        st = t * t * (3.0 - 2.0 * t)
        spx[x, 0] = (255, int(245 + 8 * st), int(250 + 5 * st), int(246 * (1.0 - st) + 76 * st))
    gv_r, gv_g, gv_b, gv_a = strip_v.resize((SW, SH)).split()
    v_layer = Image.merge("RGBA", (gv_r, gv_g, gv_b, ImageChops.multiply(gv_a, mv)))

    v_edge = ImageChops.subtract(mv, mv.filter(ImageFilter.MinFilter(5)))
    strip_ve = Image.new("L", (SW, 1))
    vepx = strip_ve.load()
    for x in range(SW):
        t = max(0.0, min(1.0, (x - (v_left + vw * 0.15)) / max(1.0, vw * 0.65)))
        vepx[x, 0] = int(60 + 145 * t)
    v_rim = Image.new("RGBA", (SW, SH), (255, 255, 255, 0))
    v_rim.putalpha(ImageChops.multiply(v_edge, strip_ve.resize((SW, SH))))

    t3_layer = Image.new("RGBA", (SW, SH), (230, 248, 255, 0))
    t3_layer.putalpha(m3.point(lambda v: int(v * 0.80)))

    canvas = Image.alpha_composite(Image.alpha_composite(gl2, v_layer), v_rim)
    canvas = Image.alpha_composite(canvas, t3_layer)
    write_qoi(os.path.join(OUT, "v3_hero.qoi"), clean_edges(canvas.resize((W, H), Image.LANCZOS), (245, 250, 255)))


def draw_glass_card_base(SW: int, SH: int, pad: int = 36) -> Image.Image:
    """Translucent frosted dark glass card (alpha 194) designed to sit over Rattle's live PageArena BLUR."""
    img = Image.new("RGBA", (SW, SH), (20, 18, 30, 0))
    sh = Image.new("RGBA", (SW, SH), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 12, SW - pad, SH - pad + 12], radius=48, fill=(4, 2, 12, 150))
    img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(radius=24)))

    mask = Image.new("L", (SW, SH), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, SW - pad, SH - pad], radius=44, fill=255)
    vstrip = Image.new("RGBA", (1, SH))
    vpx = vstrip.load()
    for y in range(SH):
        t = y / max(1, SH - 1)
        vpx[0, y] = (int(32 * (1 - t) + 14 * t), int(26 * (1 - t) + 12 * t), int(54 * (1 - t) + 28 * t), 196)
    br, bg, bb, ba = vstrip.resize((SW, SH)).split()
    img = Image.alpha_composite(img, Image.merge("RGBA", (br, bg, bb, ImageChops.multiply(ba, mask))))

    sheen = Image.new("RGBA", (SW, SH), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).polygon([(pad, pad), (int(SW * 0.54), pad), (int(SW * 0.24), SH - pad), (pad, SH - pad)], fill=(255, 255, 255, 16))
    sr, sg, sb, sa = sheen.split()
    img = Image.alpha_composite(img, Image.merge("RGBA", (sr, sg, sb, ImageChops.multiply(sa, mask))))

    border = Image.new("RGBA", (SW, SH), (0, 0, 0, 0))
    bd = ImageDraw.Draw(border)
    bd.rounded_rectangle([pad, pad, SW - pad, SH - pad], radius=44, outline=(222, 208, 255, 92), width=3)
    bd.line([pad + 54, pad + 1, SW - pad - 54, pad + 1], fill=(255, 255, 255, 155), width=2)
    return Image.alpha_composite(img, border)


def draw_orb_avatar(img: Image.Image, cx: int, cy: int, r: int, c0, c1) -> None:
    d = ImageDraw.Draw(img)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*c0, 255))
    d.ellipse([cx - r + 6, cy - r + 4, cx + r - 10, cy + r - 12], fill=(*c1, 210))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255, 175), width=3)


def make_florence_card(filename: str, tag_text: str, tag_bg, tag_fg, quote: str) -> None:
    W, H = 760, 340
    SW, SH = W * 2, H * 2
    img = draw_glass_card_base(SW, SH, pad=40)
    d = ImageDraw.Draw(img)
    draw_orb_avatar(img, 128, 132, 36, (236, 72, 153), (139, 92, 246))
    hb_draw_text(img, 190, 92, "Florence", F_BOLD, 44, (255, 255, 255, 252))
    hb_draw_text(img, 190, 146, "Eleven v3 (alpha)", F_REG, 32, (186, 184, 212, 205))

    tw, _, _ = hb_measure(tag_text, F_BOLD, 34)
    px0, py0 = 104, 246
    d.rounded_rectangle([px0, py0, px0 + int(tw) + 52, py0 + 68], radius=34, fill=(*tag_bg, 72), outline=(*tag_fg, 185), width=3)
    hb_draw_text(img, px0 + 26, py0 + 13, tag_text, F_BOLD, 34, (*tag_fg, 255))
    hb_draw_text(img, 104, 362, quote, F_REG, 48, (248, 249, 255, 250))

    btn_txt = "Generate speech"
    btw, _, _ = hb_measure(btn_txt, F_BOLD, 30)
    bw = int(btw) + 64
    bx0, by0 = SW - 96 - bw, SH - 148
    d.rounded_rectangle([bx0, by0, bx0 + bw, by0 + 66], radius=33, fill=(252, 252, 255, 252))
    hb_draw_text(img, bx0 + 32, by0 + 15, btn_txt, F_BOLD, 30, (14, 14, 24, 255))
    write_qoi(os.path.join(OUT, filename), clean_edges(img.resize((W, H), Image.LANCZOS), (22, 20, 34)))


def make_blacktooth_card() -> None:
    W, H = 780, 350
    SW, SH = W * 2, H * 2
    img = draw_glass_card_base(SW, SH, pad=40)
    d = ImageDraw.Draw(img)
    draw_orb_avatar(img, 128, 132, 36, (34, 197, 94), (56, 189, 248))
    hb_draw_text(img, 190, 92, "Captain Blacktooth", F_BOLD, 44, (255, 255, 255, 252))
    hb_draw_text(img, 190, 146, "Character Voice · Delivery Control", F_REG, 30, (186, 184, 212, 205))

    t1, q, t2 = "[pirate]", "\u201cArr, shiver me timbers!\u201d", "[shouts]"
    x, y_row = 104, 278
    pw1 = int(hb_measure(t1, F_BOLD, 32)[0]) + 44
    d.rounded_rectangle([x, y_row, x + pw1, y_row + 64], radius=32, fill=(34, 197, 94, 62), outline=(74, 222, 128, 190), width=3)
    hb_draw_text(img, x + 22, y_row + 13, t1, F_BOLD, 32, (134, 239, 172, 255))
    x += pw1 + 24
    qw = hb_draw_text(img, x, y_row + 4, q, F_BOLD, 48, (255, 255, 255, 252))
    x += int(qw) + 24
    pw2 = int(hb_measure(t2, F_BOLD, 32)[0]) + 44
    d.rounded_rectangle([x, y_row, x + pw2, y_row + 64], radius=32, fill=(34, 197, 94, 62), outline=(74, 222, 128, 190), width=3)
    hb_draw_text(img, x + 22, y_row + 13, t2, F_BOLD, 32, (134, 239, 172, 255))

    btn = "Generate speech"
    bw = int(hb_measure(btn, F_BOLD, 30)[0]) + 64
    bx0, by0 = SW - 96 - bw, SH - 150
    d.rounded_rectangle([bx0, by0, bx0 + bw, by0 + 68], radius=34, fill=(252, 252, 255, 255))
    hb_draw_text(img, bx0 + 32, by0 + 16, btn, F_BOLD, 30, (14, 14, 24, 255))
    write_qoi(os.path.join(OUT, "card_blacktooth.qoi"), clean_edges(img.resize((W, H), Image.LANCZOS), (22, 20, 34)))


def make_dialogue_editor(filename: str, stage: int) -> None:
    W, H = 780, 440
    SW, SH = W * 2, H * 2
    img = draw_glass_card_base(SW, SH, pad=36)
    d = ImageDraw.Draw(img)
    hb_draw_text(img, 92, 80, "Text to Dialogue", F_BOLD, 34, (242, 244, 255, 245))
    d.line([92, 142, SW - 92, 142], fill=(255, 255, 255, 36), width=2)

    draw_orb_avatar(img, 122, 212, 26, (244, 63, 94), (251, 146, 60))
    hb_draw_text(img, 168, 174, "Rory", F_BOLD, 32, (253, 164, 175, 255))
    hb_draw_text(img, 168, 220, "\u201cHey Alex, knock knock.\u201d", F_REG, 38, (255, 255, 255, 250))

    if stage >= 2:
        d.line([92, 300, SW - 92, 300], fill=(255, 255, 255, 28), width=2)
        draw_orb_avatar(img, 122, 366, 26, (56, 189, 248), (59, 130, 246))
        hb_draw_text(img, 168, 328, "Alexander", F_BOLD, 32, (147, 197, 253, 255))
        hb_draw_text(img, 168, 374, "\u201cI\u2019m not doing this again.\u201d", F_REG, 38, (255, 255, 255, 250))

    if stage >= 3:
        d.line([92, 454, SW - 92, 454], fill=(255, 255, 255, 28), width=2)
        draw_orb_avatar(img, 122, 520, 26, (244, 63, 94), (251, 146, 60))
        hb_draw_text(img, 168, 482, "Rory", F_BOLD, 32, (253, 164, 175, 255))
        hb_draw_text(img, 168, 528, "\u201cCome on man, please!\u201d", F_REG, 38, (255, 255, 255, 250))

    bx, by = 92, SH - 144
    hl = (stage == 1)
    d.rounded_rectangle([bx, by, bx + 286, by + 62], radius=31,
                        fill=(139, 92, 246, 165 if hl else 46),
                        outline=(216, 180, 254, 245 if hl else 115), width=3)
    hb_draw_text(img, bx + 34, by + 15, "+ Add Speaker", F_BOLD, 28, (255, 255, 255, 255))
    if hl:
        cx, cy = bx + 228, by + 40
        d.polygon([(cx, cy), (cx, cy + 44), (cx + 12, cy + 34), (cx + 26, cy + 46),
                   (cx + 32, cy + 38), (cx + 18, cy + 28), (cx + 34, cy + 26)],
                  fill=(255, 255, 255, 255), outline=(15, 15, 25, 255))

    gbtn = "Generate dialogue"
    gw = int(hb_measure(gbtn, F_BOLD, 28)[0]) + 56
    gx = SW - 92 - gw
    d.rounded_rectangle([gx, by, gx + gw, by + 62], radius=31, fill=(252, 252, 255, 252))
    hb_draw_text(img, gx + 28, by + 15, gbtn, F_BOLD, 28, (14, 14, 24, 255))
    write_qoi(os.path.join(OUT, filename), clean_edges(img.resize((W, H), Image.LANCZOS), (20, 18, 32)))


def make_jeremiah_card() -> None:
    W, H = 780, 320
    SW, SH = W * 2, H * 2
    img = draw_glass_card_base(SW, SH, pad=36)
    d = ImageDraw.Draw(img)
    draw_orb_avatar(img, 124, 124, 32, (99, 102, 241), (56, 189, 248))
    hb_draw_text(img, 180, 96, "Jeremiah", F_BOLD, 40, (255, 255, 255, 252))

    tag = "[thunderstorm sound effect]"
    tw = int(hb_measure(tag, F_BOLD, 30)[0]) + 48
    d.rounded_rectangle([96, 206, 96 + tw, 266], radius=30, fill=(139, 92, 246, 78), outline=(192, 132, 252, 205), width=3)
    hb_draw_text(img, 120, 219, tag, F_BOLD, 30, (233, 213, 255, 255))
    hb_draw_text(img, 96, 312, "\u201cGee! It\u2019s raining cats and dogs outside!\u201d", F_REG, 42, (250, 250, 255, 252))

    btn = "Generate speech"
    bw = int(hb_measure(btn, F_BOLD, 28)[0]) + 60
    bx0, by0 = SW - 92 - bw, SH - 134
    d.rounded_rectangle([bx0, by0, bx0 + bw, by0 + 62], radius=31, fill=(252, 252, 255, 255))
    hb_draw_text(img, bx0 + 30, by0 + 15, btn, F_BOLD, 28, (14, 14, 24, 255))
    write_qoi(os.path.join(OUT, "card_jeremiah.qoi"), clean_edges(img.resize((W, H), Image.LANCZOS), (18, 16, 30)))


def make_multilingual_bg_drift() -> None:
    """True HarfBuzz multi-script shaping: Greek, Catalan, Arabic RTL, Japanese CJK, French, Spanish, German."""
    W, H = 960, 380
    SW, SH = W * 2, H * 2
    img = Image.new("RGBA", (SW, SH), (220, 200, 255, 0))
    items = [
        ("Ελληνικά", F_REG, 90, 50, "ltr"),
        ("Deutsch", F_REG, 790, 36, "ltr"),
        ("Català", F_REG, 1360, 74, "ltr"),
        ("العربية", F_ARABIC if os.path.exists(F_ARABIC) else F_REG, 140, 520, "rtl"),
        ("Español", F_REG, 740, 610, "ltr"),
        ("日本語", F_CJK, 1380, 520, "ltr"),
    ]
    for txt, fpath, x, y, direction in items:
        hb_draw_text(img, x, y, txt, fpath, 86, (218, 198, 255, 98), direction=direction)
    img = img.filter(ImageFilter.GaussianBlur(radius=9))
    write_qoi(os.path.join(OUT, "bg_langs_blur.qoi"), clean_edges(img.resize((W, H), Image.LANCZOS), (218, 198, 255)))


def make_hex_labels() -> None:
    W, H = 720, 540
    SW, SH = W * 2, H * 2
    img = Image.new("RGBA", (SW, SH), (255, 255, 255, 0))
    labels = [
        ("Happy", SW // 2, 46),
        ("Playful", SW // 2 + 520, 305),
        ("Caring", SW // 2 + 520, 775),
        ("Angry", SW // 2, 1034),
        ("Fearful", SW // 2 - 520, 775),
        ("Anxious", SW // 2 - 520, 305),
    ]
    for txt, cx, cy in labels:
        adv, asc, desc = hb_measure(txt, F_BOLD, 44)
        hb_draw_text(img, cx - adv / 2.0, cy - (asc + desc) / 2.0, txt, F_BOLD, 44, (250, 248, 255, 248))
    write_qoi(os.path.join(OUT, "hex_labels.qoi"), clean_edges(img.resize((W, H), Image.LANCZOS), (255, 255, 255)))


def make_emotion_wheel_frame(filename: str, center_idx: int) -> None:
    W, H = 440, 620
    SW, SH = W * 2, H * 2
    words = ["Warm", "Shocked", "Laugh", "Sadness", "Confused", "Cry", "Ecstatic", "Playful", "Caring", "Sneeze", "Fear", "Excited"]
    img = Image.new("RGBA", (SW, SH), (255, 255, 255, 0))
    y_mid, step = SH // 2, 152
    for i, w in enumerate(words):
        rel = i - center_idx
        if abs(rel) > 3:
            continue
        yc = y_mid + rel * step
        is_c = (rel == 0)
        sz = 112 if is_c else (78 if abs(rel) == 1 else 62)
        alpha = 255 if is_c else (112 if abs(rel) == 1 else (50 if abs(rel) == 2 else 22))
        fpath = F_BOLD if is_c else F_REG
        _, asc, desc = hb_measure(w, fpath, sz)
        yt = yc - (asc + desc) / 2.0
        if is_c:
            m, _, _ = hb_render_mask(w, fpath, sz, pad=10)
            gm = Image.new("L", (SW, SH), 0)
            gm.paste(m, (48 - 10, int(round(yt)) - 10))
            gl = Image.new("RGBA", (SW, SH), (225, 210, 255, 0))
            gl.putalpha(gm.filter(ImageFilter.GaussianBlur(radius=20)).point(lambda v: int(v * 0.45)))
            img = Image.alpha_composite(img, gl)
        hb_draw_text(img, 48, yt, w, fpath, sz, (255, 255, 255, alpha))
    write_qoi(os.path.join(OUT, filename), clean_edges(img.resize((W, H), Image.LANCZOS), (255, 255, 255)))


def make_outro_whisper_tagline() -> None:
    W, H = 960, 210
    SW, SH = W * 2, H * 2
    img = Image.new("RGBA", (SW, SH), (20, 22, 36, 0))
    ptxt = "whisper"
    ptw, pasc, pdesc = hb_measure(ptxt, F_BOLD, 34)
    pw = int(ptw) + 68
    px0, py0 = (SW - pw) // 2, 36
    pill_mask = Image.new("L", (SW, SH), 0)
    ImageDraw.Draw(pill_mask).rounded_rectangle([px0, py0, px0 + pw, py0 + 68], radius=34, fill=255)
    img = Image.alpha_composite(img, make_gradient_text_mask(pill_mask, (236, 72, 153), (56, 189, 248), None, 0))
    hb_draw_text(img, px0 + 34, py0 + (68 - (pasc + pdesc)) / 2.0, ptxt, F_BOLD, 34, (255, 255, 255, 255))

    for txt, yc in [("Welcome to the next generation", 198), ("of AI voice control", 274)]:
        adv, asc, desc = hb_measure(txt, F_BOLD, 56)
        hb_draw_text(img, (SW - adv) / 2.0, yc - (asc + desc) / 2.0, txt, F_BOLD, 56, (18, 20, 34, 245))
    write_qoi(os.path.join(OUT, "outro_tagline.qoi"), clean_edges(img.resize((W, H), Image.LANCZOS), (245, 246, 252)))


def make_black_elevenlabs_logo() -> None:
    W, H = 840, 220
    SW, SH = W * 2, H * 2
    img = Image.new("RGBA", (SW, SH), (16, 16, 22, 0))
    d = ImageDraw.Draw(img)
    adv, asc, desc = hb_measure("ElevenLabs", F_BOLD, 156)
    bar_w, bar_h, bar_gap, logo_gap = 28, 120, 26, 44
    logo_w = bar_w * 2 + bar_gap
    total_w = logo_w + logo_gap + adv
    x0 = int((SW - total_w) // 2)
    ym = SH // 2
    by0 = ym - bar_h // 2
    d.rectangle([x0, by0, x0 + bar_w, by0 + bar_h], fill=(12, 12, 18, 255))
    d.rectangle([x0 + bar_w + bar_gap, by0, x0 + bar_w * 2 + bar_gap, by0 + bar_h], fill=(12, 12, 18, 255))
    hb_draw_text(img, x0 + logo_w + logo_gap, ym - (asc + desc) / 2.0, "ElevenLabs", F_BOLD, 156, (12, 12, 18, 255))
    write_qoi(os.path.join(OUT, "logo_black_offwhite.qoi"), clean_edges(img.resize((W, H), Image.LANCZOS), (246, 246, 250)))


def main() -> None:
    make_v3_sprites()
    render_inline_glow_phrase("h1_control.qoi", 960, 150, [
        ("What if you could control", (255, 255, 255), (245, 245, 255), (255, 255, 255), 0.30),
    ], 58)
    render_inline_glow_phrase("h1_whisper.qoi", 880, 160, [
        ("every ", (255, 255, 255), (255, 255, 255), (255, 255, 255), 0.24),
        ("whisper,", (255, 92, 184), (255, 148, 214), (255, 64, 168), 0.62),
    ], 72)
    render_inline_glow_phrase("h1_laugh.qoi", 840, 160, [
        ("Every ", (255, 255, 255), (255, 255, 255), (255, 255, 255), 0.24),
        ("laugh,", (255, 218, 72), (255, 240, 130), (255, 198, 36), 0.62),
    ], 74)
    render_inline_glow_phrase("h1_word.qoi", 840, 160, [
        ("Every ", (255, 255, 255), (255, 255, 255), (255, 255, 255), 0.24),
        ("word,", (72, 186, 255), (140, 224, 255), (36, 160, 255), 0.64),
    ], 74)
    render_two_line_glow(
        "h2_imagined.qoi", 940, 240,
        [("Exactly the way", (255, 255, 255), (255, 255, 255), (255, 255, 255), 0.26)],
        [("you ", (255, 255, 255), (255, 255, 255), (255, 255, 255), 0.24),
         ("imagined.", (255, 96, 196), (168, 85, 247), (225, 72, 232), 0.65)],
        64, 68, gap_1x=18,
    )
    make_florence_card("card_florence_surprised.qoi", "[surprised]", (234, 179, 8), (253, 224, 71),
                       "\u201cI can\u2019t believe this is really happening!\u201d")
    make_florence_card("card_florence_miserable.qoi", "[miserable]", (99, 102, 241), (165, 180, 252),
                       "\u201cI can\u2019t believe this is really happening...\u201d")
    render_two_line_glow(
        "h_delivery.qoi", 940, 230,
        [("And full control", (255, 255, 255), (178, 128, 255), (168, 110, 255), 0.42)],
        [("over delivery.", (255, 255, 255), (242, 245, 255), (255, 255, 255), 0.25)],
        66, 66, gap_1x=16,
    )
    make_blacktooth_card()
    make_multilingual_bg_drift()
    render_two_line_glow(
        "h_70_en.qoi", 980, 230,
        [("Multilingual support across", (245, 245, 255), (235, 235, 255), (255, 255, 255), 0.20)],
        [("70 languages.", (255, 122, 210), (96, 214, 255), (186, 120, 255), 0.50)],
        50, 78, gap_1x=18,
    )
    render_two_line_glow(
        "h_70_pl.qoi", 980, 230,
        [("Multilingual support across", (245, 245, 255), (235, 235, 255), (255, 255, 255), 0.20)],
        [("70 języków.", (112, 224, 255), (192, 132, 252), (140, 180, 255), 0.50)],
        50, 78, gap_1x=18,
    )
    make_dialogue_editor("dlg_stage1.qoi", 1)
    make_dialogue_editor("dlg_stage2.qoi", 2)
    make_dialogue_editor("dlg_stage3.qoi", 3)
    make_hex_labels()
    render_inline_glow_phrase("bf_quality.qoi", 920, 170, [
        ("Built for ", (255, 255, 255), (255, 255, 255), (255, 255, 255), 0.22),
        ("quality", (255, 92, 184), (255, 152, 218), (255, 64, 168), 0.62),
    ], 72)
    render_inline_glow_phrase("bf_realism.qoi", 920, 170, [
        ("Built for ", (255, 255, 255), (255, 255, 255), (255, 255, 255), 0.22),
        ("realism", (255, 212, 72), (255, 238, 132), (245, 184, 32), 0.60),
    ], 72)
    render_inline_glow_phrase("bf_creativity.qoi", 940, 170, [
        ("Built for ", (255, 255, 255), (255, 255, 255), (255, 255, 255), 0.22),
        ("creativity", (72, 192, 255), (146, 228, 255), (42, 166, 255), 0.62),
    ], 72)
    make_emotion_wheel_frame("wheel_laugh.qoi", 2)
    make_emotion_wheel_frame("wheel_cry.qoi", 5)
    make_emotion_wheel_frame("wheel_sneeze.qoi", 9)
    make_emotion_wheel_frame("wheel_excited.qoi", 11)
    make_jeremiah_card()
    make_outro_whisper_tagline()
    make_black_elevenlabs_logo()
    print("ALL 28 HARFBUZZ/FREETYPE SPRITES READY (0 Pillow ImageFont calls)")


if __name__ == "__main__":
    main()
