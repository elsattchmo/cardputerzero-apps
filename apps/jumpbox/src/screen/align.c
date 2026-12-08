/* The Alignment view: jbweb's links module polls a Cambium SM; this screen shows it full size (align.h). */
#include "app.h"
#include "../../../linkprobe/src/platform/plat.h"
#include "ui/gfx.h"
#include "ui/tabs.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int field(const char *w, int *out)
{
    char *end;
    if (!strcmp(w, "-")) { *out = AL_NONE; return 1; }
    long v = strtol(w, &end, 10);
    if (*end || end == w || v < -20000 || v > 20000) return 0;
    *out = (int)v;
    return 1;
}

int align_parse(const char *reply, align_t *al)
{
    char on[8], w[5][12], st[24];
    int beep, n = -1;
    al->known = 0;
    if (sscanf(reply, "OK %7s %11s %11s %11s %11s %11s %23s %d%n", on, w[0], w[1], w[2], w[3], w[4], st, &beep, &n) != 8 ||
        n < 0 || reply[n] || (strcmp(on, "on") && strcmp(on, "off")) || (beep != 0 && beep != 1))
        return -1;
    int *dst[5] = {&al->rx10, &al->snrv, &al->snrh, &al->peak10, &al->best10};
    for (int i = 0; i < 5; i++)
        if (!field(w[i], dst[i])) return -1;
    al->known = 1;
    al->on = on[1] == 'n';
    al->beep = beep;
    snprintf(al->state, sizeof al->state, "%s", st);
    for (char *c = al->state; *c; c++)
        if (*c == '_') *c = ' ';
    return 0;
}

int align_bar(int rx10)
{
    if (rx10 == AL_NONE) return 0;
    int p = (rx10 + 950) * 100 / 500;
    return p < 0 ? 0 : p > 100 ? 100 : p;
}

static void say(app_t *a, const char *m)
{
    snprintf(a->msg, sizeof a->msg, "%s", m);
    a->msg_until = a->now + 3;
}

/* one line to jbweb; its align reply into a->align (an ERR becomes the toast) */
static void ask(app_t *a, const char *line)
{
    char buf[160];
    int was = a->align.on;
    a->align.why[0] = 0;
    if (app_web(a, line, buf, sizeof buf)) {
        snprintf(a->align.why, sizeof a->align.why, "%.95s", buf);
        if (strcmp(line, "align status") && strcmp(line, "align watch")) say(a, buf);
        if (strcmp(line, "align start")) a->align.known = 0;
        return;
    }
    if (align_parse(buf, &a->align)) return;   /* an older jbweb answers "OK": no Links, nothing opens */
    if (a->align.on && !was && !a->align.screen) a->align.screen = 1;   /* started from the web page: show it here */
}

void align_tick(app_t *a, double now)
{
    if (now < a->align.next) return;
    a->align.next = now + (a->align.screen ? 0.2 : 1.0);
    ask(a, a->align.screen ? "align watch" : "align status");
}

void align_open(app_t *a)
{
    a->align.screen = 1;
    a->align.next = 0;   /* the view's fast poll starts at the next tick */
    ask(a, "align watch");
    if (a->align.known && !a->align.on) ask(a, "align start");
}

int align_key(app_t *a, int kind, char ch)
{
    if (!a->align.screen) return 0;
    if (kind == KEY_BACK) a->align.screen = 0;   /* the poll stops by itself once nobody watches */
    else if (kind == KEY_OK) ask(a, a->align.on ? "align stop" : "align start");
    else if (kind == KEY_CHAR && (ch | 0x20) == 'b') {
        ask(a, a->align.beep ? "align beep 0" : "align beep 1");
        say(a, a->align.beep ? "Beep on (cp0's speaker)" : "Beep off");
    }
    return 1;
}

void align_draw(const app_t *a)
{
    const align_t *al = &a->align;
    char v[64];
    int y = BODY_Y + 2;
    snprintf(v, sizeof v, "ALIGNMENT  %s", !al->known ? "" : al->on ? al->state : "stopped");
    gfx_text(FONT_SMALL, 6, y, v, C_ACCENT, GFX_W - 12);
    if (!al->known) {
        gfx_text(FONT_MID, 6, y + 24, al->why[0] ? al->why : "Waiting for the web app...", C_AMBER, GFX_W - 12);
        gfx_text(FONT_SMALL, 6, y + 52, "Find the radio on the Links page first.", C_DIM, GFX_W - 12);
        return;
    }
    int have = al->rx10 != AL_NONE;
    if (have) snprintf(v, sizeof v, "%d.%d dBm", al->rx10 / 10, abs(al->rx10 % 10));
    else snprintf(v, sizeof v, al->on ? "no signal" : "-- dBm");
    if (have && al->rx10 < 0 && al->rx10 > -10) snprintf(v, sizeof v, "-0.%d dBm", -al->rx10);
    gfx_text(FONT_BIG, 6, y + 16, v, have ? C_TEXT : C_AMBER, GFX_W - 12);
    /* the bar and the peak mark */
    int bx = 6, bw = GFX_W - 12, by = y + 48, pct = align_bar(al->rx10);
    gfx_rect(bx, by, bw, 12, C_PANEL);
    gfx_rect(bx, by, bw * pct / 100, 12, pct >= 60 ? C_GREEN : pct >= 30 ? C_AMBER : C_RED);
    if (al->peak10 != AL_NONE) gfx_rect(bx + (bw - 3) * align_bar(al->peak10) / 100, by - 2, 3, 16, C_TEXT);
    if (al->snrv != AL_NONE || al->snrh != AL_NONE) {
        char sv[8] = "-", sh[8] = "-";
        if (al->snrv != AL_NONE) snprintf(sv, sizeof sv, "%d", al->snrv);
        if (al->snrh != AL_NONE) snprintf(sh, sizeof sh, "%d", al->snrh);
        snprintf(v, sizeof v, "SNR V %s  H %s dB", sv, sh);
    } else
        snprintf(v, sizeof v, "SNR -");
    gfx_text(FONT_MID, 6, y + 66, v, C_TEXT, GFX_W - 12);
    char pk[16] = "-", bs[16] = "-";
    if (al->peak10 != AL_NONE) snprintf(pk, sizeof pk, "%d.%d", al->peak10 / 10, abs(al->peak10 % 10));
    if (al->best10 != AL_NONE) snprintf(bs, sizeof bs, "%d.%d", al->best10 / 10, abs(al->best10 % 10));
    snprintf(v, sizeof v, "Peak %s   Best %s", pk, bs);
    gfx_text(FONT_SMALL, 6, y + 90, v, C_DIM, GFX_W - 12);
    gfx_text(FONT_SMALL, 6, y + 106, al->on ? (al->beep ? "Beep on" : "Beep off") : "Stopped: Enter to start",
             al->on ? C_DIM : C_AMBER, GFX_W - 12);
}
