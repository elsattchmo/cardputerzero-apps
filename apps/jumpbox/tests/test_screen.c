/* Unit tests for the screen app: status parsing, QR payload, socket hints, screen timeout, profile toggle.
 * The daemon is the in-process dry-run jbd that --demo uses. */
#define _GNU_SOURCE
#include "../src/screen/app.h"
#include "../src/screen/conn.h"
#include "../src/common/power.h"
#include "../src/common/settings.h"
#include "../../linkprobe/src/platform/plat.h"
#include "ui/gfx.h"
#include "ui/tabs.h"
#include "cydscreen/app/views.h"

#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_STR(a, b) do { if (strcmp((a), (b))) { printf("FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); failures++; } } while (0)

static char root[64], bl_path[160];
static void tap(app_t *a, int x, int y) { app_touch(a, 1, x, y); app_touch(a, 0, x, y); }   /* a touch tap */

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
    /* the uplink kinds jumpboxd names, whole */
    jb_status_parse("OK ap=1 uplink=phone-hotspot err=-", &s);
    CHECK_STR(s.uplink, "phone-hotspot");
    CHECK_STR(jb_uplink_label(s.uplink), "phone hotspot");
    jb_status_parse("OK ap=1 uplink=phone-bt err=-", &s);
    CHECK_STR(jb_uplink_label(s.uplink), "phone Bluetooth");
    CHECK(s.phone_bt[0] == 0);
    jb_status_parse("OK ap=0 phone_bt=10.112.125.217 err=-", &s);   /* cp0 on the phone's Bluetooth tether */
    CHECK_STR(s.phone_bt, "10.112.125.217");
    jb_status_parse("OK ap=0 phone_bt=- err=-", &s);
    CHECK(s.phone_bt[0] == 0);
    CHECK_STR(jb_uplink_label("wired"), "Ethernet");
    CHECK(jb_uplink_label("none") == NULL && jb_uplink_label("") == NULL);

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
    a.tab = TAB_STATUS;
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
    a.tab = TAB_STATUS;   /* Right below switches tabs (on Connections it moves over the tiles) */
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
    a.tab = TAB_STATUS;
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
                                       "Tailscale routes", "Auto-find", "Via wait", "Wi-Fi power save", "Uplink order",
                                       "CPU", "Tabs", "Wi-Fi radio", "Bluetooth radio", "Wi-Fi name", "Wi-Fi password",
                                       "Hotspot subnet", "Web address", "Web password", "Set up", "Firewall safe mode",
                                       "Screen PIN", "Low power"};
    CHECK(SET_COUNT == 22);
    for (int i = 0; i < SET_COUNT && i < 22; i++) CHECK_STR(set_names[i], want[i]);
    CHECK(SET_WEBURL == SET_SUBNET + 1 && SET_SETUP == SET_FWSAFE - 1 && SET_PIN == SET_FWSAFE + 1 && SET_LOWPOWER == SET_COUNT - 1);
    CHECK(SET_NUM == SET_ORDER && SET_WPS == SET_NUM - 1);   /* Via wait and power save are numbers in set[], the order is text */
}

/* Settings: the radio rows read On/Off from the status line; Off to On at once, On asks first (Enter again) */
static void test_radio_rows(void)
{
    static app_t a;
    static jb_status_t st;
    char v[32];
    jb_status_parse("OK ap=1 routing=0 wifi_radio=1 bt_radio=0 err=-", &st);
    CHECK(st.wifi_radio == 1 && st.bt_radio == 0);
    jb_status_parse("OK ap=1 err=-", &st);
    CHECK(st.wifi_radio == -1 && st.bt_radio == -1);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 26000) == 0);
    app_tick(&a, 26000.5);
    a.st.wifi_radio = 1;
    a.st.bt_radio = 0;
    ui_set_value(&a, SET_WRADIO, v, sizeof v);
    CHECK_STR(v, "On");
    ui_set_value(&a, SET_BRADIO, v, sizeof v);
    CHECK_STR(v, "Off");
    app_key(&a, KEY_CHAR, '8');
    while (a.sel < SET_WRADIO) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* On: asks, sends nothing */
    CHECK(a.del_confirm && a.sim.wifi_radio == 1);
    CHECK_STR(a.msg, "Enter again: Wi-Fi off stops hotspot+phones");
    app_key(&a, KEY_OK, 0);
    CHECK(a.sim.wifi_radio == 0 && a.st.wifi_radio == 0 && !a.del_confirm);
    app_key(&a, KEY_OK, 0);   /* Off: on at once */
    CHECK(a.sim.wifi_radio == 1 && a.st.wifi_radio == 1);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);   /* another key cancels the ask */
    app_key(&a, KEY_UP_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.sim.wifi_radio == 1 && a.del_confirm);
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.sel == SET_BRADIO);
    app_key(&a, KEY_OK, 0);   /* Bluetooth is demo-on at start: ask first */
    CHECK_STR(a.msg, "Enter again: Bluetooth off drops the phone");
    CHECK(a.sim.bt_radio == 1);
    app_key(&a, KEY_OK, 0);
    CHECK(a.sim.bt_radio == 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.sim.bt_radio == 1);
    ui_draw(&a);
    app_shutdown(&a);
}

/* Settings: Via wait, Wi-Fi power save and CPU show jumpboxd's values and Enter changes them; Tabs opens its editor */
static void test_settings_power_tabs(void)
{
    static app_t a;
    char r[128], v[80], want[96];
    int n = app_ntabs() - 1;   /* 8 (no CYD tab here); 9 with the Mesh add-on (the private suite) */
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 24000) == 0);
    app_tick(&a, 24000.5);
    CHECK(a.set[SET_VIA] == 45 && a.set[SET_WPS] == 1);
    CHECK_STR(a.gov, "ondemand");
    ui_set_value(&a, SET_VIA, v, sizeof v);
    CHECK_STR(v, "45 s");
    ui_set_value(&a, SET_WPS, v, sizeof v);
    CHECK_STR(v, "on");
    ui_set_value(&a, SET_GOV, v, sizeof v);
    CHECK_STR(v, "ondemand");
    ui_set_value(&a, SET_TABS, v, sizeof v);
    snprintf(want, sizeof want, "%d of %d shown", n, n);
    CHECK_STR(v, want);
    app_key(&a, KEY_CHAR, '8');
    while (a.sel < SET_VIA) app_key(&a, KEY_DOWN_, 0);
    ui_draw(&a);
    app_key(&a, KEY_OK, 0);   /* 45 -> 60 */
    CHECK(app_cmd(&a, "get via_wait", r, sizeof r) == 0);
    CHECK_STR(r, "60");
    CHECK(a.set[SET_VIA] == 60);
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.sel == SET_WPS);
    app_key(&a, KEY_OK, 0);
    CHECK(app_cmd(&a, "get wlan_powersave", r, sizeof r) == 0);
    CHECK_STR(r, "0");
    CHECK(a.set[SET_WPS] == 0);
    ui_set_value(&a, SET_WPS, v, sizeof v);
    CHECK_STR(v, "off");
    app_key(&a, KEY_OK, 0);
    CHECK(a.set[SET_WPS] == 1);
    while (a.sel < SET_GOV) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* ondemand -> conservative -> powersave -> ondemand */
    CHECK(app_cmd(&a, "get cpu_governor", r, sizeof r) == 0);
    CHECK_STR(r, "conservative");
    CHECK_STR(a.gov, "conservative");
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.gov, "powersave");
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.gov, "ondemand");

    /* Tabs: hide Wi-Fi (it goes under the shown ones), move Tailscale up, Esc writes the list */
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.sel == SET_TABS);
    app_key(&a, KEY_OK, 0);
    CHECK(a.tabed && a.tabed_n == n && a.tabed_on == n && a.tabed_sel == 0);
    ui_draw(&a);
    app_key(&a, KEY_CHAR, '3');   /* the editor holds the keys: no tab switch */
    CHECK(a.tab == TAB_SETTINGS && a.tabed);
    for (int i = 0; i < 3; i++) app_key(&a, KEY_DOWN_, 0);
    CHECK(a.tabed_tab[a.tabed_sel] == TAB_WIFI);
    app_key(&a, KEY_OK, 0);
    CHECK(a.tabed_on == n - 1 && a.tabed_tab[n - 1] == TAB_WIFI && a.tabed_sel == n - 1);
    while (a.tabed_sel > 3) app_key(&a, KEY_UP_, 0);
    CHECK(a.tabed_tab[a.tabed_sel] == TAB_TS && a.tabed_sel == 3);
    app_key(&a, KEY_CHAR, '[');
    CHECK(a.tabed_tab[2] == TAB_TS && a.tabed_tab[3] == TAB_PORTS && a.tabed_sel == 2);
    ui_draw(&a);
    while (a.tabed_sel > 0) app_key(&a, KEY_UP_, 0);
    app_key(&a, KEY_OK, 0);   /* Connections can't be hidden, nor moved */
    app_key(&a, KEY_CHAR, ']');
    CHECK(a.tabed_on == n - 1 && a.tabed_tab[0] == TAB_CONN && a.tabed_sel == 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_CHAR, '[');   /* nor passed */
    CHECK(a.tabed_tab[0] == TAB_CONN && a.tabed_tab[1] == TAB_STATUS);
    while (a.tabed_tab[a.tabed_sel] != TAB_SETTINGS) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* Settings neither hidden */
    CHECK(a.tabed_on == n - 1 && a.tabed_tab[6] == TAB_SETTINGS);
    while (a.tabed_sel < n - 2) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_CHAR, ']');   /* the last shown: ] doesn't move it among the hidden */
    CHECK(a.tabed_tab[n - 1] == TAB_WIFI && a.tabed_sel == n - 2);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.tabed && a.tab == TAB_SETTINGS && a.sel == SET_TABS);
    CHECK(app_cmd(&a, "get tabs", r, sizeof r) == 0);
    snprintf(want, sizeof want, "conn,status,ts,ports,join,vlans,settings%s", n > 8 ? ",mesh" : "");
    CHECK_STR(r, want);
    CHECK_STR(a.tabs, want);
    ui_set_value(&a, SET_TABS, v, sizeof v);
    snprintf(want, sizeof want, "%d of %d shown", n - 1, n);
    CHECK_STR(v, want);

    /* opened again: Wi-Fi under the shown ones; shown again it goes last; Esc with no change writes nothing */
    app_key(&a, KEY_OK, 0);
    CHECK(a.tabed && a.tabed_on == n - 1 && a.tabed_tab[n - 1] == TAB_WIFI);
    CHECK(app_cmd(&a, "set tabs conn,settings", r, sizeof r) == 0);   /* behind the editor's back */
    app_key(&a, KEY_BACK, 0);
    CHECK(app_cmd(&a, "get tabs", r, sizeof r) == 0);
    CHECK_STR(r, "conn,settings");
    app_tick(&a, 24011);   /* the settings poll reads it */
    app_key(&a, KEY_OK, 0);
    CHECK(a.tabed_on == 2 && a.tabed_n == n);
    while (a.tabed_tab[a.tabed_sel] != TAB_WIFI) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.tabed_on == 3 && a.tabed_sel == 2);

    /* touch: Up / Down buttons on the selected row */
    ui_set_touch(1);
    int up = -1, upx = 0;
    for (int y = ui_body_y(); y < FTR_Y && up < 0; y++)
        for (int x = 0; x < GFX_W && up < 0; x += 4) {
            ui_hit_t k = ui_hit(&a, x, y);
            if (k.kind == HIT_BUTTON && k.index == '[') up = y, upx = x;
        }
    CHECK(up > 0);
    int moved = a.tabed_tab[2];
    tap(&a, upx + 2, up + 2);
    CHECK(a.tabed && a.tabed_tab[1] == moved && a.tabed_sel == 1);
    /* no Esc key on the CYD: Done saves and closes, as Esc does */
    int dy = -1, dx = 0;
    for (int y = ui_body_y(); y < GFX_H && dy < 0; y++)
        for (int x = 0; x < GFX_W && dy < 0; x += 4) {
            ui_hit_t k = ui_hit(&a, x, y);
            if (k.kind == HIT_BUTTON && k.index == 0) dy = y, dx = x;
        }
    CHECK(dy > 0 && ui_hit(&a, dx + 43, dy + 29).kind == HIT_BUTTON);   /* 30 px tall, 44+ wide */
    tap(&a, dx + 2, dy + 2);
    CHECK(!a.tabed && a.tab == TAB_SETTINGS);
    CHECK(app_cmd(&a, "get tabs", r, sizeof r) == 0);
    CHECK_STR(r, "conn,wifi,settings");
    app_key(&a, KEY_OK, 0);   /* again: hide Wi-Fi with a tap on its row, then Done */
    CHECK(a.tabed && a.tabed_tab[1] == TAB_WIFI);
    int wy = -1;
    for (int y = ui_body_y(); y < FTR_Y && wy < 0; y++) {
        ui_hit_t k = ui_hit(&a, 20, y);
        if (k.kind == HIT_ROW && k.index == 1) wy = y;
    }
    tap(&a, 20, wy + 2);
    CHECK(a.tabed && a.tabed_on == 2);
    tap(&a, dx + 2, dy + 2);
    CHECK(!a.tabed);
    CHECK(app_cmd(&a, "get tabs", r, sizeof r) == 0);
    CHECK_STR(r, "conn,settings");
    ui_set_touch(0);
    app_shutdown(&a);
}

/* Firewall safe mode: two Enters on its row (any other key in between cancels); jumpboxd decides who may (the demo's
 * in-process daemon has no socket peer, so it refuses: the toast shows why) */
