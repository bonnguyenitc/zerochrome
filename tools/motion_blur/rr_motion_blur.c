/*
 * rr_motion_blur.c — Native AVX2+FMA Cinema Shutter-Angle Motion Blur Kernel
 *
 * Implements:
 *   1. Exact IEC 61966-2-1 sRGB <-> Linear-Light Float LUTs (0-error roundtrip)
 *   2. AVX2+FMA cache-tiled linear-light temporal shutter accumulation
 *      (box rotary shutter, tent/Bartlett, and cosine/Hann shutter filters)
 *   3. Optical-flow-aware bidirectional directional velocity blur fallback
 *      (16x16 macroblock motion estimation + linear-light trajectory gather)
 *
 * Build:
 *   gcc -O3 -mavx2 -mfma -shared -fPIC -Wall -Wextra -o librr_motion_blur.so rr_motion_blur.c -lm
 */

#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#if defined(__AVX2__)
#include <immintrin.h>
#endif

#define RR_MB_LIN_LUT_BITS 16
#define RR_MB_LIN_LUT_SIZE (1 << RR_MB_LIN_LUT_BITS)
#define RR_MB_LIN_LUT_MAX  (RR_MB_LIN_LUT_SIZE - 1)
#define RR_MB_TILE_BYTES   4096

static float   g_srgb_to_lin[256];
static uint8_t g_lin_to_srgb[RR_MB_LIN_LUT_SIZE];
static int     g_luts_ready = 0;

static void rr_mb_init_luts(void) {
    if (g_luts_ready) {
        return;
    }
    /* Exact IEC 61966-2-1 sRGB -> Linear */
    for (int i = 0; i < 256; ++i) {
        double u = (double)i / 255.0;
        double lin;
        if (u <= 0.04045) {
            lin = u / 12.92;
        } else {
            lin = pow((u + 0.055) / 1.055, 2.4);
        }
        g_srgb_to_lin[i] = (float)lin;
    }
    /* Exact IEC 61966-2-1 Linear -> sRGB (16-bit indexed, 0-error 8-bit roundtrip) */
    for (int i = 0; i < RR_MB_LIN_LUT_SIZE; ++i) {
        double lin = (double)i / (double)RR_MB_LIN_LUT_MAX;
        double s;
        if (lin <= 0.0031308) {
            s = lin * 12.92;
        } else {
            s = 1.055 * pow(lin, 1.0 / 2.4) - 0.055;
        }
        int q = (int)floor(s * 255.0 + 0.5);
        if (q < 0) q = 0;
        if (q > 255) q = 255;
        g_lin_to_srgb[i] = (uint8_t)q;
    }
    g_luts_ready = 1;
}

__attribute__((constructor))
static void rr_mb_ctor(void) {
    rr_mb_init_luts();
}

const char* rr_mb_version(void) {
#if defined(__AVX2__) && defined(__FMA__)
    return "rr-motion-blur/1.0 (avx2-fma linear-srgb)";
#elif defined(__AVX2__)
    return "rr-motion-blur/1.0 (avx2 linear-srgb)";
#else
    return "rr-motion-blur/1.0 (scalar linear-srgb)";
#endif
}

int rr_mb_has_avx2(void) {
#if defined(__AVX2__)
    return 1;
#else
    return 0;
#endif
}

float rr_mb_srgb_to_linear_u8(uint8_t v) {
    rr_mb_init_luts();
    return g_srgb_to_lin[v];
}

uint8_t rr_mb_linear_to_srgb_u8(float lin) {
    rr_mb_init_luts();
    if (lin <= 0.0f) return 0;
    if (lin >= 1.0f) return 255;
    int idx = (int)(lin * (float)RR_MB_LIN_LUT_MAX + 0.5f);
    if (idx < 0) idx = 0;
    if (idx > RR_MB_LIN_LUT_MAX) idx = RR_MB_LIN_LUT_MAX;
    return g_lin_to_srgb[idx];
}

/*
 * filter_mode:
 *   0 = box (uniform mechanical rotary shutter — physically exact film camera)
 *   1 = tent / Bartlett (linear triangle peaking at shutter center)
 *   2 = cosine / Hann (smooth cinema soft-shutter falloff)
 */
