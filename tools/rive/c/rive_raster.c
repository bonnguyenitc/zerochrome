/*
 * rive_raster.c — small deterministic anti-aliased 2D rasterizer for the
 * @remotion/rive Phase-1 RiveIR evaluator.
 *
 * Features:
 *   - filled polygons (multiple contours, nonzero / even-odd rule) with
 *     4x vertical supersampling + analytic horizontal span coverage.
 *   - stroked polylines (butt / round / square caps, round joins; miter and
 *     bevel joins fall back to segment-box unions -> documented approximation).
 *   - solid colour and linear / radial gradient paints with straight-alpha
 *     source-over blending in a float RGBA canvas.
 *   - exact pixel-space gradients evaluated at pixel centres.
 *
 * Build:  gcc -O3 -shared -fPIC -o librive_raster.so rive_raster.c -lm
 */

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    int kind;        /* 0 solid, 1 linear, 2 radial */
    float r, g, b, a; /* solid colour, alpha already includes opacity */
    float x0, y0, x1, y1; /* gradient endpoints in pixel space */
    int nstops;
    const float *stop_pos;  /* nstops positions */
    const float *stop_rgba; /* 4*nstops straight rgba */
} RcPaint;

typedef struct {
    int w, h;
    float *px; /* w*h*4 straight RGBA floats */
} RcCanvas;

void *rc_create(int w, int h) {
    if (w <= 0 || h <= 0) return NULL;
    RcCanvas *c = (RcCanvas *)malloc(sizeof(RcCanvas));
    if (!c) return NULL;
    c->w = w;
    c->h = h;
    c->px = (float *)calloc((size_t)w * (size_t)h * 4u, sizeof(float));
    if (!c->px) {
        free(c);
        return NULL;
    }
    return c;
}

void rc_destroy(void *vc) {
    RcCanvas *c = (RcCanvas *)vc;
    if (!c) return;
    free(c->px);
    free(c);
}

void rc_clear(void *vc, float r, float g, float b, float a) {
    RcCanvas *c = (RcCanvas *)vc;
    if (!c) return;
    size_t n = (size_t)c->w * (size_t)c->h;
    for (size_t i = 0; i < n; i++) {
        c->px[i * 4 + 0] = r;
        c->px[i * 4 + 1] = g;
        c->px[i * 4 + 2] = b;
        c->px[i * 4 + 3] = a;
    }
}

static inline double clamp01(double v) {
    if (v < 0.0) return 0.0;
    if (v > 1.0) return 1.0;
    return v;
}

static inline void blend_px(RcCanvas *c, int ix, int iy, double sr, double sg, double sb, double sa) {
    if (sa <= 0.0) return;
    float *d = &c->px[((size_t)iy * (size_t)c->w + (size_t)ix) * 4u];
    double da = (double)d[3];
    double outa = sa + da * (1.0 - sa);
    if (outa <= 0.0) return;
    double inv = 1.0 / outa;
    double wsrc = sa * inv;
    double wdst = da * (1.0 - sa) * inv;
    d[0] = (float)(sr * wsrc + (double)d[0] * wdst);
    d[1] = (float)(sg * wsrc + (double)d[1] * wdst);
    d[2] = (float)(sb * wsrc + (double)d[2] * wdst);
    d[3] = (float)outa;
}

