// In-process media codec bridge for remotion-rattle (video/audio/WebP).
// Build: see tools/codec_ffi/build.sh
// All public entries are handle-based and bounds-check every caller buffer.

#define _GNU_SOURCE
#include <libavformat/avformat.h>
#include <libavcodec/avcodec.h>
#include <libavutil/avutil.h>
#include <libavutil/mathematics.h>
#include <libavutil/pixdesc.h>
#include <libavutil/channel_layout.h>
#include <libswscale/swscale.h>
#include <libswresample/swresample.h>
#include <webp/decode.h>
#include <webp/encode.h>
#include <webp/demux.h>
#include <webp/mux_types.h>

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <pthread.h>
#include <errno.h>

#define MAX_HANDLES 64
#define KIND_VIDEO 1
#define KIND_AUDIO 2

typedef struct {
    int used;
    int kind;
    int64_t handle;
    void *ptr;
} HandleSlot;

static HandleSlot g_slots[MAX_HANDLES];
static int64_t g_next_handle = 1;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

__attribute__((constructor))
static void rr_codec_init_logs(void) {
    av_log_set_level(AV_LOG_ERROR);
}

static void set_err(char *err, size_t err_cap, const char *fmt, ...) {
    if (!err || err_cap == 0) return;
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(err, err_cap, fmt, ap);
    va_end(ap);
    err[err_cap - 1] = '\0';
}

static int64_t register_handle(int kind, void *ptr) {
    pthread_mutex_lock(&g_lock);
    int64_t h = 0;
    for (int i = 0; i < MAX_HANDLES; i++) {
        if (!g_slots[i].used) {
            g_slots[i].used = 1;
            g_slots[i].kind = kind;
            g_slots[i].handle = g_next_handle;
            g_slots[i].ptr = ptr;
            h = g_next_handle;
            g_next_handle++;
            if (g_next_handle <= 0) g_next_handle = 1;
            break;
        }
    }
    pthread_mutex_unlock(&g_lock);
    return h;
}

static void *lookup_handle(int64_t h, int kind, int *slot_out) {
    if (slot_out) *slot_out = -1;
    if (h <= 0) return NULL;
    void *ptr = NULL;
    pthread_mutex_lock(&g_lock);
    for (int i = 0; i < MAX_HANDLES; i++) {
        if (g_slots[i].used && g_slots[i].handle == h && g_slots[i].kind == kind) {
            ptr = g_slots[i].ptr;
            if (slot_out) *slot_out = i;
            break;
        }
    }
    pthread_mutex_unlock(&g_lock);
    return ptr;
}

static void unregister_handle(int64_t h, int kind) {
    pthread_mutex_lock(&g_lock);
    for (int i = 0; i < MAX_HANDLES; i++) {
        if (g_slots[i].used && g_slots[i].handle == h && g_slots[i].kind == kind) {
            g_slots[i].used = 0;
            g_slots[i].kind = 0;
            g_slots[i].handle = 0;
            g_slots[i].ptr = NULL;
            break;
        }
    }
    pthread_mutex_unlock(&g_lock);
}

static int pix_fmt_has_alpha(enum AVPixelFormat pf) {
    if (pf == AV_PIX_FMT_NONE) return 0;
    const AVPixFmtDescriptor *d = av_pix_fmt_desc_get(pf);
    if (!d) return 0;
    return (d->flags & AV_PIX_FMT_FLAG_ALPHA) ? 1 : 0;
}

// ============================================================================
// Video decoder
// ============================================================================

typedef struct {
    AVFormatContext *fmt;
    AVCodecContext *dec;
    AVStream *st;
    int stream_idx;
    AVFrame *frame;
    AVPacket *pkt;
    struct SwsContext *sws;
    int sws_w, sws_h, sws_fmt;
    int width, height;
    int has_alpha;
    AVRational fps;
    AVRational sar;
    int64_t duration_ms;
    int64_t nb_frames_est;
    int64_t start_ts;
    int eof;
    int flush_sent;
    int fresh;
    int seq_valid;
    int64_t seq_next_idx;
    int64_t seek_count;
    int64_t frames_decoded;
    char decoder_name[64];
} VideoCtx;

static void vc_destroy(VideoCtx *vc) {
    if (!vc) return;
    if (vc->sws) sws_freeContext(vc->sws);
    if (vc->frame) av_frame_free(&vc->frame);
    if (vc->pkt) av_packet_free(&vc->pkt);
    if (vc->dec) avcodec_free_context(&vc->dec);
    if (vc->fmt) avformat_close_input(&vc->fmt);
    free(vc);
}

