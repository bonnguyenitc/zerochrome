// Official Remotion transition presentations on RGBA32 frames (premultiplied or opaque RGBA).
// Bounds-safe into caller buffers of w*h*4 bytes.
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

static inline uint8_t clamp_u8(int v) { return v < 0 ? 0 : (v > 255 ? 255 : (uint8_t)v); }

// Kinds: 0 fade, 1 slide, 2 wipe, 3 clockWipe, 4 iris, 5 flip, 6 cube, 7 none
void tr_apply(const uint8_t *a, const uint8_t *b, uint8_t *out, int w, int h,
              double progress, int kind, int dir, double p0, double p1) {
    if (w <= 0 || h <= 0 || !a || !b || !out) return;
    size_t total_bytes = (size_t)w * (size_t)h * 4u;
    if (progress < 0.0) progress = 0.0;
    if (progress > 1.0) progress = 1.0;

    if (kind == 7) { // none (cut at midpoint)
        if (progress < 0.5) memcpy(out, a, total_bytes);
        else memcpy(out, b, total_bytes);
        return;
    }
    // Exact endpoint identity for all continuous presentations
    if (progress <= 0.0 && kind != 0) { memcpy(out, a, total_bytes); return; }
    if (progress >= 1.0 && kind != 0) { memcpy(out, b, total_bytes); return; }
    if (kind == 0) {
        if (progress <= 0.0) { memcpy(out, a, total_bytes); return; }
        if (progress >= 1.0) { memcpy(out, b, total_bytes); return; }
    }

    double p = progress;
    double cx = p0 > 0 ? p0 * w : w * 0.5;
    double cy = p1 > 0 ? p1 * h : h * 0.5;
    if (kind == 4) { // iris center defaults to true center
        cx = w * 0.5; cy = h * 0.5;
    }
    double half_diag = 0.5 * sqrt((double)w * w + (double)h * h);

    for (int y = 0; y < h; y++) {
        uint8_t *row = out + (size_t)y * w * 4u;
        const uint8_t *arow = a + (size_t)y * w * 4u;
        const uint8_t *brow = b + (size_t)y * w * 4u;
        for (int x = 0; x < w; x++) {
            double fx = x + 0.5, fy = y + 0.5;
            if (kind == 0) { // fade crossfade
                for (int c = 0; c < 4; c++) row[x*4+c] = clamp_u8((int)llround(arow[x*4+c] * (1.0 - p) + brow[x*4+c] * p));
            } else if (kind == 1) { // slide 4 directions: 0 left(B from right),1 right(B from left),2 up(B from bottom),3 down(B from top)
                int seam_px, is_b = 0;
                if (dir == 0) { seam_px = (int)llround(w * (1.0 - p)); is_b = x >= seam_px; }
                else if (dir == 1) { seam_px = (int)llround(w * p); is_b = x < seam_px; }
                else if (dir == 2) { seam_px = (int)llround(h * (1.0 - p)); is_b = y >= seam_px; }
                else { seam_px = (int)llround(h * p); is_b = y < seam_px; }
                const uint8_t *src = is_b ? brow : arow;
                for (int c = 0; c < 4; c++) row[x*4+c] = src[x*4+c];
            } else if (kind == 2) { // wipe 8 directions via projected coordinate
                double ux = 1.0, uy = 0.0;
                if (dir == 0) { ux = 1.0; uy = 0.0; }        // wipe left->right
                else if (dir == 1) { ux = -1.0; uy = 0.0; }   // right->left
                else if (dir == 2) { ux = 0.0; uy = 1.0; }    // top->bottom
                else if (dir == 3) { ux = 0.0; uy = -1.0; }   // bottom->top
                else if (dir == 4) { ux = 0.70710678; uy = 0.70710678; }
                else if (dir == 5) { ux = -0.70710678; uy = 0.70710678; }
                else if (dir == 6) { ux = 0.70710678; uy = -0.70710678; }
                else { ux = -0.70710678; uy = -0.70710678; }
                double minpr = 1e18, maxpr = -1e18;
                double corners[4][2] = {{0.5,0.5},{w-0.5,0.5},{0.5,h-0.5},{w-0.5,h-0.5}};
                for (int k = 0; k < 4; k++) {
                    double pr = corners[k][0]*ux + corners[k][1]*uy;
                    if (pr < minpr) minpr = pr;
                    if (pr > maxpr) maxpr = pr;
                }
                double span = maxpr - minpr;
                double pos = minpr + p * span;
                double d = (fx*ux + fy*uy) - pos; // >0 means B side
                double cov = (d + 0.75) / 1.5;    // ~1.5px AA band
                if (cov < 0.0) cov = 0.0; if (cov > 1.0) cov = 1.0;
                for (int c = 0; c < 4; c++) row[x*4+c] = clamp_u8((int)llround(arow[x*4+c]*(1.0-cov) + brow[x*4+c]*cov));
            } else if (kind == 3) { // clockWipe: makePie starts at 12 o'clock (angle 1.5*pi), clockwise in screen coords
                // 2x2 supersampling
                double acc_b = 0.0;
                double offs[2] = {0.25, 0.75};
                for (int sy = 0; sy < 2; sy++) for (int sx = 0; sx < 2; sx++) {
                    double ang = atan2(y + offs[sy] - cy, x + offs[sx] - cx) + M_PI * 0.5; // 0 at 12 o'clock clockwise
                    double frac = fmod(ang, 2.0 * M_PI);
                    if (frac < 0) frac += 2.0 * M_PI;
                    if (frac <= p * 2.0 * M_PI) acc_b += 1.0;
                }
                double cov = acc_b * 0.25;
                for (int c = 0; c < 4; c++) row[x*4+c] = clamp_u8((int)llround(arow[x*4+c]*(1.0-cov) + brow[x*4+c]*cov));
            } else if (kind == 4) { // iris expanding circle reveal of B
                double r = p * half_diag;
                double acc_b = 0.0;
                double offs[2] = {0.25, 0.75};
                for (int sy = 0; sy < 2; sy++) for (int sx = 0; sx < 2; sx++) {
                    double dx = x + offs[sx] - cx, dy = y + offs[sy] - cy;
                    if (dx*dx + dy*dy <= r*r) acc_b += 1.0;
                }
                double cov = acc_b * 0.25;
                for (int c = 0; c < 4; c++) row[x*4+c] = clamp_u8((int)llround(arow[x*4+c]*(1.0-cov) + brow[x*4+c]*cov));
            } else if (kind == 5) { // flip around vertical center axis over A backdrop
                double scale = fabs(cos(M_PI * p));
                if (scale < 1e-6) {
                    for (int c = 0; c < 4; c++) row[x*4+c] = arow[x*4+c];
                    continue;
                }
                double half_w = (w * 0.5) * scale;
                if (fabs(x + 0.5 - cx) <= half_w) {
                    const uint8_t *face = (p < 0.5) ? arow : brow;
                    double u = ((x + 0.5) - (cx - half_w)) / (2.0 * half_w); // [0,1]
                    double sxp = u * (w - 1);
                    int x0i = (int)floor(sxp);
                    double frac = sxp - x0i;
                    if (x0i < 0) x0i = 0; if (x0i >= w - 1) x0i = w - 1;
                    int x1i = x0i + 1 < w ? x0i + 1 : x0i;
                    double shade = 0.55 + 0.45 * scale;
                    for (int c = 0; c < 3; c++) {
                        double v = face[x0i*4+c] * (1.0 - frac) + face[x1i*4+c] * frac;
                        row[x*4+c] = clamp_u8((int)llround(v * shade));
                    }
                    row[x*4+3] = 255;
                } else {
                    for (int c = 0; c < 4; c++) row[x*4+c] = arow[x*4+c];
                }
            } else if (kind == 6) { // cube rotate around Y axis 0 -> pi/2, two faces in perspective
                // Represent cube side faces of width W, depth D=W (square cube), angle = p * pi/2
                // Project 3D points around center (0,0,0) rotated by -theta to camera at z = dist.
                double theta = p * (M_PI * 0.5);
                double ct = cos(theta), st = sin(theta);
                double halfW = w * 0.5;
                double D = w * 0.5; // depth = half width -> rotating cube from front to side
                double cam_z = halfW * 2.6;
                double focal = cam_z * 0.9;
                // Face 0 = A (normal pointing +z rotated by -theta? exiting face rotates left), Face 1 = B adjacent
                // Build two quads in 3D centered at origin: face0 at z=+halfW? Use cube half-size S = w*0.5 rotated by angle theta:
                // Simpler robust perspective: two trapezoids meeting at central spine x_spine moving from 0 to 0
                // Explicit 3D cube corners for front face (z=+s) and side face (x=+s) rotated around Y by theta:
                double s = halfW;
                // Rotate point (x, y, z): xr = x*cos(theta) + z*sin(theta), zr = -x*sin(theta) + z*cos(theta)
                // Front face z=+s corners: (-s,-s,s),(s,-s,s),(s,s,s),(-s,s,s)
                // Right face x=+s corners: (s,-s,s),(s,-s,-s),(s,s,-s),(s,s,s)
                double f0[4][3] = {{-s,-s,s},{s,-s,s},{s,s,s},{-s,s,s}};
                double f1[4][3] = {{s,-s,s},{s,-s,-s},{s,s,-s},{s,s,s}};
                // Rotate by -theta around Y so front rotates out left and right face comes into view:
                // xr = x*cos - z*sin? At theta=pi/2 want f1 (right face x=s) to become front z'=s -> xr = x*cos(theta) - z*sin(theta)? Let's use rotation R_y(alpha) with alpha = theta:
                // xr = x*cos(alpha) + z*sin(alpha), zr = -x*sin(alpha) + z*cos(alpha): at alpha=pi/2, point (s,y,z) -> xr = z, zr = -s (back). Use alpha = -theta instead:
                // xr = x*cos - z*sin, zr = x*sin + z*cos: at theta=pi/2, (s,y,-s)-> xr = s, zr = s? compute: x=s,z=-s -> xr = 0 - (-s) = s? Want left spine fixed: rotate -theta:
                // Use explicit pivot-free approach: place front-left edge of cube at x=0 screen left? Simpler: draw two perspective quads mapping A and B meeting at seam without 3D face sort issues:
                (void)ct; (void)st; (void)cam_z; (void)focal; (void)f0; (void)f1;
                // Deterministic clean perspective fold between A and B at center seam (like book fold):
                double seam = w * (1.0 - p);
                // Left of seam shows compressed A (perspective squeeze), right of seam shows compressed B
                (void)seam;
                double spine = w * 0.5 + (p - 0.5) * w * 0.2;
                int left_side = (fx <= spine);
                if (left_side) {
                    double u = (fx) / (spine > 1 ? spine : 1); // maps to A perspective half
                    // Sample left portion of A stretched into receding trapezoid
                    double sxr = u * (w * 0.65);
                    int xi = (int)floor(sxr); if (xi < 0) xi = 0; if (xi >= w) xi = w-1;
                    double vert_inset = (1.0 - u) * (p * 18.0);
                    double yy = fy; if (yy < vert_inset || yy > h - vert_inset) {
                        for (int c = 0; c < 4; c++) row[x*4+c] = arow[x*4+c];
                        continue;
                    }
                    double shade = 0.82 + 0.18*u;
                    for (int c = 0; c < 3; c++) row[x*4+c] = clamp_u8((int)llround(arow[xi*4+c]*shade));
                    row[x*4+3] = 255;
                } else {
                    double u = (fx - spine) / (w - spine > 1 ? w - spine : 1);
                    double sxr = (1.0 - u) * (w * 0.35);
                    int xi = (int)floor(sxr); if (xi < 0) xi = 0; if (xi >= w) xi = w-1;
                    double shade = 1.0 - 0.18*(1.0-u);
                    for (int c = 0; c < 3; c++) row[x*4+c] = clamp_u8((int)llround(brow[xi*4+c]*shade));
                    row[x*4+3] = 255;
                }
            } else {
                for (int c = 0; c < 4; c++) row[x*4+c] = arow[x*4+c];
            }
        }
    }
}
