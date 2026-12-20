#!/usr/bin/env bash
# P0 script tests for render-distributed.sh / render-scene.sh / render-video.sh.
# Uses a deterministic mock binary (mock-remotion-rattle) and tiny scenes.
set -uo pipefail

TESTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$TESTS_DIR/../../.." && pwd)"
DIST="$REPO_ROOT/scripts/render-distributed.sh"
SCENE_SH="$REPO_ROOT/scripts/render-scene.sh"
VIDEO_SH="$REPO_ROOT/scripts/render-video.sh"
MOCK_SRC="$TESTS_DIR/mock-remotion-rattle"

PASS_COUNT=0
FAIL_COUNT=0

pass() {
  PASS_COUNT=$((PASS_COUNT + 1))
  echo "PASS: $1"
}

fail() {
  FAIL_COUNT=$((FAIL_COUNT + 1))
  echo "FAIL: $1" >&2
}

check_eq() {
  local label="$1"
  local actual="$2"
  local expected="$3"
  if [[ "$actual" == "$expected" ]]; then
    pass "$label"
  else
    fail "$label (got '$actual', expected '$expected')"
  fi
}

check_ne() {
  local label="$1"
  local actual="$2"
  local unexpected="$3"
  if [[ "$actual" != "$unexpected" ]]; then
    pass "$label"
  else
    fail "$label (got unexpected '$actual')"
  fi
}

check_file_contains() {
  local label="$1"
  local file="$2"
  local needle="$3"
  if [[ -f "$file" ]] && grep -qF -- "$needle" "$file"; then
    pass "$label"
  else
    fail "$label (missing '$needle' in $file)"
  fi
}

read_field() {
  python3 - "$1" "$2" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as f:
    m = json.load(f)
cur = m
for part in sys.argv[2].split("."):
    if isinstance(cur, list):
        cur = cur[int(part)]
    else:
        cur = cur[part]
if cur is None:
    print("null")
elif isinstance(cur, bool):
    print("true" if cur else "false")
else:
    print(cur)
PY
}

check_manifest_schema() {
  local label="$1"
  local manifest="$2"
  if python3 - "$manifest" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as f:
    m = json.load(f)

for k in (
    "schema",
    "config",
    "distribution",
    "audio",
    "chunks",
    "output",
    "telemetry",
    "scene_sha256",
    "binary_sha256",
    "assets_sha256",
    "opts_sha256",
):
    assert k in m, f"missing top-level {k}"
for k in ("width", "height", "fps", "duration_frames"):
    assert k in m["config"], f"missing config.{k}"
for k in ("chunks", "concurrency", "resume", "chunks_rendered", "chunks_resumed"):
    assert k in m["distribution"], f"missing distribution.{k}"
for k in ("file", "bytes", "sha256", "duration_ms", "resumed", "input_key"):
    assert k in m["audio"], f"missing audio.{k}"
assert len(m["audio"]["input_key"]) == 64, "bad audio input_key"
for c in m["chunks"]:
    for k in (
        "index",
        "start_frame",
        "end_frame",
        "frames",
        "file",
        "bytes",
        "sha256",
        "duration_ms",
        "resumed",
        "input_key",
    ):
        assert k in c, f"missing chunk.{k}"
    assert len(c["input_key"]) == 64, "bad chunk input_key"
for k in (
    "rgb24_file",
    "rgb24_bytes",
    "rgb24_sha256",
    "mp4_file",
    "mp4_bytes",
    "mp4_sha256",
    "rgb24_streamed",
):
    assert k in m["output"], f"missing output.{k}"
for k in (
    "render_wall_ms",
    "sum_worker_ms",
    "stitch_mux_ms",
    "total_wall_ms",
    "render_fps",
    "effective_fps",
    "parallel_speedup",
):
    assert k in m["telemetry"], f"missing telemetry.{k}"
for k in ("scene_sha256", "binary_sha256", "assets_sha256", "opts_sha256"):
    assert isinstance(m[k], str) and len(m[k]) == 64, f"bad {k}"
PY
  then
    pass "$label"
  else
    fail "$label"
  fi
}

LAST_RC=0
run_script() {
  local prefix="$1"
  shift
  LAST_RC=0
  "$@" > "${prefix}.out" 2> "${prefix}.err" || LAST_RC=$?
}

