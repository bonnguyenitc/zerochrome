"""Deterministic fixed-step ``rive-cpp`` FFI — feasibility + interface contract.

STATUS: NOT BUILT (honest report)
---------------------------------
Phase 2 of the blueprint asks for a fixed-step (Δt = 1/fps, pinned seed)
``rive-cpp`` FFI wrapper around the C++ Rive runtime (state machines, bones,
data binding, audio, scripting).  A bounded probe was performed on the Linux
x86-64 devbox; building ``rive-cpp`` from ``rive-app/rive-runtime`` (the
``rive-app/rive-cpp`` repository redirects there; default branch ``main``,
tree SHA ``f7ad15ade1d30a4c1e40e9f7e55bb1351d38d1a7``, ~166 MB, 5237 files)
was rejected inside the time box for these observed reasons:

1. Build system is Premake5 (``premake5.lua``, ``kind('StaticLib')`` target
   ``rive``) and Premake5 is **not installed** on the devbox
   (``which premake5 premake`` -> empty).  ``dev/setup_premake.sh`` downloads
   ``premake-5.0.0-beta2-linux.tar.gz`` and then requires the vendored
   dependency generators (``dependencies/premake5_{harfbuzz,sheenbidi,glfw,
   libjpeg,libpng,libwebp,miniaudio,netcode,optick,yoga}.lua``) plus their
   source trees, none of which are present.
2. There is no OpenGL development environment: ``/usr/include/GL`` only
   contains ``glxint.h`` / ``glxmd.h`` / ``glxproto.h`` — no ``gl.h``,
   ``glext.h``, GLEW or GLFW headers, so a hardware renderer target cannot
   be compiled as-is.
3. A usable FFI would also need a renderer backend (Skia / Rive renderer)
   or a headless raster target; the pure C++ ``rive`` static library alone
   only provides scene state, not pixels.  Pulling and compiling that stack
   exceeds the <= 20 minute time box by a wide margin (and requires network
   fetches of multi-hundred-MB dependencies).
4. No deterministic-seed hook is exposed by the C++ runtime for things like
   scripted ``random`` / formula RNG without building with scripting enabled
   (Luau/WAMM), which adds even more external dependencies.

What IS implemented instead
---------------------------
The pure-Python/C ``RiveIR`` pipeline in this directory already implements
deterministic fixed-step (``Δt = 1/fps`` via ``frame_q16``) evaluation and
rasterization for Phase-1 vector artboards + ``LinearAnimation`` + cubic
easing + paths + fills/strokes + linear/radial gradients + hierarchy +
opacity.  State machines, skeletal meshes/skins, text, image assets, data
binding and scripting are NOT implemented and are never simulated here.

This module defines the exact C ABI surface a future ``rive-cpp`` wrapper
would expose so downstream callers can code against a stable interface, and
provides a deterministic fixed-step wrapper skeleton that fails loudly
(``RiveCppNotBuiltError``) instead of pretending to run state machines.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

PROBE_FINDINGS: Dict[str, Any] = {
    "repository": "rive-app/rive-runtime (rive-app/rive-cpp redirects here)",
    "default_branch": "main",
    "tree_sha": "f7ad15ade1d30a4c1e40e9f7e55bb1351d38d1a7",
    "tree_bytes": 165823,  # GitHub API repo size (KiB)
    "tree_files": 5237,
    "build_system": "premake5 (premake5.lua -> project('rive') kind('StaticLib'))",
    "premake5_installed": False,
    "gl_dev_headers": False,
    "renderer_backend_available": False,
    "built": False,
    "blocker_summary": (
        "Premake5 missing on devbox; vendored dependency sources (harfbuzz, "
        "sheenbidi, glfw, libpng/jpeg/webp, yoga, miniaudio...) absent; no "
        "OpenGL dev headers (/usr/include/GL lacks gl.h/glext.h); usable "
        "pixels also require a Skia/Rive renderer target. Exceeds 20-min "
        "bounded probe budget; pure RiveIR path handles Phase-1 vector "
        "artboards + linear animations natively."
    ),
}


class RiveCppNotBuiltError(RuntimeError):
    """Raised when the optional native rive-cpp FFI is requested but absent."""


# ---------------------------------------------------------------------------
# Documented C ABI surface (what a future deterministic rive-cpp wrapper
# would export from librive_ffi.so; pure RiveIR is the Phase-1 implementation)
# ---------------------------------------------------------------------------

C_ABI_CONTRACT: Dict[str, Dict[str, str]] = {
    "rivffi_open": {
        "signature": "void* rivffi_open(const uint8_t* bytes, size_t len, char* err, size_t err_len)",
        "purpose": "Import a .riv byte buffer into an immutable rive::File + fixed-step Artboard instance (no wall clock).",
    },
    "rivffi_close": {
        "signature": "void rivffi_close(void* handle)",
        "purpose": "Release the file/instance and all C++ allocations.",
    },
    "rivffi_artboard_count": {
        "signature": "int rivffi_artboard_count(void* handle)",
        "purpose": "Number of artboards in the imported file.",
    },
    "rivffi_artboard_info": {
        "signature": "int rivffi_artboard_info(void* handle, int artboard_idx, double* out_w, double* out_h, char* name, size_t name_len)",
        "purpose": "Artboard dimensions + name.",
    },
    "rivffi_animation_count": {
        "signature": "int rivffi_animation_count(void* handle, int artboard_idx)",
        "purpose": "LinearAnimation count on the artboard.",
    },
    "rivffi_step_fixed": {
        "signature": "int rivffi_step_fixed(void* handle, int artboard_idx, const char* animation_or_sm, int is_state_machine, int64_t frame_q16, int64_t fps_q16, int64_t seed)",
        "purpose": (
            "Deterministic fixed-step advance: local time is derived from frame_q16 "
            "only (dt = 1/fps quantized), animation applied at that exact local frame, "
            "state machine (if requested) advanced with fixed dt and an explicit seed; "
            "no dependency on wall-clock or previous calls (stateless per call)."
        ),
    },
    "rivffi_rasterize_rgba8": {
        "signature": "int rivffi_rasterize_rgba8(void* handle, int artboard_idx, uint8_t* out_rgba, int w, int h, int background_argb)",
        "purpose": "Rasterize the current fixed-step pose at the requested integer pixel size into RGBA8.",
    },
    "rivffi_last_drawlist_hash": {
        "signature": "int rivffi_last_drawlist_hash(void* handle, uint8_t out_sha256[32])",
        "purpose": "Content hash of the deterministic draw list for cross-process verification.",
    },
}


@dataclass(frozen=True)
class FixedStepConfig:
    """Deterministic fixed-step parameters for the (unbuilt) FFI wrapper."""

    fps: int = 60
    seed: int = 0
    playback_rate: float = 1.0

    def validate(self) -> None:
        if self.fps < 1:
            raise ValueError("fps must be >= 1")


class RiveCppFixedStepWrapper:
    """Interface skeleton for the fixed-step rive-cpp FFI wrapper.

    ``available`` is False on this machine; calling any method raises
    :class:`RiveCppNotBuiltError` with the probe findings.  Nothing here
    simulates state machines or claims rive-cpp output.
    """

    def __init__(self, riv_path: str, config: Optional[FixedStepConfig] = None):
        self.riv_path = riv_path
        self.config = config or FixedStepConfig()
        self.config.validate()
        self.available = False
        raise RiveCppNotBuiltError(
            "rive-cpp native FFI is not built: " + PROBE_FINDINGS["blocker_summary"]
        )

    # Methods below document the intended call surface only.
    def step_fixed(self, frame_q16: int, animation: str = "", state_machine: bool = False) -> None:  # pragma: no cover
        raise RiveCppNotBuiltError("rive-cpp native FFI not built")

    def rasterize_rgba8(self, width: int, height: int) -> bytes:  # pragma: no cover
        raise RiveCppNotBuiltError("rive-cpp native FFI not built")


def rive_cpp_available() -> bool:
    """True only if a compiled ``librive_ffi.so`` is present next to build/."""
    import os

    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.exists(os.path.join(here, "build", "librive_ffi.so"))


__all__ = [
    "PROBE_FINDINGS",
    "C_ABI_CONTRACT",
    "FixedStepConfig",
    "RiveCppFixedStepWrapper",
    "RiveCppNotBuiltError",
    "rive_cpp_available",
]
