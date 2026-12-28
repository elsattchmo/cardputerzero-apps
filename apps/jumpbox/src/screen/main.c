/* jumpbox: screen app for jumpboxd (hotspot on/off, Wi-Fi QR, VLAN profiles, power options).
 *
 *   jumpbox [--demo] [--screenshots DIR]
 *
 * Exits on a long Esc; the daemon keeps running. --demo runs an in-process dry-run daemon. Add-ons in
 * /usr/lib/jumpbox/plugins (plugin.h) load first; with any, the version reads "<v> private".
 */
#define _DEFAULT_SOURCE
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "app.h"
#include "cydscreen/app/views.h"
#include "net/net.h"
#include "platform/plat.h"
#include "ui/gfx.h"

static volatile sig_atomic_t stop;
static app_t app;
static void redraw(void) { ui_draw(&app); plat_present(&gfx_fb[0][0]); }   /* the CYD views, before a long ask */
static void on_signal(int s) { (void)s; stop = 1; }

static int shot(app_t *a, const char *dir, const char *name)
{
    char path[512];
    a->msg[0] = 0;
    ui_draw(a);
    snprintf(path, sizeof path, "%s/%s.ppm", dir, name);
    if (gfx_save_ppm(path)) {
        perror(path);
        return 1;
    }
    printf("wrote %s\n", path);
    return 0;
}

static void ticks(app_t *a, double *t, double secs)
{
    for (double end = *t + secs; *t < end;) app_tick(a, *t += 0.25);
}

