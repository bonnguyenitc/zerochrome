/*
 * skia_raster.c - CPU scanline AA rasterizer + separable Gaussian blur.
 * Compiled into librr_skia.so alongside sksl_vm.c.
 *
 * Exports:
 *   int rr_rasterize_mask(int w, int h, const float* pts, int n_pts,
 *                         const int* cstarts, int n_contours,
 *                         int fill_rule, int ss, uint8_t* out_mask);
 *       fill_rule: 0 = nonzero/winding, 1 = even-odd
 *       ss: vertical sub-scanlines (e.g. 4 or 8); coverage accumulated into
 *           float then quantized to uint8. out_mask must hold w*h bytes.
 *
 *   void rr_blur_f32(const float* src, float* dst, int w, int h,
 *                    int channels, float sigma_x, float sigma_y);
 *       separable Gaussian, clamp-to-edge, radius = ceil(3*sigma) capped at 64.
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

typedef struct { float x; int dir; } Cross;

static int cross_cmp(const void* pa, const void* pb) {
    const Cross* a = (const Cross*)pa;
    const Cross* b = (const Cross*)pb;
    if (a->x < b->x) return -1;
    if (a->x > b->x) return 1;
    /* same x: negative dir first so opposite-direction coincident edges cancel cleanly */
    if (a->dir < b->dir) return -1;
    if (a->dir > b->dir) return 1;
    return 0;
}

static inline float clampf_local(float v, float lo, float hi) {
    if (!(v >= lo)) return lo; /* also maps NaN -> lo */
    if (v > hi) return hi;
    return v;
}

static void add_span(float* acc, int row, int w, float x0, float x1, float weight) {
    if (!(x1 > x0)) return;
    if (x0 < 0.0f) x0 = 0.0f;
    if (x1 > (float)w) x1 = (float)w;
    if (!(x1 > x0)) return;
    int px0 = (int)floorf(x0);
    if (px0 < 0) px0 = 0;
    int px1 = (int)ceilf(x1);
    if (px1 > w) px1 = w;
    float* rowp = acc + (size_t)row * (size_t)w;
    for (int px = px0; px < px1; px++) {
        float lo = x0 > (float)px ? x0 : (float)px;
        float hi = x1 < (float)(px + 1) ? x1 : (float)(px + 1);
        if (hi > lo) rowp[px] += weight * (hi - lo);
    }
}

int rr_rasterize_mask(int w, int h, const float* pts, int n_pts,
                      const int* cstarts, int n_contours,
                      int fill_rule, int ss, uint8_t* out_mask) {
    if (w <= 0 || h <= 0 || !out_mask) return -1;
    size_t npix = (size_t)w * (size_t)h;
    if (ss < 1) ss = 1;
    if (ss > 16) ss = 16;
    float* acc = (float*)calloc(npix, sizeof(float));
    if (!acc) return -2;
    if (!pts || !cstarts || n_contours <= 0 || n_pts < 3) {
        memset(out_mask, 0, npix);
        free(acc);
        return 0;
    }
    /* count edges & bbox */
    int nedges = 0;
    float miny = 1e30f, maxy = -1e30f;
    for (int c = 0; c < n_contours; c++) {
        int s = cstarts[c], e = cstarts[c + 1];
        int len = e - s;
        if (len < 3) continue;
        nedges += len;
        for (int i = s; i < e; i++) {
            float y = pts[2 * i + 1];
            if (!isfinite(y)) continue;
            if (y < miny) miny = y;
            if (y > maxy) maxy = y;
        }
    }
    if (nedges == 0 || maxy < 0.0f || miny > (float)h) {
        memset(out_mask, 0, npix);
        free(acc);
        return 0;
    }
    Cross* cross = (Cross*)malloc(sizeof(Cross) * (size_t)nedges);
    if (!cross) { free(acc); return -2; }
    int y0 = (int)floorf(miny);
    if (y0 < 0) y0 = 0;
    int y1 = (int)ceilf(maxy);
    if (y1 > h - 1) y1 = h - 1;
    float weight = 1.0f / (float)ss;
    for (int y = y0; y <= y1; y++) {
        for (int s = 0; s < ss; s++) {
            float ys = (float)y + ((float)s + 0.5f) / (float)ss;
            int nc = 0;
            for (int c = 0; c < n_contours; c++) {
                int cs = cstarts[c], ce = cstarts[c + 1];
                int len = ce - cs;
                if (len < 3) continue;
                for (int i = 0; i < len; i++) {
                    int ia = cs + i;
                    int ib = cs + ((i + 1) % len);
                    float x0 = pts[2 * ia], ya = pts[2 * ia + 1];
                    float x1 = pts[2 * ib], yb = pts[2 * ib + 1];
                    if (!isfinite(x0) || !isfinite(ya) || !isfinite(x1) || !isfinite(yb)) continue;
                    if ((ya <= ys && yb > ys) || (yb <= ys && ya > ys)) {
                        float t = (ys - ya) / (yb - ya);
                        float x = x0 + t * (x1 - x0);
                        if (!isfinite(x)) continue;
                        if (x < -1e6f) x = -1e6f;
                        if (x > 1e6f) x = 1e6f;
                        cross[nc].x = x;
                        cross[nc].dir = (yb > ya) ? 1 : -1;
                        nc++;
                    }
                }
            }
            if (nc < 2) continue;
            qsort(cross, (size_t)nc, sizeof(Cross), cross_cmp);
            if (fill_rule == 1) {
                for (int i = 0; i + 1 < nc; i += 2) {
                    add_span(acc, y, w, cross[i].x, cross[i + 1].x, weight);
                }
            } else {
                int wind = 0;
                float span_start = 0.0f;
                int inside = 0;
                for (int i = 0; i < nc; i++) {
                    int prev = (wind != 0);
                    wind += cross[i].dir;
                    int now = (wind != 0);
                    if (!prev && now) {
                        span_start = cross[i].x;
                        inside = 1;
                    } else if (prev && !now) {
                        add_span(acc, y, w, span_start, cross[i].x, weight);
                        inside = 0;
                    }
                }
                (void)inside;
            }
        }
    }
    free(cross);
    for (size_t i = 0; i < npix; i++) {
        float v = acc[i];
        if (!(v > 0.0f)) v = 0.0f;
        if (v > 1.0f) v = 1.0f;
        out_mask[i] = (uint8_t)(v * 255.0f + 0.5f);
    }
    free(acc);
    return 0;
}

