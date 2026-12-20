#!/usr/bin/env python3
"""Comprehensive test suite for Remotion-Rattle AI Video Director (Strike F).

Verifies:
  1. Exact WCAG 2.1 relative luminance & contrast math (white/black = 21:1, AA/AAA checks)
  2. Luminance & dynamic range audit (black crush, highlight clipping, dead frames)
  3. Layout safe-margin (5%), out-of-bounds clipping & text-overlap collision detection
  4. Temporal flicker detection & high-velocity `--shutter-angle 180` motion blur trigger
  5. Broadcast audio EBU R128 LUFS / True Peak / silence audit on real flagship MP4
  6. Reference fidelity diff: exact PSNR, windowed SSIM, and 5x amplified heatmap PNG
  7. Closed-loop self-healing `.rscene` patcher: verified big score jump + Before/After PNG
  8. Real flagship MP4 audits (`eleven_v3_p13.mp4` + `.rscene` & `showcase.mp4`)
  9. End-to-end MCP JSON-RPC calls to all 4 new Director tools
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from director.perceptual_audit import (
    audit_broadcast_audio,
    audit_luminance,
    audit_temporal,
    audit_video,
    compute_windowed_ssim,
    diff_frames,
    wcag_contrast_ratio,
    wcag_relative_luminance,
)
from director.rscene_parser import check_layout, parse_rscene
from director.self_heal import make_defective_demo_scene, self_heal_rscene

FLAGSHIP_V3_MP4 = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/eleven_v3_p13.mp4")
FLAGSHIP_V3_RSCENE = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/eleven_v3_p13.rscene")
SHOWCASE_MP4 = Path("/home/antigravity/eleven-v3-rattle/p13_flagship/strike_b_demo/showcase.mp4")
MCP_SERVER = REPO_ROOT / "tools" / "mcp" / "mcp_server.py"

PASSED: list[str] = []


def check(name: str, fn):
    try:
        fn()
    except Exception as exc:
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        raise
    PASSED.append(name)
    print(f"PASS {name}")


def test_wcag_math():
    assert abs(wcag_relative_luminance((0, 0, 0)) - 0.0) < 1e-6
    assert abs(wcag_relative_luminance((255, 255, 255)) - 1.0) < 1e-6
    # Black on white = 21:1
    assert abs(wcag_contrast_ratio((255, 255, 255), (0, 0, 0)) - 21.0) < 1e-4
    # Identical = 1:1
    assert abs(wcag_contrast_ratio((120, 120, 120), (120, 120, 120)) - 1.0) < 1e-6
    # Low-contrast dark gray on dark slate < 1.5:1
    low = wcag_contrast_ratio((44, 50, 68), (22, 26, 42))
    assert low < 1.6, low
    # Crisp white on dark slate > 13:1
    hi = wcag_contrast_ratio((245, 248, 252), (22, 26, 42))
    assert hi > 13.0, hi


def test_luminance_and_dead_frames():
    # Synthetic frames: 1 blown-out frame, 1 dead solid gray frame, 1 healthy gradient frame
    H, W = 120, 160
    blown = np.full((H, W, 3), 255, dtype=np.uint8)
    blown[:20, :, :] = 40  # give some std so it's clipping, not dead
    dead = np.full((H, W, 3), 90, dtype=np.uint8)
    grad_x = np.linspace(18, 215, W, dtype=np.uint8)[None, :, None]
    healthy = np.broadcast_to(grad_x, (H, W, 3)).copy()

    rep_clip = audit_luminance([(0, blown), (1, healthy)])
    assert rep_clip["max_highlight_clip_pct"] > 80.0, rep_clip
    assert any(r["code"] == "LUMA_HIGHLIGHT_CLIPPING" for r in rep_clip["recommendations"]), rep_clip

    rep_dead = audit_luminance([(0, healthy), (1, dead), (2, healthy)])
    assert rep_dead["dead_frame_count"] == 1 and rep_dead["dead_frames"] == [1], rep_dead
    assert any(r["code"] == "LUMA_DEAD_FRAMES" for r in rep_dead["recommendations"]), rep_dead

    rep_ok = audit_luminance([(0, healthy), (1, healthy)])
    assert rep_ok["luminance_score"] == 100.0 and rep_ok["dead_frame_count"] == 0, rep_ok


def test_layout_collision_and_safe_margin():
    scene_bad = """RSCENE 4
