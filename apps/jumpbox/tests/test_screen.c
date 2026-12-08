/* Unit tests for the screen app: status parsing, QR payload, socket hints, screen timeout, profile toggle.
 * The daemon is the in-process dry-run jbd that --demo uses. */
#define _GNU_SOURCE
#include "../src/screen/app.h"
#include "../src/common/power.h"
#include "../../linkprobe/src/platform/plat.h"
#include "ui/gfx.h"
#include "ui/tabs.h"

#include <errno.h>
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
#define CHECK_STR(a, b) do { if (strcmp((a), (b))) { printf("FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); failures++; } } while (0)

static char root[64], bl_path[160];

static void put_bl(const char *v)
{
    FILE *f = fopen(bl_path, "w");
    if (!f) { perror(bl_path); exit(1); }
    fputs(v, f);
    fclose(f);
}

static const char *get_bl(void)
{
    static char buf[32];
    FILE *f = fopen(bl_path, "r");
    buf[0] = 0;
    if (f) { buf[fread(buf, 1, sizeof buf - 1, f)] = 0; fclose(f); }
    buf[strcspn(buf, "\n")] = 0;
    return buf;
}

static void test_status_parse(void)
{
    jb_status_t s;
    jb_status_parse("OK ap=1 routing=0 busy=1 ssid=JumpBox-7C2A channel=6 clients=3 uplink=wired internet=1 "
                    "tailscale=missing profiles=mgmt:20:10.20.0.250/24:up,office:native:dhcp:down "
                    "future=x err=192.0.2.0/24 already on VLAN 30", &s);
    CHECK(s.valid);
    CHECK(s.ap == 1 && s.routing == 0 && s.busy == 1 && s.channel == 6 && s.clients == 3 && s.internet == 1);
    CHECK_STR(s.ssid, "JumpBox-7C2A");
    CHECK_STR(s.uplink, "wired");
    CHECK_STR(s.tailscale, "missing");
    CHECK(s.n_prof == 2);
    CHECK_STR(s.prof[0].name, "mgmt");
    CHECK_STR(s.prof[0].vlan, "20");
    CHECK_STR(s.prof[0].addr, "10.20.0.250/24");
    CHECK(s.prof[0].up == 1);
    CHECK_STR(s.prof[1].vlan, "native");
    CHECK_STR(s.prof[1].addr, "dhcp");
    CHECK(s.prof[1].up == 0);
    CHECK_STR(s.err, "192.0.2.0/24 already on VLAN 30");

    jb_status_parse("ap=0 profiles=- err=-", &s);   /* missing keys: unknown */
    CHECK(s.valid && s.ap == 0);
    CHECK(s.routing == -1 && s.busy == -1 && s.channel == -1 && s.clients == -1 && s.internet == -1);
    CHECK_STR(s.ssid, "");
    CHECK_STR(s.uplink, "");
    CHECK(s.n_prof == 0);
    CHECK_STR(s.err, "");

    /* 0.2.0: clients_list sits before err; the parser skips it and err still takes the rest of the line */
    jb_status_parse("OK ap=1 routing=1 busy=0 ssid=JumpBox-7C2A channel=6 clients=2 uplink=wired internet=1 "
                    "tailscale=off profiles=- clients_list=aa:bb:cc:00:00:01@10.77.0.10,aa:bb:cc:00:00:02@- "
                    "err=AP moved to channel 6", &s);
    CHECK(s.ap == 1 && s.clients == 2 && s.internet == 1 && s.n_prof == 0);
    CHECK_STR(s.err, "AP moved to channel 6");
    jb_status_parse("OK ap=0 clients=0 profiles=- clients_list=- err=-", &s);
    CHECK(s.clients == 0 && s.err[0] == 0);

    jb_prof_t p[4];
    CHECK(jb_profiles_parse("-", p, 4) == 0);
    CHECK(jb_profiles_parse("a:30:203.0.113.4/24:on,b:native:dhcp:off,bad", p, 4) == 2);
    CHECK(p[0].on == 1 && p[1].on == 0);
}

static void test_qr_payload(void)
{
    char out[256];
    CHECK(jb_qr_payload("JumpBox-7C2A", "Kp7mXw4qRt9z", out, sizeof out) == 0);
    CHECK_STR(out, "WIFI:T:WPA;S:JumpBox-7C2A;P:Kp7mXw4qRt9z;;");
    CHECK(jb_qr_payload("a;b,c:d\\e\"f", "p:w;,\\", out, sizeof out) == 0);
    CHECK_STR(out, "WIFI:T:WPA;S:a\\;b\\,c\\:d\\\\e\\\"f;P:p\\:w\\;\\,\\\\;;");
    CHECK(jb_qr_payload("JumpBox-7C2A", "Kp7mXw4qRt9z", out, 20) == -1);
}

static void test_conn_hint(void)
{
    CHECK_STR(jb_conn_hint(EACCES), "Reboot once so pi joins group jumpbox");
    CHECK_STR(jb_conn_hint(ENOENT), "JumpBox service not running (systemctl status jumpboxd)");
    CHECK_STR(jb_conn_hint(ECONNREFUSED), "JumpBox service not running (systemctl status jumpboxd)");

    static app_t a;
    char path[128];
    snprintf(path, sizeof path, "%s/no-such-ctl", root);
    CHECK(app_init(&a, path, 0, 1000) == 0);
    app_tick(&a, 1000.5);
    CHECK(!a.st.valid);
    CHECK(a.conn_err == ENOENT);
    a.sel = ui_links(&a, NULL) + STAT_POWER;
    app_key(&a, KEY_OK, 0);   /* JumpBox row selected: a command while down shows the hint */
    CHECK_STR(a.msg, HINT_NOSVC);
    app_shutdown(&a);
}

/* the real socket path: a jumpboxd (dry run) in a child, then one that never answers */
static void test_socket(void)
{
    char d[80], etc[96], sock[96], cmd[512];
    snprintf(d, sizeof d, "%s/sock", root);
    snprintf(etc, sizeof etc, "%s/etc", d);
    snprintf(sock, sizeof sock, "%s/run/ctl", d);
    snprintf(cmd, sizeof cmd, "mkdir -p %s/etc %s/var && printf 'ssid=JumpBox-SOCK\\npsk=Secr3tPassW0\\n' > %s/jumpbox.conf",
             d, d, etc);
    if (system(cmd)) exit(1);
    pid_t pid = fork();
    if (pid == 0) {
        char var[128], run[128];
        snprintf(var, sizeof var, "%s/var", d);
        snprintf(run, sizeof run, "%s/run", d);
        jbd_t *j = jbd_open(etc, var, run, 1);
        if (!j || jbd_listen(j, sock)) _exit(1);
        for (int i = 0; i < 30; i++) jbd_serve(j, 100);
        _exit(0);
    }
    static app_t a;
    for (int i = 0; i < 50 && access(sock, F_OK); i++) usleep(20000);
    CHECK(app_init(&a, sock, 0, 3000) == 0);
    app_tick(&a, 3000);
    CHECK(a.st.valid && a.conn_err == 0);
    CHECK_STR(a.st.ssid, "JumpBox-SOCK");
    CHECK_STR(a.psk, "Secr3tPassW0");
    app_shutdown(&a);
    waitpid(pid, NULL, 0);

    /* listening but silent: the reply times out (1 s), the link is dropped, no freeze */
    snprintf(sock, sizeof sock, "%s/silent", d);
    int ls = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", sock);
    CHECK(ls >= 0 && !bind(ls, (struct sockaddr *)&sa, sizeof sa) && !listen(ls, 4));
    CHECK(app_init(&a, sock, 0, 3000) == 0);
    app_tick(&a, 3000);
    CHECK(!a.st.valid && a.conn_err == ETIMEDOUT && a.fd < 0);
    app_shutdown(&a);
    close(ls);
}

static void test_timeout_dim_off(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 1000) == 0);
    app_tick(&a, 1000);
    CHECK(a.set[SET_TIMEOUT] == 60);
    app_tick(&a, 1029);
    CHECK_STR(get_bl(), "100");
    app_tick(&a, 1030);
    CHECK_STR(get_bl(), "20");
    app_tick(&a, 1060);
    CHECK_STR(get_bl(), "0");
    CHECK(app_key(&a, KEY_NEXT, 0) == 0);   /* wakes; the key is swallowed */
    CHECK_STR(get_bl(), "100");
    CHECK(a.tab == TAB_STATUS);
    app_tick(&a, 1061);
    CHECK_STR(get_bl(), "100");
    app_key(&a, KEY_NEXT, 0);
    CHECK(a.tab == TAB_PORTS);
    app_tick(&a, 1100);   /* dim again, then exit restores the original */
    CHECK_STR(get_bl(), "20");
    app_shutdown(&a);
    CHECK_STR(get_bl(), "100");
}

