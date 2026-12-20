#!/usr/bin/env python3
"""Run Strike F AI Director full flagship audits, closed-loop self-heal proof & visualizations."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

from director.perceptual_audit import audit_video, diff_frames
from director.self_heal import make_defective_demo_scene, self_heal_rscene
from director.visualize import generate_director_dashboard_html, render_telemetry_sheet


FLAGSHIP_DIR = Path("/home/antigravity/eleven-v3-rattle/p13_flagship")
OUT_DIR = FLAGSHIP_DIR / "strike_f_demo"


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Audit Eleven v3 Flagship MP4 + .rscene
    v3_mp4 = FLAGSHIP_DIR / "eleven_v3_p13.mp4"
    v3_rscene = FLAGSHIP_DIR / "eleven_v3_p13.rscene"
    print("Auditing Eleven v3 flagship video + .rscene...")
    v3_audit = audit_video(
        video_path=v3_mp4,
        rscene_path=v3_rscene,
        asset_root=FLAGSHIP_DIR,
        max_frames=180,
        scale_width=640,
    )
    (OUT_DIR / "eleven_v3_director_audit.json").write_text(json.dumps(v3_audit, indent=2), encoding="utf-8")
    print(
        f"  Eleven v3 Score: {v3_audit['quality_score']}/100 ({v3_audit['grade']}) | "
        f"Pillars: {v3_audit['pillar_scores']} | "
        f"Audio: {v3_audit['audio'].get('integrated_lufs')} LUFS / {v3_audit['audio'].get('true_peak_dbtp')} dBTP"
    )

    # 2. Audit Strike B Chromium-Killer Showcase MP4
    sc_mp4 = FLAGSHIP_DIR / "strike_b_demo" / "showcase.mp4"
    print("Auditing Strike B Showcase video...")
    sc_audit = audit_video(
        video_path=sc_mp4,
        max_frames=90,
        scale_width=640,
    )
    (OUT_DIR / "showcase_director_audit.json").write_text(json.dumps(sc_audit, indent=2), encoding="utf-8")
    print(
        f"  Showcase Score:  {sc_audit['quality_score']}/100 ({sc_audit['grade']}) | "
        f"Pillars: {sc_audit['pillar_scores']}"
    )

    # 3. Closed-loop Self-Healing Proof
    print("Running closed-loop self-healing proof...")
    defective_src = make_defective_demo_scene()
    (OUT_DIR / "defective_before.rscene").write_text(defective_src, encoding="utf-8")
    heal_res = self_heal_rscene(
        scene_text=defective_src,
        max_iterations=3,
        out_rscene=OUT_DIR / "healed_after.rscene",
        before_after_png=OUT_DIR / "self_heal_before_after.png",
        compare_frame=12,
    )
    heal_compact = {k: v for k, v in heal_res.items() if k not in ("before_audit", "after_audit")}
    (OUT_DIR / "self_heal_report.json").write_text(json.dumps(heal_compact, indent=2), encoding="utf-8")
    print(
        f"  Self-Heal Jump:  {heal_res['score_before']}/100 ({heal_res['grade_before']}) -> "
        f"{heal_res['score_after']}/100 ({heal_res['grade_after']})  [+{heal_res['score_delta']} pts, "
        f"{heal_res['patches_applied_count']} patches]"
    )

    # Also generate a 5x Reference Fidelity Diff Heatmap between two real Eleven v3 shots
    diff_out = diff_frames(
        v3_mp4, v3_mp4, frame_a=98, frame_b=106,
        heatmap_out=OUT_DIR / "v3_motion_diff_5x_heatmap.png",
        amplify=5.0,
    )
    print(f"  5x Diff Heatmap: PSNR={diff_out['psnr_db']} dB, SSIM={diff_out['ssim']}, saved to {diff_out['heatmap_path']}")

    # 4. Annotated Director Telemetry Sheet PNG
    sheet_path = render_telemetry_sheet(
        primary_video=v3_mp4,
        primary_audit=v3_audit,
        primary_title="FLAGSHIP #1  //  ELEVENLABS V3 (eleven_v3_p13.mp4 + .rscene)",
        secondary_video=sc_mp4,
        secondary_audit=sc_audit,
        secondary_title="FLAGSHIP #2  //  CHROMIUM-KILLER SHOWCASE (showcase.mp4)",
        out_path=OUT_DIR / "director_telemetry_sheet.png",
    )
    print(f"  Telemetry Sheet: {sheet_path}")

    # 5. Interactive Studio v6 HTML Dashboard
    v3_tab = dict(v3_audit, title="Eleven v3 Flagship (18s)")
    sc_tab = dict(sc_audit, title="Chromium-Killer Showcase (3s)")
    dash_path = generate_director_dashboard_html(
        audits=[v3_tab, sc_tab],
        self_heal_result=heal_res,
        telemetry_sheet_png=sheet_path,
        before_after_png=OUT_DIR / "self_heal_before_after.png",
        out_path=OUT_DIR / "director_dashboard.html",
    )
    print(f"  HTML Dashboard:  {dash_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
