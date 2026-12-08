#define _GNU_SOURCE
#include "app.h"
#include "../common/power.h"
#include "../common/settings.h"
#include "../../../linkprobe/src/net/net.h"
#include "../../../linkprobe/src/platform/plat.h"

#include <errno.h>
#include <ftw.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#define REPLY_MAX 2048   /* jumpboxd's reply buffer */

static const char *const set_keys[SET_NUM] = {"screen_timeout", "idle_off_min", "internet_passthrough",
                                              "start_on_boot", "tailscale"};

/* ---------------- parsing ---------------- */

static int cpy(char *dst, size_t n, const char *src, size_t len)
{
    if (len >= n) return -1;
    memcpy(dst, src, len);
    dst[len] = 0;
    return 0;
}

int jb_profiles_parse(const char *list, jb_prof_t *p, int max)
{
    int n = 0;
    for (const char *s = list; *s && n < max;) {
        size_t len = strcspn(s, ",");
        char item[96], *f[4];
        int k = 0;
        if (!cpy(item, sizeof item, s, len))
            for (char *c = f[k++] = item; *c && k < 4; c++)
                if (*c == ':') { *c = 0; f[k++] = c + 1; }
        jb_prof_t *t = &p[n];
        if (k == 4 && !strchr(f[3], ':') && f[0][0] && !cpy(t->name, sizeof t->name, f[0], strlen(f[0])) &&
            !cpy(t->vlan, sizeof t->vlan, f[1], strlen(f[1])) && !cpy(t->addr, sizeof t->addr, f[2], strlen(f[2]))) {
            t->on = !strcmp(f[3], "on") || !strcmp(f[3], "up");
            t->up = -1;
            n++;
        }
        s += len + (s[len] == ',');
    }
    return n;
}

void jb_status_parse(const char *line, jb_status_t *s)
{
    static const char *const ik[] = {"ap", "routing", "busy", "channel", "clients", "internet"};
    int *iv[] = {&s->ap, &s->routing, &s->busy, &s->channel, &s->clients, &s->internet};
    memset(s, 0, sizeof *s);
    for (int i = 0; i < 6; i++) *iv[i] = -1;
    s->valid = 1;
    if (!strncmp(line, "OK", 2) && (line[2] == ' ' || !line[2])) line += 2;
    for (const char *p = line;;) {
        p += strspn(p, " ");
        if (!*p) break;
        size_t len = strcspn(p, " ");
        const char *eq = memchr(p, '=', len);
        if (eq) {
            size_t kl = (size_t)(eq - p), vl = len - kl - 1;
            const char *v = eq + 1;
            if (kl == 3 && !strncmp(p, "err", 3)) {   /* free text: the rest of the line */
                vl = strcspn(v, "\r\n");
                if (!(vl == 1 && *v == '-')) cpy(s->err, sizeof s->err, v, vl);
                break;
            }
            char val[REPLY_MAX];
            if (!cpy(val, sizeof val, v, vl)) {
                for (int i = 0; i < 6; i++)
                    if (kl == strlen(ik[i]) && !strncmp(p, ik[i], kl)) {
                        char *end;
                        long x = strtol(val, &end, 10);
                        if (*val && !*end && x >= 0 && x < 100000) *iv[i] = (int)x;
                    }
                if (kl == 4 && !strncmp(p, "ssid", 4)) cpy(s->ssid, sizeof s->ssid, v, vl);
                if (kl == 6 && !strncmp(p, "uplink", 6)) cpy(s->uplink, sizeof s->uplink, v, vl);
                if (kl == 9 && !strncmp(p, "tailscale", 9)) cpy(s->tailscale, sizeof s->tailscale, v, vl);
                if (kl == 8 && !strncmp(p, "profiles", 8) && strcmp(val, "-")) {
                    s->n_prof = jb_profiles_parse(val, s->prof, LAN_MAX_PROFILES);
                    for (int i = 0; i < s->n_prof; i++) {   /* status says up|down of active ones */
                        s->prof[i].up = s->prof[i].on;
                        s->prof[i].on = 1;
                    }
                }
            }
        }
        p += len;
    }
}

/* ---- jumpboxd's wifi / ts / ports replies: ctl words ---- */

static const char *skip_ok(const char *r) { return !strncmp(r, "OK", 2) && (r[2] == ' ' || !r[2]) ? r + 2 : r; }

static int num(const char **p, int *v)
{
    char w[16], *end;
    if (!ctl_word(p, w, sizeof w)) return 0;
    long x = strtol(w, &end, 10);
    if (!w[0] || *end) return 0;
    *v = (int)x;
    return 1;
}

static int bars(int signal) { return signal < 0 ? -1 : signal >= 70 ? 3 : signal >= 50 ? 2 : signal >= 30 ? 1 : 0; }

int app_wifi_parse(const char *r, sim_t *s)
{
    static const char *const st[] = {"off", "connecting", "up", "failed"};
    static const char *const steps[] = {"idle", "via", "ts", "target", "back"};
    const char *p = skip_ok(r);
    char state[16], step[16], to[33], via[33], note[sizeof s->note];
    int sig, k;
    sim_net_t nets[SIM_MAX];
    int n = 0;
    if (!ctl_word(&p, state, sizeof state) || !ctl_word(&p, s->w_ssid, sizeof s->w_ssid) || !num(&p, &sig) ||
        !ctl_word(&p, step, sizeof step) || !ctl_word(&p, to, sizeof to) || !ctl_word(&p, via, sizeof via) ||
        !ctl_word(&p, note, sizeof note))
        return -1;
    while (*p) {
        sim_net_t *w = &nets[n < SIM_MAX ? n : SIM_MAX - 1];
        int age;
        memset(w, 0, sizeof *w);
        if (!ctl_word(&p, w->name, sizeof w->name) || !ctl_word(&p, w->via, sizeof w->via) || !num(&p, &sig) || !num(&p, &age))
            return -1;
        w->level = bars(sig);
        if (sig >= 0) snprintf(w->seen, sizeof w->seen, "in range");
        else if (age < 0) snprintf(w->seen, sizeof w->seen, "never");
        else if (age < 3600) snprintf(w->seen, sizeof w->seen, "%d min ago", age / 60 % 60);
        else if (age < 86400) snprintf(w->seen, sizeof w->seen, "%d h ago", age / 3600 % 24);
        else snprintf(w->seen, sizeof w->seen, "%d d ago", age / 86400 % 100000);
        if (n < SIM_MAX) n++;
    }
    memcpy(s->saved, nets, sizeof nets);
    s->n_saved = n;
    for (k = 0; k < 4 && strcmp(state, st[k]); k++) {}
    s->w_state = k < 4 ? k : 0;
    s->joined = s->w_state == 2 ? sim_find(s, s->w_ssid) : -1;
    snprintf(s->note, sizeof s->note, "%s", note);
    for (k = 0; k < 5 && strcmp(step, steps[k]); k++) {}
    s->seq_to = sim_find(s, to);
    s->seq_via = via[0] ? sim_find(s, via) : -1;
    /* the back step rejoins via: shown as joining it */
    s->seq = k == 0 || k == 5 || s->seq_to < 0 || (k != 3 && s->seq_via < 0) ? SEQ_IDLE : k == 4 ? SEQ_VIA : k;
    return 0;
}

