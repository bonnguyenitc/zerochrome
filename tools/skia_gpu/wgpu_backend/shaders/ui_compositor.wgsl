// ui_compositor.wgsl
// General-purpose GPU-native 2D/UI WGSL compute compositor for .rscene & Zero-Chromium TSX.
//
// Entry points:
//   1) clear_bg         : BG_SOLID & BG_GRADIENT (vertical / horizontal / diagonal)
//   2) composite_tiled  : 16x16 tile-binned vector/UI/text/sprite compositor:
//                         BG, RECT / ROUNDED_RECT (analytic 1px AA SDF + blend modes),
//                         CIRCLE, RING, GLOW, LINE (capsule SDF), VGLYPH (exact vfont SDF),
//                         SPRITE (RGBA atlas blit w/ scale, rotation, bilinear, masks, blend),
//                         STAR (analytic polar star SDF)
//   3) roi_blur         : ROI-bounded separable Gaussian backdrop blur on vec4<f32> framebuffer
//   4) pack_rgba8       : Optional deterministic film grain + vec4<f32> -> RGBA8 u32 pack

const KIND_BG: u32     = 1u;
const KIND_RECT: u32   = 2u;
const KIND_CIRCLE: u32 = 3u;
const KIND_RING: u32   = 4u;
const KIND_GLOW: u32   = 5u;
const KIND_LINE: u32   = 6u;
const KIND_VGLYPH: u32 = 7u;
const KIND_SPRITE: u32 = 8u;
const KIND_STAR: u32   = 10u;

const BLEND_NORMAL: u32   = 0u;
const BLEND_SCREEN: u32   = 1u;
const BLEND_ADD: u32      = 2u;
const BLEND_MULTIPLY: u32 = 3u;

const TWO_PI: f32 = 6.283185307179586;

