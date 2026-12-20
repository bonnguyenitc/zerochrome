// cinema_fx.wgsl
// GPU-Native Cinema FX Compute Pipelines:
//   1) roi_blur_h / roi_blur_v  : Separable Gaussian backdrop blur over card ROI
//   2) frosted_glass_card       : Analytic SDF rounded-rect frosted glass card + 1px specular top-left rim + glass UI chrome
//   3) hex_radar                : 3D perspective hexagonal emotion radar + glowing polygon fill + vertices
//   4) waveform                 : Analytic SDF rounded-pill audio waveform bars with vertical glow & bloom
//   5) rain                     : Analytic capsule SDF diagonal Fincher rain streaks
//   6) sparkle                  : 4-point golden diamond star flares, ambient pearl dust, & wireframe arcs
//   7) v3_glass_emblem          : Analytic SDF directional frosted-glass "V3" hero monogram
//   8) post_pack                : Optional fade + deterministic 35mm film grain + RGBA8 pack

const TWO_PI: f32 = 6.283185307179586;
const Q16_TO_RAD: f32 = 6.283185307179586 / 65536.0;

fn rgb8(r: f32, g: f32, b: f32) -> vec3<f32> {
    return vec3<f32>(r / 255.0, g / 255.0, b / 255.0);
}

fn sd_round_rect(p: vec2<f32>, half_sz: vec2<f32>, rad: f32) -> f32 {
    let r = min(rad, min(half_sz.x, half_sz.y));
    let q = abs(p) - half_sz + vec2<f32>(r, r);
    return length(max(q, vec2<f32>(0.0))) + min(max(q.x, q.y), 0.0) - r;
}

fn sd_segment(p: vec2<f32>, a: vec2<f32>, b: vec2<f32>) -> f32 {
    let pa = p - a;
    let ba = b - a;
    let h = clamp(dot(pa, ba) / max(dot(ba, ba), 1e-6), 0.0, 1.0);
    return length(pa - ba * h);
}

// ---------------------------------------------------------------------------
// 1) ROI Separable Gaussian Backdrop Blur (for frosted glass cards & emblems)
// ---------------------------------------------------------------------------
struct RoiBlurParams {
    // dims: x=width, y=height, z=dir (0=H, 1=V), w=radius (1..32)
    dims: vec4<u32>,
    // roi: x=x0, y=y0, z=x1, w=y1 (pixel bounds)
    roi: vec4<u32>,
    weights: array<f32, 65>,
    pad0: f32,
    pad1: f32,
    pad2: f32,
};

@group(0) @binding(0) var<storage, read> blur_p: RoiBlurParams;
@group(0) @binding(1) var<storage, read> blur_in: array<vec4<f32>>;
@group(0) @binding(2) var<storage, read_write> blur_out: array<vec4<f32>>;

@compute @workgroup_size(8, 8, 1)
fn roi_blur(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = blur_p.dims.x;
    let h = blur_p.dims.y;
    let x = blur_p.roi.x + gid.x;
    let y = blur_p.roi.y + gid.y;
    if (x >= blur_p.roi.z || y >= blur_p.roi.w || x >= w || y >= h) {
        return;
    }
    let dir = blur_p.dims.z;
    let rad = i32(blur_p.dims.w);
    let ix = i32(x);
    let iy = i32(y);
    var acc = vec4<f32>(0.0);
    for (var i = -rad; i <= rad; i = i + 1) {
        let wt = blur_p.weights[u32(i + rad)];
        var sx = ix;
        var sy = iy;
        if (dir == 0u) {
            sx = clamp(ix + i, 0, i32(w) - 1);
        } else {
            sy = clamp(iy + i, 0, i32(h) - 1);
        }
        acc = acc + blur_in[u32(sy) * w + u32(sx)] * wt;
    }
    blur_out[y * w + x] = acc;
}

// ---------------------------------------------------------------------------
// 2) Analytic SDF Frosted Glass Card
// ---------------------------------------------------------------------------
struct GlassCardParams {
    // dims: x=width, y=height, z=ui_style, w=0
    dims: vec4<u32>,
    // rect: x=cx, y=cy, z=half_w, w=half_h
    rect: vec4<f32>,
    // style: x=corner_radius, y=rim_alpha, z=shadow_alpha, w=scale
    style: vec4<f32>,
    // tint: rgba (0..1)
    tint: vec4<f32>,
};

@group(0) @binding(0) var<uniform> card_p: GlassCardParams;
@group(0) @binding(1) var<storage, read> card_blur: array<vec4<f32>>;
@group(0) @binding(2) var<storage, read_write> card_fb: array<vec4<f32>>;

