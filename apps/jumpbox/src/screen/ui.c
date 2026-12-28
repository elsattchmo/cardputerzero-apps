#define _DEFAULT_SOURCE
#include <ctype.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "app.h"
#include "conn.h"
#include "../common/power.h"
#include "ui/gfx.h"
#include "ui/tabs.h"
#include "../../third_party/qrcodegen.h"
#include "cydscreen/app/views.h"

const char *const tab_names[TAB_COUNT] = {"CONNECT", "STATUS", "PORTS", "WI-FI", "TAILSCALE", "JOIN", "VLANS", "CYD+", "SETTINGS"};

#define ROW_H 14   /* a line of small text; a list row is RH */
#define CW 7   /* FONT_SMALL width */
#define LIST_PX 126   /* a list from BODY_Y + 2: 9 rows of 14 */

static int touch;
void ui_set_touch(int on) { touch = !!on; }
int ui_row_h(void) { return touch ? 30 : ROW_H; }
int ui_hdr_h(void) { return touch ? 32 : 18; }   /* off: tabs.h's 18 */
int ui_body_y(void) { return BODY_Y; }
int ui_strip_h(void) { return touch ? 30 : 18; }
#define RH ui_row_h()
#define PAD ((RH - ROW_H) / 2)    /* a row's text, centred in a touch row */
#define TAB_W (touch ? 31 : 12)   /* a tab box and its gap: touch boxes 30x30 */

/* the tap targets, recorded as they are drawn (one geometry for both); a dialog first drops what is under it */
typedef struct { hit_kind_t kind; int index, x, y, w, h; } hit_t;
static hit_t hits[64];
static int n_hits;
static void hit_add(hit_kind_t k, int i, int x, int y, int w, int h)
{
    if (n_hits < (int)(sizeof hits / sizeof *hits)) hits[n_hits++] = (hit_t){k, i, x, y, w, h};
}
static void hit_modal(void) { n_hits = 0; }
static int first_row(int sel, int vis) { return sel >= vis ? sel - vis + 1 : 0; }   /* scrolled to keep sel in view */

static uint16_t state_color(const jb_status_t *s)
{
    return !s->valid ? C_RED : s->busy == 1 ? C_AMBER : s->ap == 1 || s->routing == 1 ? C_GREEN : C_GREY;
}

/* word-wrapped small text from (x, y) within w pixels; returns the y below it */
int ui_wrap(int x, int y, int w, const char *s, uint16_t c)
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

/* a list row in slot i from the top; index: what a tap on it selects */
static void row_at(int i, int index, const char *label, const char *value, uint16_t c, int sel)
{
    int y = BODY_Y + 2 + i * RH;
    if (sel) gfx_rect(0, y - 1, GFX_W, RH, C_PANEL);
    hit_add(HIT_ROW, index, 0, y - 1, GFX_W, RH);
    gfx_text(FONT_SMALL, 4, y + PAD, label, sel ? C_ACCENT : C_DIM, 150);
    gfx_text(FONT_SMALL, 160, y + PAD, value, c, GFX_W - 164);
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
    const char *up = s->routing == 1 && !strncmp(s->uplink, "phone", 5) ? jb_uplink_label(s->uplink) : NULL;   /* the rest: own rows */
    snprintf(v->detail, sizeof v->detail, "%d client%s%s%s", n, n == 1 ? "" : "s", s->routing == 1 ? up ? ", via " : "" : ", no routing",
             up ? up : "");
}

static void lk_ts(const app_t *a, lv_t *v)
{
    const sim_t *s = &a->sim;
    int up = 0;
    for (int i = 0; i < s->n_peer; i++) up += s->peer[i].online;
    v->st = s->ts == TS_UP ? LS_UP : s->ts == TS_STARTING || s->ts == TS_LOGIN ? LS_BUSY : s->ts == TS_FAULT ? LS_FAULT : LS_OFF;
    if (s->ts == TS_UP) snprintf(v->detail, sizeof v->detail, "%s, %d peer%s online", s->ts_addr, up, up == 1 ? "" : "s");
    else snprintf(v->detail, sizeof v->detail, "%s", s->ts == TS_STARTING ? "starting..." : s->ts == TS_LOGIN ? "log in (tab 5)"
                  : s->ts == TS_FAULT ? "not connecting" : "off");
}

