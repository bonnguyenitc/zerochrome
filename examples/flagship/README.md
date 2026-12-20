# Flagship Showcases (`examples/flagship/`)

End-to-end showcase compositions and reproducible benchmark evidence exercising the full `remotion-rattle` stack (`-O3 --whole-program` 337 KB native ELF, Vulkan WGSL `--gpu`, Zero-Chromium Tailwind/Grid/SVG TSX, HarfBuzz/FreeType multi-script shaping, C/AVX2 180° motion blur & 8ms beat-locked audio reactivity, AI Video Director, and OpenTimelineIO v5):

| File | What it showcases | Quick reproduce command |
|---|---|---|
| `eleven_v3_p13.rscene` + `build_harfbuzz_sprites.py` | Full 18.0s (540f @ 720p) ElevenLabs v3 film — HarfBuzz Latin/Polish/Greek/Catalan/Arabic RTL/Japanese CJK sprites + live `PageArena` frosted-glass `BLUR` + 124 BPM stereo `SCORE` (`136.35 fps` pure `-O3`, `25.07 s` full MP4, `46.59 s` `--gpu`) | `python3 examples/flagship/build_harfbuzz_sprites.py && packages/cli/bin/remotion-rattle render examples/flagship/eleven_v3_p13.rscene out_o3.mp4 --o3 --concurrency 4 --asset-root examples/flagship` |
| `eleven_v3_4k.rscene` | Native 4K UHD (`3840×2160`) scaling of ElevenLabs v3 (`204.6 ms` `-O3`, `233.6 ms` `--gpu`) | `packages/cli/bin/remotion-rattle still examples/flagship/eleven_v3_4k.rscene out_4k.png --frame 285 --gpu --asset-root examples/flagship` |
| `eleven_v3_p13.otio` | OpenTimelineIO v5 export (`8` tracks, `74` video clips, `7` transitions, `1` audio track @ `30fps`) | `packages/cli/bin/remotion-rattle export-otio examples/flagship/eleven_v3_p13.rscene --out out.otio` |
| `ChromiumKillerShowcase.tsx` | Zero-Chromium Tailwind + 3-col CSS Grid + 6× `backdrop-blur` frosted glass + `<svg>` cubic Bézier & arc gauge (`16.35 s` on `337 KB -O3`, `41.68 s` on `--gpu`, `100.0/100 Grade A+`) | `packages/cli/bin/remotion-rattle render examples/flagship/ChromiumKillerShowcase.tsx out.mp4 --o3 --concurrency 4 --muted` |
| `BeatLockedShowcase.tsx` | Native `8.3 ms` C/AVX2 FFT + 123.8 BPM beat-locked Zero-Chromium TSX (`useAudioData`, `visualizeAudio`, `useAudioBands`, `useBeatImpulse`, `useSpringOnBeat`) | `packages/cli/bin/remotion-rattle render examples/flagship/BeatLockedShowcase.tsx out.mp4 --gpu` |
| `ImpossibleEngine1080p.tsx` | 3-act `1920×1080` Full-HD beat-locked showcase reel certified `100.0/100 (Grade A+)` by AI Video Director (`56.54 s` on `-O3`, `113.4 s` on `--gpu`) | `packages/cli/bin/remotion-rattle render examples/flagship/ImpossibleEngine1080p.tsx out_1080p.mp4 --comp ImpossibleEngine1080p --o3 --concurrency 4` |
| `director_self_heal/` | Closed-loop AI Video Director auto-healing proof (`60.0 D → 99.7 A+`, `+39.7` pts via 8 surgical `.rscene` patches) | `python3 tools/director/test_director.py` |
| `benchmarks/` | Machine-generated verified JSON telemetry from Strikes A, C, D, G, H, and I | — |
