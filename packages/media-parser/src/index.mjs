// @remotion-rattle/media-parser
//
// Pure ESM container parser for ISOBMFF (MP4/MOV) and EBML (WebM/Matroska),
// runnable in Node and in the browser. Exposes Remotion-like parsed metadata
// plus a real MP4 sample demuxer compatible with WebCodecs VideoDecoder.
//
// Duration/fps math shares the WASM core (engine.wasm) when bound with
// bindCoreMath(exports, memory): stts_total_delta() and rational_fps_q16()
// are executed inside the compiled WASM engine.

const UNKNOWN_SIZE = -1;

function toBytes(source) {
  if (source instanceof Uint8Array) return source;
  if (source instanceof ArrayBuffer) return new Uint8Array(source);
  if (ArrayBuffer.isView(source)) return new Uint8Array(source.buffer, source.byteOffset, source.byteLength);
  if (source && typeof source.arrayBuffer === 'function') {
    throw new TypeError('parseMedia() expects bytes; await source.arrayBuffer() first');
  }
  throw new TypeError('parseMedia() accepts Uint8Array | ArrayBuffer | ArrayBufferView');
}

function fourcc(bytes, pos) {
  return String.fromCharCode(bytes[pos], bytes[pos + 1], bytes[pos + 2], bytes[pos + 3]);
}

function readU16(b, dv, pos) { return dv.getUint16(pos); }
function readU32(b, dv, pos) { return dv.getUint32(pos); }
function readI32(b, dv, pos) { return dv.getInt32(pos); }
function readU64(b, dv, pos) { return Number(dv.getBigUint64(pos)); }

function* mp4Boxes(bytes, start, end) {
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let pos = start;
  while (pos + 8 <= end) {
    let size = dv.getUint32(pos);
    const type = fourcc(bytes, pos + 4);
    let hdr = 8;
    if (size === 1) {
      if (pos + 16 > end) break;
      size = Number(dv.getBigUint64(pos + 8));
      hdr = 16;
    } else if (size === 0) {
      size = end - pos;
    }
    if (size < hdr || pos + size > end) break;
    yield { type, start: pos, payloadStart: pos + hdr, end: pos + size, size };
    pos += size;
  }
}

function findBox(bytes, start, end, type) {
  for (const box of mp4Boxes(bytes, start, end)) {
    if (box.type === type) return box;
  }
  return null;
}

// ---------------------------------------------------------------------------
// WASM math binding (shared with engine.wasm)
// ---------------------------------------------------------------------------
let _core = null;
export let mathBackend = 'js';

export function bindCoreMath(wasmExports, memory) {
  _core = { exports: wasmExports, memory };
  mathBackend = 'wasm';
}

export function unbindCoreMath() {
  _core = null;
  mathBackend = 'js';
}

function sttsTotalDuration(pairs) {
  if (_core && typeof _core.exports.stts_total_delta === 'function') {
    const ptr = _core.exports.scene_ptr();
    const view = new Int32Array(_core.memory.buffer, ptr, pairs.length * 2);
    for (let i = 0; i < pairs.length; i++) {
      view[i * 2] = pairs[i][0];
      view[i * 2 + 1] = pairs[i][1];
    }
    return _core.exports.stts_total_delta(ptr, pairs.length);
  }
  let total = 0;
  for (const [cnt, delta] of pairs) {
    if (cnt > 0 && delta > 0) total += cnt * delta;
    if (total > 2147483647) return 2147483647;
  }
  return total;
}

function fpsFromRational(timescale, sampleDelta) {
  if (_core && typeof _core.exports.rational_fps_q16 === 'function') {
    const q = _core.exports.rational_fps_q16(timescale, sampleDelta);
    return q / 65536;
  }
  return timescale / sampleDelta;
}

function gcd(a, b) {
  a = Math.abs(a); b = Math.abs(b);
  while (b) { const t = a % b; a = b; b = t; }
  return a || 1;
}

