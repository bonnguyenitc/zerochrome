/*
 * rr_fonts C FFI bridge: HarfBuzz shaping + FreeType rasterization + Fontconfig
 * fallback matching for complex scripts, CJK, RTL and color emoji.
 *
 * All output buffers are bounds-checked (writes never exceed out_cap /
 * width*height*4); every per-call HarfBuzz/FreeType object is created and
 * destroyed inside the same call so repeated calls leak no memory (only the
 * process-wide FT_Library and Fontconfig config cache persist).
 *
 * Color convention: output is straight (non-premultiplied) RGBA8.
 * color_rgba packs 0xRRGGBBAA.
 */

#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <stdio.h>

#include <ft2build.h>
#include FT_FREETYPE_H
#include FT_GLYPH_H

#include <hb.h>
#include <hb-ot.h>

#include <fontconfig/fontconfig.h>

static FT_Library g_ft_lib = NULL;

static int ensure_ft(void) {
    if (g_ft_lib) return 0;
    if (FT_Init_FreeType(&g_ft_lib)) return -1;
    return 0;
}

/* Returns 0 on success and sets *out_fixed=1 when a fixed bitmap strike was
 * selected (bitmap-only color emoji fonts). */
static int rr_set_size(FT_Face face, double px, int *out_fixed) {
    if (out_fixed) *out_fixed = 0;
    FT_F26Dot6 sz = (FT_F26Dot6)(px * 64.0 + 0.5);
    if (sz < 1) sz = 1;
    if (FT_Set_Char_Size(face, 0, sz, 72, 72) == 0) return 0;
    if (face->num_fixed_sizes > 0) {
        if (FT_Select_Size(face, 0) == 0) {
            if (out_fixed) *out_fixed = 1;
            return 0;
        }
    }
    return -1;
}

/* ------------------------------------------------------------------ */
/* HarfBuzz shaping                                                   */
/* ------------------------------------------------------------------ */

typedef struct {
    uint32_t gid;
    uint32_t cluster;
    double x_adv;
    double y_adv;
    double x_off;
    double y_off;
} RrGlyph;

static int shape_internal(const char *font_path, int ttc_index, double font_size_px,
                          int direction, uint32_t script_or_0,
                          const uint8_t *utf8, size_t utf8_len,
                          RrGlyph *out, size_t out_cap, size_t *out_count) {
    if (!font_path || !utf8 || !out_count) return -1;
    if (font_size_px <= 0.0) return -1;
    *out_count = 0;
    hb_blob_t *blob = hb_blob_create_from_file_or_fail(font_path);
    if (!blob) return -1;
    hb_face_t *face = hb_face_create(blob, (unsigned)ttc_index);
    if (!face) { hb_blob_destroy(blob); return -1; }
    unsigned upem = hb_face_get_upem(face);
    if (upem == 0) upem = 1000;
    hb_font_t *font = hb_font_create(face);
    if (!font) { hb_face_destroy(face); hb_blob_destroy(blob); return -1; }
    hb_ot_font_set_funcs(font);
    hb_font_set_scale(font, (int)upem, (int)upem);
    hb_buffer_t *buf = hb_buffer_create();
    if (!buf) { hb_font_destroy(font); hb_face_destroy(face); hb_blob_destroy(blob); return -1; }
    hb_buffer_add_utf8(buf, (const char *)utf8, (int)utf8_len, 0, (int)utf8_len);
    hb_buffer_guess_segment_properties(buf);
    if (direction == 1) hb_buffer_set_direction(buf, HB_DIRECTION_LTR);
    else if (direction == 2) hb_buffer_set_direction(buf, HB_DIRECTION_RTL);
    if (script_or_0 != 0) hb_buffer_set_script(buf, hb_script_from_iso15924_tag((hb_tag_t)script_or_0));
    hb_shape(font, buf, NULL, 0);
    unsigned len = 0;
    hb_glyph_info_t *infos = hb_buffer_get_glyph_infos(buf, &len);
    hb_glyph_position_t *pos = hb_buffer_get_glyph_positions(buf, &len);
    int rc = 0;
    if ((size_t)len > out_cap) {
        *out_count = (size_t)len;
        rc = -2;
    } else {
        double s = font_size_px / (double)upem;
        for (unsigned i = 0; i < len; i++) {
            out[i].gid = infos[i].codepoint;
            out[i].cluster = infos[i].cluster;
            out[i].x_adv = (double)pos[i].x_advance * s;
            out[i].y_adv = (double)pos[i].y_advance * s;
            out[i].x_off = (double)pos[i].x_offset * s;
            out[i].y_off = (double)pos[i].y_offset * s;
        }
        *out_count = (size_t)len;
    }
    hb_buffer_destroy(buf);
    hb_font_destroy(font);
    hb_face_destroy(face);
    hb_blob_destroy(blob);
    return rc;
}

