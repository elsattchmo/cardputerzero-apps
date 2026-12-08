#ifndef PTY_H
#define PTY_H
#include <sys/types.h>

/* forkpty; child: setenv TERM=xterm, COLORTERM unset, chdir $HOME, exec argv (argv NULL = $SHELL or /bin/bash, "-l").
 * Returns master fd (O_NONBLOCK, CLOEXEC) or -1; *pid = child pid. */
int pty_spawn(char *const argv[], int cols, int rows, pid_t *pid);
int pty_resize(int fd, int cols, int rows);
/* SIGHUP to -pid, wait up to grace_ms, then SIGKILL -pid; reap. Returns the child's wait status or -1. */
int pty_kill_tree(pid_t pid, int grace_ms);

#endif
