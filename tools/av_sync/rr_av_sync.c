#define _POSIX_C_SOURCE 200809L

#include "rr_av_sync.h"

#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifdef __AVX2__
#include <immintrin.h>
#endif

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

/* =========================================================================
 * Timing & Utility Helpers
 * ========================================================================= */

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

static inline float clampf_01(float x) {
    if (x < 0.0f) return 0.0f;
    if (x > 1.0f) return 1.0f;
    return x;
}

static int is_power_of_two(int n) {
    return n > 0 && (n & (n - 1)) == 0;
}

static int sanitize_fft_size(int n) {
    if (n == 1024 || n == 2048) return n;
    return 2048;
}

static int sanitize_bins(int b, int max_bins) {
    if (b < 16) b = 16;
    if (b > 512) b = 512;
    if (b > max_bins) b = max_bins;
    if (!is_power_of_two(b)) {
        int p = 16;
        while (p * 2 <= b) p *= 2;
        b = p;
    }
    return b;
}

const char *rr_av_simd_info(void) {
#if defined(__AVX2__) && defined(__FMA__)
    return "AVX2+FMA";
#elif defined(__AVX2__)
    return "AVX2";
#else
    return "Scalar";
#endif
}

RrAvConfig rr_av_default_config(void) {
    RrAvConfig cfg;
    cfg.fps = 30.0;
    cfg.fft_size = 2048;
    cfg.spectrum_bins = 64;
    cfg.bpm_min = 65.0;
    cfg.bpm_max = 195.0;
    cfg.impulse_decay_sec = 0.14;
    return cfg;
}

/* =========================================================================
 * Native WAV Reader (PCM8/16/24/32, IEEE Float32, WAVE_FORMAT_EXTENSIBLE)
 * ========================================================================= */

static inline uint16_t rd_u16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static inline uint32_t rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] |
           ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static inline int16_t rd_s16(const uint8_t *p) {
    return (int16_t)rd_u16(p);
}

static inline int32_t rd_s32(const uint8_t *p) {
    return (int32_t)rd_u32(p);
}

