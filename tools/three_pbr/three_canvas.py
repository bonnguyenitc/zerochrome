"""`<ThreeCanvas>`-style raster scene renderer + VideoTexture bridge for the
Rattle P3-3D-V2 engine (`build/p1/3d_v2_harness`).

Builds the little-endian `P3V2` binary scene packet (Q16.16 fixed-point
positions/normals/UVs, column-major MVP/model/shadow-VP matrices, per-material
PBR params, UV transforms, RGBA texture atlas, light list, camera/ambient
uniforms), runs the compiled Rattle binary under an 8 MiB stack limit, and
returns exact RGB24 bytes (or PIL images).

Layout contract (must match `p1_harness/3d_v2/main.rt`):

  header 504 bytes:
    0   magic[4] "P3V2"
    4   w u32, 8 h u32, 12 n_verts u32, 16 n_tris u32, 20 n_mats u32, 24 n_lights u32
    28  flags u32 (bit0 aa_2x, bit1 shadow_enabled, bit2 cull_backfaces)
    32  shading_model u32 (0 PBR, 1 Blinn-Phong, 2 unlit)
    36  sm_w u32, 40 sm_h u32, 44 tex_bytes u32
    48  clear_rgba u32 (r | g<<8 | b<<16 | a<<24)
    52  shadow_bias i32
    56  shadow_light_idx u32
    60  reserved u32
    64  view_proj[16] i64 column-major Q16.16
    192 model[16] i64 column-major Q16.16
    320 shadow_vp[16] i64 column-major Q16.16
    448 cam_pos[3] i64, 472 ambient[3] i64, 496 shininess_global i64
  payload:
    positions i64 nv*3, normals i64 nv*3, uvs i64 nv*2,
    mat_params i64 nm*8, mat_uv_xform i64 nm*4, mat_emissive i64 nm*3,
    light_pd i64 nl*4, light_col i64 nl*3,
    indices u32 nt*3, tri_mat u32 nt, mat_tex_meta u32 nm*4,
    mat_rgba u8 nm*4, tex_rgba u8 tex_bytes
"""

from __future__ import annotations

import io
import math
import os
import resource
import struct
import subprocess
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from gltf_loader import (
    Camera,
    FlatScene,
    Material,
    TextureImage,
    mat4_identity,
    mat4_inverse,
    mat4_look_at,
    mat4_mul,
    mat4_perspective,
    mat4_rotate_y,
    mat4_scale,
    mat4_translate,
)

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None

Q16 = 65536
HDR_BYTES = 504
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_HARNESS = os.environ.get(
    "P3_3D_V2_HARNESS", os.path.join(REPO_ROOT, "build", "p1", "3d_v2_harness")
)


def q16(x: float) -> int:
    v = int(round(float(x) * Q16))
    lim = 1 << 60
    if v > lim:
        return lim
    if v < -lim:
        return -lim
    return v


def _q16_list(vals: Sequence[float]) -> List[int]:
    return [q16(v) for v in vals]


def _mat_q16(m: Sequence[float]) -> List[int]:
    if len(m) != 16:
        m = mat4_identity()
    return [q16(v) for v in m]


@dataclass
class Light:
    kind: str = "directional"  # "directional" or "point"
    direction: Tuple[float, float, float] = (0.0, 1.0, 0.0)  # toward light
    position: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    color: Tuple[float, float, float] = (1.0, 1.0, 1.0)


@dataclass
class ShadowConfig:
    light_vp: List[float]
    size: int = 512
    bias: float = 0.002
    light_index: int = 0


def directional_light(direction, color=(1.0, 1.0, 1.0)) -> Light:
    d = [float(x) for x in direction]
    ln = math.sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2])
    if ln > 1e-12:
        d = [x / ln for x in d]
    return Light(kind="directional", direction=(d[0], d[1], d[2]), color=tuple(float(c) for c in color))


def point_light(position, color=(1.0, 1.0, 1.0)) -> Light:
    return Light(kind="point", position=tuple(float(x) for x in position), color=tuple(float(c) for c in color))