static void test_safe_mode_row(void)
{
    static app_t a;
    CHECK(app_init(&a, NULL, 1, 5000) == 0);
    app_key(&a, KEY_CHAR, '8');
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
    jb_web_name("cp0", "10.50.0.64/28", o, sizeof o);
    CHECK_STR(o, "cp0.local or 10.50.0.65");
    jb_web_name("my-cp0.lan", "", o, sizeof o);
    CHECK_STR(o, "my-cp0.local or 10.77.0.1");
    jb_web_url("", o, sizeof o);
    CHECK_STR(o, "http://10.77.0.1:8780");
    jb_web_url("nonsense", o, sizeof o);
    CHECK_STR(o, "http://10.77.0.1:8780");
    jb_full_mask("10.77.0.1/24", o, sizeof o);   /* masks shown in full, never /24 */
    CHECK_STR(o, "10.77.0.1 255.255.255.0");
    jb_full_mask("10.50.0.65/26", o, sizeof o);
    CHECK_STR(o, "10.50.0.65 255.255.255.192");
    jb_full_mask("10.0.0.1/0", o, sizeof o);
    CHECK_STR(o, "10.0.0.1 0.0.0.0");
    jb_full_mask("dhcp", o, sizeof o);
    CHECK_STR(o, "dhcp");
    jb_full_mask("10.0.0.1/33", o, sizeof o);
    CHECK_STR(o, "10.0.0.1/33");
    jb_full_mask("eth0     192.0.2.40/24", o, sizeof o);   /* a port's detail line from jumpboxd */
    CHECK_STR(o, "eth0     192.0.2.40 255.255.255.0");
    jb_full_mask("a/24 b", o, sizeof o);
    CHECK_STR(o, "a/24 b");
    char tiny[12];
    jb_full_mask("10.0.0.1/24", tiny, sizeof tiny);   /* cut short, still terminated */
    CHECK(strlen(tiny) == sizeof tiny - 1);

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
    CHECK(app_ntabs() == 9 && TAB_COUNT == 9);   /* the built-in tabs (CYD hidden here), no add-on */
    app_key(&a, KEY_PREV, 0);   /* Connections -> Settings, wrapping */
    CHECK(a.tab == TAB_SETTINGS);
    while (a.sel < SET_WEBURL) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* its name can be changed */
    CHECK(a.ed.on && !a.ed.buf[0]);
    type(&a, "Van.local");
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ed.on);
    app_tick(&a, 5001);
    {
        char v[96];
        CHECK_STR(a.web_name, "van");
        ui_set_value(&a, SET_WEBURL, v, sizeof v);
        CHECK_STR(v, "van.local or 10.77.0.1");
        app_key(&a, KEY_OK, 0);
        CHECK_STR(a.ed.buf, "van");
        clear(&a);
        app_key(&a, KEY_OK, 0);   /* empty: the device's own name again */
        app_tick(&a, 5002);
        CHECK(!a.ed.on && !a.web_name[0]);
        ui_set_value(&a, SET_WEBURL, v, sizeof v);
        CHECK_STR(v, "cp0.local or 10.77.0.1");
    }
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
    app_key(&a, KEY_CHAR, '7');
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
    CHECK(a.tab == TAB_CONN);
    app_key(&a, KEY_CHAR, '2');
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
        app_key(&a, KEY_BACK, 0);   /* Esc: home, Connections */
        CHECK(a.tab == TAB_CONN && a.sel == 0);
        app_key(&a, KEY_CHAR, '2');
    }
    /* the core job: Enter on the Hotspot row, and H from any tab, switch hotspot + routing */
    while (a.sel < 2) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);   /* clients on it: the second press turns it off */
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_STATUS && a.st.ap == 0 && a.st.routing == 0);
    static const tab_t from[3] = {TAB_PORTS, TAB_SETTINGS, TAB_JOIN};
    for (int i = 0; i < 3; i++) {
        a.tab = from[i];
        a.sel = 0;
        app_key(&a, KEY_CHAR, i % 2 ? 'H' : 'h');
        if (i % 2) app_key(&a, KEY_CHAR, 'H');   /* off with clients: asks, the second press turns it off */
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
    app_key(&a, KEY_OK, 0);   /* JumpBox: off (clients on it: asks, then the second Enter) */
    app_key(&a, KEY_OK, 0);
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
    app_key(&a, KEY_CHAR, '8');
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
    app_key(&a, KEY_CHAR, '7');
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
static const char *fake_token;              /* its "setup token" reply; NULL: "OK tok<n>", a new one each time */
static const char *fake_progress = "OK -";  /* its "setup progress" reply */
static int fake_keep;                       /* 1: one connection takes many lines (a fake jumpboxd) */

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
        int i = 0, tokens = 0;
        for (;;) {
            int c = accept(ls, NULL, NULL);
            char b[256] = "";
            if (c < 0) _exit(1);
            for (; read(c, b, sizeof b - 1) > 0; memset(b, 0, sizeof b)) {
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
                if (!strncmp(b, "setup token", 11) && fake_token) snprintf(r, sizeof r, "%s\n", fake_token);
                else if (!strncmp(b, "setup token", 11)) snprintf(r, sizeof r, "OK tok%d\n", ++tokens);
                if (!strncmp(b, "setup progress", 14)) snprintf(r, sizeof r, "%s\n", fake_progress);
                if (!strncmp(b, "get screen_timeout", 18)) snprintf(r, sizeof r, "OK 60\n");
                if (write(c, r, strlen(r)) < 0) _exit(1);
                if (!fake_keep) break;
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

static int got_count(const char *got_path, const char *needle)   /* lines that start with needle */
{
    static char b[1 << 18];
    FILE *f = fopen(got_path, "r");
    if (!f) return 0;
    size_t n = fread(b, 1, sizeof b - 1, f);
    b[n] = 0;
    fclose(f);
    int k = 0;
    for (const char *p = b; (p = strstr(p, needle)); p++) k += p == b || p[-1] == '\n';
    return k;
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
    a.tab = TAB_STATUS;   /* the Status rows (the app opens on Connections) */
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
    for (int on = 0; on < 2; on++) {   /* the bar's Yes / No taps, also over a dialog that holds the keys */
        ui_set_touch(on);
        a.tab = TAB_CONN;
        a.conn_usb = on;   /* a notice: its tap target covers the screen */
        int yx = -1, nx = -1, by = HDR_H + 3;
        for (int x = 0; x < GFX_W; x++) {
            ui_hit_t k = ui_hit(&a, x, by);
            if (k.kind == HIT_BUTTON && k.index == 'y' && yx < 0) yx = x;
            if (k.kind == HIT_BUTTON && k.index == 'n' && nx < 0) nx = x;
        }
        CHECK(yx > 0 && nx > yx);
        if (on) {   /* touch: 30 px tall, each button at least 44 px wide */
            int yw = 0, nw = 0;
            for (int x = 0; x < GFX_W; x++) {
                ui_hit_t k = ui_hit(&a, x, HDR_H + 29);
                yw += k.kind == HIT_BUTTON && k.index == 'y';
                nw += k.kind == HIT_BUTTON && k.index == 'n';
            }
            CHECK(yw >= 44 && nw >= 44);
            ui_hit_t k = ui_hit(&a, nx + 5, HDR_H + 30);
            CHECK(!(k.kind == HIT_BUTTON && k.index == 'n'));
        }
        unlink(got);
        tap(&a, yx + 5, by);
        CHECK(got_has(got, "bt confirm 1\n") && !got_has(got, "bt confirm 0\n"));
        unlink(got);
        tap(&a, nx + 5, by);
        CHECK(got_has(got, "bt confirm 0\n") && !got_has(got, "bt confirm 1\n"));
        a.conn_usb = 0;
    }
    ui_set_touch(0);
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
    a.tab = TAB_STATUS;   /* the Status rows (the app opens on Connections) */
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
    a.tab = TAB_STATUS;   /* the Status rows (the app opens on Connections) */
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
    int shown[APP_SHOWN_MAX], ns = app_shown(&a, shown);   /* the built-ins but CYD (no backend here) */
    CHECK(ns == TAB_COUNT - 1);
    for (int i = ns - 1; i >= 0; i--) {
        a.sel = 1;
        app_key(&a, KEY_CHAR, (char)('1' + i));
        CHECK(a.tab == (tab_t)shown[i]);
        CHECK(a.sel == 0);   /* a new tab starts at its first row */
    }
    app_key(&a, KEY_CHAR, '6');
    app_key(&a, KEY_CHAR, '9');   /* no add-on: no 9th tab */
    app_key(&a, KEY_CHAR, '0');
    CHECK(a.tab == TAB_JOIN);
    app_key(&a, KEY_CHAR, '7');   /* a menu open: digits wait for it to close */
    app_key(&a, KEY_OK, 0);
    CHECK(a.menu);
    app_key(&a, KEY_CHAR, '1');
    CHECK(a.tab == TAB_VLANS);
    app_key(&a, KEY_BACK, 0);
    app_key(&a, KEY_CHAR, '8');   /* the editor: digits are text */
    while (a.sel < SET_SUBNET) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on);
    clear(&a);
    type(&a, "10.9.0.0/24");
    CHECK(a.tab == TAB_SETTINGS);
    CHECK_STR(a.ed.buf, "10.9.0.0/24");
    app_key(&a, KEY_BACK, 0);
    app_key(&a, KEY_CHAR, '4');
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

    app_key(&a, KEY_CHAR, '5');   /* Tailscale: Enter turns it off, then on (amber while it starts) */
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);    /* the confirm: Turn off */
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
    app_key(&a, KEY_CHAR, '5');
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
    app_key(&a, KEY_CHAR, '5');
    app_key(&a, KEY_OK, 0);   /* Tailscale off, confirmed */
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(s->ts == TS_OFF);
    app_key(&a, KEY_CHAR, '4');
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
    /* the add list's Back: touch only (the CYD has no Esc key); keys and touch-off drawing unchanged */
    a.sel = s->n_saved;
    app_key(&a, KEY_OK, 0);
    CHECK(a.wadd);
    for (int touch = 0; touch < 2; touch++) {
        ui_set_touch(touch);
        int by = -1, bx = 0;
        for (int y = ui_body_y(); y < GFX_H && by < 0; y++)
            for (int x = 0; x < GFX_W && by < 0; x += 4) {
                ui_hit_t k = ui_hit(&a, x, y);
                if (k.kind == HIT_BUTTON && k.index == 0) by = y, bx = x;
            }
        CHECK(touch ? by > 0 && ui_hit(&a, bx + 43, by + 29).kind == HIT_BUTTON : by < 0);
        if (touch) tap(&a, bx + 2, by + 2);
    }
    ui_set_touch(0);
    CHECK(!a.wadd && a.tab == TAB_WIFI);
    a.sel = s->n_saved;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* Type a name */
    CHECK(a.ed.on && a.ed.spaces && !a.ed.mask);
    type(&a, "Van");
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on && !a.ed.mask);   /* then its password, shown as typed: empty for an open network */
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
    app_key(&a, KEY_CHAR, '3');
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
    app_key(&a, KEY_CHAR, '2');   /* the detail holds the keys until closed */
    CHECK(a.tab == TAB_PORTS && a.pdet);
    ui_draw(&a);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.pdet && a.tab == TAB_PORTS);
    app_shutdown(&a);
}

/* a saved network's menu: Auto-join toggles "wifi auto"; a via network only says why not */
static void test_wifi_autojoin(void)
{
    static app_t a;
    char v[96];
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 27000) == 0);
    sim_t *s = &a.sim;
    int home = sim_find(s, "Home"), work = sim_find(s, "Work-Corp");
    CHECK(s->saved[home].autojoin == 1);
    app_key(&a, KEY_CHAR, '4');
    while (a.sel < home) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    while (a.menu_sel < WMENU_AUTO) app_key(&a, KEY_DOWN_, 0);
    ui_draw(&a);
    app_key(&a, KEY_OK, 0);
    CHECK(s->saved[home].autojoin == 0 && a.menu);
    app_key(&a, KEY_OK, 0);
    CHECK(s->saved[home].autojoin == 1);
    app_key(&a, KEY_BACK, 0);
    while (a.sel > work) app_key(&a, KEY_UP_, 0);
    while (a.sel < work) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    while (a.menu_sel < WMENU_AUTO) app_key(&a, KEY_DOWN_, 0);
    ui_draw(&a);
    a.msg[0] = 0;
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.msg, "joins through Phone: connect by hand");
    CHECK(s->saved[work].autojoin == 1);   /* untouched: nothing was sent */
    CHECK(app_cmd(&a, "wifi auto Work-Corp 0", v, sizeof v) == -1);
    CHECK_STR(v, "joins through Phone: connect by hand");
    app_shutdown(&a);
}

/* jumpboxd's wifi / ts / ports replies */
static void test_links_parse(void)
{
    static sim_t s;
    memset(&s, 0, sizeof s);
    CHECK(app_wifi_parse("OK up \"The Wifi\" 77 idle \"\" \"\" \"\" \"The Wifi\" \"\" 77 120 0 1 Phone \"\" -1 -1 0 1 "
                         "\"Work Corp\" Phone 55 259200 0 0", &s) == 0);
    CHECK(s.n_saved == 3 && s.w_state == 2 && s.joined == 0 && s.seq == SEQ_IDLE);
    CHECK_STR(s.saved[0].name, "The Wifi");
    CHECK(s.saved[0].level == 3 && s.saved[1].level == -1 && s.saved[2].level == 2);
    CHECK_STR(s.saved[0].seen, "in range");
    CHECK_STR(s.saved[1].seen, "never");
    CHECK_STR(s.saved[2].via, "Phone");
    CHECK(app_wifi_parse("OK connecting \"\" -1 ts \"Work Corp\" Phone \"\" Phone \"\" -1 7200 0 1 \"Work Corp\" Phone 55 -1 0 0", &s) == 0);
    CHECK(s.joined == -1 && s.w_state == 1 && s.seq == SEQ_TS && s.seq_to == 1 && s.seq_via == 0);
    CHECK_STR(s.saved[0].seen, "2 h ago");
    CHECK(app_wifi_parse("OK failed \"\" -1 idle \"\" \"\" \"Could not join Phone\" Phone \"\" 70 -1 0 1", &s) == 0);
    CHECK(s.w_state == 3 && s.n_saved == 1);
    CHECK_STR(s.note, "Could not join Phone");
    CHECK(app_wifi_parse("OK up \"unterminated", &s) == -1);
    CHECK(app_wifi_parse("OK up \"The Wifi\" 77 idle \"\" \"\" \"\" Home \"\" 77 120 0 0 Away \"\" -1 5 1 1", &s) == 0);
    CHECK(s.saved[0].autojoin == 0 && s.saved[1].autojoin == 1);
    CHECK(app_wifi_parse("OK up x 50 idle \"\" \"\" \"\" Home \"\" 77 120", &s) == -1);   /* the old four-field entry */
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
    else if (strstr(all, "[UUID,TYPE,NAME]")) snprintf(out, n, "u1:802-11-wireless\nu2:802-11-wireless\n");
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
    CHECK(a.setup.wifi_read == 1 && !a.setup.screen);   /* "wifi read" heard; Wi-Fi saved: no Set up page */

    /* + Add network: the scan, then a password (shown as typed) with a space; the daemon gets both quoted */
    app_key(&a, KEY_CHAR, '4');
    a.sel = s->n_saved;
    app_key(&a, KEY_OK, 0);
    CHECK(a.wadd);
    ticks(&a, &t, 2);
    CHECK(s->n_scan == 1 && !strcmp(s->scan[0].name, "Cafe Guest") && s->scan[0].secure);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ed.on && !a.ed.mask && a.ed.spaces);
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

    app_key(&a, KEY_CHAR, '5');   /* Tailscale: Enter turns it off (confirmed), on its own link */
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    ticks(&a, &t, 1);
    CHECK(logged("[tailscale] [down]"));

    app_key(&a, KEY_CHAR, '3');   /* Ports: rows from jumpboxd, Enter opens one */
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