int64_t rr_video_open(const char *path, char *err, size_t err_cap) {
    if (err && err_cap) err[0] = '\0';
    if (!path) {
        set_err(err, err_cap, "null path");
        return -1;
    }
    AVFormatContext *fmt = NULL;
    int r = avformat_open_input(&fmt, path, NULL, NULL);
    if (r < 0) {
        set_err(err, err_cap, "avformat_open_input failed: %d", r);
        return -2;
    }
    r = avformat_find_stream_info(fmt, NULL);
    if (r < 0) {
        avformat_close_input(&fmt);
        set_err(err, err_cap, "avformat_find_stream_info failed: %d", r);
        return -3;
    }
    const AVCodec *codec = NULL;
    int vidx = av_find_best_stream(fmt, AVMEDIA_TYPE_VIDEO, -1, -1, &codec, 0);
    if (vidx < 0) {
        avformat_close_input(&fmt);
        set_err(err, err_cap, "no video stream");
        return -4;
    }
    AVStream *st = fmt->streams[vidx];
    enum AVCodecID cid = st->codecpar->codec_id;
    if (cid == AV_CODEC_ID_AV1) {
        const AVCodec *dav1d = avcodec_find_decoder_by_name("libdav1d");
        if (dav1d) codec = dav1d;
    } else if (cid == AV_CODEC_ID_VP9) {
        const AVCodec *vpx = avcodec_find_decoder_by_name("libvpx-vp9");
        if (vpx) codec = vpx;
    }
    if (!codec) codec = avcodec_find_decoder(cid);
    if (!codec) {
        avformat_close_input(&fmt);
        set_err(err, err_cap, "no decoder for codec id %d", (int)cid);
        return -5;
    }
    AVCodecContext *dec = avcodec_alloc_context3(codec);
    if (!dec) {
        avformat_close_input(&fmt);
        set_err(err, err_cap, "avcodec_alloc_context3 failed");
        return -6;
    }
    r = avcodec_parameters_to_context(dec, st->codecpar);
    if (r < 0) {
        avcodec_free_context(&dec);
        avformat_close_input(&fmt);
        set_err(err, err_cap, "avcodec_parameters_to_context failed: %d", r);
        return -7;
    }
    dec->pkt_timebase = st->time_base;
    dec->thread_count = 1;
    r = avcodec_open2(dec, codec, NULL);
    if (r < 0 && cid != 0) {
        // Retry with default decoder if the preferred name failed.
        const AVCodec *fallback = avcodec_find_decoder(cid);
        if (fallback && fallback != codec) {
            avcodec_free_context(&dec);
            dec = avcodec_alloc_context3(fallback);
            if (dec) {
                avcodec_parameters_to_context(dec, st->codecpar);
                dec->pkt_timebase = st->time_base;
                dec->thread_count = 1;
                r = avcodec_open2(dec, fallback, NULL);
                if (r >= 0) codec = fallback;
            }
        }
    }
    if (r < 0) {
        if (dec) avcodec_free_context(&dec);
        avformat_close_input(&fmt);
        set_err(err, err_cap, "avcodec_open2 failed: %d", r);
        return -8;
    }
    VideoCtx *vc = (VideoCtx *)calloc(1, sizeof(VideoCtx));
    if (!vc) {
        avcodec_free_context(&dec);
        avformat_close_input(&fmt);
        set_err(err, err_cap, "out of memory");
        return -9;
    }
    vc->fmt = fmt;
    vc->dec = dec;
    vc->st = st;
    vc->stream_idx = vidx;
    vc->frame = av_frame_alloc();
    vc->pkt = av_packet_alloc();
    if (!vc->frame || !vc->pkt) {
        vc_destroy(vc);
        set_err(err, err_cap, "frame/packet alloc failed");
        return -10;
    }
    vc->width = dec->width > 0 ? dec->width : st->codecpar->width;
    vc->height = dec->height > 0 ? dec->height : st->codecpar->height;
    enum AVPixelFormat init_pf = (enum AVPixelFormat)st->codecpar->format;
    if (dec->pix_fmt != AV_PIX_FMT_NONE) init_pf = dec->pix_fmt;
    vc->has_alpha = pix_fmt_has_alpha(init_pf);
    AVRational fps = st->avg_frame_rate;
    if (fps.num <= 0 || fps.den <= 0) fps = st->r_frame_rate;
    if (fps.num <= 0 || fps.den <= 0) { fps.num = 30; fps.den = 1; }
    vc->fps = fps;
    AVRational sar = st->sample_aspect_ratio;
    if (sar.num <= 0 || sar.den <= 0) sar = st->codecpar->sample_aspect_ratio;
    if (sar.num <= 0 || sar.den <= 0) { sar.num = 1; sar.den = 1; }
    vc->sar = sar;
    if (st->duration != AV_NOPTS_VALUE && st->duration > 0) {
        vc->duration_ms = av_rescale_q(st->duration, st->time_base, (AVRational){1, 1000});
    } else if (fmt->duration != AV_NOPTS_VALUE && fmt->duration > 0) {
        vc->duration_ms = fmt->duration / 1000;
    } else {
        vc->duration_ms = 0;
    }
    if (st->nb_frames > 0) {
        vc->nb_frames_est = st->nb_frames;
    } else if (vc->duration_ms > 0) {
        vc->nb_frames_est = vc->duration_ms * (int64_t)fps.num / ((int64_t)1000 * fps.den);
    } else {
        vc->nb_frames_est = 0;
    }
    vc->start_ts = (st->start_time != AV_NOPTS_VALUE) ? st->start_time : 0;
    vc->fresh = 1;
    snprintf(vc->decoder_name, sizeof(vc->decoder_name), "%s", codec->name ? codec->name : "unknown");
    int64_t h = register_handle(KIND_VIDEO, vc);
    if (h <= 0) {
        vc_destroy(vc);
        set_err(err, err_cap, "handle table full");
        return -11;
    }
    return h;
}

