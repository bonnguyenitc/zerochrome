#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "[av_sync] Compiling librr_av_sync.so (AVX2 + FMA, -Wall -Wextra)..."
gcc -O3 -mavx2 -mfma -fno-math-errno -pthread -shared -fPIC -Wall -Wextra -Werror \
    "$DIR/rr_av_sync.c" -lm -o "$DIR/librr_av_sync.so"

echo "[av_sync] Compiling rr_av_sync_cli..."
gcc -O3 -mavx2 -mfma -fno-math-errno -pthread -Wall -Wextra -Werror \
    "$DIR/rr_av_sync_cli.c" -L"$DIR" -lrr_av_sync -lm \
    -Wl,-rpath,'$ORIGIN' -o "$DIR/rr_av_sync_cli"

echo "[av_sync] Build complete:"
ls -lh "$DIR/librr_av_sync.so" "$DIR/rr_av_sync_cli"