/* ---------------- the Tailscale tab ---------------- */

static int row_of(const app_t *a, int want)   /* the Tailscale tab's row index of TSR_* want, -1 not shown */
{
    int r[TSR_END], n = ts_rows(&a->sim, r);
    for (int i = 0; i < n; i++)
        if (r[i] == want) return i;
    return -1;
}

static void ts_demo(app_t *a, double t)
{
    put_bl("100\n");
    CHECK(app_init(a, NULL, 1, t) == 0);
    a->call_poll = 0;
    app_key(a, KEY_CHAR, '5');
    app_tick(a, t + 0.5);
    CHECK(a->tab == TAB_TS);
}

/* rows by state: NeedsLogin shows Log in, Running the switches; ts info from sim round-trips into the fields */
static void test_ts_rows(void)
{
    static app_t a;
    int r[TSR_END];
    ts_demo(&a, 18000);
    CHECK_STR(a.sim.ts_host, "jumpbox-demo");
    CHECK(a.sim.ts_offer == 0 && a.sim.ts_routes == 1 && a.sim.ts_dns == 1 && a.sim.ts_serve == 0);
    CHECK(a.sim.n_ipeer == 4 && !a.sim.ts_exit[0]);
    static const int up[] = {TSR_POWER, TSR_EXIT, TSR_OFFER, TSR_ROUTES, TSR_DNS, TSR_HOST, TSR_SERVE, TSR_LOGOUT};
    CHECK(ts_rows(&a.sim, r) == 8 && !memcmp(r, up, sizeof up));
    ui_draw(&a);
    a.sim.ts = TS_LOGIN;
    CHECK(ts_rows(&a.sim, r) == 2 && r[0] == TSR_LOGIN && r[1] == TSR_POWER);
    ui_draw(&a);
    a.sim.ts = TS_OFF;
    CHECK(ts_rows(&a.sim, r) == 1 && r[0] == TSR_POWER);
    a.sim.ts = TS_FAULT;
    CHECK(ts_rows(&a.sim, r) == 1 && r[0] == TSR_POWER);
    ui_draw(&a);
    app_shutdown(&a);

    sim_t s;
    memset(&s, 0, sizeof s);
    CHECK(app_tsinfo_parse("OK jb - - - - 1 \"no prefs\" jb.t.ts.net a-very-long-peer-name-of-forty-characters-x 100.64.0.1 1 1", &s) == 0);
    CHECK(s.ts_offer == -1 && s.ts_routes == -1 && s.ts_dns == -1 && s.ts_serve == 1 && !s.ts_exit[0]);
    CHECK_STR(s.ts_ierr, "no prefs");
    CHECK(s.n_ipeer == 1 && s.ipeer[0].online && s.ipeer[0].exit);
    CHECK_STR(s.ipeer[0].name, "a-very-long-peer-name-of-forty-characters-x");   /* whole, not cut to 23 */
    CHECK(app_tsinfo_parse("OK jb x 0 0 0 0 - - p 100.64.0.1 1", &s) == -1);       /* a peer short of a field */
}

static int dark_in_body(void)
{
    int n = 0;
    for (int y = BODY_Y; y < FTR_Y; y++)
        for (int x = 0; x < GFX_W; x++) n += gfx_fb[y][x] == 0;
    return n;
}

/* Log in: ts login, then a full-tab QR of the login link once it is known */
static void test_join_toggle(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 5000) == 0);
    app_tick(&a, 5001);
    for (int touch = 0; touch < 2; touch++) {
        ui_set_touch(touch);
        a.tab = TAB_JOIN;
        a.sel = 0;
        ui_draw(&a);
        app_key(&a, KEY_OK, 0);   /* Enter swaps, and back */
        CHECK(a.sel == 1);
        app_key(&a, KEY_OK, 0);
        CHECK(a.sel == 0);
        ui_draw(&a);
        tap(&a, GFX_W - 20, FTR_Y - 8);   /* a tap picks the one tapped, also when it is already shown */
        CHECK(a.tab == TAB_JOIN && a.sel == 1);
        ui_draw(&a);
        tap(&a, GFX_W - 20, FTR_Y - 8);
        CHECK(a.sel == 1);
        app_key(&a, KEY_CHAR, '1');   /* leaving: the Wi-Fi one again */
        app_key(&a, KEY_CHAR, '6');
        CHECK(a.tab == TAB_JOIN && a.sel == 0);
    }
    ui_set_touch(0);
    app_shutdown(&a);
}

static void test_ts_qr(void)
{
    static app_t a;
    char r[64];
    ts_demo(&a, 18100);
    sim_cmd(&a.sim, a.now, "ts logout", r, sizeof r);
    CHECK(a.sim.ts == TS_LOGIN && !a.sim.ts_url[0]);
    CHECK(row_of(&a, TSR_LOGIN) == 0);
    a.sel = 0;
    ui_draw(&a);
    CHECK(dark_in_body() == 0);   /* no QR until Log in */
    app_key(&a, KEY_OK, 0);
    CHECK(a.ts_qr && a.sim.ts_url[0]);
    ui_draw(&a);
    CHECK(dark_in_body() > 200);   /* the QR's dark modules */
    a.sim.ts_url[0] = 0;           /* no link yet: no QR, the wait text */
    ui_draw(&a);
    CHECK(dark_in_body() == 0);
    app_key(&a, KEY_BACK, 0);      /* Esc closes the QR, stays on the tab */
    CHECK(!a.ts_qr && a.tab == TAB_TS);
    app_shutdown(&a);
}

/* the exit node picker: Off, then only the exit-capable peers */
static void test_ts_exit_picker(void)
{
    static app_t a;
    int idx[16];
    ts_demo(&a, 18200);
    CHECK(ts_exits(&a.sim, idx) == 2);
    CHECK_STR(a.sim.ipeer[idx[0]].name, "laptop");
    CHECK_STR(a.sim.ipeer[idx[1]].name, "office-gateway-long-name-1");
    a.sel = row_of(&a, TSR_EXIT);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ts_pick && a.ts_pick_sel == 0);
    ui_draw(&a);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_DOWN_, 0);   /* stops at the last */
    CHECK(a.ts_pick_sel == 2);
    app_key(&a, KEY_OK, 0);   /* a peer asks first: Cancel sends nothing */
    CHECK(!a.ts_pick && a.ts_ask == TSR_EXIT && a.ts_ask_sel == 0);
    CHECK_STR(a.ts_ask_addr, a.sim.ipeer[idx[1]].addr);   /* sent by address, not the name */
    ui_draw(&a);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ts_ask && !a.sim.ts_exit[0]);
    app_key(&a, KEY_OK, 0);      /* again, and this time yes */
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ts_ask && !a.ts_pick);
    CHECK_STR(a.sim.ts_exit, "office-gateway-long-name-1");
    app_key(&a, KEY_OK, 0);      /* again: Off */
    app_key(&a, KEY_OK, 0);
    CHECK(!a.sim.ts_exit[0]);
    app_key(&a, KEY_OK, 0);      /* Esc: nothing */
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.ts_pick && !a.sim.ts_exit[0] && a.tab == TAB_TS);
    a.sel = row_of(&a, TSR_OFFER);   /* a switch: flips */
    app_key(&a, KEY_OK, 0);
    CHECK(a.sim.ts_offer == 1);
    app_shutdown(&a);
}

/* off and log out ask first; Cancel (and Esc) send nothing */
static void test_ts_confirms(void)
{
    static app_t a;
    ts_demo(&a, 18300);
    a.sel = row_of(&a, TSR_POWER);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ts_ask == TSR_POWER && a.ts_ask_sel == 0);
    ui_draw(&a);
    app_key(&a, KEY_CHAR, '3');   /* the confirm keeps the keys */
    CHECK(a.tab == TAB_TS && a.ts_ask);
    app_key(&a, KEY_OK, 0);       /* Cancel */
    CHECK(!a.ts_ask && a.sim.ts == TS_UP);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_BACK, 0);     /* Esc */
    CHECK(!a.ts_ask && a.sim.ts == TS_UP && a.tab == TAB_TS);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);       /* Turn off */
    CHECK(!a.ts_ask && a.sim.ts == TS_OFF);
    a.sel = row_of(&a, TSR_POWER);
    app_key(&a, KEY_OK, 0);       /* on: no question */
    CHECK(!a.ts_ask && a.sim.ts == TS_STARTING);
    for (int i = 0; i < 4; i++) app_tick(&a, a.now + 0.5);
    CHECK(a.sim.ts == TS_UP);

    a.sel = row_of(&a, TSR_LOGOUT);
    app_key(&a, KEY_OK, 0);
    CHECK(a.ts_ask == TSR_LOGOUT);
    ui_draw(&a);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.ts_ask && a.sim.ts == TS_UP);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);       /* Log out */
    CHECK(a.sim.ts == TS_LOGIN);

    a.sim.ts = TS_UP;             /* number keys leave the tab from any row */
    a.sel = row_of(&a, TSR_SERVE);
    app_key(&a, KEY_CHAR, '3');
    CHECK(a.tab == TAB_PORTS);
    app_key(&a, KEY_CHAR, '5');
    CHECK(a.tab == TAB_TS && a.sel == 0);
    app_shutdown(&a);
}

static double wall(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

/* a fake jumpboxd that never answers "ts offer-exit" (a slow tailscale); the rest answer at once. Logs what it got. */
static pid_t fake_slow_jbd(const char *sock, const char *got_path)
{
    int ls = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", sock);
    unlink(sock);
    CHECK(ls >= 0 && !bind(ls, (struct sockaddr *)&sa, sizeof sa) && !listen(ls, 8));
    pid_t pid = fork();
    if (pid == 0) {
        struct pollfd p[16] = {{ls, POLLIN, 0}};
        int n = 1;
        for (;;) {
            if (poll(p, (nfds_t)n, -1) < 0) _exit(1);
            if (p[0].revents && n < 16) p[n++] = (struct pollfd){accept(ls, NULL, NULL), POLLIN, 0};
            for (int i = 1; i < n; i++) {
                char b[512] = "", r[256];
                if (!p[i].revents) continue;
                if (read(p[i].fd, b, sizeof b - 1) <= 0) { close(p[i].fd); p[i--] = p[--n]; continue; }
                FILE *f = fopen(got_path, "a");
                if (f) { fputs(b, f); fclose(f); }
                for (char *line = strtok(b, "\n"); line; line = strtok(NULL, "\n")) {
                    if (!strncmp(line, "ts offer-exit", 13)) continue;   /* never answers */
                    snprintf(r, sizeof r, "%s\n", !strcmp(line, "status") ? "OK ap=1 routing=1"
                             : !strcmp(line, "profiles") ? "OK -"
                             : !strcmp(line, "ts") ? "OK Running 100.64.0.9 t.ts.net \"\" \"\""
                             : !strcmp(line, "ts info") ? "OK jb - 0 1 1 0 - - phone 100.64.0.5 1 0" : "ERR no");
                    if (write(p[i].fd, r, strlen(r)) < 0) _exit(1);
                }
            }
        }
    }
    close(ls);
    return pid;
}

/* a verb that takes long never holds the UI: keys and frames go on, the row shows "..." and ignores Enter */
static void test_ts_slow_verb(void)
{
    static app_t a;
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/slow-ctl", root);
    snprintf(got, sizeof got, "%s/slow-got", root);
    pid_t pid = fake_slow_jbd(sock, got);
    double t = 19000;
    put_bl("100\n");
    CHECK(app_init(&a, sock, 0, t) == 0);
    a.call_poll = 0;
    app_key(&a, KEY_CHAR, '5');
    app_tick(&a, t += 1.1);
    CHECK(a.sim.ts == TS_UP && a.sim.ts_routes == 1 && a.sim.ts_offer == 0);
    a.sel = row_of(&a, TSR_OFFER);
    double w = wall();
    app_key(&a, KEY_OK, 0);
    CHECK(wall() - w < 0.3);
    CHECK(a.ts_wait == TSR_OFFER);
    for (int i = 0; i < 5; i++) {   /* frames keep coming */
        w = wall();
        app_tick(&a, t += 1.1);
        ui_draw(&a);
        CHECK(wall() - w < 0.3);
        CHECK(a.ts_wait == TSR_OFFER);
    }
    app_key(&a, KEY_OK, 0);   /* the waiting row ignores Enter */
    usleep(50000);
    CHECK(got_has(got, "ts offer-exit 1"));
    FILE *f = fopen(got, "r");
    char b[8192] = "";
    if (f) { b[fread(b, 1, sizeof b - 1, f)] = 0; fclose(f); }
    CHECK(strstr(b, "ts offer-exit") && !strstr(strstr(b, "ts offer-exit") + 1, "ts offer-exit"));
    app_key(&a, KEY_DOWN_, 0);    /* the other rows still move */
    CHECK(a.sel == row_of(&a, TSR_ROUTES));
    for (int i = 0; i < 12; i++) app_tick(&a, t += 1.1);   /* no reply in 15 s: given up, said so */
    CHECK(!a.ts_wait && a.ts_fd < 0);
    CHECK(strstr(a.msg, "not answering") != NULL);
    app_shutdown(&a);
    stop_fake(pid);
}

static int band_has(int y0, int y1, uint16_t c)
{
    for (int y = y0; y < y1; y++)
        for (int x = 0; x < GFX_W; x++)
            if (gfx_fb[y][x] == c) return 1;
    return 0;
}

/* the reasons show (serve that failed later, a login that failed), offline exit nodes and unknown switches are refused,
 * the login QR doesn't come back by itself, and the switches read unknown until the first ts info */
static void test_ts_errors(void)
{
    static app_t a;
    char r[64];
    ts_demo(&a, 18400);
    int ly = BODY_Y + 22 + row_of(&a, TSR_LOGOUT) * 14;
    ui_draw(&a);
    CHECK(!band_has(ly, ly + 14, C_RED));
    snprintf(a.sim.ts_ierr, sizeof a.sim.ts_ierr, "serve: access denied");   /* serve on said OK, then failed */
    ui_draw(&a);
    CHECK(band_has(ly, ly + 14, C_RED));   /* on the Log out row, the last one */
    a.sim.ts_ierr[0] = 0;

    sim_cmd(&a.sim, a.now, "ts logout", r, sizeof r);   /* a login that never gives a link */
    a.sel = 0;
    app_key(&a, KEY_OK, 0);
    a.sim.ts_url[0] = 0;
    ui_draw(&a);
    CHECK(a.ts_qr && !band_has(BODY_Y, FTR_Y, C_RED));
    snprintf(a.sim.ts_err, sizeof a.sim.ts_err, "login not finished: Enter tries again");
    ui_draw(&a);
    CHECK(band_has(BODY_Y, FTR_Y, C_RED));   /* the QR view says why */
    app_key(&a, KEY_BACK, 0);
    ui_draw(&a);
    CHECK(band_has(BODY_Y + 22 + 2 * 14, FTR_Y, C_RED));   /* and the hint line under the rows */
    a.sim.ts_err[0] = 0;

    app_key(&a, KEY_OK, 0);   /* QR up; logged in elsewhere, then logged out again: no QR without a key */
    CHECK(a.ts_qr);
    a.sim.ts = TS_UP;
    app_tick(&a, a.now + 0.1);
    a.sim.ts = TS_LOGIN;
    app_tick(&a, a.now + 0.1);
    CHECK(!a.ts_qr);

    a.sim.ts = TS_UP;
    a.sel = row_of(&a, TSR_DNS);
    a.sim.ts_dns = -1;
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.msg, "state unknown: try again");
    CHECK(a.sim.ts_dns == -1 && !a.ts_wait);

    a.sel = row_of(&a, TSR_EXIT);   /* laptop offers an exit node but is offline */
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    ui_draw(&a);
    CHECK(band_has(BODY_Y, FTR_Y, C_GREY) && band_has(BODY_Y, FTR_Y, C_GREEN));   /* the dots */
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.msg, "laptop is offline");
    CHECK(a.ts_pick && !a.sim.ts_exit[0]);
    app_key(&a, KEY_BACK, 0);
    app_shutdown(&a);

    char path[128];
    snprintf(path, sizeof path, "%s/no-such-ctl", root);
    CHECK(app_init(&a, path, 0, 18500) == 0);
    CHECK(a.sim.ts_offer == -1 && a.sim.ts_routes == -1 && a.sim.ts_dns == -1 && a.sim.ts_serve == -1);
    app_shutdown(&a);
}