int rr_shape_text(const char *font_path, int ttc_index, double font_size_px,
                  int direction, uint32_t script_or_0,
                  const uint8_t *utf8, size_t utf8_len,
                  uint32_t *out_gids, double *out_x_adv, double *out_y_adv,
                  double *out_x_off, double *out_y_off,
                  size_t out_cap, size_t *out_count) {
    if (!out_count) return -1;
    size_t cap = out_cap;
    if (cap > 1048576) return -1;
    RrGlyph *tmp = (RrGlyph *)malloc((cap ? cap : 1) * sizeof(RrGlyph));
    if (!tmp) return -3;
    size_t n = 0;
    int rc = shape_internal(font_path, ttc_index, font_size_px, direction, script_or_0,
                            utf8, utf8_len, tmp, cap, &n);
    *out_count = n;
    if (rc == 0) {
        for (size_t i = 0; i < n; i++) {
            if (out_gids) out_gids[i] = tmp[i].gid;
            if (out_x_adv) out_x_adv[i] = tmp[i].x_adv;
            if (out_y_adv) out_y_adv[i] = tmp[i].y_adv;
            if (out_x_off) out_x_off[i] = tmp[i].x_off;
            if (out_y_off) out_y_off[i] = tmp[i].y_off;
        }
    }
    free(tmp);
    return rc;
}

int rr_shape_text_ex(const char *font_path, int ttc_index, double font_size_px,
                     int direction, uint32_t script_or_0,
                     const uint8_t *utf8, size_t utf8_len,
                     uint32_t *out_gids, double *out_x_adv, double *out_y_adv,
                     double *out_x_off, double *out_y_off, uint32_t *out_clusters,
                     size_t out_cap, size_t *out_count) {
    if (!out_count) return -1;
    if (out_cap > 1048576) return -1;
    RrGlyph *tmp = (RrGlyph *)malloc((out_cap ? out_cap : 1) * sizeof(RrGlyph));
    if (!tmp) return -3;
    size_t n = 0;
    int rc = shape_internal(font_path, ttc_index, font_size_px, direction, script_or_0,
                            utf8, utf8_len, tmp, out_cap, &n);
    *out_count = n;
    if (rc == 0) {
        for (size_t i = 0; i < n; i++) {
            if (out_gids) out_gids[i] = tmp[i].gid;
            if (out_x_adv) out_x_adv[i] = tmp[i].x_adv;
            if (out_y_adv) out_y_adv[i] = tmp[i].y_adv;
            if (out_x_off) out_x_off[i] = tmp[i].x_off;
            if (out_y_off) out_y_off[i] = tmp[i].y_off;
            if (out_clusters) out_clusters[i] = tmp[i].cluster;
        }
    }
    free(tmp);
    return rc;
}

/* ------------------------------------------------------------------ */
/* FreeType metadata helpers                                          */
/* ------------------------------------------------------------------ */

int rr_char_index(const char *font_path, int ttc_index, uint32_t codepoint) {
    if (!font_path) return -1;
    if (ensure_ft()) return -1;
    FT_Face face = NULL;
    if (FT_New_Face(g_ft_lib, font_path, ttc_index, &face)) return -1;
    FT_UInt gid = FT_Get_Char_Index(face, (FT_ULong)codepoint);
    FT_Done_Face(face);
    return (int)gid;
}

/* Font-unit advance + left side bearing for one glyph (FT_LOAD_NO_SCALE). */
int rr_glyph_advance(const char *font_path, int ttc_index, uint32_t gid,
                     int32_t *out_advance_units, int32_t *out_lsb_units) {
    if (!font_path) return -1;
    if (ensure_ft()) return -1;
    FT_Face face = NULL;
    if (FT_New_Face(g_ft_lib, font_path, ttc_index, &face)) return -1;
    if (FT_Load_Glyph(face, gid, FT_LOAD_NO_SCALE)) {
        FT_Done_Face(face);
        return -2;
    }
    if (out_advance_units) *out_advance_units = (int32_t)face->glyph->metrics.horiAdvance;
    if (out_lsb_units) *out_lsb_units = (int32_t)face->glyph->metrics.horiBearingX;
    FT_Done_Face(face);
    return 0;
}