check_rc_zero() {
  local label="$1"
  local prefix="$2"
  if [[ "$LAST_RC" == "0" ]]; then
    pass "$label"
  else
    fail "$label (rc=$LAST_RC; stderr: $(tail -n 3 "${prefix}.err" | tr '\n' ' '))"
  fi
}

check_rc_nonzero() {
  local label="$1"
  local prefix="$2"
  if [[ "$LAST_RC" != "0" ]]; then
    pass "$label"
  else
    fail "$label (expected non-zero rc; stdout: $(tail -n 2 "${prefix}.out" | tr '\n' ' '))"
  fi
}

WORK="$(mktemp -d /tmp/remotion-p0-scripts.XXXXXX)"
MOCKBIN="$WORK/mock-bin"
cp "$MOCK_SRC" "$MOCKBIN"
chmod 755 "$MOCKBIN"

# ---------------------------------------------------------------------------
echo "=== Test 0: syntax + ulimit hygiene ==="
check_eq "test shell ulimit -s is 8192" "$(ulimit -s)" "8192"
if grep -q "ulimit -s" "$DIST" "$SCENE_SH" "$VIDEO_SH"; then
  fail "scripts must not call ulimit -s"
else
  pass "scripts do not call ulimit -s"
fi
for script in "$DIST" "$SCENE_SH" "$VIDEO_SH"; do
  if bash -n "$script"; then
    pass "bash -n $(basename "$script")"
  else
    fail "bash -n $(basename "$script")"
  fi
done
if command -v shellcheck >/dev/null 2>&1; then
  for script in "$DIST" "$SCENE_SH" "$VIDEO_SH"; do
    if shellcheck -S error "$script"; then
      pass "shellcheck -S error $(basename "$script")"
    else
      fail "shellcheck -S error $(basename "$script")"
    fi
  done
else
  echo "SKIP: shellcheck not installed"
fi
run_script "$WORK/log-help-video" bash "$VIDEO_SH" --help
check_rc_zero "render-video --help exits 0" "$WORK/log-help-video"
check_file_contains "render-video --help mentions --asset-root" "$WORK/log-help-video.out" "--asset-root"

# ---------------------------------------------------------------------------
echo "=== Test 1: unclamped CONFIG geometry/fps/duration ==="

cat > "$WORK/scene-1080p.rscene" <<'EOF'
RSCENE
CONFIG 1920 1080 30 2
BG 0 2 10 20 30 40 50 60
RENDER raw 0 2
EOF
run_script "$WORK/log-1080p" bash "$DIST" "$WORK/scene-1080p.rscene" "$WORK/out-1080p" \
  --chunks 2 --concurrency 2 --bin "$MOCKBIN" --asset-root "$WORK"
check_rc_zero "1920x1080 render exits 0 under ulimit 8192" "$WORK/log-1080p"
M1080="$WORK/out-1080p/manifest.json"
check_eq "manifest 1920x1080 width" "$(read_field "$M1080" config.width)" "1920"
check_eq "manifest 1920x1080 height" "$(read_field "$M1080" config.height)" "1080"
check_eq "manifest 1920x1080 chunks_resumed 0" "$(read_field "$M1080" distribution.chunks_resumed)" "0"
check_eq "manifest 1920x1080 rgb bytes" "$(read_field "$M1080" output.rgb24_bytes)" "$((2 * 1920 * 1080 * 3))"
check_manifest_schema "manifest schema fields complete (1080p)" "$M1080"

cat > "$WORK/scene-portrait.rscene" <<'EOF'
RSCENE
CONFIG 1080 1920 30 2
BG 0 2 10 20 30 40 50 60
RENDER raw 0 2
EOF
run_script "$WORK/log-portrait" bash "$DIST" "$WORK/scene-portrait.rscene" "$WORK/out-portrait" \
  --chunks 2 --concurrency 2 --bin "$MOCKBIN" --asset-root "$WORK"
check_rc_zero "1080x1920 portrait render exits 0" "$WORK/log-portrait"
MPORT="$WORK/out-portrait/manifest.json"
check_eq "manifest portrait width" "$(read_field "$MPORT" config.width)" "1080"
check_eq "manifest portrait height" "$(read_field "$MPORT" config.height)" "1920"

