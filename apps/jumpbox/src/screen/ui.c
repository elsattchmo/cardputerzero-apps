#define _DEFAULT_SOURCE
#include <stdio.h>
#include <string.h>

#include "app.h"
#include "../common/power.h"
#include "ui/gfx.h"
#include "ui/tabs.h"
#include "../../third_party/qrcodegen.h"

const char *const tab_names[TAB_COUNT] = {"STATUS", "PORTS", "WI-FI", "TAILSCALE", "JOIN", "VLANS", "SETTINGS"};

#define ROW_H 14
#define CW 7   /* FONT_SMALL width */

static uint16_t state_color(const jb_status_t *s)
{
    return !s->valid ? C_RED : s->busy == 1 ? C_AMBER : s->ap == 1 || s->routing == 1 ? C_GREEN : C_GREY;
}

/* word-wrapped small text from (x, y) within w pixels; returns the y below it */
static int wrap(int x, int y, int w, const char *s, uint16_t c)
{
    int cols = w / CW;
    while (*s) {
        int n = (int)strlen(s);
        if (n > cols) {
            n = cols;
            while (n > cols / 3 && s[n] != ' ') n--;
            if (s[n] != ' ') n = cols;
        }
        char line[64];
        snprintf(line, sizeof line, "%.*s", n < 63 ? n : 63, s);
        gfx_text(FONT_SMALL, x, y, line, c, 0);
        s += n;
        s += strspn(s, " ");
        y += ROW_H;
    }
    return y;
}

static void row_at(int i, const char *label, const char *value, uint16_t c, int sel)
{
    int y = BODY_Y + 2 + i * ROW_H;
    if (sel) gfx_rect(0, y - 1, GFX_W, ROW_H, C_PANEL);
    gfx_text(FONT_SMALL, 4, y, label, sel ? C_ACCENT : C_DIM, 150);
    gfx_text(FONT_SMALL, 160, y, value, c, GFX_W - 164);
}

/* ---------------- link + I/O icons ---------------- */
/* 12x12: '#' in the state colour; '1'-'3' Wi-Fi arcs, lit up to the signal level, the rest dim */
static const char *const ic_wifi[12] = {
    "............", "............", "..33333333..", ".33......33.", "3...2222...3", "..22222222..",
    ".22......22.", "....1111....", "...1....1...", ".....##.....", "....####....", "....####...."};
static const char *const ic_lan[12] = {
    "....####....", "....#..#....", "....####....", ".....##.....", "..########..", "..#......#..",
    "..#......#..", ".###....###.", ".#.#....#.#.", ".###....###.", "............", "............"};
static const char *const ic_ap[12] = {
    "............", ".#........#.", "#..#....#..#", "#.#..##..#.#", "#.#.#..#.#.#", "#.#..##..#.#",
    "#..#.##.#..#", ".#...##...#.", ".....##.....", "....#..#....", "...#....#...", "..########.."};
static const char *const ic_ts[12] = {   /* a 3x3 dot grid, after Tailscale's mark */
    "............", ".##..##..##.", ".##..##..##.", "............", "............", ".##..##..##.",
    ".##..##..##.", "............", "............", ".##..##..##.", ".##..##..##.", "............"};
static const char *const ic_mic[12] = {
    "....####....", "...#....#...", "...#....#...", "...#....#...", "...#....#...", ".#.#....#.#.",
    ".#..####..#.", "..#......#..", "...######...", ".....##.....", ".....##.....", "...######..."};
static const char *const ic_cam[12] = {
    "............", "...####.....", ".##########.", ".#........#.", ".#..####..#.", ".#.#....#.#.",
    ".#.#....#.#.", ".#..####..#.", ".#........#.", ".##########.", "............", "............"};
static const char *const ic_spk[12] = {
    "......#.....", ".....##..#..", "....#.#...#.", "####..#.#..#", "#.....#..#.#", "#.....#..#.#",
    "####..#.#..#", "....#.#...#.", ".....##..#..", "......#.....", "............", "............"};
static const char *const ic_shell[12] = {
    "############", "#..........#", "#.#........#", "#..#.......#", "#...#......#", "#..#.......#",
    "#.#..####..#", "#..........#", "############", "............", "............", "............"};
static const char *const ic_ctl[12] = {   /* a pointer: someone else drives the keys */
    "#...........", "##..........", "#.#.........", "#..#........", "#...#.......", "#....#......",
    "#.....#.....", "#..####.....", "#.#..#......", "##...#......", "#.....#.....", "......#....."};

static const char *const ic_usb[12] = {   /* the USB trident: a device shared out */
    ".....##.....", "....####....", ".....##.....", "#....##.....", "##...##..##.", ".#...##..##.",
    "..#..##.#...", "...#.####...", "....###.....", ".....##.....", ".....##.....", "....####...."};

static const char *const ic_bt[12] = {   /* the Bluetooth rune */
    ".....#......", ".....##.....", ".....#.#....", "..#..#..#...", "...#.#.#....", "....###.....",
    "....###.....", "...#.#.#....", "..#..#..#...", ".....#.#....", ".....##.....", ".....#......"};

#define C_BLUE RGB(52, 120, 246)

static uint16_t ls_color(int st)
{
    return st == LS_UP ? C_GREEN : st == LS_BUSY ? C_AMBER : st == LS_FAULT ? C_RED : st == LS_READY ? C_BLUE : C_GREY;
}

static void draw_icon(int x, int y, const char *const *bmp, uint16_t c, int level)
{
    for (int r = 0; r < 12; r++)
        for (int k = 0; k < 12; k++) {
            char p = bmp[r][k];
            if (p == '#') gfx_rect(x + k, y + r, 1, 1, c);
            else if (p >= '1' && p <= '3') gfx_rect(x + k, y + r, 1, 1, p - '0' <= level ? c : C_LINE);
        }
}

static const char *seq_text(const sim_t *s, char *out, size_t n)
{
    if (s->seq == SEQ_TS) snprintf(out, n, "Waiting for Tailscale...");
    else snprintf(out, n, "Joining %.32s...", s->saved[s->seq == SEQ_VIA ? s->seq_via : s->seq_to].name);
    return out;
}