/* Every tab of the demo at a fixed point in time, then the screens reached with keys: 320x170 PPMs, no window system */
static int screenshots(const char *dir)
{
    static app_t a;
    double t = 1000;
    char name[64];
    app_cyd_dir = "/nonexistent/cydscreen";   /* the tabs as on any JumpBox; the CYD tab's own shots below */
    if (app_init(&a, NULL, 1, t)) {
        fprintf(stderr, "jumpbox: start failed (demo daemon, or out of memory)\n");
        return 1;
    }
    ticks(&a, &t, 12);   /* past the first gateway check, before the screen dims */
    int rc = 0;
    int shown[APP_SHOWN_MAX], ns = app_shown(&a, shown);
    for (int i = 0; i < ns && !rc; i++) {   /* the shown tabs, by their number keys */
        a.tab = (tab_t)shown[i];
        a.sel = 0;
        snprintf(name, sizeof name, "%02d-%s", i + 1, app_tab_name(shown[i]));
        rc = shot(&a, dir, name);
    }
    /* the editing screens, reached with keys: Settings > Wi-Fi name, VLANs > action menu, VLANs > + Add profile,
     * Wi-Fi > a saved network's menu, Wi-Fi > + Add network */
    static const struct { tab_t tab; int sel; const char *name; } more[] = {
        {TAB_SETTINGS, SET_SSID, "08-EDITOR"}, {TAB_VLANS, 0, "09-VLAN-MENU"}, {TAB_VLANS, -1, "10-VLAN-FORM"},
        {TAB_WIFI, 1, "11-WIFI-MENU"}, {TAB_WIFI, -2, "12-WIFI-ADD"}};
    for (int i = 0; i < 5 && !rc; i++) {
        a.tab = more[i].tab;
        a.sel = more[i].sel == -1 ? a.n_prof : more[i].sel == -2 ? a.sim.n_saved : more[i].sel;
        app_key(&a, KEY_OK, 0);
        rc = shot(&a, dir, more[i].name);
        app_key(&a, KEY_BACK, 0);
    }
    /* Work-Corp via Phone, from Site-Mast-2 with Tailscale off: join Phone, Tailscale up, join Work-Corp */
    a.tab = TAB_WIFI;
    a.sim.joined = 3;
    sim_cmd(&a.sim, t, "ts down", name, sizeof name);
    sim_cmd(&a.sim, t, "wifi connect Work-Corp", name, sizeof name);
    ticks(&a, &t, 0.5);
    rc = rc || shot(&a, dir, "13-WIFI-JOIN-VIA");
    ticks(&a, &t, 2);
    rc = rc || shot(&a, dir, "14-WIFI-WAIT-TS");
    a.tab = TAB_STATUS;
    a.sel = 0;
    rc = rc || shot(&a, dir, "15-STATUS-CONNECTING");
    a.tab = TAB_WIFI;
    ticks(&a, &t, 1.5);
    rc = rc || shot(&a, dir, "16-WIFI-JOIN-TARGET");
    ticks(&a, &t, 2.5);
    rc = rc || shot(&a, dir, "17-WIFI-JOINED");
    /* the fallback: Tailscale never comes up, so it stays on Phone */
    a.sim.joined = 3;
    a.sim.ts_broken = 1;
    sim_cmd(&a.sim, t, "ts down", name, sizeof name);
    sim_cmd(&a.sim, t, "wifi connect Work-Corp", name, sizeof name);
    ticks(&a, &t, 6);
    rc = rc || shot(&a, dir, "18-WIFI-FALLBACK");
    a.tab = TAB_TS;
    rc = rc || shot(&a, dir, "19-TAILSCALE-FAILED");
    a.sim.ts = TS_OFF;
    rc = rc || shot(&a, dir, "20-TAILSCALE-OFF");
    /* Ports: the list, then the detail views of USB-A, Power and Grove (I2C) */
    a.tab = TAB_PORTS;
    a.sel = 0;
    a.sim.ts = TS_UP;
    static const struct { int port; const char *name; } det[] = {
        {PORT_USBA, "22-PORTS-DETAIL-USB"}, {PORT_POWER, "23-PORTS-DETAIL-POWER"}, {PORT_GROVE, "24-PORTS-GROVE-I2C"}};
    for (int i = 0; i < 3 && !rc; i++) {
        for (a.sel = 0; sim_port_at(&a.sim, a.sel) != det[i].port; a.sel++) {}
        app_key(&a, KEY_OK, 0);
        rc = shot(&a, dir, det[i].name);
        app_key(&a, KEY_BACK, 0);
    }
    /* + Add network > a secured one in range: its password, shown as typed */
    a.tab = TAB_WIFI;
    a.sel = a.sim.n_saved;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);
    app_key(&a, KEY_OK, 0);
    for (const char *c = "my pass 1"; *c; c++) app_key(&a, KEY_CHAR, *c);
    rc = rc || shot(&a, dir, "25-WIFI-PASSWORD");
    app_key(&a, KEY_BACK, 0);
    app_key(&a, KEY_BACK, 0);
    /* Settings > Set up: QR 1 (the hotspot), QR 2 (the phone's page, a demo token), the progress; then the rows */
    a.tab = TAB_SETTINGS;
    a.sel = SET_SETUP;
    app_key(&a, KEY_OK, 0);
    rc = rc || shot(&a, dir, "35-SETUP-JOIN");
    app_key(&a, KEY_OK, 0);
    rc = rc || shot(&a, dir, "36-SETUP-PHONE");
    app_key(&a, KEY_OK, 0);
    ticks(&a, &t, 10);   /* the demo's phone: a step every 3 s */
    rc = rc || shot(&a, dir, "37-SETUP-PROGRESS");
    app_key(&a, KEY_BACK, 0);
    a.sel = SET_SETUP;   /* Auto-find, Uplink order and Set up all in view */
    rc = rc || shot(&a, dir, "38-SETTINGS-SETUP-ROWS");
    app_cyd_dir = "/";   /* any directory: the CYD backend present; its pages from cyd_views_demo, never ticked */
    a.tab = TAB_CYD;
    cyd_views_demo(a.cyd);
    for (int p = 0; p < CYD_V_SETTINGS && !rc; p++) {   /* Settings: 46, after the shots that came before it */
        static const char *const pg[CYD_V_SETTINGS] = {"STATUS", "PICTURE", "SCREENS", "VIDEO"};
        cyd_views_page(a.cyd, p);
        snprintf(name, sizeof name, "%02d-CYD-%s", 39 + p, pg[p]);
        rc = shot(&a, dir, name);
    }
    a.tab = TAB_CONN;   /* Connections with a CYD linked: the strip, then as on the CYD (touch) */
    a.conn_sel = 0;
    a.cydst = (conn_cyd_t){1, "Grove 2.5M", "cp0's screen", 10};
    rc = rc || shot(&a, dir, "43-CONN-CYD");
    ui_set_touch(1);
    rc = rc || shot(&a, dir, "44-CONN-CYD-TOUCH");
    ui_set_touch(0);
    a.tab = TAB_SETTINGS;   /* the Tabs editor, with the CYD tab on offer */
    a.sel = SET_TABS;
    app_key(&a, KEY_OK, 0);
    rc = rc || shot(&a, dir, "45-TABS-EDITOR");
    app_key(&a, KEY_BACK, 0);
    a.tab = TAB_CYD;
    cyd_views_page(a.cyd, CYD_V_SETTINGS);
    rc = rc || shot(&a, dir, "46-CYD-SETTINGS");
    a.tab = TAB_JOIN;
    a.sel = 1;
    rc = rc || shot(&a, dir, "47-JOIN-WEB");
    ui_set_touch(1);
    rc = rc || shot(&a, dir, "48-JOIN-WEB-TOUCH");
    ui_set_touch(0);
    a.sel = 0;
    app_cyd_dir = "/nonexistent/cydscreen";
    a.tab = TAB_SETTINGS;
    for (int tab = TAB_COUNT; tab < app_ntabs() && !rc; tab++) {   /* each add-on tab's next page (Right) */
        a.tab = (tab_t)tab;
        app_key(&a, KEY_NEXT, 0);
        ticks(&a, &t, 1);
        snprintf(name, sizeof name, "%02d-%s-NEXT", 26 + tab - TAB_COUNT, app_tab_name(tab));
        rc = shot(&a, dir, name);
        app_key(&a, KEY_PREV, 0);
    }
    /* privacy: a call (mic + speaker) and a web shell with remote control: red icons and the bars */
    a.sim.ts_broken = 0;
    sim_cmd(&a.sim, t, "ts up", name, sizeof name);
    ticks(&a, &t, 2);
    /* Tailscale: the exit node picker, the off confirm, then logged out: the Log in row and its QR */
    a.tab = TAB_TS;
    a.sel = 1;
    app_key(&a, KEY_OK, 0);
    app_key(&a, KEY_DOWN_, 0);   /* laptop: offline, refused */
    rc = rc || shot(&a, dir, "30-TAILSCALE-EXIT-NODE");
    app_key(&a, KEY_BACK, 0);
    a.sel = 0;
    app_key(&a, KEY_OK, 0);
    rc = rc || shot(&a, dir, "31-TAILSCALE-CONFIRM-OFF");
    app_key(&a, KEY_BACK, 0);
    snprintf(a.sim.ts_ierr, sizeof a.sim.ts_ierr, "serve: access denied");   /* a later failure: on the last row */
    rc = rc || shot(&a, dir, "34-TAILSCALE-ERROR");
    a.sim.ts_ierr[0] = 0;
    sim_cmd(&a.sim, t, "ts logout", name, sizeof name);
    rc = rc || shot(&a, dir, "32-TAILSCALE-LOGIN");
    app_key(&a, KEY_OK, 0);
    rc = rc || shot(&a, dir, "33-TAILSCALE-LOGIN-QR");
    app_key(&a, KEY_BACK, 0);
    sim_cmd(&a.sim, t, "ts up", name, sizeof name);
    ticks(&a, &t, 2);
    a.tab = TAB_STATUS;
    snprintf(a.call_state, sizeof a.call_state, "connected");
    a.remote = REMOTE_SHELL | REMOTE_CONTROL | REMOTE_USB;
    rc = rc || shot(&a, dir, "21-STATUS-PRIVACY");
    app_shutdown(&a);
    return rc;
}

