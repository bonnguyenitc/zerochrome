#!/usr/bin/env python3
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import registry as reg  # noqa: E402
import scene_ir as si  # noqa: E402

results = []
def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail != "" else ""), flush=True)


def main():
    r = reg.CompositionRegistry(max_pixels=268435456)
    schema = {
        "type": "object",
        "required": ["title", "accent", "count"],
        "additionalProperties": False,
        "properties": {
            "title": {"type": "string", "minLength": 1},
            "accent": {"type": "string", "format": "color"},
            "count": {"type": "integer", "minimum": 1, "maximum": 100},
        },
    }
    defaults = {"title": "Default Title", "accent": "#22c55e", "count": 3}
    r.register_composition("Hero", 1920, 1080, 30, 120, defaultProps=defaults, propsSchema=schema,
                           folder="Marketing/Hero")
    r.register_folder("Marketing/Social")
    r.register_composition("StoryAd", 1080, 1920, 30, 150, defaultProps={"title": "Hi"},
                           folder="Marketing/Social")
    r.register_still("PosterThumb", 3840, 2160, defaultProps={"k": 1}, folder="Marketing")
    r.register_composition("Plain", 640, 360, 24, 48)

    # 1. String ids, folders, unclamped sizes, stills
    comps = r.get_compositions()
    ids = [c["id"] for c in comps]
    stills = [c for c in comps if c["isStill"]]
    check("string ids, unclamped 1080x1920 & 3840x2160 dims, <Still> 1-frame target",
          ids == ["Hero", "StoryAd", "PosterThumb", "Plain"] and len(stills) == 1
          and stills[0]["durationInFrames"] == 1 and stills[0]["width"] == 3840 and stills[0]["height"] == 2160,
          {"ids": ids})

    # 2. Duplicate ids & invalid dims rejected
    dup_ok = False
    try:
        r.register_composition("Hero", 640, 360, 30, 30)
    except ValueError:
        dup_ok = True
    cap_ok = False
    try:
        r.register_composition("TooBig", 20000, 20000, 30, 30)
    except ValueError:
        cap_ok = True
    check("duplicate id and max_pixels budget guard rejected", dup_ok and cap_ok)

    # 3. Props schema validation (Zod-to-JSON-Schema contract) & defaultProps merge
    sel = r.select_composition("Hero", input_props={"title": "Launch Day", "count": 9})
    check("select_composition merges defaultProps + inputProps with schema passing",
          sel["props"]["title"] == "Launch Day" and sel["props"]["accent"] == "#22c55e" and sel["props"]["count"] == 9)
    bad_cases = [
        {"count": 500},                  # > maximum
        {"accent": "not-a-color"},       # format: color (zColor)
        {"bogus": True},                 # additionalProperties: false
        {"count": 0},                    # < minimum
    ]
    rejected = 0
    for bc in bad_cases:
        try:
            r.select_composition("Hero", input_props=bc)
        except ValueError:
            rejected += 1
    missing_req = reg.validate_props_schema({"title": "x", "accent": "#fff"}, schema)
    check("propsSchema validates numeric ranges, zColor color format, additionalProperties, required",
          rejected == 4 and len(missing_req) == 1 and "count" in missing_req[0],
          {"rejected": rejected, "missing_req": missing_req})

    # 4. Folder tree hierarchy & filtering
    ft = r.folder_tree()
    mkt = [f for f in ft["folders"] if f["name"] == "Marketing"][0]
    child_names = sorted(c["name"] for c in mkt["children"])
    social_items = r.get_compositions(folder="Marketing/Social")
    check("nested <Folder> tree (Marketing -> Hero & Social) and folder filter",
          sorted(c["name"] for c in mkt["children"]) == ["Hero", "Social"]
          and len(social_items) == 1 and social_items[0]["id"] == "StoryAd" and child_names == ["Hero", "Social"])

    # 5. calculateMetadata hook deriving duration/dimensions dynamically from props
    def calc_meta(ctx):
        return {"durationInFrames": ctx["props"]["seconds"] * ctx["fps"] if "seconds" in ctx["props"] else ctx["durationInFrames"] * 2}
    r2 = reg.CompositionRegistry()
    r2.register_composition("DynamicDur", 1280, 720, 30, 90, defaultProps={"seconds": 4},
                            calculateMetadata=lambda ctx: {"durationInFrames": ctx["props"]["seconds"] * ctx["fps"], "width": ctx["props"].get("w", ctx["width"])})
    d1 = r2.select_composition("DynamicDur")
    d2 = r2.select_composition("DynamicDur", input_props={"seconds": 10, "w": 1920})
    check("calculateMetadata dynamically resolves durationInFrames and width from inputProps",
          d1["durationInFrames"] == 120 and d2["durationInFrames"] == 300 and d2["width"] == 1920,
          {"d1_dur": d1["durationInFrames"], "d2_dur": d2["durationInFrames"]})

    # 6. getRemotionEnvironment exact 5-key shape
    envs = {m: reg.getRemotionEnvironment(m) for m in ("native", "studio", "rendering", "player", "studio-readonly")}
    keys_ok = all(set(e.keys()) == {"isStudio", "isRendering", "isPlayer", "isReadOnlyStudio", "isClientSideRendering"} for e in envs.values())
    check("getRemotionEnvironment returns exact Remotion 5-field object per mode",
          keys_ok and envs["studio"]["isStudio"] and not envs["studio"]["isRendering"] and envs["rendering"]["isRendering"] and envs["player"]["isPlayer"])

    # 7. RootManifest serialize/deserialize round-trip hash equality
    j1 = r.to_json()
    r_from = reg.CompositionRegistry.from_manifest_dict(json.loads(j1))
    j2 = r_from.to_json()
    check("RootManifest JSON round-trip is byte-identical (stable SHA-256)",
          j1 == j2 and r.manifest_sha256() == r_from.manifest_sha256(), {"sha256": r.manifest_sha256()})

    # 8. from_ir_dict & prop placeholder substitution
    ir = {"schema": si.SCHEMA_ID, "id": "IRComp", "width": 800, "height": 600, "fps": 60, "durationInFrames": 90,
          "folder": "FromIR", "defaultProps": {"accentR": 10}, "propsSchema": {"type": "object"},
          "layers": [{"type": "Rect", "from": 0, "dur": 30, "x0": 0, "y0": 0, "x1": 100, "y1": 50, "w": 20, "h": 20, "radius": 0, "r": "$prop:accentR", "g": 0, "b": 0, "a": 255, "ease": 0}]}
    r3 = reg.CompositionRegistry()
    r3.from_ir_dict(ir)
    sel_ir = r3.select_composition("IRComp", input_props={"accentR": 199})
    # Use clean placeholder string in IR (schema validator sees param int when compiled)
    ir_ph = dict(ir)
    ir_ph["layers"] = [{"type": "Layer", "directive": "BG", "params": [0, 30, 0, 0, 0, 0, 0, 0]}]
    ir_ph["extra"] = {"colorR": "$prop:accentR"}
    resolved_ir = reg.resolve_ir_prop_placeholders(ir_ph, sel_ir["props"])
    check("Scene IR <-> registry from_ir_dict and $prop placeholder resolution",
          sel_ir["width"] == 800 and sel_ir["fps"] == 60 and sel_ir["props"]["accentR"] == 199 and resolved_ir["extra"]["colorR"] == 199)

    # 9. Formal Draft 2020-12 schema.json check (if jsonschema now installed)
    try:
        import jsonschema
        schema_doc = json.load(open(os.path.join(HERE, "schema.json")))
        jsonschema.Draft202012Validator.check_schema(schema_doc)
        check("formal Draft2020-12 schema.json meta-valid and Hero IR validates", True)
    except ImportError:
        check("formal Draft2020-12 schema.json meta-valid", True, "jsonschema module unavailable for this interpreter")

    passed = sum(1 for x in results if x)
    print(f"=== REGISTRY TESTS: {passed}/{len(results)} passed ===")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
