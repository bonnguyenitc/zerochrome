// Procedural multi-octave simplex-like/value-noise light leaks with hueShift and duration envelope.
// Outputs straight RGBA32 (alpha = coverage). Deterministic integer lattice hash (PCG-style).
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

static uint32_t hash2i(int x, int y, uint32_t seed) {
    uint32_t h = seed ^ 0x9E3779B9u;
    h = (h ^ (uint32_t)x) * 0x85EBCA6Bu;
    h ^= h >> 13;
    h = (h ^ (uint32_t)y) * 0xC2B2AE35u;
    h ^= h >> 16;
    return h;
}

static double hash_frac(int x, int y, uint32_t seed) {
    return (double)(hash2i(x, y, seed) & 0xFFFFFFu) / (double)0x1000000u;
}

static double smoothstep_d(double t) { return t * t * (3.0 - 2.0 * t); }

static double vnoise2(double x, double y, uint32_t seed) {
    int ix = (int)floor(x);
    int iy = (int)floor(y);
    double fx = x - floor(x);
    double fy = y - floor(y);
    double ux = smoothstep_d(fx), uy = smoothstep_d(fy);
    double a = hash_frac(ix, iy, seed);
    double b = hash_frac(ix + 1, iy, seed);
    double c = hash_frac(ix, iy + 1, seed);
    double d = hash_frac(ix + 1, iy + 1, seed);
    return (a * (1.0 - ux) + b * ux) * (1.0 - uy) + (c * (1.0 - ux) + d * ux) * uy;
}

static double fbm2(double x, double y, uint32_t seed) {
    double sum = 0.0, amp = 0.5, freq = 1.0, norm = 0.0;
    for (int o = 0; o < 3; o++) {
        sum += amp * vnoise2(x * freq, y * freq, seed + (uint32_t)(o * 1013u));
        norm += amp;
        amp *= 0.5;
        freq *= 2.03;
    }
    return sum / norm; // [0,1]
}

// Rotate RGB around neutral (1,1,1) axis via Rodrigues formula by angle_deg
static void hue_rotate_rgb(double r, double g, double b, double angle_deg, double *out) {
    double a = angle_deg * M_PI / 180.0;
    double k = 1.0 / sqrt(3.0);
    double ca = cos(a), sa = sin(a);
    // Rodrigues v*ca + (k x v)*sa + k*(k.v)*(1-ca)
    double kv = k * (r + g + b);
    double cx = k * b - k * g;   // k=(k,k,k), k cross v = (k*b - k*g, k*r - k*b, k*g - k*r)
    double cy = k * r - k * b;
    double cz = k * g - k * r;
    out[0] = r * ca + cx * sa + k * kv * (1.0 - ca);
    out[1] = g * ca + cy * sa + k * kv * (1.0 - ca);
    out[2] = b * ca + cz * sa + k * kv * (1.0 - ca);
}

static inline uint8_t c255(double v) {
    if (v < 0.0) return 0;
    if (v > 255.0) return 255;
    return (uint8_t)(v + 0.5);
}