static void lk_wifi(const app_t *a, lv_t *v)
{
    static const char *const strength[] = {"weak", "fair", "good", "strong"};
    const sim_t *s = &a->sim;
    if (s->seq != SEQ_IDLE) {
        v->st = LS_BUSY;
        seq_text(s, v->detail, sizeof v->detail);
    } else if (s->joined >= 0) {
        const sim_net_t *w = &s->saved[s->joined];
        v->st = LS_UP;
        v->level = w->level < 0 ? 0 : w->level;
        snprintf(v->detail, sizeof v->detail, "%.32s, %s signal", w->name, strength[v->level]);
    } else if (s->w_state == 1 || s->w_state == 2) {   /* joining, or on a network not in the saved list (yet) */
        v->st = s->w_state == 1 ? LS_BUSY : LS_UP;
        snprintf(v->detail, sizeof v->detail, s->w_state == 1 ? "Joining %.32s..." : "%.32s", s->w_ssid);
    } else if (s->w_state == 3) {
        v->st = LS_FAULT;
        snprintf(v->detail, sizeof v->detail, "join failed");
    } else {
        v->st = LS_OFF;
        snprintf(v->detail, sizeof v->detail, "not joined");
    }
}

static void lk_lan(const app_t *a, lv_t *v)
{
    const jb_status_t *s = &a->st;
    int on = 0;
    for (int i = 0; i < a->n_prof; i++) on += a->prof[i].on;
    char vl[24] = "";
    if (on) snprintf(vl, sizeof vl, ", %d VLAN%s", on, on == 1 ? "" : "s");
    if (!strcmp(s->uplink, "wired")) {
        v->st = s->internet == 1 ? LS_UP : LS_BUSY;
        snprintf(v->detail, sizeof v->detail, "uplink, %s%s", s->internet == 1 ? "internet" : "no internet", vl);
    } else {
        v->st = on ? LS_UP : LS_OFF;
        snprintf(v->detail, sizeof v->detail, "%s", on ? vl + 2 : "no wired uplink");
    }
}

static void lk_ap(const app_t *a, lv_t *v)
{
    const jb_status_t *s = &a->st;
    int n = s->clients < 0 ? 0 : s->clients;
    v->st = !s->valid ? LS_OFF : s->busy == 1 ? LS_BUSY : s->ap == 1 ? LS_UP : LS_OFF;
    if (s->ap != 1) {
        snprintf(v->detail, sizeof v->detail, "off - Enter or H turns on");
        return;
    }
    v->count = n;
    snprintf(v->detail, sizeof v->detail, "%d client%s%s", n, n == 1 ? "" : "s", s->routing == 1 ? "" : ", no routing");
}

static void lk_ts(const app_t *a, lv_t *v)
{
    const sim_t *s = &a->sim;
    int up = 0;
    for (int i = 0; i < s->n_peer; i++) up += s->peer[i].online;
    v->st = s->ts == TS_UP ? LS_UP : s->ts == TS_STARTING || s->ts == TS_LOGIN ? LS_BUSY : s->ts == TS_FAULT ? LS_FAULT : LS_OFF;
    if (s->ts == TS_UP) snprintf(v->detail, sizeof v->detail, "%s, %d peer%s online", s->ts_addr, up, up == 1 ? "" : "s");
    else snprintf(v->detail, sizeof v->detail, "%s", s->ts == TS_STARTING ? "starting..." : s->ts == TS_LOGIN ? "log in (tab 4)"
                  : s->ts == TS_FAULT ? "not connecting" : "off");
}

/* cp0's own Bluetooth: no icon while jbweb can't say; grey off, blue on, green with a phone or laptop on it */
static void lk_bt(const app_t *a, lv_t *v)
{
    v->st = a->bt == BT_ABSENT ? LS_ABSENT : a->bt == BT_CLIENT ? LS_UP : a->bt == BT_ON ? LS_READY : LS_OFF;
    if (a->bt_code[0]) snprintf(v->detail, sizeof v->detail, "pairing: Y accepts, N rejects");
    else if (a->bt == BT_CLIENT) snprintf(v->detail, sizeof v->detail, "%.24s connected", a->bt_name[0] ? a->bt_name : "a device");
    else if (a->bt_disc > 0) snprintf(v->detail, sizeof v->detail, "discoverable %d s", a->bt_disc);
    else snprintf(v->detail, sizeof v->detail, a->bt == BT_ON ? "on - Enter or B: discoverable" : "off (System > Services)");
}

/* I/O: shown only while in use; red = someone can hear, see or drive this device */
static int talking(const app_t *a) { return !strcmp(a->call_state, "connected"); }
static void io_mic(const app_t *a, lv_t *v) { v->st = !talking(a) ? LS_ABSENT : a->call_muted ? LS_BUSY : LS_LIVE; }
static void io_cam(const app_t *a, lv_t *v) { (void)a; v->st = LS_ABSENT; }   /* no camera source yet */
static void io_spk(const app_t *a, lv_t *v) { v->st = talking(a) ? LS_UP : LS_ABSENT; }
static void io_shell(const app_t *a, lv_t *v) { v->st = a->remote & REMOTE_SHELL ? LS_LIVE : LS_ABSENT; }
static void io_usb(const app_t *a, lv_t *v) { v->st = a->remote & REMOTE_USB ? LS_LIVE : LS_ABSENT; }
static void io_ctl(const app_t *a, lv_t *v) { v->st = a->remote & REMOTE_CONTROL ? LS_LIVE : LS_ABSENT; }

/* the strip, left to right; a new link (Bluetooth, LoRa) or I/O is one row here (and a bitmap above). An add-on's
 * links go after the built-in links (ui_link_register), so the array has room for them */
typedef struct {
    const char *name, *label;   /* label: the Status row (links only) */
    const char *const *bmp;
    void (*state)(const app_t *, lv_t *);
    tab_t open;                 /* links: the page Enter opens from Status */
    int io;
    const jb_link_t *ext;       /* an add-on's link: its state() and ctx instead */
} icon_t;
static icon_t icons[16] = {
    {"wifi", "Wi-Fi", ic_wifi, lk_wifi, TAB_WIFI, 0, NULL},
    {"lan", "LAN", ic_lan, lk_lan, TAB_VLANS, 0, NULL},
    {"ap", "Hotspot", ic_ap, lk_ap, TAB_JOIN, 0, NULL},
    {"ts", "Tailscale", ic_ts, lk_ts, TAB_TS, 0, NULL},
    {"bt", "Bluetooth", ic_bt, lk_bt, TAB_NONE, 0, NULL},   /* Enter makes it discoverable, no page */
    {"mic", NULL, ic_mic, io_mic, TAB_STATUS, 1, NULL},
    {"cam", NULL, ic_cam, io_cam, TAB_STATUS, 1, NULL},
    {"spk", NULL, ic_spk, io_spk, TAB_STATUS, 1, NULL},
    {"shell", NULL, ic_shell, io_shell, TAB_STATUS, 1, NULL},
    {"control", NULL, ic_ctl, io_ctl, TAB_STATUS, 1, NULL},
    {"usb", NULL, ic_usb, io_usb, TAB_STATUS, 1, NULL},
};
#define ICONS_ROOM (int)(sizeof icons / sizeof *icons)

