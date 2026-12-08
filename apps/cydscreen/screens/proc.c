/* The memory floor and closing an app with everything it started. */
#define _DEFAULT_SOURCE
#include "proc.h"
#include <unistd.h>

#include <dirent.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>

bool mem_ok(long mem_available_kb) { return mem_available_kb >= MEM_FLOOR_KB; }

void mem_msg(char *out, size_t n, const char *cp0_app) {
    snprintf(out, n, "Not enough memory: close %s first", cp0_app && *cp0_app ? cp0_app : "an app");
}

long mem_available_kb(void) {
    FILE *f = fopen("/proc/meminfo", "r");
    char line[128];
    long kb = -1;
    while (f && fgets(line, sizeof line, f))
        if (sscanf(line, "MemAvailable: %ld", &kb) == 1)
            break;
    if (f)
        fclose(f);
    return kb;
}

/* pid's parent and state from /proc/<pid>/stat: 0, or -1 if it is gone */
static int stat_of(pid_t pid, pid_t *ppid, char *state) {
    char path[64], s[512];
    snprintf(path, sizeof path, "/proc/%d/stat", (int)pid);
    FILE *f = fopen(path, "r");
    if (!f)
        return -1;
    int ok = fgets(s, sizeof s, f) != NULL;
    fclose(f);
    char *r = ok ? strrchr(s, ')') : NULL; /* the name in () may hold spaces and ) */
    int pp;
    if (!r || sscanf(r + 1, " %c %d", state, &pp) != 2)
        return -1;
    *ppid = pp;
    return 0;
}

static int alive(pid_t pid) {
    pid_t pp;
    char st;
    return !stat_of(pid, &pp, &st) && st != 'Z';
}

#define MAXP 4096 /* shortcut: up to 4096 processes scanned and 256 in the tree, upgrade if an app ever starts more */

/* root and its descendants (by the parents in /proc/<pid>/stat, so any thread's children): their count */
static int tree(pid_t root, pid_t *out, int max) {
    static pid_t pid[MAXP], par[MAXP];
    int np = 0, n = 0;
    DIR *d = opendir("/proc");
    struct dirent *e;
    while (d && np < MAXP && (e = readdir(d))) {
        char st;
        pid_t p = (pid_t)atoi(e->d_name);
        if (p > 0 && !stat_of(p, &par[np], &st) && st != 'Z')
            pid[np++] = p;
    }
    if (d)
        closedir(d);
    if (alive(root))
        out[n++] = root;
    for (int i = 0; i < n; i++) /* out grows while it is walked: breadth first */
        for (int j = 0; j < np && n < max; j++)
            if (par[j] == out[i])
                out[n++] = pid[j];
    return n;
}

static long now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000;
}

void kill_tree(pid_t root, int grace_ms) {
    pid_t ps[256];
    int n = tree(root, ps, 256), reaped = 0;
    for (int i = 0; i < n; i++) {
        kill(ps[i], SIGTERM);
        kill(ps[i], SIGCONT); /* a frozen app (the CYD lost) acts on SIGTERM only once it runs */
    }
    for (long end = now_ms() + grace_ms; now_ms() < end;) {
        reaped |= waitpid(root, NULL, WNOHANG) == root;
        int left = 0;
        for (int i = 0; i < n; i++)
            left += alive(ps[i]);
        if (reaped && !left)
            return;
        nanosleep(&(struct timespec){0, 50000000L}, NULL);
    }
    pid_t more[256]; /* whatever root started since: walked before root dies and its children move away */
    int m = tree(root, more, 256);
    for (int i = 0; i < n; i++)
        if (alive(ps[i]))
            kill(ps[i], SIGKILL);
    for (int i = 0; i < m; i++)
        kill(more[i], SIGKILL);
    if (!reaped)
        waitpid(root, NULL, 0);
}

/* everything under us (the app, its helpers adopted as a subreaper): one SIGTERM pass, one shared grace, then SIGKILL */
void kill_children(int grace_ms) {
    pid_t ps[256];
    int n = tree(getpid(), ps, 256); /* ps[0] is us */
    for (int i = 1; i < n; i++) {
        kill(ps[i], SIGTERM);
        kill(ps[i], SIGCONT);
    }
    for (long end = now_ms() + grace_ms; now_ms() < end;) {
        while (waitpid(-1, NULL, WNOHANG) > 0)
            ;
        int left = 0;
        for (int i = 1; i < n; i++)
            left += alive(ps[i]);
        if (!left)
            return;
        nanosleep(&(struct timespec){0, 50000000L}, NULL);
    }
    pid_t more[256];
    int m = tree(getpid(), more, 256);
    for (int i = 1; i < m; i++)
        kill(more[i], SIGKILL);
    /* bounded: a child stuck in the kernel is left to the main loop's reaping */
    for (long end = now_ms() + 500; now_ms() < end;) {
        while (waitpid(-1, NULL, WNOHANG) > 0)
            ;
        if (waitpid(-1, NULL, WNOHANG) < 0) /* ECHILD: none left */
            break;
        nanosleep(&(struct timespec){0, 20000000L}, NULL);
    }
}