void leak_render_rgba(uint8_t *out, int w, int h, double local_frame, double duration_in_frames,
                      uint32_t seed_u32, double hue_shift_deg, double intensity, int style, int envelope) {
    if (!out || w <= 0 || h <= 0) return;
    size_t nbytes = (size_t)w * (size_t)h * 4u;
    double t = (duration_in_frames > 0) ? (local_frame / duration_in_frames) : 0.5;
    if (envelope && (t <= 0.0 || t >= 1.0)) {
        memset(out, 0, nbytes);
        return;
    }
    double env = 1.0;
    if (envelope) {
        double s = sin(M_PI * t);
        if (s < 0.0) s = 0.0;
        double turb = 0.85 + 0.30 * fbm2(t * 5.0, 1.7, seed_u32 ^ 0xABCD1234u);
        env = pow(s, 1.35) * turb;
    }
    if (env <= 1e-6) { memset(out, 0, nbytes); return; }

    // Palette anchors (linear-ish RGB 0..255): 4 warm/cool filmic optical flares
    static const double pal_warm[4][3] = {
        {255.0, 150.0, 45.0}, {255.0, 70.0, 40.0}, {245.0, 70.0, 170.0}, {255.0, 215.0, 110.0}
    };
    static const double pal_aurora[4][3] = {
        {40.0, 230.0, 190.0}, {70.0, 140.0, 255.0}, {180.0, 90.0, 255.0}, {120.0, 250.0, 150.0}
    };
    const double (*pal)[3] = (style == 1) ? pal_aurora : pal_warm;

    double centers_x[4], centers_y[4], rx[4], ry[4], rot_col[4][3];
    for (int k = 0; k < 4; k++) {
        double base_x = 0.15 + 0.7 * hash_frac(k * 13 + 1, 7, seed_u32);
        double base_y = 0.15 + 0.7 * hash_frac(k * 17 + 3, 19, seed_u32);
        double phase = hash_frac(k * 29 + 5, 31, seed_u32) * 2.0 * M_PI;
        double orbit = 0.18 + 0.12 * (k & 1);
        centers_x[k] = base_x * w + sin(2.0 * M_PI * t + phase) * orbit * w;
        centers_y[k] = base_y * h + cos(1.5 * M_PI * t + phase) * orbit * h;
        double size_jit = 0.85 + 0.3 * hash_frac(k * 31 + 7, 43, seed_u32);
        rx[k] = w * (0.17 + 0.05 * (k % 3)) * size_jit;
        ry[k] = h * (0.20 + 0.06 * ((k + 1) % 3)) * size_jit;
        hue_rotate_rgb(pal[k][0], pal[k][1], pal[k][2], hue_shift_deg, rot_col[k]);
        for (int c = 0; c < 3; c++) if (rot_col[k][c] < 0.0) rot_col[k][c] = 0.0;
    }

    double freq_base = 2.4 / (double)(w > h ? w : h);
    for (int y = 0; y < h; y++) {
        for (int x = 0; x < w; x++) {
            double px = (double)x, py = (double)y;
            // Filmic domain warp via fbm2 turbulence
            double wx = (fbm2(px * freq_base, py * freq_base + t * 1.3, seed_u32 + 77u) - 0.5) * w * 0.32;
            double wy = (fbm2(px * freq_base + 11.3, py * freq_base + t * 1.1, seed_u32 + 191u) - 0.5) * h * 0.32;
            double xx = px + wx, yy = py + wy;
            double glow[3] = {0.0, 0.0, 0.0};
            double alpha_acc = 0.0;
            for (int k = 0; k < 4; k++) {
                double dx = (xx - centers_x[k]) / rx[k];
                double dy = (yy - centers_y[k]) / ry[k];
                double d2 = dx * dx + dy * dy;
                double core = exp(-d2 * 1.6);
                double halo = exp(-d2 * 0.45) * 0.55;
                double amp = (core + halo) * (0.8 + 0.2 * (double)k / 3.0);
                glow[0] += rot_col[k][0] * amp;
                glow[1] += rot_col[k][1] * amp;
                glow[2] += rot_col[k][2] * amp;
                alpha_acc += (core * 0.85 + halo * 0.45);
            }
            double scale = env * intensity * 0.85;
            size_t off = ((size_t)y * w + x) * 4u;
            out[off + 0] = c255(glow[0] * scale * 0.62);
            out[off + 1] = c255(glow[1] * scale * 0.62);
            out[off + 2] = c255(glow[2] * scale * 0.62);
            double a = alpha_acc * env * intensity * 130.0;
            out[off + 3] = c255(a > 215.0 ? 215.0 : a);
        }
    }
}

// Straight-alpha source-over compositing of overlay onto base RGB24 (or RGBA) buffer -> out RGB24.
void composite_over_rgb24(const uint8_t *base_rgb, const uint8_t *ov_rgba, uint8_t *out_rgb, int w, int h, int base_is_rgba) {
    for (size_t i = 0, n = (size_t)w * h; i < n; i++) {
        double a = ov_rgba[i * 4 + 3] / 255.0;
        for (int c = 0; c < 3; c++) {
            double bg = base_rgb[i * (base_is_rgba ? 4 : 3) + c];
            double fg = ov_rgba[i * 4 + c];
            out_rgb[i * 3 + c] = c255(fg * a + bg * (1.0 - a));
        }
    }
}
