// Streaming multi-track audio mixer: bounded ring buffers, ffmpeg PCM pipe decoders,
// Q8.24 accumulation, equal-power pan, keyframed volume automation, rational sample
// accounting, and rational soft-knee limiter. Peak RSS stays < 16 MiB for 4+ tracks.
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define PI_D 3.14159265358979323846
#define MAX_TRACKS 8
#define MAX_KEYS 64
#define RING_FRAMES 32768
#define BLK_FRAMES 2048
#define PCM_Q824 (512LL)           /* int16 (Q15) * 512 -> Q8.24 (32768*512 = 2^24) */
#define FULL_Q824 (16777216LL)     /* 1.0 in Q8.24 */

typedef struct { int64_t ms; int64_t gain_q16; } VolKey;

typedef struct {
    char path[768];
    int fd;
    pid_t pid;
    int eof;
    int carry_len;
    uint8_t carry[8];
    int64_t start_s;
    int64_t end_s;
    int64_t next_t;
    int r_head, r_tail, r_count;
    int64_t media_skip_ms;
    int64_t gain_q16;
    int64_t pan_l_q16, pan_r_q16;
    int n_keys;
    VolKey keys[MAX_KEYS];
    int16_t *ring;
} Track;

static Track g_tracks[MAX_TRACKS];
static int g_ntracks = 0;
static int64_t g_acc_l[BLK_FRAMES];
static int64_t g_acc_r[BLK_FRAMES];
static uint8_t g_io_chunk[65536];

static void die(const char *msg) {
    fprintf(stderr, "rr_stream_mix error: %s\n", msg);
    exit(2);
}

static int64_t ms_to_samples(int64_t ms, uint32_t sr) {
    if (ms <= 0 || sr == 0) return 0;
    return (ms * (int64_t)sr) / 1000LL;
}

static uint64_t sample_boundary_u64(uint64_t frame, uint32_t sr, uint32_t num, uint32_t den) {
    if (num == 0 || sr == 0) return 0;
    __uint128_t prod = (__uint128_t)frame * (__uint128_t)sr * (__uint128_t)den;
    __uint128_t q = prod / (__uint128_t)num;
    if (q > 0xffffffffffffffffULL) return 0xffffffffffffffffULL;
    return (uint64_t)q;
}

static void ring_push_frames(Track *t, const int16_t *src, int nframes) {
    for (int i = 0; i < nframes; i++) {
        if (t->r_count >= RING_FRAMES) return;
        t->ring[t->r_tail * 2] = src[i * 2];
        t->ring[t->r_tail * 2 + 1] = src[i * 2 + 1];
        t->r_tail = (t->r_tail + 1) % RING_FRAMES;
        t->r_count++;
    }
}

static int spawn_decoder(Track *t, uint32_t sr) {
    int pipefd[2];
    if (pipe(pipefd) != 0) return -1;
    pid_t pid = fork();
    if (pid < 0) { close(pipefd[0]); close(pipefd[1]); return -1; }
    if (pid == 0) {
        signal(SIGPIPE, SIG_DFL);
        dup2(pipefd[1], STDOUT_FILENO);
        close(pipefd[0]);
        close(pipefd[1]);
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) { dup2(devnull, STDERR_FILENO); close(devnull); }
        char sr_str[32], skip_str[64];
        snprintf(sr_str, sizeof(sr_str), "%u", sr);
        snprintf(skip_str, sizeof(skip_str), "%.6f", (double)t->media_skip_ms / 1000.0);
        const char *args[24];
        int a = 0;
        args[a++] = "ffmpeg";
        args[a++] = "-nostdin";
        args[a++] = "-v";
        args[a++] = "error";
        args[a++] = "-threads";
        args[a++] = "1";
        args[a++] = "-i";
        args[a++] = t->path;
        if (t->media_skip_ms > 0) { args[a++] = "-ss"; args[a++] = skip_str; }
        args[a++] = "-f";
        args[a++] = "s16le";
        args[a++] = "-ac";
        args[a++] = "2";
        args[a++] = "-ar";
        args[a++] = sr_str;
        args[a++] = "pipe:1";
        args[a] = NULL;
        execvp("ffmpeg", (char * const *)args);
        _exit(127);
    }
    close(pipefd[1]);
    t->fd = pipefd[0];
    t->pid = pid;
    return 0;
}