static int n_icons(void)
{
    int n = 0;
    while (n < ICONS_ROOM && icons[n].name) n++;
    return n;
}
#define N_ICONS n_icons()

int ui_link_register(const jb_link_t *l)
{
    int n = N_ICONS, at = 0;
    if (!l || !l->name || !l->label || !l->bmp || !l->state || n >= ICONS_ROOM) return -1;
    while (at < n && !icons[at].io) at++;   /* after the links, before the I/O */
    memmove(&icons[at + 1], &icons[at], (size_t)(n - at) * sizeof *icons);
    icons[at] = (icon_t){l->name, l->label, l->bmp, NULL, (tab_t)l->tab, 0, l};
    return 0;
}

static lv_t icon_view(const app_t *a, int i)
{
    lv_t v = {LS_OFF, 3, -1, ""};
    if (icons[i].ext) icons[i].ext->state(icons[i].ext->ctx, &v);
    else icons[i].state(a, &v);
    return v;
}

int ui_icon_state(const app_t *a, const char *name)
{
    for (int i = 0; i < N_ICONS; i++)
        if (!strcmp(icons[i].name, name)) return icon_view(a, i).st;
    return LS_ABSENT;
}

int ui_links(const app_t *a, tab_t *open)
{
    int n = 0;
    for (int i = 0; i < N_ICONS && n < LINK_MAX; i++)
        if (!icons[i].io && icon_view(a, i).st != LS_ABSENT) {
            if (open) open[n] = icons[i].open;
            n++;
        }
    return n;
}

/* ---------------- chrome ---------------- */
/* tab numbers + this tab's name on the left; link icons, I/O in use and the battery on the right */
static void header(const app_t *a)
{
    char t[12];
    gfx_rect(0, 0, GFX_W, HDR_H, C_PANEL);
    for (int i = 0; i < app_ntabs(); i++) {
        int bx = 2 + i * 12, on = (int)a->tab == i;
        gfx_rect(bx, 3, 11, 12, on ? C_ACCENT : C_BG);
        char d[2] = {(char)('1' + i), 0};
        gfx_text(FONT_SMALL, bx + 2, 2, d, on ? C_BG : C_DIM, 0);
    }
    int x = GFX_W - 2;
    if (a->bat_pct >= 0) snprintf(t, sizeof t, "%d%%%s", a->bat_pct, a->bat_src == PWR_CHARGING ? "+" : "");
    else snprintf(t, sizeof t, "--");
    uint16_t bc = a->bat_src == PWR_CHARGING || a->bat_src == PWR_FULL ? C_GREEN   /* plugged in; '+' charging */
                : a->bat_pct >= 0 && a->bat_pct < 15 ? C_RED : C_TEXT;
    x -= (int)strlen(t) * CW;
    gfx_text(FONT_SMALL, x, 2, t, bc, 0);
    x -= 16;   /* battery: 12x8 body, 1px nub, filled to the level */
    gfx_frame(x, 5, 12, 8, bc);
    gfx_rect(x + 12, 7, 1, 4, bc);
    if (a->bat_pct > 0) gfx_rect(x + 2, 7, (a->bat_pct > 100 ? 100 : a->bat_pct) * 8 / 100 + 1, 4, bc);
    x -= 3;
    int prev_io = 1;
    for (int i = N_ICONS - 1; i >= 0; i--) {   /* right to left: I/O group, a divider, the links */
        lv_t v = icon_view(a, i);
        if (v.st == LS_ABSENT) continue;
        if (!icons[i].io && prev_io && x < GFX_W - 40) {
            gfx_rect(x - 3, 4, 1, 10, C_LINE);
            x -= 6;
        }
        prev_io = icons[i].io;
        if (v.count >= 0) {
            snprintf(t, sizeof t, "%d", v.count > 9 ? 9 : v.count);
            x -= CW;
            gfx_text(FONT_SMALL, x, 2, t, ls_color(v.st), 0);
        }
        x -= 13;
        draw_icon(x, 3, icons[i].bmp, ls_color(v.st), v.level);
    }
    int tx = 2 + app_ntabs() * 12 + 3;
    int ex = gfx_text(FONT_SMALL, tx, 2, app_tab_name(a->tab), C_TEXT, x - 4 - tx);
    const jb_tab_t *xt = app_tab(a->tab);
    int cw = 7 * CW + 4;   /* "Private" */
    if (xt && xt->private_tag && ex + 6 + cw <= x - 4) {   /* an add-on's tab: the chip, drawn like Wi-Fi's "via" tag */
        gfx_frame(ex + 6, 2, cw, ROW_H - 1, C_ACCENT);
        gfx_text(FONT_SMALL, ex + 8, 2, "Private", C_ACCENT, 0);
    }
}

static void footer(const app_t *a)
{
    const jb_tab_t *xt = app_tab(a->tab);
    const char *xf = xt && xt->footer ? xt->footer(xt->ctx) : NULL;
    if (a->msg[0] && a->now < a->msg_until) {
        gfx_rect(0, FTR_Y, GFX_W, GFX_H - FTR_Y, C_ACCENT);
        gfx_text(FONT_SMALL, 4, FTR_Y + 1, a->msg, C_BG, GFX_W - 8);
        return;
    }
    gfx_rect(0, FTR_Y, GFX_W, 1, C_LINE);
    gfx_text(FONT_SMALL, 4, FTR_Y + 1,
             a->call_screen ? "Enter mic  Up/Dn volume  Esc hang up"
             : a->align.screen ? (a->align.on ? "Enter stop  B beep  Esc close" : "Enter start  Esc close")
             : a->ed.on ? "Type  Bksp delete  Enter save  Esc cancel"
             : a->form ? "Up/Dn select  Enter edit  Esc cancel"
             : a->menu ? "Up/Dn select  Enter do it  Esc close"
             : a->wadd ? "Up/Dn select  Enter add  Esc back"
             : a->pdet && !a->demo && sim_port_at(&a->sim, a->sel) == PORT_GROVE ? "Enter scan I2C  Esc back"
             : a->pdet ? "Esc back"
             : a->tab == TAB_PORTS ? "Up/Dn  Enter details  1-8  H hotspot"
             : a->tab == TAB_VLANS || a->tab == TAB_WIFI ? "Up/Dn  Enter menu  1-8 tabs  H hotspot"
             : a->tab == TAB_TS ? "Enter on/off  1-8 tabs  H hotspot"
             : a->tab == TAB_JOIN ? "Scan to join  1-8 tabs  H hotspot"
             : a->tab == TAB_SETTINGS ? "Enter change  1-8  H hotspot"   /* room for the version */
             : xf ? xf
             : a->bt != BT_ABSENT ? "Up/Dn  Enter open  1-8  H hotspot  B BT"
                                  : "Up/Dn  Enter open  1-8 tabs  H hotspot", C_DIM, GFX_W - 8);
    if (a->tab == TAB_SETTINGS && !a->ed.on && !a->menu && !a->form && !a->wadd && !a->pdet && !a->call_screen && !a->align.screen)
        gfx_text_r(FONT_SMALL, GFX_W - 4, FTR_Y + 1, plugins_count() ? APP_VERSION " private" : "JumpBox " APP_VERSION, C_DIM);
}

