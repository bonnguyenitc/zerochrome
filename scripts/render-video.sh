#!/usr/bin/env bash
# Parallel multi-core render pipeline for remotion-rattle (default 640x360 @ 30fps, 150f; unclamped via --props width/height/fps/duration).
#
# Launches N native x86-64 Rattle worker processes on disjoint raw RGB24 frame chunks
# concurrently with a stereo WAV synthesis process, verifies exact byte counts, muxes
# H.264 + AAC MP4 via ffmpeg, and exports an adaptive-size GIF, 2x2 contact sheet (up to 1280x720),
# and 7 keyframe PNGs.
#
# Usage:
#   ./scripts/render-video.sh [--props '{"title":"..."}'] [--jobs N]
#     [--asset-root DIR] [--max-pixels N] [BINARY_PATH] [OUT_DIR]

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROPS_JSON="${PROPS_JSON:-}"
JOBS="${JOBS:-4}"
ASSET_ROOT="${ASSET_ROOT:-${REMOTION_ASSET_ROOT:-}}"
MAX_PIXELS="${MAX_PIXELS:-}"
POSITIONAL=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --props)
      if [[ $# -lt 2 ]]; then
        echo "error: --props requires a JSON argument" >&2
        exit 2
      fi
      PROPS_JSON="$2"
      shift 2
      ;;
    --jobs|-j)
      if [[ $# -lt 2 ]]; then
        echo "error: --jobs requires a positive integer" >&2
        exit 2
      fi
      JOBS="$2"
      shift 2
      ;;
    --jobs=*)
      JOBS="${1#*=}"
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
    -h|--help)
      sed -n '2,11p' "$0"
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

BIN="${POSITIONAL[0]:-${BIN:-$ROOT_DIR/build/remotion-rattle}}"
OUT_DIR="${POSITIONAL[1]:-${OUT_DIR:-$ROOT_DIR/build/render}}"

WIDTH=640
HEIGHT=360
FPS=30
DURATION=150
SAMPLE_RATE=44100
CHANNELS=2

# Honor user-supplied @remotion props dimensions (no 640/360 clamps); defaults
# stay 640x360 @ 30fps, 150 frames when the props do not override them.
if [[ -n "$PROPS_JSON" ]] && command -v python3 >/dev/null 2>&1; then
  props_dims=""
  props_dims="$(python3 - "$PROPS_JSON" <<'PY' 2>/dev/null || true
import json
import sys

try:
    p = json.loads(sys.argv[1])
except Exception:
    raise SystemExit(0)
if not isinstance(p, dict):
    raise SystemExit(0)
vals = []
for key in ("width", "height", "fps", "duration"):
    v = p.get(key)
    if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
        vals.append(str(v))
    else:
        vals.append("")
print(" ".join(vals))
PY
)"
  if [[ -n "$props_dims" ]]; then
    read -r p_width p_height p_fps p_duration <<< "$props_dims" || true
    [[ -n "${p_width:-}" ]] && WIDTH="$p_width"
    [[ -n "${p_height:-}" ]] && HEIGHT="$p_height"
    [[ -n "${p_fps:-}" ]] && FPS="$p_fps"
    [[ -n "${p_duration:-}" ]] && DURATION="$p_duration"
  fi
fi

