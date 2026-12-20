#!/usr/bin/env python3
"""Generate deterministic synthetic Bodymovin JSON fixtures for Lottie edge cases.

Outputs (under fixtures/synthetic/):
  anim_transform.json              cubic temporal easing, rotation, scale, anchor, group transform
  bezier_shape_color_opacity.json  freeform bezier path + animated fill color + opacity
  trim_path.json                   trim path `tm` 0->100% on a stroked circle
  repeater_precomp_solid_parent.json  repeater, precomp flattening, solid layer, parent hierarchy
  text_basic.json                  text layer (PIL/rscene VTEXT fallback)
"""
from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "fixtures" / "synthetic"


def _static(v):
    return {"a": 0, "k": v}


def _anim(keys):
    """keys: list of (t, s, o, i, h) where o/i optional dicts with x/y lists."""
    k = []
    for item in keys:
        t, s = item[0], item[1]
        kf = {"t": t, "s": s}
        if len(item) > 2 and item[2] is not None:
            kf["o"] = item[2]
        if len(item) > 3 and item[3] is not None:
            kf["i"] = item[3]
        if len(item) > 4 and item[4]:
            kf["h"] = 1
        k.append(kf)
    return {"a": 1, "k": k}


def _transform(a=(0, 0), p=(0, 0), s=(100, 100), r=0, o=100):
    def prop(v):
        return v if isinstance(v, dict) else _static(v)
    return {
        "o": prop(o), "r": prop(r), "p": prop(list(p)), "a": prop(list(a)),
        "s": prop(list(s)), "sk": _static(0), "sa": _static(0),
    }


def _group(items, tr=None):
    it = list(items)
    if tr is None:
        tr = _transform()
    tr_item = {"ty": "tr", "nm": "Transform"}
    tr_item.update(tr)
    it.append(tr_item)
    return {"ty": "gr", "nm": "Group", "it": it}


def _shape_layer(ind, shapes, ks=None, ip=0, op=60, parent=None, nm="shape"):
    layer = {
        "ddd": 0, "ind": ind, "ty": 4, "nm": nm, "sr": 1,
        "ks": ks or _transform(), "ao": 0, "shapes": shapes,
        "ip": ip, "op": op, "st": 0, "bm": 0,
    }
    if parent is not None:
        layer["parent"] = parent
    return layer


def _null_layer(ind, ks=None, ip=0, op=60, parent=None, nm="null"):
    layer = {
        "ddd": 0, "ind": ind, "ty": 3, "nm": nm, "sr": 1,
        "ks": ks or _transform(), "ao": 0, "ip": ip, "op": op, "st": 0,
    }
    if parent is not None:
        layer["parent"] = parent
    return layer


def _base(w, h, fr, op, layers, assets=None, nm="synthetic", ip=0):
    return {
        "v": "5.7.4", "fr": fr, "ip": ip, "op": op, "w": w, "h": h,
        "nm": nm, "ddd": 0, "assets": assets or [], "layers": layers,
    }


# 1) animated position (cubic temporal tangents) + rotation + scale + anchor + group transform
O_TANGENT = {"x": [0.2], "y": [0.9]}
I_TANGENT = {"x": [0.75], "y": [0.35]}


def anim_transform():
    layer_ks = {
        "o": _static(100),
        "r": _anim([
            # 0deg -> 90deg, linear-ish easing
            (0, [0], {"x": [0.5], "y": [0.5]}, {"x": [0.5], "y": [0.5]}),
            (30, [90]),
        ]),
        "p": _anim([
            (0, [40, 100], O_TANGENT, I_TANGENT),
            (20, [160, 100]),
        ]),
        "a": _static([14, 10]),
        "s": _anim([
            (0, [100, 100], {"x": [0.4], "y": [0.2]}, {"x": [0.6], "y": [0.8]}),
            (20, [140, 70]),
        ]),
    }
    ellipse = {"ty": "el", "nm": "Dot", "p": _static([0, 0]), "s": _static([40, 40]),
               "d": 1}
    fill = {"ty": "fl", "nm": "Fill", "c": _static([1, 0, 0, 1]), "o": _static(100),
            "r": 1, "bm": 0}
    grp_tr = {
        "o": _anim([(0, [100], {"x": [0.5], "y": [0.5]}, {"x": [0.5], "y": [0.5]}),
                    (20, [50])]),
        "r": _anim([(0, [0], {"x": [0.5], "y": [0.5]}, {"x": [0.5], "y": [0.5]}),
                    (20, [30])]),
        "p": _anim([(0, [0, 0], {"x": [0.5], "y": [0.5]}, {"x": [0.5], "y": [0.5]}),
                    (20, [12, -8])]),
        "a": _static([0, 0]),
        "s": _static([100, 100]),
    }
    grp = _group([ellipse, fill], grp_tr)
    layer = _shape_layer(1, [grp], ks=layer_ks, op=40)
    return _base(200, 200, 30, 40, [layer], nm="anim_transform")