def make_material(
    base_color=(1.0, 1.0, 1.0, 1.0),
    metallic: float = 0.0,
    roughness: float = 0.8,
    emissive=(0.0, 0.0, 0.0),
    alpha_mode: str = "OPAQUE",
    alpha_cutoff: float = 0.5,
    unlit: bool = False,
    base_image: Optional[TextureImage] = None,
    wrap_clamp: bool = False,
    shininess: float = 32.0,
    uv_transform=(1.0, 1.0, 0.0, 0.0),
    double_sided: bool = True,
    name: str = "mat",
) -> Material:
    return Material(
        name=name,
        base_color_factor=tuple(float(x) for x in base_color),
        metallic=float(metallic),
        roughness=float(roughness),
        emissive_factor=tuple(float(x) for x in emissive),
        emissive_approx=tuple(float(x) for x in emissive),
        alpha_mode=alpha_mode,
        alpha_cutoff=float(alpha_cutoff),
        double_sided=double_sided,
        unlit=unlit,
        base_image=base_image,
        wrap_clamp=wrap_clamp,
        shininess=float(shininess),
        uv_transform=tuple(float(x) for x in uv_transform),
        has_normal_texture=False,
        has_mr_texture=False,
        has_emissive_texture=False,
    )


def make_flat_scene(
    positions,
    normals,
    uvs,
    indices,
    materials: List[Material],
    tri_material=None,
) -> FlatScene:
    if tri_material is None:
        tri_material = [0] * (len(indices) // 3)
    return FlatScene(
        positions=[(float(p[0]), float(p[1]), float(p[2])) for p in positions],
        normals=[(float(n[0]), float(n[1]), float(n[2])) for n in normals],
        uvs=[(float(t[0]), float(t[1])) for t in uvs],
        indices=[int(i) for i in indices],
        tri_material=[int(m) for m in tri_material],
        materials=list(materials),
    )


def _build_atlas(materials: Sequence[Material], overrides: Optional[Dict[int, TextureImage]] = None):
    atlas = bytearray()
    by_id: Dict[int, Tuple[int, int, int, int]] = {}
    meta: List[Tuple[int, int, int, int]] = []
    for mi, mat in enumerate(materials):
        img = None
        if overrides is not None and mi in overrides:
            img = overrides[mi]
        else:
            img = mat.base_image
        if img is None:
            meta.append((0, 0, 0, 0))
            continue
        key = id(img)
        if key not in by_id:
            off = len(atlas)
            atlas.extend(img.rgba)
            by_id[key] = (off, img.width, img.height, 1)
        meta.append(by_id[key])
    return bytes(atlas), meta


def build_packet(
    scene: FlatScene,
    width: int,
    height: int,
    view_proj: Sequence[float],
    model: Optional[Sequence[float]] = None,
    *,
    shading_model: int = 0,
    aa: bool = False,
    cull: bool = False,
    shadow: Optional[ShadowConfig] = None,
    lights: Sequence[Light] = (),
    ambient: Sequence[float] = (0.05, 0.05, 0.05),
    clear: Sequence[float] = (0.0, 0.0, 0.0),
    camera_pos: Sequence[float] = (0.0, 0.0, 0.0),
    shininess: float = 32.0,
    texture_overrides: Optional[Dict[int, TextureImage]] = None,
) -> bytes:
    """Serialize a renderable scene + camera + lights into the P3V2 packet."""
    w = int(width)
    h = int(height)
    if not (1 <= w <= 4096 and 1 <= h <= 4096):
        raise ValueError("width/height out of range")
    nv = len(scene.positions)
    nt = len(scene.indices) // 3
    mats = list(scene.materials) if scene.materials else [Material()]
    nm = len(mats)
    if len(scene.tri_material) < nt:
        tri_mat = list(scene.tri_material) + [0] * (nt - len(scene.tri_material))
    else:
        tri_mat = list(scene.tri_material[:nt])
    if nv > 2000000 or nt > 3000000:
        raise ValueError("scene too large")

    # Positions / normals / uvs (pad or clamp to declared vertex count).
    pos_q: List[int] = []
    nrm_q: List[int] = []
    uv_q: List[int] = []
    for i in range(nv):
        if i < len(scene.positions):
            p = scene.positions[i]
            pos_q.extend((q16(p[0]), q16(p[1]), q16(p[2])))
        else:
            pos_q.extend((0, 0, 0))
        if i < len(scene.normals):
            n = scene.normals[i]
            nrm_q.extend((q16(n[0]), q16(n[1]), q16(n[2])))
        else:
            nrm_q.extend((0, 0, Q16))
        if i < len(scene.uvs):
            t = scene.uvs[i]
            uv_q.extend((q16(t[0]), q16(t[1])))
        else:
            uv_q.extend((0, 0))

    idx = [int(i) for i in scene.indices]
    while len(idx) < nt * 3:
        idx.append(0)

    atlas, tex_meta = _build_atlas(mats, texture_overrides)

    mat_rgba = bytearray()
    mat_params: List[int] = []
    mat_uv: List[int] = []
    mat_em: List[int] = []
    for mat in mats:
        bc = mat.base_color_factor
        mat_rgba.extend(
            (
                max(0, min(255, int(round(bc[0] * 255.0)))),
                max(0, min(255, int(round(bc[1] * 255.0)))),
                max(0, min(255, int(round(bc[2] * 255.0)))),
                max(0, min(255, int(round(bc[3] * 255.0)))),
            )
        )
        metallic = max(0.0, min(1.0, float(mat.metallic)))
        roughness = max(0.04, min(1.0, float(mat.roughness)))
        alpha_mode = 1 if mat.alpha_mode == "MASK" else 0
        cutoff = max(0.0, min(1.0, float(mat.alpha_cutoff)))
        mat_params.extend(
            (
                q16(metallic),
                q16(roughness),
                0,
                q16(mat.shininess),
                alpha_mode,
                q16(cutoff),
                0,
                1 if mat.wrap_clamp else 0,
            )
        )
        uvt = mat.uv_transform
        mat_uv.extend((q16(uvt[0]), q16(uvt[1]), q16(uvt[2]), q16(uvt[3])))
        em = mat.emissive_approx
        mat_em.extend((q16(max(0.0, em[0])), q16(max(0.0, em[1])), q16(max(0.0, em[2]))))

    lights = list(lights)
    if len(lights) > 32:
        raise ValueError("too many lights (max 32)")
    nl = len(lights)
    light_pd: List[int] = []
    light_col: List[int] = []
    for lt in lights:
        if lt.kind == "directional":
            d = lt.direction
            light_pd.extend((q16(d[0]), q16(d[1]), q16(d[2]), 0))
        else:
            p = lt.position
            light_pd.extend((q16(p[0]), q16(p[1]), q16(p[2]), 1))
        light_col.extend((q16(lt.color[0]), q16(lt.color[1]), q16(lt.color[2])))

    flags = 0
    if aa:
        flags |= 1
    sm_w = 0
    sm_h = 0
    shadow_vp = mat4_identity()
    shadow_bias = 0
    shadow_idx = 0
    if shadow is not None:
        flags |= 2
        sm_w = int(shadow.size)
        sm_h = int(shadow.size)
        shadow_vp = list(shadow.light_vp)
        shadow_bias = q16(shadow.bias)
        shadow_idx = int(shadow.light_index) & 0xFFFFFFFF
    if cull:
        flags |= 4

    cr, cg, cb = clear[0], clear[1], clear[2]
    clear_rgba = (
        (max(0, min(255, int(round(cr * 255.0)))))
        | (max(0, min(255, int(round(cg * 255.0)))) << 8)
        | (max(0, min(255, int(round(cb * 255.0)))) << 16)
        | (255 << 24)
    )

    mv = mat4_identity() if model is None else list(model)
    if len(mv) != 16:
        mv = mat4_identity()
    header = struct.pack(
        "<4sIIIIIIIIIIIIiII",
        b"P3V2",
        w,
        h,
        nv,
        nt,
        nm,
        nl,
        flags & 0xFFFFFFFF,
        int(shading_model) & 0xFFFFFFFF,
        sm_w,
        sm_h,
        len(atlas),
        clear_rgba,
        int(shadow_bias) & 0x7FFFFFFF if shadow_bias < 0 else int(shadow_bias),
        shadow_idx,
        0,
    )
    header += struct.pack("<16q", *_mat_q16(view_proj))
    header += struct.pack("<16q", *_mat_q16(mv))
    header += struct.pack("<16q", *_mat_q16(shadow_vp))
    header += struct.pack("<3q", q16(camera_pos[0]), q16(camera_pos[1]), q16(camera_pos[2]))
    header += struct.pack("<3q", q16(ambient[0]), q16(ambient[1]), q16(ambient[2]))
    header += struct.pack("<q", q16(shininess))
    if len(header) != HDR_BYTES:
        raise AssertionError(f"header size {len(header)} != {HDR_BYTES}")

    out = bytearray()
    out.extend(header)
    out.extend(struct.pack(f"<{len(pos_q)}q", *pos_q))
    out.extend(struct.pack(f"<{len(nrm_q)}q", *nrm_q))
    out.extend(struct.pack(f"<{len(uv_q)}q", *uv_q))
    out.extend(struct.pack(f"<{len(mat_params)}q", *mat_params))
    out.extend(struct.pack(f"<{len(mat_uv)}q", *mat_uv))
    out.extend(struct.pack(f"<{len(mat_em)}q", *mat_em))
    if nl > 0:
        out.extend(struct.pack(f"<{len(light_pd)}q", *light_pd))
        out.extend(struct.pack(f"<{len(light_col)}q", *light_col))
    out.extend(struct.pack(f"<{nt * 3}I", *idx[: nt * 3]))
    out.extend(struct.pack(f"<{nt}I", *tri_mat))
    for (off, tw, th, en) in tex_meta:
        out.extend(struct.pack("<4I", off, tw, th, en))
    out.extend(mat_rgba)
    out.extend(atlas)
    return bytes(out)


def _limit_stack():
    try:
        lim = 8 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_STACK, (lim, lim))
    except Exception:
        pass


