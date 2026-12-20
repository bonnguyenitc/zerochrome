// SVG path (`d`) parser, curve tessellator, transform parser, and scanline filler
// for the Tier A native TSX compiler.
//
// Supports all SVG 1.1 / SVG 2 path commands:
//   M/m, L/l, H/h, V/v, C/c, S/s, Q/q, T/t, A/a, Z/z
// Including compact syntax (concatenated negatives, decimals, and packed arc flags).

const CMD_SET = new Set('MmZzLlHhVvCcSsQqTtAa'.split(''));

function isSpaceOrComma(ch) {
  return ch === ' ' || ch === '\t' || ch === '\n' || ch === '\r' || ch === ',' || ch === '\f';
}

function skipSep(str, i) {
  while (i < str.length && isSpaceOrComma(str[i])) i++;
  return i;
}

function readNumber(str, i) {
  i = skipSep(str, i);
  const start = i;
  if (i < str.length && (str[i] === '+' || str[i] === '-')) i++;
  let hasDigits = false;
  while (i < str.length && str[i] >= '0' && str[i] <= '9') {
    hasDigits = true;
    i++;
  }
  if (i < str.length && str[i] === '.') {
    i++;
    while (i < str.length && str[i] >= '0' && str[i] <= '9') {
      hasDigits = true;
      i++;
    }
  }
  if (!hasDigits) return { ok: false, value: 0, next: start };
  if (i < str.length && (str[i] === 'e' || str[i] === 'E')) {
    const expStart = i;
    i++;
    if (i < str.length && (str[i] === '+' || str[i] === '-')) i++;
    let expDigits = false;
    while (i < str.length && str[i] >= '0' && str[i] <= '9') {
      expDigits = true;
      i++;
    }
    if (!expDigits) i = expStart;
  }
  const value = parseFloat(str.slice(start, i));
  return { ok: Number.isFinite(value), value, next: i };
}

function readFlag(str, i) {
  i = skipSep(str, i);
  if (i < str.length && (str[i] === '0' || str[i] === '1')) {
    return { ok: true, value: str[i] === '1' ? 1 : 0, next: i + 1 };
  }
  return { ok: false, value: 0, next: i };
}

function sampleCubic(x0, y0, x1, y1, x2, y2, x3, y3, out, scale) {
  const estLen =
    (Math.hypot(x1 - x0, y1 - y0) + Math.hypot(x2 - x1, y2 - y1) + Math.hypot(x3 - x2, y3 - y2)) *
    scale;
  const steps = Math.max(4, Math.min(48, Math.ceil(estLen / 3.5)));
  for (let k = 1; k <= steps; k++) {
    const t = k / steps;
    const u = 1 - t;
    const x =
      u * u * u * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t * x3;
    const y =
      u * u * u * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * y3;
    out.push([x, y]);
  }
}

function sampleQuad(x0, y0, x1, y1, x2, y2, out, scale) {
  const estLen = (Math.hypot(x1 - x0, y1 - y0) + Math.hypot(x2 - x1, y2 - y1)) * scale;
  const steps = Math.max(4, Math.min(40, Math.ceil(estLen / 3.5)));
  for (let k = 1; k <= steps; k++) {
    const t = k / steps;
    const u = 1 - t;
    const x = u * u * x0 + 2 * u * t * x1 + t * t * x2;
    const y = u * u * y0 + 2 * u * t * y1 + t * t * y2;
    out.push([x, y]);
  }
}

