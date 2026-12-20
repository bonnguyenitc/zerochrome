/*
 * lottie raster.c - deterministic anti-aliased vector rasterizer for LottieIR.
 *
 * Canvas is PREMULTIPLIED RGBA float32, row-major: canvas[(y*w + x)*4 + c].
 * All public functions are pure with respect to global state (no globals),
 * bounds-check their input, and are deterministic.
 *
 * Fill: 4x4 supersampled scanline winding fill (nonzero or even-odd) with
 *       half-open edge rule and analytic-free direct sample accumulation.
 * Stroke: segment distance field with max-coverage union (round joins,
 *       butt/round/square caps), ~1px smoothstep AA.
 *
 * Build: gcc -O3 -shared -fPIC -o lottie_raster.so raster.c -lm
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

#ifdef _WIN32
#define LOTTIE_API __declspec(dllexport)
#else
#define LOTTIE_API __attribute__((visibility("default")))
#endif

static inline float clampf01(float v) { return v < 0.0f ? 0.0f : (v > 1.0f ? 1.0f : v); }

static inline void comp_pixel(float *px, double r, double g, double b, double a)
{
    float fa = (float)a;
    float ia = 1.0f - fa;
    px[0] = (float)(r * a) + px[0] * ia;
    px[1] = (float)(g * a) + px[1] * ia;
    px[2] = (float)(b * a) + px[2] * ia;
    px[3] = fa + px[3] * ia;
}

LOTTIE_API void lottie_canvas_clear(float *canvas, int32_t w, int32_t h,
                                    double r, double g, double b, double a)
{
    if (!canvas || w <= 0 || h <= 0) return;
    size_t n = (size_t)w * (size_t)h;
    float pr = (float)(r * a), pg = (float)(g * a), pb = (float)(b * a), pa = (float)a;
    for (size_t i = 0; i < n; i++) {
        canvas[4 * i + 0] = pr;
        canvas[4 * i + 1] = pg;
        canvas[4 * i + 2] = pb;
        canvas[4 * i + 3] = pa;
    }
}

typedef struct {
    double x;
    int dir;
} XCross;

static int cmp_cross(const void *pa, const void *pb)
{
    const XCross *a = (const XCross *)pa;
    const XCross *b = (const XCross *)pb;
    if (a->x < b->x) return -1;
    if (a->x > b->x) return 1;
    if (a->dir < b->dir) return -1;
    if (a->dir > b->dir) return 1;
    return 0;
}

/* Accumulate horizontal span [xa, xb] into pixel coverage buffer at 4x
 * horizontal sample resolution (each sample = 1/16 pixel coverage because
 * there are 4 vertical subrows). */
static inline void fill_span(float *cov, int w, double xa, double xb)
{
    if (!(xb > xa)) return;
    if (xb <= 0.0 || xa >= (double)w) return;
    double n0d = ceil(xa * 4.0 - 0.5);
    double n1d = floor(xb * 4.0 - 0.5);
    if (n1d < n0d) return;
    int n0 = (int)n0d, n1 = (int)n1d;
    int maxn = w * 4 - 1;
    if (n0 < 0) n0 = 0;
    if (n1 > maxn) n1 = maxn;
    if (n1 < n0) return;
    const float one16 = 1.0f / 16.0f;
    const float four16 = 4.0f / 16.0f;
    while (n0 <= n1 && (n0 & 3) != 0) {
        cov[n0 >> 2] += one16;
        n0++;
    }
    while (n0 + 3 <= n1) {
        cov[n0 >> 2] += four16;
        n0 += 4;
    }
    while (n0 <= n1) {
        cov[n0 >> 2] += one16;
        n0++;
    }
}

/*
 * Fill one or more closed contours (holes supported via winding / even-odd).
 *   xy:           concatenated contours: xy[2*k], xy[2*k+1]
 *   poly_counts:  vertex count of each contour (>= 0; count < 3 skipped)
 *   npolys:       number of contours
 * Colors are straight RGBA in [0,1]; canvas compositing is premultiplied.
 */
