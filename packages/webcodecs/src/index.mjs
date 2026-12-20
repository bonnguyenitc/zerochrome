// @remotion-rattle/webcodecs
//
// Browser bridges pairing @remotion-rattle/media-parser with the WebCodecs
// API (VideoDecoder / VideoEncoder), plus a minimal EBML/WebM muxer so
// encoded VP9/VP8 chunks produce a real .webm file verifiable by ffprobe and
// ffmpeg.

import { parseMedia, demuxMp4Samples } from '../../media-parser/src/index.mjs';

export function canUseWebCodecs() {
  return (
    typeof globalThis !== 'undefined' &&
    typeof globalThis.VideoDecoder !== 'undefined' &&
    typeof globalThis.VideoEncoder !== 'undefined'
  );
}

function toBytes(source) {
  if (source instanceof Uint8Array) return source;
  if (source instanceof ArrayBuffer) return new Uint8Array(source);
  if (ArrayBuffer.isView(source)) return new Uint8Array(source.buffer, source.byteOffset, source.byteLength);
  throw new TypeError('expected Uint8Array | ArrayBuffer');
}

// ---------------------------------------------------------------------------
// extractFrames: MP4 bytes -> media-parser demux -> VideoDecoder -> RGBA
// ---------------------------------------------------------------------------
export async function extractFrames({ src, timestampsMs, container = 'mp4' }) {
  if (!canUseWebCodecs()) {
    throw new Error('WebCodecs is not available in this environment (VideoDecoder/VideoEncoder missing)');
  }
  let bytes;
  if (typeof src === 'string') {
    const res = await fetch(src);
    if (!res.ok) throw new Error(`extractFrames: fetch ${src} failed (${res.status})`);
    bytes = new Uint8Array(await res.arrayBuffer());
  } else {
    bytes = toBytes(src);
  }
  const meta = await parseMedia(bytes);
  if (meta.container !== 'mp4') {
    throw new Error(`extractFrames: expected mp4 container, got ${meta.container}`);
  }
  const demux = demuxMp4Samples(bytes, meta.videoTrackId);
  if (!demux.samples.length) throw new Error('extractFrames: no video samples');

  const baseConfig = {
    codec: demux.codecString,
    codedWidth: demux.width,
    codedHeight: demux.height,
    hardwareAcceleration: 'prefer-software',
    optimizeForLatency: true,
  };
  if (demux.description) baseConfig.description = demux.description;

  const bare = { codec: demux.codecString, codedWidth: demux.width, codedHeight: demux.height };
  if (demux.description) bare.description = demux.description;
  const candidates = [
    { ...baseConfig, hardwareAcceleration: 'prefer-software' },
    { ...baseConfig, hardwareAcceleration: 'no-preference' },
    bare,
  ];
  const tried = [];
  let chosenConfig = null;
  for (const probe of candidates) {
    try {
      const support = await VideoDecoder.isConfigSupported(probe);
      tried.push({ codec: probe.codec, supported: !!support.supported });
      if (support.supported) {
        chosenConfig = probe;
        break;
      }
    } catch (e) {
      tried.push({ codec: probe.codec, supported: false, error: String(e) });
    }
  }
  if (!chosenConfig) {
    throw new Error(`extractFrames: no supported VideoDecoder config for codec ${demux.codecString}`);
  }

  const decoded = [];
  let decodeError = null;
  const decoder = new VideoDecoder({
    output: (frame) => decoded.push(frame),
    error: (e) => {
      decodeError = e;
    },
  });
  decoder.configure(chosenConfig);
  try {
    for (const s of demux.samples) {
      const chunk = new EncodedVideoChunk({
        type: s.isKey ? 'key' : 'delta',
        timestamp: Math.round((s.pts * 1e6) / demux.timescale),
        duration: Math.round((s.duration * 1e6) / demux.timescale),
        data: s.data,
      });
      decoder.decode(chunk);
    }
    await decoder.flush();
  } finally {
    if (decoder.state !== 'closed') decoder.close();
  }
  if (decodeError) throw decodeError;
  if (decoded.length === 0) throw new Error('extractFrames: decoder produced no frames');

  const width = demux.width;
  const height = demux.height;
  const canvas = new OffscreenCanvas(width, height);
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  const requested = timestampsMs ?? [0];
  const frames = [];
  try {
    for (const tsMs of requested) {
      let best = decoded[0];
      let bestDiff = Infinity;
      for (const f of decoded) {
        const diff = Math.abs(f.timestamp / 1000 - tsMs);
        if (diff < bestDiff) {
          bestDiff = diff;
          best = f;
        }
      }
      ctx.drawImage(best, 0, 0, width, height);
      const img = ctx.getImageData(0, 0, width, height);
      frames.push({
        timestampMs: tsMs,
        actualTimestampMs: best.timestamp / 1000,
        width,
        height,
        data: new Uint8Array(img.data),
      });
    }
  } finally {
    for (const f of decoded) f.close();
  }
  return {
    frames,
    codec: demux.codecString,
    width,
    height,
    container: 'mp4',
    sampleCount: demux.samples.length,
    decodedFrameCount: decoded.length,
    configUsed: chosenConfig,
    requestedTimestampsMs: requested,
  };
}

