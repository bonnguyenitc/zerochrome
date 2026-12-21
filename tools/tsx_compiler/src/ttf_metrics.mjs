// Zero-dependency TrueType (.ttf) metrics parser & system font registry for Tier A.
// Reads the exact same SFNT tables (`head`, `hhea`, `maxp`, `cmap`, `hmtx`, `kern`)
// that pure-Rattle `remotion_fonts` rasterizes, keeping Yoga Flexbox layout widths
// pixel-aligned with `remotion-rattle` TTFTEXT output.

import fs from 'node:fs';
import path from 'node:path';

const LINUX_CANDIDATES = {
  sans: [
    '/usr/share/fonts/truetype/inter/Inter-Regular.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf',
    '/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf',
  ],
  sansBold: [
    '/usr/share/fonts/truetype/inter/Inter-Bold.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
    '/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf',
  ],
  mono: [
    '/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf',
  ],
  monoBold: [
    '/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Bold.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf',
  ],
};

const WIN_CANDIDATES = {
  sans: ['C:\\Windows\\Fonts\\segoeui.ttf', 'C:\\Windows\\Fonts\\arial.ttf'],
  sansBold: ['C:\\Windows\\Fonts\\segoeuib.ttf', 'C:\\Windows\\Fonts\\arialbd.ttf'],
  mono: ['C:\\Windows\\Fonts\\consola.ttf', 'C:\\Windows\\Fonts\\cour.ttf'],
  monoBold: ['C:\\Windows\\Fonts\\consolab.ttf', 'C:\\Windows\\Fonts\\courbd.ttf'],
};

function readTag(buf, off) {
  return buf.toString('latin1', off, off + 4);
}

function findTable(buf, numTables, tag) {
  for (let i = 0; i < numTables; i++) {
    const rec = 12 + i * 16;
    if (rec + 16 > buf.length) break;
    if (readTag(buf, rec) === tag) {
      return { offset: buf.readUInt32BE(rec + 8), length: buf.readUInt32BE(rec + 12) };
    }
  }
  return null;
}

function selectCmapSubtable(buf, cmapOff) {
  if (cmapOff + 4 > buf.length) return null;
  const n = buf.readUInt16BE(cmapOff + 2);
  let bestFmt12 = null;
  let bestFmt4 = null;
  for (let i = 0; i < n; i++) {
    const rec = cmapOff + 4 + i * 8;
    if (rec + 8 > buf.length) break;
    const plat = buf.readUInt16BE(rec);
    const enc = buf.readUInt16BE(rec + 2);
    const subOff = cmapOff + buf.readUInt32BE(rec + 4);
    if (subOff + 2 > buf.length) continue;
    const fmt = buf.readUInt16BE(subOff);
    if (fmt === 12 && (plat === 3 || plat === 0)) bestFmt12 = { format: 12, offset: subOff };
    if (fmt === 4 && ((plat === 3 && (enc === 1 || enc === 10)) || plat === 0)) {
      bestFmt4 = { format: 4, offset: subOff };
    }
  }
  return bestFmt12 || bestFmt4;
}

function parseCmapLookup(buf, sub) {
  if (!sub) return () => 0;
  if (sub.format === 12) {
    const o = sub.offset;
    if (o + 16 > buf.length) return () => 0;
    const nGroups = buf.readUInt32BE(o + 12);
    const groups = [];
    for (let i = 0; i < nGroups; i++) {
      const g = o + 16 + i * 12;
      if (g + 12 > buf.length) break;
      groups.push([buf.readUInt32BE(g), buf.readUInt32BE(g + 4), buf.readUInt32BE(g + 8)]);
    }
    return (cp) => {
      let lo = 0;
      let hi = groups.length - 1;
      while (lo <= hi) {
        const mid = (lo + hi) >>> 1;
        const g = groups[mid];
        if (cp < g[0]) hi = mid - 1;
        else if (cp > g[1]) lo = mid + 1;
        else return g[2] + (cp - g[0]);
      }
      return 0;
    };
  }
  if (sub.format === 4) {
    const o = sub.offset;
    if (o + 14 > buf.length) return () => 0;
    const segCount = buf.readUInt16BE(o + 6) >>> 1;
    const endOff = o + 14;
    const startOff = endOff + segCount * 2 + 2;
    const deltaOff = startOff + segCount * 2;
    const rangeOff = deltaOff + segCount * 2;
    return (cp) => {
      if (cp > 0xffff) return 0;
      let lo = 0;
      let hi = segCount - 1;
      while (lo <= hi) {
        const mid = (lo + hi) >>> 1;
        const endCode = buf.readUInt16BE(endOff + mid * 2);
        const startCode = buf.readUInt16BE(startOff + mid * 2);
        if (cp < startCode) hi = mid - 1;
        else if (cp > endCode) lo = mid + 1;
        else {
          const roPos = rangeOff + mid * 2;
          const ro = buf.readUInt16BE(roPos);
          const delta = buf.readInt16BE(deltaOff + mid * 2);
          if (ro === 0) return (cp + delta) & 0xffff;
          const gidPos = roPos + ro + (cp - startCode) * 2;
          if (gidPos + 2 > buf.length) return 0;
          const gid = buf.readUInt16BE(gidPos);
          return gid === 0 ? 0 : (gid + delta) & 0xffff;
        }
      }
      return 0;
    };
  }
  return () => 0;
}

