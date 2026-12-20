#!/usr/bin/env bash
# Remotion Lambda / Cloud Run style chunk-partitioned distributed renderer for .rscene.
#
# Partitions 0..duration into N deterministic chunks (like Remotion Lambda's
# framesPerLambda), schedules up to M concurrent native Rattle workers, records
# per-chunk wall-clock telemetry (duration_ms), byte counts, and SHA-256 hashes
# into manifest.json, supports content-addressed --resume to skip already-verified
# chunks, stitches all chunks + stereo WAV audio into output.mp4, and prints a
# throughput summary.
#
# Usage:
#   ./scripts/render-distributed.sh <scene.rscene> <out_dir> [--chunks N] [--concurrency M] [--resume]
#     [--bin PATH] [--asset-root DIR] [--max-pixels N] [--no-raw-disk]

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHUNKS=8
CONCURRENCY=4
RESUME=0
NO_RAW_DISK=0
BIN="${BIN:-$ROOT_DIR/build/remotion-rattle}"
ASSET_ROOT="${ASSET_ROOT:-${REMOTION_ASSET_ROOT:-}}"
MAX_PIXELS="${MAX_PIXELS:-}"
POSITIONAL=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --chunks|-n)
      if [[ $# -lt 2 ]]; then
        echo "error: --chunks requires a positive integer" >&2
        exit 2
      fi
      CHUNKS="$2"
      shift 2
      ;;
    --chunks=*)
      CHUNKS="${1#*=}"
      shift
      ;;
    --concurrency|-c|--jobs|-j)
      if [[ $# -lt 2 ]]; then
        echo "error: --concurrency requires a positive integer" >&2
        exit 2
      fi
      CONCURRENCY="$2"
      shift 2
      ;;
    --concurrency=*|--jobs=*)
      CONCURRENCY="${1#*=}"
      shift
      ;;
    --resume|-r)
      RESUME=1
      shift
      ;;
    --bin)
      if [[ $# -lt 2 ]]; then
        echo "error: --bin requires a path to the remotion-rattle executable" >&2
        exit 2
      fi
      BIN="$2"
      shift 2
      ;;
    --bin=*)
      BIN="${1#*=}"
      shift
      ;;
    --asset-root)
      if [[ $# -lt 2 ]]; then
        echo "error: --asset-root requires a directory" >&2
        exit 2
      fi
      ASSET_ROOT="$2"
      shift 2
      ;;
    --asset-root=*)
      ASSET_ROOT="${1#*=}"
      shift
      ;;
    --max-pixels)
      if [[ $# -lt 2 ]]; then
        echo "error: --max-pixels requires a positive integer" >&2
        exit 2
      fi
      MAX_PIXELS="$2"
      shift 2
      ;;
    --max-pixels=*)
      MAX_PIXELS="${1#*=}"
      shift
      ;;
    --no-raw-disk)
      NO_RAW_DISK=1
      shift
      ;;
    -h|--help)
      sed -n '2,13p' "$0"
      exit 0
      ;;
    --)
      shift
      while [[ $# -gt 0 ]]; do
        POSITIONAL+=("$1")
        shift
      done
      ;;
    -*)
      echo "error: unknown option '$1'" >&2
      exit 2
      ;;
    *)
      POSITIONAL+=("$1")
      shift
      ;;
  esac
done