/* the level to wake to and to restore on exit: the start level if above 20, else 100 (never dark or dim) */
static void test_backlight_start_levels(void)
{
    static const char *const start[] = {"0\n", "garbage\n", "20\n", "73\n"};
    static const char *const full[] = {"100", "100", "100", "73"};
    char path[128];
    snprintf(path, sizeof path, "%s/no-such-ctl", root);   /* no daemon: default 60 s timeout */
    for (int i = 0; i < 4; i++) {
        static app_t a;
        put_bl(start[i]);
        CHECK(app_init(&a, path, 0, 1000) == 0);
        app_tick(&a, 1030);
        CHECK_STR(get_bl(), "20");
        app_tick(&a, 1060);
        CHECK_STR(get_bl(), "0");
        app_key(&a, KEY_NEXT, 0);
        CHECK_STR(get_bl(), full[i]);
        app_tick(&a, 1100);   /* dimmed again when it exits */
        app_shutdown(&a);
        CHECK_STR(get_bl(), full[i]);
    }

    /* writes fail (the path is a directory): no dimming, so no key is swallowed */
    static app_t a;
    CHECK(unlink(bl_path) == 0 && mkdir(bl_path, 0755) == 0);
    CHECK(app_init(&a, path, 0, 1000) == 0);
    app_tick(&a, 1030);
    app_tick(&a, 1060);
    CHECK(a.bl_broken && a.bl == a.bl_full);
    app_key(&a, KEY_NEXT, 0);
    CHECK(a.tab == TAB_PORTS);
    app_shutdown(&a);
    CHECK(rmdir(bl_path) == 0);
    put_bl("100\n");
}

static void type(app_t *a, const char *s)
{
    for (; *s; s++) app_key(a, KEY_CHAR, *s);
}

static void clear(app_t *a)
{
    while (a->ed.buf[0]) app_key(a, KEY_BKSP, 0);
}

/* the Settings rows, in order; the random Wi-Fi password row is gone */
static void test_settings_rows(void)
{
    static const char *const want[] = {"Screen timeout", "Hotspot idle off", "Internet to phones", "Start on boot",
                                       "Tailscale routes", "Wi-Fi name", "Wi-Fi password", "Hotspot subnet",
                                       "Web address", "Web password", "Firewall safe mode", "Screen PIN", "Low power"};
    CHECK(SET_COUNT == 13);
    for (int i = 0; i < SET_COUNT && i < 13; i++) CHECK_STR(set_names[i], want[i]);
    CHECK(SET_WEBURL == SET_SUBNET + 1 && SET_WEBPW == SET_FWSAFE - 1 && SET_PIN == SET_FWSAFE + 1 && SET_LOWPOWER == SET_COUNT - 1);
}

/* Firewall safe mode: two Enters on its row (any other key in between cancels); jumpboxd decides who may (the demo's
 * in-process daemon has no socket peer, so it refuses: the toast shows why) */
static void test_safe_mode_row(void)
{
    static app_t a;
    CHECK(app_init(&a, NULL, 1, 5000) == 0);
    app_key(&a, KEY_CHAR, '7');
    CHECK(a.tab == TAB_SETTINGS);
    while (a.sel < SET_FWSAFE) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.safe_confirm && strstr(a.msg, "Enter again") != NULL);
    ui_draw(&a);
    app_key(&a, KEY_UP_, 0);   /* cancelled */
    CHECK(!a.safe_confirm);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.safe_confirm && strstr(a.msg, "only for the Cardputer") != NULL);
    app_shutdown(&a);
}

/* the Web rows: the address, then the password editor against a fake jbweb, then jbweb missing */
static void test_web_row(void)
{
    char o[80];
    jb_web_url("10.77.0.0/24", o, sizeof o);
    CHECK_STR(o, "http://10.77.0.1:8780");
    jb_web_url("10.50.0.64/26", o, sizeof o);
    CHECK_STR(o, "http://10.50.0.65:8780");
    jb_web_url("", o, sizeof o);
    CHECK_STR(o, "http://10.77.0.1:8780");
    jb_web_url("nonsense", o, sizeof o);
    CHECK_STR(o, "http://10.77.0.1:8780");

    static app_t a;
    char sock[96], got_path[96], got[256] = "";
    snprintf(sock, sizeof sock, "%s/jbweb-ctl", root);
    snprintf(got_path, sizeof got_path, "%s/jbweb-got", root);
    int ls = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", sock);
    CHECK(ls >= 0 && !bind(ls, (struct sockaddr *)&sa, sizeof sa) && !listen(ls, 4));
    pid_t pid = fork();
    if (pid == 0) {   /* fake jbweb: refuses the first "pw set", takes the second; logs what it got */
        static const char *const reply[] = {"ERR too short\n", "OK set\n"};
        FILE *f = fopen(got_path, "w");
        for (int i = 0; i < 2; i++) {
            int c = accept(ls, NULL, NULL);
            char b[256] = "";
            if (c < 0 || read(c, b, sizeof b - 1) <= 0) _exit(1);
            fputs(b, f);
            if (write(c, reply[i], strlen(reply[i])) < 0) _exit(1);
            close(c);
        }
        fclose(f);
        _exit(0);
    }
    close(ls);
    CHECK(app_init(&a, NULL, 1, 5000) == 0);
    a.web_path = sock;
    CHECK(app_ntabs() == 7 && TAB_COUNT == 7);   /* the built-in tabs, no add-on */
    app_key(&a, KEY_PREV, 0);   /* Status -> Settings, wrapping */
    CHECK(a.tab == TAB_SETTINGS);
    while (a.sel < SET_WEBURL) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* read-only: a hint, no editor */
    CHECK(!a.ed.on);
    CHECK_STR(a.msg, "Open this on a phone on the hotspot");
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.sel == SET_WEBPW);
    CHECK_STR(a.web, "");   /* unknown: the row says "Enter to set" */
    ui_draw(&a);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on);
    CHECK_STR(a.ed.title, "Web password");
    CHECK_STR(a.ed.buf, "");
    CHECK(a.ed.max == 63);
    type(&a, "short");
    app_key(&a, KEY_OK, 0);   /* jbweb refuses: stay, text kept, its reason shown */
    CHECK(a.ed.on);
    CHECK_STR(a.ed.buf, "short");
    CHECK_STR(a.msg, "too short");
    clear(&a);
    type(&a, "Garden-Gate7");
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ed.on);
    CHECK_STR(a.web, "Garden-Gate7");
    CHECK_STR(a.msg, "Saved: Web password = Garden-Gate7");
    ui_draw(&a);
    waitpid(pid, NULL, 0);
    FILE *f = fopen(got_path, "r");
    if (f) { got[fread(got, 1, sizeof got - 1, f)] = 0; fclose(f); }
    CHECK_STR(got, "pw set short\npw set Garden-Gate7\n");   /* exactly one line per Enter */

    app_key(&a, KEY_OK, 0);   /* opens again with the known value */
    CHECK(a.ed.on);
    CHECK_STR(a.ed.buf, "Garden-Gate7");

    /* jbweb not running: says so, at once; the editor stays */
    snprintf(sock, sizeof sock, "%s/no-jbweb", root);
    a.web_path = sock;
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on);
    CHECK_STR(a.msg, "Web not running (systemctl status jbwebd)");
    a.web_path = "/dev/null/x";   /* not ENOENT/ECONNREFUSED: the real reason, not "not running" */
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on);
    CHECK(strstr(a.msg, "Not a directory") != NULL);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.ed.on);
    CHECK_STR(a.web, "Garden-Gate7");
    app_shutdown(&a);
}

static void test_toggle_profile(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 2000) == 0);
    for (int i = 0; i < 10; i++) app_tick(&a, 2000 + i * 0.5);
    app_key(&a, KEY_CHAR, '6');
    CHECK(a.tab == TAB_VLANS);
    int sm = -1, mgmt = -1;
    for (int i = 0; i < a.n_prof; i++) {
        if (!strcmp(a.prof[i].name, "epmp-sm")) sm = i;
        if (!strcmp(a.prof[i].name, "mgmt")) mgmt = i;
    }
    CHECK(sm >= 0 && mgmt >= 0);
    if (sm < 0 || mgmt < 0) { app_shutdown(&a); return; }
    CHECK(a.prof[mgmt].on == 1 && a.prof[sm].on == 0);
    while (a.sel < sm) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* the action menu; its first row turns it on */
    CHECK(a.menu && a.menu_sel == 0);
    app_key(&a, KEY_OK, 0);   /* clashes with epmp-ap (same subnet, VLAN 30) */
    CHECK_STR(a.msg, "192.0.2.0/24 already on VLAN 30");
    CHECK(a.prof[sm].on == 0 && !a.menu);
    while (a.sel > mgmt) app_key(&a, KEY_UP_, 0);
    app_key(&a, KEY_OK, 0);   /* active: the first row turns it off */
    app_key(&a, KEY_OK, 0);
    app_tick(&a, 2010);
    CHECK(a.prof[mgmt].on == 0);

    app_key(&a, KEY_NEXT, 0);   /* Settings: Enter cycles the screen timeout 60 -> 120 */
    CHECK(a.tab == TAB_SETTINGS && a.sel == SET_TIMEOUT);
    app_key(&a, KEY_OK, 0);
    CHECK(a.set[SET_TIMEOUT] == 120);
    app_shutdown(&a);
}