// Exact 268-entry nibble-packed vector stroke font table matching crates/remotion_fx/src/vfont.rt
const VFONT_SEGS = array<u32, 268>(
    0x1E61u, 0x61BEu, 0x3A9Au, // 'A'
    0x212Eu, 0x2171u, 0x7192u, 0x9295u, 0x9577u, 0x2787u, 0x87A9u, 0xA9ACu, 0xAC8Eu, 0x8E2Eu, // 'B'
    0xA381u, 0x8141u, 0x4123u, 0x2316u, 0x1619u, 0x192Cu, 0x2C4Eu, 0x4E8Eu, 0x8EACu, // 'C'
    0x212Eu, 0x2161u, 0x6193u, 0x93A6u, 0xA6A9u, 0xA99Cu, 0x9C6Eu, 0x6E2Eu, // 'D'
    0x212Eu, 0x21A1u, 0x2797u, 0x2EAEu, // 'E'
    0x212Eu, 0x21A1u, 0x2797u, // 'F'
    0xA381u, 0x8141u, 0x4123u, 0x2316u, 0x1619u, 0x192Cu, 0x2C4Eu, 0x4E8Eu, 0x8EACu, 0xACA8u, 0xA868u, // 'G'
    0x212Eu, 0xA1AEu, 0x27A7u, // 'H'
    0x4181u, 0x616Eu, 0x4E8Eu, // 'I'
    0x919Au, 0x9A8Du, 0x8D6Eu, 0x6E4Eu, 0x4E2Cu, // 'J'
    0x212Eu, 0xA128u, 0x56AEu, // 'K'
    0x212Eu, 0x2EAEu, // 'L'
    0x1E11u, 0x1169u, 0x69B1u, 0xB1BEu, // 'M'
    0x2E21u, 0x21AEu, 0xAEA1u, // 'N'
    0x4181u, 0x81A3u, 0xA3B6u, 0xB6B9u, 0xB9ACu, 0xAC8Eu, 0x8E4Eu, 0x4E2Cu, 0x2C19u, 0x1916u, 0x1623u, 0x2341u, // 'O'
    0x2E21u, 0x2171u, 0x71A3u, 0xA3A6u, 0xA678u, 0x7828u, // 'P'
    0x4181u, 0x81A3u, 0xA3B6u, 0xB6B9u, 0xB9ACu, 0xAC8Eu, 0x8E4Eu, 0x4E2Cu, 0x2C19u, 0x1916u, 0x1623u, 0x2341u, 0x7BBFu, // 'Q'
    0x2E21u, 0x2171u, 0x71A3u, 0xA3A6u, 0xA678u, 0x7828u, 0x68AEu, // 'R'
    0xA381u, 0x8141u, 0x4123u, 0x2325u, 0x2547u, 0x4788u, 0x88AAu, 0xAAACu, 0xAC8Eu, 0x8E4Eu, 0x4E2Cu, // 'S'
    0x11B1u, 0x616Eu, // 'T'
    0x212Au, 0x2A3Du, 0x3D5Eu, 0x5E7Eu, 0x7E9Du, 0x9DAAu, 0xAAA1u, // 'U'
    0x116Eu, 0x6EB1u, // 'V'
    0x113Eu, 0x3E66u, 0x669Eu, 0x9EB1u, // 'W'
    0x21AEu, 0xA12Eu, // 'X'
    0x1167u, 0xB167u, 0x676Eu, // 'Y'
    0x21A1u, 0xA12Eu, 0x2EAEu, // 'Z'
    0x4181u, 0x81A3u, 0xA3ACu, 0xAC8Eu, 0x8E4Eu, 0x4E2Cu, 0x2C23u, 0x2341u, 0x3B94u, // '0'
    0x3461u, 0x616Eu, 0x3E9Eu, // '1'
    0x2441u, 0x4181u, 0x81A3u, 0xA3A6u, 0xA62Eu, 0x2EAEu, // '2'
    0x2341u, 0x4181u, 0x81A3u, 0xA3A5u, 0xA587u, 0x5787u, 0x87A9u, 0xA9ACu, 0xAC8Eu, 0x8E4Eu, 0x4E2Cu, // '3'
    0x8E81u, 0x811Au, 0x1ABAu, // '4'
    0xA131u, 0x3126u, 0x2676u, 0x76A8u, 0xA8ACu, 0xAC8Eu, 0x8E4Eu, 0x4E2Cu, // '5'
    0x9271u, 0x7141u, 0x4124u, 0x242Cu, 0x2C4Eu, 0x4E8Eu, 0x8EACu, 0xACA9u, 0xA987u, 0x8747u, 0x4729u, // '6'
    0x21A1u, 0xA14Eu, // '7'
    0x4181u, 0x81A3u, 0xA3A5u, 0xA587u, 0x8747u, 0x4725u, 0x2523u, 0x2341u, 0x4729u, 0x292Cu, 0x2C4Eu, 0x4E8Eu, 0x8EACu, 0xACA9u, 0xA987u, // '8'
    0x3D5Eu, 0x5E8Eu, 0x8EABu, 0xABA3u, 0xA381u, 0x8141u, 0x4123u, 0x2326u, 0x2648u, 0x4888u, 0x88A6u, // '9'
    0x28A8u, // '-'
    0x5D6Eu, // '.'
    0x5565u, 0x5C6Cu, // ':'
    0x2EA1u, // '/'
    0x616Au, 0x6D6Eu, // '!'
    0x28A8u, 0x646Cu, // '+'
    0x2EA1u, 0x2242u, 0x4244u, 0x4424u, 0x2422u, 0x8BABu, 0xABADu, 0xAD8Du, 0x8D8Bu, // '%'
    0x1EBEu, // '_'
    0xAE36u, 0x3633u, 0x3351u, 0x5171u, 0x7183u, 0x8375u, 0x7529u, 0x292Cu, 0x2C4Eu, 0x4E7Eu, 0x7EAAu, // '&'
    0x6C5Fu, // ','
    0x2341u, 0x4181u, 0x81A3u, 0xA3A5u, 0xA568u, 0x686Au, 0x6D6Eu, // '?'
    0x8154u, 0x5448u, 0x485Cu, 0x5C8Fu, // '('
    0x4174u, 0x7488u, 0x887Cu, 0x7C4Fu  // ')'
);

