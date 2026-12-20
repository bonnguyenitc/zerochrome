#!/usr/bin/env python3
import colorsys
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, "/home/antigravity/remotion-rattle/tools/transitions_extra")
import light_leaks as ll  # noqa: E402
import timing_extra as tx  # noqa: E402
from PIL import Image

results = []
def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {json.dumps(detail)[:400]}" if detail != "" else ""), flush=True)


def avg_hue_deg(rgba, w, h):
    # Average hue on brightest 10% pixels using colorsys hsv
    pixels = []
    for i in range(0, len(rgba), 4):
        r, g, b, a = rgba[i], rgba[i+1], rgba[i+2], rgba[i+3]
        lum = 0.299*r + 0.587*g + 0.114*b
        pixels.append((lum, r, g, b))
    pixels.sort(key=lambda t: -t[0])
    top = pixels[:max(20, len(pixels)//10)]
    import math
    sx = sy = 0.0
    for _, r, g, b in top:
        h, _, _ = colorsys.rgb_to_hsv(r/255.0, g/255.0, b/255.0)
        sx += math.cos(2*math.pi*h)
        sy += math.sin(2*math.pi*h)
    ang = math.degrees(math.atan2(sy, sx))
    return ang % 360.0


def main():
    W, H, DUR = 320, 180, 60

    # 1. Endpoints alpha == 0 (exact) & mid-frame non-empty
    z0 = ll.render_light_leak_rgba(W, H, 0, DUR, seed="leak-a")
    zend = ll.render_light_leak_rgba(W, H, DUR, DUR, seed="leak-a")
    zneg = ll.render_light_leak_rgba(W, H, -2, DUR, seed="leak-a")
    zover = ll.render_light_leak_rgba(W, H, DUR + 3, DUR, seed="leak-a")
    mid = ll.render_light_leak_rgba(W, H, DUR * 0.5, DUR, seed="leak-a")
    mean_alpha = sum(mid[3::4]) / (W * H)
    check("light leak envelope exact zero alpha at t<=0 and t>=duration; strong mid-frame glow",
          max(z0) == 0 and max(zend) == 0 and max(zneg) == 0 and max(zover) == 0 and mean_alpha > 25,
          {"max_end_byte": max(max(z0), max(zend), max(zneg), max(zover)), "mid_mean_alpha": round(mean_alpha, 2)})

    # 2. hueShift rotation 0 -> 120 deg measurable shift
    m0 = ll.render_light_leak_rgba(W, H, 30, DUR, seed="leak-a", hue_shift_deg=0)
    m120 = ll.render_light_leak_rgba(W, H, 30, DUR, seed="leak-a", hue_shift_deg=120)
    h0 = avg_hue_deg(m0, W, H)
    h120 = avg_hue_deg(m120, W, H)
    diff = (h120 - h0 + 180) % 360 - 180
    check("hueShift=120 rotates average highlight hue by ~120 deg",
          70.0 < diff < 170.0, {"hue0": round(h0, 1), "hue120": round(h120, 1), "measured_shift": round(diff, 1)})

    # 3. seed changes output; determinism bit-exact
    sa = ll.render_light_leak_rgba(W, H, 30, DUR, seed="alpha")
    sb = ll.render_light_leak_rgba(W, H, 30, DUR, seed="beta")
    sa2 = ll.render_light_leak_rgba(W, H, 30, DUR, seed="alpha")
    check("seed changes leak pattern; identical seed gives bit-identical bytes",
          hashlib.sha256(sa).digest() != hashlib.sha256(sb).digest() and sa == sa2)

    # 4. <TransitionSeries.Overlay> pixel-exact endpoint behavior on real native Rattle scene
    scene = (
        "CONFIG 320 180 30 90\n"
        "BG 0 90 20 30 60 30 50 90\n"
        "RECT 0 90 40 40 80 80 50 50 4 230 120 40 255 0\n"
        "CIRCLE 0 90 220 90 240 90 30 35 40 200 220 255 1\n"
    )
    body = "\n".join(ln for ln in scene.splitlines() if ln.split() and ln.split()[0] != "RENDER") + "\n"
    raw0 = subprocess.run(["/home/antigravity/remotion-rattle/build/remotion-rattle"],
                          input=("RENDER raw 0 1\n" + body).encode(), capture_output=True, timeout=60)
    raw30 = subprocess.run(["/home/antigravity/remotion-rattle/build/remotion-rattle"],
                           input=("RENDER raw 30 31\n" + body).encode(), capture_output=True, timeout=60)
    assert raw0.returncode == 0 and raw30.returncode == 0
    ov0 = ll.composite_over_rgb24(raw0.stdout, ll.render_light_leak_rgba(320, 180, 0, 60, seed="overlay"), 320, 180)
    ov30 = ll.composite_over_rgb24(raw30.stdout, ll.render_light_leak_rgba(320, 180, 30, 60, seed="overlay"), 320, 180)
    check("<TransitionSeries.Overlay>: endpoint leak leaves native Rattle frame byte-identical; mid-frame changes pixels",
          ov0 == raw0.stdout and ov30 != raw30.stdout,
          {"endpoint_exact_match": ov0 == raw0.stdout, "mid_changed": ov30 != raw30.stdout})

    # 5. Save sample PNGs for visual inspection
    out_dir = "/tmp/light_leaks_out"
    os.makedirs(out_dir, exist_ok=True)
    ll.render_light_leak_png(640, 360, 30, 60, os.path.join(out_dir, "leak_hue0.png"), seed="leak-a", hue_shift_deg=0)
    ll.render_light_leak_png(640, 360, 30, 60, os.path.join(out_dir, "leak_hue120.png"), seed="leak-a", hue_shift_deg=120)
    # Composite overlay preview PNG on real Rattle background
    raw_mid_big = subprocess.run(["/home/antigravity/remotion-rattle/build/remotion-rattle"],
                                 input=("RENDER raw 30 31\n" + body).encode(), capture_output=True, timeout=60)
    Image.frombytes("RGB", (320, 180), ov30).save(os.path.join(out_dir, "leak_overlay_mid.png"), format="PNG")

    # 6. Video render via Rattle + C overlay -> MP4 -> ffprobe
    mp4_path = os.path.join(out_dir, "leak_overlay.mp4")
    info = ll.render_light_leak_overlay_video(scene, 0, 24, mp4_path, duration_in_frames=24, hue_shift_deg=30)
    pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                         "-show_entries", "stream=width,height,codec_name,nb_read_frames", "-of", "json", mp4_path],
                        capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    vs = json.loads(pr.stdout)["streams"][0]
    check("light-leak overlay MP4 video over native Rattle renders exact 24 frames at 320x180",
          vs.get("codec_name") == "h264" and vs.get("width") == 320 and vs.get("height") == 180 and int(vs.get("nb_read_frames", 0)) == 24,
          {"ffprobe": vs, "bytes": os.path.getsize(mp4_path)})

    # 7. SkSL shader string sanity (balanced braces, entry signature, uniforms)
    sksl = ll.light_leak_sksl(hue_shift_deg=45, intensity=0.9)
    sk_ok = "half4 main(float2 p)" in sksl and sksl.count("{") == sksl.count("}") and "hueRotate" in sksl and len(sksl) > 800
    open(os.path.join(out_dir, "light_leak.sksl"), "w").write(sksl)
    check("SkSL fragment shader export valid structure (saved light_leak.sksl for SkSL VM cross-test)", sk_ok, {"bytes": len(sksl)})

    # 8. raw RGB24 files on disk = 0 in our output dir
    raws = [f for f in os.listdir(out_dir) if f.endswith(".rgb24")]
    check("0 raw RGB24 dump files written to disk", len(raws) == 0, raws)

    passed = sum(1 for x in results if x)
    print(f"=== LIGHT LEAKS: {passed}/{len(results)} passed ===")
    print("PNG_PATHS:", [os.path.join(out_dir, n) for n in ("leak_hue0.png", "leak_hue120.png", "leak_overlay_mid.png")])
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
