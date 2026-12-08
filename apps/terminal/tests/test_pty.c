#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/wait.h>
#include "pty.h"

static long now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000L;
}

/* Read from the master until EOF/error or limit_ms elapses (or until `stop` appears when non-NULL). */
static int slurp(int fd, char *buf, int cap, int limit_ms, const char *stop)
{
    int n = 0;
    long end = now_ms() + limit_ms;
    while (n < cap - 1 && now_ms() < end) {
        struct pollfd p = { fd, POLLIN, 0 };
        if (poll(&p, 1, 50) <= 0) continue;
        int r = (int)read(fd, buf + n, cap - 1 - n);
        if (r <= 0) break;
        n += r;
        buf[n] = 0;
        if (stop && strstr(buf, stop)) break;
    }
    buf[n] = 0;
    return n;
}

static int gone(pid_t p, int limit_ms)
{
    long end = now_ms() + limit_ms;
    while (now_ms() < end) {
        if (kill(p, 0) < 0 && errno == ESRCH) return 1;
        usleep(10000);
    }
    return 0;
}

static int spawn_sh(const char *script, int cols, int rows, pid_t *pid)
{
    char *argv[] = { "/bin/sh", "-c", (char *)script, NULL };
    int fd = pty_spawn(argv, cols, rows, pid);
    assert(fd >= 0);
    return fd;
}

int main(void)
{
    char buf[256];
    pid_t pid;
    int fd;

    fd = spawn_sh("echo hi", 80, 24, &pid);
    slurp(fd, buf, sizeof buf, 2000, NULL);
    assert(strstr(buf, "hi"));
    pty_kill_tree(pid, 1000);
    close(fd);

    fd = spawn_sh("sleep 100 & echo $! ; wait", 80, 24, &pid);
    slurp(fd, buf, sizeof buf, 2000, "\n");
    pid_t bg = (pid_t)atoi(buf);
    assert(bg > 1 && kill(bg, 0) == 0);
    pty_kill_tree(pid, 1000);
    assert(gone(bg, 1500));
    close(fd);

    fd = spawn_sh("trap '' HUP; sleep 100", 80, 24, &pid);
    usleep(200000);
    long t0 = now_ms();
    int st = pty_kill_tree(pid, 1000);
    assert(now_ms() - t0 < 1500);
    assert(st != -1 && gone(pid, 100));
    close(fd);

    fd = spawn_sh("stty size", 53, 21, &pid);
    slurp(fd, buf, sizeof buf, 2000, "\n");
    assert(strstr(buf, "21 53"));
    pty_kill_tree(pid, 1000);
    close(fd);

    /* the app ignores SIGPIPE and may block signals: the shell must start with defaults */
    signal(SIGPIPE, SIG_IGN);
    sigset_t blk;
    sigemptyset(&blk);
    sigaddset(&blk, SIGINT);
    sigprocmask(SIG_BLOCK, &blk, NULL);
    fd = spawn_sh("grep -E 'SigBlk|SigIgn' /proc/self/status", 80, 24, &pid);
    slurp(fd, buf, sizeof buf, 2000, "SigIgn");
    slurp(fd, buf + strlen(buf), sizeof buf - strlen(buf), 500, "\n");
    char *ig = strstr(buf, "SigIgn:"), *bl = strstr(buf, "SigBlk:");
    assert(ig && bl);
    assert(!(strtoull(ig + 7, NULL, 16) & (1ULL << (SIGPIPE - 1))));
    assert(strtoull(bl + 7, NULL, 16) == 0);
    pty_kill_tree(pid, 1000);
    close(fd);
    sigprocmask(SIG_UNBLOCK, &blk, NULL);
    signal(SIGPIPE, SIG_DFL);

    assert(pty_kill_tree(0, 100) == -1 && pty_kill_tree(1, 100) == -1);

    puts("test_pty: PASS");
    return 0;
}
