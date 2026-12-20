#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RATTLE_DIR="${RATTLE_DIR:-/home/antigravity/rattle/rattle}"
RATTLE_BIN="${RATTLE_BIN:-$RATTLE_DIR/build/rattle}"
OUT_BIN="${1:-$ROOT_DIR/build/p1/unified_p1_harness_o3}"
mkdir -p "$(dirname "$OUT_BIN")"

CRATE_ARGS=(
  "core=$RATTLE_DIR/library/core/src/lib.rt"
  "std=$ROOT_DIR/crates/stage0_std/src/lib.rt,core"
  "remotion_core=$ROOT_DIR/crates/remotion_core/src/lib.rt,core"
  "remotion_animate=$ROOT_DIR/crates/remotion_animate/src/lib.rt,core,remotion_core"
  "remotion_math4=$ROOT_DIR/crates/remotion_math4/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_paths2=$ROOT_DIR/crates/remotion_paths2/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_rgba2=$ROOT_DIR/crates/remotion_rgba2/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_dsp4=$ROOT_DIR/crates/remotion_dsp4/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_imgcodec=$ROOT_DIR/crates/remotion_imgcodec/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_img2=$ROOT_DIR/crates/remotion_img2/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_fonts=$ROOT_DIR/crates/remotion_fonts/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_layout=$ROOT_DIR/crates/remotion_layout/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_3d_v2=$ROOT_DIR/crates/remotion_3d_v2/src/lib.rt,core,remotion_core,remotion_animate"
  "unified_p1_harness=$ROOT_DIR/p1_harness/unified_suite/main.rt,core,std,remotion_core,remotion_animate,remotion_math4,remotion_paths2,remotion_rgba2,remotion_dsp4,remotion_imgcodec,remotion_img2,remotion_fonts,remotion_layout,remotion_3d_v2"
)

time "$RATTLE_BIN" build --unproved -O3 --whole-program \
  --crate-name unified_p1_harness --output "$OUT_BIN" \
  --library-crates core,std \
  "${CRATE_ARGS[@]}"
chmod +x "$OUT_BIN"
ls -lh "$ROOT_DIR/build/p1/unified_p1_harness" "$OUT_BIN"
ulimit -s 8192
echo "--- STAGE0 ---"
time "$ROOT_DIR/build/p1/unified_p1_harness"
echo "--- -O3 ---"
time "$OUT_BIN"