LOTTIE_API void lottie_fill_rgba(float *canvas, int32_t w, int32_t h,
                                 const double *xy, const int32_t *poly_counts,
                                 int32_t npolys,
                                 double r, double g, double b, double alpha,
                                 int32_t evenodd)
{
    if (!canvas || !xy || !poly_counts || w <= 0 || h <= 0 || npolys <= 0) return;
    if (!(alpha > 0.0)) return;
    if (alpha > 1.0) alpha = 1.0;

    int64_t total_pts = 0;
    int32_t usable_polys = 0;
    for (int32_t p = 0; p < npolys; p++) {
        if (poly_counts[p] >= 3) {
            total_pts += poly_counts[p];
            usable_polys++;
        } else if (poly_counts[p] > 0) {
            total_pts += poly_counts[p];
        }
    }
    if (usable_polys == 0 || total_pts <= 0) return;

    /* Find y bounds and edge count. */
    double ymin = 1e300, ymax = -1e300;
    int64_t off = 0;
    int64_t edge_total = 0;
    for (int32_t p = 0; p < npolys; p++) {
        int32_t n = poly_counts[p];
        if (n > 0) {
            for (int32_t k = 0; k < n; k++) {
                double y = xy[2 * (off + k) + 1];
                if (y < ymin) ymin = y;
                if (y > ymax) ymax = y;
            }
            if (n >= 3) edge_total += n;
        }
        off += n > 0 ? n : 0;
    }
    if (!(ymax > ymin) || edge_total <= 0) return;
    if (ymax <= 0.0 || ymin >= (double)h) return;
    if (ymin < 0.0) ymin = 0.0;
    if (ymax > (double)h) ymax = (double)h;
    int iy0 = (int)floor(ymin);
    int iy1 = (int)ceil(ymax);
    if (iy0 < 0) iy0 = 0;
    if (iy1 > h) iy1 = h;
    if (iy1 <= iy0) return;

    XCross *cross = (XCross *)malloc((size_t)edge_total * sizeof(XCross));
    float *cov = (float *)calloc((size_t)w, sizeof(float));
    if (!cross || !cov) {
        free(cross);
        free(cov);
        return;
    }

    for (int iy = iy0; iy < iy1; iy++) {
        memset(cov, 0, (size_t)w * sizeof(float));
        int any = 0;
        for (int s = 0; s < 4; s++) {
            double ys = (double)iy + ((double)s + 0.5) * 0.25;
            int nc = 0;
            off = 0;
            for (int32_t p = 0; p < npolys; p++) {
                int32_t n = poly_counts[p];
                if (n >= 3) {
                    const double *pxy = xy + 2 * off;
                    for (int32_t k = 0; k < n; k++) {
                        int32_t k2 = (k + 1 == n) ? 0 : k + 1;
                        double x0 = pxy[2 * k], y0 = pxy[2 * k + 1];
                        double x1 = pxy[2 * k2], y1 = pxy[2 * k2 + 1];
                        if ((y0 <= ys && y1 > ys) || (y1 <= ys && y0 > ys)) {
                            double t = (ys - y0) / (y1 - y0);
                            cross[nc].x = x0 + (x1 - x0) * t;
                            cross[nc].dir = (y1 > y0) ? 1 : -1;
                            nc++;
                        }
                    }
                }
                if (n > 0) off += n;
            }
            if (nc < 2) continue;
            qsort(cross, (size_t)nc, sizeof(XCross), cmp_cross);
            if (evenodd) {
                int inside = 0;
                double startx = 0.0;
                for (int k = 0; k < nc; k++) {
                    double x = cross[k].x;
                    if (!inside) {
                        startx = x;
                        inside = 1;
                    } else {
                        inside = 0;
                        fill_span(cov, w, startx, x);
                        any = 1;
                    }
                }
            } else {
                int winding = 0;
                double startx = 0.0;
                for (int k = 0; k < nc; k++) {
                    int prev = winding;
                    winding += cross[k].dir;
                    if (prev == 0 && winding != 0) {
                        startx = cross[k].x;
                    } else if (prev != 0 && winding == 0) {
                        fill_span(cov, w, startx, cross[k].x);
                        any = 1;
                    }
                }
            }
        }
        if (!any) continue;
        float *row = canvas + (size_t)iy * (size_t)w * 4;
        for (int x = 0; x < w; x++) {
            float c = cov[x];
            if (c <= 0.0f) continue;
            if (c > 1.0f) c = 1.0f;
            comp_pixel(row + (size_t)x * 4, r, g, b, alpha * (double)c);
        }
    }

    free(cross);
    free(cov);
}

/* Stroke one polyline.
 *   xy:      npts points (x0,y0,x1,y1,...)
 *   closed:  1 => wrap last->first, all joins round, no caps
 *   cap:     0 butt, 1 round, 2 square
 *   join:    accepted for API symmetry (round joins are used; 1 butt? not),
 *            miter/bevel differences are documented as round-join approximation.
 * Coverage is a max-union over segments (no double blending at overlaps).
 */
