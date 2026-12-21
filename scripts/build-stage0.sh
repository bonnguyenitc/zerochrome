#!/usr/bin/env bash
# Compiles remotion-rattle from Rattle source to a native x86-64 Linux ELF binary
# using Rattle's stage0 compiler (AnTT reference front-end + verified bootstrap backend).
#
# Usage:
#   ./scripts/build-stage0.sh              # Incremental build (caches `core` in build/stage0-work)
#   ./scripts/build-stage0.sh --rebuild    # Invalidate remotion_* cache (keep `core` cached)
#   ./scripts/build-stage0.sh --clean      # Wipe entire stage0-work cache and rebuild from scratch

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RATTLE_DIR="${RATTLE_DIR:-/home/antigravity/rattle/rattle}"
STAGE0="$RATTLE_DIR/reference/stage0/stage0.sh"

BUILD_DIR="$ROOT_DIR/build"
WORK="${WORK:-$BUILD_DIR/stage0-work}"
OUTPUT="${OUTPUT:-$BUILD_DIR/remotion-rattle}"
MANIFEST="$BUILD_DIR/stage0-crates.manifest"

CLEAN=0
REBUILD_REMOTION=0
for arg in "$@"; do
  case "$arg" in
    --clean) CLEAN=1 ;;
    --rebuild) REBUILD_REMOTION=1 ;;
    -h|--help)
      sed -n '2,9p' "$0"
      exit 0
      ;;
    *)
      echo "error: unknown option '$arg'" >&2
      exit 2
      ;;
  esac
done

if [[ -n "${ANTT:-}" ]]; then
  ANTT_BIN="$ANTT"
elif [[ -x "/home/antigravity/rattle/antt/target/release/antt" ]]; then
  ANTT_BIN="/home/antigravity/rattle/antt/target/release/antt"
elif command -v antt >/dev/null 2>&1; then
  ANTT_BIN="$(command -v antt)"
else
  echo "error: could not find antt binary (set ANTT=/path/to/antt)" >&2
  exit 1
fi

export ANTT="$ANTT_BIN"
export PATH="$(dirname "$ANTT_BIN"):$PATH"
export WORK
export JOBS="${JOBS:-$(nproc 2>/dev/null || echo 8)}"
export JOB_MEMORY="${JOB_MEMORY:-4}"

if [[ ! -x "$STAGE0" ]]; then
  echo "error: stage0 compiler not found at $STAGE0" >&2
  exit 1
fi

mkdir -p "$BUILD_DIR"

cat > "$MANIFEST" <<EOF
core $RATTLE_DIR/library/core/src/lib.rt
std $ROOT_DIR/crates/stage0_std/src/lib.rt
remotion_core $ROOT_DIR/crates/remotion_core/src/lib.rt
remotion_animate $ROOT_DIR/crates/remotion_animate/src/lib.rt remotion_core
remotion_render $ROOT_DIR/crates/remotion_render/src/lib.rt remotion_core remotion_animate
remotion_media $ROOT_DIR/crates/remotion_media/src/lib.rt remotion_core remotion_animate remotion_render
remotion_3d $ROOT_DIR/crates/remotion_3d/src/lib.rt remotion_core remotion_animate remotion_render
remotion_fx $ROOT_DIR/crates/remotion_fx/src/lib.rt remotion_core remotion_animate remotion_render
remotion_fonts $ROOT_DIR/crates/remotion_fonts/src/lib.rt
remotion_cli $ROOT_DIR/crates/remotion_cli/src/main.rt std remotion_core remotion_animate remotion_render remotion_media remotion_3d remotion_fx remotion_fonts
EOF

# Compute fingerprint of remotion_* sources so edits invalidate only remotion_* steps,
# keeping the expensive `core` compilation cached in $WORK.
SRC_HASH="$(
  {
    cat "$MANIFEST"
    find "$ROOT_DIR/crates" -name '*.rt' -type f | sort | while read -r f; do
      printf '%s\n' "$f"
      sha256sum "$f"
    done
  } | sha256sum | awk '{print $1}'
)"

STAMP_FILE="$WORK/.remotion-sources.sha256"