int rr_av_load_wav(const char *wav_path,
                   float **out_samples,
                   int *out_num_samples,
                   int *out_sample_rate,
                   int *out_channels) {
    if (!wav_path || !out_samples || !out_num_samples || !out_sample_rate || !out_channels) {
        return -1;
    }
    *out_samples = NULL;
    *out_num_samples = 0;
    *out_sample_rate = 0;
    *out_channels = 0;

    int fd = open(wav_path, O_RDONLY);
    if (fd < 0) return -2;

    struct stat st;
    if (fstat(fd, &st) != 0 || st.st_size < 44) {
        close(fd);
        return -4;
    }
    size_t fsize = (size_t)st.st_size;

    uint8_t *buf = (uint8_t *)mmap(NULL, fsize, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (buf == MAP_FAILED) {
        return -5;
    }

    if (memcmp(buf, "RIFF", 4) != 0 || memcmp(buf + 8, "WAVE", 4) != 0) {
        munmap(buf, fsize);
        return -7;
    }

    int have_fmt = 0;
    int have_data = 0;
    uint16_t audio_fmt = 0;
    uint16_t channels = 0;
    uint32_t sample_rate = 0;
    uint16_t bits_per_sample = 0;
    uint16_t block_align = 0;
    const uint8_t *data_ptr = NULL;
    size_t data_bytes = 0;

    size_t pos = 12;
    while (pos + 8 <= fsize) {
        const uint8_t *cid = buf + pos;
        uint32_t csize = rd_u32(buf + pos + 4);
        pos += 8;
        if (pos + (size_t)csize > fsize) {
            if (memcmp(cid, "data", 4) == 0) {
                csize = (uint32_t)(fsize - pos);
            } else {
                break;
            }
        }
        if (memcmp(cid, "fmt ", 4) == 0 && csize >= 16) {
            audio_fmt = rd_u16(buf + pos);
            channels = rd_u16(buf + pos + 2);
            sample_rate = rd_u32(buf + pos + 4);
            block_align = rd_u16(buf + pos + 12);
            bits_per_sample = rd_u16(buf + pos + 14);
            if (audio_fmt == 0xFFFE && csize >= 40) {
                audio_fmt = rd_u16(buf + pos + 24);
            }
            have_fmt = 1;
        } else if (memcmp(cid, "data", 4) == 0) {
            data_ptr = buf + pos;
            data_bytes = (size_t)csize;
            have_data = 1;
        }
        pos += (size_t)csize;
        if (csize & 1u) pos += 1;
        if (have_fmt && have_data) break;
    }

    if (!have_fmt || !have_data || channels == 0 || sample_rate == 0 || bits_per_sample == 0) {
        munmap(buf, fsize);
        return -8;
    }
    size_t bytes_per_sample = (size_t)bits_per_sample / 8;
    if (bytes_per_sample == 0) {
        munmap(buf, fsize);
        return -9;
    }
    size_t frame_bytes = block_align ? (size_t)block_align : (size_t)channels * bytes_per_sample;
    if (frame_bytes == 0) {
        munmap(buf, fsize);
        return -9;
    }
    size_t num_frames = data_bytes / frame_bytes;
    if (num_frames == 0) {
        munmap(buf, fsize);
        return -10;
    }

    float *mono = (float *)malloc(num_frames * sizeof(float));
    if (!mono) {
        munmap(buf, fsize);
        return -5;
    }

    if (audio_fmt == 1 && bits_per_sample == 16 && channels == 2) {
        const int16_t *s16 = (const int16_t *)data_ptr;
        const float scale = 0.5f / 32768.0f;
        size_t i = 0;
#ifdef __AVX2__
        const __m256 vscale = _mm256_set1_ps(scale);
        const __m256i ones = _mm256_set1_epi16(1);
        for (; i + 8 <= num_frames; i += 8) {
            __m256i raw = _mm256_loadu_si256((const __m256i *)(s16 + i * 2));
            __m256i sum32 = _mm256_madd_epi16(raw, ones);
            __m256 fout = _mm256_mul_ps(_mm256_cvtepi32_ps(sum32), vscale);
            _mm256_storeu_ps(mono + i, fout);
        }
#endif
        for (; i < num_frames; i++) {
            mono[i] = ((float)s16[i * 2] + (float)s16[i * 2 + 1]) * scale;
        }
    } else if (audio_fmt == 1 && bits_per_sample == 16 && channels == 1) {
        const int16_t *s16 = (const int16_t *)data_ptr;
        const float scale = 1.0f / 32768.0f;
        size_t i = 0;
#ifdef __AVX2__
        const __m256 vscale = _mm256_set1_ps(scale);
        for (; i + 8 <= num_frames; i += 8) {
            __m128i raw16 = _mm_loadu_si128((const __m128i *)(s16 + i));
            __m256i raw32 = _mm256_cvtepi16_epi32(raw16);
            __m256 fout = _mm256_mul_ps(_mm256_cvtepi32_ps(raw32), vscale);
            _mm256_storeu_ps(mono + i, fout);
        }
#endif
        for (; i < num_frames; i++) {
            mono[i] = (float)s16[i] * scale;
        }
    } else if (audio_fmt == 1 && bits_per_sample == 16) {
        const float inv_ch = 1.0f / ((float)channels * 32768.0f);
        for (size_t i = 0; i < num_frames; i++) {
            const uint8_t *fp_ptr = data_ptr + i * frame_bytes;
            float acc = 0.0f;
            for (uint16_t c = 0; c < channels; c++) {
                acc += (float)rd_s16(fp_ptr + (size_t)c * 2);
            }
            mono[i] = acc * inv_ch;
        }
    } else if (audio_fmt == 1 && bits_per_sample == 32) {
        const double inv_ch = 1.0 / ((double)channels * 2147483648.0);
        for (size_t i = 0; i < num_frames; i++) {
            const uint8_t *fp_ptr = data_ptr + i * frame_bytes;
            double acc = 0.0;
            for (uint16_t c = 0; c < channels; c++) {
                acc += (double)rd_s32(fp_ptr + (size_t)c * 4);
            }
            mono[i] = (float)(acc * inv_ch);
        }
    } else if (audio_fmt == 1 && bits_per_sample == 24) {
        const float inv_ch = 1.0f / ((float)channels * 8388608.0f);
        for (size_t i = 0; i < num_frames; i++) {
            const uint8_t *fp_ptr = data_ptr + i * frame_bytes;
            float acc = 0.0f;
            for (uint16_t c = 0; c < channels; c++) {
                const uint8_t *s = fp_ptr + (size_t)c * 3;
                int32_t v = (int32_t)((uint32_t)s[0] | ((uint32_t)s[1] << 8) | ((uint32_t)s[2] << 16));
                if (v & 0x800000) v |= ~0xFFFFFF;
                acc += (float)v;
            }
            mono[i] = acc * inv_ch;
        }
    } else if (audio_fmt == 1 && bits_per_sample == 8) {
        const float inv_ch = 1.0f / ((float)channels * 128.0f);
        for (size_t i = 0; i < num_frames; i++) {
            const uint8_t *fp_ptr = data_ptr + i * frame_bytes;
            float acc = 0.0f;
            for (uint16_t c = 0; c < channels; c++) {
                acc += (float)((int)fp_ptr[c] - 128);
            }
            mono[i] = acc * inv_ch;
        }
    } else if (audio_fmt == 3 && bits_per_sample == 32) {
        const float inv_ch = 1.0f / (float)channels;
        for (size_t i = 0; i < num_frames; i++) {
            const uint8_t *fp_ptr = data_ptr + i * frame_bytes;
            float acc = 0.0f;
            for (uint16_t c = 0; c < channels; c++) {
                float v = 0.0f;
                memcpy(&v, fp_ptr + (size_t)c * 4, 4);
                acc += v;
            }
            mono[i] = acc * inv_ch;
        }
    } else {
        free(mono);
        munmap(buf, fsize);
        return -11;
    }

    munmap(buf, fsize);
    *out_samples = mono;
    *out_num_samples = (int)num_frames;
    *out_sample_rate = (int)sample_rate;
    *out_channels = (int)channels;
    return 0;
}

void rr_av_free_buffer(void *ptr) {
    free(ptr);
}

/* =========================================================================
 * AVX2 + FMA Real-Input Radix-2 FFT via M = N/2 Complex FFT (2x Speedup)
 * ========================================================================= */

typedef struct {
    int n;              /* Real FFT size (e.g. 512, 1024, 2048) */
    int m;              /* Complex FFT size = n / 2 */
    int *bitrev;        /* Length m */
    float *hann;        /* Length n */
    float hann_sum_sq;
    float *tw_r;        /* Length m (per-stage twiddles for M-pt complex FFT) */
    float *tw_i;        /* Length m */
    float *utw_r;       /* Length m/2 + 1 (unpack twiddles exp(-2*pi*i*k/n)) */
    float *utw_i;       /* Length m/2 + 1 */
    float *re;          /* Length m */
    float *im;          /* Length m */
    float *mag;         /* Length m (= n/2 positive frequency magnitudes) */
} FftPlan;

static int fft_plan_init(FftPlan *plan, int n) {
    memset(plan, 0, sizeof(*plan));
    plan->n = n;
    const int m = n >> 1;
    plan->m = m;
    int l2m = 0;
    while ((1 << l2m) < m) l2m++;

    plan->bitrev = (int *)malloc((size_t)m * sizeof(int));
    plan->hann = (float *)malloc((size_t)n * sizeof(float));
    plan->tw_r = (float *)malloc((size_t)m * sizeof(float));
    plan->tw_i = (float *)malloc((size_t)m * sizeof(float));
    plan->utw_r = (float *)malloc((size_t)(m / 2 + 1) * sizeof(float));
    plan->utw_i = (float *)malloc((size_t)(m / 2 + 1) * sizeof(float));
    plan->re = (float *)malloc((size_t)m * sizeof(float));
    plan->im = (float *)malloc((size_t)m * sizeof(float));
    plan->mag = (float *)malloc((size_t)m * sizeof(float));

    if (!plan->bitrev || !plan->hann || !plan->tw_r || !plan->tw_i ||
        !plan->utw_r || !plan->utw_i || !plan->re || !plan->im || !plan->mag) {
        return -1;
    }

    for (int i = 0; i < m; i++) {
        int r = 0;
        int x = i;
        for (int b = 0; b < l2m; b++) {
            r = (r << 1) | (x & 1);
            x >>= 1;
        }
        plan->bitrev[i] = r;
    }

    double sum_sq = 0.0;
    for (int i = 0; i < n; i++) {
        double w = 0.5 * (1.0 - cos((2.0 * M_PI * (double)i) / (double)(n - 1)));
        plan->hann[i] = (float)w;
        sum_sq += w * w;
    }
    plan->hann_sum_sq = (float)sum_sq;

    for (int half = 1; half < m; half <<= 1) {
        int len = half << 1;
        int base = half - 1;
        double ang_step = -2.0 * M_PI / (double)len;
        for (int j = 0; j < half; j++) {
            double ang = ang_step * (double)j;
            plan->tw_r[base + j] = (float)cos(ang);
            plan->tw_i[base + j] = (float)sin(ang);
        }
    }

    for (int k = 0; k <= m / 2; k++) {
        double ang = (-2.0 * M_PI * (double)k) / (double)n;
        plan->utw_r[k] = (float)cos(ang);
        plan->utw_i[k] = (float)sin(ang);
    }
    return 0;
}

static void fft_plan_free(FftPlan *plan) {
    free(plan->bitrev);
    free(plan->hann);
    free(plan->tw_r);
    free(plan->tw_i);
    free(plan->utw_r);
    free(plan->utw_i);
    free(plan->re);
    free(plan->im);
    free(plan->mag);
    memset(plan, 0, sizeof(*plan));
}

/* Compute Hann-windowed Real FFT centered at `center` -> populates plan->mag[0..n/2-1]. */
static void fft_compute_centered(FftPlan *plan,
                                 const float *samples,
                                 int num_samples,
                                 int center) {
    const int n = plan->n;
    const int m = plan->m;
    const int start = center - m;
    const int *bitrev = plan->bitrev;
    const float *hann = plan->hann;
    float *re = plan->re;
    float *im = plan->im;

    /* Pack even samples into re[], odd samples into im[] in bit-reversed order */
    if (start >= 0 && start + n <= num_samples) {
        const float *src = samples + start;
        for (int k = 0; k < m; k++) {
            int br = bitrev[k];
            int idx = k << 1;
            re[br] = src[idx] * hann[idx];
            im[br] = src[idx + 1] * hann[idx + 1];
        }
    } else {
        for (int k = 0; k < m; k++) {
            int br = bitrev[k];
            int i0 = start + (k << 1);
            int i1 = i0 + 1;
            float s0 = (i0 >= 0 && i0 < num_samples) ? samples[i0] : 0.0f;
            float s1 = (i1 >= 0 && i1 < num_samples) ? samples[i1] : 0.0f;
            re[br] = s0 * hann[k << 1];
            im[br] = s1 * hann[(k << 1) + 1];
        }
    }

    /* Stage 1 (half=1, w=1) */
    for (int i = 0; i < m; i += 2) {
        float ur = re[i], ui = im[i];
        float vr = re[i + 1], vi = im[i + 1];
        re[i] = ur + vr;
        im[i] = ui + vi;
        re[i + 1] = ur - vr;
        im[i + 1] = ui - vi;
    }

    /* Stage 2 (half=2: j=0 w=1, j=1 w=-i) */
    for (int i = 0; i < m; i += 4) {
        float u0r = re[i], u0i = im[i], v0r = re[i + 2], v0i = im[i + 2];
        float u1r = re[i + 1], u1i = im[i + 1], v1r = re[i + 3], v1i = im[i + 3];
        re[i] = u0r + v0r;
        im[i] = u0i + v0i;
        re[i + 2] = u0r - v0r;
        im[i + 2] = u0i - v0i;
        /* (v1r + i*v1i)*(-i) = v1i - i*v1r */
        re[i + 1] = u1r + v1i;
        im[i + 1] = u1i - v1r;
        re[i + 3] = u1r - v1i;
        im[i + 3] = u1i + v1r;
    }

    /* Stage 3 (half=4) */
    {
        const float *tw_r = plan->tw_r + 3;
        const float *tw_i = plan->tw_i + 3;
        for (int i = 0; i < m; i += 8) {
            for (int j = 0; j < 4; j++) {
                float ur = re[i + j], ui = im[i + j];
                float vr = re[i + j + 4], vi = im[i + j + 4];
                float wr = tw_r[j], wi = tw_i[j];
                float tr = vr * wr - vi * wi;
                float ti = vr * wi + vi * wr;
                re[i + j] = ur + tr;
                im[i + j] = ui + ti;
                re[i + j + 4] = ur - tr;
                im[i + j + 4] = ui - ti;
            }
        }
    }

    /* Stages half >= 8: AVX2 + FMA vectorized butterflies */
    for (int half = 8; half < m; half <<= 1) {
        const int len = half << 1;
        const float *tw_r = plan->tw_r + (half - 1);
        const float *tw_i = plan->tw_i + (half - 1);

#if defined(__AVX2__)
        for (int i = 0; i < m; i += len) {
            float *ur_ptr = re + i;
            float *ui_ptr = im + i;
            float *vr_ptr = re + i + half;
            float *vi_ptr = im + i + half;
            for (int j = 0; j < half; j += 8) {
                __m256 ur = _mm256_loadu_ps(ur_ptr + j);
                __m256 ui = _mm256_loadu_ps(ui_ptr + j);
                __m256 vr = _mm256_loadu_ps(vr_ptr + j);
                __m256 vi = _mm256_loadu_ps(vi_ptr + j);
                __m256 wr = _mm256_loadu_ps(tw_r + j);
                __m256 wi = _mm256_loadu_ps(tw_i + j);

#if defined(__FMA__)
                __m256 tr = _mm256_fmsub_ps(vr, wr, _mm256_mul_ps(vi, wi));
                __m256 ti = _mm256_fmadd_ps(vr, wi, _mm256_mul_ps(vi, wr));
#else
                __m256 tr = _mm256_sub_ps(_mm256_mul_ps(vr, wr), _mm256_mul_ps(vi, wi));
                __m256 ti = _mm256_add_ps(_mm256_mul_ps(vr, wi), _mm256_mul_ps(vi, wr));
#endif
                _mm256_storeu_ps(ur_ptr + j, _mm256_add_ps(ur, tr));
                _mm256_storeu_ps(ui_ptr + j, _mm256_add_ps(ui, ti));
                _mm256_storeu_ps(vr_ptr + j, _mm256_sub_ps(ur, tr));
                _mm256_storeu_ps(vi_ptr + j, _mm256_sub_ps(ui, ti));
            }
        }
#else
        for (int i = 0; i < m; i += len) {
            for (int j = 0; j < half; j++) {
                float ur = re[i + j], ui = im[i + j];
                float vr = re[i + j + half], vi = im[i + j + half];
                float wr = tw_r[j], wi = tw_i[j];
                float tr = vr * wr - vi * wi;
                float ti = vr * wi + vi * wr;
                re[i + j] = ur + tr;
                im[i + j] = ui + ti;
                re[i + j + half] = ur - tr;
                im[i + j + half] = ui - ti;
            }
        }
#endif
    }

    /* Unpack real-input spectrum squared magnitudes, then AVX2 sqrtf over mag[0..m-1] */
    float *mag = plan->mag;
    const float *utw_r = plan->utw_r;
    const float *utw_i = plan->utw_i;
    float dc = re[0] + im[0];
    mag[0] = dc * dc;
    const int half_m = m >> 1;
    for (int k = 1; k < half_m; k++) {
        int k2 = m - k;
        float zkr = re[k], zki = im[k];
        float zk2r = re[k2], zk2i = im[k2];
        float er = 0.5f * (zkr + zk2r);
        float ei = 0.5f * (zki - zk2i);
        float or_ = 0.5f * (zki + zk2i);
        float oi = -0.5f * (zkr - zk2r);
        float wr = utw_r[k], wi = utw_i[k];
        float tr = or_ * wr - oi * wi;
        float ti = or_ * wi + oi * wr;
        float x1r = er + tr, x1i = ei + ti;
        float x2r = er - tr, x2i = ti - ei;
        mag[k] = x1r * x1r + x1i * x1i;
        mag[k2] = x2r * x2r + x2i * x2i;
    }
    mag[half_m] = re[half_m] * re[half_m] + im[half_m] * im[half_m];

    int k = 0;
#ifdef __AVX2__
    for (; k + 8 <= m; k += 8) {
        _mm256_storeu_ps(mag + k, _mm256_sqrt_ps(_mm256_loadu_ps(mag + k)));
    }
#endif
    for (; k < m; k++) {
        mag[k] = sqrtf(mag[k]);
    }
}

/* Downsample N/2 positive FFT magnitudes into num_bins (power of 2 in 16..512), normalized to [0, 1]. */
static void downsample_spectrum(const float *mag, int fft_size, int num_bins, float *out_bins) {
    const int half_n = fft_size >> 1;
    const int group = half_n / num_bins;
    const float inv_coherent = 4.0f / (float)fft_size;

    for (int b = 0; b < num_bins; b++) {
        int lo = b * group;
        int hi = lo + group;
        float peak = 0.0f;
        for (int k = lo; k < hi; k++) {
            if (k == 0 && group > 1) continue;
            if (mag[k] > peak) peak = mag[k];
        }
        out_bins[b] = clampf_01(peak * inv_coherent);
    }
}

/* =========================================================================
 * ITU-R BS.1770 K-Weighting Frequency Response |H_K(e^{j w})|^2 (Parseval)
 * ========================================================================= */

typedef struct {
    double b0, b1, b2;
    double a1, a2;
} BiquadD;

static double biquad_mag_sq(const BiquadD *q, double w) {
    double c1 = cos(w);
    double s1 = sin(w);
    double c2 = cos(2.0 * w);
    double s2 = sin(2.0 * w);
    double nr = q->b0 + q->b1 * c1 + q->b2 * c2;
    double ni = -q->b1 * s1 - q->b2 * s2;
    double dr = 1.0 + q->a1 * c1 + q->a2 * c2;
    double di = -q->a1 * s1 - q->a2 * s2;
    return (nr * nr + ni * ni) / (dr * dr + di * di + 1e-30);
}

static void compute_k_weight_table(double fs, int fft_size, float *out_k_sq) {
    BiquadD shelf, hp;
    const double db = 3.999843853973347;
    const double f0 = 1681.974450955533;
    const double Q = 0.7071752369554196;
    const double K = tan(M_PI * f0 / fs);
    const double Vh = pow(10.0, db / 20.0);
    const double Vb = pow(Vh, 0.4996667741545416);
    const double a0_s = 1.0 + K / Q + K * K;
    shelf.b0 = (Vh + Vb * K / Q + K * K) / a0_s;
    shelf.b1 = (2.0 * (K * K - Vh)) / a0_s;
    shelf.b2 = (Vh - Vb * K / Q + K * K) / a0_s;
    shelf.a1 = (2.0 * (K * K - 1.0)) / a0_s;
    shelf.a2 = (1.0 - K / Q + K * K) / a0_s;

    const double f0_h = 38.13547087602444;
    const double Q_h = 0.5003270373238773;
    const double Kh = tan(M_PI * f0_h / fs);
    const double a0_h = 1.0 + Kh / Q_h + Kh * Kh;
    hp.b0 = 1.0 / a0_h;
    hp.b1 = -2.0 / a0_h;
    hp.b2 = 1.0 / a0_h;
    hp.a1 = (2.0 * (Kh * Kh - 1.0)) / a0_h;
    hp.a2 = (1.0 - Kh / Q_h + Kh * Kh) / a0_h;

    const int half_n = fft_size >> 1;
    out_k_sq[0] = 0.0f;
    for (int k = 1; k < half_n; k++) {
        double w = (2.0 * M_PI * (double)k) / (double)fft_size;
        out_k_sq[k] = (float)(biquad_mag_sq(&shelf, w) * biquad_mag_sq(&hp, w));
    }
}

/* =========================================================================
 * Median & Quantile Helpers for Adaptive Onset Thresholding
 * ========================================================================= */

static float small_median(const float *arr, int count) {
    float tmp[64];
    int n = count < 64 ? count : 64;
    for (int i = 0; i < n; i++) tmp[i] = arr[i];
    for (int i = 1; i < n; i++) {
        float key = tmp[i];
        int j = i - 1;
        while (j >= 0 && tmp[j] > key) {
            tmp[j + 1] = tmp[j];
            j--;
        }
        tmp[j + 1] = key;
    }
    return tmp[n / 2];
}

static int cmp_float_asc(const void *a, const void *b) {
    float fa = *(const float *)a;
    float fb = *(const float *)b;
    return (fa > fb) - (fa < fb);
}

static void adaptive_median_normalize(const float *raw, int n, int half_win, float *out) {
    if (n <= 0) return;
    float *sub = (float *)malloc((size_t)n * sizeof(float));
    if (!sub) return;

    float max_v = 0.0f;
    for (int i = 0; i < n; i++) {
        int lo = i - half_win;
        int hi = i + half_win;
        if (lo < 0) lo = 0;
        if (hi >= n) hi = n - 1;
        float med = small_median(raw + lo, hi - lo + 1);
        float v = raw[i] - med;
        if (v < 0.0f) v = 0.0f;
        sub[i] = v;
        if (v > max_v) max_v = v;
    }

    if (max_v < 1e-6f) {
        memset(out, 0, (size_t)n * sizeof(float));
        free(sub);
        return;
    }

    float *sorted = (float *)malloc((size_t)n * sizeof(float));
    float norm = max_v;
    if (sorted) {
        int nz = 0;
        for (int i = 0; i < n; i++) {
            if (sub[i] > 1e-6f) sorted[nz++] = sub[i];
        }
        if (nz >= 8) {
            qsort(sorted, (size_t)nz, sizeof(float), cmp_float_asc);
            int idx95 = (int)((double)(nz - 1) * 0.95);
            if (sorted[idx95] > max_v * 0.15f) {
                norm = sorted[idx95];
            }
        }
        free(sorted);
    }

    float inv_norm = 1.0f / norm;
    for (int i = 0; i < n; i++) {
        float v = sub[i] * inv_norm;
        if (v > 2.0f) v = 2.0f;
        out[i] = v;
    }
    free(sub);
}

static double acf_interp(const double *acf, int max_lag, double lag) {
    if (lag < 0.0 || lag >= (double)max_lag) return 0.0;
    int i0 = (int)floor(lag);
    double frac = lag - (double)i0;
    if (i0 + 1 > max_lag) return acf[i0];
    return acf[i0] * (1.0 - frac) + acf[i0 + 1] * frac;
}

#ifdef __AVX2__
static inline float hsum256_ps(__m256 v) {
    __m128 lo = _mm256_castps256_ps128(v);
    __m128 hi = _mm256_extractf128_ps(v, 1);
    __m128 sum = _mm_add_ps(lo, hi);
    sum = _mm_hadd_ps(sum, sum);
    sum = _mm_hadd_ps(sum, sum);
    return _mm_cvtss_f32(sum);
}

static inline float hmin256_ps(__m256 v) {
    __m128 lo = _mm256_castps256_ps128(v);
    __m128 hi = _mm256_extractf128_ps(v, 1);
    __m128 m = _mm_min_ps(lo, hi);
    m = _mm_min_ps(m, _mm_movehl_ps(m, m));
    m = _mm_min_ss(m, _mm_shuffle_ps(m, m, 1));
    return _mm_cvtss_f32(m);
}

static inline float hmax256_ps(__m256 v) {
    __m128 lo = _mm256_castps256_ps128(v);
    __m128 hi = _mm256_extractf128_ps(v, 1);
    __m128 m = _mm_max_ps(lo, hi);
    m = _mm_max_ps(m, _mm_movehl_ps(m, m));
    m = _mm_max_ss(m, _mm_shuffle_ps(m, m, 1));
    return _mm_cvtss_f32(m);
}
#endif

static float dot_product_f32(const float *a, const float *b, int n) {
    int i = 0;
    float sum = 0.0f;
#ifdef __AVX2__
    __m256 acc = _mm256_setzero_ps();
    for (; i + 8 <= n; i += 8) {
        __m256 va = _mm256_loadu_ps(a + i);
        __m256 vb = _mm256_loadu_ps(b + i);
#if defined(__FMA__)
        acc = _mm256_fmadd_ps(va, vb, acc);
#else
        acc = _mm256_add_ps(acc, _mm256_mul_ps(va, vb));
#endif
    }
    sum = hsum256_ps(acc);
#endif
    for (; i < n; i++) {
        sum += a[i] * b[i];
    }
    return sum;
}

static void slice_stats_f32(const float *ptr, int cnt, float *out_rms, float *out_peak, float *out_min, float *out_max) {
    if (cnt <= 0) {
        *out_rms = 0.0f;
        *out_peak = 0.0f;
        *out_min = 0.0f;
        *out_max = 0.0f;
        return;
    }
    float wmin = ptr[0];
    float wmax = ptr[0];
    float sum_sq = 0.0f;
    int i = 0;
#ifdef __AVX2__
    if (cnt >= 8) {
        __m256 vsum = _mm256_setzero_ps();
        __m256 vmin = _mm256_set1_ps(wmin);
        __m256 vmax = _mm256_set1_ps(wmax);
        for (; i + 8 <= cnt; i += 8) {
            __m256 vx = _mm256_loadu_ps(ptr + i);
#if defined(__FMA__)
            vsum = _mm256_fmadd_ps(vx, vx, vsum);
#else
            vsum = _mm256_add_ps(vsum, _mm256_mul_ps(vx, vx));
#endif
            vmin = _mm256_min_ps(vmin, vx);
            vmax = _mm256_max_ps(vmax, vx);
        }
        sum_sq = hsum256_ps(vsum);
        wmin = hmin256_ps(vmin);
        wmax = hmax256_ps(vmax);
    }
#endif
    for (; i < cnt; i++) {
        float x = ptr[i];
        sum_sq += x * x;
        if (x < wmin) wmin = x;
        if (x > wmax) wmax = x;
    }
    *out_rms = sqrtf(sum_sq / (float)cnt);
    float pk = fabsf(wmin) > fabsf(wmax) ? fabsf(wmin) : fabsf(wmax);
    *out_peak = pk;
    *out_min = wmin;
    *out_max = wmax;
}

/* Parallel worker contexts for Step 2 (frame FFT) & Step 3 (ODF spectral flux) */
typedef struct {
    const float *mono_samples;
    int num_samples;
    int sample_rate;
    double fps;
    int fft_size;
    int spectrum_bins;
    int f_start;
    int f_end;
    const float *k_weight_sq;
    RrAvFrame *frames;
    float *spectrum;
    double *k_frame_ms;
} FrameFftJob;

static void *frame_fft_worker(void *arg) {
    FrameFftJob *job = (FrameFftJob *)arg;
    FftPlan plan;
    if (fft_plan_init(&plan, job->fft_size) != 0) return NULL;

    const int half_n = job->fft_size >> 1;
    const double df = (double)job->sample_rate / (double)job->fft_size;
    const double parseval_ms = 2.0 / ((double)job->fft_size * (double)plan.hann_sum_sq);
    const double parseval_band = 2.0 * parseval_ms;

    int k_20 = (int)floor(20.0 / df);
    int k_120 = (int)ceil(120.0 / df);
    int k_400 = (int)ceil(400.0 / df);
    int k_3400 = (int)ceil(3400.0 / df);
    int k_16000 = (int)ceil(16000.0 / df);
    if (k_20 < 1) k_20 = 1;
    if (k_120 > half_n) k_120 = half_n;
    if (k_400 > half_n) k_400 = half_n;
    if (k_3400 > half_n) k_3400 = half_n;
    if (k_16000 > half_n) k_16000 = half_n;

    const float *k_weight_sq = job->k_weight_sq;
    for (int f = job->f_start; f < job->f_end; f++) {
        RrAvFrame *fr = &job->frames[f];
        int center = (int)llround((((double)f + 0.5) / job->fps) * (double)job->sample_rate);
        if (center < 0) center = 0;
        if (center >= job->num_samples) center = job->num_samples - 1;

        fft_compute_centered(&plan, job->mono_samples, job->num_samples, center);
        const float *mag = plan.mag;

        downsample_spectrum(mag, job->fft_size, job->spectrum_bins,
                            job->spectrum + (size_t)f * (size_t)job->spectrum_bins);

        double e_sub = 0.0, e_low = 0.0, e_voc = 0.0, e_air = 0.0;
        double e_k = 0.0;
        for (int k = k_20; k < k_120; k++) {
            float m2 = mag[k] * mag[k];
            e_sub += (double)m2;
            e_k += (double)(m2 * k_weight_sq[k]);
        }
        for (int k = k_120; k < k_400; k++) {
            float m2 = mag[k] * mag[k];
            e_low += (double)m2;
            e_k += (double)(m2 * k_weight_sq[k]);
        }
        for (int k = k_400; k < k_3400; k++) {
            float m2 = mag[k] * mag[k];
            e_voc += (double)m2;
            e_k += (double)(m2 * k_weight_sq[k]);
        }
        for (int k = k_3400; k < k_16000; k++) {
            float m2 = mag[k] * mag[k];
            e_air += (double)m2;
            e_k += (double)(m2 * k_weight_sq[k]);
        }
        for (int k = k_16000; k < half_n; k++) {
            float m2 = mag[k] * mag[k];
            e_k += (double)(m2 * k_weight_sq[k]);
        }

        job->k_frame_ms[f] = e_k * parseval_ms;
        fr->sub_bass = clampf_01((float)sqrt(e_sub * parseval_band));
        fr->low_mid = clampf_01((float)sqrt(e_low * parseval_band));
        fr->vocal_mid = clampf_01((float)sqrt(e_voc * parseval_band));
        fr->presence_air = clampf_01((float)sqrt(e_air * parseval_band));

        int pk_bin = 1;
        float pk_mag = mag[1];
        for (int k = 2; k < half_n - 1; k++) {
            if (mag[k] > pk_mag) {
                pk_mag = mag[k];
                pk_bin = k;
            }
        }
        if (pk_mag > 1e-4f) {
            double a = (double)mag[pk_bin - 1];
            double b = (double)mag[pk_bin];
            double c = (double)mag[pk_bin + 1];
            double denom = a - 2.0 * b + c;
            double delta = (fabs(denom) > 1e-12) ? (0.5 * (a - c) / denom) : 0.0;
            if (delta < -0.5) delta = -0.5;
            if (delta > 0.5) delta = 0.5;
            fr->dominant_freq_hz = (float)(((double)pk_bin + delta) * df);
        } else {
            fr->dominant_freq_hz = 0.0f;
        }
    }

    fft_plan_free(&plan);
    return NULL;
}

typedef struct {
    const float *mono_samples;
    int num_samples;
    int sample_rate;
    int odf_n;
    int odf_hop;
    int t_start;
    int t_end;
    float *flux_full;
    float *flux_kick;
} OdfJob;

static void *odf_worker(void *arg) {
    OdfJob *job = (OdfJob *)arg;
    FftPlan odf_fft;
    if (fft_plan_init(&odf_fft, job->odf_n) != 0) return NULL;

    const int odf_half = job->odf_n >> 1;
    const double odf_df = (double)job->sample_rate / (double)job->odf_n;
    int ok_20 = (int)floor(20.0 / odf_df);
    int ok_200 = (int)ceil(200.0 / odf_df);
    if (ok_20 < 1) ok_20 = 1;
    if (ok_200 > odf_half) ok_200 = odf_half;

    float *prev_comp = (float *)calloc((size_t)odf_half, sizeof(float));
    if (!prev_comp) {
        fft_plan_free(&odf_fft);
        return NULL;
    }

    const float inv_odf_norm = 4.0f / (float)job->odf_n;
    /* Start 1 step before t_start (when t_start > 0) to seed prev_comp bit-identically */
    int t_begin = (job->t_start > 0) ? (job->t_start - 1) : 0;

    for (int t = t_begin; t < job->t_end; t++) {
        int center = t * job->odf_hop + (job->odf_hop >> 1);
        fft_compute_centered(&odf_fft, job->mono_samples, job->num_samples, center);
        const float *mag = odf_fft.mag;

        int emit = (t >= job->t_start);
        float ff = 0.0f;
        float fk = 0.0f;

        int k = 1;
        for (; k < ok_200 && k < 8; k++) {
            float cv = sqrtf(mag[k] * inv_odf_norm);
            float diff = cv - prev_comp[k];
            prev_comp[k] = cv;
            if (emit && t > 0 && diff > 0.0f) {
                ff += diff;
                if (k >= ok_20 && k < ok_200) fk += diff;
            }
        }
        for (; k < 8 && k < odf_half; k++) {
            float cv = sqrtf(mag[k] * inv_odf_norm);
            float diff = cv - prev_comp[k];
            prev_comp[k] = cv;
            if (emit && t > 0 && diff > 0.0f) ff += diff;
        }
#ifdef __AVX2__
        {
            __m256 vnorm = _mm256_set1_ps(inv_odf_norm);
            __m256 vzero = _mm256_setzero_ps();
            __m256 vacc = _mm256_setzero_ps();
            for (; k + 8 <= odf_half; k += 8) {
                __m256 vm = _mm256_loadu_ps(mag + k);
                __m256 vcv = _mm256_sqrt_ps(_mm256_mul_ps(vm, vnorm));
                __m256 vprev = _mm256_loadu_ps(prev_comp + k);
                _mm256_storeu_ps(prev_comp + k, vcv);
                if (emit && t > 0) {
                    __m256 vdiff = _mm256_max_ps(vzero, _mm256_sub_ps(vcv, vprev));
                    vacc = _mm256_add_ps(vacc, vdiff);
                }
            }
            if (emit && t > 0) ff += hsum256_ps(vacc);
        }
#endif
        for (; k < odf_half; k++) {
            float cv = sqrtf(mag[k] * inv_odf_norm);
            float diff = cv - prev_comp[k];
            prev_comp[k] = cv;
            if (emit && t > 0 && diff > 0.0f) {
                ff += diff;
                if (k >= ok_20 && k < ok_200) fk += diff;
            }
        }

        if (emit) {
            job->flux_full[t] = ff;
            job->flux_kick[t] = fk;
        }
    }

    free(prev_comp);
    fft_plan_free(&odf_fft);
    return NULL;
}

/* =========================================================================
 * Core Analysis Pipeline
 * ========================================================================= */

RrAvAnalysis *rr_av_analyze_pcm_f32(const float *mono_samples,
                                    int num_samples,
                                    int sample_rate,
                                    int channels,
                                    const RrAvConfig *cfg_in) {
    if (!mono_samples || num_samples <= 0 || sample_rate <= 0) return NULL;
    double t_start = now_ms();

    RrAvConfig cfg = cfg_in ? *cfg_in : rr_av_default_config();
    if (cfg.fps <= 0.0) cfg.fps = 30.0;
    cfg.fft_size = sanitize_fft_size(cfg.fft_size);
    cfg.spectrum_bins = sanitize_bins(cfg.spectrum_bins, cfg.fft_size / 2);
    if (cfg.bpm_min < 30.0) cfg.bpm_min = 65.0;
    if (cfg.bpm_max <= cfg.bpm_min) cfg.bpm_max = 195.0;
    if (cfg.impulse_decay_sec <= 0.01) cfg.impulse_decay_sec = 0.14;

    double duration_sec = (double)num_samples / (double)sample_rate;
    int num_frames = (int)ceil(duration_sec * cfg.fps);
    if (num_frames < 1) num_frames = 1;

    RrAvAnalysis *res = (RrAvAnalysis *)calloc(1, sizeof(RrAvAnalysis));
    if (!res) return NULL;

    res->sample_rate = sample_rate;
    res->channels = channels > 0 ? channels : 1;
    res->num_samples = num_samples;
    res->duration_sec = duration_sec;
    res->fps = cfg.fps;
    res->fft_size = cfg.fft_size;
    res->num_frames = num_frames;
    res->spectrum_bins = cfg.spectrum_bins;

    res->frames = (RrAvFrame *)calloc((size_t)num_frames, sizeof(RrAvFrame));
    res->spectrum = (float *)calloc((size_t)num_frames * (size_t)cfg.spectrum_bins, sizeof(float));
    res->waveform_min = (float *)calloc((size_t)num_frames, sizeof(float));
    res->waveform_max = (float *)calloc((size_t)num_frames, sizeof(float));
    double *k_frame_ms = (double *)calloc((size_t)num_frames, sizeof(double));
    if (!res->frames || !res->spectrum || !res->waveform_min || !res->waveform_max || !k_frame_ms) {
        free(k_frame_ms);
        rr_av_free_analysis(res);
        return NULL;
    }

    /* ---------------------------------------------------------------------
     * Step 1: AVX2 Time-Domain RMS/Peak/Waveform (~0.25 ms)
     * --------------------------------------------------------------------- */
    for (int f = 0; f < num_frames; f++) {
        RrAvFrame *fr = &res->frames[f];
        fr->frame_index = f;
        fr->time_sec = (double)f / cfg.fps;

        int s0 = (int)llround(((double)f / cfg.fps) * (double)sample_rate);
        int s1_idx = (int)llround(((double)(f + 1) / cfg.fps) * (double)sample_rate);
        if (s0 < 0) s0 = 0;
        if (s1_idx > num_samples) s1_idx = num_samples;
        if (s1_idx <= s0) s1_idx = (s0 < num_samples) ? s0 + 1 : num_samples;

        slice_stats_f32(mono_samples + s0, s1_idx - s0,
                        &fr->rms, &fr->peak, &res->waveform_min[f], &res->waveform_max[f]);
    }

    /* ---------------------------------------------------------------------
     * Step 2 + Step 3: Concurrent 4-Way AVX2 Frame-FFT + ODF Spectral Flux
     * --------------------------------------------------------------------- */
    const int half_n = cfg.fft_size >> 1;
    float *k_weight_sq = (float *)malloc((size_t)half_n * sizeof(float));
    if (!k_weight_sq) {
        free(k_frame_ms);
        rr_av_free_analysis(res);
        return NULL;
    }
    compute_k_weight_table((double)sample_rate, cfg.fft_size, k_weight_sq);

    const int odf_n = 512;
    const int odf_hop = (sample_rate > 48000) ? 1024 : 512;
    const double odf_rate = (double)sample_rate / (double)odf_hop;
    int num_odf = (num_samples + odf_hop - 1) / odf_hop;
    if (num_odf < 2) num_odf = 2;

    float *flux_full = (float *)calloc((size_t)num_odf, sizeof(float));
    float *flux_kick = (float *)calloc((size_t)num_odf, sizeof(float));
    float *odf_full_norm = (float *)calloc((size_t)num_odf, sizeof(float));
    float *odf_kick_norm = (float *)calloc((size_t)num_odf, sizeof(float));
    float *odf_combined = (float *)calloc((size_t)num_odf, sizeof(float));

    if (!flux_full || !flux_kick || !odf_full_norm || !odf_kick_norm || !odf_combined) {
        free(k_weight_sq);
        free(k_frame_ms);
        free(flux_full);
        free(flux_kick);
        free(odf_full_norm);
        free(odf_kick_norm);
        free(odf_combined);
        rr_av_free_analysis(res);
        return NULL;
    }

    if (num_frames >= 64 && num_odf >= 64) {
        int f_mid = num_frames / 2;
        int o_mid = num_odf / 2;
        FrameFftJob fj0 = {
            mono_samples, num_samples, sample_rate, cfg.fps, cfg.fft_size, cfg.spectrum_bins,
            0, f_mid, k_weight_sq, res->frames, res->spectrum, k_frame_ms
        };
        FrameFftJob fj1 = {
            mono_samples, num_samples, sample_rate, cfg.fps, cfg.fft_size, cfg.spectrum_bins,
            f_mid, num_frames, k_weight_sq, res->frames, res->spectrum, k_frame_ms
        };
        OdfJob oj0 = {
            mono_samples, num_samples, sample_rate, odf_n, odf_hop,
            0, o_mid, flux_full, flux_kick
        };
        OdfJob oj1 = {
            mono_samples, num_samples, sample_rate, odf_n, odf_hop,
            o_mid, num_odf, flux_full, flux_kick
        };

        pthread_t th1, th2, th3;
        pthread_create(&th1, NULL, frame_fft_worker, &fj1);
        pthread_create(&th2, NULL, odf_worker, &oj0);
        pthread_create(&th3, NULL, odf_worker, &oj1);
        frame_fft_worker(&fj0);
        pthread_join(th1, NULL);
        pthread_join(th2, NULL);
        pthread_join(th3, NULL);
    } else {
        FrameFftJob fj = {
            mono_samples, num_samples, sample_rate, cfg.fps, cfg.fft_size, cfg.spectrum_bins,
            0, num_frames, k_weight_sq, res->frames, res->spectrum, k_frame_ms
        };
        OdfJob oj = {
            mono_samples, num_samples, sample_rate, odf_n, odf_hop,
            0, num_odf, flux_full, flux_kick
        };
        frame_fft_worker(&fj);
        odf_worker(&oj);
    }
    free(k_weight_sq);

    double total_k_ms = 0.0;
    for (int f = 0; f < num_frames; f++) total_k_ms += k_frame_ms[f];
    double avg_k_ms = total_k_ms / (double)num_frames;
    res->integrated_lufs = (avg_k_ms > 1e-12) ? (-0.691 + 10.0 * log10(avg_k_ms)) : -70.0;
    if (res->integrated_lufs < -70.0) res->integrated_lufs = -70.0;

    int mom_half_frames = (int)llround(0.20 * cfg.fps);
    if (mom_half_frames < 1) mom_half_frames = 1;
    for (int f = 0; f < num_frames; f++) {
        int lo = f - mom_half_frames;
        int hi = f + mom_half_frames;
        if (lo < 0) lo = 0;
        if (hi >= num_frames) hi = num_frames - 1;
        double ks = 0.0;
        for (int j = lo; j <= hi; j++) ks += k_frame_ms[j];
        double kms = ks / (double)(hi - lo + 1);
        double lufs = (kms > 1e-12) ? (-0.691 + 10.0 * log10(kms)) : -70.0;
        if (lufs < -70.0) lufs = -70.0;
        res->frames[f].lufs = (float)lufs;
    }
    free(k_frame_ms);

    int med_half = (int)llround(0.10 * odf_rate);
    if (med_half < 4) med_half = 4;
    if (med_half > 24) med_half = 24;

    adaptive_median_normalize(flux_full, num_odf, med_half, odf_full_norm);
    adaptive_median_normalize(flux_kick, num_odf, med_half, odf_kick_norm);

    double odf_energy = 0.0;
    for (int t = 0; t < num_odf; t++) {
        float c = 0.55f * odf_full_norm[t] + 0.45f * odf_kick_norm[t];
        odf_combined[t] = c;
        odf_energy += (double)(c * c);
    }

    /* ---------------------------------------------------------------------
     * Step 4: AVX2 Autocorrelation Tempo Estimator (BPM Lock + Phase)
     * --------------------------------------------------------------------- */
    double detected_bpm = 0.0;
    double bpm_conf = 0.0;
    double beat_offset_sec = 0.0;

    int min_lag_needed = (int)ceil((60.0 / cfg.bpm_min) * odf_rate);
    if (odf_energy > 1e-4 && num_odf > min_lag_needed + 4) {
        int max_lag = (int)ceil(4.2 * (60.0 / cfg.bpm_min) * odf_rate);
        if (max_lag >= num_odf - 2) max_lag = num_odf - 2;

        double mean_odf = 0.0;
        for (int t = 0; t < num_odf; t++) mean_odf += (double)odf_combined[t];
        mean_odf /= (double)num_odf;

        float *z = (float *)malloc((size_t)num_odf * sizeof(float));
        double *acf = (double *)calloc((size_t)(max_lag + 1), sizeof(double));
        if (z && acf) {
            for (int t = 0; t < num_odf; t++) {
                z[t] = odf_combined[t] - (float)mean_odf;
            }
            double var0 = (double)dot_product_f32(z, z, num_odf);
            if (var0 > 1e-9) {
                double norm0 = var0 / (double)num_odf;
                acf[0] = 1.0;
                for (int lag = 1; lag <= max_lag; lag++) {
                    int lim = num_odf - lag;
                    double s = (double)dot_product_f32(z, z + lag, lim);
                    acf[lag] = (s / (double)lim) / norm0;
                }

                double best_score = -1e9;
                double best_bpm = 120.0;
                double best_raw_acf = 0.0;

                for (double cand = cfg.bpm_min; cand <= cfg.bpm_max + 1e-6; cand += 0.1) {
                    double lag = (60.0 * odf_rate) / cand;
                    double a1 = acf_interp(acf, max_lag, lag);
                    double a2 = acf_interp(acf, max_lag, 2.0 * lag);
                    double a3 = acf_interp(acf, max_lag, 3.0 * lag);
                    double a4 = acf_interp(acf, max_lag, 4.0 * lag);

                    double wsum = 1.0;
                    double comb = a1;
                    if (2.0 * lag <= (double)max_lag) { comb += 0.65 * a2; wsum += 0.65; }
                    if (3.0 * lag <= (double)max_lag) { comb += 0.40 * a3; wsum += 0.40; }
                    if (4.0 * lag <= (double)max_lag) { comb += 0.25 * a4; wsum += 0.25; }
                    comb /= wsum;

                    double oct = log2(cand / 122.0);
                    double prior = exp(-0.5 * (oct / 0.85) * (oct / 0.85));
                    double score = comb * (0.75 + 0.25 * prior);

                    if (score > best_score) {
                        best_score = score;
                        best_bpm = cand;
                        best_raw_acf = comb;
                    }
                }

                double refine_best_bpm = best_bpm;
                double refine_best_score = -1e9;
                double lo_b = best_bpm - 1.5;
                double hi_b = best_bpm + 1.5;
                if (lo_b < cfg.bpm_min) lo_b = cfg.bpm_min;
                if (hi_b > cfg.bpm_max) hi_b = cfg.bpm_max;
                for (double cand = lo_b; cand <= hi_b + 1e-9; cand += 0.02) {
                    double lag = (60.0 * odf_rate) / cand;
                    double a1 = acf_interp(acf, max_lag, lag);
                    double a2 = acf_interp(acf, max_lag, 2.0 * lag);
                    double a3 = acf_interp(acf, max_lag, 3.0 * lag);
                    double a4 = acf_interp(acf, max_lag, 4.0 * lag);
                    double wsum = 1.0;
                    double comb = a1;
                    if (2.0 * lag <= (double)max_lag) { comb += 0.65 * a2; wsum += 0.65; }
                    if (3.0 * lag <= (double)max_lag) { comb += 0.40 * a3; wsum += 0.40; }
                    if (4.0 * lag <= (double)max_lag) { comb += 0.25 * a4; wsum += 0.25; }
                    comb /= wsum;
                    if (comb > refine_best_score) {
                        refine_best_score = comb;
                        refine_best_bpm = cand;
                    }
                }

                int lag_int = (int)llround((60.0 * odf_rate) / refine_best_bpm);
                if (lag_int >= 2 && lag_int < max_lag - 1) {
                    int pk = lag_int;
                    for (int d = -1; d <= 1; d++) {
                        if (acf[lag_int + d] > acf[pk]) pk = lag_int + d;
                    }
                    if (acf[pk] > acf[pk - 1] && acf[pk] >= acf[pk + 1]) {
                        double a = acf[pk - 1];
                        double b = acf[pk];
                        double c = acf[pk + 1];
                        double denom = a - 2.0 * b + c;
                        if (fabs(denom) > 1e-12) {
                            double delta = 0.5 * (a - c) / denom;
                            if (delta > -0.5 && delta < 0.5) {
                                double quad_bpm = (60.0 * odf_rate) / ((double)pk + delta);
                                if (fabs(quad_bpm - refine_best_bpm) < 1.2) {
                                    refine_best_bpm = 0.5 * refine_best_bpm + 0.5 * quad_bpm;
                                }
                            }
                        }
                    }
                }

                if (best_raw_acf > 0.04) {
                    detected_bpm = refine_best_bpm;
                    bpm_conf = best_raw_acf;
                    if (bpm_conf < 0.0) bpm_conf = 0.0;
                    if (bpm_conf > 1.0) bpm_conf = 1.0;

                    double t_beat = 60.0 / detected_bpm;
                    double best_phi = 0.0;
                    double best_phi_score = -1.0;
                    const int n_phi = 200;
                    for (int p = 0; p < n_phi; p++) {
                        double phi = (t_beat * (double)p) / (double)n_phi;
                        double pscore = 0.0;
                        for (double tb = phi; tb < duration_sec; tb += t_beat) {
                            int idx = (int)llround(tb * odf_rate);
                            if (idx >= 0 && idx < num_odf) {
                                pscore += (double)odf_combined[idx];
                                if (idx > 0) pscore += 0.5 * (double)odf_combined[idx - 1];
                                if (idx + 1 < num_odf) pscore += 0.5 * (double)odf_combined[idx + 1];
                            }
                        }
                        if (pscore > best_phi_score) {
                            best_phi_score = pscore;
                            best_phi = phi;
                        }
                    }
                    beat_offset_sec = best_phi;
                }
            }
        }
        free(z);
        free(acf);
    }

    res->bpm = detected_bpm;
    res->bpm_confidence = bpm_conf;
    res->beat_offset_sec = beat_offset_sec;

    /* ---------------------------------------------------------------------
     * Step 5: Map Onsets, Beat Grid, Kicks & Exponential Impulses to Frames
     * --------------------------------------------------------------------- */
    float *frame_kick_odf = (float *)calloc((size_t)num_frames, sizeof(float));
    float *frame_full_odf = (float *)calloc((size_t)num_frames, sizeof(float));
    if (!frame_kick_odf || !frame_full_odf) {
        free(frame_kick_odf);
        free(frame_full_odf);
        free(flux_full);
        free(flux_kick);
        free(odf_full_norm);
        free(odf_kick_norm);
        free(odf_combined);
        rr_av_free_analysis(res);
        return NULL;
    }

    for (int f = 0; f < num_frames; f++) {
        double t0 = ((double)f - 0.5) / cfg.fps;
        double t1 = ((double)f + 0.5) / cfg.fps;
        int o0 = (int)floor(t0 * odf_rate);
        int o1 = (int)ceil(t1 * odf_rate);
        if (o0 < 0) o0 = 0;
        if (o1 >= num_odf) o1 = num_odf - 1;
        float mx_comb = 0.0f;
        float mx_kick = 0.0f;
        for (int oi = o0; oi <= o1; oi++) {
            if (odf_combined[oi] > mx_comb) mx_comb = odf_combined[oi];
            if (odf_kick_norm[oi] > mx_kick) mx_kick = odf_kick_norm[oi];
        }
        frame_full_odf[f] = mx_comb;
        frame_kick_odf[f] = mx_kick;
        res->frames[f].onset_strength = mx_comb;
    }

    if (detected_bpm > 0.0) {
        double t_beat = 60.0 / detected_bpm;
        int num_grid = (int)ceil((duration_sec - beat_offset_sec) / t_beat) + 1;
        for (int k = 0; k < num_grid; k++) {
            double tb = beat_offset_sec + (double)k * t_beat;
            if (tb < -0.5 / cfg.fps || tb >= duration_sec) continue;
            int f_est = (int)llround(tb * cfg.fps);
            if (f_est < 0) f_est = 0;
            if (f_est >= num_frames) continue;

            int f_best = f_est;
            float best_o = frame_full_odf[f_est];
            if (f_est > 0 && frame_full_odf[f_est - 1] > best_o * 1.15f) {
                best_o = frame_full_odf[f_est - 1];
                f_best = f_est - 1;
            }
            if (f_est + 1 < num_frames && frame_full_odf[f_est + 1] > best_o * 1.15f) {
                f_best = f_est + 1;
            }

            float local_rms = res->frames[f_best].rms;
            if (f_best + 1 < num_frames && res->frames[f_best + 1].rms > local_rms) {
                local_rms = res->frames[f_best + 1].rms;
            }
            if (local_rms > 0.002f) {
                res->frames[f_best].is_beat = 1;
            }
        }
    }

    int kick_debounce = (int)llround(0.18 * cfg.fps);
    if (kick_debounce < 2) kick_debounce = 2;
    int last_kick_f = -10000;
    for (int f = 0; f < num_frames; f++) {
        float cur = frame_kick_odf[f];
        float prev = (f > 0) ? frame_kick_odf[f - 1] : 0.0f;
        float next = (f + 1 < num_frames) ? frame_kick_odf[f + 1] : 0.0f;
        if (cur >= 0.30f && cur >= prev && cur >= next &&
            res->frames[f].sub_bass >= 0.04f &&
            (f - last_kick_f) >= kick_debounce) {
            res->frames[f].is_kick = 1;
            last_kick_f = f;
        }
    }

    int beat_count = 0;
    int kick_count = 0;
    int last_b = -1;
    int last_k = -1;
    double last_b_t = -1e9;
    double last_k_t = -1e9;
    double t_beat = (detected_bpm > 0.0) ? (60.0 / detected_bpm) : 0.0;

    for (int f = 0; f < num_frames; f++) {
        RrAvFrame *fr = &res->frames[f];
        if (fr->is_beat) {
            beat_count++;
            last_b = f;
            last_b_t = fr->time_sec;
        }
        if (fr->is_kick) {
            kick_count++;
            last_k = f;
            last_k_t = fr->time_sec;
        }

        if (detected_bpm > 0.0) {
            double rel = (fr->time_sec - beat_offset_sec) / t_beat;
            double ph = rel - floor(rel);
            if (ph < 0.0) ph += 1.0;
            if (ph >= 1.0) ph = 0.0;
            fr->beat_phase = (float)ph;
            fr->beat_index = (int)floor(rel);
        } else {
            fr->beat_phase = 0.0f;
            fr->beat_index = -1;
        }

        if (last_b >= 0) {
            fr->frames_since_beat = f - last_b;
            double dt = fr->time_sec - last_b_t;
            fr->beat_impulse = (float)exp(-dt / cfg.impulse_decay_sec);
        } else {
            fr->frames_since_beat = -1;
            fr->beat_impulse = 0.0f;
        }

        if (last_k >= 0) {
            fr->frames_since_kick = f - last_k;
            double dt = fr->time_sec - last_k_t;
            fr->kick_impulse = (float)exp(-dt / cfg.impulse_decay_sec);
        } else {
            fr->frames_since_kick = -1;
            fr->kick_impulse = 0.0f;
        }
    }

    res->num_beats = beat_count;
    res->num_kicks = kick_count;
    res->analysis_ms = now_ms() - t_start;

    free(frame_kick_odf);
    free(frame_full_odf);
    free(flux_full);
    free(flux_kick);
    free(odf_full_norm);
    free(odf_kick_norm);
    free(odf_combined);

    return res;
}

RrAvAnalysis *rr_av_analyze_wav(const char *wav_path, const RrAvConfig *cfg) {
    double t_start = now_ms();
    float *samples = NULL;
    int num_samples = 0;
    int sample_rate = 0;
    int channels = 0;
    if (rr_av_load_wav(wav_path, &samples, &num_samples, &sample_rate, &channels) != 0) {
        return NULL;
    }
    RrAvAnalysis *res = rr_av_analyze_pcm_f32(samples, num_samples, sample_rate, channels, cfg);
    free(samples);
    if (res) {
        res->analysis_ms = now_ms() - t_start;
    }
    return res;
}

int rr_av_visualize_frame(const float *mono_samples,
                          int num_samples,
                          int sample_rate,
                          double fps,
                          int frame,
                          int fft_size,
                          int num_bins,
                          float *out_bins) {
    if (!mono_samples || num_samples <= 0 || sample_rate <= 0 || fps <= 0.0 || !out_bins) {
        return -1;
    }
    fft_size = sanitize_fft_size(fft_size);
    num_bins = sanitize_bins(num_bins, fft_size / 2);

    FftPlan plan;
    if (fft_plan_init(&plan, fft_size) != 0) return -2;

    int center = (int)llround((((double)frame + 0.5) / fps) * (double)sample_rate);
    fft_compute_centered(&plan, mono_samples, num_samples, center);
    downsample_spectrum(plan.mag, fft_size, num_bins, out_bins);

    fft_plan_free(&plan);
    return 0;
}

void rr_av_free_analysis(RrAvAnalysis *analysis) {
    if (!analysis) return;
    free(analysis->frames);
    free(analysis->spectrum);
    free(analysis->waveform_min);
    free(analysis->waveform_max);
    free(analysis);
}