def run_harness(packet: bytes, harness: Optional[str] = None, timeout: int = 180) -> Tuple[int, int, bytes]:
    exe = harness or DEFAULT_HARNESS
    if not os.path.exists(exe):
        raise FileNotFoundError(f"harness binary not found: {exe}")
    proc = subprocess.run(
        [exe],
        input=packet,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        preexec_fn=_limit_stack,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"3d_v2_harness failed rc={proc.returncode}: {proc.stderr.decode('utf-8', 'replace')[:400]}"
        )
    out = proc.stdout
    if len(out) < 16 or out[:4] != b"P3VO":
        raise RuntimeError(f"bad harness output header ({len(out)} bytes): {out[:16]!r}")
    w, h, channels, _ = struct.unpack_from("<4I", out, 4)
    if channels != 3:
        raise RuntimeError(f"unexpected output channels {channels}")
    need = 16 + w * h * 3
    if len(out) != need:
        raise RuntimeError(f"harness output length {len(out)} != {need}")
    return w, h, out[16:]


def _stack_child():
    _limit_stack()


def rgba_to_pil(rgb: bytes, w: int, h: int):
    if Image is None:
        raise RuntimeError("PIL unavailable")
    return Image.frombytes("RGB", (w, h), rgb)


def save_png(rgb: bytes, w: int, h: int, path: str):
    img = rgba_to_pil(rgb, w, h)
    img.save(path)
    return path