int rr_mb_compute_shutter_weights(int num_samples, int filter_mode, float* out_weights) {
    if (num_samples <= 0 || !out_weights) {
        return -1;
    }
    if (num_samples == 1) {
        out_weights[0] = 1.0f;
        return 0;
    }
    double sum = 0.0;
    for (int i = 0; i < num_samples; ++i) {
        /* Midpoint-centered normalized coordinate u in (-1, +1) */
        double u = (((double)i + 0.5) / (double)num_samples) * 2.0 - 1.0;
        double w;
        if (filter_mode == 1) {
            /* Tent / Bartlett */
            w = 1.0 - fabs(u);
            if (w < 1e-6) w = 1e-6;
        } else if (filter_mode == 2) {
            /* Raised cosine / Hann */
            w = 0.5 * (1.0 + cos(3.14159265358979323846 * u));
            if (w < 1e-6) w = 1e-6;
        } else {
            /* Box (uniform rotary shutter) */
            w = 1.0;
        }
        out_weights[i] = (float)w;
        sum += w;
    }
    float inv = (sum > 0.0) ? (float)(1.0 / sum) : (1.0f / (float)num_samples);
    for (int i = 0; i < num_samples; ++i) {
        out_weights[i] *= inv;
    }
    return 0;
}

/*
 * Core linear-light temporal accumulation over `num_samples` RGB24 buffers.
 * Uses an L1-resident aligned tile buffer + AVX2 FMA vectorization.
 */