static int bars_h(const app_t *a);

/* ---------------- 1 Status: the links, then the actions ---------------- */
static void draw_status(const app_t *a)
{
    const jb_status_t *s = &a->st;
    char v[96];
    int y = BODY_Y + 2 + bars_h(a), row = 0;   /* below the privacy bars: every link stays visible */
    for (int i = 0; i < N_ICONS; i++) {
        lv_t lv = icon_view(a, i);
        if (icons[i].io || lv.st == LS_ABSENT) continue;
        int sel = row++ == a->sel;
        if (sel) gfx_rect(0, y - 1, GFX_W, ROW_H, C_PANEL);
        draw_icon(4, y + 1, icons[i].bmp, ls_color(lv.st), lv.level);
        gfx_text(FONT_SMALL, 22, y, icons[i].label, sel ? C_ACCENT : C_TEXT, 0);
        gfx_text(FONT_SMALL, 96, y, lv.detail, lv.st == LS_OFF ? C_DIM : ls_color(lv.st), GFX_W - 100);
        y += ROW_H;
    }
    gfx_rect(4, y, GFX_W - 8, 1, C_LINE);
    y += 3;
    if (!s->valid) {
        wrap(8, y, GFX_W - 16, a->conn_err ? jb_conn_hint(a->conn_err) : "connecting...", C_AMBER);
        return;
    }
    /* the actions, selected with Up/Down and run with Enter */
    int on = s->ap == 1 || s->routing == 1, hs = s->ap == 1 && s->routing != 1;
    const char *act[STAT_COUNT][2] = {{"Hotspot+route", s->busy == 1 ? "applying..." : on ? "on  - Enter turns off" : "off - Enter turns on"},
                                      {"Hotspot only", hs ? "on  - Enter turns off" : "Enter: Wi-Fi, no routing"},
                                      {"Call", "Enter rings the web intercom"}};
    for (int i = 0; i < STAT_COUNT; i++, y += ROW_H) {
        int sel = row + i == a->sel;
        if (sel) gfx_rect(0, y - 1, GFX_W, ROW_H, C_PANEL);
        if (!i) gfx_rect(7, y + 3, 7, 7, state_color(s));   /* JumpBox: routing state */
        gfx_text(FONT_SMALL, 22, y, act[i][0], sel ? C_ACCENT : C_DIM, 0);
        gfx_text(FONT_SMALL, 114, y, act[i][1], sel ? C_TEXT : C_DIM, GFX_W - 118);
    }
    y += 2;
    if (y + ROW_H > FTR_Y) return;
    if (s->err[0]) gfx_text(FONT_SMALL, 8, y, s->err, C_RED, GFX_W - 16);
    else if (a->bat_src == PWR_CHARGING || a->bat_src == PWR_FULL || (a->bat_min < 0 && a->bat_pct >= 0)) {
        snprintf(v, sizeof v, "%s, %d%%", power_source_text(a->bat_src), a->bat_pct);
        gfx_text(FONT_SMALL, 8, y, v, C_DIM, GFX_W - 16);
    } else if (a->bat_min >= 0) {
        snprintf(v, sizeof v, "On battery %d%%, %dh%02dm left", a->bat_pct, a->bat_min / 60, a->bat_min % 60);
        gfx_text(FONT_SMALL, 8, y, v, C_DIM, GFX_W - 16);
    }
}