def orbit_eye(target, distance: float, yaw_deg: float, pitch_deg: float):
    yaw = math.radians(yaw_deg)
    pitch = math.radians(pitch_deg)
    x = target[0] + distance * math.cos(pitch) * math.sin(yaw)
    y = target[1] + distance * math.sin(pitch)
    z = target[2] + distance * math.cos(pitch) * math.cos(yaw)
    return (x, y, z)


def orbit_view_proj(
    target,
    distance: float,
    yaw_deg: float,
    pitch_deg: float,
    fov_deg: float = 45.0,
    aspect: float = 1.0,
    near: float = 0.1,
    far: float = 1000.0,
    up=(0.0, 1.0, 0.0),
):
    eye = orbit_eye(target, distance, yaw_deg, pitch_deg)
    view = mat4_look_at(eye, target, up)
    proj = mat4_perspective(math.radians(fov_deg), aspect, near, far)
    return mat4_mul(proj, view), eye


def ortho_light_vp(
    direction_toward_light,
    center=(0.0, 0.0, 0.0),
    half_extent: float = 6.0,
    distance: float = 12.0,
    up=(0.0, 1.0, 0.0),
):
    """Orthographic light view-projection looking along -direction."""
    d = [float(x) for x in direction_toward_light]
    ln = math.sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2])
    if ln <= 1e-12:
        d = [0.0, 1.0, 0.0]
    else:
        d = [x / ln for x in d]
    eye = [center[0] + d[0] * distance, center[1] + d[1] * distance, center[2] + d[2] * distance]
    view = mat4_look_at(eye, center, up)
    n, f = 0.1, distance + half_extent * 3.0
    r = half_extent
    ortho = [
        1.0 / r, 0.0, 0.0, 0.0,
        0.0, 1.0 / r, 0.0, 0.0,
        0.0, 0.0, -2.0 / (f - n), 0.0,
        0.0, 0.0, -(f + n) / (f - n), 1.0,
    ]
    return mat4_mul(ortho, view)