int app_scan_parse(const char *r, sim_t *s)
{
    const char *p = skip_ok(r);
    int n = 0, sig, sec;
    while (*p && n < SIM_MAX) {
        sim_net_t *w = &s->scan[n];
        memset(w, 0, sizeof *w);
        if (!ctl_word(&p, w->name, sizeof w->name) || !num(&p, &sig) || !num(&p, &sec)) return -1;
        w->level = bars(sig);
        w->secure = sec;
        snprintf(w->seen, sizeof w->seen, "in range");
        n++;
    }
    s->n_scan = n;
    return 0;
}

int app_ts_parse(const char *r, sim_t *s)
{
    const char *p = skip_ok(r);
    char st[16], name[24], addr[16];
    int on;
    if (!ctl_word(&p, st, sizeof st) || !ctl_word(&p, s->ts_addr, sizeof s->ts_addr) ||
        !ctl_word(&p, s->tailnet, sizeof s->tailnet) || !ctl_word(&p, s->ts_url, sizeof s->ts_url) ||
        !ctl_word(&p, s->ts_err, sizeof s->ts_err))
        return -1;
    s->ts = !strcmp(st, "Running") || !strcmp(st, "Reachable") ? TS_UP : !strcmp(st, "Starting") ? TS_STARTING : !strcmp(st, "NeedsLogin") ? TS_LOGIN
          : !strcmp(st, "Stopped") ? TS_OFF : TS_FAULT;
    if (!strcmp(st, "missing")) snprintf(s->ts_err, sizeof s->ts_err, "Tailscale is not installed");
    s->n_peer = 0;
    while (*p) {
        if (!ctl_word(&p, name, sizeof name) || !num(&p, &on) || !ctl_word(&p, addr, sizeof addr)) return -1;
        if (s->n_peer == 4) continue;
        snprintf(s->peer[s->n_peer].name, sizeof s->peer[0].name, "%.15s", name);
        snprintf(s->peer[s->n_peer].addr, sizeof s->peer[0].addr, "%s", addr);
        s->peer[s->n_peer++].online = on;
    }
    return 0;
}

int app_ports_parse(const char *r, sim_t *s)
{
    const char *p = skip_ok(r);
    sim_port_t port[PORT_COUNT];
    for (int i = 0; i < PORT_COUNT; i++) port[i] = s->port[i], port[i].st = LS_ABSENT;   /* details kept */
    while (*p) {
        char name[16], sum[sizeof port[0].sum];
        int st, i;
        if (!ctl_word(&p, name, sizeof name) || !num(&p, &st) || !ctl_word(&p, sum, sizeof sum)) return -1;
        if ((i = jb_port_find(name)) < 0) continue;   /* a port this build doesn't know */
        port[i].st = st;
        snprintf(port[i].sum, sizeof port[i].sum, "%s", sum);
    }
    memcpy(s->port, port, sizeof port);
    return 0;
}

int app_port_parse(const char *r, sim_port_t *p)
{
    const char *q = skip_ok(r);
    int n = 0;
    while (*q && n < PORT_LINES)
        if (!ctl_word(&q, p->det[n++], sizeof p->det[0])) return -1;
    p->n_det = n;
    return 0;
}

int jb_qr_payload(const char *ssid, const char *psk, char *out, size_t n)
{
    const char *parts[] = {"WIFI:T:WPA;S:", ssid, ";P:", psk, ";;"};
    size_t l = 0;
    for (int i = 0; i < 5; i++)
        for (const char *c = parts[i]; *c; c++) {
            if (i % 2 && strchr("\\;,:\"", *c)) {   /* Wi-Fi QR escaping inside S and P */
                if (l + 1 >= n) return -1;
                out[l++] = '\\';
            }
            if (l + 1 >= n) return -1;
            out[l++] = *c;
        }
    out[l] = 0;
    return 0;
}

void jb_web_url(const char *subnet, char *out, size_t n)
{
    unsigned a, b, c, d;
    int p;
    char end;
    if (sscanf(subnet, "%u.%u.%u.%u/%d%c", &a, &b, &c, &d, &p, &end) != 5 || a > 255 || b > 255 || c > 255 ||
        d > 255 || p < 8 || p > 30) {
        snprintf(out, n, "http://10.77.0.1:8780");
        return;
    }
    unsigned ip = a << 24 | b << 16 | c << 8 | d, mask = ~0u << (32 - p);
    ip = (ip & mask) + 1;
    snprintf(out, n, "http://%u.%u.%u.%u:8780", ip >> 24, ip >> 16 & 255, ip >> 8 & 255, ip & 255);
}

const char *jb_conn_hint(int err)
{
    static char other[96];
    if (err == EACCES) return HINT_EACCES;
    if (err == ENOENT || err == ECONNREFUSED) return HINT_NOSVC;
    if (err == ETIMEDOUT) return "JumpBox service not responding";
    snprintf(other, sizeof other, "JumpBox service: %s", strerror(err));
    return other;
}

/* ---------------- the link to jumpboxd ---------------- */

static int link_fail(app_t *a, int err)
{
    if (a->fd >= 0) close(a->fd);
    a->fd = -1;
    a->conn_err = err;
    a->st.valid = 0;
    return -2;
}

static int ctl_connect(app_t *a)
{
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", a->sock_path);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return link_fail(a, errno);
    if (connect(fd, (struct sockaddr *)&sa, sizeof sa)) {
        int e = errno;
        close(fd);
        return link_fail(a, e);
    }
    a->fd = fd;
    a->conn_err = 0;
    return 0;
}

/* One command, one reply line. 0 OK (r = text after "OK"), -1 ERR (r = reason), -2 no daemon (conn_err).
 * At most 1 s per reply, so a stuck daemon can't freeze the UI; the next call reconnects. */
static int cmd(app_t *a, const char *line, char *r, size_t n)
{
    char buf[REPLY_MAX + 2];
    if (a->demo && (!strncmp(line, "wifi ", 5) || !strncmp(line, "ts ", 3)))   /* the demo's Wi-Fi and Tailscale */
        return sim_cmd(&a->sim, a->now, line, r, n);
    if (a->jbd) {
        jbd_command(a->jbd, line, buf, sizeof buf);
    } else {
        if (a->fd < 0 && ctl_connect(a)) return -2;
        char out[CTL_MAX_LINE + 1];
        int l = snprintf(out, sizeof out, "%s\n", line);
        if (l >= (int)sizeof out || send(a->fd, out, (size_t)l, MSG_NOSIGNAL) != l) return link_fail(a, errno);
        size_t got = 0;
        double end = net_now() + 1.0;
        buf[0] = 0;
        while (!strchr(buf, '\n')) {
            int ms = (int)((end - net_now()) * 1000);
            struct pollfd p = {a->fd, POLLIN, 0};
            int k = ms > 0 ? poll(&p, 1, ms) : 0;
            if (k < 0 && errno == EINTR) continue;
            if (k <= 0) return link_fail(a, k ? errno : ETIMEDOUT);
            ssize_t m = read(a->fd, buf + got, sizeof buf - 1 - got);
            if (m < 0 && errno == EINTR) continue;
            if (m <= 0) return link_fail(a, m ? errno : ECONNRESET);
            got += (size_t)m;
            buf[got] = 0;
            if (got >= sizeof buf - 1 && !strchr(buf, '\n')) return link_fail(a, EMSGSIZE);
        }
        buf[strcspn(buf, "\r\n")] = 0;
    }
    if (!strncmp(buf, "OK", 2) && (!buf[2] || buf[2] == ' ')) {
        snprintf(r, n, "%s", buf[2] ? buf + 3 : "");
        return 0;
    }
    snprintf(r, n, "%s", !strncmp(buf, "ERR ", 4) ? buf + 4 : buf);
    return -1;
}

