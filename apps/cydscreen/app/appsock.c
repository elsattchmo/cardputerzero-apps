#define _DEFAULT_SOURCE
#include "appsock.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static long now_ms_(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000;
}

/* 1 when fd is ready, 0 on timeout or error; a signal (the app has handlers) only restarts the wait */
static int wait_fd(int fd, short ev, long end) {
    for (;;) {
        long left = end - now_ms_();
        struct pollfd p = {fd, ev, 0};
        if (left <= 0)
            return 0;
        int r = poll(&p, 1, (int)left);
        if (r > 0)
            return 1;
        if (r == 0 || errno != EINTR)
            return 0;
    }
}

static int fail(char *reply, size_t n, const char *why, int fd) {
    if (fd >= 0)
        close(fd);
    if (n)
        snprintf(reply, n, "%s", why);
    return -1;
}

int appsock_ask(const char *json_line, char *reply, size_t n, int timeout_ms) {
    if (!n)
        return -1;
    reply[0] = 0;
    const char *path = getenv("CYDSCREEN_SOCK");
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof sa);
    sa.sun_family = AF_UNIX;
    if (snprintf(sa.sun_path, sizeof sa.sun_path, "%s", path && *path ? path : "/run/cydscreen/app.sock") >=
        (int)sizeof sa.sun_path)
        return fail(reply, n, "socket path too long", -1);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0)
        return fail(reply, n, "no socket", -1);
    if (connect(fd, (struct sockaddr *)&sa, sizeof sa) < 0) /* a Unix socket connects at once or not at all */
        return fail(reply, n, errno == ENOENT ? "service not running" : errno == EACCES ? "no access (group cydnet)"
                                                                                       : "service not answering", fd);
    long end = now_ms_() + timeout_ms;
    char out[4200];
    int len = snprintf(out, sizeof out, "%s\n", json_line);
    if (len <= 0 || len >= (int)sizeof out)
        return fail(reply, n, "request too long", fd);
    for (int off = 0; off < len;) {
        if (!wait_fd(fd, POLLOUT, end))
            return fail(reply, n, "timeout", fd);
        ssize_t w = send(fd, out + off, (size_t)(len - off), MSG_NOSIGNAL);
        if (w < 0 && errno != EAGAIN && errno != EINTR)
            return fail(reply, n, "service closed the socket", fd);
        if (w > 0)
            off += (int)w;
    }
    size_t got = 0;
    for (;;) {
        if (!wait_fd(fd, POLLIN, end))
            return fail(reply, n, "timeout", fd);
        ssize_t r = recv(fd, reply + got, n - 1 - got, 0);
        if (r == 0)
            return fail(reply, n, "service closed the socket", fd);
        if (r < 0) {
            if (errno != EAGAIN && errno != EINTR)
                return fail(reply, n, "service closed the socket", fd);
            continue;
        }
        char *nl = memchr(reply + got, '\n', (size_t)r);
        got += (size_t)r;
        if (nl) {
            *nl = 0;
            close(fd);
            return 0;
        }
        if (got >= n - 1)
            return fail(reply, n, "reply too long", fd);
    }
}