fn blend_color(dst: vec4<f32>, src_rgb: vec3<f32>, src_a: f32, mode: u32) -> vec4<f32> {
    let a = clamp(src_a, 0.0, 1.0);
    if (a <= 0.0) {
        return dst;
    }
    var out_rgb: vec3<f32>;
    if (mode == BLEND_SCREEN) {
        let sc = vec3<f32>(1.0) - (vec3<f32>(1.0) - dst.rgb) * (vec3<f32>(1.0) - src_rgb);
        out_rgb = mix(dst.rgb, sc, a);
    } else if (mode == BLEND_ADD) {
        out_rgb = min(dst.rgb + src_rgb * a, vec3<f32>(1.0));
    } else if (mode == BLEND_MULTIPLY) {
        let mu = dst.rgb * src_rgb;
        out_rgb = mix(dst.rgb, mu, a);
    } else {
        out_rgb = mix(dst.rgb, src_rgb, a);
    }
    let out_a = a + dst.a * (1.0 - a);
    return vec4<f32>(out_rgb, out_a);
}

fn seg_dist2(p: vec2<f32>, a: vec2<f32>, b: vec2<f32>) -> f32 {
    let pa = p - a;
    let ba = b - a;
    let len2 = dot(ba, ba);
    if (len2 <= 1e-8) {
        return dot(pa, pa);
    }
    let h = clamp(dot(pa, ba) / len2, 0.0, 1.0);
    let d = pa - ba * h;
    return dot(d, d);
}

fn eval_gradient_t(x: u32, y: u32, w: u32, h: u32, mode: u32) -> f32 {
    let tx = select(0.0, f32(x) / f32(w - 1u), w > 1u);
    let ty = select(0.0, f32(y) / f32(h - 1u), h > 1u);
    if (mode == 1u) {
        return ty; // vertical
    } else if (mode == 2u) {
        return tx; // horizontal
    } else if (mode == 3u) {
        return 0.5 * (tx + ty); // diagonal TL -> BR
    } else if (mode == 4u) {
        return 0.5 * (tx + (1.0 - ty)); // diagonal BL -> TR
    }
    return 0.0; // solid
}

// ---------------------------------------------------------------------------
// 1) Background Clear / Gradient Pass
// ---------------------------------------------------------------------------

struct BgParams {
    dims: vec4<u32>, // w, h, mode, 0
    c0: vec4<f32>,
    c1: vec4<f32>,
};

@group(0) @binding(0) var<uniform> bg_p: BgParams;
@group(0) @binding(1) var<storage, read_write> bg_fb: array<vec4<f32>>;

@compute @workgroup_size(16, 16, 1)
fn clear_bg(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = bg_p.dims.x;
    let h = bg_p.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let mode = bg_p.dims.z;
    var c = bg_p.c0;
    if (mode != 0u) {
        let t = eval_gradient_t(gid.x, gid.y, w, h, mode);
        c = mix(bg_p.c0, bg_p.c1, clamp(t, 0.0, 1.0));
    }
    bg_fb[gid.y * w + gid.x] = vec4<f32>(c.rgb, 1.0);
}

// ---------------------------------------------------------------------------
// 2) Tile-Binned 2D/UI Compositor Pass
// ---------------------------------------------------------------------------

struct BatchParams {
    dims: vec4<u32>,        // w, h, range_offset, 0
    tile_origin: vec4<u32>, // tx0, ty0, active_tiles_x, active_tiles_y
};

struct UiPrim {
    p0: vec4<f32>,
    p1: vec4<f32>,
    col: vec4<f32>,
    info: vec4<u32>, // x = kind | (blend<<16) | (flags<<24), y/z/w = extra
};

@group(0) @binding(0) var<uniform> batch_p: BatchParams;
@group(0) @binding(1) var<storage, read> prims: array<UiPrim>;
@group(0) @binding(2) var<storage, read> tile_ranges: array<vec2<u32>>;
@group(0) @binding(3) var<storage, read> tile_indices: array<u32>;
@group(0) @binding(4) var<storage, read> sprite_atlas: array<u32>;
@group(0) @binding(5) var<storage, read_write> ui_fb: array<vec4<f32>>;

fn unpack_rgba8(u: u32) -> vec4<f32> {
    let r = f32(u & 255u) / 255.0;
    let g = f32((u >> 8u) & 255u) / 255.0;
    let b = f32((u >> 16u) & 255u) / 255.0;
    let a = f32((u >> 24u) & 255u) / 255.0;
    return vec4<f32>(r, g, b, a);
}