/* letters do nothing; the Status rows: the links (Enter opens their page), then on/off and hotspot-only */
static void test_status_actions(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 3000) == 0);
    double t = 3000;
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    int L = ui_links(&a, NULL);
    CHECK(L == 4);   /* Wi-Fi, LAN, hotspot, Tailscale */
    CHECK(a.tab == TAB_STATUS && a.sel == 0);
    CHECK(a.st.ap == 1 && a.st.routing == 1);
    app_key(&a, KEY_CHAR, 'o');
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_STATUS && a.st.ap == 1 && a.st.routing == 1);
    /* the device's arrow keys arrive as F (up), X (down), Z (left), C (right) */
    app_key(&a, KEY_CHAR, 'c');
    CHECK(a.tab == TAB_PORTS);
    app_key(&a, KEY_CHAR, 'Z');
    CHECK(a.tab == TAB_STATUS);
    app_key(&a, KEY_CHAR, 'x');
    CHECK(a.sel == 1);
    app_key(&a, KEY_CHAR, 'f');
    CHECK(a.sel == 0);
    static const tab_t opens[4] = {TAB_WIFI, TAB_VLANS, TAB_JOIN, TAB_TS};   /* Enter on a link: its page */
    for (int i = 0; i < 4; i++) {
        if (i == 2) continue;   /* the Hotspot row switches the hotspot instead (below) */
        while (a.sel < i) app_key(&a, KEY_DOWN_, 0);
        app_key(&a, KEY_OK, 0);
        CHECK(a.tab == opens[i]);
        app_key(&a, KEY_BACK, 0);
        CHECK(a.tab == TAB_STATUS && a.sel == 0);
    }
    /* the core job: Enter on the Hotspot row, and H from any tab, switch hotspot + routing */
    while (a.sel < 2) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_STATUS && a.st.ap == 0 && a.st.routing == 0);
    static const tab_t from[3] = {TAB_PORTS, TAB_SETTINGS, TAB_JOIN};
    for (int i = 0; i < 3; i++) {
        a.tab = from[i];
        a.sel = 0;
        app_key(&a, KEY_CHAR, i % 2 ? 'H' : 'h');
        for (int k = 0; k < 10; k++) app_tick(&a, t += 0.5);
        CHECK(a.tab == from[i]);
        CHECK(i % 2 ? a.st.ap == 0 : a.st.ap == 1 && a.st.routing == 1);   /* on, off, on */
    }
    a.tab = TAB_STATUS;
    a.sel = 0;
    while (a.sel < L + STAT_HOTSPOT) app_key(&a, KEY_DOWN_, 0);
    CHECK(a.sel == L + STAT_HOTSPOT);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_DOWN_, 0);   /* stays on the last row (Call) */
    CHECK(a.sel == L + STAT_CALL);
    app_key(&a, KEY_UP_, 0);
    CHECK(a.sel == L + STAT_HOTSPOT);
    app_key(&a, KEY_OK, 0);   /* hotspot only: routing off, Wi-Fi stays */
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.st.ap == 1 && a.st.routing == 0);
    app_key(&a, KEY_UP_, 0);
    app_key(&a, KEY_OK, 0);   /* JumpBox: off */
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.st.ap == 0 && a.st.routing == 0);
    app_shutdown(&a);
}

static void get(app_t *a, const char *key, char *r, size_t n)
{
    char line[64];
    snprintf(line, sizeof line, "get %s", key);
    jbd_command(a->jbd, line, r, n);
}

/* Settings: the Wi-Fi name / password editor, and scrolling to the last row */
static void test_settings_edit(void)
{
    static app_t a;
    char r[128];
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 4000) == 0);
    for (int i = 0; i < 10; i++) app_tick(&a, 4000 + i * 0.5);
    app_key(&a, KEY_CHAR, '7');
    CHECK(a.tab == TAB_SETTINGS);
    while (a.sel < SET_SSID) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on);
    CHECK_STR(a.ed.buf, "JumpBox-7C2A");
    clear(&a);
    type(&a, "fxzc");   /* letters here, not arrows */
    CHECK_STR(a.ed.buf, "fxzc");
    CHECK(a.ed.on && a.tab == TAB_SETTINGS && a.sel == SET_SSID);
    clear(&a);
    type(&a, "Site-7");
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ed.on);
    get(&a, "ssid", r, sizeof r);
    CHECK_STR(r, "OK Site-7");
    ui_draw(&a);

    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.sel == SET_WPSK);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on);
    CHECK_STR(a.ed.buf, "Kp7mXw4qRt9z");
    clear(&a);
    type(&a, "short");
    app_key(&a, KEY_OK, 0);   /* the daemon refuses: stay, text kept, its reason shown */
    CHECK(a.ed.on);
    CHECK_STR(a.ed.buf, "short");
    CHECK(strstr(a.msg, "psk must be 8-63") != NULL);
    /* nav keys type their character; ones without (Tab, arrows) are ignored */
    app_key(&a, KEY_DOWN_, '.');
    app_key(&a, KEY_NEXT, '/');
    app_key(&a, KEY_UP_, ':');
    app_key(&a, KEY_PREV, ',');
    app_key(&a, KEY_UP_, 0);
    app_key(&a, KEY_NEXT, 0);
    CHECK_STR(a.ed.buf, "short./:,");
    ui_draw(&a);
    app_key(&a, KEY_BACK, 0);   /* cancel: nothing changed */
    CHECK(!a.ed.on && a.tab == TAB_SETTINGS);
    get(&a, "psk", r, sizeof r);
    CHECK_STR(r, "OK Kp7mXw4qRt9z");

    /* more rows than fit: the list scrolls, the last row is drawn selected */
    while (a.sel < SET_COUNT - 1) app_key(&a, KEY_DOWN_, 0);
    CHECK(a.sel == SET_LOWPOWER);
    ui_draw(&a);
    CHECK(gfx_fb[BODY_Y + 2 + 8 * 14 + 3][2] == C_PANEL);
    app_shutdown(&a);
}

static int find_prof(const app_t *a, const char *name)
{
    for (int i = 0; i < a->n_prof; i++)
        if (!strcmp(a->prof[i].name, name)) return i;
    return -1;
}

/* opens field row f of the profile form and types v over it */
static void form_set(app_t *a, int f, const char *v)
{
    while (a->form_sel < f) app_key(a, KEY_DOWN_, 0);
    while (a->form_sel > f) app_key(a, KEY_UP_, 0);
    app_key(a, KEY_OK, 0);
    CHECK(a->ed.on);
    clear(a);
    type(a, v);
    app_key(a, KEY_OK, 0);
    CHECK(!a->ed.on && a->form);
}

/* VLANs: add, edit (off / on), delete */
static void test_vlan_edit(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 5000) == 0);
    for (int i = 0; i < 10; i++) app_tick(&a, 5000 + i * 0.5);
    app_key(&a, KEY_CHAR, '6');
    CHECK(a.tab == TAB_VLANS && a.n_prof == 4);
    for (int i = 0; i < a.n_prof + 3; i++) app_key(&a, KEY_DOWN_, 0);   /* stops on "+ Add profile" */
    CHECK(a.sel == a.n_prof);
    app_tick(&a, 5010);
    CHECK(a.sel == a.n_prof);   /* the poll keeps it there */
    app_key(&a, KEY_OK, 0);
    CHECK(a.form && !a.ed.on && a.form_sel == 0);
    ui_draw(&a);
    form_set(&a, 0, "cam");
    form_set(&a, 1, "50");
    form_set(&a, 2, "10.50.0.250/24");
    form_set(&a, 3, "10.50.0.1");
    while (a.form_sel < 5) app_key(&a, KEY_DOWN_, 0);   /* Save */
    app_key(&a, KEY_OK, 0);
    CHECK(!a.form);
    int c = find_prof(&a, "cam");
    CHECK(c >= 0);
    if (c < 0) { app_shutdown(&a); return; }
    CHECK_STR(a.prof[c].vlan, "50");
    CHECK_STR(a.prof[c].addr, "10.50.0.250/24");
    CHECK(a.prof[c].on == 0);

    /* edit the off profile: gateway prefilled from profiles.conf; a bad value stays in the form */
    while (a.sel > c) app_key(&a, KEY_UP_, 0);
    while (a.sel < c) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.menu);
    ui_draw(&a);
    app_key(&a, KEY_DOWN_, 0);   /* Edit */
    app_key(&a, KEY_OK, 0);
    CHECK(a.form && !a.menu);
    CHECK_STR(a.form_f[0], "cam");
    CHECK_STR(a.form_f[2], "10.50.0.250/24");
    CHECK_STR(a.form_f[3], "10.50.0.1");
    form_set(&a, 3, "10.99.0.1");   /* not in the subnet */
    while (a.form_sel < 5) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.form);
    CHECK(strstr(a.msg, "gateway not in subnet") != NULL);
    CHECK(find_prof(&a, "cam") >= 0);
    form_set(&a, 3, "10.50.0.1");
    form_set(&a, 2, "10.50.0.251/24");
    form_set(&a, 4, "203.0.113.1");
    while (a.form_sel < 5) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.form);
    c = find_prof(&a, "cam");
    CHECK(c >= 0 && !strcmp(a.prof[c].addr, "10.50.0.251/24"));

    /* Esc in the form = Cancel */
    a.sel = c;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.form);
    CHECK_STR(a.form_f[4], "203.0.113.1");
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.form && a.tab == TAB_VLANS);

    /* an active profile: no edit, and the daemon refuses delete */
    int m = find_prof(&a, "mgmt");
    CHECK(m >= 0 && a.prof[m].on);
    a.sel = m;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.menu && !a.form);
    CHECK_STR(a.msg, "Turn it off first");
    app_key(&a, KEY_DOWN_, 0);   /* Delete */
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.msg, "turn it off first");
    CHECK(find_prof(&a, "mgmt") >= 0);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.menu && a.tab == TAB_VLANS);

    /* delete needs two Enters */
    a.sel = find_prof(&a, "cam");
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.msg, "Enter again to delete cam");
    CHECK(find_prof(&a, "cam") >= 0);
    app_key(&a, KEY_OK, 0);
    CHECK(find_prof(&a, "cam") < 0 && !a.menu);
    app_shutdown(&a);
}