// ---------------------------------------------------------------------------
// MP4 / ISOBMFF
// ---------------------------------------------------------------------------
function parseStsd(bytes, box) {
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const p = box.payloadStart;
  const entryCount = dv.getUint32(p + 4);
  let pos = p + 8;
  const entries = [];
  for (let i = 0; i < entryCount && pos + 8 <= box.end; i++) {
    const size = dv.getUint32(pos);
    const type = fourcc(bytes, pos + 4);
    if (size < 8 || pos + size > box.end) break;
    const entry = { type, start: pos, end: pos + size, data: {} };
    if (['avc1', 'avc3', 'hvc1', 'hev1', 'vp09', 'vp08', 'av01', 'mp4v'].includes(type)) {
      entry.data.width = dv.getUint16(pos + 8 + 24);
      entry.data.height = dv.getUint16(pos + 8 + 26);
      const childStart = pos + 8 + 78;
      for (const child of mp4Boxes(bytes, childStart, pos + size)) {
        if (child.type === 'avcC') {
          const cfg = bytes.slice(child.payloadStart, child.end);
          entry.data.avcC = cfg;
          const profile = cfg[1], compat = cfg[2], level = cfg[3];
          const hx = (v) => v.toString(16).padStart(2, '0');
          entry.data.codec = `${type}.${hx(profile)}${hx(compat)}${hx(level)}`;
          entry.data.description = cfg;
        } else if (child.type === 'hvcC') {
          const cfg = bytes.slice(child.payloadStart, child.end);
          entry.data.hvcC = cfg;
          entry.data.codec = `${type}.1.6.L93.B0`;
          entry.data.description = cfg;
        } else if (child.type === 'vpcC') {
          const cfg = bytes.slice(child.payloadStart, child.end);
          const cv = cfg[0];
          const profile = cfg[4], level = cfg[5], bitDepth = (cfg[6] >> 4) & 0x0f;
          entry.data.codec = `${type}.${String(profile).padStart(2, '0')}.${String(level).padStart(2, '0')}.${String(bitDepth || 8).padStart(2, '0')}`;
          entry.data.description = null;
          void cv;
        } else if (child.type === 'av1C') {
          const cfg = bytes.slice(child.payloadStart, child.end);
          entry.data.codec = 'av01.0.04M.08';
          entry.data.description = cfg;
        } else if (child.type === 'esds') {
          entry.data.esds = bytes.slice(child.payloadStart, child.end);
        }
      }
      if (!entry.data.codec) entry.data.codec = type;
    } else if (['mp4a', 'Opus', 'fLaC', 'ac-3', 'ec-3'].includes(type)) {
      entry.data.channels = dv.getUint16(pos + 8 + 16);
      entry.data.sampleSize = dv.getUint16(pos + 8 + 18);
      entry.data.sampleRate = dv.getUint32(pos + 8 + 24) / 65536;
      if (type === 'mp4a') entry.data.codec = 'mp4a.40.2';
      else if (type === 'Opus') entry.data.codec = 'opus';
      else if (type === 'fLaC') entry.data.codec = 'flac';
      else entry.data.codec = type;
    }
    entries.push(entry);
    pos += size;
  }
  return entries;
}