int rr_video_close(int64_t h) {
    int slot = -1;
    VideoCtx *vc = (VideoCtx *)lookup_handle(h, KIND_VIDEO, &slot);
    if (!vc) return -1;
    unregister_handle(h, KIND_VIDEO);
    vc_destroy(vc);
    return 0;
}

int rr_video_info(int64_t h, int32_t *out_info, int cap) {
    if (!out_info || cap < 12) return -1;
    VideoCtx *vc = (VideoCtx *)lookup_handle(h, KIND_VIDEO, NULL);
    if (!vc) return -1;
    memset(out_info, 0, (size_t)cap * sizeof(int32_t));
    out_info[0] = vc->width;
    out_info[1] = vc->height;
    out_info[2] = vc->fps.num;
    out_info[3] = vc->fps.den;
    out_info[4] = (int32_t)(vc->duration_ms > 2147483647 ? 2147483647 : vc->duration_ms);
    out_info[5] = (int32_t)(vc->nb_frames_est > 2147483647 ? 2147483647 : vc->nb_frames_est);
    out_info[6] = (int32_t)vc->st->codecpar->codec_id;
    out_info[7] = vc->has_alpha;
    out_info[8] = vc->sar.num;
    out_info[9] = vc->sar.den;
    out_info[10] = vc->start_ts > 2147483647 ? 2147483647 : (int32_t)vc->start_ts;
    out_info[11] = vc->dec->bits_per_raw_sample;
    return 0;
}

int rr_video_codec_name(int64_t h, char *out, size_t cap) {
    VideoCtx *vc = (VideoCtx *)lookup_handle(h, KIND_VIDEO, NULL);
    if (!vc || !out || cap == 0) return -1;
    snprintf(out, cap, "%s", vc->decoder_name);
    return 0;
}

static int vc_next_frame(VideoCtx *vc) {
    for (int guard = 0; guard < 2000000; guard++) {
        int r = avcodec_receive_frame(vc->dec, vc->frame);
        if (r == 0) {
            vc->frames_decoded++;
            vc->has_alpha = pix_fmt_has_alpha((enum AVPixelFormat)vc->frame->format);
            vc->fresh = 0;
            return 1;
        }
        if (r == AVERROR_EOF) return 0;
        if (r != AVERROR(EAGAIN)) return -1;
        if (!vc->eof) {
            int rr = av_read_frame(vc->fmt, vc->pkt);
            if (rr >= 0) {
                if (vc->pkt->stream_index == vc->stream_idx) {
                    int sr = avcodec_send_packet(vc->dec, vc->pkt);
                    av_packet_unref(vc->pkt);
                    if (sr < 0 && sr != AVERROR(EAGAIN) && sr != AVERROR_EOF) return -1;
                } else {
                    av_packet_unref(vc->pkt);
                }
                continue;
            }
            if (rr == AVERROR_EOF) {
                vc->eof = 1;
                continue;
            }
            return -1;
        }
        if (!vc->flush_sent) {
            int sr = avcodec_send_packet(vc->dec, NULL);
            vc->flush_sent = 1;
            if (sr < 0 && sr != AVERROR_EOF) return -1;
            continue;
        }
    }
    return -1;
}