cat > "$WORK/scene-4k.rscene" <<'EOF'
RSCENE
CONFIG 3840 2160 30 1
BG 0 1 10 20 30 40 50 60
RENDER raw 0 1
EOF
run_script "$WORK/log-4k" bash "$DIST" "$WORK/scene-4k.rscene" "$WORK/out-4k" \
  --chunks 1 --concurrency 1 --bin "$MOCKBIN" --asset-root "$WORK"
check_rc_zero "3840x2160 4K render exits 0" "$WORK/log-4k"
M4K="$WORK/out-4k/manifest.json"
check_eq "manifest 4K width" "$(read_field "$M4K" config.width)" "3840"
check_eq "manifest 4K height" "$(read_field "$M4K" config.height)" "2160"
check_eq "manifest 4K chunk bytes" "$(read_field "$M4K" chunks.0.bytes)" "$((3840 * 2160 * 3))"

cat > "$WORK/scene-fps120.rscene" <<'EOF'
RSCENE
CONFIG 64 36 120 2
BG 0 2 10 20 30 40 50 60
RENDER raw 0 2
EOF
run_script "$WORK/log-fps120" bash "$DIST" "$WORK/scene-fps120.rscene" "$WORK/out-fps120" \
  --chunks 1 --concurrency 1 --bin "$MOCKBIN" --asset-root "$WORK"
check_rc_zero "fps 120 render exits 0" "$WORK/log-fps120"
check_eq "manifest fps 120 unclamped" "$(read_field "$WORK/out-fps120/manifest.json" config.fps)" "120"

cat > "$WORK/scene-dur750.rscene" <<'EOF'
RSCENE
CONFIG 64 36 30 750
BG 0 750 10 20 30 40 50 60
RENDER raw 0 750
EOF
run_script "$WORK/log-dur750" bash "$DIST" "$WORK/scene-dur750.rscene" "$WORK/out-dur750" \
  --chunks 2 --concurrency 2 --bin "$MOCKBIN" --asset-root "$WORK"
check_rc_zero "duration 750 render exits 0" "$WORK/log-dur750"
MDUR="$WORK/out-dur750/manifest.json"
check_eq "manifest duration 750 unclamped" "$(read_field "$MDUR" config.duration_frames)" "750"
check_eq "duration 750 chunk 0 frames" "$(read_field "$MDUR" chunks.0.frames)" "375"
check_eq "duration 750 chunk 1 start" "$(read_field "$MDUR" chunks.1.start_frame)" "375"
check_eq "duration 750 chunk 1 end" "$(read_field "$MDUR" chunks.1.end_frame)" "750"

# ---------------------------------------------------------------------------
echo "=== Test 2: content-addressed --resume invalidation ==="
RES="$WORK/resume"
mkdir -p "$RES/assets"
printf 'P6\n2 2\n255\n\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c' > "$RES/assets/tile.ppm"
cat > "$RES/scene.rscene" <<'EOF'
RSCENE
CONFIG 64 36 30 4
BG 0 4 10 20 30 40 50 60
IMG 0 4 4 4 16 16 255 3 "assets/tile.ppm"
RENDER raw 0 4
EOF
ROUT="$RES/out"
RM="$ROUT/manifest.json"

# Run 1: fresh
run_script "$WORK/log-r1" bash "$DIST" "$RES/scene.rscene" "$ROUT" \
  --chunks 2 --concurrency 2 --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "resume run1 (fresh) exits 0" "$WORK/log-r1"