static void poll_daemon(app_t *a)
{
    char r[REPLY_MAX];
    int was = a->st.valid;
    a->next_poll = a->now + 1;
    if (cmd(a, "status", r, sizeof r)) return;
    jb_status_parse(r, &a->st);
    if (!was) a->next_settings = 0;   /* (re)connected: read the settings again */
    if (cmd(a, "profiles", r, sizeof r)) return;
    a->n_prof = !strcmp(r, "-") ? 0 : jb_profiles_parse(r, a->prof, LAN_MAX_PROFILES);
    for (int i = 0; i < a->n_prof; i++)
        for (int j = 0; j < a->st.n_prof; j++)
            if (!strcmp(a->prof[i].name, a->st.prof[j].name)) a->prof[i].up = a->st.prof[j].up;
    if (a->tab == TAB_VLANS && a->sel > a->n_prof) a->sel = a->n_prof;   /* n_prof: "+ Add profile" */
    if (a->demo) return;   /* the demo's Wi-Fi, Tailscale and ports are sim.c's */
    sim_t *s = &a->sim;
    /* jumpboxd polls by need: 1 s asks mean "shown" to it, so ask that often only where Wi-Fi/Tailscale show */
    if (a->tab == TAB_STATUS || a->tab == TAB_PORTS || a->tab == TAB_WIFI || a->tab == TAB_TS || a->now >= a->next_links) {
        a->next_links = a->now + 30;
        if (!cmd(a, "wifi", r, sizeof r)) app_wifi_parse(r, s);
        if (!cmd(a, "ts", r, sizeof r)) app_ts_parse(r, s);
    }
    if (a->wadd && !cmd(a, "wifi scan", r, sizeof r)) app_scan_parse(r, s);
    if (a->tab == TAB_WIFI && !a->wadd && a->sel > s->n_saved) a->sel = s->n_saved;   /* n_saved: "+ Add network" */
    if (a->tab != TAB_PORTS || cmd(a, "ports", r, sizeof r) || app_ports_parse(r, s)) return;
    int i = sim_port_at(s, a->sel), rows = sim_port_rows(s);
    if (a->sel >= rows) a->sel = rows ? rows - 1 : 0;
    char line[32];
    snprintf(line, sizeof line, "port %s", i >= 0 ? jb_port_names[i] : "eth");
    if (a->pdet && i >= 0 && !cmd(a, line, r, sizeof r)) app_port_parse(r, &s->port[i]);
    if (i < 0) a->pdet = 0;
}

static void poll_settings(app_t *a)
{
    char r[sizeof a->psk], line[64];
    a->next_settings = a->now + 10;
    for (int i = 0; i < SET_NUM; i++) {
        snprintf(line, sizeof line, "get %s", set_keys[i]);
        int rc = cmd(a, line, r, sizeof r);
        if (rc == -2) return;
        a->set[i] = rc ? -1 : atoi(r);
    }
    if (!cmd(a, "get psk", r, sizeof r)) snprintf(a->psk, sizeof a->psk, "%s", r);
    if (!cmd(a, "get subnet", r, sizeof r)) snprintf(a->subnet, sizeof a->subnet, "%s", r);
}

static void toast(app_t *a, const char *m)
{
    snprintf(a->msg, sizeof a->msg, "%s", m);
    a->msg_until = a->now + 3;
}

/* One line to jbweb and its reply, 1 s at most (a missing jbweb fails at once); never blocks the UI longer.
 * 0 on "OK ..."; else -1 and the reason is toasted. */
/* one line to jbweb's socket; 0 with the reply in buf (its "OK ..."), else -1 with the reason in buf */
static int web_query(app_t *a, const char *line, char *buf, size_t n)
{
    buf[0] = 0;
    const char *why = "Web not running (systemctl status jbwebd)";
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", a->web_path ? a->web_path : JBWEB_CTL_PATH);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    int err = fd < 0 ? errno : connect(fd, (struct sockaddr *)&sa, sizeof sa) ? errno : 0;
    if (err && err != ENOENT && err != ECONNREFUSED) why = jb_conn_hint(err);   /* e.g. EACCES: not in group jumpbox */
    if (fd >= 0 && !err) {
        char msg[CTL_MAX_LINE];
        int l = snprintf(msg, sizeof msg, "%s\n", line);
        size_t got = 0;
        double end = net_now() + 1.0;
        why = "Web not answering";
        if (send(fd, msg, (size_t)l, MSG_NOSIGNAL) == l)
            while (!strchr(buf, '\n') && got < n - 1) {
                int ms = (int)((end - net_now()) * 1000);
                struct pollfd p = {fd, POLLIN, 0};
                if (ms <= 0 || poll(&p, 1, ms) <= 0) break;
                ssize_t m = read(fd, buf + got, n - 1 - got);
                if (m <= 0) break;
                buf[got += (size_t)m] = 0;
            }
        buf[strcspn(buf, "\r\n")] = 0;
    }
    if (fd >= 0) close(fd);
    if (!strncmp(buf, "OK", 2) && (!buf[2] || buf[2] == ' ')) return 0;
    char r[128];
    snprintf(r, sizeof r, "%s", !buf[0] ? why : !strncmp(buf, "ERR ", 4) ? buf + 4 : "Web refused it (update jbweb)");
    snprintf(buf, n, "%s", r);
    return -1;
}

int app_web(app_t *a, const char *line, char *buf, size_t n) { return web_query(a, line, buf, n); }

static int web_cmd(app_t *a, const char *line)
{
    char buf[128];
    if (!web_query(a, line, buf, sizeof buf)) return 0;
    toast(a, buf);
    return -1;
}

/* jbweb's "OK <state> <seconds> <volume> <mute 0|1> <link> [result_with_underscores]" -> the call fields, link being
 * "-" or "<age>,<got>,<heard>" (an older jbweb sends no link); quiet: no toast if jbweb is down. A call that becomes
 * live opens the call screen, whoever started it, so the site can hang up. */