# 2) bezier path with tangents + animated fill color + opacity animation
def bezier_color_opacity():
    # closed curved blob (3 vertices with in/out tangents)
    shape = {
        "ty": "sh", "nm": "Blob",
        "ks": _static({
            "i": [[-18, 10], [-22, -14], [20, 12]],
            "o": [[18, 10], [22, -14], [-20, 12]],
            "v": [[30, 70], [80, 20], [130, 70]],
            "c": True,
        }),
    }
    fill = {
        "ty": "fl", "nm": "Fill",
        "c": _anim([
            (0, [1, 0, 0, 1], {"x": [0.4], "y": [0.0]}, {"x": [0.6], "y": [1.0]}),
            (30, [0, 0, 1, 1]),
        ]),
        "o": _anim([
            (0, [100], {"x": [0.4], "y": [0.0]}, {"x": [0.6], "y": [1.0]}),
            (30, [10]),
        ]),
        "r": 1, "bm": 0,
    }
    grp = _group([shape, fill])
    layer = _shape_layer(1, [grp], op=45)
    return _base(160, 120, 30, 45, [layer], nm="bezier_color_opacity")


# 3) trim path animated end 0 -> 100% on a stroked closed circle
def trim_path():
    # 4-vertex closed bezier circle radius 44 centered at 64,64 (kappa handles)
    cx, cy, r = 64.0, 64.0, 44.0
    k = r * 0.5522847498
    shape = {
        "ty": "sh", "nm": "CirclePath",
        "ks": _static({
            "i": [[-k, 0], [0, -k], [k, 0], [0, k]],
            "o": [[k, 0], [0, k], [-k, 0], [0, -k]],
            "v": [[cx, cy - r], [cx + r, cy], [cx, cy + r], [cx - r, cy]],
            "c": True,
        }),
    }
    stroke = {
        "ty": "st", "nm": "Stroke",
        "c": _static([0, 0.8, 0.2, 1]), "o": _static(100), "w": _static(8),
        "lc": 2, "lj": 2, "ml": 4, "bm": 0,
    }
    trim = {
        "ty": "tm", "nm": "Trim",
        "s": _static(0),
        "e": _anim([
            (0, [0], {"x": [0.5], "y": [0.5]}, {"x": [0.5], "y": [0.5]}),
            (30, [100]),
        ]),
        "o": _static(0), "m": 1,
    }
    grp = _group([shape, stroke, trim])
    layer = _shape_layer(1, [grp], op=40)
    return _base(128, 128, 30, 40, [layer], nm="trim_path")