/* ---------------- the Set up page ---------------- */

static int white_px(void)   /* a QR's quiet zone and light modules: nothing else on screen is pure white */
{
    int n = 0;
    for (int y = BODY_Y; y < FTR_Y; y++)
        for (int x = 0; x < GFX_W; x++) n += gfx_fb[y][x] == RGB(255, 255, 255);
    return n;
}

static int count_px(uint16_t c)
{
    int n = 0;
    for (int y = BODY_Y; y < FTR_Y; y++)
        for (int x = 0; x < GFX_W; x++) n += gfx_fb[y][x] == c;
    return n;
}

/* first boot (setup_done=0, no Wi-Fi saved): the page opens by itself, once; Esc leaves it for this run */
static void test_setup_first_boot(void)
{
    static app_t a;
    char r[64];
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 20000) == 0);
    a.sim.n_saved = 0;
    CHECK(!a.setup.screen);
    app_tick(&a, 20000.5);
    CHECK(a.setup.screen && a.setup.step == 0);
    ui_draw(&a);
    CHECK(white_px() > 1000);   /* QR 1: the hotspot */
    app_key(&a, KEY_CHAR, '4');   /* a modal page: digits don't switch tabs */
    CHECK(a.setup.screen && a.tab == TAB_CONN);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.setup.screen);
    app_tick(&a, 20011);   /* the settings again (10 s): still setup_done=0, but not reopened this run */
    app_tick(&a, 20022);
    CHECK(!a.setup.screen);
    app_key(&a, KEY_CHAR, '4');   /* closed: number keys switch tabs again */
    CHECK(a.tab == TAB_WIFI);
    app_shutdown(&a);

    CHECK(app_init(&a, NULL, 1, 20100) == 0);   /* setup_done=1: never by itself */
    a.sim.n_saved = 0;
    CHECK(app_cmd(&a, "set setup_done 1", r, sizeof r) == 0);
    app_tick(&a, 20100.5);
    CHECK(a.setup.done == 1 && !a.setup.screen);
    app_shutdown(&a);

    CHECK(app_init(&a, NULL, 1, 20150) == 0);   /* an editor open: the page waits for it to close */
    a.sim.n_saved = 0;
    a.ed.on = 1;
    app_tick(&a, 20150.5);
    CHECK(!a.setup.screen && !a.setup.checked);
    a.ed.on = 0;
    app_tick(&a, 20151.5);
    CHECK(a.setup.screen);
    app_shutdown(&a);

    CHECK(app_init(&a, NULL, 1, 20200) == 0);   /* a Wi-Fi network saved (the demo's): not first boot */
    app_tick(&a, 20200.5);
    CHECK(a.setup.done == 0 && a.sim.n_saved > 0 && !a.setup.screen);
    app_shutdown(&a);
}

/* the three screens against a fake jbweb: QR 1, QR 2 (a new token each show), the progress ticks; an ERR is text */
static void test_setup_page(void)
{
    static app_t a;
    char sock[96], got[96];
    static const char *const idle[] = {"OK idle 0 70 0"};
    snprintf(sock, sizeof sock, "%s/setup-ctl", root);
    snprintf(got, sizeof got, "%s/setup-got", root);
    unlink(got);
    fake_progress = "OK -";
    pid_t pid = fake_call_web(sock, got, idle, 1);
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 21000) == 0);
    a.web_path = sock;
    app_tick(&a, 21000.5);
    CHECK(!a.setup.screen);
    app_key(&a, KEY_CHAR, '8');   /* Settings > Set up opens it */
    while (a.sel < SET_SETUP) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.setup.screen && a.setup.step == 0);
    app_key(&a, KEY_OK, 0);   /* QR 2: the page's address with a one-time token */
    CHECK(a.setup.step == 1 && got_has(got, "setup token\n"));
    CHECK(strstr(a.setup.url, "/setup?t=tok1") != NULL);
    CHECK(!strncmp(a.setup.url, "http://", 7));
    ui_draw(&a);
    CHECK(white_px() > 1000);
    app_key(&a, KEY_OK, 0);   /* the progress */
    CHECK(a.setup.step == 2);
    app_tick(&a, 21001);
    CHECK(got_has(got, "setup progress\n"));
    ui_draw(&a);
    int g0 = count_px(C_GREEN);
    stop_fake(pid);
    fake_progress = "OK link,password,wifi";
    pid = fake_call_web(sock, got, idle, 1);
    app_tick(&a, 21001.5);   /* polled every 2 s */
    CHECK_STR(a.setup.progress, "");
    app_tick(&a, 21003.1);
    CHECK_STR(a.setup.progress, "link,password,wifi");
    ui_draw(&a);
    CHECK(count_px(C_GREEN) > g0 + 100);   /* three ticks */
    app_key(&a, KEY_OK, 0);   /* the last screen: Enter closes */
    CHECK(!a.setup.screen);
    app_key(&a, KEY_OK, 0);   /* again from the row: QR 2 fetches a new token each time it shows */
    CHECK(a.setup.screen && a.setup.step == 0);
    app_key(&a, KEY_OK, 0);
    CHECK(strstr(a.setup.url, "/setup?t=tok1") != NULL);   /* this fake's first */
    app_key(&a, KEY_BACK, 0);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(strstr(a.setup.url, "/setup?t=tok2") != NULL);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.setup.screen);
    app_key(&a, KEY_CHAR, '2');
    CHECK(a.tab == TAB_STATUS);
    stop_fake(pid);

    fake_token = "ERR setup module off";   /* an ERR: its text, never a QR */
    pid = fake_call_web(sock, got, idle, 1);
    app_key(&a, KEY_CHAR, '8');
    while (a.sel < SET_SETUP) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.setup.step == 1 && !a.setup.url[0]);
    CHECK_STR(a.setup.why, "setup module off");
    ui_draw(&a);
    CHECK(white_px() == 0);
    stop_fake(pid);
    unlink(sock);
    app_key(&a, KEY_BACK, 0);   /* jbweb not running: says so */
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.setup.url[0] && strstr(a.setup.why, "Web not running") != NULL);
    ui_draw(&a);
    CHECK(white_px() == 0);
    app_key(&a, KEY_BACK, 0);
    app_shutdown(&a);
    fake_token = NULL;
    fake_progress = "OK -";
}

/* --demo without jbweb: sim.c answers setup token / progress */
static void test_setup_demo(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 22000) == 0);
    app_tick(&a, 22000.5);
    app_key(&a, KEY_CHAR, '8');
    while (a.sel < SET_SETUP) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(strstr(a.setup.url, "/setup?t=") != NULL && !a.setup.why[0]);
    app_key(&a, KEY_OK, 0);
    app_tick(&a, 22030);
    CHECK(a.setup.progress[0] != 0);
    app_shutdown(&a);
}

/* Settings: Uplink order cycles the presets (a custom order goes to the default), Auto-find on/off; both through ctl */
static void test_setup_settings(void)
{
    static app_t a;
    char r[96], v[64];
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 23000) == 0);
    app_tick(&a, 23000.5);
    CHECK_STR(a.order, "ethernet,wifi,phone-hotspot,phone-bt");
    setup_order_label(a.order, v, sizeof v);
    CHECK_STR(v, "Eth,WiFi,HS,BT");
    app_key(&a, KEY_CHAR, '8');
    while (a.sel < SET_ORDER) app_key(&a, KEY_DOWN_, 0);
    ui_draw(&a);
    app_key(&a, KEY_OK, 0);
    CHECK(app_cmd(&a, "get uplink_order", r, sizeof r) == 0);
    CHECK_STR(r, "wifi,ethernet,phone-hotspot,phone-bt");
    CHECK_STR(a.order, "wifi,ethernet,phone-hotspot,phone-bt");
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.order, "phone-hotspot,phone-bt,wifi,ethernet");
    app_key(&a, KEY_OK, 0);
    CHECK_STR(a.order, "ethernet,wifi,phone-hotspot,phone-bt");
    CHECK(app_cmd(&a, "set uplink_order wifi,phone-bt", r, sizeof r) == 0);
    app_tick(&a, 23011);
    setup_order_label(a.order, v, sizeof v);
    CHECK_STR(v, "WiFi,BT (custom)");
    setup_order_label("phone-bt,wifi,ethernet,phone-hotspot", v, sizeof v);
    CHECK_STR(v, "BT,WiFi,Eth,HS(custom)");   /* 22 characters: the value column */
    app_key(&a, KEY_OK, 0);   /* custom: back to the default */
    CHECK_STR(a.order, "ethernet,wifi,phone-hotspot,phone-bt");

    CHECK(a.set[SET_AUTOFIND] == 1);
    while (a.sel > SET_AUTOFIND) app_key(&a, KEY_UP_, 0);   /* past Wi-Fi power save and Via wait */
    CHECK(a.sel == SET_AUTOFIND);
    app_key(&a, KEY_OK, 0);
    CHECK(app_cmd(&a, "get autofind", r, sizeof r) == 0);
    CHECK_STR(r, "0");
    CHECK(a.set[SET_AUTOFIND] == 0);
    ui_draw(&a);
    app_key(&a, KEY_OK, 0);
    CHECK(a.set[SET_AUTOFIND] == 1);
    app_shutdown(&a);
}

/* a real jumpboxd: the page opens only once "wifi read" says the list was read, never on an empty list before that */
static void test_setup_wifi_read(void)
{
    static app_t a;
    char path[128];
    snprintf(path, sizeof path, "%s/no-such-ctl", root);
    put_bl("100\n");
    CHECK(app_init(&a, path, 0, 24000) == 0);
    a.st.valid = 1;
    a.setup.done = 0;
    a.bl = a.bl_full;
    setup_tick(&a, 24001);   /* nothing saved as far as is known, but not read yet (NetworkManager slow or down) */
    CHECK(!a.setup.screen && !a.setup.checked);
    setup_tick(&a, 24100);
    CHECK(!a.setup.screen);
    a.setup.wifi_read = 1;
    setup_tick(&a, 24101);
    CHECK(a.setup.screen);
    app_shutdown(&a);
}

/* QR 2 never shows a dead token: a new one at 9 min, and on waking; nothing polled while the screen is off */
static void test_setup_token_refresh(void)
{
    static app_t a;
    char r[64], old[128];
    double t = 25000;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, t) == 0);
    CHECK(app_cmd(&a, "set screen_timeout 0", r, sizeof r) == 0);   /* never dark */
    app_tick(&a, t += 0.5);
    app_key(&a, KEY_CHAR, '8');
    while (a.sel < SET_SETUP) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(strstr(a.setup.url, "/setup?t=demo1-") != NULL);
    app_tick(&a, t += 300);
    CHECK(strstr(a.setup.url, "/setup?t=demo1-") != NULL);
    app_tick(&a, t += 241);   /* 9 min: a new one before the old one dies */
    CHECK(strstr(a.setup.url, "/setup?t=demo2-") != NULL);

    CHECK(app_cmd(&a, "set screen_timeout 30", r, sizeof r) == 0);
    for (int i = 0; i < 4; i++) app_tick(&a, t += 10);   /* the setting is read (10 s), then the screen goes off */
    CHECK(a.bl == 0);
    app_tick(&a, t += 1);
    snprintf(old, sizeof old, "%s", a.setup.url);
    app_key(&a, KEY_OK, 0);   /* wakes the screen only */
    CHECK(a.bl == a.bl_full && a.setup.step == 1);
    app_tick(&a, t += 0.5);
    CHECK(strcmp(a.setup.url, old) && strstr(a.setup.url, "/setup?t=demo3-") != NULL);

    app_key(&a, KEY_OK, 0);   /* the progress; dark again: no polls */
    CHECK(a.setup.step == 2);
    for (int i = 0; i < 6; i++) app_tick(&a, t += 10);
    CHECK(a.bl == 0);
    a.setup.progress[0] = 0;
    for (int i = 0; i < 3; i++) app_tick(&a, t += 10);
    CHECK(!a.setup.progress[0]);   /* the demo's phone has done steps by now, but nobody asked */
    app_key(&a, KEY_OK, 0);
    app_tick(&a, t += 0.5);
    CHECK(a.setup.progress[0] != 0);
    app_shutdown(&a);
}

static int green_boxes(void)   /* 9x9 solid green squares: the progress ticks */
{
    int n = 0;
    for (int y = BODY_Y; y + 9 <= FTR_Y; y++)
        for (int x = 1; x + 9 <= GFX_W; x++) {
            if (gfx_fb[y][x] != C_GREEN || gfx_fb[y - 1][x] == C_GREEN || gfx_fb[y][x - 1] == C_GREEN) continue;
            int full = 1;
            for (int k = 0; k < 81 && full; k++) full = gfx_fb[y + k / 9][x + k % 9] == C_GREEN;
            n += full;
        }
    return n;
}