int rr_mb_accumulate_linear(
    const uint8_t* const* frames,
    const float* weights,
    int num_samples,
    size_t num_bytes,
    uint8_t* out_rgb
) {
    if (!frames || !out_rgb || num_samples <= 0) {
        return -1;
    }
    rr_mb_init_luts();

    if (num_bytes == 0) {
        return 0;
    }
    if (num_samples == 1) {
        if (!frames[0]) return -2;
        memcpy(out_rgb, frames[0], num_bytes);
        return 0;
    }

    float local_w[64];
    float* wbuf = local_w;
    int alloc_w = 0;
    if (num_samples > 64) {
        wbuf = (float*)malloc((size_t)num_samples * sizeof(float));
        if (!wbuf) return -3;
        alloc_w = 1;
    }

    if (weights) {
        double s = 0.0;
        for (int k = 0; k < num_samples; ++k) {
            if (!frames[k]) {
                if (alloc_w) free(wbuf);
                return -2;
            }
            s += (double)weights[k];
        }
        if (s <= 0.0) {
            float eq = 1.0f / (float)num_samples;
            for (int k = 0; k < num_samples; ++k) wbuf[k] = eq;
        } else {
            float inv = (float)(1.0 / s);
            for (int k = 0; k < num_samples; ++k) wbuf[k] = weights[k] * inv;
        }
    } else {
        float eq = 1.0f / (float)num_samples;
        for (int k = 0; k < num_samples; ++k) {
            if (!frames[k]) {
                if (alloc_w) free(wbuf);
                return -2;
            }
            wbuf[k] = eq;
        }
    }

    float tile[RR_MB_TILE_BYTES] __attribute__((aligned(32)));
    const float* lut = g_srgb_to_lin;
    const uint8_t* inv_lut = g_lin_to_srgb;

#if defined(__AVX2__)
    const __m256 v_zero  = _mm256_setzero_ps();
    const __m256 v_one   = _mm256_set1_ps(1.0f);
    const __m256 v_scale = _mm256_set1_ps((float)RR_MB_LIN_LUT_MAX);
#endif

    for (size_t base = 0; base < num_bytes; base += RR_MB_TILE_BYTES) {
        size_t n = num_bytes - base;
        if (n > RR_MB_TILE_BYTES) n = RR_MB_TILE_BYTES;

        /* Sample 0: initialize tile */
        {
            const uint8_t* src = frames[0] + base;
            const float w0 = wbuf[0];
            size_t i = 0;
#if defined(__AVX2__)
            const __m256 vw = _mm256_set1_ps(w0);
            for (; i + 16 <= n; i += 16) {
                __m256 a = _mm256_set_ps(
                    lut[src[i + 7]], lut[src[i + 6]], lut[src[i + 5]], lut[src[i + 4]],
                    lut[src[i + 3]], lut[src[i + 2]], lut[src[i + 1]], lut[src[i + 0]]
                );
                __m256 b = _mm256_set_ps(
                    lut[src[i + 15]], lut[src[i + 14]], lut[src[i + 13]], lut[src[i + 12]],
                    lut[src[i + 11]], lut[src[i + 10]], lut[src[i + 9]],  lut[src[i + 8]]
                );
                _mm256_store_ps(tile + i,     _mm256_mul_ps(a, vw));
                _mm256_store_ps(tile + i + 8, _mm256_mul_ps(b, vw));
            }
            for (; i + 8 <= n; i += 8) {
                __m256 a = _mm256_set_ps(
                    lut[src[i + 7]], lut[src[i + 6]], lut[src[i + 5]], lut[src[i + 4]],
                    lut[src[i + 3]], lut[src[i + 2]], lut[src[i + 1]], lut[src[i + 0]]
                );
                _mm256_store_ps(tile + i, _mm256_mul_ps(a, vw));
            }
#endif
            for (; i < n; ++i) {
                tile[i] = lut[src[i]] * w0;
            }
        }

        /* Samples 1..S-1: FMA accumulate into tile */
        for (int k = 1; k < num_samples; ++k) {
            const uint8_t* src = frames[k] + base;
            const float wk = wbuf[k];
            size_t i = 0;
#if defined(__AVX2__)
            const __m256 vw = _mm256_set1_ps(wk);
            for (; i + 16 <= n; i += 16) {
                __m256 a = _mm256_set_ps(
                    lut[src[i + 7]], lut[src[i + 6]], lut[src[i + 5]], lut[src[i + 4]],
                    lut[src[i + 3]], lut[src[i + 2]], lut[src[i + 1]], lut[src[i + 0]]
                );
                __m256 b = _mm256_set_ps(
                    lut[src[i + 15]], lut[src[i + 14]], lut[src[i + 13]], lut[src[i + 12]],
                    lut[src[i + 11]], lut[src[i + 10]], lut[src[i + 9]],  lut[src[i + 8]]
                );
                __m256 acc0 = _mm256_load_ps(tile + i);
                __m256 acc1 = _mm256_load_ps(tile + i + 8);
#if defined(__FMA__)
                acc0 = _mm256_fmadd_ps(a, vw, acc0);
                acc1 = _mm256_fmadd_ps(b, vw, acc1);
#else
                acc0 = _mm256_add_ps(acc0, _mm256_mul_ps(a, vw));
                acc1 = _mm256_add_ps(acc1, _mm256_mul_ps(b, vw));
#endif
                _mm256_store_ps(tile + i,     acc0);
                _mm256_store_ps(tile + i + 8, acc1);
            }
            for (; i + 8 <= n; i += 8) {
                __m256 a = _mm256_set_ps(
                    lut[src[i + 7]], lut[src[i + 6]], lut[src[i + 5]], lut[src[i + 4]],
                    lut[src[i + 3]], lut[src[i + 2]], lut[src[i + 1]], lut[src[i + 0]]
                );
                __m256 acc0 = _mm256_load_ps(tile + i);
#if defined(__FMA__)
                acc0 = _mm256_fmadd_ps(a, vw, acc0);
#else
                acc0 = _mm256_add_ps(acc0, _mm256_mul_ps(a, vw));
#endif
                _mm256_store_ps(tile + i, acc0);
            }
#endif
            for (; i < n; ++i) {
                tile[i] += lut[src[i]] * wk;
            }
        }

        /* Convert accumulated linear tile back to sRGB uint8 */
        uint8_t* dst = out_rgb + base;
        size_t i = 0;
#if defined(__AVX2__)
        int32_t idx_buf[8] __attribute__((aligned(32)));
        for (; i + 8 <= n; i += 8) {
            __m256 v = _mm256_load_ps(tile + i);
            v = _mm256_min_ps(_mm256_max_ps(v, v_zero), v_one);
            __m256i vi = _mm256_cvtps_epi32(_mm256_mul_ps(v, v_scale));
            _mm256_store_si256((__m256i*)idx_buf, vi);
            dst[i + 0] = inv_lut[idx_buf[0]];
            dst[i + 1] = inv_lut[idx_buf[1]];
            dst[i + 2] = inv_lut[idx_buf[2]];
            dst[i + 3] = inv_lut[idx_buf[3]];
            dst[i + 4] = inv_lut[idx_buf[4]];
            dst[i + 5] = inv_lut[idx_buf[5]];
            dst[i + 6] = inv_lut[idx_buf[6]];
            dst[i + 7] = inv_lut[idx_buf[7]];
        }
#endif
        for (; i < n; ++i) {
            float v = tile[i];
            if (v <= 0.0f) {
                dst[i] = 0;
            } else if (v >= 1.0f) {
                dst[i] = 255;
            } else {
                int idx = (int)(v * (float)RR_MB_LIN_LUT_MAX + 0.5f);
                if (idx > RR_MB_LIN_LUT_MAX) idx = RR_MB_LIN_LUT_MAX;
                dst[i] = inv_lut[idx];
            }
        }
    }

    if (alloc_w) {
        free(wbuf);
    }
    return 0;
}