/* ---------------- 3 Wi-Fi: saved networks ---------------- */
static void draw_wifi(const app_t *a)
{
    const sim_t *s = &a->sim;
    char v[96];
    int y = BODY_Y + 2, x = 4;
    if (a->wadd) {   /* + Add network: in range, then type one */
        gfx_text(FONT_SMALL, 4, y, "Add a network: in range now", C_DIM, 0);
        for (int i = 0; i <= s->n_scan; i++) {
            int ry = y + ROW_H + 2 + i * ROW_H, sel = i == a->wadd_sel;
            if (sel) gfx_rect(0, ry - 1, GFX_W, ROW_H, C_PANEL);
            if (i == s->n_scan) {
                gfx_text(FONT_SMALL, 22, ry, "Type a name...", sel ? C_ACCENT : C_DIM, 0);
                continue;
            }
            draw_icon(4, ry + 1, ic_wifi, C_TEXT, s->scan[i].level);
            gfx_text(FONT_SMALL, 22, ry, s->scan[i].name, sel ? C_ACCENT : C_TEXT, 200);
        }
        return;
    }
    if (s->seq != SEQ_IDLE) {   /* the connect sequence: done green, now amber, to come dim */
        const char *step[3];
        char b[3][48];
        int n = 0, cur = s->seq == SEQ_VIA ? 0 : s->seq == SEQ_TS ? 1 : s->seq_via >= 0 ? 2 : 0;
        if (s->seq_via >= 0) {
            snprintf(b[n], sizeof b[n], "Join %.32s", s->saved[s->seq_via].name);
            step[n] = b[n], n++;
            step[n++] = "Tailscale up";
        }
        snprintf(b[n], sizeof b[n], "Join %.32s", s->saved[s->seq_to].name);
        step[n] = b[n], n++;
        for (int k = 0; k < n; k++) {
            snprintf(v, sizeof v, "%s%s", step[k], k == cur ? "..." : "");
            x = gfx_text(FONT_SMALL, x, y, v, k < cur ? C_GREEN : k == cur ? C_AMBER : C_DIM, 0);
            if (k < n - 1) x = gfx_text(FONT_SMALL, x, y, " > ", C_DIM, 0);
        }
    } else if (s->note[0]) {
        gfx_text(FONT_SMALL, 4, y, s->note, strncmp(s->note, "Joined", 6) ? C_AMBER : C_GREEN, GFX_W - 8);
    } else {
        snprintf(v, sizeof v, s->joined >= 0 ? "Joined %.32s" : "Not joined", s->joined >= 0 ? s->saved[s->joined].name : "");
        gfx_text(FONT_SMALL, 4, y, v, s->joined >= 0 ? C_GREEN : C_DIM, GFX_W - 8);
    }
    gfx_rect(4, y + ROW_H, GFX_W - 8, 1, C_LINE);
    int first = a->sel > 6 ? a->sel - 6 : 0, y0 = y + ROW_H + 3;   /* 7 rows visible */
    for (int i = first; i <= s->n_saved && i < first + 7; i++) {
        int ry = y0 + (i - first) * ROW_H, sel = i == a->sel;
        if (sel) gfx_rect(0, ry - 1, GFX_W, ROW_H, C_PANEL);
        if (i == s->n_saved) {
            gfx_text(FONT_SMALL, 22, ry, "+ Add network", sel ? C_ACCENT : C_DIM, 0);
            continue;
        }
        const sim_net_t *w = &s->saved[i];
        int joined = i == s->joined && s->seq == SEQ_IDLE, busy = s->seq != SEQ_IDLE && (i == s->seq_to || i == s->seq_via);
        uint16_t c = joined ? C_GREEN : busy ? C_AMBER : w->level < 0 ? C_GREY : C_TEXT;
        draw_icon(4, ry + 1, ic_wifi, c, w->level < 0 ? 0 : w->level);
        int nx = gfx_text(FONT_SMALL, 22, ry, w->name, sel ? C_ACCENT : w->level < 0 ? C_DIM : C_TEXT, 112);
        if (w->via[0]) {   /* the "via" tag */
            snprintf(v, sizeof v, "via %.20s", w->via);
            int tw = (int)strlen(v) * CW + 4, tx = nx + 6 > 140 ? nx + 6 : 140;
            gfx_frame(tx, ry, tw, ROW_H - 1, C_ACCENT);
            gfx_text(FONT_SMALL, tx + 2, ry, v, C_ACCENT, 0);
        }
        gfx_text_r(FONT_SMALL, GFX_W - 4, ry, joined ? "joined" : w->seen, joined ? C_GREEN : C_DIM);
    }
    if (!a->menu || a->sel >= s->n_saved) return;
    const sim_net_t *w = &s->saved[a->sel];
    char via[48];
    snprintf(via, sizeof via, "Via: %.20s", w->via[0] ? w->via : "none");
    const char *item[WMENU_COUNT] = {"Connect", via, "Forget", "Back"};
    int mx = 180, my = BODY_Y + 18, mw = 134, mh = WMENU_COUNT * ROW_H + 4;
    gfx_rect(mx - 1, my - 1, mw + 2, mh + 2, C_LINE);
    gfx_rect(mx, my, mw, mh, C_BG);
    for (int i = 0; i < WMENU_COUNT; i++) {
        int ry = my + 2 + i * ROW_H;
        if (i == a->menu_sel) gfx_rect(mx, ry - 1, mw, ROW_H, C_PANEL);
        gfx_text(FONT_SMALL, mx + 6, ry, item[i], i == a->menu_sel ? C_ACCENT : C_TEXT, mw - 12);
    }
}

/* ---------------- 2 Ports: what is on each physical port ---------------- */
static const char *const ic_usba[12] = {
    ".....#......", "....###.....", ".....#...##.", "..#..#...##.", ".###.#....#.", "..#..#...#..",
    "..#..#..#...", "...#.#.#....", "....###.....", ".....#......", "....###.....", "....###....."};
static const char *const ic_usbc[12] = {
    "............", "............", "............", ".##########.", "#..........#", "#.########.#",
    "#..........#", ".##########.", "............", "............", "............", "............"};
static const char *const ic_power[12] = {
    ".......##...", "......##....", ".....##.....", "....##......", "...#######..", "...######...",
    "......##....", ".....##.....", "....##......", "...##.......", "..#.........", "............"};
static const char *const ic_grove[12] = {
    "............", "............", "############", "#..........#", "#.#.#..#.#.#", "#.#.#..#.#.#",
    "#..........#", "####....####", "...######...", "............", "............", "............"};
static const char *const ic_cap[12] = {
    "............", "............", "############", "#..........#", "#.#.#.#.#..#", "#..........#",
    "#.#.#.#.#..#", "#..........#", "############", "............", "............", "............"};
static const char *const ic_hdmi[12] = {
    "............", "............", "............", "############", "#..........#", "#.########.#",
    ".#........#.", "..########..", "............", "............", "............", "............"};
static const char *const ic_jack[12] = {
    "...######...", "..#......#..", ".#........#.", "#..........#", "#..........#", "###......###",
    "###......###", "###......###", ".##......##.", "............", "............", "............"};
static const char *const ic_sd[12] = {
    "...#######..", "..#.#.#.#.#.", ".#........#.", ".#........#.", ".#........#.", ".#........#.",
    ".#........#.", ".#........#.", ".##########.", "............", "............", "............"};

/* by PORT_*: a new port is one row here (plus its PORT_ entry and demo fill in sim.c) */
static const struct { const char *label; const char *const *bmp; } port_icons[PORT_COUNT] = {
    [PORT_ETH] = {"Ethernet", ic_lan},      [PORT_USBA] = {"USB-A", ic_usba},
    [PORT_USBC1] = {"USB-C 1", ic_usbc},    [PORT_USBC2] = {"USB-C 2", ic_usbc},
    [PORT_CONSOLE] = {"Console", ic_shell}, [PORT_POWER] = {"Power", ic_power},
    [PORT_GROVE] = {"Grove", ic_grove},     [PORT_CAP] = {"Cap", ic_cap},
    [PORT_HDMI] = {"HDMI", ic_hdmi},        [PORT_AUDIO] = {"Audio jack", ic_jack},
    [PORT_CAM] = {"Camera", ic_cam},        [PORT_SD] = {"SD card", ic_sd},
};

static void port_row(int y, int i, const sim_port_t *p, int sel)
{
    if (sel) gfx_rect(0, y - 1, GFX_W, ROW_H, C_PANEL);
    draw_icon(4, y + 1, port_icons[i].bmp, ls_color(p->st), 3);
    gfx_text(FONT_SMALL, 22, y, port_icons[i].label, sel ? C_ACCENT : C_TEXT, 0);
    gfx_text(FONT_SMALL, 102, y, p->sum, p->st == LS_OFF ? C_DIM : ls_color(p->st), GFX_W - 106);
}