@compute @workgroup_size(8, 8, 1)
fn frosted_glass_card(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = card_p.dims.x;
    let h = card_p.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let p = vec2<f32>(f32(gid.x) + 0.5, f32(gid.y) + 0.5);
    let c = card_p.rect.xy;
    let hs = card_p.rect.zw;
    let rad = card_p.style.x;
    let rim_a = card_p.style.y;
    let shadow_a = card_p.style.z;
    let sc = max(card_p.style.w, 0.25);

    let pad = 42.0 * sc;
    let lp = p - c;
    if (abs(lp.x) > hs.x + pad || abs(lp.y) > hs.y + pad) {
        return;
    }

    let idx = gid.y * w + gid.x;
    let orig = card_fb[idx].rgb;
    let d = sd_round_rect(lp, hs, rad);

    // Soft outer ambient drop shadow
    let sd_sh = sd_round_rect(lp - vec2<f32>(0.0, 10.0 * sc), hs, rad);
    var col = orig;
    if (d > -1.0 && sd_sh < 36.0 * sc) {
        let sh = exp(-max(sd_sh, 0.0) / (14.0 * sc)) * shadow_a;
        col = col * (1.0 - sh);
    }

    let inside = 1.0 - smoothstep(-0.75, 0.75, d);
    if (inside > 0.0001) {
        let blurred = card_blur[idx].rgb;
        // Frosted glass transmission + subtle luminance lift + vertical top sheen
        let ny = clamp((lp.y + hs.y) / max(2.0 * hs.y, 1.0), 0.0, 1.0);
        let nx = clamp((lp.x + hs.x) / max(2.0 * hs.x, 1.0), 0.0, 1.0);
        let frosted = clamp(blurred * 1.10 + vec3<f32>(0.035, 0.032, 0.055), vec3<f32>(0.0), vec3<f32>(1.0));
        var glass = mix(frosted, card_p.tint.rgb, card_p.tint.a);

        // Diagonal directional glass sheen sweep across the card
        let diag_band = smoothstep(0.15, 0.55, nx * 0.65 + (1.0 - ny) * 0.55) * (1.0 - smoothstep(0.55, 0.95, nx * 0.65 + (1.0 - ny) * 0.55));
        glass = glass + vec3<f32>(0.07, 0.06, 0.11) * diag_band;

        // Top inner specular caustics glow
        let top_glow = exp(-ny * 8.0) * 0.11;
        glass = glass + vec3<f32>(0.85, 0.88, 1.0) * top_glow;

        // Optional analytic glass UI card chrome (ElevenLabs v3 voice card look)
        if (card_p.dims.z >= 1u) {
            let ul = lp + hs; // top-left local coords in pixels
            let bw = 2.0 * hs.x;
            let bh = 2.0 * hs.y;

            // Header avatar orb indicator (top-left)
            let av_c = vec2<f32>(42.0 * sc, 42.0 * sc);
            let d_av = length(ul - av_c) - 16.0 * sc;
            let a_av = 1.0 - smoothstep(-0.8, 0.8, d_av);
            if (a_av > 0.0) {
                let av_grad = mix(rgb8(130.0, 92.0, 255.0), rgb8(88.0, 206.0, 255.0), clamp((ul.x - av_c.x) / (32.0 * sc) + 0.5, 0.0, 1.0));
                glass = mix(glass, av_grad, a_av * 0.92);
            }

            // Title & subtitle skeleton bars (crisp rounded pills)
            let d_t1 = sd_round_rect(ul - vec2<f32>(146.0 * sc, 34.0 * sc), vec2<f32>(74.0 * sc, 5.5 * sc), 5.0 * sc);
            let d_t2 = sd_round_rect(ul - vec2<f32>(122.0 * sc, 51.0 * sc), vec2<f32>(50.0 * sc, 3.5 * sc), 3.0 * sc);
            glass = mix(glass, vec3<f32>(0.95, 0.96, 1.0), (1.0 - smoothstep(-0.7, 0.7, d_t1)) * 0.78);
            glass = mix(glass, vec3<f32>(0.72, 0.74, 0.88), (1.0 - smoothstep(-0.7, 0.7, d_t2)) * 0.45);

            // Hairline separator
            let sep_d = abs(ul.y - 76.0 * sc);
            if (ul.x > 26.0 * sc && ul.x < bw - 26.0 * sc && sep_d < 1.2 * sc) {
                let a_sep = 1.0 - smoothstep(0.0, 1.0 * sc, sep_d);
                glass = mix(glass, vec3<f32>(0.85, 0.85, 1.0), a_sep * 0.16);
            }

            // Expressive tag pill badge ([excited] / [whisper] purple glow pill)
            let tag_c = vec2<f32>(88.0 * sc, 114.0 * sc);
            let d_tag = sd_round_rect(ul - tag_c, vec2<f32>(62.0 * sc, 15.0 * sc), 12.0 * sc);
            let a_tag = 1.0 - smoothstep(-0.8, 0.8, d_tag);
            let b_tag = 1.0 - smoothstep(0.0, 1.4 * sc, abs(d_tag));
            glass = mix(glass, rgb8(116.0, 74.0, 232.0), a_tag * 0.38);
            glass = mix(glass, rgb8(192.0, 158.0, 255.0), b_tag * 0.65);

            // Dialogue text lines
            let d_l1 = sd_round_rect(ul - vec2<f32>(250.0 * sc, 166.0 * sc), vec2<f32>(222.0 * sc, 5.0 * sc), 4.0 * sc);
            let d_l2 = sd_round_rect(ul - vec2<f32>(195.0 * sc, 192.0 * sc), vec2<f32>(167.0 * sc, 5.0 * sc), 4.0 * sc);
            glass = mix(glass, vec3<f32>(0.90, 0.91, 0.97), (1.0 - smoothstep(-0.7, 0.7, d_l1)) * 0.65);
            glass = mix(glass, vec3<f32>(0.82, 0.84, 0.92), (1.0 - smoothstep(-0.7, 0.7, d_l2)) * 0.45);

            // Bottom-right luminous CTA pill ("Generate speech")
            let cta_c = vec2<f32>(bw - 102.0 * sc, bh - 38.0 * sc);
            let d_cta = sd_round_rect(ul - cta_c, vec2<f32>(74.0 * sc, 17.0 * sc), 14.0 * sc);
            let a_cta = 1.0 - smoothstep(-0.8, 0.8, d_cta);
            glass = mix(glass, rgb8(248.0, 249.0, 255.0), a_cta * 0.94);
        }

        col = mix(col, glass, inside);
    }

    // Crisp 1px directional specular top-left rim light around the SDF border
    let rim_w = max(1.15 * sc, 1.0);
    let rim_band = 1.0 - smoothstep(0.0, rim_w, abs(d));
    if (rim_band > 0.001) {
        let eps = 1.0;
        let gx = sd_round_rect(lp + vec2<f32>(eps, 0.0), hs, rad) - sd_round_rect(lp - vec2<f32>(eps, 0.0), hs, rad);
        let gy = sd_round_rect(lp + vec2<f32>(0.0, eps), hs, rad) - sd_round_rect(lp - vec2<f32>(0.0, eps), hs, rad);
        let nrm = normalize(vec2<f32>(gx, gy) + vec2<f32>(1e-5, 1e-5));
        let tl_dir = normalize(vec2<f32>(-0.78, -0.62));
        let spec_dir = clamp(dot(nrm, tl_dir) * 0.5 + 0.5, 0.0, 1.0);
        let rim_strength = (0.20 + 0.80 * pow(spec_dir, 1.6)) * rim_a;
        let rim_col = mix(rgb8(168.0, 152.0, 248.0), rgb8(255.0, 255.0, 255.0), spec_dir);
        col = mix(col, rim_col, clamp(rim_band * rim_strength, 0.0, 1.0));
    }

    card_fb[idx] = vec4<f32>(clamp(col, vec3<f32>(0.0), vec3<f32>(1.0)), 1.0);
}

