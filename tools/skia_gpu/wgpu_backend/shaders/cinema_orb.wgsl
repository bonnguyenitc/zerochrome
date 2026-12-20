// cinema_orb.wgsl
// Full Analytic Glossy Pleated & Feathered Iridescent Pearl Voice Orb Compute Shader
// Supports multi-orb batch compositing at infinite analytic resolution (crisp at 4K 3840x2160).

const TWO_PI: f32 = 6.283185307179586;
const Q16_TO_RAD: f32 = 6.283185307179586 / 65536.0;

struct OrbSpec {
    // geom: x=cx, y=cy, z=radius, w=rot_rad
    geom: vec4<f32>,
    // style: x=palette (0..4), y=alpha (0..1), z=soft_edge (0 or 1), w=0
    style: vec4<f32>,
};

struct OrbBatchParams {
    // dims: x=width, y=height, z=count, w=0
    dims: vec4<u32>,
    orbs: array<OrbSpec, 16>,
};

@group(0) @binding(0) var<uniform> params: OrbBatchParams;
@group(0) @binding(1) var<storage, read_write> fb: array<vec4<f32>>;

fn rgb8(r: f32, g: f32, b: f32) -> vec3<f32> {
    return vec3<f32>(r / 255.0, g / 255.0, b / 255.0);
}

fn orb_stop_c0(p: u32) -> vec3<f32> {
    if (p == 0u) { return rgb8(10.0, 42.0, 198.0); }
    if (p == 1u) { return rgb8(82.0, 192.0, 22.0); }
    if (p == 2u) { return rgb8(112.0, 8.0, 36.0); }
    if (p == 3u) { return rgb8(96.0, 36.0, 182.0); }
    return rgb8(78.0, 182.0, 255.0);
}

fn orb_stop_c1(p: u32) -> vec3<f32> {
    if (p == 0u) { return rgb8(68.0, 186.0, 255.0); }
    if (p == 1u) { return rgb8(252.0, 128.0, 86.0); }
    if (p == 2u) { return rgb8(252.0, 102.0, 106.0); }
    if (p == 3u) { return rgb8(226.0, 124.0, 248.0); }
    return rgb8(255.0, 96.0, 242.0);
}

fn orb_stop_c2(p: u32) -> vec3<f32> {
    if (p == 0u) { return rgb8(242.0, 252.0, 255.0); }
    if (p == 1u) { return rgb8(255.0, 248.0, 238.0); }
    if (p == 2u) { return rgb8(255.0, 234.0, 226.0); }
    if (p == 3u) { return rgb8(252.0, 236.0, 252.0); }
    return rgb8(206.0, 250.0, 255.0);
}

fn orb_stop_c3(p: u32) -> vec3<f32> {
    if (p == 0u) { return rgb8(16.0, 108.0, 252.0); }
    if (p == 1u) { return rgb8(242.0, 178.0, 112.0); }
    if (p == 2u) { return rgb8(228.0, 52.0, 78.0); }
    if (p == 3u) { return rgb8(168.0, 86.0, 238.0); }
    return rgb8(138.0, 152.0, 255.0);
}

fn orb_glow_tint(p: u32) -> vec3<f32> {
    if (p == 0u) { return rgb8(48.0, 162.0, 255.0); }
    if (p == 1u) { return rgb8(176.0, 206.0, 92.0); }
    if (p == 2u) { return rgb8(232.0, 68.0, 92.0); }
    if (p == 3u) { return rgb8(192.0, 112.0, 248.0); }
    return rgb8(218.0, 224.0, 248.0);
}

fn eval_orb_pearl_soft(ang: f32, rn_clamped: f32) -> vec3<f32> {
    let rn256 = rn_clamped * 256.0;
    let w_pink = smoothstep(40.0 / 256.0, 240.0 / 256.0, 0.5 * (sin(ang - 14000.0 * Q16_TO_RAD) + 1.0));
    let w_aqua = smoothstep(60.0 / 256.0, 245.0 / 256.0, 0.5 * (cos(ang + 2000.0 * Q16_TO_RAD) + 1.0));
    let w_satin = 0.5 * (sin(ang * 3.0 + rn256 * 12.0 * Q16_TO_RAD) + 1.0);
    let w_pleat = 0.5 * (cos(ang * 5.0 - rn256 * 18.0 * Q16_TO_RAD) + 1.0);
    let base = rgb8(76.0, 168.0, 255.0);
    let c1 = mix(base, rgb8(255.0, 88.0, 242.0), w_pink * (228.0 / 256.0));
    let c2 = mix(c1, rgb8(186.0, 248.0, 255.0), w_aqua * (220.0 / 256.0));
    let hl = clamp((w_satin * w_satin * 90.0 + w_pleat * 45.0) / 256.0, 0.0, 150.0 / 256.0);
    let c3 = mix(c2, rgb8(248.0, 250.0, 255.0), hl);
    let veil = smoothstep(188.0 / 256.0, 1.0, rn_clamped);
    return mix(c3, rgb8(240.0, 242.0, 252.0), veil * (165.0 / 256.0));
}