class ThreeCanvas:
    """Minimal `<ThreeCanvas>`-style frame renderer backed by the Rattle engine."""

    def __init__(self, width: int, height: int, fps: int = 30, harness: Optional[str] = None, timeout: int = 180):
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.harness = harness
        self.timeout = int(timeout)

    def render(
        self,
        scene: FlatScene,
        view_proj: Sequence[float],
        *,
        model: Optional[Sequence[float]] = None,
        lights: Sequence[Light] = (),
        ambient: Sequence[float] = (0.05, 0.05, 0.05),
        shading_model: int = 0,
        aa: bool = False,
        cull: bool = False,
        shadow: Optional[ShadowConfig] = None,
        clear: Sequence[float] = (0.0, 0.0, 0.0),
        camera_pos: Sequence[float] = (0.0, 0.0, 0.0),
        shininess: float = 32.0,
        texture_overrides: Optional[Dict[int, TextureImage]] = None,
    ) -> bytes:
        pkt = build_packet(
            scene,
            self.width,
            self.height,
            view_proj,
            model=model,
            shading_model=shading_model,
            aa=aa,
            cull=cull,
            shadow=shadow,
            lights=lights,
            ambient=ambient,
            clear=clear,
            camera_pos=camera_pos,
            shininess=shininess,
            texture_overrides=texture_overrides,
        )
        w, h, rgb = run_harness(pkt, harness=self.harness, timeout=self.timeout)
        if (w, h) != (self.width, self.height):
            raise RuntimeError(f"harness returned {w}x{h}, expected {self.width}x{self.height}")
        return rgb

    def render_frame(
        self,
        frame: int = 0,
        model_or_scene: Optional[FlatScene] = None,
        camera_opts: Optional[dict] = None,
        light_opts: Optional[Sequence[Light]] = None,
        video_texture_frames: Optional[Dict[int, TextureImage]] = None,
        **kwargs,
    ) -> bytes:
        """Animated convenience wrapper: orbit camera + model spin per `frame`."""
        scene = model_or_scene
        copts = dict(camera_opts or {})
        target = copts.get("target", (0.0, 0.0, 0.0))
        distance = float(copts.get("distance", 4.0))
        fov_deg = float(copts.get("fov_deg", 45.0))
        aspect = float(copts.get("aspect", self.width / float(self.height)))
        near = float(copts.get("near", 0.1))
        far = float(copts.get("far", 1000.0))
        yaw = float(copts.get("yaw_deg", 0.0)) + float(copts.get("orbit_deg_per_frame", 0.0)) * frame
        pitch = float(copts.get("pitch_deg", 15.0))
        vp, eye = orbit_view_proj(target, distance, yaw, pitch, fov_deg, aspect, near, far)
        spin = float(copts.get("rotation_deg_per_frame", 0.0)) * frame
        tilt = float(copts.get("tilt_deg_per_frame", 0.0)) * frame
        base_model = kwargs.pop("model", None)
        model = mat4_rotate_y(math.radians(spin))
        if abs(tilt) > 1e-9:
            from gltf_loader import mat4_rotate_x

            model = mat4_mul(mat4_rotate_x(math.radians(tilt)), model)
        if base_model is not None:
            model = mat4_mul(model, base_model)
        lights = list(light_opts or kwargs.pop("lights", ()))
        return self.render(
            scene,
            vp,
            model=model,
            lights=lights,
            camera_pos=eye,
            texture_overrides=kwargs.pop("texture_overrides", video_texture_frames),
            **kwargs,
        )