// ---------------------------------------------------------------------------
// 3) 3D Perspective HEX_RADAR (exact cinema_fx.rt projection + analytic SDF)
// ---------------------------------------------------------------------------
struct HexRadarParams {
    // dims: x=width, y=height, z=0, w=0
    dims: vec4<u32>,
    // geom: x=cx, y=cy, z=radius, w=local_frame
    geom: vec4<f32>,
    // scale: x=stroke_scale, y=persp_dist, z=0, w=0
    extra: vec4<f32>,
};

@group(0) @binding(0) var<uniform> hex_p: HexRadarParams;
@group(0) @binding(1) var<storage, read_write> hex_fb: array<vec4<f32>>;

fn proj_hex_pt(cx: f32, cy: f32, radius: f32, idx: u32, scale_pct: f32, yaw: f32, pitch: f32, persp_d: f32) -> vec2<f32> {
    let ang = (f32(idx) * TWO_PI) / 6.0 - 1.57079632679;
    let r = radius * (scale_pct * 0.01);
    let lx = cos(ang) * r;
    let ly = sin(ang) * r;
    let cyw = cos(yaw);
    let syw = sin(yaw);
    let cpi = cos(pitch);
    let spi = sin(pitch);
    let x1 = lx * cyw;
    let z1 = lx * syw;
    let y2 = ly * cpi - z1 * spi;
    let z2 = ly * spi + z1 * cpi;
    let denom = max(persp_d + z2, persp_d * 0.3333);
    return vec2<f32>(cx + (x1 * persp_d) / denom, cy + (y2 * persp_d) / denom);
}

fn emotion_weight_pct(idx: u32, local: f32) -> f32 {
    var base = 54.0;
    if (idx == 0u) { base = 88.0; }
    else if (idx == 1u) { base = 64.0; }
    else if (idx == 2u) { base = 58.0; }
    else if (idx == 3u) { base = 72.0; }
    else if (idx == 4u) { base = 62.0; }
    let phase = (local * 2600.0 + f32(idx) * 11200.0) * Q16_TO_RAD;
    let wave = sin(phase) * 20.0;
    let pulse = cos(phase * (2.0 / 3.0)) * 10.0;
    return clamp(base + wave + pulse, 34.0, 98.0);
}

fn pt_in_tri(p: vec2<f32>, a: vec2<f32>, b: vec2<f32>, c: vec2<f32>) -> bool {
    let v0 = c - a;
    let v1 = b - a;
    let v2 = p - a;
    let d00 = dot(v0, v0);
    let d01 = dot(v0, v1);
    let d02 = dot(v0, v2);
    let d11 = dot(v1, v1);
    let d12 = dot(v1, v2);
    let denom = d00 * d11 - d01 * d01;
    if (abs(denom) < 1e-6) {
        return false;
    }
    let inv = 1.0 / denom;
    let u = (d11 * d02 - d01 * d12) * inv;
    let v = (d00 * d12 - d01 * d02) * inv;
    return (u >= 0.0) && (v >= 0.0) && (u + v <= 1.0);
}

