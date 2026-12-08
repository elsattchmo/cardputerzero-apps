/* The Cardputer's Alignment view (align.c): jbweb's reply parsing, the bar, and the keys against a fake jbweb socket. */
#define _GNU_SOURCE
#include "../src/screen/app.h"
#include "../src/common/power.h"
#include "../../linkprobe/src/platform/plat.h"

#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

static char root[64], sock[128], got[128], state[128];

static void test_parse(void)
{
    align_t al;
    memset(&al, 0, sizeof al);
    CHECK(align_parse("OK on -634 28 26 -612 -598 registered 1", &al) == 0);
    CHECK(al.known && al.on && al.rx10 == -634 && al.snrv == 28 && al.snrh == 26 && al.peak10 == -612 && al.best10 == -598);
    CHECK(al.beep == 1 && !strcmp(al.state, "registered"));
    CHECK(align_parse("OK on - - - - - no_answer 0", &al) == 0);
    CHECK(al.rx10 == AL_NONE && al.snrv == AL_NONE && al.peak10 == AL_NONE && !strcmp(al.state, "no answer") && al.beep == 0);
    CHECK(align_parse("OK off - - - - - - 0", &al) == 0 && !al.on);
    static const char *const bad[] = {"OK", "OK -", "ERR links off", "OK on -634 28 26 -612 -598 registered 2",
                                      "OK maybe - - - - - - 0", "OK on x - - - - - 0", "OK on - - - - - - 0 extra",
                                      "OK on 99999 - - - - - 0", NULL};
    for (int i = 0; bad[i]; i++) {
        al.known = 1;
        CHECK(align_parse(bad[i], &al) == -1 && !al.known);
    }
}

static void test_bar(void)
{
    CHECK(align_bar(AL_NONE) == 0);
    CHECK(align_bar(-950) == 0 && align_bar(-1200) == 0);
    CHECK(align_bar(-450) == 100 && align_bar(-300) == 100);
    CHECK(align_bar(-700) == 50);
}

/* jbweb's ctl socket: "align ..." answered from the state file's line (start/stop/beep change it), the rest "OK" */
static void put_state(const char *line)
{
    FILE *f = fopen(state, "w");
    if (f) { fputs(line, f); fclose(f); }
}

static pid_t fake_web(void)
{
    int ls = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%.100s", sock);
    unlink(sock);
    CHECK(ls >= 0 && !bind(ls, (struct sockaddr *)&sa, sizeof sa) && !listen(ls, 8));
    pid_t pid = fork();
    if (pid == 0) {
        for (;;) {
            int c = accept(ls, NULL, NULL);
            char b[256] = "", r[160] = "OK";
            if (c < 0) _exit(1);
            if (read(c, b, sizeof b - 1) > 0) {
                FILE *f = fopen(got, "a");
                if (f) { fputs(b, f); fclose(f); }
                if (!strncmp(b, "align start", 11)) put_state("OK on -634 28 26 -612 -598 registered 0");
                if (!strncmp(b, "align stop", 10)) put_state("OK off -634 28 26 -612 -598 - 0");
                if (!strncmp(b, "align beep 1", 12)) put_state("OK on -634 28 26 -612 -598 registered 1");
                if (!strncmp(b, "align ", 6)) {
                    f = fopen(state, "r");
                    if (f) { if (!fgets(r, sizeof r, f)) strcpy(r, "OK"); fclose(f); }
                }
                strcat(r, "\n");
                if (write(c, r, strlen(r)) < 0) _exit(1);
            }
            close(c);
        }
    }
    close(ls);
    return pid;
}

static int got_has(const char *needle)
{
    char b[4096] = "";
    FILE *f = fopen(got, "r");
    if (!f) return 0;
    b[fread(b, 1, sizeof b - 1, f)] = 0;
    fclose(f);
    return strstr(b, needle) != NULL;
}

static void stop(pid_t pid)
{
    kill(pid, SIGKILL);
    waitpid(pid, NULL, 0);
}

static void test_view_keys(void)
{
    static app_t a;
    unlink(got);
    put_state("OK off - - - - - - 0");
    pid_t pid = fake_web();
    CHECK(app_init(&a, NULL, 1, 5000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    app_tick(&a, 5001);
    CHECK(got_has("align status\n") && a.align.known && !a.align.on && !a.align.screen);   /* idle: nothing opens */
    app_key(&a, KEY_CHAR, 'a');   /* A: the view, and a start since nothing runs */
    CHECK(a.align.screen && got_has("align watch\n") && got_has("align start\n"));
    CHECK(a.align.on && a.align.rx10 == -634 && a.align.snrv == 28);
    ui_draw(&a);
    unlink(got);
    app_tick(&a, 5001.3);   /* the view polls 5 a second, as "watch" */
    CHECK(got_has("align watch\n"));
    app_key(&a, KEY_CHAR, 'b');
    CHECK(got_has("align beep 1\n") && a.align.beep == 1);
    app_key(&a, KEY_CHAR, '2');   /* the view takes every key: no tab change */
    CHECK(a.tab == TAB_STATUS && a.align.screen);
    app_key(&a, KEY_OK, 0);
    CHECK(got_has("align stop\n") && !a.align.on);
    ui_draw(&a);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.align.screen);
    /* started from the web page: the view opens here by itself */
    put_state("OK on -701 12 - -690 -690 registered 0");
    app_tick(&a, 5003);
    CHECK(a.align.screen && a.align.on && a.align.rx10 == -701 && a.align.snrh == AL_NONE);
    ui_draw(&a);
    app_key(&a, KEY_BACK, 0);
    app_tick(&a, 5004.5);   /* still on, but closed by the user: it stays closed */
    CHECK(!a.align.screen);
    stop(pid);
    app_shutdown(&a);
}

static void test_old_jbweb(void)
{
    static app_t a;
    unlink(got);
    put_state("OK");   /* an older jbweb (or Links off): the bare OK */
    pid_t pid = fake_web();
    CHECK(app_init(&a, NULL, 1, 6000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    app_tick(&a, 6001);
    CHECK(!a.align.known && !a.align.screen);
    app_key(&a, KEY_CHAR, 'a');
    CHECK(a.align.screen && !a.align.known && !got_has("align start\n"));   /* nothing to start */
    ui_draw(&a);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.align.screen);
    stop(pid);
    unlink(sock);
    app_key(&a, KEY_CHAR, 'a');   /* jbweb gone: the view says so */
    CHECK(a.align.screen && !a.align.known && a.align.why[0]);
    ui_draw(&a);
    app_shutdown(&a);
}

int main(void)
{
    snprintf(root, sizeof root, "/tmp/jb-align-XXXXXX");
    if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    char cmd[256];
    snprintf(cmd, sizeof cmd, "mkdir -p %s/sys/class/backlight/backlight", root);
    if (system(cmd)) return 1;
    snprintf(cmd, sizeof cmd, "%s%s", root, POWER_BACKLIGHT);
    FILE *f = fopen(cmd, "w");
    if (f) { fputs("100\n", f); fclose(f); }
    power_root = root;
    snprintf(sock, sizeof sock, "%s/web-ctl", root);
    snprintf(got, sizeof got, "%s/got", root);
    snprintf(state, sizeof state, "%s/state", root);
    test_parse();
    test_bar();
    test_view_keys();
    test_old_jbweb();
    snprintf(cmd, sizeof cmd, "rm -rf %s", root);
    if (system(cmd)) return 1;
    printf(failures ? "%d failures\n" : "all align tests passed\n", failures);
    return failures != 0;
}
