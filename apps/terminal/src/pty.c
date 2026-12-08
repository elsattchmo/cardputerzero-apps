#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pty.h>
#include <signal.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include "pty.h"

int pty_spawn(char *const argv[], int cols, int rows, pid_t *pid)
{
    struct winsize ws = { .ws_row = (unsigned short)rows, .ws_col = (unsigned short)cols };
    int fd;
    pid_t p = forkpty(&fd, NULL, NULL, &ws);
    if (p < 0) return -1;
    if (p == 0) {
        /* ignored dispositions and the mask survive exec: give the shell the defaults */
        static const int sigs[] = { SIGPIPE, SIGINT, SIGQUIT, SIGTERM, SIGHUP, SIGCHLD };
        for (size_t i = 0; i < sizeof sigs / sizeof *sigs; i++) signal(sigs[i], SIG_DFL);
        sigset_t none;
        sigemptyset(&none);
        sigprocmask(SIG_SETMASK, &none, NULL);
        setenv("TERM", "xterm", 1);
        unsetenv("COLORTERM");
        const char *home = getenv("HOME");
        if (home && chdir(home) < 0) { /* stay in cwd */ }
        if (argv) execvp(argv[0], argv);
        else {
            const char *sh = getenv("SHELL");
            if (!sh || !*sh) sh = "/bin/bash";
            execl(sh, sh, "-l", (char *)NULL);
        }
        _exit(127);
    }
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    *pid = p;
    return fd;
}

int pty_resize(int fd, int cols, int rows)
{
    struct winsize ws = { .ws_row = (unsigned short)rows, .ws_col = (unsigned short)cols };
    return ioctl(fd, TIOCSWINSZ, &ws);
}

/* Poll until the child is reaped and the group is empty, or ms elapse. Returns 1 when done; *st holds the status. */
static int wait_group(pid_t pid, int ms, int *st, int *reaped)
{
    for (int t = 0; t <= ms; t += 10) {
        if (!*reaped) {
            pid_t r = waitpid(pid, st, WNOHANG);
            if (r == pid || (r < 0 && errno == ECHILD)) *reaped = 1;
        }
        if (*reaped && kill(-pid, 0) < 0 && errno == ESRCH) return 1;
        usleep(10000);
    }
    return 0;
}

int pty_kill_tree(pid_t pid, int grace_ms)
{
    if (pid <= 1) return -1;
    int st = 0, reaped = 0;
    kill(-pid, SIGHUP);
    if (!wait_group(pid, grace_ms, &st, &reaped)) {
        kill(-pid, SIGKILL);
        wait_group(pid, 500, &st, &reaped);
    }
    return reaped ? st : -1;
}
