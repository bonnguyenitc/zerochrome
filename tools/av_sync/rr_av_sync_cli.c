#define _POSIX_C_SOURCE 200809L

#include "rr_av_sync.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void print_json(FILE *out, const RrAvAnalysis *a, int include_spectrum) {
    fprintf(out, "{\n");
    fprintf(out, "  \"simd\": \"%s\",\n", rr_av_simd_info());
    fprintf(out, "  \"sampleRate\": %d,\n", a->sample_rate);
    fprintf(out, "  \"numberOfChannels\": %d,\n", a->channels);
    fprintf(out, "  \"numSamples\": %d,\n", a->num_samples);
    fprintf(out, "  \"durationInSeconds\": %.6f,\n", a->duration_sec);
    fprintf(out, "  \"fps\": %.6f,\n", a->fps);
    fprintf(out, "  \"fftSize\": %d,\n", a->fft_size);
    fprintf(out, "  \"numFrames\": %d,\n", a->num_frames);
    fprintf(out, "  \"spectrumBins\": %d,\n", a->spectrum_bins);
    fprintf(out, "  \"bpm\": %.4f,\n", a->bpm);
    fprintf(out, "  \"bpmConfidence\": %.4f,\n", a->bpm_confidence);
    fprintf(out, "  \"beatOffsetSec\": %.6f,\n", a->beat_offset_sec);
    fprintf(out, "  \"integratedLufs\": %.3f,\n", a->integrated_lufs);
    fprintf(out, "  \"analysisMs\": %.3f,\n", a->analysis_ms);
    fprintf(out, "  \"numBeats\": %d,\n", a->num_beats);
    fprintf(out, "  \"numKicks\": %d,\n", a->num_kicks);

    fprintf(out, "  \"frames\": [\n");
    for (int f = 0; f < a->num_frames; f++) {
        const RrAvFrame *fr = &a->frames[f];
        fprintf(out,
                "    {\"frame\":%d,\"time\":%.5f,\"sub_bass\":%.5f,\"low_mid\":%.5f,"
                "\"vocal_mid\":%.5f,\"presence_air\":%.5f,\"rms\":%.5f,\"peak\":%.5f,"
                "\"lufs\":%.3f,\"onset_strength\":%.5f,\"beat_phase\":%.5f,"
                "\"beat_impulse\":%.5f,\"kick_impulse\":%.5f,\"dominant_freq_hz\":%.2f,"
                "\"is_beat\":%s,\"is_kick\":%s,\"beat_index\":%d,"
                "\"frames_since_beat\":%d,\"frames_since_kick\":%d,"
                "\"wf_min\":%.5f,\"wf_max\":%.5f",
                fr->frame_index, fr->time_sec, fr->sub_bass, fr->low_mid,
                fr->vocal_mid, fr->presence_air, fr->rms, fr->peak,
                fr->lufs, fr->onset_strength, fr->beat_phase,
                fr->beat_impulse, fr->kick_impulse, fr->dominant_freq_hz,
                fr->is_beat ? "true" : "false",
                fr->is_kick ? "true" : "false",
                fr->beat_index, fr->frames_since_beat, fr->frames_since_kick,
                a->waveform_min[f], a->waveform_max[f]);
        if (include_spectrum) {
            const float *sp = a->spectrum + (size_t)f * (size_t)a->spectrum_bins;
            fprintf(out, ",\"spectrum\":[");
            for (int b = 0; b < a->spectrum_bins; b++) {
                if (b > 0) fputc(',', out);
                fprintf(out, "%.4f", sp[b]);
            }
            fputc(']', out);
        }
        fprintf(out, "}%s\n", (f + 1 < a->num_frames) ? "," : "");
    }
    fprintf(out, "  ]\n");
    fprintf(out, "}\n");
}

static float *read_stdin_f32(int *out_count) {
    size_t cap = 65536;
    size_t len = 0;
    float *buf = (float *)malloc(cap * sizeof(float));
    if (!buf) return NULL;

    for (;;) {
        if (len + 16384 > cap) {
            cap *= 2;
            float *nb = (float *)realloc(buf, cap * sizeof(float));
            if (!nb) {
                free(buf);
                return NULL;
            }
            buf = nb;
        }
        size_t got = fread(buf + len, sizeof(float), 16384, stdin);
        len += got;
        if (got < 16384) break;
    }
    *out_count = (int)len;
    return buf;
}

int main(int argc, char **argv) {
    RrAvConfig cfg = rr_av_default_config();
    const char *wav_path = NULL;
    const char *out_path = NULL;
    int stdin_sr = 0;
    int stdin_ch = 2;
    int include_spectrum = 1;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--fps") == 0 && i + 1 < argc) {
            cfg.fps = atof(argv[++i]);
        } else if (strcmp(argv[i], "--fft") == 0 && i + 1 < argc) {
            cfg.fft_size = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--bins") == 0 && i + 1 < argc) {
            cfg.spectrum_bins = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--bpm-min") == 0 && i + 1 < argc) {
            cfg.bpm_min = atof(argv[++i]);
        } else if (strcmp(argv[i], "--bpm-max") == 0 && i + 1 < argc) {
            cfg.bpm_max = atof(argv[++i]);
        } else if (strcmp(argv[i], "--decay") == 0 && i + 1 < argc) {
            cfg.impulse_decay_sec = atof(argv[++i]);
        } else if (strcmp(argv[i], "--out") == 0 && i + 1 < argc) {
            out_path = argv[++i];
        } else if (strcmp(argv[i], "--pcm-f32-stdin") == 0 && i + 1 < argc) {
            stdin_sr = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--channels") == 0 && i + 1 < argc) {
            stdin_ch = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--no-spectrum") == 0) {
            include_spectrum = 0;
        } else if (argv[i][0] != '-') {
            wav_path = argv[i];
        } else {
            fprintf(stderr, "Unknown flag: %s\n", argv[i]);
            return 2;
        }
    }

    RrAvAnalysis *a = NULL;
    if (stdin_sr > 0) {
        int count = 0;
        float *samples = read_stdin_f32(&count);
        if (!samples || count <= 0) {
            fprintf(stderr, "Failed to read PCM float32 from stdin\n");
            free(samples);
            return 1;
        }
        a = rr_av_analyze_pcm_f32(samples, count, stdin_sr, stdin_ch, &cfg);
        free(samples);
    } else if (wav_path) {
        a = rr_av_analyze_wav(wav_path, &cfg);
    } else {
        fprintf(stderr, "Usage: rr_av_sync_cli <audio.wav> [--fps 30] [--fft 2048] [--bins 64] [--out file.json]\n");
        return 2;
    }

    if (!a) {
        fprintf(stderr, "Analysis failed\n");
        return 1;
    }

    FILE *out = stdout;
    if (out_path) {
        out = fopen(out_path, "wb");
        if (!out) {
            fprintf(stderr, "Failed to open output file: %s\n", out_path);
            rr_av_free_analysis(a);
            return 1;
        }
    }
    print_json(out, a, include_spectrum);
    if (out_path) fclose(out);

    rr_av_free_analysis(a);
    return 0;
}
