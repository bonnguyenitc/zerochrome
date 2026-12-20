#!/usr/bin/env bash
set -euo pipefail
RATTLE_DIR="/home/antigravity/rattle/rattle"
STAGE0="$RATTLE_DIR/reference/stage0/stage0.sh"
export ANTT="/home/antigravity/rattle/antt/target/release/antt"
export PATH="$(dirname "$ANTT"):$PATH"
WORK="/home/antigravity/build-cache/unified_p1_harness-work"
OUTPUT="/home/antigravity/remotion-rattle/build/p1/unified_p1_harness"
MANIFEST="/home/antigravity/remotion-rattle/build/p1/unified_p1_harness.manifest"
mkdir -p /home/antigravity/remotion-rattle/build/p1 "$WORK"

cat > "$MANIFEST.new" <<EOF
core /home/antigravity/rattle/rattle/library/core/src/lib.rt
std /home/antigravity/remotion-rattle/crates/stage0_std/src/lib.rt
remotion_core /home/antigravity/remotion-rattle/crates/remotion_core/src/lib.rt
remotion_animate /home/antigravity/remotion-rattle/crates/remotion_animate/src/lib.rt remotion_core
remotion_math4 /home/antigravity/remotion-rattle/crates/remotion_math4/src/lib.rt remotion_core remotion_animate
remotion_paths2 /home/antigravity/remotion-rattle/crates/remotion_paths2/src/lib.rt remotion_core remotion_animate
remotion_rgba2 /home/antigravity/remotion-rattle/crates/remotion_rgba2/src/lib.rt remotion_core remotion_animate
remotion_dsp4 /home/antigravity/remotion-rattle/crates/remotion_dsp4/src/lib.rt remotion_core remotion_animate
remotion_imgcodec /home/antigravity/remotion-rattle/crates/remotion_imgcodec/src/lib.rt remotion_core remotion_animate
remotion_img2 /home/antigravity/remotion-rattle/crates/remotion_img2/src/lib.rt remotion_core remotion_animate
remotion_fonts /home/antigravity/remotion-rattle/crates/remotion_fonts/src/lib.rt remotion_core remotion_animate
remotion_layout /home/antigravity/remotion-rattle/crates/remotion_layout/src/lib.rt remotion_core remotion_animate
remotion_3d_v2 /home/antigravity/remotion-rattle/crates/remotion_3d_v2/src/lib.rt remotion_core remotion_animate
unified_p1_harness /home/antigravity/remotion-rattle/p1_harness/unified_suite/main.rt std remotion_core remotion_animate remotion_math4 remotion_paths2 remotion_rgba2 remotion_dsp4 remotion_imgcodec remotion_img2 remotion_fonts remotion_layout remotion_3d_v2
EOF
mv "$MANIFEST.new" "$MANIFEST"

if [ ! -f "$WORK/Crate_core" ]; then
  echo "seeding unified WORK from stage0-work..."
  cp -a /home/antigravity/remotion-rattle/build/stage0-work/. "$WORK/"
fi
export WORK JOBS=2 JOB_MEMORY=4 SKIPPED="" UNCOMPILED=""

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


LIB_HASH="$(find "/home/antigravity/remotion-rattle/crates/remotion_math4/src" "/home/antigravity/remotion-rattle/crates/remotion_paths2/src" "/home/antigravity/remotion-rattle/crates/remotion_rgba2/src" "/home/antigravity/remotion-rattle/crates/remotion_dsp4/src" "/home/antigravity/remotion-rattle/crates/remotion_imgcodec/src" "/home/antigravity/remotion-rattle/crates/remotion_img2/src" "/home/antigravity/remotion-rattle/crates/remotion_fonts/src" "/home/antigravity/remotion-rattle/crates/remotion_layout/src" "/home/antigravity/remotion-rattle/crates/remotion_3d_v2/src" -name '*.rt' -type f | sort | while read -r f; do sha256sum "$f"; done | sha256sum | awk '{print $1}')"
HAR_HASH="$(sha256sum /home/antigravity/remotion-rattle/p1_harness/unified_suite/*.rt | sha256sum | awk '{print $1}')"
LIB_STAMP="$WORK/.unified-libs.hash"
HAR_STAMP="$WORK/.unified-harness.hash"

if [[ ! -f "$LIB_STAMP" ]] || [[ "$(cat "$LIB_STAMP")" != "$LIB_HASH" ]]; then
  echo "Library sources changed -> invalidating 9-crate tail from remotion_math4..."
  prune_unmanifested_and_tail "remotion_math4"
  printf '%s\n' "$LIB_HASH" > "$LIB_STAMP"
  printf '%s\n' "$HAR_HASH" > "$HAR_STAMP"
elif [[ ! -f "$HAR_STAMP" ]] || [[ "$(cat "$HAR_STAMP")" != "$HAR_HASH" ]]; then
  echo "Only harness changed -> invalidating ONLY unified_p1_harness (preserving all 9 library crate MIR caches)..."
  prune_unmanifested_and_tail "unified_p1_harness"
  printf '%s\n' "$HAR_HASH" > "$HAR_STAMP"
fi

# Invoke stage0 ONCE (no blind retry on compile errors)
bash /tmp/stage0_pool3.sh "$STAGE0" --unproved "$MANIFEST" "$OUTPUT"

FAIL=0
if [[ -f "$WORK/skipped" ]]; then
cr_skipped="$(grep -E " remotion_math4::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_math4:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
cr_skipped="$(grep -E " remotion_paths2::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_paths2:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
cr_skipped="$(grep -E " remotion_rgba2::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_rgba2:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
cr_skipped="$(grep -E " remotion_dsp4::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_dsp4:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
cr_skipped="$(grep -E " remotion_imgcodec::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_imgcodec:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
cr_skipped="$(grep -E " remotion_img2::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_img2:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
cr_skipped="$(grep -E " remotion_fonts::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_fonts:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
cr_skipped="$(grep -E " remotion_layout::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_layout:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
cr_skipped="$(grep -E " remotion_3d_v2::" "$WORK/skipped" || true)"
if [[ -n "$cr_skipped" ]]; then echo "SKIPPED IN remotion_3d_v2:" >&2; printf '%s\n' "$cr_skipped" >&2; FAIL=1; fi
fi
if [[ -s "$WORK/uncompiled" ]]; then
  echo "error: uncompiled functions remain:" >&2
  cat "$WORK/uncompiled" >&2
  FAIL=1
fi
if (( FAIL != 0 )); then
  rm -f "$OUTPUT"
  exit 1
fi
chmod +x "$OUTPUT"

set +e
R1=$(bash -c "ulimit -s 8192; exec $OUTPUT")
RC1=$?
R2=$(bash -c "ulimit -s 8192; exec $OUTPUT")
RC2=$?
set -e
echo "RUN1 (rc=$RC1): $R1"
echo "RUN2 (rc=$RC2): $R2"
if [[ "$RC1" -ne 0 || "$RC2" -ne 0 || "$R1" != "$R2" || "$R1" != UNIFIED:* ]]; then
  echo "unified determinism or self-check failed: $R1" >&2
  rm -f "$OUTPUT"
  exit 1
fi
echo "UNIFIED BUILD & SELF-CHECK OK: $OUTPUT ($(stat -c%s "$OUTPUT") bytes) — 0 skipped in all 9 crates, 0 uncompiled overall."