/*
 * Convenience entry point for a contiguous packed buffer of `num_samples`
 * RGB24 frames (total size = num_samples * frame_bytes).
 */
int rr_mb_accumulate_packed(
    const uint8_t* packed_frames,
    const float* weights,
    int num_samples,
    size_t frame_bytes,
    uint8_t* out_rgb
) {
    if (!packed_frames || !out_rgb || num_samples <= 0) {
        return -1;
    }
    const uint8_t* stack_ptrs[64];
    const uint8_t** ptrs = stack_ptrs;
    int alloc_p = 0;
    if (num_samples > 64) {
        ptrs = (const uint8_t**)malloc((size_t)num_samples * sizeof(uint8_t*));
        if (!ptrs) return -3;
        alloc_p = 1;
    }
    for (int k = 0; k < num_samples; ++k) {
        ptrs[k] = packed_frames + (size_t)k * frame_bytes;
    }
    int rc = rr_mb_accumulate_linear(ptrs, weights, num_samples, frame_bytes, out_rgb);
    if (alloc_p) free(ptrs);
    return rc;
}

/* -------------------------------------------------------------------------
 * Optical-flow-aware directional velocity blur (macroblock motion estimator
 * + linear-light bilinear trajectory sampling).
 * Useful as a post-process fallback when temporal sub-frame oversampling is
 * not applicable (e.g. pre-rendered video or opaque JSON frames).
 * ------------------------------------------------------------------------- */

static inline uint8_t rgb_luma(const uint8_t* p) {
    return (uint8_t)(((int)p[0] * 77 + (int)p[1] * 150 + (int)p[2] * 29) >> 8);
}

static void build_luma(const uint8_t* rgb, uint8_t* luma, int w, int h) {
    size_t total = (size_t)w * (size_t)h;
    for (size_t i = 0; i < total; ++i) {
        luma[i] = rgb_luma(rgb + i * 3);
    }
}

static int block_sad(
    const uint8_t* a,
    const uint8_t* b,
    int w,
    int h,
    int bx,
    int by,
    int dx,
    int dy,
    int bsize
) {
    int sad = 0;
    for (int y = 0; y < bsize; y += 2) {
        int ay = by + y;
        int by2 = ay + dy;
        if (ay >= h) break;
        if (by2 < 0) by2 = 0;
        if (by2 >= h) by2 = h - 1;
        const uint8_t* ra = a + (size_t)ay * (size_t)w;
        const uint8_t* rb = b + (size_t)by2 * (size_t)w;
        for (int x = 0; x < bsize; x += 2) {
            int ax = bx + x;
            int bx2 = ax + dx;
            if (ax >= w) break;
            if (bx2 < 0) bx2 = 0;
            if (bx2 >= w) bx2 = w - 1;
            int d = (int)ra[ax] - (int)rb[bx2];
            sad += (d < 0) ? -d : d;
        }
    }
    return sad;
}

static void estimate_block_mv(
    const uint8_t* cur,
    const uint8_t* ref,
    int w,
    int h,
    int bx,
    int by,
    int bsize,
    float* out_dx,
    float* out_dy
) {
    int best_dx = 0, best_dy = 0;
    int best_sad = block_sad(cur, ref, w, h, bx, by, 0, 0, bsize);
    /* Bias slightly toward zero motion to avoid noise drift on flat regions */
    int zero_sad = best_sad;
    int steps[4] = {16, 8, 4, 2};
    for (int si = 0; si < 4; ++si) {
        int step = steps[si];
        int cdx = best_dx;
        int cdy = best_dy;
        for (int oy = -1; oy <= 1; ++oy) {
            for (int ox = -1; ox <= 1; ++ox) {
                if (ox == 0 && oy == 0) continue;
                int ndx = cdx + ox * step;
                int ndy = cdy + oy * step;
                if (ndx < -32 || ndx > 32 || ndy < -32 || ndy > 32) continue;
                int s = block_sad(cur, ref, w, h, bx, by, ndx, ndy, bsize);
                if (s + 32 < best_sad) {
                    best_sad = s;
                    best_dx = ndx;
                    best_dy = ndy;
                }
            }
        }
    }
    if (zero_sad - best_sad < 96) {
        best_dx = 0;
        best_dy = 0;
    }
    *out_dx = (float)best_dx;
    *out_dy = (float)best_dy;
}