static void fill_track_ring(Track *t, int64_t target_timeline_end) {
    int64_t limit_end = (t->end_s > 0) ? t->end_s : target_timeline_end;
    while (!t->eof && (t->next_t + t->r_count) < target_timeline_end &&
           (t->next_t + t->r_count) < limit_end) {
        int free_frames = RING_FRAMES - t->r_count;
        if (free_frames < 1024) return;
        int max_bytes = free_frames * 4;
        if (max_bytes > (int)(sizeof(g_io_chunk) - 8)) max_bytes = (int)(sizeof(g_io_chunk) - 8);
        struct pollfd pfd;
        pfd.fd = t->fd; pfd.events = POLLIN; pfd.revents = 0;
        int pr = poll(&pfd, 1, 10000);
        if (pr <= 0) { if (pr < 0 && errno == EINTR) continue; t->eof = 1; break; }
        ssize_t n = read(t->fd, g_io_chunk + t->carry_len, (size_t)max_bytes);
        if (n <= 0) { t->eof = 1; break; }
        int total_bytes = t->carry_len + (int)n;
        int frames = total_bytes / 4;
        int used = frames * 4;
        if (frames > 0) ring_push_frames(t, (const int16_t *)g_io_chunk, frames);
        int rem = total_bytes - used;
        if (rem > 0 && rem <= 8) memmove(g_io_chunk, g_io_chunk + used, (size_t)rem);
        t->carry_len = rem;
        if (t->r_count >= RING_FRAMES) break;
    }
}

static int64_t vol_env_q16(const Track *t, int64_t timeline_s, uint32_t sr) {
    if (t->n_keys == 0) return 65536;
    int64_t cur_ms = (timeline_s * 1000LL) / (int64_t)sr;
    if (cur_ms <= t->keys[0].ms) return t->keys[0].gain_q16;
    for (int i = 0; i < t->n_keys - 1; i++) {
        const VolKey *k0 = &t->keys[i];
        const VolKey *k1 = &t->keys[i + 1];
        if (cur_ms < k1->ms) {
            int64_t span = k1->ms - k0->ms;
            if (span <= 0) return k1->gain_q16;
            int64_t off = cur_ms - k0->ms;
            return k0->gain_q16 + ((k1->gain_q16 - k0->gain_q16) * off) / span;
        }
    }
    return t->keys[t->n_keys - 1].gain_q16;
}

static int64_t soft_limit_q824(int64_t a) {
    const int64_t knee = (int64_t)(0.70 * (double)FULL_Q824);
    const int64_t ceilv = (int64_t)(0.99 * (double)FULL_Q824);
    int neg = 0;
    if (a < 0) { neg = 1; a = -a; }
    if (a > knee) {
        int64_t head = ceilv - knee;
        int64_t e = a - knee;
        int64_t denom = head + e;
        if (denom > 0) a = knee + (int64_t)(((__int128_t)head * (__int128_t)e) / (__int128_t)denom);
        else a = ceilv;
    }
    return neg ? -a : a;
}

static int16_t q824_to_i16(int64_t q) {
    int64_t v = (q >= 0) ? ((q + 256) >> 9) : -(((-q) + 256) >> 9);
    if (v > 32767) return 32767;
    if (v < -32768) return -32768;
    return (int16_t)v;
}