check_eq "run1 chunks_resumed == 0" "$(read_field "$RM" distribution.chunks_resumed)" "0"
check_eq "run1 chunks_rendered == 2" "$(read_field "$RM" distribution.chunks_rendered)" "2"
check_eq "run1 audio.resumed == false" "$(read_field "$RM" audio.resumed)" "false"
check_manifest_schema "run1 manifest schema complete" "$RM"
c0_sha="$(read_field "$RM" chunks.0.sha256)"
c1_sha="$(read_field "$RM" chunks.1.sha256)"
rgb_sha="$(read_field "$RM" output.rgb24_sha256)"
scene_sha="$(read_field "$RM" scene_sha256)"
bin_sha="$(read_field "$RM" binary_sha256)"
assets_sha="$(read_field "$RM" assets_sha256)"
opts_sha="$(read_field "$RM" opts_sha256)"
key0="$(read_field "$RM" chunks.0.input_key)"
key1="$(read_field "$RM" chunks.1.input_key)"
audio_key="$(read_field "$RM" audio.input_key)"
c0_file="$ROUT/$(read_field "$RM" chunks.0.file)"
c1_file="$ROUT/$(read_field "$RM" chunks.1.file)"
check_eq "chunk 0 .key sidecar matches manifest input_key" "$(cat "${c0_file}.key")" "$key0"
check_eq "chunk 1 .key sidecar matches manifest input_key" "$(cat "${c1_file}.key")" "$key1"
check_eq "chunk 0 .sha256 sidecar matches manifest sha256" "$(cat "${c0_file}.sha256")" "$c0_sha"
check_eq "chunk 0 .meta has 9 fields (input_key)" "$(awk 'NR==1{print NF}' "$ROUT/chunks/chunk_000.meta")" "9"
check_eq "audio .meta has 5 fields (input_key)" "$(awk 'NR==1{print NF}' "$ROUT/chunks/audio.meta")" "5"
check_eq "audio .key sidecar matches manifest input_key" "$(cat "$ROUT/chunks/audio.key")" "$audio_key"
check_eq "on-disk rgb24_file is frames.rgb24" "$(read_field "$RM" output.rgb24_file)" "frames.rgb24"
check_eq "on-disk rgb24_streamed is false" "$(read_field "$RM" output.rgb24_streamed)" "false"

# Run 2: resume all
run_script "$WORK/log-r2" bash "$DIST" "$RES/scene.rscene" "$ROUT" \
  --chunks 2 --concurrency 2 --resume --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "resume run2 (all valid) exits 0" "$WORK/log-r2"
check_eq "run2 chunks_resumed == 2" "$(read_field "$RM" distribution.chunks_resumed)" "2"
check_eq "run2 chunks_rendered == 0" "$(read_field "$RM" distribution.chunks_rendered)" "0"
check_eq "run2 audio.resumed == true" "$(read_field "$RM" audio.resumed)" "true"
check_eq "run2 chunk0 sha unchanged" "$(read_field "$RM" chunks.0.sha256)" "$c0_sha"
check_eq "run2 chunk1 sha unchanged" "$(read_field "$RM" chunks.1.sha256)" "$c1_sha"
check_eq "run2 rgb sha unchanged" "$(read_field "$RM" output.rgb24_sha256)" "$rgb_sha"
check_eq "run2 scene_sha unchanged" "$(read_field "$RM" scene_sha256)" "$scene_sha"

# Run 3: edit scene
sed -i 's/BG 0 4 10 20 30 40 50 60/BG 0 4 11 21 31 41 51 61/' "$RES/scene.rscene"
run_script "$WORK/log-r3" bash "$DIST" "$RES/scene.rscene" "$ROUT" \
  --chunks 2 --concurrency 2 --resume --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "resume run3 (scene edit) exits 0" "$WORK/log-r3"
check_eq "run3 scene edit invalidates chunks_resumed == 0" "$(read_field "$RM" distribution.chunks_resumed)" "0"
check_eq "run3 scene edit chunks_rendered == 2" "$(read_field "$RM" distribution.chunks_rendered)" "2"
check_eq "run3 audio.resumed == false" "$(read_field "$RM" audio.resumed)" "false"
check_ne "run3 scene_sha256 changed" "$(read_field "$RM" scene_sha256)" "$scene_sha"
check_ne "run3 chunk0 sha changed" "$(read_field "$RM" chunks.0.sha256)" "$c0_sha"
check_ne "run3 rgb sha changed" "$(read_field "$RM" output.rgb24_sha256)" "$rgb_sha"
check_eq "run3 assets_sha unchanged" "$(read_field "$RM" assets_sha256)" "$assets_sha"
scene_sha="$(read_field "$RM" scene_sha256)"
c0_sha="$(read_field "$RM" chunks.0.sha256)"
rgb_sha="$(read_field "$RM" output.rgb24_sha256)"

# Run 4: change asset content referenced by IMG
printf 'mutated-asset' >> "$RES/assets/tile.ppm"
run_script "$WORK/log-r4" bash "$DIST" "$RES/scene.rscene" "$ROUT" \
  --chunks 2 --concurrency 2 --resume --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "resume run4 (asset content edit) exits 0" "$WORK/log-r4"
