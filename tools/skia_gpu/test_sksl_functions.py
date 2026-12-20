#!/usr/bin/env python3
"""Tests for user-defined SkSL helper functions, uniform defaults, while loops,
and cross-rendering the light_leaks SkSL export on the CPU compiler + C VM.

Invoked from test_skia_gpu.py (`run_function_tests(check, OUT_DIR)`) and also
runnable standalone: `python3 test_sksl_functions.py`.
"""
from __future__ import annotations

import hashlib
import math
import os
import random
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from sksl import SkslError, SkslInterpreter, compile_sksl, parse_sksl  # noqa: E402

LIGHT_LEAK_PATH = "/tmp/light_leaks_out/light_leak.sksl"


# ---------------------------------------------------------------------------
# Test shaders exercising user-defined helper functions
# ---------------------------------------------------------------------------

FUNC_PROGRAMS = {
    "linstep_early_return": """
float linstep(float a, float b, float x) {
    if (x <= a) { return 0.0; }
    if (x >= b) { return 1.0; }
    return (x - a) / (b - a);
}
half4 main(float2 p) {
    float u = linstep(10.0, 100.0, p.x);
    float v = linstep(-5.0, 5.0, p.y * 0.01);
    return half4(u, v, u * v, 1.0);
}
""",
    "hsv_helper_chain": """
float3 hsv2rgb(float3 c) {
    float3 p = abs(fract(float3(c.x + 1.0, c.x, c.x - 1.0)) * 6.0 - 3.0);
    float3 q = clamp(p - 1.0, 0.0, 1.0);
    return c.z * mix(float3(1.0), q, c.y);
}
float3 make_color(float h) {
    return hsv2rgb(float3(fract(h), 0.85, 0.95));
}
half4 main(float2 p) {
    float h = p.x / iResolution.x + p.y / iResolution.y * 0.3;
    float3 col = make_color(h);
    return half4(col, 1.0);
}
""",
    "nested_calls_slot_isolation": """
float inner(float x) {
    float t = x * 2.0 + 1.0;
    return t * t;
}
float outer(float x) {
    float a = inner(x);
    float b = inner(x + 0.25);
    return a - b;
}
half4 main(float2 p) {
    float u = inner(p.x * 0.01) + outer(p.y * 0.02);
    float v = inner(p.x * 0.005) * outer(p.x * 0.01 + p.y * 0.008);
    float w = inner(inner(p.x * 0.002) + inner(p.y * 0.003));
    return half4(fract(u), fract(v), fract(w), 1.0);
}
""",
    "for_loop_uniform_in_helper": """
uniform float u_k = 2.5;
float accum(float x) {
    float s = 0.0;
    for (int i = 0; i < 6; i++) {
        float fi = float(i);
        s += sin(x * (fi + 1.0) + u_k) / (fi + 1.0);
    }
    return s;
}
half4 main(float2 p) {
    float a = accum(p.x * 0.01);
    float b = accum(p.y * 0.013);
    return half4(fract(a), fract(b), fract(a * b), 1.0);
}
""",
    "while_loop_helper": """
float while_sum(float x) {
    float s = 0.0;
    float k = 1.0;
    int n = 0;
    while (k < 4.0 && n < 20) {
        s += sin(x * k);
        k += 0.7;
        n += 1;
    }
    return s;
}
half4 main(float2 p) {
    float a = while_sum(p.x * 0.02);
    float b = while_sum(p.y * 0.03 + 1.0);
    return half4(fract(a), fract(b), fract(a + b), 1.0);
}
""",
    "void_helper_early_return": """
void noop_check(float x) {
    if (x < 0.0) { return; }
    float y = x * 2.0;
}
half4 main(float2 p) {
    noop_check(p.x);
    noop_check(p.y - 100.0);
    return half4(p.x / iResolution.x, p.y / iResolution.y, 0.5, 1.0);
}
""",
    "forward_reference_order": """
float g(float x) { return h(x) + 1.0; }
float h(float x) { return x * 2.0; }
half4 main(float2 p) {
    return half4(fract(g(p.x * 0.01)), fract(h(p.y * 0.01)), 0.2, 1.0);
}
""",
}