static void draw_ports(const app_t *a)
{
    const sim_t *s = &a->sim;
    int y = BODY_Y + 2;
    if (!sim_port_rows(s)) {
        wrap(8, BODY_Y + 8, GFX_W - 16, a->st.valid ? "Reading the ports..." : jb_conn_hint(a->conn_err), C_AMBER);
        return;
    }
    if (a->pdet) {   /* the selected port: its row, then the detail lines */
        int i = sim_port_at(s, a->sel);
        if (i < 0) return;
        port_row(y, i, &s->port[i], 0);
        gfx_rect(4, y + ROW_H, GFX_W - 8, 1, C_LINE);
        for (int k = 0; k < s->port[i].n_det; k++)
            gfx_text(FONT_SMALL, 8, y + ROW_H + 3 + k * ROW_H, s->port[i].det[k], C_TEXT, GFX_W - 12);
        return;
    }
    int first = a->sel > 8 ? a->sel - 8 : 0;   /* 9 rows visible */
    for (int r = first, i; r < first + 9 && (i = sim_port_at(s, r)) >= 0; r++)
        port_row(y + (r - first) * ROW_H, i, &s->port[i], r == a->sel);
}

/* ---------------- 4 Tailscale ---------------- */
static void draw_ts(const app_t *a)
{
    const sim_t *s = &a->sim;
    char v[96];
    int st = ui_icon_state(a, "ts");
    static const char *const word[] = {"OFF", "STARTING", "CONNECTED", "FAILED", "LOG IN"};
    int ts = s->ts;
    draw_icon(6, BODY_Y + 7, ic_ts, ls_color(st), 3);
    gfx_text(FONT_BIG, 24, BODY_Y + 2, word[ts], ls_color(st), 0);
    int y = BODY_Y + 28;
    gfx_rect(0, y - 1, GFX_W, ROW_H, C_PANEL);   /* the one row: always selected */
    gfx_text(FONT_SMALL, 8, y, "Tailscale", C_ACCENT, 0);
    gfx_text(FONT_SMALL, 104, y, ts == TS_UP || ts == TS_STARTING ? "on  - Enter turns off"
             : ts == TS_FAULT || ts == TS_LOGIN ? "Enter tries again" : "off - Enter turns on",
             C_TEXT, GFX_W - 108);
    y += ROW_H + 4;
    if (ts == TS_LOGIN) {   /* approved on the phone: open this there */
        y = wrap(8, y, GFX_W - 16, "Open this on the phone and approve:", C_AMBER);
        wrap(8, y, GFX_W - 16, s->ts_url[0] ? s->ts_url : "(waiting for the login link...)", C_TEXT);
        return;
    }
    if (ts != TS_UP) {
        y = wrap(8, y, GFX_W - 16, ts == TS_FAULT ? "Can't reach the tailnet. Networks with a \"via\" stay on their via network."
                                 : "Off: the phone can't reach this JumpBox over Tailscale.", ts == TS_FAULT ? C_RED : C_DIM);
        if (s->ts_err[0]) wrap(8, y + 2, GFX_W - 16, s->ts_err, C_DIM);
        return;
    }
    gfx_text(FONT_SMALL, 8, y, "Address", C_DIM, 0);
    gfx_text(FONT_SMALL, 104, y, s->ts_addr, C_TEXT, 0);
    gfx_text(FONT_SMALL, 8, y += ROW_H, "Tailnet", C_DIM, 0);
    gfx_text(FONT_SMALL, 104, y, s->tailnet, C_TEXT, GFX_W - 108);
    gfx_text(FONT_SMALL, 8, y += ROW_H, "Peers", C_DIM, 0);
    for (int i = 0; i < s->n_peer && y + ROW_H < FTR_Y; i++, y += ROW_H) {
        uint16_t c = s->peer[i].online ? C_GREEN : C_GREY;
        gfx_rect(104, y + 4, 6, 6, c);
        snprintf(v, sizeof v, "%-9s %s", s->peer[i].name, s->peer[i].addr);
        gfx_text(FONT_SMALL, 114, y, v, s->peer[i].online ? C_TEXT : C_DIM, GFX_W - 118);
    }
}

/* ---------------- 2 Join: Wi-Fi QR ---------------- */
static void draw_join(const app_t *a)
{
    const jb_status_t *s = &a->st;
    char payload[256];
    static uint8_t qr[qrcodegen_BUFFER_LEN_FOR_VERSION(10)], tmp[qrcodegen_BUFFER_LEN_FOR_VERSION(10)];
    static char cached[256];   /* payload qr holds; encoding is redone only when it changes */
    static int cached_ok;
    if (!s->valid || !s->ssid[0] || !a->psk[0]) {
        wrap(8, BODY_Y + 8, GFX_W - 16, !s->valid ? jb_conn_hint(a->conn_err)
                                     : "No hotspot password yet: set one in Settings (7)", C_AMBER);
        return;
    }
    int x = 4;
    int ok = !jb_qr_payload(s->ssid, a->psk, payload, sizeof payload);
    if (ok && strcmp(payload, cached)) {
        snprintf(cached, sizeof cached, "%s", payload);
        cached_ok = qrcodegen_encodeText(payload, tmp, qr, qrcodegen_Ecc_LOW, 1, 10, qrcodegen_Mask_AUTO, true);
    }
    if (ok && cached_ok) {
        int n = qrcodegen_getSize(qr), avail = FTR_Y - BODY_Y - 2, sc = avail / (n + 4);
        if (sc < 1) sc = 1;
        int side = (n + 4) * sc, y0 = BODY_Y + 1 + (avail - side) / 2;
        gfx_rect(x, y0, side, side, RGB(255, 255, 255));   /* quiet zone: 2 modules */
        for (int r = 0; r < n; r++)
            for (int c = 0; c < n; c++)
                if (qrcodegen_getModule(qr, c, r)) gfx_rect(x + (c + 2) * sc, y0 + (r + 2) * sc, sc, sc, 0);
        x += side + 8;
    }
    int w = GFX_W - x - 4, y = BODY_Y + 4;
    gfx_text(FONT_SMALL, x, y, "Wi-Fi name", C_DIM, 0);
    y = wrap(x, y + ROW_H, w, s->ssid, C_TEXT) + 4;
    gfx_text(FONT_SMALL, x, y, "Password", C_DIM, 0);
    y = wrap(x, y + ROW_H, w, a->psk, C_TEXT) + 4;
    if (s->ap != 1) wrap(x, y, w, "Hotspot is off: O turns it on", C_AMBER);
    else wrap(x, y, w, "Scan with the phone camera", C_DIM);
}

