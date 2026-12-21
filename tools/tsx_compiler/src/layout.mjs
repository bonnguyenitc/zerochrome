// Tier A layout + op emission.
//
// Host tree (from runtime.mjs) -> Yoga Flexbox layout -> flat Scene IR op list.
// The layout pass runs for every frame (React components are pure functions of
// the frame), then the op list is serialized to Rattle `.rscene` directives.

import Yoga from 'yoga-layout';
import { resolveStyle, getInheritedText, DEFAULT_INHERITED_TEXT, parseLength } from './style.mjs';
import { parseColor, parseLinearGradient, sampleGradientStops, mixColor } from './color.mjs';
import { parseGridTracks, parseGridPlacement, resolveTrackSizes, placeGridItems } from './grid.mjs';
import { parseSvgPath, parseSvgTransform, scanlineFillSubpaths } from './svg_path.mjs';
import { clipConvexLayers, clipRadialLayers } from './svg_clip.mjs';
import { wipePolygon } from './transitions.mjs';
import { paintLayer, projectLayers } from './project.mjs';
import { drawShader } from '../shaders/webgl.mjs';
import { enabledEffects } from '../shaders/effects.mjs';
import { effectLayer, needsEffectLayer } from './effect_layers.mjs';
import { animatedImageIndex, mediaTime, videoIndex } from './media.mjs';
import { audioFrame } from './audio_timeline.mjs';
import {
  measureVtextWidth,
  measureTextWidth,
  wrapText,
  measureTextBlock,
  defaultLineHeight,
} from './textmetrics.mjs';

const Y = Yoga;

function clampByte(v) {
  const n = Math.round(Number.isFinite(v) ? v : 0);
  return n < 0 ? 0 : 255 < n ? 255 : n;
}
function clamp(v, lo, hi) {
  return v < lo ? lo : hi < v ? hi : v;
}
function applyTextTransform(text, tt) {
  if (tt === 'uppercase') return text.toUpperCase();
  if (tt === 'lowercase') return text.toLowerCase();
  if (tt === 'capitalize') return text.replace(/\b\w/g, (c) => c.toUpperCase());
  return text;
}
function resolveLineHeight(lh, fontSize) {
  if (lh == null) return defaultLineHeight(fontSize);
  if (lh <= 4) return Math.max(1, Math.round(fontSize * lh));
  return Math.max(1, Math.round(lh));
}

// ---------------------------------------------------------------------------
// 2D affine helpers (y-down screen coordinates, CSS semantics)
// ---------------------------------------------------------------------------
const IDENTITY = { a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 };
function matMul(m, n) {
  // returns m ∘ n (apply n first, then m)
  return {
    a: m.a * n.a + m.c * n.b,
    b: m.b * n.a + m.d * n.b,
    c: m.a * n.c + m.c * n.d,
    d: m.b * n.c + m.d * n.d,
    e: m.a * n.e + m.c * n.f + m.e,
    f: m.b * n.e + m.d * n.f + m.f,
  };
}
function matApply(m, x, y) {
  return [m.a * x + m.c * y + m.e, m.b * x + m.d * y + m.f];
}
const coordinate = (value,size) => typeof value === 'number' ? value : parseFloat(value)*size/100;
function transformMatrix(ops, x, y, w, h, origin) {
  let m = IDENTITY;
  const cx = x + (origin ? coordinate(origin[0],w) : w/2);
  const cy = y + (origin ? coordinate(origin[1],h) : h/2);
  for (const op of ops) {
    if (op.fn === 'translate') {
      const tx = op.x.unit === '%' ? (op.x.value / 100) * w : op.x.value;
      const ty = op.y.unit === '%' ? (op.y.value / 100) * h : op.y.value;
      m = matMul(m, { a: 1, b: 0, c: 0, d: 1, e: tx, f: ty });
    } else if (op.fn === 'scale') {
      const t1 = { a: 1, b: 0, c: 0, d: 1, e: cx, f: cy };
      const s = { a: op.x, b: 0, c: 0, d: op.y, e: 0, f: 0 };
      const t2 = { a: 1, b: 0, c: 0, d: 1, e: -cx, f: -cy };
      m = matMul(m, matMul(matMul(t1, s), t2));
    } else if (op.fn === 'rotate') {
      const rad = (op.deg * Math.PI) / 180;
      const cs = Math.cos(rad);
      const sn = Math.sin(rad);
      const t1 = { a: 1, b: 0, c: 0, d: 1, e: cx, f: cy };
      const r = { a: cs, b: sn, c: -sn, d: cs, e: 0, f: 0 };
      const t2 = { a: 1, b: 0, c: 0, d: 1, e: -cx, f: -cy };
      m = matMul(m, matMul(matMul(t1, r), t2));
    }
  }
  return m;
}

function computeGeometry(node, M) {
  const { x, y, w, h } = node;
  const [x0, y0] = matApply(M, x, y);
  const [x1, y1] = matApply(M, x + w, y);
  const [x2, y2] = matApply(M, x + w, y + h);
  const [x3, y3] = matApply(M, x, y + h);
  const rot = (Math.atan2(M.b, M.a) * 180) / Math.PI;
  const sx = Math.hypot(M.a, M.b);
  const det = M.a * M.d - M.b * M.c;
  const sy = sx > 1e-9 ? Math.abs(det) / sx : 1;
  const [cx, cy] = matApply(M, x + w / 2, y + h / 2);
  const minX = Math.min(x0, x1, x2, x3);
  const minY = Math.min(y0, y1, y2, y3);
  const maxX = Math.max(x0, x1, x2, x3);
  const maxY = Math.max(y0, y1, y2, y3);
  const axisAligned = Math.abs(M.b) < 1e-6 && Math.abs(M.c) < 1e-6;
  return {
    rot,
    sx,
    sy,
    cx,
    cy,
    axisAligned,
    bbox: { x: minX, y: minY, w: maxX - minX, h: maxY - minY },
  };
}

// ---------------------------------------------------------------------------
// Style helpers
// ---------------------------------------------------------------------------
function resolvedPadding(style) {
  return {
    top: style.paddingTop,
    right: style.paddingRight,
    bottom: style.paddingBottom,
    left: style.paddingLeft,
  };
}

function borderRadiusPx(style, w, h) {
  const br = style.borderRadius;
  if (!br) return 0;
  if (br.percent !== undefined) return (Math.min(w, h) * br.percent) / 100;
  return br.px || 0;
}

function mapFlexDirection(fd) {
  switch (fd) {
    case 'row-reverse':
      return Y.FLEX_DIRECTION_ROW_REVERSE;
    case 'column-reverse':
      return Y.FLEX_DIRECTION_COLUMN_REVERSE;
    case 'row':
      return Y.FLEX_DIRECTION_ROW;
    case 'column':
    default:
      return Y.FLEX_DIRECTION_COLUMN;
  }
}
function mapJustify(j) {
  switch (j) {
    case 'center':
      return Y.JUSTIFY_CENTER;
    case 'flex-end':
      return Y.JUSTIFY_FLEX_END;
    case 'space-between':
      return Y.JUSTIFY_SPACE_BETWEEN;
    case 'space-around':
      return Y.JUSTIFY_SPACE_AROUND;
    case 'space-evenly':
      return Y.JUSTIFY_SPACE_EVENLY;
    case 'flex-start':
    default:
      return Y.JUSTIFY_FLEX_START;
  }
}
function mapAlign(a) {
  switch (a) {
    case 'center':
      return Y.ALIGN_CENTER;
    case 'flex-end':
      return Y.ALIGN_FLEX_END;
    case 'stretch':
      return Y.ALIGN_STRETCH;
    case 'baseline':
      return Y.ALIGN_BASELINE;
    case 'flex-start':
    default:
      return Y.ALIGN_FLEX_START;
  }
}
function mapAlignSelf(a) {
  switch (a) {
    case 'auto':
      return Y.ALIGN_AUTO;
    case 'center':
      return Y.ALIGN_CENTER;
    case 'flex-end':
      return Y.ALIGN_FLEX_END;
    case 'stretch':
      return Y.ALIGN_STRETCH;
    case 'baseline':
      return Y.ALIGN_BASELINE;
    case 'flex-start':
    default:
      return Y.ALIGN_FLEX_START;
  }
}
function setDimension(y, setter, percentSetter, value) {
  if (value === undefined || value === null || value === 'auto') return;
  if (typeof value === 'number') {
    if (Number.isFinite(value)) setter.call(y, value);
  } else if (typeof value === 'string' && value.endsWith('%')) {
    const p = parseFloat(value);
    if (Number.isFinite(p)) percentSetter.call(y, p);
  }
}

function applyYogaStyle(y, style, tag) {
  // Flex direction: plain HTML blocks stack vertically; flex and inline spans flow horizontally.
  const isFlex = style.display === 'flex' || style.display === 'inline-flex';
  const isInline =
    style.display === 'inline' ||
    style.display === 'inline-block' ||
    ((tag === 'span' || tag === 'code') && (!style.display || style.display === 'inline'));
  const fd = style.flexDirection || (isFlex || isInline ? 'row' : 'column');
  y.setFlexDirection(mapFlexDirection(fd));
  if (style.flexWrap) y.setFlexWrap(style.flexWrap === 'wrap' ? Y.WRAP_WRAP : Y.WRAP_NO_WRAP);
  if (style.justifyContent) y.setJustifyContent(mapJustify(style.justifyContent));
  if (style.alignItems) y.setAlignItems(mapAlign(style.alignItems));
  if (style.alignSelf) y.setAlignSelf(mapAlignSelf(style.alignSelf));

  setDimension(y, y.setWidth, y.setWidthPercent, style.width);
  setDimension(y, y.setHeight, y.setHeightPercent, style.height);
  setDimension(y, y.setMinWidth, y.setMinWidthPercent, style.minWidth);
  setDimension(y, y.setMaxWidth, y.setMaxWidthPercent, style.maxWidth);
  setDimension(y, y.setMinHeight, y.setMinHeightPercent, style.minHeight);
  setDimension(y, y.setMaxHeight, y.setMaxHeightPercent, style.maxHeight);

  const pad = resolvedPadding(style);
  for (const [edge, key] of [[Y.EDGE_TOP, 'top'], [Y.EDGE_RIGHT, 'right'], [Y.EDGE_BOTTOM, 'bottom'], [Y.EDGE_LEFT, 'left']]) {
    const v = pad[key];
    if (v === undefined) continue;
    if (typeof v === 'number') y.setPadding(edge, v);
    else if (typeof v === 'string' && v.endsWith('%')) y.setPaddingPercent(edge, parseFloat(v));
  }
  for (const [edge, key] of [[Y.EDGE_TOP, 'marginTop'], [Y.EDGE_RIGHT, 'marginRight'], [Y.EDGE_BOTTOM, 'marginBottom'], [Y.EDGE_LEFT, 'marginLeft']]) {
    const v = style[key];
    if (v === undefined) continue;
    if (v === 'auto') y.setMarginAuto(edge);
    else if (typeof v === 'number') y.setMargin(edge, v);
    else if (typeof v === 'string' && v.endsWith('%')) y.setMarginPercent(edge, parseFloat(v));
  }
  for (const [edge, key] of [[Y.EDGE_TOP, 'borderTopWidth'], [Y.EDGE_RIGHT, 'borderRightWidth'], [Y.EDGE_BOTTOM, 'borderBottomWidth'], [Y.EDGE_LEFT, 'borderLeftWidth']]) {
    const v = style[key];
    if (typeof v === 'number' && v > 0) y.setBorder(edge, v);
  }

  if (style.position === 'absolute') {
    y.setPositionType(Y.POSITION_TYPE_ABSOLUTE);
    for (const [edge, key] of [[Y.EDGE_TOP, 'top'], [Y.EDGE_RIGHT, 'right'], [Y.EDGE_BOTTOM, 'bottom'], [Y.EDGE_LEFT, 'left']]) {
      const v = style[key];
      if (v === undefined || v === 'auto') continue;
      if (typeof v === 'number') y.setPosition(edge, v);
      else if (typeof v === 'string' && v.endsWith('%')) y.setPositionPercent(edge, parseFloat(v));
    }
  }

  if (style.flexGrow !== undefined) y.setFlexGrow(style.flexGrow);
  if (style.flexShrink !== undefined) y.setFlexShrink(style.flexShrink);
  if (style.flexBasis !== undefined) {
    if (style.flexBasis === 'auto') y.setFlexBasisAuto();
    else if (typeof style.flexBasis === 'number') y.setFlexBasis(style.flexBasis);
    else if (typeof style.flexBasis === 'string' && style.flexBasis.endsWith('%')) y.setFlexBasisPercent(parseFloat(style.flexBasis));
  }
  if (style.gap !== undefined) {
    if (typeof style.gap === 'number') y.setGap(Y.GUTTER_ALL, style.gap);
    else if (typeof style.gap === 'string' && style.gap.endsWith('%')) y.setGapPercent(Y.GUTTER_ALL, parseFloat(style.gap));
  }
  if (style.rowGap !== undefined) {
    if (typeof style.rowGap === 'number') y.setGap(Y.GUTTER_ROW, style.rowGap);
    else if (typeof style.rowGap === 'string' && style.rowGap.endsWith('%')) y.setGapPercent(Y.GUTTER_ROW, parseFloat(style.rowGap));
  }
  if (style.columnGap !== undefined) {
    if (typeof style.columnGap === 'number') y.setGap(Y.GUTTER_COLUMN, style.columnGap);
    else if (typeof style.columnGap === 'string' && style.columnGap.endsWith('%')) y.setGapPercent(Y.GUTTER_COLUMN, parseFloat(style.columnGap));
  }
  if (style.aspectRatio !== undefined) y.setAspectRatio(style.aspectRatio);
  if (style.overflow === 'hidden') y.setOverflow(Y.OVERFLOW_HIDDEN);
}