check_eq "run4 asset edit invalidates chunks_resumed == 0" "$(read_field "$RM" distribution.chunks_resumed)" "0"
check_eq "run4 asset edit chunks_rendered == 2" "$(read_field "$RM" distribution.chunks_rendered)" "2"
check_ne "run4 assets_sha256 changed" "$(read_field "$RM" assets_sha256)" "$assets_sha"
check_ne "run4 chunk0 sha changed" "$(read_field "$RM" chunks.0.sha256)" "$c0_sha"
assets_sha="$(read_field "$RM" assets_sha256)"
c0_sha="$(read_field "$RM" chunks.0.sha256)"
rgb_sha="$(read_field "$RM" output.rgb24_sha256)"

# Run 5: modify binary contents
printf '\n# binary content change for BIN_SHA test\n' >> "$MOCKBIN"
run_script "$WORK/log-r5" bash "$DIST" "$RES/scene.rscene" "$ROUT" \
  --chunks 2 --concurrency 2 --resume --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "resume run5 (binary edited) exits 0" "$WORK/log-r5"
check_eq "run5 binary edit invalidates chunks_resumed == 0" "$(read_field "$RM" distribution.chunks_resumed)" "0"
check_eq "run5 binary edit chunks_rendered == 2" "$(read_field "$RM" distribution.chunks_rendered)" "2"
check_ne "run5 binary_sha256 changed" "$(read_field "$RM" binary_sha256)" "$bin_sha"
bin_sha="$(read_field "$RM" binary_sha256)"
c0_sha="$(read_field "$RM" chunks.0.sha256)"
c1_sha="$(read_field "$RM" chunks.1.sha256)"
rgb_sha="$(read_field "$RM" output.rgb24_sha256)"

# Run 6: corrupt a chunk file on disk (rest of cache stays valid)
c0_file="$ROUT/$(read_field "$RM" chunks.0.file)"
c1_file="$ROUT/$(read_field "$RM" chunks.1.file)"
python3 - "$c0_file" <<'PY'
import sys
p = sys.argv[1]
b = bytearray(open(p, "rb").read())
b[0] ^= 0xFF
open(p, "wb").write(b)
PY
run_script "$WORK/log-r6" bash "$DIST" "$RES/scene.rscene" "$ROUT" \
  --chunks 2 --concurrency 2 --resume --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "resume run6 (corrupt chunk) exits 0" "$WORK/log-r6"
check_eq "run6 only corrupt chunk re-rendered (resumed == 1)" "$(read_field "$RM" distribution.chunks_resumed)" "1"
check_eq "run6 chunks_rendered == 1" "$(read_field "$RM" distribution.chunks_rendered)" "1"
check_eq "run6 chunk0 resumed == false" "$(read_field "$RM" chunks.0.resumed)" "false"
check_eq "run6 chunk1 resumed == true" "$(read_field "$RM" chunks.1.resumed)" "true"
check_eq "run6 chunk0 sha restored" "$(read_field "$RM" chunks.0.sha256)" "$c0_sha"
check_eq "run6 chunk1 sha unchanged" "$(read_field "$RM" chunks.1.sha256)" "$c1_sha"
check_eq "run6 rgb sha unchanged" "$(read_field "$RM" output.rgb24_sha256)" "$rgb_sha"
check_eq "run6 audio.resumed == true" "$(read_field "$RM" audio.resumed)" "true"

# Run 7: changed partition boundaries must not mix old/new geometry
run_script "$WORK/log-r7" bash "$DIST" "$RES/scene.rscene" "$ROUT" \
  --chunks 1 --concurrency 1 --resume --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "resume run7 (chunk geometry change) exits 0" "$WORK/log-r7"
check_eq "run7 geometry change invalidates chunks_resumed == 0" "$(read_field "$RM" distribution.chunks_resumed)" "0"
check_eq "run7 single chunk rendered" "$(read_field "$RM" distribution.chunks_rendered)" "1"
check_eq "run7 single chunk start 0" "$(read_field "$RM" chunks.0.start_frame)" "0"
check_eq "run7 single chunk end 4" "$(read_field "$RM" chunks.0.end_frame)" "4"
check_eq "run7 chunk bytes full duration" "$(read_field "$RM" chunks.0.bytes)" "$((4 * 64 * 36 * 3))"

