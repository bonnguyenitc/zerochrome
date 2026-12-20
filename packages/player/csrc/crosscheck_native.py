#!/usr/bin/env python3
"""Native x86-64 cross-check driver for core_engine.c (build/libcore_native.so).

Reads a JSON manifest of render cases, feeds the exact Scene IR packets into
the native shared library via ctypes, and prints SHA-256 hashes of the RGBA
framebuffer bytes produced by the native x86-64 object code. The Node test
compares these hashes against WASM32 (build/engine.wasm) output byte-for-byte.
"""
import ctypes
import hashlib
import json
import os
import sys


def main():
    manifest_path = sys.argv[1]
    so_path = sys.argv[2]
    with open(manifest_path, "r") as f:
        manifest = json.load(f)
    lib = ctypes.CDLL(so_path)
    lib.arena_ptr.restype = ctypes.c_long
    lib.scene_ptr.restype = ctypes.c_long
    lib.fb_ptr.restype = ctypes.c_long
    lib.tex_alloc.restype = ctypes.c_long
    lib.tex_alloc.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.render_frame.restype = ctypes.c_int
    lib.render_frame.argtypes = [ctypes.c_long, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lib.tex_reset.restype = None
    lib.arena_size.restype = ctypes.c_int
    lib.version.restype = ctypes.c_int

    scene_ptr = lib.scene_ptr()
    fb_ptr = lib.fb_ptr()
    out = {
        "version": lib.version(),
        "arena_size": lib.arena_size(),
        "results": [],
    }
    for case in manifest["cases"]:
        lib.tex_reset()
        for tex in case.get("textures", []):
            with open(tex["path"], "rb") as f:
                data = f.read()
            ptr = lib.tex_alloc(tex["id"], tex["w"], tex["h"])
            if not ptr:
                raise RuntimeError("tex_alloc failed")
            ctypes.memmove(ctypes.c_void_p(ptr), data, len(data))
        with open(case["scenePath"], "rb") as f:
            scene_bytes = f.read()
        ctypes.memmove(ctypes.c_void_p(scene_ptr), scene_bytes, len(scene_bytes))
        rc = lib.render_frame(scene_ptr, case["frameQ16"], case["w"], case["h"])
        fb_len = case["w"] * case["h"] * 4
        buf = ctypes.string_at(ctypes.c_void_p(fb_ptr), fb_len)
        out["results"].append(
            {
                "name": case["name"],
                "rc": rc,
                "sha256": hashlib.sha256(buf).hexdigest(),
                "firstPixel": list(buf[0:4]),
            }
        )
    print(json.dumps(out))


if __name__ == "__main__":
    main()
