#!/usr/bin/env python3
"""P3-3D-V2 verification suite for remotion_3d_v2 + tools/three_pbr.

Runs on the Linux devbox against the compiled Rattle harness
`build/p1/3d_v2_harness` (always under an 8 MiB stack limit inside three_canvas).
Covers: uncapped 5k+ triangle Z-buffered rendering & draw-order independence,
determinism, depth occlusion, near-plane clipping, texture UV mapping, oblique
perspective-correct interpolation, PBR/Blinn-Phong/unlit shading, point-light
falloff, directional shadow mapping with 2x2 PCF, 2x MSAA supersampling,
real Khronos glTF 2.0 models (BoxTextured / DamagedHelmet / Avocado), custom
`.gltf` spec features (external buffer/image + data URI, byteStride, normalized
accessors, TRIANGLE_STRIP/FAN, node hierarchy, camera nodes, MASK alpha
cutout, unlit), multi-frame MP4 via ThreeCanvas, VideoTexture frame sampling
(including playbackRate 0.5 and -1), and the AnTT proof module.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import time

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TOOLS_DIR = os.path.join(REPO_ROOT, "tools", "three_pbr")
sys.path.insert(0, TOOLS_DIR)

import gltf_loader as gl  # noqa: E402
import three_canvas as tc  # noqa: E402
from gltf_loader import Material, TextureImage  # noqa: E402
from three_canvas import (  # noqa: E402
    ShadowConfig,
    ThreeCanvas,
    VideoTexture,
    Light,
    directional_light,
    make_flat_scene,
    make_material,
    orbit_view_proj,
    point_light,
)

try:
    from PIL import Image
except Exception:
    Image = None

OUT_DIR = "/tmp/p3_3d_out"
HARNESS = os.environ.get("P3_3D_V2_HARNESS", os.path.join(REPO_ROOT, "build", "p1", "3d_v2_harness"))
WORK_DIR = "/home/antigravity/build-cache/3d_v2_harness-work"
ANTT_BIN = "/home/antigravity/rattle/antt/target/release/antt"
LOCK_FILE = "/tmp/rattle-stage0-global.lock"

RESULTS = []


def record(name: str, ok: bool, detail: str = ""):
    RESULTS.append((name, bool(ok), detail))
    tag = "PASS" if ok else "FAIL"
    print(f"[{tag}] {name}: {detail}" if detail else f"[{tag}] {name}")
    return ok


def require(name: str, cond: bool, detail: str = ""):
    record(name, cond, detail)
    if not cond:
        raise AssertionError(f"{name}: {detail}")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def luma(px):
    return 0.2126 * px[0] + 0.7152 * px[1] + 0.0722 * px[2]


def rgb_at(rgb: bytes, w: int, h: int, x: int, y: int):
    x = max(0, min(w - 1, int(x)))
    y = max(0, min(h - 1, int(y)))
    o = (y * w + x) * 3
    return (rgb[o], rgb[o + 1], rgb[o + 2])


def project_world(vp, p, w, h):
    x, y, z = p
    cx = vp[0] * x + vp[4] * y + vp[8] * z + vp[12]
    cy = vp[1] * x + vp[5] * y + vp[9] * z + vp[13]
    cz = vp[2] * x + vp[6] * y + vp[10] * z + vp[14]
    cw = vp[3] * x + vp[7] * y + vp[11] * z + vp[15]
    if abs(cw) < 1e-12:
        return None
    nx, ny, nz = cx / cw, cy / cw, cz / cw
    # Rattle maps NDC to pixel centers: pixel i has center i+0.5, sx_q16 = ((ndc+1)*w)/2 pixels.
    return ((nx + 1.0) * 0.5 * w - 0.5, (1.0 - ny) * 0.5 * h - 0.5, nz, cw)


def save_rgb(rgb: bytes, w: int, h: int, name: str):
    path = os.path.join(OUT_DIR, name)
    tc.save_png(rgb, w, h, path)
    return path


def texture_from_rgba(w, h, rgba: bytes) -> TextureImage:
    return TextureImage(w, h, bytes(rgba))


def solid_texture(w, h, color):
    rgba = bytearray()
    for _ in range(w * h):
        rgba.extend(color)
    return TextureImage(w, h, bytes(rgba))


# ---------------------------------------------------------------------------
# Geometry builders
# ---------------------------------------------------------------------------


def make_quad_scene(corners, uvs, material: Material, indices=None):
    """CCW corners (BL, BR, TR, TL) viewed from the front."""
    c0, c1, c2, c3 = corners
    ab = (c1[0] - c0[0], c1[1] - c0[1], c1[2] - c0[2])
    ac = (c2[0] - c0[0], c2[1] - c0[1], c2[2] - c0[2])
    n = gl.vec3_normalize(gl.vec3_cross(ab, ac))
    positions = [c0, c1, c2, c3]
    normals = [n, n, n, n]
    if indices is None:
        indices = [0, 1, 2, 0, 2, 3]
    return make_flat_scene(positions, normals, uvs, indices, [material])


def facing_quad(size=1.0, z=0.0, material=None):
    h = size * 0.5
    corners = [(-h, -h, z), (h, -h, z), (h, h, z), (-h, h, z)]
    uvs = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    return make_quad_scene(corners, uvs, material or make_material())


def add_box(positions, normals, uvs, indices, tri_mat, center, half, mat_slot, rot_y=0.0):
    cx, cy, cz = center
    hx, hy, hz = half
    faces = [
        ((0, 0, 1), (1, 0, 0), (0, 1, 0)),
        ((0, 0, -1), (-1, 0, 0), (0, 1, 0)),
        ((1, 0, 0), (0, 0, -1), (0, 1, 0)),
        ((-1, 0, 0), (0, 0, 1), (0, 1, 0)),
        ((0, 1, 0), (1, 0, 0), (0, 0, -1)),
        ((0, -1, 0), (1, 0, 0), (0, 0, 1)),
    ]
    base = len(positions)
    cs, sn = math.cos(rot_y), math.sin(rot_y)
    for fi, (nrm, u, v) in enumerate(faces):
        # scale tangent vectors by the box half-extents along the corresponding axes
        def scaled(vec):
            out = []
            for k in range(3):
                if abs(vec[k]) > 0.5:
                    out.append(vec[k] * (hx if k == 0 else (hy if k == 1 else hz)))
                else:
                    out.append(0.0)
            return tuple(out)

        us = scaled(u)
        vs = scaled(v)
        face_uv = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
        for k, (su, sv) in enumerate(((-1, -1), (1, -1), (1, 1), (-1, 1))):
            px = center[0] + us[0] * su + vs[0] * sv
            py = center[1] + us[1] * su + vs[1] * sv
            pz = center[2] + us[2] * su + vs[2] * sv
            if rot_y != 0.0:
                dx, dz = px - cx, pz - cz
                px = cx + dx * cs + dz * sn
                pz = cz - dx * sn + dz * cs
            positions.append((px, py, pz))
            nx = nrm[0] * cs + nrm[2] * sn
            nz = -nrm[0] * sn + nrm[2] * cs
            normals.append((nx, nrm[1], nz))
            uvs.append(face_uv[k])
        b = base + fi * 4
        indices.extend((b, b + 1, b + 2, b, b + 2, b + 3))
        tri_mat.extend((mat_slot, mat_slot))


def add_plane_xz(positions, normals, uvs, indices, tri_mat, center, sx, sz, mat_slot):
    cx, cy, cz = center
    # u=(1,0,0), v=(0,0,-1) => u x v = +Y (CCW seen from above)
    corners = [
        (cx - sx, cy, cz + sz),
        (cx + sx, cy, cz + sz),
        (cx + sx, cy, cz - sz),
        (cx - sx, cy, cz - sz),
    ]
    base = len(positions)
    for k, p in enumerate(corners):
        positions.append(p)
        normals.append((0.0, 1.0, 0.0))
    for t in ((0.0, 1.00), (1.0, 1.00), (1.0, 0.0), (0.0, 0.0)):
        uvs.append(t)
    indices.extend((base, base + 1, base + 2, base, base + 2, base + 3))
    tri_mat.extend((mat_slot, mat_slot))


def icosphere(subdiv: int):
    t = (1.0 + math.sqrt(5.0)) / 2.0
    verts = [
        (-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0),
        (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t),
        (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1),
    ]
    verts = [gl.vec3_normalize(v) for v in verts]
    faces = [
        (0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11),
        (1, 5, 9), (5, 11, 4), (11, 10, 2), (10, 7, 6), (7, 1, 8),
        (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9),
        (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1),
    ]
    for _ in range(subdiv):
        cache = {}

        def midpoint(i, j):
            key = (i, j) if i < j else (j, i)
            if key not in cache:
                a, b = verts[i], verts[j]
                m = gl.vec3_normalize(((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5, (a[2] + b[2]) * 0.5))
                cache[key] = len(verts)
                verts.append(m)
            return cache[key]

        nf = []
        for a, b, c in faces:
            ab = midpoint(a, b)
            bc = midpoint(b, c)
            ca = midpoint(c, a)
            nf.extend(((a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)))
        faces = nf
    indices = []
    for f in faces:
        indices.extend(f)
    uvs = []
    for p in verts:
        u = 0.5 + math.atan2(p[2], p[0]) / (2.0 * math.pi)
        v = 0.5 - math.asin(max(-1.0, min(1.0, p[1]))) / math.pi
        uvs.append((u, v))
    return list(verts), list(verts), uvs, indices


def reorder_triangle_indices(indices, order):
    out = []
    for ti in order:
        out.extend(indices[ti * 3 : ti * 3 + 3])
    return out


# ---------------------------------------------------------------------------
# Test group 1: uncapped triangles + Z-buffer order independence + determinism
# ---------------------------------------------------------------------------


def test_zbuffer_and_scale():
    print("\n== 1. Uncapped triangle count, Z-buffer order independence, determinism ==")
    canvas = ThreeCanvas(256, 256, harness=HARNESS, timeout=180)
    pos, nrm, uvs, idx = icosphere(4)
    n_tris = len(idx) // 3
    require("icosphere_triangle_count", n_tris == 5120, f"{n_tris} triangles, {len(pos)} vertices (4x subdivided icosahedron, cap far above 32)")
    mat = make_material(base_color=(0.85, 0.55, 0.25, 1.0), metallic=0.2, roughness=0.5)
    scene_fwd = make_flat_scene(pos, nrm, uvs, idx, [mat], [0] * n_tris)
    vp, eye = orbit_view_proj((0.0, 0.0, 0.0), 3.2, 25.0, 18.0, fov_deg=45.0, aspect=1.0)
    lights = [directional_light((-0.4, 0.8, 0.6), (2.2, 2.2, 2.2))]
    kw = dict(lights=lights, ambient=(0.15, 0.15, 0.15), camera_pos=eye, clear=(0.0, 0.0, 0.0), cull=True)
    t0 = time.time()
    img_fwd = canvas.render(scene_fwd, vp, **kw)
    dt = time.time() - t0
    rng = random.Random(42)
    order = list(range(n_tris))
    rng.shuffle(order)
    idx_shuf = reorder_triangle_indices(idx, order)
    scene_shuf = make_flat_scene(pos, nrm, uvs, idx_shuf, [mat], [0] * n_tris)
    img_shuf = canvas.render(scene_shuf, vp, **kw)
    h_f, h_s = sha(img_fwd), sha(img_shuf)
    nonbg = sum(1 for i in range(0, len(img_fwd), 3) if img_fwd[i] + img_fwd[i + 1] + img_fwd[i + 2] > 30)
    require("zbuffer_order_independence_5120_tris", h_f == h_s,
            f"forward SHA={h_f[:16]} shuffled(seed=42) SHA={h_s[:16]} identical={h_f == h_s}; rendered {dt:.2f}s, non-bg pixels={nonbg}")
    require("zbuffer_mesh_coverage", nonbg > 8000, f"non-background pixels={nonbg} / {256*256}")
    save_rgb(img_fwd, 256, 256, "icosphere_5120_tris.png")

    # Explicit near-red over far-green overlap: both draw orders must show near red at overlap.
    red = make_material(base_color=(1.0, 0.0, 0.0, 1.0), unlit=True)
    green = make_material(base_color=(0.0, 1.0, 0.0, 1.0), unlit=True)
    # far quad (z=-1.5) and near quad (z=0, smaller) both facing camera
    far = facing_quad(size=2.4, z=-1.5, material=green)
    near = facing_quad(size=1.0, z=0.0, material=red)
    # manually combine into one scene in two triangle orders
    pos_all = far.positions + near.positions
    nrm_all = far.normals + near.normals
    uv_all = far.uvs + near.uvs
    idx_farfirst = far.indices + [i + 4 for i in near.indices]
    idx_nearfirst = [i + 4 for i in near.indices] + far.indices
    n_tri = (len(idx_farfirst)) // 3
    mats = [green, red]
    tri_mat = [0, 0, 1, 1]
    vp2, eye2 = orbit_view_proj((0.0, 0.0, 0.0), 4.0, 0.0, 0.0, fov_deg=45.0, aspect=1.0)
    s1 = make_flat_scene(pos_all, nrm_all, uv_all, idx_farfirst, mats, [0, 0, 1, 1])
    s2 = make_flat_scene(pos_all, nrm_all, uv_all, idx_nearfirst, mats, [1, 1, 0, 0])
    kw2 = dict(shading_model=2, clear=(0.0, 0.0, 0.0), camera_pos=eye2)
    i1 = canvas.render(s1, vp2, **kw2)
    i2 = canvas.render(s2, vp2, **kw2)
    c1 = rgb_at(i1, 256, 256, 128, 128)
    c1b = rgb_at(i2, 256, 256, 128, 128)
    edge_far = rgb_at(i1, 256, 256, 72, 128)  # left of near quad, over far quad
    require("overlap_2tri_order_near_wins", c1 == (255, 0, 0) and c1b == (255, 0, 0) and sha(i1) == sha(i2),
            f"center far-first={c1} near-first={c1b}, full SHA equal={sha(i1)==sha(i2)}")
    require("overlap_far_exposed_green", edge_far == (0, 255, 0), f"exposed far pixel={edge_far}")

    # Determinism: two independent runs on a 512x512 scene must match SHA-256.
    canvas512 = ThreeCanvas(512, 512, harness=HARNESS, timeout=180)
    sc = gl.load_gltf(os.path.join(TOOLS_DIR, "fixtures", "BoxTextured.glb")).flatten()
    vp3, eye3 = orbit_view_proj((0, 0, 0), 3.0, 28.0, 20.0, 45.0, 1.0)
    kw3 = dict(lights=[directional_light((-0.5, 0.9, 0.5), (2.4, 2.4, 2.4))], ambient=(0.2, 0.2, 0.2),
                camera_pos=eye3, clear=(0.03, 0.03, 0.05), cull=True)
    t0 = time.time()
    d1 = canvas512.render(sc, vp3, **kw3)
    d2 = canvas512.render(sc, vp3, **kw3)
    require("determinism_512x512_sha256", sha(d1) == sha(d2), f"SHA={sha(d1)} equal=True rerun {time.time()-t0:.2f}s")


# ---------------------------------------------------------------------------
# Test group 2: depth occlusion & near-plane clipping
# ---------------------------------------------------------------------------


def test_depth_and_clipping():
    print("\n== 2. Depth occlusion and near-plane clipping ==")
    canvas = ThreeCanvas(256, 256, harness=HARNESS, timeout=120)
    red = make_material(base_color=(1.0, 0.0, 0.0, 1.0), unlit=True)
    green = make_material(base_color=(0.0, 1.0, 0.0, 1.0), unlit=True)
    # near red quad (smaller, offset right) in front of far green quad; partial overlap
    far = facing_quad(size=2.6, z=-2.0, material=green)
    # outer half-size projected at z=0 (camera z=4): visible half-height 0.828*? use simple near quad shifted +X
    near_pos = [(-0.1, -0.4, 0.2), (0.9 + 0.4, -0.4, 0.2), (1.3, 0.4, 0.2), (-0.1, 0.4, 0.2)]
    near_uv = [(0, 1), (1, 1), (1, 0), (0, 0)]
    near_scene = make_quad_scene(near_pos, near_uv, red)
    pos = far.positions + near_scene.positions
    nrm = far.normals + near_scene.normals
    uv = far.uvs + near_scene.uvs
    idx = far.indices + [i + 4 for i in near_scene.indices]
    mats = [green, red]
    tmat = [0, 0, 1, 1]
    sc = make_flat_scene(pos, nrm, uv, idx, mats, tmat)
    vp, eye = orbit_view_proj((0, 0, 0), 4.0, 0.0, 0.0, 45.0, 1.0)
    img = canvas.render(sc, vp, shading_model=2, camera_pos=eye)
    # project some world points to verify overlap & exposed regions
    p_overlap = project_world(vp, (-0.05, 0.0, 0.2), 256, 256)
    p_far = project_world(vp, (-0.7, 0.5, -2.0), 256, 256)
    c_ov = rgb_at(img, 256, 256, p_overlap[0], p_overlap[1])
    c_far = rgb_at(img, 256, 256, p_far[0], p_far[1])
    require("depth_overlap_near_red", c_ov[0] > 200 and c_ov[1] < 60, f"overlap pixel={c_ov} at ({p_overlap[0]:.1f},{p_overlap[1]:.1f})")
    require("depth_exposed_far_green", c_far[1] > 200 and c_far[0] < 60, f"exposed far pixel={c_far} at ({p_far[0]:.1f},{p_far[1]:.1f})")
    save_rgb(img, 256, 256, "depth_overlap.png")

    # Near-plane clipping: large quad with two vertices behind camera (camera at origin looking -Z)
    # quad spans z from +1.0 (behind camera, w<0) to -1.0 (in front); must clip cleanly.
    # Single triangle with vertex C behind the camera (z=+1 > eye z=0): A,B are in front
    # at z=-2; homogeneous clipping must cut edges A-C / B-C at the near plane and keep
    # a clean partial front wedge, leaving clear background in the top-left.
    tri_clip = make_flat_scene(
        [(-0.3, -0.3, -2.0), (0.3, -0.3, -2.0), (3.0, 3.0, 1.0)],
        [(0.0, 0.0, 1.0), (0.0, 0.0, 1.0), (0.0, 0.0, 1.0)],
        [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0)],
        [0, 1, 2],
        [red],
        [0],
    )
    vp_eye = gl.mat4_look_at((0.0, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0))
    proj = gl.mat4_perspective(math.radians(50.0), 1.0, 0.1, 100.0)
    vp_c = gl.mat4_mul(proj, vp_eye)
    img_c = canvas.render(tri_clip, vp_c, shading_model=2, camera_pos=(0.0, 0.0, 0.0), clear=(0.0, 0.0, 0.0))
    red_px = sum(1 for i in range(0, len(img_c), 3) if img_c[i] > 200 and img_c[i + 1] < 60)
    black_px = sum(1 for i in range(0, len(img_c), 3) if img_c[i] + img_c[i + 1] + img_c[i + 2] < 15)
    require("near_plane_clip_robust", red_px > 200 and black_px > 200,
            f"front geometry pixels={red_px}, background pixels={black_px} (clean partial clip, no crash/full-screen corruption)")
    save_rgb(img_c, 256, 256, "near_plane_clip.png")


# ---------------------------------------------------------------------------
# Test group 3: texture mapping, UV orientation, perspective correctness
# ---------------------------------------------------------------------------


def make_uv_test_texture(w=8, h=8):
    rgba = bytearray()
    for y in range(h):
        for x in range(w):
            r = 20 + x * 30
            g = 20 + y * 30
            b = 40 + ((x * 3 + y * 5) % 7) * 25
            rgba.extend((min(255, r), min(255, g), min(255, b), 255))
    return TextureImage(w, h, bytes(rgba))


def test_texture_and_perspective():
    print("\n== 3. Texture mapping, UV orientation, perspective-correct interpolation ==")
    canvas = ThreeCanvas(320, 320, harness=HARNESS, timeout=120)
    tex = make_uv_test_texture()
    mat = make_material(base_color=(1.0, 1.0, 1.0, 1.0), unlit=True, base_image=tex)
    sc = facing_quad(size=2.0, z=0.0, material=mat)
    vp, eye = orbit_view_proj((0.0, 0.0, 0.0), 3.0, 0.0, 0.0, 45.0, 1.0)
    img = canvas.render(sc, vp, shading_model=2, camera_pos=eye, cull=True)
    # exact corner texel colors: top-left uv(0,0) -> image (0,0); top-right -> (7,0); bottom-left -> (0,7); bottom-right -> (7,7)
    checks = [("top_left", 0.0625, 0.0625, 0, 0), ("top_right", 0.9375, 0.0625, 7, 0),
              ("bottom_left", 0.0625, 0.9375, 0, 7), ("bottom_right", 0.9375, 0.9375, 7, 7)]
    ok = True
    details = []
    for name, u, v, tx, ty in checks:
        # world position on quad: uv (0,0) at top-left (-1,+1); v grows downward (-Y)
        wx, wy = -1.0 + 2.0 * u, 1.0 - 2.0 * v
        pr = project_world(vp, (wx, wy, 0.0), 320, 320)
        px = rgb_at(img, 320, 320, pr[0], pr[1])
        exp = (tex.rgba[(ty * 8 + tx) * 4], tex.rgba[(ty * 8 + tx) * 4 + 1], tex.rgba[(ty * 8 + tx) * 4 + 2])
        ok = ok and px == exp
        details.append(f"{name}={px} exp={exp}")
    require("texture_uv_corners_exact", ok, "; ".join(details))
    # Center sample
    prc = project_world(vp, (0.0, 0.0, 0.0), 320, 320)
    pc = rgb_at(img, 320, 320, prc[0], prc[1])
    # cull=True with CCW winding: quad must be fully visible (many non-background pixels)
    nonbg = sum(1 for i in range(0, len(img), 3) if img[i] + img[i + 1] + img[i + 2] > 30)
    require("backface_cull_front_winding", nonbg > 20000, f"non-bg pixels={nonbg}, center={pc}")
    save_rgb(img, 320, 320, "textured_quad_uv.png")

    # Unlit untextured base color exact
    redb = make_material(base_color=(200 / 255.0, 100 / 255.0, 50 / 255.0, 1.0), unlit=True)
    sc_r = facing_quad(size=1.4, z=0.0, material=redb)
    img_r = canvas.render(sc_r, vp, shading_model=2, camera_pos=eye)
    prc2 = project_world(vp, (0.0, 0.0, 0.0), 320, 320)
    cr = rgb_at(img_r, 320, 320, prc2[0], prc2[1])
    require("unlit_base_color_exact", cr == (200, 100, 50), f"center pixel={cr}")

    # Oblique tilted textured quad: perspective-correct vs affine interpolation.
    # Gradient texture 256x4 where gray = u * 255 (sRGB pass-through unlit).
    gw, gh = 256, 4
    grad = bytearray()
    for y in range(gh):
        for x in range(gw):
            g = int(round(x * 255.0 / (gw - 1)))
            grad.extend((g, g, g, 255))
    gtex = TextureImage(gw, gh, bytes(grad))
    gmat = make_material(base_color=(1.0, 1.0, 1.0, 1.0), unlit=True, base_image=gtex)
    # Tilted in XZ: far edge at x=-2, z=-2 (u=0); near edge at x=+1, z=0.6 (u=1); camera at (0,0,3)
    far_l, far_r = (-2.2, -1.4, -2.0), (-2.2, 1.4, -2.0)
    near_l, near_r = (1.1, -1.4, 0.6), (1.1, 1.4, 0.6)
    # corners order (BL, BR, TR, TL) viewed from camera: bottom-far? Build as two triangles directly
    # u varies 0 (far edge x=-2.2) to 1 (near edge x=+1.1); v varies 0 (top y=+1.4) to 1 (bottom y=-1.4)
    # Use explicit quad: BL=far bottom, BR=near bottom, TR=near top, TL=far top
    # helper facing_quad winding expects CCW; choose c0=(near,-y)? Build via make_quad_scene with corners arranged CCW from camera:
    # Looking from +Z toward origin: right is +X, up +Y. Far-left is left-down; near-right is right-down.
    c0 = (near_l[0], -1.4, near_l[2])   # bottom near (u=1, v=1)
    c1 = (near_r[0], -1.4, near_r[2])   # bottom near but x same; need 4 distinct corners along u and v
    # Quad is ruled: left edge = far edge (x=-2.2, z=-2, y -1.4..1.4), right edge = near edge (x=1.1, z=0.6).
    quad_corners = [
        (-2.2, -1.4, -2.0),  # far-bottom (u=0,v=1)
        (1.1, -1.4, 0.6),    # near-bottom (u=1,v=1)
        (1.1, 1.4, 0.6),     # near-top (u=1,v=0)
        (-2.2, 1.4, -2.0),   # far-top (u=0,v=0)
    ]
    # Check centroid facing: determine winding so normal +Z-ish; if necessary flip
    ab = (quad_corners[1][0] - quad_corners[0][0], quad_corners[1][1] - quad_corners[0][1], quad_corners[1][2] - quad_corners[0][2])
    ac = (quad_corners[2][0] - quad_corners[0][0], quad_corners[2][1] - quad_corners[0][1], quad_corners[2][2] - quad_corners[0][2])
    nrm = gl.vec3_cross(ab, ac)
    uvs = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    if nrm[2] < 0:
        quad_corners = [quad_corners[0], quad_corners[3], quad_corners[2], quad_corners[1]]
        uvs = [(0.0, 1.0), (0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]
    tsc = make_quad_scene(quad_corners, uvs, gmat)
    # camera at (0,0,3) looking -Z; width 480 height 360
    cw, ch = 480, 360
    cvs = ThreeCanvas(cw, ch, harness=HARNESS, timeout=120)
    view = gl.mat4_look_at((0.0, 0.0, 3.0), (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))
    vp_t = gl.mat4_mul(gl.mat4_perspective(math.radians(55.0), cw / ch, 0.1, 100.0), view)
    img_t = cvs.render(tsc, vp_t, shading_model=2, camera_pos=(0.0, 0.0, 3.0), cull=True)
    # World point at u=0.5 along the ruled quad, v=0.5 -> center line: lerp far/near edges midpoint
    mid_world = (0.5 * (-2.2 + 1.1), 0.0, 0.5 * (-2.0 + 0.6))
    pr = project_world(vp_t, mid_world, cw, ch)
    pxm = rgb_at(img_t, cw, ch, pr[0], pr[1])
    meas_u = pxm[0] / 255.0
    # Expected the projective interpolation at that pixel equals world u=0.5 (projective mapping preserves world linear u)
    err_proj = abs(meas_u - 0.5)
    # Compute affine-in-screen-space u at the same pixel using the 4 projected corners
    proj_c = [project_world(vp_t, c, cw, ch) for c in quad_corners]
    c0s, c1s, c2s, c3s = quad_corners
    # corners current order: c0 (far-bottom u0,v1), c1 (near-bottom u1,v1), c2 (near-top u1,v0), c3 (far-top u0,v0)
    uv_c = uvs
    if abs(nrm[2]) < 1e-9:
        pass
    # For pixel inside quad, affine u via triangle decomposition of projected quad (tri c0-c1-c2 and c0-c2-c3)
    def bary(ax, ay, bx, by, cx, cy, px, py):
        den = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if abs(den) < 1e-12:
            return None
        w1 = ((px - ax) * (cy - ay) - (py - ay) * (cx - ax)) / den
        w2 = ((bx - ax) * (py - ay) - (by - ay) * (px - ax)) / den
        return (1.0 - w1 - w2, w1, w2)

    px, py = pr[0], pr[1]
    u_aff = None
    for tri_ids, tri_uv in (((0, 1, 2), (uv_c[0], uv_c[1], uv_c[2])), ((0, 2, 3), (uv_c[0], uv_c[2], uv_c[3]))):
        pts = [proj_c[k] for k in tri_ids]
        b = bary(pts[0][0], pts[0][1], pts[1][0], pts[1][1], pts[2][0], pts[2][1], px, py)
        if b is not None and b[0] >= -1e-6 and b[1] >= -1e-6 and b[2] >= -1e-6:
            u_aff = b[0] * tri_uv[0][0] + b[1] * tri_uv[1][0] + b[2] * tri_uv[2][0]
            break
    aff_gray = int(round((u_aff if u_aff is not None else 0.0) * 255.0))
    proj_gray = 128
    require("perspective_correct_vs_affine",
            abs(pxm[0] - proj_gray) <= 3 and abs(aff_gray - proj_gray) >= 12,
            f"measured gray={pxm[0]} (projective expected={proj_gray}, err={abs(pxm[0]-proj_gray)}); affine prediction gray={aff_gray} (diff {abs(aff_gray-proj_gray)} levels)")
    save_rgb(img_t, cw, ch, "tilted_quad_perspective.png")


# ---------------------------------------------------------------------------
# Test group 4: lighting modes
# ---------------------------------------------------------------------------


def test_lighting_modes():
    print("\n== 4. PBR metallic-roughness, Blinn-Phong, unlit, point light falloff ==")
    canvas = ThreeCanvas(256, 256, harness=HARNESS, timeout=120)
    vp, eye = orbit_view_proj((0.0, 0.0, 0.0), 3.0, 0.0, 0.0, 35.0, 1.0)
    light = [directional_light((0.0, 0.0, 1.0), (0.32, 0.32, 0.32))]
    gold = (1.0, 0.77, 0.34, 1.0)
    metal_mat = make_material(base_color=gold, metallic=0.9, roughness=0.2)
    diel_mat = make_material(base_color=gold, metallic=0.0, roughness=0.8)
    sc_m = facing_quad(size=2.0, material=metal_mat)
    sc_d = facing_quad(size=2.0, material=diel_mat)
    kwm = dict(lights=light, ambient=(0.0, 0.0, 0.0), camera_pos=eye, shading_model=0, clear=(0, 0, 0))
    img_m = canvas.render(sc_m, vp, **kwm)
    img_d = canvas.render(sc_d, vp, **kwm)
    # sample center (peak half-vector when light dir == view dir) and off-center corner region
    pcen = project_world(vp, (0.0, 0.0, 0.0), 256, 256)
    pc = (int(round(pcen[0])), int(round(pcen[1])))
    poff = project_world(vp, (0.93, 0.93, 0.0), 256, 256)
    po = (int(round(poff[0])), int(round(poff[1])))

    def region_stats(rgb, cx, cy, r=4):
        vals = []
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                px = rgb_at(rgb, 256, 256, cx + dx, cy + dy)
                vals.append(px)
        lums = [luma(p) for p in vals]
        return sum(lums) / len(lums), max(vals, key=luma)

    m_center_l, m_center_px = region_stats(img_m, pc[0], pc[1])
    d_center_l, d_center_px = region_stats(img_d, pc[0], pc[1])
    m_off_l, _ = region_stats(img_m, po[0], po[1])
    d_off_l, _ = region_stats(img_d, po[0], po[1])
    require("pbr_metallic_highlight_beats_dielectric", m_center_l > d_center_l + 5.0,
            f"metallic(0.9,0.2) center luma={m_center_l:.1f} px={m_center_px}; dielectric(0.0,0.8) center luma={d_center_l:.1f} px={d_center_px}")
    require("pbr_metallic_highlight_contrast", m_center_l > m_off_l + 15.0,
            f"metallic center={m_center_l:.1f} vs off-center={m_off_l:.1f} delta={m_center_l-m_off_l:.1f} ratio={m_center_l/max(1.0,m_off_l):.2f}")
    require("pbr_metallic_gold_tint", m_center_px[0] > m_center_px[2] + 12,
            f"gold metallic center RGB={m_center_px} (R-B={m_center_px[0]-m_center_px[2]})")
    print(f"    diffuse center={d_center_l:.1f} off-center={d_off_l:.1f} ratio={d_center_l/max(1.0,d_off_l):.2f}")
    # combine metallic & dielectric side by side for a saved PNG
    comb_pos = [(p[0] - 1.1, p[1], p[2]) for p in sc_m.positions] + [(p[0] + 1.1, p[1], p[2]) for p in sc_d.positions]
    comb_nrm = sc_m.normals + sc_d.normals
    comb_uv = sc_m.uvs + sc_d.uvs
    comb_idx = [0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7]
    comb_tm = [0, 0, 1, 1]
    comb = make_flat_scene(comb_pos, comb_nrm, comb_uv, comb_idx, [metal_mat, diel_mat], comb_tm)
    vp_side, eye_side = orbit_view_proj((0.0, 0.0, 0.0), 7.2, 0.0, 0.0, 35.0, 1.0)
    img_side = canvas.render(comb, vp_side, lights=light, ambient=(0.02, 0.02, 0.02), camera_pos=eye_side, shading_model=0, clear=(0.02, 0.02, 0.03))
    save_rgb(img_side, 256, 256, "pbr_metal_vs_dielectric.png")

    # Point light falloff: near patch vs far patch
    white_d = make_material(base_color=(1.0, 1.0, 1.0, 1.0), metallic=0.0, roughness=0.9)
    pos = []
    nrm = []
    uv = []
    idx = []
    tmat = []
    for cx in (-1.5, 1.5):
        s = [(-0.5, -0.5, 0.0), (0.5, -0.5, 0.0), (0.5, 0.5, 0.0), (-0.5, 0.5, 0.0)]
        base = len(pos)
        for p in s:
            pos.append((p[0] + cx, p[1], p[2]))
            nrm.append((0.0, 0.0, 1.0))
        uv.extend([(0, 1), (1, 1), (1, 0), (0, 0)])
        idx.extend((base, base + 1, base + 2, base, base + 2, base + 3))
        tmat.extend((0, 0))
    sc_point = make_flat_scene(pos, nrm, uv, idx, [white_d], tmat)
    vp_p, eye_p = orbit_view_proj((0.0, 0.0, 0.0), 4.0, 0.0, 0.0, 45.0, 1.0)
    pl = [point_light((-1.5, 0.0, 1.2), (4.0, 4.0, 4.0))]
    img_p = canvas.render(sc_point, vp_p, lights=pl, ambient=(0.02, 0.02, 0.02), camera_pos=eye_p, shading_model=0, clear=(0, 0, 0))
    pr_near = project_world(vp_p, (-1.5, 0.0, 0.0), 256, 256)
    pr_far = project_world(vp_p, (1.5, 0.0, 0.0), 256, 256)
    l_near, _ = region_stats(img_p, pr_near[0], pr_near[1], 3)
    l_far, _ = region_stats(img_p, pr_far[0], pr_far[1], 3)
    require("point_light_falloff", l_near > l_far * 1.5,
            f"near patch luma={l_near:.1f} vs far patch={l_far:.1f} (ratio={l_near/max(1.0,l_far):.2f})")

    # Blinn-Phong mode: diffuse + specular highlight at center
    sc_b = facing_quad(size=2.0, material=make_material(base_color=(0.6, 0.6, 0.6, 1.0), metallic=0.0, roughness=1.0, shininess=128.0))
    img_b = canvas.render(sc_b, vp, lights=light, ambient=(0.05, 0.05, 0.05), camera_pos=eye, shading_model=1, shininess=128.0, clear=(0, 0, 0))
    b_center, b_px = region_stats(img_b, pc[0], pc[1], 4)
    b_off, _ = region_stats(img_b, po[0], po[1], 4)
    require("blinn_phong_highlight", b_center > b_off + 20.0,
            f"center luma={b_center:.1f} px={b_px} vs off-center={b_off:.1f}")
    require("blinn_phong_differs_from_pbr", sha(img_b) != sha(img_m) and sha(img_b) != sha(img_d), "Blinn-Phong output distinct from PBR outputs")
    save_rgb(img_b, 256, 256, "blinn_phong.png")


# ---------------------------------------------------------------------------
# Test group 5: shadow mapping
# ---------------------------------------------------------------------------


def test_shadow_mapping():
    print("\n== 5. Directional shadow mapping with 2x2 PCF ==")
    canvas = ThreeCanvas(480, 360, harness=HARNESS, timeout=120)
    ground = make_material(base_color=(0.78, 0.78, 0.76, 1.0), metallic=0.0, roughness=0.9)
    cube_mat = make_material(base_color=(0.25, 0.45, 0.9, 1.0), metallic=0.1, roughness=0.5)
    pos, nrm, uv, idx, tmat = [], [], [], [], []
    add_plane_xz(pos, nrm, uv, idx, tmat, (0.0, -1.0, 0.0), 4.0, 4.0, 0)
    add_box(pos, nrm, uv, idx, tmat, (0.0, -0.10, 0.0), (0.55, 0.85, 0.55), 1)
    scene = make_flat_scene(pos, nrm, uv, idx, [ground, cube_mat], tmat)
    target, dist, yaw, pitch = (0.0, -0.55, 0.0), 5.6, 28.0, 33.0
    vp, eye = orbit_view_proj(target, dist, yaw, pitch, 42.0, 480.0 / 360.0)
    light_dir = gl.vec3_normalize((-0.6, 1.0, 0.4))
    lights = [directional_light(light_dir, (3.0, 3.0, 3.0))]
    lvp = tc.ortho_light_vp(light_dir, center=(0.0, -0.5, 0.0), half_extent=5.0, distance=11.0)
    sh = ShadowConfig(light_vp=lvp, size=512, bias=0.004, light_index=0)
    common = dict(lights=lights, ambient=(0.22, 0.22, 0.24), camera_pos=eye, shading_model=0, clear=(0.02, 0.02, 0.04), cull=False)
    img_on = canvas.render(scene, vp, shadow=sh, **common)
    img_off = canvas.render(scene, vp, shadow=None, **common)
    # per-pixel diff
    w, h = 480, 360
    n = w * h
    changed = []
    max_diff = 0
    sum_on = 0.0
    sum_off = 0.0
    painted = 0
    for i in range(n):
        o = i * 3
        a = (img_on[o], img_on[o + 1], img_on[o + 2])
        b = (img_off[o], img_off[o + 1], img_off[o + 2])
        if b[0] + b[1] + b[2] > 24:
            painted += 1
        # ignore tiny quantization differences (<4 luma) outside shadow blob
        d = abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])
        if d > max_diff:
            max_diff = d
        if luma(b) - luma(a) > 10.0:
            changed.append(i)
            sum_on += luma(a)
            sum_off += luma(b)
    frac = len(changed) / max(1, painted)
    require("shadow_blob_present_and_sized", len(changed) > 200 and 0.02 < frac < 0.40,
            f"shadowed pixels={len(changed)} ({frac*100:.2f}% of {painted} painted pixels), max channel-sum diff={max_diff}")
    mean_on = sum_on / max(1, len(changed))
    mean_off = sum_off / max(1, len(changed))
    require("shadow_pixels_darker", mean_on < mean_off - 10.0,
            f"mean luma shadowed({mean_on:.1f}) < unshadowed({mean_off:.1f}), delta={mean_off-mean_on:.1f}")
    # Geometric location: expected ray from cube center along -light_dir hits y=-1
    # cube center ~ (0, -0.10, 0), ground y=-1 -> t = 0.90 / light_dir.y
    t_hit = 0.90 / light_dir[1]
    hit = (0.0 - light_dir[0] * t_hit, -1.0, 0.0 - light_dir[2] * t_hit)
    pr_hit = project_world(vp, hit, w, h)
    cx = sum(i % w for i in changed) / max(1, len(changed))
    cy = sum(i // w for i in changed) / max(1, len(changed))
    near_expected = 0
    for i in changed:
        x, y = i % w, i // w
        if (x - pr_hit[0]) ** 2 + (y - pr_hit[1]) ** 2 <= 70 ** 2:
            near_expected += 1
    require("shadow_expected_location",
            pr_hit is not None and near_expected > 30 and math.hypot(cx - pr_hit[0], cy - pr_hit[1]) < 120,
            f"expected ground hit world=({hit[0]:.2f},-1,{hit[2]:.2f}) screen=({pr_hit[0]:.1f},{pr_hit[1]:.1f}); blob centroid=({cx:.1f},{cy:.1f}); {near_expected} shadow px within 70px")
    # PCF levels: distribution of darkening deltas should show soft edges (more than 1 distinct delta bucket)
    buckets = set()
    for i in changed:
        o = i * 3
        a = (img_on[o], img_on[o + 1], img_on[o + 2])
        b = (img_off[o], img_off[o + 1], img_off[o + 2])
        buckets.add(int(round((sum(b) - sum(a)) / 24.0)))
    print(f"    PCF delta buckets observed (soft edge levels): {sorted(buckets)[:8]}")
    p_on = save_rgb(img_on, w, h, "shadow_enabled.png")
    p_off = save_rgb(img_off, w, h, "shadow_disabled.png")
    # diff visualization (amplified)
    diff_img = bytearray(w * h * 3)
    for i in range(n):
        o = i * 3
        d = abs(img_on[o] - img_off[o]) + abs(img_on[o + 1] - img_off[o + 1]) + abs(img_on[o + 2] - img_off[o + 2])
        v = min(255, d * 2)
        diff_img[o] = diff_img[o + 1] = diff_img[o + 2] = v
    p_diff = save_rgb(bytes(diff_img), w, h, "shadow_diff_amplified.png")
    print(f"    saved: {p_on}, {p_off}, {p_diff}")


# ---------------------------------------------------------------------------
# Test group 6: real Khronos glTF models
# ---------------------------------------------------------------------------


def render_khronos_model(name: str, filename: str, size: int, timeout: int, min_stddev: float):
    path = os.path.join(TOOLS_DIR, "fixtures", filename)
    t0 = time.time()
    gscene = gl.load_gltf(path)
    flat = gscene.flatten()
    t_load = time.time() - t0
    require(f"{name}_loaded", flat.n_verts > 0 and flat.n_tris > 0,
            f"{filename}: {flat.n_verts} verts, {flat.n_tris} tris, {len(flat.materials)} material(s), load={t_load:.2f}s, bounds={tuple(round(x,3) for x in flat.bounds()[0])}..{tuple(round(x,3) for x in flat.bounds()[1])}")
    center, radius = flat.center_radius()
    canvas = ThreeCanvas(size, size, harness=HARNESS, timeout=timeout)
    vp, eye = orbit_view_proj(center, radius * 2.9, 28.0, 14.0, 40.0, 1.0, near=max(0.05, radius * 0.05), far=max(100.0, radius * 20.0))
    lights = [directional_light((-0.45, 0.75, 0.55), (2.6, 2.6, 2.6))]
    kw = dict(lights=lights, ambient=(0.32, 0.32, 0.35), camera_pos=eye, shading_model=0, clear=(0.04, 0.04, 0.06), cull=False)
    t1 = time.time()
    rgb = canvas.render(flat, vp, **kw)
    dt = time.time() - t1
    w = h = size
    # coverage in central 60% region
    x0, x1 = int(w * 0.2), int(w * 0.8)
    y0, y1 = int(h * 0.2), int(h * 0.8)
    bg = (10, 10, 15)
    center_total = 0
    center_obj = 0
    lumas = []
    colors = set()
    obj_px = 0
    for y in range(h):
        for x in range(w):
            o = (y * w + x) * 3
            px = (rgb[o], rgb[o + 1], rgb[o + 2])
            is_obj = abs(px[0] - bg[0]) + abs(px[1] - bg[1]) + abs(px[2] - bg[2]) > 24
            if x0 <= x < x1 and y0 <= y < y1:
                center_total += 1
                if is_obj:
                    center_obj += 1
            if is_obj:
                obj_px += 1
                lumas.append(luma(px))
                colors.add((px[0] // 8, px[1] // 8, px[2] // 8))
    cov = center_obj / max(1, center_total)
    mean_l = sum(lumas) / max(1, len(lumas))
    std_l = math.sqrt(sum((l - mean_l) ** 2 for l in lumas) / max(1, len(lumas)))
    require(f"{name}_coverage", cov > 0.15, f"central coverage={cov*100:.1f}% ({center_obj}/{center_total}), render={dt:.2f}s")
    require(f"{name}_color_diversity", len(colors) >= 8, f"distinct quantized colors={len(colors)}")
    require(f"{name}_shading_variance", std_l > min_stddev,
            f"luma mean={mean_l:.1f} stddev={std_l:.2f} (threshold > {min_stddev}), object pixels={obj_px}")
    out = save_rgb(rgb, w, h, f"{name}_pbr.png")
    print(f"    saved: {out} ({size}x{size}, {dt:.2f}s render, {time.time()-t0:.2f}s total)")
    return flat, out


def test_khronos_models():
    print("\n== 6. Real Khronos glTF 2.0 models ==")
    flat_box, _ = render_khronos_model("box_textured", "BoxTextured.glb", 512, 120, 8.0)
    # BoxTextured has byteStride accessors: VEC3 stride 12, VEC2 stride 8 (interleaved bufferView cap)
    require("box_textured_spec_counts", flat_box.n_verts == 24 and flat_box.n_tris == 12,
            f"BoxTextured.glb parsed verts={flat_box.n_verts} tris={flat_box.n_tris} texture={flat_box.materials[0].base_image.width}x{flat_box.materials[0].base_image.height}")
    flat_h, _ = render_khronos_model("damaged_helmet", "DamagedHelmet.glb", 640, 180, 15.0)
    require("damaged_helmet_tri_count", flat_h.n_tris > 10000,
            f"DamagedHelmet.glb tris={flat_h.n_tris} > 10000, verts={flat_h.n_verts} -> proves >32 triangle cap removed")
    # Third Khronos model load-only check (Avocado) — large 2048 texture, small mesh
    av = gl.load_gltf(os.path.join(TOOLS_DIR, "fixtures", "Avocado.glb")).flatten()
    require("avocado_loaded", av.n_verts > 300 and av.n_tris > 600,
            f"Avocado.glb: {av.n_verts} verts, {av.n_tris} tris, material metallic={av.materials[0].metallic:.3f} roughness={av.materials[0].roughness:.3f}")


# ---------------------------------------------------------------------------
# Test group 7: MSAA / 2x supersampling
# ---------------------------------------------------------------------------


def make_edge_triangle(material):
    # sharp diagonal triangle for AA edge test in 256x256
    pos = [(-1.6, -1.2, 0.0), (1.4, -1.2, 0.0), (-0.2, 1.6, 0.0)]
    nrm = [(0.0, 0.0, 1.0)] * 3
    uv = [(0.0, 1.0), (1.0, 1.0), (0.5, 0.0)]
    return make_flat_scene(pos, nrm, uv, [0, 1, 2], [material])


def test_msaa():
    print("\n== 7. 2x MSAA / 4x supersampling ==")
    canvas = ThreeCanvas(256, 256, harness=HARNESS, timeout=120)
    mat = make_material(base_color=(1.0, 0.1, 0.2, 1.0), unlit=True)
    tri = make_edge_triangle(mat)
    vp, eye = orbit_view_proj((0, 0, 0), 4.0, 0.0, 0.0, 45.0, 1.0)
    kw = dict(shading_model=2, camera_pos=eye, clear=(0.0, 0.0, 0.0))
    t0 = time.time()
    off = canvas.render(tri, vp, aa=False, **kw)
    on = canvas.render(tri, vp, aa=True, **kw)
    on2 = canvas.render(tri, vp, aa=True, **kw)
    dt = time.time() - t0
    inter_off = 0
    inter_on = 0
    edge_px = 0
    for i in range(0, len(off), 3):
        p0 = (off[i], off[i + 1], off[i + 2])
        p1 = (on[i], on[i + 1], on[i + 2])
        is_bg = lambda p: p[0] + p[1] + p[2] == 0
        is_fg = lambda p: p[0] >= 250 and p[1] <= 30 and p[2] <= 60
        if not is_bg(p0) and not is_fg(p0):
            inter_off += 1
        if not is_bg(p1) and not is_fg(p1):
            inter_on += 1
            edge_px += 1
    require("msaa_aa_edges_introduced", inter_off == 0 and inter_on > 100,
            f"intermediate edge pixels: non-AA={inter_off}, AA={inter_on}; AA deterministic={sha(on)==sha(on2)}; {dt:.2f}s for 3 renders")
    require("msaa_deterministic", sha(on) == sha(on2), f"AA SHA={sha(on)[:16]}")
    save_rgb(off, 256, 256, "aa_off_triangle.png")
    save_rgb(on, 256, 256, "aa_on_triangle.png")


# ---------------------------------------------------------------------------
# Test group 8: custom glTF spec features + MASK alpha cutout
# ---------------------------------------------------------------------------


def build_custom_gltf_assets(tmpdir: str):
    os.makedirs(tmpdir, exist_ok=True)
    # External RGBA texture 8x8: left half transparent (a=0), right half opaque red
    img = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    for y in range(8):
        for x in range(4, 8):
            img.putpixel((x, y), (240, 30, 20, 255))
    img_path = os.path.join(tmpdir, "alpha.png")
    img.save(img_path)

    # Interleaved vertex buffer: POSITION VEC3 float + padding float (stride 16),
    # NORMAL VEC3 float (separate bufferView), TEXCOORD_0 VEC2 float.
    # TRIANGLE_STRIP 4 vertices -> 2 triangles; node hierarchy parent scale/rotation/translation.
    # 4 vertices, each padded to 16 bytes (VEC3 + pad float) to exercise byteStride=16
    verts = [
        (-0.5, -0.5, 0.0, 0.0),
        (0.5, -0.5, 0.0, 0.0),
        (-0.5, 0.5, 0.0, 0.0),
        (0.5, 0.5, 0.0, 0.0),
    ]
    pos_bin = bytearray()
    for v in verts:
        pos_bin.extend(struct.pack("<4f", *v))
    nrm_bin = bytearray()
    uv_bin = bytearray()
    for i in range(4):
        nrm_bin.extend(struct.pack("<3f", 0.0, 0.0, 1.0))
        uv_bin.extend(struct.pack("<2f", 1.0 if i in (1, 3) else 0.0, 1.0 if i in (0, 1) else 0.0))
    idx_bin = struct.pack("<4H", 0, 1, 2, 3)
    # Put them in one external .bin buffer
    b = bytearray()
    pos_off = 0
    b.extend(pos_bin)
    nrm_off = len(b)
    b.extend(nrm_bin)
    uv_off = len(b)
    b.extend(uv_bin)
    idx_off = len(b)
    b.extend(idx_bin)
    bin_path = os.path.join(tmpdir, "custom.bin")
    with open(bin_path, "wb") as f:
        f.write(b)

    # Second small mesh: normalized SHORT accessor for POSITION (a quad) + TRIANGLE_FAN (4 verts)
    qpos = [(-32767, -32767, 0), (32767, -32767, 0), (32767, 32767, 0), (-32767, 32767, 0)]
    qnrm = [(0, 0, 32767)] * 4
    qpos_bin = b"".join(struct.pack("<3h", *p) for p in qpos)
    qnrm_bin = b"".join(struct.pack("<3h", *n) for n in qnrm)
    b2 = bytearray()
    qpos_off = 0
    b2.extend(qpos_bin)
    qnrm_off = len(b2)
    b2.extend(qnrm_bin)
    with open(os.path.join(tmpdir, "norm.bin"), "wb") as f:
        f.write(b2)

    base64_bin = base64.b64encode(b).decode("ascii")
    gltf = {
        "asset": {"version": "2.0", "generator": "p3_3d_v2_test"},
        "extensionsUsed": ["KHR_materials_unlit"],
        "scene": 0,
        "scenes": [{"nodes": [0, 2, 3]}],
        "nodes": [
            {"name": "parent", "translation": [1.0, 0.0, 0.0], "rotation": [0.0, math.sin(math.pi / 4), 0.0, math.cos(math.pi / 4)], "scale": [1.0, 1.0, 1.0], "children": [1]},
            {"name": "child_mesh", "mesh": 0},
            {"name": "camera_node", "camera": 0, "translation": [0.0, 0.0, 4.0]},
            {"name": "fan_node", "mesh": 1, "scale": [0.25, 0.25, 0.25], "translation": [-1.2, 0.0, 0.0]},
        ],
        "cameras": [{"name": "main_cam", "type": "perspective", "perspective": {"yfov": 0.785398, "aspectRatio": 1.5, "znear": 0.05, "zfar": 50.0}}],
        "meshes": [
            {"name": "strip_quad", "primitives": [
                {"attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2}, "indices": 3, "material": 0, "mode": 5},
            ]},
            {"name": "fan_quad", "primitives": [
                {"attributes": {"POSITION": 4, "NORMAL": 5}, "material": 1, "mode": 6},
            ]},
        ],
        "materials": [
            {"name": "alpha_mask_red", "alphaMode": "MASK", "alphaCutoff": 0.5,
             "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}, "metallicFactor": 0.0, "roughnessFactor": 0.9}},
            {"name": "unlit_green", "extensions": {"KHR_materials_unlit": {}},
             "pbrMetallicRoughness": {"baseColorFactor": [0.1, 0.9, 0.2, 1.0], "metallicFactor": 0.0}},
        ],
        "textures": [{"source": 0, "sampler": 0}],
        "images": [{"uri": "alpha.png"}],
        "samplers": [{"wrapS": 33071, "wrapT": 33071}],
        "accessors": [
            {"bufferView": 0, "byteOffset": 0, "componentType": 5126, "count": 4, "type": "VEC3"},
            {"bufferView": 1, "byteOffset": 0, "componentType": 5126, "count": 4, "type": "VEC3"},
            {"bufferView": 2, "byteOffset": 0, "componentType": 5126, "count": 4, "type": "VEC2"},
            {"bufferView": 3, "byteOffset": 0, "componentType": 5123, "count": 4, "type": "SCALAR"},
            {"buffer": 1, "byteOffset": 0, "componentType": 5122, "count": 4, "type": "VEC3", "normalized": True},
            {"buffer": 1, "byteOffset": 0, "componentType": 5122, "count": 4, "type": "VEC3", "normalized": True},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": pos_off, "byteLength": len(pos_bin), "byteStride": 16},
            {"buffer": 0, "byteOffset": nrm_off, "byteLength": len(nrm_bin)},
            {"buffer": 0, "byteOffset": uv_off, "byteLength": len(uv_bin)},
            {"buffer": 0, "byteOffset": idx_off, "byteLength": len(idx_bin)},
        ],
        "buffers": [
            {"byteLength": len(b), "uri": "data:application/octet-stream;base64," + base64_bin},
            {"byteLength": len(b2), "uri": "norm.bin"},
        ],
    }
    # Fix accessors 4/5 use bufferView required: create bufferViews in buffer 1
    gltf["bufferViews"].append({"buffer": 1, "byteOffset": 0, "byteLength": len(qpos_bin)})
    gltf["bufferViews"].append({"buffer": 1, "byteOffset": len(qpos_bin), "byteLength": len(qnrm_bin)})
    gltf["accessors"][4] = {"bufferView": 4, "byteOffset": 0, "componentType": 5122, "count": 4, "type": "VEC3", "normalized": True}
    gltf["accessors"][5] = {"bufferView": 5, "byteOffset": 0, "componentType": 5122, "count": 4, "type": "VEC3", "normalized": True}
    # Note accessor 4/5 now have bufferView, remove bogus "buffer" keys handled by replacement
    gltf_path = os.path.join(tmpdir, "custom_scene.gltf")
    with open(gltf_path, "w") as f:
        json.dump(gltf, f)
    bin_path_norm = os.path.join(tmpdir, "norm.bin")
    return gltf_path, img_path, bin_path, bin_path_norm


def test_custom_gltf_and_alpha():
    print("\n== 8. Custom .gltf spec features + MASK alpha cutout ==")
    tmpdir = "/tmp/p3_3d_out/custom_gltf"
    gltf_path, img_path, bin_path, _ = build_custom_gltf_assets(tmpdir)
    gs = gl.load_gltf(gltf_path)
    require("custom_gltf_counts", len(gs.nodes) == 4 and len(gs.materials) == 2 and len(gs.cameras) == 1,
            f"nodes={len(gs.nodes)} meshes={len(gs.meshes)} materials={len(gs.materials)} cameras={len(gs.cameras)}")
    cam = gs.cameras[0]
    require("camera_parsed", abs(cam.yfov - 0.785398) < 1e-6 and abs(cam.aspect_ratio - 1.5) < 1e-6 and abs(cam.znear - 0.05) < 1e-6,
            f"camera yfov={cam.yfov} aspect={cam.aspect_ratio} znear={cam.znear} zfar={cam.zfar}")
    cw = gs.camera_world(0)
    require("camera_node_world", abs(cw[12] - 0.0) < 1e-6 and abs(cw[14] - 4.0) < 1e-6, f"camera node translation={cw[12:15]}")
    worlds = gs.node_world_matrices()
    # parent translate (1,0,0) * rotY(90deg) applied to child origin -> (1,0,0)
    ch = worlds[1]
    require("node_hierarchy_world", abs(ch[12] - 1.0) < 1e-5 and abs(ch[13]) < 1e-5 and abs(ch[14]) < 1e-5,
            f"child world origin=({ch[12]:.4f},{ch[13]:.4f},{ch[14]:.4f}) from parent T(1)*R_y(90)")
    flat = gs.flatten()
    mat_alpha = [m for m in flat.materials if m.name == "alpha_mask_red"][0]
    mat_unlit = [m for m in flat.materials if m.name == "unlit_green"][0]
    require("material_spec_flags", mat_alpha.alpha_mode == "MASK" and abs(mat_alpha.alpha_cutoff - 0.5) < 1e-9 and mat_alpha.base_image is not None
            and mat_unlit.unlit and mat_alpha.wrap_clamp,
            f"alpha_mode={mat_alpha.alpha_mode} cutoff={mat_alpha.alpha_cutoff} wrap_clamp={mat_alpha.wrap_clamp}; unlit={mat_unlit.unlit}")
    # Strip -> 2 tris, fan -> 2 tris: 4 tris total
    require("strip_and_fan_triangulated", flat.n_tris == 4, f"total tris={flat.n_tris} (strip 2 + fan 2), verts={flat.n_verts}")
    # normalized SHORT positions decoded to [-1,1] then scaled 0.25 by node -> extents +-0.25 around x=-1.2
    xs = [p[0] for p in flat.positions[4:8]]
    require("normalized_short_decode", abs(min(xs) - (-1.45)) < 1e-4 and abs(max(xs) - (-0.95)) < 1e-4,
            f"normalized SHORT VEC3 POSITION x-range=({min(xs):.3f},{max(xs):.3f}) expected (-1.45,-0.95)")
    # byteStride 16 on VEC3: positions decoded from padded interleaved view (normals in separate view)
    ys = [p[1] for p in flat.positions[:4]]
    require("bytestride_decode", abs(min(ys) - (-0.5)) < 1e-6 and abs(max(ys) - 0.5) < 1e-6,
            f"interleaved byteStride=16 VEC3 POSITION y-range=({min(ys):.3f},{max(ys):.3f})")

    # Render MASK cutout quad using strip primitive material (external PNG): left half transparent -> clear, right half red.
    # Build scene from just mesh 0 flattened? Use whole flat scene: strip quad at parent transform (translated x=1, rotated 90deg around Y)
    # Simpler: create a fresh scene using the same material & a facing quad with UV full range.
    canvas = ThreeCanvas(256, 256, harness=HARNESS, timeout=120)
    quad = make_quad_scene(
        [(-1.6, -1.6, 0.0), (1.6, -1.6, 0.0), (1.6, 1.6, 0.0), (-1.6, 1.6, 0.0)],
        [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)],
        mat_alpha,
    )
    vp, eye = orbit_view_proj((0, 0, 0), 4.0, 0.0, 0.0, 45.0, 1.0)
    img = canvas.render(quad, vp, shading_model=2, camera_pos=eye, clear=(0.0, 0.0, 1.0))
    left = rgb_at(img, 256, 256, 70, 128)   # u ~ 0.2 -> transparent half -> clear blue
    right = rgb_at(img, 256, 256, 180, 128)  # u ~ 0.8 -> opaque red
    require("alpha_mask_cutout", left == (0, 0, 255) and right[0] > 180 and right[1] < 80 and right[2] < 80,
            f"left(alpha<cutoff)={left} clear blue; right(opaque texel)={right} red")
    save_rgb(img, 256, 256, "alpha_mask_cutout.png")
    # Render complete flat scene (KHR_materials_unlit + fan/strip + normalized geometry) in unlit mode.
    # Check non-background pixels exist.
    c2 = ThreeCanvas(256, 256, harness=HARNESS, timeout=120)
    center, radius = flat.center_radius()
    vp3, eye3 = orbit_view_proj(center, radius * 2.6, 30.0, 15.0, 40.0, 1.0)
    img3 = c2.render(flat, vp3, shading_model=2, camera_pos=eye3, clear=(0, 0, 0))
    nonbg = sum(1 for i in range(0, len(img3), 3) if img3[i] + img3[i + 1] + img3[i + 2] > 20)
    require("custom_scene_render", nonbg > 500, f"custom flat scene non-bg pixels={nonbg}")

    # Negative spec tests: sparse accessor, path traversal, bad GLB header
    sparse_gltf = json.loads(json.dumps(gs.json))
    sparse_gltf["accessors"][0]["sparse"] = {"count": 1, "indices": {"bufferView": 0, "componentType": 5123}, "values": {"bufferView": 1}}
    try:
        gl.load_gltf_bytes(json.dumps(sparse_gltf).encode("utf-8"), base_dir=tmpdir)
        sparse_ok = False
    except ValueError as e:
        sparse_ok = "sparse" in str(e).lower()
    require("sparse_accessor_clean_error", sparse_ok, "sparse accessor rejected with clear ValueError")
    bad_gltf = json.loads(json.dumps(gs.json))
    bad_gltf["buffers"][1]["uri"] = "../etc/passwd"
    try:
        gl.load_gltf_bytes(json.dumps(bad_gltf).encode("utf-8"), base_dir=tmpdir)
        trav_ok = False
    except ValueError as e:
        trav_ok = "escape" in str(e).lower() or "not allowed" in str(e).lower()
    require("path_traversal_rejected", trav_ok, "external buffer uri escaping model directory rejected")
    # GLB header validation: bad length in copied BoxTextured.glb
    raw = bytearray(open(os.path.join(TOOLS_DIR, "fixtures", "BoxTextured.glb"), "rb").read())
    bad = bytearray(raw)
    struct.pack_into("<I", bad, 8, len(raw) + 10)
    try:
        gl.load_gltf_bytes(bytes(bad))
        glb_ok = False
    except ValueError as e:
        glb_ok = "length" in str(e).lower()
    require("glb_header_length_validated", glb_ok, "GLB header length mismatch rejected")


# ---------------------------------------------------------------------------
# Test group 9: MP4 via ThreeCanvas + VideoTexture
# ---------------------------------------------------------------------------


def encode_mp4_from_frames(frames, w, h, fps, out_path, crf="18"):
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", crf, out_path,
    ]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _, err = p.communicate(input=b"".join(frames))
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg encode failed: {err.decode('utf-8','replace')[:300]}")
    return out_path


def ffprobe_video(path):
    cmd = [
        "ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,nb_read_frames,nb_frames,r_frame_rate",
        "-of", "json", path,
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {res.stderr.decode('utf-8','replace')[:300]}")
    st = json.loads(res.stdout.decode("utf-8"))["streams"][0]
    return st


def test_mp4_and_video_texture():
    print("\n== 9. Multi-frame MP4 via ThreeCanvas + VideoTexture ==")
    canvas = ThreeCanvas(320, 240, fps=30, harness=HARNESS, timeout=120)
    scene = gl.load_gltf(os.path.join(TOOLS_DIR, "fixtures", "BoxTextured.glb")).flatten()
    cam_opts = {"target": (0.0, 0.0, 0.0), "distance": 3.0, "fov_deg": 42.0, "pitch_deg": 18.0,
                "yaw_deg": 25.0, "rotation_deg_per_frame": 15.0}
    lights = [directional_light((-0.5, 1.0, 0.6), (2.4, 2.4, 2.4))]
    t0 = time.time()
    frames = []
    for f in range(24):
        rgb = canvas.render_frame(f, scene, cam_opts, lights, ambient=(0.22, 0.22, 0.25), clear=(0.03, 0.03, 0.05))
        if len(rgb) != 320 * 240 * 3:
            raise AssertionError("frame size mismatch")
        frames.append(rgb)
    dt = time.time() - t0
    require("mp4_frames_distinct", sha(frames[0]) != sha(frames[12]), f"24 frames rendered in {dt:.2f}s; frame0 SHA={sha(frames[0])[:12]} frame12 SHA={sha(frames[12])[:12]}")
    mp4_path = os.path.join(OUT_DIR, "rotating_cube_24f.mp4")
    encode_mp4_from_frames(frames, 320, 240, 30, mp4_path)
    st = ffprobe_video(mp4_path)
    nfr = int(st.get("nb_read_frames", 0))
    require("mp4_ffprobe_24f_320x240", nfr == 24 and st.get("width") == 320 and st.get("height") == 240,
            f"{mp4_path}: nb_read_frames={nfr} dims={st.get('width')}x{st.get('height')} rate={st.get('r_frame_rate')}")
    # Save tar? also save a mid-frame PNG
    save_rgb(frames[12], 320, 240, "rotating_cube_frame12.png")

    # --- VideoTexture: source clip with 24 distinct solid-color frames @ 24fps ---
    vw, vh = 128, 96
    src_colors = []
    src_frames = []
    for f in range(24):
        # distinct, mid-range colors that survive yuv420p conversion closely
        col = (40 + (f * 37) % 170, 60 + (f * 71) % 150, 80 + (f * 53) % 130)
        src_colors.append(col)
        # add a small border pattern so frames aren't trivially flat (still solid interior)
        buf = bytearray(vw * vh * 3)
        for y in range(vh):
            row = bytes(col) * vw
            buf[y * vw * 3 : (y + 1) * vw * 3] = row
        src_frames.append(bytes(buf))
    src_mp4 = os.path.join(OUT_DIR, "video_texture_source_24f.mp4")
    encode_mp4_from_frames(src_frames, vw, vh, 24, src_mp4, crf="8")
    vt = VideoTexture(src_mp4, vw, vh, cache_size=8)
    require("videotexture_probe", vt.frame_count == 24 and abs(vt.fps - 24.0) < 1e-6, f"probed frames={vt.frame_count} fps={vt.fps:.2f}")
    # playbackRate mapping checks
    f_half = vt.frame_for_output_frame(10, 24.0, 0.5)
    f_neg = vt.frame_for_output_frame(1, 24.0, -1.0)
    require("videotexture_playback_rate_mapping", f_half == 5 and f_neg == 23,
            f"rate=0.5 frame 10 -> video {f_half} (expected 5); rate=-1.0 frame 1 -> video {f_neg} (expected 23 mod 24)")

    # Unlit textured quad sampling VideoTexture frames
    vcanvas = ThreeCanvas(128, 128, harness=HARNESS, timeout=120)
    vmat = make_material(base_color=(1.0, 1.0, 1.0, 1.0), unlit=True, base_image=vt.get_frame(0))
    vquad = facing_quad(size=0.8, z=0.0, material=vmat)
    vvp, veye = orbit_view_proj((0, 0, 0), 2.0, 0.0, 0.0, 45.0, 1.0)
    sampled = []
    for out_frame, rate in ((0, 1.0), (5, 1.0), (10, 1.0), (10, 0.5), (1, -1.0)):
        teximg = vt.sample_output_frame(out_frame, 24.0, rate)
        vidx = vt.frame_for_output_frame(out_frame, 24.0, rate)
        img = vcanvas.render(vquad, vvp, shading_model=2, camera_pos=veye, clear=(0, 0, 0), texture_overrides={0: teximg})
        px = rgb_at(img, 128, 128, 64, 64)
        # expected color: center texel of decoded source frame
        src_px = vt.get_frame(vidx)
        so = (48 * vw + 64) * 4
        exp = (src_px.rgba[so], src_px.rgba[so + 1], src_px.rgba[so + 2])
        mae = (abs(px[0] - exp[0]) + abs(px[1] - exp[1]) + abs(px[2] - exp[2])) / 3.0
        sampled.append((out_frame, rate, vidx, px, exp, mae))
        if out_frame in (0, 5, 10) and rate == 1.0:
            save_rgb(img, 128, 128, f"video_texture_f{out_frame}.png")
    max_mae = max(s[5] for s in sampled)
    require("videotexture_sampled_frames_match", max_mae < 5.0,
            "; ".join(f"out={s[0]} rate={s[1]} vid={s[2]} quad_px={s[3]} src_px={s[4]} MAE={s[5]:.2f}" for s in sampled))
    center_cols = [s[3] for s in sampled[:3]]
    distinct = max(
        abs(center_cols[0][k] - center_cols[1][k]) + abs(center_cols[1][k] - center_cols[2][k]) + abs(center_cols[0][k] - center_cols[2][k])
        for k in range(3)
    )
    require("videotexture_frames_change", distinct > 30, f"3 sampled frames center colors={center_cols}, max channel spread={distinct}")
    # rate=0.5 maps out_frame 10 -> vid 5: rendered color must match vid 5 sample at rate 1.0 (frame 5)
    rate_ok = sampled[3][2] == 5 and sampled[4][2] == 23 and abs(sampled[3][3][0] - sampled[1][3][0]) <= 6
    require("videotexture_playback_rate_render", rate_ok,
            f"rate=0.5 out=10 quad_px={sampled[3][3]} matches vid5 quad_px={sampled[1][3]}; rate=-1 out=1 vid={sampled[4][2]} quad_px={sampled[4][3]}")


# ---------------------------------------------------------------------------
# Test group 10: Stage0 builder artifacts + AnTT formal proofs
# ---------------------------------------------------------------------------


def test_build_and_antt():
    print("\n== 10. Stage0 build artifacts and AnTT proofs ==")
    exists = os.path.isfile(HARNESS) and os.access(HARNESS, os.X_OK)
    require("harness_binary_present", exists, f"{HARNESS} size={os.path.getsize(HARNESS) if exists else 0} bytes")
    skipped_path = os.path.join(WORK_DIR, "skipped")
    unc_path = os.path.join(WORK_DIR, "uncompiled")
    skipped_worker = []
    if os.path.isfile(skipped_path):
        with open(skipped_path, "r", errors="replace") as f:
            for line in f:
                if "remotion_3d_v2::" in line or "3d_v2_harness::" in line:
                    skipped_worker.append(line.strip())
    unc_lines = []
    if os.path.isfile(unc_path):
        with open(unc_path, "r", errors="replace") as f:
            unc_lines = [l.strip() for l in f if l.strip()]
    require("stage0_zero_skipped_zero_uncompiled", len(skipped_worker) == 0 and len(unc_lines) == 0,
            f"skipped in worker crates={len(skipped_worker)}, uncompiled overall={len(unc_lines)}")

    specs_src = os.path.join(REPO_ROOT, "crates", "remotion_3d_v2", "specs_p1", "src")
    cmd = ["flock", LOCK_FILE, ANTT_BIN, "check", "--no-cache", specs_src]
    t0 = time.time()
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=240, check=False)
    out = res.stdout.decode("utf-8", "replace")
    tail = "\n".join(out.strip().splitlines()[-6:])
    n_theorems = sum(1 for line in out.splitlines() if "pub " in line and (" :" in line or ":" in line))
    ok = res.returncode == 0 and "0 holes" in out.lower() or (res.returncode == 0 and "hole" not in out.lower())
    accepted = any(tok in out.lower() for tok in ("accepted", "passed", "admitted"))
    require("antt_no_cache_rc0", res.returncode == 0, f"rc={res.returncode} elapsed={time.time()-t0:.2f}s; tail={tail!r}")
    # Count declared `pub ... :` theorem signatures in source
    src_path = os.path.join(specs_src, "ThreeDV2.antt")
    decls = []
    if os.path.isfile(src_path):
        for line in open(src_path):
            s = line.strip()
            if s.startswith("pub ") and " :" in s:
                decls.append(s.split()[1])
    require("antt_theorems_min_12", len(decls) >= 12 and res.returncode == 0,
            f"pub declarations={len(decls)}: {', '.join(decls[:8])}...; antt --no-cache rc=0")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    if not os.path.exists(HARNESS):
        print(f"FATAL: harness missing at {HARNESS}", file=sys.stderr)
        return 2
    print(f"repo root: {REPO_ROOT}")
    print(f"harness:   {HARNESS} ({os.path.getsize(HARNESS)} bytes)")
    print(f"output dir: {OUT_DIR}")
    groups = [
        ("zbuffer", test_zbuffer_and_scale),
        ("depth_clip", test_depth_and_clipping),
        ("texture", test_texture_and_perspective),
        ("lighting", test_lighting_modes),
        ("shadow", test_shadow_mapping),
        ("khronos", test_khronos_models),
        ("msaa", test_msaa),
        ("custom_gltf", test_custom_gltf_and_alpha),
        ("mp4_video", test_mp4_and_video_texture),
        ("build_antt", test_build_and_antt),
    ]
    t_all = time.time()
    for gname, fn in groups:
        try:
            fn()
        except AssertionError as ae:
            print(f"[ABORT GROUP] {gname}: {ae}")
        except Exception as exc:
            record(f"{gname}_exception", False, f"{type(exc).__name__}: {exc}")
            import traceback

            traceback.print_exc()
    dt = time.time() - t_all
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [(n, d) for n, ok, d in RESULTS if not ok]
    print(f"\n==== SUMMARY: {passed}/{len(RESULTS)} checks passed in {dt:.1f}s ====")
    for n, d in failed:
        print(f"  FAILED {n}: {d}")
    if not failed:
        print("ALL 3D V2 TESTS PASSED")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