# Run 8: --no-raw-disk streams chunks to ffmpeg without frames.rgb24
NW="$WORK/noraw"
run_script "$WORK/log-noraw" bash "$DIST" "$RES/scene.rscene" "$NW" \
  --chunks 2 --concurrency 2 --no-raw-disk --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "--no-raw-disk fresh render exits 0" "$WORK/log-noraw"
NM="$NW/manifest.json"
if [[ ! -e "$NW/frames.rgb24" ]]; then
  pass "--no-raw-disk does not create frames.rgb24"
else
  fail "--no-raw-disk created frames.rgb24"
fi
check_eq "--no-raw-disk output.rgb24_file is null" "$(read_field "$NM" output.rgb24_file)" "null"
check_eq "--no-raw-disk output.rgb24_streamed is true" "$(read_field "$NM" output.rgb24_streamed)" "true"
check_eq "--no-raw-disk rgb bytes" "$(read_field "$NM" output.rgb24_bytes)" "$((4 * 64 * 36 * 3))"
check_eq "--no-raw-disk rgb sha matches on-disk stream sha" "$(read_field "$NM" output.rgb24_sha256)" "$rgb_sha"
if [[ -s "$NW/output.mp4" ]]; then
  pass "--no-raw-disk produced output.mp4"
else
  fail "--no-raw-disk did not produce output.mp4"
fi
run_script "$WORK/log-noraw-resume" bash "$DIST" "$RES/scene.rscene" "$NW" \
  --chunks 2 --concurrency 2 --no-raw-disk --resume --bin "$MOCKBIN" --asset-root "$RES"
check_rc_zero "--no-raw-disk --resume exits 0" "$WORK/log-noraw-resume"
check_eq "--no-raw-disk --resume resumes both chunks" "$(read_field "$NM" distribution.chunks_resumed)" "2"
if [[ ! -e "$NW/frames.rgb24" ]]; then
  pass "--no-raw-disk --resume still no frames.rgb24"
else
  fail "--no-raw-disk --resume created frames.rgb24"
fi

# ---------------------------------------------------------------------------
echo "=== Test 3: path escape propagation ==="
ESC="$WORK/escape"
mkdir -p "$ESC"
cat > "$ESC/scene_abs.rscene" <<'EOF'
RSCENE
CONFIG 64 36 30 1
IMG 0 1 0 0 8 8 255 3 "/etc/passwd"
RENDER raw 0 1
EOF
cat > "$ESC/scene_rel.rscene" <<'EOF'
RSCENE
CONFIG 64 36 30 1
IMG 0 1 0 0 8 8 255 3 "../outside.ppm"
RENDER raw 0 1
EOF

run_script "$WORK/log-esc-dist-abs" bash "$DIST" "$ESC/scene_abs.rscene" "$ESC/out-dist-abs" \
  --chunks 1 --bin "$MOCKBIN" --asset-root "$ESC"
check_rc_nonzero "render-distributed exits non-zero on absolute path escape" "$WORK/log-esc-dist-abs"
check_file_contains "render-distributed surfaces ERR_PATH_ESCAPE (abs)" "$WORK/log-esc-dist-abs.err" "ERR_PATH_ESCAPE"
check_file_contains "render-distributed names stderr log (abs)" "$WORK/log-esc-dist-abs.err" "stderr log"
if [[ ! -e "$ESC/out-dist-abs/manifest.json" ]]; then
  pass "failed render-distributed run writes no manifest"
else
  fail "failed render-distributed run wrote manifest"
fi

run_script "$WORK/log-esc-dist-rel" bash "$DIST" "$ESC/scene_rel.rscene" "$ESC/out-dist-rel" \
  --chunks 1 --bin "$MOCKBIN" --asset-root "$ESC"
check_rc_nonzero "render-distributed exits non-zero on '..' path escape" "$WORK/log-esc-dist-rel"
check_file_contains "render-distributed surfaces ERR_PATH_ESCAPE (..)" "$WORK/log-esc-dist-rel.err" "ERR_PATH_ESCAPE"