static inline void sample_linear_bilinear(
    const uint8_t* rgb,
    int w,
    int h,
    float fx,
    float fy,
    float* lr,
    float* lg,
    float* lb
) {
    if (fx < 0.0f) fx = 0.0f;
    if (fy < 0.0f) fy = 0.0f;
    if (fx > (float)(w - 1)) fx = (float)(w - 1);
    if (fy > (float)(h - 1)) fy = (float)(h - 1);
    int x0 = (int)fx;
    int y0 = (int)fy;
    int x1 = (x0 + 1 < w) ? (x0 + 1) : x0;
    int y1 = (y0 + 1 < h) ? (y0 + 1) : y0;
    float tx = fx - (float)x0;
    float ty = fy - (float)y0;
    float w00 = (1.0f - tx) * (1.0f - ty);
    float w10 = tx * (1.0f - ty);
    float w01 = (1.0f - tx) * ty;
    float w11 = tx * ty;

    const uint8_t* p00 = rgb + ((size_t)y0 * (size_t)w + (size_t)x0) * 3;
    const uint8_t* p10 = rgb + ((size_t)y0 * (size_t)w + (size_t)x1) * 3;
    const uint8_t* p01 = rgb + ((size_t)y1 * (size_t)w + (size_t)x0) * 3;
    const uint8_t* p11 = rgb + ((size_t)y1 * (size_t)w + (size_t)x1) * 3;

    const float* lut = g_srgb_to_lin;
    *lr = w00 * lut[p00[0]] + w10 * lut[p10[0]] + w01 * lut[p01[0]] + w11 * lut[p11[0]];
    *lg = w00 * lut[p00[1]] + w10 * lut[p10[1]] + w01 * lut[p01[1]] + w11 * lut[p11[1]];
    *lb = w00 * lut[p00[2]] + w10 * lut[p10[2]] + w01 * lut[p01[2]] + w11 * lut[p11[2]];
}