fn sample_atlas_clamped(base: u32, tw: u32, th: u32, ix: i32, iy: i32) -> vec4<f32> {
    if (ix < 0 || iy < 0 || ix >= i32(tw) || iy >= i32(th)) {
        return vec4<f32>(0.0);
    }
    let idx = base + u32(iy) * tw + u32(ix);
    return unpack_rgba8(sprite_atlas[idx]);
}

@compute @workgroup_size(16, 16, 1)
fn composite_tiled(
    @builtin(workgroup_id) wg_id: vec3<u32>,
    @builtin(local_invocation_id) lid: vec3<u32>,
) {
    let active_tx = batch_p.tile_origin.z;
    let active_ty = batch_p.tile_origin.w;
    if (wg_id.x >= active_tx || wg_id.y >= active_ty) {
        return;
    }
    let tx = batch_p.tile_origin.x + wg_id.x;
    let ty = batch_p.tile_origin.y + wg_id.y;
    let x = tx * 16u + lid.x;
    let y = ty * 16u + lid.y;
    let w = batch_p.dims.x;
    let h = batch_p.dims.y;
    if (x >= w || y >= h) {
        return;
    }

    let range_off = batch_p.dims.z;
    let range = tile_ranges[range_off + wg_id.y * active_tx + wg_id.x];
    let count = range.y;
    if (count == 0u) {
        return;
    }

    let pix_idx = y * w + x;
    var dst = ui_fb[pix_idx];
    let fx = f32(x);
    let fy = f32(y);
    let p_center = vec2<f32>(fx + 0.5, fy + 0.5);
    let p_int = vec2<f32>(fx, fy);

    let end = range.x + count;
    for (var i = range.x; i < end; i = i + 1u) {
        let pr = prims[tile_indices[i]];
        let m0 = pr.info.x;
        let kind = m0 & 0xFFFFu;
        let blend = (m0 >> 16u) & 0xFFu;
        let flags = (m0 >> 24u) & 0xFFu;

        if (kind == KIND_RECT) {
            // Fast AABB reject
            if (fx + 1.0 < pr.p0.x || fx > pr.p0.x + pr.p0.z || fy + 1.0 < pr.p0.y || fy > pr.p0.y + pr.p0.w) {
                continue;
            }
            let half_sz = vec2<f32>(pr.p0.z * 0.5, pr.p0.w * 0.5);
            let center = pr.p0.xy + half_sz;
            let r = min(max(pr.p1.x, 0.0), min(half_sz.x, half_sz.y));
            let q = abs(p_center - center) - (half_sz - vec2<f32>(r, r));
            let sdf = length(max(q, vec2<f32>(0.0))) + min(max(q.x, q.y), 0.0) - r;
            let cov = clamp(0.5 - sdf, 0.0, 1.0);
            if (cov > 0.0) {
                dst = blend_color(dst, pr.col.rgb, pr.col.a * cov, blend);
            }
        } else if (kind == KIND_CIRCLE) {
            let rad = pr.p0.z;
            let d = p_int - pr.p0.xy;
            if (abs(d.x) > rad + 1.0 || abs(d.y) > rad + 1.0) {
                continue;
            }
            let dist = length(d);
            let cov = clamp(rad + 0.5 - dist, 0.0, 1.0);
            if (cov > 0.0) {
                dst = blend_color(dst, pr.col.rgb, pr.col.a * cov, blend);
            }
        } else if (kind == KIND_VGLYPH) {
            if (fx < pr.p1.x || fx > pr.p1.z || fy < pr.p1.y || fy > pr.p1.w) {
                continue;
            }
            let sz = pr.p0.z;
            let is_lower = pr.p0.w > 0.5;
            let gw = sz * (168.0 / 256.0);
            let gh = select(sz, sz * (208.0 / 256.0), is_lower);
            let x_base = pr.p0.x;
            let y_base = pr.p0.y + select(0.0, sz * (44.0 / 256.0), is_lower);
            let inv12 = gw / 12.0;
            let inv15 = gh / 15.0;
            var best_d2 = 1e20;
            let s0 = pr.info.y;
            let sc = pr.info.z;
            for (var k = 0u; k < sc; k = k + 1u) {
                let packed = VFONT_SEGS[s0 + k];
                let a = vec2<f32>(
                    x_base + f32((packed >> 12u) & 15u) * inv12,
                    y_base + f32((packed >> 8u) & 15u) * inv15,
                );
                let b = vec2<f32>(
                    x_base + f32((packed >> 4u) & 15u) * inv12,
                    y_base + f32(packed & 15u) * inv15,
                );
                let d2 = seg_dist2(p_center, a, b);
                if (d2 < best_d2) {
                    best_d2 = d2;
                }
            }
            let rad = max(sz / 17.0, 176.0 / 256.0);
            let feather = 160.0 / 256.0;
            let outer = rad + feather;
            let inner = max(rad - feather, 0.0);
            if (best_d2 < outer * outer) {
                let dist = sqrt(best_d2);
                let cov = clamp((outer - dist) / max(outer - inner, 1e-4), 0.0, 1.0);
                if (cov > 0.0) {
                    dst = blend_color(dst, pr.col.rgb, pr.col.a * cov, blend);
                }
            }
        } else if (kind == KIND_GLOW) {
            let rad = pr.p0.z;
            let d = p_int - pr.p0.xy;
            let d2 = dot(d, d);
            let r2 = rad * rad;
            if (d2 < r2 && r2 > 0.0) {
                let cov = (r2 - d2) / r2;
                dst = blend_color(dst, pr.col.rgb, pr.col.a * cov, blend);
            }
        } else if (kind == KIND_RING) {
            let outer_r = pr.p0.z;
            let inner_r = pr.p0.w;
            let d = p_int - pr.p0.xy;
            if (abs(d.x) > outer_r + 1.0 || abs(d.y) > outer_r + 1.0) {
                continue;
            }
            let dist = length(d);
            let ocov = clamp(outer_r + 0.5 - dist, 0.0, 1.0);
            let icov = select(1.0, clamp(dist - (inner_r - 0.5), 0.0, 1.0), inner_r > 0.0);
            let cov = ocov * icov;
            if (cov > 0.0) {
                dst = blend_color(dst, pr.col.rgb, pr.col.a * cov, blend);
            }
        } else if (kind == KIND_LINE) {
            let thick = max(pr.p1.x, 1.0);
            let d2 = seg_dist2(p_center, pr.p0.xy, pr.p0.zw);
            let half_t = thick * 0.5;
            let outer = half_t + 0.5;
            if (d2 < outer * outer) {
                let cov = clamp(outer - sqrt(d2), 0.0, 1.0);
                if (cov > 0.0) {
                    dst = blend_color(dst, pr.col.rgb, pr.col.a * cov, blend);
                }
            }
        } else if (kind == KIND_SPRITE) {
            let dp = p_center - pr.p0.xy;
            let cos_a = pr.p1.x;
            let sin_a = pr.p1.y;
            // Inverse rotate pixel offset into sprite local space
            let lx = dp.x * cos_a + dp.y * sin_a;
            let ly = -dp.x * sin_a + dp.y * cos_a;
            let tw = pr.info.z;
            let th = pr.info.w;
            let ftw = f32(tw);
            let fth = f32(th);
            let u = lx * pr.p0.z + ftw * 0.5;
            let v = ly * pr.p0.w + fth * 0.5;
            if (u >= 0.0 && u < ftw && v >= 0.0 && v < fth) {
                var mask_cov = 1.0;
                if ((flags & 1u) != 0u) {
                    // Circle mask
                    let nu = (u / ftw) * 2.0 - 1.0;
                    let nv = (v / fth) * 2.0 - 1.0;
                    let mr = length(vec2<f32>(nu, nv));
                    let edge = 2.0 / max(min(ftw, fth), 1.0);
                    mask_cov = clamp((1.0 - mr) / edge + 0.5, 0.0, 1.0);
                } else if ((flags & 2u) != 0u) {
                    // Rounded rect mask (12% corner radius)
                    let hs = vec2<f32>(ftw * 0.5, fth * 0.5);
                    let rr = min(ftw, fth) * 0.14;
                    let q = abs(vec2<f32>(u, v) - hs) - (hs - vec2<f32>(rr, rr));
                    let sdf = length(max(q, vec2<f32>(0.0))) + min(max(q.x, q.y), 0.0) - rr;
                    mask_cov = clamp(0.5 - sdf, 0.0, 1.0);
                }
                if (mask_cov > 0.0) {
                    var sampled: vec4<f32>;
                    if ((flags & 4u) != 0u) {
                        // Nearest sampling
                        sampled = sample_atlas_clamped(pr.info.y, tw, th, i32(floor(u)), i32(floor(v)));
                    } else {
                        // Premultiplied bilinear interpolation
                        let sf = vec2<f32>(u - 0.5, v - 0.5);
                        let ix0 = i32(floor(sf.x));
                        let iy0 = i32(floor(sf.y));
                        let fxs = sf.x - f32(ix0);
                        let fys = sf.y - f32(iy0);
                        let c00 = sample_atlas_clamped(pr.info.y, tw, th, ix0, iy0);
                        let c10 = sample_atlas_clamped(pr.info.y, tw, th, ix0 + 1, iy0);
                        let c01 = sample_atlas_clamped(pr.info.y, tw, th, ix0, iy0 + 1);
                        let c11 = sample_atlas_clamped(pr.info.y, tw, th, ix0 + 1, iy0 + 1);
                        let p00 = vec4<f32>(c00.rgb * c00.a, c00.a);
                        let p10 = vec4<f32>(c10.rgb * c10.a, c10.a);
                        let p01 = vec4<f32>(c01.rgb * c01.a, c01.a);
                        let p11 = vec4<f32>(c11.rgb * c11.a, c11.a);
                        let pm = mix(mix(p00, p10, fxs), mix(p01, p11, fxs), fys);
                        if (pm.a > 1e-4) {
                            sampled = vec4<f32>(pm.rgb / pm.a, pm.a);
                        } else {
                            sampled = vec4<f32>(0.0);
                        }
                    }
                    let sa = sampled.a * pr.col.a * mask_cov;
                    if (sa > 0.0) {
                        dst = blend_color(dst, sampled.rgb * pr.col.rgb, sa, blend);
                    }
                }
            }
        } else if (kind == KIND_BG) {
            let mode = pr.info.y;
            var c = pr.col;
            if (mode != 0u) {
                let t = eval_gradient_t(x, y, w, h, mode);
                c = mix(pr.col, pr.p1, clamp(t, 0.0, 1.0));
            }
            dst = blend_color(dst, c.rgb, c.a, blend);
        } else if (kind == KIND_STAR) {
            let outer_r = pr.p0.z;
            let inner_r = pr.p0.w;
            let d = p_int - pr.p0.xy;
            if (abs(d.x) > outer_r + 1.0 || abs(d.y) > outer_r + 1.0) {
                continue;
            }
            let dist = length(d);
            let pts = max(pr.p1.x, 3.0);
            let ang0 = pr.p1.y;
            let sector = TWO_PI / pts;
            let half_sec = sector * 0.5;
            var a = atan2(d.y, d.x) - ang0;
            a = a - floor(a / sector) * sector;
            let delta = abs(a - half_sec);
            // Polar edge interpolation between outer_r at 0 and inner_r at half_sec
            let v0 = vec2<f32>(outer_r, 0.0);
            let v1 = vec2<f32>(inner_r * cos(half_sec), inner_r * sin(half_sec));
            let ep = vec2<f32>(dist * cos(delta), dist * sin(delta));
            let edge = v1 - v0;
            let cross_v = (ep.x - v0.x) * edge.y - (ep.y - v0.y) * edge.x;
            let signed_d = cross_v / max(length(edge), 1e-5);
            let cov = clamp(0.5 - signed_d, 0.0, 1.0);
            if (cov > 0.0) {
                dst = blend_color(dst, pr.col.rgb, pr.col.a * cov, blend);
            }
        }
    }

    ui_fb[pix_idx] = dst;
}

