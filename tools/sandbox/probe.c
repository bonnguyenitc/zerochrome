/*
 * probe.c — tiny static sandbox probe binary for tools/sandbox/test_sandbox.py.
 *
 * Build: gcc -static -O2 -Wall -Wextra -o build/probe probe.c
 *
 * Subcommands (all print one JSON line, exit 0 unless command misuse):
 *   read <path>            open/read a file
 *   write <path> <bytes>   create/write a file (SIGXFSZ ignored so EFBIG
 *                          is reported cleanly instead of killing the probe)
 *   mmap <mb>              anonymous mmap of <mb> MiB and touch bytes
 *   syscall <name>         invoke a named raw syscall with harmless args
 *   spin <seconds>         busy-loop for RLIMIT_CPU testing
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

static const char *errno_name(int e)
{
    switch (e) {
    case 0: return "OK";
    case EPERM: return "EPERM";
    case ENOENT: return "ENOENT";
    case EACCES: return "EACCES";
    case EBADF: return "EBADF";
    case EINVAL: return "EINVAL";
    case ENOMEM: return "ENOMEM";
    case EFBIG: return "EFBIG";
    case EROFS: return "EROFS";
    case EFAULT: return "EFAULT";
    case ENOSYS: return "ENOSYS";
    case ESRCH: return "ESRCH";
    default: return "OTHER";
    }
}

static int cmd_read(const char *path)
{
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        int e = errno;
        printf("{\"op\":\"read\",\"path\":\"%s\",\"ok\":false,"
               "\"errno\":%d,\"errno_name\":\"%s\"}\n",
               path, e, errno_name(e));
        return 0;
    }
    char buf[4096];
    ssize_t total = 0;
    ssize_t n;
    while ((n = read(fd, buf, sizeof(buf))) > 0)
        total += n;
    int e = (n < 0) ? errno : 0;
    close(fd);
    printf("{\"op\":\"read\",\"path\":\"%s\",\"ok\":%s,\"bytes\":%zd,"
           "\"errno\":%d,\"errno_name\":\"%s\"}\n",
           path, e == 0 ? "true" : "false", total, e, errno_name(e));
    return 0;
}

static int cmd_write(const char *path, long bytes)
{
    signal(SIGXFSZ, SIG_IGN);
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        int e = errno;
        printf("{\"op\":\"write\",\"path\":\"%s\",\"ok\":false,"
               "\"written\":0,\"errno\":%d,\"errno_name\":\"%s\"}\n",
               path, e, errno_name(e));
        return 0;
    }
    size_t chunk = 64 * 1024;
    char *buf = malloc(chunk);
    if (!buf) {
        close(fd);
        printf("{\"op\":\"write\",\"ok\":false,\"errno\":12,"
               "\"errno_name\":\"ENOMEM\"}\n");
        return 0;
    }
    memset(buf, 'A', chunk);
    long written = 0;
    int e = 0;
    while (written < bytes) {
        size_t want = chunk;
        if ((long)want > bytes - written)
            want = (size_t)(bytes - written);
        ssize_t w = write(fd, buf, want);
        if (w < 0) {
            e = errno;
            break;
        }
        if (w == 0) {
            e = EIO;
            break;
        }
        written += w;
    }
    close(fd);
    free(buf);
    struct stat st;
    long fs_size = -1;
    if (stat(path, &st) == 0)
        fs_size = (long)st.st_size;
    printf("{\"op\":\"write\",\"path\":\"%s\",\"ok\":%s,"
           "\"requested\":%ld,\"written\":%ld,\"file_size\":%ld,"
           "\"errno\":%d,\"errno_name\":\"%s\"}\n",
           path, (e == 0 && written == bytes) ? "true" : "false",
           bytes, written, fs_size, e, errno_name(e));
    return 0;
}

static int cmd_mmap(long mb)
{
    size_t len = (size_t)mb * 1024ULL * 1024ULL;
    void *p = mmap(NULL, len, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED) {
        int e = errno;
        printf("{\"op\":\"mmap\",\"mb\":%ld,\"ok\":false,"
               "\"errno\":%d,\"errno_name\":\"%s\"}\n",
               mb, e, errno_name(e));
        return 0;
    }
    volatile char *c = (volatile char *)p;
    c[0] = 1;
    c[len - 1] = 2;
    munmap(p, len);
    printf("{\"op\":\"mmap\",\"mb\":%ld,\"ok\":true,\"bytes\":%zu,"
           "\"errno\":0,\"errno_name\":\"OK\"}\n", mb, len);
    return 0;
}

struct sc_entry {
    const char *name;
    long nr;
    long args[6];
};

static const struct sc_entry sc_table[] = {
    {"ptrace", 101, {0 /* PTRACE_TRACEME */, 0, 0, 0, 0, 0}},
    {"syslog", 103, {0, 0, 0, 0, 0, 0}},
    {"mknod", 133, {0, 0, 0, 0, 0, 0}},
    {"pivot_root", 155, {0, 0, 0, 0, 0, 0}},
    {"chroot", 161, {0, 0, 0, 0, 0, 0}},
    {"settimeofday", 164, {0, 0, 0, 0, 0, 0}},
    {"mount", 165, {0, 0, 0, 0, 0, 0}},
    {"umount2", 166, {0, 0, 0, 0, 0, 0}},
    {"swapon", 167, {0, 0, 0, 0, 0, 0}},
    {"swapoff", 168, {0, 0, 0, 0, 0, 0}},
    {"reboot", 169, {0, 0, 0, 0, 0, 0}},
    {"iopl", 172, {0, 0, 0, 0, 0, 0}},
    {"ioperm", 173, {0, 0, 0, 0, 0, 0}},
    {"init_module", 175, {0, 0, 0, 0, 0, 0}},
    {"delete_module", 176, {0, 0, 0, 0, 0, 0}},
    {"clock_settime", 227, {0, 0, 0, 0, 0, 0}},
    {"kexec_load", 246, {0, 0, 0, 0, 0, 0}},
    {"add_key", 248, {0, 0, 0, 0, 0, 0}},
    {"request_key", 249, {0, 0, 0, 0, 0, 0}},
    {"keyctl", 250, {0, 0, 0, 0, 0, 0}},
    {"mknodat", 259, {-100 /* AT_FDCWD */, (long)"/nonexistent_rr_probe/x",
                      0, 0, 0, 0}},
    {"unshare", 272, {0x10000000 /* CLONE_NEWUSER */, 0, 0, 0, 0, 0}},
    {"perf_event_open", 298, {0, 0, 0, 0, 0, 0}},
    {"open_by_handle_at", 304, {-1, 0, 0, 0, 0, 0}},
    {"setns", 308, {-1, 0, 0, 0, 0, 0}},
    {"process_vm_readv", 310, {-1, 0, 0, 0, 0, 0}},
    {"process_vm_writev", 311, {-1, 0, 0, 0, 0, 0}},
    {"bpf", 321, {0, 0, 0, 0, 0, 0}},
    {"execveat", 322, {-1, 0, 0, 0, 0, 0}},
    {"kexec_file_load", 320, {0, 0, 0, 0, 0, 0}},
    {"getpid", 39, {0, 0, 0, 0, 0, 0}},
    {"getuid", 102, {0, 0, 0, 0, 0, 0}},
    {NULL, 0, {0, 0, 0, 0, 0, 0}},
};

