#ifndef RR_AV_SYNC_H
#define RR_AV_SYNC_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double fps;               /* Video frame rate (e.g. 30.0, 60.0). Default: 30.0 */
    int fft_size;             /* FFT size: 1024 or 2048. Default: 2048 */
    int spectrum_bins;        /* Power-of-two bins in [16, 512]. Default: 64 */
    double bpm_min;           /* Minimum tempo BPM for tracker. Default: 65.0 */
    double bpm_max;           /* Maximum tempo BPM for tracker. Default: 195.0 */
    double impulse_decay_sec; /* Exponential decay constant for beat_impulse. Default: 0.14 */
} RrAvConfig;

typedef struct {
    int frame_index;
    double time_sec;
    float sub_bass;           /* 20 - 120 Hz normalized energy */
    float low_mid;            /* 120 - 400 Hz normalized energy */
    float vocal_mid;          /* 400 - 3400 Hz normalized energy */
    float presence_air;       /* 3400 - 16000 Hz normalized energy */
    float rms;                /* Frame time-domain RMS [0, 1] */
    float peak;               /* Frame time-domain peak [0, 1] */
    float lufs;               /* K-weighted momentary LUFS (ITU-R BS.1770 approx) */
    float onset_strength;     /* Half-wave rectified spectral flux onset strength [0, 1+] */
    float beat_phase;         /* Continuous beat phase [0.0, 1.0) */
    float beat_impulse;       /* Beat hit impulse (1.0 on hit -> smooth decay) */
    float kick_impulse;       /* Kick drum impulse (1.0 on hit -> smooth decay) */
    float dominant_freq_hz;   /* Parabolically interpolated peak frequency (Hz) */
    int is_beat;              /* 1 if beat triggers on this frame, else 0 */
    int is_kick;              /* 1 if kick transient triggers on this frame, else 0 */
    int beat_index;           /* Cumulative beat count (-1 before first beat) */
    int frames_since_beat;    /* Frames since last beat hit (-1 if none yet) */
    int frames_since_kick;    /* Frames since last kick hit (-1 if none yet) */
} RrAvFrame;

typedef struct {
    int sample_rate;
    int channels;
    int num_samples;
    double duration_sec;
    double fps;
    int fft_size;
    int num_frames;
    int spectrum_bins;
    double bpm;
    double bpm_confidence;
    double beat_offset_sec;
    double integrated_lufs;
    double analysis_ms;
    int num_beats;
    int num_kicks;
    RrAvFrame *frames;        /* Length: num_frames */
    float *spectrum;          /* Length: num_frames * spectrum_bins, row-major [0, 1] */
    float *waveform_min;      /* Length: num_frames */
    float *waveform_max;      /* Length: num_frames */
} RrAvAnalysis;

/* Return default configuration. */
RrAvConfig rr_av_default_config(void);

/* Load a WAV file (PCM8/16/24/32 or IEEE float32) and downmix to mono float32 [-1, 1].
 * Caller frees *out_samples with rr_av_free_buffer(). Returns 0 on success, <0 on error. */
int rr_av_load_wav(const char *wav_path,
                   float **out_samples,
                   int *out_num_samples,
                   int *out_sample_rate,
                   int *out_channels);

/* Analyze mono float32 PCM samples [-1, 1]. Returns newly allocated RrAvAnalysis or NULL. */
RrAvAnalysis *rr_av_analyze_pcm_f32(const float *mono_samples,
                                    int num_samples,
                                    int sample_rate,
                                    int channels,
                                    const RrAvConfig *cfg);

/* Analyze a WAV file directly. Returns newly allocated RrAvAnalysis or NULL. */
RrAvAnalysis *rr_av_analyze_wav(const char *wav_path, const RrAvConfig *cfg);

/* Compute a single frame's FFT magnitude spectrum downsampled into out_bins (length num_bins, power of 2 in 16..512).
 * Matches @remotion/media-utils visualizeAudio() semantics. Returns 0 on success. */
int rr_av_visualize_frame(const float *mono_samples,
                          int num_samples,
                          int sample_rate,
                          double fps,
                          int frame,
                          int fft_size,
                          int num_bins,
                          float *out_bins);

/* Free an analysis result returned by rr_av_analyze_*. */
void rr_av_free_analysis(RrAvAnalysis *analysis);

/* Free a sample buffer returned by rr_av_load_wav. */
void rr_av_free_buffer(void *ptr);

/* Return a human-readable string describing the SIMD backend ("AVX2+FMA" or "Scalar"). */
const char *rr_av_simd_info(void);

#ifdef __cplusplus
}
#endif

#endif /* RR_AV_SYNC_H */