@compute @workgroup_size(8, 8, 1)
fn hex_radar(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = hex_p.dims.x;
    let h = hex_p.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let cx = hex_p.geom.x;
    let cy = hex_p.geom.y;
    let radius = hex_p.geom.z;
    let local = hex_p.geom.w;
    let sc = max(hex_p.extra.x, 0.25);
    let persp_d = hex_p.extra.y;

    let p = vec2<f32>(f32(gid.x) + 0.5, f32(gid.y) + 0.5);
    let max_b = radius * 1.45 + 16.0 * sc;
    if (abs(p.x - cx) > max_b || abs(p.y - cy) > max_b) {
        return;
    }

    let yaw = sin(local * 1100.0 * Q16_TO_RAD) * (5200.0 * Q16_TO_RAD);
    let pitch = (3600.0 + cos(local * 850.0 * Q16_TO_RAD) * 1900.0) * Q16_TO_RAD;
    let center = vec2<f32>(cx, cy);

    var outer_pts: array<vec2<f32>, 6>;
    var mid_pts: array<vec2<f32>, 6>;
    var inner_pts: array<vec2<f32>, 6>;
    var data_pts: array<vec2<f32>, 6>;

    for (var i = 0u; i < 6u; i = i + 1u) {
        outer_pts[i] = proj_hex_pt(cx, cy, radius, i, 100.0, yaw, pitch, persp_d);
        mid_pts[i] = proj_hex_pt(cx, cy, radius, i, 68.0, yaw, pitch, persp_d);
        inner_pts[i] = proj_hex_pt(cx, cy, radius, i, 38.0, yaw, pitch, persp_d);
        let wt = emotion_weight_pct(i, local);
        data_pts[i] = proj_hex_pt(cx, cy, radius, i, wt, yaw, pitch, persp_d);
    }

    let idx = gid.y * w + gid.x;
    var dst = hex_fb[idx].rgb;

    // 1) Concentric wireframe rings & radial spokes
    var d_outer = 1e9;
    var d_inner = 1e9;
    var d_spoke = 1e9;
    var d_outer_dot = 1e9;
    for (var i = 0u; i < 6u; i = i + 1u) {
        let j = (i + 1u) % 6u;
        d_outer = min(d_outer, sd_segment(p, outer_pts[i], outer_pts[j]));
        d_inner = min(d_inner, sd_segment(p, mid_pts[i], mid_pts[j]));
        d_inner = min(d_inner, sd_segment(p, inner_pts[i], inner_pts[j]));
        d_spoke = min(d_spoke, sd_segment(p, center, outer_pts[i]));
        d_outer_dot = min(d_outer_dot, length(p - outer_pts[i]));
    }

    let a_spoke = (1.0 - smoothstep(0.4 * sc, 1.2 * sc, d_spoke)) * (85.0 / 255.0);
    dst = mix(dst, rgb8(138.0, 108.0, 212.0), a_spoke);

    let a_inner = (1.0 - smoothstep(0.7 * sc, 1.7 * sc, d_inner)) * (105.0 / 255.0);
    dst = mix(dst, rgb8(148.0, 122.0, 224.0), a_inner);

    let a_outer = (1.0 - smoothstep(0.8 * sc, 1.9 * sc, d_outer)) * (165.0 / 255.0);
    dst = mix(dst, rgb8(182.0, 152.0, 248.0), a_outer);

    let a_odot = (1.0 - smoothstep(2.4 * sc, 3.6 * sc, d_outer_dot)) * (195.0 / 255.0);
    dst = mix(dst, rgb8(220.0, 200.0, 255.0), a_odot);

    // 2) Glowing emotion polygon fill + glowing magenta edge + glowing vertices
    var in_poly = false;
    var d_poly_edge = 1e9;
    var d_poly_vtx = 1e9;
    for (var i = 0u; i < 6u; i = i + 1u) {
        let j = (i + 1u) % 6u;
        if (pt_in_tri(p, center, data_pts[i], data_pts[j])) {
            in_poly = true;
        }
        d_poly_edge = min(d_poly_edge, sd_segment(p, data_pts[i], data_pts[j]));
        d_poly_vtx = min(d_poly_vtx, length(p - data_pts[i]));
    }

    if (in_poly) {
        let radial_boost = clamp(length(p - center) / max(radius, 1.0), 0.0, 1.0);
        let fill_col = mix(rgb8(178.0, 42.0, 212.0), rgb8(242.0, 56.0, 208.0), radial_boost);
        dst = mix(dst, fill_col, (96.0 / 255.0));
    }

    // Soft magenta neon bloom along polygon edge
    let edge_glow = exp(-d_poly_edge / (5.5 * sc)) * 0.42;
    dst = clamp(dst + rgb8(255.0, 92.0, 236.0) * edge_glow, vec3<f32>(0.0), vec3<f32>(1.0));

    let a_pedge = (1.0 - smoothstep(1.1 * sc, 2.3 * sc, d_poly_edge)) * (240.0 / 255.0);
    dst = mix(dst, rgb8(255.0, 126.0, 240.0), a_pedge);

    // Glowing vertices
    let vtx_glow = exp(-d_poly_vtx / (7.0 * sc)) * 0.65;
    dst = clamp(dst + rgb8(255.0, 190.0, 255.0) * vtx_glow, vec3<f32>(0.0), vec3<f32>(1.0));
    let a_vtx = (1.0 - smoothstep(3.8 * sc, 5.4 * sc, d_poly_vtx)) * (250.0 / 255.0);
    dst = mix(dst, rgb8(255.0, 232.0, 255.0), a_vtx);

    hex_fb[idx] = vec4<f32>(clamp(dst, vec3<f32>(0.0), vec3<f32>(1.0)), 1.0);
}