static int cmd_syscall(const char *name)
{
    for (int i = 0; sc_table[i].name; i++) {
        if (strcmp(sc_table[i].name, name) == 0) {
            errno = 0;
            long r = syscall(sc_table[i].nr, sc_table[i].args[0],
                             sc_table[i].args[1], sc_table[i].args[2],
                             sc_table[i].args[3], sc_table[i].args[4],
                             sc_table[i].args[5]);
            int e = (r == -1) ? errno : 0;
            printf("{\"op\":\"syscall\",\"name\":\"%s\",\"nr\":%ld,"
                   "\"ret\":%ld,\"errno\":%d,\"errno_name\":\"%s\"}\n",
                   name, sc_table[i].nr, r, e, errno_name(e));
            return 0;
        }
    }
    printf("{\"op\":\"syscall\",\"name\":\"%s\",\"ok\":false,"
           "\"error\":\"unknown syscall\"}\n", name);
    return 2;
}

static int cmd_spin(double seconds)
{
    struct timespec start, now;
    clock_gettime(CLOCK_MONOTONIC, &start);
    volatile unsigned long long x = 1;
    for (;;) {
        for (int i = 0; i < 200000; i++)
            x = x * 6364136223846793005ULL + 1442695040888963407ULL;
        clock_gettime(CLOCK_MONOTONIC, &now);
        double el = (double)(now.tv_sec - start.tv_sec) +
                    (double)(now.tv_nsec - start.tv_nsec) / 1e9;
        if (el >= seconds)
            break;
    }
    printf("{\"op\":\"spin\",\"ok\":true,\"seconds\":%.3f}\n", seconds);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr, "usage: probe read|write|mmap|syscall|spin ...\n");
        return 2;
    }
    if (strcmp(argv[1], "read") == 0 && argc >= 3)
        return cmd_read(argv[2]);
    if (strcmp(argv[1], "write") == 0 && argc >= 4)
        return cmd_write(argv[2], strtol(argv[3], NULL, 10));
    if (strcmp(argv[1], "mmap") == 0 && argc >= 3)
        return cmd_mmap(strtol(argv[2], NULL, 10));
    if (strcmp(argv[1], "syscall") == 0 && argc >= 3)
        return cmd_syscall(argv[2]);
    if (strcmp(argv[1], "spin") == 0 && argc >= 3)
        return cmd_spin(atof(argv[2]));
    fprintf(stderr, "probe: bad arguments\n");
    return 2;
}
