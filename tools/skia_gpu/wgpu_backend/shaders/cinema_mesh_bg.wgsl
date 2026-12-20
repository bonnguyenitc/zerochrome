// cinema_mesh_bg.wgsl
// ElevenLabs v3 GPU-Native Atmospheric Mesh Gradient + Optional Film Grain Compute Shader
// Matches crates/remotion_fx/src/cinema.rt analytically per-pixel at arbitrary resolution (720p..4K+).

const TWO_PI: f32 = 6.283185307179586;
const Q16_TO_RAD: f32 = 6.283185307179586 / 65536.0;

struct MeshBgParams {
    // dims: x=width, y=height, z=preset (0..6), w=frame_seed
    dims: vec4<u32>,
    // anim: x=local_frame, y=intensity (0..255), z=grain_strength (0..255), w=0
    anim: vec4<f32>,
    // tint: rgb in 0..1, a unused
    tint: vec4<f32>,
};

@group(0) @binding(0) var<uniform> params: MeshBgParams;
@group(0) @binding(1) var<storage, read_write> fb: array<vec4<f32>>;

fn rgb8(r: f32, g: f32, b: f32) -> vec3<f32> {
    return vec3<f32>(r / 255.0, g / 255.0, b / 255.0);
}

fn radial_w(u: f32, v: f32, cx: f32, cy: f32, inv_r2: f32) -> f32 {
    let dx = u - cx;
    let dy = v - cy;
    let qn = ((dx * dx + dy * dy) * inv_r2) / 16777216.0;
    if (qn >= 1.0) {
        return 0.0;
    }
    let f = 1.0 - qn;
    return f * f * (1.0 - 0.5 * qn);
}

fn add_rgb_glow(base: vec3<f32>, glow: vec3<f32>, w: f32) -> vec3<f32> {
    let cw = clamp(w, 0.0, 2.0);
    return clamp(base + glow * cw, vec3<f32>(0.0), vec3<f32>(1.0));
}

fn eval_mesh_v3_hero(u: f32, v: f32, ph: f32) -> vec3<f32> {
    let sx = sin(ph * Q16_TO_RAD) * 20.0;
    let cy = cos((ph + 12000.0) * Q16_TO_RAD) * 16.0;
    let diag = u + (v - 512.0) * 0.22;
    let t_x = smoothstep(210.0 + sx, 760.0 + sx, diag);
    let vt = clamp(v / 1024.0, 0.0, 1.0);
    let c_left = mix(rgb8(255.0, 20.0, 38.0), rgb8(138.0, 12.0, 28.0), vt);
    let c_right = mix(rgb8(14.0, 200.0, 250.0), rgb8(52.0, 184.0, 248.0), vt);
    var col = mix(c_left, c_right, t_x);

    // Rich hot-magenta -> indigo-violet bridge
    let w_mag = radial_w(u, v, 370.0 + sx, 160.0 + cy, 105.0);
    col = mix(col, rgb8(232.0, 40.0, 152.0), w_mag * (165.0 / 256.0));
    let w_vio = radial_w(u, v, 535.0 + sx, 290.0 + cy, 100.0);
    col = mix(col, rgb8(112.0, 92.0, 236.0), w_vio * (185.0 / 256.0));

    // Broad soft ice-white bloom sweeping up from bottom-right corner
    let w_ice = radial_w(u, v, 1020.0 - sx * 0.5, 1000.0 + cy * 0.5, 58.0);
    col = mix(col, rgb8(234.0, 250.0, 255.0), w_ice * (238.0 / 256.0));

    // Punchy scarlet top-left hotspot
    let w_scar = radial_w(u, v, 100.0 + sx * 0.5, 130.0 - cy * 0.5, 95.0);
    return mix(col, rgb8(255.0, 26.0, 36.0), w_scar * (180.0 / 256.0));
}