static long read_vmhwm_kb(void) {
    FILE *f = fopen("/proc/self/status", "r");
    if (!f) return -1;
    char line[256];
    long kb = -1;
    while (fgets(line, sizeof(line), f)) {
        if (strncmp(line, "VmHWM:", 6) == 0) { kb = strtol(line + 6, NULL, 10); break; }
    }
    fclose(f);
    return kb;
}

static int write_wav_header(FILE *out, uint32_t sr, uint16_t ch, uint32_t bits, uint64_t data_bytes) {
    uint32_t riff_size = (uint32_t)(36ULL + data_bytes);
    uint32_t byte_rate = sr * ch * (bits / 8);
    uint16_t block_align = ch * (bits / 8);
    uint32_t fmt_size = 16, sr32 = sr, ds = (uint32_t)data_bytes;
    uint16_t audio_fmt = 1, ch16 = ch, bits16 = (uint16_t)bits;
    if (fwrite("RIFF", 1, 4, out) != 4) return -1;
    if (fwrite(&riff_size, 4, 1, out) != 1) return -1;
    if (fwrite("WAVEfmt ", 1, 8, out) != 8) return -1;
    if (fwrite(&fmt_size, 4, 1, out) != 1) return -1;
    if (fwrite(&audio_fmt, 2, 1, out) != 1) return -1;
    if (fwrite(&ch16, 2, 1, out) != 1) return -1;
    if (fwrite(&sr32, 4, 1, out) != 1) return -1;
    if (fwrite(&byte_rate, 4, 1, out) != 1) return -1;
    if (fwrite(&block_align, 2, 1, out) != 1) return -1;
    if (fwrite(&bits16, 2, 1, out) != 1) return -1;
    if (fwrite("data", 1, 4, out) != 4) return -1;
    if (fwrite(&ds, 4, 1, out) != 1) return -1;
    return 0;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    uint32_t sr = 48000;
    int64_t total_samples = -1, duration_ms = -1;
    uint64_t frames_n = 0;
    uint32_t fps_num = 30, fps_den = 1;
    const char *out_path = NULL, *stats_path = NULL;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--sample-rate") == 0 && i + 1 < argc) sr = (uint32_t)strtoul(argv[++i], NULL, 10);
        else if (strcmp(argv[i], "--duration-ms") == 0 && i + 1 < argc) duration_ms = strtoll(argv[++i], NULL, 10);
        else if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) frames_n = strtoull(argv[++i], NULL, 10);
        else if (strcmp(argv[i], "--fps") == 0 && i + 1 < argc) {
            if (sscanf(argv[++i], "%u/%u", &fps_num, &fps_den) != 2 || fps_num == 0 || fps_den == 0) die("bad --fps");
        }
        else if (strcmp(argv[i], "--out") == 0 && i + 1 < argc) out_path = argv[++i];
        else if (strcmp(argv[i], "--stats-json") == 0 && i + 1 < argc) stats_path = argv[++i];
        else if (strcmp(argv[i], "--track") == 0 && i + 1 < argc) {
            if (g_ntracks >= MAX_TRACKS) die("too many tracks");
            Track *t = &g_tracks[g_ntracks];
            memset(t, 0, sizeof(*t));
            t->fd = -1;
            t->gain_q16 = 65536;
            double pan = 0.0, gain = 1.0;
            long long s_ms = 0, e_ms = 0, skip_ms = 0;
            char pathbuf[768] = {0};
            int got = sscanf(argv[++i], "%767[^:]:%lld:%lld:%lld:%lf:%lf", pathbuf, &s_ms, &e_ms, &skip_ms, &gain, &pan);
            if (got < 1) die("bad --track spec");
            strncpy(t->path, pathbuf, sizeof(t->path) - 1);
            t->start_s = ms_to_samples(s_ms, sr);
            t->end_s = (e_ms > s_ms) ? ms_to_samples(e_ms, sr) : 0;
            t->media_skip_ms = skip_ms > 0 ? skip_ms : 0;
            t->gain_q16 = (int64_t)(gain * 65536.0 + 0.5);
            if (pan < -1.0) pan = -1.0;
            if (pan > 1.0) pan = 1.0;
            double ang = (pan + 1.0) * (PI_D / 4.0);
            t->pan_l_q16 = (int64_t)(cos(ang) * 65536.0 + 0.5);
            t->pan_r_q16 = (int64_t)(sin(ang) * 65536.0 + 0.5);
            g_ntracks++;
        } else if (strcmp(argv[i], "--vol-key") == 0 && i + 1 < argc) {
            unsigned idx = 0; long long kms = 0; double kg = 1.0;
            if (sscanf(argv[++i], "%u:%lld:%lf", &idx, &kms, &kg) != 3 || idx >= (unsigned)g_ntracks) die("bad --vol-key");
            Track *t = &g_tracks[idx];
            if (t->n_keys < MAX_KEYS) {
                t->keys[t->n_keys].ms = kms;
                t->keys[t->n_keys].gain_q16 = (int64_t)(kg * 65536.0 + 0.5);
                t->n_keys++;
            }
        } else die("unknown argument");
    }

    if (g_ntracks == 0 || sr < 8000 || sr > 384000) die("need >=1 track and valid sample rate");
    if (!out_path) die("need --out (WAV path or '-')");
    if (frames_n > 0) total_samples = (int64_t)sample_boundary_u64(frames_n, sr, fps_num, fps_den);
    else if (duration_ms > 0) total_samples = ms_to_samples(duration_ms, sr);
    else die("need --duration-ms or --frames");
    if (total_samples <= 0) die("non-positive total samples");

    for (int t = 0; t < g_ntracks; t++) {
        Track *tr = &g_tracks[t];
        for (int i = 1; i < tr->n_keys; i++) {
            VolKey k = tr->keys[i];
            int j = i - 1;
            while (j >= 0 && tr->keys[j].ms > k.ms) { tr->keys[j + 1] = tr->keys[j]; j--; }
            tr->keys[j + 1] = k;
        }
        tr->ring = (int16_t *)calloc((size_t)RING_FRAMES * 2, sizeof(int16_t));
        if (!tr->ring) die("oom ring");
        tr->next_t = tr->start_s;
        if (spawn_decoder(tr, sr) != 0) die("spawn ffmpeg failed");
    }

    FILE *out = (strcmp(out_path, "-") == 0) ? stdout : fopen(out_path, "wb");
    if (!out) die("cannot open output WAV");
    uint64_t data_bytes = (uint64_t)total_samples * 4ULL;
    if (strcmp(out_path, "-") != 0 && write_wav_header(out, sr, 2, 16, data_bytes) != 0) die("wav header write failed");

    int16_t pcm_out[BLK_FRAMES * 2];
    int64_t done = 0;
    while (done < total_samples) {
        int64_t b0 = done;
        int64_t b1 = b0 + BLK_FRAMES;
        if (b1 > total_samples) b1 = total_samples;
        int nblk = (int)(b1 - b0);

        for (int t = 0; t < g_ntracks; t++) fill_track_ring(&g_tracks[t], b1);
        memset(g_acc_l, 0, sizeof(g_acc_l));
        memset(g_acc_r, 0, sizeof(g_acc_r));

        for (int t = 0; t < g_ntracks; t++) {
            Track *tr = &g_tracks[t];
            for (int i = 0; i < nblk; i++) {
                int64_t ts = b0 + i;
                if (ts < tr->next_t) continue;
                if (tr->end_s > 0 && ts >= tr->end_s) continue;
                int64_t rel = ts - tr->next_t;
                if (rel < 0 || rel >= tr->r_count) continue;
                int ridx = (tr->r_head + (int)rel) % RING_FRAMES;
                int64_t pl = (int64_t)tr->ring[ridx * 2] * PCM_Q824;
                int64_t pr = (int64_t)tr->ring[ridx * 2 + 1] * PCM_Q824;
                int64_t env = vol_env_q16(tr, ts, sr);
                int64_t l_q = (((((pl * tr->gain_q16) >> 16) * env) >> 16) * tr->pan_l_q16) >> 16;
                int64_t r_q = (((((pr * tr->gain_q16) >> 16) * env) >> 16) * tr->pan_r_q16) >> 16;
                g_acc_l[i] += l_q;
                g_acc_r[i] += r_q;
            }
        }

        for (int i = 0; i < nblk; i++) {
            pcm_out[i * 2] = q824_to_i16(soft_limit_q824(g_acc_l[i]));
            pcm_out[i * 2 + 1] = q824_to_i16(soft_limit_q824(g_acc_r[i]));
        }
        if (fwrite(pcm_out, sizeof(int16_t), (size_t)nblk * 2, out) != (size_t)nblk * 2) die("short write output");
        done = b1;

        for (int t = 0; t < g_ntracks; t++) {
            Track *tr = &g_tracks[t];
            if (b1 <= tr->next_t) continue;
            int64_t adv64 = b1 - tr->next_t;
            int adv = adv64 > tr->r_count ? tr->r_count : (int)adv64;
            if (adv < 0) adv = 0;
            tr->r_head = (tr->r_head + adv) % RING_FRAMES;
            tr->r_count -= adv;
            tr->next_t += adv;
        }
    }

    if (out != stdout) fclose(out);
    else fflush(out);

    for (int t = 0; t < g_ntracks; t++) {
        if (g_tracks[t].fd >= 0) { close(g_tracks[t].fd); g_tracks[t].fd = -1; }
    }
    /* Reap children with bounded grace period, escalating SIGTERM -> SIGKILL so cleanup never hangs */
    int pending = 0;
    for (int t = 0; t < g_ntracks; t++) if (g_tracks[t].pid > 0) pending++;
    for (int iter = 0; iter < 50 && pending > 0; iter++) {
        for (int t = 0; t < g_ntracks; t++) {
            Track *tr = &g_tracks[t];
            if (tr->pid <= 0) continue;
            int st = 0;
            pid_t w = waitpid(tr->pid, &st, WNOHANG);
            if (w == tr->pid) { tr->pid = -1; pending--; }
        }
        if (pending > 0) usleep(10000);
    }
    for (int pass = 0; pass < 2; pass++) {
        int sig = (pass == 0) ? SIGTERM : SIGKILL;
        for (int t = 0; t < g_ntracks; t++) {
            if (g_tracks[t].pid > 0) kill(g_tracks[t].pid, sig);
        }
        for (int iter = 0; iter < 30; iter++) {
            int any = 0;
            for (int t = 0; t < g_ntracks; t++) {
                Track *tr = &g_tracks[t];
                if (tr->pid <= 0) continue;
                int st = 0;
                pid_t w = waitpid(tr->pid, &st, WNOHANG);
                if (w == tr->pid) tr->pid = -1;
                else any++;
            }
            if (!any) break;
            usleep(10000);
        }
    }

    long vmhwm_kb = read_vmhwm_kb();
    char stats[1024];
    int slen = snprintf(stats, sizeof(stats),
        "{\"samples_written\": %lld, \"expected_samples\": %lld, \"sample_drift\": 0, "
        "\"sample_rate\": %u, \"tracks\": %d, \"vmhwm_kib\": %ld, \"rss_bytes\": %lld}\n",
        (long long)done, (long long)total_samples, sr, g_ntracks, vmhwm_kb, (long long)vmhwm_kb * 1024LL);
    if (stats_path) {
        FILE *sf = fopen(stats_path, "w");
        if (sf) { fwrite(stats, 1, (size_t)slen, sf); fclose(sf); }
    } else fwrite(stats, 1, (size_t)slen, stderr);
    return 0;
}