/* ---------------- intercom ---------------- */

static const char *fake_remote = "OK -";   /* the fake's "remote status" reply */
static const char *fake_bt = "OK";          /* its "bt status" reply (a bare OK: a jbweb that can't say) */

/* a fake jbweb for the call commands: "call status" answers the next line of status[] (the last one repeats),
 * "remote status" answers fake_remote, the rest answer OK; every request is appended to got_path. Runs in a child
 * until killed. */
static pid_t fake_call_web(const char *sock, const char *got_path, const char *const *status, int n)
{
    int ls = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", sock);
    unlink(sock);
    CHECK(ls >= 0 && !bind(ls, (struct sockaddr *)&sa, sizeof sa) && !listen(ls, 8));
    pid_t pid = fork();
    if (pid == 0) {
        int i = 0;
        for (;;) {
            int c = accept(ls, NULL, NULL);
            char b[256] = "";
            if (c < 0) _exit(1);
            if (read(c, b, sizeof b - 1) > 0) {
                FILE *f = fopen(got_path, "a");
                if (f) { fputs(b, f); fclose(f); }
                char r[128];
                if (!strncmp(b, "call status", 11)) {
                    snprintf(r, sizeof r, "%s\n", status[i < n - 1 ? i : n - 1]);
                    i++;
                } else
                    snprintf(r, sizeof r, "OK\n");
                if (!strncmp(b, "call ring", 9)) snprintf(r, sizeof r, "OK ringing\n");
                if (!strncmp(b, "remote status", 13)) snprintf(r, sizeof r, "%s\n", fake_remote);
                if (!strncmp(b, "bt status", 9)) snprintf(r, sizeof r, "%s\n", fake_bt);
                if (write(c, r, strlen(r)) < 0) _exit(1);
            }
            close(c);
        }
    }
    close(ls);
    return pid;
}

static int got_has(const char *got_path, const char *needle)
{
    char b[4096] = "";
    FILE *f = fopen(got_path, "r");
    if (!f) return 0;
    size_t n = fread(b, 1, sizeof b - 1, f);
    b[n] = 0;
    fclose(f);
    return strstr(b, needle) != NULL;
}

static void stop_fake(pid_t pid)
{
    kill(pid, SIGKILL);
    waitpid(pid, NULL, 0);
}

/* cp0's own Bluetooth, from jbweb's "bt status": the strip icon grey (off) / blue (on) / green (a client), B and Enter
 * on the Status row make it discoverable (to jbweb's ctl), and a pairing code bar that Y/N answers */
static void test_bt(void)
{
    static app_t a;
    char sock[96], got[96];
    memset(&a, 0, sizeof a);
    CHECK(app_bt_parse(&a, "OK off 0 - -") == 0 && a.bt == BT_OFF && ui_icon_state(&a, "bt") == LS_OFF);
    CHECK(app_bt_parse(&a, "OK on 87 - -") == 0 && a.bt == BT_ON && a.bt_disc == 87 && ui_icon_state(&a, "bt") == LS_READY);
    CHECK(app_bt_parse(&a, "OK client 0 - Pixel_7") == 0 && ui_icon_state(&a, "bt") == LS_UP);
    CHECK_STR(a.bt_name, "Pixel_7");
    CHECK(app_bt_parse(&a, "OK on 100 123456 Pixel_7") == 0 && a.bt_disc == 100);
    CHECK_STR(a.bt_code, "123456");
    const char *bad[] = {"OK", "ERR bluetooth off", "OK on 1 12345 x", "OK on 1 12a456 x", "OK blue 1 - -", "OK on -1 - -",
                         "OK on 1 - - extra", "", NULL};
    for (int i = 0; bad[i]; i++) {
        CHECK(app_bt_parse(&a, bad[i]) == -1 && a.bt == BT_ABSENT && !a.bt_code[0]);
        CHECK(ui_icon_state(&a, "bt") == LS_ABSENT);
    }

    snprintf(sock, sizeof sock, "%s/bt-ctl", root);
    snprintf(got, sizeof got, "%s/bt-got", root);
    unlink(got);
    static const char *const idle[] = {"OK idle 0 70 0"};
    fake_bt = "OK on 0 - -";
    pid_t pid = fake_call_web(sock, got, idle, 1);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 9000) == 0);
    CHECK(a.bt == BT_ABSENT && ui_icon_state(&a, "bt") == LS_ABSENT);   /* nothing heard yet: no icon */
    a.web_path = sock;
    a.call_poll = 1;
    app_tick(&a, 9001.1);
    CHECK(a.bt == BT_ON && ui_icon_state(&a, "bt") == LS_READY && got_has(got, "bt status\n"));
    ui_draw(&a);
    app_key(&a, KEY_CHAR, 'b');   /* B: Make discoverable */
    CHECK(got_has(got, "bt discoverable\n"));
    unlink(got);
    tab_t open[LINK_MAX];
    int links = ui_links(&a, open), row = -1;
    for (int i = 0; i < links; i++)
        if (open[i] == TAB_NONE) row = i;
    CHECK(row >= 0);
    while (a.sel < row) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* Enter on the Bluetooth row: the same, and no page opens */
    CHECK(got_has(got, "bt discoverable\n") && a.tab == TAB_STATUS);
    stop_fake(pid);

    fake_bt = "OK on 90 123456 Pixel_7";   /* a pairing waits */
    unlink(got);
    pid = fake_call_web(sock, got, idle, 1);
    app_tick(&a, 9002.3);
    CHECK_STR(a.bt_code, "123456");
    ui_draw(&a);
    app_key(&a, KEY_CHAR, 'y');
    CHECK(got_has(got, "bt confirm 1\n"));
    app_key(&a, KEY_CHAR, 'n');
    CHECK(got_has(got, "bt confirm 0\n"));
    stop_fake(pid);
    fake_bt = "OK client 0 - Pixel_7";
    pid = fake_call_web(sock, got, idle, 1);
    app_tick(&a, 9003.5);
    CHECK(ui_icon_state(&a, "bt") == LS_UP && !a.bt_code[0]);
    stop_fake(pid);
    unlink(sock);
    app_tick(&a, 9004.7);   /* jbweb gone: the icon goes */
    CHECK(ui_icon_state(&a, "bt") == LS_ABSENT);
    app_key(&a, KEY_CHAR, 'b');   /* and B does nothing */
    app_shutdown(&a);
    fake_bt = "OK";
}

static void test_call_ring_and_screen(void)
{
    static app_t a;
    static const char *const st[] = {"OK ringing_user 2 70 0", "OK connected 75 70 0", "OK idle 0 70 0 hung_up"};
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/call-ctl", root);
    snprintf(got, sizeof got, "%s/call-got", root);
    unlink(got);
    pid_t pid = fake_call_web(sock, got, st, 3);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 7000) == 0);
    a.web_path = sock;
    double t = 7000;
    while (a.sel < ui_links(&a, NULL) + STAT_CALL) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.call_screen == 1);
    CHECK(got_has(got, "call ring\n"));
    app_tick(&a, t += 1.1);
    CHECK_STR(a.call_state, "ringing_user");
    app_tick(&a, t += 1.1);
    CHECK_STR(a.call_state, "connected");
    CHECK(a.call_secs == 75);
    ui_draw(&a);
    app_tick(&a, t += 1.1);
    CHECK_STR(a.call_state, "idle");
    CHECK_STR(a.call_result, "hung up");
    app_key(&a, KEY_BACK, 0);   /* ended: Esc just closes the screen */
    CHECK(a.call_screen == 0);
    CHECK(!got_has(got, "call hangup"));
    app_shutdown(&a);
    stop_fake(pid);
}