invalidate_remotion_cache() {
  echo "==> Invalidating cached std/remotion_* artifacts in $WORK (preserving core cache)"
  local remotion_start=""
  if [[ -f "$WORK/Crate_std" ]]; then
    remotion_start="$(head -c 200 "$WORK/Crate_std" | sed -En '1s/^[^=]*= \[\]; count = ([0-9]+).*/\1/p')"
  elif [[ -f "$WORK/Crate_remotion_core" ]]; then
    remotion_start="$(head -c 200 "$WORK/Crate_remotion_core" | sed -En '1s/^[^=]*= \[\]; count = ([0-9]+).*/\1/p')"
  fi

  rm -f \
    "$WORK"/pieces/std.* "$WORK"/pieces/remotion_* \
    "$WORK"/Syntax*_std* "$WORK"/Syntax*_remotion_* \
    "$WORK"/Part*_std* "$WORK"/Part*_remotion_* \
    "$WORK"/Imported_std* "$WORK"/Imported_remotion_* \
    "$WORK"/Crate_std* "$WORK"/Crate_remotion_* \
    "$WORK"/Seen_std* "$WORK"/Seen_remotion_* \
    "$WORK"/Every* "$WORK"/Ends* "$WORK"/BuiltIn* "$WORK"/Definers* \
    "$WORK"/Main* "$WORK"/Whole* "$WORK"/Uncompiled* "$WORK"/uncompiled \
    "$WORK"/skipped* "$WORK"/stubs* "$WORK"/statics "$WORK"/made* \
    "$WORK"/Layout* "$WORK"/Statics* "$WORK"/Target* "$WORK"/Compiled* \
    "$WORK"/src/Syntax*_std.antt "$WORK"/src/StepSyntax*_std.antt \
    "$WORK"/src/Syntax*_remotion_*.antt "$WORK"/src/StepSyntax*_remotion_*.antt \
    "$WORK"/src/Part*_std.antt "$WORK"/src/StepPart*_std.antt \
    "$WORK"/src/Part*_remotion_*.antt "$WORK"/src/StepPart*_remotion_*.antt \
    "$WORK"/src/Imported_std.antt "$WORK"/src/StepImported_std.antt \
    "$WORK"/src/Imported_remotion_*.antt "$WORK"/src/StepImported_remotion_*.antt \
    "$WORK"/src/Crate_std.antt "$WORK"/src/StepCrate_std.antt \
    "$WORK"/src/Crate_remotion_*.antt "$WORK"/src/StepCrate_remotion_*.antt \
    "$WORK"/src/Seen_std.antt "$WORK"/src/Seen_remotion_*.antt \
    "$WORK"/src/Every.antt "$WORK"/src/StepEnds.antt \
    "$WORK"/src/BuiltIn.antt "$WORK"/src/StepBuiltIn.antt \
    "$WORK"/src/Definers.antt "$WORK"/src/StepDefiners.antt \
    "$WORK"/src/StepMain.antt "$WORK"/src/Whole.antt \
    "$WORK"/src/StepUncompiled.antt "$WORK"/src/Layout.antt \
    "$WORK"/src/Statics.antt "$WORK"/src/Target.antt "$WORK"/src/Compiled.antt

  if [[ -n "$remotion_start" ]]; then
    for mir_file in "$WORK"/Mir[0-9]*; do
      [[ -e "$mir_file" ]] || continue
      base="$(basename "$mir_file")"
      id="${base#Mir}"
      id="${id%%.*}"
      if [[ "$id" =~ ^[0-9]+$ ]] && (( id >= remotion_start )); then
        rm -f "$WORK/Mir${id}" "$WORK/Mir${id}.log" \
              "$WORK/src/Mir${id}.antt" "$WORK/src/StepMir${id}.antt"
        if [[ -f "$WORK/src/Lib.antt" ]]; then
          sed -Ei "/^pub mod (Step)?Mir${id}$/d" "$WORK/src/Lib.antt"
        fi
      fi
    done
  else
    # Fallback if remotion_core never finished naming: drop all Mir batches after core
    rm -f "$WORK"/Mir* "$WORK"/src/Mir*.antt "$WORK"/src/StepMir*.antt
    if [[ -f "$WORK/src/Lib.antt" ]]; then
      sed -Ei '/^pub mod (Step)?Mir[0-9]+$/d' "$WORK/src/Lib.antt"
    fi
  fi

  if [[ -f "$WORK/src/Lib.antt" ]]; then
    sed -Ei '/^pub mod (Step)?(Syntax[0-9]+_(std|remotion_)|Part[0-9]+_(std|remotion_)|Imported_(std|remotion_)|Crate_(std|remotion_)|Seen_(std|remotion_)|Every|Ends|BuiltIn|Definers|Main|Whole|Uncompiled|Layout|Statics|Target|Compiled|Survey|Piece|Entries)/d' "$WORK/src/Lib.antt"
  fi
}

if (( CLEAN == 1 )); then
  echo "==> Cleaning entire stage0 cache at $WORK"
  rm -rf "$WORK"
elif [[ -d "$WORK" ]]; then
  prev_hash=""
  [[ -f "$STAMP_FILE" ]] && prev_hash="$(cat "$STAMP_FILE")"
  if (( REBUILD_REMOTION == 1 )) || [[ "$prev_hash" != "$SRC_HASH" ]]; then
    invalidate_remotion_cache
  fi
fi

mkdir -p "$WORK"
printf '%s\n' "$SRC_HASH" > "$STAMP_FILE"

echo "==> Building remotion-rattle via Rattle stage0 compiler"
echo "    ANTT:   $ANTT"
echo "    WORK:   $WORK"
echo "    JOBS:   $JOBS (JOB_MEMORY=${JOB_MEMORY}GiB)"
echo "    OUTPUT: $OUTPUT"

"$STAGE0" --unproved "$MANIFEST" "$OUTPUT"

# Enforce ZERO skipped or uncompiled items in any remotion_* crate.
FAIL=0
if [[ -f "$WORK/skipped" ]]; then
  remotion_skipped="$(grep -E '(^| )remotion_(core|animate|render|media|3d|fx|fonts|cli)(::|:| |$)' "$WORK/skipped" || true)"
  if [[ -n "$remotion_skipped" ]]; then
    echo "error: stage0 skipped items in remotion_* crates:" >&2
    printf '%s\n' "$remotion_skipped" >&2
    FAIL=1
  fi
fi

if [[ -f "$WORK/uncompiled" ]]; then
  remotion_uncompiled="$(grep -E '^remotion_(core|animate|render|media|3d|fx|fonts|cli)(::|$)' "$WORK/uncompiled" || true)"
  if [[ -n "$remotion_uncompiled" ]]; then
    echo "error: stage0 left functions uncompiled in remotion_* crates:" >&2
    printf '%s\n' "$remotion_uncompiled" >&2
    FAIL=1
  fi
fi

if (( FAIL != 0 )); then
  rm -f "$OUTPUT"
  exit 1
fi

if [[ ! -x "$OUTPUT" ]]; then
  echo "error: expected executable not produced at $OUTPUT" >&2
  exit 1
fi

echo "==> Build succeeded: $OUTPUT ($(stat -c%s "$OUTPUT") bytes)"
echo "    Verified: 0 skipped items and 0 uncompiled functions across all 7 remotion_* crates."