// ---------------------------------------------------------------------------
// 3) ROI-Bounded Separable Gaussian Backdrop Blur
// ---------------------------------------------------------------------------

struct UiRoiBlurParams {
    dims: vec4<u32>, // w, h, dir (0=H, 1=V), radius (1..32)
    roi: vec4<u32>,  // x0, y0, x1, y1
    weights: array<f32, 65>, // center weight at [rad], symmetric weights at [rad + i]
    pad0: f32,
    pad1: f32,
    pad2: f32,
};

@group(0) @binding(0) var<storage, read> blur_p: UiRoiBlurParams;
@group(0) @binding(1) var<storage, read> blur_in: array<vec4<f32>>;
@group(0) @binding(2) var<storage, read_write> blur_out: array<vec4<f32>>;

@compute @workgroup_size(16, 16, 1)
fn roi_blur(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = blur_p.dims.x;
    let h = blur_p.dims.y;
    let x0 = blur_p.roi.x;
    let y0 = blur_p.roi.y;
    let x1 = blur_p.roi.z;
    let y1 = blur_p.roi.w;
    let x = x0 + gid.x;
    let y = y0 + gid.y;
    if (x >= x1 || y >= y1 || x >= w || y >= h) {
        return;
    }
    let dir = blur_p.dims.z;
    let rad_u = blur_p.dims.w & 0xFFFFu;
    let stride = i32(max(blur_p.dims.w >> 16u, 1u));
    let rad = i32(rad_u);
    let idx_center = y * w + x;
    var acc = blur_in[idx_center] * blur_p.weights[rad_u];

    if (dir == 0u) {
        let row = y * w;
        let ix = i32(x);
        let min_x = i32(x0);
        let max_x = i32(x1) - 1;
        for (var i = 1; i <= rad; i = i + 1) {
            let wt = blur_p.weights[rad_u + u32(i)];
            let off = i * stride;
            let sx0 = u32(clamp(ix - off, min_x, max_x));
            let sx1 = u32(clamp(ix + off, min_x, max_x));
            acc = acc + (blur_in[row + sx0] + blur_in[row + sx1]) * wt;
        }
    } else {
        let iy = i32(y);
        let min_y = i32(y0);
        let max_y = i32(y1) - 1;
        for (var i = 1; i <= rad; i = i + 1) {
            let wt = blur_p.weights[rad_u + u32(i)];
            let off = i * stride;
            let sy0 = u32(clamp(iy - off, min_y, max_y));
            let sy1 = u32(clamp(iy + off, min_y, max_y));
            acc = acc + (blur_in[sy0 * w + x] + blur_in[sy1 * w + x]) * wt;
        }
    }
    blur_out[idx_center] = acc;
}