/* with privacy bars up the seven steps still fit above the footer */
static void test_setup_progress_bars(void)
{
    static app_t a;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, 26000) == 0);
    app_tick(&a, 26000.5);
    setup_open(&a);
    a.setup.step = 2;
    snprintf(a.setup.progress, sizeof a.setup.progress, "link,password,bluetooth,wifi,tailscale,order,autofind");
    a.setup.next = 1e12;   /* no poll over it */
    ui_draw(&a);
    CHECK(green_boxes() == 7);
    snprintf(a.call_state, sizeof a.call_state, "connected");
    a.remote = REMOTE_SHELL | REMOTE_USB;
    ui_draw(&a);
    CHECK(green_boxes() == 7);
    snprintf(a.bt_code, sizeof a.bt_code, "123456");   /* all four bars */
    ui_draw(&a);
    CHECK(green_boxes() == 7);
    CHECK(ui_bars_h(&a) == 4 * 16);
    ui_set_touch(1);   /* the pairing bar is 30 px there: what's below starts under it */
    CHECK(ui_bars_h(&a) == 3 * 16 + 30);
    ui_set_touch(0);
    app_shutdown(&a);
}

/* every text on Connections whole: tile labels and details (small, 7 px), bigs (mid, 8 px) inside the tile's
 * padding, with and without the strip; the In/Out lines in their CONN_LINE_CH */
static int conn_fits(const conn_view_t *v)
{
    int ok = CONN_TEXT_X + CONN_LINE_CH * 7 <= GFX_W - 4;
    for (int strip = 0; strip < 2; strip++)
        for (int i = 0; i < CT_N; i++) {
            int x, y, w, h, room;
            conn_tile_rect(i, strip, &x, &y, &w, &h);
            room = w - 2 * CONN_PAD;
            const conn_tile_t *k = &v->t[i];
            if ((int)strlen(k->label) * 7 > room || (int)strlen(k->big) * 8 > room || (int)strlen(k->detail) * 7 > room) {
                fprintf(stderr, "  tile %d clips: '%s' '%s' '%s' in %d px\n", i, k->label, k->big, k->detail, room);
                ok = 0;
            }
        }
    if ((int)strlen(v->in_line) > CONN_LINE_CH || (int)strlen(v->out_line) > CONN_LINE_CH) {
        fprintf(stderr, "  a line clips: '%s' / '%s'\n", v->in_line, v->out_line);
        ok = 0;
    }
    return ok;
}

static app_t cv_app;
static const conn_view_t *cv(const char *status, int ts, const char *ts_addr, int w_state, const char *w_ssid)
{
    static conn_view_t v;
    memset(&cv_app, 0, sizeof cv_app);
    jb_status_parse(status, &cv_app.st);
    cv_app.sim.ts = ts;
    snprintf(cv_app.sim.ts_addr, sizeof cv_app.sim.ts_addr, "%s", ts_addr);
    cv_app.sim.w_state = w_state;
    snprintf(cv_app.sim.w_ssid, sizeof cv_app.sim.w_ssid, "%s", w_ssid);
    conn_view(&cv_app, &v);
    CHECK(conn_fits(&v));
    return &v;
}

static void test_conn_view(void)
{
    const conn_view_t *v = cv("OK ap=0 clients=0 uplink=wifi internet=1 phone_bt=10.112.125.217 phone_hs=- usb=1", TS_UP,
                              "100.64.0.5", 2, "The Wifi");
    CHECK(v->n_in == 2);
    CHECK_STR(v->ins[0], "Tailscale"); CHECK_STR(v->ins[1], "Phone BT");
    CHECK_STR(v->up, "Wi-Fi The Wifi"); CHECK(v->inet == 1);
    CHECK_STR(v->in_line, "Tailscale, Phone BT"); CHECK_STR(v->out_line, "Wi-Fi The Wifi -> internet ok");
    CHECK_STR(v->t[CT_WIFI].big, "The Wifi"); CHECK_STR(v->t[CT_WIFI].detail, "internet ok"); CHECK(v->t[CT_WIFI].st == LS_UP);
    CHECK_STR(v->t[CT_ETH].big, "-");   /* ports not read */
    CHECK_STR(v->t[CT_TS].big, "On"); CHECK_STR(v->t[CT_TS].detail, "100.64.0.5");
    CHECK_STR(v->t[CT_PHONE].big, "Bluetooth"); CHECK_STR(v->t[CT_PHONE].detail, "10.112.125.217");
    CHECK_STR(v->t[CT_USB].big, "Dev mode"); CHECK_STR(v->t[CT_USB].detail, "cz.ps1 web"); CHECK(v->t[CT_USB].st == LS_OFF);   /* never claims a computer */
    CHECK_STR(v->t[CT_HOTSPOT].big, "Off"); CHECK_STR(v->t[CT_HOTSPOT].detail, "tap: hotspot on");

    v = cv("OK ap=1 routing=1 uplink=none internet=0 phone_bt=10.112.125.217 usb=0", TS_FAULT, "", 0, "");   /* field */
    CHECK(v->n_in == 1); CHECK_STR(v->ins[0], "Phone BT");
    CHECK_STR(v->up, "no internet"); CHECK(v->inet == 0);
    CHECK_STR(v->in_line, "Phone BT"); CHECK_STR(v->out_line, "-> no internet");
    CHECK_STR(v->t[CT_TS].big, "Offline"); CHECK_STR(v->t[CT_TS].detail, "needs internet"); CHECK(v->t[CT_TS].st == LS_FAULT);
    CHECK_STR(v->t[CT_WIFI].big, "Not joined");
    CHECK_STR(v->t[CT_USB].big, "Dev mode"); CHECK_STR(v->t[CT_USB].detail, "cz.ps1 web");

    v = cv("OK ap=0 uplink=wifi internet=1 usb=-", TS_OFF, "", 2, "x");
    CHECK_STR(v->t[CT_USB].big, "-"); CHECK_STR(v->t[CT_USB].detail, "in host mode"); CHECK(v->n_in == 0);
    CHECK_STR(v->in_line, "-");
    CHECK_STR(v->t[CT_PHONE].big, "Not linked");

    memset(&cv_app, 0, sizeof cv_app);   /* jumpboxd down */
    conn_view_t d;
    conn_view(&cv_app, &d);
    for (int i = 0; i < CT_N; i++) CHECK_STR(d.t[i].big, "-");
    CHECK_STR(d.t[0].detail, "no service"); CHECK(d.n_in == 0);
    CHECK_STR(d.in_line, "-"); CHECK_STR(d.out_line, "JumpBox service not running"); CHECK(conn_fits(&d));

    v = cv("OK ap=1 clients=2 ssid=JumpBox-B1B8 uplink=wifi internet=1 phone_hs=10.20.10.4", TS_UP, "100.64.0.1", 2, "W");
    CHECK_STR(v->t[CT_HOTSPOT].big, "On - 2"); CHECK_STR(v->t[CT_HOTSPOT].detail, "JumpBox-B1B8");
    CHECK_STR(v->t[CT_PHONE].big, "Hotspot"); CHECK_STR(v->t[CT_PHONE].detail, "10.20.10.4");
    CHECK(v->n_in == 2); CHECK_STR(v->ins[1], "Phone hotspot");
    v = cv("OK ap=1 uplink=wifi internet=1 phone_bt=10.1.1.1 phone_hs=10.20.10.4 usb=1", TS_UP, "100.101.102.103", 2,
           "A Very Long Network Name 32 ch");   /* every way in, the longest names: still whole */
    CHECK(v->n_in == 3); CHECK_STR(v->in_line, "Tailscale, Phone BT+hotspot");
    CHECK_STR(v->out_line, "Wi-Fi A Very Long Networ~ -> internet ok");


    v = cv("OK ap=0 uplink=phone-bt internet=1 phone_bt=10.1.1.1", TS_UP, "100.64.0.1", 2, "DeadAP");   /* Wi-Fi not the uplink */
    CHECK_STR(v->t[CT_WIFI].big, "DeadAP"); CHECK_STR(v->t[CT_WIFI].detail, "tap: networks");
    v = cv("OK ap=1 routing=1 uplink=wifi internet=0", TS_UP, "100.64.0.1", 2, "W");   /* Tailscale up but no internet */
    CHECK(v->n_in == 0); CHECK_STR(v->t[CT_TS].big, "Offline"); CHECK_STR(v->t[CT_TS].detail, "needs internet");
    CHECK(v->t[CT_TS].st == LS_FAULT);
    v = cv("OK ap=1 routing=0 uplink=none internet=0", TS_UP, "100.64.0.1", 2, "W");   /* hotspot only: not measured */
    CHECK(v->inet == -1); CHECK_STR(v->up, "Wi-Fi W");
    CHECK_STR(v->t[CT_TS].big, "On"); CHECK(v->n_in == 1); CHECK_STR(v->ins[0], "Tailscale");
    v = cv("OK ap=0 uplink=wifi internet=1", TS_STARTING, "", 2, "W");
    CHECK_STR(v->t[CT_TS].big, "Starting"); CHECK(v->t[CT_TS].st == LS_BUSY);


    v = cv("OK ap=0 routing=0 uplink=none internet=0", TS_UP, "100.64.0.1", 2, "HomeNet");   /* JumpBox off: not measured */
    CHECK_STR(v->up, "Wi-Fi HomeNet"); CHECK(v->inet == -1);
    CHECK_STR(v->in_line, "Tailscale"); CHECK_STR(v->out_line, "Wi-Fi HomeNet -> ?");
    CHECK_STR(v->t[CT_TS].big, "On"); CHECK(v->n_in == 1); CHECK_STR(v->ins[0], "Tailscale");
    CHECK_STR(v->t[CT_WIFI].detail, "tap: networks");
    v = cv("OK ap=1 routing=1 uplink=none internet=0", TS_UP, "100.64.0.1", 2, "HomeNet");   /* JumpBox on: measured */
    CHECK_STR(v->up, "no internet"); CHECK(v->inet == 0); CHECK(v->n_in == 0);
    CHECK_STR(v->in_line, "-"); CHECK_STR(v->out_line, "-> no internet");
    v = cv("OK ap=1 routing=1 uplink=wifi internet=0", TS_OFF, "", 2, "W");   /* no internet over Wi-Fi: says which */
    CHECK_STR(v->out_line, "Wi-Fi W -> no internet");
    v = cv("OK ap=0 uplink=wifi internet=1", TS_FAULT, "", 2, "W");
    snprintf(cv_app.sim.ts_err, sizeof cv_app.sim.ts_err, "tailscaled is not running here");   /* a long reason */
    conn_view(&cv_app, &d);
    CHECK(conn_fits(&d) && d.t[CT_TS].st == LS_FAULT);
    snprintf(cv_app.sim.ts_err, sizeof cv_app.sim.ts_err, "tailscale not installed");
    conn_view(&cv_app, &d);
    CHECK(conn_fits(&d)); CHECK_STR(d.t[CT_TS].detail, "not installed");
    CHECK_STR(d.t[CT_TS].big, "-");

    cv_app.sim.port[PORT_ETH].st = LS_UP;   /* ethernet, with ports read */
    snprintf(cv_app.sim.port[PORT_ETH].sum, sizeof cv_app.sim.port[0].sum, "100M full");
    jb_status_parse("OK uplink=wired internet=1", &cv_app.st);
    conn_view(&cv_app, &d);
    CHECK_STR(d.up, "Ethernet"); CHECK_STR(d.t[CT_ETH].big, "Link up"); CHECK_STR(d.t[CT_ETH].detail, "internet ok");
    CHECK_STR(d.out_line, "Ethernet -> internet ok"); CHECK(conn_fits(&d));
    cv_app.sim.w_state = 0;   /* JumpBox off, Wi-Fi not joined, Ethernet up: the uplink is Ethernet, not measured */
    jb_status_parse("OK ap=0 routing=0 uplink=none internet=0", &cv_app.st);
    conn_view(&cv_app, &d);
    CHECK_STR(d.up, "Ethernet"); CHECK(d.inet == -1); CHECK_STR(d.t[CT_ETH].big, "Link up");
    CHECK_STR(d.t[CT_ETH].detail, "100M");
    cv_app.sim.port[PORT_ETH].st = LS_OFF;   /* the hub is off */
    snprintf(cv_app.sim.port[PORT_ETH].sum, sizeof cv_app.sim.port[0].sum, "off (USB device mode)");
    conn_view(&cv_app, &d);
    CHECK_STR(d.t[CT_ETH].big, "Off"); CHECK_STR(d.t[CT_ETH].detail, "device mode"); CHECK(d.t[CT_ETH].st == LS_OFF);
    CHECK(conn_fits(&d));
    cv_app.sim.port[PORT_ETH].st = LS_FAULT;
    snprintf(cv_app.sim.port[PORT_ETH].sum, sizeof cv_app.sim.port[0].sum, "adapter not found");
    conn_view(&cv_app, &d);
    CHECK_STR(d.t[CT_ETH].big, "-"); CHECK_STR(d.t[CT_ETH].detail, "no adapter"); CHECK(d.t[CT_ETH].st == LS_FAULT);
    CHECK(conn_fits(&d));
    cv_app.sim.port[PORT_ETH].st = LS_OFF;
    snprintf(cv_app.sim.port[PORT_ETH].sum, sizeof cv_app.sim.port[0].sum, "no cable");
    conn_view(&cv_app, &d);
    CHECK_STR(d.t[CT_ETH].big, "No cable");
}

