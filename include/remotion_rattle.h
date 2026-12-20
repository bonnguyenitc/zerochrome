/*
 * remotion-rattle C-ABI bridge
 * ----------------------------
 * Thin, bounds-checked C bridge that drives the native `remotion-rattle` ELF
 * (Rattle v5 `.rscene` engine) via pipes and encodes RGB24 frames to PNG in
 * process.  All functions are re-entrant / thread-safe: no mutable global
 * state is shared between calls (only a one-time SIGPIPE ignore installed via
 * pthread_once).
 *
 * Memory ownership:
 *   - Buffers returned through `uint8_t **out_*` are allocated with malloc()
 *     and MUST be released with rr_free().
 *   - Caller-provided buffers are never overrun; `out_*` lengths are exact.
 *
 * Error handling:
 *   - Every function returns RR_OK (0) on success or a negative RR_ERR_* code.
 *   - `err_buf` (when non-NULL and err_cap > 0) always receives a NUL-terminated
 *     human/machine readable message; on renderer failure it contains the
 *     engine's NDJSON diagnostics (possibly multiple lines) verbatim.
 */
#ifndef REMOTION_RATTLE_H
#define REMOTION_RATTLE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define RR_ABI_VERSION 1

/* Default engine executable; override with REMOTION_RATTLE_BIN env var. */
#ifndef RR_DEFAULT_BINARY
#define RR_DEFAULT_BINARY "/home/antigravity/remotion-rattle/build/remotion-rattle"
#endif

/* Return codes (all failures are negative). */
#define RR_OK 0
#define RR_ERR_INVALID_ARG (-1)
#define RR_ERR_SPAWN (-2)
#define RR_ERR_CHILD (-3)
#define RR_ERR_TRUNCATED (-4)
#define RR_ERR_BUFFER_TOO_SMALL (-5)
#define RR_ERR_NOMEM (-6)
#define RR_ERR_CANCELLED (-7)
#define RR_ERR_IO (-8)
#define RR_ERR_CONFIG (-9)
#define RR_ERR_PNG (-10)

/*
 * Per-frame callback for rr_render_frames_pipe().
 * `rgb24` points at width*height*3 bytes valid only for the duration of the
 * callback.  `frame_index` is the absolute scene frame index.
 * Return 0 to continue, non-zero to abort rendering (RR_ERR_CANCELLED).
 */
typedef int (*rr_frame_callback)(const uint8_t *rgb24, uint32_t width,
                                 uint32_t height, uint32_t frame_index,
                                 void *user_data);

/*
 * Cancellation callback polled between frame chunks and periodically while
 * the engine is busy.  Return 0 to continue, non-zero to cancel.
 */
typedef int (*rr_cancel_callback)(void *user_data);

/* Library version string, e.g. "remotion-rattle-bridge 0.1.0 (ABI 1)". */
const char *rr_version(void);
int rr_abi_version(void);

/* Release any buffer returned by this library (NULL is a no-op). */
void rr_free(void *ptr);

/*
 * Parse the last valid `CONFIG <w> <h> <fps> <duration>` line of a `.rscene`
 * buffer (defaults 640 360 30 120, matching the engine).  Never fails when
 * scene is non-NULL; returns RR_OK.
 */
int rr_parse_config(const char *scene_utf8, size_t scene_len,
                    uint32_t *out_w, uint32_t *out_h,
                    uint32_t *out_fps, uint32_t *out_duration);

/*
 * Render one frame (RGB24) into caller-provided `out_pixels` (capacity
 * `out_cap`).  `*out_w`/`*out_h` receive scene dimensions; `*out_written`
 * receives total frame bytes (when non-NULL).  If `out_cap` is too small,
 * returns RR_ERR_BUFFER_TOO_SMALL and sets `*out_written` to the required size.
 */
int rr_render_still_raw(const char *scene_utf8, size_t scene_len,
                        const char *asset_root_or_null, uint32_t frame,
                        uint32_t *out_w, uint32_t *out_h,
                        uint8_t *out_pixels, size_t out_cap, size_t *out_written,
                        char *err_buf, size_t err_cap);

/*
 * Render one frame and return a malloc'd RGB24 buffer (`rr_free` it).
 */
int rr_render_still_alloc(const char *scene_utf8, size_t scene_len,
                          const char *asset_root_or_null, uint32_t frame,
                          uint32_t *out_w, uint32_t *out_h,
                          uint8_t **out_rgb24, size_t *out_len,
                          char *err_buf, size_t err_cap);

/*
 * Render one frame and return a malloc'd PNG buffer (`rr_free` it).
 * PNG is lossless RGB 8-bit with fast stored-block zlib encoding.
 */
int rr_render_still_png(const char *scene_utf8, size_t scene_len,
                        const char *asset_root_or_null, uint32_t frame,
                        uint8_t **out_png, size_t *out_png_len,
                        uint32_t *out_w, uint32_t *out_h,
                        char *err_buf, size_t err_cap);

/*
 * Render one frame as PNG and write it to `out_path` (overwrites).
 */
int rr_render_still_png_file(const char *scene_utf8, size_t scene_len,
                             const char *asset_root_or_null, uint32_t frame,
                             const char *out_path,
                             uint32_t *out_w, uint32_t *out_h,
                             char *err_buf, size_t err_cap);

/*
 * Encode a caller-owned RGB24 buffer into a malloc'd PNG buffer (`rr_free`).
 */
int rr_encode_png_rgb24(const uint8_t *rgb24, uint32_t width, uint32_t height,
                        uint8_t **out_png, size_t *out_png_len,
                        char *err_buf, size_t err_cap);

/*
 * Stream frames [start_frame, end_frame) in a single engine invocation.
 * `frame_cb` is invoked once per complete frame (may be NULL to validate and
 * discard frames).  `cancel_cb` is polled periodically and between frames.
 * Guarantees the engine produced exactly the requested number of frames.
 */
int rr_render_frames_pipe(const char *scene_utf8, size_t scene_len,
                          const char *asset_root_or_null,
                          uint32_t start_frame, uint32_t end_frame,
                          rr_frame_callback frame_cb,
                          rr_cancel_callback cancel_cb,
                          void *user_data,
                          char *err_buf, size_t err_cap);

#ifdef __cplusplus
}
#endif

#endif /* REMOTION_RATTLE_H */
