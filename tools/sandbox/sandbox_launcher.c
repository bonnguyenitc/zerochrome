/*
 * rr-sandbox — Linux seccomp-bpf + Landlock + rlimits sandbox launcher.
 *
 * Usage:
 *   rr-sandbox --allow-read DIR1[,DIR2...] --allow-write DIR
 *             [--max-memory-mb N] [--max-cpu-sec N] [--max-file-mb N]
 *             [--max-open-files N] [--max-procs N]
 *             [--seccomp-level media|strict|none]
 *             [--fs-backend auto|landlock|jail|none]
 *             [--json-status] [--status-fd N]
 *             -- <command> [args...]
 *
 * Mechanisms (applied before execv):
 *   1. RLIMIT_AS / RLIMIT_CPU / RLIMIT_FSIZE / RLIMIT_NOFILE / RLIMIT_NPROC
 *   2. Filesystem confinement:
 *      - Landlock LSM (ABI >= 1) when the running kernel supports it
 *        (landlock_create_ruleset / landlock_add_rule / landlock_restrict_self),
 *        adapting handled rights and scoped ABI-6 bits to the probed ABI.
 *      - Fallback when Landlock is unavailable (ENOSYS on this devbox kernel
 *        built with CONFIG_SECURITY_LANDLOCK=n): private user+mount namespace
 *        chroot jail (tmpfs root; read-only bind mounts for allowed read dirs
 *        and system dirs; read-write bind mount only for allowed write dirs;
 *        0555 intermediate dirs; 0000 decoy /etc/passwd|shadow; all process
 *        capabilities dropped before exec so DAC applies normally).
 *   3. seccomp-bpf blocklist (manually assembled struct sock_filter program,
 *      no libseccomp dependency), returning SECCOMP_RET_ERRNO|EPERM for
 *      privilege-escalation / namespace / mount / kernel-attack syscalls.
 *      Profiles: "media" (default workers) and "strict" (also blocks
 *      fork/vfork/clone/clone3 -> single-process).
 *
 * stdout of the sandboxed child is never touched. Status JSON (when enabled)
 * goes to --status-fd or stderr.
 *
 * Build: gcc -O2 -Wall -Wextra -o build/rr-sandbox sandbox_launcher.c
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/capability.h>
#include <linux/filter.h>
#include <linux/landlock.h>
#include <linux/seccomp.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#ifndef __NR_socket
#define __NR_socket 41
#endif

#ifndef AUDIT_ARCH_X86_64
#include <linux/audit.h>
#endif

#ifndef __NR_landlock_create_ruleset
#define __NR_landlock_create_ruleset 444
#endif
#ifndef __NR_landlock_add_rule
#define __NR_landlock_add_rule 445
#endif
#ifndef __NR_landlock_restrict_self
#define __NR_landlock_restrict_self 446
#endif
#ifndef LANDLOCK_CREATE_RULESET_VERSION
#define LANDLOCK_CREATE_RULESET_VERSION (1U << 0)
#endif
#ifndef LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET
#define LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET (1ULL << 0)
#define LANDLOCK_SCOPE_SIGNAL (1ULL << 1)
#endif
#ifndef LANDLOCK_ACCESS_FS_IOCTL_DEV
#define LANDLOCK_ACCESS_FS_IOCTL_DEV (1ULL << 15)
#endif
#ifndef __NR_mount_setattr
#define __NR_mount_setattr 442
#endif
#ifndef __NR_open_tree
#define __NR_open_tree 428
#endif
#ifndef __NR_move_mount
#define __NR_move_mount 429
#endif
#ifndef __NR_fsopen
#define __NR_fsopen 430
#endif
#ifndef __NR_fsconfig
#define __NR_fsconfig 431
#endif
#ifndef __NR_fsmount
#define __NR_fsmount 432
#endif
#ifndef __NR_fspick
#define __NR_fspick 433
#endif
#ifndef __NR_pidfd_getfd
#define __NR_pidfd_getfd 438
#endif
#ifndef __NR_userfaultfd
#define __NR_userfaultfd 323
#endif
#ifndef __NR_fork
#define __NR_fork 57
#endif
#ifndef __NR_vfork
#define __NR_vfork 58
#endif
#ifndef __NR_clone
#define __NR_clone 56
#endif
#ifndef __NR_clone3
#define __NR_clone3 435
#endif

#define MAX_PATHS 32
#define MAX_COMMA_PATHS 64

struct config {
    char *allow_read[MAX_COMMA_PATHS];
    int n_allow_read;
    char *allow_write[MAX_COMMA_PATHS];
    int n_allow_write;
    long max_memory_mb;
    long max_cpu_sec;
    long max_file_mb;
    long max_nofile;
    long max_nproc;
    char seccomp_level[16];
    char fs_backend[16];
    bool json_status;
    int status_fd;
    bool jail_bind_system;
    bool block_network;
    int cmd_index;
    char *target_abs;
};

struct landlock_info {
    long abi;
    int errno_val;
    bool available;
};

struct jail_info {
    bool active;
    char root[PATH_MAX];
    bool userns;
    bool mountns;
};

static struct landlock_info g_ll = {0, 0, false};
static struct jail_info g_jail = {false, "", false, false};

/* ------------------------------------------------------------------ */
/* small helpers                                                       */
/* ------------------------------------------------------------------ */

static void die_usage(const char *msg)
{
    if (msg)
        fprintf(stderr, "rr-sandbox: %s\n", msg);
    fprintf(stderr,
        "usage: rr-sandbox [--allow-read DIR[,DIR...]] [--allow-write DIR] "
        "[--max-memory-mb N] [--max-cpu-sec N] [--max-file-mb N] "
        "[--max-open-files N] [--max-procs N] "
        "[--seccomp-level media|strict|strict-net|none] [--block-network] "
        "[--fs-backend auto|landlock|jail|none] [--json-status] "
        "[--status-fd N] -- <command> [args...]\n");
    exit(2);
}

static int write_text_file(const char *path, const char *text)
{
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    ssize_t len = (ssize_t)strlen(text);
    ssize_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, text + off, (size_t)(len - off));
        if (w < 0) {
            int e = errno;
            close(fd);
            return -e;
        }
        off += w;
    }
    close(fd);
    return 0;
}