/* the CYD strip's words, from cydscreen's status reply (as its service writes it: json.dumps, ", " and ": ") */
static void test_conn_cyd(void)
{
    conn_cyd_t c;
    char t[64];
    conn_cyd_parse("{\"ok\": true, \"version\": \"0.21.0\", \"state\": \"linked\", \"link\": \"grove\", \"fps\": 9.6, "
                   "\"mode\": \"mirror\", \"busy\": false, \"on_battery\": null, \"touch\": null, \"firmware\": {\"state\": \"idle\"}, "
                   "\"setup\": \"grove\", \"connected\": {\"kind\": \"grove\", \"text\": \"Grove, 2.5 Mbaud\", \"fps\": 9.6}, "
                   "\"powered\": {\"by\": \"cp0_grove\", \"text\": \"by cp0 through Grove\"}}", &c);
    CHECK(c.linked == 1 && c.fps == 10);
    CHECK_STR(c.link, "Grove 2.5M"); CHECK_STR(c.showing, "cp0's screen");
    conn_cyd_text(&c, t, sizeof t);
    CHECK_STR(t, "Grove 2.5M  10 fps  cp0's screen");
    static const char *const modes[][2] = {{"extend", "Extended"}, {"swap", "Swapped"}, {"apps", "Home and apps"}, {"off", "Off"}};
    for (int i = 0; i < 4; i++) {
        char r[256];
        snprintf(r, sizeof r, "{\"ok\": true, \"state\": \"linked\", \"fps\": 30, \"mode\": \"%s\", \"battery\": 80, "
                 "\"on_battery\": true, \"connected\": {\"kind\": \"usb\", \"text\": \"USB\", \"fps\": 30}}", modes[i][0]);
        conn_cyd_parse(r, &c);
        CHECK_STR(c.showing, modes[i][1]);
        conn_cyd_text(&c, t, sizeof t);
        CHECK((int)strlen(t) <= CONN_LINE_CH && strstr(t, "USB  30 fps  ") == t && !strstr(t, "80"));   /* cp0's battery: not shown */
    }
    conn_cyd_parse("{\"ok\": true, \"state\": \"linked\", \"fps\": 0, \"mode\": \"apps\", \"on_battery\": true, "
                   "\"connected\": {\"kind\": \"wifi\", \"text\": \"Wi-Fi \\\"Home Network\\\", -61 dBm, 10.0.0.31\", \"fps\": 22.4}}", &c);
    CHECK_STR(c.link, "Wi-Fi"); CHECK(c.fps == 22);
    conn_cyd_text(&c, t, sizeof t);
    CHECK_STR(t, "Wi-Fi  22 fps  Home and apps");
    CHECK((int)strlen(t) <= CONN_LINE_CH);
    snprintf(c.link, sizeof c.link, "A very long link name x");   /* never wider than the strip */
    snprintf(c.showing, sizeof c.showing, "Home and apps");
    conn_cyd_text(&c, t, sizeof t);
    CHECK((int)strlen(t) == CONN_LINE_CH);
    conn_cyd_parse("{\"ok\": true, \"state\": \"asleep\", \"fps\": 0, \"mode\": \"mirror\", "
                   "\"connected\": {\"kind\": \"none\", \"text\": \"asleep (on Grove)\", \"fps\": 0}}", &c);
    CHECK(c.linked == 2);
    conn_cyd_text(&c, t, sizeof t);
    CHECK_STR(t, "asleep");
    conn_cyd_parse("{\"ok\": true, \"state\": \"searching\", \"connected\": {\"text\": \"not linked\"}}", &c);
    CHECK(c.linked == 0);
    conn_cyd_parse("", &c);   /* no answer */
    CHECK(c.linked == 0);
}

static int region_has(int x0, int y0, int x1, int y1, uint16_t c)
{
    for (int y = y0; y < y1; y++)
        for (int x = x0; x < x1; x++)
            if (gfx_fb[y][x] == c) return 1;
    return 0;
}

static void xt_draw(void *c, int x, int y, int w, int h) { (void)c; (void)x; (void)y; (void)w; (void)h; }
static int xt_key(void *c, const key_t_ *k) { (void)c; (void)k; return 0; }

/* jumpboxd reads sysfs and runs amixer on "ports": Connections asks every 10 s and only while the screen is on; the
 * Ports tab at every poll */
static void test_ports_cadence(void)
{
    static app_t a;
    char sock[96], got[96];
    snprintf(sock, sizeof sock, "%s/jbd-ctl", root);
    snprintf(got, sizeof got, "%s/jbd-got", root);
    unlink(got);
    static const char *const idle[] = {"OK idle 0 70 0"};
    fake_keep = 1;   /* the fake as jumpboxd: one connection, many lines */
    pid_t pid = fake_call_web(sock, got, idle, 1);
    put_bl("100\n");
    double t = 40000;
    CHECK(app_init(&a, sock, 0, t) == 0);
    a.call_poll = 0;
    CHECK(a.tab == TAB_CONN);
    for (int i = 0; i <= 12; i++) app_tick(&a, t + i + 0.5);   /* 13 polls */
    CHECK(got_count(got, "status\n") >= 12);
    CHECK(got_count(got, "ports\n") == 2);
    for (int i = 13; i <= 62; i++) app_tick(&a, t + i + 0.5);   /* idle 60 s: the screen goes off */
    CHECK(a.bl == 0);
    unlink(got);
    for (int i = 63; i <= 90; i++) app_tick(&a, t + i + 0.5);
    CHECK(got_count(got, "status\n") >= 20 && got_count(got, "ports\n") == 0);
    a.tab = TAB_PORTS;   /* the Ports tab keeps its own cadence */
    unlink(got);
    for (int i = 91; i <= 93; i++) app_tick(&a, t + i + 0.5);
    CHECK(got_count(got, "ports\n") == 3);
    app_shutdown(&a);
    stop_fake(pid);
    fake_keep = 0;
}

/* Connections: the first tab and the start; arrows over the 3x2 tiles, Enter opens each; no footer. Registers an
 * add-on tab at the end (it stays registered): run last. */
static void test_conn_tab(void)
{
    static app_t a;
    double t = 30000;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, t) == 0);
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_CONN && TAB_CONN == 0 && a.conn_sel == 0);
    CHECK(!strcmp(app_tab_name(TAB_CONN), "CONNECT"));
    for (int i = TAB_SETTINGS; i >= TAB_CONN; i--) {   /* '1' Connections ... '8' Settings (no CYD tab here) */
        if (i == TAB_CYD) continue;
        app_key(&a, KEY_CHAR, (char)('1' + i - (i > TAB_CYD)));
        CHECK(a.tab == (tab_t)i);
    }
    CHECK(a.tab == TAB_CONN);
    app_key(&a, KEY_NEXT, 0);   /* Right */
    app_key(&a, KEY_NEXT, 0);
    CHECK(a.conn_sel == 2 && a.tab == TAB_CONN);
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.conn_sel == 5);
    app_key(&a, KEY_DOWN_, 0);   /* the bottom row: stays */
    CHECK(a.conn_sel == 5);
    app_key(&a, KEY_PREV, 0);    /* Left */
    app_key(&a, KEY_UP_, 0);
    CHECK(a.conn_sel == 1);
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.conn_sel == 4);
    app_key(&a, KEY_UP_, 0);
    app_key(&a, KEY_NEXT, 0);
    CHECK(a.conn_sel == 2 && a.tab == TAB_CONN);
    app_key(&a, KEY_NEXT, 0);    /* Right from the row's end: no wrap; leaves for the next tab, as add-on tabs do */
    CHECK(a.conn_sel == 2 && a.tab == TAB_STATUS);
    app_key(&a, KEY_BACK, 0);    /* Esc: home is Connections */
    CHECK(a.tab == TAB_CONN && a.conn_sel == 2);
    app_key(&a, KEY_UP_, 0);
    CHECK(a.conn_sel == 2);
    for (int i = 0; i < 2; i++) app_key(&a, KEY_PREV, 0);
    CHECK(a.conn_sel == 0 && a.tab == TAB_CONN);

    /* no footer: the footer's line would be at FTR_Y from x 0 */
    ui_draw(&a);
    CHECK(gfx_fb[FTR_Y][113] != C_LINE);   /* between two tiles */
    app_key(&a, KEY_CHAR, '2');
    ui_draw(&a);
    CHECK(gfx_fb[FTR_Y][113] == C_LINE);   /* Status still has it */

    /* Enter on each tile */
    static const tab_t opens[3] = {TAB_WIFI, TAB_PORTS, TAB_TS};
    for (int i = 0; i < 3; i++) {
        app_key(&a, KEY_CHAR, '1');
        a.conn_sel = i;
        app_key(&a, KEY_OK, 0);
        CHECK(a.tab == opens[i]);
        if (i == CT_ETH) CHECK(sim_port_at(&a.sim, a.sel) == PORT_ETH);
    }
    app_key(&a, KEY_CHAR, '1');
    a.conn_sel = CT_PHONE;
    app_key(&a, KEY_OK, 0);      /* the Set up page */
    CHECK(a.setup.screen && a.tab == TAB_CONN && a.conn_sel == CT_PHONE);
    app_key(&a, KEY_BACK, 0);
    CHECK(!a.setup.screen);
    a.conn_sel = CT_USB;
    app_key(&a, KEY_OK, 0);      /* how to use USB: a page, closed by Enter or Esc */
    CHECK(a.conn_usb && a.tab == TAB_CONN);
    ui_draw(&a);
    app_key(&a, KEY_CHAR, '3');  /* it holds the keys */
    CHECK(a.conn_usb && a.tab == TAB_CONN);
    app_key(&a, KEY_OK, 0);
    CHECK(!a.conn_usb && a.tab == TAB_CONN);
    CHECK(a.st.ap == 1 && a.st.clients == 3);
    a.conn_sel = CT_HOTSPOT;
    app_key(&a, KEY_OK, 0);      /* clients on it: asks first */
    for (int i = 0; i < 2; i++) app_tick(&a, t += 0.5);
    CHECK(a.st.ap == 1 && strstr(a.msg, "3 clients will drop"));
    app_key(&a, KEY_OK, 0);      /* again, within 3 s: off */
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.st.ap == 0 && a.tab == TAB_CONN);
    app_key(&a, KEY_OK, 0);      /* on: at once */
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.st.ap == 1);
    app_key(&a, KEY_CHAR, 'h');  /* H: the same ask */
    for (int i = 0; i < 8; i++) app_tick(&a, t += 0.5);   /* past the 3 s: asks again */
    CHECK(a.st.ap == 1);
    app_key(&a, KEY_CHAR, 'h');
    app_key(&a, KEY_CHAR, 'h');
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.st.ap == 0);
    app_key(&a, KEY_OK, 0);
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.st.ap == 1);
    a.st.clients = 0;            /* nobody on it: off at once */
    app_key(&a, KEY_OK, 0);
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    CHECK(a.st.ap == 0);

    /* the In and Out lines: text from CONN_TEXT_X on the two rows under the tabs, the whole line drawn */
    jb_status_parse("OK ap=0 uplink=wifi internet=1 phone_hs=10.20.10.4 phone_bt=10.1.1.1 usb=1", &a.st);
    a.sim.ts = TS_UP;
    ui_draw(&a);
    CHECK(region_has(CONN_TEXT_X, BODY_Y + 1, CONN_TEXT_X + 7, BODY_Y + 15, C_TEXT));
    CHECK(region_has(CONN_TEXT_X + 25 * 7, BODY_Y + 1, CONN_TEXT_X + 27 * 7, BODY_Y + 15, C_TEXT));   /* "hotspot", the end */
    CHECK(region_has(CONN_TEXT_X, BODY_Y + 15, CONN_TEXT_X + 35, BODY_Y + 29, C_TEXT));

    /* every tile's rectangle: 3x2 under the lines, inside the screen, no overlaps; with the strip, above it and
     * still readable (non-touch 36 px at least, touch 30) */
    for (int on = 0; on < 2; on++)
        for (int strip = 0; strip < 2; strip++) {
            ui_set_touch(on);
            for (int i = 0; i < CT_N; i++) {
                int x, y, w, h;
                conn_tile_rect(i, strip, &x, &y, &w, &h);
                CHECK(x >= 0 && y >= BODY_Y + 28 && x + w <= GFX_W && w >= 90 && h >= (on ? 30 : 36));
                CHECK(y + h <= (strip ? GFX_H - ui_strip_h() - 1 : GFX_H));
                if (on) CHECK(ui_strip_h() >= 30 && h >= 30);
                int ry[3], rh[3], n = conn_tile_rows(h, ry, rh);   /* every text row inside the frame */
                CHECK(n >= 2 && ry[0] >= 1);
                for (int r = 0; r < n; r++) CHECK(ry[r] + rh[r] <= h - 1 && (!r || ry[r] >= ry[r - 1] + 10));
                CHECK(w == CONN_COL_W(i % 3));
                if (i % 3) { int px, py, pw, ph; conn_tile_rect(i - 1, strip, &px, &py, &pw, &ph); CHECK(px + pw < x && py == y); }
                if (i >= 3) { int px, py, pw, ph; conn_tile_rect(i - 3, strip, &px, &py, &pw, &ph); CHECK(py + ph < y); }
            }
        }
    ui_set_touch(0);

    /* the CYD strip: none without a CYD (Down stops at row 2); with one linked, the 7th target: Down from row 2,
     * Up back, Left/Right leave the tab, Enter opens the CYD tab even when it is hidden from the tabs list */
    a.tab = TAB_CONN;
    a.conn_sel = 4;
    a.cydst = (conn_cyd_t){1, "Grove 2.5M", "cp0's screen", 10};
    a.next_cyd = 1e12;   /* canned: no cydscreen asked here (test_cyd_tab polls a fake one) */
    app_key(&a, KEY_DOWN_, 0);   /* the backend's directory missing: no strip */
    CHECK(a.conn_sel == 4 && !conn_strip(&a));
    app_cyd_dir = root;
    CHECK(conn_strip(&a));
    ui_draw(&a);
    CHECK(region_has(4, GFX_H - ui_strip_h() + 2, CONN_TEXT_X - 4, GFX_H - 2, C_ACCENT));   /* "CYD" */
    CHECK(region_has(CONN_TEXT_X, GFX_H - ui_strip_h() + 2, CONN_TEXT_X + 21, GFX_H - 2, C_TEXT));
    CHECK(ui_hit(&a, 200, GFX_H - ui_strip_h() / 2).kind == HIT_TILE && ui_hit(&a, 200, GFX_H - ui_strip_h() / 2).index == CT_CYD);
    ui_set_touch(1);   /* touch: a finger-tall strip, its whole height a target */
    ui_draw(&a);
    CHECK(ui_strip_h() >= 30 && ui_hit(&a, 200, GFX_H - ui_strip_h() + 1).index == CT_CYD && ui_hit(&a, 200, GFX_H - 1).index == CT_CYD);
    ui_set_touch(0);
    ui_draw(&a);
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.conn_sel == CT_CYD);
    app_key(&a, KEY_DOWN_, 0);
    CHECK(a.conn_sel == CT_CYD);
    app_key(&a, KEY_UP_, 0);   /* back to the column Down came from */
    CHECK(a.conn_sel == 4);
    a.conn_sel = CT_CYD;
    app_key(&a, KEY_NEXT, 0);
    CHECK(a.tab == TAB_STATUS && a.conn_sel == CT_CYD);
    app_key(&a, KEY_BACK, 0);
    char r[128];
    CHECK(app_cmd(&a, "set tabs conn,settings", r, sizeof r) == 0);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(app_shown_index(&a, TAB_CYD) < 0 && a.tab == TAB_CONN && a.conn_sel == CT_CYD);
    app_key(&a, KEY_OK, 0);
    CHECK(a.tab == TAB_CYD);
    app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_CYD);   /* hidden but there: stays */
    app_key(&a, KEY_BACK, 0);
    a.cydst.linked = 0;   /* the CYD went: the strip with it, the selection back on the tiles */
    app_tick(&a, t += 0.5);
    CHECK(!conn_strip(&a) && a.conn_sel == 4);
    app_cyd_dir = "/nonexistent/cydscreen";
    CHECK(app_cmd(&a, "set tabs -", r, sizeof r) == 0);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);

    /* an add-on tab: the 9th, on key '9' */
    static const jb_tab_t xt = {"XT", 0, NULL, NULL, xt_draw, xt_key, NULL, NULL, NULL};
    CHECK(app_tab_register(&xt) == TAB_COUNT && TAB_COUNT == 9);
    CHECK(app_ntabs() == 10);   /* CYD hidden: the add-on is the 9th shown */
    app_key(&a, KEY_CHAR, '9');
    CHECK(a.tab == TAB_COUNT);
    ui_draw(&a);
    app_key(&a, KEY_NEXT, 0);   /* wraps to Connections */
    CHECK(a.tab == TAB_CONN);
    app_shutdown(&a);
}

