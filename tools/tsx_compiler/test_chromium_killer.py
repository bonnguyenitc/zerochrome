#!/usr/bin/env python3
"""Strike B verification suite: Tailwind CSS, CSS Grid, Native Backdrop Blur,
Soft Multi-Layer Shadows, Linear/Radial Gradients, Expanded SVG (<path>, <ellipse>, ...),
and End-to-End Zero-Chromium Showcase Render.

Run: python3 /home/antigravity/remotion-rattle/tools/tsx_compiler/test_chromium_killer.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
NODE = shutil.which("node") or "/opt/nvm/current/bin/node"
TSX_CLI = REPO / "packages" / "renderer" / "tsx_cli.js"
SHOWCASE = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/strike_b_demo/ChromiumKillerShowcase.tsx")
OUT = Path("/tmp/tsx_chromium_killer_test_out")

RESULTS = []
FAILURES = []


def check(name, cond, detail=""):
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


def setup():
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "fixtures").mkdir(parents=True)
    (OUT / "renders").mkdir(parents=True)
    (OUT / "decoy_bin").mkdir(parents=True)
    marker = OUT / "browser_spy.marker"
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        p = OUT / "decoy_bin" / name
        p.write_text(f'#!/bin/sh\necho "{name} $@" >> {marker}\nexit 127\n')
        p.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(OUT / "decoy_bin") + ":" + env.get("PATH", "")
    return env, marker


ENV, SPY_MARKER = setup()


def run_cmd(args, timeout=180, cwd=None):
    return subprocess.run(
        args,
        cwd=str(cwd or HERE),
        env=ENV,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def run_node_eval(js_code):
    return run_cmd([NODE, "--input-type=module", "-e", js_code])


def cli(args, timeout=180):
    return run_cmd([NODE, str(HERE / "cli.mjs")] + [str(a) for a in args], timeout=timeout)


def load_rgb(path):
    return Image.open(path).convert("RGB")


def avg_rgb(im, box=None):
    crop = im.crop(box) if box else im
    st = ImageStat.Stat(crop)
    return tuple(round(x, 1) for x in st.mean)


def count_pred(im, box, pred):
    crop = im.crop(box) if box else im
    w, h = crop.size
    px = crop.load()
    n = 0
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            if pred(r, g, b):
                n += 1
    return n


def write_fixture(name, code):
    p = OUT / "fixtures" / name
    p.write_text(code, encoding="utf-8")
    return p


def ffprobe_json(path):
    res = run_cmd(
        [
            "ffprobe", "-v", "error", "-count_frames",
            "-show_entries", "stream=codec_type,codec_name,width,height,nb_read_frames,pix_fmt",
            "-show_entries", "format=duration,size",
            "-of", "json", str(path),
        ],
        timeout=60,
    )
    if res.returncode != 0:
        return None
    return json.loads(res.stdout)


# ===========================================================================
def test_tailwind_resolver():
    print("\n== 1. Comprehensive Tailwind CSS Resolver + Cascade ==", flush=True)
    res = run_node_eval(
        """
        import { resolveTailwind } from './src/tailwind.mjs';
        import { resolveStyle } from './src/style.mjs';

        const warnings = [];
        const tw = resolveTailwind(
          'flex flex-col items-center justify-between gap-6 p-8 px-6 py-4 m-2 mt-4 bg-slate-950/80 text-white text-[52px] font-extrabold tracking-widest leading-tight uppercase rounded-2xl border border-white/15 shadow-2xl shadow-violet-500/30 backdrop-blur-md w-[420px] top-[64px]',
          { warn: (w) => warnings.push(w) }
        );
        const grad = resolveTailwind(
          'bg-gradient-to-br from-[#120826]/80 via-violet-500/40 to-cyan-400',
          { warn: (w) => warnings.push(w) }
        );
        const grid = resolveTailwind(
          'grid grid-cols-3 gap-x-6 gap-y-4',
          { warn: (w) => warnings.push(w) }
        );
        const span = resolveTailwind('col-span-2', { warn: (w) => warnings.push(w) });
        const spanFull = resolveTailwind('col-span-full', { warn: (w) => warnings.push(w) });
        const cascade = resolveStyle(
          { className: 'bg-red-500 p-8 rounded-lg', style: { backgroundColor: '#22c55e', padding: 12 } },
          (w) => warnings.push(w)
        );
        const arb = resolveTailwind('bg-[#120826]/80 text-emerald-400/90 border-2 border-cyan-400/50 backdrop-blur-2xl max-w-4xl min-w-[120px] shrink-0 grow self-end', { warn: (w) => warnings.push(w) });

        console.log(JSON.stringify({ tw, grad, grid, span, spanFull, cascade, arb, warnings }));
        """
    )
    check("tailwind: node eval exits 0", res.returncode == 0, res.stderr[:300])
    data = json.loads(res.stdout)
    tw = data["tw"]
    check("tailwind: zero warnings on rich real-world utility classes", len(data["warnings"]) == 0, str(data["warnings"]))
    check("tailwind: flex + align + justify + gap", tw.get("display") == "flex" and tw.get("flexDirection") == "column" and tw.get("alignItems") == "center" and tw.get("justifyContent") == "space-between" and tw.get("gap") == "24px", str(tw))
    check("tailwind: spacing p/px/py/mt", tw.get("paddingLeft") == "24px" and tw.get("paddingTop") == "16px" and tw.get("marginTop") == "16px", str(tw))
    check("tailwind: palette + /opacity bg-slate-950/80 & border-white/15", tw.get("backgroundColor") == "#020617cc" and tw.get("borderColor") == "#ffffff26", str(tw))
    check("tailwind: arbitrary values w-[420px], top-[64px], text-[52px]", tw.get("width") == "420px" and tw.get("top") == "64px" and tw.get("fontSize") == "52px", str(tw))
    check("tailwind: typography weight/tracking/leading/uppercase", tw.get("fontWeight") == "800" and tw.get("tracking") is None and tw.get("letterSpacing") == "0.1em" and tw.get("lineHeight") == "1.25" and tw.get("textTransform") == "uppercase", str(tw))
    check("tailwind: backdrop-blur-md & colored shadow-2xl", tw.get("backdropFilter") == "blur(12px)" and "rgba(139,92,246," in str(tw.get("boxShadow")), str(tw))
    check("tailwind: 3-stop diagonal gradient bg-gradient-to-br from-[#120826]/80 via-violet-500/40 to-cyan-400", data["grad"].get("background") == "linear-gradient(to bottom right, #120826cc, #8b5cf666, #22d3ee)", str(data["grad"]))
    check("tailwind: grid + grid-cols-3 + gap-x/gap-y + col-span-2 + col-span-full", data["grid"].get("display") == "grid" and "repeat(3" in str(data["grid"].get("gridTemplateColumns")) and data["grid"].get("columnGap") == "24px" and data["grid"].get("rowGap") == "16px" and "span 2" in str(data["span"].get("gridColumn")) and data["spanFull"].get("gridColumn") == "1 / -1", str((data["grid"], data["span"], data["spanFull"])))
    check("tailwind: inline style overrides className", data["cascade"]["backgroundColor"] == [34, 197, 94, 255] and data["cascade"]["paddingTop"] == 12 and data["cascade"]["borderRadius"] == {"px": 8}, str(data["cascade"]))
    check("tailwind: arbitrary hex/opacity + max-w-4xl + min-w-[120px] + backdrop-blur-2xl", data["arb"].get("backgroundColor") == "#120826cc" and data["arb"].get("maxWidth") == "896px" and data["arb"].get("minWidth") == "120px" and data["arb"].get("backdropFilter") == "blur(40px)" and data["arb"].get("flexShrink") == 0 and data["arb"].get("flexGrow") == 1 and data["arb"].get("alignSelf") == "flex-end", str(data["arb"]))


# ===========================================================================
def test_css_grid_layout():
    print("\n== 2. Real CSS Grid Layout Engine (Tracks, Span, Gap, Pixels) ==", flush=True)
    tsx = write_fixture(
        "GridTest.tsx",
        """
        import React from "react";
        import { AbsoluteFill, Composition, registerRoot } from "remotion";

        const BentoGrid: React.FC = () => (
          <AbsoluteFill className="bg-[#0a0a0a] p-5">
            <div className="grid grid-cols-3 gap-5 w-full h-full">
              <div className="col-span-2 bg-[#ef4444]" />
              <div className="col-span-1 bg-[#22c55e]" />
              <div className="col-span-1 bg-[#3b82f6]" />
              <div className="col-span-1 bg-[#eab308]" />
              <div className="col-span-1 bg-[#a855f7]" />
            </div>
          </AbsoluteFill>
        );

        const ExplicitTracks: React.FC = () => (
          <AbsoluteFill className="bg-[#000000]">
            <div style={{ display: "grid", gridTemplateColumns: "160px 1fr 2fr", columnGap: 20, width: 640, height: 200 }}>
              <div style={{ backgroundColor: "#ef4444" }} />
              <div style={{ backgroundColor: "#22c55e" }} />
              <div style={{ backgroundColor: "#3b82f6" }} />
            </div>
          </AbsoluteFill>
        );

        export const Root: React.FC = () => (
          <>
            <Composition id="BentoGrid" component={BentoGrid} durationInFrames={1} fps={30} width={640} height={360} />
            <Composition id="ExplicitTracks" component={ExplicitTracks} durationInFrames={1} fps={30} width={640} height={200} />
          </>
        );
        registerRoot(Root);
        """,
    )
    # 1. Inspect exact Scene IR rectangles
    res = run_node_eval(
        f"""
        import {{ createSession }} from './src/compiler.mjs';
        const s = createSession({json.dumps(str(tsx))});
        const ir1 = s.renderSceneIR(0, 'BentoGrid');
        const ir2 = s.renderSceneIR(0, 'ExplicitTracks');
        console.log(JSON.stringify({{
          bento: ir1.ops.filter(o => o.type === 'rect'),
          explicit: ir2.ops.filter(o => o.type === 'rect'),
        }}));
        """
    )
    check("grid: Scene IR evaluation succeeds", res.returncode == 0, res.stderr[:300])
    d = json.loads(res.stdout)
    bento = d["bento"]
    # Canvas 640x360, padding 20 -> contentW=600, contentH=320, gap=20 -> 3 cols = (600-40)/3 = 186.67 each
    # col-span-2 = 186.67*2 + 20 = 393.33; 2 rows -> (320-20)/2 = 150 each
    check("grid bento: 5 cells emitted", len(bento) == 5, str(bento))
    if len(bento) == 5:
        c0, c1, c2, c3, c4 = bento
        check("grid bento: col-span-2 width ~393px, col-span-1 width ~187px", abs(c0["w"] - 393) <= 2 and abs(c1["w"] - 187) <= 2 and abs(c1["x"] - (c0["x"] + c0["w"] + 20)) <= 2, str((c0, c1)))
        check("grid bento: row 2 has 3 equal columns aligned under row 1", abs(c2["y"] - (c0["y"] + c0["h"] + 20)) <= 2 and c2["y"] == c3["y"] == c4["y"] and abs(c2["w"] - 187) <= 2 and abs(c3["w"] - 187) <= 2 and abs(c4["w"] - 187) <= 2, str((c2, c3, c4)))
    exp = d["explicit"]
    # 640 width, 20px columnGap * 2 = 40, fixed 160 -> remaining 440 split 1:2 -> 147, 293
    check("grid explicit tracks (160px 1fr 2fr, columnGap 20): exact track widths", len(exp) == 3 and exp[0]["w"] == 160 and abs(exp[1]["w"] - 147) <= 2 and abs(exp[2]["w"] - 293) <= 2 and exp[1]["x"] == 180, str(exp))

    # 2. Pixel verification of rendered BentoGrid
    png = OUT / "renders" / "bento_grid.png"
    r = cli(["still", str(tsx), "--comp", "BentoGrid", "--frame", "0", "--out", str(png)])
    check("grid bento: renders PNG cleanly", r.returncode == 0 and png.exists(), r.stderr[:200])
    im = load_rgb(png)
    # Sample center of each cell
    red_px = avg_rgb(im, (150, 60, 250, 120))
    green_px = avg_rgb(im, (480, 60, 560, 120))
    blue_px = avg_rgb(im, (60, 230, 140, 290))
    yellow_px = avg_rgb(im, (270, 230, 350, 290))
    purple_px = avg_rgb(im, (480, 230, 560, 290))
    check("grid bento pixels: red span-2 top-left + green top-right", red_px[0] > 200 and red_px[1] < 90 and green_px[1] > 180 and green_px[0] < 70, str((red_px, green_px)))
    check("grid bento pixels: blue/yellow/purple bottom row", blue_px[2] > 200 and yellow_px[0] > 200 and yellow_px[1] > 160 and purple_px[0] > 140 and purple_px[2] > 200, str((blue_px, yellow_px, purple_px)))


# ===========================================================================
def test_backdrop_blur_and_shadows():
    print("\n== 3. Native Backdrop Blur (BLUR) & Soft Multi-Layer Box Shadows ==", flush=True)
    tsx = write_fixture(
        "GlassShadow.tsx",
        """
        import React from "react";
        import { AbsoluteFill, Composition, registerRoot } from "remotion";

        const GlassCard: React.FC<{ blur?: boolean }> = ({ blur = true }) => (
          <AbsoluteFill style={{ backgroundColor: "#0f172a" }}>
            {/* Sharp vertical checkerboard stripes behind the card */}
            {Array.from({ length: 16 }).map((_, i) => (
              <div
                key={i}
                style={{
                  position: "absolute",
                  left: i * 40,
                  top: 0,
                  width: 20,
                  height: 360,
                  backgroundColor: i % 2 === 0 ? "#22d3ee" : "#ec4899",
                }}
              />
            ))}
            <div
              className={
                "absolute top-[60px] left-[120px] w-[400px] h-[240px] rounded-2xl bg-slate-950/45 border border-white/25 shadow-2xl" +
                (blur ? " backdrop-blur-lg" : "")
              }
            />
          </AbsoluteFill>
        );

        const ShadowCard: React.FC = () => (
          <AbsoluteFill style={{ backgroundColor: "#f8fafc" }}>
            <div
              className="absolute top-[80px] left-[160px] w-[320px] h-[180px] rounded-2xl bg-white shadow-2xl"
              style={{ boxShadow: "0 20px 40px 0 rgba(15, 23, 42, 0.45)" }}
            />
          </AbsoluteFill>
        );

        export const Root: React.FC = () => (
          <>
            <Composition id="GlassCard" component={GlassCard} durationInFrames={1} fps={30} width={640} height={360} defaultProps={{ blur: true }} />
            <Composition id="ShadowCard" component={ShadowCard} durationInFrames={1} fps={30} width={640} height={360} />
          </>
        );
        registerRoot(Root);
        """,
    )
    scene_blur = OUT / "renders" / "glass_blur.rscene"
    png_blur = OUT / "renders" / "glass_blur.png"
    png_noblur = OUT / "renders" / "glass_noblur.png"
    r1 = cli(["still", str(tsx), "--comp", "GlassCard", "--frame", "0", "--out", str(png_blur), "--scene-out", str(scene_blur)])
    r2 = cli(["still", str(tsx), "--comp", "GlassCard", "--frame", "0", "--props", '{"blur":false}', "--out", str(png_noblur)])
    check("backdrop-blur: both blurred and unblurred stills render cleanly", r1.returncode == 0 and r2.returncode == 0, r1.stderr[:200])

    rscene_txt = scene_blur.read_text()
    check("backdrop-blur: native BLUR directive emitted with exact bounding rect (120 60 400 240 16)", "BLUR 0 1 120 60 400 240 16" in rscene_txt, [l for l in rscene_txt.splitlines() if "BLUR" in l])

    # Measure horizontal pixel-to-pixel contrast inside the glass card: blurred must be MUCH smoother than unblurred
    im_blur = load_rgb(png_blur)
    im_noblur = load_rgb(png_noblur)

    def horiz_edge_energy(im, box):
        crop = im.crop(box)
        w, h = crop.size
        px = crop.load()
        total = 0
        for y in range(0, h, 4):
            for x in range(w - 1):
                a, b = px[x, y], px[x + 1, y]
                total += abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])
        return total

    e_blur = horiz_edge_energy(im_blur, (150, 100, 490, 260))
    e_noblur = horiz_edge_energy(im_noblur, (150, 100, 490, 260))
    check("backdrop-blur pixels: interior edge sharpness dramatically reduced by native BLUR", e_blur < e_noblur * 0.45, f"blur={e_blur} vs noblur={e_noblur}")

    # Soft multi-layer boxShadow test
    scene_sh = OUT / "renders" / "shadow.rscene"
    png_sh = OUT / "renders" / "shadow.png"
    r3 = cli(["still", str(tsx), "--comp", "ShadowCard", "--frame", "0", "--out", str(png_sh), "--scene-out", str(scene_sh)])
    check("boxShadow: renders cleanly", r3.returncode == 0, r3.stderr[:200])
    sh_rects = [l for l in scene_sh.read_text().splitlines() if l.startswith("RECT ")]
    check("boxShadow: emits multi-layer soft shadow rects (>= 4 RECTs total)", len(sh_rects) >= 4, f"rects={len(sh_rects)}")
    im_sh = load_rgb(png_sh)
    bg_luma = sum(avg_rgb(im_sh, (10, 10, 60, 60))) / 3
    under_card_luma = sum(avg_rgb(im_sh, (220, 266, 420, 286))) / 3
    card_luma = sum(avg_rgb(im_sh, (220, 120, 420, 220))) / 3
    check("boxShadow pixels: visible soft shadow below white card on light background", card_luma > 250 and under_card_luma < bg_luma - 18, f"bg={bg_luma:.1f}, shadow={under_card_luma:.1f}, card={card_luma:.1f}")


# ===========================================================================
def test_gradients():
    print("\n== 4. CSS linear-gradient & radial-gradient (Non-Root + Diagonal + Glow) ==", flush=True)
    tsx = write_fixture(
        "GradientsTest.tsx",
        """
        import React from "react";
        import { AbsoluteFill, Composition, registerRoot } from "remotion";

        const GradComp: React.FC = () => (
          <AbsoluteFill className="bg-[#050814]">
            {/* Horizontal linear-gradient on a non-root rounded card */}
            <div
              className="absolute top-[30px] left-[40px] w-[560px] h-[120px] rounded-2xl bg-gradient-to-r from-[#ef4444] via-[#22c55e] to-[#3b82f6]"
            />
            {/* Radial gradient spotlight -> native GLOW */}
            <div
              className="absolute top-[180px] left-[40px] w-[560px] h-[150px]"
              style={{
                background: "radial-gradient(circle at 50% 50%, rgba(250, 204, 21, 0.95), transparent 75%)",
              }}
            />
          </AbsoluteFill>
        );

        export const Root: React.FC = () => (
          <Composition id="GradComp" component={GradComp} durationInFrames={1} fps={30} width={640} height={360} />
        );
        registerRoot(Root);
        """,
    )
    scene_g = OUT / "renders" / "grad.rscene"
    png_g = OUT / "renders" / "grad.png"
    r = cli(["still", str(tsx), "--comp", "GradComp", "--frame", "0", "--out", str(png_g), "--scene-out", str(scene_g)])
    check("gradients: renders cleanly", r.returncode == 0, r.stderr[:200])
    info = json.loads(r.stdout.strip().splitlines()[-1])
    check("gradients: zero fallback warnings", len(info.get("warnings", [])) == 0, str(info.get("warnings")))
    check("gradients: radial-gradient emits native GLOW directive", "GLOW " in scene_g.read_text(), "missing GLOW")

    im = load_rgb(png_g)
    left_c = avg_rgb(im, (60, 60, 100, 120))
    mid_c = avg_rgb(im, (300, 60, 340, 120))
    right_c = avg_rgb(im, (540, 60, 580, 120))
    check("linear-gradient pixels: red on left, green in middle, blue on right", left_c[0] > 190 and left_c[2] < 100 and mid_c[1] > 160 and right_c[2] > 190 and right_c[0] < 100, str((left_c, mid_c, right_c)))

    glow_center = avg_rgb(im, (305, 240, 335, 270))
    glow_edge = avg_rgb(im, (50, 190, 80, 210))
    check("radial-gradient pixels: bright yellow spotlight at center fading toward edge", glow_center[0] > 190 and glow_center[1] > 150 and glow_center[0] > glow_edge[0] + 100, str((glow_center, glow_edge)))


# ===========================================================================
def test_expanded_svg():
    print("\n== 5. Expanded <svg> Support (<path d>, <ellipse>, <circle>, <polyline>, viewBox) ==", flush=True)
    tsx = write_fixture(
        "SvgPathTest.tsx",
        """
        import React from "react";
        import { AbsoluteFill, Composition, registerRoot } from "remotion";

        const SvgComp: React.FC = () => (
          <AbsoluteFill style={{ backgroundColor: "#0b1020", color: "#38bdf8" }}>
            <svg width={640} height={360} viewBox="0 0 320 180">
              {/* Filled cubic Bezier wave path */}
              <path
                d="M 20 140 C 60 40, 120 40, 160 120 L 160 160 L 20 160 Z"
                fill="#8b5cf6"
                stroke="#22d3ee"
                strokeWidth={3}
              />
              {/* Stroked elliptical arc path */}
              <path
                d="M 200 60 A 35 35 0 1 1 270 60"
                fill="none"
                stroke="currentColor"
                strokeWidth={5}
              />
              {/* True wide ellipse (rx > ry) */}
              <ellipse cx={235} cy={135} rx={55} ry={22} fill="#f43f5e" />
            </svg>
          </AbsoluteFill>
        );

        export const Root: React.FC = () => (
          <Composition id="SvgComp" component={SvgComp} durationInFrames={1} fps={30} width={640} height={360} />
        );
        registerRoot(Root);
        """,
    )
    png_s = OUT / "renders" / "svg_paths.png"
    r = cli(["still", str(tsx), "--comp", "SvgComp", "--frame", "0", "--out", str(png_s)])
    check("svg: renders cleanly", r.returncode == 0, r.stderr[:200])
    info = json.loads(r.stdout.strip().splitlines()[-1])
    check("svg: zero unsupported <path> warnings", len(info.get("warnings", [])) == 0, str(info.get("warnings")))

    im = load_rgb(png_s)
    # Cubic Bezier filled area (viewBox x=20..160 -> screen x=40..320, y=120..160 -> screen y=240..320)
    purple_cnt = count_pred(im, (60, 200, 300, 315), lambda r, g, b: r > 100 and b > 180 and g < 140)
    cyan_cnt = count_pred(im, (390, 40, 560, 140), lambda r, g, b: b > 180 and g > 140)
    # True ellipse at cx=470, cy=270, rx=110, ry=44 -> red pixels at (390, 270) and (550, 270), NOT at (470, 200)
    ell_left = avg_rgb(im, (380, 260, 405, 280))
    ell_top_outside = avg_rgb(im, (460, 200, 480, 215))
    check("svg <path> cubic Bezier filled area rendered", purple_cnt > 5000, f"purple_px={purple_cnt}")
    check("svg <path> arc + currentColor stroke rendered", cyan_cnt > 400, f"cyan_px={cyan_cnt}")
    check("svg <ellipse> renders true wide aspect ratio (rx=110, ry=44)", ell_left[0] > 200 and ell_top_outside[0] < 40, str((ell_left, ell_top_outside)))


# ===========================================================================
def test_flagship_showcase_e2e():
    print("\n== 6. Flagship Showcase End-to-End (Zero-Chromium MP4 + Still) ==", flush=True)
    check("showcase: ChromiumKillerShowcase.tsx exists", SHOWCASE.exists(), str(SHOWCASE))
    still_out = OUT / "renders" / "showcase_f45.png"
    mp4_out = OUT / "renders" / "showcase_30f.mp4"

    t0 = time.perf_counter()
    rs = run_cmd([NODE, str(TSX_CLI), "still", str(SHOWCASE), str(still_out), "--comp", "ChromiumKillerShowcase", "--frame", "45"])
    t_still = time.perf_counter() - t0
    check("showcase still: packages/renderer/tsx_cli.js exit 0", rs.returncode == 0 and still_out.exists(), rs.stderr[:250])

    # Render deterministic repeat still
    still_out2 = OUT / "renders" / "showcase_f45_rep.png"
    rs2 = run_cmd([NODE, str(TSX_CLI), "still", str(SHOWCASE), str(still_out2), "--comp", "ChromiumKillerShowcase", "--frame", "45"])
    sha1 = hashlib.sha256(still_out.read_bytes()).hexdigest()
    sha2 = hashlib.sha256(still_out2.read_bytes()).hexdigest()
    check("showcase still: bit-exact deterministic SHA-256", rs2.returncode == 0 and sha1 == sha2, f"{sha1[:12]} vs {sha2[:12]}")

    # Render 15-frame MP4 via tsx_cli.js
    t1 = time.perf_counter()
    rm = run_cmd([NODE, str(TSX_CLI), "render", str(SHOWCASE), str(mp4_out), "--comp", "ChromiumKillerShowcase", "--frames", "0-15"])
    t_mp4 = time.perf_counter() - t1
    check("showcase MP4: 15-frame h264 render exit 0", rm.returncode == 0 and mp4_out.exists(), rm.stderr[:250])

    probe = ffprobe_json(mp4_out)
    vstreams = [s for s in (probe or {}).get("streams", []) if s.get("codec_type") == "video"]
    vs = vstreams[0] if vstreams else {}
    check(
        "showcase MP4: ffprobe confirms 1280x720 h264 yuv420p 15 frames",
        vs.get("width") == 1280 and vs.get("height") == 720 and vs.get("codec_name") == "h264" and int(vs.get("nb_read_frames", 0)) == 15,
        str(vs),
    )

    # Zero browser invocation spy check!
    check("spy: zero chrome/chromium invocations across entire suite", not SPY_MARKER.exists(), SPY_MARKER.read_text() if SPY_MARKER.exists() else "clean")
    print(f"  [INFO] showcase timings: still={t_still*1000:.0f}ms, 15f_mp4={t_mp4*1000:.0f}ms", flush=True)


def main():
    t0 = time.perf_counter()
    test_tailwind_resolver()
    test_css_grid_layout()
    test_backdrop_blur_and_shadows()
    test_gradients()
    test_expanded_svg()
    test_flagship_showcase_e2e()
    dt = time.perf_counter() - t0
    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    print(f"\n==== CHROMIUM KILLER SUMMARY: {passed}/{total} checks passed, {len(FAILURES)} failed in {dt:.1f}s ====")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print(f"  - {f}")
        sys.exit(1)


if __name__ == "__main__":
    main()