// W3C SVG 1.1 Implementation Notes F.6.5 / F.6.6 endpoint-to-center arc conversion.
function sampleArc(x1, y1, rxIn, ryIn, xAxisRotDeg, largeArcFlag, sweepFlag, x2, y2, out, scale) {
  if (Math.hypot(x2 - x1, y2 - y1) < 1e-6) return;
  let rx = Math.abs(rxIn);
  let ry = Math.abs(ryIn);
  if (rx < 1e-6 || ry < 1e-6) {
    out.push([x2, y2]);
    return;
  }
  const phi = (xAxisRotDeg * Math.PI) / 180;
  const cosPhi = Math.cos(phi);
  const sinPhi = Math.sin(phi);

  const dx2 = (x1 - x2) / 2;
  const dy2 = (y1 - y2) / 2;
  const x1p = cosPhi * dx2 + sinPhi * dy2;
  const y1p = -sinPhi * dx2 + cosPhi * dy2;

  let rxSq = rx * rx;
  let rySq = ry * ry;
  const x1pSq = x1p * x1p;
  const y1pSq = y1p * y1p;

  const lambda = x1pSq / rxSq + y1pSq / rySq;
  if (lambda > 1) {
    const s = Math.sqrt(lambda);
    rx *= s;
    ry *= s;
    rxSq = rx * rx;
    rySq = ry * ry;
  }

  const num = Math.max(0, rxSq * rySq - rxSq * y1pSq - rySq * x1pSq);
  const den = rxSq * y1pSq + rySq * x1pSq;
  const sign = largeArcFlag === sweepFlag ? -1 : 1;
  const coef = den > 1e-12 ? sign * Math.sqrt(num / den) : 0;
  const cxp = (coef * rx * y1p) / ry;
  const cyp = (-coef * ry * x1p) / rx;

  const cx = cosPhi * cxp - sinPhi * cyp + (x1 + x2) / 2;
  const cy = sinPhi * cxp + cosPhi * cyp + (y1 + y2) / 2;

  const vecAngle = (ux, uy, vx, vy) => {
    const dot = ux * vx + uy * vy;
    const len = Math.hypot(ux, uy) * Math.hypot(vx, vy);
    const ratio = len > 1e-12 ? Math.max(-1, Math.min(1, dot / len)) : 1;
    const ang = Math.acos(ratio);
    return ux * vy - uy * vx < 0 ? -ang : ang;
  };

  const ux = (x1p - cxp) / rx;
  const uy = (y1p - cyp) / ry;
  const vx = (-x1p - cxp) / rx;
  const vy = (-y1p - cyp) / ry;

  const theta1 = vecAngle(1, 0, ux, uy);
  let dTheta = vecAngle(ux, uy, vx, vy);
  if (!sweepFlag && dTheta > 0) dTheta -= 2 * Math.PI;
  if (sweepFlag && dTheta < 0) dTheta += 2 * Math.PI;

  const arcLen = Math.abs(dTheta) * Math.max(rx, ry) * scale;
  const steps = Math.max(6, Math.min(64, Math.ceil(arcLen / 3.5)));
  for (let k = 1; k <= steps; k++) {
    const th = theta1 + (dTheta * k) / steps;
    const ct = Math.cos(th);
    const st = Math.sin(th);
    const px = cosPhi * rx * ct - sinPhi * ry * st + cx;
    const py = sinPhi * rx * ct + cosPhi * ry * st + cy;
    out.push([px, py]);
  }
}

/**
 * Parse and tessellate an SVG `d` path string into an array of subpaths:
 *   `[{ points: [[x, y], ...], closed: boolean }, ...]`
 */