static void poll_call(app_t *a)
{
    char buf[128], st[16] = "", res[48] = "", tok[48] = "";
    int secs = 0, vol = -1, muted = 0;
    a->next_call_poll = a->now + 1;
    if (web_query(a, "call status", buf, sizeof buf)
        || sscanf(buf, "OK %15s %d %d %d %47s %47s", st, &secs, &vol, &muted, tok, res) < 3) {
        a->call_state[0] = 0;
        return;
    }
    char end;
    a->call_age = -1;
    if (sscanf(tok, "%d,%d,%d%c", &a->call_age, &a->call_got, &a->call_heard, &end) != 3) a->call_age = -1;
    if (a->call_age < 0 && strcmp(tok, "-")) snprintf(res, sizeof res, "%s", tok);   /* no link token: the result */
    for (char *c = res; *c; c++)
        if (*c == '_') *c = ' ';
    if ((!strcmp(st, "connected") || !strcmp(st, "ringing_site")) && strcmp(st, a->call_state)
        && strcmp(a->call_state, "ringing_site"))
        a->call_screen = 1;
    if (vol >= 0 && vol <= 100) a->call_vol = vol;
    int live = !strcmp(st, "connected") || !strncmp(st, "ringing", 7);
    if (live) a->call_ended_at = 0;
    else if (!a->call_ended_at && a->call_screen) a->call_ended_at = a->now;
    snprintf(a->call_state, sizeof a->call_state, "%s", st);
    a->call_secs = secs;
    a->call_muted = muted == 1;
    if (res[0]) snprintf(a->call_result, sizeof a->call_result, "%s", res);
}

/* the names jbweb's "remote status" may list; one it adds later that this build doesn't know is ignored */
static const struct { const char *name; int bit; } remote_names[] = {{"shell", REMOTE_SHELL},
                                                                      {"control", REMOTE_CONTROL},
                                                                      {"usb", REMOTE_USB}};

int app_remote_parse(const char *reply)
{
    char buf[128], *save = NULL;
    int bits = 0;
    if (strncmp(reply, "OK ", 3)) return 0;
    snprintf(buf, sizeof buf, "%s", reply + 3);
    for (char *w = strtok_r(buf, " ", &save); w; w = strtok_r(NULL, " ", &save))
        for (size_t i = 0; i < sizeof remote_names / sizeof *remote_names; i++)
            if (!strcmp(w, remote_names[i].name)) bits |= remote_names[i].bit;
    return bits;
}

int app_bt_parse(app_t *a, const char *reply)
{
    char st[8], code[8], name[25];
    int secs, n = -1;
    a->bt = BT_ABSENT;
    a->bt_disc = 0;
    a->bt_code[0] = a->bt_name[0] = 0;
    if (sscanf(reply, "OK %7s %d %7s %24s%n", st, &secs, code, name, &n) != 4 || n < 0 || reply[n] || secs < 0) return -1;
    int b = !strcmp(st, "off") ? BT_OFF : !strcmp(st, "on") ? BT_ON : !strcmp(st, "client") ? BT_CLIENT : BT_ABSENT;
    if (b == BT_ABSENT || (strcmp(code, "-") && (strlen(code) != 6 || strspn(code, "0123456789") != 6))) return -1;
    a->bt = b;
    a->bt_disc = secs;
    if (strcmp(code, "-")) snprintf(a->bt_code, sizeof a->bt_code, "%s", code);
    if (strcmp(name, "-")) snprintf(a->bt_name, sizeof a->bt_name, "%s", name);
    return 0;
}

static void poll_bt(app_t *a)
{
    char buf[128];
    if (web_query(a, "bt status", buf, sizeof buf) || app_bt_parse(a, buf)) a->bt = BT_ABSENT;
}

/* B (or Enter on the Status row): discoverable and pairable for 2 minutes, through jbweb */
static void bt_discoverable(app_t *a)
{
    if (!web_cmd(a, "bt discoverable")) toast(a, "Bluetooth: discoverable for 2 minutes");
    poll_bt(a);
}

/* jbweb down (or too old to know the command): nothing remote can be open through it */
static void poll_remote(app_t *a)
{
    char buf[128];
    a->remote = web_query(a, "remote status", buf, sizeof buf) ? 0 : app_remote_parse(buf);
}

/* a command from a key: errors become the toast; then refresh at once */
static int run(app_t *a, const char *line)
{
    char r[CTL_MAX_LINE];
    int rc = cmd(a, line, r, sizeof r);
    if (rc == -2) {
        toast(a, jb_conn_hint(a->conn_err));
        return rc;
    }
    if (rc) toast(a, r);
    poll_daemon(a);
    poll_settings(a);
    return rc;
}

/* The app's core job, on H from any page and Enter on the Status Hotspot row: hotspot + routing on, or all off */
static void hotspot_toggle(app_t *a)
{
    int on = a->st.ap == 1 || a->st.routing == 1;
    if (!run(a, on ? "off" : "on")) toast(a, on ? "Hotspot turning off..." : "Hotspot turning on...");
}

/* ---------------- demo: in-process dry-run daemon ---------------- */

static int d_link(const char *d) { (void)d; return 1; }
static int d_chan(const char *w) { (void)w; return 6; }
static int d_inet(const char *d) { return d != NULL; }   /* NULL: cancel */
static int d_clients(char *list, size_t n)
{
    snprintf(list, n, "%s", "aa:bb:cc:00:00:01@10.77.0.10,aa:bb:cc:00:00:02@10.77.0.11,aa:bb:cc:00:00:03@-");
    return 3;
}
static int d_reply(int s, const char *g, const char *d) { (void)s; (void)g; (void)d; return 1; }
static int d_ts(void) { return 0; }
static const jbd_env_t demo_env = {d_link, d_chan, d_inet, d_clients, d_reply, d_ts, NULL, NULL};   /* no reach in the demo */

/* the spec's Cambium ePMP defaults (AP .1 / SM .2, same subnet on two VLANs) plus a management VLAN */
static const char demo_profiles[] = "mgmt 20 10.20.0.250/24 10.20.0.1\n"
                                    "epmp-ap 30 192.0.2.250/24 192.0.2.1\n"
                                    "epmp-sm 40 192.0.2.251/24 192.0.2.2\n"
                                    "office native dhcp\n";

static int put(const char *dir, const char *sub, const char *name, const char *text)
{
    char p[160];
    snprintf(p, sizeof p, "%s/%s/%s", dir, sub, name);
    FILE *f = fopen(p, "w");
    if (!f) return -1;
    fputs(text, f);
    return fclose(f);
}

static int demo_open(app_t *a)
{
    char etc[96], var[96], run_d[96], r[CTL_MAX_LINE];
    snprintf(a->demo_dir, sizeof a->demo_dir, "/tmp/jumpbox-demo-XXXXXX");
    if (!mkdtemp(a->demo_dir)) return -1;
    snprintf(etc, sizeof etc, "%s/etc", a->demo_dir);
    snprintf(var, sizeof var, "%s/var", a->demo_dir);
    snprintf(run_d, sizeof run_d, "%s/run", a->demo_dir);
    if (mkdir(etc, 0700) || mkdir(var, 0700) ||
        put(a->demo_dir, "etc", "jumpbox.conf", "ssid=JumpBox-7C2A\npsk=Kp7mXw4qRt9z\nscreen_timeout=60\n") ||
        put(a->demo_dir, "etc", "profiles.conf", demo_profiles))
        return -1;
    jbd_test_env(&demo_env);
    a->jbd = jbd_open(etc, var, run_d, 1);
    jbd_test_env(NULL);
    if (!a->jbd) return -1;
    jbd_command(a->jbd, "on", r, sizeof r);
    jbd_command(a->jbd, "profile on mgmt", r, sizeof r);
    jbd_command(a->jbd, "profile on epmp-ap", r, sizeof r);
    sim_demo(&a->sim);
    a->bat_pct = 82;
    a->bat_min = 195;
    return 0;
}

