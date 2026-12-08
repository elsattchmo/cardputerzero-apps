/* Tests for desktop.c and proc.c's mem_ok/kill_tree: run with `make test`. */
#define _DEFAULT_SOURCE
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "../desktop.h"
#include "../proc.h"

static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __func__, __LINE__, #c); fails++; } } while (0)

static const char *BEAMHOUND = "[Desktop Entry]\nName=Beamhound\nExec=/usr/share/APPLaunch/bin/beamhound\n"
                               "Terminal=false\nIcon=share/images/beamhound.png\nType=Application\n";

static void test_parse_basic(void) {
    struct app_entry e;
    CHECK(desktop_parse(BEAMHOUND, "beamhound", &e) == 0);
    CHECK(!strcmp(e.id, "beamhound"));
    CHECK(!strcmp(e.name, "Beamhound"));
    CHECK(!strcmp(e.exec, "/usr/share/APPLaunch/bin/beamhound"));
    /* other groups and localized names don't count; CRLF is fine */
    CHECK(desktop_parse("[Desktop Entry]\r\nName[de]=X\r\nName=Vim\r\nExec=vim\r\n[Desktop Action n]\r\nName=New\r\n"
                        "Exec=other\r\n", "vim", &e) == 0);
    CHECK(!strcmp(e.name, "Vim") && !strcmp(e.exec, "vim"));
    CHECK(desktop_parse("[Desktop Entry]\nName=A\nExec=a\nType=Link\n", "a", &e) == -1);
    CHECK(desktop_parse(BEAMHOUND, "cydscreen", &e) == 0 && !strcmp(e.id, "cydscreen"));   /* listed: the menu opens it */
}

static void test_parse_skips_terminal(void) {
    struct app_entry e;
    CHECK(desktop_parse("[Desktop Entry]\nName=Top\nExec=top\nTerminal=true\nType=Application\n", "top", &e) == -1);
}

static void test_parse_skips_nodisplay(void) {
    struct app_entry e;
    CHECK(desktop_parse("[Desktop Entry]\nName=A\nExec=a\nNoDisplay=true\n", "a", &e) == -1);
    CHECK(desktop_parse("[Desktop Entry]\nName=A\nExec=a\nHidden=true\n", "a", &e) == -1);
    CHECK(desktop_parse("[Desktop Entry]\nName=A\nExec=a\nNoDisplay=false\n", "a", &e) == 0);
}

static void test_parse_field_codes(void) {
    struct app_entry e;
    CHECK(desktop_parse("[Desktop Entry]\nName=Ed\nExec=/bin/ed %F --x %u 100%%\n", "ed", &e) == 0);
    CHECK(!strcmp(e.exec, "/bin/ed --x 100%"));
    char buf[256], *argv[8];
    snprintf(buf, sizeof buf, "/bin/sh -c \"echo a b\" last");
    CHECK(desktop_argv(buf, argv, 8) == 4);
    CHECK(!strcmp(argv[0], "/bin/sh") && !strcmp(argv[2], "echo a b") && !strcmp(argv[3], "last") && !argv[4]);
    snprintf(buf, sizeof buf, "a b c");
    CHECK(desktop_argv(buf, argv, 3) == -1); /* room for 2 words + NULL only */
}

static void test_parse_no_exec(void) {
    struct app_entry e;
    CHECK(desktop_parse("[Desktop Entry]\nName=A\nType=Application\n", "a", &e) == -1);
    CHECK(desktop_parse("[Desktop Entry]\nName=A\nExec=%f\n", "a", &e) == -1); /* nothing left to run */
}

static void put(const char *dir, const char *name, const char *text) {
    char p[512];
    snprintf(p, sizeof p, "%s/%s", dir, name);
    FILE *f = fopen(p, "w");
    fputs(text, f);
    fclose(f);
}

static void test_load_sorted_and_filtered(void) {
    char dir[] = "/tmp/test_desktop.XXXXXX";
    CHECK(mkdtemp(dir) != NULL);
    put(dir, "beamhound.desktop", BEAMHOUND);
    put(dir, "zed.desktop", "[Desktop Entry]\nName=alpha\nExec=zed\nType=Application\n");
    put(dir, "cydscreen.desktop", "[Desktop Entry]\nName=CYD Screen\nExec=cydscreen-app\nType=Application\n");
    put(dir, "vim.desktop.temple", "[Desktop Entry]\nName=Vim\nExec=vim\nType=Application\n");
    struct app_entry e[8];
    int n = desktop_load(dir, e, 8);
    CHECK(n == 3);
    if (n == 3) CHECK(!strcmp(e[0].id, "zed") && !strcmp(e[1].id, "beamhound") && !strcmp(e[2].id, "cydscreen"));
    CHECK(desktop_load(dir, e, 1) == 1);
    CHECK(desktop_load("/nonexistent-dir", e, 8) == -1);
    char cmd[600];
    snprintf(cmd, sizeof cmd, "rm -rf %s", dir);
    CHECK(system(cmd) == 0);
}