static int vc_convert(VideoCtx *vc, uint8_t *out_rgba, size_t out_cap) {
    AVFrame *f = vc->frame;
    int w = f->width;
    int h = f->height;
    if (w <= 0 || h <= 0) return -1;
    uint64_t need = (uint64_t)w * (uint64_t)h * 4u;
    if (need > out_cap) return -2;
    if (!vc->sws || vc->sws_w != w || vc->sws_h != h || vc->sws_fmt != (int)f->format) {
        if (vc->sws) sws_freeContext(vc->sws);
        vc->sws = sws_getContext(w, h, (enum AVPixelFormat)f->format, w, h, AV_PIX_FMT_RGBA,
                                 SWS_BILINEAR, NULL, NULL, NULL);
        if (!vc->sws) return -3;
        vc->sws_w = w;
        vc->sws_h = h;
        vc->sws_fmt = (int)f->format;
    }
    uint8_t *dst_data[4] = { out_rgba, NULL, NULL, NULL };
    int dst_linesize[4] = { w * 4, 0, 0, 0 };
    int ret = sws_scale(vc->sws, (const uint8_t *const *)f->data, f->linesize, 0, h,
                        dst_data, dst_linesize);
    if (ret != h) return -4;
    return 0;
}

static int64_t vc_frame_pts(const VideoCtx *vc) {
    int64_t pts = vc->frame->best_effort_timestamp;
    if (pts == AV_NOPTS_VALUE) pts = vc->frame->pts;
    return pts;
}

int rr_video_read_frame_rgba(int64_t h, uint8_t *out_rgba, size_t out_cap, int64_t *out_pts_ms, int *out_flags) {
    VideoCtx *vc = (VideoCtx *)lookup_handle(h, KIND_VIDEO, NULL);
    if (!vc) return -1;
    int got = vc_next_frame(vc);
    if (got <= 0) return got;
    if (!out_rgba) return -2;
    int cr = vc_convert(vc, out_rgba, out_cap);
    if (cr < 0) return -3;
    int64_t pts = vc_frame_pts(vc);
    if (out_pts_ms) {
        if (pts == AV_NOPTS_VALUE) *out_pts_ms = -1;
        else *out_pts_ms = av_rescale_q(pts - vc->start_ts, vc->st->time_base, (AVRational){1, 1000});
    }
    if (out_flags) {
        int flags = 0;
        if (vc->frame->flags & AV_FRAME_FLAG_KEY) flags |= 1;
        if (vc->has_alpha) flags |= 2;
        *out_flags = flags;
    }
    return 1;
}

static int vc_seek_ticks(VideoCtx *vc, int64_t target_ticks) {
    if (!vc->fmt->pb) return -1;
    int r = av_seek_frame(vc->fmt, vc->stream_idx, target_ticks, AVSEEK_FLAG_BACKWARD);
    if (r < 0) return -1;
    avcodec_flush_buffers(vc->dec);
    vc->eof = 0;
    vc->flush_sent = 0;
    vc->fresh = 0;
    vc->seq_valid = 0;
    vc->seek_count++;
    return 0;
}

int rr_video_seek_ms(int64_t h, int64_t target_ms) {
    VideoCtx *vc = (VideoCtx *)lookup_handle(h, KIND_VIDEO, NULL);
    if (!vc) return -1;
    int64_t ts = vc->start_ts + av_rescale_q(target_ms, (AVRational){1, 1000}, vc->st->time_base);
    int r = vc_seek_ticks(vc, ts);
    return r < 0 ? -2 : 0;
}

int rr_video_decode_at_frame_rgba(int64_t h, int64_t target_frame, int64_t fps_num, int64_t fps_den, uint8_t *out_rgba, size_t out_cap) {
    VideoCtx *vc = (VideoCtx *)lookup_handle(h, KIND_VIDEO, NULL);
    if (!vc || target_frame < 0 || !out_rgba) return -1;
    if (fps_num <= 0 || fps_den <= 0) { fps_num = vc->fps.num; fps_den = vc->fps.den; }
    if (fps_num <= 0 || fps_den <= 0) return -2;
    AVRational frame_q = { (int)fps_den, (int)fps_num };
    int fast = vc->seq_valid && target_frame == vc->seq_next_idx;
    int at_start = vc->fresh && target_frame == 0;
    if (!fast && !at_start) {
        int64_t target_rel = av_rescale_q(target_frame, frame_q, vc->st->time_base);
        int sr = vc_seek_ticks(vc, vc->start_ts + target_rel);
        if (sr < 0) return -3;
    }
    for (int guard = 0; guard < 2000000; guard++) {
        int got = vc_next_frame(vc);
        if (got == 0) return 0;
        if (got < 0) return -4;
        int64_t pts = vc_frame_pts(vc);
        if (pts == AV_NOPTS_VALUE) continue;
        int64_t rel = pts - vc->start_ts;
        int64_t fidx = av_rescale_q(rel, vc->st->time_base, frame_q);
        if (fidx < target_frame) continue;
        int cr = vc_convert(vc, out_rgba, out_cap);
        if (cr < 0) return -5;
        vc->seq_valid = 1;
        vc->seq_next_idx = fidx + 1;
        vc->fresh = 0;
        return 1;
    }
    return -6;
}