class VideoTexture:
    """Frame-sampled MP4 texture backed by ffmpeg with a bounded frame cache.

    Frames are decoded on demand at `(width, height)` RGBA via
    `ffmpeg -nostdin -i clip.mp4 -vf select=eq(n,idx),scale=w:h -f rawvideo -pix_fmt rgba`.
    `frame_for_output_frame(f, out_fps, playback_rate)` maps an output timeline
    frame to a source video frame index using modulo wrap (supports `0.5`, `-1`).
    """

    def __init__(self, path: str, width: int, height: int, cache_size: int = 16):
        self.path = path
        self.width = int(width)
        self.height = int(height)
        self.cache_size = max(1, int(cache_size))
        self._cache: "OrderedDict[int, TextureImage]" = OrderedDict()
        self.fps, self.frame_count = self._probe()

    def _probe(self) -> Tuple[float, int]:
        cmd = [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,nb_frames,r_frame_rate",
            "-of", "json", self.path,
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"ffprobe failed: {res.stderr.decode('utf-8', 'replace')[:200]}")
        import json

        info = json.loads(res.stdout.decode("utf-8"))
        streams = info.get("streams", [])
        if not streams:
            raise RuntimeError("video has no video stream")
        st = streams[0]
        rate = st.get("r_frame_rate", "24/1")
        if "/" in rate:
            num, den = rate.split("/")
            fps = float(num) / float(den or 1)
        else:
            fps = float(rate or 24.0)
        nf = int(st.get("nb_frames", 0) or 0)
        if nf <= 0:
            cmd2 = [
                "ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                "-show_entries", "stream=nb_read_frames", "-of", "json", self.path,
            ]
            res2 = subprocess.run(cmd2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, check=False)
            if res2.returncode == 0:
                try:
                    st2 = json.loads(res2.stdout.decode("utf-8"))["streams"][0]
                    nf = int(st2.get("nb_read_frames", 0) or 0)
                except Exception:
                    nf = 0
        if nf <= 0:
            raise RuntimeError("video stream has no frame count metadata")
        return fps, nf

    def _decode_frame(self, idx: int) -> TextureImage:
        n = len(self._cache)
        # vf select works with escaped comma
        vf = f"select=eq(n\\,{int(idx)}),scale={self.width}:{self.height}"
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-i", self.path,
            "-vf", vf, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1",
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, check=False)
        need = self.width * self.height * 4
        if res.returncode != 0 or len(res.stdout) != need:
            raise RuntimeError(
                f"ffmpeg frame decode failed rc={res.returncode} bytes={len(res.stdout)}/{need}: "
                f"{res.stderr.decode('utf-8', 'replace')[:200]}"
            )
        img = TextureImage(self.width, self.height, bytes(res.stdout))
        self._cache[idx] = img
        while len(self._cache) > self.cache_size:
            self._cache.popitem(last=False)
        return img

    def get_frame(self, video_index: int) -> TextureImage:
        idx = int(video_index) % self.frame_count
        if idx in self._cache:
            img = self._cache.pop(idx)
            self._cache[idx] = img
            return img
        return self._decode_frame(idx)

    def frame_for_output_frame(self, output_frame: int, output_fps: float, playback_rate: float = 1.0) -> int:
        t = float(output_frame) / float(output_fps)
        raw = t * float(playback_rate) * self.fps
        return int(math.floor(raw + 1e-9)) % self.frame_count

    def sample_output_frame(self, output_frame: int, output_fps: float, playback_rate: float = 1.0) -> TextureImage:
        return self.get_frame(self.frame_for_output_frame(output_frame, output_fps, playback_rate))

    def frame_for_time(self, t_seconds: float, playback_rate: float = 1.0) -> int:
        raw = float(t_seconds) * float(playback_rate) * self.fps
        return int(math.floor(raw + 1e-9)) % self.frame_count