// ---------------------------------------------------------------------------
// Minimal EBML / WebM muxer (VP9 / VP8 / AV1)
// ---------------------------------------------------------------------------
function concatBytes(parts) {
  let len = 0;
  for (const p of parts) len += p.length;
  const out = new Uint8Array(len);
  let off = 0;
  for (const p of parts) {
    out.set(p, off);
    off += p.length;
  }
  return out;
}

function idBytes(id) {
  const bytes = [];
  let v = id;
  while (v > 0) {
    bytes.unshift(v & 0xff);
    v = Math.floor(v / 256);
  }
  return new Uint8Array(bytes);
}

function ebmlSizeBytes(n) {
  let len = 1;
  while (len < 8 && n >= Math.pow(2, 7 * len) - 1) len++;
  const bytes = new Uint8Array(len);
  let v = n;
  for (let i = len - 1; i >= 0; i--) {
    bytes[i] = v % 256;
    v = Math.floor(v / 256);
  }
  bytes[0] |= 0x80 >> (len - 1);
  return bytes;
}

function el(id, payload) {
  const p = payload instanceof Uint8Array ? payload : concatBytes(payload);
  return concatBytes([idBytes(id), ebmlSizeBytes(p.length), p]);
}

function elUint(id, value) {
  const bytes = [];
  let v = Math.max(0, Math.floor(value));
  if (v === 0) bytes.push(0);
  while (v > 0) {
    bytes.unshift(v % 256);
    v = Math.floor(v / 256);
  }
  return el(id, new Uint8Array(bytes));
}

function elString(id, str) {
  const bytes = new Uint8Array(str.length);
  for (let i = 0; i < str.length; i++) bytes[i] = str.charCodeAt(i) & 0xff;
  return el(id, bytes);
}

function elFloat(id, value) {
  const b = new Uint8Array(8);
  new DataView(b.buffer).setFloat64(0, value, false);
  return el(id, b);
}

export function muxWebM({ width, height, fps = 30, codecId = 'V_VP9', chunks, durationMs }) {
  const ebmlHeader = el(0x1a45dfa3, concatBytes([
    elUint(0x4286, 1),
    elUint(0x42f7, 1),
    elUint(0x42f2, 4),
    elUint(0x42f3, 8),
    elString(0x4282, 'webm'),
    elUint(0x4287, 4),
    elUint(0x4285, 2),
  ]));

  const lastTsMs = chunks.length ? Math.round(chunks[chunks.length - 1].timestamp / 1000) : 0;
  const totalMs = durationMs ?? lastTsMs + 1000 / fps;
  const info = el(0x1549a966, concatBytes([
    elUint(0x2ad7b1, 1000000), // TimecodeScale = 1ms
    elString(0x4d80, 'remotion-rattle-webcodecs'),
    elString(0x5741, 'remotion-rattle-webcodecs'),
    elFloat(0x4489, totalMs),
  ]));

  const videoTrack = concatBytes([
    elUint(0xd7, 1), // TrackNumber
    elUint(0x73c5, 1), // TrackUID
    elUint(0x83, 1), // TrackType video
    elString(0x86, codecId),
    elUint(0x23e383, Math.round(1e9 / fps)), // DefaultDuration ns
    el(0xe0, concatBytes([elUint(0xb0, width), elUint(0xba, height)])),
  ]);
  const tracks = el(0x1654ae6b, el(0xae, videoTrack));

  // Group frames into clusters starting at keyframes.
  const clusters = [];
  let cur = null;
  for (let i = 0; i < chunks.length; i++) {
    const ch = chunks[i];
    const tsMs = Math.round(ch.timestamp / 1000);
    if (!cur || (ch.type === 'key' && i > 0) || tsMs - cur.startMs > 30000) {
      if (cur) clusters.push(cur);
      cur = { startMs: tsMs, blocks: [] };
    }
    const rel = tsMs - cur.startMs;
    const block = new Uint8Array(4 + ch.data.length);
    block[0] = 0x81; // track number 1 vint
    block[1] = (rel >> 8) & 0xff;
    block[2] = rel & 0xff;
    block[3] = ch.type === 'key' ? 0x80 : 0x00;
    block.set(ch.data, 4);
    cur.blocks.push(el(0xa3, block));
  }
  if (cur) clusters.push(cur);
  const clusterEls = clusters.map((c) =>
    el(0x1f43b675, concatBytes([elUint(0xe7, c.startMs), ...c.blocks]))
  );
  const segment = el(0x18538067, concatBytes([info, tracks, ...clusterEls]));
  return concatBytes([ebmlHeader, segment]);
}

