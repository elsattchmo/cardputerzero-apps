#include "conn.h"
#include "cydscreen/app/views.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void tile(conn_tile_t *t, const char *label, int st, const char *big, const char *detail)
{
    snprintf(t->label, sizeof t->label, "%s", label);
    t->st = st;
    snprintf(t->big, sizeof t->big, "%s", big);
    snprintf(t->detail, sizeof t->detail, "%s", detail);
}

/* a name longer than its tile: cut, its last char "~" (the fixed words all fit whole) */
static void fit(char *s, int room, int cw)
{
    int max = room / cw;
    if ((int)strlen(s) > max) { s[max - 1] = '~'; s[max] = 0; }
}

static void fit_tiles(conn_view_t *v)
{
    for (int i = 0; i < CT_N; i++) {
        int room = CONN_COL_W(i % 3) - 2 * CONN_PAD;
        fit(v->t[i].big, room, 8);
        fit(v->t[i].detail, room, 7);
    }
}

void conn_view(const app_t *a, conn_view_t *v)
{
    static const char *const label[CT_N] = {"Wi-Fi", "Ethernet", "Tailscale", "Phone", "USB", "Hotspot"};
    const jb_status_t *st = &a->st;
    const sim_t *s = &a->sim;
    char big[34], det[32], nm[48] = "";
    memset(v, 0, sizeof *v);
    v->inet = -1;
    snprintf(v->up, sizeof v->up, "-");
    snprintf(v->in_line, sizeof v->in_line, "-");
    if (!st->valid) {   /* jumpboxd down: nothing is known, so nothing is shown up */
        for (int i = 0; i < CT_N; i++) tile(&v->t[i], label[i], LS_OFF, "-", i ? "" : "no service");
        snprintf(v->out_line, sizeof v->out_line, "JumpBox service not running");
        return;
    }
    int wifi_up = s->w_state == 2;

    /* uplink */
    int inet = st->internet == 1 ? 1 : st->internet == 0 || !st->uplink[0] || !strcmp(st->uplink, "none") ? 0 : -1;
    const char *u = st->uplink;
    if (!u[0] && wifi_up && st->internet == 1) u = "wifi";   /* status without uplink=: the joined network */
    /* jumpboxd measures only while it routes (or tracks a hotspot uplink): otherwise internet=0 means unknown */
    if (st->routing != 1 && st->internet != 1 && (st->ap != 1 || !u[0] || !strcmp(u, "none"))) {
        inet = -1;
        u = wifi_up ? "wifi" : s->port[PORT_ETH].st == LS_UP && s->port[PORT_ETH].sum[0] ? "wired" : "";
    }
    v->inet = inet;
    if (!strcmp(u, "wifi")) snprintf(nm, sizeof nm, "Wi-Fi%s%.32s", s->w_ssid[0] ? " " : "", s->w_ssid);
    else if (!strcmp(u, "wired")) snprintf(nm, sizeof nm, "Ethernet");
    else if (!strcmp(u, "phone-hotspot")) snprintf(nm, sizeof nm, "phone hotspot");
    else if (!strcmp(u, "phone-bt")) snprintf(nm, sizeof nm, "phone BT");
    snprintf(v->up, sizeof v->up, "%s", !inet ? "no internet" : nm[0] ? nm : "-");
    /* Out: the uplink (cut to leave room) -> what reaches the internet */
    const char *got = inet == 1 ? "internet ok" : inet == 0 ? "no internet" : "?";
    fit(nm, (CONN_LINE_CH - 4 - (int)strlen(got)) * 7, 7);
    if (nm[0]) snprintf(v->out_line, sizeof v->out_line, "%s -> %s", nm, got);
    else snprintf(v->out_line, sizeof v->out_line, "-> %s", got);

    /* ways in: only links that are live */
    int ts_ok = s->ts == TS_UP && inet != 0;   /* no internet: not reachable, whatever tailscaled says */
    if (ts_ok) snprintf(v->ins[v->n_in++], sizeof v->ins[0], "Tailscale");
    if (st->phone_bt[0]) snprintf(v->ins[v->n_in++], sizeof v->ins[0], "Phone BT");
    if (st->phone_hs[0]) snprintf(v->ins[v->n_in++], sizeof v->ins[0], "Phone hotspot");
    /* In: the same, one phone word for both of its links so four ways in still fit */
    const char *in[2] = {ts_ok ? "Tailscale" : NULL,
                         st->phone_bt[0] && st->phone_hs[0] ? "Phone BT+hotspot" : st->phone_bt[0] ? "Phone BT"
                         : st->phone_hs[0] ? "Phone hotspot" : NULL};
    v->in_line[0] = 0;
    for (int i = 0; i < 2; i++)
        if (in[i]) {
            size_t l = strlen(v->in_line);
            snprintf(v->in_line + l, sizeof v->in_line - l, "%s%s", l ? ", " : "", in[i]);
        }
    if (!v->in_line[0]) snprintf(v->in_line, sizeof v->in_line, "-");

    /* Wi-Fi */
    if (wifi_up) {   /* internet words only when Wi-Fi is the uplink */
        int on = !strcmp(u, "wifi");
        tile(&v->t[CT_WIFI], label[CT_WIFI], on && inet == 0 ? LS_FAULT : LS_UP, s->w_ssid,
             !on || inet < 0 ? "tap: networks" : inet == 1 ? "internet ok" : "no internet");
    }
    else if (s->w_state == 1) tile(&v->t[CT_WIFI], label[CT_WIFI], LS_BUSY, "Joining", "tap: networks");
    else tile(&v->t[CT_WIFI], label[CT_WIFI], LS_OFF, "Not joined", "tap: networks");

    /* Ethernet: only once the ports have been read */
    const sim_port_t *e = &s->port[PORT_ETH];
    if (e->st < 0 || !e->sum[0]) tile(&v->t[CT_ETH], label[CT_ETH], LS_OFF, "-", "");
    else if (e->st == LS_UP) {
        if (!strcmp(u, "wired") && inet >= 0) snprintf(det, sizeof det, "%s", inet == 1 ? "internet ok" : "no internet");
        else if (atoi(e->sum) > 0) snprintf(det, sizeof det, "%dM", atoi(e->sum));
        else snprintf(det, sizeof det, "LAN only");
        tile(&v->t[CT_ETH], label[CT_ETH], !strcmp(u, "wired") && inet == 0 ? LS_FAULT : LS_UP, "Link up", det);
    } else if (e->st == LS_FAULT) tile(&v->t[CT_ETH], label[CT_ETH], LS_FAULT, "-",
                                      strstr(e->sum, "not found") ? "no adapter" : e->sum);
    else if (strstr(e->sum, "device mode")) tile(&v->t[CT_ETH], label[CT_ETH], LS_OFF, "Off", "device mode");
    else tile(&v->t[CT_ETH], label[CT_ETH], LS_OFF, "No cable", "");

    /* Tailscale */
    if (ts_ok) tile(&v->t[CT_TS], label[CT_TS], LS_UP, "On", s->ts_addr);
    else if (s->ts == TS_OFF) tile(&v->t[CT_TS], label[CT_TS], LS_OFF, "Off", "");
    else if (s->ts == TS_LOGIN) tile(&v->t[CT_TS], label[CT_TS], LS_BUSY, "Log in", "tap: log in");
    else if (strstr(s->ts_err, "not installed")) tile(&v->t[CT_TS], label[CT_TS], LS_OFF, "-", "not installed");
    else if (s->ts == TS_STARTING) tile(&v->t[CT_TS], label[CT_TS], LS_BUSY, "Starting", "");
    else tile(&v->t[CT_TS], label[CT_TS], LS_FAULT, "Offline",
              inet == 0 ? "needs internet" : s->ts_err[0] ? s->ts_err : "not connected");

    /* Phone */
    if (st->phone_bt[0] || st->phone_hs[0]) {
        snprintf(det, sizeof det, "%.15s", st->phone_bt[0] ? st->phone_bt : st->phone_hs);
        tile(&v->t[CT_PHONE], label[CT_PHONE], LS_UP, st->phone_bt[0] ? "Bluetooth" : "Hotspot", det);
    } else tile(&v->t[CT_PHONE], label[CT_PHONE], LS_OFF, "Not linked", "tap: set up");

    /* USB */
    /* shortcut: dwc2 on the CM0 never reports a disconnect, so the UDC state can't prove a computer is attached; upgrade if a reliable signal (adbd connection state) is found. */
    if (st->usb == 1 || st->usb == 0) tile(&v->t[CT_USB], label[CT_USB], LS_OFF, "Dev mode", "cz.ps1 web");
    else tile(&v->t[CT_USB], label[CT_USB], LS_OFF, "-", "in host mode");

    /* Hotspot */
    if (st->ap == 1) {
        snprintf(big, sizeof big, "On - %d", st->clients > 0 ? st->clients : 0);
        tile(&v->t[CT_HOTSPOT], label[CT_HOTSPOT], LS_UP, big, st->ssid);
    } else tile(&v->t[CT_HOTSPOT], label[CT_HOTSPOT], LS_OFF, "Off", st->wifi_radio == 0 ? "Wi-Fi is off" : "tap: hotspot on");
    fit_tiles(v);
}

