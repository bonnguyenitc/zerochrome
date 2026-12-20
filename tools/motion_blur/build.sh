#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="$DIR/librr_motion_blur.so"
SRC="$DIR/rr_motion_blur.c"

FLAGS="-O3 -shared -fPIC -Wall -Wextra"
if grep -q avx2 /proc/cpuinfo 2>/dev/null; then
    FLAGS="$FLAGS -mavx2"
fi
if grep -q fma /proc/cpuinfo 2>/dev/null; then
    FLAGS="$FLAGS -mfma"
fi

echo "Building $OUT ($FLAGS)"
gcc $FLAGS -o "$OUT" "$SRC" -lm
chmod 755 "$OUT"
ls -la "$OUT"