function parseKernMap(buf, kernRec) {
  if (!kernRec || kernRec.offset + 4 > buf.length) return null;
  const o = kernRec.offset;
  const nTables = buf.readUInt16BE(o + 2);
  let pos = o + 4;
  for (let i = 0; i < nTables; i++) {
    if (pos + 6 > buf.length) break;
    const len = buf.readUInt16BE(pos + 2);
    const cov = buf.readUInt16BE(pos + 4);
    const fmt = (cov >>> 8) & 0xff;
    const horiz = (cov & 1) !== 0;
    if (fmt === 0 && horiz && pos + 14 <= buf.length) {
      const nPairs = buf.readUInt16BE(pos + 6);
      const map = new Map();
      let p = pos + 14;
      for (let j = 0; j < nPairs && p + 6 <= buf.length; j++, p += 6) {
        const l = buf.readUInt16BE(p);
        const r = buf.readUInt16BE(p + 2);
        const v = buf.readInt16BE(p + 4);
        if (v !== 0) map.set((l << 16) | r, v);
      }
      return map;
    }
    if (len === 0) break;
    pos += len;
  }
  return null;
}

export function toWslPath(p) {
  if (!p) return p;
  const m = String(p).match(/^([a-zA-Z]):[\\/](.*)$/);
  if (!m) return String(p).replace(/\\/g, '/');
  return `/mnt/${m[1].toLowerCase()}/${m[2].replace(/\\/g, '/')}`;
}

export function parseTtfFont(filePath, id = 0, opts = {}) {
  const realPath = (() => {
    try {
      return fs.realpathSync(filePath);
    } catch {
      return filePath;
    }
  })();
  const buf = fs.readFileSync(realPath);
  if (buf.length < 12) throw new Error(`TTF too small: ${realPath}`);
  const magic = buf.readUInt32BE(0);
  if (magic !== 0x00010000 && magic !== 0x74727565) {
    throw new Error(`Unsupported SFNT magic 0x${magic.toString(16)} in ${realPath}`);
  }
  const numTables = buf.readUInt16BE(4);
  const headRec = findTable(buf, numTables, 'head');
  const hheaRec = findTable(buf, numTables, 'hhea');
  const maxpRec = findTable(buf, numTables, 'maxp');
  const hmtxRec = findTable(buf, numTables, 'hmtx');
  const cmapRec = findTable(buf, numTables, 'cmap');
  const glyfRec = findTable(buf, numTables, 'glyf');
  const locaRec = findTable(buf, numTables, 'loca');
  const kernRec = findTable(buf, numTables, 'kern');
  if (!headRec || !hheaRec || !maxpRec || !hmtxRec || !cmapRec || !glyfRec || !locaRec) {
    throw new Error(`Missing required TrueType glyf tables in ${realPath}`);
  }
  const upem = buf.readUInt16BE(headRec.offset + 18);
  const ascent = buf.readInt16BE(hheaRec.offset + 4);
  const descent = buf.readInt16BE(hheaRec.offset + 6);
  const lineGap = buf.readInt16BE(hheaRec.offset + 8);
  const numHMetrics = buf.readUInt16BE(hheaRec.offset + 34);
  const numGlyphs = buf.readUInt16BE(maxpRec.offset + 4);
  if (!upem || !numHMetrics) throw new Error(`Invalid font metrics in ${realPath}`);

  const advances = new Uint16Array(numHMetrics);
  for (let i = 0; i < numHMetrics; i++) {
    const pos = hmtxRec.offset + i * 4;
    if (pos + 2 <= buf.length) advances[i] = buf.readUInt16BE(pos);
  }
  const cmapSub = selectCmapSubtable(buf, cmapRec.offset);
  const glyphForCp = parseCmapLookup(buf, cmapSub);
  const kernMap = parseKernMap(buf, kernRec);
  const gidCache = new Map();

  const getGid = (cp) => {
    let g = gidCache.get(cp);
    if (g === undefined) {
      g = glyphForCp(cp);
      gidCache.set(cp, g);
    }
    return g;
  };

  const getAdvanceFu = (gid) => {
    const idx = gid < numHMetrics ? gid : numHMetrics - 1;
    return advances[idx] || 0;
  };

  // Match remotion_cli/ttf_text.rt Q16.16 fixed-point advance math exactly.
  const measureWidth = (text, sizePx) => {
    const s = String(text);
    if (!s || sizePx <= 0) return 0;
    const sz = Math.max(4, Math.min(240, Math.round(sizePx)));
    const scaleQ16 = Math.trunc((sz * 65536) / upem);
    let penQ16 = 0;
    let prevGid = -1;
    for (const ch of s) {
      const cp = ch.codePointAt(0);
      const gid = getGid(cp);
      if (prevGid >= 0 && kernMap) {
        const k = kernMap.get((prevGid << 16) | gid);
        if (k) penQ16 += k * scaleQ16;
      }
      penQ16 += getAdvanceFu(gid) * scaleQ16;
      prevGid = gid;
    }
    return Math.ceil(penQ16 / 65536);
  };

  const ascentPx = (sizePx) => {
    const sz = Math.max(4, Math.min(240, Math.round(sizePx)));
    const scaleQ16 = Math.trunc((sz * 65536) / upem);
    return Math.floor((ascent * scaleQ16 + 32768) / 65536);
  };

  const descentPx = (sizePx) => {
    const sz = Math.max(4, Math.min(240, Math.round(sizePx)));
    const scaleQ16 = Math.trunc((sz * 65536) / upem);
    return Math.floor((Math.abs(descent) * scaleQ16 + 32768) / 65536);
  };

  const rscenePath = opts.rscenePath || (opts.wslPaths ? toWslPath(realPath) : realPath);

  return {
    id,
    path: realPath,
    rscenePath,
    upem,
    ascent,
    descent,
    lineGap,
    numGlyphs,
    measureWidth,
    ascentPx,
    descentPx,
  };
}