// ---------------------------------------------------------------------------
// 4) WAVEFORM Rounded Pill Bars with Vertical Glow Gradient
// ---------------------------------------------------------------------------
struct WaveformParams {
    // dims: x=width, y=height, z=mode (0 or 1), w=0
    dims: vec4<u32>,
    // geom: x=cx, y=cy, z=wave_w, w=max_h
    geom: vec4<f32>,
    // anim: x=local_frame, y=scale, z=0, w=0
    anim: vec4<f32>,
};

@group(0) @binding(0) var<uniform> wf_p: WaveformParams;
@group(0) @binding(1) var<storage, read_write> wf_fb: array<vec4<f32>>;

@compute @workgroup_size(8, 8, 1)
fn waveform(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = wf_p.dims.x;
    let h = wf_p.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let mode = wf_p.dims.z;
    let cx = wf_p.geom.x;
    let cy = wf_p.geom.y;
    let wf_w = wf_p.geom.z;
    let max_h = wf_p.geom.w;
    let local = wf_p.anim.x;
    let sc = max(wf_p.anim.y, 0.25);

    let count = select(35, 31, mode != 0u);
    let pitch = wf_w / f32(count);
    let bw = max(3.0 * sc, pitch * select(0.58, 0.64, mode != 0u));
    let rad = bw * 0.5;
    let start_x = cx - (f32(count) * pitch) * 0.5;

    let p = vec2<f32>(f32(gid.x) + 0.5, f32(gid.y) + 0.5);
    if (abs(p.x - cx) > wf_w * 0.5 + 24.0 * sc || abs(p.y - cy) > max_h * 0.5 + 24.0 * sc) {
        return;
    }

    // Only need to inspect nearest bar + immediate neighbors for glow
    let fi_est = i32(floor((p.x - start_x) / pitch));
    let i0 = max(0, fi_est - 1);
    let i1 = min(count - 1, fi_est + 1);
    let mid = f32(count / 2);
    let beat = (195.0 + sin(local * 4400.0 * Q16_TO_RAD) * 55.0) / 256.0;

    let idx = gid.y * w + gid.x;
    var dst = wf_fb[idx].rgb;
    var touched = false;

    for (var i = i0; i <= i1; i = i + 1) {
        let ii = f32(i);
        let dist = abs(ii - mid);
        let norm = clamp(dist / max(mid, 1.0), 0.0, 1.0);
        let env = (68.0 + (1.0 - norm) * 188.0) / 256.0;
        let ph1 = (local * 5200.0 + ii * 14500.0) * Q16_TO_RAD;
        let ph2 = (local * 9400.0 - ii * 19200.0) * Q16_TO_RAD;
        let w1 = 0.5 * (sin(ph1) + 1.0);
        let w2 = 0.5 * (cos(ph2) + 1.0);
        let mod_w = (135.0 + w1 * 75.0 + w2 * 46.0) / 256.0;
        let shaped = env * mod_w * beat;
        let bh = min(max_h, 14.0 * sc + max_h * shaped);

        let bar_cx = start_x + (ii + 0.5) * pitch;
        let lp = p - vec2<f32>(bar_cx, cy);
        let d = sd_round_rect(lp, vec2<f32>(bw * 0.5, bh * 0.5), rad);

        if (mode != 0u && d < 18.0 * sc) {
            touched = true;
            let glow_w = exp(-max(d, 0.0) / (6.5 * sc)) * 0.34;
            dst = clamp(dst + rgb8(168.0, 84.0, 255.0) * glow_w, vec3<f32>(0.0), vec3<f32>(1.0));
        }

        let a_bar = 1.0 - smoothstep(-0.75, 0.75, d);
        if (a_bar > 0.001) {
            touched = true;
            // Base speech-dome center white -> violet outer gradient
            let base_col = mix(rgb8(252.0, 248.0, 255.0), rgb8(148.0, 66.0, 244.0), norm);
            // Vertical core glow gradient (brighter center, richer tips)
            let vy = clamp(abs(lp.y) / max(bh * 0.5, 1.0), 0.0, 1.0);
            let bar_col = mix(min(base_col * 1.08 + vec3<f32>(0.05), vec3<f32>(1.0)), base_col * 0.88, vy * vy);
            dst = mix(dst, bar_col, a_bar * (248.0 / 255.0));
        }
    }

    if (touched) {
        wf_fb[idx] = vec4<f32>(clamp(dst, vec3<f32>(0.0), vec3<f32>(1.0)), 1.0);
    }
}

// ---------------------------------------------------------------------------
// 5) Diagonal RAIN Streaks (host-computed deterministic PRNG streak list)
// ---------------------------------------------------------------------------
struct RainHeader {
    // dims: x=width, y=height, z=count, w=0
    dims: vec4<u32>,
    // style: x=scale, y=0, z=0, w=0
    style: vec4<f32>,
};

