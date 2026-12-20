/*
 * remotion-rattle N-API native addon.
 *
 * Exposes synchronous native primitives backed by the C-ABI bridge.  The
 * JavaScript layer (packages/renderer/index.js) wraps these in idiomatic
 * Promise/async APIs with AbortSignal support.
 */
#define NAPI_VERSION 8
#include <node_api.h>

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "remotion_rattle.h"

/* ------------------------------------------------------------------ */
/* N-API helpers                                                       */
/* ------------------------------------------------------------------ */

static int get_string_alloc(napi_env env, napi_value val, char **out,
                            size_t *out_len) {
    *out = NULL;
    if (out_len != NULL) *out_len = 0;
    napi_valuetype t;
    if (napi_typeof(env, val, &t) != napi_ok) return -1;
    if (t == napi_undefined || t == napi_null) return 0;
    if (t != napi_string) return -1;
    size_t len = 0;
    if (napi_get_value_string_utf8(env, val, NULL, 0, &len) != napi_ok) {
        return -1;
    }
    char *buf = (char *)malloc(len + 1);
    if (buf == NULL) return -1;
    size_t copied = 0;
    if (napi_get_value_string_utf8(env, val, buf, len + 1, &copied) != napi_ok) {
        free(buf);
        return -1;
    }
    buf[copied] = '\0';
    *out = buf;
    if (out_len != NULL) *out_len = copied;
    return 0;
}

static int get_u32(napi_env env, napi_value val, int has_default,
                   uint32_t defval, uint32_t *out) {
    napi_valuetype t;
    if (napi_typeof(env, val, &t) != napi_ok) return -1;
    if (t == napi_undefined || t == napi_null) {
        if (has_default) {
            *out = defval;
            return 0;
        }
        return -1;
    }
    if (t != napi_number) return -1;
    double d = 0;
    if (napi_get_value_double(env, val, &d) != napi_ok) return -1;
    if (d < 0 || d > 4294967295.0) return -1;
    *out = (uint32_t)d;
    return 0;
}

static void throw_err_with_code(napi_env env, const char *msg,
                                const char *code) {
    napi_value nmsg = NULL, nerr = NULL, ncode = NULL;
    napi_create_string_utf8(env, msg != NULL && msg[0] ? msg : "error",
                            NAPI_AUTO_LENGTH, &nmsg);
    napi_create_error(env, NULL, nmsg, &nerr);
    if (code != NULL) {
        napi_create_string_utf8(env, code, NAPI_AUTO_LENGTH, &ncode);
        napi_set_named_property(env, nerr, "code", ncode);
    }
    napi_throw(env, nerr);
}

static int get_args(napi_env env, napi_callback_info info, size_t max_args,
                    napi_value *argv, size_t *argc_out) {
    size_t argc = max_args;
    if (napi_get_cb_info(env, info, &argc, argv, NULL, NULL) != napi_ok) {
        return -1;
    }
    if (argc_out != NULL) *argc_out = argc;
    return 0;
}

/* ------------------------------------------------------------------ */
/* nativeVersion() -> string                                           */
/* ------------------------------------------------------------------ */

static napi_value nativeVersion(napi_env env, napi_callback_info info) {
    (void)info;
    napi_value out = NULL;
    napi_create_string_utf8(env, rr_version(), NAPI_AUTO_LENGTH, &out);
    return out;
}

/* ------------------------------------------------------------------ */
/* nativeRenderStillPng(scene, frame=0, assetRoot=null)                */
/*   -> { data: Buffer, width, height }                                */
/* ------------------------------------------------------------------ */

