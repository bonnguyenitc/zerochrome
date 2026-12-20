#!/usr/bin/env bash
# Isolated stage0 builder v3 for imgcodec_harness (exact start-item tail invalidation + 3-slot pool).
set -euo pipefail
RATTLE_DIR="/home/antigravity/rattle/rattle"
STAGE0="$RATTLE_DIR/reference/stage0/stage0.sh"
export ANTT="/home/antigravity/rattle/antt/target/release/antt"
export PATH="$(dirname "$ANTT"):$PATH"

WORK="/home/antigravity/build-cache/imgcodec_harness-work"
OUTPUT="/home/antigravity/remotion-rattle/build/p1/imgcodec_harness"
MANIFEST="/home/antigravity/remotion-rattle/build/p1/imgcodec_harness.manifest"
mkdir -p /home/antigravity/remotion-rattle/build/p1 "$WORK"

cat > "$MANIFEST.new" <<EOF
core /home/antigravity/rattle/rattle/library/core/src/lib.rt
std /home/antigravity/remotion-rattle/crates/stage0_std/src/lib.rt
remotion_core /home/antigravity/remotion-rattle/crates/remotion_core/src/lib.rt
remotion_animate /home/antigravity/remotion-rattle/crates/remotion_animate/src/lib.rt remotion_core
remotion_render /home/antigravity/remotion-rattle/crates/remotion_render/src/lib.rt remotion_core remotion_animate
remotion_media /home/antigravity/remotion-rattle/crates/remotion_media/src/lib.rt remotion_core remotion_animate remotion_render
remotion_imgcodec /home/antigravity/remotion-rattle/crates/remotion_imgcodec/src/lib.rt remotion_core remotion_animate
imgcodec_harness /home/antigravity/remotion-rattle/p1_harness/imgcodec/main.rt std remotion_core remotion_animate remotion_render remotion_media remotion_imgcodec
EOF
awk '{ n=$1; printf "%s %s", $1, $2; for (i=3;i<=NF;i++) if ($i != n) printf " %s", $i; printf "\n" }' "$MANIFEST.new" > "$MANIFEST.new.clean" && mv -f "$MANIFEST.new.clean" "$MANIFEST.new"
mv "$MANIFEST.new" "$MANIFEST"

if [ ! -f "$WORK/Crate_core" ]; then
  echo "seeding imgcodec_harness WORK from stage0-work..."
  cp -a /home/antigravity/remotion-rattle/build/stage0-work/. "$WORK/"
fi

export WORK
export JOBS=2
export JOB_MEMORY=4
export SKIPPED=""
export UNCOMPILED=""

SRC_HASH="$(
  {
    cat "$MANIFEST"
    find "/home/antigravity/remotion-rattle/crates/remotion_animate/src" "/home/antigravity/remotion-rattle/crates/remotion_core/src" "/home/antigravity/remotion-rattle/crates/remotion_imgcodec/src" "/home/antigravity/remotion-rattle/crates/remotion_media/src" "/home/antigravity/remotion-rattle/crates/remotion_render/src" "/home/antigravity/remotion-rattle/crates/stage0_std/src" "/home/antigravity/remotion-rattle/p1_harness/imgcodec" -name '*.rt' -type f | sort | while read -r f; do
      printf '%s\n' "$f"
      sha256sum "$f"
    done
  } | sha256sum | awk '{print $1}'
)"
STAMP_FILE="$WORK/.imgcodec_harness-sources-v3.sha256"

