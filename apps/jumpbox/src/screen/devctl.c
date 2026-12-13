/* Device controls on the Cardputer screen: the PIN lock, low-power mode and the power source.
 *
 * Lock: with a PIN set (from the web, or Settings > Screen PIN here), the screen locks at start and after the PIN's
 * idle minutes without a key. The lock screen shows the time and battery and takes only digits, Bksp, Esc (clear),
 * Enter (jumpboxd checks the PIN and runs the wrong-try delay) and H: the hotspot toggle stays usable so a technician
 * can always bring the hotspot up for recovery. Everything else, Firewall safe mode included, is behind the PIN. The
 * web screen mirror's remote keys arrive through the same keyboard path, so they meet the same lock.
 * Low power: jbweb owns the mode ("lowpower" on its socket); while on, the backlight stays off and any key ends it. */
#define _GNU_SOURCE
#include "app.h"
#include "../common/power.h"
#include "../../../linkprobe/src/platform/plat.h"
#include "ui/gfx.h"
#include "ui/tabs.h"

#include <stdio.h>
#include <string.h>
#include <time.h>

void dev_tick(app_t *a, double now)
{
    char r[128];
    if (now >= a->next_dev) {
        int set, idle, wait;
        a->next_dev = now + 2;
        if (!app_cmd(a, "pin status", r, sizeof r) && sscanf(r, "set=%d idle=%d wait=%d", &set, &idle, &wait) == 3) {
            if (!a->pin_known && set) a->locked = 1;   /* at start: locked */
            if (!set) a->locked = 0;                   /* removed (Forgot PIN from the web) */
            a->pin_known = 1;
            a->pin_set = set;
            a->pin_idle = idle > 0 ? idle : 5;
        }
        if (!a->demo || a->call_poll) a->lowpower = !app_web(a, "lowpower", r, sizeof r) && !strcmp(r, "OK 1");
        if (!a->demo) a->bat_src = power_source();
    }
    if (a->pin_set && !a->locked && now - a->last_key >= a->pin_idle * 60.0) {
        a->locked = 1;
        a->pin_in[0] = 0;
        a->ed.on = a->form = a->menu = a->wadd = a->tabed = a->pdet = 0;   /* nothing half-typed waits behind the lock */
    }
}

static void lock_key(app_t *a, int kind, char ch)
{
    char line[32], r[128];
    size_t l = strlen(a->pin_in);
    if (kind == KEY_CHAR && (ch | 0x20) == 'h') {   /* recovery: the hotspot, PIN or not */
        app_hotspot(a);
        return;
    }
    if (kind == KEY_CHAR && ch >= '0' && ch <= '9') {
        if (l < 8) {
            a->pin_in[l] = ch;
            a->pin_in[l + 1] = 0;
        }
        return;
    }
    if (kind == KEY_BKSP && l) a->pin_in[l - 1] = 0;
    if (kind == KEY_BACK) a->pin_in[0] = 0;
    if (kind != KEY_OK || !l) return;   /* KEY_QUIT too: the app can't be left while locked */
    snprintf(line, sizeof line, "pin check %s", a->pin_in);
    a->pin_in[0] = 0;
    int rc = app_cmd(a, line, r, sizeof r);
    if (!rc) {
        a->locked = 0;
        app_toast(a, "Unlocked");
    } else {
        app_toast(a, rc == -2 ? "JumpBox service down: can't check the PIN (H still works)" : r);
    }
}

/* Settings > Screen PIN: the current PIN (when one is set), then the new one; an empty new PIN removes it */
static void pin_edit(app_t *a, const char *cmd, const char *title, const char *hint)
{
    a->ed.on = 1;
    a->ed.web = a->ed.spaces = 0;
    a->ed.mask = 1;
    a->ed.title = title;
    a->ed.hint = hint;
    a->ed.max = 8;
    a->ed.buf[0] = 0;
    snprintf(a->ed.cmd, sizeof a->ed.cmd, "%s", cmd);
}

static void pin_edit_done(app_t *a)
{
    char line[64], r[128];
    const char *b = a->ed.buf;
    if (!strcmp(a->ed.cmd, "@pinold")) {
        if (strlen(b) < 4) return;
        snprintf(a->pin_old, sizeof a->pin_old, "%.8s", b);
        pin_edit(a, "@pinnew", "New screen PIN", "4-8 digits; empty removes the PIN");
        return;
    }
    if (b[0] && (strlen(b) < 4 || strspn(b, "0123456789") != strlen(b))) {
        app_toast(a, "PIN: 4 to 8 digits");
        return;
    }
    if (!b[0]) snprintf(line, sizeof line, "pin clear%s%s", a->pin_old[0] ? " " : "", a->pin_old);
    else snprintf(line, sizeof line, "pin set%s%s %.8s", a->pin_old[0] ? " " : "", a->pin_old, b);
    int rc = app_cmd(a, line, r, sizeof r);
    a->pin_old[0] = 0;
    a->ed.on = 0;
    app_toast(a, rc ? r : b[0] ? "Screen PIN saved: locks when idle and at start" : "Screen PIN removed");
    a->next_dev = 0;   /* pin status again now */
}