static int rm_entry(const char *p, const struct stat *st, int flag, struct FTW *f)
{
    (void)st; (void)flag; (void)f;
    return remove(p);
}

/* ---------------- add-ons' tabs ---------------- */

static const jb_tab_t *ext_tabs[9 - TAB_COUNT];   /* number keys reach 9 tabs */
static int n_ext;

int app_tab_register(const jb_tab_t *t)
{
    if (!t || !t->title || !t->draw || !t->key || n_ext >= (int)(sizeof ext_tabs / sizeof *ext_tabs)) return -1;
    ext_tabs[n_ext] = t;
    return TAB_COUNT + n_ext++;
}

int app_ntabs(void) { return TAB_COUNT + n_ext; }
const jb_tab_t *app_tab(int tab) { return tab >= TAB_COUNT && tab < TAB_COUNT + n_ext ? ext_tabs[tab - TAB_COUNT] : NULL; }

const char *app_tab_name(int tab)
{
    const jb_tab_t *t = app_tab(tab);
    return t ? t->title : tab >= 0 && tab < TAB_COUNT ? tab_names[tab] : "";
}

int app_plugins_load(void)
{
    static const jb_host_t host = { JB_PLUGIN_ABI, APP_VERSION, fw_switch_register, app_tab_register, ui_link_register };
    char screen[512];
    snprintf(screen, sizeof screen, "%s/screen", plugins_dir());   /* the screen-only add-ons (they use gfx_*) */
    int n = plugins_load(NULL, &host);
    return n + plugins_load(screen, &host);
}

/* ---------------- app ---------------- */

int app_init(app_t *a, const char *sock_path, int demo, double now)
{
    memset(a, 0, sizeof *a);
    a->demo = demo;
    a->now = a->last_key = now;
    a->sock_path = sock_path ? sock_path : JB_CTL_PATH;
    a->fd = -1;
    a->bat_pct = a->bat_min = -1;
    for (int i = 0; i < SET_NUM; i++) a->set[i] = -1;
    int b = power_backlight_get();   /* 0, unreadable or a dim level left by a crash: not a "full" level */
    a->bl_full = a->bl = b > 20 ? b : 100;
    a->call_poll = !demo;
    for (int i = 0; i < n_ext; i++)
        if (ext_tabs[i]->init) ext_tabs[i]->init(ext_tabs[i]->ctx, demo);
    a->call_vol = 70;
    a->bt = BT_ABSENT;
    a->sim.joined = -1;
    return demo ? demo_open(a) : 0;
}

void app_tick(app_t *a, double now)
{
    a->now = now;
    if (a->jbd) jbd_tick(a->jbd, now);
    if (a->demo) sim_tick(&a->sim, now);
    for (int i = 0; i < n_ext; i++)
        if (ext_tabs[i]->tick) ext_tabs[i]->tick(ext_tabs[i]->ctx, now, (int)a->tab == TAB_COUNT + i);
    if (now >= a->next_poll) poll_daemon(a);
    if ((a->call_poll || a->call_screen) && now >= a->next_call_poll) {
        poll_remote(a);
        poll_bt(a);
        poll_call(a);
    }
    if (a->call_poll || a->align.screen) align_tick(a, now);   /* Links: a web-started alignment opens its view */
    if (a->call_screen && a->call_ended_at && now - a->call_ended_at >= 5) {   /* ended: don't hold the keys */
        a->call_screen = 0;
        a->call_ended_at = 0;
    }
    if (a->st.valid && now >= a->next_settings) poll_settings(a);
    if (!a->demo && now >= a->next_bat) {
        a->next_bat = now + 10;
        power_battery(&a->bat_pct, &a->bat_min);
    }
    dev_tick(a, now);
    /* screen timeout: dim at half, off at the timeout (0 = never); low-power mode: off */
    int t = a->set[SET_TIMEOUT] < 0 ? 60 : a->set[SET_TIMEOUT];
    double idle = now - a->last_key;
    int want = a->lowpower ? 0 : !t || idle < t / 2.0 ? a->bl_full : idle < t ? 20 : 0;
    if (!a->bl_broken && want != a->bl) {
        if (power_backlight_set(want)) a->bl_broken = 1;
        else a->bl = want;
    }
}

static int cycle(const int *v, int n, int cur)
{
    for (int i = 0; i < n; i++)
        if (v[i] == cur) return v[(i + 1) % n];
    return v[0];
}

/* ---------------- text editor, profile form, action menu ---------------- */

static void ed_open(app_t *a, const char *title, const char *hint, const char *cmd, int field, int max, const char *v)
{
    a->ed.on = 1;
    a->ed.web = a->ed.spaces = a->ed.mask = 0;
    a->ed.title = title;
    a->ed.hint = hint;
    a->ed.max = max < (int)sizeof a->ed.buf ? max : (int)sizeof a->ed.buf - 1;
    a->ed.field = field;
    snprintf(a->ed.cmd, sizeof a->ed.cmd, "%s", cmd);
    snprintf(a->ed.buf, sizeof a->ed.buf, "%.*s", a->ed.max, v);
}

/* "<verb> <name> [<arg>]" with the SSIDs quoted (they may hold spaces); arg NULL: none */
static int wifi_run(app_t *a, const char *verb, const char *name, const char *arg)
{
    char q1[80], q2[140], line[240];
    ctl_quote(name, q1, sizeof q1);
    ctl_quote(arg ? arg : "", q2, sizeof q2);
    snprintf(line, sizeof line, "%s %s%s%s", verb, q1, arg ? " " : "", arg ? q2 : "");
    return run(a, line);
}

/* Wi-Fi add: the password of a->wname, masked; empty for an open network */
static void wifi_psk(app_t *a)
{
    ed_open(a, "Wi-Fi password", "8-63 characters; empty for an open network. Join it from the Wi-Fi tab (3)",
            "@wpsk", 0, 63, "");
    a->ed.spaces = a->ed.mask = 1;
}

static int wifi_add(app_t *a, const char *psk)
{
    char m[80];
    if (wifi_run(a, "wifi add", a->wname, psk[0] ? psk : NULL)) return -1;
    a->wadd = 0;
    snprintf(m, sizeof m, "Saved %.32s", a->wname);
    toast(a, m);
    return 0;
}