// ---------------------------------------------------------------------------
// convertMedia: RGBA frames -> VideoEncoder -> WebM bytes
// ---------------------------------------------------------------------------
export async function convertMedia({
  frames,
  width,
  height,
  fps = 30,
  videoCodec,
  bitrate = 2000000,
  keyframeInterval = 30,
}) {
  if (!canUseWebCodecs()) {
    throw new Error('WebCodecs is not available in this environment (VideoEncoder missing)');
  }
  if (!Array.isArray(frames) || frames.length === 0) {
    throw new TypeError('convertMedia: frames must be a non-empty array');
  }
  if (!(width > 0) || !(height > 0)) {
    throw new TypeError('convertMedia: width and height must be positive');
  }
  const candidates = videoCodec
    ? [videoCodec]
    : ['vp09.00.10.08', 'vp8', 'avc1.42001f', 'avc1.42E01E'];
  let chosen = null;
  const probed = [];
  for (const codec of candidates) {
    try {
      const support = await VideoEncoder.isConfigSupported({
        codec,
        width,
        height,
        bitrate,
        framerate: fps,
      });
      probed.push({ codec, supported: !!support.supported });
      if (support.supported) {
        chosen = codec;
        break;
      }
    } catch (e) {
      probed.push({ codec, supported: false, error: String(e) });
    }
  }
  if (!chosen) {
    throw new Error('convertMedia: no supported VideoEncoder config among ' + JSON.stringify(probed));
  }

  const chunks = [];
  let encError = null;
  const encoder = new VideoEncoder({
    output: (chunk) => {
      const data = new Uint8Array(chunk.byteLength);
      chunk.copyTo(data);
      chunks.push({ data, type: chunk.type, timestamp: chunk.timestamp, duration: chunk.duration });
    },
    error: (e) => {
      encError = e;
    },
  });
  encoder.configure({ codec: chosen, width, height, bitrate, framerate: fps });
  const durUs = Math.round(1e6 / fps);
  try {
    for (let i = 0; i < frames.length; i++) {
      const f = frames[i];
      const rgba = f.data ?? f;
      const clamped =
        rgba instanceof Uint8ClampedArray
          ? rgba
          : new Uint8ClampedArray(rgba.buffer, rgba.byteOffset, rgba.byteLength);
      if (clamped.length !== width * height * 4) {
        throw new Error(`convertMedia: frame ${i} has ${clamped.length} bytes, expected ${width * height * 4}`);
      }
      // VideoFrame from raw RGBA BufferSource (ImageData is not a
      // CanvasImageSource, so pass the typed array with format 'RGBA').
      const rgbaBytes =
        clamped instanceof Uint8Array
          ? clamped
          : new Uint8Array(clamped.buffer, clamped.byteOffset, clamped.byteLength);
      const vf = new VideoFrame(rgbaBytes, {
        format: 'RGBA',
        codedWidth: width,
        codedHeight: height,
        timestamp: Math.round((i * 1e6) / fps),
        duration: durUs,
      });
      encoder.encode(vf, { keyFrame: i === 0 || i % keyframeInterval === 0 });
      vf.close();
    }
    await encoder.flush();
  } finally {
    if (encoder.state !== 'closed') encoder.close();
  }
  if (encError) throw encError;
  chunks.sort((a, b) => a.timestamp - b.timestamp);

  const codecId = chosen.startsWith('vp09')
    ? 'V_VP9'
    : chosen.startsWith('vp8')
    ? 'V_VP8'
    : chosen.startsWith('av01')
    ? 'V_AV1'
    : null;
  if (!codecId) {
    return {
      codec: chosen,
      container: 'raw-chunks',
      chunks,
      width,
      height,
      fps,
      frameCount: frames.length,
      probed,
    };
  }
  const bytes = muxWebM({
    width,
    height,
    fps,
    codecId,
    chunks,
    durationMs: Math.round((frames.length * 1000) / fps),
  });
  return {
    codec: chosen,
    codecId,
    container: 'webm',
    bytes,
    chunks,
    width,
    height,
    fps,
    frameCount: frames.length,
    probed,
  };
}

export default { canUseWebCodecs, extractFrames, convertMedia, muxWebM };