struct RainStreak {
    // seg: x=x0, y=y0, z=x1, w=y1
    seg: vec4<f32>,
    // col: r, g, b, alpha; thickness encoded in bounds.x
    col: vec4<f32>,
    // bounds: x=thick, y=min_x, z=max_x, w=0
    bounds: vec4<f32>,
};

@group(0) @binding(0) var<uniform> rain_h: RainHeader;
@group(0) @binding(1) var<storage, read> streaks: array<RainStreak>;
@group(0) @binding(2) var<storage, read_write> rain_fb: array<vec4<f32>>;

@compute @workgroup_size(8, 8, 1)
fn rain(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = rain_h.dims.x;
    let h = rain_h.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let count = rain_h.dims.z;
    let sc = max(rain_h.style.x, 0.25);
    let p = vec2<f32>(f32(gid.x) + 0.5, f32(gid.y) + 0.5);

    var accum_rgb = vec3<f32>(0.0);
    var accum_a = 0.0;

    for (var i = 0u; i < count; i = i + 1u) {
        let s = streaks[i];
        let pad = s.bounds.x + 2.0 * sc;
        if (p.x < s.bounds.y - pad || p.x > s.bounds.z + pad) {
            continue;
        }
        let min_y = min(s.seg.y, s.seg.w);
        let max_y = max(s.seg.y, s.seg.w);
        if (p.y < min_y - pad || p.y > max_y + pad) {
            continue;
        }
        let a_pt = s.seg.xy;
        let b_pt = s.seg.zw;
        let pa = p - a_pt;
        let ba = b_pt - a_pt;
        let t = clamp(dot(pa, ba) / max(dot(ba, ba), 1e-6), 0.0, 1.0);
        let d = length(pa - ba * t);
        let cov = 1.0 - smoothstep(s.bounds.x * 0.45, s.bounds.x * 0.95 + 0.7, d);
        if (cov > 0.001) {
            // Subtle tapered raindrop head-to-tail brightness
            let taper = 0.45 + 0.55 * t;
            let a = cov * s.col.a * taper;
            accum_rgb = accum_rgb + s.col.rgb * a;
            accum_a = max(accum_a, a);
        }
    }

    if (accum_a > 0.001) {
        let idx = gid.y * w + gid.x;
        let dst = rain_fb[idx].rgb;
        let out_c = clamp(dst + accum_rgb * 0.92, vec3<f32>(0.0), vec3<f32>(1.0));
        rain_fb[idx] = vec4<f32>(out_c, 1.0);
    }
}

// ---------------------------------------------------------------------------
// 6) SPARKLE (preset 0: 4-point golden flares, 1: ambient dust, 2: wire arcs)
// ---------------------------------------------------------------------------
struct SparkleParams {
    // dims: x=width, y=height, z=preset, w=0
    dims: vec4<u32>,
    // anim: x=local_frame, y=alpha (0..1), z=scale_x, w=scale_y
    anim: vec4<f32>,
};

@group(0) @binding(0) var<uniform> sp_p: SparkleParams;
@group(0) @binding(1) var<storage, read_write> sp_fb: array<vec4<f32>>;

fn random_u32_wgsl(seed: u32) -> u32 {
    var z = seed + 0x9E3779B9u;
    z = (z ^ (z >> 16u)) * 0x85EBCA6Bu;
    z = (z ^ (z >> 13u)) * 0xC2B2AE35u;
    return z ^ (z >> 16u);
}

fn eval_star_flare(lp: vec2<f32>, rad: f32) -> f32 {
    let ax = abs(lp.x);
    let ay = abs(lp.y);
    if (ax > rad || ay > rad) {
        return 0.0;
    }
    let spike_w = max(rad * 0.12, 1.5);
    let spike_h = max(0.0, (1.0 - ax / rad)) * max(0.0, 1.0 - ay / spike_w);
    let spike_v = max(0.0, (1.0 - ay / rad)) * max(0.0, 1.0 - ax / spike_w);
    let d2 = ax * ax + ay * ay;
    let halo_lim = rad * rad * 0.5;
    let halo = select(0.0, ((halo_lim - d2) / halo_lim) * (140.0 / 255.0), d2 < halo_lim);
    return clamp(max(spike_h, spike_v) + halo, 0.0, 1.0);
}

