# @remotion-rattle/media-parser

Pure ESM container parser for **MP4/MOV (ISOBMFF)** and **WebM/Matroska (EBML)**
plus a real MP4 sample demuxer (`demuxMp4Samples`) compatible with WebCodecs
`VideoDecoder`. Runs in Node and browsers; no dependencies.

## API

- `parseMedia(bytes: Uint8Array | ArrayBuffer) -> Promise<MediaMetadata>`
  - MP4: parses `ftyp`/`moov` → `mvhd`, `trak`/`tkhd` (16.16 dims + rotation
    matrix), `mdia`/`mdhd`, `hdlr`, `stbl` → `stsd` (`avc1`/`avc3`/`hvc1`/`hev1`/
    `vp09`/`av01`/`mp4a` sample entries + `avcC`/`hvcC`/`vpcC`/`av1C`/`esds`),
    `stts` (sample counts/deltas → fps + duration), `stsz`, `stsc`+`stco`/`co64`,
    `stss` (keyframes), `ctts` (composition offsets).
  - WebM: EBML VINT reader → `DocType`, `Info` (`TimecodeScale`, `Duration`),
    `Tracks` (`CodecID`, `DefaultDuration`, `PixelWidth/Height`, audio fields),
    Cluster scan for block/frame counts & first/last timestamps.
  - Returns `{ container, videoCodec, audioCodec, width, height, fps,
    fpsNumerator, fpsDenominator, durationInSeconds, numberOfFrames, rotation,
    tracks, videoTrackId, audioTrackId, byteLength, mathBackend }`.
- `demuxMp4Samples(bytes, trackId?) -> { codecString, description, timescale,
  width, height, samples: [{ index, offset, size, dts, pts, duration, isKey,
  data }], info }` — `description` is the `avcC`/`hvcC`/`av1C` config payload to
  pass to `VideoDecoder.configure({ description })`, `data` is the
  length-prefixed AVCC/HVCC sample payload for `EncodedVideoChunk`.
- `bindCoreMath(wasmExports, memory)` / `unbindCoreMath()` — route duration and
  fps math through the compiled WASM engine (`stts_total_delta`,
  `rational_fps_q16`); `mathBackend` in returned metadata reports `'wasm'` vs `'js'`.

Cross-checked against `ffprobe` in `packages/player/test_player_p2.mjs` on real
ffmpeg-generated H.264/AAC MP4 and VP9 WebM assets (dimensions, rational fps,
frame count, duration within 0.01s, demuxed keyframes and sample durations).