# 4) repeater + precomp flattening + solid layer + parent hierarchy
def repeater_precomp_solid_parent():
    # precomp asset: blue rect 20x20 at local (10,10) -> (10..30, 10..30)
    rect = {"ty": "rc", "nm": "Rect", "p": _static([20, 20]), "s": _static([20, 20]),
            "r": _static(0), "d": 1}
    blue = {"ty": "fl", "nm": "Blue", "c": _static([0, 0.25, 1, 1]), "o": _static(100),
            "r": 1, "bm": 0}
    child_grp = _group([rect, blue])
    child_layer = _shape_layer(1, [child_grp], ip=0, op=60, nm="precomp_child")
    comp_asset = {"id": "comp_1", "layers": [child_layer]}

    # precomp layer at parent coords p=[100,100], anchor [0,0] -> rect at 110..130
    precomp_ks = _transform(a=(0, 0), p=(100, 100), s=(100, 100), r=0, o=100)
    precomp = {
        "ddd": 0, "ind": 1, "ty": 0, "nm": "Precomp", "refId": "comp_1",
        "sr": 1, "ks": precomp_ks, "ao": 0, "w": 200, "h": 200,
        "ip": 0, "op": 60, "st": 0, "bm": 0,
    }

    # repeater: 3 red ellipses spaced 18px along x from (20,160)
    dot = {"ty": "el", "nm": "Dot", "p": _static([0, 0]), "s": _static([12, 12]), "d": 1}
    red = {"ty": "fl", "nm": "Red", "c": _static([1, 0, 0, 1]), "o": _static(100),
           "r": 1, "bm": 0}
    rp = {
        "ty": "rp", "nm": "Repeater",
        "c": _static(3), "o": _static(0), "m": 1,
        "tr": {
            "ty": "tr", "p": _static([18, 0]), "a": _static([0, 0]),
            "s": _static([100, 100]), "r": _static(0), "o": _static(100),
            "so": _static(100), "eo": _static(100),
        },
    }
    rep_grp = _group([dot, red, rp], _transform(p=(20, 160)))
    rep_layer = _shape_layer(2, [rep_grp], op=60, nm="repeater_layer")

    # parent null + solid layer child: null p=(40,50), scale 200%; solid 30x20 at local 0,0
    parent_ks = _transform(p=(40, 50), s=(200, 200))
    null_layer = _null_layer(3, ks=parent_ks, op=60, nm="parent_null")
    solid = {
        "ddd": 0, "ind": 4, "ty": 1, "nm": "Solid", "sw": 30, "sh": 20,
        "sc": "#00ff00", "sr": 1, "ks": _transform(p=(5, 5), s=(100, 100)),
        "ao": 0, "parent": 3, "ip": 0, "op": 60, "st": 0, "bm": 0,
    }

    # parent-chain shape child: ellipse at local 0 with parent null p=(150,50), scale 150%
    p2 = _null_layer(5, ks=_transform(p=(150, 50), s=(150, 150)), op=60, nm="parent2")
    el2 = {"ty": "el", "nm": "Dot2", "p": _static([0, 0]), "s": _static([10, 10]), "d": 1}
    cy = {"ty": "fl", "nm": "Cyan", "c": _static([0, 1, 1, 1]), "o": _static(100),
          "r": 1, "bm": 0}
    child2_grp = _group([el2, cy])
    child2 = _shape_layer(6, [child2_grp], op=60, parent=5, nm="parented_child")
    child2["ks"] = _transform(p=(10, 10), s=(100, 100))

    layers = [child2, p2, solid, null_layer, rep_layer, precomp]
    return _base(200, 200, 30, 60, layers, assets=[comp_asset], nm="repeater_precomp_solid_parent")


# 5) text layer + solid background
def text_basic():
    solid = {
        "ddd": 0, "ind": 2, "ty": 1, "nm": "BG", "sw": 200, "sh": 100,
        "sc": "#101020", "sr": 1, "ks": _transform(), "ao": 0,
        "ip": 0, "op": 30, "st": 0, "bm": 0,
    }
    text = {
        "ddd": 0, "ind": 1, "ty": 5, "nm": "Text", "sr": 1,
        "ks": _transform(p=(20, 60)), "ao": 0,
        "t": {
            "d": {
                "k": [{
                    "s": {"s": 32, "f": "Arial", "t": "HELLO", "j": 0, "tr": 0,
                          "lh": 38, "ls": 0, "fc": [1, 1, 1]},
                    "t": 0,
                }]
            },
            "p": {}, "m": {"g": 1, "a": _static([0, 0])}, "a": [],
        },
        "ip": 0, "op": 30, "st": 0, "bm": 0,
    }
    return _base(200, 100, 30, 30, [text, solid], nm="text_basic")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    fixtures = {
        "anim_transform.json": anim_transform(),
        "bezier_shape_color_opacity.json": bezier_color_opacity(),
        "trim_path.json": trim_path(),
        "repeater_precomp_solid_parent.json": repeater_precomp_solid_parent(),
        "text_basic.json": text_basic(),
    }
    for name, doc in fixtures.items():
        (OUT / name).write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")
        print(f"wrote {OUT / name}")


if __name__ == "__main__":
    main()
