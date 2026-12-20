"""Fast, exact .rscene DSL parser, frame-interpolated layout geometry & collision detector.

Matches the native Remotion-Rattle DSL semantics (CONFIG, BG, GLOW, RECT, CIRCLE,
TEXT, VTEXT, SPRITE, FADE, BLUR, MESH_BG, ORB, SCORE, AUDIO, AUDIO_FILE, etc.)
and reads 14-byte QOI headers for exact SPRITE bounding boxes in microseconds.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


SAFE_MARGIN_RATIO = 0.05  # 5% broadcast title-safe margin
ACTION_SAFE_RATIO = 0.035  # 3.5% action-safe margin


def _parse_tokens(rest: str) -> list[tuple[str, Any]]:
    """Tokenize directive arguments into ('int', int), ('string', str), or ('word', str)."""
    tokens: list[tuple[str, Any]] = []
    i = 0
    n = len(rest)
    while i < n:
        ch = rest[i]
        if ch in " \t\r":
            i += 1
            continue
        if ch == '"':
            i += 1
            buf: list[str] = []
            while i < n:
                c = rest[i]
                if c == "\\" and i + 1 < n:
                    nxt = rest[i + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}.get(nxt, nxt))
                    i += 2
                    continue
                if c == '"':
                    i += 1
                    break
                buf.append(c)
                i += 1
            tokens.append(("string", "".join(buf)))
            continue
        j = i
        while j < n and rest[j] not in " \t\r":
            j += 1
        word = rest[i:j]
        i = j
        if re.fullmatch(r"-?\d+", word):
            tokens.append(("int", int(word)))
        else:
            tokens.append(("word", word))
    return tokens


def eval_ease(local: int, dur: int, fps: int, ease_id: int) -> float:
    """Evaluate Remotion-Rattle easing curve in [0.0, 1.0+] (matches dsl.rt)."""
    if dur <= 1:
        return 1.0
    t = max(0.0, min(1.0, local / float(dur - 1)))
    if ease_id == 1:  # QuadOut
        inv = 1.0 - t
        return 1.0 - inv * inv
    if ease_id == 2:  # CubicInOut
        if t < 0.5:
            return 4.0 * t * t * t
        u = -2.0 * t + 2.0
        return 1.0 - (u * u * u) / 2.0
    if ease_id == 3:  # Spring (snappy)
        sec = local / float(max(1, fps))
        return 1.0 - math.exp(-10.0 * sec) * math.cos(14.0 * sec)
    if ease_id == 4:  # Smoothstep
        return t * t * (3.0 - 2.0 * t)
    return t


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _read_qoi_dims(path: str, asset_root: str | Path | None = None) -> tuple[int, int] | None:
    """Read (width, height) from a QOI file's 14-byte header without decoding pixels."""
    candidates: list[Path] = []
    p = Path(path)
    if p.is_absolute():
        candidates.append(p)
    else:
        if asset_root is not None:
            candidates.append(Path(asset_root) / p)
        candidates.append(p)
    for cand in candidates:
        try:
            if cand.is_file():
                with cand.open("rb") as fh:
                    hdr = fh.read(14)
                if len(hdr) == 14 and hdr[:4] == b"qoif":
                    _, w, h, _, _ = struct.unpack(">4sIIBB", hdr)
                    if w > 0 and h > 0:
                        return int(w), int(h)
        except OSError:
            continue
    return None


@dataclass
class Directive:
    line_no: int
    kind: str
    raw: str
    ints: list[int] = field(default_factory=list)
    strings: list[str] = field(default_factory=list)
    words: list[str] = field(default_factory=list)

    @property
    def start_frame(self) -> int:
        return self.ints[0] if len(self.ints) >= 1 else 0

    @property
    def duration_frames(self) -> int:
        return self.ints[1] if len(self.ints) >= 2 else 0

    @property
    def end_frame(self) -> int:
        return self.start_frame + self.duration_frames

    def active_at(self, frame: int) -> bool:
        return self.start_frame <= frame < self.end_frame


@dataclass
class BoxElement:
    """Resolved per-frame visual bounding box & metadata for a directive."""

    line_no: int
    kind: str
    x0: float
    y0: float
    x1: float
    y1: float
    color: tuple[int, int, int] | None = None
    alpha: int = 255
    text: str = ""
    path: str = ""
    is_large: bool = False
    is_background: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def area(self) -> float:
        return self.width * self.height

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.line_no,
            "kind": self.kind,
            "bbox": [round(self.x0, 1), round(self.y0, 1), round(self.x1, 1), round(self.y1, 1)],
            "width": round(self.width, 1),
            "height": round(self.height, 1),
            "color": list(self.color) if self.color else None,
            "alpha": self.alpha,
            "text": self.text or None,
            "path": self.path or None,
            "is_large": self.is_large,
        }