/* shortcut: append-only (Bksp drops the last character, no cursor), fine for <= 64 chars; add a cursor if fields grow */
static void ed_key(app_t *a, int kind, char ch)
{
    size_t l = strlen(a->ed.buf);
    if (kind == KEY_BACK) {
        a->ed.on = 0;
        toast(a, "Cancelled: nothing changed");
    } else if (kind == KEY_BKSP) {
        if (l) a->ed.buf[l - 1] = 0;
    } else if (kind == KEY_OK && !a->ed.cmd[0]) {
        snprintf(a->form_f[a->ed.field], sizeof a->form_f[0], "%s", a->ed.buf);
        a->ed.on = 0;
    } else if (kind == KEY_OK && !strcmp(a->ed.cmd, "@wname")) {   /* Wi-Fi add: the name, then its password */
        if (!l) return;
        snprintf(a->wname, sizeof a->wname, "%.32s", a->ed.buf);
        wifi_psk(a);
    } else if (kind == KEY_OK && !strcmp(a->ed.cmd, "@wpsk")) {
        if (!wifi_add(a, a->ed.buf)) a->ed.on = 0;   /* refused: it toasts why, the text stays */
    } else if (kind == KEY_OK) {
        char line[sizeof a->ed.cmd + sizeof a->ed.buf + 32];   /* also "Saved: <title> = <buf>" */
        snprintf(line, sizeof line, "%s %s", a->ed.cmd, a->ed.buf);
        if (!(a->ed.web ? web_cmd(a, line) : run(a, line))) {   /* refused: it toasts why, the text stays */
            a->ed.on = 0;
            if (a->ed.web) snprintf(a->web, sizeof a->web, "%s", a->ed.buf);
            snprintf(line, sizeof line, "Saved: %s = %s", a->ed.title, a->ed.buf);
            toast(a, line);
        }
    } else if ((ch > ' ' || (ch == ' ' && a->ed.spaces)) && ch < 0x7f && (int)l < a->ed.max) {   /* KEY_CHAR or a nav key's character */
        a->ed.buf[l] = ch;
        a->ed.buf[l + 1] = 0;
    }
}

/* "name vlan addr [gw] [extra...] [dns=x]": lanprobe's profiles.conf line (a dhcp profile has no gateway) */
static void form_line(const app_t *a, char *out, size_t n)
{
    const char (*f)[64] = a->form_f;
    int gw = strcmp(f[FORM_ADDR], "dhcp") && f[FORM_GW][0];
    snprintf(out, n, "%s %s %s%s%s%s%s%s%s", f[FORM_NAME], f[FORM_VLAN], f[FORM_ADDR], gw ? " " : "", gw ? f[FORM_GW] : "",
             a->form_extra[0] ? " " : "", a->form_extra, f[FORM_DNS][0] ? " dns=" : "", f[FORM_DNS]);
}

/* p NULL: a new profile. Gateway, DNS and extras come from profiles.conf (the "profiles" reply lacks them). */
static void form_open(app_t *a, const jb_prof_t *p)
{
    memset(a->form_f, 0, sizeof a->form_f);
    a->form_extra[0] = a->form_old[0] = a->form_name[0] = 0;
    a->form = 1;
    a->form_sel = 0;
    if (!p) return;
    snprintf(a->form_f[FORM_NAME], sizeof a->form_f[0], "%s", p->name);
    snprintf(a->form_f[FORM_VLAN], sizeof a->form_f[0], "%s", p->vlan);
    snprintf(a->form_f[FORM_ADDR], sizeof a->form_f[0], "%s", p->addr);
    snprintf(a->form_name, sizeof a->form_name, "%s", p->name);
    static lan_config_t c;
    char path[sizeof a->demo_dir + 32];
    snprintf(path, sizeof path, "%s%s", a->demo_dir[0] ? a->demo_dir : "", a->demo_dir[0] ? "/etc/profiles.conf" : JB_PROFILES_PATH);
    config_load_path(path, &c);   /* unreadable: gateway and DNS stay blank */
    for (int i = 0; i < c.n; i++)
        if (!strcmp(c.p[i].name, p->name)) {
            snprintf(a->form_f[FORM_GW], sizeof a->form_f[0], "%s", c.p[i].gateway);
            snprintf(a->form_f[FORM_DNS], sizeof a->form_f[0], "%s", c.p[i].dns);
            for (int k = 0; k < c.p[i].n_extra; k++)
                snprintf(a->form_extra + strlen(a->form_extra), sizeof a->form_extra - strlen(a->form_extra), "%s%s",
                         k ? " " : "", c.p[i].extra[k]);
        }
    form_line(a, a->form_old, sizeof a->form_old);
}

/* checked here first, so an edit never deletes the old line for a new one the daemon would refuse */
static void form_save(app_t *a)
{
    static lan_config_t c;
    char line[CTL_MAX_LINE], cmdl[CTL_MAX_LINE + 16], err[sizeof a->msg];
    const char *name = a->form_f[FORM_NAME];
    form_line(a, line, sizeof line);
    if (!name[0] || !a->form_f[FORM_VLAN][0] || !a->form_f[FORM_ADDR][0]) {
        toast(a, "Name, VLAN and Address are needed");
        return;
    }
    if (config_parse(line, &c) || c.n != 1) {
        c.errors[strcspn(c.errors, "\n")] = 0;
        toast(a, c.errors + (strncmp(c.errors, "line 1: ", 8) ? 0 : 8));
        return;
    }
    for (int i = 0; i < a->n_prof; i++)
        if (!strcmp(a->prof[i].name, name) && strcmp(name, a->form_name)) {
            toast(a, "profile exists");
            return;
        }
    if (a->form_old[0]) {
        snprintf(cmdl, sizeof cmdl, "profile del %s", a->form_name);
        if (run(a, cmdl)) return;
    }
    snprintf(cmdl, sizeof cmdl, "profile add %s", line);
    if (!run(a, cmdl)) {
        a->form = 0;
        return;
    }
    if (!a->form_old[0]) return;
    snprintf(err, sizeof err, "%s", a->msg);   /* put the old one back, then say why the new one failed */
    snprintf(cmdl, sizeof cmdl, "profile add %s", a->form_old);
    if (run(a, cmdl)) snprintf(err, sizeof err, "%s lost: %.400s", a->form_name, a->msg);
    toast(a, err);
}

static void form_key(app_t *a, int kind)
{
    static const char *const title[FORM_SAVE] = {"Profile name", "VLAN", "Address", "Gateway", "DNS"};
    static const char *const hint[FORM_SAVE] = {"letters, digits, _ -", "1-4094 or native", "dhcp or a.b.c.d/prefix",
                                                "a.b.c.d (blank for dhcp)", "optional a.b.c.d"};
    static const int max[FORM_SAVE] = {23, 6, 18, 15, 15};
    int s = a->form_sel;
    if (kind == KEY_UP_ && s > 0) a->form_sel--;
    else if (kind == KEY_DOWN_ && s < FORM_COUNT - 1) a->form_sel++;
    else if (kind == KEY_BACK || (kind == KEY_OK && s == FORM_CANCEL)) a->form = 0;
    else if (kind == KEY_OK && s == FORM_SAVE) form_save(a);
    else if (kind == KEY_OK) ed_open(a, title[s], hint[s], "", s, max[s], a->form_f[s]);
}

static void menu_key(app_t *a, int kind, int confirm)
{
    const jb_prof_t *p = &a->prof[a->sel];
    char line[96];
    if (kind == KEY_UP_ && a->menu_sel > 0) a->menu_sel--;
    if (kind == KEY_DOWN_ && a->menu_sel < 3) a->menu_sel++;
    if (a->sel >= a->n_prof || kind == KEY_BACK || (kind == KEY_OK && a->menu_sel == 3)) {   /* 3: Back */
        a->menu = 0;
    } else if (kind != KEY_OK) {
        return;
    } else if (a->menu_sel == 0) {
        snprintf(line, sizeof line, "profile %s %s", p->on ? "off" : "on", p->name);
        a->menu = 0;
        run(a, line);
    } else if (a->menu_sel == 1 && p->on) {
        toast(a, "Turn it off first");
    } else if (a->menu_sel == 1) {
        a->menu = 0;
        form_open(a, p);
    } else if (!confirm) {
        a->del_confirm = 1;
        snprintf(line, sizeof line, "Enter again to delete %s", p->name);
        toast(a, line);
    } else {
        snprintf(line, sizeof line, "profile del %s", p->name);
        if (!run(a, line)) a->menu = 0;
    }
}