int rr_video_get_stats(int64_t h, int64_t *out_stats, int cap) {
    if (!out_stats || cap < 2) return -1;
    VideoCtx *vc = (VideoCtx *)lookup_handle(h, KIND_VIDEO, NULL);
    if (!vc) return -1;
    out_stats[0] = vc->seek_count;
    out_stats[1] = vc->frames_decoded;
    if (cap > 2) out_stats[2] = 0;
    if (cap > 3) out_stats[3] = vc->seq_valid ? vc->seq_next_idx : -1;
    return 0;
}

// ============================================================================
// Audio decoder
// ============================================================================

typedef struct {
    AVFormatContext *fmt;
    AVCodecContext *dec;
    AVStream *st;
    int stream_idx;
    AVFrame *frame;
    AVPacket *pkt;
    SwrContext *swr;
    int out_sr;
    int out_ch;
    int64_t start_ts;
    int eof;
    int flush_sent;
    int swr_flushed;
    int sample_rate;
    int channels;
    int64_t duration_ms;
    int codec_id;
    int bits_per_raw_sample;
    int64_t frames_decoded;
    int16_t *pending;
    size_t pending_cap_frames;
    size_t pending_frames;
    size_t pending_pos;
} AudioCtx;

static void ac_destroy(AudioCtx *ac) {
    if (!ac) return;
    free(ac->pending);
    if (ac->swr) swr_free(&ac->swr);
    if (ac->frame) av_frame_free(&ac->frame);
    if (ac->pkt) av_packet_free(&ac->pkt);
    if (ac->dec) avcodec_free_context(&ac->dec);
    if (ac->fmt) avformat_close_input(&ac->fmt);
    free(ac);
}