export function parseSvgPath(d, opts = {}) {
  if (!d || typeof d !== 'string') return [];
  const scale = opts.scale && opts.scale > 0 ? opts.scale : 1;
  const str = d.trim();
  const subpaths = [];
  let curSub = null;

  let i = 0;
  let cmd = '';
  let cx = 0;
  let cy = 0;
  let sx = 0;
  let sy = 0;
  let prevCmd = '';
  let lastCpx = 0;
  let lastCpy = 0;

  const startSubpath = (x, y) => {
    curSub = { points: [[x, y]], closed: false };
    subpaths.push(curSub);
    cx = x;
    cy = y;
    sx = x;
    sy = y;
  };

  const ensureSubpath = () => {
    if (!curSub) startSubpath(cx, cy);
  };

  let guard = 0;
  const maxIter = str.length * 4 + 64;

  while (i < str.length && guard++ < maxIter) {
    i = skipSep(str, i);
    if (i >= str.length) break;

    if (CMD_SET.has(str[i])) {
      cmd = str[i];
      i++;
    } else if (!cmd) {
      break;
    }

    const rel = cmd === cmd.toLowerCase();
    const ucmd = cmd.toUpperCase();

    if (ucmd === 'Z') {
      if (curSub) {
        curSub.closed = true;
        if (Math.hypot(cx - sx, cy - sy) > 1e-4) curSub.points.push([sx, sy]);
      }
      cx = sx;
      cy = sy;
      prevCmd = ucmd;
      cmd = '';
      continue;
    }

    if (ucmd === 'M') {
      const rx = readNumber(str, i);
      if (!rx.ok) break;
      const ry = readNumber(str, rx.next);
      if (!ry.ok) break;
      i = ry.next;
      const nx = rel ? cx + rx.value : rx.value;
      const ny = rel ? cy + ry.value : ry.value;
      startSubpath(nx, ny);
      prevCmd = 'M';
      // Per SVG spec, subsequent coordinate pairs after M/m are implicit L/l.
      cmd = rel ? 'l' : 'L';
      continue;
    }

    if (ucmd === 'L') {
      const rx = readNumber(str, i);
      if (!rx.ok) break;
      const ry = readNumber(str, rx.next);
      if (!ry.ok) break;
      i = ry.next;
      ensureSubpath();
      cx = rel ? cx + rx.value : rx.value;
      cy = rel ? cy + ry.value : ry.value;
      curSub.points.push([cx, cy]);
      prevCmd = 'L';
      continue;
    }

    if (ucmd === 'H') {
      const rx = readNumber(str, i);
      if (!rx.ok) break;
      i = rx.next;
      ensureSubpath();
      cx = rel ? cx + rx.value : rx.value;
      curSub.points.push([cx, cy]);
      prevCmd = 'H';
      continue;
    }

    if (ucmd === 'V') {
      const ry = readNumber(str, i);
      if (!ry.ok) break;
      i = ry.next;
      ensureSubpath();
      cy = rel ? cy + ry.value : ry.value;
      curSub.points.push([cx, cy]);
      prevCmd = 'V';
      continue;
    }

    if (ucmd === 'C') {
      const r1 = readNumber(str, i);
      if (!r1.ok) break;
      const r2 = readNumber(str, r1.next);
      const r3 = readNumber(str, r2.next);
      const r4 = readNumber(str, r3.next);
      const r5 = readNumber(str, r4.next);
      const r6 = readNumber(str, r5.next);
      if (!r6.ok) break;
      i = r6.next;
      ensureSubpath();
      const x1 = rel ? cx + r1.value : r1.value;
      const y1 = rel ? cy + r2.value : r2.value;
      const x2 = rel ? cx + r3.value : r3.value;
      const y2 = rel ? cy + r4.value : r4.value;
      const x3 = rel ? cx + r5.value : r5.value;
      const y3 = rel ? cy + r6.value : r6.value;
      sampleCubic(cx, cy, x1, y1, x2, y2, x3, y3, curSub.points, scale);
      lastCpx = x2;
      lastCpy = y2;
      cx = x3;
      cy = y3;
      prevCmd = 'C';
      continue;
    }

    if (ucmd === 'S') {
      const r1 = readNumber(str, i);
      if (!r1.ok) break;
      const r2 = readNumber(str, r1.next);
      const r3 = readNumber(str, r2.next);
      const r4 = readNumber(str, r3.next);
      if (!r4.ok) break;
      i = r4.next;
      ensureSubpath();
      const x1 = prevCmd === 'C' || prevCmd === 'S' ? 2 * cx - lastCpx : cx;
      const y1 = prevCmd === 'C' || prevCmd === 'S' ? 2 * cy - lastCpy : cy;
      const x2 = rel ? cx + r1.value : r1.value;
      const y2 = rel ? cy + r2.value : r2.value;
      const x3 = rel ? cx + r3.value : r3.value;
      const y3 = rel ? cy + r4.value : r4.value;
      sampleCubic(cx, cy, x1, y1, x2, y2, x3, y3, curSub.points, scale);
      lastCpx = x2;
      lastCpy = y2;
      cx = x3;
      cy = y3;
      prevCmd = 'S';
      continue;
    }

    if (ucmd === 'Q') {
      const r1 = readNumber(str, i);
      if (!r1.ok) break;
      const r2 = readNumber(str, r1.next);
      const r3 = readNumber(str, r2.next);
      const r4 = readNumber(str, r3.next);
      if (!r4.ok) break;
      i = r4.next;
      ensureSubpath();
      const x1 = rel ? cx + r1.value : r1.value;
      const y1 = rel ? cy + r2.value : r2.value;
      const x2 = rel ? cx + r3.value : r3.value;
      const y2 = rel ? cy + r4.value : r4.value;
      sampleQuad(cx, cy, x1, y1, x2, y2, curSub.points, scale);
      lastCpx = x1;
      lastCpy = y1;
      cx = x2;
      cy = y2;
      prevCmd = 'Q';
      continue;
    }

    if (ucmd === 'T') {
      const r1 = readNumber(str, i);
      if (!r1.ok) break;
      const r2 = readNumber(str, r1.next);
      if (!r2.ok) break;
      i = r2.next;
      ensureSubpath();
      const x1 = prevCmd === 'Q' || prevCmd === 'T' ? 2 * cx - lastCpx : cx;
      const y1 = prevCmd === 'Q' || prevCmd === 'T' ? 2 * cy - lastCpy : cy;
      const x2 = rel ? cx + r1.value : r1.value;
      const y2 = rel ? cy + r2.value : r2.value;
      sampleQuad(cx, cy, x1, y1, x2, y2, curSub.points, scale);
      lastCpx = x1;
      lastCpy = y1;
      cx = x2;
      cy = y2;
      prevCmd = 'T';
      continue;
    }

    if (ucmd === 'A') {
      const r1 = readNumber(str, i);
      if (!r1.ok) break;
      const r2 = readNumber(str, r1.next);
      const r3 = readNumber(str, r2.next);
      const r4 = readFlag(str, r3.next);
      const r5 = readFlag(str, r4.next);
      const r6 = readNumber(str, r5.next);
      const r7 = readNumber(str, r6.next);
      if (!r7.ok) break;
      i = r7.next;
      ensureSubpath();
      const x2 = rel ? cx + r6.value : r6.value;
      const y2 = rel ? cy + r7.value : r7.value;
      sampleArc(cx, cy, r1.value, r2.value, r3.value, r4.value, r5.value, x2, y2, curSub.points, scale);
      cx = x2;
      cy = y2;
      prevCmd = 'A';
      continue;
    }

    break;
  }

  return subpaths;
}