/* Wi-Fi: a saved network's menu. Via cycles "none" and the other saved networks; it stays open to show the change. */
static void wmenu_key(app_t *a, int kind, int confirm)
{
    const sim_t *s = &a->sim;
    char line[96];
    if (kind == KEY_UP_ && a->menu_sel > 0) a->menu_sel--;
    if (kind == KEY_DOWN_ && a->menu_sel < WMENU_COUNT - 1) a->menu_sel++;
    if (a->sel >= s->n_saved || kind == KEY_BACK || (kind == KEY_OK && a->menu_sel == WMENU_BACK)) {
        a->menu = 0;
        return;
    }
    if (kind != KEY_OK) return;
    const sim_net_t *w = &s->saved[a->sel];
    char name[sizeof w->name];
    snprintf(name, sizeof name, "%s", w->name);   /* run() refreshes saved[] under w */
    if (a->menu_sel == WMENU_CONNECT) {
        if (!wifi_run(a, "wifi connect", name, NULL)) a->menu = 0;
    } else if (a->menu_sel == WMENU_VIA) {
        int v = w->via[0] ? sim_find(s, w->via) : -1;
        do v = v + 1 >= s->n_saved ? -1 : v + 1;
        while (v == a->sel);
        wifi_run(a, "wifi via", name, v < 0 ? "-" : s->saved[v].name);
    } else if (!confirm) {
        a->del_confirm = 1;
        snprintf(line, sizeof line, "Enter again to forget %s", name);
        toast(a, line);
    } else {
        if (!wifi_run(a, "wifi forget", name, NULL)) a->menu = 0;
        if (a->sel > a->sim.n_saved) a->sel = a->sim.n_saved;
    }
}

/* Wi-Fi: + Add network: the networks in range, then "Type a name" */
static void wadd_key(app_t *a, int kind)
{
    if (kind == KEY_UP_ && a->wadd_sel > 0) a->wadd_sel--;
    else if (kind == KEY_DOWN_ && a->wadd_sel < a->sim.n_scan) a->wadd_sel++;
    else if (kind == KEY_BACK) a->wadd = 0;
    else if (kind == KEY_OK && a->wadd_sel < a->sim.n_scan) {   /* in range: a password if it has one */
        snprintf(a->wname, sizeof a->wname, "%s", a->sim.scan[a->wadd_sel].name);
        if (a->sim.scan[a->wadd_sel].secure) wifi_psk(a);
        else wifi_add(a, "");
    } else if (kind == KEY_OK) {
        ed_open(a, "Network name", "1-32 characters, as the network shows it", "@wname", 0, 32, "");
        a->ed.spaces = 1;
    }
}

static void enter(app_t *a)
{
    static const char *const ed_title[] = {"Wi-Fi name", "Wi-Fi password", "Hotspot subnet"};
    static const char *const ed_hint[] = {"1-32 chars A-Z a-z 0-9 . _ / : = -",
                                          "8-63 chars A-Z a-z 0-9 . _ / : = - (phones must rejoin)",
                                          "private /16-/29, e.g. 10.77.0.0/24"};
    static const char *const ed_cmd[] = {"set ssid", "set psk", "set subnet"};
    static const int ed_max[] = {32, 63, 18};
    static const int timeouts[] = {30, 60, 120, 300, 0}, idles[] = {10, 30, 60, 120, 0};
    char line[96];
    tab_t open[LINK_MAX];
    int links = ui_links(a, open), act = a->sel - links;
    if (a->tab == TAB_STATUS && a->sel < links && open[a->sel] == TAB_JOIN) {   /* the Hotspot row switches it */
        hotspot_toggle(a);
    } else if (a->tab == TAB_STATUS && a->sel < links && open[a->sel] == TAB_NONE) {   /* Bluetooth: no page */
        bt_discoverable(a);
    } else if (a->tab == TAB_STATUS && a->sel < links) {   /* a link: its page */
        a->tab = open[a->sel];
        a->sel = 0;
    } else if (a->tab == TAB_WIFI && a->sel < a->sim.n_saved) {
        a->menu = 1;
        a->menu_sel = 0;
    } else if (a->tab == TAB_WIFI) {
        a->wadd = 1;
        a->wadd_sel = 0;
    } else if (a->tab == TAB_PORTS) {
        a->pdet = sim_port_at(&a->sim, a->sel) >= 0;
        if (a->pdet && !a->demo) poll_daemon(a);   /* its detail lines now, not at the next poll */
    } else if (a->tab == TAB_TS) {   /* NeedsLogin or failed: up again */
        run(a, a->sim.ts == TS_UP || a->sim.ts == TS_STARTING ? "ts down" : "ts up");
    } else if (a->tab == TAB_STATUS && act == STAT_POWER) {
        hotspot_toggle(a);
    } else if (a->tab == TAB_STATUS && act == STAT_CALL) {   /* ring the user's phone through jbweb */
        a->call_result[0] = 0;
        if (!web_cmd(a, "call ring")) {
            a->call_screen = 1;
            snprintf(a->call_state, sizeof a->call_state, "ringing_user");
            a->call_secs = 0;
        }
    } else if (a->tab == TAB_STATUS) {   /* hotspot only: AP on, routing off; again turns the AP off */
        int routing = a->st.routing == 1;
        if (a->st.ap == 1 && !routing)
            run(a, "ap off");
        else if (!run(a, "ap on") && routing)
            run(a, "routing off");
    } else if (a->tab == TAB_VLANS && a->sel < a->n_prof) {
        a->menu = 1;
        a->menu_sel = 0;
    } else if (a->tab == TAB_VLANS && a->st.valid) {   /* "+ Add profile" */
        form_open(a, NULL);
    } else if (a->tab == TAB_SETTINGS && a->sel >= SET_SSID && a->sel <= SET_SUBNET) {
        int i = a->sel - SET_SSID;
        ed_open(a, ed_title[i], ed_hint[i], ed_cmd[i], 0, ed_max[i], i == 0 ? a->st.ssid : i == 1 ? a->psk : a->subnet);
    } else if (a->tab == TAB_SETTINGS && a->sel < SET_NUM) {
        int v = a->sel == SET_TIMEOUT ? cycle(timeouts, 5, a->set[SET_TIMEOUT])
              : a->sel == SET_IDLE ? cycle(idles, 5, a->set[SET_IDLE]) : a->set[a->sel] != 1;
        snprintf(line, sizeof line, "set %s %d", set_keys[a->sel], v);
        run(a, line);
    } else if (a->tab == TAB_SETTINGS && a->sel == SET_WEBURL) {
        toast(a, "Open this on a phone on the hotspot");
    } else if (a->tab == TAB_SETTINGS && a->sel == SET_WEBPW) {
        ed_open(a, "Web password", "8-63 characters, any except space. Logs out open web sessions.", "pw set", 0, 63, a->web);
        a->ed.web = 1;
    } else if (a->tab == TAB_SETTINGS && a->sel == SET_FWSAFE) {
        a->safe_confirm = 1;   /* the next key decides (app_key keeps it for one Enter) */
        toast(a, "Enter again: SSH + web open on every network for 30 min");
    }
}

