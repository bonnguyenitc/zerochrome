#!/usr/bin/env bash
# Build the C-ABI bridge shared library and the N-API native addon.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CC="${CC:-gcc}"
NODE_INCLUDE_DIR="${NODE_INCLUDE_DIR:-/opt/nvm/current/include/node}"
if [[ ! -f "$NODE_INCLUDE_DIR/node_api.h" ]]; then
  NODE_INCLUDE_DIR="$(dirname "$(find -L /opt/nvm -name node_api.h 2>/dev/null | head -n 1)")"
fi

mkdir -p "$ROOT_DIR/build/lib" "$ROOT_DIR/packages/renderer/build" "$ROOT_DIR/packages/renderer/native"

echo "==> Building libremotion_rattle.so"
"$CC" -O3 -shared -fPIC -Wall -Wextra -pthread \
  -I"$ROOT_DIR/include" \
  "$ROOT_DIR/packages/renderer/csrc/bridge.c" \
  -lz -o "$ROOT_DIR/build/lib/libremotion_rattle.so"

cp -f "$ROOT_DIR/build/lib/libremotion_rattle.so" "$ROOT_DIR/packages/renderer/build/libremotion_rattle.so"

echo "==> Building N-API native addon (include: $NODE_INCLUDE_DIR)"
"$CC" -O3 -shared -fPIC -Wall -Wextra -pthread \
  -I"$NODE_INCLUDE_DIR" -I"$ROOT_DIR/include" \
  "$ROOT_DIR/packages/renderer/native/addon.c" \
  "$ROOT_DIR/packages/renderer/csrc/bridge.c" \
  -lz -o "$ROOT_DIR/packages/renderer/native/remotion_rattle.node"

echo "==> Built:"
ls -l "$ROOT_DIR/build/lib/libremotion_rattle.so" "$ROOT_DIR/packages/renderer/native/remotion_rattle.node"
