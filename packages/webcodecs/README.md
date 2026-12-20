# @remotion-rattle/webcodecs

Browser WebCodecs bridges pairing `@remotion-rattle/media-parser` with the
browser `VideoDecoder` / `VideoEncoder` APIs, plus a dependency-free EBML/WebM
muxer.

## API

- `canUseWebCodecs() -> boolean` — checks `VideoDecoder` + `VideoEncoder`.
- `extractFrames({ src: Uint8Array | ArrayBuffer | url, timestampsMs: number[] })
  -> Promise<{ frames: [{ timestampMs, actualTimestampMs, width, height, data:
  Uint8Array(RGBA) }], codec, width, height, sampleCount, decodedFrameCount,
  configUsed, requestedTimestampsMs }>`
  - Demuxes the MP4 with `demuxMp4Samples`, configures `VideoDecoder` with the
    `avc1.*` codec string + `avcC` description (`hardwareAcceleration:
    'prefer-software'`, falling back to `no-preference` / bare config),
    feeds `EncodedVideoChunk`s, flushes, maps requested timestamps to nearest
    decoded `VideoFrame`, draws to `OffscreenCanvas` → RGBA, closes all frames.
- `convertMedia({ frames: [{ data: RGBA bytes }], width, height, fps, videoCodec?,
  bitrate?, keyframeInterval? }) -> Promise<{ codec, codecId, container: 'webm',
  bytes: Uint8Array, chunks, width, height, fps, frameCount, probed }>`
  - Probes `VideoEncoder.isConfigSupported` (default candidates:
    `vp09.00.10.08`, `vp8`, `avc1.42001f`, `avc1.42E01E`), encodes raw RGBA
    frames (`new VideoFrame(bytes, { format: 'RGBA', codedWidth, codedHeight,
    timestamp, duration })`), and muxes VP9/VP8/AV1 chunks into a valid WebM
    (EBML header + Segment + Info + Tracks + Clusters of `SimpleBlock`s).
  - Resulting `.webm` is verified by `ffprobe`/`ffmpeg` in the player test
    suite (codec, dimensions, frame rate, exact decoded frame count).
- `muxWebM({ width, height, fps, codecId, chunks, durationMs }) -> Uint8Array`

Node unit tests verify `canUseWebCodecs() === false` and that both functions
reject with a clear error when WebCodecs is unavailable. Browser verification
runs in real Google Chrome (see `packages/player/test_player_p2.mjs`).