int main(int argc, char **argv)
{
    const char *shots = NULL;
    int demo = 0;
    app_plugins_load();
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--version")) {
            printf("jumpbox " APP_VERSION "%s\n", plugins_count() ? " private" : "");
            return 0;
        } else if (!strcmp(argv[i], "--demo"))
            demo = 1;
        else if (!strcmp(argv[i], "--screenshots") && i + 1 < argc)
            shots = argv[++i];
        else {
            fprintf(stderr, "usage: %s [--version] [--demo] [--screenshots DIR]\n", argv[0]);
            return 2;
        }
    }
    if (shots)
        return screenshots(shots);
    struct sigaction sa;   /* SIGTERM/SIGINT: leave the loop so the backlight is restored */
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sa.sa_flags = SA_RESTART;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);

    if (plat_init() != 0) {
        fprintf(stderr, "jumpbox: display init failed\n");
        return 1;
    }
    cyd_views_redraw = redraw;
    if (app_init(&app, NULL, demo, net_now())) {
        fprintf(stderr, "jumpbox: start failed (demo daemon, or out of memory)\n");
        plat_shutdown();
        return 1;
    }
    ui_set_touch(plat_has_touch());   /* the CYD: finger-sized rows; also opts in to the touch fd */
    while (!stop) {
        key_t_ k;
        int down, x, y;
        while (plat_poll_key(&k))
            if (app_key(&app, k.kind, k.ch)) stop = 1;
        while (plat_poll_touch(&down, &x, &y)) app_touch(&app, down, x, y);   /* drained every pass */
        app_tick(&app, net_now());
        if (app.bl) {   /* backlight off: nothing to see, save the battery */
            ui_draw(&app);
            plat_present(&gfx_fb[0][0]);
        }
        nanosleep(&(struct timespec){0, 50000000L}, NULL);
    }
    app_shutdown(&app);
    plat_shutdown();
    return 0;
}