static void paint_eval(const RcPaint *p, double x, double y, double out[4]) {
    if (!p) {
        out[0] = out[1] = out[2] = out[3] = 0.0;
        return;
    }
    if (p->kind == 0) {
        out[0] = (double)p->r;
        out[1] = (double)p->g;
        out[2] = (double)p->b;
        out[3] = (double)p->a;
        return;
    }
    double t;
    if (p->kind == 1) {
        double dx = (double)p->x1 - (double)p->x0;
        double dy = (double)p->y1 - (double)p->y0;
        double l2 = dx * dx + dy * dy;
        t = l2 > 0.0 ? (((x - (double)p->x0) * dx + (y - (double)p->y0) * dy) / l2) : 0.0;
    } else {
        double dx = x - (double)p->x0;
        double dy = y - (double)p->y0;
        double gx = (double)p->x1 - (double)p->x0;
        double gy = (double)p->y1 - (double)p->y0;
        double rad = sqrt(gx * gx + gy * gy);
        t = rad > 0.0 ? (sqrt(dx * dx + dy * dy) / rad) : 0.0;
    }
    t = clamp01(t);
    int n = p->nstops;
    if (n <= 0 || !p->stop_pos || !p->stop_rgba) {
        out[0] = out[1] = out[2] = 1.0;
        out[3] = 0.0;
        return;
    }
    if (t <= (double)p->stop_pos[0]) {
        for (int k = 0; k < 4; k++) out[k] = (double)p->stop_rgba[k];
        return;
    }
    if (t >= (double)p->stop_pos[n - 1]) {
        for (int k = 0; k < 4; k++) out[k] = (double)p->stop_rgba[(n - 1) * 4 + k];
        return;
    }
    int i = 0;
    for (int k = 0; k < n - 1; k++) {
        if (t >= (double)p->stop_pos[k] && t <= (double)p->stop_pos[k + 1]) {
            i = k;
            break;
        }
        i = k;
    }
    double p0 = (double)p->stop_pos[i];
    double p1 = (double)p->stop_pos[i + 1];
    double f = (p1 > p0) ? ((t - p0) / (p1 - p0)) : 0.0;
    for (int k = 0; k < 4; k++) {
        double a = (double)p->stop_rgba[i * 4 + k];
        double b = (double)p->stop_rgba[(i + 1) * 4 + k];
        out[k] = a + (b - a) * f;
    }
}

/* ------------------------------------------------------------------------- */
/* Fill                                                                      */
/* ------------------------------------------------------------------------- */

typedef struct {
    double x0, y0, x1, y1; /* directed */
    double miny, maxy;
} Edge;

typedef struct {
    double x;
    int dir;
} Crossing;

static int cmp_crossing(const void *pa, const void *pb) {
    const Crossing *a = (const Crossing *)pa;
    const Crossing *b = (const Crossing *)pb;
    if (a->x < b->x) return -1;
    if (a->x > b->x) return 1;
    return a->dir - b->dir;
}

static void add_span_coverage(double *rowcov, int w, double xa, double xb) {
    if (xb <= xa) return;
    if (xb <= 0.0 || xa >= (double)w) return;
    if (xa < 0.0) xa = 0.0;
    if (xb > (double)w) xb = (double)w;
    int i0 = (int)floor(xa);
    int i1 = (int)floor(xb);
    if (i1 >= w) i1 = w - 1;
    for (int ix = i0; ix <= i1 && ix < w; ix++) {
        if (ix < 0) continue;
        double lo = xa > (double)ix ? xa : (double)ix;
        double hi = xb < (double)(ix + 1) ? xb : (double)(ix + 1);
        if (hi > lo) rowcov[ix] += 0.25 * (hi - lo);
    }
}

