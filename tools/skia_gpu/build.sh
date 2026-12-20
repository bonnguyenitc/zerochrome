#!/usr/bin/env bash
# Build librr_skia.so (C rasterizer + SkSL bytecode VM) into tools/skia_gpu/build/
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
mkdir -p build
CC="${CC:-gcc}"
SRC="c/skia_raster.c c/sksl_vm.c"
OUT="build/librr_skia.so"
if [[ "$(uname -s)" == "Darwin" && "${FORCE_SO:-0}" != "1" ]]; then
  OUT="build/librr_skia.dylib"
fi
echo "==> compiling $SRC -> $OUT"
$CC -O3 -fPIC -shared -Wall -Wextra -Wno-unused-function $SRC -o "$OUT" -lm
echo "==> built $OUT ($(stat -c%s "$OUT" 2>/dev/null || stat -f%z "$OUT") bytes)"