prune_unmanifested_and_tail() {
  local target="$1"
  shopt -s nullglob
  local name root deps
  local manifest_names=""
  local tail_names=""
  local invalidate=0
  local prev_crate=""
  local w_start=""

  while read -r name root deps || [[ -n "$name" ]]; do
    [[ -n "$name" ]] || continue
    manifest_names+="$name "
    if [[ "$name" == "$target" ]]; then
      invalidate=1
      if [[ -n "$prev_crate" && -f "$WORK/Crate_${prev_crate}" ]]; then
        w_start="$(head -c 200 "$WORK/Crate_${prev_crate}" | sed -En '1s/^[^=]*= \[\]; count = ([0-9]+).*/\1/p')"
      fi
    fi
    if (( invalidate == 1 )); then
      tail_names+="$name "
    fi
    if [[ -f "$WORK/Crate_${name}" ]]; then
      prev_crate="$name"
    fi
  done < "$MANIFEST"

  [[ -n "$w_start" ]] || w_start="0"
  local regex_crates="${tail_names// /|}"
  regex_crates="${regex_crates%|}"

  # 2. Remove Syntax .list and pieces for crates not in manifest
  local listf base cname
  for listf in "$WORK"/Syntax*_*.list; do
    [[ -e "$listf" ]] || continue
    base="$(basename "$listf" .list)"
    cname="${base#*_}"
    if [[ " $manifest_names " != *" $cname "* ]]; then
      rm -f "$listf"
      local arr=()
      arr=("$WORK/pieces/$cname".* "$WORK/Syntax"*"_$cname"* "$WORK/Crate_$cname"* "$WORK/Seen_$cname"* "$WORK/Part"*"_$cname"* "$WORK/Imported_$cname"*)
      rm -f "${arr[@]}"
      arr=("$WORK/src/Syntax"*"_$cname.antt" "$WORK/src/StepSyntax"*"_$cname.antt" "$WORK/src/Crate_$cname.antt" "$WORK/src/StepCrate_$cname.antt" "$WORK/src/Seen_$cname.antt" "$WORK/src/StepSeen_$cname.antt" "$WORK/src/Part"*"_$cname.antt" "$WORK/src/StepPart"*"_$cname.antt" "$WORK/src/Imported_$cname.antt" "$WORK/src/StepImported_$cname.antt")
      rm -f "${arr[@]}"
    fi
  done

  # 3. Invalidate crates from target onward
  local arr=()
  for cname in $tail_names; do
    arr=("$WORK/pieces/$cname".* "$WORK/Syntax"*"_$cname"* "$WORK/Part"*"_$cname"* "$WORK/Imported_$cname"* "$WORK/Crate_$cname"* "$WORK/Seen_$cname"*)
    rm -f "${arr[@]}"
    arr=("$WORK/src/Syntax"*"_$cname.antt" "$WORK/src/StepSyntax"*"_$cname.antt" "$WORK/src/Part"*"_$cname.antt" "$WORK/src/StepPart"*"_$cname.antt" "$WORK/src/Imported_$cname.antt" "$WORK/src/StepImported_$cname.antt" "$WORK/src/Crate_$cname.antt" "$WORK/src/StepCrate_$cname.antt" "$WORK/src/Seen_$cname.antt" "$WORK/src/StepSeen_$cname.antt")
    rm -f "${arr[@]}"
  done

  # 4. Global steps always regenerated
  arr=("$WORK/Every"* "$WORK/Ends"* "$WORK/BuiltIn"* "$WORK/Definers"* "$WORK/Main"* "$WORK/Whole"* "$WORK/Uncompiled"* "$WORK/uncompiled" "$WORK/Layout"* "$WORK/Statics"* "$WORK/Target"* "$WORK/Compiled"* "$WORK/stubs"* "$WORK/statics" "$WORK/made"* "$WORK/skipped"* "$WORK/errors")
  rm -f "${arr[@]}"
  arr=("$WORK/src/Every.antt" "$WORK/src/StepEvery.antt" "$WORK/src/StepEnds.antt" "$WORK/src/BuiltIn.antt" "$WORK/src/StepBuiltIn.antt" "$WORK/src/Definers.antt" "$WORK/src/StepDefiners.antt" "$WORK/src/StepMain.antt" "$WORK/src/Whole.antt" "$WORK/src/StepWhole.antt" "$WORK/src/StepUncompiled.antt" "$WORK/src/Layout.antt" "$WORK/src/StepLayout.antt" "$WORK/src/Statics.antt" "$WORK/src/StepStatics.antt" "$WORK/src/Target.antt" "$WORK/src/StepTarget.antt" "$WORK/src/Compiled.antt" "$WORK/src/StepCompiled.antt")
  rm -f "${arr[@]}"

  # 5. Delete Mir batches with id >= w_start OR straddling end_cut > w_start
  local mir_file id step_f end_cut
  for mir_file in "$WORK"/Mir[0-9]*; do
    [[ -e "$mir_file" ]] || continue
    base="$(basename "$mir_file")"
    id="${base#Mir}"
    id="${id%%.*}"
    [[ "$id" =~ ^[0-9]+$ ]] || continue
    if (( id >= w_start )); then
      rm -f "$WORK/Mir${id}" "$WORK/Mir${id}.log" "$WORK/Mir${id}.out" "$WORK/src/Mir${id}.antt" "$WORK/src/StepMir${id}.antt"
    else
      step_f="$WORK/src/StepMir${id}.antt"
      end_cut=""
      if [[ -f "$step_f" ]]; then
        end_cut="$(awk '/^value = translate_batch/ { e = $NF } END { if (e ~ /^[0-9]+$/) print e }' "$step_f")"
      fi
      if [[ -z "$end_cut" ]] || (( end_cut > w_start )); then
        rm -f "$WORK/Mir${id}" "$WORK/Mir${id}.log" "$WORK/Mir${id}.out" "$WORK/src/Mir${id}.antt" "$WORK/src/StepMir${id}.antt"
      fi
    fi
  done
  shopt -u nullglob

  # 6. Clean Lib.antt entries (keep cached Mir/StepMir entries whose files still exist; drop tail/global/missing)
  if [[ -f "$WORK/src/Lib.antt" ]]; then
    local line mod b modbase tailpart drop mn in_manifest mid
    while IFS= read -r line || [[ -n "$line" ]]; do
      case "$line" in
        "pub mod "*)
          mod="${line#pub mod }"
          b="$mod"
          case "$b" in Step*) b="${b#Step}" ;; esac
          drop=0
          case "$b" in
            Every|Ends|BuiltIn|Definers|Main|Whole|Uncompiled|Layout|Statics|Target|Compiled) drop=1 ;;
          esac
          case "$b" in
            Syntax*|Part*|Imported*|Crate*|Seen*)
              case "$b" in
                Syntax*) tailpart="${b#*_}" ;;
                Part*) tailpart="${b#*_}" ;;
                *) tailpart="${b#*_}" ;;
              esac
              in_manifest=0
              for mn in $manifest_names; do
                if [[ "$tailpart" == "$mn" ]]; then in_manifest=1; break; fi
              done
              if (( in_manifest == 0 )); then drop=1; fi
              if [[ " $tail_names " == *" $tailpart "* ]]; then drop=1; fi
              ;;
          esac
          case "$b" in
            Mir[0-9]*)
              mid="${b#Mir}"
              if [[ "$mod" == StepMir* ]]; then
                if [[ ! -f "$WORK/src/StepMir${mid}.antt" ]]; then drop=1; fi
              else
                if [[ ! -f "$WORK/src/Mir${mid}.antt" ]]; then drop=1; fi
              fi
              ;;
          esac
          if (( drop == 0 )); then printf '%s\n' "$line"; fi
          ;;
        *)
          printf '%s\n' "$line"
          ;;
      esac
    done < "$WORK/src/Lib.antt" > "$WORK/src/Lib.antt.clean"
    mv -f "$WORK/src/Lib.antt.clean" "$WORK/src/Lib.antt"
  fi
}


if [[ ! -f "$STAMP_FILE" ]] || [[ "$(cat "$STAMP_FILE")" != "$SRC_HASH" ]]; then
  prune_unmanifested_and_tail "remotion_imgcodec"
  printf '%s\n' "$SRC_HASH" > "$STAMP_FILE"
fi

bash /tmp/stage0_pool3.sh "$STAGE0" --unproved "$MANIFEST" "$OUTPUT"

FAIL=0
if [[ -f "$WORK/skipped" ]]; then
cr_skipped="$(grep -E " remotion_imgcodec::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "skipped in remotion_imgcodec:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
fi
if [[ -s "$WORK/uncompiled" ]]; then
  echo "error: stage0 left uncompiled functions:" >&2
  cat "$WORK/uncompiled" >&2
  FAIL=1
fi
if (( FAIL != 0 )); then
  rm -f "$OUTPUT"
  exit 1
fi
chmod +x "$OUTPUT"
echo "BUILD OK: $OUTPUT ($(stat -c%s "$OUTPUT") bytes) — 0 skipped in worker crates, 0 uncompiled overall."