static int mkdir_p_mode(const char *path, mode_t final_mode)
{
    char tmp[PATH_MAX];
    size_t len = strlen(path);
    if (len == 0 || len >= sizeof(tmp))
        return -EINVAL;
    memcpy(tmp, path, len + 1);
    while (len > 1 && tmp[len - 1] == '/')
        tmp[--len] = '\0';
    for (size_t i = 1; i < len; i++) {
        if (tmp[i] == '/') {
            tmp[i] = '\0';
            if (mkdir(tmp, 0555) != 0 && errno != EEXIST) {
                /* root in userns with CAP_DAC_OVERRIDE still needs to
                 * descend into 0555 parents; creation is permitted. */
                int e = errno;
                tmp[i] = '/';
                return -e;
            }
            tmp[i] = '/';
        }
    }
    if (mkdir(tmp, final_mode) != 0 && errno != EEXIST)
        return -errno;
    return 0;
}

static void split_comma_paths(const char *arg, char **arr, int *count)
{
    char *copy = strdup(arg);
    if (!copy)
        return;
    char *save = NULL;
    for (char *tok = strtok_r(copy, ",", &save); tok;
         tok = strtok_r(NULL, ",", &save)) {
        if (*count >= MAX_COMMA_PATHS)
            break;
        arr[(*count)++] = strdup(tok);
    }
    free(copy);
}

static const char *opt_val(int argc, char **argv, int *i, const char *name)
{
    const char *a = argv[*i];
    size_t n = strlen(name);
    if (strncmp(a, name, n) == 0 && a[n] == '=') {
        return a + n + 1;
    }
    if ((*i + 1) >= argc) {
        fprintf(stderr, "rr-sandbox: option %s requires a value\n", name);
        exit(2);
    }
    (*i)++;
    return argv[*i];
}

static bool is_opt(const char *arg, const char *name)
{
    size_t n = strlen(name);
    return strcmp(arg, name) == 0 ||
           (strncmp(arg, name, n) == 0 && arg[n] == '=');
}

/* ------------------------------------------------------------------ */
/* Landlock                                                            */
/* ------------------------------------------------------------------ */

/* Local superset struct so we can expose ABI-6 `scoped` even when the
 * installed /usr/include/linux/landlock.h predates ABI 6. */
struct rr_ll_ruleset_attr {
    uint64_t handled_access_fs;
    uint64_t handled_access_net;
    uint64_t scoped;
};

static long landlock_probe_abi(int *err_out)
{
    errno = 0;
    long r = syscall(__NR_landlock_create_ruleset, NULL, 0,
                     LANDLOCK_CREATE_RULESET_VERSION);
    if (r < 0) {
        if (err_out)
            *err_out = errno;
        return -1;
    }
    if (err_out)
        *err_out = 0;
    return r;
}