function parseTrak(bytes, trak) {
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const track = {
    id: 0,
    type: 'unknown',
    width: 0,
    height: 0,
    rotation: 0,
    timescale: 0,
    duration: 0,
    codec: null,
    description: null,
    sampleCount: 0,
    sttsEntries: [],
    stszSizes: null,
    stszConstant: 0,
    stsc: [],
    chunkOffsets: [],
    stss: null,
    ctts: null,
    sampleEntry: null,
  };
  const tkhd = findBox(bytes, trak.payloadStart, trak.end, 'tkhd');
  if (tkhd) {
    const v = bytes[tkhd.payloadStart];
    const p = tkhd.payloadStart;
    if (v === 0) {
      track.id = dv.getUint32(p + 12);
      track.width = dv.getUint32(p + 76) / 65536;
      track.height = dv.getUint32(p + 80) / 65536;
    } else {
      track.id = dv.getUint32(p + 20);
      track.width = dv.getUint32(p + 88) / 65536;
      track.height = dv.getUint32(p + 92) / 65536;
    }
    const mfrac = v === 0 ? p + 40 : p + 52;
    const a = dv.getInt32(mfrac) / 65536;
    const b = dv.getInt32(mfrac + 4) / 65536;
    const angle = Math.round((Math.atan2(b, a) * 180) / Math.PI);
    track.rotation = ((angle % 360) + 360) % 360;
  }
  const mdia = findBox(bytes, trak.payloadStart, trak.end, 'mdia');
  if (!mdia) return track;
  const mdhd = findBox(bytes, mdia.payloadStart, mdia.end, 'mdhd');
  if (mdhd) {
    const p = mdhd.payloadStart;
    if (bytes[p] === 0) {
      track.timescale = dv.getUint32(p + 12);
      track.duration = dv.getUint32(p + 16);
    } else {
      track.timescale = dv.getUint32(p + 20);
      track.duration = readU64(bytes, dv, p + 24);
    }
  }
  const hdlr = findBox(bytes, mdia.payloadStart, mdia.end, 'hdlr');
  if (hdlr) {
    track.type = fourcc(bytes, hdlr.payloadStart + 8);
  }
  const minf = findBox(bytes, mdia.payloadStart, mdia.end, 'minf');
  const stbl = minf ? findBox(bytes, minf.payloadStart, minf.end, 'stbl') : null;
  if (!stbl) return track;

  const stsd = findBox(bytes, stbl.payloadStart, stbl.end, 'stsd');
  if (stsd) {
    const entries = parseStsd(bytes, stsd);
    if (entries.length > 0) {
      track.sampleEntry = entries[0];
      const sd = entries[0].data;
      if (sd.width !== undefined) {
        track.width = sd.width || track.width;
        track.height = sd.height || track.height;
      }
      track.codec = sd.codec || entries[0].type;
      track.description = sd.description || null;
      track.channels = sd.channels;
      track.sampleRate = sd.sampleRate;
    }
  }
  const stts = findBox(bytes, stbl.payloadStart, stbl.end, 'stts');
  if (stts) {
    const p = stts.payloadStart;
    const count = dv.getUint32(p + 4);
    const entries = [];
    let samples = 0;
    for (let i = 0; i < count; i++) {
      const c = dv.getUint32(p + 8 + i * 8);
      const d = dv.getUint32(p + 8 + i * 8 + 4);
      entries.push([c, d]);
      samples += c;
    }
    track.sttsEntries = entries;
    track.sampleCount = samples;
  }
  const stsz = findBox(bytes, stbl.payloadStart, stbl.end, 'stsz');
  if (stsz) {
    const p = stsz.payloadStart;
    track.stszConstant = dv.getUint32(p + 4);
    track.stszCount = dv.getUint32(p + 8);
    if (track.stszConstant === 0) {
      track.stszSizes = new Uint32Array(track.stszCount);
      for (let i = 0; i < track.stszCount; i++) {
        track.stszSizes[i] = dv.getUint32(p + 12 + i * 4);
      }
    }
    if (track.sampleCount === 0) track.sampleCount = track.stszCount;
  }
  const stsc = findBox(bytes, stbl.payloadStart, stbl.end, 'stsc');
  if (stsc) {
    const p = stsc.payloadStart;
    const count = dv.getUint32(p + 4);
    for (let i = 0; i < count; i++) {
      track.stsc.push({
        firstChunk: dv.getUint32(p + 8 + i * 12),
        samplesPerChunk: dv.getUint32(p + 8 + i * 12 + 4),
        sampleDescIndex: dv.getUint32(p + 8 + i * 12 + 8),
      });
    }
  }
  const stco = findBox(bytes, stbl.payloadStart, stbl.end, 'stco');
  if (stco) {
    const p = stco.payloadStart;
    const count = dv.getUint32(p + 4);
    for (let i = 0; i < count; i++) track.chunkOffsets.push(dv.getUint32(p + 8 + i * 4));
  } else {
    const co64 = findBox(bytes, stbl.payloadStart, stbl.end, 'co64');
    if (co64) {
      const p = co64.payloadStart;
      const count = dv.getUint32(p + 4);
      for (let i = 0; i < count; i++) track.chunkOffsets.push(readU64(bytes, dv, p + 8 + i * 8));
    }
  }
  const stss = findBox(bytes, stbl.payloadStart, stbl.end, 'stss');
  if (stss) {
    const p = stss.payloadStart;
    const count = dv.getUint32(p + 4);
    track.stss = new Set();
    for (let i = 0; i < count; i++) track.stss.add(dv.getUint32(p + 8 + i * 4));
  }
  const ctts = findBox(bytes, stbl.payloadStart, stbl.end, 'ctts');
  if (ctts) {
    const p = ctts.payloadStart;
    const version = bytes[p];
    const count = dv.getUint32(p + 4);
    track.ctts = [];
    for (let i = 0; i < count; i++) {
      const c = dv.getUint32(p + 8 + i * 8);
      const off = version === 1 ? dv.getInt32(p + 8 + i * 8 + 4) : dv.getUint32(p + 8 + i * 8 + 4);
      track.ctts.push([c, off]);
    }
  }
  return track;
}