/* ---------------- 3 VLANs ---------------- */
static void draw_vlans(const app_t *a)
{
    if (!a->n_prof && a->st.valid != 1) {
        wrap(8, BODY_Y + 8, GFX_W - 16, jb_conn_hint(a->conn_err), C_AMBER);
        return;
    }
    int first = a->sel > 8 ? a->sel - 8 : 0;   /* 9 rows visible */
    for (int i = first; i < a->n_prof + (a->st.valid == 1) && i < first + 9; i++) {
        const jb_prof_t *p = &a->prof[i];
        int y = BODY_Y + 2 + (i - first) * ROW_H, sel = i == a->sel;
        if (sel) gfx_rect(0, y - 1, GFX_W, ROW_H, C_PANEL);
        if (i == a->n_prof) {
            gfx_text(FONT_SMALL, 18, y, "+ Add profile", sel ? C_ACCENT : C_DIM, 0);
            continue;
        }
        uint16_t dot = !p->on ? C_GREY : p->up == 1 ? C_GREEN : p->up == 0 ? C_RED : C_AMBER;
        gfx_rect(6, y + 4, 6, 6, dot);
        gfx_text(FONT_SMALL, 18, y, p->name, sel ? C_ACCENT : p->on ? C_TEXT : C_DIM, 110);
        gfx_text(FONT_SMALL, 132, y, p->vlan, C_DIM, 50);
        gfx_text(FONT_SMALL, 186, y, p->addr, p->on ? C_TEXT : C_DIM, GFX_W - 190);
    }
    if (!a->menu || a->sel >= a->n_prof) return;
    const char *item[4] = {a->prof[a->sel].on ? "Turn off" : "Turn on", "Edit", "Delete", "Back"};
    int x = 190, y = BODY_Y + 10, w = 120, h = 4 * ROW_H + 4;
    gfx_rect(x - 1, y - 1, w + 2, h + 2, C_LINE);
    gfx_rect(x, y, w, h, C_BG);
    for (int i = 0; i < 4; i++) {
        int ry = y + 2 + i * ROW_H;
        if (i == a->menu_sel) gfx_rect(x, ry - 1, w, ROW_H, C_PANEL);
        gfx_text(FONT_SMALL, x + 6, ry, item[i], i == a->menu_sel ? C_ACCENT : C_TEXT, w - 12);
    }
}

static void draw_form(const app_t *a)
{
    static const char *const label[FORM_COUNT] = {"Name", "VLAN", "Address", "Gateway", "DNS", "Save", "Cancel"};
    for (int i = 0; i < FORM_COUNT; i++)
        row_at(i, label[i], i < FORM_SAVE ? a->form_f[i] : "", C_TEXT, i == a->form_sel);
}

/* the editor replaces the body: title, the text with a cursor block, the allowed format */
static void draw_editor(const app_t *a)
{
    char n[48];
    /* a banner so it is obvious the keyboard now types */
    gfx_rect(0, BODY_Y, GFX_W, ROW_H + 4, C_ACCENT);
    snprintf(n, sizeof n, "EDITING: %s", a->ed.title);
    gfx_text(FONT_SMALL, 6, BODY_Y + 2, n, C_BG, GFX_W - 12);

    /* the value, large, in a framed box with a cursor block; a long value shows its end */
    int fw = gfx_font_w(FONT_MID), cols = (GFX_W - 24) / fw - 1, l = (int)strlen(a->ed.buf), y = BODY_Y + ROW_H + 12;
    gfx_rect(4, y - 4, GFX_W - 8, 26, C_PANEL);
    gfx_frame(4, y - 4, GFX_W - 8, 26, C_ACCENT);
    char stars[sizeof a->ed.buf];
    memset(stars, '*', (size_t)l);
    stars[l] = 0;
    int x = gfx_text(FONT_MID, 12, y, (a->ed.mask ? stars : a->ed.buf) + (l > cols ? l - cols : 0), C_TEXT, 0);
    gfx_rect(x + 1, y, fw, 17, C_ACCENT);

    snprintf(n, sizeof n, "%d/%d characters", l, a->ed.max);
    gfx_text_r(FONT_SMALL, GFX_W - 6, y + 26, n, l ? C_DIM : C_AMBER);
    gfx_text(FONT_SMALL, 6, y + 26, l ? "Type to add, Bksp to delete" : "Empty: type the new value", C_TEXT, 0);
    wrap(6, y + 26 + ROW_H + 4, GFX_W - 12, a->ed.hint, C_DIM);
}

/* ---------------- 4 Settings ---------------- */
const char *const set_names[SET_COUNT] = {"Screen timeout", "Hotspot idle off", "Internet to phones", "Start on boot",
                                         "Tailscale routes", "Wi-Fi name", "Wi-Fi password", "Hotspot subnet",
                                         "Web address", "Web password", "Firewall safe mode", "Screen PIN", "Low power"};

static void draw_settings(const app_t *a)
{
    const char *text[] = {a->st.ssid, a->psk, a->subnet};   /* SET_SSID.. */
    char v[80];
    int first = a->sel > 8 ? a->sel - 8 : 0;   /* 9 rows visible */
    for (int i = first; i < SET_COUNT && i < first + 9; i++) {
        int x = i < SET_NUM ? a->set[i] : 0;
        if (i >= SET_SSID && i <= SET_SUBNET) snprintf(v, sizeof v, "%s", text[i - SET_SSID][0] ? text[i - SET_SSID] : "-");
        else if (i == SET_WEBURL) jb_web_url(a->subnet, v, sizeof v);
        else if (i == SET_WEBPW) snprintf(v, sizeof v, "%s", a->web[0] ? a->web : "Enter to set");
        else if (i == SET_FWSAFE) snprintf(v, sizeof v, "%s", a->safe_confirm ? "Enter again" : "30 min");
        else if (i >= SET_PIN) dev_setting(a, i, v, sizeof v);
        else if (i < SET_NUM && x < 0) snprintf(v, sizeof v, "-");
        else if (i <= SET_IDLE && !x) snprintf(v, sizeof v, "never");
        else if (i == SET_TIMEOUT && x < 120) snprintf(v, sizeof v, "%d s", x);
        else if (i == SET_TIMEOUT) snprintf(v, sizeof v, "%d min", x / 60);
        else if (i == SET_IDLE) snprintf(v, sizeof v, "%d min", x);
        else if (i == SET_TS && x && !strcmp(a->st.tailscale, "missing")) snprintf(v, sizeof v, "on (not set up)");
        else snprintf(v, sizeof v, "%s", x ? "on" : "off");
        row_at(i - first, set_names[i], v, i == SET_WEBPW && !a->web[0] ? C_DIM : C_TEXT, i == a->sel);
    }
}