if [[ ${#POSITIONAL[@]} -lt 2 ]]; then
  echo "error: missing required <scene.rscene> <out_dir> arguments" >&2
  echo "usage: ./scripts/render-distributed.sh <scene.rscene> <out_dir> [--chunks N] [--concurrency M] [--resume] [--asset-root DIR] [--no-raw-disk]" >&2
  exit 2
fi

SCENE_FILE="${POSITIONAL[0]}"
OUT_DIR="${POSITIONAL[1]}"

if [[ ! -f "$SCENE_FILE" || ! -r "$SCENE_FILE" ]]; then
  echo "error: scene file not found or unreadable: $SCENE_FILE" >&2
  exit 1
fi

if [[ ! -x "$BIN" ]]; then
  echo "error: executable not found or not executable: $BIN" >&2
  echo "hint: run ./scripts/build-stage0.sh first" >&2
  exit 1
fi

if ! [[ "$CHUNKS" =~ ^[0-9]+$ ]] || (( 10#$CHUNKS < 1 )); then
  echo "error: --chunks must be a positive integer (got '$CHUNKS')" >&2
  exit 2
fi
CHUNKS=$((10#$CHUNKS))

if ! [[ "$CONCURRENCY" =~ ^[0-9]+$ ]] || (( 10#$CONCURRENCY < 1 )); then
  echo "error: --concurrency must be a positive integer (got '$CONCURRENCY')" >&2
  exit 2
fi
CONCURRENCY=$((10#$CONCURRENCY))

if [[ -n "$MAX_PIXELS" ]]; then
  if ! [[ "$MAX_PIXELS" =~ ^[0-9]+$ ]] || (( 10#$MAX_PIXELS < 1 )); then
    echo "error: --max-pixels must be a positive integer (got '$MAX_PIXELS')" >&2
    exit 2
  fi
  MAX_PIXELS=$((10#$MAX_PIXELS))
fi

# Build safe binary argv (optional native flags in any order after the binary)
BIN_ARGS=("$BIN")
if [[ -n "$ASSET_ROOT" ]]; then
  BIN_ARGS+=(--asset-root "$ASSET_ROOT")
fi
if [[ -n "$MAX_PIXELS" ]]; then
  BIN_ARGS+=(--max-pixels "$MAX_PIXELS")
fi

now_ms() {
  date +%s%3N
}

sha256_of() {
  sha256sum "$1" | awk '{print $1}'
}

hash_text() {
  printf '%s' "$1" | sha256sum | awk '{print $1}'
}

atomic_write() {
  local dest="$1"
  local content="$2"
  local tmp="${dest}.tmp.${BASHPID:-$$}.${RANDOM}"
  printf '%s' "$content" > "$tmp"
  mv -f "$tmp" "$dest"
}

TOTAL_START_MS="$(now_ms)"

# Parse CONFIG <width> <height> <fps> <duration> (defaults: 640 360 30 120).
# No upper clamps: the native ELF accepts any positive width/height/fps/duration.
WIDTH=640
HEIGHT=360
FPS=30
DURATION=120

CONFIG_LINE="$(awk '
  /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
  $1 == "CONFIG" && NF >= 5 { w=$2; h=$3; f=$4; d=$5 }
  END { if (w != "") print w, h, f, d }
' "$SCENE_FILE")"

if [[ -n "$CONFIG_LINE" ]]; then
  read -r cfg_w cfg_h cfg_fps cfg_dur <<< "$CONFIG_LINE"
  if [[ "$cfg_w" =~ ^[0-9]+$ && "$cfg_h" =~ ^[0-9]+$ && "$cfg_fps" =~ ^[0-9]+$ && "$cfg_dur" =~ ^[0-9]+$ ]]; then
    if (( 10#$cfg_w < 1 || 10#$cfg_h < 1 || 10#$cfg_fps < 1 || 10#$cfg_dur < 1 )); then
      echo "error: CONFIG values must be positive integers >= 1 (got: $CONFIG_LINE)" >&2
      exit 2
    fi
    WIDTH=$((10#$cfg_w))
    HEIGHT=$((10#$cfg_h))
    FPS=$((10#$cfg_fps))
    DURATION=$((10#$cfg_dur))
  else
    echo "error: malformed CONFIG line (expected: CONFIG <width> <height> <fps> <duration>): $CONFIG_LINE" >&2
    exit 2
  fi
fi

if (( CHUNKS > DURATION )); then
  CHUNKS="$DURATION"
fi
if (( CONCURRENCY > CHUNKS )); then
  CONCURRENCY="$CHUNKS"
fi

FRAME_BYTES=$((WIDTH * HEIGHT * 3))
CHUNKS_DIR="$OUT_DIR/chunks"
MANIFEST_PATH="$OUT_DIR/manifest.json"
RAW_RGB="$OUT_DIR/frames.rgb24"
WAV_PATH="$OUT_DIR/soundtrack.wav"
MP4_PATH="$OUT_DIR/output.mp4"

mkdir -p "$CHUNKS_DIR"

# ---------------------------------------------------------------------------
# Content-addressed input keys (scene + binary + referenced asset contents +
# render options). Any change to any of these invalidates --resume cache.
# ---------------------------------------------------------------------------
compute_assets_sha() {
  local scene_path="$1"
  local asset_root="${2:-}"
  python3 - "$scene_path" "$asset_root" <<'PY'
import glob
import hashlib
import os
import sys

scene_path = sys.argv[1]
asset_root_arg = sys.argv[2] if len(sys.argv) > 2 else ""
root = os.path.abspath(asset_root_arg) if asset_root_arg else os.getcwd()

DIRECTIVES = {b"IMG", b"IMG_MASK", b"SPRITE", b"VIDEO", b"AUDIO_FILE"}
MAX_ENTRIES = 512
MAX_TOTAL_BYTES = 64 * 1024 * 1024
remaining = [MAX_TOTAL_BYTES]

with open(scene_path, "rb") as f:
    raw = f.read()

refs = []
for raw_line in raw.split(b"\n"):
    line = raw_line.rstrip(b"\r")
    stripped = line.lstrip(b" \t")
    if not stripped or stripped.startswith(b"#"):
        continue
    parts = stripped.split(None, 1)
    if not parts or parts[0] not in DIRECTIVES:
        continue
    rest = parts[1] if len(parts) > 1 else b""
    q0 = rest.find(b'"')
    if q0 < 0:
        continue
    q1 = rest.find(b'"', q0 + 1)
    if q1 < 0:
        continue
    path = rest[q0 + 1:q1].decode("utf-8", "surrogateescape")
    refs.append((parts[0].decode("ascii"), path))


def hash_file(path):
    st = os.stat(path)
    size = st.st_size
    h = hashlib.sha256()
    h.update(("size=%d|" % size).encode("ascii"))
    if size <= remaining[0] and size <= MAX_TOTAL_BYTES:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
        remaining[0] -= size
    else:
        # Bounded fallback for huge assets: head sample + stat metadata.
        try:
            with open(path, "rb") as f:
                h.update(f.read(1 << 20))
        except OSError:
            pass
        h.update(("|stat=%d:%d" % (size, getattr(st, "st_mtime_ns", 0))).encode("ascii"))
    return h.hexdigest()


def fingerprint(directive, path_str):
    joined = path_str if os.path.isabs(path_str) else os.path.join(root, path_str)
    full = os.path.normpath(joined)
    parts = [path_str]
    try:
        if os.path.isfile(full):
            parts.append("file:" + hash_file(full))
        elif os.path.isdir(full):
            try:
                entries = sorted(os.listdir(full))
            except OSError:
                entries = []
            parts.append("dir:%d" % len(entries))
            for name in entries[:MAX_ENTRIES]:
                ep = os.path.join(full, name)
                if os.path.isfile(ep):
                    try:
                        parts.append(name + ":" + hash_file(ep))
                    except OSError:
                        parts.append(name + ":unreadable")
                else:
                    parts.append(name + ":other")
        elif directive == "VIDEO":
            parent = os.path.dirname(full) or "."
            base = os.path.basename(full)
            try:
                matches = sorted(
                    glob.glob(os.path.join(glob.escape(parent), glob.escape(base) + "*"))
                )
            except OSError:
                matches = []
            parts.append("prefix:%d" % len(matches))
            for mp in matches[:MAX_ENTRIES]:
                if os.path.isfile(mp):
                    try:
                        parts.append(os.path.basename(mp) + ":" + hash_file(mp))
                    except OSError:
                        parts.append(os.path.basename(mp) + ":unreadable")
        else:
            parts.append("missing")
    except OSError:
        parts.append("unreadable")
    return "|".join(parts)


seen = set()
lines = []
for directive, path in refs:
    pair = (directive, path)
    if pair in seen:
        continue
    seen.add(pair)
    lines.append("%s\t%s\t%s" % (directive, path, fingerprint(directive, path)))
lines.sort()

h = hashlib.sha256()
h.update(b"assets-manifest-v1\n")
for ln in lines:
    h.update(ln.encode("utf-8", "surrogateescape"))
    h.update(b"\n")
print(h.hexdigest())
PY
}

SCENE_SHA="$(sha256_of "$SCENE_FILE")"
BIN_SHA="$(sha256_of "$BIN")"
ASSETS_SHA="$(compute_assets_sha "$SCENE_FILE" "$ASSET_ROOT")"
OPTS_CANON="p0-content-key-v2|max_pixels=${MAX_PIXELS:-default}|width=${WIDTH}|height=${HEIGHT}|fps=${FPS}|frame_bytes=${FRAME_BYTES}|vcodec=libx264|preset=medium|crf=18|pix_fmt=yuv420p|acodec=aac|audio_bitrate=192k|movflags=faststart|audio=44100:2:s16le|gif_scale=480:-2"
OPTS_SHA="$(hash_text "$OPTS_CANON")"
AUDIO_INPUT_KEY="$(hash_text "audio-v1|${BIN_SHA}|${SCENE_SHA}|${ASSETS_SHA}|${OPTS_SHA}")"

# ---------------------------------------------------------------------------
# Load previous manifest.json (if valid) for content-addressed resume checks.
# Manifest entries matching BOTH index and frame range are authoritative; the
# .key/.sha256 sidecars are only consulted when no manifest is present.
# ---------------------------------------------------------------------------
declare -A PREV_CHUNK_START=()
declare -A PREV_CHUNK_END=()
declare -A PREV_CHUNK_SHA=()
declare -A PREV_CHUNK_KEY=()
PREV_AUDIO_SHA=""
PREV_AUDIO_KEY=""
PREV_MANIFEST_OK=0

load_prev_manifest() {
  [[ -f "$MANIFEST_PATH" ]] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  local dump
  dump="$(python3 - "$MANIFEST_PATH" <<'PY' 2>/dev/null || true
import json
import sys

try:
    with open(sys.argv[1], "r", encoding="utf-8") as f:
        m = json.load(f)
except Exception:
    raise SystemExit(1)
if not isinstance(m, dict):
    raise SystemExit(1)
print("OK")
audio = m.get("audio")
if isinstance(audio, dict):
    print("A\t%s\t%s" % (audio.get("sha256", "") or "", audio.get("input_key", "") or ""))
for c in m.get("chunks") or []:
    if isinstance(c, dict):
        print(
            "C\t%s\t%s\t%s\t%s\t%s"
            % (
                c.get("index", ""),
                c.get("start_frame", ""),
                c.get("end_frame", ""),
                c.get("sha256", "") or "",
                c.get("input_key", "") or "",
            )
        )
PY
)"
  local kind f1 f2 f3 f4 f5
  while IFS=$'\t' read -r kind f1 f2 f3 f4 f5; do
    case "$kind" in
      OK) PREV_MANIFEST_OK=1 ;;
      A) PREV_AUDIO_SHA="$f1"; PREV_AUDIO_KEY="$f2" ;;
      C)
        if [[ -n "$f1" ]]; then
          PREV_CHUNK_START["$f1"]="$f2"
          PREV_CHUNK_END["$f1"]="$f3"
          PREV_CHUNK_SHA["$f1"]="$f4"
          PREV_CHUNK_KEY["$f1"]="$f5"
        fi
        ;;
    esac
  done <<< "$dump"
}
load_prev_manifest

echo "==> Distributed render: $(basename "$SCENE_FILE") (${WIDTH}x${HEIGHT} @ ${FPS}fps, ${DURATION} frames)"
echo "    Partitioning into $CHUNKS chunks (concurrency=$CONCURRENCY, resume=$RESUME, no_raw_disk=$NO_RAW_DISK) -> $OUT_DIR"
if [[ -n "$ASSET_ROOT" ]]; then
  echo "    Asset root   : $ASSET_ROOT"
fi

RENDER_START_MS="$(now_ms)"

# 1) Stereo WAV audio worker (resumable only when content key + WAV + sha match)
AUDIO_META="$CHUNKS_DIR/audio.meta"
AUDIO_STDERR_LOG="$CHUNKS_DIR/audio.stderr.log"
AUDIO_SHA_FILE="$CHUNKS_DIR/audio.sha256"
AUDIO_KEY_FILE="$CHUNKS_DIR/audio.key"
AUDIO_RESUMED=0

if (( RESUME == 1 )) && [[ -f "$WAV_PATH" ]]; then
  cur_wav_bytes="$(stat -c%s "$WAV_PATH")"
  resume_audio_sha=""
  resume_audio_key=""
  if (( PREV_MANIFEST_OK == 1 )); then
    resume_audio_sha="$PREV_AUDIO_SHA"
    resume_audio_key="$PREV_AUDIO_KEY"
  else
    if [[ -f "$AUDIO_SHA_FILE" ]]; then
      resume_audio_sha="$(cat "$AUDIO_SHA_FILE")"
    fi
    if [[ -f "$AUDIO_KEY_FILE" ]]; then
      resume_audio_key="$(cat "$AUDIO_KEY_FILE")"
    fi
  fi
  if (( cur_wav_bytes >= 44 )) && [[ -n "$resume_audio_sha" ]] && [[ "$resume_audio_key" == "$AUDIO_INPUT_KEY" ]]; then
    wav_riff="$(dd if="$WAV_PATH" bs=1 count=4 2>/dev/null || true)"
    wav_wave="$(dd if="$WAV_PATH" bs=1 skip=8 count=4 2>/dev/null || true)"
    cur_wav_sha="$(sha256_of "$WAV_PATH")"
    if [[ "$wav_riff" == "RIFF" && "$wav_wave" == "WAVE" && "$cur_wav_sha" == "$resume_audio_sha" ]]; then
      AUDIO_RESUMED=1
      audio_meta_line="$(printf '%s %s %s %s %s' "$cur_wav_bytes" "$cur_wav_sha" "0" "1" "$AUDIO_INPUT_KEY")"
      atomic_write "$AUDIO_META" "${audio_meta_line}"$'\n'
      atomic_write "$AUDIO_SHA_FILE" "${cur_wav_sha}"$'\n'
      atomic_write "$AUDIO_KEY_FILE" "${AUDIO_INPUT_KEY}"$'\n'
      echo "    [audio]    RESUMED (verified sha256=${cur_wav_sha:0:12}...)"
    fi
  fi
fi

AUDIO_PID=""
if (( AUDIO_RESUMED == 0 )); then
  (
    t0="$(now_ms)"
    tmp_file="${WAV_PATH}.tmp.${BASHPID:-$$}"
    rc=0
    "${BIN_ARGS[@]}" < <(printf 'RENDER audio\n'; cat "$SCENE_FILE") > "$tmp_file" 2> "$AUDIO_STDERR_LOG" || rc=$?
    if (( rc != 0 )); then
      echo "error: audio worker exited with code $rc (stderr log: $AUDIO_STDERR_LOG)" >&2
      if [[ -s "$AUDIO_STDERR_LOG" ]]; then
        echo "--- tail $AUDIO_STDERR_LOG ---" >&2
        tail -n 20 "$AUDIO_STDERR_LOG" >&2 || true
        echo "--- end $AUDIO_STDERR_LOG ---" >&2
      fi
      rm -f "$tmp_file"
      exit 1
    fi
    mv -f "$tmp_file" "$WAV_PATH"
    t1="$(now_ms)"
    dur_ms=$((t1 - t0))
    bytes="$(stat -c%s "$WAV_PATH")"
    sha="$(sha256_of "$WAV_PATH")"
    audio_meta_line="$(printf '%s %s %s %s %s' "$bytes" "$sha" "$dur_ms" "0" "$AUDIO_INPUT_KEY")"
    atomic_write "$AUDIO_META" "${audio_meta_line}"$'\n'
    atomic_write "$AUDIO_SHA_FILE" "${sha}"$'\n'
    atomic_write "$AUDIO_KEY_FILE" "${AUDIO_INPUT_KEY}"$'\n'
    echo "    [audio]    rendered ${bytes} B in ${dur_ms} ms (sha256=${sha:0:12}...)"
  ) &
  AUDIO_PID="$!"
fi

# 2) Partition 0..DURATION into CHUNKS disjoint ranges & schedule up to CONCURRENCY workers
base_chunk=$((DURATION / CHUNKS))
remainder=$((DURATION % CHUNKS))
cursor=0

CHUNK_FILES=()
CHUNK_STARTS=()
CHUNK_ENDS=()
CHUNK_METAS=()
ACTIVE_PIDS=()
FAILED=0

wait_for_slot() {
  while (( ${#ACTIVE_PIDS[@]} >= CONCURRENCY )); do
    local next_pids=()
    local freed=0
    for pid in "${ACTIVE_PIDS[@]}"; do
      if kill -0 "$pid" 2>/dev/null; then
        next_pids+=("$pid")
      else
        if ! wait "$pid"; then
          FAILED=1
        fi
        freed=1
      fi
    done
    ACTIVE_PIDS=("${next_pids[@]}")
    if (( freed == 0 )); then
      # Wait on the oldest active worker to avoid busy spinning
      local oldest="${ACTIVE_PIDS[0]}"
      ACTIVE_PIDS=("${ACTIVE_PIDS[@]:1}")
      if ! wait "$oldest"; then
        FAILED=1
      fi
    fi
  done
}

for (( i = 0; i < CHUNKS; i++ )); do
  size=$base_chunk
  if (( i < remainder )); then
    size=$((size + 1))
  fi
  fstart=$cursor
  fend=$((cursor + size))
  cursor=$fend

  chunk_file="$CHUNKS_DIR/chunk_$(printf '%03d' "$i")_${fstart}_${fend}.rgb24"
  chunk_meta="$CHUNKS_DIR/chunk_$(printf '%03d' "$i").meta"
  chunk_stderr_log="$CHUNKS_DIR/chunk_$(printf '%03d' "$i").stderr.log"
  expected_bytes=$((size * FRAME_BYTES))
  INPUT_KEY="$(hash_text "chunk-v1|${BIN_SHA}|${SCENE_SHA}|${ASSETS_SHA}|${OPTS_SHA}|${fstart}|${fend}")"

  CHUNK_FILES+=("$chunk_file")
  CHUNK_STARTS+=("$fstart")
  CHUNK_ENDS+=("$fend")
  CHUNK_METAS+=("$chunk_meta")

  # Check --resume cache validity: exact byte count + matching input_key for the
  # same index AND frame range + matching recorded SHA-256 of file contents.
  if (( RESUME == 1 )) && [[ -f "$chunk_file" ]]; then
    resume_key=""
    resume_sha=""
    if (( PREV_MANIFEST_OK == 1 )); then
      if [[ "${PREV_CHUNK_START[$i]:-}" == "$fstart" && "${PREV_CHUNK_END[$i]:-}" == "$fend" ]]; then
        resume_key="${PREV_CHUNK_KEY[$i]:-}"
        resume_sha="${PREV_CHUNK_SHA[$i]:-}"
      fi
    else
      if [[ -f "${chunk_file}.key" ]]; then
        resume_key="$(cat "${chunk_file}.key")"
      fi
      if [[ -f "${chunk_file}.sha256" ]]; then
        resume_sha="$(cat "${chunk_file}.sha256")"
      fi
    fi
    if [[ -n "$resume_sha" && "$resume_key" == "$INPUT_KEY" ]]; then
      cur_bytes="$(stat -c%s "$chunk_file")"
      if (( cur_bytes == expected_bytes )); then
        actual_sha="$(sha256_of "$chunk_file")"
        if [[ "$actual_sha" == "$resume_sha" ]]; then
          meta_line="$(printf '%d %d %d %d %d %s %d %d %s' \
            "$i" "$fstart" "$fend" "$size" "$cur_bytes" "$actual_sha" "0" "1" "$INPUT_KEY")"
          atomic_write "$chunk_meta" "${meta_line}"$'\n'
          atomic_write "${chunk_file}.sha256" "${actual_sha}"$'\n'
          atomic_write "${chunk_file}.key" "${INPUT_KEY}"$'\n'
          echo "    [chunk $(printf '%02d' "$i")] frames ${fstart}..${fend} (${size}f) RESUMED (sha256=${actual_sha:0:12}...)"
          continue
        fi
      fi
    fi
  fi

  if (( FAILED != 0 )); then
    break
  fi

  wait_for_slot
  if (( FAILED != 0 )); then
    break
  fi

  (
    t0="$(now_ms)"
    tmp_file="${chunk_file}.tmp.${BASHPID:-$$}"
    rc=0
    "${BIN_ARGS[@]}" < <(printf 'RENDER raw %d %d\n' "$fstart" "$fend"; cat "$SCENE_FILE") > "$tmp_file" 2> "$chunk_stderr_log" || rc=$?
    if (( rc != 0 )); then
      echo "error: chunk $i worker exited with code $rc (frames ${fstart}..${fend}, stderr log: $chunk_stderr_log)" >&2
      if [[ -s "$chunk_stderr_log" ]]; then
        echo "--- tail $chunk_stderr_log ---" >&2
        tail -n 20 "$chunk_stderr_log" >&2 || true
        echo "--- end $chunk_stderr_log ---" >&2
      fi
      rm -f "$tmp_file"
      exit 1
    fi
    actual_bytes="$(stat -c%s "$tmp_file")"
    if (( actual_bytes != expected_bytes )); then
      echo "error: chunk $i byte mismatch: got $actual_bytes, expected $expected_bytes (frames ${fstart}..${fend}, stderr log: $chunk_stderr_log)" >&2
      if [[ -s "$chunk_stderr_log" ]]; then
        echo "--- tail $chunk_stderr_log ---" >&2
        tail -n 20 "$chunk_stderr_log" >&2 || true
        echo "--- end $chunk_stderr_log ---" >&2
      fi
      rm -f "$tmp_file"
      exit 1
    fi
    sha="$(sha256_of "$tmp_file")"
    t1="$(now_ms)"
    dur_ms=$((t1 - t0))
    mv -f "$tmp_file" "$chunk_file"
    meta_line="$(printf '%d %d %d %d %d %s %d %d %s' \
      "$i" "$fstart" "$fend" "$size" "$actual_bytes" "$sha" "$dur_ms" "0" "$INPUT_KEY")"
    atomic_write "${chunk_file}.sha256" "${sha}"$'\n'
    atomic_write "${chunk_file}.key" "${INPUT_KEY}"$'\n'
    atomic_write "$chunk_meta" "${meta_line}"$'\n'
    echo "    [chunk $(printf '%02d' "$i")] frames ${fstart}..${fend} (${size}f) -> ${actual_bytes} B in ${dur_ms} ms (sha256=${sha:0:12}...)"
  ) &
  ACTIVE_PIDS+=("$!")
done

# Drain all remaining workers (subshells exit non-zero on worker failure)
for pid in "${ACTIVE_PIDS[@]}"; do
  if ! wait "$pid"; then
    FAILED=1
  fi
done
if [[ -n "$AUDIO_PID" ]]; then
  if ! wait "$AUDIO_PID"; then
    FAILED=1
  fi
fi

if (( FAILED != 0 )); then
  echo "error: one or more distributed render workers failed" >&2
  exit 1
fi

RENDER_END_MS="$(now_ms)"
RENDER_WALL_MS=$((RENDER_END_MS - RENDER_START_MS))

# 3) Verify stereo WAV header
ACTUAL_WAV_BYTES="$(stat -c%s "$WAV_PATH")"
if (( ACTUAL_WAV_BYTES < 44 )); then
  echo "error: WAV file too short ($ACTUAL_WAV_BYTES bytes < 44)" >&2
  exit 1
fi
WAV_RIFF="$(dd if="$WAV_PATH" bs=1 count=4 2>/dev/null || true)"
WAV_WAVE="$(dd if="$WAV_PATH" bs=1 skip=8 count=4 2>/dev/null || true)"
if [[ "$WAV_RIFF" != "RIFF" || "$WAV_WAVE" != "WAVE" ]]; then
  echo "error: invalid WAV header in $WAV_PATH (expected RIFF/WAVE, got '${WAV_RIFF}'/'${WAV_WAVE}')" >&2
  exit 1
fi

# 4) Stitch chunks in deterministic index order (preserving chunks/ for future --resume)
if (( NO_RAW_DISK == 1 )); then rm -f "$RAW_RGB"; fi
STITCH_START_MS="$(now_ms)"
EXPECTED_RGB_BYTES=$((DURATION * FRAME_BYTES))
MP4_BYTES=0
MP4_SHA256=""

if (( NO_RAW_DISK == 0 )); then
  cat "${CHUNK_FILES[@]}" > "$RAW_RGB"
  ACTUAL_RGB_BYTES="$(stat -c%s "$RAW_RGB")"
  if (( ACTUAL_RGB_BYTES != EXPECTED_RGB_BYTES )); then
    echo "error: stitched RGB24 mismatch: got $ACTUAL_RGB_BYTES bytes, expected $EXPECTED_RGB_BYTES bytes" >&2
    exit 1
  fi
  RGB_BYTES="$ACTUAL_RGB_BYTES"
  RGB_SHA256="$(sha256_of "$RAW_RGB")"

  if command -v ffmpeg >/dev/null 2>&1; then
    ffmpeg -nostdin -y -loglevel error \
      -f rawvideo -pixel_format rgb24 -video_size "${WIDTH}x${HEIGHT}" -framerate "$FPS" -i "$RAW_RGB" \
      -i "$WAV_PATH" \
      -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p \
      -c:a aac -b:a 192k -shortest -movflags +faststart \
      "$MP4_PATH"
    MP4_BYTES="$(stat -c%s "$MP4_PATH")"
    MP4_SHA256="$(sha256_of "$MP4_PATH")"
  else
    echo "note: ffmpeg not installed; skipping output.mp4 muxing" >&2
  fi
else
  # Stream chunk bytes directly into ffmpeg stdin while hashing/counting them.
  STREAM_STATS="$OUT_DIR/.rgb24-stream-stats"
  STREAM_PY="$OUT_DIR/.rgb24-stream-hash.py"
  rm -f "$STREAM_STATS"
  cat > "$STREAM_PY" <<'PY'
import hashlib
import sys

stats_path = sys.argv[1]
h = hashlib.sha256()
total = 0
inp = sys.stdin.buffer
out = sys.stdout.buffer
try:
    while True:
        chunk = inp.read(1 << 20)
        if not chunk:
            break
        h.update(chunk)
        total += len(chunk)
        out.write(chunk)
    out.flush()
except BrokenPipeError:
    pass
with open(stats_path, "w", encoding="utf-8") as f:
    f.write("%d %s\n" % (total, h.hexdigest()))
PY
  stream_rc=(0 0 0)
  if command -v ffmpeg >/dev/null 2>&1; then
    set +e
    cat "${CHUNK_FILES[@]}" | python3 "$STREAM_PY" "$STREAM_STATS" | ffmpeg -nostdin -y -loglevel error \
      -f rawvideo -pixel_format rgb24 -video_size "${WIDTH}x${HEIGHT}" -framerate "$FPS" -i pipe:0 \
      -i "$WAV_PATH" \
      -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p \
      -c:a aac -b:a 192k -shortest -movflags +faststart \
      "$MP4_PATH"
    stream_rc=("${PIPESTATUS[@]}")
    set -e
    if (( ${stream_rc[0]:-1} != 0 || ${stream_rc[1]:-1} != 0 || ${stream_rc[2]:-1} != 0 )); then
      echo "error: --no-raw-disk stream/mux pipeline failed (cat=${stream_rc[0]:-?} hash=${stream_rc[1]:-?} ffmpeg=${stream_rc[2]:-?})" >&2
      exit 1
    fi
    MP4_BYTES="$(stat -c%s "$MP4_PATH")"
    MP4_SHA256="$(sha256_of "$MP4_PATH")"
  else
    set +e
    cat "${CHUNK_FILES[@]}" | python3 "$STREAM_PY" "$STREAM_STATS" > /dev/null
    stream_rc=("${PIPESTATUS[@]}")
    set -e
    if (( ${stream_rc[0]:-1} != 0 || ${stream_rc[1]:-1} != 0 )); then
      echo "error: --no-raw-disk stream verification pipeline failed (cat=${stream_rc[0]:-?} hash=${stream_rc[1]:-?})" >&2
      exit 1
    fi
    echo "note: ffmpeg not installed; skipping output.mp4 muxing (streamed RGB24 verified)" >&2
  fi
  if [[ ! -f "$STREAM_STATS" ]]; then
    echo "error: --no-raw-disk hashing stage did not produce stream stats" >&2
    exit 1
  fi
  read -r RGB_BYTES RGB_SHA256 < "$STREAM_STATS"
  if (( RGB_BYTES != EXPECTED_RGB_BYTES )); then
    echo "error: streamed RGB24 mismatch: got $RGB_BYTES bytes, expected $EXPECTED_RGB_BYTES bytes" >&2
    exit 1
  fi
  rm -f "$STREAM_PY" "$STREAM_STATS"
fi

STITCH_END_MS="$(now_ms)"
STITCH_MUX_MS=$((STITCH_END_MS - STITCH_START_MS))
TOTAL_WALL_MS=$((STITCH_END_MS - TOTAL_START_MS))

# 5) Emit manifest.json with full per-chunk telemetry, content keys & SHA-256 hashes
python3 - \
  "$MANIFEST_PATH" "$SCENE_FILE" "$WIDTH" "$HEIGHT" "$FPS" "$DURATION" \
  "$CHUNKS" "$CONCURRENCY" "$RESUME" "$NO_RAW_DISK" "$CHUNKS_DIR" "$AUDIO_META" \
  "$RGB_BYTES" "$RGB_SHA256" \
  "$MP4_PATH" "$MP4_BYTES" "$MP4_SHA256" \
  "$RENDER_WALL_MS" "$STITCH_MUX_MS" "$TOTAL_WALL_MS" \
  "$SCENE_SHA" "$BIN_SHA" "$ASSETS_SHA" "$OPTS_SHA" <<'PY'
import json
import os
import sys
import time
from pathlib import Path

(
    manifest_path,
    scene_file,
    w, h, fps, dur,
    chunks_n, concurrency, resume_flag, no_raw_disk_flag, chunks_dir, audio_meta_path,
    rgb_bytes, rgb_sha,
    mp4_path, mp4_bytes, mp4_sha,
    render_wall_ms, stitch_mux_ms, total_wall_ms,
    scene_sha, bin_sha, assets_sha, opts_sha,
) = sys.argv[1:]

w, h, fps, dur = int(w), int(h), int(fps), int(dur)
chunks_n, concurrency = int(chunks_n), int(concurrency)
resume_flag, no_raw_disk = int(resume_flag), int(no_raw_disk_flag)
rgb_bytes, mp4_bytes = int(rgb_bytes), int(mp4_bytes)
render_wall_ms, stitch_mux_ms, total_wall_ms = int(render_wall_ms), int(stitch_mux_ms), int(total_wall_ms)

aud_parts = Path(audio_meta_path).read_text(encoding="utf-8").strip().split()
audio_info = {
    "file": "soundtrack.wav",
    "bytes": int(aud_parts[0]),
    "sha256": aud_parts[1],
    "duration_ms": int(aud_parts[2]),
    "resumed": aud_parts[3] == "1",
    "input_key": aud_parts[4] if len(aud_parts) > 4 else "",
}

chunk_records = []
sum_worker_ms = 0
chunks_resumed = 0
for i in range(chunks_n):
    meta_file = Path(chunks_dir) / f"chunk_{i:03d}.meta"
    parts = meta_file.read_text(encoding="utf-8").strip().split()
    idx, fstart, fend, frames, nbytes, sha, dms, res = (
        int(parts[0]),
        int(parts[1]),
        int(parts[2]),
        int(parts[3]),
        int(parts[4]),
        parts[5],
        int(parts[6]),
        parts[7] == "1",
    )
    input_key = parts[8] if len(parts) > 8 else ""
    sum_worker_ms += dms
    if res:
        chunks_resumed += 1
    chunk_records.append(
        {
            "index": idx,
            "start_frame": fstart,
            "end_frame": fend,
            "frames": frames,
            "file": f"chunks/chunk_{idx:03d}_{fstart}_{fend}.rgb24",
            "bytes": nbytes,
            "sha256": sha,
            "duration_ms": dms,
            "resumed": res,
            "input_key": input_key,
        }
    )

chunks_rendered = chunks_n - chunks_resumed
render_sec = max(0.001, render_wall_ms / 1000.0)
total_sec = max(0.001, total_wall_ms / 1000.0)
agg_fps = round(dur / render_sec, 2)
effective_fps = round(dur / total_sec, 2)
speedup = round(sum_worker_ms / max(1, render_wall_ms), 2) if sum_worker_ms > 0 else 1.0

manifest = {
    "schema": "remotion-rattle.distributed-manifest.v1",
    "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "scene": str(scene_file),
    "scene_sha256": scene_sha,
    "binary_sha256": bin_sha,
    "assets_sha256": assets_sha,
    "opts_sha256": opts_sha,
    "config": {
        "width": w,
        "height": h,
        "fps": fps,
        "duration_frames": dur,
    },
    "distribution": {
        "chunks": chunks_n,
        "concurrency": concurrency,
        "resume": bool(resume_flag),
        "chunks_rendered": chunks_rendered,
        "chunks_resumed": chunks_resumed,
    },
    "audio": audio_info,
    "chunks": chunk_records,
    "output": {
        "rgb24_file": None if no_raw_disk else "frames.rgb24",
        "rgb24_streamed": bool(no_raw_disk),
        "rgb24_bytes": rgb_bytes,
        "rgb24_sha256": rgb_sha,
        "mp4_file": "output.mp4" if mp4_bytes > 0 else None,
        "mp4_bytes": mp4_bytes,
        "mp4_sha256": mp4_sha or None,
    },
    "telemetry": {
        "render_wall_ms": render_wall_ms,
        "sum_worker_ms": sum_worker_ms,
        "stitch_mux_ms": stitch_mux_ms,
        "total_wall_ms": total_wall_ms,
        "render_fps": agg_fps,
        "effective_fps": effective_fps,
        "parallel_speedup": speedup,
    },
}

tmp_manifest = f"{manifest_path}.tmp.{os.getpid()}"
with open(tmp_manifest, "w", encoding="utf-8") as f:
    f.write(json.dumps(manifest, indent=2) + "\n")
os.replace(tmp_manifest, manifest_path)

print("==> Distributed Render Summary")
print(f"    Scene        : {scene_file} ({w}x{h} @ {fps}fps, {dur} frames)")
print(f"    Chunks       : {chunks_n} total ({chunks_rendered} rendered, {chunks_resumed} resumed, concurrency={concurrency})")
print(f"    Render Wall  : {render_wall_ms} ms (worker sum {sum_worker_ms} ms, speedup {speedup}x, {agg_fps} fps)")
print(f"    Stitch + Mux : {stitch_mux_ms} ms | Total Wall: {total_wall_ms} ms ({effective_fps} fps end-to-end)")
stream_note = "streamed" if no_raw_disk else "on-disk"
print(f"    RGB24 Stream : {rgb_bytes} B ({stream_note}, sha256={rgb_sha[:16]}...)")
if mp4_bytes > 0:
    print(f"    Output MP4   : {mp4_path} ({mp4_bytes} B, sha256={mp4_sha[:16]}...)")
print(f"    Manifest     : {manifest_path}")
PY