// ---------------------------------------------------------------------------
// Build layout tree
// ---------------------------------------------------------------------------
function makeTextLeaf(text, textStyle, style, fonts = null) {
  const font = fonts && fonts.enabled ? fonts.resolveFont(textStyle) : null;
  return {
    kind: 'text',
    text: applyTextTransform(String(text), textStyle.textTransform),
    textStyle,
    font,
    style: style || {},
    children: [],
    yoga: null,
  };
}

function framePath(video, index) {
  return video.prefix + (video.files?.[index] ?? String(index).padStart(4, '0') + '.' + video.extension);
}

function buildLayoutNode(hostEl, inheritedText, ctx) {
  const { assets, fonts, warn, canvasWidth, canvasHeight } = ctx;
  const tag = hostEl.tag;
  const props = hostEl.props || {};

  if (tag === '#text') {
    const t = String(hostEl.text ?? '');
    const pre = inheritedText && (inheritedText.whiteSpace === 'pre' || inheritedText.whiteSpace === 'pre-wrap');
    if (!pre && t.trim() === '') return null;
    if (t.length === 0) return null;
    return makeTextLeaf(t, inheritedText, {}, fonts);
  }
  if (tag === '#audio') {
    ctx.audioProps.push(props);
    return null;
  }
  const style = resolveStyle(props, warn);
  if (style.display === 'none') return null;
  if (props.effects!=null) enabledEffects(props.effects);
  const textStyle = getInheritedText(inheritedText, style);

  if (tag === '#star' || tag === '#noise' || tag === '#mesh3d' || tag === '#glow') {
    return { kind: 'native', nativeKind: tag.slice(1), props, style, children: [], yoga: null };
  }

  if (tag === 'img') {
    const src = props.src ?? props.path ?? '';
    const image = assets.resolveImage(src);
    let w = style.width ?? parseLength(props.width);
    let h = style.height ?? parseLength(props.height);
    if (image) {
      if (w === undefined && h === undefined) {
        w = image.width;
        h = image.height;
      } else if (w !== undefined && typeof w === 'number' && h === undefined) {
        h = Math.round((w * image.height) / image.width);
      } else if (h !== undefined && typeof h === 'number' && w === undefined) {
        w = Math.round((h * image.width) / image.height);
      }
    }
    const st = { ...style };
    if (st.width === undefined && w !== undefined) st.width = w;
    if (st.height === undefined && h !== undefined) st.height = h;
    return { kind: 'img', props, style: st, image, children: [], yoga: null };
  }

  if (tag === 'rattle-canvas') {
    const {src, width, height, fit, animated, loopBehavior, __fps:fps} = props;
    let video;
    try {
      video = assets.resolveVideo(src,{rgba:true, still:!animated, width, height, fit});
    } catch (error) {
      if (typeof props.onError !== 'function') throw error;
      props.onError(error);
      if (props.intrinsicLoop) return null;
      return {kind:'img', props, image:null, children:[], yoga:null,
        style:{width:width ?? 300, height:height ?? 150, ...style}};
    }
    const index = animated ? animatedImageIndex(video,props.__localFrame,fps,loopBehavior,props.intrinsicLoop) : 0;
    const image = index == null ? null : {width:video.width, height:video.height, path:framePath(video,index)};
    // A cleared canvas remains mounted until the enclosing sequence ends.
    return {kind:'img', props, image, children:[], yoga:null,
      style:{width:video.width, height:video.height, ...style}};
  }

  if (tag === 'video') {
    if (props.hidden || props.__localFrame < (props.from ?? 0)) return null;
    const src = props.src ?? '';
    const video = assets.resolveVideo(src, props.transparent ? {rgba:true} : {});
    if (!video) return null;
    const duration = video.seconds != null ? video.seconds * props.__fps : video.totalFrames;
    const time = mediaTime(props, duration);
    if (!time) return null;
    const index = videoIndex(video, time.frame, props.__fps);
    if (!video.files) ctx.audioProps.push({...props, __embedded:true, __videoDuration:duration, __videoOrigin:video.origin});
    const st = { ...style };
    if (st.width === undefined) st.width = props.width ?? canvasWidth;
    if (st.height === undefined) st.height = props.height ?? canvasHeight;
    return { kind: 'video', props, style: st, video, index, children: [], yoga: null };
  }

  if (tag === 'svg') {
    const vb = parseViewBox(props.viewBox);
    const st = { ...style };
    st.overflow ??= props.overflow === 'visible' ? 'visible' : 'hidden';
    if (st.width === undefined && props.width !== undefined) st.width = parseLength(props.width);
    if (st.height === undefined && props.height !== undefined) st.height = parseLength(props.height);
    if (vb && st.width === undefined) st.width = vb.w;
    if (vb && st.height === undefined) st.height = vb.h;
    return { kind: 'svg', props, style: st, textStyle, viewBox: vb, svgChildren: hostEl.children || [], children: [], yoga: null };
  }

  // Container / text element
  const rawChildren = hostEl.children || [];
  const textBits = [];
  const elemChildren = [];
  for (const ch of rawChildren) {
    if (ch.tag === '#text') {
      const rawCh = String(ch.text ?? '');
      const pre = textStyle.whiteSpace === 'pre' || textStyle.whiteSpace === 'pre-wrap';
      if (pre ? rawCh.length > 0 : rawCh.trim() !== '') textBits.push(rawCh);
    } else if (ch.tag !== '#audio') {
      elemChildren.push(ch);
    } else {
      ctx.audioProps.push(ch.props || {});
    }
  }

  if (elemChildren.length === 0 && textBits.length > 0) {
    const rawText = textBits.join('');
    const pre = textStyle.whiteSpace === 'pre' || textStyle.whiteSpace === 'pre-wrap';
    if (!pre && rawText.trim() === '') {
      return { kind: 'element', tag, props, style, children: [], yoga: null };
    }
    if (tag === 'rattle-wipe' || tag === 'rattle-plane' || tag === 'rattle-capture') {
      // Keep the clipping layer when the presentation contains a raw string.
      return {kind:'element',tag,props,style,children:[makeTextLeaf(rawText,textStyle,{},fonts)],yoga:null};
    }
    return {...makeTextLeaf(rawText,textStyle,style,fonts),tag,props};
  }

  const node = { kind: 'element', tag, props, style, children: [], yoga: null };
  for (const ch of elemChildren) {
    const built = buildLayoutNode(ch, textStyle, ctx);
    // Match the resolved radius, including Tailwind class utilities.
    if (built && ch.tag === 'rattle-solid-paint') built.style.borderRadius = style.borderRadius;
    if (built) node.children.push(built);
  }
  return node;
}

function parseViewBox(vb) {
  if (!vb) return null;
  const parts = String(vb).trim().split(/[\s,]+/).map(Number);
  if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n))) return null;
  return { x: parts[0], y: parts[1], w: parts[2], h: parts[3] };
}

function resolveGapPx(gapVal, avail) {
  if (gapVal === undefined || gapVal === null) return 0;
  if (typeof gapVal === 'number') return Number.isFinite(gapVal) ? Math.max(0, gapVal) : 0;
  if (typeof gapVal === 'string' && gapVal.endsWith('%')) {
    const p = parseFloat(gapVal);
    return Number.isFinite(p) && Number.isFinite(avail) ? Math.max(0, (p / 100) * avail) : 0;
  }
  return 0;
}

function computeGridPlan(node, contentW, contentH) {
  const style = node.style || {};
  const colGap = resolveGapPx(style.columnGap !== undefined ? style.columnGap : style.gap, contentW);
  const rowGap = resolveGapPx(style.rowGap !== undefined ? style.rowGap : style.gap, contentH);

  let colTracks = parseGridTracks(style.gridTemplateColumns);
  if (colTracks.length === 0) colTracks = [{ unit: 'fr', value: 1 }];
  const cols = resolveTrackSizes(colTracks, contentW, colGap);

  const flowChildren = [];
  const absChildren = [];
  for (const ch of node.children) {
    if (ch.style && ch.style.position === 'absolute') absChildren.push(ch);
    else flowChildren.push(ch);
  }

  const items = flowChildren.map((ch) => {
    const cs = ch.style || {};
    return {
      node: ch,
      colSpec: parseGridPlacement(cs.gridColumn, cs.gridColumnStart, cs.gridColumnEnd),
      rowSpec: parseGridPlacement(cs.gridRow, cs.gridRowStart, cs.gridRowEnd),
    };
  });
  const { placements, numRows } = placeGridItems(items, colTracks.length);

  // Measure each flow child's natural height within its column span width.
  const naturalRowH = new Array(numRows).fill(0);
  const childSpanW = new Array(placements.length);
  for (let i = 0; i < placements.length; i++) {
    const pl = placements[i];
    let cellW = 0;
    for (let c = pl.col; c < pl.col + pl.colSpan; c++) {
      cellW += cols.sizes[c] || 0;
    }
    cellW += colGap * Math.max(0, pl.colSpan - 1);
    childSpanW[i] = cellW;

    const cellY = Y.Node.create();
    cellY.setWidth(cellW);
    cellY.setFlexDirection(Y.FLEX_DIRECTION_COLUMN);
    cellY.setAlignItems(Y.ALIGN_STRETCH);
    const cy = createYogaTree(pl.node);
    cellY.insertChild(cy, 0);
    cellY.calculateLayout(cellW, undefined, Y.DIRECTION_LTR);
    const mh =
      cy.getComputedHeight() +
      cy.getComputedMargin(Y.EDGE_TOP) +
      cy.getComputedMargin(Y.EDGE_BOTTOM);
    cellY.freeRecursive();
    pl.node.yoga = null;

    if (pl.rowSpan === 1) {
      if (mh > naturalRowH[pl.row]) naturalRowH[pl.row] = mh;
    } else {
      const share = Math.max(0, (mh - rowGap * (pl.rowSpan - 1)) / pl.rowSpan);
      for (let r = pl.row; r < pl.row + pl.rowSpan; r++) {
        if (share > naturalRowH[r]) naturalRowH[r] = share;
      }
    }
  }

  // Compute row heights: explicit gridTemplateRows or auto + stretch to definite contentH.
  const rowTracksRaw = parseGridTracks(style.gridTemplateRows);
  let rowSizes;
  if (rowTracksRaw.length > 0) {
    const expanded = [];
    for (let r = 0; r < Math.max(numRows, rowTracksRaw.length); r++) {
      if (r < rowTracksRaw.length) expanded.push({ ...rowTracksRaw[r] });
      else expanded.push({ unit: 'px', value: naturalRowH[r] || 0 });
    }
    const resolved = resolveTrackSizes(expanded, contentH, rowGap);
    rowSizes = resolved.sizes.slice(0, numRows);
    for (let r = 0; r < numRows; r++) {
      if (rowTracksRaw[r] && rowTracksRaw[r].unit === 'auto') {
        rowSizes[r] = Math.max(rowSizes[r], naturalRowH[r]);
      }
    }
  } else {
    rowSizes = naturalRowH.slice();
    const totalGapY = rowGap * Math.max(0, numRows - 1);
    const naturalTotalH = rowSizes.reduce((a, b) => a + b, 0) + totalGapY;
    if (Number.isFinite(contentH) && contentH > naturalTotalH && numRows > 0) {
      // Stretch auto rows to fill definite container height (standard CSS Grid align-content: stretch).
      const extraPerRow = (contentH - naturalTotalH) / numRows;
      for (let r = 0; r < numRows; r++) rowSizes[r] += extraPerRow;
    }
  }

  const rowOffsets = new Array(numRows);
  let ry = 0;
  for (let r = 0; r < numRows; r++) {
    rowOffsets[r] = ry;
    ry += rowSizes[r] + (r < numRows - 1 ? rowGap : 0);
  }

  return {
    cols,
    colGap,
    rowGap,
    rowSizes,
    rowOffsets,
    totalH: ry,
    totalW: cols.total,
    placements,
    childSpanW,
    absChildren,
  };
}