fn eval_mesh_purple(u: f32, v: f32, ph: f32, dark_stage: bool) -> vec3<f32> {
    let sx = sin(ph * Q16_TO_RAD) * 65.0;
    let sy = cos((ph * (2.0 / 3.0) + 9000.0) * Q16_TO_RAD) * 45.0;
    let base = select(rgb8(7.0, 4.0, 15.0), rgb8(3.0, 1.0, 7.0), dark_stage);
    let r1 = select(42.0, 52.0, dark_stage);
    let r2 = select(40.0, 48.0, dark_stage);
    let w1 = radial_w(u, v, 160.0 + sx, 160.0 + sy, r1);
    let w2 = radial_w(u, v, 860.0 - sx, 860.0 - sy, r2);
    let w3 = radial_w(u, v, 512.0 + sy * 0.5, 480.0 - sx * 0.5, 54.0);
    let g1 = select(rgb8(82.0, 30.0, 148.0), rgb8(62.0, 18.0, 108.0), dark_stage);
    let g2 = select(rgb8(64.0, 22.0, 128.0), rgb8(48.0, 14.0, 92.0), dark_stage);
    let g3 = select(rgb8(42.0, 16.0, 86.0), rgb8(18.0, 6.0, 40.0), dark_stage);
    let c1 = add_rgb_glow(base, g1, w1 * (185.0 / 256.0));
    let c2 = add_rgb_glow(c1, g2, w2 * (175.0 / 256.0));
    return add_rgb_glow(c2, g3, w3 * (135.0 / 256.0));
}

fn eval_mesh_pearl_outro(u: f32, v: f32, ph: f32, lockoff: bool) -> vec3<f32> {
    if (lockoff) {
        let base = rgb8(248.0, 249.0, 252.0);
        let w = radial_w(u, v, 512.0, 512.0, 95.0);
        let fade = clamp(1.0 - ph / 16000.0, 42.0 / 256.0, 230.0 / 256.0);
        return mix(base, rgb8(214.0, 236.0, 255.0), w * fade);
    }
    let sx = sin(ph * Q16_TO_RAD) * 32.0;
    let sy = cos((ph + 15000.0) * Q16_TO_RAD) * 24.0;
    var col = rgb8(244.0, 245.0, 252.0);
    let w_cy = radial_w(u, v, 210.0 + sx, 190.0 + sy, 48.0);
    let w_pk = radial_w(u, v, 260.0 - sx, 830.0 - sy, 52.0);
    col = mix(col, rgb8(220.0, 240.0, 255.0), w_cy * (155.0 / 256.0));
    col = mix(col, rgb8(244.0, 224.0, 248.0), w_pk * (145.0 / 256.0));
    let du = u - 512.0;
    let dv = v - 512.0;
    let r2 = (du * du + dv * dv) / 4608.0;
    let vig = smoothstep(65.0, 225.0, r2);
    return mix(col, rgb8(196.0, 194.0, 214.0), vig * (175.0 / 256.0));
}

fn grain_hash(x: u32, y: u32, seed: u32) -> f32 {
    var h = x * 374761393u + y * 668265263u + seed * 1442695041u;
    h = (h ^ (h >> 13u)) * 1274126177u;
    h = h ^ (h >> 16u);
    return f32(h & 65535u) / 65535.0 * 2.0 - 1.0;
}

@compute @workgroup_size(8, 8, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = params.dims.x;
    let h = params.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let preset = params.dims.z;
    let frame_seed = params.dims.w;
    let local = params.anim.x;
    let intensity = params.anim.y;
    let grain_str = params.anim.z;
    let ph = local * 820.0;

    let u = (f32(gid.x) * 1024.0) / f32(w);
    let v = (f32(gid.y) * 1024.0) / f32(h);

    var col: vec3<f32>;
    if (preset == 1u) {
        col = eval_mesh_v3_hero(u, v, ph);
    } else if (preset == 2u) {
        col = eval_mesh_purple(u, v, ph, false);
    } else if (preset == 3u) {
        col = eval_mesh_purple(u, v, ph, true);
    } else if (preset == 4u) {
        let rw = radial_w(u, v, 512.0, 512.0, 55.0);
        col = add_rgb_glow(rgb8(5.0, 6.0, 16.0), rgb8(54.0, 22.0, 108.0), rw * (205.0 / 256.0));
    } else if (preset == 5u) {
        col = eval_mesh_pearl_outro(u, v, ph, false);
    } else if (preset == 6u) {
        col = eval_mesh_pearl_outro(u, v, ph, true);
    } else {
        let rw = radial_w(u, v, 512.0, 512.0, 46.0);
        let gain = rw * (intensity / 256.0);
        col = add_rgb_glow(rgb8(3.0, 2.0, 6.0), params.tint.rgb, gain);
    }

    if (grain_str > 0.0) {
        let g = grain_hash(gid.x, gid.y, frame_seed) * (grain_str / 255.0);
        col = clamp(col + vec3<f32>(g), vec3<f32>(0.0), vec3<f32>(1.0));
    }

    fb[gid.y * w + gid.x] = vec4<f32>(col, 1.0);
}