LOTTIE_API void lottie_stroke_rgba(float *canvas, int32_t w, int32_t h,
                                   const double *xy, int32_t npts, int32_t closed,
                                   double r, double g, double b, double alpha,
                                   double width, int32_t cap, int32_t join)
{
    (void)join;
    if (!canvas || !xy || w <= 0 || h <= 0 || npts < 1) return;
    if (!(alpha > 0.0) || !(width > 0.0)) return;
    if (alpha > 1.0) alpha = 1.0;
    double hw = width * 0.5;
    double pad = hw + 1.5;

    float *cov = (float *)calloc((size_t)w * (size_t)h, sizeof(float));
    if (!cov) return;

    int nseg = closed ? npts : npts - 1;
    if (npts == 1) nseg = 0;
    if (nseg == 0) {
        /* single point: round dot */
        if (cap == 1) {
            double cx = xy[0], cy = xy[1];
            int bx0 = (int)floor(cx - pad), bx1 = (int)ceil(cx + pad);
            int by0 = (int)floor(cy - pad), by1 = (int)ceil(cy + pad);
            if (bx0 < 0) bx0 = 0;
            if (by0 < 0) by0 = 0;
            if (bx1 > w - 1) bx1 = w - 1;
            if (by1 > h - 1) by1 = h - 1;
            for (int y = by0; y <= by1; y++) {
                for (int x = bx0; x <= bx1; x++) {
                    double dx = (double)x + 0.5 - cx, dy = (double)y + 0.5 - cy;
                    double dist = sqrt(dx * dx + dy * dy);
                    double c = hw + 0.5 - dist;
                    if (c > 0.0) {
                        if (c > 1.0) c = 1.0;
                        cov[(size_t)y * (size_t)w + x] = (float)c;
                    }
                }
            }
        }
    }

    for (int si = 0; si < nseg; si++) {
        int i0 = si;
        int i1 = (si + 1 == npts) ? 0 : si + 1;
        double x0 = xy[2 * i0], y0 = xy[2 * i0 + 1];
        double x1 = xy[2 * i1], y1 = xy[2 * i1 + 1];
        double vx = x1 - x0, vy = y1 - y0;
        double len2 = vx * vx + vy * vy;
        if (len2 <= 1e-18) {
            if (closed) continue;
        }
        int start_free = (!closed && si == 0);
        int end_free = (!closed && si == nseg - 1);
        double len = sqrt(len2);
        double ux = len > 0 ? vx / len : 1.0, uy = len > 0 ? vy / len : 0.0;
        /* square caps extend free ends by half width (flat end). */
        if (cap == 2) {
            if (start_free) { x0 -= ux * hw; y0 -= uy * hw; vx = x1 - x0; vy = y1 - y0; }
            if (end_free) { x1 += ux * hw; y1 += uy * hw; vx = x1 - x0; vy = y1 - y0; }
            len2 = vx * vx + vy * vy;
            if (len2 <= 1e-18) continue;
        }
        /* butt caps: free ends are flat (clipped projection); round caps are
         * handled by clamped projection below. */
        int flat_start = (start_free && (cap == 0 || cap == 2));
        int flat_end = (end_free && (cap == 0 || cap == 2));

        double minx = (x0 < x1 ? x0 : x1) - pad;
        double maxx = (x0 > x1 ? x0 : x1) + pad;
        double miny = (y0 < y1 ? y0 : y1) - pad;
        double maxy = (y0 > y1 ? y0 : y1) + pad;
        int bx0 = (int)floor(minx), bx1 = (int)ceil(maxx);
        int by0 = (int)floor(miny), by1 = (int)ceil(maxy);
        if (bx0 < 0) bx0 = 0;
        if (by0 < 0) by0 = 0;
        if (bx1 > w - 1) bx1 = w - 1;
        if (by1 > h - 1) by1 = h - 1;
        if (bx1 < bx0 || by1 < by0) continue;

        for (int y = by0; y <= by1; y++) {
            double py = (double)y + 0.5;
            for (int x = bx0; x <= bx1; x++) {
                double px = (double)x + 0.5;
                double traw = 0.0;
                if (len2 > 1e-18) {
                    traw = ((px - x0) * vx + (py - y0) * vy) / len2;
                }
                if (flat_start && traw < 0.0) continue;
                if (flat_end && traw > 1.0) continue;
                double t = traw;
                if (t < 0.0) t = 0.0;
                if (t > 1.0) t = 1.0;
                double qx = x0 + vx * t, qy = y0 + vy * t;
                double dx = px - qx, dy = py - qy;
                double dist = sqrt(dx * dx + dy * dy);
                double c = hw + 0.5 - dist;
                if (c > 0.0) {
                    if (c > 1.0) c = 1.0;
                    size_t idx = (size_t)y * (size_t)w + x;
                    if ((float)c > cov[idx]) cov[idx] = (float)c;
                }
            }
        }
    }

    for (int y = 0; y < h; y++) {
        float *row = canvas + (size_t)y * (size_t)w * 4;
        const float *crow = cov + (size_t)y * (size_t)w;
        for (int x = 0; x < w; x++) {
            float c = crow[x];
            if (c <= 0.0f) continue;
            comp_pixel(row + (size_t)x * 4, r, g, b, alpha * (double)c);
        }
    }
    free(cov);
}