/**
 * Parse an SVG `transform="..."` attribute into a 2D affine matrix {a,b,c,d,e,f}.
 */
export function parseSvgTransform(str) {
  let m = { a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 };
  if (!str || typeof str !== 'string') return m;
  const mul = (p, q) => ({
    a: p.a * q.a + p.c * q.b,
    b: p.b * q.a + p.d * q.b,
    c: p.a * q.c + p.c * q.d,
    d: p.b * q.c + p.d * q.d,
    e: p.a * q.e + p.c * q.f + p.e,
    f: p.b * q.e + p.d * q.f + p.f,
  });
  const re = /([a-zA-Z]+)\s*\(([^)]*)\)/g;
  let match;
  while ((match = re.exec(str)) !== null) {
    const fn = match[1].toLowerCase();
    const nums = match[2]
      .trim()
      .split(/[\s,]+/)
      .filter(Boolean)
      .map(Number)
      .filter(Number.isFinite);
    if (fn === 'translate' && nums.length >= 1) {
      m = mul(m, { a: 1, b: 0, c: 0, d: 1, e: nums[0], f: nums[1] || 0 });
    } else if (fn === 'scale' && nums.length >= 1) {
      const sx = nums[0];
      const sy = nums.length >= 2 ? nums[1] : sx;
      m = mul(m, { a: sx, b: 0, c: 0, d: sy, e: 0, f: 0 });
    } else if (fn === 'rotate' && nums.length >= 1) {
      const rad = (nums[0] * Math.PI) / 180;
      const cs = Math.cos(rad);
      const sn = Math.sin(rad);
      if (nums.length >= 3) {
        const [, rcx, rcy] = nums;
        m = mul(m, { a: 1, b: 0, c: 0, d: 1, e: rcx, f: rcy });
        m = mul(m, { a: cs, b: sn, c: -sn, d: cs, e: 0, f: 0 });
        m = mul(m, { a: 1, b: 0, c: 0, d: 1, e: -rcx, f: -rcy });
      } else {
        m = mul(m, { a: cs, b: sn, c: -sn, d: cs, e: 0, f: 0 });
      }
    } else if (fn === 'matrix' && nums.length >= 6) {
      m = mul(m, { a: nums[0], b: nums[1], c: nums[2], d: nums[3], e: nums[4], f: nums[5] });
    }
  }
  return m;
}