// ---------------------------------------------------------------------------
// 4) Final Optional Grain + RGBA8 Pack
// ---------------------------------------------------------------------------

struct PackParams {
    dims: vec4<u32>,  // w, h, frame_seed, 0
    extra: vec4<f32>, // grain_strength, 0, 0, 0
};

@group(0) @binding(0) var<uniform> pack_p: PackParams;
@group(0) @binding(1) var<storage, read> pack_in: array<vec4<f32>>;
@group(0) @binding(2) var<storage, read_write> pack_out: array<u32>;

fn hash_u32(n: u32) -> u32 {
    var z = n + 0x9E3779B9u;
    z = (z ^ (z >> 16u)) * 0x85EBCA6Bu;
    z = (z ^ (z >> 13u)) * 0xC2B2AE35u;
    return z ^ (z >> 16u);
}

@compute @workgroup_size(16, 16, 1)
fn pack_rgba8(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = pack_p.dims.x;
    let h = pack_p.dims.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    let idx = gid.y * w + gid.x;
    var c = pack_in[idx];
    let grain = pack_p.extra.x;
    if (grain > 0.0) {
        let hval = hash_u32(idx * 747796405u + pack_p.dims.z * 2891336453u + 17u);
        let d = ((f32(hval & 255u) / 255.0) * 2.0 - 1.0) * (grain / 255.0);
        c = vec4<f32>(c.rgb + vec3<f32>(d), c.a);
    }
    let r = u32(clamp(c.r, 0.0, 1.0) * 255.0 + 0.5);
    let g = u32(clamp(c.g, 0.0, 1.0) * 255.0 + 0.5);
    let b = u32(clamp(c.b, 0.0, 1.0) * 255.0 + 0.5);
    let a = u32(clamp(c.a, 0.0, 1.0) * 255.0 + 0.5);
    pack_out[idx] = r | (g << 8u) | (b << 16u) | (a << 24u);
}