/* cp0's own Bluetooth: no icon while jbweb can't say; grey off, blue on, green with a phone or laptop on it */
static void lk_bt(const app_t *a, lv_t *v)
{
    v->st = a->bt == BT_ABSENT ? LS_ABSENT : a->bt == BT_CLIENT ? LS_UP : a->bt == BT_ON ? LS_READY : LS_OFF;
    if (a->bt_code[0]) snprintf(v->detail, sizeof v->detail, "pairing: Y accepts, N rejects");
    else if (a->st.phone_bt[0]) {   /* on the phone's tether: the phone's browser opens this */
        v->st = LS_UP;
        snprintf(v->detail, sizeof v->detail, "phone: open %s:8780", a->st.phone_bt);
    } else if (a->bt == BT_CLIENT) snprintf(v->detail, sizeof v->detail, "%.24s connected", a->bt_name[0] ? a->bt_name : "a device");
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
    int shown[APP_SHOWN_MAX], ns = app_shown(a, shown);
    int by = touch ? 1 : 3, bh = touch ? 30 : 12, tx = 2 + ns * TAB_W + 3;
    for (int i = 0; i < ns; i++) {   /* box i: digit i+1; a tap opens its tab number */
        int bx = 2 + i * TAB_W, on = (int)a->tab == shown[i];
        gfx_rect(bx, by, TAB_W - 1, bh, on ? C_ACCENT : C_BG);
        char d[2] = {(char)(i == 9 ? '0' : '1' + i), 0};
        gfx_text(FONT_SMALL, bx + (TAB_W - CW) / 2, by + (bh - ROW_H) / 2, d, on ? C_BG : C_DIM, 0);
        hit_add(HIT_TAB, shown[i], bx, 0, TAB_W, HDR_H);
    }
    int x = GFX_W - 2;
    if (a->bat_pct >= 0) snprintf(t, sizeof t, "%d%%%s", a->bat_pct, a->bat_src == PWR_CHARGING ? "+" : "");
    else snprintf(t, sizeof t, "--");
    uint16_t bc = a->bat_src == PWR_CHARGING || a->bat_src == PWR_FULL ? C_GREEN   /* plugged in; '+' charging */
                : a->bat_pct >= 0 && a->bat_pct < 15 ? C_RED : C_TEXT;
    if (touch && x - (int)strlen(t) * CW - 16 < tx) x = 0;   /* the wide tabs: the battery and icons give way */
    else {
        x -= (int)strlen(t) * CW;
        gfx_text(FONT_SMALL, x, 2, t, bc, 0);
        x -= 16;   /* battery: 12x8 body, 1px nub, filled to the level */
        gfx_frame(x, 5, 12, 8, bc);
        gfx_rect(x + 12, 7, 1, 4, bc);
        if (a->bat_pct > 0) gfx_rect(x + 2, 7, (a->bat_pct > 100 ? 100 : a->bat_pct) * 8 / 100 + 1, 4, bc);
        x -= 3;
    }
    int prev_io = 1;
    for (int i = N_ICONS - 1; i >= 0; i--) {   /* right to left: I/O group, a divider, the links */
        lv_t v = icon_view(a, i);
        if (v.st == LS_ABSENT) continue;
        if (touch && x - 26 < tx) break;   /* the wide tabs: the rest would cover them */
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
    int ny = touch ? 17 : 2, nx = touch ? GFX_W - 4 : x - 4;   /* touch: the name under the icons */
    if (touch && (int)strlen(app_tab_name(a->tab)) * CW > nx - tx) return;   /* touch: whole or not at all (no "CON~") */
    int ex = gfx_text(FONT_SMALL, tx, ny, app_tab_name(a->tab), C_TEXT, nx - tx);
    const jb_tab_t *xt = app_tab(a->tab);
    int cw = 7 * CW + 4;   /* "Private" */
    if (xt && xt->private_tag && ex + 6 + cw <= nx) {   /* an add-on's tab: the chip, drawn like Wi-Fi's "via" tag */
        gfx_frame(ex + 6, ny, cw, ROW_H - 1, C_ACCENT);
        gfx_text(FONT_SMALL, ex + 8, ny, "Private", C_ACCENT, 0);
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
    if (a->tab == TAB_CONN && !a->call_screen && !a->align.screen && !a->setup.screen) return;   /* the tiles' room */
    gfx_rect(0, FTR_Y, GFX_W, 1, C_LINE);
    gfx_text(FONT_SMALL, 4, FTR_Y + 1,
             a->call_screen ? "Enter mic  Up/Dn volume  Esc hang up"
             : a->align.screen ? (a->align.on ? "Enter stop  B beep  Esc close" : "Enter start  Esc close")
             : a->setup.screen ? (a->setup.step < 2 ? "Enter next  Esc leave  H hotspot" : "Enter done  Esc leave  H hotspot")
             : a->ed.on ? "Type  Bksp delete  Enter save  Esc cancel"
             : a->form ? "Up/Dn select  Enter edit  Esc cancel"
             : a->menu ? "Up/Dn select  Enter do it  Esc close"
             : a->wadd ? (touch ? "Tap a network to add it" : "Up/Dn select  Enter add  Esc back")
             : a->tabed ? (touch ? "Tap show/hide  Done saves" : "Up/Dn  Enter show/hide  [ ] move  Esc save")
             : a->pdet && !a->demo && sim_port_at(&a->sim, a->sel) == PORT_GROVE ? "Enter scan I2C  Esc back"
             : a->pdet ? "Esc back"
             : a->tab == TAB_PORTS ? "Up/Dn  Enter details  1-9  H hotspot"
             : a->tab == TAB_VLANS || a->tab == TAB_WIFI ? "Up/Dn  Enter menu  1-9 tabs  H hotspot"
             : a->tab == TAB_TS && (a->ts_ask || a->ts_pick) ? "Up/Dn select  Enter do it  Esc close"
             : a->tab == TAB_TS && a->ts_qr && a->sim.ts == TS_LOGIN ? "Esc back  1-9 tabs  H hotspot"
             : a->tab == TAB_TS ? "Up/Dn  Enter change  1-9  H hotspot"
             : a->tab == TAB_JOIN ? a->sel ? "Enter Wi-Fi QR  1-9 tabs  H hotspot" : "Enter web page QR  1-9  H hotspot"
             : a->tab == TAB_SETTINGS ? "Enter change  1-9  H hotspot"   /* room for the version */
             : a->tab == TAB_CYD && cyd_views_editing(a->cyd) ? "Type the link  Enter set  Esc cancel"
             : a->tab == TAB_CYD && cyd_views_msg(a->cyd) ? cyd_views_msg(a->cyd)
             : a->tab == TAB_CYD ? "Left/Right page  Up/Dn  Enter  1-9 tabs"
             : xf ? xf
             : a->bt != BT_ABSENT ? "Up/Dn  Enter open  1-9  H hotspot  B BT"
                                  : "Up/Dn  Enter open  1-9 tabs  H hotspot", C_DIM, GFX_W - 8);
    if (a->tab == TAB_SETTINGS && !a->ed.on && !a->menu && !a->form && !a->wadd && !a->tabed && !a->pdet && !a->call_screen && !a->align.screen
        && !a->setup.screen)
        gfx_text_r(FONT_SMALL, GFX_W - 4, FTR_Y + 1, plugins_count() ? APP_VERSION " private" : "JumpBox " APP_VERSION, C_DIM);
}

/* ---------------- 1 Connections: the In and Out lines, six tiles, the CYD strip ---------------- */
/* tiles: 3x2 under the two lines to the bottom edge (no footer here), or to the CYD strip; the middle column narrower
 * (conn.h CONN_COL_W), 3 px apart */
void conn_tile_rect(int tile, int strip, int *x, int *y, int *w, int *h)
{
    int top = BODY_Y + 2 * ROW_H + 3, bot = strip ? GFX_H - ui_strip_h() - 2 : GFX_H - 1, c = tile % 3;
    *w = CONN_COL_W(c);
    *h = (bot - top - 4) / 2;
    *x = 1 + (c > 0) * (CONN_COL_W(0) + 3) + (c > 1) * (CONN_COL_W(1) + 3);
    *y = top + tile / 3 * (*h + 4);
}

int conn_tile_rows(int h, int y[3], int rh[3])
{
    if (h >= 46) {   /* label, the big word in the mid font, detail */
        y[0] = 2, y[1] = h / 2 - 9, y[2] = h - 16, rh[0] = rh[2] = ROW_H, rh[1] = gfx_font_h(FONT_MID);
        return 3;
    }
    rh[0] = rh[1] = rh[2] = ROW_H;
    if (h >= 40) { y[0] = 1, y[1] = 13, y[2] = 25; return 3; }   /* three small lines */
    y[0] = 2, y[1] = 17;   /* two: the label and the big word, or the detail when it is an address */
    return 2;
}

static void draw_conn(const app_t *a)
{
    conn_view_t v;
    char t[64];
    conn_view(a, &v);
    int strip = conn_strip(a), sh = ui_strip_h();
    gfx_text(FONT_SMALL, 4, BODY_Y + 1, "In", C_DIM, 0);
    gfx_text(FONT_SMALL, CONN_TEXT_X, BODY_Y + 1, v.in_line, v.n_in ? C_TEXT : C_DIM, 0);
    gfx_text(FONT_SMALL, 4, BODY_Y + 1 + ROW_H, "Out", C_DIM, 0);
    gfx_text(FONT_SMALL, CONN_TEXT_X, BODY_Y + 1 + ROW_H, v.out_line, v.inet == 1 ? C_TEXT : v.inet == 0 ? C_AMBER : C_DIM, 0);
    for (int i = 0; i < CT_N; i++) {   /* the border by the link's state; the selected tile as a selected row */
        const conn_tile_t *k = &v.t[i];
        int x, y, w, h, sel = i == a->conn_sel, tx, ry[3], rh[3], n;
        conn_tile_rect(i, strip, &x, &y, &w, &h);
        tx = x + CONN_PAD;
        if (sel) gfx_rect(x, y, w, h, C_PANEL);
        hit_add(HIT_TILE, i, x, y, w, h);
        gfx_frame(x, y, w, h, k->st == LS_OFF ? C_LINE : ls_color(k->st));
        n = conn_tile_rows(h, ry, rh);
        gfx_text(FONT_SMALL, tx, y + ry[0], k->label, sel ? C_ACCENT : C_DIM, 0);
        if (n == 2 && isdigit((unsigned char)k->detail[0]))   /* two rows: an address over "On" */
            gfx_text(FONT_SMALL, tx, y + ry[1], k->detail, C_TEXT, 0);
        else gfx_text(rh[1] > ROW_H ? FONT_MID : FONT_SMALL, tx, y + ry[1], k->big, k->st == LS_OFF ? C_DIM : C_TEXT, 0);
        if (n == 3) gfx_text(FONT_SMALL, tx, y + ry[2], k->detail, C_DIM, 0);
    }
    if (strip) {   /* the CYD: one line, the 7th target; Enter or a tap opens the CYD tab */
        int y = GFX_H - sh, ty = y + (sh - ROW_H) / 2;   /* the text centred */
        conn_cyd_text(&a->cydst, t, sizeof t);
        if (a->conn_sel == CT_CYD) gfx_rect(0, y, GFX_W, sh, C_PANEL);
        else gfx_rect(0, y, GFX_W, 1, C_LINE);
        hit_add(HIT_TILE, CT_CYD, 0, y, GFX_W, sh);
        gfx_text(FONT_SMALL, 4, ty, "CYD", C_ACCENT, 0);
        gfx_text(FONT_SMALL, CONN_TEXT_X, ty, t, a->cydst.linked == 1 ? C_TEXT : C_DIM, 0);
    }
    if (a->conn_usb) {   /* the USB tile: how to use it; a tap anywhere closes it, as Enter or Esc */
        gfx_rect(20, BODY_Y + 46, GFX_W - 40, 64, C_PANEL);
        gfx_frame(20, BODY_Y + 46, GFX_W - 40, 64, C_ACCENT);
        int y = ui_wrap(28, BODY_Y + 52, GFX_W - 56, "On a computer: cz.ps1 web (adb forward tcp:8780)", C_TEXT);
        gfx_text(FONT_SMALL, 28, y + 2, touch ? "Tap to close" : "Enter or Esc closes", C_DIM, 0);
        hit_modal();
        hit_add(HIT_BUTTON, 0, 0, 0, GFX_W, GFX_H);
    }
}

/* ---------------- 2 Status: the links, then the actions ---------------- */
static void draw_status(const app_t *a)
{
    const jb_status_t *s = &a->st;
    char v[96];
    int y = BODY_Y + 2 + ui_bars_h(a), row = 0;   /* below the privacy bars: every link stays visible */
    int vis = touch ? (FTR_Y - y - 3) / RH : ICONS_ROOM + STAT_COUNT, first = first_row(a->sel, vis);   /* touch: scrolls */
    for (int i = 0; i < N_ICONS; i++) {
        lv_t lv = icon_view(a, i);
        if (icons[i].io || lv.st == LS_ABSENT) continue;
        int r = row++, sel = r == a->sel;
        if (r < first || r >= first + vis) continue;
        if (sel) gfx_rect(0, y - 1, GFX_W, RH, C_PANEL);
        hit_add(HIT_ROW, r, 0, y - 1, GFX_W, RH);
        draw_icon(4, y + 1 + PAD, icons[i].bmp, ls_color(lv.st), lv.level);
        gfx_text(FONT_SMALL, 22, y + PAD, icons[i].label, sel ? C_ACCENT : C_TEXT, 0);
        gfx_text(FONT_SMALL, 96, y + PAD, lv.detail, lv.st == LS_OFF ? C_DIM : ls_color(lv.st), GFX_W - 100);
        y += RH;
    }
    gfx_rect(4, y, GFX_W - 8, 1, C_LINE);
    y += 3;
    if (!s->valid) {
        ui_wrap(8, y, GFX_W - 16, a->conn_err ? jb_conn_hint(a->conn_err) : "connecting...", C_AMBER);
        return;
    }
    /* the actions, selected with Up/Down and run with Enter */
    int on = s->ap == 1 || s->routing == 1, hs = s->ap == 1 && s->routing != 1;
    const char *act[STAT_COUNT][2] = {{"Hotspot+route", s->busy == 1 ? "applying..." : on ? "on  - Enter turns off" : "off - Enter turns on"},
                                      {"Hotspot only", hs ? "on  - Enter turns off" : "Enter: Wi-Fi, no routing"},
                                      {"Call", "Enter rings the web intercom"}};
    for (int i = 0; i < STAT_COUNT; i++) {
        int sel = row + i == a->sel;
        if (row + i < first || row + i >= first + vis) continue;
        if (sel) gfx_rect(0, y - 1, GFX_W, RH, C_PANEL);
        hit_add(HIT_ROW, row + i, 0, y - 1, GFX_W, RH);
        if (!i) gfx_rect(7, y + 3 + PAD, 7, 7, state_color(s));   /* JumpBox: routing state */
        gfx_text(FONT_SMALL, 22, y + PAD, act[i][0], sel ? C_ACCENT : C_DIM, 0);
        gfx_text(FONT_SMALL, 114, y + PAD, act[i][1], sel ? C_TEXT : C_DIM, GFX_W - 118);
        y += RH;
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

/* touch: a 30 px button above the footer, bottom right (Esc's job: the CYD has no Esc key) */
static void esc_button(const char *label)
{
    int w = 88, x = GFX_W - 4 - w, y = FTR_Y - 30;
    gfx_rect(x, y, w, 30, C_PANEL);
    gfx_frame(x, y, w, 30, C_ACCENT);
    gfx_text(FONT_SMALL, x + (w - (int)strlen(label) * CW) / 2, y + 8, label, C_ACCENT, w - 4);
    hit_add(HIT_BUTTON, 0, x, y, w, 30);
}

/* ---------------- 3 Wi-Fi: saved networks ---------------- */
static void draw_wifi(const app_t *a)
{
    const sim_t *s = &a->sim;
    char v[96];
    int y = BODY_Y + 2, x = 4;
    if (a->wadd) {   /* + Add network: in range, then type one */
        gfx_text(FONT_SMALL, 4, y, "Add a network: in range now", C_DIM, 0);
        hit_modal();   /* it holds the keys: only its rows */
        int y0 = y + ROW_H + 2, vis = touch ? (FTR_Y - 30 - y0) / RH : SIM_MAX + 1, first = first_row(a->wadd_sel, vis);
        if (touch) esc_button("Back");   /* the rows end above it */
        for (int i = first; i <= s->n_scan && i < first + vis; i++) {
            int ry = y0 + (i - first) * RH, sel = i == a->wadd_sel;
            if (sel) gfx_rect(0, ry - 1, GFX_W, RH, C_PANEL);
            hit_add(HIT_ROW, i, 0, ry - 1, GFX_W, RH);
            if (i == s->n_scan) {
                gfx_text(FONT_SMALL, 22, ry + PAD, "Type a name...", sel ? C_ACCENT : C_DIM, 0);
                continue;
            }
            draw_icon(4, ry + 1 + PAD, ic_wifi, C_TEXT, s->scan[i].level);
            gfx_text(FONT_SMALL, 22, ry + PAD, s->scan[i].name, sel ? C_ACCENT : C_TEXT, 200);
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
    int vis = 98 / RH, first = first_row(a->sel, vis), y0 = y + ROW_H + 3;   /* 7 rows visible, touch 3 */
    for (int i = first; i <= s->n_saved && i < first + vis; i++) {
        int ry = y0 + (i - first) * RH, sel = i == a->sel;
        if (sel) gfx_rect(0, ry - 1, GFX_W, RH, C_PANEL);
        hit_add(HIT_ROW, i, 0, ry - 1, GFX_W, RH);
        ry += PAD;   /* the text's line from here */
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
    char autoj[24];
    snprintf(autoj, sizeof autoj, "Auto-join: %s", w->via[0] || !w->autojoin ? "off" : "on");   /* a via network never auto-joins */
    const char *item[WMENU_COUNT] = {"Connect", via, autoj, "Forget", "Back"};
    int mx = 180, mw = 134, mh = WMENU_COUNT * RH + 4, my = BODY_Y + 18 < FTR_Y - 1 - mh ? BODY_Y + 18 : FTR_Y - 1 - mh;
    gfx_rect(mx - 1, my - 1, mw + 2, mh + 2, C_LINE);
    gfx_rect(mx, my, mw, mh, C_BG);
    hit_modal();
    for (int i = 0; i < WMENU_COUNT; i++) {
        int ry = my + 2 + i * RH;
        if (i == a->menu_sel) gfx_rect(mx, ry - 1, mw, RH, C_PANEL);
        hit_add(HIT_BUTTON, i, mx, ry - 1, mw, RH);
        gfx_text(FONT_SMALL, mx + 6, ry + PAD, item[i], i == a->menu_sel ? C_ACCENT : C_TEXT, mw - 12);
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
    if (sel) gfx_rect(0, y - 1, GFX_W, RH, C_PANEL);
    draw_icon(4, y + 1 + PAD, port_icons[i].bmp, ls_color(p->st), 3);
    gfx_text(FONT_SMALL, 22, y + PAD, port_icons[i].label, sel ? C_ACCENT : C_TEXT, 0);
    gfx_text(FONT_SMALL, 102, y + PAD, p->sum, p->st == LS_OFF ? C_DIM : ls_color(p->st), GFX_W - 106);
}

static void draw_ports(const app_t *a)
{
    const sim_t *s = &a->sim;
    int y = BODY_Y + 2;
    if (!sim_port_rows(s)) {
        ui_wrap(8, BODY_Y + 8, GFX_W - 16, a->st.valid ? "Reading the ports..." : jb_conn_hint(a->conn_err), C_AMBER);
        return;
    }
    if (a->pdet) {   /* the selected port: its row, then the detail lines */
        int i = sim_port_at(s, a->sel);
        if (i < 0) return;
        port_row(y, i, &s->port[i], 0);
        gfx_rect(4, y + RH, GFX_W - 8, 1, C_LINE);
        for (int k = 0; k < s->port[i].n_det; k++) {
            char line[96];
            jb_full_mask(s->port[i].det[k], line, sizeof line);
            gfx_text(FONT_SMALL, 8, y + RH + 3 + k * ROW_H, line, C_TEXT, GFX_W - 12);
        }
        hit_modal();   /* it holds the keys: a tap anywhere goes back, as Esc */
        hit_add(HIT_BUTTON, 0, 0, 0, GFX_W, GFX_H);
        return;
    }
    int vis = LIST_PX / RH, first = first_row(a->sel, vis);   /* 9 rows visible, touch 4 */
    for (int r = first, i; r < first + vis && (i = sim_port_at(s, r)) >= 0; r++) {
        port_row(y + (r - first) * RH, i, &s->port[i], r == a->sel);
        hit_add(HIT_ROW, r, 0, y + (r - first) * RH - 1, GFX_W, RH);
    }
}

/* a QR of payload centred in an avail-pixel-high band from y0, at x, with a 4-module quiet zone; its side, 0 if it
 * doesn't encode. Encoding is redone only when the payload changes. */
int ui_qr(int x, int y0, int avail, const char *payload)
{
    static uint8_t qr[qrcodegen_BUFFER_LEN_FOR_VERSION(10)], tmp[qrcodegen_BUFFER_LEN_FOR_VERSION(10)];
    static char cached[256];
    static int cached_ok;
    if (strcmp(payload, cached)) {
        snprintf(cached, sizeof cached, "%s", payload);
        cached_ok = qrcodegen_encodeText(payload, tmp, qr, qrcodegen_Ecc_LOW, 1, 10, qrcodegen_Mask_AUTO, true);
    }
    if (!cached_ok) return 0;
    int n = qrcodegen_getSize(qr), sc = avail / (n + 8);
    if (sc < 1) sc = 1;
    int side = (n + 8) * sc;
    y0 += (avail - side) / 2;
    gfx_rect(x, y0, side, side, RGB(255, 255, 255));
    for (int r = 0; r < n; r++)
        for (int c = 0; c < n; c++)
            if (qrcodegen_getModule(qr, c, r)) gfx_rect(x + (c + 4) * sc, y0 + (r + 4) * sc, sc, sc, 0);
    return side;
}

/* a confirm or picker box over the tab, in the Wi-Fi menu's style: lines of text, then the items (taps: base + i), no
 * lower than the footer. dot (picker): per item -1 none, 0 offline (grey, "offline"), 1 online (green); mark: the item
 * "in use" */
static void ts_box(int y, const char *const *text, int nt, const char *const *item, int ni, int sel, int base,
                   const char *mark, const int *dot)
{
    int x = 30, w = GFX_W - 60, h = nt * ROW_H + ni * RH + 4;
    if (y > FTR_Y - 1 - h) y = FTR_Y - 1 - h;
    gfx_rect(x - 1, y - 1, w + 2, h + 2, C_LINE);
    gfx_rect(x, y, w, h, C_BG);
    hit_modal();
    for (int i = 0; i < nt; i++) gfx_text(FONT_SMALL, x + 6, y + 2 + i * ROW_H, text[i], i && i == nt - 1 ? C_AMBER : C_TEXT, w - 12);
    for (int i = 0; i < ni; i++) {
        int ry = y + 2 + nt * ROW_H + i * RH;
        if (i == sel) gfx_rect(x, ry - 1, w, RH, C_PANEL);
        hit_add(HIT_BUTTON, base + i, x, ry - 1, w, RH);
        ry += PAD;
        int d = dot ? dot[i] : -1, use = mark && !strcmp(item[i], mark), ix = x + (dot ? 18 : 6);
        const char *tag = use && !d ? "in use, offline" : use ? "in use" : !d ? "offline" : "";
        if (d >= 0) gfx_rect(x + 6, ry + 4, 6, 6, d ? C_GREEN : C_GREY);
        gfx_text(FONT_SMALL, ix, ry, item[i], i == sel ? C_ACCENT : d ? C_TEXT : C_DIM,
                 x + w - 6 - ix - (tag[0] ? (int)strlen(tag) * CW + 8 : 0));   /* a long name gives way to its tag */
        if (tag[0]) gfx_text_r(FONT_SMALL, x + w - 6, ry, tag, C_DIM);
    }
}

/* ---------------- 4 Tailscale: the state, then a row per switch ---------------- */
static void ts_value(const app_t *a, int row, char *v, size_t n)
{
    const sim_t *s = &a->sim;
    int sw = row == TSR_OFFER ? s->ts_offer : row == TSR_ROUTES ? s->ts_routes : row == TSR_DNS ? s->ts_dns : s->ts_serve;
    if (a->ts_wait == row) snprintf(v, n, "...");   /* its verb runs (the font has no ellipsis) */
    else if (row == TSR_LOGIN) snprintf(v, n, "Enter: a QR to scan");
    else if (row == TSR_POWER)
        snprintf(v, n, "%s", s->ts == TS_UP ? "on  - Enter turns off" : s->ts == TS_STARTING ? "starting - Enter turns off"
                             : s->ts == TS_FAULT || s->ts == TS_LOGIN ? "Enter tries again" : "off - Enter turns on");
    else if (row == TSR_EXIT) snprintf(v, n, "%s", s->ts_exit[0] ? s->ts_exit : "none");
    else if (row == TSR_HOST) snprintf(v, n, "%s", s->ts_host[0] && strcmp(s->ts_host, "-") ? s->ts_host : "-");
    else if (row == TSR_LOGOUT) snprintf(v, n, "%s", s->ts_ierr[0] ? s->ts_ierr : "Enter asks first");   /* no room below */
    else snprintf(v, n, "%s", sw < 0 ? "unknown" : sw ? "on" : "off");
}

static void draw_ts(const app_t *a)
{
    static const char *const word[] = {"OFF", "STARTING", "CONNECTED", "FAILED", "LOG IN"};
    static const char *const label[TSR_END] = {"", "Log in", "Tailscale", "Exit node", "Offer exit node", "Accept routes",
                                               "Accept DNS", "Hostname", "Serve jbweb", "Log out"};
    const sim_t *s = &a->sim;
    char v[96];
    int st = ui_icon_state(a, "ts"), ts = s->ts;
    if (ts == TS_LOGIN && a->ts_qr) {   /* Log in: the link as a QR, as big as fits; its text beside it. A tap closes */
        hit_modal();
        hit_add(HIT_BUTTON, 0, 0, 0, GFX_W, GFX_H);
        int side = s->ts_url[0] ? ui_qr(4, BODY_Y + 1, FTR_Y - BODY_Y - 2, s->ts_url) : 0, x = side ? side + 12 : 8;
        int y = ui_wrap(x, BODY_Y + 4, GFX_W - x - 4, side ? "Scan with your phone" : "Waiting for the login link...", C_AMBER);
        if (side) y = ui_wrap(x, y + 4, GFX_W - x - 4, s->ts_url, C_TEXT);
        if (s->ts_err[0]) ui_wrap(x, y + 4, GFX_W - x - 4, s->ts_err, C_RED);   /* an expired or failed login */
        return;
    }
    draw_icon(6, BODY_Y + 4, ic_ts, ls_color(st), 3);
    gfx_text(FONT_MID, 24, BODY_Y + 1, word[ts], ls_color(st), 0);
    if (ts == TS_UP) gfx_text_r(FONT_SMALL, GFX_W - 4, BODY_Y + 4, s->ts_addr, C_TEXT);
    int r[TSR_END], n = ts_rows(s, r), y = BODY_Y + 22;
    int vis = touch ? (FTR_Y - y) / RH : TSR_END, first = first_row(a->sel, vis);   /* touch: scrolls */
    for (int i = first; i < n && i < first + vis; i++, y += RH) {
        int sel = i == a->sel;
        ts_value(a, r[i], v, sizeof v);
        if (sel) gfx_rect(0, y - 1, GFX_W, RH, C_PANEL);
        hit_add(HIT_ROW, i, 0, y - 1, GFX_W, RH);
        gfx_text(FONT_SMALL, 8, y + PAD, label[r[i]], sel ? C_ACCENT : C_DIM, 0);
        uint16_t c = a->ts_wait == r[i] ? C_AMBER : r[i] == TSR_LOGOUT && s->ts_ierr[0] ? C_RED : r[i] == TSR_HOST ? C_DIM : C_TEXT;
        gfx_text(FONT_SMALL, 122, y + PAD, v, c, GFX_W - 126);
    }
    y += 4;
    if (touch && y + ROW_H > FTR_Y) {}   /* touch: no room left under the rows */
    else if (ts == TS_LOGIN && s->ts_err[0]) ui_wrap(8, y, GFX_W - 16, s->ts_err, C_RED);   /* why the last login failed */
    else if (ts == TS_LOGIN) ui_wrap(8, y, GFX_W - 16, "Log in, then approve this JumpBox on the phone.", C_AMBER);
    else if (ts != TS_UP) {
        y = ui_wrap(8, y, GFX_W - 16, ts == TS_FAULT ? "Can't reach the tailnet. Networks with a \"via\" stay on their via network."
                                 : "Off: the phone can't reach this JumpBox over Tailscale.", ts == TS_FAULT ? C_RED : C_DIM);
        if (s->ts_err[0]) ui_wrap(8, y + 2, GFX_W - 16, s->ts_err, C_DIM);
    }
    if (a->ts_ask == TSR_EXIT) {
        char q[80];
        snprintf(q, sizeof q, "%.63s?", a->ts_ask_name);
        const char *text[3] = {"Send internet traffic through", q, "The LAN and hotspot stay reachable."};
        const char *item[2] = {"Cancel", "Use it"};
        ts_box(BODY_Y + 30, text, 3, item, 2, a->ts_ask_sel, 0, NULL, NULL);
    } else if (a->ts_ask) {
        const char *text[2] = {a->ts_ask == TSR_POWER ? "Turn Tailscale off?" : "Log out of Tailscale?", "Remote access stops."};
        const char *item[2] = {"Cancel", a->ts_ask == TSR_POWER ? "Turn off" : "Log out"};
        ts_box(BODY_Y + 30, text, 2, item, 2, a->ts_ask_sel, 0, NULL, NULL);
    } else if (a->ts_pick) {   /* Off, then the exit-capable peers; 7 items show (touch 3), scrolled to the selection */
        int pv = (FTR_Y - 1 - (BODY_Y + 4) - 4 - ROW_H) / RH, vis = pv < 7 ? pv : 7;
        int idx[16], k = ts_exits(s, idx), first = first_row(a->ts_pick_sel, vis), m = 0;
        const char *item[9], *text[1] = {"Exit node: all traffic through"};
        int dot[9];
        for (int i = first; i <= k && m < vis; i++, m++) {
            item[m] = i ? s->ipeer[idx[i - 1]].name : "Off";
            dot[m] = i ? s->ipeer[idx[i - 1]].online : -1;
        }
        ts_box(BODY_Y + 4, text, 1, item, m, a->ts_pick_sel - first, first, s->ts_exit[0] ? s->ts_exit : "Off", dot);
    }
}

/* ---------------- 2 Join: Wi-Fi QR ---------------- */
static void web_name(const app_t *a, char *out, size_t n)
{
    char host[65] = "cp0";
    if (a->web_name[0]) snprintf(host, sizeof host, "%s", a->web_name);
    else if (!a->demo) gethostname(host, sizeof host - 1);
    jb_web_name(host, a->subnet, out, n);
}

/* a->sel: 0 the hotspot's QR, 1 the web page's */
static void draw_join(const app_t *a)
{
    const jb_status_t *s = &a->st;
    char payload[256], web[96], line[128];
    if (!s->valid || !s->ssid[0] || !a->psk[0]) {
        ui_wrap(8, BODY_Y + 8, GFX_W - 16, !s->valid ? jb_conn_hint(a->conn_err)
                                     : "No hotspot password yet: set one in Settings (7)", C_AMBER);
        return;
    }
    int x = 4;
    web_name(a, web, sizeof web);
    int ok = a->sel ? snprintf(payload, sizeof payload, "http://%.*s/", (int)strcspn(web, " "), web) > 0
                    : !jb_qr_payload(s->ssid, a->psk, payload, sizeof payload);
    int side = ok ? ui_qr(x, BODY_Y + 1, FTR_Y - BODY_Y - 2, payload) : 0;
    if (side) x += side + 8;
    int w = GFX_W - x - 4, y = BODY_Y + 4;
    if (a->sel) {
        gfx_text(FONT_SMALL, x, y, "Web page", C_DIM, 0);
        y = ui_wrap(x, y + ROW_H, w, web, C_TEXT) + 4;
    } else {
        gfx_text(FONT_SMALL, x, y, "Wi-Fi name", C_DIM, 0);
        y = ui_wrap(x, y + ROW_H, w, s->ssid, C_TEXT) + 4;
        gfx_text(FONT_SMALL, x, y, "Password", C_DIM, 0);
        y = ui_wrap(x, y + ROW_H, w, a->psk, C_TEXT) + 4;
    }
    if (s->ap != 1) ui_wrap(x, y, w, "Hotspot is off: O turns it on", C_AMBER);
    else if (a->sel) ui_wrap(x, y, w, "Join the hotspot's Wi-Fi first", C_ACCENT);
    else {
        snprintf(line, sizeof line, "Then open %s", web);
        ui_wrap(x, y, w, line, C_ACCENT);
    }
    static const char *const view[2] = {"Wi-Fi", "Web page"};
    int bw = (w - 4) / 2, by = FTR_Y - RH - 4;
    for (int i = 0; i < 2; i++) {
        int bx = x + i * (bw + 4);
        gfx_rect(bx, by, bw, RH + 2, i == a->sel ? C_ACCENT : C_PANEL);
        gfx_text(FONT_SMALL, bx + 6, by + 1 + PAD, view[i], i == a->sel ? C_BG : C_TEXT, bw - 8);
        hit_add(HIT_ROW, !i, bx, by, bw, RH + 2);   /* a tap selects the row, then Enter swaps: the other one's index */
    }
}

/* ---------------- 3 VLANs ---------------- */
static void draw_vlans(const app_t *a)
{
    if (!a->n_prof && a->st.valid != 1) {
        ui_wrap(8, BODY_Y + 8, GFX_W - 16, jb_conn_hint(a->conn_err), C_AMBER);
        return;
    }
    int vis = LIST_PX / RH, first = first_row(a->sel, vis);   /* 9 rows visible, touch 4 */
    for (int i = first; i < a->n_prof + (a->st.valid == 1) && i < first + vis; i++) {
        const jb_prof_t *p = &a->prof[i];
        int y = BODY_Y + 2 + (i - first) * RH, sel = i == a->sel;
        if (sel) gfx_rect(0, y - 1, GFX_W, RH, C_PANEL);
        hit_add(HIT_ROW, i, 0, y - 1, GFX_W, RH);
        y += PAD;   /* the text's line from here */
        if (i == a->n_prof) {
            gfx_text(FONT_SMALL, 18, y, "+ Add profile", sel ? C_ACCENT : C_DIM, 0);
            continue;
        }
        uint16_t dot = !p->on ? C_GREY : p->up == 1 ? C_GREEN : p->up == 0 ? C_RED : C_AMBER;
        gfx_rect(6, y + 4, 6, 6, dot);
        gfx_text(FONT_SMALL, 18, y, p->name, sel ? C_ACCENT : p->on ? C_TEXT : C_DIM, 110);
        gfx_text(FONT_SMALL, 132, y, p->vlan, C_DIM, 50);
        char addr[40];
        jb_full_mask(p->addr, addr, sizeof addr);
        gfx_text(FONT_SMALL, 186, y, addr, p->on ? C_TEXT : C_DIM, GFX_W - 190);
    }
    if (!a->menu || a->sel >= a->n_prof) return;
    const char *item[4] = {a->prof[a->sel].on ? "Turn off" : "Turn on", "Edit", "Delete", "Back"};
    int x = 190, w = 120, h = 4 * RH + 4, y = BODY_Y + 10 < FTR_Y - 1 - h ? BODY_Y + 10 : FTR_Y - 1 - h;
    gfx_rect(x - 1, y - 1, w + 2, h + 2, C_LINE);
    gfx_rect(x, y, w, h, C_BG);
    hit_modal();
    for (int i = 0; i < 4; i++) {
        int ry = y + 2 + i * RH;
        if (i == a->menu_sel) gfx_rect(x, ry - 1, w, RH, C_PANEL);
        hit_add(HIT_BUTTON, i, x, ry - 1, w, RH);
        gfx_text(FONT_SMALL, x + 6, ry + PAD, item[i], i == a->menu_sel ? C_ACCENT : C_TEXT, w - 12);
    }
}

static void draw_form(const app_t *a)
{
    static const char *const label[FORM_COUNT] = {"Name", "VLAN", "Address", "Gateway", "DNS", "Save", "Cancel"};
    int vis = LIST_PX / RH, first = first_row(a->form_sel, vis);   /* all 7, touch 4 */
    hit_modal();   /* it holds the keys: only its rows */
    for (int i = first; i < FORM_COUNT && i < first + vis; i++)
        row_at(i - first, i, label[i], i < FORM_SAVE ? a->form_f[i] : "", C_TEXT, i == a->form_sel);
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
    ui_wrap(6, y + 26 + ROW_H + 4, GFX_W - 12, a->ed.hint, C_DIM);
}

const char *const set_names[SET_COUNT] = {"Screen timeout", "Hotspot idle off", "Internet to phones", "Start on boot",
                                         "Tailscale routes", "Auto-find", "Via wait", "Wi-Fi power save", "Uplink order",
                                         "CPU", "Tabs", "Wi-Fi radio", "Bluetooth radio", "Wi-Fi name", "Wi-Fi password", "Hotspot subnet", "Web address",
                                         "Web password", "Set up", "Firewall safe mode", "Screen PIN", "Low power"};

void ui_set_value(const app_t *a, int i, char *v, size_t n)
{
    const char *text[] = {a->st.ssid, a->psk, a->subnet};   /* SET_SSID.. */
    int x = i < SET_NUM ? a->set[i] : 0, ids[APP_SHOWN_MAX];
    if (i == SET_SUBNET && a->subnet[0]) jb_full_mask(a->subnet, v, n);
    else if (i >= SET_SSID && i <= SET_SUBNET) snprintf(v, n, "%s", text[i - SET_SSID][0] ? text[i - SET_SSID] : "-");
    else if (i == SET_WEBURL) web_name(a, v, n);
    else if (i == SET_WEBPW) snprintf(v, n, "%s", a->web[0] ? a->web : "Enter to set");
    else if (i == SET_FWSAFE) snprintf(v, n, "%s", a->safe_confirm ? "Enter again" : "30 min");
    else if (i == SET_ORDER && a->order[0]) setup_order_label(a->order, v, n);
    else if (i == SET_GOV) snprintf(v, n, "%s", a->gov[0] ? a->gov : "-");
    else if (i == SET_TABS) snprintf(v, n, "%d of %d shown", app_shown(a, ids), app_ntabs() - !app_tab_exists(TAB_CYD));
    else if (i == SET_WRADIO || i == SET_BRADIO) {
        int on = i == SET_WRADIO ? a->st.wifi_radio : a->st.bt_radio;
        snprintf(v, n, "%s", on < 0 ? "-" : on ? "On" : "Off");
    }
    else if (i == SET_ORDER) snprintf(v, n, "-");
    else if (i == SET_SETUP) snprintf(v, n, "%s", a->setup.done == 1 ? "done - Enter to redo" : "Enter: link a phone");
    else if (i >= SET_PIN) dev_setting(a, i, v, n);
    else if (i < SET_NUM && x < 0) snprintf(v, n, "-");
    else if (i <= SET_IDLE && !x) snprintf(v, n, "never");
    else if (i == SET_TIMEOUT && x < 120) snprintf(v, n, "%d s", x);
    else if (i == SET_TIMEOUT) snprintf(v, n, "%d min", x / 60);
    else if (i == SET_IDLE) snprintf(v, n, "%d min", x);
    else if (i == SET_VIA) snprintf(v, n, "%d s", x);
    else if (i == SET_TS && x && !strcmp(a->st.tailscale, "missing")) snprintf(v, n, "on (not set up)");
    else snprintf(v, n, "%s", x ? "on" : "off");
}

/* Settings > Tabs: "[x] NAME" rows, the shown ones first; Connections and Settings greyed "always". Touch: Up and
 * Down buttons on the selected row (the '[' and ']' keys) */
static void draw_tabed(const app_t *a)
{
    char v[48];
    /* touch: the rows end above a Done button (Esc's save + close: the CYD has no Esc key) */
    int vis = touch ? (FTR_Y - 30 - BODY_Y - 1) / RH : LIST_PX / RH, first = first_row(a->tabed_sel, vis), bw = 50;
    hit_modal();   /* it holds the keys: only its rows */
    if (touch) esc_button("Done");
    for (int i = first; i < a->tabed_n && i < first + vis; i++) {
        int t = a->tabed_tab[i], sel = i == a->tabed_sel, fixed = t == TAB_CONN || t == TAB_SETTINGS;
        int y = BODY_Y + 2 + (i - first) * RH;
        snprintf(v, sizeof v, "[%c] %s", i < a->tabed_on ? 'x' : ' ', app_tab_name(t));
        if (sel) gfx_rect(0, y - 1, GFX_W, RH, C_PANEL);
        hit_add(HIT_ROW, i, 0, y - 1, GFX_W, RH);
        gfx_text(FONT_SMALL, 4, y + PAD, v, fixed ? C_GREY : sel ? C_ACCENT : i < a->tabed_on ? C_TEXT : C_DIM, 200);
        if (fixed) gfx_text_r(FONT_SMALL, GFX_W - 4, y + PAD, "always", C_GREY);
        if (!touch || !sel || i >= a->tabed_on || fixed) continue;
        for (int k = 0; k < 2; k++) {   /* Up, Down */
            int bx = GFX_W - 2 * (bw + 4) + k * (bw + 4);
            gfx_frame(bx, y + 1, bw, RH - 4, C_ACCENT);
            gfx_text(FONT_SMALL, bx + 8, y + PAD, k ? "Down" : "Up", C_TEXT, 0);
            hit_add(HIT_BUTTON, k ? ']' : '[', bx, y - 1, bw, RH);
        }
    }
}

static void draw_settings(const app_t *a)
{
    char v[80];
    if (a->tabed) {
        draw_tabed(a);
        return;
    }
    int vis = LIST_PX / RH, first = first_row(a->sel, vis);   /* 9 rows visible, touch 4 */
    for (int i = first; i < SET_COUNT && i < first + vis; i++) {
        ui_set_value(a, i, v, sizeof v);
        row_at(i - first, i, set_names[i], v, i == SET_WEBPW && !a->web[0] ? C_DIM : C_TEXT, i == a->sel);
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
        ui_wrap(8, BODY_Y + 58, GFX_W - 16, a->call_result, C_DIM);
    snprintf(v, sizeof v, "Volume %d%%", a->call_vol);
    gfx_text(FONT_SMALL, 8, FTR_Y - ROW_H - 2, v, C_TEXT, 0);
}

/* the height of the AUDIO LINE OPEN / WEB SHELL OPEN bars under the header */
static int bt_bar_h(void) { return touch ? 30 : ROW_H + 2; }   /* the pairing bar: finger-sized Yes/No in touch mode */

int ui_bars_h(const app_t *a)
{
    return (ROW_H + 2) * (!strcmp(a->call_state, "connected") + !!(a->remote & (REMOTE_SHELL | REMOTE_CONTROL)) +
                          !!(a->remote & REMOTE_USB)) + (a->bt_code[0] ? bt_bar_h() : 0);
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
        int h = bt_bar_h(), bw = touch ? 50 : 45, ty = y + (h - ROW_H) / 2;
        gfx_rect(0, y, GFX_W, h, C_BLUE);
        if (touch) t[strlen(t) - 5] = 0;   /* the buttons say it */
        gfx_text(FONT_SMALL, 6, ty, t, C_TEXT, GFX_W - (touch ? 2 * bw + 10 : 12));
        for (int i = 0; i < 2; i++) {   /* Yes / No: the Y and N keys; over a dialog too */
            int bx = GFX_W - 2 * bw + i * bw;
            if (touch) {
                gfx_frame(bx, y, bw - 2, h, C_TEXT);
                gfx_text(FONT_SMALL, bx + 8, ty, i ? "No" : "Yes", C_TEXT, 0);
            }
            hit_add(HIT_BUTTON, i ? 'n' : 'y', bx, y, bw, h);
        }
    }
}

/* a dialog with no buttons of its own (keys only): touch mode gives it two, bottom right; 0 does Esc, 1 Enter */
static void touch_buttons(const char *l0, const char *l1)
{
    const char *l[2] = {l0, l1};
    hit_modal();
    for (int i = 0; touch && i < 2; i++) {
        int w = 88, x = GFX_W - 4 - (2 - i) * (w + 4) + 4, y = FTR_Y - 32;
        gfx_rect(x, y, w, 30, C_PANEL);
        gfx_frame(x, y, w, 30, C_ACCENT);
        gfx_text(FONT_SMALL, x + (w - (int)strlen(l[i]) * CW) / 2, y + 8, l[i], C_ACCENT, w - 4);
        hit_add(HIT_BUTTON, i, x, y, w, 30);
    }
}

ui_hit_t ui_hit(const app_t *a, int x, int y)
{
    ui_draw(a);   /* the targets as drawn now */
    for (int i = n_hits - 1; i >= 0; i--)   /* the last drawn is on top */
        if (x >= hits[i].x && x < hits[i].x + hits[i].w && y >= hits[i].y && y < hits[i].y + hits[i].h)
            return (ui_hit_t){hits[i].kind, hits[i].index};
    return (ui_hit_t){HIT_NONE, -1};
}

void ui_draw(const app_t *a)
{
    gfx_clear(C_BG);
    n_hits = 0;
    if (a->locked) {   /* devctl.c: nothing behind it shows (no taps: the PIN takes keys) */
        dev_draw_lock(a);
        return;
    }
    header(a);
    if (a->call_screen) draw_call(a);
    else if (a->align.screen) align_draw(a);
    else if (a->setup.screen) setup_draw(a);
    else if (a->ed.on) draw_editor(a);
    else if (a->form) draw_form(a);
    else if (a->tab == TAB_CONN) draw_conn(a);
    else if (a->tab == TAB_STATUS) draw_status(a);
    else if (a->tab == TAB_WIFI) draw_wifi(a);
    else if (a->tab == TAB_TS) draw_ts(a);
    else if (a->tab == TAB_PORTS) draw_ports(a);
    else if (a->tab == TAB_JOIN) draw_join(a);
    else if (a->tab == TAB_VLANS) draw_vlans(a);
    else if (a->tab == TAB_CYD) {
        cyd_views_set_row_h(a->cyd, touch ? RH : 0);   /* finger-sized rows; ui_hit draws first, so taps use the same */
        cyd_views_draw(a->cyd, 0, BODY_Y, GFX_W, FTR_Y - BODY_Y);
    }
    else if (app_tab(a->tab)) app_tab(a->tab)->draw(app_tab(a->tab)->ctx, 0, BODY_Y, GFX_W, FTR_Y - BODY_Y);
    else draw_settings(a);
    if (a->call_screen) touch_buttons("Hang up", a->call_muted ? "Talk" : "Mute");
    else if (a->align.screen) touch_buttons("Close", a->align.on ? "Stop" : "Start");
    else if (a->setup.screen) touch_buttons("Leave", a->setup.step < 2 ? "Next" : "Done");
    else if (a->ed.on) touch_buttons("Cancel", "Save");
    line_open_bar(a);
    remote_bar(a);
    footer(a);
}
