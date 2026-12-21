#!/usr/bin/env bash
# Exercise the CLI, SDK and scene tools without a Rattle build.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

for tool in python3 ffmpeg ffprobe; do
  if ! command -v "$tool" >/dev/null; then
    echo "Missing $tool. Install Python 3 and FFmpeg with libx264 and AAC." >&2
    exit 1
  fi
done

export PYTHONDONTWRITEBYTECODE=1
unset PYTHONOPTIMIZE
python3 packages/cli/tests/test_checkout.py -v
python3 tools/scene_ir/test_registry.py
# These tests feed synthetic frames to the benchmark code. Suppress the
# simulated timings, leaving unittest's results and failures on stderr.
python3 scripts/test_run_benchmarks.py >/dev/null
python3 -O scripts/test_run_benchmarks.py >/dev/null