int rr_font_info(const char *font_path, int ttc_index,
                 uint32_t *out_upem, uint32_t *out_num_glyphs,
                 int32_t *out_ascender_units, int32_t *out_descender_units,
                 int32_t *out_line_gap) {
    if (!font_path) return -1;
    if (ensure_ft()) return -1;
    FT_Face face = NULL;
    if (FT_New_Face(g_ft_lib, font_path, ttc_index, &face)) return -1;
    if (out_upem) *out_upem = (uint32_t)face->units_per_EM;
    if (out_num_glyphs) *out_num_glyphs = (uint32_t)face->num_glyphs;
    if (out_ascender_units) *out_ascender_units = (int32_t)face->ascender;
    if (out_descender_units) *out_descender_units = (int32_t)face->descender;
    if (out_line_gap) *out_line_gap = (int32_t)(face->height - (face->ascender - face->descender));
    FT_Done_Face(face);
    return 0;
}

int rr_font_metrics(const char *font_path, int ttc_index, double font_size_px,
                    double *out_ascent_px, double *out_descent_px,
                    double *out_line_gap_px, int *out_fixed, double *out_fixed_size) {
    if (!font_path) return -1;
    if (ensure_ft()) return -1;
    FT_Face face = NULL;
    if (FT_New_Face(g_ft_lib, font_path, ttc_index, &face)) return -1;
    int fixed = 0;
    if (rr_set_size(face, font_size_px, &fixed)) {
        FT_Done_Face(face);
        return -2;
    }
    FT_Size_Metrics m = face->size->metrics;
    if (out_ascent_px) *out_ascent_px = (double)m.ascender / 64.0;
    if (out_descent_px) *out_descent_px = -(double)m.descender / 64.0;
    if (out_line_gap_px) {
        *out_line_gap_px = (double)(m.height - (m.ascender - m.descender)) / 64.0;
    }
    if (out_fixed) *out_fixed = fixed;
    if (out_fixed_size) {
        double fs = 7.0;
        if (face->num_fixed_sizes > 0) {
            fs = (double)face->available_sizes[0].size / 64.0;
        } else {
            fs = (double)m.y_ppem / 64.0;
        }
        *out_fixed_size = fs;
    }
    FT_Done_Face(face);
    return 0;
}

/* ------------------------------------------------------------------ */
/* Rasterization + compositing                                        */
/* ------------------------------------------------------------------ */

static inline void unpack_rgba(uint32_t c, int *r, int *g, int *b, int *a) {
    *r = (int)((c >> 24) & 255);
    *g = (int)((c >> 16) & 255);
    *b = (int)((c >> 8) & 255);
    *a = (int)(c & 255);
}

/* Source-over blend of straight RGBA (sr,sg,sb,sa) onto one pixel. */
static inline void blend_pixel_straight(uint8_t *dst, int sr, int sg, int sb, int sa) {
    if (sa <= 0) return;
    if (sa > 255) sa = 255;
    int da = dst[3];
    if (da <= 0) {
        dst[0] = (uint8_t)(sr > 255 ? 255 : sr);
        dst[1] = (uint8_t)(sg > 255 ? 255 : sg);
        dst[2] = (uint8_t)(sb > 255 ? 255 : sb);
        dst[3] = (uint8_t)sa;
        return;
    }
    int inv = 255 - sa;
    int da_inv = (da * inv + 127) / 255;
    int oa = sa + da_inv;
    if (oa <= 0) return;
    int or_ = (sr * sa + dst[0] * da_inv + oa / 2) / oa;
    int og_ = (sg * sa + dst[1] * da_inv + oa / 2) / oa;
    int ob_ = (sb * sa + dst[2] * da_inv + oa / 2) / oa;
    dst[0] = (uint8_t)(or_ > 255 ? 255 : or_);
    dst[1] = (uint8_t)(og_ > 255 ? 255 : og_);
    dst[2] = (uint8_t)(ob_ > 255 ? 255 : ob_);
    dst[3] = (uint8_t)(oa > 255 ? 255 : oa);
}

/* Composites a premultiplied BGRA glyph bitmap (straight conversion). */
static inline void blend_bgra_premul(uint8_t *dst, int sb_p, int sg_p, int sr_p, int sa) {
    if (sa <= 0) return;
    int r = (sr_p * 255 + sa / 2) / sa;
    int g = (sg_p * 255 + sa / 2) / sa;
    int b = (sb_p * 255 + sa / 2) / sa;
    if (r > 255) r = 255;
    if (g > 255) g = 255;
    if (b > 255) b = 255;
    blend_pixel_straight(dst, r, g, b, sa);
}

static inline int rr_round(double v) {
    return (int)floor(v + 0.5);
}