function buildMp4TrackInfo(bytes, track, trackKind) {
  const pairs = track.sttsEntries;
  let totalDelta = 0;
  let dominantDelta = 0;
  let dominantCount = -1;
  let sampleCursor = 0;
  const durations = [];
  for (const [c, d] of pairs) {
    totalDelta += c * d;
    if (c > dominantCount) { dominantCount = c; dominantDelta = d; }
    for (let i = 0; i < c; i++) {
      if (sampleCursor >= track.sampleCount) break;
      durations.push(d);
      sampleCursor++;
    }
  }
  const wasmTotal = sttsTotalDuration(pairs);
  const fps = dominantDelta > 0 ? fpsFromRational(track.timescale, dominantDelta) : 0;
  let num = track.timescale, den = dominantDelta || 1;
  const g = gcd(num, den);
  num /= g; den /= g;

  // dts per sample
  const dts = [];
  let acc = 0;
  for (let i = 0; i < track.sampleCount; i++) {
    dts.push(acc);
    acc += durations[i] ?? dominantDelta;
  }
  // ctts offsets per sample
  let cttsOffsets = null;
  if (track.ctts) {
    cttsOffsets = [];
    for (const [c, off] of track.ctts) {
      for (let i = 0; i < c; i++) {
        if (cttsOffsets.length >= track.sampleCount) break;
        cttsOffsets.push(off);
      }
    }
  }
  const chunkOffsets = track.chunkOffsets;
  const stsc = track.stsc;
  const sizes = track.stszSizes;
  const constSize = track.stszConstant;
  const samples = [];
  if (stsc.length > 0 && chunkOffsets.length > 0) {
    let sampleIndex = 0;
    let stscIdx = 0;
    for (let c = 1; c <= chunkOffsets.length && sampleIndex < track.sampleCount; c++) {
      while (stscIdx + 1 < stsc.length && stsc[stscIdx + 1].firstChunk <= c) stscIdx++;
      const spc = stsc[stscIdx].samplesPerChunk;
      let offset = chunkOffsets[c - 1];
      for (let j = 0; j < spc && sampleIndex < track.sampleCount; j++) {
        const size = constSize !== 0 ? constSize : sizes[sampleIndex];
        const pts = dts[sampleIndex] + (cttsOffsets ? cttsOffsets[sampleIndex] ?? 0 : 0);
        samples.push({
          index: sampleIndex,
          offset,
          size,
          dts: dts[sampleIndex],
          pts,
          duration: durations[sampleIndex] ?? dominantDelta,
          isKey: track.stss ? track.stss.has(sampleIndex + 1) : true,
          data: bytes.subarray(offset, offset + size),
        });
        offset += size;
        sampleIndex++;
      }
    }
  }
  const durationInSeconds = track.timescale > 0 ? track.duration / track.timescale : totalDelta / (track.timescale || 1);
  return {
    info: {
      id: track.id,
      type: trackKind,
      codec: track.codec,
      width: track.width,
      height: track.height,
      rotation: track.rotation,
      timescale: track.timescale,
      duration: track.duration,
      durationInSeconds,
      numberOfFrames: track.sampleCount,
      fps,
      fpsNumerator: num,
      fpsDenominator: den,
      dominantSampleDelta: dominantDelta,
      totalSttsDelta: wasmTotal,
      channels: track.channels,
      sampleRate: track.sampleRate,
      description: track.description,
    },
    samples,
    description: track.description,
  };
}

export function demuxMp4Samples(bytesLike, trackId) {
  const bytes = toBytes(bytesLike);
  const moov = findBox(bytes, 0, bytes.length, 'moov');
  if (!moov) throw new Error('demuxMp4Samples: no moov box');
  for (const box of mp4Boxes(bytes, moov.payloadStart, moov.end)) {
    if (box.type !== 'trak') continue;
    const track = parseTrak(bytes, box);
    if (trackId !== undefined && track.id !== trackId) continue;
    if (trackId === undefined && track.type !== 'vide') continue;
    const built = buildMp4TrackInfo(bytes, track, track.type);
    return {
      trackId: track.id,
      type: track.type,
      codec: track.codec,
      codecString: track.sampleEntry?.data?.codec ?? track.codec,
      description: built.description,
      timescale: track.timescale,
      width: track.width,
      height: track.height,
      sampleCount: track.sampleCount,
      samples: built.samples,
      info: built.info,
    };
  }
  throw new Error(`demuxMp4Samples: track ${trackId} not found`);
}