int64_t rr_audio_open(const char *path, int out_sr, int out_ch) {
    if (!path || out_sr <= 0 || out_ch <= 0 || out_ch > 8) return -1;
    AVFormatContext *fmt = NULL;
    if (avformat_open_input(&fmt, path, NULL, NULL) < 0) return -2;
    if (avformat_find_stream_info(fmt, NULL) < 0) {
        avformat_close_input(&fmt);
        return -3;
    }
    const AVCodec *codec = NULL;
    int aidx = av_find_best_stream(fmt, AVMEDIA_TYPE_AUDIO, -1, -1, &codec, 0);
    if (aidx < 0) {
        avformat_close_input(&fmt);
        return -4;
    }
    AVStream *st = fmt->streams[aidx];
    if (!codec) codec = avcodec_find_decoder(st->codecpar->codec_id);
    if (!codec) {
        avformat_close_input(&fmt);
        return -5;
    }
    AVCodecContext *dec = avcodec_alloc_context3(codec);
    if (!dec) {
        avformat_close_input(&fmt);
        return -6;
    }
    if (avcodec_parameters_to_context(dec, st->codecpar) < 0 || avcodec_open2(dec, codec, NULL) < 0) {
        avcodec_free_context(&dec);
        avformat_close_input(&fmt);
        return -7;
    }
    AVChannelLayout in_ch;
    memset(&in_ch, 0, sizeof(in_ch));
    int in_nb = dec->ch_layout.nb_channels > 0 ? dec->ch_layout.nb_channels : st->codecpar->ch_layout.nb_channels;
    if (in_nb <= 0) in_nb = 1;
    if (dec->ch_layout.order != AV_CHANNEL_ORDER_UNSPEC && dec->ch_layout.nb_channels > 0) {
        av_channel_layout_copy(&in_ch, &dec->ch_layout);
    } else {
        av_channel_layout_default(&in_ch, in_nb);
    }
    AVChannelLayout out_chl;
    memset(&out_chl, 0, sizeof(out_chl));
    av_channel_layout_default(&out_chl, out_ch);
    int in_sr = dec->sample_rate > 0 ? dec->sample_rate : st->codecpar->sample_rate;
    if (in_sr <= 0) in_sr = out_sr;
    SwrContext *swr = NULL;
    int r = swr_alloc_set_opts2(&swr, &out_chl, AV_SAMPLE_FMT_S16, out_sr, &in_ch,
                                dec->sample_fmt, in_sr, 0, NULL);
    if (r < 0 || !swr || swr_init(swr) < 0) {
        if (swr) swr_free(&swr);
        av_channel_layout_uninit(&in_ch);
        av_channel_layout_uninit(&out_chl);
        avcodec_free_context(&dec);
        avformat_close_input(&fmt);
        return -8;
    }
    av_channel_layout_uninit(&in_ch);
    av_channel_layout_uninit(&out_chl);
    AudioCtx *ac = (AudioCtx *)calloc(1, sizeof(AudioCtx));
    if (!ac) {
        swr_free(&swr);
        avcodec_free_context(&dec);
        avformat_close_input(&fmt);
        return -9;
    }
    ac->fmt = fmt;
    ac->dec = dec;
    ac->st = st;
    ac->stream_idx = aidx;
    ac->frame = av_frame_alloc();
    ac->pkt = av_packet_alloc();
    ac->swr = swr;
    ac->out_sr = out_sr;
    ac->out_ch = out_ch;
    ac->sample_rate = in_sr;
    ac->channels = in_nb;
    ac->codec_id = (int)st->codecpar->codec_id;
    ac->bits_per_raw_sample = st->codecpar->bits_per_raw_sample > 0
        ? st->codecpar->bits_per_raw_sample : st->codecpar->bits_per_coded_sample;
    if (st->duration != AV_NOPTS_VALUE && st->duration > 0) {
        ac->duration_ms = av_rescale_q(st->duration, st->time_base, (AVRational){1, 1000});
    } else if (fmt->duration != AV_NOPTS_VALUE && fmt->duration > 0) {
        ac->duration_ms = fmt->duration / 1000;
    }
    ac->start_ts = (st->start_time != AV_NOPTS_VALUE) ? st->start_time : 0;
    if (!ac->frame || !ac->pkt) {
        ac_destroy(ac);
        return -10;
    }
    int64_t h = register_handle(KIND_AUDIO, ac);
    if (h <= 0) {
        ac_destroy(ac);
        return -11;
    }
    return h;
}

int rr_audio_close(int64_t h) {
    AudioCtx *ac = (AudioCtx *)lookup_handle(h, KIND_AUDIO, NULL);
    if (!ac) return -1;
    unregister_handle(h, KIND_AUDIO);
    ac_destroy(ac);
    return 0;
}

int rr_audio_info(int64_t h, int32_t *out_info, int cap) {
    if (!out_info || cap < 8) return -1;
    AudioCtx *ac = (AudioCtx *)lookup_handle(h, KIND_AUDIO, NULL);
    if (!ac) return -1;
    memset(out_info, 0, (size_t)cap * sizeof(int32_t));
    out_info[0] = ac->sample_rate;
    out_info[1] = ac->channels;
    out_info[2] = (int32_t)(ac->duration_ms > 2147483647 ? 2147483647 : ac->duration_ms);
    out_info[3] = ac->codec_id;
    out_info[4] = ac->bits_per_raw_sample;
    return 0;
}

static int ac_next_frame(AudioCtx *ac) {
    for (int guard = 0; guard < 2000000; guard++) {
        int r = avcodec_receive_frame(ac->dec, ac->frame);
        if (r == 0) {
            ac->frames_decoded++;
            return 1;
        }
        if (r == AVERROR_EOF) return 0;
        if (r != AVERROR(EAGAIN)) return -1;
        if (!ac->eof) {
            int rr = av_read_frame(ac->fmt, ac->pkt);
            if (rr >= 0) {
                if (ac->pkt->stream_index == ac->stream_idx) {
                    int sr = avcodec_send_packet(ac->dec, ac->pkt);
                    av_packet_unref(ac->pkt);
                    if (sr < 0 && sr != AVERROR(EAGAIN) && sr != AVERROR_EOF) return -1;
                } else {
                    av_packet_unref(ac->pkt);
                }
                continue;
            }
            if (rr == AVERROR_EOF) {
                ac->eof = 1;
                continue;
            }
            return -1;
        }
        if (!ac->flush_sent) {
            int sr = avcodec_send_packet(ac->dec, NULL);
            ac->flush_sent = 1;
            if (sr < 0 && sr != AVERROR_EOF) return -1;
            continue;
        }
    }
    return -1;
}

