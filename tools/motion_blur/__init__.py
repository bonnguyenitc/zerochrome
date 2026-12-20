"""Native AVX2+FMA 180° Shutter-Angle Cinema Motion Blur package."""

from .motion_blur import (
    accumulate_frames,
    accumulate_packed,
    compute_oversample_factor,
    compute_shutter_weights,
    flow_blur_rgb24,
    has_avx2,
    linear_to_srgb,
    normalize_filter_mode,
    oversample_rscene,
    srgb_to_linear,
    subframe_window,
    version,
)

__all__ = [
    "accumulate_frames",
    "accumulate_packed",
    "compute_oversample_factor",
    "compute_shutter_weights",
    "flow_blur_rgb24",
    "has_avx2",
    "linear_to_srgb",
    "normalize_filter_mode",
    "oversample_rscene",
    "srgb_to_linear",
    "subframe_window",
    "version",
]
