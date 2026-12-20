#!/usr/bin/env bash
# Build + end-to-end verification runner for remotion-rattle host SDKs.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$ROOT_DIR"
export PATH="/opt/cargo/bin:$PATH"
export LD_LIBRARY_PATH="$ROOT_DIR/build/lib:${LD_LIBRARY_PATH:-}"

echo "=================================================================="
echo "1. Build C-ABI bridge + N-API native addon"
echo "=================================================================="
bash packages/renderer/build.sh

echo "==> nm -D exports"
nm -D build/lib/libremotion_rattle.so | grep -E ' T rr_(render_still|render_frames|encode_png|free|version|parse_config)' | head -20

echo "==> Node N-API direct load"
node -e "
const n = require('$ROOT_DIR/packages/renderer/native/remotion_rattle.node');
const keys = Object.keys(n).sort();
console.log('native exports:', keys.join(', '));
const r = n.nativeRenderStillPng('CONFIG 32 24 30 2\nBG 0 2 10 20 30 40 50 60\n', 0, null);
if (!r.data || r.data[0] !== 137 || r.width !== 32 || r.height !== 24) throw new Error('bad native still');
console.log('native still OK:', r.width + 'x' + r.height, r.data.length + ' bytes');
"

echo "=================================================================="
echo "2. Install CLI wrapper + PATH symlink"
echo "=================================================================="
chmod 755 packages/cli/bin/remotion-rattle
cp -f packages/cli/bin/remotion-rattle build/remotion-rattle-cli
chmod 755 build/remotion-rattle-cli
mkdir -p "$HOME/.local/bin"
ln -sf "$ROOT_DIR/packages/cli/bin/remotion-rattle" "$HOME/.local/bin/remotion-rattle"
chmod 755 "$HOME/.local/bin/remotion-rattle" 2>/dev/null || true
ls -l build/remotion-rattle-cli "$HOME/.local/bin/remotion-rattle"

echo "=================================================================="
echo "3. Python SDK tests"
echo "=================================================================="
python3 sdk/python/tests/test_sdk.py

echo "=================================================================="
echo "4. Node SDK tests (N-API + renderer + bundler)"
echo "=================================================================="
node packages/renderer/test/sdk.test.js

echo "=================================================================="
echo "4b. TSX bridge mock integration tests"
echo "=================================================================="
node packages/renderer/test/tsx_bridge.test.js

echo "=================================================================="
echo "5. Rust SDK tests (cargo test --offline)"
echo "=================================================================="
(
  cd sdk/rust/remotion_rattle
  cargo test --offline
  cargo run --offline --example render_still -- /tmp/rr_rust_example.png
  file /tmp/rr_rust_example.png || true
)

echo "=================================================================="
echo "5b. PyO3 native extension build + tests"
echo "=================================================================="
(
  cd sdk/python-pyO3
  cargo build --release --offline
  cp -f target/release/libremotion_rattle_py.so remotion_rattle_py.abi3.so
)
LD_LIBRARY_PATH="$ROOT_DIR/build/lib:${LD_LIBRARY_PATH:-}" python3 sdk/python-pyO3/test_pyo3.py

echo "=================================================================="
echo "6. Unified CLI tests"
echo "=================================================================="
python3 packages/cli/tests/test_cli.py

echo "=================================================================="
echo "7. MCP server tests"
echo "=================================================================="
python3 tools/mcp/test_mcp.py

echo "=================================================================="
echo "8. Clean still latency benchmark (320x180 / 640x360 / 1920x1080)"
echo "=================================================================="
python3 packages/cli/tests/bench_still.py 30 /tmp/p2_sdk_followup_bench.json

echo ""
echo "ALL TEST SUITES PASSED"