fn eval_orb_core_color(ang: f32, rn_clamped: f32, palette: u32, soft_edge: bool) -> vec3<f32> {
    if (soft_edge) {
        return eval_orb_pearl_soft(ang, rn_clamped);
    }
    let c0 = orb_stop_c0(palette);
    let c1 = orb_stop_c1(palette);
    let c2 = orb_stop_c2(palette);
    let c3 = orb_stop_c3(palette);

    let rn256 = rn_clamped * 256.0;
    let a = ang + rn256 * (9.0 * Q16_TO_RAD);

    // Multi-lobe anisotropic radial pleating matching cinema.rt
    let w1 = 0.5 * (sin(a * 2.0 + 6000.0 * Q16_TO_RAD) + 1.0);
    let w2 = 0.5 * (cos(a * 3.0 - 9000.0 * Q16_TO_RAD) + 1.0);
    let ridge = 0.5 * (sin(a * 5.0 + 3000.0 * Q16_TO_RAD) + 1.0);
    let sharp = ridge * ridge;
    let valley = 0.5 * (cos(a * 7.0 - 5000.0 * Q16_TO_RAD) + 1.0);

    let base_ab = mix(c0, c1, w1);
    let base_cd = mix(base_ab, c3, w2 * (145.0 / 256.0));

    // Crisp dark metallic shadow notch on deep folds
    let notch = smoothstep(175.0 / 256.0, 245.0 / 256.0, valley);
    let shadowed = mix(base_cd, c0 * 0.5, notch * (115.0 / 256.0));

    // Bright Fresnel specular white-silver pleated ribbons
    let spec = clamp(sharp * (215.0 / 256.0) + w2 * (48.0 / 256.0), 0.0, 240.0 / 256.0);
    var col = mix(shadowed, c2, spec);

    // Crisp luminous pearl-white bezel ring + inner rim bounce at outer silhouette
    let rim = smoothstep(216.0 / 256.0, 248.0 / 256.0, rn_clamped);
    col = mix(col, rgb8(255.0, 253.0, 255.0), rim * (195.0 / 256.0));
    return col;
}

@compute @workgroup_size(8, 8, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = params.dims.x;
    let h = params.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let count = min(params.dims.z, 16u);
    if (count == 0u) {
        return;
    }

    let idx = gid.y * w + gid.x;
    let px = f32(gid.x);
    let py = f32(gid.y);
    var dst = fb[idx].rgb;
    var touched = false;

    for (var i = 0u; i < count; i = i + 1u) {
        let orb = params.orbs[i];
        let cx = orb.geom.x;
        let cy = orb.geom.y;
        let radius = orb.geom.z;
        let rot_rad = orb.geom.w;
        let palette = u32(orb.style.x + 0.5);
        let alpha = orb.style.y;
        let soft_edge = orb.style.z > 0.5;

        if (radius <= 2.0 || alpha <= 0.0001) {
            continue;
        }
        let outer_lim = select(365.0 / 256.0, 290.0 / 256.0, soft_edge);
        let max_r = radius * outer_lim + 2.0;
        let dx = px - cx;
        let dy = py - cy;
        if (abs(dx) > max_r || abs(dy) > max_r) {
            continue;
        }
        let d2 = dx * dx + dy * dy;
        let max_r2 = max_r * max_r;
        if (d2 >= max_r2) {
            continue;
        }

        let rn = sqrt(d2) / radius;
        if (rn >= outer_lim) {
            continue;
        }
        touched = true;

        // Core pleated / feathered pearl orb
        if (rn <= 262.0 / 256.0) {
            var base_ang = atan2(dy, dx);
            if (base_ang < 0.0) {
                base_ang = base_ang + TWO_PI;
            }
            let ang = base_ang + rot_rad;
            let col = eval_orb_core_color(ang, clamp(rn, 0.0, 1.0), palette, soft_edge);
            var edge_a: f32;
            if (soft_edge) {
                edge_a = 1.0 - smoothstep(212.0 / 256.0, 262.0 / 256.0, rn);
            } else {
                edge_a = 1.0 - smoothstep(248.0 / 256.0, 258.0 / 256.0, rn);
            }
            let fa = clamp(alpha * edge_a, 0.0, 1.0);
            dst = mix(dst, col, fa);
        }

        // Additive/screen outer atmospheric bloom halo
        if (!soft_edge && rn > 218.0 / 256.0) {
            let norm = (outer_lim - rn) / (outer_lim - 218.0 / 256.0);
            let fall = norm * norm;
            let ga = clamp(alpha * fall * (96.0 / 256.0), 0.0, 1.0);
            let glow = orb_glow_tint(palette);
            let screened = vec3<f32>(1.0) - (vec3<f32>(1.0) - dst) * (vec3<f32>(1.0) - glow);
            dst = mix(dst, screened, ga);
        }
    }

    if (touched) {
        fb[idx] = vec4<f32>(clamp(dst, vec3<f32>(0.0), vec3<f32>(1.0)), 1.0);
    }
}