if ! [[ "$JOBS" =~ ^[0-9]+$ ]] || (( 10#$JOBS < 1 )); then
  echo "error: --jobs must be a positive integer (got '$JOBS')" >&2
  exit 2
fi
JOBS=$((10#$JOBS))
if (( JOBS > DURATION )); then
  JOBS="$DURATION"
fi

if [[ -n "$MAX_PIXELS" ]]; then
  if ! [[ "$MAX_PIXELS" =~ ^[0-9]+$ ]] || (( 10#$MAX_PIXELS < 1 )); then
    echo "error: --max-pixels must be a positive integer (got '$MAX_PIXELS')" >&2
    exit 2
  fi
  MAX_PIXELS=$((10#$MAX_PIXELS))
fi

if [[ ! -x "$BIN" ]]; then
  echo "error: executable not found or not executable: $BIN" >&2
  echo "hint: run ./scripts/build-stage0.sh first" >&2
  exit 1
fi

BIN_ARGS=("$BIN")
if [[ -n "$ASSET_ROOT" ]]; then
  BIN_ARGS+=(--asset-root "$ASSET_ROOT")
fi
if [[ -n "$MAX_PIXELS" ]]; then
  BIN_ARGS+=(--max-pixels "$MAX_PIXELS")
fi

mkdir -p "$OUT_DIR/chunks" "$OUT_DIR/keyframes"
RAW_RGB="$OUT_DIR/frames.rgb24"
WAV_PATH="$OUT_DIR/soundtrack.wav"

build_request_json() {
  local mode="$1"
  local fstart="$2"
  local fend="$3"
  if [[ -z "$PROPS_JSON" ]]; then
    printf '{"mode":"%s","frame_start":%d,"frame_end":%d}\n' "$mode" "$fstart" "$fend"
  elif command -v python3 >/dev/null 2>&1; then
    python3 - "$PROPS_JSON" "$mode" "$fstart" "$fend" <<'PY'
import json, sys
base = json.loads(sys.argv[1]) if sys.argv[1].strip() else {}
if not isinstance(base, dict):
    raise SystemExit("error: --props must be a JSON object")
base["mode"] = sys.argv[2]
base["frame_start"] = int(sys.argv[3])
base["frame_end"] = int(sys.argv[4])
print(json.dumps(base, separators=(",", ":")))
PY
  else
    local trimmed="${PROPS_JSON%\}}"
    printf '%s,"mode":"%s","frame_start":%d,"frame_end":%d}\n' "$trimmed" "$mode" "$fstart" "$fend"
  fi
}

echo "==> Parallel rendering $DURATION frames (${WIDTH}x${HEIGHT} @ ${FPS}fps) with $JOBS video workers + 1 stereo audio worker"
if [[ -n "$PROPS_JSON" ]]; then
  echo "    inputProps: $PROPS_JSON"
fi

PIDS=()
CHUNK_FILES=()

# Launch stereo 44.1 kHz WAV synthesis worker in parallel
AUDIO_REQ="$(build_request_json "audio" 0 "$DURATION")"
(printf '%s' "$AUDIO_REQ" | "${BIN_ARGS[@]}" > "$WAV_PATH") &
PIDS+=($!)

# Partition 0..DURATION into JOBS disjoint chunks (e.g., 4 workers -> 0..38, 38..75, 75..112, 112..150)
base_chunk=$((DURATION / JOBS))
remainder=$((DURATION % JOBS))
cursor=0

for (( i = 0; i < JOBS; i++ )); do
  size=$base_chunk
  if (( i < remainder )); then
    size=$((size + 1))
  fi
  fstart=$cursor
  fend=$((cursor + size))
  cursor=$fend

  chunk_file="$OUT_DIR/chunks/chunk_${i}_${fstart}_${fend}.rgb24"
  CHUNK_FILES+=("$chunk_file")
  req_json="$(build_request_json "raw" "$fstart" "$fend")"
  echo "    [worker $i] frames ${fstart}..${fend} -> $(basename "$chunk_file")"
  (printf '%s' "$req_json" | "${BIN_ARGS[@]}" > "$chunk_file") &
  PIDS+=($!)
done

FAILED=0
for pid in "${PIDS[@]}"; do
  if ! wait "$pid"; then
    FAILED=1
  fi
done
if (( FAILED != 0 )); then
  echo "error: one or more native Rattle render workers failed" >&2
  exit 1
fi

# Stitch raw RGB24 frame chunks in deterministic order
cat "${CHUNK_FILES[@]}" > "$RAW_RGB"
rm -f "${CHUNK_FILES[@]}"

EXPECTED_RGB_BYTES=$((DURATION * WIDTH * HEIGHT * 3))
ACTUAL_RGB_BYTES=$(stat -c%s "$RAW_RGB")
if (( ACTUAL_RGB_BYTES != EXPECTED_RGB_BYTES )); then
  echo "error: RGB24 stream size mismatch: got $ACTUAL_RGB_BYTES bytes, expected $EXPECTED_RGB_BYTES bytes" >&2
  exit 1
fi
echo "==> Verified stitched RGB24 stream: $ACTUAL_RGB_BYTES bytes ($DURATION exact ${WIDTH}x${HEIGHT} frames)"

EXPECTED_WAV_BYTES=$((44 + DURATION * (SAMPLE_RATE / FPS) * CHANNELS * 2))
EXPECTED_WAV_BYTES_ALT=$((44 + (DURATION * SAMPLE_RATE / FPS) * CHANNELS * 2))
ACTUAL_WAV_BYTES=$(stat -c%s "$WAV_PATH")
if (( ACTUAL_WAV_BYTES != EXPECTED_WAV_BYTES && ACTUAL_WAV_BYTES != EXPECTED_WAV_BYTES_ALT )); then
  echo "error: WAV file size mismatch: got $ACTUAL_WAV_BYTES bytes, expected $EXPECTED_WAV_BYTES bytes" >&2
  exit 1
fi
echo "==> Verified stereo 44.1kHz WAV soundtrack: $ACTUAL_WAV_BYTES bytes ($WAV_PATH)"

# Mux H.264 video + AAC stereo audio into MP4 and generate crisp 480x270 animated GIF via ffmpeg
if command -v ffmpeg >/dev/null 2>&1; then
  MP4_PATH="$OUT_DIR/remotion-rattle.mp4"
  ffmpeg -nostdin -y -loglevel error \
    -f rawvideo -pixel_format rgb24 -video_size "${WIDTH}x${HEIGHT}" -framerate "$FPS" -i "$RAW_RGB" \
    -i "$WAV_PATH" \
    -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p \
    -c:a aac -b:a 192k -shortest -movflags +faststart \
    "$MP4_PATH"
  echo "==> Encoded MP4 (H.264 + AAC stereo): $MP4_PATH ($(stat -c%s "$MP4_PATH") bytes)"

  GIF_PATH="$OUT_DIR/remotion-rattle.gif"
  ffmpeg -nostdin -y -loglevel error \
    -f rawvideo -pixel_format rgb24 -video_size "${WIDTH}x${HEIGHT}" -framerate "$FPS" -i "$RAW_RGB" \
    -vf "scale=480:-2:flags=lanczos,split[s0][s1];[s0]palettegen=max_colors=192:stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=3" \
    -loop 0 "$GIF_PATH"
  echo "==> Encoded animated GIF: $GIF_PATH ($(stat -c%s "$GIF_PATH") bytes)"
else
  echo "note: ffmpeg not installed; skipping MP4 muxing"
fi

# Extract 7 keyframe PNGs and 2x2 1280x720 contact sheet (and fallback GIF if ffmpeg missing)
if command -v python3 >/dev/null 2>&1; then
  python3 - "$RAW_RGB" "$OUT_DIR" "$WIDTH" "$HEIGHT" "$FPS" "$DURATION" <<'PY'
import os
import sys

raw_path, out_dir, w, h, fps, duration = (
    sys.argv[1],
    sys.argv[2],
    int(sys.argv[3]),
    int(sys.argv[4]),
    int(sys.argv[5]),
    int(sys.argv[6]),
)

try:
    from PIL import Image
except ImportError:
    print("note: python3 PIL not installed; skipping keyframe PNGs and contact sheet")
    sys.exit(0)

frame_bytes = w * h * 3
keyframes_dir = os.path.join(out_dir, "keyframes")

def clamp_idx(f):
    return max(0, min(duration - 1, f))

def read_frame(f, idx):
    idx = clamp_idx(idx)
    f.seek(idx * frame_bytes)
    data = f.read(frame_bytes)
    if len(data) != frame_bytes:
        raise ValueError(f"Short read for frame {idx}")
    return Image.frombytes("RGB", (w, h), data)

with open(raw_path, "rb") as f:
    keyframe_specs = [
        (18, "keyframe_018_hero.png"),
        (38, "keyframe_038_slide_transition.png"),
        (56, "keyframe_056_animate_flex.png"),
        (76, "keyframe_076_wipe_transition.png"),
        (94, "keyframe_094_vectors_blend.png"),
        (114, "keyframe_114_iris_transition.png"),
        (134, "keyframe_134_verified_outro.png"),
    ]
    for idx, fname in keyframe_specs:
        read_frame(f, idx).save(os.path.join(keyframes_dir, fname))

    # Build a crisp 2x2 contact sheet at (2*w)x(2*h) from the 4 main scenes
    sheet = Image.new("RGB", (w * 2, h * 2))
    sheet.paste(read_frame(f, 20), (0, 0))
    sheet.paste(read_frame(f, 56), (w, 0))
    sheet.paste(read_frame(f, 94), (0, h))
    sheet.paste(read_frame(f, 134), (w, h))
    sheet_path = os.path.join(out_dir, "contact_sheet.png")
    sheet.save(sheet_path)

    gif_path = os.path.join(out_dir, "remotion-rattle.gif")
    if not os.path.exists(gif_path):
        gif_w = min(480, w)
        gif_h = max(2, int(round(h * (gif_w / w))) & ~1)
        pil_frames = [read_frame(f, idx).resize((gif_w, gif_h), Image.LANCZOS) for idx in range(duration)]
        pil_frames[0].save(
            gif_path,
            save_all=True,
            append_images=pil_frames[1:],
            duration=round(1000 / fps),
            loop=0,
            optimize=False,
        )
        print(f"==> Encoded {gif_w}x{gif_h} GIF via PIL: {gif_path} ({os.path.getsize(gif_path)} bytes)")

print(f"==> Exported {len(keyframe_specs)} keyframe PNGs into {keyframes_dir}")
print(f"==> Exported 2x2 contact sheet ({w * 2}x{h * 2}): {sheet_path}")
PY
fi

echo "==> Render pipeline complete. Output directory: $OUT_DIR"