static int ac_ensure_pending(AudioCtx *ac, size_t frames) {
    if (ac->pending_cap_frames >= frames) return 0;
    size_t cap = frames + 256;
    size_t bytes = cap * (size_t)ac->out_ch * sizeof(int16_t);
    int16_t *np = (int16_t *)realloc(ac->pending, bytes);
    if (!np) return -1;
    ac->pending = np;
    ac->pending_cap_frames = cap;
    return 0;
}

static int ac_convert_frame(AudioCtx *ac) {
    AVFrame *f = ac->frame;
    int in_sr = f->sample_rate > 0 ? f->sample_rate : ac->dec->sample_rate;
    if (in_sr <= 0) in_sr = ac->out_sr;
    int64_t delay = swr_get_delay(ac->swr, in_sr);
    int max_out = (int)av_rescale_rnd(delay + f->nb_samples, ac->out_sr, in_sr, AV_ROUND_UP) + 64;
    if (max_out <= 0) return -1;
    if (ac_ensure_pending(ac, (size_t)max_out) < 0) return -1;
    uint8_t *out_arr[1] = { (uint8_t *)ac->pending };
    const uint8_t **in_arr = (const uint8_t **)f->extended_data;
    int got = swr_convert(ac->swr, out_arr, max_out, in_arr, f->nb_samples);
    if (got < 0) return -1;
    ac->pending_frames = (size_t)got;
    ac->pending_pos = 0;
    return got;
}

int rr_audio_read_interleaved_i16(int64_t h, int16_t *out_buf, size_t max_samples_per_ch, size_t *out_frames_read) {
    if (!out_frames_read) return -1;
    *out_frames_read = 0;
    AudioCtx *ac = (AudioCtx *)lookup_handle(h, KIND_AUDIO, NULL);
    if (!ac) return -1;
    if (max_samples_per_ch > 0 && !out_buf) return -1;
    if (max_samples_per_ch > 1073741824u / ((size_t)ac->out_ch * sizeof(int16_t))) return -1;
    if (max_samples_per_ch == 0) return 0;
    int attempts = 0;
    while (ac->pending_pos >= ac->pending_frames && attempts < 100000) {
        attempts++;
        ac->pending_pos = 0;
        ac->pending_frames = 0;
        int fr = ac_next_frame(ac);
        if (fr < 0) return -1;
        if (fr == 1) {
            int got = ac_convert_frame(ac);
            if (got < 0) return -1;
            if (got > 0) break;
            continue;
        }
        if (!ac->swr_flushed) {
            ac->swr_flushed = 1;
            if (ac_ensure_pending(ac, 4096) < 0) return -1;
            uint8_t *out_arr[1] = { (uint8_t *)ac->pending };
            int got = swr_convert(ac->swr, out_arr, 4096, NULL, 0);
            if (got < 0) return -1;
            ac->pending_frames = (size_t)got;
            ac->pending_pos = 0;
            if (got > 0) break;
            return 0;
        }
        return 0;
    }
    size_t avail = ac->pending_frames - ac->pending_pos;
    if (avail == 0) return 0;
    size_t copy = max_samples_per_ch < avail ? max_samples_per_ch : avail;
    size_t samples = copy * (size_t)ac->out_ch;
    memcpy(out_buf, ac->pending + ac->pending_pos * (size_t)ac->out_ch, samples * sizeof(int16_t));
    ac->pending_pos += copy;
    if (ac->pending_pos >= ac->pending_frames) {
        ac->pending_pos = 0;
        ac->pending_frames = 0;
    }
    *out_frames_read = copy;
    return 1;
}

// ============================================================================
// WebP (libwebp decode/encode + libwebpdemux animation)
// ============================================================================

int rr_webp_info(const uint8_t *data, size_t data_len, int32_t *out_w, int32_t *out_h) {
    if (!data || data_len == 0 || !out_w || !out_h) return -1;
    int w = 0, h = 0;
    if (!WebPGetInfo(data, data_len, &w, &h) || w <= 0 || h <= 0) return -2;
    *out_w = w;
    *out_h = h;
    return 0;
}

int rr_webp_decode_rgba(const uint8_t *data, size_t data_len, uint8_t *out_rgba, size_t out_cap,
                        int32_t *out_w, int32_t *out_h) {
    if (!data || data_len == 0 || !out_w || !out_h) return -1;
    int w = 0, h = 0;
    if (!WebPGetInfo(data, data_len, &w, &h) || w <= 0 || h <= 0) return -2;
    uint64_t need = (uint64_t)w * (uint64_t)h * 4u;
    if (need > out_cap || !out_rgba) return -3;
    int dw = 0, dh = 0;
    uint8_t *rgba = WebPDecodeRGBA(data, data_len, &dw, &dh);
    if (!rgba) return -4;
    if (dw != w || dh != h) {
        WebPFree(rgba);
        return -5;
    }
    memcpy(out_rgba, rgba, (size_t)need);
    WebPFree(rgba);
    *out_w = w;
    *out_h = h;
    return 0;
}