/* jumpboxd's tabs: the strip, number keys, Tab/Shift-Tab and taps follow the shown list; a hidden tab -> Connections */
static void test_shown_tabs(void)
{
    static app_t a;
    char r[128];
    int ids[APP_SHOWN_MAX];
    double t = 32000;
    put_bl("100\n");
    ui_set_touch(0);
    CHECK(app_init(&a, NULL, 1, t) == 0);
    for (int i = 0; i < 4; i++) app_tick(&a, t += 0.5);
    /* unset (jumpboxd's "-"): the 8 built-ins (no CYD backend), then the add-on (XT, from test_conn_tab), as before */
    CHECK(app_shown(&a, ids) == 9);   /* unread */
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK_STR(a.tabs, "-");
    CHECK(app_shown(&a, ids) == 9);
    for (int i = 0; i < 9; i++) CHECK(ids[i] == (i < TAB_CYD ? i : i + 1));
    static const jb_tab_t mesh = {"MESH", 0, NULL, NULL, xt_draw, xt_key, NULL, NULL, NULL};
    int mt = app_tab_register(&mesh);
    CHECK(mt == TAB_COUNT + 1);
    CHECK(app_shown(&a, ids) == 10 && app_shown_index(&a, mt) == 9);   /* 8 built-ins (no CYD), XT, MESH: 10 */
    app_key(&a, KEY_CHAR, '0');   /* '0': the 10th */
    CHECK((int)a.tab == mt);
    ui_draw(&a);   /* its box: the 10th, from 2 + 9 * 12 */
    CHECK(ui_hit(&a, 2 + 9 * 12 + 6, 8).kind == HIT_TAB && ui_hit(&a, 2 + 9 * 12 + 6, 8).index == mt);
    app_cyd_dir = root;   /* 11 tabs: the 10-shown cap */
    CHECK(app_shown(&a, ids) == 10 && ids[7] == TAB_CYD && app_shown_index(&a, mt) == -1);
    app_cyd_dir = "/nonexistent/cydscreen";
    CHECK(app_cmd(&a, "set tabs " JB_TAB_IDS, r, sizeof r) == 0);   /* the 8 built-ins alone: exact, add-ons hidden */
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(app_shown(&a, ids) == 8 && app_shown_index(&a, mt) == -1 && ids[7] == TAB_SETTINGS);

    a.tab = TAB_WIFI;
    CHECK(app_cmd(&a, "set tabs conn,ts,settings", r, sizeof r) == 0);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_CONN);   /* Wi-Fi no longer shown */
    CHECK(app_shown(&a, ids) == 3 && ids[0] == TAB_CONN && ids[1] == TAB_TS && ids[2] == TAB_SETTINGS);
    CHECK(app_shown_index(&a, TAB_TS) == 1 && app_shown_index(&a, TAB_WIFI) == -1);
    ui_draw(&a);   /* the strip: 3 boxes, tapped by tab number */
    CHECK(ui_hit(&a, 2 + 1 * 12 + 6, 8).kind == HIT_TAB && ui_hit(&a, 2 + 1 * 12 + 6, 8).index == TAB_TS);
    CHECK(ui_hit(&a, 2 + 3 * 12 + 6, 8).kind != HIT_TAB);
    app_key(&a, KEY_CHAR, '2');
    CHECK(a.tab == TAB_TS);
    app_key(&a, KEY_CHAR, '4');
    CHECK(a.tab == TAB_TS);
    app_key(&a, KEY_CHAR, '1');
    a.conn_sel = 2;   /* Right moves along Connections' tiles first */
    app_key(&a, KEY_NEXT, 0);
    CHECK(a.tab == TAB_TS);
    app_key(&a, KEY_NEXT, 0);
    CHECK(a.tab == TAB_SETTINGS);
    app_key(&a, KEY_NEXT, 0);
    CHECK(a.tab == TAB_CONN);
    app_key(&a, KEY_CHAR, '3');
    app_key(&a, KEY_PREV, 0);
    CHECK(a.tab == TAB_TS);

    CHECK(app_cmd(&a, "set tabs conn,ts,mesh,settings", r, sizeof r) == 0);   /* the add-on by its title, lowercased */
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(app_shown(&a, ids) == 4 && ids[2] == mt);
    app_key(&a, KEY_CHAR, '3');
    CHECK((int)a.tab == mt);
    CHECK(app_cmd(&a, "set tabs conn,ts,settings", r, sizeof r) == 0);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_CONN && app_shown_index(&a, mt) == -1);

    CHECK(app_tab_register(&mesh) == TAB_COUNT + 2 && app_tab_register(&mesh) == TAB_COUNT + 3);
    CHECK(app_tab_register(&mesh) == -1);   /* 4 add-on slots */
    app_shutdown(&a);
}

/* touch: what is under a point (ui_hit), and a tap acting on it (app_touch); off, every page as it was */

static void test_touch(void)
{
    static app_t a;
    double t = 31000;
    put_bl("100\n");
    CHECK(app_init(&a, NULL, 1, t) == 0);
    for (int i = 0; i < 10; i++) app_tick(&a, t += 0.5);
    for (int on = 0; on < 2; on++) {
        ui_set_touch(on);
        int rh = ui_row_h(), step = on ? 31 : 12;
        CHECK(rh == (on ? 30 : 14) && ui_body_y() == (on ? 34 : BODY_Y));
        a.tab = TAB_CONN;
        a.sel = 0;
        int shown[APP_SHOWN_MAX], ns = app_shown(&a, shown);
        for (int i = 0; i < ns; i++) {   /* the tab boxes: touch ones at least 30 px tall */
            ui_hit_t h = ui_hit(&a, 2 + i * step + step / 2, 8);
            CHECK(h.kind == HIT_TAB && h.index == shown[i]);
            if (on) CHECK(ui_hit(&a, 2 + i * step, 30).kind == HIT_TAB && ui_hit(&a, 2 + i * step + 29, 2).index == shown[i]);   /* 30x30 */
        }
        for (int i = 0; i < CT_N; i++) {
            int x, y, w, h;
            conn_tile_rect(i, 0, &x, &y, &w, &h);
            CHECK(y >= ui_body_y() + 28 && y + h <= GFX_H);
            ui_hit_t k = ui_hit(&a, x + w / 2, y + h / 2);
            CHECK(k.kind == HIT_TILE && k.index == i);
        }
        a.conn_usb = 1;   /* a notice over the tiles: never a tile under it */
        CHECK(ui_hit(&a, 50, 100).kind == HIT_BUTTON);
        a.conn_usb = 0;
        a.tab = TAB_WIFI;   /* the saved list: under the "Joined" line and its rule */
        for (int r = 0; r <= 2; r += 2) {
            ui_hit_t k = ui_hit(&a, 100, ui_body_y() + 2 + 14 + 3 - 1 + r * rh + rh / 2);
            CHECK(k.kind == HIT_ROW && k.index == r);
        }
        a.tab = TAB_TS;   /* a confirm: its two buttons; nothing else hits, the tabs neither */
        a.sel = 0;
        app_key(&a, KEY_OK, 0);
        CHECK(a.ts_ask == TSR_POWER);
        int b[2] = {-1, -1};
        for (int y = ui_body_y(); y < FTR_Y; y++) {
            ui_hit_t k = ui_hit(&a, GFX_W / 2, y);
            CHECK(k.kind == HIT_NONE || k.kind == HIT_BUTTON);
            if (k.kind == HIT_BUTTON && b[k.index] < 0) b[k.index] = y;
        }
        CHECK(b[0] > 0 && b[1] > b[0] && b[1] - b[0] == rh);
        CHECK(ui_hit(&a, 8, 8).kind == HIT_NONE);
        tap(&a, GFX_W / 2, b[0] + 2);   /* Cancel */
        CHECK(!a.ts_ask && a.sim.ts == TS_UP);
        app_key(&a, KEY_OK, 0);
        tap(&a, GFX_W / 2, b[1] + 2);   /* Turn off */
        CHECK(!a.ts_ask && a.sim.ts == TS_OFF);
        app_key(&a, KEY_OK, 0);   /* on again */
        for (int i = 0; i < 6; i++) app_tick(&a, t += 0.5);
        CHECK(a.sim.ts == TS_UP);

        /* app_touch: a tap on the Wi-Fi tile opens Wi-Fi; a drag doesn't */
        a.tab = TAB_CONN;
        app_touch(&a, 1, 50, 100);
        app_touch(&a, 0, 55, 104);
        CHECK(a.tab == TAB_WIFI && a.sel == 0);
        a.tab = TAB_CONN;
        app_touch(&a, 1, 50, 100);
        app_touch(&a, 0, 90, 100);
        CHECK(a.tab == TAB_CONN && !a.conn_usb && !a.setup.screen);
        app_touch(&a, 1, 50, 100);   /* away and back: still a drag */
        app_touch(&a, 1, 80, 100);
        app_touch(&a, 1, 50, 100);
        app_touch(&a, 0, 50, 100);
        CHECK(a.tab == TAB_CONN);
        tap(&a, 2 + 2 * step + 4, 8);   /* a tab */
        CHECK(a.tab == TAB_PORTS);

        /* a row: select + Enter (Wi-Fi row 1: its menu), then the menu's Back */
        a.tab = TAB_WIFI;
        a.sel = 0;
        tap(&a, 100, ui_body_y() + 2 + 14 + 3 + rh + 2);
        CHECK(a.sel == 1 && a.menu);
        CHECK(ui_hit(&a, 100, ui_body_y() + 2 + 14 + 3 + 2).kind != HIT_ROW);   /* the list is under the menu */
        int back = -1;
        for (int y = ui_body_y(); y < FTR_Y && back < 0; y++) {
            ui_hit_t k = ui_hit(&a, 250, y);
            if (k.kind == HIT_BUTTON && k.index == WMENU_BACK) back = y;
        }
        tap(&a, 250, back);
        CHECK(!a.menu);

        /* Settings scrolled to its last row: the visible rows from ui_row_h */
        a.tab = TAB_SETTINGS;
        a.sel = SET_COUNT - 1;
        ui_hit_t k = ui_hit(&a, 100, ui_body_y() + 2 + rh / 2);
        CHECK(k.kind == HIT_ROW && k.index == SET_COUNT - 126 / rh);

        /* a drag steps the selection, one row height a step (finger up: later rows); the lift is no tap. Settings'
         * hidden rows by touch alone: drag to Wi-Fi name, then tap it */
        a.sel = 0;
        int af = a.set[SET_AUTOFIND];
        app_touch(&a, 1, 100, 150);
        for (int y = 150; y >= 150 - 5 * rh; y -= 5) app_touch(&a, 1, 100, y);
        CHECK(a.sel == 5);
        app_touch(&a, 0, 100, 150 - 5 * rh);
        for (int i = 0; i < 4; i++) app_tick(&a, t += 0.5);
        CHECK(a.sel == 5 && a.set[SET_AUTOFIND] == af && !a.ed.on && a.tab == TAB_SETTINGS);
        app_touch(&a, 1, 100, 60);
        app_touch(&a, 1, 100, 60 - rh);   /* one step on... */
        app_touch(&a, 1, 100, 60 + rh);   /* ...two back... */
        app_touch(&a, 0, 100, 60 - 2 * rh);   /* ...three on at the lift: 5 + 1 - 2 + 3 */
        CHECK(a.sel == SET_WPS && !a.ed.on);
        app_touch(&a, 1, 100, 150);
        app_touch(&a, 0, 100, 150 - 6 * rh);   /* one more drag: six on (past Tabs and the radios), to Wi-Fi name */
        CHECK(a.sel == SET_SSID && !a.ed.on);
        int sy = -1;
        for (int y = ui_body_y(); y < FTR_Y && sy < 0; y++) {
            k = ui_hit(&a, 100, y);
            if (k.kind == HIT_ROW && k.index == SET_SSID) sy = y;
        }
        tap(&a, 100, sy + 2);
        CHECK(sy > 0 && a.ed.on);
        app_key(&a, KEY_BACK, 0);
        a.sel = SET_FWSAFE;   /* an "again" ask: a tap on nothing ends it, as a key does */
        app_key(&a, KEY_OK, 0);
        CHECK(a.safe_confirm);
        tap(&a, GFX_W - 2, GFX_H - 2);
        CHECK(!a.safe_confirm);
        a.sel = SET_SSID;

        /* the editor: touch gives it Cancel and Save; with keys only, nothing hits */
        a.sel = SET_SSID;
        app_key(&a, KEY_OK, 0);
        CHECK(a.ed.on);
        k = ui_hit(&a, 180, FTR_Y - 16);
        CHECK(on ? k.kind == HIT_BUTTON && k.index == 0 : k.kind == HIT_NONE);
        if (on) tap(&a, 180, FTR_Y - 16);
        else app_key(&a, KEY_BACK, 0);
        CHECK(!a.ed.on);
    }
    ui_set_touch(0);
    a.tab = TAB_CONN;
    a.bl = 0;   /* dark: a tap only wakes it */
    tap(&a, 50, 100);
    CHECK(a.tab == TAB_CONN && a.bl == a.bl_full);
    app_shutdown(&a);
}

/* ---------------- the CYD tab: the shared CYD views (cydscreen/app/views.c) over a fake cydscreen socket ---------------- */