static void test_call_volume_keys_and_esc_hangs_up(void)
{
    static app_t a;
    static const char *const st[] = {"OK connected 5 60 0"};
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/call-ctl2", root);
    snprintf(got, sizeof got, "%s/call-got2", root);
    unlink(got);
    pid_t pid = fake_call_web(sock, got, st, 1);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 8000) == 0);
    a.web_path = sock;
    while (a.sel < ui_links(&a, NULL) + STAT_CALL) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    app_tick(&a, 8001.1);
    CHECK(a.call_vol == 60);      /* starts from jbweb's call volume, not 70 */
    app_key(&a, KEY_CHAR, 'f');   /* the device's Up arrow */
    CHECK(a.call_vol == 70);
    CHECK(got_has(got, "call volume 70\n"));
    for (int i = 0; i < 12; i++) app_key(&a, KEY_DOWN_, 0);
    CHECK(a.call_vol == 0);
    app_key(&a, KEY_BACK, 0);
    CHECK(a.call_screen == 0);
    CHECK(got_has(got, "call hangup\n"));
    app_shutdown(&a);
    stop_fake(pid);
}

static void test_red_bar_when_connected_any_tab(void)
{
    static app_t a;
    static const char *const st[] = {"OK connected 3 70 0"};
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/call-ctl3", root);
    snprintf(got, sizeof got, "%s/call-got3", root);
    pid_t pid = fake_call_web(sock, got, st, 1);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 9000) == 0);
    a.web_path = sock;
    a.call_poll = 1;   /* the device polls always: a call the user started from the web shows too */
    app_tick(&a, 9000.5);
    CHECK_STR(a.call_state, "connected");
    CHECK(a.call_screen == 1);    /* a call the web user started opens the call screen: the site can hang up */
    app_key(&a, KEY_BACK, 0);
    CHECK(got_has(got, "call hangup\n"));
    for (int tab = 0; tab < TAB_COUNT; tab++) {
        ui_draw(&a);
        CHECK(gfx_fb[HDR_H + 3][2] == C_RED);
        app_key(&a, KEY_NEXT, 0);
    }
    app_shutdown(&a);
    stop_fake(pid);
}

static void test_web_call_connecting_opens_call_screen(void)
{
    static app_t a;
    static const char *const st[] = {"OK idle 0 70 0", "OK ringing_site 1 70 0"};
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/call-ctl4", root);
    snprintf(got, sizeof got, "%s/call-got4", root);
    unlink(got);
    pid_t pid = fake_call_web(sock, got, st, 2);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 11000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    app_tick(&a, 11000.5);
    CHECK(a.call_screen == 0);
    app_tick(&a, 11001.6);
    CHECK_STR(a.call_state, "ringing_site");
    CHECK(a.call_screen == 1);
    app_key(&a, KEY_BACK, 0);
    CHECK(a.call_screen == 0);
    CHECK(got_has(got, "call hangup\n"));
    app_shutdown(&a);
    stop_fake(pid);
}

static void test_status_poll_silent_when_down(void)
{
    static app_t a;
    char sock[96];
    snprintf(sock, sizeof sock, "%s/no-jbweb-here", root);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 10000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    for (int i = 0; i < 5; i++) app_tick(&a, 10000 + i * 1.1);
    CHECK_STR(a.call_state, "");
    CHECK_STR(a.msg, "");
    ui_draw(&a);
    CHECK(gfx_fb[HDR_H + 3][2] != C_RED);
    app_shutdown(&a);
}

/* after a call ends the call screen must not hold the keys: any key closes it, and it closes itself after 5 s */
static void test_call_screen_releases_after_end(void)
{
    static app_t a;
    static const char *const st[] = {"OK connected 3 70 0", "OK idle 0 70 0 connection_lost"};
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/call-ctl4", root);
    snprintf(got, sizeof got, "%s/call-got4", root);
    unlink(got);
    pid_t pid = fake_call_web(sock, got, st, 2);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 11000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    double t = 11000;
    app_tick(&a, t += 1.1);
    CHECK(a.call_screen == 1);            /* a web-started call opens it */
    app_tick(&a, t += 1.1);
    CHECK_STR(a.call_state, "idle");
    CHECK(a.call_screen == 1);            /* still showing "Call ended" ... */
    app_key(&a, KEY_NEXT, 0);             /* ... but an arrow closes it and is not swallowed for good */
    CHECK(a.call_screen == 0);
    CHECK(!got_has(got, "call hangup"));
    app_shutdown(&a);

    /* left alone, it closes 5 s after the end */
    unlink(got);
    CHECK(app_init(&a, NULL, 1, 12000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    a.call_screen = 1;
    snprintf(a.call_state, sizeof a.call_state, "connected");
    t = 12000;
    app_tick(&a, t += 1.1);               /* fake answers idle from now on */
    CHECK_STR(a.call_state, "idle");
    app_tick(&a, t += 3);
    CHECK(a.call_screen == 1);
    app_tick(&a, t += 3);
    CHECK(a.call_screen == 0);
    app_shutdown(&a);
    stop_fake(pid);
}

/* the mic row on the call screen: does any pixel of it have colour c? */
static int mic_row_has(uint16_t c)
{
    for (int y = BODY_Y + 52; y < BODY_Y + 52 + 22; y++)
        for (int x = 0; x < GFX_W; x++)
            if (gfx_fb[y][x] == c) return 1;
    return 0;
}

/* Enter on a connected call mutes / unmutes the Cardputer mic; on an ended call it just closes the screen */
static void test_call_enter_toggles_mic(void)
{
    static app_t a;
    static const char *const st[] = {"OK connected 5 70 0", "OK connected 6 70 1", "OK idle 0 70 0 hung_up"};
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/call-ctl5", root);
    snprintf(got, sizeof got, "%s/call-got5", root);
    unlink(got);
    pid_t pid = fake_call_web(sock, got, st, 3);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 13000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    double t = 13000;
    app_tick(&a, t += 1.1);
    CHECK(a.call_screen == 1 && a.call_muted == 0);
    ui_draw(&a);
    CHECK(mic_row_has(C_GREEN) && !mic_row_has(C_AMBER));   /* MIC ON */
    app_key(&a, KEY_OK, 0);
    CHECK(a.call_muted == 1);                                /* at once, before the next poll */
    CHECK(got_has(got, "call mute 1\n"));
    ui_draw(&a);
    CHECK(mic_row_has(C_AMBER) && !mic_row_has(C_GREEN));   /* MIC MUTED */
    app_key(&a, KEY_OK, 0);
    CHECK(a.call_muted == 0);
    CHECK(got_has(got, "call mute 0\n"));
    app_tick(&a, t += 1.1);
    CHECK(a.call_muted == 1);                                /* jbweb's state wins on the next poll */
    app_tick(&a, t += 1.1);
    CHECK_STR(a.call_state, "idle");
    unlink(got);
    app_key(&a, KEY_OK, 0);                                  /* ended: Enter just closes the screen */
    CHECK(a.call_screen == 0);
    CHECK(!got_has(got, "call mute"));
    app_shutdown(&a);
    stop_fake(pid);
}

/* the phone link row on the call screen: does any pixel of it have colour c? */
static int link_row_has(uint16_t c)
{
    for (int y = BODY_Y + 96; y < BODY_Y + 96 + 12; y++)
        for (int x = 0; x < GFX_W; x++)
            if (gfx_fb[y][x] == c) return 1;
    return 0;
}

/* jbweb's link token after the mute flag ("-" or age,got,heard) shows as one line; an older reply without it parses */
static void test_call_link_token(void)
{
    static app_t a;
    static const char *const st[] = {"OK connected 5 70 0 0,100,50", "OK connected 6 70 0 4,100,0",
                                     "OK connected 7 70 0 0,60,50", "OK idle 0 70 0 - hung_up",
                                     "OK idle 0 70 0 no_answer"};
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/call-ctl6", root);
    snprintf(got, sizeof got, "%s/call-got6", root);
    pid_t pid = fake_call_web(sock, got, st, 5);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 14000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    double t = 14000;
    app_tick(&a, t += 1.1);
    CHECK(a.call_age == 0 && a.call_got == 100 && a.call_heard == 50);
    ui_draw(&a);
    CHECK(link_row_has(C_GREEN) && !link_row_has(C_AMBER));   /* Phone OK  gets 100%  hears 50/s */
    app_tick(&a, t += 1.1);
    CHECK(a.call_age == 4);
    ui_draw(&a);
    CHECK(link_row_has(C_AMBER) && !link_row_has(C_GREEN));   /* Phone: no reply 4s */
    app_tick(&a, t += 1.1);
    CHECK(a.call_got == 60);
    ui_draw(&a);
    CHECK(link_row_has(C_AMBER) && !link_row_has(C_GREEN));   /* Phone gets 60% */
    app_tick(&a, t += 1.1);
    CHECK_STR(a.call_state, "idle");
    CHECK(a.call_age == -1);
    CHECK_STR(a.call_result, "hung up");
    app_tick(&a, t += 1.1);
    CHECK_STR(a.call_result, "no answer");                     /* old style: the result straight after mute */
    CHECK(a.call_age == -1);
    app_shutdown(&a);
    stop_fake(pid);
}

/* jbweb's "remote status": "OK -" or "OK <names>" of the remote uses open; a banner on every screen for each */
static void test_remote_banner_parse(void)
{
    CHECK(app_remote_parse("OK -") == 0);
    CHECK(app_remote_parse("OK shell") == REMOTE_SHELL);
    CHECK(app_remote_parse("OK control shell") == (REMOTE_SHELL | REMOTE_CONTROL));
    CHECK(app_remote_parse("OK control") == REMOTE_CONTROL);
    CHECK(app_remote_parse("OK usb") == REMOTE_USB);
    CHECK(app_remote_parse("OK shell usb control") == (REMOTE_SHELL | REMOTE_CONTROL | REMOTE_USB));
    CHECK(app_remote_parse("OK usbip") == 0);
    CHECK(app_remote_parse("OK serial shell") == REMOTE_SHELL);    /* a name this build doesn't know: ignored */
    CHECK(app_remote_parse("OK shellfish") == 0);
    CHECK(app_remote_parse("ERR") == 0);
    CHECK(app_remote_parse("") == 0);
}

static void test_web_shell_banner_on_every_tab(void)
{
    static app_t a;
    static const char *const st[] = {"OK idle 0 70 0 -"};
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/remote-ctl", root);
    snprintf(got, sizeof got, "%s/remote-got", root);
    fake_remote = "OK shell";
    pid_t pid = fake_call_web(sock, got, st, 1);
    fake_remote = "OK -";
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 12000) == 0);
    a.web_path = sock;
    a.call_poll = 1;
    app_tick(&a, 12000.5);
    CHECK(got_has(got, "remote status\n"));
    CHECK(a.remote == REMOTE_SHELL);
    for (int tab = 0; tab < TAB_COUNT; tab++) {
        ui_draw(&a);
        CHECK(gfx_fb[HDR_H + 3][2] == C_AMBER);
        app_key(&a, KEY_NEXT, 0);
    }
    snprintf(a.call_state, sizeof a.call_state, "connected");   /* with the audio bar: both show */
    ui_draw(&a);
    CHECK(gfx_fb[HDR_H + 3][2] == C_RED);
    CHECK(gfx_fb[HDR_H + 14 + 2 + 3][2] == C_AMBER);
    stop_fake(pid);
    a.remote = REMOTE_CONTROL;                                     /* the screen mirror's keys: the same bar */
    a.call_state[0] = 0;
    ui_draw(&a);
    CHECK(gfx_fb[HDR_H + 3][2] == C_AMBER);
    app_tick(&a, 12001.6);   /* jbweb gone: no banner (nothing known is open) */
    CHECK(a.remote == 0);
    app_shutdown(&a);
}