@compute @workgroup_size(8, 8, 1)
fn sparkle(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = sp_p.dims.x;
    let h = sp_p.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let preset = sp_p.dims.z;
    let local = sp_p.anim.x;
    let alpha = sp_p.anim.y;
    let sx = sp_p.anim.z;
    let sy = sp_p.anim.w;
    let sc = 0.5 * (sx + sy);
    if (alpha <= 0.001) {
        return;
    }

    let p = vec2<f32>(f32(gid.x) + 0.5, f32(gid.y) + 0.5);
    let idx = gid.y * w + gid.x;
    var dst = sp_fb[idx].rgb;
    var touched = false;

    if (preset == 0u) {
        // 6 golden 4-point diamond star flares matching cinema_fx.rt
        var xs = array<f32, 6>(348.0, 386.0, 902.0, 938.0, 424.0, 868.0);
        var ys = array<f32, 6>(286.0, 426.0, 280.0, 422.0, 232.0, 466.0);
        var rs = array<f32, 6>(28.0, 20.0, 26.0, 30.0, 16.0, 18.0);
        for (var i = 0u; i < 6u; i = i + 1u) {
            let c = vec2<f32>(xs[i] * sx, ys[i] * sy);
            let rad = rs[i] * sc;
            let lp = p - c;
            if (abs(lp.x) > rad || abs(lp.y) > rad) {
                continue;
            }
            let flare = eval_star_flare(lp, rad);
            if (flare > 0.01) {
                touched = true;
                let tw = clamp((165.0 + sin((local * 5800.0 + f32(i) * 12500.0) * Q16_TO_RAD) * 90.0) / 256.0, 0.0, 1.0);
                let col = select(rgb8(255.0, 246.0, 206.0), rgb8(255.0, 224.0, 112.0), (i & 1u) == 0u);
                dst = clamp(dst + col * (flare * alpha * tw), vec3<f32>(0.0), vec3<f32>(1.0));
            }
        }
    } else if (preset == 2u) {
        // Sweeping architectural white sinusoidal wireframe arcs
        let t = local * 1800.0 * Q16_TO_RAD;
        let wf = f32(w);
        let hf = f32(h);
        let s_f = (p.x / wf) * 32.0;
        for (var curve = 0u; curve < 4u; curve = curve + 1u) {
            let base_y = hf * (0.20 + f32(curve) * 0.20);
            let phase = s_f * (2400.0 * Q16_TO_RAD) + t + f32(curve) * (14000.0 * Q16_TO_RAD);
            let y_curve = base_y + sin(phase) * (hf / 7.0);
            let dy_dx = cos(phase) * (hf / 7.0) * (32.0 / wf) * (2400.0 * Q16_TO_RAD);
            let dist = abs(p.y - y_curve) / sqrt(1.0 + dy_dx * dy_dx);
            let a_line = (1.0 - smoothstep(0.6 * sc, 1.8 * sc, dist)) * alpha;
            if (a_line > 0.001) {
                touched = true;
                dst = mix(dst, rgb8(248.0, 248.0, 255.0), a_line);
            }
        }
    } else {
        // Preset 1: Orbiting pearl dust sparkles around feathered outro orb
        for (var i = 0u; i < 18u; i = i + 1u) {
            let h1 = random_u32_wgsl(i * 1664525u + 1013904223u);
            let ang = (f32(h1 & 65535u) + local * 280.0) * Q16_TO_RAD;
            let rad = 212.0 + f32((h1 >> 16u) % 130u);
            let cx = (640.0 + cos(ang) * rad) * sx;
            let cy = (300.0 + sin(ang) * (rad * 0.84)) * sy;
            let is_big = (i & 3u) == 0u;
            let pr = select(1.8 * sc, 4.5 * sc, is_big);
            let lp = p - vec2<f32>(cx, cy);
            if (abs(lp.x) > pr * 3.0 || abs(lp.y) > pr * 3.0) {
                continue;
            }
            let d = length(lp);
            let tw = clamp((110.0 + sin((local * 7200.0 + f32(i) * 8900.0) * Q16_TO_RAD) * 140.0) / 256.0, 0.0, 1.0);
            let a_dot = (1.0 - smoothstep(pr * 0.4, pr, d)) * alpha * tw;
            let a_star = select(0.0, eval_star_flare(lp, pr * 2.8) * alpha * tw * 0.75, is_big);
            if (a_dot > 0.001 || a_star > 0.001) {
                touched = true;
                let sp_col = select(vec3<f32>(1.0), rgb8(255.0, 232.0, 180.0), is_big);
                dst = mix(dst, sp_col, clamp(a_dot + a_star, 0.0, 1.0));
            }
        }
    }

    if (touched) {
        sp_fb[idx] = vec4<f32>(clamp(dst, vec3<f32>(0.0), vec3<f32>(1.0)), 1.0);
    }
}

// ---------------------------------------------------------------------------
// 7) Analytic SDF Directional Frosted-Glass "V3" Monogram (Scene A Hero)
// ---------------------------------------------------------------------------
struct V3EmblemParams {
    dims: vec4<u32>,
    // geom: x=cx, y=cy, z=scale, w=alpha
    geom: vec4<f32>,
};

@group(0) @binding(0) var<uniform> v3_p: V3EmblemParams;
@group(0) @binding(1) var<storage, read> v3_blur: array<vec4<f32>>;
@group(0) @binding(2) var<storage, read_write> v3_fb: array<vec4<f32>>;

fn sd_arc_ring(p: vec2<f32>, r: f32, half_thick: f32, a_start: f32, a_end: f32) -> f32 {
    let ang = atan2(p.y, p.x);
    let clamped_a = clamp(ang, a_start, a_end);
    let q = vec2<f32>(cos(clamped_a), sin(clamped_a)) * r;
    return length(p - q) - half_thick;
}

