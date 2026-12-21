#!/usr/bin/env python3
"""Verification for the P2-extra TSX features + SDK subprocess JSON bridge.

Run on the devbox:  cd tools/tsx_compiler && python3 test_p2_extra.py
Covers: zod + @remotion/zod-types, @remotion/layout-utils, @remotion/transitions
(TransitionSeries fade/slide/wipe), interpolateColors, <Still>,
calculateMetadata (async), delayRender/continueRender barrier, propsSchema,
and src/sdk_bridge_cli.mjs (compositions / render-media / progress / cancel).
"""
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
ROOT = HERE / "fixtures" / "Root.tsx"
EXTRA = HERE / "fixtures_p2_extra" / "RootExtra.tsx"
BRIDGE = HERE / "src" / "sdk_bridge_cli.mjs"
OUT = Path(tempfile.mkdtemp(prefix="zc-extra-"))
PREVIEW = __name__ == "__main__" and sys.argv[1:] == ["--preview"]
NODE = shutil.which("node") or "/opt/nvm/current/bin/node"

EXPECTED_EXTRA = {
    "TSXTransitionFade": (640, 360, 30, 50, False),
    "TSXTransitionSlide": (640, 360, 30, 52, False),
    "TSXColorInterp": (640, 360, 30, 60, False),
    "TSXFitText": (640, 360, 30, 30, False),
    "TSXZodSchema": (640, 360, 30, 60, False),
    "TSXCalculateMetadata": (640, 360, 30, 60, False),
    "TSXStillCard": (640, 360, 30, 1, True),
    "TSXDelayMedia": (480, 270, 30, 30, False),
}
EXPECTED_ROOT = {
    "HelloSpring": (640, 360, 30, 90),
    "CountUp": (640, 360, 30, 120),
    "SlideSequence": (640, 360, 30, 120),
    "SeriesSequence": (640, 360, 30, 120),
    "LoopingOrbit": (640, 360, 30, 90),
    "FreezeFrame": (640, 360, 30, 90),
    "StaggeredList": (640, 360, 30, 120),
    "GridCards": (800, 450, 30, 90),
    "RandomParticles": (640, 360, 30, 90),
    "ImageReveal": (640, 360, 30, 90),
    "AnimatedCircle": (480, 480, 30, 90),
    "TextKaraoke": (1080, 1920, 30, 120),
    "WaveBars": (640, 360, 30, 90),
    "BezierPath": (640, 360, 30, 90),
    "FadeTransition": (1920, 1080, 30, 75),
    "DataChart": (800, 450, 30, 100),
    "TypographyPoster": (1080, 1920, 30, 90),
    "MultiFolderRoot": (640, 360, 30, 60),
    "InputPropsBadge": (640, 360, 30, 60),
    "ThreeDOrbitFallback": (640, 360, 30, 90),
}

RESULTS = []
FAILURES = []


def check(name, cond, detail=""):
    ok = bool(cond)
    RESULTS.append({"name": name, "ok": ok, "detail": str(detail)[:400]})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and (not ok or os.environ.get("VERBOSE")) else ""), flush=True)
    if not ok:
        FAILURES.append(f"{name}: {detail}")
    return ok


def setup():
    (OUT / "stills").mkdir(parents=True)
    (OUT / "mp4").mkdir(parents=True)
    (OUT / "bridge").mkdir(parents=True)
    (OUT / "unit").mkdir(parents=True)
    (OUT / "cancel").mkdir(parents=True)
    decoy = OUT / "decoy_bin"
    decoy.mkdir()
    marker = OUT / "browser_spy.marker"
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        p = decoy / name
        p.write_text(f"#!/bin/sh\necho \"{name} $@\" >> {marker}\nexit 127\n")
        p.chmod(0o755)
    env = os.environ.copy()
    env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(OUT)
    env["PATH"] = str(decoy) + ":" + env.get("PATH", "")
    return env, marker


ENV, SPY_MARKER = setup()