/* 1-7 jump to the tabs (the tab bar shows the numbers); 8, 9 and 0 don't; while typing they are text */
static void test_number_keys(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 15000) == 0);
    app_tick(&a, 15000.5);
    for (int i = TAB_COUNT - 1; i >= 0; i--) {
        a.sel = 1;
        app_key(&a, KEY_CHAR, (char)('1' + i));
        CHECK(a.tab == (tab_t)i);
        CHECK(a.sel == 0);   /* a new tab starts at its first row */
    }
    app_key(&a, KEY_CHAR, '5');
    app_key(&a, KEY_CHAR, '8');
    app_key(&a, KEY_CHAR, '9');
    app_key(&a, KEY_CHAR, '0');
    CHECK(a.tab == TAB_JOIN);
    app_key(&a, KEY_CHAR, '6');   /* a menu open: digits wait for it to close */
    app_key(&a, KEY_OK, 0);
    CHECK(a.menu);
    app_key(&a, KEY_CHAR, '1');
    CHECK(a.tab == TAB_VLANS);
    app_key(&a, KEY_BACK, 0);
    app_key(&a, KEY_CHAR, '7');   /* the editor: digits are text */
    while (a.sel < SET_SUBNET) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on);
    clear(&a);
    type(&a, "10.9.0.0/24");
    CHECK(a.tab == TAB_SETTINGS);
    CHECK_STR(a.ed.buf, "10.9.0.0/24");
    app_key(&a, KEY_BACK, 0);
    app_key(&a, KEY_CHAR, '3');
    CHECK(a.tab == TAB_WIFI);
    app_shutdown(&a);
}

static int header_has(uint16_t c)
{
    for (int y = 0; y < HDR_H; y++)
        for (int x = 0; x < GFX_W; x++)
            if (gfx_fb[y][x] == c) return 1;
    return 0;
}

/* the strip: one icon per link, coloured by state; I/O only while in use, red for a live mic, shell or control */
static void test_icon_strip(void)
{
    static app_t a;
    char r[64];
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 16000) == 0);
    double t = 16000;
    for (int i = 0; i < 24; i++) app_tick(&a, t += 0.5);   /* the demo daemon settles */
    CHECK(ui_icon_state(&a, "wifi") == LS_UP && ui_icon_state(&a, "lan") == LS_UP);
    CHECK(ui_icon_state(&a, "ap") == LS_UP && ui_icon_state(&a, "ts") == LS_UP);
    static const char *const io[] = {"mic", "cam", "spk", "shell", "control", "usb"};
    for (int i = 0; i < 6; i++) CHECK(ui_icon_state(&a, io[i]) == LS_ABSENT);
    CHECK(ui_icon_state(&a, "bt") == LS_ABSENT);   /* not on this device: not shown */
    ui_draw(&a);
    CHECK(header_has(C_GREEN) && !header_has(C_RED) && !header_has(C_AMBER));

    snprintf(a.call_state, sizeof a.call_state, "connected");   /* a call: mic red, speaker green */
    CHECK(ui_icon_state(&a, "mic") == LS_LIVE && ui_icon_state(&a, "spk") == LS_UP);
    ui_draw(&a);
    CHECK(header_has(C_RED));
    a.call_muted = 1;
    CHECK(ui_icon_state(&a, "mic") == LS_BUSY);
    a.call_state[0] = 0;
    a.remote = REMOTE_SHELL;
    CHECK(ui_icon_state(&a, "shell") == LS_LIVE && ui_icon_state(&a, "control") == LS_ABSENT);
    a.remote = REMOTE_CONTROL;
    CHECK(ui_icon_state(&a, "control") == LS_LIVE && ui_icon_state(&a, "mic") == LS_ABSENT);
    a.remote = REMOTE_USB;
    CHECK(ui_icon_state(&a, "usb") == LS_LIVE && ui_icon_state(&a, "shell") == LS_ABSENT);
    ui_draw(&a);
    CHECK(header_has(C_RED));
    CHECK(gfx_fb[HDR_H + 3][2] == C_AMBER);   /* the USB SHARED bar, alone: first row under the header */
    a.remote = REMOTE_SHELL | REMOTE_USB;      /* stacked under the shell bar */
    ui_draw(&a);
    CHECK(gfx_fb[HDR_H + 3][2] == C_AMBER && gfx_fb[HDR_H + 14 + 2 + 3][2] == C_AMBER);
    a.remote = 0;

    app_key(&a, KEY_CHAR, '4');   /* Tailscale: Enter turns it off, then on (amber while it starts) */
    app_key(&a, KEY_OK, 0);
    CHECK(ui_icon_state(&a, "ts") == LS_OFF);
    ui_draw(&a);
    CHECK(header_has(C_GREY));
    app_key(&a, KEY_OK, 0);
    CHECK(ui_icon_state(&a, "ts") == LS_BUSY);
    ui_draw(&a);
    CHECK(header_has(C_AMBER));
    for (int i = 0; i < 4; i++) app_tick(&a, t += 0.5);
    CHECK(ui_icon_state(&a, "ts") == LS_UP);
    a.sim.ts_broken = 1;   /* a fault: red */
    sim_cmd(&a.sim, t, "ts down", r, sizeof r);
    sim_cmd(&a.sim, t, "ts up", r, sizeof r);
    for (int i = 0; i < 4; i++) app_tick(&a, t += 0.5);
    CHECK(ui_icon_state(&a, "ts") == LS_FAULT);
    ui_draw(&a);
    CHECK(header_has(C_RED));
    app_shutdown(&a);

    /* not --demo and no jumpboxd: says so, and shows nothing as up */
    char path[128];
    snprintf(path, sizeof path, "%s/no-such-ctl", root);
    CHECK(app_init(&a, path, 0, 1000) == 0);
    app_key(&a, KEY_CHAR, '4');
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.msg, HINT_NOSVC);
    CHECK(ui_icon_state(&a, "wifi") == LS_OFF && ui_icon_state(&a, "ts") == LS_OFF);
    app_shutdown(&a);
}