/* Convert premultiplied float canvas to flattened RGB24 (over background color). */
LOTTIE_API void lottie_canvas_to_rgb24(const float *canvas, int32_t w, int32_t h,
                                       double bg_r, double bg_g, double bg_b,
                                       uint8_t *out_rgb)
{
    if (!canvas || !out_rgb || w <= 0 || h <= 0) return;
    size_t n = (size_t)w * (size_t)h;
    for (size_t i = 0; i < n; i++) {
        double a = (double)canvas[4 * i + 3];
        if (a < 0.0) a = 0.0;
        if (a > 1.0) a = 1.0;
        double rr = (double)canvas[4 * i + 0] + bg_r * (1.0 - a);
        double gg = (double)canvas[4 * i + 1] + bg_g * (1.0 - a);
        double bb = (double)canvas[4 * i + 2] + bg_b * (1.0 - a);
        int ir = (int)(rr * 255.0 + 0.5), ig = (int)(gg * 255.0 + 0.5), ib = (int)(bb * 255.0 + 0.5);
        if (ir < 0) ir = 0; if (ir > 255) ir = 255;
        if (ig < 0) ig = 0; if (ig > 255) ig = 255;
        if (ib < 0) ib = 0; if (ib > 255) ib = 255;
        out_rgb[3 * i + 0] = (uint8_t)ir;
        out_rgb[3 * i + 1] = (uint8_t)ig;
        out_rgb[3 * i + 2] = (uint8_t)ib;
    }
}

/* Convert premultiplied float canvas to straight RGBA8 (optionally flattened
 * onto an opaque background). flatten_bg != 0 -> alpha=255 and background
 * composited. */
LOTTIE_API void lottie_canvas_to_rgba8(const float *canvas, int32_t w, int32_t h,
                                       double bg_r, double bg_g, double bg_b,
                                       int32_t flatten_bg, uint8_t *out_rgba)
{
    if (!canvas || !out_rgba || w <= 0 || h <= 0) return;
    size_t n = (size_t)w * (size_t)h;
    for (size_t i = 0; i < n; i++) {
        double a = (double)canvas[4 * i + 3];
        if (a < 0.0) a = 0.0;
        if (a > 1.0) a = 1.0;
        double rr, gg, bb, oa;
        if (flatten_bg) {
            rr = (double)canvas[4 * i + 0] + bg_r * (1.0 - a);
            gg = (double)canvas[4 * i + 1] + bg_g * (1.0 - a);
            bb = (double)canvas[4 * i + 2] + bg_b * (1.0 - a);
            oa = 1.0;
        } else if (a > 1e-9) {
            rr = (double)canvas[4 * i + 0] / a;
            gg = (double)canvas[4 * i + 1] / a;
            bb = (double)canvas[4 * i + 2] / a;
            oa = a;
        } else {
            rr = gg = bb = 0.0;
            oa = 0.0;
        }
        int ir = (int)(rr * 255.0 + 0.5), ig = (int)(gg * 255.0 + 0.5), ib = (int)(bb * 255.0 + 0.5);
        int ia = (int)(oa * 255.0 + 0.5);
        if (ir < 0) ir = 0; if (ir > 255) ir = 255;
        if (ig < 0) ig = 0; if (ig > 255) ig = 255;
        if (ib < 0) ib = 0; if (ib > 255) ib = 255;
        if (ia < 0) ia = 0; if (ia > 255) ia = 255;
        out_rgba[4 * i + 0] = (uint8_t)ir;
        out_rgba[4 * i + 1] = (uint8_t)ig;
        out_rgba[4 * i + 2] = (uint8_t)ib;
        out_rgba[4 * i + 3] = (uint8_t)ia;
    }
}

/* ---------------------------------------------------------------------------
 * Gradient helpers (linear `t=1`, radial `t=2`; pad/clamp spread)
 * color stops layout: [pos, r, g, b] * n  (pos/r/g/b in 0..1, sorted by pos)
 * alpha stops layout: [pos, alpha] * n    (optional; if n==0 alpha = 1)
 * ------------------------------------------------------------------------- */