// ---------------------------------------------------------------------------
// EBML / WebM
// ---------------------------------------------------------------------------
function readEbmlVint(bytes, pos, end, keepMarker) {
  if (pos >= end) throw new Error('EBML: unexpected EOF');
  const first = bytes[pos];
  if (first === 0) throw new Error('EBML: invalid vint');
  let mask = 0x80;
  let length = 1;
  while (!(first & mask)) { mask >>= 1; length++; }
  if (pos + length > end) throw new Error('EBML: vint out of bounds');
  let value = keepMarker ? first : first & (mask - 1);
  let allOnes = (first & (mask - 1)) === mask - 1;
  for (let i = 1; i < length; i++) {
    const b = bytes[pos + i];
    if (b !== 0xff) allOnes = false;
    value = value * 256 + b;
  }
  if (!keepMarker && allOnes) return { value: UNKNOWN_SIZE, length };
  return { value, length };
}

function* ebmlChildren(bytes, start, end) {
  let pos = start;
  while (pos < end) {
    let idR, szR;
    try {
      idR = readEbmlVint(bytes, pos, end, true);
      szR = readEbmlVint(bytes, pos + idR.length, end, false);
    } catch {
      break;
    }
    const dataStart = pos + idR.length + szR.length;
    let size = szR.value;
    if (size === UNKNOWN_SIZE) size = end - dataStart;
    const dataEnd = Math.min(end, dataStart + size);
    yield { id: idR.value, start: dataStart, end: dataEnd };
    pos = dataEnd;
  }
}

function ebmlUint(bytes, start, end) {
  let v = 0;
  for (let i = start; i < end; i++) v = v * 256 + bytes[i];
  return v;
}

function ebmlFloat(bytes, start, end) {
  const dv = new DataView(bytes.buffer, bytes.byteOffset + start, end - start);
  if (end - start === 4) return dv.getFloat32(0);
  if (end - start === 8) return dv.getFloat64(0);
  return 0;
}

function ebmlString(bytes, start, end) {
  let s = '';
  for (let i = start; i < end; i++) {
    if (bytes[i] === 0) break;
    s += String.fromCharCode(bytes[i]);
  }
  return s;
}