/* saved Wi-Fi: Work-Corp via Phone joins Phone, waits for Tailscale, then switches; no Tailscale: stays on Phone */
static void test_wifi_via(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 17000) == 0);
    double t = 17000;
    app_tick(&a, t += 0.5);
    sim_t *s = &a.sim;
    int work = sim_find(s, "Work-Corp"), phone = sim_find(s, "Phone"), mast = sim_find(s, "Site-Mast-2");
    CHECK(work >= 0 && phone >= 0 && mast >= 0 && s->joined == phone);
    if (work < 0 || phone < 0 || mast < 0) { app_shutdown(&a); return; }
    CHECK_STR(s->saved[work].via, "Phone");
    s->joined = mast;
    app_key(&a, KEY_CHAR, '4');
    app_key(&a, KEY_OK, 0);   /* Tailscale off */
    CHECK(s->ts == TS_OFF);
    app_key(&a, KEY_CHAR, '3');
    while (a.sel < work) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.menu && a.menu_sel == WMENU_CONNECT);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.menu && s->seq == SEQ_VIA);
    CHECK(ui_icon_state(&a, "wifi") == LS_BUSY);
    ui_draw(&a);
    app_tick(&a, t += 2.1);
    CHECK(s->joined == phone && s->seq == SEQ_TS && s->ts == TS_STARTING);   /* on Phone, Tailscale turned on */
    app_tick(&a, t += 1.6);
    CHECK(s->ts == TS_UP && s->seq == SEQ_TARGET);
    app_tick(&a, t += 2.1);
    CHECK(s->seq == SEQ_IDLE && s->joined == work);
    CHECK_STR(s->note, "Joined Work-Corp");
    CHECK(ui_icon_state(&a, "wifi") == LS_UP);

    s->joined = mast;   /* Tailscale never comes up: falls back to the via network */
    s->ts = TS_OFF;
    s->ts_broken = 1;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);
    for (int i = 0; i < 20 && s->seq != SEQ_IDLE; i++) app_tick(&a, t += 0.5);
    CHECK(s->seq == SEQ_IDLE && s->joined == phone);
    CHECK_STR(s->note, "No Tailscale: stayed on Phone");

    app_key(&a, KEY_OK, 0);   /* Via cycles the other saved networks, then none */
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.menu_sel == WMENU_VIA);
    app_key(&a, KEY_OK, 0);
    CHECK(a.menu);
    CHECK_STR(s->saved[work].via, "Home");
    app_key(&a, KEY_OK, 0);
    CHECK_STR(s->saved[work].via, "Site-Mast-2");
    app_key(&a, KEY_OK, 0);
    CHECK_STR(s->saved[work].via, "");
    app_key(&a, KEY_OK, 0);
    CHECK_STR(s->saved[work].via, "Phone");
    app_key(&a, KEY_BACK, 0);

    while (a.sel > phone) app_key(&a, KEY_UP_, 0);   /* Forget needs Enter twice; nothing joins via it after */
    app_key(&a, KEY_OK, 0);
    while (a.menu_sel < WMENU_FORGET) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(s->n_saved == 4);
    CHECK(strstr(a.msg, "Enter again") != NULL);
    app_key(&a, KEY_OK, 0);
    CHECK(s->n_saved == 3 && sim_find(s, "Phone") < 0 && s->joined == -1 && !a.menu);
    CHECK_STR(s->saved[sim_find(s, "Work-Corp")].via, "");

    a.sel = s->n_saved;   /* + Add network: from the scan, or typed */
    app_key(&a, KEY_OK, 0);
    CHECK(a.wadd);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.wadd && sim_find(s, "Cafe-Guest") >= 0 && s->n_scan == 1);
    a.sel = s->n_saved;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* Type a name */
    CHECK(a.ed.on && a.ed.spaces && !a.ed.mask);
    type(&a, "Van");
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on && a.ed.mask);   /* then its password: empty for an open network */
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ed.on && sim_find(s, "Van") >= 0);
    a.sel = sim_find(s, "Van");
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);   /* not seen yet: refused, says why */
    CHECK_STR(a.msg, "Van is not in range");
    app_shutdown(&a);
}

/* Ports (tab 7): one row per physical port the model has; Enter opens the detail, Esc closes it */
static void test_ports(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 18000) == 0);
    app_tick(&a, 18000.5);
    app_key(&a, KEY_CHAR, '2');
    CHECK(a.tab == TAB_PORTS);
    CHECK(sim_port_rows(&a.sim) == PORT_COUNT);
    for (int i = 0; i < PORT_COUNT; i++) CHECK(sim_port_at(&a.sim, i) == i);
    CHECK(sim_port_at(&a.sim, PORT_COUNT) == -1);
    while (a.sel < PORT_COUNT - 1) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_DOWN_, 0);   /* stays on the last row */
    CHECK(a.sel == PORT_COUNT - 1);
    ui_draw(&a);   /* scrolled: the last row is drawn selected */
    CHECK(gfx_fb[BODY_Y + 2 + 8 * 14 + 3][2] == C_PANEL);

    sim_ports(&a.sim, 1);   /* the Lite: no camera row; the rows after it move up */
    CHECK(sim_port_rows(&a.sim) == PORT_COUNT - 1);
    CHECK(sim_port_at(&a.sim, PORT_CAM) == PORT_SD);
    a.sel = 0;
    while (sim_port_at(&a.sim, a.sel) != PORT_GROVE) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.pdet);
    app_key(&a, KEY_CHAR, '1');   /* the detail holds the keys until closed */
    CHECK(a.tab == TAB_PORTS && a.pdet);
    ui_draw(&a);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.pdet && a.tab == TAB_PORTS);
    app_shutdown(&a);
}

/* jumpboxd's wifi / ts / ports replies */
static void test_links_parse(void)
{
    static sim_t s;
    memset(&s, 0, sizeof s);
    CHECK(app_wifi_parse("OK up \"The Wifi\" 77 idle \"\" \"\" \"\" \"The Wifi\" \"\" 77 120 Phone \"\" -1 -1 "
                         "\"Work Corp\" Phone 55 259200", &s) == 0);
    CHECK(s.n_saved == 3 && s.w_state == 2 && s.joined == 0 && s.seq == SEQ_IDLE);
    CHECK_STR(s.saved[0].name, "The Wifi");
    CHECK(s.saved[0].level == 3 && s.saved[1].level == -1 && s.saved[2].level == 2);
    CHECK_STR(s.saved[0].seen, "in range");
    CHECK_STR(s.saved[1].seen, "never");
    CHECK_STR(s.saved[2].via, "Phone");
    CHECK(app_wifi_parse("OK connecting \"\" -1 ts \"Work Corp\" Phone \"\" Phone \"\" -1 7200 \"Work Corp\" Phone 55 -1", &s) == 0);
    CHECK(s.joined == -1 && s.w_state == 1 && s.seq == SEQ_TS && s.seq_to == 1 && s.seq_via == 0);
    CHECK_STR(s.saved[0].seen, "2 h ago");
    CHECK(app_wifi_parse("OK failed \"\" -1 idle \"\" \"\" \"Could not join Phone\" Phone \"\" 70 -1", &s) == 0);
    CHECK(s.w_state == 3 && s.n_saved == 1);
    CHECK_STR(s.note, "Could not join Phone");
    CHECK(app_wifi_parse("OK up \"unterminated", &s) == -1);
    CHECK(app_wifi_parse("OK up x 50 target Gone \"\" \"\"", &s) == 0 && s.seq == SEQ_IDLE);   /* unknown target */

    CHECK(app_scan_parse("OK \"Cafe Guest\" 40 0 DIRECT-printer 20 1", &s) == 0 && s.n_scan == 2);
    CHECK_STR(s.scan[0].name, "Cafe Guest");
    CHECK(s.scan[0].level == 1 && !s.scan[0].secure && s.scan[1].secure && s.scan[1].level == 0);

    CHECK(app_ts_parse("OK Running 100.64.0.2 tail-example.ts.net \"\" \"\" laptop 1 100.64.0.3 "
                       "server 1 100.64.0.6 pc 0 100.64.0.4", &s) == 0);
    CHECK(s.ts == TS_UP && s.n_peer == 3 && s.peer[0].online && !s.peer[2].online);
    CHECK_STR(s.ts_addr, "100.64.0.2");
    CHECK_STR(s.tailnet, "tail-example.ts.net");
    CHECK_STR(s.peer[1].name, "server");
    CHECK(app_ts_parse("OK NeedsLogin \"\" \"\" https://login.tailscale.com/a/1a2b \"\"", &s) == 0 && s.ts == TS_LOGIN);
    CHECK_STR(s.ts_url, "https://login.tailscale.com/a/1a2b");
    CHECK(app_ts_parse("OK Reachable 100.64.0.2 t.ts.net \"\" \"\"", &s) == 0 && s.ts == TS_UP);   /* login server blocked, peers answer */
    CHECK(app_ts_parse("OK Starting \"\" \"\" \"\" \"\"", &s) == 0 && s.ts == TS_STARTING);
    CHECK(app_ts_parse("OK Stopped \"\" \"\" \"\" \"\"", &s) == 0 && s.ts == TS_OFF);
    CHECK(app_ts_parse("OK failed \"\" \"\" \"\" \"failed to connect to local tailscaled\"", &s) == 0 && s.ts == TS_FAULT);
    CHECK_STR(s.ts_err, "failed to connect to local tailscaled");

    CHECK(app_ports_parse("OK eth 2 \"100M full\" usba 0 empty power 2 \"in, charging 71%\"", &s) == 0);
    CHECK(s.port[PORT_ETH].st == LS_UP && s.port[PORT_USBA].st == LS_OFF && s.port[PORT_USBC1].st == LS_ABSENT);
    CHECK_STR(s.port[PORT_POWER].sum, "in, charging 71%");
    CHECK(sim_port_rows(&s) == 3);
    CHECK(app_port_parse("OK \"Device   FT232R\" \"Driver   ftdi_sio\"", &s.port[PORT_USBA]) == 0);
    CHECK(s.port[PORT_USBA].n_det == 2);
    CHECK_STR(s.port[PORT_USBA].det[1], "Driver   ftdi_sio");
}

