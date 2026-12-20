/*
 * remotion-rattle C-ABI bridge implementation.
 * See include/remotion_rattle.h for the public contract.
 */
#define _GNU_SOURCE 1
#include "remotion_rattle.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#include <zlib.h>

#define RR_VERSION_STRING "remotion-rattle-bridge 0.1.0 (ABI 1)"
#define RR_STDERR_CAPTURE_CAP (2u * 1024u * 1024u)
#define RR_PNG_ZLEVEL 0 /* stored deflate blocks: ~memcpy speed, valid PNG */

/* ------------------------------------------------------------------ */
/* Small utilities                                                     */
/* ------------------------------------------------------------------ */

static pthread_once_t g_sigpipe_once = PTHREAD_ONCE_INIT;

static void install_sigpipe_ignore(void) {
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = SIG_IGN;
    sigemptyset(&sa.sa_mask);
    (void)sigaction(SIGPIPE, &sa, NULL);
}

static void ensure_sigpipe(void) {
    (void)pthread_once(&g_sigpipe_once, install_sigpipe_ignore);
}

static void set_err(char *buf, size_t cap, const char *msg) {
    if (buf != NULL && cap > 0) {
        snprintf(buf, cap, "%s", msg != NULL ? msg : "");
    }
}

static void set_errf(char *buf, size_t cap, const char *fmt, ...) {
    if (buf != NULL && cap > 0) {
        va_list ap;
        va_start(ap, fmt);
        vsnprintf(buf, cap, fmt, ap);
        va_end(ap);
    }
}

typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
} ByteBuf;

static int bb_reserve(ByteBuf *b, size_t need) {
    if (need <= b->cap) {
        return 0;
    }
    size_t nc = b->cap > 0 ? b->cap : 4096;
    while (nc < need) {
        if (nc > SIZE_MAX / 2) {
            nc = need;
            break;
        }
        nc *= 2;
    }
    uint8_t *p = (uint8_t *)realloc(b->data, nc);
    if (p == NULL) {
        return -1;
    }
    b->data = p;
    b->cap = nc;
    return 0;
}

static int bb_append(ByteBuf *b, const void *src, size_t n) {
    if (n == 0) {
        return 0;
    }
    if (b->len > SIZE_MAX - n) {
        return -1;
    }
    if (bb_reserve(b, b->len + n) != 0) {
        return -1;
    }
    memcpy(b->data + b->len, src, n);
    b->len += n;
    return 0;
}

static void bb_free(ByteBuf *b) {
    free(b->data);
    b->data = NULL;
    b->len = 0;
    b->cap = 0;
}

/* ------------------------------------------------------------------ */
/* Version / free                                                      */
/* ------------------------------------------------------------------ */

const char *rr_version(void) {
    return RR_VERSION_STRING;
}

int rr_abi_version(void) {
    return RR_ABI_VERSION;
}

void rr_free(void *ptr) {
    free(ptr);
}

/* ------------------------------------------------------------------ */
/* .rscene CONFIG parsing (last valid CONFIG wins, defaults 640x360)   */
/* ------------------------------------------------------------------ */

static int is_hspace(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\r';
}