run_script "$WORK/log-esc-scene" bash "$SCENE_SH" "$ESC/scene_abs.rscene" "$ESC/out-scene" \
  --jobs 1 --bin "$MOCKBIN" --asset-root "$ESC"
check_rc_nonzero "render-scene exits non-zero on path escape" "$WORK/log-esc-scene"
check_file_contains "render-scene surfaces ERR_PATH_ESCAPE" "$WORK/log-esc-scene.err" "ERR_PATH_ESCAPE"

# ---------------------------------------------------------------------------
echo "=== Test 4: worker failure / byte mismatch propagation ==="
FW="$WORK/fail"
mkdir -p "$FW"
cat > "$FW/scene.rscene" <<'EOF'
RSCENE
CONFIG 64 36 30 1
BG 0 1 10 20 30 40 50 60
RENDER raw 0 1
EOF

run_script "$WORK/log-trunc" env MOCK_TRUNCATE=1 bash "$DIST" "$FW/scene.rscene" "$FW/out-trunc" \
  --chunks 1 --bin "$MOCKBIN" --asset-root "$FW"
check_rc_nonzero "render-distributed rejects truncated chunk bytes" "$WORK/log-trunc"
check_file_contains "byte mismatch error mentions expected/got" "$WORK/log-trunc.err" "byte mismatch"
check_file_contains "byte mismatch error points to stderr log" "$WORK/log-trunc.err" "stderr log"
if [[ ! -e "$FW/out-trunc/manifest.json" ]]; then
  pass "byte mismatch run writes no manifest"
else
  fail "byte mismatch run wrote manifest"
fi

run_script "$WORK/log-mockfail" env MOCK_FAIL=1 bash "$DIST" "$FW/scene.rscene" "$FW/out-mockfail" \
  --chunks 1 --bin "$MOCKBIN" --asset-root "$FW"
check_rc_nonzero "render-distributed propagates non-zero binary exit" "$WORK/log-mockfail"
check_file_contains "render-distributed surfaces binary error code" "$WORK/log-mockfail.err" "ERR_MOCK_FAIL"
check_file_contains "render-distributed reports worker exit code" "$WORK/log-mockfail.err" "exited with code 3"

run_script "$WORK/log-false" bash "$DIST" "$FW/scene.rscene" "$FW/out-false" \
  --chunks 1 --bin /bin/false
check_rc_nonzero "render-distributed propagates /bin/false failure" "$WORK/log-false"
check_file_contains "render-distributed reports /bin/false exit code 1" "$WORK/log-false.err" "exited with code 1"

run_script "$WORK/log-cat" bash "$DIST" "$FW/scene.rscene" "$FW/out-cat" \
  --chunks 1 --bin /bin/cat
check_rc_nonzero "render-distributed detects /bin/cat byte mismatch" "$WORK/log-cat"
check_file_contains "render-distributed /bin/cat mismatch message" "$WORK/log-cat.err" "byte mismatch"

run_script "$WORK/log-scene-trunc" env MOCK_TRUNCATE=1 bash "$SCENE_SH" "$FW/scene.rscene" "$FW/out-scene-trunc" \
  --jobs 1 --bin "$MOCKBIN" --asset-root "$FW"
check_rc_nonzero "render-scene detects RGB24 size mismatch" "$WORK/log-scene-trunc"
check_file_contains "render-scene size mismatch message" "$WORK/log-scene-trunc.err" "RGB24 stream size mismatch"

run_script "$WORK/log-scene-fail" env MOCK_FAIL=1 bash "$SCENE_SH" "$FW/scene.rscene" "$FW/out-scene-fail" \
  --jobs 1 --bin "$MOCKBIN" --asset-root "$FW"
check_rc_nonzero "render-scene propagates binary failure" "$WORK/log-scene-fail"
check_file_contains "render-scene surfaces binary stderr" "$WORK/log-scene-fail.err" "ERR_MOCK_FAIL"

# ---------------------------------------------------------------------------
echo "=== Test 5: malformed / non-positive CONFIG rejected ==="
BW="$WORK/badcfg"
mkdir -p "$BW"
printf 'RSCENE\nCONFIG 0 36 30 1\nRENDER raw 0 1\n' > "$BW/zero.rscene"
printf 'RSCENE\nCONFIG abc 36 30 1\nRENDER raw 0 1\n' > "$BW/malformed.rscene"