fn sd_v3_glyphs(lp: vec2<f32>, sc: f32) -> f32 {
    let q = lp / sc;
    // Letter "V" centered around x = -112
    let pv = q - vec2<f32>(-112.0, 0.0);
    let dv_l = sd_segment(pv, vec2<f32>(-72.0, -108.0), vec2<f32>(-12.0, 108.0)) - 22.0;
    let dv_r = sd_segment(pv, vec2<f32>(72.0, -108.0), vec2<f32>(12.0, 108.0)) - 22.0;
    let dv_b = sd_round_rect(pv - vec2<f32>(0.0, 96.0), vec2<f32>(28.0, 20.0), 6.0);
    let dv_raw = min(min(dv_l, dv_r), dv_b);
    let dv = max(dv_raw, abs(pv.y) - 112.0);

    // Digit "3" centered around x = +106 (upper + lower crisp geometric bowls)
    let p3 = q - vec2<f32>(104.0, 0.0);
    let d3_top = sd_arc_ring(p3 - vec2<f32>(-4.0, -56.0), 54.0, 21.0, -2.55, 1.55);
    let d3_bot = sd_arc_ring(p3 - vec2<f32>(-2.0, 54.0), 58.0, 21.5, -1.55, 2.55);
    let d3_mid = sd_round_rect(p3 - vec2<f32>(-10.0, -1.0), vec2<f32>(28.0, 17.0), 10.0);
    let d3 = min(min(d3_top, d3_bot), d3_mid);

    return min(dv, d3) * sc;
}

@compute @workgroup_size(8, 8, 1)
fn v3_glass_emblem(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = v3_p.dims.x;
    let h = v3_p.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let cx = v3_p.geom.x;
    let cy = v3_p.geom.y;
    let sc = max(v3_p.geom.z, 0.25);
    let alpha = v3_p.geom.w;
    let p = vec2<f32>(f32(gid.x) + 0.5, f32(gid.y) + 0.5);
    let lp = p - vec2<f32>(cx, cy);
    if (abs(lp.x) > 260.0 * sc || abs(lp.y) > 165.0 * sc) {
        return;
    }
    let idx = gid.y * w + gid.x;
    let orig = v3_fb[idx].rgb;
    let d = sd_v3_glyphs(lp, sc);
    let cov = (1.0 - smoothstep(-0.9, 0.9, d)) * alpha;
    var col = orig;

    // Soft glass shadow behind V3
    let d_sh = sd_v3_glyphs(lp - vec2<f32>(0.0, 8.0 * sc), sc);
    if (d > -0.5 && d_sh < 24.0 * sc) {
        let sh = exp(-max(d_sh, 0.0) / (10.0 * sc)) * 0.22 * alpha;
        col = col * (1.0 - sh);
    }

    if (cov > 0.001) {
        let blurred = v3_blur[idx].rgb;
        // Directional frosted glass lift + icy satin gradient
        let gy = clamp((lp.y / (120.0 * sc)) * 0.5 + 0.5, 0.0, 1.0);
        let glass = mix(blurred * 0.55 + vec3<f32>(0.45, 0.47, 0.52), vec3<f32>(0.92, 0.95, 1.0), 0.42 - 0.14 * gy);
        col = mix(col, glass, cov * 0.84);
    }

    // Specular 1.5px rim highlight
    let rim = (1.0 - smoothstep(0.0, max(1.6 * sc, 1.2), abs(d))) * alpha;
    if (rim > 0.001) {
        col = mix(col, vec3<f32>(1.0, 0.99, 1.0), rim * 0.62);
    }

    v3_fb[idx] = vec4<f32>(clamp(col, vec3<f32>(0.0), vec3<f32>(1.0)), 1.0);
}

// ---------------------------------------------------------------------------
// 8) Final Post-Process (Fade + Deterministic 35mm Film Grain + RGBA8 Pack)
// ---------------------------------------------------------------------------
struct PostPackParams {
    // dims: x=width, y=height, z=frame_seed, w=0
    dims: vec4<u32>,
    // fade: r, g, b, alpha (0..1)
    fade: vec4<f32>,
    // extra: x=grain_strength (0..255), y=0, z=0, w=0
    extra: vec4<f32>,
};

@group(0) @binding(0) var<uniform> pp_p: PostPackParams;
@group(0) @binding(1) var<storage, read> pp_in: array<vec4<f32>>;
@group(0) @binding(2) var<storage, read_write> pp_out: array<u32>;

fn post_grain_hash(x: u32, y: u32, seed: u32) -> f32 {
    var h = x * 374761393u + y * 668265263u + seed * 1442695041u;
    h = (h ^ (h >> 13u)) * 1274126177u;
    h = h ^ (h >> 16u);
    return f32(h & 65535u) / 65535.0 * 2.0 - 1.0;
}

@compute @workgroup_size(8, 8, 1)
fn post_pack(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = pp_p.dims.x;
    let h = pp_p.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let idx = gid.y * w + gid.x;
    var col = pp_in[idx].rgb;
    if (pp_p.fade.a > 0.0001) {
        col = mix(col, pp_p.fade.rgb, clamp(pp_p.fade.a, 0.0, 1.0));
    }
    let grain = pp_p.extra.x;
    if (grain > 0.0001) {
        let g = post_grain_hash(gid.x, gid.y, pp_p.dims.z) * (grain / 255.0);
        col = col + vec3<f32>(g);
    }
    let c = clamp(col, vec3<f32>(0.0), vec3<f32>(1.0));
    let r = u32(c.r * 255.0 + 0.5);
    let g = u32(c.g * 255.0 + 0.5);
    let b = u32(c.b * 255.0 + 0.5);
    pp_out[idx] = r | (g << 8u) | (b << 16u) | (255u << 24u);
}