static void interp_color_stops(double u, const double *stops, int n,
                               double *r, double *g, double *b)
{
    if (n <= 0 || !stops) {
        *r = *g = *b = 0.0;
        return;
    }
    if (u <= stops[0]) {
        *r = stops[1]; *g = stops[2]; *b = stops[3];
        return;
    }
    const double *last = stops + 4 * (n - 1);
    if (u >= last[0]) {
        *r = last[1]; *g = last[2]; *b = last[3];
        return;
    }
    for (int i = 0; i < n - 1; i++) {
        const double *a = stops + 4 * i;
        const double *b2 = stops + 4 * (i + 1);
        if (u >= a[0] && u <= b2[0]) {
            double d = b2[0] - a[0];
            double t = d > 1e-12 ? (u - a[0]) / d : 1.0;
            *r = a[1] + (b2[1] - a[1]) * t;
            *g = a[2] + (b2[2] - a[2]) * t;
            *b = a[3] + (b2[3] - a[3]) * t;
            return;
        }
    }
    *r = last[1]; *g = last[2]; *b = last[3];
}

static double interp_alpha_stops(double u, const double *stops, int n)
{
    if (n <= 0 || !stops) return 1.0;
    if (u <= stops[0]) return stops[1];
    const double *last = stops + 2 * (n - 1);
    if (u >= last[0]) return last[1];
    for (int i = 0; i < n - 1; i++) {
        double p0 = stops[2 * i];
        double p1 = stops[2 * (i + 1)];
        if (u >= p0 && u <= p1) {
            double d = p1 - p0;
            double t = d > 1e-12 ? (u - p0) / d : 1.0;
            return stops[2 * i + 1] + (stops[2 * (i + 1) + 1] - stops[2 * i + 1]) * t;
        }
    }
    return last[1];
}

static inline double gradient_param(double px, double py, int32_t gtype,
                                    double sx, double sy, double ex, double ey)
{
    double u;
    if (gtype == 1) {
        double dx = ex - sx, dy = ey - sy;
        double l2 = dx * dx + dy * dy;
        u = (l2 > 1e-18) ? ((px - sx) * dx + (py - sy) * dy) / l2 : 0.0;
    } else {
        double dx = ex - sx, dy = ey - sy;
        double rad = sqrt(dx * dx + dy * dy);
        if (rad < 1e-9) {
            u = 0.0;
        } else {
            double rx = px - sx, ry = py - sy;
            u = sqrt(rx * rx + ry * ry) / rad;
        }
    }
    if (u < 0.0) u = 0.0;
    if (u > 1.0) u = 1.0;
    return u;
}