/* ---------------- separable Gaussian blur (float channels, clamp edges) ---------------- */

static int build_kernel(float sigma, float* kernel, int* out_radius) {
    int radius = (int)ceilf(sigma * 3.0f);
    if (radius < 1) radius = 1;
    if (radius > 64) radius = 64;
    double sum = 0.0;
    double inv2s2 = 1.0 / (2.0 * (double)sigma * (double)sigma);
    for (int i = -radius; i <= radius; i++) {
        double v = exp(-(double)(i * i) * inv2s2);
        kernel[i + radius] = (float)v;
        sum += v;
    }
    if (sum <= 0.0) sum = 1.0;
    for (int i = 0; i < 2 * radius + 1; i++) kernel[i] = (float)((double)kernel[i] / sum);
    *out_radius = radius;
    return 0;
}

static void blur_horiz(const float* src, float* dst, int w, int h, int ch,
                       const float* kernel, int radius) {
    for (int y = 0; y < h; y++) {
        const float* row = src + (size_t)y * (size_t)w * (size_t)ch;
        float* out = dst + (size_t)y * (size_t)w * (size_t)ch;
        for (int x = 0; x < w; x++) {
            float acc[8];
            for (int k = 0; k < ch; k++) acc[k] = 0.0f;
            for (int i = -radius; i <= radius; i++) {
                int sx = x + i;
                if (sx < 0) sx = 0;
                if (sx >= w) sx = w - 1;
                float wt = kernel[i + radius];
                const float* p = row + (size_t)sx * (size_t)ch;
                for (int k = 0; k < ch; k++) acc[k] += wt * p[k];
            }
            for (int k = 0; k < ch; k++) out[(size_t)x * ch + k] = acc[k];
        }
    }
}

static void blur_vert(const float* src, float* dst, int w, int h, int ch,
                      const float* kernel, int radius) {
    for (int y = 0; y < h; y++) {
        for (int x = 0; x < w; x++) {
            float acc[8];
            for (int k = 0; k < ch; k++) acc[k] = 0.0f;
            for (int i = -radius; i <= radius; i++) {
                int sy = y + i;
                if (sy < 0) sy = 0;
                if (sy >= h) sy = h - 1;
                float wt = kernel[i + radius];
                const float* p = src + ((size_t)sy * w + x) * ch;
                for (int k = 0; k < ch; k++) acc[k] += wt * p[k];
            }
            float* out = dst + ((size_t)y * w + x) * ch;
            for (int k = 0; k < ch; k++) out[k] = acc[k];
        }
    }
}

void rr_blur_f32(const float* src, float* dst, int w, int h,
                 int channels, float sigma_x, float sigma_y) {
    if (w <= 0 || h <= 0 || channels <= 0 || channels > 8 || !src || !dst) return;
    size_t n = (size_t)w * (size_t)h * (size_t)channels;
    int has_x = sigma_x > 0.01f;
    int has_y = sigma_y > 0.01f;
    if (!has_x && !has_y) {
        memcpy(dst, src, n * sizeof(float));
        return;
    }
    float* tmp = (float*)malloc(n * sizeof(float));
    if (!tmp) return;
    const float* cur = src;
    float* next = tmp;
    if (has_x) {
        float kx[129];
        int rx;
        build_kernel(sigma_x, kx, &rx);
        blur_horiz(cur, next, w, h, channels, kx, rx);
        cur = tmp;
        next = dst;
    }
    if (has_y) {
        float ky[129];
        int ry;
        build_kernel(sigma_y, ky, &ry);
        blur_vert(cur, next, w, h, channels, ky, ry);
        cur = next;
    }
    if (cur != dst) memcpy(dst, cur, n * sizeof(float));
    free(tmp);
}