function createYogaTree(node) {
  const y = Y.Node.create();
  node.yoga = y;
  const st = node.style || {};
  applyYogaStyle(y, st, node.tag);

  if (node.kind === 'text') {
    const ts = node.textStyle;
    const size = Math.max(1, Math.round(ts.fontSize));
    const lh = resolveLineHeight(ts.lineHeight, size);
    const text = node.text;
    const font = node.font || null;
    y.setMeasureFunc((width, widthMode, height, heightMode) => {
      const maxW = widthMode === Y.MEASURE_MODE_UNDEFINED ? Infinity : Math.max(0, width);
      const noWrap = ts.whiteSpace === 'pre' || ts.whiteSpace === 'nowrap';
      const m = measureTextBlock(text, size, noWrap ? Infinity : maxW, lh, font);
      let outW;
      if (widthMode === Y.MEASURE_MODE_EXACTLY) outW = width;
      else if (widthMode === Y.MEASURE_MODE_AT_MOST) outW = Math.min(m.width, Math.max(0, width));
      else outW = m.width;
      let outH;
      if (heightMode === Y.MEASURE_MODE_EXACTLY) outH = height;
      else if (heightMode === Y.MEASURE_MODE_AT_MOST) outH = Math.min(m.height, Math.max(0, height));
      else outH = m.height;
      return { width: outW, height: outH };
    });
    return y;
  }

  if (st.display === 'grid') {
    // Grid containers measure their own children in 2D tracks rather than via Yoga Flexbox.
    y.setMeasureFunc((width, widthMode, height, heightMode) => {
      const availW = widthMode === Y.MEASURE_MODE_UNDEFINED ? 0 : Math.max(0, width);
      const availH = heightMode === Y.MEASURE_MODE_EXACTLY ? Math.max(0, height) : NaN;
      const plan = computeGridPlan(node, availW, availH);
      let outW;
      if (widthMode === Y.MEASURE_MODE_EXACTLY) outW = width;
      else if (widthMode === Y.MEASURE_MODE_AT_MOST) outW = Math.min(Math.max(plan.totalW, availW), width);
      else outW = plan.totalW;
      let outH;
      if (heightMode === Y.MEASURE_MODE_EXACTLY) outH = height;
      else if (heightMode === Y.MEASURE_MODE_AT_MOST) outH = Math.min(plan.totalH, Math.max(0, height));
      else outH = plan.totalH;
      return { width: outW, height: outH };
    });
    return y;
  }

  for (let i = 0; i < node.children.length; i++) {
    const cy = createYogaTree(node.children[i]);
    y.insertChild(cy, i);
  }
  return y;
}