/* a fake cydscreen app.sock: one JSON line per connection, answered by its "cmd"; every request appended to got */
static pid_t fake_cyd(const char *sock, const char *got)
{
    int ls = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", sock);
    unlink(sock);
    CHECK(ls >= 0 && !bind(ls, (struct sockaddr *)&sa, sizeof sa) && !listen(ls, 8));
    pid_t pid = fork();
    if (pid == 0) {
        for (;;) {
            int c = accept(ls, NULL, NULL);
            char b[4096] = "", cmd[32] = "", r[1024];
            if (c < 0) _exit(1);
            if (read(c, b, sizeof b - 1) > 0) {
                FILE *f = fopen(got, "a");
                if (f) { fputs(b, f); fclose(f); }
            }
            sscanf(b, "{\"cmd\":\"%31[^\"]", cmd);
            if (!strcmp(cmd, "status"))
                snprintf(r, sizeof r, "{\"ok\": true, \"version\": \"0.21.0\", \"state\": \"linked\", \"mode\": \"extend\", "
                         "\"firmware\": {\"state\": \"idle\", \"pct\": 0, \"msg\": \"\"}, "
                         "\"connected\": {\"kind\": \"grove\", \"text\": \"Grove, 2.5 Mbaud\"}}\n");
            else if (!strcmp(cmd, "settings"))
                snprintf(r, sizeof r, "{\"ok\": true, \"values\": {\"mode\": \"extend\", \"fill\": \"on\", "
                         "\"battery_sleep_after\": \"0\"}, \"schema\": {\"mode\": {\"type\": \"choice\", \"choices\": "
                         "[\"mirror\", \"extend\"], \"names\": [\"Mirror\", \"Extend\"], \"label\": \"Mode\", \"group\": "
                         "\"Picture\"}, \"battery_sleep_after\": {\"type\": \"choice\", \"choices\": [\"0\", \"30\"], "
                         "\"names\": [\"Never\", \"30 s\"], \"label\": \"Sleep on battery\", \"group\": \"Power\"}}}\n");
            else if (!strcmp(cmd, "video-state"))
                snprintf(r, sizeof r, "{\"ok\": true, \"state\": \"playing\", \"paused\": false, \"muted\": false, "
                         "\"volume\": 80, \"position_s\": 83.4, \"length_s\": 212, \"sound\": true}\n");
            else
                snprintf(r, sizeof r, "{\"ok\": true}\n");
            if (write(c, r, strlen(r)) < 0) _exit(1);
            close(c);
        }
    }
    close(ls);
    return pid;
}

/* the body band [y, y + h) is exactly what ref draws there (on the band's background) */
static uint16_t kept_fb[GFX_H][GFX_W];
static int band_is(int y, int h, void (*ref)(int y))
{
    memcpy(kept_fb, gfx_fb, sizeof kept_fb);
    gfx_rect(0, y, GFX_W, h, gfx_fb[y][0]);
    ref(y + 2);
    int same = !memcmp(kept_fb, gfx_fb, sizeof kept_fb);
    memcpy(gfx_fb, kept_fb, sizeof kept_fb);
    return same;
}
static void ref_link(int y) { cv_draw_row(0, y, GFX_W, "Link", "Grove, 2.5 Mbaud", C_GREEN, 0); }
static void ref_mode(int y) { cv_draw_row(0, y, GFX_W, "Mode", "Extend", C_ACCENT, 1); }
static void ref_sleep(int y) { cv_draw_row(0, y, GFX_W, "Sleep on battery", "Never", C_ACCENT, 1); }
static void ref_down(int y) { gfx_text(FONT_SMALL, 12, y, "CYD service not running", C_AMBER, GFX_W - 24); }

static void test_cyd_tab(void)
{
    static app_t a;
    char r[128], sock[96], got[96], dir[96];
    int ids[APP_SHOWN_MAX], fh = gfx_font_h(FONT_SMALL);
    double t = 33000;
    snprintf(sock, sizeof sock, "%s/cyd.sock", root);
    snprintf(got, sizeof got, "%s/cyd-got", root);
    snprintf(dir, sizeof dir, "%s/no-cydscreen", root);
    setenv("CYDSCREEN_SOCK", sock, 1);
    put_bl("100\n");
    ui_set_touch(0);
    CHECK(app_init(&a, NULL, 1, t) == 0);
    for (int i = 0; i < 4; i++) app_tick(&a, t += 0.5);

    /* no /run/cydscreen: no CYD tab, in the strip, on the number keys or in the Tabs editor */
    app_cyd_dir = dir;
    CHECK(!app_tab_exists(TAB_CYD) && app_tab_exists(TAB_WIFI));
    CHECK(app_shown(&a, ids) == 8 && app_shown_index(&a, TAB_CYD) == -1 && ids[7] == TAB_SETTINGS);
    app_key(&a, KEY_CHAR, '8');
    CHECK(a.tab == TAB_SETTINGS);
    while (a.sel < SET_TABS) app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    CHECK(a.tabed && a.tabed_n == 8);
    for (int i = 0; i < a.tabed_n; i++) CHECK(a.tabed_tab[i] != TAB_CYD);
    app_key(&a, KEY_BACK, 0);
    CHECK(app_cmd(&a, "set tabs conn,cyd,settings", r, sizeof r) == 0);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(app_shown(&a, ids) == 2 && ids[1] == TAB_SETTINGS);
    app_key(&a, KEY_CHAR, '2');   /* the editor keeps the saved cyd it can't show: Status shown, cyd still in the list */
    a.sel = SET_TABS;
    app_key(&a, KEY_OK, 0);
    CHECK(a.tabed && a.tabed_on == 2 && a.tabed_tab[2] == TAB_STATUS);
    a.tabed_sel = 2;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_BACK, 0);
    CHECK(app_cmd(&a, "get tabs", r, sizeof r) == 0);
    CHECK_STR(r, "conn,settings,status,cyd");
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    a.tab = TAB_CYD;   /* left on it as the backend goes: home */
    app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_CONN);

    /* the backend's directory: shown, by the list and in the default one (before Settings), in the editor too */
    app_cyd_dir = root;
    app_tick(&a, t += 0.5);
    CHECK(app_shown(&a, ids) == 4 && ids[3] == TAB_CYD);
    CHECK(app_cmd(&a, "set tabs -", r, sizeof r) == 0);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(app_shown(&a, ids) == 9 && ids[7] == TAB_CYD && ids[8] == TAB_SETTINGS && !strcmp(app_tab_name(TAB_CYD), "CYD+"));
    /* the editor on unset: every tab shown, in order; hiding CYD saves the 8 built-ins, exact (CYD stays hidden) */
    app_key(&a, KEY_CHAR, '9');
    CHECK(a.tab == TAB_SETTINGS);
    a.sel = SET_TABS;
    app_key(&a, KEY_OK, 0);
    CHECK(a.tabed && a.tabed_on == 9 && a.tabed_n == 9 && a.tabed_tab[7] == TAB_CYD && a.tabed_tab[8] == TAB_SETTINGS);
    a.tabed_sel = 7;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_BACK, 0);
    CHECK(app_cmd(&a, "get tabs", r, sizeof r) == 0);
    CHECK_STR(r, JB_TAB_IDS);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(app_shown(&a, ids) == 8 && app_shown_index(&a, TAB_CYD) == -1);
    CHECK(app_cmd(&a, "set tabs -", r, sizeof r) == 0);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(app_shown(&a, ids) == 9);

    /* the service down (no socket): the not-running text, Enter does nothing */
    app_key(&a, KEY_CHAR, '8');
    CHECK(a.tab == TAB_CYD);
    app_tick(&a, t += 0.5);
    ui_draw(&a);
    CHECK(band_is(BODY_Y + 6, fh + 4, ref_down));
    app_key(&a, KEY_OK, 0);
    CHECK(a.tab == TAB_CYD);

    /* the service up: Link on Status, Mode on Picture (Right), from its replies; never "use" (reads keep it asleep) */
    pid_t pid = fake_cyd(sock, got);
    app_tick(&a, t += 1.5);
    ui_draw(&a);
    CHECK(band_is(BODY_Y + 6 + fh + 8, fh + 4, ref_link));
    app_key(&a, KEY_NEXT, 0);   /* the views' next page, not the next tab */
    CHECK(a.tab == TAB_CYD);
    app_tick(&a, t += 1.5);
    ui_draw(&a);
    CHECK(band_is(BODY_Y + 6, fh + 4, ref_mode));

    /* touch: 30 px rows, one geometry for drawing and taps. Screens (Right): with Keyboard selected the list has
     * scrolled by one; a tap on its third slot is Keyboard (sent), on its first cp0 (selected, nothing sent) */
    app_key(&a, KEY_NEXT, 0);
    app_tick(&a, t += 1.5);
    ui_set_touch(1);
    int rh = ui_row_h(), s0 = ui_body_y() + 3;
    for (int i = 0; i < 3; i++) app_key(&a, KEY_DOWN_, 0);   /* Apps, cp0, CYD, Keyboard */
    ui_draw(&a);
    unlink(got);
    tap(&a, 100, s0 + 2 * rh + rh / 2);
    CHECK(got_count(got, "{\"cmd\":\"screens-keyboard\"") == 1 && cyd_views_sel(a.cyd) == 3);
    tap(&a, 100, s0 + rh / 2);
    CHECK(cyd_views_sel(a.cyd) == 1 && got_count(got, "{\"cmd\":\"screens-keyboard\"") == 1);
    /* Video (Right): from Source, a tap on the second slot selects Sound; then, scrolled to Play/Stop, a tap on it
     * sends video-stop */
    app_key(&a, KEY_NEXT, 0);
    app_tick(&a, t += 1.5);
    ui_draw(&a);
    tap(&a, 100, s0 + rh + rh / 2);
    CHECK(cyd_views_sel(a.cyd) == 1);
    for (int i = 0; i < 3; i++) app_key(&a, KEY_DOWN_, 0);   /* Picture, Quality, Play: the third slot */
    ui_draw(&a);
    unlink(got);
    tap(&a, 100, s0 + 2 * rh + rh / 2);
    CHECK(got_count(got, "{\"cmd\":\"video-stop\"}") == 1 && cyd_views_sel(a.cyd) == 4);
    ui_set_touch(0);
    for (int i = 0; i < 4; i++) app_key(&a, KEY_UP_, 0);

    /* off touch: Play/Stop while playing sends video-stop; then a tap on that row does too */
    for (int i = 0; i < 4; i++) app_key(&a, KEY_DOWN_, 0);   /* Source, Sound, Picture, Quality, Play */
    unlink(got);
    app_key(&a, KEY_OK, 0);
    CHECK(got_count(got, "{\"cmd\":\"video-stop\"}") == 1);
    app_key(&a, KEY_UP_, 0);
    app_key(&a, KEY_UP_, 0);
    ui_draw(&a);
    tap(&a, 100, BODY_Y + 4 + 4 * (fh + 2) + fh / 2);
    CHECK(got_count(got, "{\"cmd\":\"video-stop\"}") == 2);
    CHECK(!got_has(got, "\"use\""));
    app_key(&a, KEY_NEXT, 0);   /* Settings (Right from Video): rows from the service's schema, never "use" */
    CHECK(a.tab == TAB_CYD);
    app_tick(&a, t += 1.5);
    ui_draw(&a);
    CHECK(band_is(BODY_Y + 2, fh + 4, ref_sleep));
    CHECK(!got_has(got, "\"use\""));
    app_key(&a, KEY_NEXT, 0);   /* Right on the last page (Settings) and Left on the first leave the tab */
    CHECK(a.tab == TAB_SETTINGS);
    app_key(&a, KEY_PREV, 0);
    CHECK(a.tab == TAB_CYD);
    for (int i = 0; i < 4; i++) app_key(&a, KEY_PREV, 0);
    CHECK(a.tab == TAB_CYD);
    app_key(&a, KEY_PREV, 0);
    CHECK(a.tab == TAB_VLANS);
    app_key(&a, KEY_CHAR, '1');   /* number keys still switch tabs */
    CHECK(a.tab == TAB_CONN);
    app_key(&a, KEY_CHAR, '8');
    app_key(&a, KEY_BACK, 0);   /* Esc: home */
    CHECK(a.tab == TAB_CONN);
    unlink(got);
    for (int i = 0; i < 6; i++) app_tick(&a, t += 1);   /* the CYD tab not shown: its views not polled; Connections'
                                                            strip asks status every 5 s, never with "use" */
    CHECK(got_count(got, "{\"cmd\":\"status\"}") == 2 && got_count(got, "{") == 2 && !got_has(got, "\"use\""));
    CHECK(conn_strip(&a) && a.cydst.linked == 1);
    char st[64];
    conn_cyd_text(&a.cydst, st, sizeof st);
    CHECK_STR(st, "Grove 2.5M  0 fps  Extended");
    a.last_key = t - 1000;   /* idle: the screen goes off, and is not asked for */
    app_tick(&a, t += 1);
    CHECK(a.bl == 0);
    unlink(got);
    for (int i = 0; i < 6; i++) app_tick(&a, t += 1);
    CHECK(!got_has(got, "cmd"));
    app_key(&a, KEY_CHAR, ' ');   /* a key wakes it */

    /* mid-edit on the Video page's link, a tabs change that hides CYD goes home and drops the half-typed link */
    app_key(&a, KEY_CHAR, '8');
    for (int i = 0; i < 3; i++) app_key(&a, KEY_NEXT, 0);   /* Status, Picture, Screens, Video */
    app_tick(&a, t += 1.5);
    while (cyd_views_sel(a.cyd)) app_key(&a, KEY_UP_, 0);   /* the top row, Source */
    app_key(&a, KEY_OK, 0);   /* Source: File, then Link */
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);   /* the Link row: typing */
    CHECK(a.tab == TAB_CYD && cyd_views_editing(a.cyd));
    CHECK(app_cmd(&a, "set tabs conn,settings", r, sizeof r) == 0);
    a.next_settings = 0;
    app_tick(&a, t += 0.5);
    CHECK(a.tab == TAB_CONN && !cyd_views_editing(a.cyd));
    CHECK(app_cmd(&a, "set tabs -", r, sizeof r) == 0);

    stop_fake(pid);
    unsetenv("CYDSCREEN_SOCK");
    app_cyd_dir = dir;
    app_shutdown(&a);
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
    app_cyd_dir = "/nonexistent/cydscreen";   /* no CYD backend unless a test makes one */

    test_status_parse();
    test_conn_view();
    test_conn_cyd();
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
    test_radio_rows();
    test_settings_power_tabs();
    test_safe_mode_row();
    test_web_row();
    test_settings_edit();
    test_vlan_edit();
    test_number_keys();
    test_icon_strip();
    test_wifi_via();
    test_ports();
    test_wifi_autojoin();
    test_links_parse();
    test_real_links();
    test_ts_rows();
    test_join_toggle();
    test_ts_qr();
    test_ts_exit_picker();
    test_ts_confirms();
    test_ts_slow_verb();
    test_ts_errors();
    test_setup_first_boot();
    test_setup_page();
    test_setup_demo();
    test_setup_settings();
    test_setup_wifi_read();
    test_setup_token_refresh();
    test_setup_progress_bars();
    test_touch();
    test_ports_cadence();
    test_cyd_tab();
    test_conn_tab();   /* registers an add-on tab */
    test_shown_tabs();   /* last: registers more */

    snprintf(cmd, sizeof cmd, "rm -rf %s", root);
    if (system(cmd)) return 1;
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    printf("all screen tests passed\n");
    return 0;
}