def _parity_check(check, name, src, uniforms, coords, w=640, h=360, time=0.5, tol=1e-4):
    prog = parse_sksl(src)
    comp = compile_sksl(prog)
    interp = SkslInterpreter(prog)
    maxerr = 0.0
    for (x, y) in coords:
        a = interp.run([x, y], uniforms=uniforms, w=w, h=h, time=time)
        b = comp.eval([x, y], uniforms=uniforms, w=w, h=h, time=time)
        if len(a) != len(b):
            raise AssertionError(f"{name}: interpreter width {len(a)} != VM width {len(b)}")
        for u, v in zip(a, b):
            if math.isfinite(u) and math.isfinite(v):
                maxerr = max(maxerr, abs(u - v))
    check(maxerr <= tol, f"SkSL helper shader {name}: interpreter vs C VM max error {maxerr:.3e} <= {tol}")
    print(f"  func {name:30s} ncode={comp.ncode:4d} max|interp-VM|={maxerr:.3e}")
    return maxerr, prog, comp, interp


def _make_light_leak_png(out_dir, comp, check):
    """Render 640x360 light_leak at iTime=0.5 for uHueShift=0 and 120."""
    W, H = 640, 360
    raw0 = comp.render_rgba(W, H, uniforms={"uHueShift": 0}, time=0.5)
    raw120 = comp.render_rgba(W, H, uniforms={"uHueShift": 120}, time=0.5)
    raw0b = comp.render_rgba(W, H, uniforms={"uHueShift": 0}, time=0.5)
    check(raw0 == raw0b and len(raw0) == W * H * 4,
          "light_leak C VM 640x360 render deterministic & correct byte size")
    img0 = np.frombuffer(raw0, dtype=np.uint8).reshape(H, W, 4)
    img120 = np.frombuffer(raw120, dtype=np.uint8).reshape(H, W, 4)
    alpha_frac0 = float((img0[..., 3] > 8).mean())
    color_frac0 = float((img0[..., :3].sum(axis=-1) > 12).mean())
    alpha_frac120 = float((img120[..., 3] > 8).mean())
    check(alpha_frac0 > 0.05 and color_frac0 > 0.05 and alpha_frac120 > 0.05,
          f"light_leak renders non-blank: hue0 alpha>8={alpha_frac0*100:.1f}% colored={color_frac0*100:.1f}%, "
          f"hue120 alpha>8={alpha_frac120*100:.1f}%")
    mask = (img0[..., 3] > 16) | (img120[..., 3] > 16)
    diff = np.abs(img0[..., :3].astype(np.int32) - img120[..., :3].astype(np.int32))
    mean_abs = float(diff[mask].mean()) if mask.any() else 0.0
    frac16 = float((diff.max(axis=-1)[mask] > 16).mean()) if mask.any() else 0.0
    psnr = None
    if mask.any():
        mse = float(np.mean(diff[mask].astype(np.float64) ** 2))
        psnr = float("inf") if mse < 1e-12 else 10.0 * math.log10(255.0 * 255.0 / mse)
    check(mean_abs > 10.0 and frac16 > 0.5,
          f"light_leak uHueShift=0 vs 120 pixels differ substantially "
          f"(mean_abs_diff={mean_abs:.2f}, frac>16={frac16*100:.1f}%)")
    # side-by-side composite over dark backdrop with 4px separator
    bg = np.array([5.0, 7.0, 12.0])
    def comp_bg(img):
        a = img[..., 3:4].astype(np.float64) / 255.0
        rgb = img[..., :3].astype(np.float64)
        return np.clip(rgb * a + bg * (1.0 - a) + 0.5, 0, 255).astype(np.uint8)
    sep = np.full((H, 4, 3), 235, dtype=np.uint8)
    side = np.concatenate([comp_bg(img0), sep, comp_bg(img120)], axis=1)
    os.makedirs(out_dir, exist_ok=True)
    png_path = os.path.join(out_dir, "light_leak_sksl_render.png")
    Image.fromarray(side, "RGB").save(png_path)
    check(os.path.exists(png_path) and os.path.getsize(png_path) > 5000,
          f"light_leak side-by-side PNG saved ({os.path.getsize(png_path)} B)")
    print(f"  light_leak 640x360: alpha>8={alpha_frac0*100:.1f}% colored={color_frac0*100:.1f}% "
          f"hue0-vs-120 mean_abs_diff={mean_abs:.2f} frac>16={frac16*100:.1f}% "
          f"PSNR={psnr:.2f} dB" if psnr is not None else "")
    print(f"  light_leak PNG: {png_path} (640x360 hue0 | 4px | 640x360 hue120)")
    return png_path, mean_abs, frac16