static void draw_gray_bitmap(FT_GlyphSlot slot, int dest_x, int dest_y,
                             uint8_t *out, int width, int height,
                             int cr, int cg, int cb, int ca) {
    FT_Bitmap *bm = &slot->bitmap;
    if (!bm->buffer || bm->width == 0 || bm->rows == 0) return;
    if (bm->pixel_mode != FT_PIXEL_MODE_GRAY) return;
    for (unsigned row = 0; row < bm->rows; row++) {
        int y = dest_y + (int)row;
        if (y < 0 || y >= height) continue;
        const unsigned char *src = bm->buffer + (long)row * bm->pitch;
        for (unsigned col = 0; col < bm->width; col++) {
            int x = dest_x + (int)col;
            if (x < 0 || x >= width) continue;
            int cov = src[col];
            if (cov <= 0) continue;
            int sa = (cov * ca + 127) / 255;
            blend_pixel_straight(out + ((size_t)y * (size_t)width + (size_t)x) * 4,
                                 cr, cg, cb, sa);
        }
    }
}

/* Draws a premultiplied BGRA color bitmap (native or bilinearly scaled). */
static void draw_color_bitmap(FT_Bitmap *bm, int bitmap_left, int bitmap_top,
                              double scale, double gx, double gy,
                              uint8_t *out, int width, int height) {
    if (!bm->buffer || bm->width == 0 || bm->rows == 0) return;
    if (bm->pixel_mode != FT_PIXEL_MODE_BGRA) return;
    if (scale < 0.05) scale = 0.05;
    if (scale > 16.0) scale = 16.0;
    int sw = (int)bm->width;
    int sh = (int)bm->rows;
    int dw = (int)((double)sw * scale + 0.5);
    int dh = (int)((double)sh * scale + 0.5);
    if (dw < 1) dw = 1;
    if (dh < 1) dh = 1;
    int dest_x = rr_round(gx) + (int)floor((double)bitmap_left * scale + 0.5);
    int dest_y = rr_round(gy) - (int)floor((double)bitmap_top * scale + 0.5);
    for (int dy = 0; dy < dh; dy++) {
        int y = dest_y + dy;
        if (y < 0 || y >= height) continue;
        for (int dx = 0; dx < dw; dx++) {
            int x = dest_x + dx;
            if (x < 0 || x >= width) continue;
            int sb, sg, sr, sa;
            if (fabs(scale - 1.0) < 1e-9) {
                const unsigned char *src = bm->buffer + (long)dy * bm->pitch + (long)dx * 4;
                sb = src[0]; sg = src[1]; sr = src[2]; sa = src[3];
            } else {
                double sx = ((double)dx + 0.5) / scale - 0.5;
                double sy = ((double)dy + 0.5) / scale - 0.5;
                int x0 = (int)floor(sx); int y0 = (int)floor(sy);
                double fx = sx - x0, fy = sy - y0;
                int x1 = x0 + 1; int y1 = y0 + 1;
                if (x0 < 0) x0 = 0;
                if (x0 >= sw) x0 = sw - 1;
                if (x1 < 0) x1 = 0;
                if (x1 >= sw) x1 = sw - 1;
                if (y0 < 0) y0 = 0;
                if (y0 >= sh) y0 = sh - 1;
                if (y1 < 0) y1 = 0;
                if (y1 >= sh) y1 = sh - 1;
                const unsigned char *p00 = bm->buffer + (long)y0 * bm->pitch + (long)x0 * 4;
                const unsigned char *p10 = bm->buffer + (long)y0 * bm->pitch + (long)x1 * 4;
                const unsigned char *p01 = bm->buffer + (long)y1 * bm->pitch + (long)x0 * 4;
                const unsigned char *p11 = bm->buffer + (long)y1 * bm->pitch + (long)x1 * 4;
                double w00 = (1 - fx) * (1 - fy), w10 = fx * (1 - fy);
                double w01 = (1 - fx) * fy, w11 = fx * fy;
                sb = (int)(p00[0] * w00 + p10[0] * w10 + p01[0] * w01 + p11[0] * w11 + 0.5);
                sg = (int)(p00[1] * w00 + p10[1] * w10 + p01[1] * w01 + p11[1] * w11 + 0.5);
                sr = (int)(p00[2] * w00 + p10[2] * w10 + p01[2] * w01 + p11[2] * w11 + 0.5);
                sa = (int)(p00[3] * w00 + p10[3] * w10 + p01[3] * w01 + p11[3] * w11 + 0.5);
            }
            if (sa <= 0) continue;
            blend_bgra_premul(out + ((size_t)y * (size_t)width + (size_t)x) * 4,
                              sb, sg, sr, sa);
        }
    }
}

