#!/usr/bin/env bash
# Parallel multi-core render pipeline for remotion-rattle Scene Graph DSL (.rscene).
#
# Parses CONFIG <width> <height> <fps> <duration> from a .rscene file, ensures the
# default examples/assets/logo.ppm emblem asset exists, launches N native x86-64
# Rattle RGB24 frame workers concurrently with 1 stereo 44.1kHz WAV worker,
# verifies exact RGB24 byte count and RIFF/WAVE header, muxes H.264 + AAC MP4
# and animated GIF via ffmpeg, and exports a 2x2 contact sheet + keyframe PNGs.
#
# Usage:
#   ./scripts/render-scene.sh <scene.rscene> [OUT_DIR] [--jobs N] [--bin BINARY_PATH]
#     [--asset-root DIR] [--max-pixels N]

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
JOBS="${JOBS:-4}"
BIN="${BIN:-$ROOT_DIR/build/remotion-rattle}"
ASSET_ROOT="${ASSET_ROOT:-${REMOTION_ASSET_ROOT:-}}"
MAX_PIXELS="${MAX_PIXELS:-}"
POSITIONAL=()

while [[ $# -gt 0 ]]; do
  case "$1" in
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
    -h|--help)
      sed -n '2,12p' "$0"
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

if [[ ${#POSITIONAL[@]} -lt 1 ]]; then
  echo "error: missing required <scene.rscene> argument" >&2
  echo "usage: ./scripts/render-scene.sh <scene.rscene> [OUT_DIR] [--jobs N] [--asset-root DIR]" >&2
  exit 2
fi

SCENE_FILE="${POSITIONAL[0]}"
OUT_DIR="${POSITIONAL[1]:-${OUT_DIR:-$ROOT_DIR/build/render-scene}}"

if [[ ! -f "$SCENE_FILE" || ! -r "$SCENE_FILE" ]]; then
  echo "error: scene file not found or unreadable: $SCENE_FILE" >&2
  exit 1
fi

if [[ ! -x "$BIN" ]]; then
  echo "error: executable not found or not executable: $BIN" >&2
  echo "hint: run ./scripts/build-stage0.sh first" >&2
  exit 1
fi

if ! [[ "$JOBS" =~ ^[0-9]+$ ]] || (( 10#$JOBS < 1 )); then
  echo "error: --jobs must be a positive integer (got '$JOBS')" >&2
  exit 2
fi
JOBS=$((10#$JOBS))

if [[ -n "$MAX_PIXELS" ]]; then
  if ! [[ "$MAX_PIXELS" =~ ^[0-9]+$ ]] || (( 10#$MAX_PIXELS < 1 )); then
    echo "error: --max-pixels must be a positive integer (got '$MAX_PIXELS')" >&2
    exit 2
  fi
  MAX_PIXELS=$((10#$MAX_PIXELS))
fi

BIN_ARGS=("$BIN")
if [[ -n "$ASSET_ROOT" ]]; then
  BIN_ARGS+=(--asset-root "$ASSET_ROOT")
fi
if [[ -n "$MAX_PIXELS" ]]; then
  BIN_ARGS+=(--max-pixels "$MAX_PIXELS")
fi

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
      printf '%s\n' '{"level":"error","code":"ERR_INVALID_CONFIG","line":1,"col":1,"errno":0,"message":"CONFIG values must be positive integers"}' >&2
      exit 2
    fi
    WIDTH=$((10#$cfg_w))
    HEIGHT=$((10#$cfg_h))
    FPS=$((10#$cfg_fps))
    DURATION=$((10#$cfg_dur))
  else
    echo "error: malformed CONFIG line (expected: CONFIG <width> <height> <fps> <duration>): $CONFIG_LINE" >&2
    printf '%s\n' '{"level":"error","code":"ERR_INVALID_CONFIG","line":1,"col":1,"errno":0,"message":"malformed CONFIG line"}' >&2
    exit 2
  fi
fi

if (( JOBS > DURATION )); then
  JOBS="$DURATION"
fi

# Auto-generate crisp 128x128 gradient emblem PPM asset if missing so IMG directives work out of the box
LOGO_PPM="$ROOT_DIR/examples/assets/logo.ppm"
if [[ ! -f "$LOGO_PPM" ]]; then
  mkdir -p "$(dirname "$LOGO_PPM")"
  if command -v python3 >/dev/null 2>&1; then
    python3 - "$LOGO_PPM" <<'PY'
import math
import os
import sys

out_path = sys.argv[1]
size = 128

try:
    from PIL import Image, ImageDraw

    # Supersample 2x (256x256) and downsample with LANCZOS for crisp anti-aliased edges
    ss = size * 2
    img = Image.new("RGB", (ss, ss), (11, 14, 24))
    px = img.load()
    cx = ss / 2.0
    cy = ss / 2.0
    max_r = ss * 0.47

    for y in range(ss):
        for x in range(ss):
            dx = (x - cx) / max_r
            dy = (y - cy) / max_r
            dist = math.hypot(dx, dy)
            t = (x + y) / (2.0 * ss)
            # Smooth violet -> indigo -> cyan diagonal gradient
            r = int(round(124 * (1.0 - t) + 34 * t))
            g = int(round(58 * (1.0 - t) + 211 * t))
            b = int(round(237 * (1.0 - t) + 238 * t))
            # Subtle radial sheen toward top-left
            sheen = max(0.0, 1.0 - math.hypot((x - ss * 0.34) / (ss * 0.55), (y - ss * 0.28) / (ss * 0.55)))
            r = min(255, int(r + sheen * 46))
            g = min(255, int(g + sheen * 46))
            b = min(255, int(b + sheen * 32))
            if dist > 1.0:
                # Dark slate outer corner vignette
                fade = max(0.0, 1.0 - (dist - 1.0) * 6.0)
                r = int(11 * (1.0 - fade) + r * fade)
                g = int(14 * (1.0 - fade) + g * fade)
                b = int(24 * (1.0 - fade) + b * fade)
            px[x, y] = (r, g, b)

    draw = ImageDraw.Draw(img, "RGBA")
    # Crisp outer rounded-square accent frame
    pad = 14
    draw.rounded_rectangle(
        [pad, pad, ss - pad, ss - pad],
        radius=52,
        outline=(255, 255, 255, 195),
        width=6,
    )
    # Subtle inner glass ring
    ring_pad = 32
    draw.ellipse(
        [ring_pad, ring_pad, ss - ring_pad, ss - ring_pad],
        fill=(10, 14, 28, 72),
        outline=(34, 211, 238, 170),
        width=4,
    )
    # Centered geometric Remotion play triangle with soft drop shadow
    tri_shadow = [(104, 78), (104, 186), (190, 132)]
    tri_main = [(98, 72), (98, 180), (184, 126)]
    draw.polygon(tri_shadow, fill=(8, 10, 22, 125))
    draw.polygon(tri_main, fill=(248, 250, 255, 255))

    final_img = img.resize((size, size), Image.LANCZOS).convert("RGB")
    header = f"P6\n{size} {size}\n255\n".encode("ascii")
    with open(out_path, "wb") as f:
        f.write(header)
        f.write(final_img.tobytes())
except ImportError:
    # Pure Python stdlib P6 fallback
    buf = bytearray()
    cx = size / 2.0
    cy = size / 2.0
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2.0 * size)
            r = int(124 * (1.0 - t) + 34 * t)
            g = int(58 * (1.0 - t) + 211 * t)
            b = int(237 * (1.0 - t) + 238 * t)
            # Centered play triangle test
            if 48 <= x <= 92:
                half_h = (92 - x) * 0.62
                if abs(y - cy) <= half_h:
                    r, g, b = 248, 250, 255
            buf.extend((r, g, b))
    with open(out_path, "wb") as f:
        f.write(f"P6\n{size} {size}\n255\n".encode("ascii"))
        f.write(buf)
PY
    echo "==> Generated default 128x128 gradient emblem PPM: $LOGO_PPM ($(stat -c%s "$LOGO_PPM") bytes)"
  fi
fi

mkdir -p "$OUT_DIR/chunks" "$OUT_DIR/keyframes"
RAW_RGB="$OUT_DIR/frames.rgb24"
WAV_PATH="$OUT_DIR/soundtrack.wav"

echo "==> Parallel rendering scene '$(basename "$SCENE_FILE")': $DURATION frames (${WIDTH}x${HEIGHT} @ ${FPS}fps) with $JOBS video workers + 1 stereo audio worker"
if [[ -n "$ASSET_ROOT" ]]; then
  echo "    Asset root: $ASSET_ROOT"
fi

PIDS=()
CHUNK_FILES=()
STDERR_LOGS=()

# Launch native Rattle stereo WAV synthesis worker in parallel
AUDIO_STDERR_LOG="$OUT_DIR/chunks/audio.stderr.log"
STDERR_LOGS+=("$AUDIO_STDERR_LOG")
(
  rc=0
  "${BIN_ARGS[@]}" < <(printf 'RENDER audio\n'; cat "$SCENE_FILE") > "$WAV_PATH" 2> "$AUDIO_STDERR_LOG" || rc=$?
  if (( rc != 0 )); then
    echo "error: audio worker exited with code $rc (stderr log: $AUDIO_STDERR_LOG)" >&2
    exit 1
  fi
) &
PIDS+=($!)

# Partition 0..DURATION into JOBS disjoint chunks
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
  chunk_stderr_log="$OUT_DIR/chunks/worker_${i}.stderr.log"
  STDERR_LOGS+=("$chunk_stderr_log")
  CHUNK_FILES+=("$chunk_file")
  echo "    [worker $i] frames ${fstart}..${fend} -> $(basename "$chunk_file")"
  (
    rc=0
    "${BIN_ARGS[@]}" < <(printf 'RENDER raw %d %d\n' "$fstart" "$fend"; cat "$SCENE_FILE") > "$chunk_file" 2> "$chunk_stderr_log" || rc=$?
    if (( rc != 0 )); then
      echo "error: worker $i exited with code $rc (frames ${fstart}..${fend}, stderr log: $chunk_stderr_log)" >&2
      exit 1
    fi
  ) &
  PIDS+=($!)
done

FAILED=0
for pid in "${PIDS[@]}"; do
  if ! wait "$pid"; then
    FAILED=1
  fi
done

# Surface any native ELF stderr (NEVER swallow parser / path-escape diagnostics)
for log in "${STDERR_LOGS[@]}"; do
  if [[ -s "$log" ]]; then
    echo "--- stderr $log ---" >&2
    if (( FAILED != 0 )); then
      tail -n 40 "$log" >&2 || true
    else
      cat "$log" >&2 || true
    fi
  fi
done

if (( FAILED != 0 )); then
  echo "error: one or more native Rattle scene render workers failed" >&2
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

# Verify WAV header (RIFF ... WAVE) and minimum 44-byte RIFF/WAVE header
ACTUAL_WAV_BYTES=$(stat -c%s "$WAV_PATH")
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
echo "==> Verified stereo WAV soundtrack (RIFF/WAVE): $ACTUAL_WAV_BYTES bytes ($WAV_PATH)"

# Mux H.264 video + AAC stereo audio into MP4 and generate animated GIF via ffmpeg
if command -v ffmpeg >/dev/null 2>&1; then
  MP4_PATH="$OUT_DIR/scene.mp4"
  ffmpeg -nostdin -y -loglevel error \
    -f rawvideo -pixel_format rgb24 -video_size "${WIDTH}x${HEIGHT}" -framerate "$FPS" -i "$RAW_RGB" \
    -i "$WAV_PATH" \
    -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p \
    -c:a aac -b:a 192k -shortest -movflags +faststart \
    "$MP4_PATH"
  echo "==> Encoded MP4 (H.264 + AAC stereo): $MP4_PATH ($(stat -c%s "$MP4_PATH") bytes)"

  GIF_PATH="$OUT_DIR/scene.gif"
  ffmpeg -nostdin -y -loglevel error \
    -f rawvideo -pixel_format rgb24 -video_size "${WIDTH}x${HEIGHT}" -framerate "$FPS" -i "$RAW_RGB" \
    -vf "scale=480:-2:flags=lanczos,split[s0][s1];[s0]palettegen=max_colors=192:stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=3" \
    -loop 0 "$GIF_PATH"
  echo "==> Encoded animated GIF: $GIF_PATH ($(stat -c%s "$GIF_PATH") bytes)"
else
  echo "note: ffmpeg not installed; skipping MP4 muxing"
fi

# Extract keyframe PNGs and 2x2 contact sheet (plus PIL GIF fallback if ffmpeg missing)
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
    # Sample 6 evenly distributed keyframes across the composition
    fracs = [0.08, 0.25, 0.42, 0.60, 0.78, 0.92]
    seen = set()
    exported = 0
    for frac in fracs:
        idx = clamp_idx(int(round(frac * (duration - 1))))
        if idx in seen:
            continue
        seen.add(idx)
        fname = f"keyframe_{idx:03d}.png"
        read_frame(f, idx).save(os.path.join(keyframes_dir, fname))
        exported += 1

    # Build a crisp 2x2 contact sheet at (2*w)x(2*h)
    sheet_idxs = [
        clamp_idx(int(round(0.12 * (duration - 1)))),
        clamp_idx(int(round(0.38 * (duration - 1)))),
        clamp_idx(int(round(0.65 * (duration - 1)))),
        clamp_idx(int(round(0.88 * (duration - 1)))),
    ]
    sheet = Image.new("RGB", (w * 2, h * 2))
    sheet.paste(read_frame(f, sheet_idxs[0]), (0, 0))
    sheet.paste(read_frame(f, sheet_idxs[1]), (w, 0))
    sheet.paste(read_frame(f, sheet_idxs[2]), (0, h))
    sheet.paste(read_frame(f, sheet_idxs[3]), (w, h))
    sheet_path = os.path.join(out_dir, "contact_sheet.png")
    sheet.save(sheet_path)

    gif_path = os.path.join(out_dir, "scene.gif")
    if not os.path.exists(gif_path):
        gif_w = min(480, w)
        gif_h = max(2, int(round(h * (gif_w / w))) & ~1)
        pil_frames = [read_frame(f, idx).resize((gif_w, gif_h), Image.LANCZOS) for idx in range(duration)]
        pil_frames[0].save(
            gif_path,
            save_all=True,
            append_images=pil_frames[1:],
            duration=max(16, round(1000 / fps)),
            loop=0,
            optimize=False,
        )
        print(f"==> Encoded animated GIF via PIL: {gif_path} ({os.path.getsize(gif_path)} bytes)")

print(f"==> Exported {exported} keyframe PNGs into {keyframes_dir}")
print(f"==> Exported 2x2 contact sheet ({w * 2}x{h * 2}): {sheet_path}")
PY
fi

echo "==> Scene DSL render pipeline complete. Output directory: $OUT_DIR"
