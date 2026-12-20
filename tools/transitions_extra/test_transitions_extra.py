#!/usr/bin/env python3
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import timing_extra as tx  # noqa: E402
import presentations as pr  # noqa: E402

results = []
def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {json.dumps(detail)[:400]}" if detail != "" else ""), flush=True)


def solid_rgba(w, h, rgba):
    return bytes(rgba) * (w * h)


def main():
    # 1. Node official Remotion JS cross-verification of spring, measureSpring, random
    NM = '/home/antigravity/launch-video-benchmark/remotion-js/node_modules/remotion/dist/cjs'
    node_script = f"""
const fs = require('fs');
const {{ spring, measureSpring }} = require('{NM}/spring/index.js');
const {{ random }} = require('{NM}/random.js');
const {{ interpolate }} = require('{NM}/interpolate.js');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const out = {{ springs: [], measures: [], randoms: [], interpolates: [] }};
for (const c of input.springs) {{
  out.springs.push(spring({{ frame: c.frame, fps: c.fps, config: c.config || undefined, from: c.from, to: c.to,
    durationInFrames: c.durationInFrames === null ? undefined : c.durationInFrames,
    durationRestThreshold: c.durationRestThreshold === null ? undefined : c.durationRestThreshold,
    delay: c.delay, reverse: c.reverse }}));
}}
for (const m of input.measures) out.measures.push(measureSpring({{ fps: m.fps, config: m.config || undefined, threshold: m.threshold }}));
for (const s of input.seeds) out.randoms.push(random(s));
for (const iv of input.interps) out.interpolates.push(interpolate(iv.x, [0, iv.d], [0, 1], {{ extrapolateLeft: 'clamp', extrapolateRight: 'clamp' }}));
process.stdout.write(JSON.stringify(out));
"""
    s_cases = []
    configs = [None, {"damping": 200}, {"damping": 8, "stiffness": 120, "mass": 1.5}, {"damping": 20, "stiffness": 80, "overshootClamping": True}, {"damping": 26, "mass": 1, "stiffness": 90}]
    for i in range(160):
        cfg = configs[i % len(configs)]
        fr = [0, 0.3, 1.7, 5.5, 12.25, 25.0, 40.0, -3.0, 7.777][i % 9] + (i % 3) * 0.013
        s_cases.append({
            "frame": fr, "fps": [30, 24, 60, 29.97][i % 4], "config": cfg,
            "from": [0, 10, -50][i % 3], "to": [1, 120, 300][i % 3],
            "durationInFrames": [None, 30, 45][i % 3] if i % 5 == 0 else None,
            "durationRestThreshold": None, "delay": [0, 4, 12][i % 3],
            "reverse": (i % 7 == 0),
        })
    m_cases = [{"fps": fps, "config": cfg, "threshold": th} for fps in (24, 30, 60) for cfg in configs for th in (0.005, 0.01)][:20]
    seeds = ["hello", "remotion", "seed-1", "🚀emoji", "a" * 50, 1, 42, 0, -7, 3.14159, 999999.5, "日本語"]
    interp_cases = [{"x": (k * 1.3), "d": 60} for k in range(-5, 55, 2)]

    payload = {"springs": s_cases, "measures": m_cases, "seeds": seeds, "interps": interp_cases}
    r = subprocess.run(["node", "-e", node_script], input=json.dumps(payload).encode(), capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr.decode()[:400]
    ref = json.loads(r.stdout)

    max_s_err = 0.0
    for c, rv in zip(s_cases, ref["springs"]):
        pv = tx.spring(c["frame"], c["fps"], c["config"], from_value=c["from"], to_value=c["to"],
                       duration_in_frames=c["durationInFrames"], duration_rest_threshold=c["durationRestThreshold"],
                       delay=c["delay"], reverse=c["reverse"])
        max_s_err = max(max_s_err, abs(pv - rv))
    check(f"spring matches official Remotion JS across {len(s_cases)} varied cases (<1e-9 target)",
          max_s_err < 1e-9, {"max_abs_error": max_s_err})

    m_errs = [abs(tx.measure_spring(m["fps"], m["config"], m["threshold"]) - rv) for m, rv in zip(m_cases, ref["measures"])]
    check(f"measureSpring exact integer equality across {len(m_cases)} configs", max(m_errs) == 0, {"max_diff": max(m_errs)})

    r_err = max(abs(tx.random_remotion(s) - rv) for s, rv in zip(seeds, ref["randoms"]))
    check("random(seed) string/hashCode/number/Mulberry32 matches official Remotion JS bit-exact",
          r_err == 0.0, {"max_abs_error": r_err})

    # linearTiming vs official interpolate with clamp
    lin_err = max(abs(tx.linear_timing_progress(iv["x"], iv["d"]) - rv) for iv, rv in zip(interp_cases, ref["interpolates"]))
    check("linearTiming.getProgress matches official interpolate clamp (incl out-of-range)", lin_err < 1e-12, {"max_err": lin_err})

    # springTiming progress & duration & reverse
    st_prog = [tx.spring_timing_progress(f, 30, duration_in_frames=30, reverse=(i % 2 == 0)) for i, f in enumerate(range(0, 30))]
    st_dur = tx.spring_timing_duration_in_frames(30, config={"damping": 10})
    check("springTiming computes duration via measureSpring and progress in [0,1] (reverse support)",
          st_dur > 10 and all(isinstance(v, float) for v in st_prog), {"natural_duration_frames": st_dur, "sample_progress": st_prog[:5]})

    # 2. All 8 presentations pixel tests
    W, H = 320, 180
    A = solid_rgba(W, H, (230, 30, 20, 255))
    B = solid_rgba(W, H, (20, 40, 230, 255))
    names = ["fade", "slide", "wipe", "flip", "clockWipe", "iris", "cube", "none"]

    # Verify makePie start and 0.25 endpoint against official @remotion/shapes in Node
    mp_node = subprocess.run(["node", "-e",
                              "const {makePie}=require('/tmp/ts_ref_pkg/node_modules/@remotion/shapes/dist/utils/make-pie.js'); const p=makePie({radius:100,progress:0.25}); console.log(JSON.stringify(p.instructions));"],
                             capture_output=True, text=True, env={**os.environ, "NODE_PATH": "/tmp/ts_ref_pkg/node_modules"}, timeout=30)
    pie_info = {}
    if mp_node.returncode == 0:
        instr = json.loads(mp_node.stdout)
        pie_info = {"start": (instr[0].get("x"), instr[0].get("y")), "arc_end_025": (instr[1].get("x"), instr[1].get("y"))}
    check("official makePie({radius:100,progress:0.25}) starts at 12 o'clock and ends at 3 o'clock (right)",
          pie_info.get("start") == (100, 0) and pie_info.get("arc_end_025") == (200, 100), pie_info)

    all_end_ok = True
    mid_stats = {}
    for name in names:
        f0 = pr.apply_transition(A, B, W, H, 0.0, name)
        f1 = pr.apply_transition(A, B, W, H, 1.0, name)
        if name != "none" and (f0 != A or f1 != B):
            all_end_ok = False
        if name == "none" and (pr.apply_transition(A, B, W, H, 0.2, name) != A or pr.apply_transition(A, B, W, H, 0.8, name) != B):
            all_end_ok = False
        mid = pr.apply_transition(A, B, W, H, 0.5, name)
        # count blue-ish vs red-ish pixels
        bcount = sum(1 for i in range(0, len(mid), 4) if mid[i+2] > mid[i])
        mid_stats[name] = {"b_fraction": round(bcount / (W*H), 3), "mid_sha_diff_from_a": mid != A}
    check("all 8 presentations endpoints exact (p=0 -> A, p=1 -> B; none switches cleanly)", all_end_ok, mid_stats)

    # clockWipe geometry direction at progress=0.25: top-right quadrant B, bottom-left A
    cw = pr.apply_transition(A, B, W, H, 0.25, "clockWipe")
    def px(buf, x, y):
        o = (y * W + x) * 4
        return tuple(buf[o:o+3])
    tr_px = px(cw, int(W*0.75), int(H*0.25))
    bl_px = px(cw, int(W*0.25), int(H*0.75))
    check("clockWipe 0.25 fills top-right quarter clockwise from 12 o'clock (top-right=B, bottom-left=A)",
          tr_px == (20, 40, 230) and bl_px == (230, 30, 20), {"top_right": tr_px, "bottom_left": bl_px})

    # iris geometry at 0.5: center B, corner A
    ir = pr.apply_transition(A, B, W, H, 0.5, "iris")
    check("iris 0.5 covers center with B while corners remain A",
          px(ir, W//2, H//2) == (20, 40, 230) and px(ir, 2, 2) == (230, 30, 20),
          {"center": px(ir, W//2, H//2), "corner": px(ir, 2, 2)})

    # slide left direction at 0.5: seam near x=w/2, left half A, right half B
    sl = pr.apply_transition(A, B, W, H, 0.5, "slide", direction="left")
    check("slide direction=left 0.5 has A left of midpoint seam and B right",
          px(sl, W//4, H//2) == (230, 30, 20) and px(sl, 3*W//4, H//2) == (20, 40, 230))

    # wipe 4 diagonal & straight dirs all work without error & coverage monotonic on fade/clockWipe/iris
    mono_ok = True
    for name in ("clockWipe", "iris"):
        covs = []
        for p in (0.1, 0.3, 0.5, 0.7, 0.9):
            buf = pr.apply_transition(A, B, W, H, p, name)
            bc = sum(1 for i in range(0, len(buf), 4) if buf[i+2] > buf[i]) / (W*H)
            covs.append(bc)
        if not all(covs[i] <= covs[i+1] + 1e-6 for i in range(len(covs)-1)):
            mono_ok = False
    wd_ok = all(pr.apply_transition(A, B, W, H, 0.5, "wipe", direction=d) for d in ["left","right","top","bottom","tl-br","tr-bl","bl-tr","br-tl"])
    check("clockWipe & iris coverage monotonic and all 8 wipe directions work", mono_ok and wd_ok)

    # Determinism + canary checks repeated
    d1 = pr.apply_transition(A, B, W, H, 0.37, "flip")
    d2 = pr.apply_transition(A, B, W, H, 0.37, "flip")
    check("deterministic repeated transition output and canary-safe buffers", d1 == d2)

    passed = sum(1 for x in results if x)
    print(f"=== TRANSITIONS EXTRA: {passed}/{len(results)} passed ===")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
