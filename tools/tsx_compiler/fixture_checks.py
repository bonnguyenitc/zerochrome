"""Shared checks for the native and optional Skia fixture suites."""
import json


def pixels(image):
    # Pillow 13 removed getdata(). Older supported versions predate its replacement.
    return image.get_flattened_data() if hasattr(image, "get_flattened_data") else image.getdata()


def check_dependencies(root, check):
    pkg = json.loads((root / "package.json").read_text())
    deps = pkg["dependencies"]
    libraries = {f"@remotion/{name}" for name in
                 ("animation-utils", "captions", "noise", "paths", "shapes", "transitions")}
    check("static: compiler uses only TypeScript, Yoga and the approved Remotion packages",
          set(deps) == {"typescript", "yoga-layout", "remotion"} | libraries, sorted(deps))
    check("static: every Remotion package shares one exact version",
          all(deps.get(name) == deps.get("remotion") for name in libraries)
          and all(n.isdigit() for n in deps.get("remotion", "").split("."))
          and len(deps.get("remotion", "").split(".")) == 3, deps.get("remotion"))
    check("static: zod is the sole optional compiler dependency",
          set(pkg.get("optionalDependencies", {})) == {"zod"})
    preview = json.loads((root / "preview" / "package.json").read_text())
    check("static: the optional preview has only the Skia canvas binding",
          set(preview["dependencies"]) == {"@napi-rs/canvas"} and not preview.get("optionalDependencies"))
