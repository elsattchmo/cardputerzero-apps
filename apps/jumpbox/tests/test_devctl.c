/* Device controls: the screen PIN in jumpboxd (pin.c: hash file, admin rules, the wrong-try delay), the lock screen
 * (PIN entry, the delay, H allowed, every other key held, idle lock, locked at start), low-power mode from jbweb's
 * socket, and the power source shown in the status strip. The daemon is the demo's in-process dry-run jbd. */
#define _GNU_SOURCE
#include "../src/screen/app.h"
#include "../src/common/power.h"
#include "../src/daemon/pin.h"
#include "../../linkprobe/src/platform/plat.h"
#include "ui/gfx.h"
#include "ui/tabs.h"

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

static char root[64];

static void put(const char *rel, const char *v)
{
    char p[256], cmd[400];
    snprintf(p, sizeof p, "%s%s", root, rel);
    snprintf(cmd, sizeof cmd, "mkdir -p \"$(dirname '%s')\"", p);
    if (system(cmd)) exit(1);
    FILE *f = fopen(p, "w");
    if (!f) { perror(p); exit(1); }
    fputs(v, f);
    fclose(f);
}

static void test_sha256(void)
{
    unsigned char d[32];
    char h[65];
    sha256("abc", 3, d);
    for (int i = 0; i < 32; i++) snprintf(h + 2 * i, 3, "%02x", d[i]);
    CHECK(!strcmp(h, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"));
    const char *m = "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq";   /* 56 bytes: two padding blocks */
    sha256(m, strlen(m), d);
    for (int i = 0; i < 32; i++) snprintf(h + 2 * i, 3, "%02x", d[i]);
    CHECK(!strcmp(h, "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"));
}

static void test_pin_daemon(void)
{
    char dir[96], r[256], path[128], text[256] = "";
    pin_t p;
    snprintf(dir, sizeof dir, "%s/pinvar", root);
    mkdir(dir, 0700);
    pin_open(&p, dir);
    long long t = 1000;
    CHECK(!pin_command(&p, " status", 0, t, r, sizeof r) && !strcmp(r, "OK set=0 idle=5 wait=0"));
    CHECK(!pin_command(&p, " check 1234", 0, t, r, sizeof r));   /* no PIN: anything opens */
    CHECK(pin_command(&p, " set 12", 1, t, r, sizeof r) && strstr(r, "4 to 8 digits"));
    CHECK(pin_command(&p, " set 12a4", 1, t, r, sizeof r) && strstr(r, "4 to 8 digits"));
    CHECK(pin_command(&p, " set 123456789", 1, t, r, sizeof r));
    CHECK(!pin_command(&p, " set 4321", 0, t, r, sizeof r));   /* none yet: the screen may set the first one */
    CHECK(!pin_command(&p, " status", 0, t, r, sizeof r) && !strcmp(r, "OK set=1 idle=5 wait=0"));
    CHECK(!strstr(r, p.hash) && !strstr(r, p.salt));
    CHECK(pin_command(&p, " set 5555", 0, t, r, sizeof r) && strstr(r, "current PIN first"));   /* not admin */
    CHECK(!pin_command(&p, " set 4321 2468", 0, t, r, sizeof r));   /* the old one first */
    CHECK(!pin_command(&p, " set 13579", 1, t, r, sizeof r));       /* admin (jbweb after a fresh password) */
    /* the file: 0600, salted hash, no PIN in it; a fresh open reads it back */
    struct stat st;
    snprintf(path, sizeof path, "%s/pin", dir);
    CHECK(!stat(path, &st) && (st.st_mode & 0777) == 0600);
    FILE *f = fopen(path, "r");
    if (f) { if (!fgets(text, sizeof text, f)) text[0] = 0; fclose(f); }
    CHECK(strlen(text) == 2 + 32 + 1 + 64 + 1 && !strstr(text, "13579"));
    pin_t q;
    pin_open(&q, dir);
    CHECK(!strcmp(q.hash, p.hash) && !pin_command(&q, " check 13579", 0, t, r, sizeof r));
    /* 4 wrong: no delay; the 5th: 60 s; inside it even the right PIN waits; then one more wrong: 120 s */
    for (int i = 0; i < 4; i++) CHECK(pin_command(&p, " check 0000", 0, t, r, sizeof r) && strstr(r, "tries before a delay"));
    CHECK(pin_command(&p, " check 0000", 0, t, r, sizeof r) && strstr(r, "wait 60 s"));
    CHECK(pin_command(&p, " check 13579", 0, t + 30, r, sizeof r) && !strcmp(r, "ERR wait 30 s"));
    CHECK(!pin_command(&p, " status", 0, t + 30, r, sizeof r) && strstr(r, "wait=30"));
    CHECK(pin_command(&p, " check 0000", 0, t + 61, r, sizeof r) && strstr(r, "wait 120 s"));
    CHECK(pin_command(&p, " check 13579", 0, t + 182, r, sizeof r) == 0);   /* right: the delay resets */
    for (int i = 0; i < 4; i++) CHECK(pin_command(&p, " check 0000", 0, t + 200, r, sizeof r) && !strstr(r, "wait"));
    CHECK(!pin_command(&p, " check 13579", 0, t + 200, r, sizeof r));
    /* idle: admin only; clear: the old PIN, or admin (Forgot PIN from the web) */
    CHECK(pin_command(&p, " idle 10", 0, t + 300, r, sizeof r) && strstr(r, "web only"));
    CHECK(pin_command(&p, " idle 61", 1, t + 300, r, sizeof r));
    CHECK(!pin_command(&p, " idle 10", 1, t + 300, r, sizeof r) && p.idle_min == 10);
    CHECK(pin_command(&p, " clear", 0, t + 300, r, sizeof r) && strstr(r, "current PIN first"));
    CHECK(pin_command(&p, " clear 2468", 0, t + 300, r, sizeof r) && strstr(r, "wrong PIN"));
    CHECK(!pin_command(&p, " clear", 1, t + 300, r, sizeof r));
    CHECK(!pin_command(&p, " status", 0, t + 300, r, sizeof r) && !strcmp(r, "OK set=0 idle=10 wait=0"));
    CHECK(pin_command(&p, " bogus", 1, t + 300, r, sizeof r) && !strncmp(r, "ERR expected", 12));
}

/* a fake jbweb: "lowpower" answers lp_state, "lowpower on|off" sets it; every request appended to got */
static pid_t fake_web(const char *sock, const char *got)
{
    int ls = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", sock);
    unlink(sock);
    CHECK(ls >= 0 && !bind(ls, (struct sockaddr *)&sa, sizeof sa) && !listen(ls, 8));
    pid_t pid = fork();
    if (pid == 0) {
        int on = 1;
        for (;;) {
            int c = accept(ls, NULL, NULL);
            char b[256] = "", r[64] = "OK\n";
            if (c < 0) _exit(1);
            if (read(c, b, sizeof b - 1) > 0) {
                FILE *f = fopen(got, "a");
                if (f) { fputs(b, f); fclose(f); }
                if (!strcmp(b, "lowpower off\n")) on = 0;
                if (!strcmp(b, "lowpower on\n")) on = 1;
                if (!strncmp(b, "lowpower", 8)) snprintf(r, sizeof r, "OK %d\n", on);
                if (write(c, r, strlen(r)) < 0) _exit(1);
            }
            close(c);
        }
    }
    close(ls);
    return pid;
}

static int got_has(const char *got, const char *needle)
{
    char b[4096] = "";
    FILE *f = fopen(got, "r");
    if (!f) return 0;
    b[fread(b, 1, sizeof b - 1, f)] = 0;
    fclose(f);
    return strstr(b, needle) != NULL;
}

/* jumpboxd's own rules are test_pin_daemon's: here the first PIN needs nothing, a removal the PIN */
static void daemon_cmd(app_t *a, const char *line)
{
    char r[256];
    CHECK(!jbd_command(a->jbd, line, r, sizeof r));
}

/* the lock screen. The web mirror's remote keys come through the same uinput keyboard as the built-in one, so a key
 * here stands for either: both meet the lock */
static void test_lock_screen(void)
{
    static app_t a;
    put("/sys/class/backlight/backlight/brightness", "100\n");
    CHECK(app_init(&a, NULL, 1, 7000) == 0);
    daemon_cmd(&a, "pin set 2468");
    app_tick(&a, 7000.5);
    CHECK(a.locked && a.pin_set && a.pin_idle == 5);   /* PIN set at start: locked */
    ui_draw(&a);
    tab_t tab = a.tab;
    int ap = a.st.ap;
    app_key(&a, KEY_CHAR, '7');                 /* digits are the PIN, not tabs */
    app_key(&a, KEY_NEXT, 0);
    app_key(&a, KEY_OK, 0);                     /* "7": wrong */
    CHECK(a.locked && a.tab == tab && strstr(a.msg, "wrong PIN"));
    CHECK(app_key(&a, KEY_QUIT, 0) == 0);       /* can't leave the app while locked */
    app_key(&a, KEY_CHAR, 'b');                 /* other letters: nothing */
    app_key(&a, KEY_CHAR, 'a');                 /* A (Links' Alignment view): nothing while locked */
    CHECK(a.locked && !a.align.screen);
    app_key(&a, KEY_CHAR, 'h');                 /* H: the hotspot, PIN or not */
    if (ap == 1 && a.st.clients > 0) app_key(&a, KEY_CHAR, 'h');   /* off with clients: asks first */
    app_tick(&a, 7001.6);
    CHECK(a.locked && a.st.ap != ap);
    app_key(&a, KEY_CHAR, 'H');
    if (ap != 1 && a.st.clients > 0) app_key(&a, KEY_CHAR, 'H');
    app_tick(&a, 7002.7);
    CHECK(a.st.ap == ap);
    /* wrong tries: the 5th starts the delay, and inside it the right PIN waits too */
    for (int i = 0; i < 4; i++) {
        app_key(&a, KEY_CHAR, '1'); app_key(&a, KEY_CHAR, '1'); app_key(&a, KEY_CHAR, '1'); app_key(&a, KEY_CHAR, '1');
        app_key(&a, KEY_OK, 0);
    }
    CHECK(a.locked && strstr(a.msg, "wait 60 s"));
    const char *pin = "2468";
    for (const char *c = pin; *c; c++) app_key(&a, KEY_CHAR, *c);
    CHECK(!strcmp(a.pin_in, "2468"));
    app_key(&a, KEY_BKSP, 0);
    CHECK(!strcmp(a.pin_in, "246"));
    app_key(&a, KEY_CHAR, '8');
    app_key(&a, KEY_OK, 0);
    CHECK(a.locked && strstr(a.msg, "wait"));
    ui_draw(&a);
    app_shutdown(&a);

    /* the right PIN unlocks; idle for the PIN's minutes locks again; settings rows show it */
    CHECK(app_init(&a, NULL, 1, 8000) == 0);
    daemon_cmd(&a, "pin set 2468");
    app_tick(&a, 8000.5);
    CHECK(a.locked);
    for (const char *c = pin; *c; c++) app_key(&a, KEY_CHAR, *c);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.locked && !strcmp(a.msg, "Unlocked") && !a.pin_in[0]);
    app_key(&a, KEY_CHAR, '8');
    CHECK(a.tab == TAB_SETTINGS);
    while (a.sel < SET_PIN) app_key(&a, KEY_DOWN_, 0);
    ui_draw(&a);
    app_tick(&a, a.last_key + 4 * 60);
    CHECK(!a.locked);
    app_tick(&a, a.last_key + 5 * 60 + 1);
    CHECK(a.locked);
    /* change it on the screen: the current PIN first, then the new one */
    app_key(&a, KEY_BACK, 0);   /* the screen was off: this key only wakes it */
    for (const char *c = pin; *c; c++) app_key(&a, KEY_CHAR, *c);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.locked);
    app_key(&a, KEY_OK, 0);   /* Screen PIN row */
    CHECK(a.ed.on && !strcmp(a.ed.cmd, "@pinold") && a.ed.mask);
    app_key(&a, KEY_CHAR, 'q');   /* digits only */
    for (const char *c = pin; *c; c++) app_key(&a, KEY_CHAR, *c);
    CHECK(!strcmp(a.ed.buf, "2468"));
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on && !strcmp(a.ed.cmd, "@pinnew"));
    for (const char *c = "97531"; *c; c++) app_key(&a, KEY_CHAR, *c);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ed.on && strstr(a.msg, "PIN saved") && !strstr(a.msg, "97531"));
    char r[128];
    CHECK(jbd_command(a.jbd, "pin check 2468", r, sizeof r) && !jbd_command(a.jbd, "pin check 97531", r, sizeof r));
    /* removed elsewhere (Forgot PIN from the web) while locked: the lock goes */
    app_tick(&a, a.now + 6 * 60);
    CHECK(a.locked);
    daemon_cmd(&a, "pin clear 97531");
    app_tick(&a, a.now + 3);
    CHECK(!a.locked && !a.pin_set);
    app_shutdown(&a);
}