def run_cmd(args, timeout=240, cwd=None, env=None, input_text=None):
    return subprocess.run(
        args,
        cwd=str(cwd or HERE),
        env=env or ENV,
        input=input_text,
        stdin=subprocess.DEVNULL if input_text is None else None,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def cli(args, timeout=240):
    if PREVIEW and args[0] in ("still", "render"):
        args = ["preview", *args[1:]]
    return run_cmd([NODE, str(HERE / "cli.mjs")] + [str(a) for a in args], timeout=timeout)


def bridge(subcmd, payload, timeout=240):
    res = run_cmd([NODE, str(BRIDGE), subcmd], timeout=timeout, input_text=json.dumps(payload))
    lines = [l for l in res.stdout.strip().splitlines() if l.strip()]
    obj = None
    parse_err = None
    if len(lines) == 1:
        try:
            obj = json.loads(lines[0])
        except Exception as e:
            parse_err = str(e)
    else:
        parse_err = f"expected exactly 1 stdout line, got {len(lines)}: {res.stdout[:200]}"
    return res, obj, parse_err


def parse_json_stdout(res):
    txt = res.stdout.strip()
    try:
        return json.loads(txt)
    except Exception:
        pass
    for line in reversed(txt.splitlines()):
        line = line.strip()
        if line.startswith("{") or line.startswith("["):
            try:
                return json.loads(line)
            except Exception:
                continue
    return json.loads(txt)


def load_rgb(path):
    return Image.open(path).convert("RGB")


def count_pred(im, box, pred):
    crop = im.crop(box) if box else im
    n = 0
    for p in pixels(crop):
        if pred(p[0], p[1], p[2]):
            n += 1
    return n


def bbox_pred(im, pred, box=None):
    """Bounding box + centroid of pixels matching pred."""
    x0, y0 = (box[0], box[1]) if box else (0, 0)
    crop = im.crop(box) if box else im
    w, h = crop.size
    data = crop.load()
    minx = miny = 10**9
    maxx = maxy = -1
    count = 0
    sx = sy = 0
    for y in range(h):
        for x in range(w):
            r, g, b = data[x, y]
            if pred(r, g, b):
                count += 1
                gx, gy = x + x0, y + y0
                if gx < minx:
                    minx = gx
                if gx > maxx:
                    maxx = gx
                if gy < miny:
                    miny = gy
                if gy > maxy:
                    maxy = gy
                sx += gx
                sy += gy
    if count == 0:
        return {"count": 0, "minx": None, "maxx": None, "miny": None, "maxy": None, "cx": None, "cy": None, "w": 0, "h": 0}
    return {
        "count": count,
        "minx": minx,
        "maxx": maxx,
        "miny": miny,
        "maxy": maxy,
        "cx": sx / count,
        "cy": sy / count,
        "w": maxx - minx + 1,
        "h": maxy - miny + 1,
    }


def diff_count(a, b, box=None):
    if box:
        a = a.crop(box)
        b = b.crop(box)
    d = ImageChops.difference(a, b)
    return sum(1 for p in pixels(d) if max(p) > 8)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def render_still(comp, frame, out_name, extra=None, entry=None, timeout=240):
    out = OUT / "stills" / out_name
    args = ["still", str(entry or EXTRA), "--comp", comp, "--frame", str(frame), "--out", str(out)]
    if extra:
        args.extend(extra)
    res = cli(args, timeout=timeout)
    info = None
    if res.returncode == 0:
        try:
            info = parse_json_stdout(res)
        except Exception:
            info = None
    return res, info, out


def ffprobe_json(path):
    res = run_cmd(
        [
            "ffprobe", "-v", "error", "-count_frames", "-show_entries",
            "stream=codec_type,codec_name,width,height,nb_read_frames", "-show_entries", "format=size", "-of", "json", str(path),
        ],
        timeout=60,
    )
    if res.returncode != 0:
        return None
    return json.loads(res.stdout)


# ===========================================================================
def test_compositions():
    print("\n== 1. RootExtra composition discovery (8 new fixtures) ==", flush=True)
    res = cli(["compositions", str(EXTRA), "--json"])
    check("extra compositions: CLI exit 0", res.returncode == 0, res.stderr[:200])
    data = parse_json_stdout(res) if res.returncode == 0 else {}
    comps = data.get("compositions", [])
    by_id = {c["id"]: c for c in comps}
    check("extra compositions: exactly 8 ids", len(comps) == 8 and set(by_id) == set(EXPECTED_EXTRA), f"got {sorted(by_id)}")
    bad = []
    for cid, (w, h, fps, dur, is_still) in EXPECTED_EXTRA.items():
        c = by_id.get(cid)
        if not c:
            bad.append(f"{cid} missing")
            continue
        if (c["width"], c["height"], c["fps"], c["durationInFrames"]) != (w, h, fps, dur):
            bad.append(f"{cid} -> {c['width']}x{c['height']}@{c['fps']} {c['durationInFrames']}f")
        if bool(c.get("isStill")) != is_still:
            bad.append(f"{cid} isStill={c.get('isStill')} expected {is_still}")
        if c.get("folder") != "P2Extra":
            bad.append(f"{cid} folder={c.get('folder')}")
    check("extra compositions: exact dims/fps/duration/isStill/folder for all 8", not bad, "; ".join(bad))
    check("extra compositions: only TSXStillCard has isStill=true", by_id.get("TSXStillCard", {}).get("isStill") is True and all(not by_id[k]["isStill"] for k in EXPECTED_EXTRA if k != "TSXStillCard"))
    check("extra compositions: only TSXZodSchema has propsSchema", by_id.get("TSXZodSchema", {}).get("propsSchema") is not None and all(by_id[k]["propsSchema"] is None for k in EXPECTED_EXTRA if k != "TSXZodSchema"))

    ps = by_id["TSXZodSchema"]["propsSchema"]
    props = ps.get("properties", {}) if isinstance(ps, dict) else {}
    ok_schema = (
        ps.get("type") == "object"
        and props.get("title", {}).get("type") == "string"
        and props.get("title", {}).get("minLength") == 1
        and props.get("accent", {}).get("type") == "string"
        and props.get("accent", {}).get("format") == "color"
        and props.get("accent", {}).get("default") == "#22c55e"
        and props.get("count", {}).get("type") == "integer"
        and props.get("count", {}).get("minimum") == 1
        and props.get("count", {}).get("maximum") == 50
        and props.get("count", {}).get("default") == 5
        and "title" in (ps.get("required") or [])
        and "accent" not in (ps.get("required") or [])
        and "count" not in (ps.get("required") or [])
    )
    check("zod propsSchema: exported JSON Schema (title/accent format=color/count min-max-default/required)", ok_schema, json.dumps(ps)[:300])

    # calculateMetadata default + override (sync CLI compositions)
    cm = by_id.get("TSXCalculateMetadata", {})
    check("calculateMetadata: default props -> 640x360, 60 frames", (cm.get("width"), cm.get("height"), cm.get("durationInFrames")) == (640, 360, 60), str((cm.get("width"), cm.get("height"), cm.get("durationInFrames"))))
    res_ov = cli(["compositions", str(EXTRA), "--props", '{"seconds":4,"wide":true}', "--json"])
    d_ov = parse_json_stdout(res_ov) if res_ov.returncode == 0 else {}
    cm_ov = next((c for c in d_ov.get("compositions", []) if c["id"] == "TSXCalculateMetadata"), {})
    check("calculateMetadata: --props {seconds:4,wide:true} -> 960x360, 120 frames", (cm_ov.get("width"), cm_ov.get("height"), cm_ov.get("durationInFrames")) == (960, 360, 120), str((cm_ov.get("width"), cm_ov.get("height"), cm_ov.get("durationInFrames"))))
    check("calculateMetadata: other comps unaffected by override", next((c for c in d_ov.get("compositions", []) if c["id"] == "TSXColorInterp"), {}).get("durationInFrames") == 60)

    v = cli(["validate", str(EXTRA), "--json"])
    vd = parse_json_stdout(v) if v.returncode == 0 else {}
    check("validate: RootExtra OK, 8 comps, no diagnostics", v.returncode == 0 and vd.get("ok") is True and len(vd.get("compositions", [])) == 8 and vd.get("diagnostics") == [], v.stderr[:150])
    # validate Root.tsx still 20
    vr = cli(["validate", str(ROOT), "--json"])
    vrd = parse_json_stdout(vr) if vr.returncode == 0 else {}
    check("validate: original Root.tsx still 20 comps", vr.returncode == 0 and len(vrd.get("compositions", [])) == 20)


def test_unit_shims():
    print("\n== 2. Loader shim unit assertions (via real TSX module execution) ==", flush=True)
    unit = OUT / "unit" / "UnitCheck.tsx"
    unit.write_text(
        '''import React from "react";
import { AbsoluteFill, Composition, Easing, interpolateColors } from "remotion";
import { measureText, fitText, fitTextOnNLines, fillTextBox } from "@remotion/layout-utils";
import { linearTiming, springTiming, fade, slide, wipe, none, flip, cube, clockWipe, iris, pushCut } from "@remotion/transitions";
import { z } from "zod";
import { zColor, zTextarea, zMatrix } from "@remotion/zod-types";

const fail = (name: string, detail?: string): never => { throw new Error(`UNIT_CHECK_FAILED ${name}: ${detail ?? ""}`); };
const assert = (cond: boolean, name: string, detail?: string) => { if (!cond) fail(name, detail); };
const near = (a: number, b: number, eps = 1e-6) => Math.abs(a - b) <= eps;

// --- @remotion/layout-utils -------------------------------------------------
const mt = measureText({ text: "HELLO", fontSize: 40 });
assert(mt && mt.width === 146 && mt.height === 48, "measureText_HELLO", JSON.stringify(mt));
assert(measureText("HELLO", 40).width === 146, "measureText_positional");
assert(measureText({ text: "HELLO", fontSize: 40, letterSpacing: 2 }).width === 146 + 8, "measureText_letterSpacing");

const f1 = fitText({ text: "HELLO WORLD", withinWidth: 300, maxFontSize: 80 });
const fs1 = Number(f1);
assert(fs1 <= 80 && fs1 >= 1, "fitText_range", String(fs1));
assert(measureText({ text: "HELLO WORLD", fontSize: fs1 }).width <= 300, "fitText_fits");
assert(fs1 === 80 || measureText({ text: "HELLO WORLD", fontSize: fs1 + 0.5 }).width > 300, "fitText_tight", String(fs1));
const { fontSize: destructured } = fitText({ text: "SHORT", maxWidth: 500, size: 72 });
assert(destructured === 72, "fitText_destructure_alias", String(destructured));
const fitShort = Number(fitText({ text: "SHORT", withinWidth: 500, maxFontSize: 72 }));
const fitLong = Number(fitText({ text: "A MUCH LONGER HEADLINE STRING", withinWidth: 300, maxFontSize: 72 }));
assert(fitShort === 72 && fitLong < fitShort, "fitText_short_larger", `${fitShort} vs ${fitLong}`);
assert(measureText({ text: "A MUCH LONGER HEADLINE STRING", fontSize: fitLong }).width <= 300, "fitText_long_fits");

const sub = "TSX TO RATTLE FRAMES ZERO BROWSER";
const n2 = fitTextOnNLines({ text: sub, maxLines: 2, maxBoxWidth: 360, maxFontSize: 26 });
assert(n2.fontSize <= 26 && n2.lines.length <= 2, "fitNL_lines", JSON.stringify(n2));
assert(n2.lines.join(" ") === sub, "fitNL_text", n2.lines.join("|"));
for (const line of n2.lines) {
  assert(measureText({ text: line, fontSize: n2.fontSize }).width <= 360, "fitNL_width", `${line} ${measureText({ text: line, fontSize: n2.fontSize }).width}`);
}
const n2bold = fitTextOnNLines({ text: sub, lines: 2, withinWidth: 360, size: 26 });
assert(n2bold.lines.length <= 2 && n2bold.fontSize <= 26, "fitNL_aliases", JSON.stringify(n2bold));

const tb = fillTextBox({ maxBoxWidth: 100, maxLines: 2 });
assert(tb.add({ text: "HELLO", fontSize: 20 }).exceedsBox === false, "fillTextBox_1");
const r2 = tb.add({ text: " WORLD", fontSize: 20 });
assert(r2.newLine === true && r2.exceedsBox === false, "fillTextBox_2", JSON.stringify(r2));
const r3 = tb.add({ text: " AGAIN", fontSize: 20 });
assert(r3.exceedsBox === true, "fillTextBox_3", JSON.stringify(r3));

// --- @remotion/transitions --------------------------------------------------
const lt = linearTiming({ durationInFrames: 10 });
assert(lt.getDurationInFrames() === 10, "linearTiming_dur");
assert(lt.getProgress({ frame: 0 }) === 0 && lt.getProgress({ frame: 10 }) === 1 && lt.getProgress({ frame: 5 }) === 0.5, "linearTiming_progress");
assert(lt.getProgress({ frame: -5 }) === 0 && lt.getProgress({ frame: 25 }) === 1, "linearTiming_clamp");
const ltEase = linearTiming({ durationInFrames: 10, easing: Easing.out(Easing.quad) });
assert(near(ltEase.getProgress({ frame: 5 }), 0.75, 1e-9), "linearTiming_easing", String(ltEase.getProgress({ frame: 5 })));
const st = springTiming({ fps: 30 });
assert(st.getDurationInFrames({ fps: 30 }) > 0, "springTiming_dur");
assert(near(st.getProgress({ frame: 0, fps: 30 }), 0, 1e-9), "springTiming_start");
assert(st.getProgress({ frame: 30, fps: 30 }) > 0.8, "springTiming_progress", String(st.getProgress({ frame: 30, fps: 30 })));
assert(springTiming({ durationInFrames: 12 }).getDurationInFrames({ fps: 30 }) === 12, "springTiming_durationInFrames");
assert(fade().kind === "fade" && slide({ direction: "from-right" }).kind === "slide" && slide({ direction: "from-right" }).direction === "from-right", "presentations");
assert(wipe({ direction: "from-top" }).kind === "wipe" && none().kind === "none", "presentations2");
const size = {width:320, height:180};
assert(clockWipe(size).kind === "clockWipe" && iris(size).kind === "iris" && pushCut().kind === "pushCut", "direct_presentations");
const face = cube({direction:"from-left"});
assert(face.unavailable ? (flip().kind === "fade" && String(flip().approximatedWith).includes("flip"))
  : (face.kind === "cube" && flip().kind === "flip"), "projection_or_explicit_fallback");

// --- interpolateColors ------------------------------------------------------
const c0 = interpolateColors(0, [0, 40], ["#ff0000", "#0000ff"]);
const c20 = interpolateColors(20, [0, 40], ["#ff0000", "#0000ff"]);
const c40 = interpolateColors(40, [0, 40], ["#ff0000", "#0000ff"]);
assert(/^rgba?\\(255,\\s*0,\\s*0/.test(c0) && /^rgba?\\(0,\\s*0,\\s*255/.test(c40), "interpolateColors_hex", `${c0} | ${c40}`);
assert(/^rgba?\\(128,\\s*0,\\s*128/.test(c20), "interpolateColors_mid", c20);
const namedMid = interpolateColors(20, [0, 40], ["red", "blue"]);
assert(/^rgba?\\(128,\\s*0,\\s*128/.test(namedMid), "interpolateColors_named", namedMid);

// --- zod + @remotion/zod-types ---------------------------------------------
const schema = z.object({ title: z.string().min(1), accent: zColor().default("#22c55e"), count: z.number().int().min(1).max(50).default(5) });
assert(schema.safeParse({ title: "X" }).success === true, "zod_valid_defaults");
const parsed = schema.parse({ title: "X" });
assert(parsed.accent === "#22c55e" && parsed.count === 5, "zod_defaults_values", JSON.stringify(parsed));
assert(schema.safeParse({ title: "X", count: 999 }).success === false, "zod_invalid_max");
assert(schema.safeParse({ title: "X", count: 0 }).success === false, "zod_invalid_min");
assert(schema.safeParse({ title: "" }).success === false, "zod_invalid_title");
assert(schema.safeParse({ title: "X", accent: "notacolor" }).success === false, "zod_invalid_color");
assert(zColor().safeParse("#22c55e").success === true && zColor().safeParse("rgb(1, 2, 3)").success === true && zColor().safeParse("red").success === true, "zColor_valid");
assert(zTextarea().safeParse("multi\\nline").success === true && zMatrix().safeParse([1, 2, 3, 4]).success === true && zMatrix().safeParse(["bad"]).success === false, "zodTypes_misc");

const Check: React.FC = () => <AbsoluteFill style={{ backgroundColor: "#123456" }} />;
export const Root: React.FC = () => (
  <Composition id="UnitCheck" component={Check} durationInFrames={10} fps={30} width={320} height={180} />
);
'''
    )
    res, info, png = render_still("UnitCheck", 0, "UnitCheck.png", entry=unit)
    check(
        "unit: measureText/fitText/fitTextOnNLines/fillTextBox/linearTiming/springTiming/interpolateColors(named+hex)/zod/zColor assertions pass",
        res.returncode == 0 and info and info.get("ok") and png.exists(),
        (res.stderr or res.stdout)[:400],
    )
    if res.returncode == 0:
        im = load_rgb(png)
        pix = im.getpixel((10, 10))
        check("unit: UnitCheck composition rendered (bg #123456)", abs(pix[0] - 0x12) <= 2 and abs(pix[1] - 0x34) <= 2 and abs(pix[2] - 0x56) <= 2, str(pix))

    # zod package version check
    vres = run_cmd([NODE, "-e", "const p=require('zod/package.json'); console.log(p.version)"], timeout=30)
    check("zod: real zod@3 npm package installed locally", vres.returncode == 0 and vres.stdout.strip().startswith("3."), vres.stdout.strip() + vres.stderr[:120])


def test_transition_fade():
    print("\n== 3. TSXTransitionFade pixel semantics ==", flush=True)
    imgs = {}
    for f in (5, 25, 45):
        res, info, p = render_still("TSXTransitionFade", f, f"fade_f{f}.png")
        if not (res.returncode == 0 and info and info.get("ok") and info.get("warnings") == [] and (res.stderr if PREVIEW else info.get("stderr")) == ""):
            check(f"fade: frame {f} renders cleanly", False, (res.stderr or res.stdout)[:250])
            return
        imgs[f] = load_rgb(p)
    a = imgs[5].getpixel((20, 20))
    mid = imgs[25].getpixel((20, 20))
    b = imgs[45].getpixel((20, 20))
    # A = #dc2626 (220,38,38), B = #2563eb (37,99,235); progress 0.5 -> ~ (128,69,136)
    check("fade: frame 5 pure outgoing scene A (#dc2626)", abs(a[0] - 220) <= 3 and abs(a[1] - 38) <= 3 and abs(a[2] - 38) <= 3, f"a={a}")
    check("fade: frame 45 pure incoming scene B (#2563eb)", abs(b[0] - 37) <= 3 and abs(b[1] - 99) <= 3 and abs(b[2] - 235) <= 3, f"b={b}")
    ok_mid = 105 <= mid[0] <= 155 and 48 <= mid[1] <= 92 and 110 <= mid[2] <= 165
    check("fade: frame 25 midpoint is crossfaded between A and B (~128,69,136, +-25)", ok_mid, f"mid={mid}")
    check("fade: midpoint strictly between A and B on R and B channels", (a[0] > mid[0] > b[0] + 40) and (a[2] < mid[2] < b[2] - 40), f"R {a[0]}/{mid[0]}/{b[0]} B {a[2]}/{mid[2]}/{b[2]}")
    # determinism
    _, info2, p2 = render_still("TSXTransitionFade", 25, "fade_f25_repeat.png")
    check("fade: deterministic SHA-256 on repeat frame 25", sha256_file(OUT / "stills" / "fade_f25.png") == sha256_file(p2) and info2 and info2.get("raw_sha256"))


def test_transition_slide():
    print("\n== 4. TSXTransitionSlide position semantics ==", flush=True)
    cyan = lambda r, g, b: r < 90 and g > 170 and b > 200
    yellow = lambda r, g, b: r > 225 and g > 190 and b < 120
    frames = {}
    for f in (5, 26, 50):
        res, info, p = render_still("TSXTransitionSlide", f, f"slide_f{f}.png")
        if not (res.returncode == 0 and info and info.get("ok") and info.get("warnings") == []):
            check(f"slide: frame {f} renders cleanly", False, (res.stderr or res.stdout)[:250])
            return
        frames[f] = load_rgb(p)
    b5 = bbox_pred(frames[5], cyan)
    y5 = bbox_pred(frames[5], yellow)
    b26 = bbox_pred(frames[26], cyan)
    y26 = bbox_pred(frames[26], yellow)
    b50 = bbox_pred(frames[50], cyan)
    y50 = bbox_pred(frames[50], yellow)
    check("slide: frame 5 pre-transition cyan block at x~500, no yellow", b5["count"] > 5000 and abs(b5["cx"] - 500) <= 12 and y5["count"] < 80, f"cyan={b5['cx']} y={y5['count']}")
    check("slide: frame 50 post-transition yellow block at x~100, no cyan", y50["count"] > 5000 and abs(y50["cx"] - 100) <= 12 and b50["count"] < 80, f"yellow={y50['cx']} cyan={b50['count']}")
    check("slide: frame 26 midpoint outgoing cyan shifted -half frame (~180)", b26["count"] > 4000 and abs(b26["cx"] - 180) <= 22, f"cyan_cx={b26['cx']}")
    check("slide: frame 26 midpoint incoming yellow at +half frame (~420)", y26["count"] > 4000 and abs(y26["cx"] - 420) <= 22, f"yellow_cx={y26['cx']}")
    shift_c = b5["cx"] - b26["cx"]
    shift_y = y26["cx"] - y50["cx"]
    check("slide: measured slide shifts ~half frame width (320px)", abs(shift_c - 320) <= 25 and abs(shift_y - 320) <= 25, f"cyan_shift={shift_c:.1f} yellow_shift={shift_y:.1f}")
    # parallel slide background halves at midpoint: left = outgoing green, right = incoming purple
    p_left = frames[26].getpixel((100, 40))
    p_right = frames[26].getpixel((540, 40))
    check("slide: parallel slide splits bg (left green #16a34a, right purple #7c3aed)", p_left[1] > 140 and p_left[0] < 60 and p_right[2] > 200 and p_right[0] > 100, f"left={p_left} right={p_right}")


def test_color_interp():
    print("\n== 5. TSXColorInterp interpolateColors pixels ==", flush=True)
    imgs = {}
    for f in (0, 20, 40):
        res, info, p = render_still("TSXColorInterp", f, f"color_f{f}.png")
        if not (res.returncode == 0 and info and info.get("ok") and info.get("warnings") == []):
            check(f"color: frame {f} renders cleanly", False, (res.stderr or res.stdout)[:250])
            return
        imgs[f] = load_rgb(p)
    c0 = imgs[0].getpixel((16, 16))
    c20 = imgs[20].getpixel((16, 16))
    c40 = imgs[40].getpixel((16, 16))
    check("color: frame 0 background red (#ff0000)", c0[0] >= 250 and c0[1] <= 4 and c0[2] <= 4, str(c0))
    check("color: frame 40 background blue (#0000ff)", c40[2] >= 250 and c40[0] <= 4 and c40[1] <= 4, str(c40))
    check("color: frame 20 midpoint purple (~128,0,128)", 116 <= c20[0] <= 140 and c20[1] <= 6 and 116 <= c20[2] <= 140, str(c20))
    check("color: frame 0 vs 40 vs 20 pixels all differ", diff_count(imgs[0], imgs[20]) > 50000 and diff_count(imgs[20], imgs[40]) > 50000)
    _, info2, p2 = render_still("TSXColorInterp", 20, "color_f20_repeat.png")
    check("color: deterministic SHA-256 on repeat frame 20", sha256_file(OUT / "stills" / "color_f20.png") == sha256_file(p2))


def test_fit_text():
    print("\n== 6. TSXFitText fitText / fitTextOnNLines pixels ==", flush=True)
    res, info, p_def = render_still("TSXFitText", 0, "fit_default.png")
    check("fitText: default render clean", res.returncode == 0 and info and info.get("ok") and info.get("warnings") == [], (res.stderr or res.stdout)[:250])
    res2, info2, p_short = render_still("TSXFitText", 0, "fit_short.png", extra=["--props", '{"title":"SHORT"}'])
    check("fitText: --props {title:'SHORT'} render clean", res2.returncode == 0 and info2 and info2.get("ok"), (res2.stderr or res2.stdout)[:250])
    if not (p_def.exists() and p_short.exists()):
        return
    im_def = load_rgb(p_def)
    im_short = load_rgb(p_short)
    white = lambda r, g, b: r > 225 and g > 225 and b > 225
    cyan = lambda r, g, b: r < 110 and g > 160 and b > 210
    w_def = bbox_pred(im_def, white, (40, 50, 600, 250))
    w_short = bbox_pred(im_short, white, (40, 50, 600, 250))
    check("fitText: long default title fits inside 500px card width (bbox 430..512)", w_def["count"] > 500 and 430 <= w_def["w"] <= 512, f"bbox={w_def}")
    check("fitText: long title text pixels confined to card [60..580]", w_def["minx"] >= 60 and w_def["maxx"] <= 580, f"x={w_def['minx']}..{w_def['maxx']}")
    check("fitText: SHORT title uses larger font (72px, narrower bbox 220..300)", w_short["count"] > 500 and 220 <= w_short["w"] <= 300, f"bbox={w_short}")
    check("fitText: SHORT rendered text strictly narrower than long title", w_def["w"] > w_short["w"] + 100, f"long={w_def['w']} short={w_short['w']}")
    check("fitText: default vs SHORT pixels differ", info.get("raw_sha256") != info2.get("raw_sha256"))
    sub = bbox_pred(im_def, cyan, (100, 240, 540, 360))
    check("fitTextOnNLines: subtitle rendered as 2 wrapped lines within 360px (height 40..72, width <= 380)", sub["count"] > 200 and 40 <= sub["h"] <= 72 and sub["w"] <= 380, f"sub={sub}")
    _, info3, p3 = render_still("TSXFitText", 0, "fit_default_repeat.png")
    check("fitText: deterministic SHA-256 on repeat default frame", sha256_file(p_def) == sha256_file(p3))


def test_zod_schema():
    print("\n== 7. TSXZodSchema validation (valid / invalid / propsSchema) ==", flush=True)
    res, info_def, p_def = render_still("TSXZodSchema", 30, "zod_default.png")
    check("zod: default props render clean", res.returncode == 0 and info_def and info_def.get("ok") and info_def.get("warnings") == [], (res.stderr or res.stdout)[:250])

    res_ov, info_ov, p_ov = render_still("TSXZodSchema", 30, "zod_override.png", extra=["--props", '{"title":"CUSTOM ZOD","count":8}'])
    check("zod: valid override {title:'CUSTOM ZOD',count:8} renders clean", res_ov.returncode == 0 and info_ov and info_ov.get("ok"), (res_ov.stderr or res_ov.stdout)[:250])

    res_g, info_g, p_g = render_still("TSXZodSchema", 30, "zod_green.png", extra=["--props", '{"title":"CUSTOM ZOD","count":8,"accent":"#22c55e"}'])
    check("zod: valid override with accent #22c55e renders clean", res_g.returncode == 0 and info_g and info_g.get("ok"), (res_g.stderr or res_g.stdout)[:250])

    if p_def.exists() and p_ov.exists() and p_g.exists():
        im_def = load_rgb(p_def)
        im_ov = load_rgb(p_ov)
        im_g = load_rgb(p_g)
        white = lambda r, g, b: r > 220 and g > 220 and b > 220
        blue = lambda r, g, b: b > r + 70 and b > g + 20
        green = lambda r, g, b: g > r + 60 and g > b + 40
        w_def = count_pred(im_def, None, white)
        w_ov = count_pred(im_ov, None, white)
        blue_def = count_pred(im_def, None, blue)
        blue_ov = count_pred(im_ov, None, blue)
        green_g = count_pred(im_g, None, green)
        check("zod: default badge accent #38bdf8 (blue pixels) + 5 white dots", blue_def > 5000 and 1200 < w_def < 6000, f"blue={blue_def} white={w_def}")
        check("zod: override count 8 increases white dot pixels vs count 5", w_ov > w_def + 200 and blue_ov > 5000, f"white_def={w_def} white_ov={w_ov}")
        check("zod: override accent #22c55e switches badge to green", green_g > 5000 and count_pred(im_g, None, blue) < 300, f"green={green_g}")
        check("zod: default vs override pixels differ", info_def.get("raw_sha256") != info_ov.get("raw_sha256"))

    # invalid props must reject with clear Zod messages (no silent render)
    for label, payload, needle in [
        ("count>50", '{"count":999}', "less than or equal to 50"),
        ("count<1", '{"count":0}', "greater than or equal to 1"),
        ("empty title", '{"title":""}', "title"),
        ("bad color", '{"accent":"notacolor"}', "Invalid color"),
    ]:
        out_bad = OUT / "stills" / f"zod_bad_{label.replace(' ', '_').replace('>', 'gt').replace('<', 'lt')}.png"
        res_b, info_b, _ = render_still("TSXZodSchema", 0, out_bad.name, extra=["--props", payload])
        combined = (res_b.stderr or "") + (res_b.stdout or "")
        check(
            f"zod: invalid --props {label} rejects (non-zero exit + clear message)",
            res_b.returncode != 0 and "Zod validation failed" in combined and needle in combined and not out_bad.exists(),
            combined.strip()[:220],
        )
    # compositions with invalid props also rejects
    res_c = cli(["compositions", str(EXTRA), "--props", '{"count":999}', "--json"])
    check("zod: compositions --props invalid count rejects", res_c.returncode != 0 and "Zod validation failed" in (res_c.stderr + res_c.stdout), (res_c.stderr or res_c.stdout)[:200])
    # determinism
    if p_def.exists():
        _, _, p_rep = render_still("TSXZodSchema", 30, "zod_default_repeat.png")
        check("zod: deterministic SHA-256 on repeat default frame", sha256_file(p_def) == sha256_file(p_rep))


def test_calculate_metadata():
    print("\n== 8. TSXCalculateMetadata resolved duration + dimensions ==", flush=True)
    res, info, p = render_still("TSXCalculateMetadata", 30, "calc_default.png")
    check("calculateMetadata: default still 640x360", res.returncode == 0 and info and info.get("ok") and info.get("width") == 640 and info.get("height") == 360, (res.stderr or res.stdout)[:200])
    res2, info2, p2 = render_still("TSXCalculateMetadata", 5, "calc_wide.png", extra=["--props", '{"seconds":4,"wide":true}'])
    check("calculateMetadata: override still resolved to 960x360", res2.returncode == 0 and info2 and info2.get("ok") and info2.get("width") == 960 and info2.get("height") == 360, (res2.stderr or res2.stdout)[:200])
    if p2.exists():
        im = load_rgb(p2)
        bg = im.getpixel((12, 12))
        check("calculateMetadata: wide still pixels use #0f766e bg", abs(bg[0] - 15) <= 4 and abs(bg[1] - 118) <= 5 and abs(bg[2] - 110) <= 5, str(bg))

    out_def = OUT / "mp4" / "calc_default.mp4"
    r_def = cli(["render", str(EXTRA), "--comp", "TSXCalculateMetadata", "--frames", "0-6", "--out", str(out_def)])
    j_def = parse_json_stdout(r_def) if r_def.returncode == 0 else {}
    probe_def = ffprobe_json(out_def) if out_def.exists() else None
    v_def = next((s for s in (probe_def or {}).get("streams", []) if s.get("codec_type") == "video"), {})
    check("calculateMetadata: default MP4 6 frames 640x360", r_def.returncode == 0 and j_def.get("width") == 640 and j_def.get("frames") == 6 and int(v_def.get("nb_read_frames", 0)) == 6 and int(v_def.get("width", 0)) == 640, f"{j_def} {v_def}")

    out_wide = OUT / "mp4" / "calc_wide.mp4"
    r_wide = cli(["render", str(EXTRA), "--comp", "TSXCalculateMetadata", "--frames", "0-8", "--props", '{"seconds":4,"wide":true}', "--out", str(out_wide)])
    j_wide = parse_json_stdout(r_wide) if r_wide.returncode == 0 else {}
    probe_wide = ffprobe_json(out_wide) if out_wide.exists() else None
    v_wide = next((s for s in (probe_wide or {}).get("streams", []) if s.get("codec_type") == "video"), {})
    check("calculateMetadata: override MP4 8 frames 960x360 (resolved duration 120)", r_wide.returncode == 0 and j_wide.get("width") == 960 and j_wide.get("height") == 360 and j_wide.get("frames") == 8 and int(v_wide.get("nb_read_frames", 0)) == 8 and int(v_wide.get("width", 0)) == 960, f"{j_wide} {v_wide}")
    # resolved duration drives frame-range validation: frames 70..74 valid with seconds=4 (120 frames), invalid with default (60)
    out_late = OUT / "mp4" / "calc_late.mp4"
    r_late = cli(["render", str(EXTRA), "--comp", "TSXCalculateMetadata", "--frames", "70-74", "--props", '{"seconds":4,"wide":true}', "--out", str(out_late)])
    j_late = parse_json_stdout(r_late) if r_late.returncode == 0 else {}
    check("calculateMetadata: frames 70-74 render with override duration 120 (4 frames 960x360)", r_late.returncode == 0 and j_late.get("frames") == 4 and j_late.get("width") == 960, (r_late.stderr or r_late.stdout)[:180])
    r_bad = cli(["render", str(EXTRA), "--comp", "TSXCalculateMetadata", "--frames", "0-70", "--out", str(OUT / "mp4" / "calc_bad.mp4")])
    check("calculateMetadata: default range [0,70) rejected by resolved duration 60", r_bad.returncode != 0 and "outside composition" in (r_bad.stderr + r_bad.stdout), (r_bad.stderr or r_bad.stdout)[:160])
    r_bad2 = cli(["still", str(EXTRA), "--comp", "TSXCalculateMetadata", "--frame", "90", "--out", str(OUT / "stills" / "calc_bad.png")])
    check("calculateMetadata: default still frame 90 rejected (resolved duration 60)", r_bad2.returncode != 0 and "outside composition" in (r_bad2.stderr + r_bad2.stdout), (r_bad2.stderr or r_bad2.stdout)[:160])


def test_still_card():
    print("\n== 9. TSXStillCard <Still> registration ==", flush=True)
    res, info, p0 = render_still("TSXStillCard", 0, "still_f0.png")
    check("still: <Still> renders 640x360 PNG, isStill=true", res.returncode == 0 and info and info.get("ok") and info.get("isStill") is True and info.get("width") == 640 and info.get("height") == 360 and info.get("warnings") == [], (res.stderr or res.stdout)[:200])
    res3, info3, p3 = render_still("TSXStillCard", 3, "still_f3.png")
    check("still: <Still> --frame 3 renders with frame context 3", res3.returncode == 0 and info3 and info3.get("ok") and info3.get("isStill") is True and info3.get("width") == 640, (res3.stderr or res3.stdout)[:200])
    if p0.exists() and p3.exists():
        im0 = load_rgb(p0)
        im3 = load_rgb(p3)
        pink = lambda r, g, b: r > 200 and g < 150 and b > 120
        check("still: pink accent bar + non-blank pixels", count_pred(im0, None, pink) > 100 and len(im0.getcolors(maxcolors=1000000) or []) > 10)
        check("still: frame 0 vs frame 3 differ (useCurrentFrame receives --frame)", info.get("raw_sha256") != info3.get("raw_sha256") and diff_count(im0, im3, (0, 220, 640, 340)) > 20)


def test_delay_media():
    print("\n== 10. TSXDelayMedia delayRender()/continueRender() barrier ==", flush=True)
    res, info, p = render_still("TSXDelayMedia", 0, "delay_f0.png", timeout=120)
    ok = res.returncode == 0 and info and info.get("ok") and info.get("warnings") == []
    check("delayRender: still succeeds after waiting for continueRender", ok, (res.stderr or res.stdout)[:250])
    if ok:
        check("delayRender: barrierWaitMs >= 20 recorded in render metadata", info.get("barrierWaitMs", 0) >= 20, f"barrierWaitMs={info.get('barrierWaitMs')} attempts={info.get('attempts')}")
        check("delayRender: re-rendered tree after barrier (attempts >= 2)", info.get("attempts", 0) >= 2, f"attempts={info.get('attempts')}")
        im = load_rgb(p)
        green = lambda r, g, b: g > 180 and r < 130 and b > 110
        gray_loading = lambda r, g, b: abs(r - 148) < 20 and abs(g - 163) < 20 and abs(b - 184) < 20
        gcount = count_pred(im, (0, 0, 480, 270), green)
        check("delayRender: loaded state rendered (green #34d399 'DELAYED DATA READY')", gcount > 250, f"green_px={gcount}")
    # determinism (fresh node process waits again)
    _, info2, p2 = render_still("TSXDelayMedia", 0, "delay_f0_repeat.png", timeout=120)
    check("delayRender: deterministic pixels + waits again on repeat", info2 and info2.get("barrierWaitMs", 0) >= 20 and sha256_file(p) == sha256_file(p2))

    # Timeout path: unresolved delayRender handle -> error
    timeout_tsx = OUT / "unit" / "DelayTimeout.tsx"
    timeout_tsx.write_text(
        '''import React from "react";
import { AbsoluteFill, Composition, delayRender } from "remotion";
const Main: React.FC = () => {
  delayRender("never continued");
  return <AbsoluteFill style={{ backgroundColor: "#111111" }} />;
};
export const Root: React.FC = () => (
  <Composition id="DelayTimeout" component={Main} durationInFrames={10} fps={30} width={320} height={180} />
);
'''
    )
    res_t, _, _ = render_still("DelayTimeout", 0, "delay_timeout.png", entry=timeout_tsx, extra=["--delay-timeout", "150"], timeout=60)
    combined = (res_t.stderr or "") + (res_t.stdout or "")
    check("delayRender: unresolved handle times out with descriptive error", res_t.returncode != 0 and "delayRender() timed out" in combined and "never continued" in combined, combined.strip()[:220])

    # cancelRender path
    cancel_tsx = OUT / "unit" / "CancelRender.tsx"
    cancel_tsx.write_text(
        '''import React from "react";
import { AbsoluteFill, Composition, cancelRender } from "remotion";
const Main: React.FC = () => {
  cancelRender(new Error("intentional boom"));
  return <AbsoluteFill style={{ backgroundColor: "#111111" }} />;
};
export const Root: React.FC = () => (
  <Composition id="CancelRender" component={Main} durationInFrames={10} fps={30} width={320} height={180} />
);
'''
    )
    res_c, _, _ = render_still("CancelRender", 0, "cancel_render.png", entry=cancel_tsx, timeout=60)
    combined_c = (res_c.stderr or "") + (res_c.stdout or "")
    check("cancelRender: throws ERR_RENDER_CANCELLED before native render", res_c.returncode != 0 and "ERR_RENDER_CANCELLED" in combined_c and "intentional boom" in combined_c, combined_c.strip()[:220])


def test_bridge_compositions():
    print("\n== 11. sdk_bridge_cli.mjs — compositions ==", flush=True)
    check("bridge: exact path tools/tsx_compiler/src/sdk_bridge_cli.mjs exists", BRIDGE.exists())
    res, obj, perr = bridge("compositions", {"entry": str(ROOT), "inputProps": {}})
    check("bridge compositions Root.tsx: single-line pure JSON stdout, exit 0", res.returncode == 0 and perr is None and obj and obj.get("ok") is True, perr or res.stderr[:200])
    comps = (obj or {}).get("compositions", [])
    by_id = {c["id"]: c for c in comps}
    bad = []
    for cid, (w, h, fps, dur) in EXPECTED_ROOT.items():
        c = by_id.get(cid)
        if not c or (c["width"], c["height"], c["fps"], c["durationInFrames"]) != (w, h, fps, dur):
            bad.append(cid)
    check("bridge compositions Root.tsx: 20 comps with exact dims/fps/durations", len(comps) == 20 and not bad, str(bad[:5]))
    keys_ok = all(set(["id", "width", "height", "fps", "durationInFrames", "defaultProps", "propsSchema", "folder", "isStill"]).issubset(c.keys()) for c in comps)
    check("bridge compositions: every descriptor has contract fields", keys_ok)
    check("bridge compositions: sha256 is 64-hex + entry echoed", bool(re.fullmatch(r"[0-9a-f]{64}", str((obj or {}).get("sha256", "")))) and (obj or {}).get("entry") == str(ROOT.resolve()))
    check("bridge compositions: folder Marketing has 2 comps; isStill flags false", sorted(c["id"] for c in comps if c["folder"] == "Marketing") == ["MultiFolderRoot", "TypographyPoster"] and all(c["isStill"] is False for c in comps))

    res_e, obj_e, perr_e = bridge("compositions", {"entry": str(EXTRA), "inputProps": {}})
    comps_e = (obj_e or {}).get("compositions", [])
    be = {c["id"]: c for c in comps_e}
    check("bridge compositions RootExtra: 8 comps, folder P2Extra", res_e.returncode == 0 and perr_e is None and len(comps_e) == 8 and all(c["folder"] == "P2Extra" for c in comps_e), perr_e or res_e.stderr[:200])
    check("bridge compositions RootExtra: TSXStillCard isStill=true, others false", be.get("TSXStillCard", {}).get("isStill") is True and all(be[k]["isStill"] is False for k in EXPECTED_EXTRA if k != "TSXStillCard"))
    zps = be.get("TSXZodSchema", {}).get("propsSchema")
    check("bridge compositions: TSXZodSchema propsSchema non-null object with properties", isinstance(zps, dict) and zps.get("type") == "object" and "count" in zps.get("properties", {}) and zps["properties"]["count"].get("maximum") == 50, json.dumps(zps)[:200])

    res_m, obj_m, perr_m = bridge("compositions", {"entry": str(EXTRA), "inputProps": {"seconds": 4, "wide": True}})
    cm = next((c for c in (obj_m or {}).get("compositions", []) if c["id"] == "TSXCalculateMetadata"), {})
    check("bridge compositions: calculateMetadata reflected for inputProps {seconds:4,wide:true} -> 960x360/120", res_m.returncode == 0 and perr_m is None and (cm.get("width"), cm.get("height"), cm.get("durationInFrames")) == (960, 360, 120), str((cm.get("width"), cm.get("height"), cm.get("durationInFrames"))))

    res_z, obj_z, perr_z = bridge("compositions", {"entry": str(EXTRA), "inputProps": {"count": 999}})
    check("bridge compositions: invalid zod inputProps -> non-zero + {ok:false,error}", res_z.returncode != 0 and perr_z is None and obj_z and obj_z.get("ok") is False and "Zod validation failed" in obj_z.get("error", ""), str(obj_z)[:200])

    res_bad, obj_bad, perr_bad = bridge("compositions", {"entry": "/nonexistent/entry.tsx", "inputProps": {}})
    check("bridge compositions: missing entry -> non-zero + parseable JSON error", res_bad.returncode != 0 and perr_bad is None and obj_bad and obj_bad.get("ok") is False and "not found" in obj_bad.get("error", ""), str(obj_bad)[:160])


def test_bridge_render_media():
    print("\n== 12. sdk_bridge_cli.mjs — render-media (progress/sha/ffprobe) ==", flush=True)
    jobs = [
        ("HelloSpring", ROOT, None, 6, 640, 360, 30),
        ("TSXTransitionFade", EXTRA, None, 6, 640, 360, 30),
        ("TSXColorInterp", EXTRA, None, 6, 640, 360, 30),
        ("TSXZodSchema", EXTRA, {"title": "BRIDGE ZOD", "count": 3}, 6, 640, 360, 30),
        ("TSXDelayMedia", EXTRA, None, 3, 480, 270, 30),
    ]
    for cid, entry, props, nframes, w, h, fps in jobs:
        out_mp4 = OUT / "bridge" / f"{cid}.mp4"
        prog = OUT / "bridge" / f"{cid}.progress.ndjson"
        for p in (out_mp4, prog, Path(str(prog) + ".cancel")):
            if p.exists():
                p.unlink()
        payload = {
            "entry": str(entry),
            "id": cid,
            "inputProps": props or {},
            "outMp4": str(out_mp4),
            "frameRange": [0, nframes],
            "codec": "h264",
            "crf": None,
            "muted": True,
            "concurrency": 1,
            "progressFile": str(prog),
        }
        res, obj, perr = bridge("render-media", payload, timeout=240)
        ok = res.returncode == 0 and perr is None and obj and obj.get("ok") is True
        if not ok:
            check(f"bridge render-media {cid}: ok", False, (perr or res.stderr or res.stdout)[:300])
            continue
        probe = ffprobe_json(out_mp4) if out_mp4.exists() else None
        v = next((s for s in (probe or {}).get("streams", []) if s.get("codec_type") == "video"), {})
        sha_ok = out_mp4.exists() and obj.get("sha256") == sha256_file(out_mp4)
        check(
            f"bridge render-media {cid}: MP4 {nframes} frames {w}x{h} ffprobe + sha256 match",
            out_mp4.exists() and out_mp4.stat().st_size > 500 and int(v.get("nb_read_frames", 0)) == nframes and int(v.get("width", 0)) == w and int(v.get("height", 0)) == h and v.get("codec_name") == "h264" and obj.get("frames") == nframes and obj.get("width") == w and obj.get("height") == h and obj.get("fps") == fps and sha_ok,
            f"obj={obj} probe={v}",
        )
        # progress file
        lines = []
        if prog.exists():
            for line in prog.read_text().splitlines():
                if line.strip():
                    try:
                        lines.append(json.loads(line))
                    except Exception:
                        pass
        pre = [l for l in lines if not l.get("done")]
        last = lines[-1] if lines else {}
        ok_prog = (
            len(lines) >= 2 and len(pre) >= 2
            and pre[0].get("renderedFrames") == 1 and pre[0].get("totalFrames") == nframes
            and all("renderedFrames" in l and "totalFrames" in l for l in lines)
            and last.get("done") is True and last.get("renderedFrames") == nframes and last.get("totalFrames") == nframes
            and [l["renderedFrames"] for l in pre] == sorted(set(l["renderedFrames"] for l in pre))
        )
        check(f"bridge render-media {cid}: progressFile NDJSON ({len(pre)} updates + done line)", ok_prog, f"lines={lines}")

    # invalid frame ranges -> clean JSON error
    for label, fr in [("end > duration", [0, 999]), ("start >= end", [5, 5]), ("negative start", [-1, 4])]:
        res, obj, perr = bridge("render-media", {"entry": str(EXTRA), "id": "TSXColorInterp", "inputProps": {}, "outMp4": str(OUT / "bridge" / "bad_range.mp4"), "frameRange": fr, "concurrency": 1})
        check(f"bridge render-media: invalid frameRange ({label}) -> non-zero JSON error", res.returncode != 0 and perr is None and obj and obj.get("ok") is False and "frameRange" in obj.get("error", ""), str(obj)[:180])

    # invalid zod props through bridge render-media
    res, obj, perr = bridge("render-media", {"entry": str(EXTRA), "id": "TSXZodSchema", "inputProps": {"count": 999}, "outMp4": str(OUT / "bridge" / "bad_zod.mp4"), "frameRange": [0, 3], "concurrency": 1})
    check("bridge render-media: invalid zod props -> non-zero JSON error", res.returncode != 0 and perr is None and obj and obj.get("ok") is False and "Zod validation failed" in obj.get("error", ""), str(obj)[:180])


def test_bridge_cancel():
    print("\n== 13. sdk_bridge_cli.mjs — cancel marker abort ==", flush=True)
    cdir = OUT / "cancel"
    # (a) pre-created cancel marker
    out_pre = cdir / "pre_cancel.mp4"
    prog_pre = cdir / "pre_progress.ndjson"
    for p in (out_pre, prog_pre, Path(str(prog_pre) + ".cancel")):
        if p.exists():
            p.unlink()
    Path(str(prog_pre) + ".cancel").write_text("cancel")
    payload_pre = {
        "entry": str(EXTRA), "id": "TSXTransitionFade", "inputProps": {}, "outMp4": str(out_pre),
        "frameRange": [0, 20], "codec": "h264", "crf": None, "muted": True, "concurrency": 1, "progressFile": str(prog_pre),
    }
    res, obj, perr = bridge("render-media", payload_pre, timeout=120)
    check(
        "bridge cancel: pre-existing .cancel marker -> non-zero {cancelled:true,error:'render cancelled'}, no output",
        res.returncode != 0 and perr is None and obj and obj.get("ok") is False and obj.get("cancelled") is True and obj.get("error") == "render cancelled" and not out_pre.exists(),
        f"rc={res.returncode} obj={obj} {res.stderr[:150]}",
    )

    # (b) mid-render cancel on a heavier 1920x1080 75-frame render
    out_mid = cdir / "mid_cancel.mp4"
    prog_mid = cdir / "mid_progress.ndjson"
    cancel_path = Path(str(prog_mid) + ".cancel")
    for p in (out_mid, prog_mid, cancel_path):
        if p.exists():
            p.unlink()
    payload = {
        "entry": str(ROOT), "id": "FadeTransition", "inputProps": {}, "outMp4": str(out_mid),
        "frameRange": [0, 75], "codec": "h264", "crf": 28, "muted": True, "concurrency": 1, "progressFile": str(prog_mid),
    }
    proc = subprocess.Popen(
        [NODE, str(BRIDGE), "render-media"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=str(HERE), env=ENV,
    )
    try:
        proc.stdin.write(json.dumps(payload))
        proc.stdin.close()
    except Exception:
        pass
    saw_progress = False
    t0 = time.time()
    while time.time() - t0 < 25:
        if proc.poll() is not None:
            break
        try:
            if prog_mid.exists() and prog_mid.stat().st_size > 0:
                saw_progress = True
                cancel_path.write_text("cancel")
                break
        except OSError:
            pass
        time.sleep(0.005)
    try:
        proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    stdout = proc.stdout.read() if proc.stdout else ""
    stderr = proc.stderr.read() if proc.stderr else ""
    lines = [l for l in (stdout or "").strip().splitlines() if l.strip()]
    obj_mid = None
    if len(lines) == 1:
        try:
            obj_mid = json.loads(lines[0])
        except Exception:
            obj_mid = None
    check(
        "bridge cancel: mid-render .cancel marker aborts render -> non-zero {cancelled:true}",
        saw_progress and proc.returncode != 0 and obj_mid and obj_mid.get("ok") is False and obj_mid.get("cancelled") is True and obj_mid.get("error") == "render cancelled",
        f"saw_progress={saw_progress} rc={proc.returncode} stdout={stdout[:200]} stderr={stderr[:120]}",
    )
    check("bridge cancel: partial MP4 removed after cancellation", not out_mid.exists(), f"exists={out_mid.exists()}")
    time.sleep(0.4)
    ps = run_cmd(["ps", "-eo", "pid,cmd"], timeout=30)
    stragglers = [
        l for l in ps.stdout.splitlines()
        if ("mid_cancel.mp4" in l or "/rattle-tsx-render-" in l or str(prog_mid) in l) and "ps -eo" not in l and "grep" not in l
    ]
    check("bridge cancel: no lingering ffmpeg/rattle child processes", not stragglers, str(stragglers[:3]))


def test_final_checks():
    print("\n== 14. Tier A no-browser + cleanliness ==", flush=True)
    check("spy: decoy chrome/chromium binaries never invoked by CLI or bridge", not SPY_MARKER.exists(), SPY_MARKER.read_text()[:200] if SPY_MARKER.exists() else "")
    files = [f for f in list((HERE / "src").glob("*.mjs")) + [HERE / "cli.mjs"] if f.is_file() and not f.name.startswith("._")]
    offenders = []
    for f in files:
        low = f.read_bytes().decode("utf-8", errors="ignore").lower()
        for pat in ("chrome", "chromium", "puppeteer", "playwright", "tier_b"):
            if pat in low:
                offenders.append(f"{f.name}:{pat}")
    check("static: Tier A source (src/*.mjs + cli.mjs) has zero browser code refs", not offenders, str(offenders))
    check_dependencies(HERE, check)
    tmp_dirs = [p.name for p in OUT.rglob("*") if p.is_dir() and p.name.startswith(("rattle-tsx-render-", ".zerochrome-render-"))]
    check("cleanup: no leftover render directories", len(tmp_dirs) == 0, str(tmp_dirs[:5]))


def main():
    t0 = time.time()
    print(f"P2-extra TSX feature + SDK bridge test suite — node={NODE}", flush=True)
    test_compositions()
    test_unit_shims()
    test_transition_fade()
    test_transition_slide()
    test_color_interp()
    test_fit_text()
    test_zod_schema()
    test_calculate_metadata()
    test_still_card()
    test_delay_media()
    test_bridge_compositions()
    if PREVIEW:
        print("Preview fixture run excludes the native SDK media and cancellation tests.")
    else:
        test_bridge_render_media()
        test_bridge_cancel()
    test_final_checks()
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    print(f"\n==== EXTRA SUMMARY: {passed}/{len(RESULTS)} checks passed, {failed} failed in {time.time() - t0:.1f}s ====", flush=True)
    if FAILURES:
        print("FAILURES:")
        for f in FAILURES:
            print("  -", f)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps({"passed": passed, "failed": failed, "checks": RESULTS}, indent=2))
    print(f"summary: {OUT / 'summary.json'}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