void conn_cyd_parse(const char *r, conn_cyd_t *c)
{
    static const char *const mode[][2] = {{"mirror", "cp0's screen"}, {"extend", "Extended"}, {"swap", "Swapped"},
                                          {"apps", "Home and apps"}, {"off", "Off"}};
    char s[64];
    memset(c, 0, sizeof *c);
    cv_json_str(r, "state", s, sizeof s);
    c->linked = !strcmp(s, "linked") ? 1 : !strcmp(s, "asleep") ? 2 : 0;
    const char *k = cv_json_at(r, "connected"), *p;
    if (!k) k = r;
    /* "Grove, 2.5 Mbaud" -> "Grove 2.5M"; "Wi-Fi \"Home\", -61 dBm, ..." -> "Wi-Fi"; "USB" as it is */
    cv_json_str(k, "text", s, sizeof s);
    int n0 = (int)strcspn(s, ",\"");
    while (n0 && s[n0 - 1] == ' ') n0--;
    const char *mb = strstr(s, " Mbaud"), *num = strstr(s, ", ");
    if (mb && num && num < mb) snprintf(c->link, sizeof c->link, "%.*s %.*sM", n0 > 10 ? 10 : n0, s, (int)(mb - num - 2) > 8 ? 8 : (int)(mb - num - 2), num + 2);
    else snprintf(c->link, sizeof c->link, "%.*s", n0 > 23 ? 23 : n0, s);
    if (!(p = cv_json_at(k, "fps"))) p = cv_json_at(r, "fps");
    c->fps = p ? (int)(atof(p) + 0.5) : 0;
    cv_json_str(r, "mode", s, sizeof s);
    snprintf(c->showing, sizeof c->showing, "%.19s", s);
    for (int i = 0; i < 5; i++)
        if (!strcmp(s, mode[i][0])) snprintf(c->showing, sizeof c->showing, "%s", mode[i][1]);
}

void conn_cyd_text(const conn_cyd_t *c, char *out, size_t n)
{
    if (c->linked != 1) {
        snprintf(out, n, "%s", c->linked ? "asleep" : "");
        return;
    }
    snprintf(out, n, "%s  %d fps  %s", c->link, c->fps, c->showing);
    if (n > CONN_LINE_CH) out[CONN_LINE_CH] = 0;   /* never wider than the strip */
}