function firstExistingFont(candidates) {
  for (const p of candidates) {
    if (!p) continue;
    try {
      if (fs.statSync(p).isFile()) return p;
    } catch {
      /* next */
    }
  }
  return null;
}

export function isMonospaceFamily(fontFamily) {
  if (!fontFamily) return false;
  return /mono|consolas|courier|fira\s*code|jetbrains|menlo|sfmono|cascadia|source\s*code|ubuntu\s*mono|dejavu\s*sans\s*mono/i.test(
    String(fontFamily),
  );
}

export function createFontRegistry(options = {}) {
  if (options.ttf === false) {
    return {
      enabled: false,
      slots: [],
      resolveFont: () => null,
      declarations: () => [],
    };
  }
  const explicit = options.fonts || {};
  const defaults = process.platform === 'win32' ? WIN_CANDIDATES : LINUX_CANDIDATES;
  const wslPaths = options.wslPaths !== undefined ? !!options.wslPaths : process.platform === 'win32';

  const specs = [
    { id: 0, key: 'sans', path: explicit.sans || firstExistingFont(defaults.sans) },
    { id: 1, key: 'sansBold', path: explicit.sansBold || firstExistingFont(defaults.sansBold) },
    { id: 2, key: 'mono', path: explicit.mono || firstExistingFont(defaults.mono) },
    { id: 3, key: 'monoBold', path: explicit.monoBold || firstExistingFont(defaults.monoBold) },
  ];

  const loadedByPath = new Map();
  const slotFonts = [null, null, null, null];
  const uniqueDecls = [];
  const hostDecls = [];
  let nextSlotId = 0;

  for (let i = 0; i < specs.length; i++) {
    const sp = specs[i];
    if (!sp.path) continue;
    try {
      const real = fs.realpathSync(sp.path);
      if (loadedByPath.has(real)) {
        slotFonts[i] = loadedByPath.get(real);
        continue;
      }
      const font = parseTtfFont(real, nextSlotId, { wslPaths });
      loadedByPath.set(real, font);
      slotFonts[i] = font;
      uniqueDecls.push({ id: font.id, path: font.rscenePath });
      hostDecls.push({ id: font.id, path: font.path });
      nextSlotId++;
    } catch {
      /* skip unsupported/missing font */
    }
  }

  // Fallback chain: bold -> regular, mono -> sans
  const sans = slotFonts[0] || slotFonts[1] || slotFonts[2] || slotFonts[3] || null;
  if (!sans) {
    return {
      enabled: false,
      slots: [],
      resolveFont: () => null,
      declarations: () => [],
    };
  }
  const sansBold = slotFonts[1] || sans;
  const mono = slotFonts[2] || sans;
  const monoBold = slotFonts[3] || mono;

  const resolveFont = (textStyle = {}) => {
    const isMono = isMonospaceFamily(textStyle.fontFamily);
    const isBold = (Number(textStyle.fontWeight) || 400) >= 600;
    if (isMono) return isBold ? monoBold : mono;
    return isBold ? sansBold : sans;
  };

  return {
    enabled: true,
    sans,
    sansBold,
    mono,
    monoBold,
    resolveFont,
    declarations: ({host = false} = {}) => host ? hostDecls : uniqueDecls,
  };
}