int rr_mb_flow_blur_rgb24(
    const uint8_t* prev_rgb,
    const uint8_t* curr_rgb,
    const uint8_t* next_rgb,
    int width,
    int height,
    float shutter_angle_deg,
    int num_samples,
    uint8_t* out_rgb
) {
    if (!curr_rgb || !out_rgb || width <= 0 || height <= 0) {
        return -1;
    }
    rr_mb_init_luts();
    size_t frame_bytes = (size_t)width * (size_t)height * 3;
    if (shutter_angle_deg <= 0.0f || num_samples <= 1 || (!prev_rgb && !next_rgb)) {
        memcpy(out_rgb, curr_rgb, frame_bytes);
        return 0;
    }
    if (shutter_angle_deg > 360.0f) shutter_angle_deg = 360.0f;
    if (num_samples > 32) num_samples = 32;

    const int bsize = 16;
    const int gw = (width + bsize - 1) / bsize;
    const int gh = (height + bsize - 1) / bsize;
    size_t npix = (size_t)width * (size_t)height;

    uint8_t* l_cur  = (uint8_t*)malloc(npix);
    uint8_t* l_prev = prev_rgb ? (uint8_t*)malloc(npix) : NULL;
    uint8_t* l_next = next_rgb ? (uint8_t*)malloc(npix) : NULL;
    float* mvx = (float*)calloc((size_t)gw * (size_t)gh, sizeof(float));
    float* mvy = (float*)calloc((size_t)gw * (size_t)gh, sizeof(float));
    float* smvx = (float*)calloc((size_t)gw * (size_t)gh, sizeof(float));
    float* smvy = (float*)calloc((size_t)gw * (size_t)gh, sizeof(float));

    if (!l_cur || (prev_rgb && !l_prev) || (next_rgb && !l_next) || !mvx || !mvy || !smvx || !smvy) {
        free(l_cur); free(l_prev); free(l_next);
        free(mvx); free(mvy); free(smvx); free(smvy);
        return -3;
    }

    build_luma(curr_rgb, l_cur, width, height);
    if (l_prev) build_luma(prev_rgb, l_prev, width, height);
    if (l_next) build_luma(next_rgb, l_next, width, height);

    /* Estimate bidirectional velocity per 16x16 macroblock */
    for (int gy = 0; gy < gh; ++gy) {
        int by = gy * bsize;
        for (int gx = 0; gx < gw; ++gx) {
            int bx = gx * bsize;
            float vx = 0.0f, vy = 0.0f;
            int cnt = 0;
            if (l_next) {
                float fx, fy;
                estimate_block_mv(l_cur, l_next, width, height, bx, by, bsize, &fx, &fy);
                vx += fx; vy += fy; cnt++;
            }
            if (l_prev) {
                float px, py;
                estimate_block_mv(l_cur, l_prev, width, height, bx, by, bsize, &px, &py);
                vx -= px; vy -= py; cnt++;
            }
            if (cnt > 0) {
                vx /= (float)cnt;
                vy /= (float)cnt;
            }
            mvx[(size_t)gy * (size_t)gw + (size_t)gx] = vx;
            mvy[(size_t)gy * (size_t)gw + (size_t)gx] = vy;
        }
    }

    /* 3x3 box smooth on macroblock velocity field for continuous blur */
    for (int gy = 0; gy < gh; ++gy) {
        for (int gx = 0; gx < gw; ++gx) {
            float sx = 0.0f, sy = 0.0f;
            int c = 0;
            for (int oy = -1; oy <= 1; ++oy) {
                int ny = gy + oy;
                if (ny < 0 || ny >= gh) continue;
                for (int ox = -1; ox <= 1; ++ox) {
                    int nx = gx + ox;
                    if (nx < 0 || nx >= gw) continue;
                    int wgt = (ox == 0 && oy == 0) ? 4 : 1;
                    sx += mvx[(size_t)ny * (size_t)gw + (size_t)nx] * (float)wgt;
                    sy += mvy[(size_t)ny * (size_t)gw + (size_t)nx] * (float)wgt;
                    c += wgt;
                }
            }
            smvx[(size_t)gy * (size_t)gw + (size_t)gx] = sx / (float)c;
            smvy[(size_t)gy * (size_t)gw + (size_t)gx] = sy / (float)c;
        }
    }

    const float half_shutter = (shutter_angle_deg / 360.0f) * 0.5f;
    const float inv_s = 1.0f / (float)num_samples;

    for (int y = 0; y < height; ++y) {
        int gy = y / bsize;
        for (int x = 0; x < width; ++x) {
            int gx = x / bsize;
            float vx = smvx[(size_t)gy * (size_t)gw + (size_t)gx];
            float vy = smvy[(size_t)gy * (size_t)gw + (size_t)gx];
            uint8_t* dst = out_rgb + ((size_t)y * (size_t)width + (size_t)x) * 3;
            if (vx * vx + vy * vy < 0.25f) {
                const uint8_t* src = curr_rgb + ((size_t)y * (size_t)width + (size_t)x) * 3;
                dst[0] = src[0];
                dst[1] = src[1];
                dst[2] = src[2];
                continue;
            }
            float ar = 0.0f, ag = 0.0f, ab = 0.0f;
            for (int k = 0; k < num_samples; ++k) {
                float u = (((float)k + 0.5f) * inv_s - 0.5f) * 2.0f * half_shutter;
                float lr, lg, lb;
                sample_linear_bilinear(
                    curr_rgb, width, height,
                    (float)x + vx * u, (float)y + vy * u,
                    &lr, &lg, &lb
                );
                ar += lr;
                ag += lg;
                ab += lb;
            }
            dst[0] = rr_mb_linear_to_srgb_u8(ar * inv_s);
            dst[1] = rr_mb_linear_to_srgb_u8(ag * inv_s);
            dst[2] = rr_mb_linear_to_srgb_u8(ab * inv_s);
        }
    }

    free(l_cur); free(l_prev); free(l_next);
    free(mvx); free(mvy); free(smvx); free(smvy);
    return 0;
}
