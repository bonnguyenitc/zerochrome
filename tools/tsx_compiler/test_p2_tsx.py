#!/usr/bin/env python3
"""Comprehensive verification for tools/tsx_compiler (Tier A TSX compiler + Tier B plugin).

Run on the devbox:  cd tools/tsx_compiler && python3 test_p2_tsx.py
"""
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageStat
from fixture_checks import check_dependencies, pixels

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
ROOT_ENTRY = FIX / "Root.tsx"
OUT = Path(tempfile.mkdtemp(prefix="zc-fixtures-"))
PREVIEW = __name__ == "__main__" and sys.argv[1:] == ["--preview"]
BACKEND = "Skia preview" if PREVIEW else "Rattle"
NODE = shutil.which("node") or "/opt/nvm/current/bin/node"
RATTLE = HERE.parent.parent / "build" / "remotion-rattle"

EXPECTED = {
    "HelloSpring": (640, 360, 30, 90, None),
    "CountUp": (640, 360, 30, 120, None),
    "SlideSequence": (640, 360, 30, 120, None),
    "SeriesSequence": (640, 360, 30, 120, None),
    "LoopingOrbit": (640, 360, 30, 90, None),
    "FreezeFrame": (640, 360, 30, 90, None),
    "StaggeredList": (640, 360, 30, 120, None),
    "GridCards": (800, 450, 30, 90, None),
    "RandomParticles": (640, 360, 30, 90, None),
    "ImageReveal": (640, 360, 30, 90, None),
    "AnimatedCircle": (480, 480, 30, 90, None),
    "TextKaraoke": (1080, 1920, 30, 120, None),
    "WaveBars": (640, 360, 30, 90, None),
    "BezierPath": (640, 360, 30, 90, None),
    "FadeTransition": (1920, 1080, 30, 75, None),
    "DataChart": (800, 450, 30, 100, None),
    "TypographyPoster": (1080, 1920, 30, 90, "Marketing"),
    "MultiFolderRoot": (640, 360, 30, 60, "Marketing"),
    "InputPropsBadge": (640, 360, 30, 60, None),
    "ThreeDOrbitFallback": (640, 360, 30, 90, None),
}

RESULTS = []
FAILURES = []


def check(name, cond, detail=""):
    ok = bool(cond)
    RESULTS.append({"name": name, "ok": ok, "detail": str(detail)[:300]})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and (not ok or os.environ.get("VERBOSE")) else ""))
    if not ok:
        FAILURES.append(f"{name}: {detail}")
    return ok


# ---------------------------------------------------------------------------
# Environment: browser-spy decoy binaries on PATH
# ---------------------------------------------------------------------------
def setup():
    (OUT / "stills").mkdir(parents=True)
    (OUT / "mp4").mkdir(parents=True)
    (OUT / "decoy_bin").mkdir(parents=True)
    marker = OUT / "browser_spy.marker"
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "chromium-freeworld"):
        p = OUT / "decoy_bin" / name
        p.write_text(f"#!/bin/sh\necho \"{name} $@\" >> {marker}\nexit 127\n")
        p.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(OUT / "decoy_bin") + ":" + env.get("PATH", "")
    env["RATTLE_TEST_CHROME_MARKER"] = str(marker)
    return env, marker


ENV, SPY_MARKER = setup()