int rc_fill(void *vc, const float *pts, int npts, const int *offs, int ncontours,
            int fill_rule, const RcPaint *paint) {
    RcCanvas *c = (RcCanvas *)vc;
    if (!c || !pts || npts < 3 || !offs || ncontours < 1) return 0;
    /* Count edges. */
    int cap = 0;
    for (int ci = 0; ci < ncontours; ci++) {
        int n = offs[ci + 1] - offs[ci];
        if (n >= 2) cap += n;
    }
    if (cap == 0) return 0;
    Edge *edges = (Edge *)malloc((size_t)cap * sizeof(Edge));
    if (!edges) return -1;
    int ne = 0;
    double gminx = 1e30, gminy = 1e30, gmaxx = -1e30, gmaxy = -1e30;
    for (int ci = 0; ci < ncontours; ci++) {
        int a = offs[ci];
        int n = offs[ci + 1] - a;
        if (n < 2) continue;
        for (int i = 0; i < n; i++) {
            int j = (i + 1) % n;
            double x0 = pts[(a + i) * 2 + 0], y0 = pts[(a + i) * 2 + 1];
            double x1 = pts[(a + j) * 2 + 0], y1 = pts[(a + j) * 2 + 1];
            if (x0 < gminx) gminx = x0;
            if (x0 > gmaxx) gmaxx = x0;
            if (y0 < gminy) gminy = y0;
            if (y0 > gmaxy) gmaxy = y0;
            if (y0 == y1) continue;
            Edge e;
            e.x0 = x0; e.y0 = y0; e.x1 = x1; e.y1 = y1;
            e.miny = y0 < y1 ? y0 : y1;
            e.maxy = y0 < y1 ? y1 : y0;
            edges[ne++] = e;
        }
    }
    if (ne == 0) {
        free(edges);
        return 0;
    }
    int y_start = (int)floor(gminy);
    int y_end = (int)floor(gmaxy);
    if (y_start < 0) y_start = 0;
    if (y_end >= c->h) y_end = c->h - 1;
    if (y_start > y_end) {
        free(edges);
        return 0;
    }
    int w = c->w;
    double *rowcov = (double *)malloc((size_t)w * sizeof(double));
    int *active = (int *)malloc((size_t)ne * sizeof(int));
    Crossing *cross = (Crossing *)malloc((size_t)ne * sizeof(Crossing));
    if (!rowcov || !active || !cross) {
        free(rowcov); free(active); free(cross); free(edges);
        return -1;
    }
    for (int y = y_start; y <= y_end; y++) {
        int na = 0;
        double rminy = (double)y, rmaxy = (double)(y + 1);
        for (int e = 0; e < ne; e++) {
            if (edges[e].maxy > rminy && edges[e].miny < rmaxy) active[na++] = e;
        }
        if (na == 0) continue;
        memset(rowcov, 0, (size_t)w * sizeof(double));
        for (int sub = 0; sub < 4; sub++) {
            double sy = (double)y + ((double)sub + 0.5) * 0.25;
            int nc = 0;
            for (int ai = 0; ai < na; ai++) {
                Edge *e = &edges[active[ai]];
                if ((e->y0 <= sy && sy < e->y1) || (e->y1 <= sy && sy < e->y0)) {
                    double t = (sy - e->y0) / (e->y1 - e->y0);
                    cross[nc].x = e->x0 + t * (e->x1 - e->x0);
                    cross[nc].dir = e->y1 > e->y0 ? 1 : -1;
                    nc++;
                }
            }
            if (nc < 2) continue;
            qsort(cross, (size_t)nc, sizeof(Crossing), cmp_crossing);
            if (fill_rule == 1) {
                /* even-odd */
                for (int k = 0; k + 1 < nc; k += 2) {
                    add_span_coverage(rowcov, w, cross[k].x, cross[k + 1].x);
                }
            } else {
                /* nonzero winding */
                int winding = 0;
                int inside = 0;
                double span_start = 0.0;
                for (int k = 0; k < nc; k++) {
                    int prev = winding;
                    winding += cross[k].dir;
                    if (prev == 0 && winding != 0) {
                        inside = 1;
                        span_start = cross[k].x;
                    } else if (prev != 0 && winding == 0 && inside) {
                        inside = 0;
                        add_span_coverage(rowcov, w, span_start, cross[k].x);
                    }
                }
            }
        }
        for (int ix = 0; ix < w; ix++) {
            double cov = rowcov[ix];
            if (cov <= 0.0) continue;
            if (cov > 1.0) cov = 1.0;
            double rgba[4];
            paint_eval(paint, (double)ix + 0.5, (double)y + 0.5, rgba);
            blend_px(c, ix, y, rgba[0], rgba[1], rgba[2], rgba[3] * cov);
        }
    }
    free(rowcov);
    free(active);
    free(cross);
    free(edges);
    return 0;
}

/* ------------------------------------------------------------------------- */
/* Stroke (distance-field coverage stamping)                                 */
/* ------------------------------------------------------------------------- */

static inline double sstep_cov(double dist, double half) {
    /* dist = distance to shape boundary in px (positive inside); returns 0..1 */
    double v = 0.5 + dist;
    if (v < 0.0) return 0.0;
    if (v > 1.0) return 1.0;
    return v;
}