static void test_low_power(void)
{
    static app_t a;
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/web-ctl", root);
    snprintf(got, sizeof got, "%s/web-got", root);
    unlink(got);
    put("/sys/class/backlight/backlight/brightness", "100\n");
    pid_t pid = fake_web(sock, got);
    CHECK(app_init(&a, NULL, 1, 9000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    app_tick(&a, 9000.5);
    CHECK(a.lowpower && a.bl == 0 && power_backlight_get() == 0);   /* on at jbweb: the screen goes dark */
    app_tick(&a, 9001);
    CHECK(power_backlight_get() == 0);   /* and stays dark, keys or timeout aside */
    tab_t tab = a.tab;
    app_key(&a, KEY_CHAR, '5');          /* a key ends it, and only wakes the screen */
    CHECK(!a.lowpower && a.tab == tab && power_backlight_get() == 100 && got_has(got, "lowpower off\n"));
    app_tick(&a, 9003);
    CHECK(!a.lowpower && power_backlight_get() == 100);
    app_key(&a, KEY_CHAR, '8');
    while (a.sel < SET_LOWPOWER) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);              /* Settings > Low power */
    CHECK(got_has(got, "lowpower on\n") && a.lowpower);
    app_tick(&a, 9006);
    CHECK(power_backlight_get() == 0);
    app_shutdown(&a);
    kill(pid, SIGKILL);
    waitpid(pid, NULL, 0);
}

/* where the power comes from: the gauge's current and status (no readable charger line on the board) */
static void test_power_source(void)
{
    static const struct { const char *st, *ua; int want; } c[] = {
        {"Charging\n", "350000\n", PWR_CHARGING}, {"Not charging\n", "12000\n", PWR_FULL},
        {"Not charging\n", "0\n", PWR_FULL}, {"Full\n", "-5000\n", PWR_FULL}, {"Discharging\n", "-540000\n", PWR_BATTERY},
        {"Not charging\n", "-400000\n", PWR_BATTERY}, {"Unknown\n", "120000\n", PWR_CHARGING}, {"Unknown\n", "0\n", PWR_UNKNOWN}};
    for (size_t i = 0; i < sizeof c / sizeof *c; i++) {
        put(POWER_BATTERY "/status", c[i].st);
        put(POWER_BATTERY "/current_now", c[i].ua);
        CHECK(power_source() == c[i].want);
    }
    CHECK(strstr(power_source_text(PWR_FULL), "probably") && !strstr(power_source_text(PWR_CHARGING), "probably"));
    /* the strip: green battery while plugged in, '+' while charging */
    static app_t a;
    CHECK(app_init(&a, NULL, 1, 9500) == 0);
    a.bat_pct = 98;
    a.bat_src = PWR_FULL;
    ui_draw(&a);
    int green = 0;
    for (int x = GFX_W - 38; x < GFX_W; x++)
        for (int y = 0; y < 16; y++) green |= gfx_fb[y][x] == C_GREEN;
    CHECK(green);
    a.bat_src = PWR_BATTERY;
    ui_draw(&a);
    green = 0;
    for (int x = GFX_W - 38; x < GFX_W; x++)
        for (int y = 0; y < 16; y++) green |= gfx_fb[y][x] == C_GREEN;
    CHECK(!green);
    app_shutdown(&a);
}

int main(void)
{
    snprintf(root, sizeof root, "/tmp/jb-devctl-XXXXXX");
    if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    power_root = root;
    test_sha256();
    test_pin_daemon();
    test_lock_screen();
    test_low_power();
    test_power_source();
    char cmd[128];
    snprintf(cmd, sizeof cmd, "rm -rf %s", root);
    if (system(cmd)) return 1;
    if (failures) printf("%d failure(s)\n", failures);
    else printf("devctl: all passed\n");
    return failures != 0;
}