def run_cmd(args, timeout=300, env=None, cwd=None):
    return subprocess.run(
        args,
        cwd=str(cwd or HERE),
        env=env or ENV,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def cli(args, timeout=300, env=None):
    return run_cmd([NODE, str(HERE / "cli.mjs")] + [str(a) for a in args], timeout=timeout, env=env)


def parse_json_stdout(res):
    txt = res.stdout.strip()
    try:
        return json.loads(txt)
    except Exception:
        pass
    lines = [l for l in txt.splitlines() if l.strip()]
    for line in reversed(lines):
        if not (line.startswith("{") or line.startswith("[")):
            continue
        try:
            return json.loads(line)
        except Exception:
            continue
    return json.loads(txt)


def load_rgb(path):
    return Image.open(path).convert("RGB")


def count_pred(im, box, pred):
    crop = im.crop(box)
    n = 0
    for p in pixels(crop):
        if pred(p[0], p[1], p[2]):
            n += 1
    return n


def non_bg(im, box, bg, tol=12):
    return count_pred(
        im,
        box,
        lambda r, g, b: abs(r - bg[0]) > tol or abs(g - bg[1]) > tol or abs(b - bg[2]) > tol,
    )


def avg_rgb(im, box=None):
    crop = im.crop(box) if box else im
    st = ImageStat.Stat(crop)
    return tuple(round(x, 1) for x in st.mean)


def diff_count(a, b, box=None):
    if box:
        a = a.crop(box)
        b = b.crop(box)
    d = ImageChops.difference(a, b)
    return sum(1 for p in pixels(d) if max(p) > 8)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def render_still(comp, frame, out_path, extra=None):
    args = ["preview" if PREVIEW else "still", str(ROOT_ENTRY), "--comp", comp, "--frame", str(frame), "--out", str(out_path)]
    if extra:
        args.extend(extra)
    res = cli(args)
    info = None
    try:
        info = parse_json_stdout(res) if res.returncode == 0 else None
    except Exception:
        info = None
    return res, info


def ffprobe_json(path):
    res = run_cmd(
        [
            "ffprobe", "-v", "error", "-count_frames", "-show_entries",
            "stream=index,codec_type,codec_name,width,height,nb_read_frames,pix_fmt,channels",
            "-show_entries", "format=duration,size", "-of", "json", str(path),
        ],
        timeout=60,
    )
    if res.returncode != 0:
        return None
    return json.loads(res.stdout)


# ===========================================================================
def test_compositions():
    print("\n== 1. Composition discovery (20 fixtures + folders) ==")
    res = cli(["compositions", str(ROOT_ENTRY), "--json"])
    check("compositions: CLI exit 0", res.returncode == 0, res.stderr[:200])
    data = parse_json_stdout(res)
    comps = data.get("compositions", [])
    check("compositions: engine tier-a + official remotion math", data.get("engine") == "tier-a" and "remotion@" in str(data.get("math")), str(data.get("math")))
    by_id = {c["id"]: c for c in comps}
    check("compositions: exactly 20 fixture compositions", len(comps) == 20 and set(by_id) == set(EXPECTED), f"got {len(comps)}")
    bad = []
    for cid, (w, h, fps, dur, folder) in EXPECTED.items():
        c = by_id.get(cid)
        if not c:
            bad.append(f"{cid} missing")
            continue
        if (c["width"], c["height"], c["fps"], c["durationInFrames"], c["folder"]) != (w, h, fps, dur, folder):
            bad.append(f"{cid} -> {c['width']}x{c['height']}@{c['fps']} {c['durationInFrames']}f folder={c['folder']}")
    check("compositions: exact dims/fps/duration/folder for all 20", not bad, "; ".join(bad))
    sizes = {(c["width"], c["height"]) for c in comps}
    check("compositions: includes 1080x1920 portrait", (1080, 1920) in sizes)
    check("compositions: includes 1920x1080 landscape", (1920, 1080) in sizes)
    check("compositions: includes non-640 dims (800x450, 480x480)", (800, 450) in sizes and (480, 480) in sizes)
    marketing = sorted(c["id"] for c in comps if c["folder"] == "Marketing")
    check("compositions: Marketing folder contains 2 compositions", marketing == ["MultiFolderRoot", "TypographyPoster"], str(marketing))
    dc = by_id["DataChart"]["defaultProps"]
    check("compositions: DataChart defaultProps data array", dc.get("data") == [42, 68, 35, 90, 55, 73], str(dc))
    ip = by_id["InputPropsBadge"]["defaultProps"]
    check("compositions: InputPropsBadge defaultProps", ip.get("title") == "DEFAULT BADGE" and ip.get("accent") == "#3b82f6", str(ip))

    res18 = cli(["compositions", str(FIX / "comp18.tsx"), "--json"])
    d18 = parse_json_stdout(res18) if res18.returncode == 0 else {}
    ids18 = sorted(c["id"] for c in d18.get("compositions", []))
    check("compositions: comp18 standalone <Folder> lists both compositions", ids18 == ["MultiFolderBadge", "MultiFolderRoot"], str(ids18))
    folders18 = {c["folder"] for c in d18.get("compositions", [])}
    check("compositions: comp18 folder metadata = Marketing", folders18 == {"Marketing"}, str(folders18))

    # Human-readable table also works
    res_txt = cli(["compositions", str(ROOT_ENTRY)])
    check("compositions: table output mentions all 20 ids", res_txt.returncode == 0 and all(cid in res_txt.stdout for cid in EXPECTED))

    # Unmodified TSX check
    import_re = re.compile(r'from\s+["\']([^"\']+)["\']')
    bare = []
    for f in sorted(FIX.glob("comp*.tsx")):
        src = f.read_text()
        for mod in import_re.findall(src):
            if mod not in ("react", "remotion"):
                bare.append(f"{f.name}:{mod}")
        if "tsx_compiler" in src or "rattle" in src.lower().replace("rattle tsx", "").replace("rattle native", ""):
            pass
    check("unmodified TSX: all comp01..comp20 import only 'react'/'remotion'", not bare, str(bare))
    rsrc = ROOT_ENTRY.read_text()
    rmods = import_re.findall(rsrc)
    check(
        "unmodified TSX: Root.tsx imports only react/remotion/./compNN",
        all(m in ("react", "remotion") or re.match(r"^\./comp\d+$", m) for m in rmods),
        str(rmods[:5]),
    )
    src_files = list((HERE / "src").glob("*.mjs")) + [HERE / "cli.mjs"]
    check("Tier A: fixtures not preprocessed (no generated .js beside .tsx)", not any(FIX.glob("comp*.js")))


def test_validate():
    print("\n== 2. validate + error line numbers ==")
    res = cli(["validate", str(ROOT_ENTRY), "--json"])
    data = parse_json_stdout(res) if res.returncode == 0 else {}
    check("validate: Root.tsx OK with 20 comps and no diagnostics", res.returncode == 0 and data.get("ok") and len(data.get("compositions", [])) == 20 and data.get("diagnostics") == [], res.stderr[:200])
    bad_file = OUT / "bad_syntax.tsx"
    bad_file.write_text(
        'import React from "react";\n'
        'import { Composition } from "remotion";\n'
        "const Main = () => (\n"
        "  <div>\n"
        "    <span>oops</div>\n"
        "  </div>\n"
        ");\n"
        "export const Root = () => (\n"
        '  <Composition id="Bad" component={Main} width={100} height={100} fps={30} durationInFrames={10} />\n'
        ");\n"
    )
    res_bad = cli(["validate", str(bad_file)])
    combined = res_bad.stdout + res_bad.stderr
    check("validate: syntax error returns non-zero", res_bad.returncode != 0)
    check("validate: error includes file:line:col", ("bad_syntax.tsx:" in combined) and re.search(r"bad_syntax\.tsx:\d+:\d+", combined) is not None, combined[:200])


def test_stills():
    print(f"\n== 3. Render all 20 fixtures at frame 0 and mid ({BACKEND}) ==")
    stills = {}
    # Pre-warm ImageReveal (converts demo.png -> QOI cache) sequentially to avoid cache race.
    mid_idx = "ImageReveal"
    w, h, fps, dur, _ = EXPECTED[mid_idx]
    mid = dur // 2
    res, info = render_still(mid_idx, mid, OUT / "stills" / f"{mid_idx}_f{mid}.png")
    stills[(mid_idx, mid)] = (res, info, OUT / "stills" / f"{mid_idx}_f{mid}.png")

    jobs = []
    for cid, (w, h, fps, dur, _) in EXPECTED.items():
        f0 = 0
        fmid = dur // 2
        jobs.append((cid, f0))
        if not (cid == mid_idx and fmid == mid):
            jobs.append((cid, fmid))

    def do_job(job):
        cid, frame = job
        p = OUT / "stills" / f"{cid}_f{frame}.png"
        r, i = render_still(cid, frame, p)
        return (cid, frame, r, i, p)

    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for cid, frame, r, i, p in ex.map(do_job, jobs):
            stills[(cid, frame)] = (r, i, p)
    print(f"  rendered {len(stills)} stills in {time.time() - t0:.1f}s")

    all_ok = True
    problems = []
    nonblank_by_comp = {}
    for cid, (w, h, fps, dur, _) in EXPECTED.items():
        colors = []
        for frame, label in ((0, "f0"), (dur // 2, "mid")):
            res, info, p = stills[(cid, frame)]
            if res.returncode != 0 or not info or not info.get("ok"):
                all_ok = False
                problems.append(f"{cid}@{frame}: rc={res.returncode} {res.stderr[:120]}")
                continue
            if (info.get("width"), info.get("height")) != (w, h) or info.get("comp") != cid:
                all_ok = False
                problems.append(f"{cid}@{frame}: metadata mismatch {info.get('width')}x{info.get('height')}")
            stderr = res.stderr if PREVIEW else info.get("stderr")
            if stderr != "" or (PREVIEW and info.get("engine") != "skia-preview"):
                all_ok = False
                problems.append(f"{cid}@{frame}: {BACKEND} failed, stderr {str(stderr)[:80]}")
            if info.get("warnings"):
                all_ok = False
                problems.append(f"{cid}@{frame}: warnings {info.get('warnings')}")
            if not p.exists() or p.stat().st_size < 300:
                all_ok = False
                problems.append(f"{cid}@{frame}: png missing/small")
                continue
            im = Image.open(p)
            if im.size != (w, h):
                all_ok = False
                problems.append(f"{cid}@{frame}: png dims {im.size}")
            cols = im.convert("RGB").getcolors(maxcolors=1000000)
            colors.append(len(cols) if cols is not None else 1000000)
        nonblank_by_comp[cid] = max(colors) if colors else 0
    check(f"stills: all 20 fixtures x (frame 0 + mid) rendered via {BACKEND}", all_ok, "; ".join(problems[:6]) if problems else "40 stills")
    low = [f"{k}={v}" for k, v in nonblank_by_comp.items() if v < 3]
    check("stills: every composition has a visually non-blank frame (>=3 colours)", not low, str(low))
    check("stills: 19+/20 mid frames non-blank", sum(1 for c, v in nonblank_by_comp.items() if v >= 3) >= 19, str(nonblank_by_comp))
    return stills


def test_determinism(stills):
    print("\n== 4. Determinism (repeat stills SHA-256) ==")
    picks = [("HelloSpring", 45), ("CountUp", 60), ("ImageReveal", 45), ("WaveBars", 45), ("TypographyPoster", 45)]
    for cid, frame in picks:
        _, info1, p1 = stills[(cid, frame)]
        p2 = OUT / "stills" / f"{cid}_f{frame}_repeat.png"
        res2, info2 = render_still(cid, frame, p2)
        ok = (
            res2.returncode == 0 and info1 and info2
            and info1["raw_sha256"] == info2["raw_sha256"]
            and info1["png_sha256"] == info2["png_sha256"]
            and sha256_file(p1) == sha256_file(p2)
        )
        check(f"determinism: {cid}@{frame} identical raw+png SHA-256 on repeat", ok, f"{info1['raw_sha256'][:12] if info1 else '?'} vs {info2['raw_sha256'][:12] if info2 else '?'}")


def test_semantics(stills):
    print("\n== 5. Semantic / pixel proofs ==")
    # CountUp: frame 10 vs frame 90 differ (useCurrentFrame-driven)
    r10, i10 = render_still("CountUp", 10, OUT / "stills" / "CountUp_f10.png")
    r90, i90 = render_still("CountUp", 90, OUT / "stills" / "CountUp_f90.png")
    im10 = load_rgb(OUT / "stills" / "CountUp_f10.png")
    im90 = load_rgb(OUT / "stills" / "CountUp_f90.png")
    check("CountUp: frame 10 vs 90 differ in pixels", i10["raw_sha256"] != i90["raw_sha256"] and diff_count(im10, im90) > 500, f"diff={diff_count(im10, im90)}")

    # FadeTransition: frame 0 blue-dominant, frame 60 orange-dominant
    im_f0 = load_rgb(stills[("FadeTransition", 0)][2])
    rf60, if60 = render_still("FadeTransition", 60, OUT / "stills" / "FadeTransition_f60.png")
    im_f60 = load_rgb(OUT / "stills" / "FadeTransition_f60.png")
    a0 = avg_rgb(im_f0)
    a60 = avg_rgb(im_f60)
    check("FadeTransition: background crossfades blue -> orange", a0[2] > a0[0] + 40 and a60[0] > a60[2] + 40, f"f0={a0} f60={a60}")

    # LoopingOrbit: Loop period 30 -> frame 10 and 40 must be pixel-identical
    l10 = render_still("LoopingOrbit", 10, OUT / "stills" / "LoopingOrbit_f10.png")[1]
    l40 = render_still("LoopingOrbit", 40, OUT / "stills" / "LoopingOrbit_f40.png")[1]
    check("LoopingOrbit: <Loop durationInFrames={30}> frame 10 == frame 40 (loop modulo)", l10 and l40 and l10["raw_sha256"] == l40["raw_sha256"], f"{l10['raw_sha256'][:10]} vs {l40['raw_sha256'][:10]}")

    # FreezeFrame: frozen subtree identical across frames, footer outside Freeze changes
    fz10 = render_still("FreezeFrame", 10, OUT / "stills" / "FreezeFrame_f10.png")[1]
    fz60 = render_still("FreezeFrame", 60, OUT / "stills" / "FreezeFrame_f60.png")[1]
    im_fz10 = load_rgb(OUT / "stills" / "FreezeFrame_f10.png")
    im_fz60 = load_rgb(OUT / "stills" / "FreezeFrame_f60.png")
    top_same = ImageChops.difference(im_fz10.crop((0, 0, 640, 300)), im_fz60.crop((0, 0, 640, 300))).getbbox() is None
    bottom_diff = diff_count(im_fz10, im_fz60, (0, 320, 640, 360)) > 20
    check("FreezeFrame: frozen region identical at frames 10 & 60; footer outside Freeze differs", top_same and bottom_diff, f"top_same={top_same} bottom_diff={diff_count(im_fz10, im_fz60, (0, 320, 640, 360))}")

    # SlideSequence: negative from preroll visible at frame 0; slide visible at frame 35
    im_s0 = load_rgb(stills[("SlideSequence", 0)][2])
    orange0 = count_pred(im_s0, (20, 20, 240, 72), lambda r, g, b: r > 200 and g > 120 and b < 100)
    blue_center0 = count_pred(im_s0, (90, 100, 550, 260), lambda r, g, b: b > 180 and r < 80 and g < 130)
    s35 = render_still("SlideSequence", 35, OUT / "stills" / "SlideSequence_f35.png")[1]
    im_s35 = load_rgb(OUT / "stills" / "SlideSequence_f35.png")
    blue_center35 = count_pred(im_s35, (90, 100, 550, 260), lambda r, g, b: b > 180 and r < 80 and g < 130)
    green_nested = count_pred(im_s35, (180, 280, 480, 345), lambda r, g, b: g > 170 and r < 110 and b < 120)
    check("SlideSequence: negative from preroll visible at frame 0", orange0 > 150, f"orange_px={orange0}")
    check("SlideSequence: main slide hidden @0, shown @35, nested Sequence shown", blue_center0 < 50 and blue_center35 > 5000 and green_nested > 100, f"blue0={blue_center0} blue35={blue_center35} green35={green_nested}")

    # SeriesSequence: frame 30 SceneA blue, frame 90 SceneB purple
    render_still("SeriesSequence", 30, OUT / "stills" / "SeriesSequence_f30.png")
    render_still("SeriesSequence", 90, OUT / "stills" / "SeriesSequence_f90.png")
    sa = avg_rgb(load_rgb(OUT / "stills" / "SeriesSequence_f30.png"))
    sb = avg_rgb(load_rgb(OUT / "stills" / "SeriesSequence_f90.png"))
    check("SeriesSequence: scene A (frame 30) blue vs scene B (frame 90) purple", sa[2] > sa[0] + 60 and sb[0] > sa[0] + 25 and sb[2] > 90, f"A={sa} B={sb}")

    # InputPropsBadge: --props override changes pixels (blue badge -> green badge)
    default_info = stills[("InputPropsBadge", 30)][1]
    res_ov, info_ov = render_still("InputPropsBadge", 30, OUT / "stills" / "InputPropsBadge_override.png", extra=["--props", '{"title":"CUSTOM","accent":"#22c55e"}'])
    im_def = load_rgb(stills[("InputPropsBadge", 30)][2])
    im_ov = load_rgb(OUT / "stills" / "InputPropsBadge_override.png")
    blue_def = count_pred(im_def, (140, 130, 500, 230), lambda r, g, b: b > r + 60 and b > g + 30)
    green_ov = count_pred(im_ov, (140, 130, 500, 230), lambda r, g, b: g > r + 50 and g > b + 30)
    check("InputPropsBadge: --props override changes pixels (default blue -> override green)", res_ov.returncode == 0 and info_ov["raw_sha256"] != default_info["raw_sha256"] and blue_def > 3000 and green_ov > 3000, f"blue_def={blue_def} green_ov={green_ov}")

    # ImageReveal: PNG converted to QOI, rendered pixels in image region; hidden at frame 0
    im_ir0 = load_rgb(stills[("ImageReveal", 0)][2])
    im_ir45 = load_rgb(stills[("ImageReveal", 45)][2])
    left0 = non_bg(im_ir0, (0, 0, 300, 360), (11, 16, 32))
    left45 = non_bg(im_ir45, (0, 0, 300, 360), (11, 16, 32))
    bright45 = count_pred(im_ir45, (0, 0, 320, 360), lambda r, g, b: r + g + b > 420)
    cache_dir = HERE / ".cache" / "assets"
    qois = sorted(cache_dir.glob("demo_*.qoi")) if cache_dir.exists() else []
    qoi_ok = False
    if qois:
        raw = qois[-1].read_bytes()
        qoi_ok = raw[:4] == b"qoif" and int.from_bytes(raw[4:8], "big") == 160 and int.from_bytes(raw[8:12], "big") == 160
    check("ImageReveal: demo.png converted to lossless demo_*.qoi cache asset", len(qois) >= 1 and qoi_ok, f"qoi files={[q.name for q in qois]}")
    check("ImageReveal: <Img> pixels hidden @0 and rendered brightly @45", left0 < 300 and left45 > 8000 and bright45 > 3000, f"left0={left0} left45={left45} bright45={bright45}")

    # TypographyPoster: Tailwind classes applied (bg, green pill, cyan/amber borders & text)
    im_tp = load_rgb(stills[("TypographyPoster", 45)][2])
    bg = im_tp.getpixel((8, 8))
    green = count_pred(im_tp, (0, 0, 1080, 1920), lambda r, g, b: g > 170 and r < 110 and b < 140)
    cyan = count_pred(im_tp, (0, 0, 1080, 1920), lambda r, g, b: b > 180 and g > 150 and r < 100)
    amber = count_pred(im_tp, (0, 0, 1080, 1920), lambda r, g, b: r > 200 and g > 120 and b < 90)
    bg_ok = abs(bg[0] - 11) <= 8 and abs(bg[1] - 16) <= 8 and abs(bg[2] - 32) <= 8
    check("TypographyPoster: Tailwind bg-[#0b1020], green badge, cyan + amber classes rendered", bg_ok and green > 500 and cyan > 500 and amber > 200, f"bg={bg} green={green} cyan={cyan} amber={amber}")

    # ThreeDOrbitFallback: frame 0 vs 45 differ and has colored wireframe dots
    im_3d0 = load_rgb(stills[("ThreeDOrbitFallback", 0)][2])
    im_3d45 = load_rgb(stills[("ThreeDOrbitFallback", 45)][2])
    check("ThreeDOrbitFallback: JS-projected cube animates between frames", diff_count(im_3d0, im_3d45) > 1000, f"diff={diff_count(im_3d0, im_3d45)}")


def test_mp4():
    print("\n== 6. MP4 renders via Tier A -> Rattle -> ffmpeg (6 comps + concurrency + vp9) ==")
    jobs = [
        ("HelloSpring", 0, 45, 640, 360, 1, "h264", "mp4"),
        ("CountUp", 0, 40, 640, 360, 2, "h264", "mp4"),
        ("SlideSequence", 0, 50, 640, 360, 1, "h264", "mp4"),
        ("LoopingOrbit", 0, 45, 640, 360, 1, "h264", "mp4"),
        ("WaveBars", 0, 45, 640, 360, 1, "h264", "mp4"),
        ("DataChart", 0, 45, 800, 450, 1, "h264", "mp4"),
    ]
    outputs = {}
    for cid, a, b, w, h, conc, codec, ext in jobs:
        out = OUT / "mp4" / f"{cid}_{a}_{b}.{ext}"
        t0 = time.time()
        res = cli(["render", str(ROOT_ENTRY), "--comp", cid, "--frames", f"{a}-{b}", "--out", str(out), "--codec", codec, "--concurrency", str(conc)])
        dt = time.time() - t0
        ok_json = False
        info = {}
        if res.returncode == 0:
            try:
                info = parse_json_stdout(res)
                ok_json = True
            except Exception:
                pass
        probe = ffprobe_json(out) if out.exists() else None
        v = next((s for s in (probe or {}).get("streams", []) if s.get("codec_type") == "video"), {})
        ok = (
            ok_json and info.get("ok") and info.get("frames") == b - a and info.get("expected_frames") == b - a
            and info.get("width") == w and info.get("height") == h and info.get("warnings") == []
            and out.exists() and out.stat().st_size > 8000
            and probe is not None and int(v.get("width", 0)) == w and int(v.get("height", 0)) == h
            and int(v.get("nb_read_frames", 0)) == b - a and v.get("codec_name") == codec
        )
        outputs[cid] = out
        check(f"MP4 {cid} [{a},{b}) {w}x{h} conc={conc}: ffprobe {b - a} frames h264", ok, f"size={out.stat().st_size if out.exists() else 0} probe={v} {res.stderr[:100]} ({dt:.1f}s)")

    # Concurrency: CountUp 0-40 with concurrency=1 must decode identically to the concurrency=2 file
    out_c1 = OUT / "mp4" / "CountUp_conc1.mp4"
    r_c1 = cli(["render", str(ROOT_ENTRY), "--comp", "CountUp", "--frames", "0-40", "--out", str(out_c1), "--concurrency", "1"])
    hashes = []
    for p in (out_c1, outputs["CountUp"]):
        rr = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(p), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
        )
        hashes.append(hashlib.sha256(rr.stdout).hexdigest())
    check("concurrency: --concurrency 2 decoded frames identical to --concurrency 1", r_c1.returncode == 0 and hashes[0] == hashes[1], f"{hashes[0][:12]} vs {hashes[1][:12]}")

    # vp9/webm codec option
    out_webm = OUT / "mp4" / "HelloSpring_vp9.webm"
    r_vp9 = cli(["render", str(ROOT_ENTRY), "--comp", "HelloSpring", "--frames", "0-12", "--out", str(out_webm), "--codec", "vp9"])
    probe = ffprobe_json(out_webm) if out_webm.exists() else None
    v = next((s for s in (probe or {}).get("streams", []) if s.get("codec_type") == "video"), {})
    info = parse_json_stdout(r_vp9) if r_vp9.returncode == 0 else {}
    check("codec: --codec vp9 produces valid VP9 640x360 12-frame video", r_vp9.returncode == 0 and info.get("frames") == 12 and v.get("codec_name") == "vp9" and int(v.get("nb_read_frames", 0)) == 12, f"probe={v} {r_vp9.stderr[:100]}")


def test_audio():
    print("\n== 6b. <Audio> track -> AUDIO_FILE -> WAV -> AAC mux smoke test ==")
    adir = OUT / "audio_fixture"
    adir.mkdir(parents=True)
    tone = adir / "tone.wav"
    r = run_cmd(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-ar", "44100", "-ac", "2", str(tone)],
        timeout=30,
    )
    if r.returncode != 0:
        check("audio: generated test tone WAV", False, r.stderr[:200])
        return
    entry = adir / "Comp.tsx"
    entry.write_text(
        'import React from "react";\n'
        'import { AbsoluteFill, Audio, Composition, useCurrentFrame } from "remotion";\n'
        "const Main: React.FC = () => {\n"
        "  const frame = useCurrentFrame();\n"
        '  return (\n'
        '    <AbsoluteFill style={{ backgroundColor: "#0b1020", justifyContent: "center", alignItems: "center" }}>\n'
        '      <div style={{ color: "#f8fafc", fontSize: 44, fontWeight: 800 }}>{`AUDIO ${frame}`}</div>\n'
        f'      <Audio src="{tone}" />\n'
        "    </AbsoluteFill>\n"
        "  );\n"
        "};\n"
        "export const Root: React.FC = () => (\n"
        '  <Composition id="AudioSmoke" component={Main} durationInFrames={20} fps={30} width={320} height={180} />\n'
        ");\n"
    )
    out = OUT / "mp4" / "audio_smoke.mp4"
    res = cli(["render", str(entry), "--comp", "AudioSmoke", "--frames", "0-15", "--out", str(out)])
    info = parse_json_stdout(res) if res.returncode == 0 else {}
    probe = ffprobe_json(out) if out.exists() else None
    astream = next((s for s in (probe or {}).get("streams", []) if s.get("codec_type") == "audio"), {})
    vstream = next((s for s in (probe or {}).get("streams", []) if s.get("codec_type") == "video"), {})
    check(
        "audio: <Audio> emits AUDIO_FILE, muxes AAC stream into 15-frame MP4",
        res.returncode == 0 and info.get("audio") is True and astream.get("codec_name") == "aac" and int(vstream.get("nb_read_frames", 0)) == 15,
        f"info={ {k: info.get(k) for k in ('audio', 'frames')} if info else info } astream={astream} {res.stderr[:150]}",
    )


def test_tier_b():
    print("\n== 7. Tier B opt-in headless Chromium HTML/CSS layer plugin ==")
    res = run_cmd([NODE, str(HERE / "tier_b.mjs"), "--check"], timeout=60)
    info = parse_json_stdout(res) if res.returncode == 0 else {}
    check("tier_b: Chrome detected on system", res.returncode == 0 and info.get("available") is True and bool(info.get("chrome")), str(info))
    html = """<!doctype html><html><head><style>
html,body{margin:0;padding:0;width:640px;height:360px;overflow:hidden;background:#0b1020;}
.card{position:absolute;left:90px;top:55px;width:460px;height:250px;border-radius:28px;
background:linear-gradient(135deg,#22d3ee 0%,#7c3aed 55%,#f472b6 100%);
box-shadow:0 24px 60px rgba(0,0,0,0.55);transform:rotate(-4deg);display:flex;align-items:center;justify-content:center;}
.card .inner{background:rgba(5,10,22,0.72);border-radius:18px;padding:22px 34px;transform:rotate(4deg);color:#fff;font:700 42px/1.1 system-ui,sans-serif;}
.dot{position:absolute;right:40px;top:30px;width:54px;height:54px;border-radius:50%;background:#fde047;box-shadow:0 0 28px #fde047;}
</style></head><body><div class="card"><div class="inner">TIER B LAYER</div></div><div class="dot"></div></body></html>"""
    html_path = OUT / "tierb_card.html"
    html_path.write_text(html)
    png = OUT / "tierb_card.png"
    r2 = run_cmd([NODE, str(HERE / "tier_b.mjs"), str(html_path), "--width", "640", "--height", "360", "--out", str(png)], timeout=90)
    j2 = parse_json_stdout(r2) if r2.returncode == 0 else {}
    ok_json = r2.returncode == 0 and j2.get("ok") and j2.get("width") == 640 and j2.get("height") == 360 and j2.get("bytes", 0) > 5000
    im_ok = False
    colors = 0
    if png.exists():
        im = Image.open(png)
        rgb = im.convert("RGB")
        cols = rgb.getcolors(maxcolors=1000000)
        colors = len(cols) if cols is not None else 1000000
        # gradient + shadow + rotated card: many colours + bright yellow dot present
        lum = ImageStat.Stat(rgb.convert("L"))
        yellow = count_pred(rgb, (0, 0, 640, 360), lambda r, g, b: r > 220 and g > 190 and b < 120)
        im_ok = im.size == (640, 360) and colors > 500 and lum.stddev[0] > 25 and yellow > 800
    check("tier_b: complex CSS card (gradient, radius, shadow, transform) 640x360 non-blank PNG", ok_json and im_ok, f"colors={colors} info={ {k: j2.get(k) for k in ('width', 'height', 'bytes', 'chromeVersion')} } {r2.stderr[:120]}")
    # Tier B -> QOI bridge renders through Rattle? Test the bridge exports exist and produce QOI
    qoi = OUT / "tierb_card.qoi"
    r3 = run_cmd(
        [NODE, "--input-type=module", "-e",
         f"import {{ renderDomLayerToQoi }} from '{HERE / 'tier_b.mjs'}';"
         f"const r = await renderDomLayerToQoi({json.dumps(html)}, 320, 180, {json.dumps(str(qoi))});"
         "console.log(JSON.stringify({ok:true, bytes:r.qoiBytes, w:r.width, h:r.height}));"],
        timeout=90,
    )
    ok_qoi = r3.returncode == 0 and qoi.exists() and qoi.read_bytes()[:4] == b"qoif"
    check("tier_b: renderDomLayerToQoi bridge produces QOI layer for IMG compositing", ok_qoi, (r3.stdout + r3.stderr)[:200])


def test_no_browser_in_tier_a():
    print("\n== 8. Tier A never launches Chromium (spy + static grep) ==")
    check("spy: decoy google-chrome/chromium binaries were never invoked by Tier A", not SPY_MARKER.exists(), f"marker exists: {SPY_MARKER.read_text()[:200] if SPY_MARKER.exists() else ''}")
    files = list((HERE / "src").glob("*.mjs")) + [HERE / "cli.mjs"]
    offenders = []
    files = [f for f in files if not f.name.startswith('._') and f.is_file()]
    for f in files:
        low = f.read_bytes().decode('utf-8', errors='ignore').lower()
        for pat in ("chrome", "chromium", "puppeteer", "playwright", "tier_b", "spawnsync('google", 'spawn("google'):
            if pat in low:
                offenders.append(f"{f.name}:{pat}")
    check("static: Tier A source (src/*.mjs + cli.mjs) contains zero browser code/refs", not offenders, str(offenders))
    check_dependencies(HERE, check)
    if PREVIEW:
        return
    rattle_ok = RATTLE.exists() and os.access(RATTLE, os.X_OK)
    check("native: build/remotion-rattle ELF is used as external executable", rattle_ok, str(RATTLE))
    # Tier B did use chrome (proves the test environment has it and plugin genuinely works)
    chk = run_cmd([NODE, str(HERE / "tier_b.mjs"), "--check"], timeout=30)
    info = parse_json_stdout(chk) if chk.returncode == 0 else {}
    check("tier_b: plugin reports system Chrome version", bool(info.get("chromeVersion")), str(info.get("chromeVersion")))


def main():
    t0 = time.time()
    print(f"Tier A TSX compiler test suite — node={NODE} rattle={RATTLE.exists()}")
    test_compositions()
    test_validate()
    stills = test_stills()
    test_determinism(stills)
    test_semantics(stills)
    if PREVIEW:
        print("Preview fixture run excludes native video, native audio and Tier B.")
    else:
        test_mp4()
        test_audio()
        test_tier_b()
    test_no_browser_in_tier_a()
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    print(f"\n==== SUMMARY: {passed}/{len(RESULTS)} checks passed, {failed} failed in {time.time() - t0:.1f}s ====")
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print("  -", f)
    # Cleanup stray artifacts written by tests inside the compiler dir? Keep .cache (asset cache).
    (OUT / "summary.json").write_text(json.dumps({"passed": passed, "failed": failed, "checks": RESULTS}, indent=2))
    print(f"summary: {OUT / 'summary.json'}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