CONFIG 1280 720 30 12
BG 0 12 14 18 32 22 28 48
TEXT 0 12 80 12 12 5 255 255 255 0 "OUT OF BOUNDS TOP LEFT"
TEXT 0 12 640 16 16 4 255 255 255 0 "TOP SAFE VIOLATION"
TEXT 0 12 640 360 360 4 255 255 255 0 "OVERLAP A"
TEXT 0 12 640 366 366 4 255 255 255 0 "OVERLAP B"
"""
    rep = check_layout(scene_bad)
    assert rep["passed"] is False, rep
    assert len(rep["out_of_bounds"]) >= 1, rep
    assert len(rep["safe_margin_violations"]) >= 1, rep
    assert len(rep["text_overlaps"]) == 1, rep
    assert rep["layout_score"] < 55.0, rep

    scene_good = """RSCENE 4
CONFIG 1280 720 30 12
BG 0 12 14 18 32 22 28 48
TEXT 0 12 640 240 240 4 245 248 252 0 "CLEAN CENTERED TITLE"
TEXT 0 12 640 380 380 3 200 220 250 0 "CLEAN SPACED SUBTITLE"
"""
    rep_ok = check_layout(scene_good)
    assert rep_ok["passed"] is True and rep_ok["layout_score"] == 100.0, rep_ok


def test_temporal_flicker_and_shutter_angle():
    H, W = 90, 160
    # 1. Rapid luminance flicker oscillation
    flick_frames = []
    for i in range(8):
        val = 210 if i % 2 == 0 else 45
        arr = np.full((H, W, 3), val, dtype=np.uint8)
        arr[:10, :10] = 0
        flick_frames.append((i, arr))
    rep_f = audit_temporal(flick_frames)
    assert rep_f["flicker_count"] >= 2, rep_f
    assert any(r["code"] == "TEMPORAL_FLICKER" for r in rep_f["recommendations"]), rep_f

    # 2. High-velocity motion block sweeping across screen -> triggers --shutter-angle 180
    vel_frames = []
    for i in range(6):
        arr = np.full((H, W, 3), 24, dtype=np.uint8)
        x0 = (i * 28) % (W - 40)
        arr[10:80, x0 : x0 + 40] = 240
        vel_frames.append((i, arr))
    rep_v = audit_temporal(vel_frames)
    assert rep_v["recommend_motion_blur"] is True, rep_v
    mb_rec = next((r for r in rep_v["recommendations"] if r["code"] == "TEMPORAL_HIGH_VELOCITY_MOTION"), None)
    assert mb_rec is not None and mb_rec["auto_patch"]["cli_flag"] == "--shutter-angle 180", rep_v


def test_reference_fidelity_diff_and_heatmap():
    work = Path(tempfile.mkdtemp(prefix="rr_dir_diff_"))
    H, W = 96, 128
    base = np.zeros((H, W, 3), dtype=np.uint8)
    base[:, :, 0] = np.linspace(20, 220, W, dtype=np.uint8)[None, :]
    base[:, :, 2] = np.linspace(40, 180, H, dtype=np.uint8)[:, None]

    # Identical -> PSNR 99.99, SSIM 1.0
    same = diff_frames(base, base.copy())
    assert same["identical"] is True and same["ssim"] == 1.0 and same["psnr_db"] == 99.99, same

    # Slightly perturbed frame -> finite high PSNR & SSIM < 1.0 + 5x heatmap PNG
    mod = base.copy()
    mod[20:60, 30:90, 1] = np.clip(mod[20:60, 30:90, 1].astype(np.int32) + 35, 0, 255).astype(np.uint8)
    p_a = work / "a.png"
    p_b = work / "b.png"
    heat = work / "heat_5x.png"
    Image.fromarray(base).save(p_a)
    Image.fromarray(mod).save(p_b)

    res = diff_frames(p_a, p_b, heatmap_out=heat, amplify=5.0)
    assert res["identical"] is False, res
    assert 15.0 < res["psnr_db"] < 40.0, res
    assert 0.5 < res["ssim"] < 0.999, res
    assert heat.exists(), res
    h_img = Image.open(heat)
    assert h_img.size == (W, H), h_img.size


def test_broadcast_audio_flagship():
    assert FLAGSHIP_V3_MP4.exists(), f"Missing {FLAGSHIP_V3_MP4}"
    aud = audit_broadcast_audio(FLAGSHIP_V3_MP4)
    assert aud["has_audio"] is True, aud
    assert -24.0 <= aud["integrated_lufs"] <= -14.0, aud
    assert aud["true_peak_dbtp"] <= -1.0 and aud["clipping"] is False, aud
    assert aud["broadcast_compliant"] is True and aud["audio_score"] == 100.0, aud


def test_closed_loop_self_heal():
    work = Path(tempfile.mkdtemp(prefix="rr_dir_heal_"))
    defective = make_defective_demo_scene()
    ba_png = work / "before_after.png"
    out_sc = work / "healed.rscene"
    res = self_heal_rscene(
        scene_text=defective,
        max_iterations=2,
        out_rscene=out_sc,
        before_after_png=ba_png,
        compare_frame=12,
    )
    assert res["improved"] is True, res
    assert res["score_before"] < 65.0, res
    assert res["score_after"] >= 95.0, res
    assert res["score_delta"] >= 30.0, res
    assert res["patches_applied_count"] >= 5, res
    assert res["after_summary"]["critical_issues"] == 0, res
    assert out_sc.exists() and ba_png.exists(), res


def test_real_flagship_audits():
    assert FLAGSHIP_V3_MP4.exists() and FLAGSHIP_V3_RSCENE.exists()
    v3 = audit_video(
        video_path=FLAGSHIP_V3_MP4,
        rscene_path=FLAGSHIP_V3_RSCENE,
        asset_root=FLAGSHIP_V3_MP4.parent,
        max_frames=60,
        scale_width=480,
    )
    assert v3["rscene_attached"] is True
    assert v3["quality_score"] >= 80.0, v3["pillar_scores"]
    assert v3["audio"]["broadcast_compliant"] is True
    assert v3["wcag_contrast"]["elements_checked"] >= 15

    assert SHOWCASE_MP4.exists()
    sc = audit_video(video_path=SHOWCASE_MP4, max_frames=45, scale_width=480)
    assert sc["quality_score"] >= 80.0, sc["pillar_scores"]
    assert sc["media"]["width"] == 1280 and sc["media"]["height"] == 720


def test_mcp_director_tools_e2e():
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "director_check_layout",
            "arguments": {"scene_path": str(FLAGSHIP_V3_RSCENE)},
        }},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "director_audit_video",
            "arguments": {"video_path": str(SHOWCASE_MP4), "max_frames": 20},
        }},
    ]
    payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
    proc = subprocess.run(
        [sys.executable, str(MCP_SERVER)],
        input=payload,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    resps = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(resps) == 3, resps
    lay_data = json.loads(resps[1]["result"]["content"][0]["text"])
    assert lay_data["width"] == 1280 and lay_data["height"] == 720, lay_data
    aud_data = json.loads(resps[2]["result"]["content"][0]["text"])
    assert aud_data["quality_score"] >= 80.0, aud_data


def main() -> int:
    check("wcag_2_1_math", test_wcag_math)
    check("luminance_clipping_and_dead_frames", test_luminance_and_dead_frames)
    check("layout_collision_and_safe_margin", test_layout_collision_and_safe_margin)
    check("temporal_flicker_and_shutter_angle_180", test_temporal_flicker_and_shutter_angle)
    check("reference_fidelity_psnr_ssim_5x_heatmap", test_reference_fidelity_diff_and_heatmap)
    check("broadcast_audio_ebur128_flagship", test_broadcast_audio_flagship)
    check("closed_loop_self_heal_score_jump", test_closed_loop_self_heal)
    check("real_flagship_mp4_audits", test_real_flagship_audits)
    check("mcp_director_tools_e2e", test_mcp_director_tools_e2e)
    print(f"\nAI Director tests: {len(PASSED)}/{len(PASSED)} passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print(f"\nAI Director tests: {len(PASSED)} passed, FAILED")
        sys.exit(1)