/* not --demo: a real jumpboxd (fake nmcli/tailscale) over its socket feeds the Wi-Fi, Tailscale and Ports tabs */
static char runlog[160];
static int e_run(char *const argv[], char *out, size_t n)
{
    char all[512] = "";
    for (int i = 0; argv[i]; i++) snprintf(all + strlen(all), sizeof all - strlen(all), "[%s] ", argv[i]);
    FILE *f = fopen(runlog, "a");
    if (f) { fprintf(f, "%s\n", all); fclose(f); }
    out[0] = 0;
    if (strstr(all, "[status] [--json]"))
        snprintf(out, n, "{\"BackendState\": \"Running\", \"Self\": {\"Online\": true, \"TailscaleIPs\": [\"100.64.0.9\"]},"
                 " \"MagicDNSSuffix\": \"t.ts.net\", \"Peer\": {\"k\": {\"DNSName\": \"phone.t.ts.net.\", \"Online\": true,"
                 " \"TailscaleIPs\": [\"100.64.0.10\"]}}}");
    else if (strstr(all, "[DEVICE,TYPE,STATE,CONNECTION]")) snprintf(out, n, "wlan0:wifi:connected:The Wifi\n");
    else if (strstr(all, "[UUID,TYPE]")) snprintf(out, n, "u1:802-11-wireless\nu2:802-11-wireless\n");
    else if (strstr(all, "[show] [u1] [u2]"))
        snprintf(out, n, "connection.id:The Wifi\nconnection.uuid:u1\n802-11-wireless.ssid:The Wifi\n\n"
                         "connection.id:Work Corp\nconnection.uuid:u2\n802-11-wireless.ssid:Work Corp\n");
    else if (strstr(all, "[list]")) snprintf(out, n, "*:The Wifi:77:WPA2:6\n :Cafe Guest:45:WPA2:1\n");
    return 0;
}
static int s_link(const char *d) { (void)d; return 1; }
static int s_chan(const char *w) { (void)w; return 6; }
static int s_inet(const char *d) { return d != NULL; }
static int s_clients(char *l, size_t n) { if (n) l[0] = 0; return 0; }
static int s_reply(int s, const char *g, const char *d) { (void)s; (void)g; (void)d; return 1; }
static int s_ts(void) { return 1; }

static void ticks(app_t *a, double *t, int n)
{
    for (int i = 0; i < n; i++) {
        usleep(60000);
        app_tick(a, *t += 1.1);
    }
}

static int logged(const char *needle)
{
    static char buf[16384];
    FILE *f = fopen(runlog, "r");
    if (!f) return 0;
    buf[fread(buf, 1, sizeof buf - 1, f)] = 0;
    fclose(f);
    return strstr(buf, needle) != NULL;
}

static void test_real_links(void)
{
    char d[80], etc[96], sock[96], cmd[512];
    snprintf(d, sizeof d, "%s/links", root);
    snprintf(etc, sizeof etc, "%s/etc", d);
    snprintf(sock, sizeof sock, "%s/run/ctl", d);
    snprintf(runlog, sizeof runlog, "%s/runlog", d);
    snprintf(cmd, sizeof cmd, "mkdir -p %s/etc %s/var && printf 'ssid=JumpBox-L\\npsk=Secr3tPassW0\\n' > %s/jumpbox.conf",
             d, d, etc);
    if (system(cmd)) exit(1);
    pid_t pid = fork();
    if (pid == 0) {
        static const jbd_env_t env = {s_link, s_chan, s_inet, s_clients, s_reply, s_ts, NULL, e_run};
        char var[128], run[128];
        snprintf(var, sizeof var, "%s/var", d);
        snprintf(run, sizeof run, "%s/run", d);
        jbd_test_env(&env);
        jbd_t *j = jbd_open(etc, var, run, 1);
        if (!j || jbd_listen(j, sock)) _exit(1);
        for (int i = 0; i < 300; i++) { jbd_serve(j, 50); jbd_tick(j, 5000 + i * 0.1); }
        _exit(0);
    }
    static app_t a;
    double t = 4000;
    put_bl("100\n");
    for (int i = 0; i < 50 && access(sock, F_OK); i++) usleep(20000);
    CHECK(app_init(&a, sock, 0, t) == 0);
    a.call_poll = 0;
    ticks(&a, &t, 3);
    sim_t *s = &a.sim;
    CHECK(s->n_saved == 2 && s->joined == 0 && s->w_state == 2);
    CHECK(ui_icon_state(&a, "wifi") == LS_UP && ui_icon_state(&a, "ts") == LS_UP);
    CHECK(s->n_peer == 1 && !strcmp(s->peer[0].name, "phone"));
    for (int tab = 0; tab < TAB_COUNT; tab++) { a.tab = (tab_t)tab; a.sel = 0; ui_draw(&a); }

    /* + Add network: the scan, then a masked password with a space; the daemon gets both quoted */
    app_key(&a, KEY_CHAR, '3');
    a.sel = s->n_saved;
    app_key(&a, KEY_OK, 0);
    CHECK(a.wadd);
    ticks(&a, &t, 2);
    CHECK(s->n_scan == 1 && !strcmp(s->scan[0].name, "Cafe Guest") && s->scan[0].secure);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on && a.ed.mask && a.ed.spaces);
    type(&a, "pass word!");
    ui_draw(&a);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ed.on && !a.wadd);
    ticks(&a, &t, 1);
    CHECK(logged("[ssid] [Cafe Guest] [wifi-sec.key-mgmt] [wpa-psk] [wifi-sec.psk] [pass word!]"));

    /* a saved network's menu: Connect sends its quoted name */
    a.sel = 1;
    app_key(&a, KEY_OK, 0);
    CHECK(a.menu);
    app_key(&a, KEY_OK, 0);
    ticks(&a, &t, 1);
    CHECK(logged("[connection] [up] [uuid] [u2]"));

    app_key(&a, KEY_CHAR, '4');   /* Tailscale: Enter turns it off */
    app_key(&a, KEY_OK, 0);
    ticks(&a, &t, 1);
    CHECK(logged("[tailscale] [down]"));

    app_key(&a, KEY_CHAR, '2');   /* Ports: rows from jumpboxd, Enter opens one */
    ticks(&a, &t, 1);
    CHECK(sim_port_rows(s) > 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.pdet && !strstr(a.msg, "Prototype"));
    ticks(&a, &t, 1);
    ui_draw(&a);
    app_shutdown(&a);
    kill(pid, SIGTERM);
    waitpid(pid, NULL, 0);
}

int main(void)
{
    snprintf(root, sizeof root, "/tmp/jb-screen-XXXXXX");
    if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    char cmd[256];
    snprintf(cmd, sizeof cmd, "mkdir -p %s/sys/class/backlight/backlight", root);
    if (system(cmd)) return 1;
    snprintf(bl_path, sizeof bl_path, "%s%s", root, POWER_BACKLIGHT);
    power_root = root;

    test_status_parse();
    test_qr_payload();
    test_conn_hint();
    test_socket();
    test_timeout_dim_off();
    test_backlight_start_levels();
    test_toggle_profile();
    test_status_actions();
    test_call_ring_and_screen();
    test_call_volume_keys_and_esc_hangs_up();
    test_red_bar_when_connected_any_tab();
    test_web_call_connecting_opens_call_screen();
    test_status_poll_silent_when_down();
    test_call_screen_releases_after_end();
    test_call_enter_toggles_mic();
    test_call_link_token();
    test_remote_banner_parse();
    test_bt();
    test_web_shell_banner_on_every_tab();
    test_settings_rows();
    test_safe_mode_row();
    test_web_row();
    test_settings_edit();
    test_vlan_edit();
    test_number_keys();
    test_icon_strip();
    test_wifi_via();
    test_ports();
    test_links_parse();
    test_real_links();

    snprintf(cmd, sizeof cmd, "rm -rf %s", root);
    if (system(cmd)) return 1;
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    printf("all screen tests passed\n");
    return 0;
}