int rr_webp_encode_rgba(const uint8_t *rgba, int32_t w, int32_t h, int32_t lossless,
                        float quality, uint8_t *out_buf, size_t out_cap, size_t *out_len) {
    if (!rgba || w <= 0 || h <= 0 || !out_len) return -1;
    if ((uint64_t)w * (uint64_t)h * 4u > 1073741824u) return -1;
    uint8_t *encoded = NULL;
    size_t sz = 0;
    if (lossless) {
        sz = WebPEncodeLosslessRGBA(rgba, w, h, w * 4, &encoded);
    } else {
        if (quality < 0.0f) quality = 75.0f;
        if (quality > 100.0f) quality = 100.0f;
        sz = WebPEncodeRGBA(rgba, w, h, w * 4, quality, &encoded);
    }
    if (sz == 0 || !encoded) {
        *out_len = 0;
        return -2;
    }
    *out_len = sz;
    if (!out_buf || out_cap < sz) {
        WebPFree(encoded);
        return -3;
    }
    memcpy(out_buf, encoded, sz);
    WebPFree(encoded);
    return 0;
}

int rr_webp_anim_durations(const uint8_t *data, size_t data_len, int32_t *out_delays, int32_t cap) {
    if (!data || data_len == 0) return -1;
    WebPData wd;
    wd.bytes = data;
    wd.size = data_len;
    WebPDemuxer *dm = WebPDemux(&wd);
    if (!dm) return -2;
    int n = (int)WebPDemuxGetI(dm, WEBP_FF_FRAME_COUNT);
    if (n <= 0) {
        WebPDemuxDelete(dm);
        return -3;
    }
    if (out_delays && cap >= n) {
        WebPIterator iter;
        memset(&iter, 0, sizeof(iter));
        for (int i = 1; i <= n; i++) {
            if (!WebPDemuxGetFrame(dm, i, &iter)) {
                n = -4;
                break;
            }
            out_delays[i - 1] = (int32_t)iter.duration;
            WebPDemuxReleaseIterator(&iter);
        }
    }
    WebPDemuxDelete(dm);
    return n;
}

int rr_webp_anim_decode_frame(const uint8_t *data, size_t data_len, int32_t frame_index,
                              uint8_t *out_rgba, size_t out_cap, int32_t *out_meta, int32_t meta_cap) {
    if (!data || data_len == 0 || frame_index < 0 || !out_rgba || !out_meta || meta_cap < 6) return -1;
    WebPData wd;
    wd.bytes = data;
    wd.size = data_len;
    WebPAnimDecoderOptions opts;
    if (!WebPAnimDecoderOptionsInit(&opts)) return -2;
    opts.color_mode = MODE_RGBA;
    WebPAnimDecoder *dec = WebPAnimDecoderNew(&wd, &opts);
    if (!dec) return -3;
    WebPAnimInfo info;
    memset(&info, 0, sizeof(info));
    if (!WebPAnimDecoderGetInfo(dec, &info)) {
        WebPAnimDecoderDelete(dec);
        return -4;
    }
    int fc = (int)info.frame_count;
    int cw = (int)info.canvas_width;
    int ch = (int)info.canvas_height;
    if (cw <= 0 || ch <= 0 || fc <= 0 || frame_index >= fc ||
        (uint64_t)cw * (uint64_t)ch * 4u > out_cap) {
        WebPAnimDecoderDelete(dec);
        return -5;
    }
    uint8_t *buf = NULL;
    int timestamp = 0;
    int cur = 0;
    int found = 0;
    int ts_found = 0;
    while (WebPAnimDecoderHasMoreFrames(dec)) {
        if (!WebPAnimDecoderGetNext(dec, &buf, &timestamp)) break;
        if (cur == frame_index) {
            if (!buf) break;
            memcpy(out_rgba, buf, (size_t)cw * (size_t)ch * 4u);
            found = 1;
            ts_found = timestamp;
            break;
        }
        cur++;
    }
    WebPAnimDecoderDelete(dec);
    if (!found) return -6;
    out_meta[0] = cw;
    out_meta[1] = ch;
    out_meta[2] = fc;
    out_meta[3] = ts_found;
    out_meta[4] = frame_index;
    out_meta[5] = 1;
    return 0;
}