static void test_load_all_union(void) {
    char dir[] = "/tmp/test_desktop.XXXXXX", extra[] = "/tmp/test_desktop.XXXXXX", cmd[600];
    CHECK(mkdtemp(dir) != NULL && mkdtemp(extra) != NULL);
    put(dir, "calc.desktop", "[Desktop Entry]\nName=Calc\nExec=sh\nType=Application\n");
    put(extra, "calc.desktop", "[Desktop Entry]\nName=Other\nExec=sh\nType=Application\n"); /* dir's id wins */
    put(extra, "store.desktop", "[Desktop Entry]\nName=Store\nExec=/bin/sh\nType=Application\n");
    put(extra, "rel.desktop", "[Desktop Entry]\nName=Rel\nExec=bin/sh\nType=Application\n"); /* from the root "/" */
    put(extra, "gone.desktop", "[Desktop Entry]\nName=Gone\nExec=/nonexistent/prog\nType=Application\n");
    put(extra, "gone2.desktop", "[Desktop Entry]\nName=Gone2\nExec=nonexistent-prog-xyz\nType=Application\n");
    put(extra, "py.desktop", "[Desktop Entry]\nName=Py\nExec=/bin/sh -c true\nType=Application\n"); /* arguments */
    struct app_entry e[8];
    int n = desktop_load_all(dir, extra, "/", e, 8);
    CHECK(n == 4);
    if (n == 4) CHECK(!strcmp(e[0].id, "calc") && !strcmp(e[0].name, "Calc") && !strcmp(e[1].id, "py") &&
                      !strcmp(e[2].id, "rel") && !strcmp(e[3].id, "store"));
    CHECK(desktop_load_all("/nonexistent-dir", extra, "/", e, 8) == 4); /* no first dir: ours alone */
    CHECK(desktop_load_all(dir, "/nonexistent-dir", "/", e, 8) == 1);
    snprintf(cmd, sizeof cmd, "rm -rf %s %s", dir, extra);
    CHECK(system(cmd) == 0);
}

static void test_mem_floor_boundary(void) {
    CHECK(mem_ok(81920));
    CHECK(!mem_ok(81919));
    CHECK(!mem_ok(-1));
    CHECK(mem_available_kb() > 0);
}

static void test_mem_msg(void) {
    char m[96];
    mem_msg(m, sizeof m, "Beamhound");
    CHECK(!strcmp(m, "Not enough memory: close Beamhound first"));
    mem_msg(m, sizeof m, "");
    CHECK(!strcmp(m, "Not enough memory: close an app first"));
    mem_msg(m, sizeof m, NULL);
    CHECK(!strcmp(m, "Not enough memory: close an app first"));
}

static int alive(pid_t p) {
    char path[64], s[256];
    snprintf(path, sizeof path, "/proc/%d/stat", (int)p);
    FILE *f = fopen(path, "r");
    if (!f) return 0;
    int ok = fgets(s, sizeof s, f) != NULL;
    fclose(f);
    char *r = strrchr(s, ')');
    return ok && r && r[2] != 'Z';
}

/* a child that ignores SIGTERM and a grandchild that doesn't: both gone, the child reaped */
static void test_kill_tree(void) {
    int fd[2];
    CHECK(pipe(fd) == 0);
    pid_t c = fork();
    if (c == 0) {
        signal(SIGTERM, SIG_IGN);
        pid_t g = fork();
        if (g == 0) {
            signal(SIGTERM, SIG_DFL);
            execlp("sleep", "sleep", "30", (char *)NULL);
            _exit(127);
        }
        if (write(fd[1], &g, sizeof g) != sizeof g) _exit(1);
        for (;;) pause();
    }
    pid_t g = 0;
    CHECK(read(fd[0], &g, sizeof g) == sizeof g);
    nanosleep(&(struct timespec){0, 100000000L}, NULL);
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    kill_tree(c, 300);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    long ms = (t1.tv_sec - t0.tv_sec) * 1000 + (t1.tv_nsec - t0.tv_nsec) / 1000000;
    CHECK(ms >= 250 && ms < 2000);
    CHECK(waitpid(c, NULL, WNOHANG) == -1); /* already reaped */
    nanosleep(&(struct timespec){0, 100000000L}, NULL);
    CHECK(!alive(g));
    close(fd[0]);
    close(fd[1]);
}

int main(void) {
    test_parse_basic();
    test_parse_skips_terminal();
    test_parse_skips_nodisplay();
    test_parse_field_codes();
    test_parse_no_exec();
    test_load_sorted_and_filtered();
    test_load_all_union();
    test_mem_floor_boundary();
    test_mem_msg();
    test_kill_tree();
    printf(fails ? "%d FAILED\n" : "all PASS\n", fails);
    return fails != 0;
}