@dataclass
class ParsedScene:
    width: int = 640
    height: int = 360
    fps: int = 30
    duration: int = 120
    lines: list[str] = field(default_factory=list)
    directives: list[Directive] = field(default_factory=list)
    asset_root: str | None = None
    _qoi_cache: dict[str, tuple[int, int] | None] = field(default_factory=dict, repr=False)

    def sprite_dims(self, path: str) -> tuple[int, int] | None:
        if path not in self._qoi_cache:
            self._qoi_cache[path] = _read_qoi_dims(path, self.asset_root)
        return self._qoi_cache[path]

    def has_opening_fade(self, window_frames: int = 8) -> bool:
        for d in self.directives:
            if d.kind == "FADE" and d.start_frame <= window_frames:
                # FADE from dur r g b a0 a1 ease -> fade-in has a0 > a1
                if len(d.ints) >= 7 and d.ints[5] > d.ints[6]:
                    return True
            if d.kind == "SPRITE" and d.start_frame <= 4 and len(d.ints) >= 11:
                if d.ints[9] < 40 and d.ints[10] >= 200:
                    return True
        return False

    def elements_at(self, frame: int) -> list[BoxElement]:
        """Resolve active TEXT, VTEXT, RECT, SPRITE, GLOW, CIRCLE bounding boxes at `frame`."""
        out: list[BoxElement] = []
        W, H = self.width, self.height
        max_w = W - 32 if W > 32 else W

        for d in self.directives:
            if not d.active_at(frame):
                continue
            local = frame - d.start_frame
            dur = d.duration_frames

            if d.kind == "TEXT" and len(d.ints) >= 10:
                cx, y0_start, y1_end, req_scale = d.ints[2], d.ints[3], d.ints[4], d.ints[5]
                r, g, b, ease_id = d.ints[6], d.ints[7], d.ints[8], d.ints[9]
                txt = d.strings[-1] if d.strings else ""
                t = eval_ease(local, dur, self.fps, ease_id)
                ty = lerp(y0_start, y1_end, t)
                # Matches draw_text_centered_smooth in text.rt: cx is horizontal center, y is top-y
                n_chars = max(1, len(txt))
                sc = max(1, req_scale)
                while sc > 1 and n_chars * 6 * sc > max_w:
                    sc -= 1
                tw = float(n_chars * 6 * sc)
                th = float(7 * sc)
                out.append(
                    BoxElement(
                        line_no=d.line_no,
                        kind="TEXT",
                        x0=cx - tw / 2.0,
                        y0=ty,
                        x1=cx + tw / 2.0,
                        y1=ty + th,
                        color=(r, g, b),
                        alpha=255,
                        text=txt,
                        is_large=(sc >= 4 or th >= 24.0),
                        meta={"cx": cx, "ty": ty, "scale": sc, "req_scale": req_scale},
                    )
                )

            elif d.kind == "VTEXT" and len(d.ints) >= 10:
                cx, y0, y1, req_sz = d.ints[2], d.ints[3], d.ints[4], d.ints[5]
                r, g, b, ease_id = d.ints[6], d.ints[7], d.ints[8], d.ints[9]
                txt = d.strings[-1] if d.strings else ""
                t = eval_ease(local, dur, self.fps, ease_id)
                cy = lerp(y0, y1, t)
                n_chars = max(1, len(txt))
                sz = max(8, req_sz)
                while sz > 8 and int(n_chars * 0.62 * sz) > max_w:
                    sz -= 1
                tw = float(n_chars * 0.62 * sz)
                th = float(sz)
                out.append(
                    BoxElement(
                        line_no=d.line_no,
                        kind="VTEXT",
                        x0=cx - tw / 2.0,
                        y0=cy - th / 2.0,
                        x1=cx + tw / 2.0,
                        y1=cy + th / 2.0,
                        color=(r, g, b),
                        alpha=255,
                        text=txt,
                        is_large=(sz >= 24),
                        meta={"cx": cx, "cy": cy, "size": sz},
                    )
                )

            elif d.kind == "RECT" and len(d.ints) >= 14:
                x0, y0, x1, y1, rw, rh, rad = d.ints[2:9]
                r, g, b, a, ease_id = d.ints[9:14]
                t = eval_ease(local, dur, self.fps, ease_id)
                rx = lerp(x0, x1, t)
                ry = lerp(y0, y1, t)
                is_bg_rect = (rw >= W * 0.92 and rh >= H * 0.92)
                out.append(
                    BoxElement(
                        line_no=d.line_no,
                        kind="RECT",
                        x0=rx,
                        y0=ry,
                        x1=rx + rw,
                        y1=ry + rh,
                        color=(r, g, b),
                        alpha=a,
                        is_large=True,
                        is_background=is_bg_rect,
                        meta={"radius": rad},
                    )
                )

            elif d.kind == "SPRITE" and len(d.ints) >= 13:
                cx0, cy0, cx1, cy1, s0, s1 = d.ints[2:8]
                a0, a1, blend, ease_id = d.ints[9], d.ints[10], d.ints[11], d.ints[12]
                path = d.strings[-1] if d.strings else ""
                t = eval_ease(local, dur, self.fps, ease_id)
                cx = lerp(cx0, cx1, t)
                cy = lerp(cy0, cy1, t)
                scale = max(0.01, lerp(s0, s1, t) / 100.0)
                alpha = int(max(0, min(255, round(lerp(a0, a1, t)))))
                dims = self.sprite_dims(path)
                sw, sh = (dims[0] * scale, dims[1] * scale) if dims else (W * 0.4 * scale, H * 0.2 * scale)
                fname = Path(path).name.lower()
                is_bg_sprite = fname.startswith("bg_") or (sw >= W * 0.95 and sh >= H * 0.95)
                out.append(
                    BoxElement(
                        line_no=d.line_no,
                        kind="SPRITE",
                        x0=cx - sw / 2.0,
                        y0=cy - sh / 2.0,
                        x1=cx + sw / 2.0,
                        y1=cy + sh / 2.0,
                        color=None,
                        alpha=alpha,
                        path=path,
                        is_large=True,
                        is_background=is_bg_sprite,
                        meta={"cx": cx, "cy": cy, "scale_pct": round(scale * 100, 1), "blend": blend},
                    )
                )

            elif d.kind == "GLOW" and len(d.ints) >= 9:
                cx, cy, rad = d.ints[2], d.ints[3], d.ints[4]
                r, g, b, a = d.ints[5], d.ints[6], d.ints[7], d.ints[8]
                out.append(
                    BoxElement(
                        line_no=d.line_no,
                        kind="GLOW",
                        x0=cx - rad,
                        y0=cy - rad,
                        x1=cx + rad,
                        y1=cy + rad,
                        color=(r, g, b),
                        alpha=a,
                        is_large=True,
                        is_background=True,
                        meta={"cx": cx, "cy": cy, "radius": rad},
                    )
                )

            elif d.kind == "BG" and len(d.ints) >= 8:
                r1, g1, b1, r2, g2, b2 = d.ints[2:8]
                out.append(
                    BoxElement(
                        line_no=d.line_no,
                        kind="BG",
                        x0=0.0,
                        y0=0.0,
                        x1=float(W),
                        y1=float(H),
                        color=((r1 + r2) // 2, (g1 + g2) // 2, (b1 + b2) // 2),
                        alpha=255,
                        is_background=True,
                        meta={"top_rgb": [r1, g1, b1], "bottom_rgb": [r2, g2, b2]},
                    )
                )

        return out


def parse_rscene(scene_text: str, asset_root: str | Path | None = None) -> ParsedScene:
    """Parse an `.rscene` source string into a `ParsedScene`."""
    lines = scene_text.splitlines()
    parsed = ParsedScene(
        lines=lines,
        asset_root=str(asset_root) if asset_root is not None else None,
    )
    for line_no, raw in enumerate(lines, 1):
        stripped = raw.lstrip(" \t")
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split(None, 1)
        kw = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        tokens = _parse_tokens(rest)
        ints = [v for t, v in tokens if t == "int"]
        strings = [v for t, v in tokens if t == "string"]
        words = [v for t, v in tokens if t == "word"]
        if kw == "CONFIG" and len(ints) >= 4 and all(v >= 1 for v in ints[:4]):
            parsed.width, parsed.height, parsed.fps, parsed.duration = ints[:4]
        parsed.directives.append(
            Directive(
                line_no=line_no,
                kind=kw,
                raw=raw,
                ints=ints,
                strings=strings,
                words=words,
            )
        )
    return parsed


def _box_intersection(a: BoxElement, b: BoxElement) -> tuple[float, float]:
    """Return (intersection_area, iou) between two bounding boxes."""
    ix0 = max(a.x0, b.x0)
    iy0 = max(a.y0, b.y0)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0, 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = a.area + b.area - inter
    iou = inter / union if union > 0 else 0.0
    return inter, iou


def check_layout(
    scene_text: str,
    asset_root: str | Path | None = None,
    safe_margin_ratio: float = SAFE_MARGIN_RATIO,
    sample_step: int | None = None,
) -> dict[str, Any]:
    """Run static safe-margin, out-of-bounds clipping, and text-overlap collision check on an .rscene.

    Returns a structured dict with issues, per-violation auto_patch suggestions, and layout_score (0-100).
    """
    scene = parse_rscene(scene_text, asset_root=asset_root)
    W, H = scene.width, scene.height
    mx = W * safe_margin_ratio
    my = H * safe_margin_ratio
    safe_rect = (mx, my, W - mx, H - my)

    if sample_step is None:
        sample_step = max(1, scene.duration // 180) if scene.duration > 180 else 1

    # Always sample frame boundaries of directives plus uniform grid
    sample_frames: set[int] = set(range(0, scene.duration, sample_step))
    if scene.duration > 0:
        sample_frames.add(scene.duration - 1)
    for d in scene.directives:
        if d.kind in ("TEXT", "VTEXT", "RECT", "SPRITE") and d.duration_frames > 0:
            s = max(0, min(scene.duration - 1, d.start_frame))
            m = max(0, min(scene.duration - 1, d.start_frame + d.duration_frames // 2))
            e = max(0, min(scene.duration - 1, d.end_frame - 1))
            sample_frames.update((s, m, e))

    oob_by_line: dict[int, dict[str, Any]] = {}
    safe_by_line: dict[int, dict[str, Any]] = {}
    overlaps_by_pair: dict[tuple[int, int], dict[str, Any]] = {}

    for f in sorted(sample_frames):
        elems = scene.elements_at(f)
        # 1. Check out-of-bounds and 5% title-safe margin
        for el in elems:
            if el.is_background or el.kind not in ("TEXT", "VTEXT", "RECT", "SPRITE"):
                continue
            if el.alpha < (120 if el.kind == "SPRITE" else 25):
                continue

            # Out-of-bounds clipping
            oob_edges: list[str] = []
            if el.x0 < 0.0:
                oob_edges.append("left")
            if el.y0 < 0.0:
                oob_edges.append("top")
            if el.x1 > W:
                oob_edges.append("right")
            if el.y1 > H:
                oob_edges.append("bottom")

            if oob_edges:
                prev = oob_by_line.get(el.line_no)
                overflow = max(0.0, -el.x0, -el.y0, el.x1 - W, el.y1 - H)
                if prev is None or overflow > prev["overflow_px"]:
                    oob_by_line[el.line_no] = {
                        "line": el.line_no,
                        "kind": el.kind,
                        "frame": f,
                        "edges": oob_edges,
                        "overflow_px": round(overflow, 1),
                        "bbox": [round(el.x0, 1), round(el.y0, 1), round(el.x1, 1), round(el.y1, 1)],
                        "text": el.text or Path(el.path).name,
                    }
                continue  # OOB supersedes title-safe violation for the same line

            # Title-safe 5% margin violation (primarily for TEXT/VTEXT and non-bg SPRITE/RECT)
            if el.kind in ("TEXT", "VTEXT", "SPRITE"):
                safe_edges: list[str] = []
                if el.x0 < safe_rect[0]:
                    safe_edges.append("left")
                if el.y0 < safe_rect[1]:
                    safe_edges.append("top")
                if el.x1 > safe_rect[2]:
                    safe_edges.append("right")
                if el.y1 > safe_rect[3]:
                    safe_edges.append("bottom")
                if safe_edges:
                    intrusion = max(
                        0.0,
                        safe_rect[0] - el.x0,
                        safe_rect[1] - el.y0,
                        el.x1 - safe_rect[2],
                        el.y1 - safe_rect[3],
                    )
                    # Ignore tiny < 2px floating-point rounding touches on sprites
                    if intrusion >= 2.0:
                        prev = safe_by_line.get(el.line_no)
                        if prev is None or intrusion > prev["intrusion_px"]:
                            safe_by_line[el.line_no] = {
                                "line": el.line_no,
                                "kind": el.kind,
                                "frame": f,
                                "edges": safe_edges,
                                "intrusion_px": round(intrusion, 1),
                                "bbox": [round(el.x0, 1), round(el.y0, 1), round(el.x1, 1), round(el.y1, 1)],
                                "text": el.text or Path(el.path).name,
                            }

        # 2. Check unintended overlapping text boxes (TEXT / VTEXT)
        text_elems = [el for el in elems if el.kind in ("TEXT", "VTEXT") and el.alpha >= 25]
        for i in range(len(text_elems)):
            for j in range(i + 1, len(text_elems)):
                a, b = text_elems[i], text_elems[j]
                inter, iou = _box_intersection(a, b)
                if inter > 0.0:
                    key = (min(a.line_no, b.line_no), max(a.line_no, b.line_no))
                    prev = overlaps_by_pair.get(key)
                    if prev is None or inter > prev["overlap_area_px"]:
                        overlaps_by_pair[key] = {
                            "line_a": a.line_no,
                            "line_b": b.line_no,
                            "text_a": a.text,
                            "text_b": b.text,
                            "frame": f,
                            "overlap_area_px": round(inter, 1),
                            "iou": round(iou, 3),
                            "bbox_a": [round(a.x0, 1), round(a.y0, 1), round(a.x1, 1), round(a.y1, 1)],
                            "bbox_b": [round(b.x0, 1), round(b.y0, 1), round(b.x1, 1), round(b.y1, 1)],
                        }

    recommendations: list[dict[str, Any]] = []
    for item in oob_by_line.values():
        recommendations.append({
            "severity": "critical",
            "code": "LAYOUT_OUT_OF_BOUNDS",
            "frame": item["frame"],
            "issue": (
                f"Line {item['line']} ({item['kind']} {item['text']!r}) clips outside canvas "
                f"on {', '.join(item['edges'])} edge(s) by {item['overflow_px']}px"
            ),
            "metric": item,
            "auto_patch": {
                "action": "clamp_to_safe_margin",
                "line": item["line"],
                "kind": item["kind"],
                "safe_margin_ratio": safe_margin_ratio,
            },
        })

    for item in safe_by_line.values():
        recommendations.append({
            "severity": "warning",
            "code": "LAYOUT_SAFE_MARGIN",
            "frame": item["frame"],
            "issue": (
                f"Line {item['line']} ({item['kind']} {item['text']!r}) violates {int(safe_margin_ratio*100)}% "
                f"title-safe margin on {', '.join(item['edges'])} edge(s) by {item['intrusion_px']}px"
            ),
            "metric": item,
            "auto_patch": {
                "action": "clamp_to_safe_margin",
                "line": item["line"],
                "kind": item["kind"],
                "safe_margin_ratio": safe_margin_ratio,
            },
        })

    for item in overlaps_by_pair.values():
        recommendations.append({
            "severity": "critical",
            "code": "LAYOUT_TEXT_OVERLAP",
            "frame": item["frame"],
            "issue": (
                f"Text collision between line {item['line_a']} ({item['text_a']!r}) and "
                f"line {item['line_b']} ({item['text_b']!r}): IoU={item['iou']}, area={item['overlap_area_px']}px^2"
            ),
            "metric": item,
            "auto_patch": {
                "action": "separate_overlapping_text",
                "line_a": item["line_a"],
                "line_b": item["line_b"],
                "min_gap_px": 16,
            },
        })

    # Score calculation (0-100)
    score = 100.0
    score -= min(50.0, 22.0 * len(oob_by_line))
    score -= min(30.0, 10.0 * len(safe_by_line))
    score -= min(40.0, 20.0 * len(overlaps_by_pair))
    score = max(0.0, round(score, 1))

    return {
        "width": W,
        "height": H,
        "fps": scene.fps,
        "duration": scene.duration,
        "safe_margin_ratio": safe_margin_ratio,
        "safe_rect": [round(v, 1) for v in safe_rect],
        "sampled_frames": len(sample_frames),
        "out_of_bounds": list(oob_by_line.values()),
        "safe_margin_violations": list(safe_by_line.values()),
        "text_overlaps": list(overlaps_by_pair.values()),
        "has_opening_fade": scene.has_opening_fade(),
        "layout_score": score,
        "passed": len(oob_by_line) == 0 and len(safe_by_line) == 0 and len(overlaps_by_pair) == 0,
        "recommendations": recommendations,
    }
