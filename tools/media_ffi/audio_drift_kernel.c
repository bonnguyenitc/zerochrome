/*
 * audio_drift_kernel.c — exact rational A/V sample accounting checker.
 *
 * Exercises EVERY frame boundary over a duration (default 600s) with int64
 * integer arithmetic and compares:
 *   1. naive per-frame integer sample count (floor(sr/fps) samples each frame)
 *   2. exact rational accumulator floor((f+1)*sr*den/num) - floor(f*sr*den/num)
 *
 * Prints one JSON object per (fps_num, fps_den, sample_rate, duration) tuple.
 *
 * Build: gcc -O2 -Wall -o build/audio_drift_kernel audio_drift_kernel.c
 * Usage: audio_drift_kernel <fps_num> <fps_den> <sample_rate> <duration_sec>
 */
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv)
{
    if (argc != 5) {
        fprintf(stderr,
                "usage: %s <fps_num> <fps_den> <sample_rate> <duration_sec>\n",
                argv[0]);
        return 2;
    }
    int64_t num = strtoll(argv[1], NULL, 10);
    int64_t den = strtoll(argv[2], NULL, 10);
    int64_t sr = strtoll(argv[3], NULL, 10);
    int64_t dur = strtoll(argv[4], NULL, 10);
    if (num <= 0 || den <= 0 || sr <= 0 || dur <= 0) {
        fprintf(stderr, "invalid arguments\n");
        return 2;
    }

    /* Number of frame boundaries f in [1..N] with f*den/num <= dur. */
    int64_t frames = (dur * num) / den;
    if (frames <= 0) {
        fprintf(stderr, "no frames\n");
        return 2;
    }

    /* Naive integer samples-per-frame (truncating floor). */
    int64_t naive_spf = (sr * den) / num;
    int64_t naive_max_abs_num = 0;      /* |drift| numerator */
    int64_t naive_final_drift_num = 0;

    /* Rational accumulator: cumulative samples at boundary f. */
    int64_t prev_cum = 0;
    int64_t rational_max_abs_num = 0;
    int64_t rational_violations = 0;
    int64_t delta_min = INT64_MAX, delta_max = INT64_MIN;
    int64_t rational_total = 0;

    for (int64_t f = 1; f <= frames; f++) {
        /* Exact sample boundaries: floor(f * sr * den / num). */
        int64_t exact_cum = (f * sr * den) / num;
        int64_t delta = exact_cum - prev_cum;
        prev_cum = exact_cum;
        if (delta < delta_min)
            delta_min = delta;
        if (delta > delta_max)
            delta_max = delta;
        rational_total += delta;

        /* Rational accumulator error vs continuous time t = f*den/num sec:
         * error_samples = exact_cum - f*sr*den/num
         * error_num = exact_cum*num - f*sr*den (error = error_num/num). */
        int64_t err_num = exact_cum * num - f * sr * den;
        int64_t abs_err = err_num < 0 ? -err_num : err_num;
        if (abs_err > rational_max_abs_num)
            rational_max_abs_num = abs_err;
        /* Exact floor remainder must satisfy -1 < error <= 0 samples. */
        if (!(err_num <= 0 && err_num > -num))
            rational_violations++;

        /* Naive integer accumulator drift at boundary f:
         * naive_cum = f * naive_spf
         * drift_num = naive_cum*num - f*sr*den. */
        int64_t drift_num = (f * naive_spf) * num - f * sr * den;
        int64_t abs_drift = drift_num < 0 ? -drift_num : drift_num;
        if (abs_drift > naive_max_abs_num)
            naive_max_abs_num = abs_drift;
        naive_final_drift_num = drift_num;
    }

    printf("{");
    printf("\"fps_num\":%" PRId64 ",\"fps_den\":%" PRId64 ",", num, den);
    printf("\"sample_rate\":%" PRId64 ",", sr);
    printf("\"duration_seconds\":%" PRId64 ",", dur);
    printf("\"frames_checked\":%" PRId64 ",", frames);
    printf("\"exact_frames_value\":%.6f,", (double)frames);
    printf("\"naive_spf\":%" PRId64 ",", naive_spf);
    printf("\"rational_spf_floor\":%" PRId64 ",", delta_min);
    printf("\"rational_spf_ceil\":%" PRId64 ",", delta_max);
    printf("\"naive_final_drift_samples\":%.6f,",
           (double)naive_final_drift_num / (double)num);
    printf("\"naive_max_abs_drift_samples\":%.6f,",
           (double)naive_max_abs_num / (double)num);
    printf("\"naive_drift_signed_samples\":%" PRId64 ",",
           naive_final_drift_num / num);
    printf("\"rational_total_samples\":%" PRId64 ",", rational_total);
    printf("\"rational_max_abs_error_samples\":%.9f,",
           (double)rational_max_abs_num / (double)num);
    printf("\"rational_max_abs_error_num\":%" PRId64 ",",
           rational_max_abs_num);
    printf("\"rational_lt_one_sample_every_boundary\":%s,",
           (rational_max_abs_num < num) ? "true" : "false");
    printf("\"rational_violations\":%" PRId64 ",", rational_violations);
    printf("\"all_frames_checked\":true");
    printf("}\n");
    return (rational_violations == 0 && rational_max_abs_num < num) ? 0 : 1;
}
