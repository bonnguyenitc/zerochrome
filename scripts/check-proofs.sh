#!/usr/bin/env bash
# Runs AnTT formal verification over all standalone theorem modules in specs/src/.
# Exits 0 iff every theorem checks with ZERO errors and ZERO holes.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SPECS_SRC="$ROOT_DIR/specs/src"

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

echo "==> Checking AnTT formal proofs in $SPECS_SRC"
echo "    antt: $ANTT_BIN"

"$ANTT_BIN" check "$SPECS_SRC"

echo "==> All formal proofs verified with zero holes and zero errors."