LOTTIE_API void lottie_fill_gradient_rgba(float *canvas, int32_t w, int32_t h,
                                          const double *xy, const int32_t *poly_counts,
                                          int32_t npolys,
                                          int32_t grad_type,
                                          double sx, double sy, double ex, double ey,
                                          const double *color_stops, int32_t n_color_stops,
                                          const double *alpha_stops, int32_t n_alpha_stops,
                                          double alpha, int32_t evenodd)
{
    if (!canvas || !xy || !poly_counts || w <= 0 || h <= 0 || npolys <= 0) return;
    if (!(alpha > 0.0) || n_color_stops <= 0 || !color_stops) return;
    if (alpha > 1.0) alpha = 1.0;

    int64_t total_pts = 0;
    int32_t usable_polys = 0;
    for (int32_t p = 0; p < npolys; p++) {
        if (poly_counts[p] >= 3) { total_pts += poly_counts[p]; usable_polys++; }
        else if (poly_counts[p] > 0) { total_pts += poly_counts[p]; }
    }
    if (usable_polys == 0 || total_pts <= 0) return;

    double ymin = 1e300, ymax = -1e300;
    int64_t off = 0, edge_total = 0;
    for (int32_t p = 0; p < npolys; p++) {
        int32_t n = poly_counts[p];
        if (n > 0) {
            for (int32_t k = 0; k < n; k++) {
                double y = xy[2 * (off + k) + 1];
                if (y < ymin) ymin = y;
                if (y > ymax) ymax = y;
            }
            if (n >= 3) edge_total += n;
        }
        off += n > 0 ? n : 0;
    }
    if (!(ymax > ymin) || edge_total <= 0) return;
    if (ymax <= 0.0 || ymin >= (double)h) return;
    if (ymin < 0.0) ymin = 0.0;
    if (ymax > (double)h) ymax = (double)h;
    int iy0 = (int)floor(ymin), iy1 = (int)ceil(ymax);
    if (iy0 < 0) iy0 = 0;
    if (iy1 > h) iy1 = h;
    if (iy1 <= iy0) return;

    XCross *cross = (XCross *)malloc((size_t)edge_total * sizeof(XCross));
    float *cov = (float *)calloc((size_t)w, sizeof(float));
    if (!cross || !cov) { free(cross); free(cov); return; }

    for (int iy = iy0; iy < iy1; iy++) {
        memset(cov, 0, (size_t)w * sizeof(float));
        int any = 0;
        for (int s = 0; s < 4; s++) {
            double ys = (double)iy + ((double)s + 0.5) * 0.25;
            int nc = 0;
            off = 0;
            for (int32_t p = 0; p < npolys; p++) {
                int32_t n = poly_counts[p];
                if (n >= 3) {
                    const double *pxy = xy + 2 * off;
                    for (int32_t k = 0; k < n; k++) {
                        int32_t k2 = (k + 1 == n) ? 0 : k + 1;
                        double x0 = pxy[2 * k], y0 = pxy[2 * k + 1];
                        double x1 = pxy[2 * k2], y1 = pxy[2 * k2 + 1];
                        if ((y0 <= ys && y1 > ys) || (y1 <= ys && y0 > ys)) {
                            double t = (ys - y0) / (y1 - y0);
                            cross[nc].x = x0 + (x1 - x0) * t;
                            cross[nc].dir = (y1 > y0) ? 1 : -1;
                            nc++;
                        }
                    }
                }
                if (n > 0) off += n;
            }
            if (nc < 2) continue;
            qsort(cross, (size_t)nc, sizeof(XCross), cmp_cross);
            if (evenodd) {
                int inside = 0;
                double startx = 0.0;
                for (int k = 0; k < nc; k++) {
                    if (!inside) { startx = cross[k].x; inside = 1; }
                    else { inside = 0; fill_span(cov, w, startx, cross[k].x); any = 1; }
                }
            } else {
                int winding = 0;
                double startx = 0.0;
                for (int k = 0; k < nc; k++) {
                    int prev = winding;
                    winding += cross[k].dir;
                    if (prev == 0 && winding != 0) startx = cross[k].x;
                    else if (prev != 0 && winding == 0) {
                        fill_span(cov, w, startx, cross[k].x);
                        any = 1;
                    }
                }
            }
        }
        if (!any) continue;
        float *row = canvas + (size_t)iy * (size_t)w * 4;
        for (int x = 0; x < w; x++) {
            float c = cov[x];
            if (c <= 0.0f) continue;
            if (c > 1.0f) c = 1.0f;
            double u = gradient_param((double)x + 0.5, (double)iy + 0.5, grad_type,
                                      sx, sy, ex, ey);
            double r, g, b;
            interp_color_stops(u, color_stops, n_color_stops, &r, &g, &b);
            double ga = interp_alpha_stops(u, alpha_stops, n_alpha_stops);
            double eff = alpha * (double)c * ga;
            if (eff <= 0.0) continue;
            comp_pixel(row + (size_t)x * 4, r, g, b, eff);
        }
    }
    free(cross);
    free(cov);
}