static napi_value nativeRenderStillPng(napi_env env,
                                       napi_callback_info info) {
    napi_value argv[3];
    size_t argc = 0;
    if (get_args(env, info, 3, argv, &argc) != 0 || argc < 1) {
        throw_err_with_code(env, "nativeRenderStillPng requires scene string",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    char *scene = NULL;
    size_t scene_len = 0;
    if (get_string_alloc(env, argv[0], &scene, &scene_len) != 0 || scene == NULL) {
        free(scene);
        throw_err_with_code(env, "scene must be a string", "ERR_INVALID_ARG");
        return NULL;
    }
    uint32_t frame = 0;
    if (argc >= 2 && get_u32(env, argv[1], 1, 0, &frame) != 0) {
        free(scene);
        throw_err_with_code(env, "frame must be a non-negative integer",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    char *asset_root = NULL;
    if (argc >= 3 && get_string_alloc(env, argv[2], &asset_root, NULL) != 0) {
        free(scene);
        free(asset_root);
        throw_err_with_code(env, "assetRoot must be a string or null",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    char err[8192];
    err[0] = '\0';
    uint8_t *png = NULL;
    size_t png_len = 0;
    uint32_t w = 0, h = 0;
    int rc = rr_render_still_png(scene, scene_len, asset_root, frame, &png,
                                 &png_len, &w, &h, err, sizeof(err));
    free(scene);
    free(asset_root);
    if (rc != RR_OK) {
        rr_free(png);
        throw_err_with_code(env, err[0] ? err : "renderStill failed",
                            "ERR_RENDER");
        return NULL;
    }
    napi_value obj = NULL, buf = NULL, jw = NULL, jh = NULL;
    napi_create_object(env, &obj);
    napi_create_buffer_copy(env, png_len, png, NULL, &buf);
    napi_create_uint32(env, w, &jw);
    napi_create_uint32(env, h, &jh);
    napi_set_named_property(env, obj, "data", buf);
    napi_set_named_property(env, obj, "width", jw);
    napi_set_named_property(env, obj, "height", jh);
    rr_free(png);
    return obj;
}

/* ------------------------------------------------------------------ */
/* nativeRenderStillRaw(scene, frame=0, assetRoot=null)                */
/*   -> { data: Buffer RGB24, width, height }                          */
/* ------------------------------------------------------------------ */

static napi_value nativeRenderStillRaw(napi_env env,
                                       napi_callback_info info) {
    napi_value argv[3];
    size_t argc = 0;
    if (get_args(env, info, 3, argv, &argc) != 0 || argc < 1) {
        throw_err_with_code(env, "nativeRenderStillRaw requires scene string",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    char *scene = NULL;
    size_t scene_len = 0;
    if (get_string_alloc(env, argv[0], &scene, &scene_len) != 0 || scene == NULL) {
        free(scene);
        throw_err_with_code(env, "scene must be a string", "ERR_INVALID_ARG");
        return NULL;
    }
    uint32_t frame = 0;
    if (argc >= 2 && get_u32(env, argv[1], 1, 0, &frame) != 0) {
        free(scene);
        throw_err_with_code(env, "frame must be a non-negative integer",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    char *asset_root = NULL;
    if (argc >= 3 && get_string_alloc(env, argv[2], &asset_root, NULL) != 0) {
        free(scene);
        free(asset_root);
        throw_err_with_code(env, "assetRoot must be a string or null",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    char err[8192];
    err[0] = '\0';
    uint8_t *raw = NULL;
    size_t raw_len = 0;
    uint32_t w = 0, h = 0;
    int rc = rr_render_still_alloc(scene, scene_len, asset_root, frame, &w, &h,
                                   &raw, &raw_len, err, sizeof(err));
    free(scene);
    free(asset_root);
    if (rc != RR_OK) {
        rr_free(raw);
        throw_err_with_code(env, err[0] ? err : "renderStill failed",
                            "ERR_RENDER");
        return NULL;
    }
    napi_value obj = NULL, buf = NULL, jw = NULL, jh = NULL;
    napi_create_object(env, &obj);
    napi_create_buffer_copy(env, raw_len, raw, NULL, &buf);
    napi_create_uint32(env, w, &jw);
    napi_create_uint32(env, h, &jh);
    napi_set_named_property(env, obj, "data", buf);
    napi_set_named_property(env, obj, "width", jw);
    napi_set_named_property(env, obj, "height", jh);
    rr_free(raw);
    return obj;
}

/* ------------------------------------------------------------------ */
/* nativeEncodePng(rgbBuffer, width, height) -> Buffer PNG              */
/* ------------------------------------------------------------------ */

static napi_value nativeEncodePng(napi_env env, napi_callback_info info) {
    napi_value argv[3];
    size_t argc = 0;
    if (get_args(env, info, 3, argv, &argc) != 0 || argc < 3) {
        throw_err_with_code(env,
                            "nativeEncodePng(rgbBuffer, width, height) expects 3 arguments",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    bool is_buf = false;
    if (napi_is_buffer(env, argv[0], &is_buf) != napi_ok || !is_buf) {
        if (napi_is_typedarray(env, argv[0], &is_buf) != napi_ok || !is_buf) {
            throw_err_with_code(env, "first argument must be a Buffer",
                                "ERR_INVALID_ARG");
            return NULL;
        }
    }
    void *data = NULL;
    size_t data_len = 0;
    if (napi_get_buffer_info(env, argv[0], &data, &data_len) != napi_ok) {
        napi_typedarray_type tat;
        napi_value ab;
        size_t byte_offset = 0;
        if (napi_get_typedarray_info(env, argv[0], &tat, &data_len, &data, &ab,
                                     &byte_offset) != napi_ok) {
            throw_err_with_code(env, "cannot access buffer data",
                                "ERR_INVALID_ARG");
            return NULL;
        }
    }
    uint32_t w = 0, h = 0;
    if (get_u32(env, argv[1], 0, 0, &w) != 0 ||
        get_u32(env, argv[2], 0, 0, &h) != 0 || w == 0 || h == 0) {
        throw_err_with_code(env, "width and height must be positive integers",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    if ((uint64_t)w * (uint64_t)h * 3u > (uint64_t)data_len) {
        throw_err_with_code(env, "RGB buffer too small for given dimensions",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    char err[4096];
    err[0] = '\0';
    uint8_t *png = NULL;
    size_t png_len = 0;
    int rc = rr_encode_png_rgb24((const uint8_t *)data, w, h, &png, &png_len,
                                 err, sizeof(err));
    if (rc != RR_OK) {
        rr_free(png);
        throw_err_with_code(env, err[0] ? err : "encodePng failed",
                            "ERR_ENCODE");
        return NULL;
    }
    napi_value out = NULL;
    napi_create_buffer_copy(env, png_len, png, NULL, &out);
    rr_free(png);
    return out;
}

/* ------------------------------------------------------------------ */
/* nativeRenderFramesSync(scene, start, end, assetRoot, cb)            */
/*   -> { frames, width, height }                                      */
/* ------------------------------------------------------------------ */

typedef struct {
    napi_env env;
    napi_value cb;
    int has_cb;
    uint32_t count;
    int js_exception;
    int user_cancelled;
} FrameCbCtx;

static int addon_frame_cb(const uint8_t *rgb24, uint32_t width,
                          uint32_t height, uint32_t frame_index,
                          void *user_data) {
    FrameCbCtx *ctx = (FrameCbCtx *)user_data;
    ctx->count++;
    if (!ctx->has_cb) {
        return 0;
    }
    napi_env env = ctx->env;
    napi_value buf = NULL;
    size_t bytes = (size_t)width * (size_t)height * 3u;
    if (napi_create_buffer_copy(env, bytes, rgb24, NULL, &buf) != napi_ok) {
        ctx->js_exception = 1;
        return 1;
    }
    napi_value jidx = NULL, jw = NULL, jh = NULL;
    napi_create_uint32(env, frame_index, &jidx);
    napi_create_uint32(env, width, &jw);
    napi_create_uint32(env, height, &jh);
    napi_value args[4] = {buf, jidx, jw, jh};
    napi_value global = NULL, result = NULL;
    napi_get_global(env, &global);
    napi_status st = napi_call_function(env, global, ctx->cb, 4, args, &result);
    if (st != napi_ok) {
        bool pending = false;
        napi_is_exception_pending(env, &pending);
        if (!pending) {
            ctx->js_exception = 1;
        }
        return 1;
    }
    bool stop = false;
    napi_value coerced = NULL;
    if (napi_coerce_to_bool(env, result, &coerced) == napi_ok) {
        napi_get_value_bool(env, coerced, &stop);
    }
    if (stop) {
        ctx->user_cancelled = 1;
        return 1;
    }
    return 0;
}

static napi_value nativeRenderFramesSync(napi_env env,
                                         napi_callback_info info) {
    napi_value argv[5];
    size_t argc = 0;
    if (get_args(env, info, 5, argv, &argc) != 0 || argc < 3) {
        throw_err_with_code(
            env, "nativeRenderFramesSync(scene, start, end, assetRoot, cb)",
            "ERR_INVALID_ARG");
        return NULL;
    }
    char *scene = NULL;
    size_t scene_len = 0;
    if (get_string_alloc(env, argv[0], &scene, &scene_len) != 0 || scene == NULL) {
        free(scene);
        throw_err_with_code(env, "scene must be a string", "ERR_INVALID_ARG");
        return NULL;
    }
    uint32_t start = 0, end = 0;
    if (get_u32(env, argv[1], 0, 0, &start) != 0 ||
        get_u32(env, argv[2], 0, 0, &end) != 0) {
        free(scene);
        throw_err_with_code(env, "start/end must be non-negative integers",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    char *asset_root = NULL;
    if (argc >= 4 && get_string_alloc(env, argv[3], &asset_root, NULL) != 0) {
        free(scene);
        free(asset_root);
        throw_err_with_code(env, "assetRoot must be a string or null",
                            "ERR_INVALID_ARG");
        return NULL;
    }
    napi_valuetype cbtype = napi_undefined;
    int has_cb = 0;
    if (argc >= 5) {
        napi_typeof(env, argv[4], &cbtype);
        if (cbtype == napi_function) {
            has_cb = 1;
        } else if (cbtype != napi_undefined && cbtype != napi_null) {
            free(scene);
            free(asset_root);
            throw_err_with_code(env, "callback must be a function or null",
                                "ERR_INVALID_ARG");
            return NULL;
        }
    }
    FrameCbCtx ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.env = env;
    ctx.cb = has_cb ? argv[4] : NULL;
    ctx.has_cb = has_cb;

    uint32_t cfg_w = 0, cfg_h = 0, cfg_fps = 0, cfg_dur = 0;
    (void)rr_parse_config(scene, scene_len, &cfg_w, &cfg_h, &cfg_fps, &cfg_dur);

    char err[8192];
    err[0] = '\0';
    int rc = rr_render_frames_pipe(scene, scene_len, asset_root, start, end,
                                   addon_frame_cb, NULL, &ctx, err, sizeof(err));
    free(scene);
    free(asset_root);

    if (rc != RR_OK) {
        bool pending = false;
        napi_is_exception_pending(env, &pending);
        if (pending) {
            return NULL; /* propagate JS callback exception */
        }
        if (ctx.user_cancelled || rc == RR_ERR_CANCELLED) {
            throw_err_with_code(
                env, ctx.user_cancelled ? "render cancelled by frame callback"
                                        : (err[0] ? err : "render cancelled"),
                "ERR_CANCELLED");
            return NULL;
        }
        throw_err_with_code(env, err[0] ? err : "renderFrames failed",
                            "ERR_RENDER");
        return NULL;
    }
    napi_value obj = NULL, jf = NULL, jw = NULL, jh = NULL;
    napi_create_object(env, &obj);
    napi_create_uint32(env, end - start, &jf);
    napi_create_uint32(env, cfg_w, &jw);
    napi_create_uint32(env, cfg_h, &jh);
    napi_set_named_property(env, obj, "frames", jf);
    napi_set_named_property(env, obj, "width", jw);
    napi_set_named_property(env, obj, "height", jh);
    return obj;
}

/* ------------------------------------------------------------------ */
/* Module registration                                                 */
/* ------------------------------------------------------------------ */

NAPI_MODULE_INIT() {
    napi_property_descriptor desc[] = {
        {"nativeVersion", NULL, nativeVersion, NULL, NULL, NULL,
         (napi_property_attributes)(napi_default | napi_enumerable), NULL},
        {"nativeRenderStillPng", NULL, nativeRenderStillPng, NULL, NULL, NULL,
         (napi_property_attributes)(napi_default | napi_enumerable), NULL},
        {"nativeRenderStillRaw", NULL, nativeRenderStillRaw, NULL, NULL, NULL,
         (napi_property_attributes)(napi_default | napi_enumerable), NULL},
        {"nativeEncodePng", NULL, nativeEncodePng, NULL, NULL, NULL,
         (napi_property_attributes)(napi_default | napi_enumerable), NULL},
        {"nativeRenderFramesSync", NULL, nativeRenderFramesSync, NULL, NULL,
         NULL, (napi_property_attributes)(napi_default | napi_enumerable),
         NULL},
    };
    napi_define_properties(env, exports,
                           sizeof(desc) / sizeof(desc[0]), desc);
    return exports;
}