int rr_render_text_rgba(const char *font_path, int ttc_index, double font_size_px,
                        int direction, uint32_t script_or_0,
                        const uint8_t *utf8, size_t utf8_len,
                        double pen_x, double baseline_y,
                        uint8_t *out_rgba, int width, int height,
                        uint32_t color_rgba, int flags) {
    (void)flags;
    if (!font_path || !utf8 || !out_rgba || width <= 0 || height <= 0) return -1;
    if (font_size_px <= 0.0) return -1;
    if (ensure_ft()) return -1;
    size_t max_glyphs = utf8_len * 8 + 32;
    RrGlyph *glyphs = (RrGlyph *)malloc(max_glyphs * sizeof(RrGlyph));
    if (!glyphs) return -3;
    size_t ng = 0;
    int rc = shape_internal(font_path, ttc_index, font_size_px, direction, script_or_0,
                            utf8, utf8_len, glyphs, max_glyphs, &ng);
    if (rc != 0) { free(glyphs); return rc; }

    FT_Face face = NULL;
    if (FT_New_Face(g_ft_lib, font_path, ttc_index, &face)) {
        free(glyphs);
        return -1;
    }
    int fixed = 0;
    if (rr_set_size(face, font_size_px, &fixed)) {
        FT_Done_Face(face);
        free(glyphs);
        return -2;
    }
    double bmp_scale = 1.0;
    if (fixed && face->num_fixed_sizes > 0) {
        double nominal = (double)face->available_sizes[0].size / 64.0;
        if (nominal <= 0.0) nominal = (double)face->available_sizes[0].y_ppem / 64.0;
        if (nominal > 0.0 && fabs(nominal - font_size_px) > 1e-6) {
            bmp_scale = font_size_px / nominal;
        }
    }
    int cr = 0, cg = 0, cb = 0, ca = 0;
    unpack_rgba(color_rgba, &cr, &cg, &cb, &ca);
    double px = pen_x;
    for (size_t i = 0; i < ng; i++) {
        uint32_t gid = glyphs[i].gid;
        double gx = px + glyphs[i].x_off;
        double gy = baseline_y - glyphs[i].y_off;
        if (FT_Load_Glyph(face, gid, FT_LOAD_DEFAULT | FT_LOAD_COLOR) == 0) {
            FT_GlyphSlot slot = face->glyph;
            if (slot->format == FT_GLYPH_FORMAT_BITMAP) {
                draw_color_bitmap(&slot->bitmap, slot->bitmap_left, slot->bitmap_top,
                                  bmp_scale, gx, gy, out_rgba, width, height);
            } else {
                if (FT_Render_Glyph(slot, FT_RENDER_MODE_NORMAL) == 0) {
                    int dest_x = rr_round(gx) + slot->bitmap_left;
                    int dest_y = rr_round(gy) - slot->bitmap_top;
                    draw_gray_bitmap(slot, dest_x, dest_y, out_rgba, width, height,
                                     cr, cg, cb, ca);
                }
            }
        }
        px += glyphs[i].x_adv;
    }
    FT_Done_Face(face);
    free(glyphs);
    return 0;
}

/* ------------------------------------------------------------------ */
/* Fontconfig fallback matching                                       */
/* ------------------------------------------------------------------ */

int rr_fc_match_char(uint32_t codepoint, char *out_path, size_t out_cap, int *out_index) {
    if (!out_path || out_cap == 0) return -1;
    FcInit();
    FcPattern *pat = FcPatternCreate();
    if (!pat) return -1;
    FcCharSet *cs = FcCharSetCreate();
    if (!cs) { FcPatternDestroy(pat); return -1; }
    FcCharSetAddChar(cs, (FcChar32)codepoint);
    FcPatternAddCharSet(pat, FC_CHARSET, cs);
    FcConfigSubstitute(NULL, pat, FcMatchPattern);
    FcDefaultSubstitute(pat);
    FcResult res = FcResultNoMatch;
    FcPattern *match = FcFontMatch(NULL, pat, &res);
    int rc = -1;
    if (match) {
        FcChar8 *file = NULL;
        int idx = 0;
        if (FcPatternGetString(match, FC_FILE, 0, &file) == FcResultMatch && file) {
            snprintf(out_path, out_cap, "%s", (const char *)file);
            if (FcPatternGetInteger(match, FC_INDEX, 0, &idx) != FcResultMatch) idx = 0;
            if (out_index) *out_index = idx;
            rc = 0;
        }
        FcPatternDestroy(match);
    }
    FcPatternDestroy(pat);
    FcCharSetDestroy(cs);
    return rc;
}