function parseWebM(bytes) {
  const result = {
    container: 'webm',
    videoCodec: null,
    audioCodec: null,
    width: 0,
    height: 0,
    fps: 0,
    fpsNumerator: 0,
    fpsDenominator: 1,
    durationInSeconds: 0,
    numberOfFrames: 0,
    rotation: 0,
    tracks: [],
    byteLength: bytes.length,
  };
  let timecodeScale = 1000000;
  let durationTc = 0;
  let docType = 'webm';
  const tracks = [];
  let segmentStart = -1, segmentEnd = bytes.length;

  // EBML header
  for (const top of ebmlChildren(bytes, 0, bytes.length)) {
    if (top.id === 0x1a45dfa3) {
      for (const c of ebmlChildren(bytes, top.start, top.end)) {
        if (c.id === 0x4282) docType = ebmlString(bytes, c.start, c.end);
      }
    } else if (top.id === 0x18538067) {
      segmentStart = top.start;
      segmentEnd = top.end;
      break;
    }
  }
  if (segmentStart < 0) throw new Error('WebM: no Segment element');

  for (const el of ebmlChildren(bytes, segmentStart, segmentEnd)) {
    if (el.id === 0x1549a966) { // Info
      for (const c of ebmlChildren(bytes, el.start, el.end)) {
        if (c.id === 0x2ad7b1) timecodeScale = ebmlUint(bytes, c.start, c.end);
        else if (c.id === 0x4489) durationTc = ebmlFloat(bytes, c.start, c.end);
      }
    } else if (el.id === 0x1654ae6b) { // Tracks
      for (const te of ebmlChildren(bytes, el.start, el.end)) {
        if (te.id !== 0xae) continue;
        const tr = { trackNumber: 0, trackType: 0, codecId: '', defaultDuration: 0, width: 0, height: 0, sampleRate: 0, channels: 0 };
        for (const c of ebmlChildren(bytes, te.start, te.end)) {
          if (c.id === 0xd7) tr.trackNumber = ebmlUint(bytes, c.start, c.end);
          else if (c.id === 0x83) tr.trackType = ebmlUint(bytes, c.start, c.end);
          else if (c.id === 0x86) tr.codecId = ebmlString(bytes, c.start, c.end);
          else if (c.id === 0x23e383) tr.defaultDuration = ebmlUint(bytes, c.start, c.end);
          else if (c.id === 0xe0) {
            for (const v of ebmlChildren(bytes, c.start, c.end)) {
              if (v.id === 0xb0) tr.width = ebmlUint(bytes, v.start, v.end);
              else if (v.id === 0xba) tr.height = ebmlUint(bytes, v.start, v.end);
            }
          } else if (c.id === 0xe1) {
            for (const a of ebmlChildren(bytes, c.start, c.end)) {
              if (a.id === 0xb5) tr.sampleRate = ebmlFloat(bytes, a.start, a.end);
              else if (a.id === 0x9f) tr.channels = ebmlUint(bytes, a.start, a.end);
            }
          }
        }
        tracks.push(tr);
      }
    }
  }

  // Scan clusters for block counts / timestamps per video track.
  const blockStats = new Map();
  for (const el of ebmlChildren(bytes, segmentStart, segmentEnd)) {
    if (el.id !== 0x1f43b675) continue; // Cluster
    let clusterTime = 0;
    for (const c of ebmlChildren(bytes, el.start, el.end)) {
      if (c.id === 0xe7) {
        clusterTime = ebmlUint(bytes, c.start, c.end);
      } else if (c.id === 0xa3) { // SimpleBlock
        const tr = readEbmlVint(bytes, c.start, c.end, false);
        const p = c.start + tr.length;
        if (p + 3 > c.end) continue;
        const rel = (bytes[p] << 24 >> 16) | bytes[p + 1];
        const flags = bytes[p + 2];
        const ts = clusterTime + rel;
        const key = tr.value;
        let st = blockStats.get(key);
        if (!st) { st = { count: 0, first: ts, last: ts, keys: 0 }; blockStats.set(key, st); }
        if (st.count === 0 || ts < st.first) st.first = ts;
        if (ts > st.last) st.last = ts;
        st.count++;
        if (flags & 0x80) st.keys++;
      } else if (c.id === 0xa0) { // BlockGroup
        for (const b of ebmlChildren(bytes, c.start, c.end)) {
          if (b.id !== 0xa1) continue;
          const tr = readEbmlVint(bytes, b.start, b.end, false);
          const p = b.start + tr.length;
          if (p + 2 > b.end) continue;
          const rel = (bytes[p] << 24 >> 16) | bytes[p + 1];
          const ts = clusterTime + rel;
          const key = tr.value;
          let st = blockStats.get(key);
          if (!st) { st = { count: 0, first: ts, last: ts, keys: 0 }; blockStats.set(key, st); }
          if (st.count === 0 || ts < st.first) st.first = ts;
          if (ts > st.last) st.last = ts;
          st.count++;
        }
      }
    }
  }

  const codecName = (cid) => {
    switch (cid) {
      case 'V_VP9': return 'vp9';
      case 'V_VP8': return 'vp8';
      case 'V_AV1': return 'av1';
      case 'A_OPUS': return 'opus';
      case 'A_AAC': return 'aac';
      case 'A_VORBIS': return 'vorbis';
      default: return cid || null;
    }
  };

  for (const tr of tracks) {
    const kind = tr.trackType === 1 ? 'video' : tr.trackType === 2 ? 'audio' : 'unknown';
    const stats = blockStats.get(tr.trackNumber);
    let fps = 0, fpsNum = 0, fpsDen = 1;
    if (tr.defaultDuration > 0) {
      fps = 1e9 / tr.defaultDuration;
      const g = gcd(1e9, tr.defaultDuration);
      fpsNum = 1e9 / g;
      fpsDen = tr.defaultDuration / g;
    } else if (kind === 'video' && stats && stats.count > 1) {
      const span = stats.last - stats.first;
      if (span > 0) {
        fps = ((stats.count - 1) * 1000) / span;
        fpsNum = Math.round(fps * 1000);
        fpsDen = 1000;
        const g = gcd(fpsNum, fpsDen);
        fpsNum /= g; fpsDen /= g;
      }
    }
    const info = {
      id: tr.trackNumber,
      type: kind,
      codec: codecName(tr.codecId),
      codecId: tr.codecId,
      width: tr.width,
      height: tr.height,
      fps,
      fpsNumerator: fpsNum,
      fpsDenominator: fpsDen,
      numberOfFrames: stats ? stats.count : 0,
      defaultDurationNs: tr.defaultDuration,
      channels: tr.channels,
      sampleRate: tr.sampleRate,
    };
    result.tracks.push(info);
    if (kind === 'video' && !result.videoCodec) {
      result.videoCodec = info.codec;
      result.width = tr.width;
      result.height = tr.height;
      result.fps = fps;
      result.fpsNumerator = fpsNum;
      result.fpsDenominator = fpsDen;
      result.numberOfFrames = info.numberOfFrames;
    } else if (kind === 'audio' && !result.audioCodec) {
      result.audioCodec = info.codec;
    }
  }
  if (durationTc > 0) {
    result.durationInSeconds = (durationTc * timecodeScale) / 1e9;
  }
  if (!(result.durationInSeconds > 0) && result.numberOfFrames > 0 && result.fps > 0) {
    result.durationInSeconds = result.numberOfFrames / result.fps;
  }
  result.docType = docType;
  return result;
}