static void stamp_disc(float *cov, int bw, int bh, int bx, int by, double cx, double cy, double rad) {
    int x0 = (int)floor(cx - rad - 1.0) - bx;
    int x1 = (int)ceil(cx + rad + 1.0) - bx;
    int y0 = (int)floor(cy - rad - 1.0) - by;
    int y1 = (int)ceil(cy + rad + 1.0) - by;
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 >= bw) x1 = bw - 1;
    if (y1 >= bh) y1 = bh - 1;
    for (int yy = y0; yy <= y1; yy++) {
        double py = (double)(by + yy) + 0.5;
        for (int xx = x0; xx <= x1; xx++) {
            double px = (double)(bx + xx) + 0.5;
            double dx = px - cx, dy = py - cy;
            double d = sqrt(dx * dx + dy * dy);
            double v = sstep_cov(rad - d, rad);
            if (v > 0.0) {
                float *cell = &cov[(size_t)yy * (size_t)bw + (size_t)xx];
                if ((float)v > *cell) *cell = (float)v;
            }
        }
    }
}

static void stamp_segment(float *cov, int bw, int bh, int bx, int by,
                          double ax, double ay, double bxx, double byy,
                          double rad, int cap_start, int cap_end, int closed) {
    double dx = bxx - ax, dy = byy - ay;
    double len = sqrt(dx * dx + dy * dy);
    if (len < 1e-9) return;
    double tx = dx / len, ty = dy / len;
    double minx = (ax < bxx ? ax : bxx) - rad - 1.0;
    double maxx = (ax > bxx ? ax : bxx) + rad + 1.0;
    double miny = (ay < byy ? ay : byy) - rad - 1.0;
    double maxy = (ay > byy ? ay : byy) + rad + 1.0;
    int x0 = (int)floor(minx) - bx, x1 = (int)ceil(maxx) - bx;
    int y0 = (int)floor(miny) - by, y1 = (int)ceil(maxy) - by;
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 >= bw) x1 = bw - 1;
    if (y1 >= bh) y1 = bh - 1;
    int cs = closed ? 0 : cap_start;
    int ce = closed ? 0 : cap_end;
    if (cs == 1 && ce == 1) {
        for (int yy = y0; yy <= y1; yy++) {
            double py = (double)(by + yy) + 0.5;
            for (int xx = x0; xx <= x1; xx++) {
                double px = (double)(bx + xx) + 0.5;
                double rx = px - ax, ry = py - ay;
                double u = rx * tx + ry * ty;
                double v = -rx * ty + ry * tx;
                double du = 0.0;
                if (u < 0.0) du = -u;
                else if (u > len) du = u - len;
                double d = sqrt(du * du + v * v);
                double cv = rad - d;
                if (cv > -0.5) {
                    double vv = cv + 0.5;
                    if (vv > 1.0) vv = 1.0;
                    if (vv > 0.0) {
                        float *cell = &cov[(size_t)yy * (size_t)bw + (size_t)xx];
                        if ((float)vv > *cell) *cell = (float)vv;
                    }
                }
            }
        }
        return;
    }
    double u_lo = cs == 2 ? -rad : 0.0;
    double u_hi = len + (ce == 2 ? rad : 0.0);
    for (int yy = y0; yy <= y1; yy++) {
        double py = (double)(by + yy) + 0.5;
        for (int xx = x0; xx <= x1; xx++) {
            double px = (double)(bx + xx) + 0.5;
            double rx = px - ax, ry = py - ay;
            double u = rx * tx + ry * ty;
            double v = -rx * ty + ry * tx;
            double cu;
            if (u < u_lo) cu = 0.0;
            else if (u > u_hi) cu = 0.0;
            else {
                double edge = u - u_lo < u_hi - u ? u - u_lo : u_hi - u;
                cu = edge + 0.5;
                if (cu > 1.0) cu = 1.0;
            }
            if (cu <= 0.0) continue;
            double cv_v = rad - fabs(v) + 0.5;
            if (cv_v <= 0.0) continue;
            if (cv_v > 1.0) cv_v = 1.0;
            double cv = cu * cv_v;
            if (cv > 0.0) {
                float *cell = &cov[(size_t)yy * (size_t)bw + (size_t)xx];
                if ((float)cv > *cell) *cell = (float)cv;
            }
        }
    }
}

