#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RATTLE_DIR="${RATTLE_DIR:-/home/antigravity/rattle/rattle}"
RATTLE_BIN="${RATTLE_BIN:-$RATTLE_DIR/build/rattle}"
OUT_BIN="${1:-$ROOT_DIR/build/remotion-rattle-o3}"

if [[ ! -x "$RATTLE_BIN" ]]; then
  echo "error: self-hosted rattle compiler not found at $RATTLE_BIN" >&2
  exit 1
fi

CRATE_ARGS=(
  "core=$RATTLE_DIR/library/core/src/lib.rt"
  "std=$ROOT_DIR/crates/stage0_std/src/lib.rt,core"
  "remotion_core=$ROOT_DIR/crates/remotion_core/src/lib.rt,core"
  "remotion_animate=$ROOT_DIR/crates/remotion_animate/src/lib.rt,core,remotion_core"
  "remotion_render=$ROOT_DIR/crates/remotion_render/src/lib.rt,core,remotion_core,remotion_animate"
  "remotion_media=$ROOT_DIR/crates/remotion_media/src/lib.rt,core,remotion_core,remotion_animate,remotion_render"
  "remotion_3d=$ROOT_DIR/crates/remotion_3d/src/lib.rt,core,remotion_core,remotion_animate,remotion_render"
  "remotion_fx=$ROOT_DIR/crates/remotion_fx/src/lib.rt,core,remotion_core,remotion_animate,remotion_render"
  "remotion_fonts=$ROOT_DIR/crates/remotion_fonts/src/lib.rt,core"
  "remotion_cli=$ROOT_DIR/crates/remotion_cli/src/main.rt,core,std,remotion_core,remotion_animate,remotion_render,remotion_media,remotion_3d,remotion_fx,remotion_fonts"
)

mkdir -p "$(dirname "$OUT_BIN")"
echo "==> Building $OUT_BIN with self-hosted Rattle (-O3 --whole-program)"
time "$RATTLE_BIN" build --unproved -O3 --whole-program \
  --crate-name remotion_cli --output "$OUT_BIN" \
  --library-crates core,std \
  "${CRATE_ARGS[@]}"
chmod +x "$OUT_BIN"
ls -lh "$OUT_BIN"
sha256sum "$OUT_BIN"
ulimit -s 8192
"$OUT_BIN" --self-test