/**
 * Scanline-rasterize one or more closed subpaths (each with `points: [[x, y], ...]`)
 * into horizontal fill rectangles `[{ x, y, w, h }, ...]`.
 * Supports both 'nonzero' (SVG default) and 'evenodd' fill rules.
 */
export function scanlineFillSubpaths(subpaths, fillRule = 'nonzero', maxRows = 120) {
  const edges = [];
  let minY = Infinity;
  let maxY = -Infinity;

  for (const sub of subpaths) {
    const pts = sub.points;
    if (!pts || pts.length < 3) continue;
    for (let i = 0; i < pts.length; i++) {
      const [ax, ay] = pts[i];
      const [bx, by] = pts[(i + 1) % pts.length];
      if (ay < minY) minY = ay;
      if (ay > maxY) maxY = ay;
      if (Math.abs(by - ay) < 1e-6) continue;
      const dir = by > ay ? 1 : -1;
      edges.push(dir > 0 ? { x0: ax, y0: ay, x1: bx, y1: by, dir: 1 } : { x0: bx, y0: by, x1: ax, y1: ay, dir: -1 });
    }
  }

  if (edges.length === 0 || !Number.isFinite(minY) || maxY <= minY) return [];
  const spanH = maxY - minY;
  const step = spanH > maxRows ? spanH / maxRows : 1;
  const rects = [];
  const evenOdd = String(fillRule || '').toLowerCase() === 'evenodd';

  for (let yy = minY; yy < maxY; yy += step) {
    const scanY = yy + step * 0.5;
    const hits = [];
    for (let i = 0; i < edges.length; i++) {
      const e = edges[i];
      if (e.y0 <= scanY && e.y1 > scanY) {
        const x = e.x0 + ((scanY - e.y0) / (e.y1 - e.y0)) * (e.x1 - e.x0);
        hits.push({ x, dir: e.dir });
      }
    }
    if (hits.length < 2) continue;
    hits.sort((a, b) => a.x - b.x);
    const rh = Math.max(1, Math.ceil(step));
    const ry = Math.round(yy);
    if (evenOdd) {
      for (let k = 0; k + 1 < hits.length; k += 2) {
        const xa = Math.round(hits[k].x);
        const xb = Math.round(hits[k + 1].x);
        if (xb > xa) rects.push({ x: xa, y: ry, w: xb - xa, h: rh });
      }
    } else {
      let winding = 0;
      let segStart = null;
      for (let k = 0; k < hits.length; k++) {
        const prev = winding;
        winding += hits[k].dir;
        if (prev === 0 && winding !== 0) {
          segStart = hits[k].x;
        } else if (prev !== 0 && winding === 0 && segStart !== null) {
          const xa = Math.round(segStart);
          const xb = Math.round(hits[k].x);
          if (xb > xa) rects.push({ x: xa, y: ry, w: xb - xa, h: rh });
          segStart = null;
        }
      }
    }
  }
  return rects;
}