/* ---------------- intercom ---------------- */
static void draw_call(const app_t *a)
{
    char v[64];
    const char *st = a->call_state;
    uint16_t c = C_TEXT;
    if (!strcmp(st, "connected")) {
        snprintf(v, sizeof v, "Connected %02d:%02d", a->call_secs / 60, a->call_secs % 60);
        c = C_GREEN;
    } else if (!strcmp(st, "ringing_user")) {
        snprintf(v, sizeof v, "Calling...");
        c = C_AMBER;
    } else if (!strcmp(st, "ringing_site")) {
        snprintf(v, sizeof v, "Connecting...");
        c = C_AMBER;
    } else if (!st[0]) {
        snprintf(v, sizeof v, "Web not running");
        c = C_RED;
    } else {
        snprintf(v, sizeof v, "%s", !strcmp(a->call_result, "no answer") ? "No answer" : "Call ended");
        c = C_DIM;
    }
    gfx_text(FONT_BIG, 8, BODY_Y + 24, v, c, GFX_W - 16);
    if (!strcmp(st, "connected")) {
        gfx_text(FONT_BIG, 8, BODY_Y + 52, a->call_muted ? "MIC MUTED" : "MIC ON", a->call_muted ? C_AMBER : C_GREEN, 0);
        gfx_text(FONT_SMALL, 8, BODY_Y + 78, a->call_muted ? "Enter: talk" : "Enter: mute", C_DIM, 0);
        if (a->call_age >= 0) {   /* the phone link, from jbweb each second (got -1: nothing was sent to it) */
            uint16_t lc = C_AMBER;
            if (a->call_age >= 2) snprintf(v, sizeof v, "Phone: no reply %ds", a->call_age);
            else if (a->call_got >= 0 && a->call_got < 90) snprintf(v, sizeof v, "Phone gets %d%%", a->call_got);
            else {
                lc = C_GREEN;
                if (a->call_got >= 0) snprintf(v, sizeof v, "Phone OK  gets %d%%  hears %d/s", a->call_got, a->call_heard);
                else snprintf(v, sizeof v, "Phone OK  hears %d/s", a->call_heard);
            }
            gfx_text(FONT_SMALL, 8, BODY_Y + 96, v, lc, 0);
        }
    }
    if (st[0] && strcmp(st, "connected") && strncmp(st, "ringing", 7) && a->call_result[0])
        wrap(8, BODY_Y + 58, GFX_W - 16, a->call_result, C_DIM);
    snprintf(v, sizeof v, "Volume %d%%", a->call_vol);
    gfx_text(FONT_SMALL, 8, FTR_Y - ROW_H - 2, v, C_TEXT, 0);
}

/* the height of the AUDIO LINE OPEN / WEB SHELL OPEN bars under the header */
static int bars_h(const app_t *a)
{
    return (ROW_H + 2) * (!strcmp(a->call_state, "connected") + !!(a->remote & (REMOTE_SHELL | REMOTE_CONTROL)) +
                          !!(a->remote & REMOTE_USB) + !!a->bt_code[0]);
}

/* the site always knows: a red bar on every screen while the intercom line is open */
static void line_open_bar(const app_t *a)
{
    if (strcmp(a->call_state, "connected")) return;
    gfx_rect(0, HDR_H, GFX_W, ROW_H + 2, C_RED);
    gfx_text(FONT_SMALL, 6, HDR_H + 1, "AUDIO LINE OPEN", C_BG, GFX_W - 12);
}

/* remote use over jbweb: amber bars on every screen while open, under the audio bar when both are up;
 * a shared USB device gets its own bar below the shell/control one */
static void remote_bar(const app_t *a)
{
    char t[48] = "";
    snprintf(t, sizeof t, "%s%s%s", a->remote & REMOTE_SHELL ? "WEB SHELL OPEN" : "",
             (a->remote & REMOTE_SHELL) && (a->remote & REMOTE_CONTROL) ? "  +  " : "",
             a->remote & REMOTE_CONTROL ? "REMOTE CONTROL" : "");
    int y = HDR_H + (strcmp(a->call_state, "connected") ? 0 : ROW_H + 2);
    if (t[0]) {
        gfx_rect(0, y, GFX_W, ROW_H + 2, C_AMBER);
        gfx_text(FONT_SMALL, 6, y + 1, t, C_BG, GFX_W - 12);
        y += ROW_H + 2;
    }
    if (a->remote & REMOTE_USB) {
        gfx_rect(0, y, GFX_W, ROW_H + 2, C_AMBER);
        gfx_text(FONT_SMALL, 6, y + 1, "USB SHARED", C_BG, GFX_W - 12);
        y += ROW_H + 2;
    }
    if (a->bt_code[0]) {   /* a pairing waits: the code to compare on the phone or laptop, on every screen */
        snprintf(t, sizeof t, "BT PAIR %.3s %.3s %.14s  Y/N", a->bt_code, a->bt_code + 3, a->bt_name);
        gfx_rect(0, y, GFX_W, ROW_H + 2, C_BLUE);
        gfx_text(FONT_SMALL, 6, y + 1, t, C_TEXT, GFX_W - 12);
    }
}

void ui_draw(const app_t *a)
{
    gfx_clear(C_BG);
    if (a->locked) {   /* devctl.c: nothing behind it shows */
        dev_draw_lock(a);
        return;
    }
    header(a);
    if (a->call_screen) draw_call(a);
    else if (a->align.screen) align_draw(a);
    else if (a->ed.on) draw_editor(a);
    else if (a->form) draw_form(a);
    else if (a->tab == TAB_STATUS) draw_status(a);
    else if (a->tab == TAB_WIFI) draw_wifi(a);
    else if (a->tab == TAB_TS) draw_ts(a);
    else if (a->tab == TAB_PORTS) draw_ports(a);
    else if (a->tab == TAB_JOIN) draw_join(a);
    else if (a->tab == TAB_VLANS) draw_vlans(a);
    else if (app_tab(a->tab)) app_tab(a->tab)->draw(app_tab(a->tab)->ctx, 0, BODY_Y, GFX_W, FTR_Y - BODY_Y);
    else draw_settings(a);
    line_open_bar(a);
    remote_bar(a);
    footer(a);
}