def run_function_tests(check, out_dir="/tmp/skia_test_out"):
    """Run all user-function / light_leak tests; `check(cond, desc)` records pass/fail."""
    print("\n=== [B2] SkSL user-defined helper functions, uniform defaults, light_leak cross-render ===")
    rng = random.Random(987654321)
    W, H = 640, 360
    coords = [(rng.uniform(0.0, float(W)), rng.uniform(0.0, float(H))) for _ in range(100)]
    total_max = 0.0

    # --- helper-function programs: interpreter vs C VM parity
    for name, src in FUNC_PROGRAMS.items():
        me, _, _, _ = _parity_check(check, name, src, {}, coords, w=W, h=H, time=0.5)
        total_max = max(total_max, me)
    print(f"  helper-function programs max |interp-VM| = {total_max:.3e}")

    # --- light_leak.sksl cross-render (read-only input)
    if not os.path.exists(LIGHT_LEAK_PATH):
        raise AssertionError(f"light_leak SkSL not found at {LIGHT_LEAK_PATH}")
    with open(LIGHT_LEAK_PATH, "r") as f:
        leak_src = f.read()
    leak_prog = parse_sksl(leak_src)
    leak_comp = compile_sksl(leak_prog)
    leak_interp = SkslInterpreter(leak_prog)
    print(f"  light_leak helpers={list(leak_prog.functions.keys())} ncode={leak_comp.ncode}")
    print(f"  light_leak uniform defaults (parsed from file): {leak_prog.uniform_defaults}")
    check(set(leak_prog.functions.keys()) >= {"hash21", "vnoise", "hueRotate"},
          f"light_leak helper functions parsed: {sorted(leak_prog.functions.keys())}")
    check(abs(leak_prog.uniform_defaults.get("uIntensity", [0])[0] - 0.9) < 1e-6 and
          abs(leak_prog.uniform_defaults.get("uHueShift", [0])[0] - 45.0) < 1e-4,
          f"light_leak default initializers parsed (file declares uIntensity=0.900000, uHueShift=45.0)")
    leak_max = 0.0
    for hue in (0, 120):
        me, _, _, _ = _parity_check(check, f"light_leak hue={hue}", leak_src,
                                    {"uHueShift": hue}, coords, w=W, h=H, time=0.5, tol=1e-4)
        leak_max = max(leak_max, me)
    # explicit uIntensity=0.85 override also parity-checked on 25 coords
    me_ov, _, _, _ = _parity_check(check, "light_leak uIntensity=0.85 override", leak_src,
                                   {"uHueShift": 0, "uIntensity": 0.85}, coords[:25],
                                   w=W, h=H, time=0.5, tol=1e-4)
    leak_max = max(leak_max, me_ov)
    print(f"  light_leak interpreter-vs-C-VM max |channel diff| = {leak_max:.3e}")
    png_path, mean_abs, frac16 = _make_light_leak_png(out_dir, leak_comp, check)

    # --- uniform defaults / explicit builtin declarations / missing uniform -> 0
    def_uni_src = """
uniform float u_a = 0.25;
uniform float3 u_b = 0.5;
uniform float u_missing;
uniform float2 iResolution;
uniform float iTime;
half4 main(float2 p) {
    return half4(u_a, u_b.y, u_missing + iTime * 0.1 + iResolution.x / 1000.0, 1.0);
}
"""
    dp = parse_sksl(def_uni_src)
    dc = compile_sksl(dp)
    di = SkslInterpreter(dp)
    a = di.run([1.0, 2.0], uniforms={}, w=640, h=360, time=0.5)
    b = dc.eval([1.0, 2.0], uniforms={}, w=640, h=360, time=0.5)
    exp1 = [0.25, 0.5, 0.0 + 0.05 + 0.64, 1.0]
    check(all(abs(x - y) <= 1e-5 for x, y in zip(a, exp1)) and
          all(abs(x - y) <= 1e-5 for x, y in zip(b, exp1)),
          f"uniform defaults: scalar default, vector broadcast, missing->0, explicit iResolution/iTime builtin mapping "
          f"(interp={[round(v,4) for v in a]}, vm={[round(v,4) for v in b]})")
    a2 = di.run([1.0, 2.0], uniforms={"u_a": 0.75, "u_b": [0.1, 0.2, 0.3], "u_missing": 0.125,
                                      "iResolution": [800.0, 600.0], "iTime": 2.0},
                w=640, h=360, time=0.5)
    b2 = dc.eval([1.0, 2.0], uniforms={"u_a": 0.75, "u_b": [0.1, 0.2, 0.3], "u_missing": 0.125,
                                       "iResolution": [800.0, 600.0], "iTime": 2.0},
                 w=640, h=360, time=0.5)
    exp2 = [0.75, 0.2, 0.125 + 0.2 + 0.8, 1.0]
    check(all(abs(x - y) <= 1e-5 for x, y in zip(a2, exp2)) and
          all(abs(x - y) <= 1e-5 for x, y in zip(b2, exp2)),
          f"uniform explicit overrides (incl iResolution/iTime) match expected {[round(v,4) for v in exp2]}")
    print(f"  uniform defaults interp={[round(v,4) for v in a]} vm={[round(v,4) for v in b]} "
          f"override interp={[round(v,4) for v in a2]}")

    # --- static rejection tests
    rec_cases = [
        ("direct_recursion",
         "float f(float x) { if (x <= 0.0) { return 0.0; } return f(x - 1.0); }\n"
         "half4 main(float2 p) { return half4(f(p.x)); }",
         ["recursive", "f -> f"]),
        ("mutual_recursion",
         "float a(float x) { return b(x); }\nfloat b(float x) { return a(x); }\n"
         "half4 main(float2 p) { return half4(a(p.x)); }",
         ["recursive", "a -> b -> a"]),
    ]
    for nm, bad, must in rec_cases:
        raised = None
        try:
            compile_sksl(bad)
        except SkslError as ex:
            raised = ex
        except RecursionError as ex:  # noqa: PERF203
            raise AssertionError(f"{nm} caused RecursionError instead of clean SkslError")
        check(raised is not None and all(m in str(raised) for m in must),
              f"{nm} rejected statically with clear SkslError: {raised}")
        print(f"  reject {nm}: {raised}")

    # inline depth budget (33-deep chain > 32)
    chain = "".join(f"float f{i}(float x) {{ return f{i+1}(x) + 1.0; }}\n" for i in range(34))
    chain += "float f34(float x) { return x; }\n"
    chain += "half4 main(float2 p) { return half4(f0(p.x) * 0.001); }"
    raised = None
    try:
        compile_sksl(chain)
    except SkslError as ex:
        raised = ex
    check(raised is not None and "inlining depth limit" in str(raised),
          f"inline call depth limit (32) rejects deep chain: {raised}")
    print(f"  reject inline_depth_33: {raised}")

    # wrong arg count / wrong arg type / void as value / bad return type / bad default
    bad_cases = [
        ("wrong_argc",
         "float f(float x) { return x * 2.0; }\n"
         "half4 main(float2 p) { return half4(f(p.x, p.y)); }",
         "expects 1 argument"),
        ("wrong_arg_type",
         "float f(float3 v) { return v.x; }\n"
         "half4 main(float2 p) { return half4(f(p)); }",
         "expects float3"),
        ("void_as_value",
         "void g(float x) { float y = x; }\n"
         "half4 main(float2 p) { half4 r = half4(g(p.x), 0.0, 0.0, 1.0); return r; }",
         "void function"),
        ("bad_return_type",
         "float f(float x) { return float2(x, x); }\n"
         "half4 main(float2 p) { return half4(f(p.x)); }",
         "return type"),
        ("nonconst_uniform_default",
         "uniform float u_a = 0.5;\nuniform float u_b = u_a;\n"
         "half4 main(float2 p) { return half4(u_b); }",
         "constant expression"),
    ]
    for nm, bad, must in bad_cases:
        raised = None
        try:
            compile_sksl(bad)
        except SkslError as ex:
            raised = ex
        except Exception as ex:  # noqa: BLE001
            raise AssertionError(f"{nm} raised non-SkslError {type(ex).__name__}: {ex}")
        check(raised is not None and must in str(raised),
              f"malformed helper `{nm}` raises clean SkslError ({must!r}): {raised}")
        print(f"  reject {nm}: {raised}")

    print(f"  [B2] function tests done (light_leak PNG: {png_path})")
    return {"light_leak_max_err": leak_max, "helper_max_err": total_max,
            "light_leak_png": png_path, "hue_mean_abs_diff": mean_abs,
            "hue_frac_diff_gt16": frac16}


def main():
    passed = []
    failed = []

    def check(cond, desc):
        if cond:
            passed.append(desc)
        else:
            failed.append(desc)
            raise AssertionError(desc)

    try:
        run_function_tests(check, "/tmp/skia_test_out")
    except AssertionError as ex:
        print(f"FAILED: {ex}")
        sys.exit(1)
    print(f"\nALL {len(passed)} FUNCTION CHECKS PASSED")


if __name__ == "__main__":
    main()