/* Firewall safe mode, on the second Enter: a physical keypress here is the only way in (jumpboxd checks the caller) */
static void safe_mode(app_t *a)
{
    if (!run(a, "fw safe 30")) toast(a, "Safe mode: SSH + web open everywhere for 30 min");
}

int app_key(app_t *a, int kind, char ch)
{
    int confirm = a->del_confirm, safe = a->safe_confirm;
    a->del_confirm = a->safe_confirm = 0;
    a->last_key = a->now;
    if (dev_key(a, kind, ch)) return 0;   /* locked, or a key ending low-power mode */
    if (a->bl != a->bl_full) {   /* dimmed or off: the key only wakes the screen */
        if (power_backlight_set(a->bl_full)) a->bl_broken = 1;
        a->bl = a->bl_full;
        return 0;
    }
    if (kind == KEY_QUIT) return 1;
    if (a->ed.on) {   /* typing: F/X/Z/C are letters here */
        ed_key(a, kind, ch);
        return 0;
    }
    key_t_ mk = {(key_kind_t)kind, ch};
    const jb_tab_t *xt = app_tab(a->tab);
    if (xt && xt->grab && !a->call_screen && xt->grab(xt->ctx, &mk))
        return 0;   /* an add-on's text entry: every key is text, before F/X/Z/C become arrows */
    if (kind == KEY_CHAR) {   /* the CardputerZero arrow keys send F/X/Z/C (Fn is not reported) */
        char c = (char)(ch | 0x20);
        kind = c == 'f' ? KEY_UP_ : c == 'x' ? KEY_DOWN_ : c == 'z' ? KEY_PREV : c == 'c' ? KEY_NEXT : KEY_CHAR;
    }
    if (a->call_screen && strcmp(a->call_state, "connected") && strncmp(a->call_state, "ringing", 7)) {
        a->call_screen = 0;   /* the call has ended: any key just closes its screen */
        a->call_ended_at = 0;
        return 0;
    }
    if (a->call_screen) {   /* Enter: mute/talk; Up/Down: call volume; Esc: hang up and leave */
        char line[32];
        if (kind == KEY_UP_ || kind == KEY_DOWN_) {
            int v = a->call_vol + (kind == KEY_UP_ ? 10 : -10);
            a->call_vol = v < 0 ? 0 : v > 100 ? 100 : v;
            snprintf(line, sizeof line, "call volume %d", a->call_vol);
            web_cmd(a, line);
        } else if (kind == KEY_OK && !strcmp(a->call_state, "connected")) {
            if (!web_cmd(a, a->call_muted ? "call mute 0" : "call mute 1")) a->call_muted = !a->call_muted;
        } else if (kind == KEY_BACK) {
            if (!strcmp(a->call_state, "connected") || !strncmp(a->call_state, "ringing", 7)) web_cmd(a, "call hangup");
            a->call_screen = 0;
        }
        return 0;
    }
    if (align_key(a, kind, ch)) return 0;   /* the Alignment view: Enter start/stop, B beep, Esc close */
    if (a->bt_code[0] && kind == KEY_CHAR && ((ch | 0x20) == 'y' || (ch | 0x20) == 'n')) {   /* the pairing code bar */
        if (!web_cmd(a, (ch | 0x20) == 'y' ? "bt confirm 1" : "bt confirm 0"))
            toast(a, (ch | 0x20) == 'y' ? "Bluetooth: paired" : "Bluetooth: pairing rejected");
        poll_bt(a);
        return 0;
    }
    if (a->form) {
        form_key(a, kind);
        return 0;
    }
    if (a->menu && a->tab == TAB_WIFI) {
        wmenu_key(a, kind, confirm);
        return 0;
    }
    if (a->menu) {
        menu_key(a, kind, confirm);
        return 0;
    }
    if (a->wadd) {
        wadd_key(a, kind);
        return 0;
    }
    if (a->pdet) {   /* Ports detail: Esc closes it; Enter scans the Grove I2C bus there, else closes it too */
        int grove = sim_port_at(&a->sim, a->sel) == PORT_GROVE && !a->demo;
        if (kind == KEY_OK && grove) run(a, "grove scan");
        else if (kind == KEY_BACK || kind == KEY_OK) a->pdet = 0;
        return 0;
    }
    if (xt) {   /* an add-on's tab: its keys first (Left/Right may move within it, leaving it at either end) */
        mk.kind = (key_kind_t)kind;
        if (xt->key(xt->ctx, &mk)) return 0;
    }
    int rows = a->tab == TAB_STATUS ? ui_links(a, NULL) + STAT_COUNT : a->tab == TAB_VLANS ? a->n_prof + (a->st.valid == 1)
             : a->tab == TAB_WIFI ? a->sim.n_saved + 1 : a->tab == TAB_SETTINGS ? SET_COUNT
             : a->tab == TAB_PORTS ? sim_port_rows(&a->sim) : 0;
    tab_t tab = a->tab;
    switch (kind) {
    case KEY_BACK: tab = TAB_STATUS; break;
    case KEY_NEXT: tab = (tab_t)((a->tab + 1) % app_ntabs()); break;
    case KEY_PREV: tab = (tab_t)((a->tab + app_ntabs() - 1) % app_ntabs()); break;
    case KEY_UP_: if (a->sel > 0) a->sel--; break;
    case KEY_DOWN_: if (a->sel < rows - 1) a->sel++; break;
    case KEY_OK:   /* Enter on a Status link opens its tab */
        if (safe && a->tab == TAB_SETTINGS && a->sel == SET_FWSAFE) safe_mode(a);
        else enter(a);
        tab = a->tab;
        break;
    case KEY_CHAR:   /* 1-9 jump to that tab; H switches the hotspot from any page; other letters never act */
        if (ch >= '1' && ch < '1' + app_ntabs()) tab = (tab_t)(ch - '1');
        else if ((ch | 0x20) == 'h') hotspot_toggle(a);
        else if ((ch | 0x20) == 'b' && a->bt != BT_ABSENT) bt_discoverable(a);
        else if ((ch | 0x20) == 'a') align_open(a);   /* Links: the full-screen Alignment view */
        break;
    }
    if (tab != a->tab) {
        a->tab = tab;
        a->sel = 0;
    }
    return 0;
}

void app_shutdown(app_t *a)
{
    power_backlight_set(a->bl_full);   /* never leave it dark or dim; best effort even after a failed write */
    if (a->fd >= 0) close(a->fd);
    a->fd = -1;
    if (a->jbd) jbd_close(a->jbd);   /* demo only: the real daemon keeps running */
    a->jbd = NULL;
    if (a->demo_dir[0]) nftw(a->demo_dir, rm_entry, 8, FTW_DEPTH | FTW_PHYS);
    a->demo_dir[0] = 0;
}

/* for devctl.c */
int app_cmd(app_t *a, const char *line, char *r, size_t n) { return cmd(a, line, r, n); }
void app_toast(app_t *a, const char *m) { toast(a, m); }
void app_hotspot(app_t *a) { hotspot_toggle(a); }
