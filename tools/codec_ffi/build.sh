#!/usr/bin/env bash
# Build the in-process codec FFI shared library (libavformat/libavcodec/
# libswscale/libswresample/libdav1d + libwebp/libwebpdemux).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HERE/build"
CFLAGS_PKG="$(pkg-config --cflags libavformat libavcodec libswscale libswresample libavutil libwebp 2>/dev/null || true)"
LIBS_PKG="$(pkg-config --libs libavformat libavcodec libswscale libswresample libavutil libwebp 2>/dev/null || true)"
if [ -z "$LIBS_PKG" ]; then
  LIBS_PKG="-lavformat -lavcodec -lswscale -lswresample -lavutil -lwebp"
fi
gcc -O2 -shared -fPIC -Wall -Wextra -Wno-unused-function -Wno-unused-variable \
  $CFLAGS_PKG "$HERE/codec_ffi.c" \
  -o "$HERE/build/librr_codec.so" \
  $LIBS_PKG -lwebpdemux -lpthread -lm
echo "built $HERE/build/librr_codec.so"