// ---------------------------------------------------------------------------
// Public parseMedia
// ---------------------------------------------------------------------------
export async function parseMedia(source) {
  const bytes = toBytes(source);
  if (bytes.length >= 8) {
    const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    if (bytes[0] === 0x1a && bytes[1] === 0x45 && bytes[2] === 0xdf && bytes[3] === 0xa3) {
      return parseWebM(bytes);
    }
    const boxType = fourcc(bytes, 4);
    if (boxType === 'ftyp' || boxType === 'moov' || boxType === 'mdat' || boxType === 'free' || boxType === 'wide') {
      const moov = findBox(bytes, 0, bytes.length, 'moov');
      if (!moov) throw new Error('MP4: no moov box found');
      const tracks = [];
      let movieTimescale = 0, movieDuration = 0;
      const mvhd = findBox(bytes, moov.payloadStart, moov.end, 'mvhd');
      if (mvhd) {
        const p = mvhd.payloadStart;
        if (bytes[p] === 0) {
          movieTimescale = dv.getUint32(p + 12);
          movieDuration = dv.getUint32(p + 16);
        } else {
          movieTimescale = dv.getUint32(p + 20);
          movieDuration = readU64(bytes, dv, p + 24);
        }
      }
      let videoInfo = null, audioInfo = null;
      for (const box of mp4Boxes(bytes, moov.payloadStart, moov.end)) {
        if (box.type !== 'trak') continue;
        const track = parseTrak(bytes, box);
        const kind = track.type === 'vide' ? 'video' : track.type === 'soun' ? 'audio' : 'other';
        const built = buildMp4TrackInfo(bytes, track, track.type);
        const info = built.info;
        info.type = kind;
        tracks.push(info);
        if (kind === 'video' && !videoInfo) videoInfo = info;
        if (kind === 'audio' && !audioInfo) audioInfo = info;
      }
      const result = {
        container: 'mp4',
        videoCodec: videoInfo?.codec ?? null,
        audioCodec: audioInfo?.codec ?? null,
        width: videoInfo?.width ?? 0,
        height: videoInfo?.height ?? 0,
        fps: videoInfo?.fps ?? 0,
        fpsNumerator: videoInfo?.fpsNumerator ?? 0,
        fpsDenominator: videoInfo?.fpsDenominator ?? 1,
        durationInSeconds: videoInfo?.durationInSeconds ?? (movieTimescale ? movieDuration / movieTimescale : 0),
        numberOfFrames: videoInfo?.numberOfFrames ?? 0,
        rotation: videoInfo?.rotation ?? 0,
        tracks,
        videoTrackId: videoInfo?.id,
        audioTrackId: audioInfo?.id,
        byteLength: bytes.length,
        mathBackend,
      };
      return result;
    }
  }
  throw new Error('parseMedia: unsupported container (expected MP4/MOV or WebM)');
}

export default { parseMedia, demuxMp4Samples, bindCoreMath, unbindCoreMath };