LOTTIE_API void lottie_stroke_gradient_rgba(float *canvas, int32_t w, int32_t h,
                                            const double *xy, int32_t npts, int32_t closed,
                                            int32_t grad_type,
                                            double sx, double sy, double ex, double ey,
                                            const double *color_stops, int32_t n_color_stops,
                                            const double *alpha_stops, int32_t n_alpha_stops,
                                            double alpha, double width,
                                            int32_t cap, int32_t join)
{
    (void)join;
    if (!canvas || !xy || w <= 0 || h <= 0 || npts < 1) return;
    if (!(alpha > 0.0) || !(width > 0.0) || n_color_stops <= 0 || !color_stops) return;
    if (alpha > 1.0) alpha = 1.0;
    double hw = width * 0.5;
    double pad = hw + 1.5;

    float *cov = (float *)calloc((size_t)w * (size_t)h, sizeof(float));
    if (!cov) return;

    int nseg = closed ? npts : npts - 1;
    if (npts == 1) nseg = 0;
    if (nseg == 0 && cap == 1) {
        double cx = xy[0], cy = xy[1];
        int bx0 = (int)floor(cx - pad), bx1 = (int)ceil(cx + pad);
        int by0 = (int)floor(cy - pad), by1 = (int)ceil(cy + pad);
        if (bx0 < 0) bx0 = 0;
        if (by0 < 0) by0 = 0;
        if (bx1 > w - 1) bx1 = w - 1;
        if (by1 > h - 1) by1 = h - 1;
        for (int y = by0; y <= by1; y++) {
            for (int x = bx0; x <= bx1; x++) {
                double dx = (double)x + 0.5 - cx, dy = (double)y + 0.5 - cy;
                double c = hw + 0.5 - sqrt(dx * dx + dy * dy);
                if (c > 0.0) {
                    if (c > 1.0) c = 1.0;
                    cov[(size_t)y * (size_t)w + x] = (float)c;
                }
            }
        }
    }

    for (int si = 0; si < nseg; si++) {
        int i0 = si;
        int i1 = (si + 1 == npts) ? 0 : si + 1;
        double x0 = xy[2 * i0], y0 = xy[2 * i0 + 1];
        double x1 = xy[2 * i1], y1 = xy[2 * i1 + 1];
        double vx = x1 - x0, vy = y1 - y0;
        double len2 = vx * vx + vy * vy;
        if (len2 <= 1e-18) { if (closed) continue; }
        int start_free = (!closed && si == 0);
        int end_free = (!closed && si == nseg - 1);
        double len = sqrt(len2);
        double ux = len > 0 ? vx / len : 1.0, uy = len > 0 ? vy / len : 0.0;
        if (cap == 2) {
            if (start_free) { x0 -= ux * hw; y0 -= uy * hw; vx = x1 - x0; vy = y1 - y0; }
            if (end_free) { x1 += ux * hw; y1 += uy * hw; vx = x1 - x0; vy = y1 - y0; }
            len2 = vx * vx + vy * vy;
            if (len2 <= 1e-18) continue;
        }
        int flat_start = (start_free && (cap == 0 || cap == 2));
        int flat_end = (end_free && (cap == 0 || cap == 2));

        double minx = (x0 < x1 ? x0 : x1) - pad;
        double maxx = (x0 > x1 ? x0 : x1) + pad;
        double miny = (y0 < y1 ? y0 : y1) - pad;
        double maxy = (y0 > y1 ? y0 : y1) + pad;
        int bx0 = (int)floor(minx), bx1 = (int)ceil(maxx);
        int by0 = (int)floor(miny), by1 = (int)ceil(maxy);
        if (bx0 < 0) bx0 = 0;
        if (by0 < 0) by0 = 0;
        if (bx1 > w - 1) bx1 = w - 1;
        if (by1 > h - 1) by1 = h - 1;
        if (bx1 < bx0 || by1 < by0) continue;

        for (int y = by0; y <= by1; y++) {
            double py = (double)y + 0.5;
            for (int x = bx0; x <= bx1; x++) {
                double px = (double)x + 0.5;
                double traw = 0.0;
                if (len2 > 1e-18) traw = ((px - x0) * vx + (py - y0) * vy) / len2;
                if (flat_start && traw < 0.0) continue;
                if (flat_end && traw > 1.0) continue;
                double t = traw;
                if (t < 0.0) t = 0.0;
                if (t > 1.0) t = 1.0;
                double qx = x0 + vx * t, qy = y0 + vy * t;
                double dx = px - qx, dy = py - qy;
                double c = hw + 0.5 - sqrt(dx * dx + dy * dy);
                if (c > 0.0) {
                    if (c > 1.0) c = 1.0;
                    size_t idx = (size_t)y * (size_t)w + x;
                    if ((float)c > cov[idx]) cov[idx] = (float)c;
                }
            }
        }
    }

    for (int y = 0; y < h; y++) {
        float *row = canvas + (size_t)y * (size_t)w * 4;
        const float *crow = cov + (size_t)y * (size_t)w;
        for (int x = 0; x < w; x++) {
            float c = crow[x];
            if (c <= 0.0f) continue;
            double u = gradient_param((double)x + 0.5, (double)y + 0.5, grad_type,
                                      sx, sy, ex, ey);
            double r, g, b;
            interp_color_stops(u, color_stops, n_color_stops, &r, &g, &b);
            double ga = interp_alpha_stops(u, alpha_stops, n_alpha_stops);
            double eff = alpha * (double)c * ga;
            if (eff <= 0.0) continue;
            comp_pixel(row + (size_t)x * 4, r, g, b, eff);
        }
    }
    free(cov);
}

/* ---------------------------------------------------------------------------
 * Track matte operations
 *
 * Canonical matte factor formula (all modes, matte pixel straight RGBA in 0..1,
 * ma = matte alpha, luma = Rec.709 0.2126*R + 0.7152*G + 0.0722*B):
 *   mode 1 alpha matte          : factor = ma
 *   mode 2 inverted alpha matte : factor = 1 - ma
 *   mode 3 luma matte           : factor = luma * ma   (transparent outside = 0)
 *   mode 4 inverted luma matte  : factor = 1 - luma * ma
 * Target premultiplied components (r,g,b,a) are all multiplied by `factor`,
 * which preserves the premultiplied invariant and leaves un-premultiplied RGB
 * (straight color) unchanged.
 * ------------------------------------------------------------------------- */

