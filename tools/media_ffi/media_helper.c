/*
 * media_helper.c — small C-ABI helper for the Rattle media bridge.
 *
 * No libav* development headers/libs are installed on the devbox kernel image,
 * so the streaming codec bridge drives the system `ffmpeg`/`ffprobe` binaries
 * over rawvideo pipes directly into/out of Rattle-owned buffers.  This shared
 * library provides the bounds-checked C-ABI buffer validation + fast pixel
 * statistics + digest used by media_bridge.py (loaded through ctypes).
 *
 * Build:
 *   gcc -O3 -shared -fPIC -o build/librr_media_bridge.so media_helper.c
 */
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#if defined(__GNUC__)
#define RR_EXPORT __attribute__((visibility("default")))
#else
#define RR_EXPORT
#endif

/* Validate that an RGBA32 buffer can hold width*height*4 bytes without
 * integer overflow and that the caller-provided length is large enough.
 * Returns 0 on success, negative error code otherwise:
 *   -1 invalid dimensions, -2 null buffer, -3 overflow, -4 short buffer. */
RR_EXPORT int rr_check_rgba_buffer(const uint8_t *buf, uint64_t buf_len,
                                   uint32_t width, uint32_t height)
{
    if (width == 0 || height == 0)
        return -1;
    uint64_t w = (uint64_t)width;
    uint64_t h = (uint64_t)height;
    if (w > (UINT64_MAX / 4u) / h)
        return -3;
    uint64_t need = w * h * 4u;
    if (need > UINT64_MAX / 2u)
        return -3;
    if (buf == NULL)
        return -2;
    if (buf_len < need)
        return -4;
    return 0;
}

/* Validate an arbitrary sized raw frame (channels = 3 for RGB24, 4 for RGBA). */
RR_EXPORT int rr_check_raw_buffer(const uint8_t *buf, uint64_t buf_len,
                                  uint32_t width, uint32_t height,
                                  uint32_t channels)
{
    if (width == 0 || height == 0 || (channels != 3 && channels != 4))
        return -1;
    uint64_t w = (uint64_t)width;
    uint64_t h = (uint64_t)height;
    if (w > (UINT64_MAX / (uint64_t)channels) / h)
        return -3;
    uint64_t need = w * h * (uint64_t)channels;
    if (buf == NULL)
        return -2;
    if (buf_len < need)
        return -4;
    return 0;
}

/* Compute min/max alpha, count of alpha==0 and alpha==255 pixels over n RGBA
 * pixels.  Out pointers may be NULL. Returns 0 on success, -1 on null buf. */
RR_EXPORT int rr_alpha_stats(const uint8_t *rgba, uint64_t n_pixels,
                             uint32_t *out_min, uint32_t *out_max,
                             uint64_t *out_zero, uint64_t *out_full)
{
    if (rgba == NULL)
        return -1;
    uint32_t mn = 255, mx = 0;
    uint64_t zero = 0, full = 0;
    for (uint64_t i = 0; i < n_pixels; i++) {
        uint32_t a = rgba[i * 4u + 3u];
        if (a < mn)
            mn = a;
        if (a > mx)
            mx = a;
        if (a == 0)
            zero++;
        if (a == 255)
            full++;
    }
    if (n_pixels == 0) {
        mn = 0;
    }
    if (out_min)
        *out_min = mn;
    if (out_max)
        *out_max = mx;
    if (out_zero)
        *out_zero = zero;
    if (out_full)
        *out_full = full;
    return 0;
}

/* FNV-1a 64-bit digest (fast deterministic content fingerprint for tests). */
RR_EXPORT uint64_t rr_fnv1a64(const uint8_t *buf, uint64_t len)
{
    uint64_t h = 1469598103934665603ULL;
    if (buf == NULL)
        return 0;
    for (uint64_t i = 0; i < len; i++) {
        h ^= (uint64_t)buf[i];
        h *= 1099511628211ULL;
    }
    return h;
}

/* Region alpha statistics: given an RGBA buffer and a per-pixel classification
 * computed in Python is overkill; this helper scans alpha values in a caller
 * supplied rectangular region [x0,x1) x [y0,y1) with a horizontal stride. */
RR_EXPORT int rr_rect_alpha_stats(const uint8_t *rgba, uint32_t width,
                                  uint32_t height, uint32_t x0, uint32_t y0,
                                  uint32_t x1, uint32_t y1, uint32_t *out_min,
                                  uint32_t *out_max, uint64_t *out_count)
{
    if (rgba == NULL)
        return -1;
    if (x1 > width || y1 > height || x0 >= x1 || y0 >= y1)
        return -1;
    uint32_t mn = 255, mx = 0;
    uint64_t cnt = 0;
    for (uint32_t y = y0; y < y1; y++) {
        const uint8_t *row = rgba + ((size_t)y * width + x0) * 4u;
        for (uint32_t x = x0; x < x1; x++) {
            uint32_t a = row[x * 4u + 3u];
            if (a < mn)
                mn = a;
            if (a > mx)
                mx = a;
            cnt++;
        }
    }
    if (out_min)
        *out_min = mn;
    if (out_max)
        *out_max = mx;
    if (out_count)
        *out_count = cnt;
    return 0;
}