int dev_key(app_t *a, int kind, char ch)
{
    char r[128];
    if (a->lowpower) {   /* any key ends low-power mode, and only wakes the screen */
        if (app_web(a, "lowpower off", r, sizeof r)) app_toast(a, r);
        a->lowpower = 0;
        if (!a->bl_broken && power_backlight_set(a->bl_full)) a->bl_broken = 1;
        a->bl = a->bl_full;
        return 1;
    }
    if (a->locked) {
        if (a->bl != a->bl_full) return 0;   /* dimmed or off: app_key's wake takes the key */
        lock_key(a, kind, ch);
        return 1;
    }
    if (a->ed.on && !strncmp(a->ed.cmd, "@pin", 4)) {
        if (kind == KEY_OK) {
            pin_edit_done(a);
            return 1;
        }
        if (kind == KEY_CHAR && (ch < '0' || ch > '9')) return 1;   /* digits only */
        if (kind == KEY_BACK) a->pin_old[0] = 0;
        return 0;
    }
    if (a->ed.on || a->form || a->menu || a->wadd || a->tabed || a->pdet || a->call_screen || a->setup.screen || a->bl != a->bl_full) return 0;
    if (a->tab == TAB_SETTINGS && kind == KEY_OK && a->sel == SET_PIN) {
        a->pin_old[0] = 0;
        if (a->pin_set) pin_edit(a, "@pinold", "Current screen PIN", "To change or remove it. Forgot it? Reset it on the web (System)");
        else pin_edit(a, "@pinnew", "New screen PIN", "4-8 digits. The screen locks when idle and at start");
        return 1;
    }
    if (a->tab == TAB_SETTINGS && kind == KEY_OK && a->sel == SET_LOWPOWER) {
        if (app_web(a, "lowpower on", r, sizeof r)) app_toast(a, r);
        else {
            a->lowpower = 1;
            app_toast(a, "Low power: screen off; any key ends it");
        }
        return 1;
    }
    return 0;
}

void dev_setting(const app_t *a, int row, char *v, size_t n)
{
    if (row == SET_PIN && a->pin_set) snprintf(v, n, "on, locks after %d min", a->pin_idle);
    else if (row == SET_PIN) snprintf(v, n, "%s", a->pin_known ? "off" : "-");
    else snprintf(v, n, "%s", a->lowpower ? "on" : "off - Enter turns on");
}

void dev_draw_lock(const app_t *a)
{
    char t[64];
    time_t now = (time_t)a->now;
    struct tm tm;
    int y = 8;
    localtime_r(&now, &tm);
    strftime(t, sizeof t, "%H:%M", &tm);
    gfx_text(FONT_SMALL, 8, y, "Locked", C_ACCENT, 0);
    gfx_text(FONT_SMALL, GFX_W - 8 - 5 * 7, y, t, C_TEXT, 0);
    y += 18;
    if (a->bat_pct >= 0) snprintf(t, sizeof t, "Battery %d%%  %s", a->bat_pct, power_source_text(a->bat_src));
    else snprintf(t, sizeof t, "Battery unknown");
    gfx_text(FONT_SMALL, 8, y, t, C_DIM, GFX_W - 16);
    y += 22;
    gfx_text(FONT_SMALL, 8, y, "PIN", C_DIM, 0);
    for (int i = 0; i < 8; i++) {   /* a box per digit typed, empty boxes up to four */
        int x = 40 + i * 16;
        if (i < (int)strlen(a->pin_in)) gfx_rect(x, y + 2, 10, 10, C_TEXT);
        else if (i < 4) gfx_frame(x, y + 2, 10, 10, C_LINE);
    }
    y += 24;
    snprintf(t, sizeof t, "Hotspot %s", a->st.ap == 1 ? "on" : a->st.valid ? "off" : "?");
    gfx_text(FONT_SMALL, 8, y, t, a->st.ap == 1 ? C_GREEN : C_DIM, 0);
    if (a->msg[0] && a->now < a->msg_until) gfx_text(FONT_SMALL, 8, y + 18, a->msg, C_AMBER, GFX_W - 16);
    gfx_rect(0, GFX_H - 16, GFX_W, 1, C_LINE);
    gfx_text(FONT_SMALL, 4, GFX_H - 15, "Digits + Enter unlock   H hotspot on/off", C_DIM, GFX_W - 8);
}