LOTTIE_API void lottie_apply_matte_float(float *target, const float *matte,
                                         int32_t w, int32_t h, int32_t mode)
{
    if (!target || !matte || w <= 0 || h <= 0) return;
    size_t n = (size_t)w * (size_t)h;
    for (size_t i = 0; i < n; i++) {
        const float *mp = matte + 4 * i;
        float *tp = target + 4 * i;
        double ma = (double)mp[3];
        if (ma < 0.0) ma = 0.0;
        if (ma > 1.0) ma = 1.0;
        double f;
        if (mode == 1) {
            f = ma;
        } else if (mode == 2) {
            f = 1.0 - ma;
        } else if (mode == 3) {
            // premultiplied matte RGB == straight RGB * ma, so luma*ma directly
            f = 0.2126 * (double)mp[0] + 0.7152 * (double)mp[1] + 0.0722 * (double)mp[2];
        } else if (mode == 4) {
            f = 1.0 - (0.2126 * (double)mp[0] + 0.7152 * (double)mp[1] + 0.0722 * (double)mp[2]);
        } else {
            f = 1.0;
        }
        if (f < 0.0) f = 0.0;
        if (f > 1.0) f = 1.0;
        float ff = (float)f;
        tp[0] *= ff;
        tp[1] *= ff;
        tp[2] *= ff;
        tp[3] *= ff;
    }
}

/* Straight-alpha RGBA8 API with exact integer math.
 * For mode 3/4: luma = (2126*R + 7152*G + 722*B) / 10000 (0..255 scale),
 * factor = round(luma * A / 255) (coverage-weighted luma); mode 4 inverts.
 * target_alpha' = round(target_alpha * factor / 255); target RGB unchanged. */
LOTTIE_API void lottie_apply_matte_rgba(uint8_t *target_rgba, const uint8_t *matte_rgba,
                                        int32_t w, int32_t h, int32_t mode)
{
    if (!target_rgba || !matte_rgba || w <= 0 || h <= 0) return;
    size_t n = (size_t)w * (size_t)h;
    for (size_t i = 0; i < n; i++) {
        const uint8_t *mp = matte_rgba + 4 * i;
        uint8_t *tp = target_rgba + 4 * i;
        int mr = mp[0], mg = mp[1], mb = mp[2], ma = mp[3];
        int factor;
        if (mode == 1) {
            factor = ma;
        } else if (mode == 2) {
            factor = 255 - ma;
        } else if (mode == 3) {
            int64_t luma_num = 2126LL * mr + 7152LL * mg + 722LL * mb; /* 0..2550000 */
            int64_t num = luma_num * (int64_t)ma;
            int64_t f = (num + 1275000LL) / 2550000LL;
            if (f < 0) f = 0;
            if (f > 255) f = 255;
            factor = (int)f;
        } else if (mode == 4) {
            int64_t luma_num = 2126LL * mr + 7152LL * mg + 722LL * mb;
            int64_t num = luma_num * (int64_t)ma;
            int64_t f = (num + 1275000LL) / 2550000LL;
            if (f < 0) f = 0;
            if (f > 255) f = 255;
            factor = 255 - (int)f;
        } else {
            factor = 255;
        }
        int ta = tp[3];
        int na = (ta * factor + 127) / 255;
        if (na < 0) na = 0;
        if (na > 255) na = 255;
        tp[3] = (uint8_t)na;
    }
}

/* Premultiplied float canvas composite: dst = src over dst. */
LOTTIE_API void lottie_canvas_composite_over(float *dst, const float *src,
                                             int32_t w, int32_t h)
{
    if (!dst || !src || w <= 0 || h <= 0) return;
    size_t n = (size_t)w * (size_t)h;
    for (size_t i = 0; i < n; i++) {
        const float *s = src + 4 * i;
        float *d = dst + 4 * i;
        float sa = s[3];
        if (sa <= 0.0f) continue;
        if (sa > 1.0f) sa = 1.0f;
        float ia = 1.0f - sa;
        d[0] = s[0] + d[0] * ia;
        d[1] = s[1] + d[1] * ia;
        d[2] = s[2] + d[2] * ia;
        d[3] = sa + d[3] * ia;
    }
}

/* Straight RGBA8 -> premultiplied float canvas. */
LOTTIE_API void lottie_canvas_from_rgba8(float *canvas, const uint8_t *rgba,
                                         int32_t w, int32_t h)
{
    if (!canvas || !rgba || w <= 0 || h <= 0) return;
    size_t n = (size_t)w * (size_t)h;
    for (size_t i = 0; i < n; i++) {
        float a = (float)rgba[4 * i + 3] / 255.0f;
        canvas[4 * i + 0] = ((float)rgba[4 * i + 0] / 255.0f) * a;
        canvas[4 * i + 1] = ((float)rgba[4 * i + 1] / 255.0f) * a;
        canvas[4 * i + 2] = ((float)rgba[4 * i + 2] / 255.0f) * a;
        canvas[4 * i + 3] = a;
    }
}

/* Version probe for bridge sanity checks. */
LOTTIE_API int32_t lottie_raster_version(void) { return 2; }