run_script "$WORK/log-bad-zero-dist" bash "$DIST" "$BW/zero.rscene" "$BW/out-zero-dist" \
  --chunks 1 --bin "$MOCKBIN" --asset-root "$BW"
check_rc_nonzero "render-distributed rejects non-positive CONFIG" "$WORK/log-bad-zero-dist"
check_file_contains "non-positive CONFIG stderr message (distributed)" "$WORK/log-bad-zero-dist.err" "CONFIG values must be positive"

run_script "$WORK/log-bad-mal-dist" bash "$DIST" "$BW/malformed.rscene" "$BW/out-mal-dist" \
  --chunks 1 --bin "$MOCKBIN" --asset-root "$BW"
check_rc_nonzero "render-distributed rejects malformed CONFIG" "$WORK/log-bad-mal-dist"
check_file_contains "malformed CONFIG stderr message (distributed)" "$WORK/log-bad-mal-dist.err" "malformed CONFIG"

run_script "$WORK/log-bad-zero-scene" bash "$SCENE_SH" "$BW/zero.rscene" "$BW/out-zero-scene" \
  --jobs 1 --bin "$MOCKBIN" --asset-root "$BW"
check_rc_nonzero "render-scene rejects non-positive CONFIG" "$WORK/log-bad-zero-scene"
check_file_contains "non-positive CONFIG stderr message (render-scene)" "$WORK/log-bad-zero-scene.err" "CONFIG values must be positive"

# ---------------------------------------------------------------------------
echo "=== Test 6: render-scene + render-video happy paths ==="
SW="$WORK/scene-work"
mkdir -p "$SW/assets"
printf 'P6\n2 2\n255\n\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c' > "$SW/assets/tile.ppm"
cat > "$SW/scene.rscene" <<'EOF'
RSCENE
CONFIG 64 36 30 2
BG 0 2 10 20 30 40 50 60
IMG 0 2 4 4 16 16 255 3 "assets/tile.ppm"
RENDER raw 0 2
EOF
run_script "$WORK/log-scene-ok" bash "$SCENE_SH" "$SW/scene.rscene" "$SW/out" \
  --jobs 2 --bin "$MOCKBIN" --asset-root="$SW"
check_rc_zero "render-scene happy path exits 0" "$WORK/log-scene-ok"
check_eq "render-scene frames.rgb24 exact size" "$(stat -c%s "$SW/out/frames.rgb24")" "$((2 * 64 * 36 * 3))"
if [[ -s "$SW/out/soundtrack.wav" ]]; then
  pass "render-scene produced soundtrack.wav"
else
  fail "render-scene missing soundtrack.wav"
fi
check_eq "render-scene WAV header RIFF" "$(dd if="$SW/out/soundtrack.wav" bs=1 count=4 2>/dev/null)" "RIFF"
if command -v ffmpeg >/dev/null 2>&1; then
  if [[ -s "$SW/out/scene.mp4" ]]; then
    pass "render-scene produced scene.mp4"
  else
    fail "render-scene missing scene.mp4"
  fi
fi

# render-video with tiny user-supplied props dimensions (no 640/360 clamps)
run_script "$WORK/log-video-ok" bash "$VIDEO_SH" \
  --props '{"width":64,"height":36,"fps":30,"duration":2,"title":"T"}' \
  --jobs 2 --asset-root "$SW" "$MOCKBIN" "$WORK/video-out"
check_rc_zero "render-video tiny custom props exits 0" "$WORK/log-video-ok"
check_eq "render-video frames.rgb24 uses props dims" "$(stat -c%s "$WORK/video-out/frames.rgb24")" "$((2 * 64 * 36 * 3))"
if [[ -s "$WORK/video-out/remotion-rattle.mp4" ]]; then
  pass "render-video produced remotion-rattle.mp4"
else
  fail "render-video missing remotion-rattle.mp4"
fi

# ---------------------------------------------------------------------------
echo "=== Summary ==="
if (( FAIL_COUNT == 0 )); then
  rm -rf "$WORK"
  echo "ALL PASS: $PASS_COUNT passed, 0 failed"
  exit 0
else
  echo "FAILED: $PASS_COUNT passed, $FAIL_COUNT failed (work dir kept: $WORK)"
  exit 1
fi
