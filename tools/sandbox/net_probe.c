/*
 * net_probe.c — static network-egress sandbox probe (tools/sandbox).
 *
 * Build: gcc -static -O2 -Wall -Wextra -Werror -o build/net_probe net_probe.c
 * Usage: net_probe probe [loopback_port]
 *
 * Prints one JSON line:
 *   {
 *     "op": "net_probe",
 *     "pid": ..., "getpid_errno": 0,
 *     "inherited_open_fds": N,            // open fds in [3, 20] at startup
 *     "af_inet":  {"fd": ..., "errno": ..., "errno_name": "..."},
 *     "af_inet6": {...},
 *     "af_unix":  {...},
 *     "connect":  {"port": ..., "ok": bool, "errno": ..., "errno_name": "...",
 *                  "recv_bytes": N, "response_ok": bool}
 *   }
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

static const char *errno_name(int e)
{
    switch (e) {
    case 0: return "OK";
    case EPERM: return "EPERM";
    case EACCES: return "EACCES";
    case EAFNOSUPPORT: return "EAFNOSUPPORT";
    case ECONNREFUSED: return "ECONNREFUSED";
    case ENETUNREACH: return "ENETUNREACH";
    case EINVAL: return "EINVAL";
    case EBADF: return "EBADF";
    default: return "OTHER";
    }
}

int main(int argc, char **argv)
{
    int port = 0;
    if (argc >= 3)
        port = atoi(argv[2]);
    if (argc >= 2 && strcmp(argv[1], "probe") != 0) {
        fprintf(stderr, "usage: net_probe probe [loopback_port]\n");
        return 2;
    }

    int inherited_open = 0;
    for (int fd = 3; fd <= 20; fd++) {
        if (fcntl(fd, F_GETFD) != -1)
            inherited_open++;
    }

    errno = 0;
    long pid_ret = syscall(SYS_getpid);
    int pid_err = (pid_ret < 0) ? errno : 0;

    errno = 0;
    int fd4 = socket(AF_INET, SOCK_STREAM, 0);
    int e4 = (fd4 < 0) ? errno : 0;
    if (fd4 >= 0)
        close(fd4);

    errno = 0;
    int fd6 = socket(AF_INET6, SOCK_STREAM, 0);
    int e6 = (fd6 < 0) ? errno : 0;
    if (fd6 >= 0)
        close(fd6);

    errno = 0;
    int fdu = socket(AF_UNIX, SOCK_STREAM, 0);
    int eu = (fdu < 0) ? errno : 0;
    if (fdu >= 0)
        close(fdu);

    bool conn_ok = false;
    int ce = 0;
    ssize_t recv_n = 0;
    bool response_ok = false;
    if (port > 0) {
        errno = 0;
        int cfd = socket(AF_INET, SOCK_STREAM, 0);
        if (cfd < 0) {
            ce = errno;
        } else {
            struct sockaddr_in sa;
            memset(&sa, 0, sizeof(sa));
            sa.sin_family = AF_INET;
            sa.sin_port = htons((uint16_t)port);
            sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
            errno = 0;
            if (connect(cfd, (struct sockaddr *)&sa, sizeof(sa)) == 0) {
                conn_ok = true;
                const char *req =
                    "GET /ping HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n";
                ssize_t w = send(cfd, req, strlen(req), 0);
                (void)w;
                char resp[256];
                memset(resp, 0, sizeof(resp));
                errno = 0;
                recv_n = recv(cfd, resp, sizeof(resp) - 1, 0);
                if (recv_n < 0)
                    recv_n = 0;
                if (strstr(resp, "200 OK") != NULL)
                    response_ok = true;
            } else {
                ce = errno;
            }
            close(cfd);
        }
    }

    printf("{\"op\":\"net_probe\",\"pid\":%ld,\"getpid_errno\":%d,"
           "\"inherited_open_fds\":%d,"
           "\"af_inet\":{\"fd\":%d,\"errno\":%d,\"errno_name\":\"%s\"},"
           "\"af_inet6\":{\"fd\":%d,\"errno\":%d,\"errno_name\":\"%s\"},"
           "\"af_unix\":{\"fd\":%d,\"errno\":%d,\"errno_name\":\"%s\"},"
           "\"connect\":{\"port\":%d,\"ok\":%s,\"errno\":%d,"
           "\"errno_name\":\"%s\",\"recv_bytes\":%zd,"
           "\"response_ok\":%s}}\n",
           pid_ret, pid_err, inherited_open,
           fd4, e4, errno_name(e4),
           fd6, e6, errno_name(e6),
           fdu, eu, errno_name(eu),
           port, conn_ok ? "true" : "false", ce, errno_name(ce),
           recv_n, response_ok ? "true" : "false");
    return 0;
}
