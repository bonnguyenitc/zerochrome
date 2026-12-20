"""Remotion-Rattle Autonomous AI Video Director package (Strike F)."""

from .perceptual_audit import (
    audit_broadcast_audio,
    audit_luminance,
    audit_temporal,
    audit_video,
    audit_wcag_contrast,
    compute_windowed_ssim,
    diff_frames,
    wcag_contrast_ratio,
    wcag_relative_luminance,
)
from .rscene_parser import SAFE_MARGIN_RATIO, check_layout, parse_rscene
from .self_heal import apply_auto_patches, make_defective_demo_scene, self_heal_rscene
from .visualize import generate_director_dashboard_html, render_telemetry_sheet

__all__ = [
    "SAFE_MARGIN_RATIO",
    "apply_auto_patches",
    "audit_broadcast_audio",
    "audit_luminance",
    "audit_temporal",
    "audit_video",
    "audit_wcag_contrast",
    "check_layout",
    "compute_windowed_ssim",
    "diff_frames",
    "generate_director_dashboard_html",
    "make_defective_demo_scene",
    "parse_rscene",
    "render_telemetry_sheet",
    "self_heal_rscene",
    "wcag_contrast_ratio",
    "wcag_relative_luminance",
]