static int is_ws(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

static int is_digit(unsigned char c) {
    return c >= '0' && c <= '9';
}

/* Parse a signed decimal integer starting at *pos (skipping hspace).
 * Returns 1 on success, 0 if no integer is present or overflow. */
static int parse_i64(const char *s, size_t len, size_t *pos, int64_t *out) {
    size_t p = *pos;
    while (p < len && is_hspace((unsigned char)s[p])) {
        p++;
    }
    if (p >= len) {
        return 0;
    }
    int neg = 0;
    if (s[p] == '-') {
        neg = 1;
        p++;
    }
    if (p >= len || !is_digit((unsigned char)s[p])) {
        return 0;
    }
    uint64_t v = 0;
    while (p < len && is_digit((unsigned char)s[p])) {
        unsigned d = (unsigned)(s[p] - '0');
        if (v > (uint64_t)(INT64_MAX - 9) / 10u) {
            return 0;
        }
        v = v * 10u + d;
        p++;
    }
    if (neg) {
        *out = -(int64_t)v;
    } else {
        *out = (int64_t)v;
    }
    *pos = p;
    return 1;
}

static int parse_config_impl(const char *scene, size_t len,
                             uint32_t *ow, uint32_t *oh,
                             uint32_t *ofps, uint32_t *odur) {
    uint32_t w = 640, h = 360, fps = 30, dur = 120;
    if (scene == NULL) {
        return -1;
    }
    size_t i = 0;
    while (i < len) {
        size_t ls = i;
        size_t le = i;
        while (le < len && scene[le] != '\n') {
            le++;
        }
        i = (le < len) ? le + 1 : le;
        size_t p = ls;
        while (p < le && is_hspace((unsigned char)scene[p])) {
            p++;
        }
        if (p >= le || scene[p] == '#') {
            continue;
        }
        size_t ws = p;
        while (p < le && !is_ws((unsigned char)scene[p])) {
            p++;
        }
        if (p - ws != 6 || memcmp(scene + ws, "CONFIG", 6) != 0) {
            continue;
        }
        int64_t v[4] = {0, 0, 0, 0};
        int got = 0;
        size_t q = p;
        while (got < 4) {
            int64_t val = 0;
            if (!parse_i64(scene, le, &q, &val)) {
                break;
            }
            v[got++] = val;
        }
        if (got < 4) {
            continue;
        }
        if (v[0] < 1 || v[1] < 1 || v[2] < 1 || v[3] < 1) {
            continue;
        }
        if (v[0] > 2147483647LL || v[1] > 2147483647LL || v[2] > 1000000LL ||
            v[3] > 4294967295LL) {
            continue;
        }
        w = (uint32_t)v[0];
        h = (uint32_t)v[1];
        fps = (uint32_t)v[2];
        dur = (uint32_t)v[3];
    }
    if (ow != NULL) *ow = w;
    if (oh != NULL) *oh = h;
    if (ofps != NULL) *ofps = fps;
    if (odur != NULL) *odur = dur;
    return 0;
}

int rr_parse_config(const char *scene_utf8, size_t scene_len,
                    uint32_t *out_w, uint32_t *out_h,
                    uint32_t *out_fps, uint32_t *out_duration) {
    if (scene_utf8 == NULL || out_w == NULL || out_h == NULL ||
        out_fps == NULL || out_duration == NULL) {
        return RR_ERR_INVALID_ARG;
    }
    (void)parse_config_impl(scene_utf8, scene_len, out_w, out_h, out_fps,
                            out_duration);
    return RR_OK;
}

/* ------------------------------------------------------------------ */
/* Scene input preparation                                             */
/* ------------------------------------------------------------------ */

/* Mirrors props.rt is_dsl_input() so the engine selects DSL mode. */
static int scene_is_dsl_detectable(const char *s, size_t len) {
    size_t p = 0;
    while (p < len && is_ws((unsigned char)s[p])) {
        p++;
    }
    if (p >= len) {
        return 0;
    }
    if (s[p] == '#') {
        return 1;
    }
    static const char *const keywords[] = {"RSCENE", "RENDER", "CONFIG"};
    for (size_t k = 0; k < sizeof(keywords) / sizeof(keywords[0]); k++) {
        size_t kl = strlen(keywords[k]);
        if (len - p >= kl && memcmp(s + p, keywords[k], kl) == 0) {
            int boundary = (len - p == kl) || is_ws((unsigned char)s[p + kl]);
            if (boundary) {
                return 1;
            }
        }
    }
    static const char *const prefixes[] = {
        "BG ",      "GLOW ",     "RECT ",     "CIRCLE ", "STAR ",
        "RING ",    "BAR ",      "BLUR ",     "IMG ",    "MESH_BG ",
        "SPRITE ",  "VTEXT ",    "CAPTION ",  "NOISE "};
    for (size_t k = 0; k < sizeof(prefixes) / sizeof(prefixes[0]); k++) {
        size_t kl = strlen(prefixes[k]);
        if (len - p >= kl && memcmp(s + p, prefixes[k], kl) == 0) {
            return 1;
        }
    }
    return 0;
}

static int build_scene_input(const char *scene, size_t len, uint32_t start,
                             uint32_t end, ByteBuf *out) {
    char tail[80];
    int n = snprintf(tail, sizeof(tail), "\nRENDER raw %u %u\n",
                     (unsigned)start, (unsigned)end);
    if (n < 0 || (size_t)n >= sizeof(tail)) {
        return -1;
    }
    if (len > SIZE_MAX - 64 || len + (size_t)n + 8 > SIZE_MAX) {
        return -1;
    }
    if (!scene_is_dsl_detectable(scene, len)) {
        if (bb_append(out, "RSCENE\n", 7) != 0) {
            return -1;
        }
    }
    if (bb_append(out, scene, len) != 0) {
        return -1;
    }
    if (bb_append(out, tail, (size_t)n) != 0) {
        return -1;
    }
    return 0;
}

static int frame_bytes_for(uint32_t w, uint32_t h, size_t *out) {
    if (w == 0 || h == 0) {
        return -1;
    }
    uint64_t px = (uint64_t)w * (uint64_t)h;
    if (px > (uint64_t)SIZE_MAX / 3u) {
        return -1;
    }
    size_t fb = (size_t)(px * 3u);
    if (fb == 0) {
        return -1;
    }
    *out = fb;
    return 0;
}

/* ------------------------------------------------------------------ */
/* Engine process driver                                               */
/* ------------------------------------------------------------------ */

/* Sink returns 0 to continue; non-zero aborts (reported as RR_ERR_CANCELLED
 * unless caller sets its own failure flag). */
typedef int (*stream_sink)(const uint8_t *data, size_t len, void *user);

static int spawn_render_stream(const char *scene, size_t scene_len,
                               const char *asset_root, uint32_t start,
                               uint32_t end, stream_sink sink, void *sink_ud,
                               rr_cancel_callback cancel_cb, void *cancel_ud,
                               uint64_t *out_stdout_bytes, char *err_buf,
                               size_t err_cap) {
    ensure_sigpipe();
    if (err_buf != NULL && err_cap > 0) err_buf[0] = '\0';

    ByteBuf input = {0};
    if (build_scene_input(scene, scene_len, start, end, &input) != 0) {
        bb_free(&input);
        set_err(err_buf, err_cap, "out of memory building renderer input");
        return RR_ERR_NOMEM;
    }

    int in_pipe[2] = {-1, -1};
    int out_pipe[2] = {-1, -1};
    int err_pipe[2] = {-1, -1};
    if (pipe(in_pipe) != 0 || pipe(out_pipe) != 0 || pipe(err_pipe) != 0) {
        if (in_pipe[0] >= 0) { close(in_pipe[0]); close(in_pipe[1]); }
        if (out_pipe[0] >= 0) { close(out_pipe[0]); close(out_pipe[1]); }
        if (err_pipe[0] >= 0) { close(err_pipe[0]); close(err_pipe[1]); }
        bb_free(&input);
        set_err(err_buf, err_cap, "pipe() failed");
        return RR_ERR_IO;
    }

    const char *bin = getenv("REMOTION_RATTLE_BIN");
    if (bin == NULL || bin[0] == '\0') {
        bin = RR_DEFAULT_BINARY;
    }

    pid_t pid = fork();
    if (pid < 0) {
        close(in_pipe[0]); close(in_pipe[1]);
        close(out_pipe[0]); close(out_pipe[1]);
        close(err_pipe[0]); close(err_pipe[1]);
        bb_free(&input);
        set_err(err_buf, err_cap, "fork() failed");
        return RR_ERR_SPAWN;
    }
    if (pid == 0) {
        if (dup2(in_pipe[0], STDIN_FILENO) < 0 ||
            dup2(out_pipe[1], STDOUT_FILENO) < 0 ||
            dup2(err_pipe[1], STDERR_FILENO) < 0) {
            _exit(126);
        }
        close(in_pipe[0]); close(in_pipe[1]);
        close(out_pipe[0]); close(out_pipe[1]);
        close(err_pipe[0]); close(err_pipe[1]);
        char *argv[5];
        int ai = 0;
        argv[ai++] = (char *)bin;
        if (asset_root != NULL && asset_root[0] != '\0') {
            argv[ai++] = (char *)"--asset-root";
            argv[ai++] = (char *)asset_root;
        }
        argv[ai] = NULL;
        execv(bin, argv);
        const char msg[] =
            "remotion-rattle executable not found or not executable\n";
        ssize_t ignored = write(STDERR_FILENO, msg, sizeof(msg) - 1u);
        (void)ignored;
        _exit(127);
    }

    /* Parent */
    close(in_pipe[0]);
    close(out_pipe[1]);
    close(err_pipe[1]);

    size_t off = 0;
    while (off < input.len) {
        ssize_t wn = write(in_pipe[1], input.data + off, input.len - off);
        if (wn < 0) {
            if (errno == EINTR) {
                continue;
            }
            break; /* EPIPE etc: child exited early; stderr reports why */
        }
        off += (size_t)wn;
    }
    close(in_pipe[1]);
    bb_free(&input);

    ByteBuf err = {0};
    uint64_t stdout_bytes = 0;
    int open_out = 1;
    int open_err = 1;
    int sink_stopped = 0;
    int poll_failed = 0;
    uint8_t rbuf[65536];

    while (open_out || open_err) {
        if (cancel_cb != NULL && cancel_cb(cancel_ud)) {
            sink_stopped = 1;
            break;
        }
        struct pollfd fds[2];
        fds[0].fd = open_out ? out_pipe[0] : -1;
        fds[0].events = POLLIN;
        fds[0].revents = 0;
        fds[1].fd = open_err ? err_pipe[0] : -1;
        fds[1].events = POLLIN;
        fds[1].revents = 0;
        int pr = poll(fds, 2, 100);
        if (pr < 0) {
            if (errno == EINTR) {
                continue;
            }
            poll_failed = 1;
            break;
        }
        if (pr == 0) {
            continue;
        }
        if (open_out && (fds[0].revents & (POLLIN | POLLHUP | POLLERR))) {
            ssize_t rn = read(out_pipe[0], rbuf, sizeof(rbuf));
            if (rn > 0) {
                stdout_bytes += (uint64_t)rn;
                if (sink != NULL &&
                    sink(rbuf, (size_t)rn, sink_ud) != 0) {
                    sink_stopped = 1;
                    break;
                }
            } else if (rn == 0) {
                open_out = 0;
                close(out_pipe[0]);
                out_pipe[0] = -1;
            } else if (errno != EINTR) {
                open_out = 0;
                close(out_pipe[0]);
                out_pipe[0] = -1;
            }
        }
        if (open_err && (fds[1].revents & (POLLIN | POLLHUP | POLLERR))) {
            ssize_t rn = read(err_pipe[0], rbuf, sizeof(rbuf));
            if (rn > 0) {
                if (err.len < RR_STDERR_CAPTURE_CAP) {
                    size_t keep = (size_t)rn;
                    if (err.len + keep > RR_STDERR_CAPTURE_CAP) {
                        keep = RR_STDERR_CAPTURE_CAP - err.len;
                    }
                    (void)bb_append(&err, rbuf, keep);
                }
            } else if (rn == 0) {
                open_err = 0;
                close(err_pipe[0]);
                err_pipe[0] = -1;
            } else if (errno != EINTR) {
                open_err = 0;
                close(err_pipe[0]);
                err_pipe[0] = -1;
            }
        }
    }

    if (sink_stopped || poll_failed) {
        kill(pid, SIGKILL);
        int st = 0;
        while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {
        }
        if (out_pipe[0] >= 0) close(out_pipe[0]);
        if (err_pipe[0] >= 0) close(err_pipe[0]);
        bb_free(&err);
        if (sink_stopped) {
            if (cancel_cb != NULL && cancel_cb(cancel_ud)) {
                set_err(err_buf, err_cap, "render cancelled");
            } else {
                set_err(err_buf, err_cap, "render aborted by frame callback");
            }
            return RR_ERR_CANCELLED;
        }
        set_err(err_buf, err_cap, "poll() failed while reading renderer");
        return RR_ERR_IO;
    }

    int status = 0;
    pid_t wr;
    do {
        wr = waitpid(pid, &status, 0);
    } while (wr < 0 && errno == EINTR);
    if (wr < 0) {
        bb_free(&err);
        set_err(err_buf, err_cap, "waitpid() failed");
        return RR_ERR_IO;
    }

    if (!(WIFEXITED(status) && WEXITSTATUS(status) == 0)) {
        if (err.len > 0) {
            if (err_buf != NULL && err_cap > 0) {
                size_t n = err.len < err_cap - 1 ? err.len : err_cap - 1;
                memcpy(err_buf, err.data, n);
                err_buf[n] = '\0';
            }
        } else if (WIFSIGNALED(status)) {
            set_errf(err_buf, err_cap,
                     "renderer terminated by signal %d", WTERMSIG(status));
        } else {
            set_errf(err_buf, err_cap, "renderer exited with code %d",
                     WIFEXITED(status) ? WEXITSTATUS(status) : -1);
        }
        bb_free(&err);
        return RR_ERR_CHILD;
    }
    bb_free(&err);
    if (err_buf != NULL && err_cap > 0) err_buf[0] = '\0';
    if (out_stdout_bytes != NULL) {
        *out_stdout_bytes = stdout_bytes;
    }
    return RR_OK;
}

/* ------------------------------------------------------------------ */
/* PNG encoding                                                        */
/* ------------------------------------------------------------------ */

static void put_be32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static void png_chunk_hdr(uint8_t *dst, uint32_t len, const char type[4]) {
    put_be32(dst, len);
    memcpy(dst + 4, type, 4);
}

static uint32_t png_crc(const uint8_t *type_and_data, size_t len) {
    uLong crc = crc32(0L, Z_NULL, 0);
    crc = crc32(crc, type_and_data, (uInt)len);
    return (uint32_t)(crc & 0xffffffffUL);
}

int rr_encode_png_rgb24(const uint8_t *rgb24, uint32_t width, uint32_t height,
                        uint8_t **out_png, size_t *out_png_len,
                        char *err_buf, size_t err_cap) {
    if (err_buf != NULL && err_cap > 0) err_buf[0] = '\0';
    if (rgb24 == NULL || out_png == NULL || out_png_len == NULL ||
        width == 0 || height == 0) {
        set_err(err_buf, err_cap, "invalid argument to rr_encode_png_rgb24");
        return RR_ERR_INVALID_ARG;
    }
    *out_png = NULL;
    *out_png_len = 0;

    uint64_t w = (uint64_t)width;
    uint64_t h = (uint64_t)height;
    uint64_t row_bytes = 1u + w * 3u;
    if (row_bytes > (uint64_t)SIZE_MAX) {
        set_err(err_buf, err_cap, "image dimensions overflow");
        return RR_ERR_INVALID_ARG;
    }
    if (h > (uint64_t)SIZE_MAX / row_bytes) {
        set_err(err_buf, err_cap, "image dimensions overflow");
        return RR_ERR_INVALID_ARG;
    }
    size_t raw_len = (size_t)(h * row_bytes);
    uint8_t *raw = (uint8_t *)malloc(raw_len);
    if (raw == NULL) {
        set_err(err_buf, err_cap, "out of memory allocating PNG scanlines");
        return RR_ERR_NOMEM;
    }
    uint64_t src_row = w * 3u;
    for (uint32_t y = 0; y < height; y++) {
        uint8_t *dst = raw + (size_t)y * (size_t)row_bytes;
        dst[0] = 0; /* filter: None */
        memcpy(dst + 1, rgb24 + (size_t)y * (size_t)src_row, (size_t)src_row);
    }

    uLongf comp_cap = compressBound((uLong)raw_len);
    if (comp_cap > (uLong)SIZE_MAX / 2) {
        free(raw);
        set_err(err_buf, err_cap, "image too large");
        return RR_ERR_INVALID_ARG;
    }
    uint8_t *comp = (uint8_t *)malloc((size_t)comp_cap);
    if (comp == NULL) {
        free(raw);
        set_err(err_buf, err_cap, "out of memory allocating PNG deflate buffer");
        return RR_ERR_NOMEM;
    }
    uLongf comp_len = comp_cap;
    int zrc = compress2(comp, &comp_len, raw, (uLong)raw_len, RR_PNG_ZLEVEL);
    free(raw);
    if (zrc != Z_OK) {
        free(comp);
        set_errf(err_buf, err_cap, "zlib compress2 failed (%d)", zrc);
        return RR_ERR_PNG;
    }

    /* signature(8) + IHDR(25) + IDAT(12+comp_len) + IEND(12) */
    size_t total = 8u + 25u + 12u + (size_t)comp_len + 12u;
    uint8_t *png = (uint8_t *)malloc(total);
    if (png == NULL) {
        free(comp);
        set_err(err_buf, err_cap, "out of memory allocating PNG output");
        return RR_ERR_NOMEM;
    }
    size_t p = 0;
    static const uint8_t sig[8] = {137, 80, 78, 71, 13, 10, 26, 10};
    memcpy(png + p, sig, 8);
    p += 8;

    uint8_t ihdr[13];
    put_be32(ihdr + 0, width);
    put_be32(ihdr + 4, height);
    ihdr[8] = 8;  /* bit depth */
    ihdr[9] = 2;  /* colour type: truecolour RGB */
    ihdr[10] = 0; /* compression */
    ihdr[11] = 0; /* filter */
    ihdr[12] = 0; /* interlace */
    png_chunk_hdr(png + p, 13, "IHDR");
    memcpy(png + p + 8, ihdr, 13);
    put_be32(png + p + 21, png_crc(png + p + 4, 17));
    p += 25;

    png_chunk_hdr(png + p, (uint32_t)comp_len, "IDAT");
    memcpy(png + p + 8, comp, (size_t)comp_len);
    put_be32(png + p + 8 + (size_t)comp_len,
             png_crc(png + p + 4, 4u + (size_t)comp_len));
    p += 12u + (size_t)comp_len;
    free(comp);

    png_chunk_hdr(png + p, 0, "IEND");
    put_be32(png + p + 8, png_crc(png + p + 4, 4));
    p += 12;

    *out_png = png;
    *out_png_len = total;
    return RR_OK;
}

/* ------------------------------------------------------------------ */
/* Still frame rendering                                               */
/* ------------------------------------------------------------------ */

typedef struct {
    uint8_t *dst;
    size_t cap;
    size_t written;
    int overflow;
} RawSink;

static int raw_sink_fn(const uint8_t *data, size_t len, void *user) {
    RawSink *s = (RawSink *)user;
    if (len > s->cap - s->written) {
        s->overflow = 1;
        return 1;
    }
    memcpy(s->dst + s->written, data, len);
    s->written += len;
    return 0;
}

int rr_render_still_raw(const char *scene_utf8, size_t scene_len,
                        const char *asset_root_or_null, uint32_t frame,
                        uint32_t *out_w, uint32_t *out_h,
                        uint8_t *out_pixels, size_t out_cap,
                        size_t *out_written, char *err_buf, size_t err_cap) {
    if (err_buf != NULL && err_cap > 0) err_buf[0] = '\0';
    if (scene_utf8 == NULL || out_w == NULL || out_h == NULL ||
        out_pixels == NULL) {
        set_err(err_buf, err_cap, "invalid argument to rr_render_still_raw");
        return RR_ERR_INVALID_ARG;
    }
    uint32_t w = 640, h = 360, fps = 30, dur = 120;
    (void)parse_config_impl(scene_utf8, scene_len, &w, &h, &fps, &dur);
    *out_w = w;
    *out_h = h;
    size_t expected = 0;
    if (frame_bytes_for(w, h, &expected) != 0) {
        set_err(err_buf, err_cap, "invalid frame dimensions in CONFIG");
        return RR_ERR_CONFIG;
    }
    if (out_written != NULL) {
        *out_written = expected;
    }
    if (out_cap < expected) {
        set_errf(err_buf, err_cap,
                 "output buffer too small: need %zu bytes, got %zu", expected,
                 out_cap);
        return RR_ERR_BUFFER_TOO_SMALL;
    }
    if (frame >= dur) {
        set_errf(err_buf, err_cap, "frame %u out of range (duration %u)",
                 (unsigned)frame, (unsigned)dur);
        return RR_ERR_INVALID_ARG;
    }
    RawSink sink = {out_pixels, out_cap, 0, 0};
    uint64_t got = 0;
    int rc = spawn_render_stream(scene_utf8, scene_len, asset_root_or_null,
                                 frame, frame + 1u, raw_sink_fn, &sink, NULL,
                                 NULL, &got, err_buf, err_cap);
    if (rc != RR_OK) {
        return rc;
    }
    if (sink.overflow) {
        set_err(err_buf, err_cap, "renderer output exceeded expected frame size");
        return RR_ERR_BUFFER_TOO_SMALL;
    }
    if (got != (uint64_t)expected || sink.written != expected) {
        set_errf(err_buf, err_cap,
                 "truncated frame: expected %zu bytes, renderer produced %llu",
                 expected, (unsigned long long)got);
        return RR_ERR_TRUNCATED;
    }
    return RR_OK;
}

int rr_render_still_alloc(const char *scene_utf8, size_t scene_len,
                          const char *asset_root_or_null, uint32_t frame,
                          uint32_t *out_w, uint32_t *out_h,
                          uint8_t **out_rgb24, size_t *out_len,
                          char *err_buf, size_t err_cap) {
    if (err_buf != NULL && err_cap > 0) err_buf[0] = '\0';
    if (scene_utf8 == NULL || out_w == NULL || out_h == NULL ||
        out_rgb24 == NULL || out_len == NULL) {
        set_err(err_buf, err_cap, "invalid argument to rr_render_still_alloc");
        return RR_ERR_INVALID_ARG;
    }
    *out_rgb24 = NULL;
    *out_len = 0;
    uint32_t w = 640, h = 360, fps = 30, dur = 120;
    (void)parse_config_impl(scene_utf8, scene_len, &w, &h, &fps, &dur);
    if (frame >= dur) {
        *out_w = w;
        *out_h = h;
        set_errf(err_buf, err_cap, "frame %u out of range (duration %u)",
                 (unsigned)frame, (unsigned)dur);
        return RR_ERR_INVALID_ARG;
    }
    size_t expected = 0;
    if (frame_bytes_for(w, h, &expected) != 0) {
        set_err(err_buf, err_cap, "invalid frame dimensions in CONFIG");
        return RR_ERR_CONFIG;
    }
    uint8_t *buf = (uint8_t *)malloc(expected);
    if (buf == NULL) {
        set_err(err_buf, err_cap, "out of memory allocating frame buffer");
        return RR_ERR_NOMEM;
    }
    size_t written = 0;
    int rc = rr_render_still_raw(scene_utf8, scene_len, asset_root_or_null,
                                 frame, out_w, out_h, buf, expected, &written,
                                 err_buf, err_cap);
    if (rc != RR_OK) {
        free(buf);
        return rc;
    }
    *out_rgb24 = buf;
    *out_len = written;
    return RR_OK;
}

int rr_render_still_png(const char *scene_utf8, size_t scene_len,
                        const char *asset_root_or_null, uint32_t frame,
                        uint8_t **out_png, size_t *out_png_len,
                        uint32_t *out_w, uint32_t *out_h,
                        char *err_buf, size_t err_cap) {
    if (err_buf != NULL && err_cap > 0) err_buf[0] = '\0';
    if (out_png == NULL || out_png_len == NULL) {
        set_err(err_buf, err_cap, "invalid argument to rr_render_still_png");
        return RR_ERR_INVALID_ARG;
    }
    *out_png = NULL;
    *out_png_len = 0;
    uint8_t *raw = NULL;
    size_t raw_len = 0;
    uint32_t w = 0, h = 0;
    int rc = rr_render_still_alloc(scene_utf8, scene_len, asset_root_or_null,
                                   frame, &w, &h, &raw, &raw_len, err_buf,
                                   err_cap);
    if (rc != RR_OK) {
        return rc;
    }
    if (out_w != NULL) *out_w = w;
    if (out_h != NULL) *out_h = h;
    rc = rr_encode_png_rgb24(raw, w, h, out_png, out_png_len, err_buf, err_cap);
    free(raw);
    return rc;
}

int rr_render_still_png_file(const char *scene_utf8, size_t scene_len,
                             const char *asset_root_or_null, uint32_t frame,
                             const char *out_path,
                             uint32_t *out_w, uint32_t *out_h,
                             char *err_buf, size_t err_cap) {
    if (err_buf != NULL && err_cap > 0) err_buf[0] = '\0';
    if (out_path == NULL || out_path[0] == '\0') {
        set_err(err_buf, err_cap, "invalid output path");
        return RR_ERR_INVALID_ARG;
    }
    uint8_t *png = NULL;
    size_t png_len = 0;
    uint32_t w = 0, h = 0;
    int rc = rr_render_still_png(scene_utf8, scene_len, asset_root_or_null,
                                 frame, &png, &png_len, &w, &h, err_buf,
                                 err_cap);
    if (rc != RR_OK) {
        return rc;
    }
    FILE *f = fopen(out_path, "wb");
    if (f == NULL) {
        set_errf(err_buf, err_cap, "cannot open output file '%s': %s", out_path,
                 strerror(errno));
        free(png);
        return RR_ERR_IO;
    }
    size_t wrote = fwrite(png, 1, png_len, f);
    int close_rc = fclose(f);
    free(png);
    if (wrote != png_len || close_rc != 0) {
        set_errf(err_buf, err_cap, "failed writing PNG to '%s'", out_path);
        return RR_ERR_IO;
    }
    if (out_w != NULL) *out_w = w;
    if (out_h != NULL) *out_h = h;
    return RR_OK;
}

/* ------------------------------------------------------------------ */
/* Streaming frames pipe                                               */
/* ------------------------------------------------------------------ */

typedef struct {
    uint8_t *frame;
    size_t frame_bytes;
    size_t pos;
    uint32_t w;
    uint32_t h;
    uint32_t next_frame;
    uint32_t end_frame;
    rr_frame_callback cb;
    void *cb_ud;
    int overflow;
    int callback_stopped;
} FramePipeState;

static int frame_pipe_sink(const uint8_t *data, size_t len, void *user) {
    FramePipeState *st = (FramePipeState *)user;
    size_t off = 0;
    while (off < len) {
        size_t remain_in_frame = st->frame_bytes - st->pos;
        size_t take = len - off;
        if (take > remain_in_frame) {
            take = remain_in_frame;
        }
        memcpy(st->frame + st->pos, data + off, take);
        st->pos += take;
        off += take;
        if (st->pos == st->frame_bytes) {
            if (st->next_frame >= st->end_frame) {
                st->overflow = 1;
                return 1;
            }
            if (st->cb != NULL) {
                int cbrc = st->cb(st->frame, st->w, st->h, st->next_frame,
                                  st->cb_ud);
                if (cbrc != 0) {
                    st->callback_stopped = 1;
                    return 1;
                }
            }
            st->next_frame++;
            st->pos = 0;
        }
    }
    return 0;
}

int rr_render_frames_pipe(const char *scene_utf8, size_t scene_len,
                          const char *asset_root_or_null,
                          uint32_t start_frame, uint32_t end_frame,
                          rr_frame_callback frame_cb,
                          rr_cancel_callback cancel_cb, void *user_data,
                          char *err_buf, size_t err_cap) {
    if (err_buf != NULL && err_cap > 0) err_buf[0] = '\0';
    if (scene_utf8 == NULL) {
        set_err(err_buf, err_cap, "invalid scene argument");
        return RR_ERR_INVALID_ARG;
    }
    if (end_frame <= start_frame) {
        set_err(err_buf, err_cap,
                "invalid frame range: end must be greater than start");
        return RR_ERR_INVALID_ARG;
    }
    uint32_t w = 640, h = 360, fps = 30, dur = 120;
    (void)parse_config_impl(scene_utf8, scene_len, &w, &h, &fps, &dur);
    size_t frame_bytes = 0;
    if (frame_bytes_for(w, h, &frame_bytes) != 0) {
        set_err(err_buf, err_cap, "invalid frame dimensions in CONFIG");
        return RR_ERR_CONFIG;
    }
    if (start_frame >= dur) {
        set_errf(err_buf, err_cap, "frame %u out of range (duration %u)",
                 (unsigned)start_frame, (unsigned)dur);
        return RR_ERR_INVALID_ARG;
    }
    uint32_t effective_end = end_frame > dur ? dur : end_frame;
    if (effective_end != end_frame) {
        set_errf(err_buf, err_cap,
                 "frame range end %u exceeds duration %u", (unsigned)end_frame,
                 (unsigned)dur);
        return RR_ERR_INVALID_ARG;
    }
    uint64_t expected_frames = (uint64_t)end_frame - (uint64_t)start_frame;
    if (expected_frames > (uint64_t)SIZE_MAX / frame_bytes) {
        set_err(err_buf, err_cap, "frame range size overflow");
        return RR_ERR_INVALID_ARG;
    }
    uint64_t expected_bytes = expected_frames * (uint64_t)frame_bytes;
    uint8_t *frame = (uint8_t *)malloc(frame_bytes);
    if (frame == NULL) {
        set_err(err_buf, err_cap, "out of memory allocating frame buffer");
        return RR_ERR_NOMEM;
    }
    FramePipeState st;
    memset(&st, 0, sizeof(st));
    st.frame = frame;
    st.frame_bytes = frame_bytes;
    st.w = w;
    st.h = h;
    st.next_frame = start_frame;
    st.end_frame = end_frame;
    st.cb = frame_cb;
    st.cb_ud = user_data;

    uint64_t got = 0;
    int rc = spawn_render_stream(scene_utf8, scene_len, asset_root_or_null,
                                 start_frame, end_frame, frame_pipe_sink, &st,
                                 cancel_cb, user_data, &got, err_buf, err_cap);
    free(frame);
    if (rc == RR_ERR_CANCELLED) {
        if (st.overflow) {
            set_err(err_buf, err_cap,
                    "renderer produced more frames than requested");
            return RR_ERR_TRUNCATED;
        }
        if (st.callback_stopped) {
            set_err(err_buf, err_cap, "render cancelled by frame callback");
        }
        return rc;
    }
    if (rc != RR_OK) {
        return rc;
    }
    if (st.overflow || st.pos != 0 || st.next_frame != end_frame ||
        got != expected_bytes) {
        set_errf(err_buf, err_cap,
                 "truncated frame stream: expected %llu bytes, got %llu",
                 (unsigned long long)expected_bytes,
                 (unsigned long long)got);
        return RR_ERR_TRUNCATED;
    }
    return RR_OK;
}