// ---------------------------------------------------------------------------
// Main entry
// ---------------------------------------------------------------------------
export function layoutHostTree(hostNodes, opts) {
  const width = opts.width;
  const height = opts.height;
  const frame = opts.frame ?? 0;
  const assets = opts.assets;
  const warnings = [];
  const warn = (m) => {
    if (!warnings.includes(m)) {
      warnings.push(m);
      if (opts.onWarning) opts.onWarning(m);
    }
  };

  const fonts = opts.fonts || null;
  const ctx = { assets, fonts, warn, canvasWidth: width, canvasHeight: height, audioProps: [] };

  const rootYoga = Y.Node.create();
  rootYoga.setWidth(width);
  rootYoga.setHeight(height);
  rootYoga.setFlexDirection(Y.FLEX_DIRECTION_COLUMN);
  rootYoga.setAlignItems(Y.ALIGN_STRETCH);

  const topNodes = [];
  for (const el of hostNodes) {
    const node = buildLayoutNode(el, DEFAULT_INHERITED_TEXT, ctx);
    if (!node) continue;
    topNodes.push(node);
    const cy = createYogaTree(node);
    rootYoga.insertChild(cy, topNodes.length - 1);
  }

  rootYoga.calculateLayout(width, height, Y.DIRECTION_LTR);

  // Promote only an opaque, full-canvas first layer. Hoisting a partial
  // background leaks its color into the transparent area around the layer.
  let bg = { top: [0, 0, 0], bottom: [0, 0, 0] };
  let bgNode = null;
  let bgNodeSkip = false;
  for (const n of topNodes) {
    const s = n.style || {};
    const y = n.yoga;
    if (n !== topNodes[0] || needsEffectLayer(n) || s.insetCrop ||
        s.borderRadius || s.transform?.length || (s.opacity ?? 1) !== 1 ||
        y.getComputedLeft() !== 0 || y.getComputedTop() !== 0 ||
        y.getComputedWidth() !== width || y.getComputedHeight() !== height) break;
    if (s.backgroundGradient) {
      const g = s.backgroundGradient;
      if (g.stops?.some(stop => stop.color?.[3] < 255)) break;
      const isSimpleVertLinear =
        g.type === 'linear' &&
        g.vertical !== false &&
        (!g.stops || g.stops.length <= 2) &&
        (!g.stops || (g.stops[0].pos <= 0.01 && g.stops[g.stops.length - 1].pos >= 0.99));
      const top = g.top || g.avg || [0, 0, 0, 255];
      const bottom = g.bottom || g.avg || [0, 0, 0, 255];
      bg = { top: [top[0], top[1], top[2]], bottom: [bottom[0], bottom[1], bottom[2]] };
      bgNode = n;
      bgNodeSkip = isSimpleVertLinear;
      break;
    }
    if (s.backgroundColor && s.backgroundColor[3] === 255) {
      const c = s.backgroundColor;
      bg = { top: [c[0], c[1], c[2]], bottom: [c[0], c[1], c[2]] };
      bgNode = n;
      bgNodeSkip = true;
      break;
    }
  }
  if (bgNode && bgNodeSkip) bgNode.skipBg = true;

  const layoutGridChildren = (node) => {
    const y = node.yoga;
    const padL = (y ? y.getComputedPadding(Y.EDGE_LEFT) + y.getComputedBorder(Y.EDGE_LEFT) : 0) || 0;
    const padR = (y ? y.getComputedPadding(Y.EDGE_RIGHT) + y.getComputedBorder(Y.EDGE_RIGHT) : 0) || 0;
    const padT = (y ? y.getComputedPadding(Y.EDGE_TOP) + y.getComputedBorder(Y.EDGE_TOP) : 0) || 0;
    const padB = (y ? y.getComputedPadding(Y.EDGE_BOTTOM) + y.getComputedBorder(Y.EDGE_BOTTOM) : 0) || 0;
    const contentW = Math.max(0, node.w - padL - padR);
    const contentH = Math.max(0, node.h - padT - padB);
    const plan = computeGridPlan(node, contentW, contentH);
    const alignItems = (node.style && node.style.alignItems) || 'stretch';
    const justifyItems = (node.style && node.style.justifyItems) || 'stretch';

    for (let i = 0; i < plan.placements.length; i++) {
      const pl = plan.placements[i];
      const cellX = plan.cols.offsets[pl.col] || 0;
      const cellW = plan.childSpanW[i];
      const cellYPos = plan.rowOffsets[pl.row] || 0;
      let cellH = 0;
      for (let r = pl.row; r < pl.row + pl.rowSpan; r++) {
        cellH += plan.rowSizes[r] || 0;
      }
      cellH += plan.rowGap * Math.max(0, pl.rowSpan - 1);

      const cellY = Y.Node.create();
      cellY.setWidth(cellW);
      cellY.setHeight(cellH);
      cellY.setFlexDirection(Y.FLEX_DIRECTION_COLUMN);
      const jMap = { start: Y.ALIGN_FLEX_START, center: Y.ALIGN_CENTER, end: Y.ALIGN_FLEX_END, stretch: Y.ALIGN_STRETCH };
      cellY.setAlignItems(jMap[justifyItems] ?? Y.ALIGN_STRETCH);
      const vMap = { 'flex-start': Y.JUSTIFY_FLEX_START, center: Y.JUSTIFY_CENTER, 'flex-end': Y.JUSTIFY_FLEX_END };
      if (vMap[alignItems] !== undefined) cellY.setJustifyContent(vMap[alignItems]);

      const cy = createYogaTree(pl.node);
      const childStyle = pl.node.style || {};
      const childAlign = childStyle.alignSelf && childStyle.alignSelf !== 'auto' ? childStyle.alignSelf : alignItems;
      if (childAlign === 'stretch' && childStyle.height === undefined) {
        cy.setFlexGrow(1);
      }
      cellY.insertChild(cy, 0);
      cellY.calculateLayout(cellW, cellH, Y.DIRECTION_LTR);
      assignLayout(pl.node, node.x + padL + cellX, node.y + padT + cellYPos);
      cellY.freeRecursive();
      pl.node.yoga = null;
    }

    if (plan.absChildren.length > 0) {
      const absBox = Y.Node.create();
      absBox.setWidth(node.w);
      absBox.setHeight(node.h);
      for (let i = 0; i < plan.absChildren.length; i++) {
        absBox.insertChild(createYogaTree(plan.absChildren[i]), i);
      }
      absBox.calculateLayout(node.w, node.h, Y.DIRECTION_LTR);
      for (const ch of plan.absChildren) {
        assignLayout(ch, node.x, node.y);
      }
      absBox.freeRecursive();
    }
  };

  const assignLayout = (node, px, py) => {
    const y = node.yoga;
    node.x = px + y.getComputedLeft();
    node.y = py + y.getComputedTop();
    node.w = y.getComputedWidth();
    node.h = y.getComputedHeight();
    if (node.kind === 'text') {
      node.padL = (y.getComputedPadding(Y.EDGE_LEFT) + y.getComputedBorder(Y.EDGE_LEFT)) || 0;
      node.padR = (y.getComputedPadding(Y.EDGE_RIGHT) + y.getComputedBorder(Y.EDGE_RIGHT)) || 0;
      node.padT = (y.getComputedPadding(Y.EDGE_TOP) + y.getComputedBorder(Y.EDGE_TOP)) || 0;
      node.padB = (y.getComputedPadding(Y.EDGE_BOTTOM) + y.getComputedBorder(Y.EDGE_BOTTOM)) || 0;
    }
    if (node.style && node.style.display === 'grid') {
      layoutGridChildren(node);
    } else {
      for (const c of node.children) assignLayout(c, node.x, node.y);
    }
  };
  for (const n of topNodes) assignLayout(n, 0, 0);
  rootYoga.freeRecursive();

  const ops = [];
  ops.push({ type: 'bg', top: bg.top, bottom: bg.bottom });

  const bgAtY = (y) => {
    const t = clamp(height > 1 ? y / height : 0, 0, 1);
    return [
      Math.round(bg.top[0] + (bg.bottom[0] - bg.top[0]) * t),
      Math.round(bg.top[1] + (bg.bottom[1] - bg.top[1]) * t),
      Math.round(bg.top[2] + (bg.bottom[2] - bg.top[2]) * t),
    ];
  };

  const viewport = {width,height,clipStack:[]};
  const intersectRect = (a, b) => {
    const x1 = Math.max(a.x, b.x);
    const y1 = Math.max(a.y, b.y);
    const x2 = Math.min(a.x + a.w, b.x + b.w);
    const y2 = Math.min(a.y + a.h, b.y + b.h);
    return { x: x1, y: y1, w: Math.max(0, x2 - x1), h: Math.max(0, y2 - y1) };
  };

  const emitNode = (node, parentM, inheritedAlpha, bgCtx, view = viewport) => {
    const {width,height,clipStack} = view;
    const style = node.style || {};
    const alphaMul = clamp(inheritedAlpha * (style.opacity ?? 1), 0, 1);

    let localM = IDENTITY;
    if (style.transform && style.transform.length) {
      localM = transformMatrix(style.transform, node.x, node.y, node.w, node.h, style.transformOrigin);
    }
    if (style.position === 'relative') {
      const left = typeof style.left === 'number' ? style.left : 0;
      const top = typeof style.top === 'number' ? style.top : 0;
      if (left || top) localM = matMul(localM, { a: 1, b: 0, c: 0, d: 1, e: left, f: top });
    }
    const M = matMul(parentM, localM);
    const geom = computeGeometry(node, M);

    // Clip in the transformed box, including its background, effects and
    // descendants. Plain CSS clipping needs no offscreen canvas or shaders.
    if (style.insetCrop) {
      const {top,right,bottom,left}=style.insetCrop;
      if (top+bottom>=1 || left+right>=1 || node.w<=0 || node.h<=0) return;
      const corners=[[left,top],[1-right,top],[1-right,1-bottom],[left,1-bottom]];
      const source={...node,style:{...style,insetCrop:null}};
      return clipped(corners,()=>emitNode(source,parentM,inheritedAlpha,bgCtx,view));
    }

    if (!node.captured && needsEffectLayer(node)) {
      if (!(geom.bbox.w>0 && geom.bbox.h>0)) return;
      const capture = (source,pad,density,w,h)=>{
        if (!geom.axisAligned || M.a<0 || M.d<0) throw new Error('Canvas effects require an axis-aligned parent');
        const first = ops.length;
        const local = {...node,w,h,captured:true,style:{...style,opacity:1,transform:null,position:'static',left:0,top:0}};
        emitNode(local,{a:density,b:0,c:0,d:density,e:(pad-node.x)*density,f:(pad-node.y)*density},1,bgCtx,source);
        return ops.splice(first);
      };
      const layer = effectLayer(node,geom,{capture,frame,fonts,assets,inlinePlanes:opts.inlinePlanes,
        alpha:clampByte(255*alphaMul)});
      if (layer) {
        ops.push(layer);
        return;
      }
    }

    if (node.tag === 'rattle-shader') {
      const {transition} = node.props;
      const box = geom.bbox;
      if (!geom.axisAligned || M.a<0 || M.d<0) throw new Error('Shader transitions require an axis-aligned parent');
      if (!(box.w>0 && box.h>0)) return;
      if (transition.progress===0 || transition.progress===1) {
        emitNode(node.children[transition.progress],M,alphaMul,bgCtx,view);
        return;
      }
      const sw = Math.max(1,Math.round(node.w));
      const sh = Math.max(1,Math.round(node.h));
      if (sw*sh>16*1024*1024) throw new Error('Shader source layer exceeds 16 megapixels');
      const capture = child=>{
        const first = ops.length;
        const source = {width:sw,height:sh,clipStack:[]};
        emitNode(child,{...IDENTITY,e:-node.x,f:-node.y},1,bgCtx,source);
        return paintLayer(ops.splice(first),source,frame,fonts,assets).data();
      };
      // The painter reuses its surface. Retain the first side until both
      // textures have been uploaded. Apply ancestor alpha and clips once.
      const outgoing = Buffer.from(capture(node.children[0]));
      const incoming = capture(node.children[1]);
      const pixels = drawShader(transition,sw,sh,outgoing,incoming);
      const op = assets.projectedImage(sw,sh,pixels,opts.inlinePlanes);
      Object.assign(op,{x:Math.round(box.x),y:Math.round(box.y),
        w:Math.max(1,Math.round(box.w)),h:Math.max(1,Math.round(box.h)),alpha:clampByte(alphaMul*255)});
      ops.push(op);
      return;
    }

    if (node.tag === 'rattle-plane') {
      if (!geom.axisAligned || M.a<0 || M.d<0) throw new Error('3D transitions require an axis-aligned parent');
      const face = node.props.face;
      if (face.progress !== (face.entering ? 1 : 0)) {
        const first = ops.length;
        if (!(geom.bbox.w>0 && geom.bbox.h>0)) return;
        const source = {width:Math.max(1,Math.round(node.w)),height:Math.max(1,Math.round(node.h)),clipStack:[]};
        if (source.width*source.height>16*1024*1024) throw new Error('3D source layer exceeds 16 megapixels');
        // Paint the entire unscaled face in its own coordinates. Ancestor clips
        // stay active on the destination, even when the face starts offscreen.
        // Placement is already in geom.bbox. Keep decoration and clipping,
        // but do not apply the same offset or transform in the local surface.
        const local = {...node,tag:'div',style:{...style,transform:null,position:'static',left:0,top:0}};
        emitNode(local,{...IDENTITY,e:-node.x,f:-node.y},inheritedAlpha,bgCtx,source);
        const vertical = face.direction==='from-top' || face.direction==='from-bottom';
        const perspective = face.perspective * (vertical ? M.d : M.a);
        const origin = style.transformOrigin;
        const pivot = origin && (vertical ? coordinate(origin[1],node.h)*M.d : coordinate(origin[0],node.w)*M.a);
        projectLayers(ops,first,{...face,perspective,pivot},geom.bbox,
          {width,height,source,frame,fonts,assets,inlinePlanes:opts.inlinePlanes});
        return;
      }
    }

    function clipped(corners,draw) {
      if (!corners.length) return;
      const polygon=corners.map(([u,v])=>matApply(M,node.x+node.w*u,node.y+node.h*v));
      const parent=clipStack.at(-1);
      if (geom.axisAligned && polygon.length===4) {
        const xs = polygon.map(p=>p[0]), ys = polygon.map(p=>p[1]);
        const pixel = n=>Math.ceil(n-0.5);
        const x = pixel(Math.min(...xs)), y = pixel(Math.min(...ys));
        const box = {x,y,w:pixel(Math.max(...xs))-x,h:pixel(Math.max(...ys))-y};
        const active = parent ? intersectRect(parent,box) : box;
        if (active.w<=0 || active.h<=0) return;
        clipStack.push(active);
        ops.push({type:'clip',...active});
        draw();
        clipStack.pop();
        ops.push(parent ? {type:'clip',...parent} : {type:'unclip'});
        return;
      }
      const first=ops.length;
      draw();
      const canvas={x:0,y:0,w:width,h:height};
      const bounds=parent ? intersectRect(canvas,parent) : canvas;
      clipConvexLayers(ops,first,polygon,bounds,parent,assets,fonts);
    }

    const wipe = node.tag === 'rattle-wipe';
    const radial = wipe && node.props.radial;
    if (wipe && !radial) {
      return clipped(wipePolygon(node.props),()=>emitNode({...node,tag:'div'},parentM,inheritedAlpha,bgCtx,view));
    }
    const firstLayer = ops.length;

    emitBoxDecor(node, geom, alphaMul, bgCtx, view);

    // Track the effective opaque background behind this subtree (used only to
    // approximate text opacity, since Rattle's VTEXT directive is opaque).
    let childBg = bgCtx;
    if (node.w > 0 && node.h > 0) {
      const s = node.style || {};
      const ownBg = s.backgroundColor && s.backgroundColor[3] >= 250 ? [s.backgroundColor[0], s.backgroundColor[1], s.backgroundColor[2]] : null;
      if (ownBg) childBg = ownBg;
      else if (s.backgroundGradient && s.backgroundGradient.avg) childBg = [s.backgroundGradient.avg[0], s.backgroundGradient.avg[1], s.backgroundGradient.avg[2]];
    }

    const shouldClip = style.overflow === 'hidden' && geom.axisAligned && node.w > 0 && node.h > 0 &&
      (node.children.length > 0 || node.kind === 'svg');
    if (shouldClip) {
      const box = {
        x: Math.round(geom.bbox.x),
        y: Math.round(geom.bbox.y),
        w: Math.max(0, Math.round(geom.bbox.w)),
        h: Math.max(0, Math.round(geom.bbox.h)),
      };
      const active = clipStack.length > 0 ? intersectRect(clipStack[clipStack.length - 1], box) : box;
      clipStack.push(active);
      ops.push({ type: 'clip', x: active.x, y: active.y, w: active.w, h: active.h });
    }

    if (node.kind === 'text') emitText(node, geom, alphaMul, childBg);
    else if (node.kind === 'img') emitImage(node, geom, alphaMul);
    else if (node.kind === 'video') emitVideo(node, geom, alphaMul);
    else if (node.kind === 'svg') {
      const first = ops.length;
      emitSvg(node, M, alphaMul);
      if (!geom.axisAligned && style.overflow === 'hidden') {
        const { x, y, w, h } = node;
        const corners = [[x,y],[x+w,y],[x+w,y+h],[x,y+h]].map(([px,py]) => matApply(M, px, py));
        const canvas = { x: 0, y: 0, w: width, h: height };
        const parent = clipStack.at(-1);
        clipConvexLayers(ops, first, corners, parent ? intersectRect(parent, canvas) : canvas, parent, assets, fonts);
      }
    }
    else if (node.kind === 'native') emitNative(node, geom, alphaMul);

    const kids = node.children
      .map((c, i) => ({ c, i }))
      .sort((a, b) => {
        const za = a.c.style && a.c.style.zIndex !== undefined ? a.c.style.zIndex : 0;
        const zb = b.c.style && b.c.style.zIndex !== undefined ? b.c.style.zIndex : 0;
        return za - zb || a.i - b.i;
      });
    for (const { c } of kids) emitNode(c, M, alphaMul, childBg, view);

    if (shouldClip) {
      clipStack.pop();
      if (clipStack.length > 0) {
        const prev = clipStack[clipStack.length - 1];
        ops.push({ type: 'clip', x: prev.x, y: prev.y, w: prev.w, h: prev.h });
      } else {
        ops.push({ type: 'unclip' });
      }
    }
    if (radial) {
      const parent = clipStack.at(-1);
      const canvas = {x:0,y:0,w:width,h:height};
      const bounds = parent ? intersectRect(canvas,parent) : canvas;
      const center = matApply(M,node.x+radial.width/2,node.y+radial.height/2);
      clipRadialLayers(ops,firstLayer,radial,M,center,bounds,parent,assets,fonts);
    }
  };

  const emitBoxDecor = (node, geom, alphaMul, bgCtx, {width,height}) => {
    if (node.w <= 0 || node.h <= 0) return;
    const style = node.style || {};
    const covered = node.skipBg && geom.axisAligned && geom.bbox.x <= 1.5 && geom.bbox.y <= 1.5 && geom.bbox.w >= width - 3 && geom.bbox.h >= height - 3;
    const bbox = geom.bbox;
    const rotated = Math.abs(geom.rot) > 0.05 && !geom.axisAligned;
    const br = style.borderRadius;
    const wScaled = node.w * geom.sx;
    const hScaled = node.h * geom.sy;
    const rBase = borderRadiusPx(style, node.w, node.h) * Math.min(geom.sx, geom.sy);
    const isCircle = !!br && (br.percent >= 49.5 || rBase >= Math.min(wScaled, hScaled) / 2 - 0.75) && Math.abs(node.w - node.h) <= 1.5;
    const axisBox = geom.axisAligned
      ? { x: bbox.x, y: bbox.y, w: bbox.w, h: bbox.h }
      : { x: geom.cx - wScaled / 2, y: geom.cy - hScaled / 2, w: wScaled, h: hScaled };

    const pushShape = (box, color, circle, radius) => {
      if (box.w < 0.5 || box.h < 0.5 || !color || color[3] <= 0) return;
      if (circle) {
        const r = Math.min(box.w, box.h) / 2;
        if (r >= 0.5) {
          ops.push({ type: 'circle', cx: Math.round(box.x + box.w / 2), cy: Math.round(box.y + box.h / 2), r: Math.round(r), color });
        }
      } else {
        ops.push({
          type: 'rect',
          x: Math.round(box.x),
          y: Math.round(box.y),
          w: Math.max(1, Math.round(box.w)),
          h: Math.max(1, Math.round(box.h)),
          radius: Math.round(clamp(radius, 0, Math.min(box.w, box.h) / 2)),
          color,
        });
      }
    };

    const cornerInset = (pos, len, r) => {
      if (r <= 0.5) return 0;
      if (pos < r) {
        const dy = r - pos;
        return r - Math.sqrt(Math.max(0, r * r - dy * dy));
      }
      if (pos > len - r) {
        const dy = pos - (len - r);
        return r - Math.sqrt(Math.max(0, r * r - dy * dy));
      }
      return 0;
    };

    const emitGradientFill = (box, grad, radius, circle) => {
      if (box.w < 0.5 || box.h < 0.5 || !grad || !grad.stops || grad.stops.length === 0) return;
      const effR = circle ? Math.min(box.w, box.h) / 2 : clamp(radius, 0, Math.min(box.w, box.h) / 2);

      if (grad.type === 'radial') {
        const cx = box.x + box.w * (grad.cxPct ?? 0.5);
        const cy = box.y + box.h * (grad.cyPct ?? 0.5);
        const maxDist = Math.max(
          Math.hypot(cx - box.x, cy - box.y),
          Math.hypot(cx - (box.x + box.w), cy - box.y),
          Math.hypot(cx - box.x, cy - (box.y + box.h)),
          Math.hypot(cx - (box.x + box.w), cy - (box.y + box.h)),
        );
        const firstStop = grad.stops[0];
        const lastStop = grad.stops[grad.stops.length - 1];
        // Native Rattle GLOW fast path for radial spotlights fading to transparent.
        if (lastStop.color[3] === 0 && firstStop.color[3] > 0) {
          const glowR = Math.max(2, Math.round(maxDist * (lastStop.pos > 0 ? lastStop.pos : 1)));
          const a = clampByte(firstStop.color[3] * alphaMul);
          if (a > 0) {
            ops.push({
              type: 'glow',
              cx: Math.round(cx),
              cy: Math.round(cy),
              radius: glowR,
              color: [firstStop.color[0], firstStop.color[1], firstStop.color[2], a],
            });
          }
          return;
        }
        // Multi-stop radial gradient: base outer color + concentric interpolated circles.
        const outerA = clampByte(lastStop.color[3] * alphaMul);
        if (outerA > 0) {
          pushShape(box, [lastStop.color[0], lastStop.color[1], lastStop.color[2], outerA], circle, effR);
        }
        const rings = 18;
        const capR = circle ? Math.min(box.w, box.h) / 2 : Math.min(maxDist, Math.max(box.w, box.h) * 0.72);
        for (let i = rings - 1; i >= 0; i--) {
          const t = i / rings;
          const col = sampleGradientStops(grad.stops, t);
          const a = clampByte(col[3] * alphaMul);
          if (a <= 0) continue;
          const rr = Math.max(1, Math.round(capR * ((i + 1) / rings)));
          ops.push({ type: 'circle', cx: Math.round(cx), cy: Math.round(cy), r: rr, color: [col[0], col[1], col[2], a] });
        }
        return;
      }

      // Linear gradient (vertical, horizontal, or arbitrary diagonal angle)
      const x0 = Math.round(box.x);
      const y0 = Math.round(box.y);
      const bw = Math.max(1, Math.round(box.w));
      const bh = Math.max(1, Math.round(box.h));

      if (grad.vertical) {
        const yEdges = [];
        const cap = Math.min(Math.floor(effR), Math.floor(bh / 2));
        if (cap > 2) {
          const capSteps = clamp(Math.ceil(cap / 2), 3, 8);
          for (let i = 0; i < capSteps; i++) yEdges.push(y0 + Math.round((cap * i) / capSteps));
          const midH = bh - cap * 2;
          const midSteps = clamp(Math.ceil(midH / 16), 8, 24);
          for (let i = 0; i < midSteps; i++) yEdges.push(y0 + cap + Math.round((midH * i) / midSteps));
          for (let i = 0; i <= capSteps; i++) yEdges.push(y0 + bh - cap + Math.round((cap * i) / capSteps));
        } else {
          const steps = clamp(Math.ceil(bh / 14), 10, 28);
          for (let i = 0; i <= steps; i++) yEdges.push(y0 + Math.round((bh * i) / steps));
        }
        for (let i = 0; i < yEdges.length - 1; i++) {
          const sy0 = yEdges[i];
          const sy1 = yEdges[i + 1];
          const sh = sy1 - sy0;
          if (sh <= 0) continue;
          const midRel = ((sy0 + sy1) * 0.5 - y0) / bh;
          const t = grad.dy >= 0 ? midRel : 1 - midRel;
          const col = sampleGradientStops(grad.stops, t);
          const a = clampByte(col[3] * alphaMul);
          if (a <= 0) continue;
          const inset = effR > 0.5 ? Math.round(cornerInset((sy0 + sy1) * 0.5 - y0, bh, effR)) : 0;
          const sx = x0 + inset;
          const sw = bw - inset * 2;
          if (sw > 0) {
            ops.push({ type: 'rect', x: sx, y: sy0, w: sw, h: sh, radius: 0, color: [col[0], col[1], col[2], a] });
          }
        }
        return;
      }

      if (grad.horizontal) {
        const xEdges = [];
        const cap = Math.min(Math.floor(effR), Math.floor(bw / 2));
        if (cap > 2) {
          const capSteps = clamp(Math.ceil(cap / 2), 3, 8);
          for (let i = 0; i < capSteps; i++) xEdges.push(x0 + Math.round((cap * i) / capSteps));
          const midW = bw - cap * 2;
          const midSteps = clamp(Math.ceil(midW / 20), 8, 22);
          for (let i = 0; i < midSteps; i++) xEdges.push(x0 + cap + Math.round((midW * i) / midSteps));
          for (let i = 0; i <= capSteps; i++) xEdges.push(x0 + bw - cap + Math.round((cap * i) / capSteps));
        } else {
          const steps = clamp(Math.ceil(bw / 16), 10, 26);
          for (let i = 0; i <= steps; i++) xEdges.push(x0 + Math.round((bw * i) / steps));
        }
        for (let i = 0; i < xEdges.length - 1; i++) {
          const sx0 = xEdges[i];
          const sx1 = xEdges[i + 1];
          const sw = sx1 - sx0;
          if (sw <= 0) continue;
          const midRel = ((sx0 + sx1) * 0.5 - x0) / bw;
          const t = grad.dx >= 0 ? midRel : 1 - midRel;
          const col = sampleGradientStops(grad.stops, t);
          const a = clampByte(col[3] * alphaMul);
          if (a <= 0) continue;
          const inset = effR > 0.5 ? Math.round(cornerInset((sx0 + sx1) * 0.5 - x0, bw, effR)) : 0;
          const sy = y0 + inset;
          const sh = bh - inset * 2;
          if (sh > 0) {
            ops.push({ type: 'rect', x: sx0, y: sy, w: sw, h: sh, radius: 0, color: [col[0], col[1], col[2], a] });
          }
        }
        return;
      }

      // Diagonal linear gradient: non-overlapping integer-aligned tile grid clipped to rounded corners.
      const nx = clamp(Math.ceil(bw / 64), 8, 16);
      const ny = clamp(Math.ceil(bh / 54), 6, 12);
      const halfSpan = Math.abs(grad.dx) * 0.5 + Math.abs(grad.dy) * 0.5 || 0.5;
      for (let iy = 0; iy < ny; iy++) {
        const ty0 = y0 + Math.round((bh * iy) / ny);
        const ty1 = y0 + Math.round((bh * (iy + 1)) / ny);
        const th = ty1 - ty0;
        if (th <= 0) continue;
        const inset = effR > 0.5 ? Math.round(cornerInset((ty0 + ty1) * 0.5 - y0, bh, effR)) : 0;
        const rowLeft = x0 + inset;
        const rowRight = x0 + bw - inset;
        if (rowRight <= rowLeft) continue;
        const vy = (iy + 0.5) / ny - 0.5;
        for (let ix = 0; ix < nx; ix++) {
          let tx0 = x0 + Math.round((bw * ix) / nx);
          let tx1 = x0 + Math.round((bw * (ix + 1)) / nx);
          if (tx0 < rowLeft) tx0 = rowLeft;
          if (tx1 > rowRight) tx1 = rowRight;
          const tw = tx1 - tx0;
          if (tw <= 0) continue;
          const vx = (ix + 0.5) / nx - 0.5;
          const proj = (vx * grad.dx + vy * grad.dy) / (2 * halfSpan) + 0.5;
          const col = sampleGradientStops(grad.stops, proj);
          const a = clampByte(col[3] * alphaMul);
          if (a <= 0) continue;
          ops.push({ type: 'rect', x: tx0, y: ty0, w: tw, h: th, radius: 0, color: [col[0], col[1], col[2], a] });
        }
      }
    };

    const emitRoundedBorderOutline = (box, radius, bw, color, circle) => {
      if (bw <= 0 || !color || color[3] <= 0) return;
      if (circle) {
        const outerR = Math.max(1, Math.round(Math.min(box.w, box.h) / 2));
        const innerR = Math.max(0, Math.round(outerR - bw));
        ops.push({
          type: 'ring',
          cx: Math.round(box.x + box.w / 2),
          cy: Math.round(box.y + box.h / 2),
          outerR,
          innerR,
          color,
        });
        return;
      }
      const x = Math.round(box.x);
      const y = Math.round(box.y);
      const w = Math.max(1, Math.round(box.w));
      const h = Math.max(1, Math.round(box.h));
      const b = Math.max(1, Math.round(bw));
      const r = Math.round(clamp(radius, 0, Math.min(w, h) / 2));
      if (r <= 1) {
        ops.push({ type: 'rect', x, y, w, h: b, radius: 0, color });
        if (h > b) ops.push({ type: 'rect', x, y: y + h - b, w, h: b, radius: 0, color });
        if (h > b * 2) {
          ops.push({ type: 'rect', x, y: y + b, w: b, h: h - b * 2, radius: 0, color });
          if (w > b) ops.push({ type: 'rect', x: x + w - b, y: y + b, w: b, h: h - b * 2, radius: 0, color });
        }
        return;
      }
      // 4 crisp straight edges between corner arcs
      if (w > r * 2) {
        ops.push({ type: 'rect', x: x + r, y, w: w - r * 2, h: b, radius: 0, color });
        ops.push({ type: 'rect', x: x + r, y: y + h - b, w: w - r * 2, h: b, radius: 0, color });
      }
      if (h > r * 2) {
        ops.push({ type: 'rect', x, y: y + r, w: b, h: h - r * 2, radius: 0, color });
        ops.push({ type: 'rect', x: x + w - b, y: y + r, w: b, h: h - r * 2, radius: 0, color });
      }
      // 4 anti-aliased quarter-circle corner arcs
      const arcR = Math.max(1, r - b * 0.5);
      const dotR = Math.max(1, Math.round(b * 0.5));
      const steps = clamp(Math.ceil(arcR * 0.55), 4, 10);
      const corners = [
        { cx: x + r, cy: y + r, a0: Math.PI, a1: 1.5 * Math.PI },
        { cx: x + w - r, cy: y + r, a0: 1.5 * Math.PI, a1: 2 * Math.PI },
        { cx: x + w - r, cy: y + h - r, a0: 0, a1: 0.5 * Math.PI },
        { cx: x + r, cy: y + h - r, a0: 0.5 * Math.PI, a1: Math.PI },
      ];
      for (const c of corners) {
        for (let i = 0; i <= steps; i++) {
          const ang = c.a0 + ((c.a1 - c.a0) * i) / steps;
          ops.push({
            type: 'circle',
            cx: Math.round(c.cx + Math.cos(ang) * arcR),
            cy: Math.round(c.cy + Math.sin(ang) * arcR),
            r: dotR,
            color,
          });
        }
      }
    };

    // 1. Soft layered box-shadow (drawn behind blur & fill)
    if (style.boxShadow && alphaMul > 0) {
      const layers = style.boxShadow.layers || [style.boxShadow];
      for (const sh of layers) {
        if (sh.inset) continue;
        const col = sh.color || [0, 0, 0, 64];
        const baseA = clamp((col[3] / 255) * alphaMul, 0, 1);
        if (baseA <= 0.004) continue;
        if (sh.blur <= 1) {
          const spread = sh.spread || 0;
          const sbox = {
            x: axisBox.x + sh.dx - spread,
            y: axisBox.y + sh.dy - spread,
            w: axisBox.w + spread * 2,
            h: axisBox.h + spread * 2,
          };
          pushShape(sbox, [col[0], col[1], col[2], clampByte(baseA * 255)], isCircle, Math.max(0, rBase + spread));
        } else {
          const rings = sh.blur >= 24 ? 3 : 2;
          const weights = [];
          let sumW = 0;
          for (let k = 1; k <= rings; k++) {
            const wgt = rings - k + 1;
            weights.push(wgt);
            sumW += wgt;
          }
          // Outermost feather shell first -> innermost dense core last
          for (let k = rings; k >= 1; k--) {
            const t = k / rings;
            const exp = (sh.spread || 0) + sh.blur * 0.62 * t;
            const layerAlpha = 1 - Math.pow(1 - baseA * 0.92, weights[k - 1] / sumW);
            const a = clampByte(layerAlpha * 255);
            if (a <= 0) continue;
            const sbox = {
              x: axisBox.x + sh.dx - exp,
              y: axisBox.y + sh.dy - exp,
              w: axisBox.w + exp * 2,
              h: axisBox.h + exp * 2,
            };
            pushShape(sbox, [col[0], col[1], col[2], a], isCircle, Math.max(0, rBase + sh.blur * 0.42 * t));
          }
        }
      }
    }

    // 2. Native backdrop-filter blur (blurs the rendered framebuffer behind this glass card)
    if (style.backdropFilter && style.backdropFilter.blur > 0 && alphaMul > 0) {
      const bx0 = clamp(Math.round(axisBox.x), 0, width);
      const by0 = clamp(Math.round(axisBox.y), 0, height);
      const bx1 = clamp(Math.round(axisBox.x + axisBox.w), 0, width);
      const by1 = clamp(Math.round(axisBox.y + axisBox.h), 0, height);
      if (bx1 > bx0 && by1 > by0) {
        ops.push({
          type: 'blur',
          x: bx0,
          y: by0,
          w: bx1 - bx0,
          h: by1 - by0,
          radius: Math.max(1, Math.round(style.backdropFilter.blur)),
        });
      }
    }

    // 3. Resolve background fill (solid color or gradient)
    const hasGradient = !covered && !!style.backgroundGradient;
    let fill = null;
    if (!covered && !hasGradient && style.backgroundColor) {
      fill = style.backgroundColor;
    }
    const fillAlpha = fill ? clampByte(fill[3] * alphaMul) : 0;
    const fillColor = fillAlpha > 0 ? [fill[0], fill[1], fill[2], fillAlpha] : null;

    const bc = style.borderColor;
    const bwTop = style.borderTopWidth || 0;
    const bwRight = style.borderRightWidth || 0;
    const bwBottom = style.borderBottomWidth || 0;
    const bwLeft = style.borderLeftWidth || 0;
    const hasBorder = !!bc && alphaMul > 0 && (bwTop || bwRight || bwBottom || bwLeft);
    const uniformBw = bwTop > 0 && bwTop === bwRight && bwRight === bwBottom && bwBottom === bwLeft ? bwTop : 0;
    const borderAlpha = bc ? clampByte(bc[3] * alphaMul) : 0;

    // Fast opaque uniform border path (preserves exact behavior for opaque cards)
    if (
      hasBorder &&
      uniformBw > 0 &&
      borderAlpha >= 250 &&
      fillColor &&
      fillColor[3] >= 250 &&
      !hasGradient &&
      !style.backdropFilter &&
      !rotated
    ) {
      const borderColor = [bc[0], bc[1], bc[2], borderAlpha];
      pushShape(axisBox, borderColor, isCircle, rBase);
      const inner = {
        x: axisBox.x + uniformBw,
        y: axisBox.y + uniformBw,
        w: axisBox.w - uniformBw * 2,
        h: axisBox.h - uniformBw * 2,
      };
      if (inner.w > 0.5 && inner.h > 0.5) {
        const innerCircle =
          isCircle || (rBase - uniformBw >= Math.min(inner.w, inner.h) / 2 - 0.5 && Math.abs(inner.w - inner.h) <= 2);
        pushShape(inner, fillColor, innerCircle, Math.max(0, rBase - uniformBw));
      }
      return;
    }

    // Draw gradient or solid fill
    if (hasGradient) {
      emitGradientFill(axisBox, style.backgroundGradient, rBase, isCircle);
    } else if (fillColor) {
      if (rotated) {
        const minSide = Math.min(wScaled, hScaled);
        const maxSide = Math.max(wScaled, hScaled);
        if (minSide <= 40 || maxSide >= minSide * 3) {
          emitRotatedDots(geom, wScaled, hScaled, node.w >= node.h, style, fillColor, alphaMul);
        } else {
          warn('rotate() on a non-image box is approximated as an axis-aligned rectangle');
          pushShape(axisBox, fillColor, false, rBase);
        }
      } else {
        pushShape(axisBox, fillColor, isCircle, rBase);
      }
    }

    // Draw border outline (preserves translucent interior & blurred backdrop!)
    if (hasBorder && borderAlpha > 0) {
      const borderColor = [bc[0], bc[1], bc[2], borderAlpha];
      if (uniformBw > 0 && !rotated) {
        emitRoundedBorderOutline(axisBox, rBase, uniformBw, borderColor, isCircle);
      } else {
        const x = Math.round(axisBox.x);
        const y = Math.round(axisBox.y);
        const w = Math.max(1, Math.round(axisBox.w));
        const h = Math.max(1, Math.round(axisBox.h));
        if (bwTop > 0) ops.push({ type: 'rect', x, y, w, h: Math.max(1, Math.round(bwTop)), radius: 0, color: borderColor });
        if (bwBottom > 0) ops.push({ type: 'rect', x, y: y + h - Math.max(1, Math.round(bwBottom)), w, h: Math.max(1, Math.round(bwBottom)), radius: 0, color: borderColor });
        if (bwLeft > 0) ops.push({ type: 'rect', x, y, w: Math.max(1, Math.round(bwLeft)), h, radius: 0, color: borderColor });
        if (bwRight > 0) ops.push({ type: 'rect', x: x + w - Math.max(1, Math.round(bwRight)), y, w: Math.max(1, Math.round(bwRight)), h, radius: 0, color: borderColor });
      }
    }
  };


  const emitRotatedDots = (geom, wScaled, hScaled, horizontal, style, color, alphaMul) => {
    const rad = (geom.rot * Math.PI) / 180;
    const dirX = horizontal ? Math.cos(rad) : -Math.sin(rad);
    const dirY = horizontal ? Math.sin(rad) : Math.cos(rad);
    const longLen = horizontal ? wScaled : hScaled;
    const shortLen = horizontal ? hScaled : wScaled;
    if (longLen <= 0 || shortLen <= 0) return;
    const dotD = Math.max(1, Math.round(shortLen));
    const dotR = dotD / 2;
    const step = Math.max(1, dotD * 0.45);
    const count = Math.max(2, Math.ceil(longLen / step) + 1);
    const half = longLen / 2;
    const a = clampByte(color[3] * 1);
    const c = [color[0], color[1], color[2], a];
    for (let i = 0; i < count; i++) {
      const t = -half + (longLen * i) / (count - 1);
      const px = geom.cx + dirX * t;
      const py = geom.cy + dirY * t;
      ops.push({ type: 'circle', cx: Math.round(px), cy: Math.round(py), r: Math.round(dotR), color: c });
    }
  };

  const emitText = (node, geom, alphaMul, bgCtx) => {
    const text = node.text;
    if (!text || text.trim() === '' || alphaMul <= 0) return;
    const ts = node.textStyle;
    const font = node.font || null;
    const baseSize = Math.max(1, Math.round(ts.fontSize));
    const sizeScale = geom.sy || 1;
    const sizePx = Math.max(1, Math.round(baseSize * sizeScale));
    const baseLh = resolveLineHeight(ts.lineHeight, baseSize);
    const scaledLh = baseLh * sizeScale;
    const padL = node.padL || 0;
    const padR = node.padR || 0;
    const padT = node.padT || 0;
    const padB = node.padB || 0;
    const innerW = Math.max(1, node.w - padL - padR);
    const preserveSpace = ts.whiteSpace === 'pre' || ts.whiteSpace === 'pre-wrap';
    const noWrap = ts.whiteSpace === 'pre' || ts.whiteSpace === 'nowrap';
    const lines = noWrap ? String(text).split('\n') : wrapText(text, baseSize, innerW, font);
    const col = ts.color || [0, 0, 0, 255];
    const a = clampByte(col[3] * alphaMul);
    if (a <= 0) return;
    if (Math.abs(geom.rot) > 0.05) warn('rotate() on text is not supported; text stays horizontal');
    const outerBox = geom.axisAligned
      ? geom.bbox
      : { x: geom.cx - (node.w * geom.sx) / 2, y: geom.cy - (node.h * geom.sy) / 2, w: node.w * geom.sx, h: node.h * geom.sy };
    const sx = geom.sx || 1;
    const sy = geom.sy || 1;
    const box = {
      x: outerBox.x + padL * sx,
      y: outerBox.y + padT * sy,
      w: Math.max(1, outerBox.w - (padL + padR) * sx),
      h: Math.max(1, outerBox.h - (padT + padB) * sy),
    };
    const st = node.style || {};
    const flexCenterH = st.display === 'flex' && st.justifyContent === 'center';
    const flexEndH = st.display === 'flex' && st.justifyContent === 'flex-end';
    const effAlign =
      ts.textAlign && ts.textAlign !== 'left'
        ? ts.textAlign
        : flexCenterH
          ? 'center'
          : flexEndH
            ? 'right'
            : 'left';
    const totalTextH = lines.length * scaledLh;
    const flexVertOff =
      st.display === 'flex' && st.alignItems === 'center'
        ? (box.h - totalTextH) / 2
        : st.display === 'flex' && st.alignItems === 'flex-end'
          ? box.h - totalTextH
          : 0;

    if (font) {
      const alignCode = effAlign === 'center' ? 1 : effAlign === 'right' ? 2 : 0;
      const glyphSpan = font.ascentPx(sizePx) + font.descentPx(sizePx);
      for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        if (!line) continue;
        let anchorX;
        if (alignCode === 1) anchorX = box.x + box.w / 2;
        else if (alignCode === 2) anchorX = box.x + box.w;
        else anchorX = box.x;
        const yTop = box.y + flexVertOff + i * scaledLh + (scaledLh - glyphSpan) / 2;
        ops.push({
          type: 'ttftext',
          fontId: font.id,
          align: alignCode,
          text: line,
          preserveSpace,
          x: Math.round(anchorX),
          y: Math.round(yTop),
          sizePx,
          color: [col[0], col[1], col[2], a],
        });
      }
      return;
    }

    // VTEXT has no alpha channel in the DSL: approximate translucency by
    // blending the glyph colour toward the effective background behind it.
    let drawColor = [col[0], col[1], col[2]];
    if (a < 255) {
      const bgc = bgCtx || bgAtY(box.y);
      const t = a / 255;
      drawColor = [
        Math.round(bgc[0] + (col[0] - bgc[0]) * t),
        Math.round(bgc[1] + (col[1] - bgc[1]) * t),
        Math.round(bgc[2] + (col[2] - bgc[2]) * t),
      ];
    }
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (!line) continue;
      const lineW = measureVtextWidth(line, sizePx);
      let cx;
      if (effAlign === 'center') cx = box.x + box.w / 2;
      else if (effAlign === 'right') cx = box.x + box.w - lineW / 2;
      else cx = box.x + lineW / 2;
      const yTop = box.y + flexVertOff + i * scaledLh + (scaledLh - sizePx) / 2;
      ops.push({
        type: 'text',
        text: line,
        preserveSpace,
        cx: Math.round(cx),
        y: Math.round(yTop),
        sizePx,
        color: [drawColor[0], drawColor[1], drawColor[2], 255],
      });
    }
  };

  const emitImageLike = (path, node, geom, alphaMul, intrinsic) => {
    if (!path || alphaMul <= 0) return;
    const alpha = clampByte(255 * alphaMul);
    if (alpha <= 0) return;
    const style = node.style || {};
    const rotated = Math.abs(geom.rot) > 0.05 && !geom.axisAligned;
    if (rotated) {
      const iw = (intrinsic && intrinsic.width) || Math.max(1, Math.round(node.w));
      const scalePct = clamp(Math.round((node.w / iw) * geom.sx * 100), 1, 4000);
      ops.push({
        type: 'sprite',
        path,
        cx: Math.round(geom.cx),
        cy: Math.round(geom.cy),
        scalePct,
        rotDeg: Math.round(geom.rot * 100) / 100,
        alpha,
      });
      return;
    }
    const wScaled = node.w * geom.sx;
    const hScaled = node.h * geom.sy;
    const x = Math.round(geom.axisAligned ? geom.bbox.x : geom.cx - wScaled / 2);
    const y = Math.round(geom.axisAligned ? geom.bbox.y : geom.cy - hScaled / 2);
    const w = Math.max(1, Math.round(geom.axisAligned ? geom.bbox.w : wScaled));
    const h = Math.max(1, Math.round(geom.axisAligned ? geom.bbox.h : hScaled));
    const br = style.borderRadius;
    if (br && (br.px > 0 || br.percent > 0)) {
      const rBase = borderRadiusPx(style, node.w, node.h) * Math.min(geom.sx, geom.sy);
      const circle = (br.percent >= 49.5 || rBase >= Math.min(w, h) / 2 - 0.75) && Math.abs(w - h) <= 2;
      const mask = circle ? 1 : clamp(Math.round(rBase), 2, 4000);
      ops.push({ type: 'imgmask', path, x, y, w, h, alpha, mask });
    } else {
      ops.push({ type: 'img', path, x, y, w, h, alpha });
    }
  };

  const emitImage = (node, geom, alphaMul) => {
    if (!node.image) return;
    emitImageLike(node.image.path, node, geom, alphaMul, node.image);
  };

  const emitVideo = (node, geom, alphaMul) => {
    const {video, index} = node;
    const path = framePath(video,index);
    emitImageLike(path, node, geom, alphaMul, video);
  };

  const SvgColor = (v, fallback, currentCol) => {
    if (v == null || v === 'none' || v === 'transparent') return null;
    if (String(v).trim().toLowerCase() === 'currentcolor') {
      return currentCol || [255, 255, 255, 255];
    }
    const c = parseColor(v);
    return c || fallback;
  };

  const emitSvg = (node, world, alphaMul) => {
    const props = node.props || {};
    const vb = node.viewBox;
    if (node.w <= 0 || node.h <= 0 || (vb && (vb.w <= 0 || vb.h <= 0))) return;
    // Fit the viewBox in local coordinates before applying ancestor and CSS
    // transforms. Fitting into the transformed bounding box loses rotation.
    const viewport = { ...IDENTITY, e: node.x, f: node.y };
    if (vb) {
      const [align, fit] = String(props.preserveAspectRatio || 'xMidYMid meet').trim().split(/\s+/);
      viewport.a = node.w / vb.w;
      viewport.d = node.h / vb.h;
      if (align !== 'none') {
        const match = /^x(Min|Mid|Max)Y(Min|Mid|Max)$/.exec(align);
        const fraction = { Min: 0, Mid: 0.5, Max: 1 };
        const scale = (fit === 'slice' ? Math.max : Math.min)(viewport.a, viewport.d);
        viewport.a = viewport.d = scale;
        viewport.e += (node.w - vb.w * scale) * fraction[match?.[1] ?? 'Mid'];
        viewport.f += (node.h - vb.h * scale) * fraction[match?.[2] ?? 'Mid'];
      }
      viewport.e -= vb.x * viewport.a;
      viewport.f -= vb.y * viewport.d;
    }
    const currentCol = (node.textStyle && node.textStyle.color) || [255, 255, 255, 255];
    const baseM = matMul(world, viewport);

    const toColor = (v, opacity) => {
      const c = SvgColor(v, null, currentCol);
      if (!c) return null;
      return [c[0], c[1], c[2], clampByte(c[3] * (opacity ?? 1) * alphaMul)];
    };

    const emitDotLine = (x1, y1, x2, y2, sw, color, skipFirst = false) => {
      const dx = x2 - x1;
      const dy = y2 - y1;
      const len = Math.hypot(dx, dy);
      const r = Math.max(1, Math.round(sw / 2));
      if (len < 0.5) {
        if (!skipFirst) ops.push({ type: 'circle', cx: Math.round(x1), cy: Math.round(y1), r, color });
        return;
      }
      // Fast path: axis-aligned horizontal/vertical lines emit 1 crisp RECT instead of hundreds of circles!
      if (Math.abs(dy) <= 0.6) {
        const lx = Math.round(Math.min(x1, x2));
        const lw = Math.max(1, Math.round(Math.abs(dx)));
        const lh = Math.max(1, Math.round(sw));
        ops.push({ type: 'rect', x: lx, y: Math.round((y1 + y2) * 0.5 - lh * 0.5), w: lw, h: lh, radius: 0, color });
        return;
      }
      if (Math.abs(dx) <= 0.6) {
        const ly = Math.round(Math.min(y1, y2));
        const lh = Math.max(1, Math.round(Math.abs(dy)));
        const lw = Math.max(1, Math.round(sw));
        ops.push({ type: 'rect', x: Math.round((x1 + x2) * 0.5 - lw * 0.5), y: ly, w: lw, h: lh, radius: 0, color });
        return;
      }
      const step = Math.max(1.2, sw * 0.45);
      const count = Math.max(2, Math.ceil(len / step) + 1);
      const startIdx = skipFirst ? 1 : 0;
      for (let i = startIdx; i < count; i++) {
        const t = i / (count - 1);
        ops.push({ type: 'circle', cx: Math.round(x1 + dx * t), cy: Math.round(y1 + dy * t), r, color });
      }
    };

    const emitEllipseFill = (cx, cy, rx, ry, color) => {
      if (rx <= 0.5 || ry <= 0.5 || !color || color[3] <= 0) return;
      if (Math.abs(rx - ry) <= 1.2) {
        ops.push({ type: 'circle', cx: Math.round(cx), cy: Math.round(cy), r: Math.max(1, Math.round((rx + ry) * 0.5)), color });
        return;
      }
      const yMin = Math.floor(cy - ry);
      const yMax = Math.ceil(cy + ry);
      const rows = Math.max(1, yMax - yMin);
      const step = rows > 200 ? rows / 200 : 1;
      for (let yy = yMin; yy < yMax; yy += step) {
        const dy = (yy + step * 0.5 - cy) / ry;
        if (Math.abs(dy) >= 1) continue;
        const halfW = rx * Math.sqrt(Math.max(0, 1 - dy * dy));
        const x0 = Math.round(cx - halfW);
        const x1 = Math.round(cx + halfW);
        if (x1 > x0) {
          ops.push({ type: 'rect', x: x0, y: Math.round(yy), w: x1 - x0, h: Math.max(1, Math.ceil(step)), radius: 0, color });
        }
      }
    };

    const rootStyle = props.style ?? {};
    const rootState = {
      fill: rootStyle.fill ?? props.fill ?? '#000',
      stroke: rootStyle.stroke ?? props.stroke,
      strokeWidth: rootStyle.strokeWidth ?? props.strokeWidth,
      strokeDasharray: rootStyle.strokeDasharray ?? props.strokeDasharray,
      strokeDashoffset: rootStyle.strokeDashoffset ?? props.strokeDashoffset,
      fillOpacity: parseFloat(rootStyle.fillOpacity ?? props.fillOpacity ?? 1),
      strokeOpacity: parseFloat(rootStyle.strokeOpacity ?? props.strokeOpacity ?? 1),
      fillRule: rootStyle.fillRule ?? props.fillRule ?? 'nonzero',
      opacity: props.opacity !== undefined ? parseFloat(props.opacity) : 1,
      fontSize: props.fontSize ?? (node.textStyle && node.textStyle.fontSize) ?? 16,
      fontWeight: props.fontWeight ?? (node.textStyle && node.textStyle.fontWeight) ?? 400,
      fontFamily: props.fontFamily ?? (node.textStyle && node.textStyle.fontFamily) ?? 'sans-serif',
      textAnchor: props.textAnchor ?? 'start',
      dominantBaseline: props.dominantBaseline ?? 'alphabetic',
      M: baseM,
    };

    const collectSvgText = (el) => {
      if (!el) return '';
      if (el.tag === '#text') return String(el.text ?? '');
      let sOut = '';
      for (const ch of el.children || []) sOut += collectSvgText(ch);
      return sOut;
    };

    const parseSvgWeight = (w) => {
      if (typeof w === 'number') return w;
      const s0 = String(w ?? '').trim().toLowerCase();
      if (s0 === 'bold' || s0 === 'bolder') return 700;
      if (s0 === 'normal' || s0 === 'lighter') return 400;
      const n = parseInt(s0, 10);
      return Number.isFinite(n) ? n : 400;
    };

    // Carry dash phase across corners and tessellated curves. Each subpath
    // starts a new pattern. The closing segment continues that pattern.
    const strokePoints = (points, closed, sw, color, state, scale) => {
      if (points.length < 2 || !color?.[3] || !Number.isFinite(sw) || sw <= 0) return;
      const parts = String(state.strokeDasharray ?? 'none').trim().split(/[\s,]+/).map(n => parseFloat(n) * scale);
      const pattern = parts.length % 2 ? [...parts, ...parts] : parts;
      const period = pattern.reduce((a, b) => a + b, 0);
      const dashed = Number.isFinite(period) && period >= 0.5 && pattern.every(n => n >= 0);
      const offset = (parseFloat(state.strokeDashoffset) || 0) * scale;
      let distance = 0;
      for (let i = 1; i < points.length + Number(closed); i++) {
        const [x, y] = points[i - 1];
        const [x2, y2] = points[i % points.length];
        const dx = x2 - x, dy = y2 - y;
        const len = Math.hypot(dx, dy);
        if (!len || !Number.isFinite(len)) continue;
        if (!dashed) {
          emitDotLine(x, y, x2, y2, sw, color, i > 1);
          continue;
        }
        let pos = -(((offset + distance) % period + period) % period);
        for (let j = 0; pos < len; j = (j + 1) % pattern.length) {
          const end = pos + pattern[j];
          const a = Math.max(0, pos), b = Math.min(len, end);
          if (j % 2 === 0 && b - a > 1e-9) {
            emitDotLine(x + dx * a / len, y + dy * a / len, x + dx * b / len, y + dy * b / len, sw, color);
          }
          pos = end;
        }
        distance += len;
      }
    };

    const walk = (el, inherited) => {
      let tag = el.tag;
      let p = el.props || {};
      const stInline = p.style && typeof p.style === 'object' ? p.style : {};
      const op = inherited.opacity * parseFloat(stInline.opacity ?? p.opacity ?? 1);
      const fillVal = stInline.fill ?? p.fill ?? inherited.fill;
      const strokeVal = stInline.stroke ?? p.stroke ?? inherited.stroke;
      const strokeWidthVal = stInline.strokeWidth ?? p.strokeWidth ?? inherited.strokeWidth;
      const fillOp = parseFloat(stInline.fillOpacity ?? p.fillOpacity ?? inherited.fillOpacity);
      const strokeOp = parseFloat(stInline.strokeOpacity ?? p.strokeOpacity ?? inherited.strokeOpacity);
      const fillRule = stInline.fillRule ?? p.fillRule ?? inherited.fillRule;
      const fontSizeVal = p.fontSize ?? stInline.fontSize ?? inherited.fontSize;
      const fontWeightVal = p.fontWeight ?? stInline.fontWeight ?? inherited.fontWeight;
      const fontFamilyVal = p.fontFamily ?? stInline.fontFamily ?? inherited.fontFamily;
      const textAnchorVal = p.textAnchor ?? stInline.textAnchor ?? inherited.textAnchor;
      const dominantBaselineVal = p.dominantBaseline ?? stInline.dominantBaseline ?? inherited.dominantBaseline;
      const localM = p.transform ? parseSvgTransform(p.transform) : IDENTITY;
      const curM = p.transform ? matMul(inherited.M, localM) : inherited.M;
      const curScale = Math.hypot(curM.a, curM.b);
      if (!curScale || !Number.isFinite(curScale)) return;

      const nextState = {
        fill: fillVal,
        stroke: strokeVal,
        strokeWidth: strokeWidthVal,
        strokeDasharray: stInline.strokeDasharray ?? p.strokeDasharray ?? inherited.strokeDasharray,
        strokeDashoffset: stInline.strokeDashoffset ?? p.strokeDashoffset ?? inherited.strokeDashoffset,
        fillOpacity: fillOp,
        strokeOpacity: strokeOp,
        fillRule,
        opacity: op,
        fontSize: fontSizeVal,
        fontWeight: fontWeightVal,
        fontFamily: fontFamilyVal,
        textAnchor: textAnchorVal,
        dominantBaseline: dominantBaselineVal,
        M: curM,
      };

      if (tag === 'g' || tag === 'svg') {
        for (const ch of el.children || []) walk(ch, nextState);
        return;
      }

      if (tag === 'defs' || tag === 'linearGradient' || tag === 'radialGradient' || tag === 'clipPath' || tag === 'title') {
        return;
      }

      // Two diagonal corners are insufficient for a rotated rectangle.
      // Reuse the path tessellator for non-axis-aligned primitive outlines.
      if (Math.abs(curM.b) > 1e-6 || Math.abs(curM.c) > 1e-6 || nextState.strokeDasharray) {
        if (tag === 'rect') {
          const x = parseFloat(p.x) || 0, y = parseFloat(p.y) || 0;
          const w = parseFloat(p.width), h = parseFloat(p.height);
          if (!(w > 0 && h > 0)) return;
          const rx = clamp(parseFloat(p.rx ?? p.ry) || 0, 0, w / 2);
          const ry = clamp(parseFloat(p.ry ?? p.rx) || 0, 0, h / 2);
          const arc = `A${rx} ${ry} 0 0 1`;
          const d = rx && ry
            ? `M${x+rx} ${y} H${x+w-rx} ${arc} ${x+w} ${y+ry} V${y+h-ry} ${arc} ${x+w-rx} ${y+h} H${x+rx} ${arc} ${x} ${y+h-ry} V${y+ry} ${arc} ${x+rx} ${y} Z`
            : `M${x} ${y} h${w} v${h} h${-w} Z`;
          p = { ...p, d };
          tag = 'path';
        } else if (tag === 'circle' || tag === 'ellipse') {
          const x = parseFloat(p.cx) || 0, y = parseFloat(p.cy) || 0;
          const rx = parseFloat(tag === 'circle' ? p.r : p.rx);
          const ry = parseFloat(tag === 'circle' ? p.r : p.ry);
          if (!(rx > 0 && ry > 0)) return;
          const arc = `A${rx} ${ry} 0 0 1`;
          p = { ...p, d: `M${x+rx} ${y} ${arc} ${x-rx} ${y} ${arc} ${x+rx} ${y} Z` };
          tag = 'path';
        }
      }

      if (tag === 'rect') {
        const x0 = parseFloat(p.x) || 0;
        const y0 = parseFloat(p.y) || 0;
        const w0 = parseFloat(p.width) || 0;
        const h0 = parseFloat(p.height) || 0;
        if (w0 <= 0 || h0 <= 0) return;
        const [rx, ry] = matApply(curM, x0, y0);
        const [rx2, ry2] = matApply(curM, x0 + w0, y0 + h0);
        const rw = Math.abs(rx2 - rx);
        const rh = Math.abs(ry2 - ry);
        const left = Math.min(rx, rx2);
        const top = Math.min(ry, ry2);
        const fill = toColor(fillVal, op * fillOp);
        const radius = (parseFloat(p.rx ?? p.ry ?? 0) || 0) * curScale;
        if (fill && fill[3] > 0) {
          if (radius >= Math.min(rw, rh) / 2 - 0.5 && Math.abs(rw - rh) <= 1.5) {
            ops.push({ type: 'circle', cx: Math.round(left + rw / 2), cy: Math.round(top + rh / 2), r: Math.round(Math.min(rw, rh) / 2), color: fill });
          } else {
            ops.push({ type: 'rect', x: Math.round(left), y: Math.round(top), w: Math.max(1, Math.round(rw)), h: Math.max(1, Math.round(rh)), radius: Math.round(radius), color: fill });
          }
        }
        const stroke = toColor(strokeVal, op * strokeOp);
        if (stroke && stroke[3] > 0 && parseFloat(strokeWidthVal ?? 1) > 0) {
          const sw = Math.max(1, Math.round(parseFloat(strokeWidthVal ?? 1) * curScale));
          ops.push({ type: 'rect', x: Math.round(left), y: Math.round(top), w: Math.max(1, Math.round(rw)), h: sw, radius: 0, color: stroke });
          ops.push({ type: 'rect', x: Math.round(left), y: Math.round(top + rh - sw), w: Math.max(1, Math.round(rw)), h: sw, radius: 0, color: stroke });
          ops.push({ type: 'rect', x: Math.round(left), y: Math.round(top), w: sw, h: Math.max(1, Math.round(rh)), radius: 0, color: stroke });
          ops.push({ type: 'rect', x: Math.round(left + rw - sw), y: Math.round(top), w: sw, h: Math.max(1, Math.round(rh)), radius: 0, color: stroke });
        }
        return;
      }

      if (tag === 'circle' || tag === 'ellipse') {
        const cx0 = parseFloat(p.cx) || 0;
        const cy0 = parseFloat(p.cy) || 0;
        const [cx, cy] = matApply(curM, cx0, cy0);
        const sxLocal = Math.hypot(curM.a, curM.b);
        const syLocal = Math.hypot(curM.c, curM.d);
        const rx = (parseFloat(tag === 'circle' ? p.r : p.rx) || 0) * sxLocal;
        const ry = (parseFloat(tag === 'circle' ? p.r : p.ry) || 0) * syLocal;
        const fill = toColor(fillVal, op * fillOp);
        if (fill && fill[3] > 0 && rx > 0 && ry > 0) {
          emitEllipseFill(cx, cy, rx, ry, fill);
        }
        const stroke = toColor(strokeVal, op * strokeOp);
        if (stroke && stroke[3] > 0 && rx > 0 && ry > 0 && parseFloat(strokeWidthVal ?? 1) > 0) {
          const sw = Math.max(1, parseFloat(strokeWidthVal ?? 1) * curScale);
          if (Math.abs(rx - ry) <= 1.2) {
            const outerR = Math.max(1, Math.round((rx + ry) * 0.5 + sw * 0.5));
            const innerR = Math.max(0, Math.round((rx + ry) * 0.5 - sw * 0.5));
            ops.push({ type: 'ring', cx: Math.round(cx), cy: Math.round(cy), outerR, innerR, color: stroke });
          } else {
            const steps = Math.max(20, Math.round((2 * Math.PI * Math.max(rx, ry)) / Math.max(1, sw * 0.5)));
            const dotR = Math.max(1, Math.round(sw / 2));
            for (let i = 0; i < steps; i++) {
              const a = (i / steps) * 2 * Math.PI;
              ops.push({ type: 'circle', cx: Math.round(cx + Math.cos(a) * rx), cy: Math.round(cy + Math.sin(a) * ry), r: dotR, color: stroke });
            }
          }
        }
        return;
      }

      if (tag === 'line') {
        const [x1, y1] = matApply(curM, parseFloat(p.x1) || 0, parseFloat(p.y1) || 0);
        const [x2, y2] = matApply(curM, parseFloat(p.x2) || 0, parseFloat(p.y2) || 0);
        const stroke = toColor(strokeVal, op * strokeOp);
        strokePoints([[x1, y1], [x2, y2]], false, parseFloat(strokeWidthVal ?? 1) * curScale, stroke, nextState, curScale);
        return;
      }

      if (tag === 'polyline' || tag === 'polygon') {
        const nums = String(p.points || '').trim().split(/[\s,]+/).map(Number);
        const pts = [];
        for (let i = 0; i + 1 < nums.length; i += 2) {
          if (Number.isFinite(nums[i]) && Number.isFinite(nums[i + 1])) {
            pts.push(matApply(curM, nums[i], nums[i + 1]));
          }
        }
        const stroke = toColor(strokeVal, op * strokeOp);
        const fill = toColor(fillVal, op * fillOp);
        const sw = parseFloat(strokeWidthVal ?? 1) * curScale;
        if (fill && fill[3] > 0 && pts.length >= 3) {
          const spans = scanlineFillSubpaths([{ points: pts, closed: true }], fillRule);
          for (const sp of spans) {
            ops.push({ type: 'rect', x: sp.x, y: sp.y, w: sp.w, h: sp.h, radius: 0, color: fill });
          }
        }
        strokePoints(pts, tag === 'polygon', sw, stroke, nextState, curScale);
        return;
      }

      if (tag === 'path') {
        const dStr = p.d;
        if (!dStr) return;
        const rawSubs = parseSvgPath(String(dStr), { scale: curScale });
        if (rawSubs.length === 0) return;
        const subpaths = rawSubs.map((sub) => ({
          closed: sub.closed,
          points: sub.points.map(([px, py]) => matApply(curM, px, py)),
        }));
        const fill = toColor(fillVal, op * fillOp);
        if (fill && fill[3] > 0) {
          const spans = scanlineFillSubpaths(subpaths, fillRule);
          for (const sp of spans) {
            ops.push({ type: 'rect', x: sp.x, y: sp.y, w: sp.w, h: sp.h, radius: 0, color: fill });
          }
        }
        const stroke = toColor(strokeVal, op * strokeOp);
        if (stroke && stroke[3] > 0) {
          const sw = parseFloat(strokeWidthVal ?? 1) * curScale;
          for (const sub of subpaths) {
            strokePoints(sub.points, sub.closed, sw, stroke, nextState, curScale);
          }
        }
        return;
      }

      if (tag === 'text') {
        const txt = collectSvgText(el).replace(/\s+/g, ' ').trim();
        if (!txt) return;
        const [tx, ty] = matApply(curM, parseFloat(p.x) || 0, parseFloat(p.y) || 0);
        const sizePx = Math.max(1, Math.round((parseFloat(fontSizeVal) || 16) * curScale));
        const fillCol = toColor(fillVal !== undefined ? fillVal : 'currentColor', op * fillOp);
        if (!fillCol || fillCol[3] <= 0) return;
        const anchor = String(textAnchorVal || 'start').toLowerCase();
        const baseline = String(dominantBaselineVal || 'alphabetic').toLowerCase();
        const svgFont =
          fonts && fonts.enabled
            ? fonts.resolveFont({ fontFamily: fontFamilyVal, fontWeight: parseSvgWeight(fontWeightVal) })
            : null;
        if (svgFont) {
          const alignCode = anchor === 'middle' ? 1 : anchor === 'end' ? 2 : 0;
          const asc = svgFont.ascentPx(sizePx);
          const desc = svgFont.descentPx(sizePx);
          let yTop;
          if (baseline === 'hanging' || baseline === 'text-before-edge') yTop = ty;
          else if (baseline === 'middle' || baseline === 'central') yTop = ty - (asc + desc) / 2;
          else yTop = ty - asc;
          ops.push({
            type: 'ttftext',
            fontId: svgFont.id,
            align: alignCode,
            text: txt,
            preserveSpace: false,
            x: Math.round(tx),
            y: Math.round(yTop),
            sizePx,
            color: fillCol,
          });
        } else {
          const lineW = measureVtextWidth(txt, sizePx);
          let cx = tx + lineW / 2;
          if (anchor === 'middle') cx = tx;
          else if (anchor === 'end') cx = tx - lineW / 2;
          let yTop = ty - sizePx * 0.82;
          if (baseline === 'hanging' || baseline === 'text-before-edge') yTop = ty;
          else if (baseline === 'middle' || baseline === 'central') yTop = ty - sizePx * 0.5;
          ops.push({
            type: 'text',
            text: txt,
            preserveSpace: false,
            cx: Math.round(cx),
            y: Math.round(yTop),
            sizePx,
            color: [fillCol[0], fillCol[1], fillCol[2], 255],
          });
        }
        return;
      }
    };

    for (const ch of node.svgChildren || []) walk(ch, rootState);
  };

  const emitNative = (node, geom, alphaMul) => {
    const p = node.props || {};
    const style = node.style || {};
    const kind = node.nativeKind;
    if (kind === 'star') {
      const color = parseColor(p.color) || [124, 58, 237, 255];
      const alpha = clampByte((p.alpha !== undefined ? parseFloat(p.alpha) : color[3] / 255) * alphaMul * 255);
      const outerR = p.outerR ?? p.outerRadius ?? p.radius ?? Math.min(node.w, node.h) / 2;
      const innerR = p.innerR ?? p.innerRadius ?? outerR * 0.5;
      ops.push({
        type: 'star',
        cx: Math.round(geom.cx),
        cy: Math.round(geom.cy),
        outerR: Math.round(outerR),
        innerR: Math.round(innerR),
        pts: Math.max(3, Math.round(p.points ?? p.pts ?? 5)),
        rot: 0,
        color: [color[0], color[1], color[2], alpha],
      });
      return;
    }
    if (kind === 'glow') {
      const color = parseColor(p.color) || [124, 58, 237, 255];
      const alpha = clampByte((p.alpha !== undefined ? parseFloat(p.alpha) : color[3] / 255) * alphaMul * 255);
      const radius = p.radius ?? Math.max(node.w, node.h) / 2;
      ops.push({ type: 'glow', cx: Math.round(p.cx ?? geom.cx), cy: Math.round(p.cy ?? geom.cy), radius: Math.round(radius), color: [color[0], color[1], color[2], alpha] });
      return;
    }
    if (kind === 'noise') {
      const a = parseColor(p.colorA ?? p.color1 ?? '#7c3aed') || [124, 58, 237, 255];
      const b = parseColor(p.colorB ?? p.color2 ?? '#22d3ee') || [34, 211, 238, 255];
      const alpha = clampByte((p.alpha !== undefined ? parseFloat(p.alpha) : p.opacity !== undefined ? parseFloat(p.opacity) : 0.37) * alphaMul * 255);
      ops.push({
        type: 'noise',
        seed: Math.round(clamp(Number(p.seed ?? 42), 0, 65535)),
        scaleShift: Math.round(clamp(Number(p.scaleShift ?? p.scale ?? 4), 1, 8)),
        c1: [a[0], a[1], a[2]],
        c2: [b[0], b[1], b[2]],
        alpha,
      });
      return;
    }
    if (kind === 'mesh3d') {
      const kmap = { cube: 0, octahedron: 1, pyramid: 2, diamond: 3, gridfloor: 4, grid: 4 };
      const kindId = typeof p.kind === 'string' ? kmap[p.kind.toLowerCase()] ?? 0 : 0;
      const base = parseColor(p.color ?? p.baseColor ?? '#7c3aed') || [124, 58, 237, 255];
      const wire = parseColor(p.wireColor ?? p.wire ?? '#22d3ee') || [34, 211, 238, 255];
      ops.push({
        type: 'mesh3d',
        kindId,
        cx: Math.round(p.cx ?? geom.cx),
        cy: Math.round(p.cy ?? geom.cy),
        scale: Math.round(clamp(Number(p.scale ?? 82), 12, 240)),
        rx: Math.round(clamp(Number(p.rxSpeed ?? 3), -40, 40)),
        ry: Math.round(clamp(Number(p.rySpeed ?? 5), -40, 40)),
        base: [base[0], base[1], base[2]],
        wire: [wire[0], wire[1], wire[2]],
      });
    }
  };

  for (const n of topNodes) emitNode(n, IDENTITY, 1, bgAtY(n.y));

  const audioOps = opts.muted ? [] : ctx.audioProps.map(ap => audioFrame(ap, assets, frame)).filter(Boolean);

  return { ops, audioOps, warnings, frame };
}

export { clampByte };
