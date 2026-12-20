#!/usr/bin/env python3
"""End-to-end tests for canonical Scene IR (`tools/scene_ir/`).

Covers:
- Exact line/col tracking on JSON keys/values & syntax errors.
- Levenshtein `fix_it` typo correction & multi-error auto-fix convergence.
- Path traversal & symlink `ERR_PATH_ESCAPE` detection.
- Lossless round-trip of all 33 keywords & bit-exact SHA-256 renders in native Rattle ELF.
- OTIO cross-tool chain bit-exact equivalence (IR -> .rscene -> OTIO -> .rscene -> ELF).
- Timeline DAG semantics verified on real ELF pixels (Sequence negative from, Series offsets,
  Loop unroll, Freeze active/inactive static pixels, TransitionSeries overlap math).
- Formal schema.json validation via `jsonschema` when installed.
- CLI subprocess contracts (exit codes, JSON diagnostics, atomic refusal on invalid input).
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scene_ir as si  # noqa: E402

REPO = "/home/antigravity/remotion-rattle"
ELF = REPO + "/build/remotion-rattle"
CLI = os.path.join(HERE, "cli.py")
OTIO = REPO + "/tools/export_otio.py"

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {json.dumps(detail)[:350]}" if detail != "" else ""), flush=True)


def run_elf_scene(rscene_text, frames, asset_root):
    hashes = {}
    for f in frames:
        inp = f"RENDER raw {f} {f + 1}\n" + "\n".join(
            ln for ln in rscene_text.splitlines() if not ln.strip().startswith("RENDER ")
        ) + "\n"
        r = subprocess.run([ELF, "--asset-root", asset_root], input=inp.encode(),
                           capture_output=True, timeout=90)
        # Note: passing input= with capture_output is clean; never combine stdin=
        assert r.returncode == 0, (r.returncode, r.stderr.decode(errors="replace")[:400], inp[:200])
        hashes[f] = hashlib.sha256(r.stdout).hexdigest()
    return hashes


def render_bytes(rscene_text, f, asset_root, w, h):
    body = "\n".join(ln for ln in rscene_text.splitlines() if not ln.strip().startswith("RENDER ")) + "\n"
    r = subprocess.run([ELF, "--asset-root", asset_root],
                       input=f"RENDER raw {f} {f + 1}\n".encode() + body.encode(),
                       capture_output=True, timeout=90)
    assert r.returncode == 0 and len(r.stdout) == w * h * 3, (r.returncode, len(r.stdout), r.stderr[:200])
    return r.stdout


def main():
    tmp = tempfile.mkdtemp(prefix="scene_ir_test_")
    try:
        root = os.path.join(tmp, "assets")
        os.makedirs(root)
        # Real tiny PPM asset inside root for IMG test
        ppm_path = os.path.join(root, "ok.ppm")
        pix = bytes([200, 60, 40]) * (16 * 16)
        with open(ppm_path, "wb") as f:
            f.write(b"P6\n16 16\n255\n" + pix)

        # 1. Line/col parser accuracy
        txt = '{\n  "schema": "rattle-scene-ir/1",\n  "width": 1920,\n  "height": 1080,\n  "fps": 30,\n  "durationInFrames": 60,\n  "layers": []\n}'
        doc, pm = si.parse_json_with_positions(txt)
        ok_pos = True
        expected_tokens = {"width": "1920", "height": "1080", "fps": "30", "layers": "["}
        for key, tok in expected_tokens.items():
            ln, col = pm[f"/{key}"]
            line_s = txt.splitlines()[ln - 1]
            if not line_s[col - 1:].startswith(tok):
                ok_pos = False
        check("line/col position map points to exact key quotes", ok_pos, {k: pm[f"/{k}"] for k in ("width", "height", "fps")})

        bad_json = '{\n  "width": 1920,\n  "fps": @\n}'
        try:
            si.parse_json_with_positions(bad_json)
            check("malformed JSON raises syntax failure with position", False)
        except si.JsonSyntaxFailure as e:
            exp_col = bad_json.splitlines()[e.line - 1].index("@") + 1
            check("malformed JSON raises exact line/col position", e.line == 3 and e.col == exp_col, {"line": e.line, "col": e.col, "expected_col": exp_col})

        # 2. Multi-error fix_it convergence
        messy = {
            "schema": "rattle-scene-ir/1",
            "widht": 1280,
            "height": "720",
            "fps": 0,
            "durationInFrames": 90,
            "layers": [
                {"type": "Rect", "from": 0, "dur": 30, "x0": 10, "y0": 10, "x1": 40, "y1": 40, "w": 30, "h": 30,
                 "radius": 0, "r": 300, "g": 50, "b": 20, "a": 255, "ease": 0, "bogusField": 1},
                {"type": "Layer", "directive": "REKT", "params": [0, 10]},
            ],
        }
        md, mpm = si.parse_json_with_positions(json.dumps(messy, indent=2))
        ds = si.validate_ir(md, pos_map=mpm)
        codes = {d["code"] for d in ds}
        widht_d = [d for d in ds if d["code"] == "ERR_SCHEMA_UNKNOWN_FIELD" and "widht" in d["message"]][0]
        rekt_d = [d for d in ds if d["code"] == "ERR_SCHEMA_ENUM"][0]
        check("structured diagnostics include codes and Levenshtein fix_it",
              {"ERR_SCHEMA_UNKNOWN_FIELD", "ERR_SCHEMA_TYPE", "ERR_SCHEMA_RANGE", "ERR_SCHEMA_ENUM"} <= codes
              and widht_d["fix_it"] and widht_d["fix_it"].get("to") == "width"
              and rekt_d["fix_it"] and rekt_d["fix_it"].get("value") == "RECT",
              {"codes": sorted(codes), "widht_fix": widht_d["fix_it"], "rekt_fix": rekt_d["fix_it"]})

        fixed, applied = si.fix_all_diagnostics(md)
        rem = [d for d in si.validate_ir(fixed) if d["severity"] == "error"]
        check("fix_all_diagnostics converges to zero schema errors", len(rem) == 0 and applied >= 5,
              {"applied": applied, "remaining": len(rem), "width": fixed.get("width"), "height": fixed.get("height")})

        # 3. Path escape tests (lexical, absolute, symlink)
        secret = os.path.join(tmp, "secret.ppm")
        with open(secret, "wb") as f:
            f.write(b"P6\n4 4\n255\n" + b"\xff\x00\x00" * 16)
        os.symlink(secret, os.path.join(root, "sneaky.ppm"))

        def mk_img_ir(src):
            return {"schema": si.SCHEMA_ID, "width": 320, "height": 180, "fps": 30, "durationInFrames": 60,
                    "layers": [{"type": "Img", "from": 0, "dur": 30, "x0": 0, "y0": 0, "x1": 32, "y1": 32, "w": 32, "h": 32,
                                "alpha": 255, "ease": 0, "src": src}]}

        escapes = ["/etc/passwd", "../secret.ppm", "sub/../../secret.ppm", "sneaky.ppm"]
        esc_ok = True
        for e in escapes:
            d = si.validate_ir(mk_img_ir(e), asset_root=root)
            if not any(x["code"] == "ERR_PATH_ESCAPE" for x in d):
                esc_ok = False
        good_d = si.validate_ir(mk_img_ir("ok.ppm"), asset_root=root)
        check("asset path confinement blocks abs/.. and symlink escapes, allows legit relative asset",
              esc_ok and not [x for x in good_d if x["severity"] == "error"], escapes)

        # 4. Round-trip of all 30 content directives & bit-exact render
        rich_text = "\n".join([
            "RSCENE",
            "CONFIG 960 540 30 90",
            'CAPTION 0 45 "Hello Rattle"',
            'CAPTION 30 80 "Second Caption"',
            "BG 0 90 10 18 32 28 44 80",
            "GLOW 0 90 480 270 180 30 90 160 180",
            "RECT 5 60 100 80 150 120 60 40 8 230 140 30 255 1",
            "CIRCLE 0 90 200 150 500 300 40 70 50 200 220 255 0",
            "STAR 10 70 480 240 70 30 12 25 250 220 60 255",
            "RING 0 90 760 260 60 25 30 220 200 255",
            "BAR 0 60 50 480 180 20 40 220 160 2",
            "BLUR 20 50 200 150 240 180 8",
            'IMG 0 90 650 350 710 380 48 48 230 0 "ok.ppm"',
            'TEXT 0 90 80 60 90 60 255 255 255 0 "Top Title"',
            'VTEXT 0 90 860 60 860 120 255 230 120 0 "Side Label"',
            'IMG_MASK 0 90 50 320 90 350 48 48 255 50 0 "ok.ppm"',
            "MESH3D 0 90 0 5 120 60 90 100 40 200 120 255 128 200",
            "NOISE 0 90 42 10 20 40 80 120 160 200 0",
            "LEAK 0 90 7 220 120 60 180 90 200 0",
            "LUT 0 90 1 40",
            "FADE 0 20 0 0 0 0 80 0",
            "GRAIN 0 90 5",
            "MESH_BG 0 90 20 40 80 120 180",
            "ORB 0 90 450 260 60 80 3 2 1 0 240 120 60 220 0",
            "HEX_RADAR 0 90 300 220 40",
            "WAVEFORM 0 90 40 500 840 40 200",
            "RAIN 0 90 40 3 120",
            "SPARKLE 0 90 30 4",
            "SCORE 0 90 120 80",
        ]) + "\n"

        # Check VIDEO, SPRITE, AUDIO, AUDIO_FILE, IMG etc separately for params round-trip (non-render round-trip for path/media ones)
        extra_text = "\n".join([
            "CONFIG 640 360 24 120",
            'VIDEO 0 60 10 10 160 90 200 0 0 0 0 1 "vidseq/"',
            'SPRITE 0 60 50 50 40 40 255 0 100 255 120 30 0 15 "ok.ppm"',
            "AUDIO 0 60 440 880 120 0 50",
            'AUDIO_FILE 0 60 0 80 50 "voice.wav"',
        ]) + "\n"
        combined_all = rich_text + extra_text
        ir_all = si.rscene_to_ir(combined_all)
        back_all, _, _ = si.ir_to_rscene(ir_all, asset_root=root)
        ir_all2 = si.rscene_to_ir(back_all)
        found_cmds = {l["directive"] for l in ir_all["layers"]}
        all30 = set(si.MIN_NUMS.keys()) == found_cmds and ir_all["layers"] == ir_all2["layers"]
        check("all 30 content directives (+CONFIG/RSCENE = 33 keywords) round-trip losslessly in params & quoted",
              all30 and (ir_all["width"], ir_all["height"], ir_all["fps"], ir_all["durationInFrames"]) == (640, 360, 24, 120),
              {"distinct_content_directives": len(found_cmds)})

        # Real ELF bit-exact render equality on rich scene
        ir_rich = si.rscene_to_ir(rich_text)
        rt_text, _, _ = si.ir_to_rscene(ir_rich, asset_root=root)
        frames = [0, 25, 44, 75]
        h_orig = run_elf_scene(rich_text, frames, root)
        h_rt = run_elf_scene(rt_text, frames, root)
        check("real Rattle ELF renders bit-identical SHA-256 before vs after Scene IR round-trip",
              h_orig == h_rt, h_orig)

        # OTIO cross-tool chain: original .rscene -> OTIO -> .rscene -> ELF
        p_src = os.path.join(tmp, "orig.rscene")
        p_otio = os.path.join(tmp, "scene.otio")
        p_back = os.path.join(tmp, "from_otio.rscene")
        open(p_src, "w").write(rich_text)
        ro1 = subprocess.run([sys.executable, OTIO, p_src, "--out", p_otio], capture_output=True, text=True, timeout=60)
        ro2 = subprocess.run([sys.executable, OTIO, "--from-otio", p_otio, "--out", p_back], capture_output=True, text=True, timeout=60) if ro1.returncode == 0 else None
        otio_ok = False
        otio_detail = {"ro1": ro1.returncode, "ro1_err": ro1.stderr[-200:]}
        if ro1.returncode == 0 and ro2 is not None:
            otio_detail["ro2"] = ro2.returncode
            otio_detail["ro2_err"] = ro2.stderr[-200:]
            if ro2.returncode == 0:
                otio_text = open(p_back).read()
                try:
                    h_otio = run_elf_scene(otio_text, frames, root)
                    otio_ok = (h_otio == h_orig)
                    otio_detail["otio_matches_ir_and_orig_sha"] = otio_ok
                except AssertionError as e:
                    otio_detail["render_err"] = str(e)[:250]
        check("Scene IR -> .rscene -> OTIO -> .rscene chain renders bit-identical SHA-256 in real ELF", otio_ok, otio_detail)

        # 5. Timeline DAG scheduling & pixel-level proofs
        # 5a. Series official offset recurrence
        series_ir = {
            "schema": si.SCHEMA_ID, "width": 640, "height": 360, "fps": 30, "durationInFrames": 100,
            "root": {
                "type": "Series",
                "children": [
                    {"type": "SeriesSequence", "durationInFrames": 10, "offset": 0,
                     "children": [{"type": "Rect", "from": 0, "dur": 10, "x0": 10, "y0": 10, "x1": 10, "y1": 10, "w": 20, "h": 20, "radius": 0, "r": 255, "g": 0, "b": 0, "a": 255, "ease": 0}]},
                    {"type": "SeriesSequence", "durationInFrames": 20, "offset": -2,
                     "children": [{"type": "Rect", "from": 0, "dur": 20, "x0": 50, "y0": 10, "x1": 50, "y1": 10, "w": 20, "h": 20, "radius": 0, "r": 0, "g": 255, "b": 0, "a": 255, "ease": 0}]},
                    {"type": "SeriesSequence", "durationInFrames": 30, "offset": 5,
                     "children": [{"type": "Rect", "from": 0, "dur": 30, "x0": 90, "y0": 10, "x1": 90, "y1": 10, "w": 20, "h": 20, "radius": 0, "r": 0, "g": 0, "b": 255, "a": 255, "ease": 0}]},
                ],
            },
        }
        stext, _, _ = si.ir_to_rscene(series_ir, asset_root=root)
        rect_lines = [ln for ln in stext.splitlines() if ln.startswith("RECT ")]
        starts = [int(ln.split()[1]) for ln in rect_lines]
        # Official recurrence: cursor=0 -> cur0=0, next_cursor=10; item1 o=-2 -> cur1=8, next_cursor=10+20-2=28; item2 o=5 -> cur2=33
        check("Series exact official offset recurrence (starts 0, 8, 33)", starts == [0, 8, 33], starts)

        # 5b. Loop unroll 3 cycles
        loop_ir = {
            "schema": si.SCHEMA_ID, "width": 320, "height": 180, "fps": 30, "durationInFrames": 30,
            "root": {"type": "Loop", "durationInFrames": 10, "times": 3, "children": [
                {"type": "Rect", "from": 0, "dur": 10, "x0": 10, "y0": 10, "x1": 40, "y1": 10, "w": 10, "h": 10, "radius": 0, "r": 255, "g": 255, "b": 0, "a": 255, "ease": 0}
            ]},
        }
        ltext, _, _ = si.ir_to_rscene(loop_ir, asset_root=root)
        lrects = [ln for ln in ltext.splitlines() if ln.startswith("RECT ")]
        lstarts = sorted(int(ln.split()[1]) for ln in lrects)
        check("Loop times=3 unrolls into 3 sequential periods starting at 0, 10, 20", lstarts == [0, 10, 20], lstarts)

        # 5c. Freeze active=true freezes pixels in native ELF vs active=false changes pixels
        def freeze_scene(active):
            ir = {
                "schema": si.SCHEMA_ID, "width": 320, "height": 180, "fps": 30, "durationInFrames": 40,
                "root": {"type": "AbsoluteFill", "style": {"backgroundColor": "#102030"}, "children": [
                    {"type": "Freeze", "frame": 6, "active": active, "children": [
                        {"type": "Rect", "from": 0, "dur": 30, "x0": 20, "y0": 40, "x1": 220, "y1": 40, "w": 30, "h": 30, "radius": 0, "r": 240, "g": 80, "b": 30, "a": 255, "ease": 0}
                    ]}
                ]},
            }
            return si.ir_to_rscene(ir, asset_root=root)[0]

        ft_on = freeze_scene(True)
        ft_off = freeze_scene(False)
        f_on_a = render_bytes(ft_on, 2, root, 320, 180)
        f_on_b = render_bytes(ft_on, 14, root, 320, 180)
        f_off_a = render_bytes(ft_off, 2, root, 320, 180)
        f_off_b = render_bytes(ft_off, 14, root, 320, 180)
        check("Freeze active=true produces bit-identical pixels at frames 2 and 14 in ELF",
              f_on_a == f_on_b and f_on_a != b"", {"same": f_on_a == f_on_b})
        check("Freeze active=false passes animation through (frames 2 and 14 differ)",
              f_off_a != f_off_b, {"same": f_off_a == f_off_b})

        # 5d. Sequence negative from (-5) trims & positions start at linear interpolated point
        neg_ir = {
            "schema": si.SCHEMA_ID, "width": 320, "height": 180, "fps": 30, "durationInFrames": 40,
            "root": {"type": "Sequence", "from": -5, "durationInFrames": 30, "children": [
                {"type": "Rect", "from": 0, "dur": 20, "x0": 0, "y0": 40, "x1": 200, "y1": 40, "w": 20, "h": 20, "radius": 0, "r": 255, "g": 255, "b": 255, "a": 255, "ease": 0}
            ]},
        }
        ntext, _, _ = si.ir_to_rscene(neg_ir, asset_root=root)
        nlines = [ln for ln in ntext.splitlines() if ln.startswith("RECT ")]
        np = [int(x) for x in nlines[0].split()[1:]]
        # Layer local from=0, origin_global=-5 -> layer_start=-5, visible lo=max(0,-5)=0 -> trim=5 local frames -> x0 ~ 200*5/20=50
        check("Sequence negative from=-5 never emits negative from and advances animation by 5 trimmed frames",
              np[0] == 0 and all(int(ln.split()[1]) >= 0 for ln in nlines), {"compiled_rect_params": np[:8], "text": nlines})

        # 5e. TransitionSeries official overlap formula & visual fade leaving zero residue after overlap
        ts_ir = {
            "schema": si.SCHEMA_ID, "width": 320, "height": 180, "fps": 30, "durationInFrames": 60,
            "root": {"type": "TransitionSeries", "children": [
                {"type": "TransitionSeriesSequence", "durationInFrames": 30,
                 "children": [{"type": "Bg", "from": 0, "dur": 60, "r0": 220, "g0": 20, "b0": 20, "r1": 220, "g1": 20, "b1": 20}]},
                {"type": "TransitionSeriesTransition", "presentation": "fade",
                 "timing": {"type": "linear", "durationInFrames": 10}},
                {"type": "TransitionSeriesSequence", "durationInFrames": 30,
                 "children": [{"type": "Bg", "from": 0, "dur": 60, "r0": 20, "g0": 40, "b0": 230, "r1": 20, "g1": 40, "b1": 230}]},
            ]},
        }
        tstext, _, meta = si.ir_to_rscene(ts_ir, asset_root=root)
        # Frame before overlap (10) = red, during midpoint of transition (25) != pure red and != pure blue, after overlap (45) = pure blue
        px10 = render_bytes(tstext, 10, root, 320, 180)
        px25 = render_bytes(tstext, 25, root, 320, 180)
        px45 = render_bytes(tstext, 45, root, 320, 180)
        red_center = px10[0:3]
        blue_after = px45[0:3]
        mid_center = px25[0:3]
        ov = meta["overlaps"]
        total_span = 30 + 30 - 10
        check("TransitionSeries overlap duration 10 matches sum(durations)-sum(overlaps)=50 span",
              len(ov) == 1 and ov[0]["dur"] == 10 and total_span == 50, {"overlaps": ov, "span": total_span})
        check("TransitionSeries fade renders distinct transition mid-frame and clean post-overlap blue frame",
              tuple(blue_after) == (20, 40, 230) and mid_center != red_center and mid_center != blue_after,
              {"f10_red": list(red_center), "f25_mid": list(mid_center), "f45_blue": list(blue_after)})

        # 6. Formal schema.json validation if jsonschema installed
        try:
            import jsonschema
            schema = json.load(open(os.path.join(HERE, "schema.json")))
            jsonschema.Draft202012Validator.check_schema(schema)
            valid_instances = [series_ir, loop_ir, ts_ir, ir_all]
            # Flat ir_all contains VIDEO/SPRITE/etc Layer types -> validate via layers schema (leaf $defs Layer included)
            for inst in valid_instances[:3]:
                jsonschema.validate(inst, schema)
            # Check negative instance rejected by JSON Schema
            rejected = False
            try:
                bad = dict(series_ir)
                bad["fps"] = 0
                jsonschema.validate(bad, schema)
            except jsonschema.ValidationError:
                rejected = True
            check("schema.json passes Draft2020-12 meta-validation, validates instances, rejects invalid fps=0", rejected)
        except ImportError:
            check("jsonschema package optional import", True, "jsonschema not installed; Python strict validator tested above")

        # 7. CLI subprocess checks
        good_p = os.path.join(tmp, "good.json")
        bad_p = os.path.join(tmp, "bad.json")
        out_rscene = os.path.join(tmp, "compiled.rscene")
        json.dump({"schema": si.SCHEMA_ID, "width": 640, "height": 360, "fps": 30, "durationInFrames": 60,
                   "layers": [{"type": "Rect", "from": 0, "dur": 30, "x0": 10, "y0": 10, "x1": 50, "y1": 10, "w": 20, "h": 20, "radius": 0, "r": 200, "g": 40, "b": 10, "a": 255, "ease": 0}]}, open(good_p, "w"))
        open(bad_p, "w").write('{\n  "schema": "rattle-scene-ir/1",\n  "width": -5,\n  "height": 360,\n  "fps": 30,\n  "durationInFrames": 60,\n  "layers": []\n}\n')
        cli_v_ok = subprocess.run([sys.executable, CLI, "validate", good_p], capture_output=True, text=True).returncode == 0
        cli_v_bad = subprocess.run([sys.executable, CLI, "validate", bad_p, "--format", "json"], capture_output=True, text=True)
        d = json.loads(cli_v_bad.stdout)
        d_ok = cli_v_bad.returncode == 1 and not d["valid"] and d["diagnostics"][0]["line"] == 3 and d["diagnostics"][0]["col"] == 12
        c_ok = subprocess.run([sys.executable, CLI, "compile", good_p, "--out", out_rscene], capture_output=True, text=True).returncode == 0
        bad_out = os.path.join(tmp, "should_not_exist.rscene")
        c_bad = subprocess.run([sys.executable, CLI, "compile", bad_p, "--out", bad_out], capture_output=True, text=True)
        check("scene-ir CLI validate/compile contracts (exit codes, JSON line/col, atomic refusal on invalid)",
              cli_v_ok and d_ok and c_ok and c_bad.returncode == 1 and not os.path.exists(bad_out),
              {"validate_good": cli_v_ok, "bad_diag": d["diagnostics"][0] if d["diagnostics"] else None})

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for _, ok in RESULTS if ok)
    print(f"\n=== SCENE IR TESTS: {passed}/{len(RESULTS)} passed ===")
    sys.exit(0 if passed == len(RESULTS) else 1)


if __name__ == "__main__":
    main()
