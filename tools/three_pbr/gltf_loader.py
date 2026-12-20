"""Pure-Python glTF 2.0 (.glb / .gltf) loader and scene flattening bridge.

Decodes GLB binary containers (validated magic/version/length/chunks), external
or data-URI `.gltf` buffers (confined to the model directory), bufferViews with
interleaved `byteStride`, accessors (all component types, normalized integers,
non-sparse), meshes/primitives (TRIANGLES / TRIANGLE_STRIP / TRIANGLE_FAN,
generated normals when NORMAL is absent), PBR metallic-roughness materials with
embedded or external PNG/JPEG textures decoded through PIL, node hierarchies
(TRS quaternion or matrix) and perspective cameras.

The flattened `FlatScene` is world-space geometry ready for the Rattle packet
builder in `three_canvas.py` (positions/normals/uvs Q16.16 + per-triangle
material index + flat RGBA texture atlas).
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image
except Exception:  # pragma: no cover - PIL is present on the devbox
    Image = None

GLB_MAGIC = 0x46546C67  # "glTF"
CHUNK_JSON = 0x4E4F534A  # "JSON"
CHUNK_BIN = 0x004E4942  # "BIN\0"

# ---------------------------------------------------------------------------
# Small pure-Python column-major 4x4 matrix helpers (match glTF / OpenGL)
# ---------------------------------------------------------------------------


def mat4_identity() -> List[float]:
    return [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def mat4_mul(a: Sequence[float], b: Sequence[float]) -> List[float]:
    out = [0.0] * 16
    for c in range(4):
        for r in range(4):
            s = 0.0
            for k in range(4):
                s += a[k * 4 + r] * b[c * 4 + k]
            out[c * 4 + r] = s
    return out


def mat4_translate(x: float, y: float, z: float) -> List[float]:
    m = mat4_identity()
    m[12], m[13], m[14] = x, y, z
    return m


def mat4_scale(x: float, y: float, z: float) -> List[float]:
    m = mat4_identity()
    m[0], m[5], m[10] = x, y, z
    return m


def mat4_from_quat(qx: float, qy: float, qz: float, qw: float) -> List[float]:
    n = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    if n <= 1e-12:
        return mat4_identity()
    x, y, z, w = qx / n, qy / n, qz / n, qw / n
    m = mat4_identity()
    m[0] = 1.0 - 2.0 * (y * y + z * z)
    m[1] = 2.0 * (x * y + z * w)
    m[2] = 2.0 * (x * z - y * w)
    m[4] = 2.0 * (x * y - z * w)
    m[5] = 1.0 - 2.0 * (x * x + z * z)
    m[6] = 2.0 * (y * z + x * w)
    m[8] = 2.0 * (x * z + y * w)
    m[9] = 2.0 * (y * z - x * w)
    m[10] = 1.0 - 2.0 * (x * x + y * y)
    return m


def mat4_from_trs(
    translation: Sequence[float] = (0.0, 0.0, 0.0),
    rotation: Sequence[float] = (0.0, 0.0, 0.0, 1.0),
    scale: Sequence[float] = (1.0, 1.0, 1.0),
) -> List[float]:
    t = mat4_translate(translation[0], translation[1], translation[2])
    r = mat4_from_quat(rotation[0], rotation[1], rotation[2], rotation[3])
    s = mat4_scale(scale[0], scale[1], scale[2])
    return mat4_mul(t, mat4_mul(r, s))


def mat4_rotate_x(angle_rad: float) -> List[float]:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    m = mat4_identity()
    m[5], m[6], m[9], m[10] = c, s, -s, c
    return m


def mat4_rotate_y(angle_rad: float) -> List[float]:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    m = mat4_identity()
    m[0], m[2], m[8], m[10] = c, -s, s, c
    return m


def mat4_rotate_z(angle_rad: float) -> List[float]:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    m = mat4_identity()
    m[0], m[1], m[4], m[5] = c, s, -s, c
    return m


def mat4_transpose(m: Sequence[float]) -> List[float]:
    out = [0.0] * 16
    for c in range(4):
        for r in range(4):
            out[c * 4 + r] = m[r * 4 + c]
    return out


def mat4_inverse(m: Sequence[float]) -> List[float]:
    """Gauss-Jordan 4x4 inverse with partial pivoting (pure Python)."""
    aug = [[float(m[c * 4 + r]) for c in range(4)] + [1.0 if r == k else 0.0 for k in range(4)] for r in range(4)]
    for col in range(4):
        piv = max(range(col, 4), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) < 1e-12:
            return mat4_identity()
        if piv != col:
            aug[col], aug[piv] = aug[piv], aug[col]
        pv = aug[col][col]
        for k in range(8):
            aug[col][k] /= pv
        for r in range(4):
            if r == col:
                continue
            f = aug[r][col]
            if f != 0.0:
                for k in range(8):
                    aug[r][k] -= f * aug[col][k]
    inv = [0.0] * 16
    for c in range(4):
        for r in range(4):
            inv[c * 4 + r] = aug[r][4 + c]
    return inv


def mat4_transform_point(m: Sequence[float], p: Sequence[float]) -> Tuple[float, float, float]:
    x, y, z = float(p[0]), float(p[1]), float(p[2])
    ox = m[0] * x + m[4] * y + m[8] * z + m[12]
    oy = m[1] * x + m[5] * y + m[9] * z + m[13]
    oz = m[2] * x + m[6] * y + m[10] * z + m[14]
    ow = m[3] * x + m[7] * y + m[11] * z + m[15]
    if abs(ow) > 1e-12 and abs(ow - 1.0) > 1e-12:
        ox, oy, oz = ox / ow, oy / ow, oz / ow
    return (ox, oy, oz)


def mat3_normal_from_mat4(m: Sequence[float]) -> List[float]:
    """Inverse-transpose of the upper-left 3x3 (row-major 9 floats)."""
    a00, a01, a02 = m[0], m[4], m[8]
    a10, a11, a12 = m[1], m[5], m[9]
    a20, a21, a22 = m[2], m[6], m[10]
    c00 = a11 * a22 - a12 * a21
    c01 = a12 * a20 - a10 * a22
    c02 = a10 * a21 - a11 * a20
    c10 = a02 * a21 - a01 * a22
    c11 = a00 * a22 - a02 * a20
    c12 = a01 * a20 - a00 * a21
    c20 = a01 * a12 - a02 * a11
    c21 = a02 * a10 - a00 * a12
    c22 = a00 * a11 - a01 * a10
    det = a00 * c00 + a01 * c01 + a02 * c02
    if abs(det) < 1e-12:
        return [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    return [
        c00 / det, c01 / det, c02 / det,
        c10 / det, c11 / det, c12 / det,
        c20 / det, c21 / det, c22 / det,
    ]


def mat3_transform_normal(nm: Sequence[float], n: Sequence[float]) -> Tuple[float, float, float]:
    x, y, z = float(n[0]), float(n[1]), float(n[2])
    ox = nm[0] * x + nm[1] * y + nm[2] * z
    oy = nm[3] * x + nm[4] * y + nm[5] * z
    oz = nm[6] * x + nm[7] * y + nm[8] * z
    ln = math.sqrt(ox * ox + oy * oy + oz * oz)
    if ln <= 1e-12:
        return (0.0, 0.0, 1.0)
    return (ox / ln, oy / ln, oz / ln)


def vec3_normalize(v: Sequence[float]) -> Tuple[float, float, float]:
    ln = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if ln <= 1e-12:
        return (0.0, 0.0, 1.0)
    return (v[0] / ln, v[1] / ln, v[2] / ln)


def vec3_cross(a: Sequence[float], b: Sequence[float]) -> Tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def mat4_look_at(eye: Sequence[float], target: Sequence[float], up: Sequence[float]) -> List[float]:
    fx, fy, fz = target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]
    f = vec3_normalize((fx, fy, fz))
    s = vec3_normalize(vec3_cross(f, up))
    u = vec3_cross(s, f)
    tx = -(s[0] * eye[0] + s[1] * eye[1] + s[2] * eye[2])
    ty = -(u[0] * eye[0] + u[1] * eye[1] + u[2] * eye[2])
    tz = (f[0] * eye[0] + f[1] * eye[1] + f[2] * eye[2])
    return [
        s[0], u[0], -f[0], 0.0,
        s[1], u[1], -f[1], 0.0,
        s[2], u[2], -f[2], 0.0,
        tx, ty, tz, 1.0,
    ]


def mat4_perspective(fovy_rad: float, aspect: float, near: float, far: float) -> List[float]:
    f = 1.0 / math.tan(fovy_rad / 2.0)
    m = [0.0] * 16
    m[0] = f / aspect
    m[5] = f
    m[10] = (far + near) / (near - far)
    m[11] = -1.0
    m[14] = (2.0 * far * near) / (near - far)
    return m


# ---------------------------------------------------------------------------
# Data records
# ---------------------------------------------------------------------------


@dataclass
class TextureImage:
    width: int
    height: int
    rgba: bytes  # width * height * 4 bytes, row-major top-to-bottom

    def to_pil(self):
        if Image is None:
            raise RuntimeError("PIL unavailable")
        img = Image.frombytes("RGBA", (self.width, self.height), self.rgba)
        return img


@dataclass
class Material:
    name: str = ""
    base_color_factor: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    metallic: float = 1.0
    roughness: float = 1.0
    emissive_factor: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    emissive_approx: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    alpha_mode: str = "OPAQUE"
    alpha_cutoff: float = 0.5
    double_sided: bool = False
    unlit: bool = False
    base_image: Optional[TextureImage] = None
    wrap_clamp: bool = False
    shininess: float = 32.0
    uv_transform: Tuple[float, float, float, float] = (1.0, 1.0, 0.0, 0.0)
    has_normal_texture: bool = False
    has_mr_texture: bool = False
    has_emissive_texture: bool = False

    @property
    def textured(self) -> bool:
        return self.base_image is not None


@dataclass
class Camera:
    name: str = ""
    yfov: float = math.radians(45.0)
    aspect_ratio: Optional[float] = None
    znear: float = 0.1
    zfar: float = 1000.0
    node_index: int = -1


@dataclass
class Primitive:
    positions: List[Tuple[float, float, float]]
    normals: List[Tuple[float, float, float]]
    uvs: List[Tuple[float, float]]
    indices: List[int]
    material_index: int
    mode: int
    vertex_count: int

    @property
    def triangle_count(self) -> int:
        return len(self.indices) // 3


@dataclass
class Mesh:
    name: str
    primitives: List[Primitive]


@dataclass
class Node:
    index: int
    name: str = ""
    children: List[int] = field(default_factory=list)
    mesh: int = -1
    camera: int = -1
    local_matrix: List[float] = field(default_factory=mat4_identity)


@dataclass
class FlatScene:
    positions: List[Tuple[float, float, float]]
    normals: List[Tuple[float, float, float]]
    uvs: List[Tuple[float, float]]
    indices: List[int]
    tri_material: List[int]
    materials: List[Material]
    cameras: List[Camera] = field(default_factory=list)
    camera_worlds: Dict[int, List[float]] = field(default_factory=dict)

    @property
    def n_verts(self) -> int:
        return len(self.positions)

    @property
    def n_tris(self) -> int:
        return len(self.indices) // 3

    def bounds(self) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
        if not self.positions:
            return ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        mn = [float("inf")] * 3
        mx = [float("-inf")] * 3
        for p in self.positions:
            for k in range(3):
                if p[k] < mn[k]:
                    mn[k] = p[k]
                if p[k] > mx[k]:
                    mx[k] = p[k]
        return ((mn[0], mn[1], mn[2]), (mx[0], mx[1], mx[2]))

    def center_radius(self) -> Tuple[Tuple[float, float, float], float]:
        lo, hi = self.bounds()
        c = ((lo[0] + hi[0]) * 0.5, (lo[1] + hi[1]) * 0.5, (lo[2] + hi[2]) * 0.5)
        r = 0.0
        for p in self.positions:
            d = math.sqrt((p[0] - c[0]) ** 2 + (p[1] - c[1]) ** 2 + (p[2] - c[2]) ** 2)
            if d > r:
                r = d
        return c, (r if r > 1e-6 else 1.0)

    def build_texture_atlas(self) -> Tuple[bytes, List[Tuple[int, int, int, int]]]:
        """Pack each material's base-color image tightly into one RGBA byte buffer.

        Returns (atlas_bytes, meta) where meta[m] = (byte_offset, tex_w, tex_h, enabled).
        """
        atlas = bytearray()
        by_image: Dict[int, Tuple[int, int, int, int]] = {}
        meta: List[Tuple[int, int, int, int]] = []
        for mat in self.materials:
            img = mat.base_image
            if img is None:
                meta.append((0, 0, 0, 0))
                continue
            key = id(img)
            if key not in by_image:
                off = len(atlas)
                atlas.extend(img.rgba)
                by_image[key] = (off, img.width, img.height, 1)
            meta.append(by_image[key])
        return bytes(atlas), meta


# ---------------------------------------------------------------------------
# Accessor / buffer decoding
# ---------------------------------------------------------------------------

_COMPONENT = {
    5120: ("b", 1),
    5121: ("B", 1),
    5122: ("h", 2),
    5123: ("H", 2),
    5125: ("I", 4),
    5126: ("f", 4),
}
_TYPE_COUNT = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}


def _read_accessor(gltf: dict, buffers: List[bytes], acc_index: int) -> List:
    accs = gltf.get("accessors", [])
    if acc_index < 0 or acc_index >= len(accs):
        raise ValueError(f"accessor index {acc_index} out of range")
    acc = accs[acc_index]
    if "sparse" in acc and acc["sparse"]:
        raise ValueError("sparse accessors are not supported")
    ctype = acc.get("componentType")
    if ctype not in _COMPONENT:
        raise ValueError(f"unsupported componentType {ctype}")
    fmt, csize = _COMPONENT[ctype]
    atype = acc.get("type")
    if atype not in _TYPE_COUNT:
        raise ValueError(f"unsupported accessor type {atype}")
    ncomp = _TYPE_COUNT[atype]
    count = int(acc.get("count", 0))
    normalized = bool(acc.get("normalized", False))
    if "bufferView" not in acc:
        zeros = [0.0 if fmt == "f" else 0] * ncomp
        return [zeros[0] if ncomp == 1 else tuple(zeros) for _ in range(count)]
    bv_idx = acc["bufferView"]
    bvs = gltf.get("bufferViews", [])
    if bv_idx < 0 or bv_idx >= len(bvs):
        raise ValueError(f"bufferView index {bv_idx} out of range")
    bv = bvs[bv_idx]
    buf_idx = bv.get("buffer", 0)
    if buf_idx < 0 or buf_idx >= len(buffers):
        raise ValueError(f"buffer index {buf_idx} out of range")
    buf = buffers[buf_idx]
    base = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    elem_size = csize * ncomp
    stride = int(bv.get("byteStride", 0)) or elem_size
    if stride < elem_size:
        raise ValueError("bufferView byteStride smaller than accessor element size")
    view_end = int(bv.get("byteOffset", 0)) + int(bv.get("byteLength", 0))
    if base < 0 or count > 0 and base + (count - 1) * stride + elem_size > len(buf):
        raise ValueError("accessor out of buffer bounds")
    if base + (count - 1) * stride + elem_size > view_end and count > 0:
        raise ValueError("accessor out of bufferView bounds")
    sf = struct.Struct("<" + fmt * ncomp)
    out = []
    for i in range(count):
        vals = sf.unpack_from(buf, base + i * stride)
        if normalized:
            conv = []
            for v in vals:
                if ctype == 5120:
                    conv.append(max(v / 127.0, -1.0))
                elif ctype == 5121:
                    conv.append(v / 255.0)
                elif ctype == 5122:
                    conv.append(max(v / 32767.0, -1.0))
                elif ctype == 5123:
                    conv.append(v / 65535.0)
                elif ctype == 5125:
                    conv.append(v / 4294967295.0)
                else:
                    conv.append(float(v))
            vals = tuple(conv)
        elif ctype == 5126:
            vals = tuple(float(v) for v in vals)
        if ncomp == 1:
            out.append(vals[0])
        else:
            out.append(tuple(vals))
    return out


def _triangulate(indices: List[int], mode: int) -> List[int]:
    n = len(indices)
    if mode == 4:  # TRIANGLES
        if n % 3 != 0:
            raise ValueError("TRIANGLES index count not divisible by 3")
        return list(indices)
    out: List[int] = []
    if mode == 5:  # TRIANGLE_STRIP
        if n < 3:
            return out
        for i in range(n - 2):
            a, b, c = indices[i], indices[i + 1], indices[i + 2]
            if i % 2 == 0:
                out.extend((a, b, c))
            else:
                out.extend((b, a, c))
        return out
    if mode == 6:  # TRIANGLE_FAN
        if n < 3:
            return out
        for i in range(1, n - 1):
            out.extend((indices[0], indices[i], indices[i + 1]))
        return out
    raise ValueError(f"unsupported primitive mode {mode}")


def _compute_normals(positions, indices):
    acc = [[0.0, 0.0, 0.0] for _ in range(len(positions))]
    for t in range(0, len(indices), 3):
        ia, ib, ic = indices[t], indices[t + 1], indices[t + 2]
        if ia >= len(positions) or ib >= len(positions) or ic >= len(positions):
            continue
        pa, pb, pc = positions[ia], positions[ib], positions[ic]
        ab = (pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2])
        ac = (pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2])
        n = vec3_cross(ab, ac)
        for idx in (ia, ib, ic):
            acc[idx][0] += n[0]
            acc[idx][1] += n[1]
            acc[idx][2] += n[2]
    return [vec3_normalize(a) for a in acc]


def _decode_data_uri(uri: str) -> bytes:
    if not uri.startswith("data:"):
        raise ValueError("not a data URI")
    comma = uri.find(",")
    if comma < 0:
        raise ValueError("malformed data URI")
    meta = uri[5:comma]
    data = uri[comma + 1 :]
    if ";base64" in meta:
        return base64.b64decode(data)
    from urllib.parse import unquote_to_bytes

    return unquote_to_bytes(data)


def _resolve_external(uri: str, base_dir: Optional[str], what: str) -> bytes:
    if uri.startswith("data:"):
        return _decode_data_uri(uri)
    if base_dir is None:
        raise ValueError(f"{what}: external uri {uri!r} requires a base directory")
    from urllib.parse import unquote

    rel = unquote(uri)
    if os.path.isabs(rel):
        raise ValueError(f"{what}: absolute uri not allowed: {uri}")
    base_real = os.path.realpath(base_dir)
    full = os.path.realpath(os.path.join(base_real, rel))
    if not (full == base_real or full.startswith(base_real + os.sep)):
        raise ValueError(f"{what}: uri escapes model directory: {uri}")
    if not os.path.isfile(full):
        raise ValueError(f"{what}: external file missing: {uri}")
    with open(full, "rb") as f:
        return f.read()


# ---------------------------------------------------------------------------
# Scene container
# ---------------------------------------------------------------------------


class GltfScene:
    def __init__(self, gltf: dict, buffers: List[bytes], base_dir: Optional[str], path: Optional[str]):
        self.json = gltf
        self.buffers = buffers
        self.base_dir = base_dir
        self.path = path
        self.asset = gltf.get("asset", {})
        self.extensions_used = gltf.get("extensionsUsed", [])
        self.scenes = gltf.get("scenes", [])
        self.scene_index = int(gltf.get("scene", 0)) if self.scenes else 0
        self._image_cache: Dict[int, TextureImage] = {}
        self.nodes: List[Node] = []
        self.meshes: List[Mesh] = []
        self.materials: List[Material] = []
        self.cameras: List[Camera] = []
        self._parse_nodes()
        self._parse_cameras()
        self._parse_materials()
        self._parse_meshes()

    # -- parsing ----------------------------------------------------------
    def _parse_nodes(self):
        for i, nj in enumerate(self.json.get("nodes", [])):
            if "matrix" in nj:
                mat = [float(v) for v in nj["matrix"]]
                if len(mat) != 16:
                    raise ValueError(f"node {i}: matrix must have 16 entries")
                local = mat
            else:
                local = mat4_from_trs(
                    nj.get("translation", (0.0, 0.0, 0.0)),
                    nj.get("rotation", (0.0, 0.0, 0.0, 1.0)),
                    nj.get("scale", (1.0, 1.0, 1.0)),
                )
            self.nodes.append(
                Node(
                    index=i,
                    name=nj.get("name", f"node_{i}"),
                    children=[int(c) for c in nj.get("children", [])],
                    mesh=int(nj["mesh"]) if "mesh" in nj else -1,
                    camera=int(nj["camera"]) if "camera" in nj else -1,
                    local_matrix=local,
                )
            )

    def _parse_cameras(self):
        for i, cj in enumerate(self.json.get("cameras", [])):
            ctype = cj.get("type", "perspective")
            if ctype != "perspective":
                continue
            p = cj.get("perspective", {})
            self.cameras.append(
                Camera(
                    name=cj.get("name", f"camera_{i}"),
                    yfov=float(p.get("yfov", math.radians(45.0))),
                    aspect_ratio=float(p["aspectRatio"]) if "aspectRatio" in p else None,
                    znear=float(p.get("znear", 0.1)),
                    zfar=float(p.get("zfar", 1000.0)),
                    node_index=-1,
                )
            )

    def _decode_image(self, img_idx: int) -> TextureImage:
        if img_idx in self._image_cache:
            return self._image_cache[img_idx]
        imgs = self.json.get("images", [])
        if img_idx < 0 or img_idx >= len(imgs):
            raise ValueError(f"image index {img_idx} out of range")
        ij = imgs[img_idx]
        if "bufferView" in ij:
            bvs = self.json.get("bufferViews", [])
            bvi = int(ij["bufferView"])
            if bvi < 0 or bvi >= len(bvs):
                raise ValueError(f"image bufferView {bvi} out of range")
            bv = bvs[bvi]
            buf = self.buffers[int(bv.get("buffer", 0))]
            off = int(bv.get("byteOffset", 0))
            ln = int(bv.get("byteLength", 0))
            if off < 0 or off + ln > len(buf):
                raise ValueError("image bufferView out of bounds")
            raw = buf[off : off + ln]
        elif "uri" in ij:
            raw = _resolve_external(ij["uri"], self.base_dir, "image")
        else:
            raise ValueError("image has neither bufferView nor uri")
        if Image is None:
            raise RuntimeError("PIL is required to decode glTF textures")
        try:
            pil = Image.open(io.BytesIO(raw)).convert("RGBA")
        except Exception as exc:
            raise ValueError(f"failed to decode glTF image {img_idx}: {exc}") from exc
        tex = TextureImage(pil.width, pil.height, pil.tobytes())
        self._image_cache[img_idx] = tex
        return tex

    def _texture_image(self, tex_index: int) -> Tuple[Optional[TextureImage], bool]:
        textures = self.json.get("textures", [])
        if tex_index < 0 or tex_index >= len(textures):
            raise ValueError(f"texture index {tex_index} out of range")
        tj = textures[tex_index]
        src = tj.get("source")
        if src is None:
            return None, False
        img = self._decode_image(int(src))
        clamp = False
        samplers = self.json.get("samplers", [])
        if "sampler" in tj and 0 <= int(tj["sampler"]) < len(samplers):
            sj = samplers[int(tj["sampler"])]
            if int(sj.get("wrapS", 10497)) == 33071 or int(sj.get("wrapT", 10497)) == 33071:
                clamp = True
        return img, clamp

    def _parse_materials(self):
        for i, mj in enumerate(self.json.get("materials", [])):
            pbr = mj.get("pbrMetallicRoughness", {})
            bcf = tuple(float(v) for v in pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0]))
            metallic = float(pbr.get("metallicFactor", 1.0))
            roughness = float(pbr.get("roughnessFactor", 1.0))
            em = tuple(float(v) for v in mj.get("emissiveFactor", [0.0, 0.0, 0.0]))
            alpha_mode = str(mj.get("alphaMode", "OPAQUE"))
            alpha_cutoff = float(mj.get("alphaCutoff", 0.5))
            double_sided = bool(mj.get("doubleSided", False))
            unlit = "KHR_materials_unlit" in mj.get("extensions", {})
            base_img = None
            wrap_clamp = False
            if "baseColorTexture" in pbr:
                base_img, wrap_clamp = self._texture_image(int(pbr["baseColorTexture"]["index"]))
            has_mr = "metallicRoughnessTexture" in pbr
            if has_mr:
                # Approximate ORM texture scalars by channel means (B=metallic, G=roughness).
                mr_img, _ = self._texture_image(int(pbr["metallicRoughnessTexture"]["index"]))
                if mr_img is not None and mr_img.rgba:
                    n = mr_img.width * mr_img.height
                    stride = max(1, n // 4096)  # sample up to ~4096 texels for speed
                    sg = 0.0
                    sb = 0.0
                    cnt = 0
                    for k in range(0, n, stride):
                        sg += mr_img.rgba[k * 4 + 1]
                        sb += mr_img.rgba[k * 4 + 2]
                        cnt += 1
                    if cnt > 0:
                        metallic *= (sb / cnt) / 255.0
                        roughness *= (sg / cnt) / 255.0
            has_em = "emissiveTexture" in mj
            if has_em:
                em_img, _ = self._texture_image(int(mj["emissiveTexture"]["index"]))
                if em_img is not None and em_img.rgba:
                    n = em_img.width * em_img.height
                    stride = max(1, n // 4096)
                    sr = sg2 = sb2 = 0.0
                    cnt = 0
                    for k in range(0, n, stride):
                        sr += em_img.rgba[k * 4]
                        sg2 += em_img.rgba[k * 4 + 1]
                        sb2 += em_img.rgba[k * 4 + 2]
                        cnt += 1
                    denom = max(1, cnt) * 255.0
                    em_approx = (
                        ((sr / denom) ** 2.2) * em[0],
                        ((sg2 / denom) ** 2.2) * em[1],
                        ((sb2 / denom) ** 2.2) * em[2],
                    )
                else:
                    em_approx = em
            else:
                em_approx = em
            self.materials.append(
                Material(
                    name=mj.get("name", f"material_{i}"),
                    base_color_factor=bcf,
                    metallic=metallic,
                    roughness=roughness,
                    emissive_factor=em,
                    emissive_approx=em_approx,
                    alpha_mode=alpha_mode,
                    alpha_cutoff=alpha_cutoff,
                    double_sided=double_sided,
                    unlit=unlit,
                    base_image=base_img,
                    wrap_clamp=wrap_clamp,
                    has_normal_texture="normalTexture" in mj,
                    has_mr_texture=has_mr,
                    has_emissive_texture=has_em,
                )
            )

    def _default_material(self) -> Material:
        return Material(name="default")

    def _parse_meshes(self):
        for i, mj in enumerate(self.json.get("meshes", [])):
            prims: List[Primitive] = []
            for pj in mj.get("primitives", []):
                attrs = pj.get("attributes", {})
                if "POSITION" not in attrs:
                    raise ValueError(f"mesh {i}: primitive missing POSITION")
                pos = _read_accessor(self.json, self.buffers, int(attrs["POSITION"]))
                pos = [(float(p[0]), float(p[1]), float(p[2])) for p in pos]
                vcount = len(pos)
                if "NORMAL" in attrs:
                    nrm = _read_accessor(self.json, self.buffers, int(attrs["NORMAL"]))
                    nrm = [vec3_normalize((float(n[0]), float(n[1]), float(n[2]))) for n in nrm]
                    if len(nrm) < vcount:
                        nrm.extend([(0.0, 0.0, 1.0)] * (vcount - len(nrm)))
                else:
                    nrm = None
                if "TEXCOORD_0" in attrs:
                    uv = _read_accessor(self.json, self.buffers, int(attrs["TEXCOORD_0"]))
                    uv = [(float(t[0]), float(t[1])) for t in uv]
                    if len(uv) < vcount:
                        uv.extend([(0.0, 0.0)] * (vcount - len(uv)))
                else:
                    uv = [(0.0, 0.0)] * vcount
                mode = int(pj.get("mode", 4))
                if "indices" in pj:
                    raw = _read_accessor(self.json, self.buffers, int(pj["indices"]))
                    indices = [int(x) for x in raw]
                else:
                    indices = list(range(vcount))
                tris = _triangulate(indices, mode)
                if nrm is None:
                    nrm = _compute_normals(pos, tris)
                if len(nrm) < vcount:
                    nrm.extend([(0.0, 0.0, 1.0)] * (vcount - len(nrm)))
                mat_idx = int(pj["material"]) if "material" in pj else -1
                prims.append(
                    Primitive(
                        positions=pos,
                        normals=nrm,
                        uvs=uv,
                        indices=tris,
                        material_index=mat_idx,
                        mode=mode,
                        vertex_count=vcount,
                    )
                )
            self.meshes.append(Mesh(name=mj.get("name", f"mesh_{i}"), primitives=prims))

    # -- hierarchy --------------------------------------------------------
    def scene_roots(self, scene_index: Optional[int] = None) -> List[int]:
        si = self.scene_index if scene_index is None else scene_index
        if 0 <= si < len(self.scenes):
            return [int(n) for n in self.scenes[si].get("nodes", [])]
        # Fallback: nodes that are not children of any node.
        children = set()
        for n in self.nodes:
            children.update(n.children)
        return [n.index for n in self.nodes if n.index not in children]

    def node_world_matrices(self, scene_index: Optional[int] = None) -> List[List[float]]:
        worlds = [mat4_identity() for _ in self.nodes]
        roots = self.scene_roots(scene_index)
        stack: List[Tuple[int, List[float]]] = [(r, mat4_identity()) for r in reversed(roots)]
        seen = set()
        while stack:
            idx, parent = stack.pop()
            if idx < 0 or idx >= len(self.nodes) or idx in seen:
                continue
            seen.add(idx)
            node = self.nodes[idx]
            world = mat4_mul(parent, node.local_matrix)
            worlds[idx] = world
            for c in reversed(node.children):
                stack.append((c, world))
        return worlds

    def camera_world(self, camera_index: int, scene_index: Optional[int] = None) -> List[float]:
        worlds = self.node_world_matrices(scene_index)
        for node in self.nodes:
            if node.camera == camera_index:
                return worlds[node.index]
        return mat4_identity()

    def node_by_name(self, name: str) -> Optional[Node]:
        for n in self.nodes:
            if n.name == name:
                return n
        return None

    # -- flattening -------------------------------------------------------
    def flatten(self, scene_index: Optional[int] = None, apply_transforms: bool = True) -> FlatScene:
        roots = self.scene_roots(scene_index)
        worlds = self.node_world_matrices(scene_index) if apply_transforms else None
        positions: List[Tuple[float, float, float]] = []
        normals: List[Tuple[float, float, float]] = []
        uvs: List[Tuple[float, float]] = []
        indices: List[int] = []
        tri_material: List[int] = []

        # Collect material slots in first-use order, sharing identical source indices.
        used_mats: List[Material] = []
        mat_slot: Dict[int, int] = {}

        def slot_for(mi: int) -> int:
            key = mi
            if key in mat_slot:
                return mat_slot[key]
            if mi >= 0 and mi < len(self.materials):
                mat = self.materials[mi]
            else:
                mat = self._default_material()
            used_mats.append(mat)
            slot = len(used_mats) - 1
            mat_slot[key] = slot
            return slot

        # Traverse scene nodes depth-first in declaration order (no cycles).
        visited = set()
        order: List[int] = []
        stack = list(reversed(roots))
        while stack:
            idx = stack.pop()
            if idx < 0 or idx >= len(self.nodes) or idx in visited:
                continue
            visited.add(idx)
            order.append(idx)
            for c in reversed(self.nodes[idx].children):
                stack.append(c)

        for node_idx in order:
            node = self.nodes[node_idx]
            if node.mesh < 0 or node.mesh >= len(self.meshes):
                continue
            world = worlds[node_idx] if worlds is not None else mat4_identity()
            nm = mat3_normal_from_mat4(world)
            mesh = self.meshes[node.mesh]
            for prim in mesh.primitives:
                base = len(positions)
                if apply_transforms:
                    for p in prim.positions:
                        positions.append(mat4_transform_point(world, p))
                    for n in prim.normals:
                        normals.append(mat3_transform_normal(nm, n))
                else:
                    positions.extend(prim.positions)
                    normals.extend(prim.normals)
                uvs.extend(prim.uvs)
                slot = slot_for(prim.material_index)
                for k in range(0, len(prim.indices), 3):
                    ia = prim.indices[k]
                    ib = prim.indices[k + 1]
                    ic = prim.indices[k + 2]
                    if ia < prim.vertex_count and ib < prim.vertex_count and ic < prim.vertex_count:
                        indices.extend((base + ia, base + ib, base + ic))
                        tri_material.append(slot)

        camera_worlds: Dict[int, List[float]] = {}
        for ci in range(len(self.cameras)):
            camera_worlds[ci] = self.camera_world(ci, scene_index)
        return FlatScene(
            positions=positions,
            normals=normals,
            uvs=uvs,
            indices=indices,
            tri_material=tri_material,
            materials=used_mats if used_mats else [self._default_material()],
            cameras=list(self.cameras),
            camera_worlds=camera_worlds,
        )


def load_gltf(path: str) -> GltfScene:
    """Load a `.glb` or `.gltf` model from disk."""
    if not os.path.isfile(path):
        raise ValueError(f"model file not found: {path}")
    with open(path, "rb") as f:
        data = f.read()
    base_dir = os.path.dirname(os.path.abspath(path))
    return load_gltf_bytes(data, base_dir=base_dir, path=path)


def load_gltf_bytes(data: bytes, base_dir: Optional[str] = None, path: Optional[str] = None) -> GltfScene:
    """Load a `.glb` or `.gltf` model from bytes."""
    if len(data) >= 4 and struct.unpack_from("<I", data, 0)[0] == GLB_MAGIC:
        return _load_glb(data, base_dir=base_dir, path=path)
    return _load_gltf_json(data, base_dir=base_dir, path=path)


def _load_glb(data: bytes, base_dir: Optional[str], path: Optional[str]) -> GltfScene:
    if len(data) < 12:
        raise ValueError("GLB truncated header")
    magic, version, length = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC:
        raise ValueError("bad GLB magic")
    if version != 2:
        raise ValueError(f"unsupported GLB version {version}")
    if length != len(data):
        raise ValueError(f"GLB length mismatch: header {length} != file {len(data)}")
    off = 12
    json_chunk = None
    bin_chunk = None
    first = True
    while off < len(data):
        if off + 8 > len(data):
            raise ValueError("GLB truncated chunk header")
        clen, ctype = struct.unpack_from("<II", data, off)
        off += 8
        if off + clen > len(data):
            raise ValueError("GLB chunk extends past end of file")
        chunk = data[off : off + clen]
        off += clen
        if first:
            if ctype != CHUNK_JSON:
                raise ValueError("GLB first chunk is not JSON")
            json_chunk = chunk
            first = False
        elif ctype == CHUNK_BIN and bin_chunk is None:
            bin_chunk = chunk
        # unknown chunk types are skipped per spec
    if json_chunk is None:
        raise ValueError("GLB missing JSON chunk")
    try:
        gltf = json.loads(json_chunk.decode("utf-8").rstrip(" \t\r\n\x00"))
    except Exception as exc:
        raise ValueError(f"GLB JSON decode failed: {exc}") from exc
    buffers: List[bytes] = []
    for i, bj in enumerate(gltf.get("buffers", [])):
        blen = int(bj.get("byteLength", 0))
        if "uri" in bj:
            raw = _resolve_external(bj["uri"], base_dir, "buffer")
        else:
            if i == 0 and bin_chunk is not None:
                raw = bin_chunk
            else:
                raise ValueError(f"buffer {i} has no uri and no BIN chunk")
        if len(raw) < blen:
            raise ValueError(f"buffer {i} shorter than byteLength")
        buffers.append(raw[:blen] if len(raw) > blen else raw)
    return GltfScene(gltf, buffers, base_dir, path)


def _load_gltf_json(data: bytes, base_dir: Optional[str], path: Optional[str]) -> GltfScene:
    try:
        gltf = json.loads(data.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"glTF JSON decode failed: {exc}") from exc
    buffers: List[bytes] = []
    for i, bj in enumerate(gltf.get("buffers", [])):
        blen = int(bj.get("byteLength", 0))
        if "uri" not in bj:
            raise ValueError(f"buffer {i} missing uri")
        raw = _resolve_external(bj["uri"], base_dir, "buffer")
        if len(raw) < blen:
            raise ValueError(f"buffer {i} shorter than byteLength")
        buffers.append(raw[:blen] if len(raw) > blen else raw)
    return GltfScene(gltf, buffers, base_dir, path)