int rc_stroke(void *vc, const float *pts, int npts, int closed, float thickness,
              int cap, int join, const RcPaint *paint) {
    RcCanvas *c = (RcCanvas *)vc;
    if (!c || !pts || npts < 2 || thickness <= 0.0f) return 0;
    double rad = (double)thickness * 0.5;
    double minx = 1e30, miny = 1e30, maxx = -1e30, maxy = -1e30;
    for (int i = 0; i < npts; i++) {
        double x = pts[i * 2], y = pts[i * 2 + 1];
        if (x < minx) minx = x;
        if (x > maxx) maxx = x;
        if (y < miny) miny = y;
        if (y > maxy) maxy = y;
    }
    int bx = (int)floor(minx - rad - 1.0);
    int by = (int)floor(miny - rad - 1.0);
    int bx1 = (int)ceil(maxx + rad + 1.0);
    int by1 = (int)ceil(maxy + rad + 1.0);
    if (bx < 0) bx = 0;
    if (by < 0) by = 0;
    if (bx1 > c->w - 1) bx1 = c->w - 1;
    if (by1 > c->h - 1) by1 = c->h - 1;
    int bw = bx1 - bx + 1, bh = by1 - by + 1;
    if (bw <= 0 || bh <= 0) return 0;
    float *cov = (float *)calloc((size_t)bw * (size_t)bh, sizeof(float));
    if (!cov) return -1;
    int nseg = closed ? npts : npts - 1;
    for (int i = 0; i < nseg; i++) {
        int j = (i + 1) % npts;
        int cap_start = closed ? 0 : (i == 0 ? cap : 0);
        int cap_end = closed ? 0 : (i == nseg - 1 ? cap : 0);
        stamp_segment(cov, bw, bh, bx, by,
                      pts[i * 2], pts[i * 2 + 1], pts[j * 2], pts[j * 2 + 1],
                      rad, cap_start, cap_end, closed);
    }
    /* joins: stamp a disc at every interior vertex to close the wedge gaps
     * between segment boxes (Phase-1 approximation: all joins are rendered
     * round; miter/bevel sharp corners are slightly rounded). */
    (void)join;
    int njoins = closed ? npts : npts - 2;
    for (int k = 0; k < njoins; k++) {
        int vi = closed ? k : (k + 1);
        stamp_disc(cov, bw, bh, bx, by, pts[vi * 2], pts[vi * 2 + 1], rad);
    }
    for (int yy = 0; yy < bh; yy++) {
        int py = by + yy;
        for (int xx = 0; xx < bw; xx++) {
            double cv = (double)cov[(size_t)yy * (size_t)bw + (size_t)xx];
            if (cv <= 0.0) continue;
            if (cv > 1.0) cv = 1.0;
            int px = bx + xx;
            double rgba[4];
            paint_eval(paint, (double)px + 0.5, (double)py + 0.5, rgba);
            blend_px(c, px, py, rgba[0], rgba[1], rgba[2], rgba[3] * cv);
        }
    }
    free(cov);
    return 0;
}

int rc_get_rgba8(void *vc, unsigned char *out) {
    RcCanvas *c = (RcCanvas *)vc;
    if (!c || !out) return -1;
    size_t n = (size_t)c->w * (size_t)c->h * 4u;
    for (size_t i = 0; i < n; i++) {
        double v = (double)c->px[i];
        if (v < 0.0) v = 0.0;
        if (v > 1.0) v = 1.0;
        out[i] = (unsigned char)(v * 255.0 + 0.5);
    }
    return 0;
}

/* RGB24 output; alpha is composited over opaque black (canvas is already
 * straight RGBA, so out = rgb * a + 0 * (1 - a)). */
int rc_get_rgb24(void *vc, unsigned char *out) {
    RcCanvas *c = (RcCanvas *)vc;
    if (!c || !out) return -1;
    size_t n = (size_t)c->w * (size_t)c->h;
    for (size_t i = 0; i < n; i++) {
        double a = (double)c->px[i * 4 + 3];
        if (a < 0.0) a = 0.0;
        if (a > 1.0) a = 1.0;
        for (int k = 0; k < 3; k++) {
            double v = (double)c->px[i * 4 + k] * a;
            if (v < 0.0) v = 0.0;
            if (v > 1.0) v = 1.0;
            out[i * 3 + k] = (unsigned char)(v * 255.0 + 0.5);
        }
    }
    return 0;
}