static int ll_add_path_rule(int ruleset_fd, const char *path,
                            uint64_t allowed, uint64_t handled)
{
    uint64_t acc = allowed & handled;
    if (acc == 0)
        return 0;
    int fd = open(path, O_PATH | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    struct landlock_path_beneath_attr rule;
    memset(&rule, 0, sizeof(rule));
    rule.allowed_access = acc;
    rule.parent_fd = fd;
    long r = syscall(__NR_landlock_add_rule, ruleset_fd,
                     LANDLOCK_RULE_PATH_BENEATH, &rule, 0);
    int e = (r < 0) ? errno : 0;
    close(fd);
    return e ? -e : 0;
}

static int apply_landlock(const struct config *cfg, char *errbuf, size_t errcap)
{
    int err = 0;
    long abi = landlock_probe_abi(&err);
    g_ll.abi = abi;
    g_ll.errno_val = err;
    g_ll.available = (abi >= 1);
    if (abi < 1) {
        snprintf(errbuf, errcap,
                 "landlock unavailable: ABI probe returned -%d (%s)",
                 err, strerror(err));
        return -1;
    }
    uint64_t handled =
        LANDLOCK_ACCESS_FS_EXECUTE | LANDLOCK_ACCESS_FS_WRITE_FILE |
        LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR |
        LANDLOCK_ACCESS_FS_REMOVE_DIR | LANDLOCK_ACCESS_FS_REMOVE_FILE |
        LANDLOCK_ACCESS_FS_MAKE_CHAR | LANDLOCK_ACCESS_FS_MAKE_DIR |
        LANDLOCK_ACCESS_FS_MAKE_REG | LANDLOCK_ACCESS_FS_MAKE_SOCK |
        LANDLOCK_ACCESS_FS_MAKE_FIFO | LANDLOCK_ACCESS_FS_MAKE_BLOCK |
        LANDLOCK_ACCESS_FS_MAKE_SYM;
    if (abi >= 2)
        handled |= LANDLOCK_ACCESS_FS_REFER;
    if (abi >= 3)
        handled |= LANDLOCK_ACCESS_FS_TRUNCATE;
    if (abi >= 5)
        handled |= LANDLOCK_ACCESS_FS_IOCTL_DEV;

    struct rr_ll_ruleset_attr attr;
    memset(&attr, 0, sizeof(attr));
    attr.handled_access_fs = handled;
    attr.handled_access_net = 0;
    attr.scoped = 0;
    size_t attr_size = sizeof(uint64_t);  /* ABI 1-3: handled_access_fs only */
    if (abi >= 4)
        attr_size = sizeof(uint64_t) * 2; /* + handled_access_net */
    if (abi >= 6) {
        attr.scoped = LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET |
                      LANDLOCK_SCOPE_SIGNAL;
        attr_size = sizeof(attr);
    }
    int ruleset_fd = (int)syscall(__NR_landlock_create_ruleset, &attr,
                                  attr_size, 0);
    if (ruleset_fd < 0) {
        snprintf(errbuf, errcap,
                 "landlock_create_ruleset failed errno=%d (%s)",
                 errno, strerror(errno));
        return -1;
    }

    const uint64_t RO_DIR = LANDLOCK_ACCESS_FS_READ_FILE |
                            LANDLOCK_ACCESS_FS_READ_DIR;
    const uint64_t RO_EXEC = LANDLOCK_ACCESS_FS_READ_FILE |
                             LANDLOCK_ACCESS_FS_READ_DIR |
                             LANDLOCK_ACCESS_FS_EXECUTE;
    const uint64_t RW_DIR = LANDLOCK_ACCESS_FS_READ_FILE |
                            LANDLOCK_ACCESS_FS_READ_DIR |
                            LANDLOCK_ACCESS_FS_WRITE_FILE |
                            LANDLOCK_ACCESS_FS_MAKE_REG |
                            LANDLOCK_ACCESS_FS_MAKE_DIR |
                            LANDLOCK_ACCESS_FS_REMOVE_FILE |
                            LANDLOCK_ACCESS_FS_REMOVE_DIR |
                            LANDLOCK_ACCESS_FS_TRUNCATE |
                            LANDLOCK_ACCESS_FS_REFER;
    const uint64_t RW_FILE = LANDLOCK_ACCESS_FS_READ_FILE |
                             LANDLOCK_ACCESS_FS_WRITE_FILE |
                             LANDLOCK_ACCESS_FS_TRUNCATE;
    const uint64_t RO_FILE = LANDLOCK_ACCESS_FS_READ_FILE;

    /* System runtime paths (needed only for dynamically linked children;
     * static Rattle ELF needs none but harmless to allow read-only). */
    const char *sys_ro_dirs[] = {"/usr", "/lib", "/lib64", "/bin", "/sbin",
                                 NULL};
    for (int i = 0; sys_ro_dirs[i]; i++)
        (void)ll_add_path_rule(ruleset_fd, sys_ro_dirs[i], RO_EXEC, handled);
    (void)ll_add_path_rule(ruleset_fd, "/etc/ld.so.cache", RO_FILE, handled);
    (void)ll_add_path_rule(ruleset_fd, "/dev/null", RW_FILE, handled);
    (void)ll_add_path_rule(ruleset_fd, "/dev/zero", RO_FILE, handled);
    (void)ll_add_path_rule(ruleset_fd, "/dev/urandom", RO_FILE, handled);
    /* Target executable explicitly allowed to execute/read. */
    if (cfg->target_abs)
        (void)ll_add_path_rule(ruleset_fd, cfg->target_abs,
                               RO_FILE | LANDLOCK_ACCESS_FS_EXECUTE, handled);

    for (int i = 0; i < cfg->n_allow_read; i++) {
        int rc = ll_add_path_rule(ruleset_fd, cfg->allow_read[i], RO_DIR,
                                  handled);
        if (rc != 0) {
            /* allow-read may point to a single file */
            rc = ll_add_path_rule(ruleset_fd, cfg->allow_read[i], RO_FILE,
                                  handled);
        }
        if (rc != 0) {
            snprintf(errbuf, errcap,
                     "landlock allow-read %s failed errno=%d (%s)",
                     cfg->allow_read[i], -rc, strerror(-rc));
            close(ruleset_fd);
            return -1;
        }
    }
    for (int i = 0; i < cfg->n_allow_write; i++) {
        int rc = ll_add_path_rule(ruleset_fd, cfg->allow_write[i], RW_DIR,
                                  handled);
        if (rc != 0) {
            snprintf(errbuf, errcap,
                     "landlock allow-write %s failed errno=%d (%s)",
                     cfg->allow_write[i], -rc, strerror(-rc));
            close(ruleset_fd);
            return -1;
        }
    }
    if (syscall(__NR_landlock_restrict_self, ruleset_fd, 0) != 0) {
        snprintf(errbuf, errcap,
                 "landlock_restrict_self failed errno=%d (%s)",
                 errno, strerror(errno));
        close(ruleset_fd);
        return -1;
    }
    close(ruleset_fd);
    return 0;
}

/* ------------------------------------------------------------------ */
/* chroot user+mount namespace jail fallback (no Landlock)             */
/* ------------------------------------------------------------------ */

static int bind_mount_path(const char *jail, const char *abs_path,
                           bool is_dir, bool read_only)
{
    char dst[PATH_MAX];
    if ((size_t)snprintf(dst, sizeof(dst), "%s%s", jail, abs_path) >=
        sizeof(dst))
        return -ENAMETOOLONG;
    if (is_dir) {
        int rc = mkdir_p_mode(dst, 0555);
        if (rc != 0)
            return rc;
        if (mount(abs_path, dst, NULL, MS_BIND | MS_REC, NULL) != 0)
            return -errno;
    } else {
        char dir[PATH_MAX];
        snprintf(dir, sizeof(dir), "%s", dst);
        char *slash = strrchr(dir, '/');
        if (slash && slash != dir) {
            *slash = '\0';
            int rc = mkdir_p_mode(dir, 0555);
            if (rc != 0)
                return rc;
        }
        int fd = open(dst, O_CREAT | O_WRONLY | O_CLOEXEC, 0555);
        if (fd < 0)
            return -errno;
        close(fd);
        if (mount(abs_path, dst, NULL, MS_BIND, NULL) != 0)
            return -errno;
    }
    if (read_only) {
        if (mount(NULL, dst, NULL,
                  MS_BIND | MS_REMOUNT | MS_RDONLY, NULL) != 0)
            return -errno;
    }
    return 0;
}

static int create_decoy(const char *path, const char *content)
{
    int fd = open(path, O_CREAT | O_WRONLY | O_TRUNC | O_CLOEXEC, 0000);
    if (fd < 0)
        return -errno;
    if (content) {
        ssize_t w = write(fd, content, strlen(content));
        (void)w;
    }
    close(fd);
    if (chmod(path, 0000) != 0)
        return -errno;
    return 0;
}

static int drop_all_caps(void)
{
    struct __user_cap_header_struct hdr;
    struct __user_cap_data_struct data[2];
    memset(&hdr, 0, sizeof(hdr));
    memset(data, 0, sizeof(data));
    hdr.version = _LINUX_CAPABILITY_VERSION_3;
    hdr.pid = 0;
    if (syscall(SYS_capset, &hdr, data) != 0)
        return -errno;
    return 0;
}

static int setup_jail(const struct config *cfg, char *errbuf, size_t errcap)
{
    uid_t uid = getuid();
    gid_t gid = getgid();
    if (geteuid() != 0) {
        if (unshare(CLONE_NEWUSER) != 0) {
            snprintf(errbuf, errcap,
                     "jail: unshare(CLONE_NEWUSER) errno=%d (%s)",
                     errno, strerror(errno));
            return -1;
        }
        char map[64];
        (void)write_text_file("/proc/self/setgroups", "deny");
        snprintf(map, sizeof(map), "0 %u 1\n", (unsigned)uid);
        int rc = write_text_file("/proc/self/uid_map", map);
        if (rc != 0) {
            snprintf(errbuf, errcap, "jail: uid_map write failed errno=%d",
                     -rc);
            return -1;
        }
        snprintf(map, sizeof(map), "0 %u 1\n", (unsigned)gid);
        rc = write_text_file("/proc/self/gid_map", map);
        if (rc != 0) {
            snprintf(errbuf, errcap, "jail: gid_map write failed errno=%d",
                     -rc);
            return -1;
        }
        g_jail.userns = true;
    }
    if (unshare(CLONE_NEWNS) != 0) {
        snprintf(errbuf, errcap, "jail: unshare(CLONE_NEWNS) errno=%d (%s)",
                 errno, strerror(errno));
        return -1;
    }
    g_jail.mountns = true;
    (void)mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL);

    char jail[128];
    snprintf(jail, sizeof(jail), "/tmp/rr-sandbox-jail-%d-%u",
             (int)getpid(), (unsigned)(time(NULL) & 0xffff));
    if (mkdir(jail, 0755) != 0) {
        snprintf(errbuf, errcap, "jail: mkdir %s errno=%d (%s)",
                 jail, errno, strerror(errno));
        return -1;
    }
    if (mount("tmpfs", jail, "tmpfs", MS_NOSUID | MS_NODEV,
              "size=128m,mode=0755") != 0) {
        snprintf(errbuf, errcap, "jail: tmpfs mount errno=%d (%s)",
                 errno, strerror(errno));
        rmdir(jail);
        return -1;
    }
    snprintf(g_jail.root, sizeof(g_jail.root), "%s", jail);
    g_jail.active = true;

    char p[512];
    snprintf(p, sizeof(p), "%s/dev", jail);
    (void)mkdir_p_mode(p, 0755);
    snprintf(p, sizeof(p), "%s/tmp", jail);
    (void)mkdir_p_mode(p, 0555);
    snprintf(p, sizeof(p), "%s/etc", jail);
    (void)mkdir_p_mode(p, 0755);

    /* Character devices (bind-mounted from host) */
    const char *devs[] = {"/dev/null", "/dev/zero", "/dev/urandom", NULL};
    for (int i = 0; devs[i]; i++) {
        int rc = bind_mount_path(jail, devs[i], false, false);
        if (rc != 0) {
            snprintf(errbuf, errcap, "jail: bind %s errno=%d (%s)",
                     devs[i], -rc, strerror(-rc));
            return -1;
        }
    }

    /* Optional read-only system runtime for dynamically linked children */
    if (cfg->jail_bind_system) {
        int rc = bind_mount_path(jail, "/usr", true, true);
        if (rc != 0) {
            snprintf(errbuf, errcap, "jail: bind /usr errno=%d (%s)",
                     -rc, strerror(-rc));
            return -1;
        }
        const char *links[][2] = {
            {"bin", "usr/bin"}, {"lib", "usr/lib"}, {"lib64", "usr/lib64"},
            {"sbin", "usr/sbin"}, {NULL, NULL}
        };
        for (int i = 0; links[i][0]; i++) {
            snprintf(p, sizeof(p), "%s/%s", jail, links[i][0]);
            int sret = symlink(links[i][1], p);
            (void)sret;
        }
        if (access("/etc/ld.so.cache", R_OK) == 0) {
            int rc2 = bind_mount_path(jail, "/etc/ld.so.cache", false, true);
            if (rc2 != 0) {
                snprintf(errbuf, errcap,
                         "jail: bind /etc/ld.so.cache errno=%d (%s)",
                         -rc2, strerror(-rc2));
                return -1;
            }
        }
    }

    /* Decoy sensitive files (mode 0000, owned by mapped uid 0; after caps
     * are dropped, DAC owner bits 0000 deny read with EACCES). */
    snprintf(p, sizeof(p), "%s/etc/passwd", jail);
    (void)create_decoy(p, "root:x:0:0:root:/root:/bin/sh\n");
    snprintf(p, sizeof(p), "%s/etc/shadow", jail);
    (void)create_decoy(p, "root:!::0:99999:7:::\n");

    /* Mirror allowed read and write directories at identical absolute paths */
    for (int i = 0; i < cfg->n_allow_read; i++) {
        const char *src = cfg->allow_read[i];
        struct stat st;
        if (stat(src, &st) != 0) {
            snprintf(errbuf, errcap, "jail: allow-read %s stat errno=%d",
                     src, errno);
            return -1;
        }
        int rc = bind_mount_path(jail, src, S_ISDIR(st.st_mode), true);
        if (rc != 0) {
            snprintf(errbuf, errcap, "jail: mirror read %s errno=%d (%s)",
                     src, -rc, strerror(-rc));
            return -1;
        }
    }
    for (int i = 0; i < cfg->n_allow_write; i++) {
        const char *src = cfg->allow_write[i];
        struct stat st;
        if (stat(src, &st) != 0 || !S_ISDIR(st.st_mode)) {
            snprintf(errbuf, errcap,
                     "jail: allow-write %s must be an existing directory",
                     src);
            return -1;
        }
        int rc = bind_mount_path(jail, src, true, false);
        if (rc != 0) {
            snprintf(errbuf, errcap, "jail: mirror write %s errno=%d (%s)",
                     src, -rc, strerror(-rc));
            return -1;
        }
    }

    /* Mirror target executable if it is not already visible through an
     * allowed directory mirror. */
    if (cfg->target_abs) {
        snprintf(p, sizeof(p), "%s%s", jail, cfg->target_abs);
        if (access(p, X_OK) != 0) {
            int rc = bind_mount_path(jail, cfg->target_abs, false, true);
            if (rc != 0) {
                snprintf(errbuf, errcap,
                         "jail: mirror target %s errno=%d (%s)",
                         cfg->target_abs, -rc, strerror(-rc));
                return -1;
            }
        }
    }

    /* Lock down root + parent dirs (already created 0555). */
    chmod(jail, 0555);

    if (chroot(jail) != 0) {
        snprintf(errbuf, errcap, "jail: chroot errno=%d (%s)",
                 errno, strerror(errno));
        return -1;
    }
    if (chdir("/") != 0) {
        snprintf(errbuf, errcap, "jail: chdir / errno=%d (%s)",
                 errno, strerror(errno));
        return -1;
    }
    int rc = drop_all_caps();
    if (rc != 0) {
        snprintf(errbuf, errcap, "jail: capset drop failed errno=%d (%s)",
                 -rc, strerror(-rc));
        return -1;
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* rlimits                                                             */
/* ------------------------------------------------------------------ */

static int apply_rlimit(int resource, long value, const char *name,
                        char *errbuf, size_t errcap)
{
    if (value <= 0)
        return 0;
    struct rlimit rl;
    rl.rlim_cur = (rlim_t)value;
    rl.rlim_max = (rlim_t)value;
    if (setrlimit(resource, &rl) != 0) {
        snprintf(errbuf, errcap, "setrlimit %s=%ld failed errno=%d (%s)",
                 name, value, errno, strerror(errno));
        return -1;
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* seccomp-bpf program builder                                         */
/* ------------------------------------------------------------------ */

struct filter_builder {
    struct sock_filter insns[256];
    size_t len;
};

static void fb_stmt(struct filter_builder *fb, uint16_t code, uint32_t k)
{
    if (fb->len >= 256)
        return;
    fb->insns[fb->len].code = code;
    fb->insns[fb->len].jt = 0;
    fb->insns[fb->len].jf = 0;
    fb->insns[fb->len].k = k;
    fb->len++;
}

static void fb_jmp(struct filter_builder *fb, uint16_t code, uint32_t k,
                   uint8_t jt, uint8_t jf)
{
    if (fb->len >= 256)
        return;
    fb->insns[fb->len].code = code;
    fb->insns[fb->len].jt = jt;
    fb->insns[fb->len].jf = jf;
    fb->insns[fb->len].k = k;
    fb->len++;
}

/* Syscalls blocked in the default/media worker profile (EPERM). */
static const int seccomp_media_blocked[] = {
    __NR_ptrace, __NR_syslog, __NR_mknod, __NR_pivot_root, __NR_chroot,
    __NR_settimeofday, __NR_mount, __NR_umount2, __NR_swapon, __NR_swapoff,
    __NR_reboot, __NR_sethostname, __NR_setdomainname, __NR_iopl,
    __NR_ioperm, __NR_init_module, __NR_delete_module, __NR_quotactl,
    __NR_clock_settime, __NR_add_key, __NR_request_key, __NR_keyctl,
    __NR_mknodat, __NR_unshare, __NR_perf_event_open, __NR_open_by_handle_at,
    __NR_clock_adjtime, __NR_setns, __NR_process_vm_readv,
    __NR_process_vm_writev, __NR_finit_module, __NR_kexec_file_load,
    __NR_bpf, __NR_execveat, __NR_userfaultfd, __NR_kexec_load,
    __NR_open_tree, __NR_move_mount, __NR_fsopen, __NR_fsconfig,
    __NR_fsmount, __NR_fspick, __NR_mount_setattr, __NR_pidfd_getfd,
};

/* Strict single-process profile: media list + fork/vfork/clone/clone3. */
static const int seccomp_strict_extra[] = {
    __NR_fork, __NR_vfork, __NR_clone, __NR_clone3,
};

/* Append the cBPF socket-domain restriction (block IP/other sockets, allow
 * only AF_UNIX).  Assumes accumulator currently holds seccomp_data.nr and
 * that the unconditional ALLOW return is emitted immediately after this
 * block.  Executes:
 *   if (nr == socket) {
 *     if (args[0] high32 != 0) deny;
 *     if (args[0] low32 != AF_UNIX) deny;
 *   }
 */
static void fb_socket_af_unix_only(struct filter_builder *fb)
{
    /* If nr != socket skip the 5-insn block to the trailing ALLOW. */
    fb_jmp(fb, BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)__NR_socket, 0, 5);
    /* Load high 32 bits of args[0] (little-endian x86-64 layout). */
    fb_stmt(fb, BPF_LD | BPF_W | BPF_ABS,
            (uint32_t)(offsetof(struct seccomp_data, args[0]) + 4));
    fb_jmp(fb, BPF_JMP | BPF_JEQ | BPF_K, 0, 0, 2); /* hi != 0 -> EPERM */
    /* Load low 32 bits of args[0] (domain). */
    fb_stmt(fb, BPF_LD | BPF_W | BPF_ABS,
            (uint32_t)offsetof(struct seccomp_data, args[0]));
    fb_jmp(fb, BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)AF_UNIX, 1, 0);
    fb_stmt(fb, BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM);
}

static int install_seccomp(const char *level, bool block_network,
                           int *blocked_count, bool *network_blocked,
                           char *errbuf, size_t errcap)
{
    *blocked_count = 0;
    *network_blocked = false;
    bool strict = (strcmp(level, "strict") == 0 ||
                   strcmp(level, "strict-net") == 0);
    if (strcmp(level, "strict-net") == 0)
        block_network = true;
    if (!strict && strcmp(level, "media") != 0 &&
        strcmp(level, "none") != 0) {
        snprintf(errbuf, errcap, "unknown seccomp level %s", level);
        return -1;
    }
    bool has_policy = (strcmp(level, "none") != 0) || block_network;
    if (!has_policy)
        return 0;
    struct filter_builder fb;
    memset(&fb, 0, sizeof(fb));
    /* Validate architecture: reject non-x86_64 with EPERM */
    fb_stmt(&fb, BPF_LD | BPF_W | BPF_ABS,
            (uint32_t)offsetof(struct seccomp_data, arch));
    fb_jmp(&fb, BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0);
    fb_stmt(&fb, BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM);
    /* Load syscall number */
    fb_stmt(&fb, BPF_LD | BPF_W | BPF_ABS,
            (uint32_t)offsetof(struct seccomp_data, nr));
    int count = 0;
    if (strcmp(level, "none") != 0) {
        for (size_t i = 0;
             i < sizeof(seccomp_media_blocked) /
                     sizeof(seccomp_media_blocked[0]);
             i++) {
            fb_jmp(&fb, BPF_JMP | BPF_JEQ | BPF_K,
                   (uint32_t)seccomp_media_blocked[i], 0, 1);
            fb_stmt(&fb, BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM);
            count++;
        }
        if (strict) {
            for (size_t i = 0;
                 i < sizeof(seccomp_strict_extra) /
                         sizeof(seccomp_strict_extra[0]);
                 i++) {
                fb_jmp(&fb, BPF_JMP | BPF_JEQ | BPF_K,
                       (uint32_t)seccomp_strict_extra[i], 0, 1);
                fb_stmt(&fb, BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM);
                count++;
            }
        }
    }
    if (block_network) {
        fb_socket_af_unix_only(&fb);
        *network_blocked = true;
        count++;
    }
    fb_stmt(&fb, BPF_RET | BPF_K, SECCOMP_RET_ALLOW);

    struct sock_fprog prog;
    prog.len = (unsigned short)fb.len;
    prog.filter = fb.insns;
    if (prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog) != 0) {
        snprintf(errbuf, errcap, "seccomp prctl failed errno=%d (%s)",
                 errno, strerror(errno));
        return -1;
    }
    *blocked_count = count;
    return 0;
}

/* ------------------------------------------------------------------ */
/* status JSON                                                         */
/* ------------------------------------------------------------------ */

struct jbuf {
    char *buf;
    size_t cap;
    size_t off;
    bool overflow;
};

static void jb_printf(struct jbuf *j, const char *fmt, ...)
{
    if (j->overflow)
        return;
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(j->buf + j->off, j->cap - j->off, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= j->cap - j->off) {
        j->overflow = true;
        return;
    }
    j->off += (size_t)n;
}

static void jb_string(struct jbuf *j, const char *s)
{
    jb_printf(j, "\"");
    for (const char *p = s; p && *p; p++) {
        if (*p == '"' || *p == '\\')
            jb_printf(j, "\\%c", *p);
        else if ((unsigned char)*p < 0x20)
            jb_printf(j, "\\u%04x", (unsigned char)*p);
        else
            jb_printf(j, "%c", *p);
    }
    jb_printf(j, "\"");
}

static void jb_string_array(struct jbuf *j, char *const *arr, int n)
{
    jb_printf(j, "[");
    for (int i = 0; i < n; i++) {
        if (i)
            jb_printf(j, ",");
        jb_string(j, arr[i]);
    }
    jb_printf(j, "]");
}

static void write_status_json(const struct config *cfg, const char *backend,
                              int seccomp_blocked, bool network_blocked,
                              const struct rlimit *as_rl,
                              const struct rlimit *cpu_rl,
                              const struct rlimit *fsize_rl,
                              const struct rlimit *nofile_rl,
                              const struct rlimit *nproc_rl)
{
    if (!cfg->json_status && cfg->status_fd < 0)
        return;
    char raw[8192];
    struct jbuf j = {raw, sizeof(raw), 0, false};
    jb_printf(&j, "{");
    jb_printf(&j, "\"sandbox\":\"rr-sandbox\",");
    jb_printf(&j, "\"fs_backend\":");
    jb_string(&j, backend);
    jb_printf(&j, ",\"landlock\":{\"available\":%s,\"abi\":%ld,"
                  "\"errno\":%d,\"errno_name\":\"%s\"},",
              g_ll.available ? "true" : "false", g_ll.abi,
              g_ll.errno_val,
              g_ll.errno_val == ENOSYS ? "ENOSYS" :
              g_ll.errno_val == 0 ? "NONE" : "ERROR");
    jb_printf(&j, "\"jail\":{\"active\":%s,\"root\":",
              g_jail.active ? "true" : "false");
    jb_string(&j, g_jail.root);
    jb_printf(&j, ",\"user_namespace\":%s,\"mount_namespace\":%s},",
              g_jail.userns ? "true" : "false",
              g_jail.mountns ? "true" : "false");
    jb_printf(&j, "\"seccomp\":{\"level\":");
    jb_string(&j, cfg->seccomp_level);
    jb_printf(&j, ",\"installed\":%s,\"blocked_count\":%d,"
                  "\"block_network\":%s,\"network_blocked\":%s},",
              (strcmp(cfg->seccomp_level, "none") != 0 ||
               cfg->block_network) ? "true" : "false",
              seccomp_blocked,
              cfg->block_network ? "true" : "false",
              network_blocked ? "true" : "false");
    jb_printf(&j, "\"inherited_fds_closed\":true,");
    jb_printf(&j, "\"rlimits\":{");
    jb_printf(&j, "\"as_bytes\":%llu,\"cpu_sec\":%llu,"
                  "\"fsize_bytes\":%llu,\"nofile\":%llu,\"nproc\":%llu},",
              as_rl ? (unsigned long long)as_rl->rlim_cur : 0ULL,
              cpu_rl ? (unsigned long long)cpu_rl->rlim_cur : 0ULL,
              fsize_rl ? (unsigned long long)fsize_rl->rlim_cur : 0ULL,
              nofile_rl ? (unsigned long long)nofile_rl->rlim_cur : 0ULL,
              nproc_rl ? (unsigned long long)nproc_rl->rlim_cur : 0ULL);
    jb_printf(&j, "\"allow_read\":");
    jb_string_array(&j, cfg->allow_read, cfg->n_allow_read);
    jb_printf(&j, ",\"allow_write\":");
    jb_string_array(&j, cfg->allow_write, cfg->n_allow_write);
    jb_printf(&j, ",\"target\":");
    jb_string(&j, cfg->target_abs ? cfg->target_abs : "");
    jb_printf(&j, "}\n");
    if (j.overflow)
        return;
    if (cfg->status_fd >= 0) {
        ssize_t w = write(cfg->status_fd, raw, j.off);
        (void)w;
        int flags = fcntl(cfg->status_fd, F_GETFD);
        if (flags >= 0)
            (void)fcntl(cfg->status_fd, F_SETFD, flags | FD_CLOEXEC);
        close(cfg->status_fd);
    } else {
        ssize_t w = write(STDERR_FILENO, raw, j.off);
        (void)w;
    }
}

static char *resolve_target(const char *cmd)
{
    if (!cmd || !*cmd)
        return NULL;
    if (strchr(cmd, '/')) {
        char *rp = realpath(cmd, NULL);
        return rp;
    }
    const char *path = getenv("PATH");
    if (!path)
        path = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin";
    char *copy = strdup(path);
    if (!copy)
        return NULL;
    char *save = NULL;
    char *res = NULL;
    for (char *dir = strtok_r(copy, ":", &save); dir;
         dir = strtok_r(NULL, ":", &save)) {
        char cand[PATH_MAX];
        snprintf(cand, sizeof(cand), "%s/%s", dir, cmd);
        if (access(cand, X_OK) == 0) {
            res = realpath(cand, NULL);
            if (res)
                break;
        }
    }
    free(copy);
    return res;
}

int main(int argc, char **argv)
{
    struct config cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.max_memory_mb = 4096;
    cfg.max_cpu_sec = 60;
    cfg.max_file_mb = 256;
    cfg.max_nofile = 256;
    cfg.max_nproc = 256;
    snprintf(cfg.seccomp_level, sizeof(cfg.seccomp_level), "media");
    snprintf(cfg.fs_backend, sizeof(cfg.fs_backend), "auto");
    cfg.status_fd = -1;
    cfg.jail_bind_system = true;
    cfg.block_network = false;
    cfg.cmd_index = -1;

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (strcmp(a, "--") == 0) {
            cfg.cmd_index = i + 1;
            break;
        } else if (is_opt(a, "--allow-read")) {
            split_comma_paths(opt_val(argc, argv, &i, "--allow-read"),
                              cfg.allow_read, &cfg.n_allow_read);
        } else if (is_opt(a, "--allow-write")) {
            split_comma_paths(opt_val(argc, argv, &i, "--allow-write"),
                              cfg.allow_write, &cfg.n_allow_write);
        } else if (is_opt(a, "--max-memory-mb")) {
            cfg.max_memory_mb = strtol(
                opt_val(argc, argv, &i, "--max-memory-mb"), NULL, 10);
        } else if (is_opt(a, "--max-cpu-sec")) {
            cfg.max_cpu_sec = strtol(
                opt_val(argc, argv, &i, "--max-cpu-sec"), NULL, 10);
        } else if (is_opt(a, "--max-file-mb")) {
            cfg.max_file_mb = strtol(
                opt_val(argc, argv, &i, "--max-file-mb"), NULL, 10);
        } else if (is_opt(a, "--max-open-files")) {
            cfg.max_nofile = strtol(
                opt_val(argc, argv, &i, "--max-open-files"), NULL, 10);
        } else if (is_opt(a, "--max-procs")) {
            cfg.max_nproc = strtol(
                opt_val(argc, argv, &i, "--max-procs"), NULL, 10);
        } else if (is_opt(a, "--seccomp-level")) {
            snprintf(cfg.seccomp_level, sizeof(cfg.seccomp_level), "%s",
                     opt_val(argc, argv, &i, "--seccomp-level"));
        } else if (is_opt(a, "--fs-backend")) {
            snprintf(cfg.fs_backend, sizeof(cfg.fs_backend), "%s",
                     opt_val(argc, argv, &i, "--fs-backend"));
        } else if (strcmp(a, "--block-network") == 0) {
            cfg.block_network = true;
        } else if (strcmp(a, "--json-status") == 0) {
            cfg.json_status = true;
        } else if (is_opt(a, "--status-fd")) {
            cfg.status_fd = (int)strtol(
                opt_val(argc, argv, &i, "--status-fd"), NULL, 10);
        } else if (strcmp(a, "--no-jail-bind-system") == 0) {
            cfg.jail_bind_system = false;
        } else if (strcmp(a, "--jail-bind-system") == 0) {
            cfg.jail_bind_system = true;
        } else if (strcmp(a, "--help") == 0 || strcmp(a, "-h") == 0) {
            die_usage(NULL);
        } else {
            fprintf(stderr, "rr-sandbox: unknown option %s\n", a);
            die_usage(NULL);
        }
    }
    if (cfg.cmd_index < 0 || cfg.cmd_index >= argc)
        die_usage("missing `-- <command>`");
    if (strcmp(cfg.seccomp_level, "strict-net") == 0)
        cfg.block_network = true;

    char errbuf[512];
    errbuf[0] = '\0';

    /* Resolve user paths to canonical absolute paths */
    for (int i = 0; i < cfg.n_allow_read; i++) {
        char *rp = realpath(cfg.allow_read[i], NULL);
        if (!rp) {
            fprintf(stderr, "rr-sandbox: allow-read %s: %s\n",
                    cfg.allow_read[i], strerror(errno));
            return 2;
        }
        cfg.allow_read[i] = rp;
    }
    for (int i = 0; i < cfg.n_allow_write; i++) {
        char *rp = realpath(cfg.allow_write[i], NULL);
        if (!rp) {
            fprintf(stderr, "rr-sandbox: allow-write %s: %s\n",
                    cfg.allow_write[i], strerror(errno));
            return 2;
        }
        cfg.allow_write[i] = rp;
    }
    cfg.target_abs = resolve_target(argv[cfg.cmd_index]);
    if (!cfg.target_abs) {
        fprintf(stderr, "rr-sandbox: cannot resolve command %s: %s\n",
                argv[cfg.cmd_index], strerror(errno));
        return 127;
    }

    /* Probe Landlock ABI early so status is honest regardless of backend */
    {
        int e = 0;
        long abi = landlock_probe_abi(&e);
        g_ll.abi = abi;
        g_ll.errno_val = e;
        g_ll.available = (abi >= 1);
    }

    /* Select filesystem confinement backend */
    char backend[32] = "none";
    bool use_landlock = false;
    bool use_jail = false;
    if (strcmp(cfg.fs_backend, "auto") == 0) {
        if (g_ll.available) {
            use_landlock = true;
        } else {
            char jerr[512];
            jerr[0] = '\0';
            if (setup_jail(&cfg, jerr, sizeof(jerr)) == 0) {
                use_jail = true;
            } else {
                fprintf(stderr,
                        "rr-sandbox: Landlock unavailable (errno=%d %s); "
                        "jail fallback failed: %s; continuing with "
                        "seccomp+rlimits only\n",
                        g_ll.errno_val, strerror(g_ll.errno_val), jerr);
            }
        }
    } else if (strcmp(cfg.fs_backend, "landlock") == 0) {
        if (!g_ll.available) {
            fprintf(stderr,
                    "rr-sandbox: --fs-backend landlock requested but "
                    "Landlock ABI probe failed errno=%d (%s)\n",
                    g_ll.errno_val, strerror(g_ll.errno_val));
            return 3;
        }
        use_landlock = true;
    } else if (strcmp(cfg.fs_backend, "jail") == 0) {
        char jerr[512];
        if (setup_jail(&cfg, jerr, sizeof(jerr)) != 0) {
            fprintf(stderr, "rr-sandbox: jail setup failed: %s\n", jerr);
            return 3;
        }
        use_jail = true;
    } else if (strcmp(cfg.fs_backend, "none") != 0) {
        fprintf(stderr, "rr-sandbox: unknown --fs-backend %s\n",
                cfg.fs_backend);
        return 2;
    }
    if (use_landlock)
        snprintf(backend, sizeof(backend), "landlock");
    else if (use_jail)
        snprintf(backend, sizeof(backend), "jail-chroot-userns");
    else
        snprintf(backend, sizeof(backend), "none");

    /* RLIMITs */
    struct rlimit as_rl = {0}, cpu_rl = {0}, fsize_rl = {0}, nofile_rl = {0},
                   nproc_rl = {0};
    unsigned long long mb = 1024ULL * 1024ULL;
    long as_bytes = (long)((unsigned long long)cfg.max_memory_mb * mb);
    long fsize_bytes = (long)((unsigned long long)cfg.max_file_mb * mb);
    if (apply_rlimit(RLIMIT_AS, as_bytes, "RLIMIT_AS", errbuf,
                     sizeof(errbuf)) != 0 ||
        apply_rlimit(RLIMIT_CPU, cfg.max_cpu_sec, "RLIMIT_CPU", errbuf,
                     sizeof(errbuf)) != 0 ||
        apply_rlimit(RLIMIT_FSIZE, fsize_bytes, "RLIMIT_FSIZE", errbuf,
                     sizeof(errbuf)) != 0 ||
        apply_rlimit(RLIMIT_NOFILE, cfg.max_nofile, "RLIMIT_NOFILE", errbuf,
                     sizeof(errbuf)) != 0 ||
        apply_rlimit(RLIMIT_NPROC, cfg.max_nproc, "RLIMIT_NPROC", errbuf,
                     sizeof(errbuf)) != 0) {
        fprintf(stderr, "rr-sandbox: %s\n", errbuf);
        return 3;
    }
    if (getrlimit(RLIMIT_AS, &as_rl) != 0)
        memset(&as_rl, 0, sizeof(as_rl));
    if (getrlimit(RLIMIT_CPU, &cpu_rl) != 0)
        memset(&cpu_rl, 0, sizeof(cpu_rl));
    if (getrlimit(RLIMIT_FSIZE, &fsize_rl) != 0)
        memset(&fsize_rl, 0, sizeof(fsize_rl));
    if (getrlimit(RLIMIT_NOFILE, &nofile_rl) != 0)
        memset(&nofile_rl, 0, sizeof(nofile_rl));
    if (getrlimit(RLIMIT_NPROC, &nproc_rl) != 0)
        memset(&nproc_rl, 0, sizeof(nproc_rl));

    /* Required before Landlock restrict_self and unprivileged seccomp. */
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        fprintf(stderr, "rr-sandbox: PR_SET_NO_NEW_PRIVS failed errno=%d\n",
                errno);
        return 3;
    }
    if (use_landlock) {
        if (apply_landlock(&cfg, errbuf, sizeof(errbuf)) != 0) {
            fprintf(stderr, "rr-sandbox: %s\n", errbuf);
            return 3;
        }
    }

    int blocked_count = 0;
    bool network_blocked = false;
    if (install_seccomp(cfg.seccomp_level, cfg.block_network, &blocked_count,
                        &network_blocked, errbuf, sizeof(errbuf)) != 0) {
        fprintf(stderr, "rr-sandbox: %s\n", errbuf);
        return 3;
    }

    write_status_json(&cfg, backend, blocked_count, network_blocked, &as_rl,
                      &cpu_rl, &fsize_rl, &nofile_rl, &nproc_rl);

    /* Close every non-stdio inherited fd (keeps stdin/stdout/stderr pipes on
     * fds 0/1/2 intact while ensuring zero pre-opened network sockets or
     * asset fds leak into the sandboxed child). */
    for (int fd = 3; fd < 1024; fd++)
        close(fd);

    /* Build argv for exec: preserve caller argv[0], execute resolved path. */
    int nargs = argc - cfg.cmd_index;
    char **new_argv = calloc((size_t)nargs + 1, sizeof(char *));
    if (!new_argv) {
        fprintf(stderr, "rr-sandbox: out of memory\n");
        return 127;
    }
    for (int i = 0; i < nargs; i++)
        new_argv[i] = argv[cfg.cmd_index + i];
    new_argv[nargs] = NULL;
    execv(cfg.target_abs, new_argv);
    fprintf(stderr, "rr-sandbox: execv(%s) failed errno=%d (%s)\n",
            cfg.target_abs, errno, strerror(errno));
    return 127;
}
