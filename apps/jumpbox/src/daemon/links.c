/* jumpboxd's links: Wi-Fi (NetworkManager), Tailscale and the physical ports. Outside commands are children with
 * a pipe and a time limit, polled from lk_tick; the replies only ever read the cache. */
#define _GNU_SOURCE   /* pipe2, close_range */
#include "links.h"
#include "../common/power.h"
#include "net/net.h"

#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/statvfs.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define I2C_SLAVE 0x0703   /* linux/i2c-dev.h */
#define CAP_FILE "/var/lib/jbweb-cap/cap"   /* name=, time=, ce1=, ce2=: written by jbweb's root helper (cap-detect) */

const char *lk_sys_root = "";

static const char WLAN[] = "wlan0", AP_CON[] = "jumpbox-ap";
#define NETS 16
#define SCANS 16
/* Polling is by need, one nmcli at a time. The screen app asks "wifi"/"ts" every second on Status, Ports, Wi-Fi and
 * Tailscale and every 30 s elsewhere, so a recent ask means the facts are being watched. Replies only read the cache. */
#define SHOWN_S 5       /* s: an ask this recent counts as shown */
#define W_SHOWN 10      /* s between Wi-Fi refreshes while shown, */
#define W_IDLE 30       /* else (once asked at all) */
#define TS_SHOWN 15     /* s between `tailscale status` runs while shown, */
#define TS_IDLE 60      /* else (once asked at all) */
#define RESCAN_S 20     /* at most one Wi-Fi rescan per 20 s */
#define CHAIN_POLL 2    /* s between Tailscale checks while a chain waits */
#define PING_EVERY 3    /* s between peer pings while a chain waits and Tailscale says offline */
#define PING_OK_S 40    /* s a peer's answer keeps counting */
/* shortcut: Tailscale may still say Online for a moment after the network changed; a sample counts only this long
 * after the join. Upgrade to a `tailscale ping` of a peer if that proves too weak. */
#define TS_SETTLE 5

/* ---------------- children ---------------- */

enum { J_DEV, J_CONS, J_DETAIL, J_LIST, J_RESCAN, J_JOIN, J_ACT, J_TS, J_TSACT, J_I2C, J_JACK, J_PING, J_N };
static const struct { double secs; size_t cap; } jdef[J_N] = {
    [J_DEV] = {10, 4096}, [J_CONS] = {10, 8192}, [J_DETAIL] = {10, 32768}, [J_LIST] = {10, 16384},
    [J_RESCAN] = {15, 1024}, [J_JOIN] = {50, 2048}, [J_ACT] = {20, 2048}, [J_TS] = {8, 262144},
    [J_TSACT] = {300, 4096}, [J_I2C] = {10, 1024}, [J_JACK] = {5, 2048}, [J_PING] = {6, 512}};
enum { JS_IDLE, JS_RUN, JS_DONE };
typedef struct { int state, code, pid, fd; double end; size_t len; char *out; } job_t;

struct lk {
    lk_run_t run;
    int dry;
    double now, wait;
    job_t job[J_N];
    char via_path[300], vias[NETS][2][33], uuids[NETS][40];   /* vias: the via file, ssid -> via */
    int n_vias;
    /* Wi-Fi */
    int w_state, w_failed;
    char w_con[64], note[80], act_what[48];
    lk_net_t net[NETS]; int n_net;
    lk_scan_t scan[SCANS]; int n_scan;
    double w_at, rescan_at, w_ask, sys_at;
    int w_asked, w_want, w_dirty;   /* asked ever; a refresh waits for a free nmcli; saved profiles to re-read */
    char sys_key[40];               /* wlan0 operstate/carrier last seen */
    lk_chain_t ch;
    int join_res; double join_done;
    /* Tailscale */
    lk_ts_t ts; char ts_err[80];
    double ts_at, ts_sample, ts_ask, ping_at, reach_at;   /* reach_at: a peer last answered a ping */
    int ping_i;
    int ts_asked;
    /* ports */
    jb_port_t port[PORT_COUNT];
    double port_at, jack_at;
    char i2c[64];
    int jack;
};

static const char *exe(const char *name)
{
    static const char *const dirs[] = {"/usr/bin", "/usr/sbin", "/bin", "/sbin"};
    static char p[96];
    for (int i = 0; i < 4; i++) {
        snprintf(p, sizeof p, "%s/%s", dirs[i], name);
        if (!access(p, X_OK)) return p;
    }
    return NULL;
}

static int busy(const lk_t *l, int k) { return l->job[k].state != JS_IDLE; }

/* the Grove scan child: one read-byte probe per free address (never a write), the ones that answered on stdout */
static int i2c_child(int bus)
{
    char dev[32];
    snprintf(dev, sizeof dev, "/dev/i2c-%d", bus);
    int fd = open(dev, O_RDWR | O_CLOEXEC), n = 0;
    if (fd < 0) { dprintf(1, "cannot open %s: %s\n", dev, strerror(errno)); return 1; }
    for (int a = 0; a < 0x80; a++) {
        unsigned char b;
        /* I2C_SLAVE (not _FORCE) is EBUSY for an address a kernel driver owns */
        if (lk_i2c_skip(a) || ioctl(fd, I2C_SLAVE, a) < 0) continue;
        if (read(fd, &b, 1) == 1) dprintf(1, "%s0x%02x", n++ ? " " : "", a);
    }
    dprintf(1, "\n");
    return 0;
}

/* 0 started (or, with a fake runner, already done) */
static int job_start(lk_t *l, int k, char *const argv[])
{
    job_t *j = &l->job[k];
    if (j->state != JS_IDLE) return -1;
    j->len = 0;
    j->out[0] = 0;
    j->code = -1;
    if (l->run) {
        j->code = l->run(argv, j->out, jdef[k].cap);
        j->len = strlen(j->out);
        j->state = JS_DONE;
        return 0;
    }
    int at = !strcmp(argv[0], "@i2c"), p[2];
    const char *path = at ? "" : exe(argv[0]);
    if (l->dry || !path || pipe2(p, O_CLOEXEC)) return -1;
    pid_t pid = fork();
    if (pid == 0) {
        int nul = open("/dev/null", O_RDWR);
        dup2(nul, 0);
        dup2(p[1], 1);
        dup2(p[1], 2);
        if (close_range(3, ~0U, 0))
            for (long f = 3, m = sysconf(_SC_OPEN_MAX); f < m && f < 65536; f++) close((int)f);
        signal(SIGTERM, SIG_DFL);   /* not the daemon's undo-on-stop handler */
        signal(SIGINT, SIG_DFL);
        signal(SIGPIPE, SIG_DFL);
        if (at) _exit(i2c_child(atoi(argv[1])));
        static char *const env[] = {"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C", NULL};
        execve(path, argv, env);
        _exit(127);
    }
    close(p[1]);
    if (pid < 0) { close(p[0]); return -1; }
    fcntl(p[0], F_SETFL, O_NONBLOCK);
    j->pid = pid;
    j->fd = p[0];
    j->end = l->now + jdef[k].secs;
    j->state = JS_RUN;
    return 0;
}

static void job_kill(job_t *j)
{
    kill(j->pid, SIGKILL);
    while (waitpid(j->pid, NULL, 0) < 0 && errno == EINTR) {}
    if (j->fd >= 0) close(j->fd);
    j->fd = -1;
}

/* 1 once job k has finished: out and code (-1 killed at its time limit) are set */
static int job_poll(lk_t *l, int k)
{
    job_t *j = &l->job[k];
    if (j->state == JS_DONE) { j->state = JS_IDLE; return 1; }
    if (j->state != JS_RUN) return 0;
    char b[4096];
    while (j->fd >= 0) {   /* past cap: drained and dropped */
        ssize_t r = read(j->fd, b, sizeof b);
        if (r > 0) {
            size_t c = (size_t)r < jdef[k].cap - 1 - j->len ? (size_t)r : jdef[k].cap - 1 - j->len;
            memcpy(j->out + j->len, b, c);
            j->len += c;
            continue;
        }
        if (r < 0 && errno == EINTR) continue;
        if (r == 0 || errno != EAGAIN) { close(j->fd); j->fd = -1; }
        break;
    }
    j->out[j->len] = 0;
    int st;
    if (j->fd < 0 && waitpid(j->pid, &st, WNOHANG) == j->pid) {
        j->code = WIFEXITED(st) ? WEXITSTATUS(st) : -1;
        j->state = JS_IDLE;
        return 1;
    }
    if (l->now < j->end) return 0;
    job_kill(j);
    j->code = -1;
    j->state = JS_IDLE;
    return 1;
}

/* the last non-empty line of a child's output, for an error note */
static void last_line(const char *out, char *o, size_t n)
{
    const char *best = "", *p = out;
    size_t bl = 0;
    while (*p) {
        size_t len = strcspn(p, "\n");
        if (len) { best = p; bl = len; }
        p += len + (p[len] == '\n');
    }
    snprintf(o, n, "%.*s", (int)bl, best);
}

/* ---------------- nmcli parsers ---------------- */

int lk_nm_fields(const char *line, char (*f)[96], int max)
{
    int k = 0;
    size_t l = 0;
    if (max < 1) return 0;
    for (const char *p = line;; p++) {
        if (*p == '\\' && (p[1] == ':' || p[1] == '\\')) p++;
        else if (!*p || *p == '\n' || *p == ':') {
            f[k++][l] = 0;
            if (*p != ':' || k == max) return k;
            l = 0;
            continue;
        }
        if (l < sizeof f[0] - 1) f[k][l++] = *p;
    }
}

#define LINES(p, out) for (const char *p = (out); *p; p += strcspn(p, "\n") + (p[strcspn(p, "\n")] == '\n'))

int lk_nm_device(const char *out, const char *dev, char *con, size_t n)
{
    char f[4][96];
    con[0] = 0;
    LINES(p, out) {
        if (lk_nm_fields(p, f, 4) != 4 || strcmp(f[0], dev)) continue;
        snprintf(con, n, "%s", f[3]);
        return !strncmp(f[2], "connected", 9) ? LK_W_UP : !strncmp(f[2], "connecting", 10) ? LK_W_CONNECTING : LK_W_OFF;
    }
    return LK_W_OFF;
}

int lk_nm_wifi_uuids(const char *out, char (*uuid)[40], int max)
{
    char f[2][96];
    int n = 0;
    LINES(p, out)
        if (n < max && lk_nm_fields(p, f, 2) == 2 && !strcmp(f[1], "802-11-wireless") && f[0][0] && strlen(f[0]) < 40)
            strcpy(uuid[n++], f[0]);
    return n;
}

int lk_nm_profiles(const char *out, lk_net_t *w, int max)
{
    lk_net_t t;
    char mode[24] = "";
    int n = 0;
    memset(&t, 0, sizeof t);
    for (const char *p = out;; p += strcspn(p, "\n"), p += *p == '\n') {
        char f[2][96];
        if (!*p || *p == '\n') {   /* the end of a block */
            if (t.uuid[0] && t.ssid[0] && strcmp(t.id, AP_CON) && (!mode[0] || !strcmp(mode, "infrastructure")) && n < max) {
                t.signal = -1;
                w[n++] = t;
            }
            memset(&t, 0, sizeof t);
            mode[0] = 0;
            if (!*p) return n;
            continue;
        }
        size_t kl = strcspn(p, ":\n");
        if (p[kl] != ':' || kl >= 40) continue;
        lk_nm_fields(p + kl + 1, f + 1, 1);
        snprintf(f[0], sizeof f[0], "%.*s", (int)kl, p);
        if (!strcmp(f[0], "connection.id")) snprintf(t.id, sizeof t.id, "%.63s", f[1]);
        else if (!strcmp(f[0], "connection.uuid") && strlen(f[1]) < sizeof t.uuid) strcpy(t.uuid, f[1]);
        else if (!strcmp(f[0], "connection.timestamp")) t.stamp = atoll(f[1]);
        else if (!strcmp(f[0], "connection.autoconnect")) t.autoconnect = !strcmp(f[1], "yes");
        else if (!strcmp(f[0], "802-11-wireless.ssid") && strlen(f[1]) < sizeof t.ssid) strcpy(t.ssid, f[1]);
        else if (!strcmp(f[0], "802-11-wireless.mode")) snprintf(mode, sizeof mode, "%.23s", f[1]);
    }
}

int lk_nm_scan(const char *out, lk_scan_t *s, int max)
{
    char f[4][96];
    int n = 0;
    LINES(p, out) {
        if (lk_nm_fields(p, f, 4) != 4 || !f[1][0] || strlen(f[1]) > 32) continue;
        int i = 0, sig = atoi(f[2]);
        while (i < n && strcmp(s[i].ssid, f[1])) i++;
        if (i == n) {
            if (n == max) continue;
            memset(&s[n], 0, sizeof s[n]);
            strcpy(s[n].ssid, f[1]);
            s[n++].signal = -1;
        }
        if (sig > s[i].signal) {
            s[i].signal = sig;
            s[i].secure = f[3][0] && strcmp(f[3], "--");
        }
        s[i].in_use |= f[0][0] == '*';
    }
    return n;
}

/* ---------------- tailscale status --json ---------------- */

static const char *ws(const char *p) { return p + strspn(p, " \t\r\n"); }

/* p at '"': the string (\uXXXX as '?') into out (NULL: dropped); past it, NULL if malformed */
static const char *js_str(const char *p, char *out, size_t n)
{
    size_t l = 0;
    if (*p++ != '"') return NULL;
    for (; *p != '"'; p++) {
        char c = *p;
        if (!c) return NULL;
        if (c == '\\') {
            c = *++p;
            if (!c) return NULL;
            if (c == 'u') {
                for (int i = 0; i < 4; i++) if (!p[1 + i]) return NULL;
                p += 4;
                c = '?';
            } else if (c == 'n' || c == 't' || c == 'r' || c == 'b' || c == 'f') c = ' ';
        }
        if (out && l + 1 < n) out[l++] = c;
    }
    if (out && n) out[l] = 0;
    return p + 1;
}

static const char *js_skip(const char *p, int depth)
{
    p = ws(p);
    if (*p == '"') return js_str(p, NULL, 0);
    if (*p == '{' || *p == '[') {
        char close = *p == '{' ? '}' : ']';
        if (depth > 32) return NULL;
        p = ws(p + 1);
        if (*p == close) return p + 1;
        for (;;) {
            if (close == '}') {
                if (!(p = js_str(ws(p), NULL, 0)) || *(p = ws(p)) != ':') return NULL;
                p++;
            }
            if (!(p = js_skip(p, depth + 1))) return NULL;
            p = ws(p);
            if (*p == close) return p + 1;
            if (*p++ != ',') return NULL;
        }
    }
    size_t l = strspn(p, "0123456789+-.eEtruefalsn");   /* numbers, true, false, null */
    return l ? p + l : NULL;
}

/* p at '{': f(key, value, ctx) for each member, f returning past the value (or NULL); past the '}' */
typedef const char *(*js_fn)(const char *key, const char *v, void *ctx);
static const char *js_obj(const char *p, js_fn f, void *ctx)
{
    char key[48];
    p = ws(p);
    if (*p != '{') return js_skip(p, 1);   /* null, or not an object: skipped */
    p = ws(p + 1);
    if (*p == '}') return p + 1;
    for (;;) {
        if (!(p = js_str(ws(p), key, sizeof key)) || *(p = ws(p)) != ':') return NULL;
        if (!(p = f(key, ws(p + 1), ctx))) return NULL;
        p = ws(p);
        if (*p == '}') return p + 1;
        if (*p++ != ',') return NULL;
    }
}

static const char *js_bool(const char *v, int *b)
{
    *b = !strncmp(v, "true", 4);
    return js_skip(v, 1);
}

/* the first IPv4 address of a TailscaleIPs array */
static const char *js_v4(const char *v, char *out, size_t n)
{
    if (*v != '[') return js_skip(v, 1);
    for (v = ws(v + 1); *v != ']';) {
        char a[48];
        if (!(v = js_str(v, a, sizeof a))) return NULL;
        if (!out[0] && strchr(a, '.') && strlen(a) < n) strcpy(out, a);
        v = ws(v);
        if (*v == ',') v = ws(v + 1);
        else if (*v != ']') return NULL;
    }
    return v + 1;
}

/* the first string of an array (Health: "Network equipment ... may be blocking Tailscale traffic") */
static const char *js_first_str(const char *v, char *out, size_t n)
{
    if (*v != '[') return js_skip(v, 1);
    for (v = ws(v + 1); *v != ']';) {
        char a[200];
        if (!(v = js_str(v, a, sizeof a))) return NULL;
        if (!out[0]) snprintf(out, n, "%s", a);
        v = ws(v);
        if (*v == ',') v = ws(v + 1);
        else if (*v != ']') return NULL;
    }
    return v + 1;
}

typedef struct { lk_ts_t *t; lk_peer_t all[64]; int n; char dns[64], host[64]; lk_peer_t cur; } ts_ctx;

static const char *self_fn(const char *k, const char *v, void *c)
{
    lk_ts_t *t = ((ts_ctx *)c)->t;
    return !strcmp(k, "Online") ? js_bool(v, &t->online) : !strcmp(k, "TailscaleIPs") ? js_v4(v, t->addr, sizeof t->addr)
         : js_skip(v, 1);
}

static const char *peer_fn(const char *k, const char *v, void *c)
{
    ts_ctx *x = c;
    return !strcmp(k, "Online") ? js_bool(v, &x->cur.online) : !strcmp(k, "TailscaleIPs") ? js_v4(v, x->cur.addr, sizeof x->cur.addr)
         : !strcmp(k, "DNSName") && *v == '"' ? js_str(v, x->dns, sizeof x->dns)
         : !strcmp(k, "HostName") && *v == '"' ? js_str(v, x->host, sizeof x->host) : js_skip(v, 1);
}

static const char *peers_fn(const char *k, const char *v, void *c)
{
    ts_ctx *x = c;
    (void)k;
    memset(&x->cur, 0, sizeof x->cur);
    x->dns[0] = x->host[0] = 0;
    if (!(v = js_obj(v, peer_fn, x))) return NULL;
    x->dns[strcspn(x->dns, ".")] = 0;   /* the MagicDNS name: "laptop", where HostName may say "localhost" */
    snprintf(x->cur.name, sizeof x->cur.name, "%.23s", x->dns[0] ? x->dns : x->host);
    if (x->n < 64) x->all[x->n++] = x->cur;
    return v;
}

static const char *top_fn(const char *k, const char *v, void *c)
{
    ts_ctx *x = c;
    lk_ts_t *t = x->t;
    if (*v == '"') {
        char tn[sizeof t->tailnet];
        if (!strcmp(k, "BackendState")) return js_str(v, t->state, sizeof t->state);
        if (!strcmp(k, "AuthURL")) return js_str(v, t->url, sizeof t->url);
        if (!strcmp(k, "MagicDNSSuffix")) {
            v = js_str(v, tn, sizeof tn);
            if (v && !t->tailnet[0]) strcpy(t->tailnet, tn);
            return v;
        }
    }
    if (!strcmp(k, "Health")) return js_first_str(v, t->health, sizeof t->health);
    return !strcmp(k, "Self") ? js_obj(v, self_fn, x) : !strcmp(k, "Peer") ? js_obj(v, peers_fn, x) : js_skip(v, 1);
}

int lk_ts_parse(const char *json, lk_ts_t *t)
{
    static ts_ctx x;
    memset(t, 0, sizeof *t);
    memset(&x, 0, sizeof x);
    x.t = t;
    const char *p = ws(json);
    if (*p != '{' || !js_obj(p, top_fn, &x) || !t->state[0]) {
        memset(t, 0, sizeof *t);
        return -1;
    }
    for (int on = 1; on >= 0; on--)   /* online ones first, else in the order tailscale lists them */
        for (int i = 0; i < x.n && t->n_peer < LK_PEERS; i++)
            if (x.all[i].online == on) t->peer[t->n_peer++] = x.all[i];
    return 0;
}

/* ---------------- the via chain ---------------- */

void lk_chain_start(lk_chain_t *c, const char *to, const char *via, const char *joined, double now, double wait)
{
    memset(c, 0, sizeof *c);
    snprintf(c->to, sizeof c->to, "%s", to);
    snprintf(c->via, sizeof c->via, "%s", via);
    if (!via[0]) c->step = CH_TARGET, c->owe = 1;
    else if (!strcmp(joined, via)) c->step = CH_VIA_TS, c->until = now + wait;   /* on via already */
    else c->step = CH_VIA, c->owe = 1;
}

static void done(lk_chain_t *c, const char *fmt, const char *a, const char *b)
{
    snprintf(c->note, sizeof c->note, fmt, a, b);
    c->step = CH_IDLE;
}

/* "No Tailscale on <on> (<why>): stayed on <stay>", why cut to fit the screen's 80-char note */
static void no_ts(char *out, size_t n, const char *on, const char *stay, const char *why)
{
    int w = 79 - 31 - (int)strlen(on) - (int)strlen(stay);
    if (!why[0] || w < 8) snprintf(out, n, "No Tailscale: stayed on %s", stay);
    else {
        int m = (int)strnlen(why, (size_t)w);
        while (m > 0 && why[m - 1] == ' ') m--;
        snprintf(out, n, "No Tailscale on %s (%.*s): stayed on %s", on, m, why, stay);
    }
}

static const char *back(lk_chain_t *c, const char *fmt)
{
    snprintf(c->back_note, sizeof c->back_note, fmt, c->to, c->via);
    c->step = CH_BACK;
    return c->via;
}

const char *lk_chain_step(lk_chain_t *c, double now, int join, int ts_up, double wait)
{
    if (c->owe) {
        c->owe = 0;
        return c->step == CH_TARGET ? c->to : c->via;
    }
    switch (c->step) {
    case CH_VIA:
        if (join == 1) c->step = CH_VIA_TS, c->until = now + wait;
        else if (!join) done(c, "Could not join %s", c->via, "");
        break;
    case CH_VIA_TS:
        if (ts_up) {
            c->step = CH_TARGET;
            return c->to;
        }
        if (now >= c->until) no_ts(c->note, sizeof c->note, c->via, c->via, c->why), c->step = CH_IDLE;
        break;
    case CH_TARGET:
        if (join == 1 && !c->via[0]) done(c, "Joined %s", c->to, "");
        else if (join == 1) c->step = CH_TARGET_TS, c->until = now + wait;
        else if (!join && !c->via[0]) done(c, "Could not join %s", c->to, "");
        else if (!join) return back(c, "Could not join %.24s: back on %.24s");
        break;
    case CH_TARGET_TS:
        if (ts_up && c->blocked) {
            snprintf(c->note, sizeof c->note, "Joined %.32s (Tailscale works; login server blocked)", c->to);
            c->step = CH_IDLE;
        } else if (ts_up) done(c, "Joined %s", c->to, "");
        else if (now >= c->until) {
            no_ts(c->back_note, sizeof c->back_note, c->to, c->via, c->why);
            c->step = CH_BACK;
            return c->via;
        }
        break;
    case CH_BACK:
        if (join == 1) done(c, "%s", c->back_note, "");
        else if (!join) done(c, "Could not get back on %s", c->via, "");
        break;
    }
    return NULL;
}

/* ---------------- Wi-Fi ---------------- */

static lk_net_t *net_by_ssid(lk_t *l, const char *ssid)
{
    for (int i = 0; i < l->n_net; i++)
        if (!strcmp(l->net[i].ssid, ssid)) return &l->net[i];
    return NULL;
}

static const char *joined_ssid(const lk_t *l)
{
    for (int i = 0; l->w_state == LK_W_UP && i < l->n_net; i++)
        if (!strcmp(l->net[i].id, l->w_con)) return l->net[i].ssid;
    return l->w_state == LK_W_UP ? l->w_con : "";
}

static const char *via_of(const lk_t *l, const char *ssid)
{
    for (int i = 0; i < l->n_vias; i++)
        if (!strcmp(l->vias[i][0], ssid)) return l->vias[i][1];
    return "";
}

static void via_load(lk_t *l)
{
    char text[NETS * 80];
    int fd = open(l->via_path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    ssize_t r = fd < 0 ? -1 : read(fd, text, sizeof text - 1);
    if (fd >= 0) close(fd);
    l->n_vias = 0;
    if (r <= 0) return;
    text[r] = 0;
    for (char *p = text; *p && l->n_vias < NETS;) {
        char *nl = strchr(p, '\n');
        if (nl) *nl = 0;
        const char *q = p;
        if (ctl_word(&q, l->vias[l->n_vias][0], 33) && ctl_word(&q, l->vias[l->n_vias][1], 33) && !*q) l->n_vias++;
        p = nl ? nl + 1 : p + strlen(p);
    }
}

/* <var>/wifi-via: one `<ssid> <via>` line (ctl words) each; atomic */
static int via_save(lk_t *l)
{
    char text[NETS * 160] = "", tmp[310], a[80], b[80];
    for (int i = 0; i < l->n_vias; i++) {
        ctl_quote(l->vias[i][0], a, sizeof a);
        ctl_quote(l->vias[i][1], b, sizeof b);
        snprintf(text + strlen(text), sizeof text - strlen(text), "%s %s\n", a, b);
    }
    snprintf(tmp, sizeof tmp, "%s.tmp", l->via_path);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return -1;
    size_t n = strlen(text);
    int ok = write(fd, text, n) == (ssize_t)n && fsync(fd) == 0;
    ok = close(fd) == 0 && ok && rename(tmp, l->via_path) == 0;
    if (!ok) unlink(tmp);
    return ok ? 0 : -1;
}

static void via_set(lk_t *l, const char *ssid, const char *via)
{
    int i = 0;
    while (i < l->n_vias && strcmp(l->vias[i][0], ssid)) i++;
    if (!via[0]) {
        if (i < l->n_vias) memmove(l->vias[i], l->vias[i + 1], (size_t)(--l->n_vias - i) * sizeof l->vias[0]);
        return;
    }
    if (i == l->n_vias) {
        if (i == NETS) return;
        snprintf(l->vias[l->n_vias++][0], 33, "%s", ssid);
    }
    snprintf(l->vias[i][1], 33, "%s", via);
}

/* a running nmcli child (a finished fake one is done, not running) */
static int nm_busy(const lk_t *l)
{
    static const int k[] = {J_DEV, J_CONS, J_DETAIL, J_LIST, J_RESCAN, J_JOIN, J_ACT};
    for (int i = 0; i < 7; i++)
        if (l->job[k[i]].state == JS_RUN) return 1;
    return 0;
}

/* a command that must run now outranks the read-only queries: stop those, never run two nmcli at once */
static void nm_abort(lk_t *l)
{
    static const int k[] = {J_DEV, J_CONS, J_DETAIL, J_LIST, J_RESCAN};
    for (int i = 0; i < 5; i++)
        if (l->job[k[i]].state == JS_RUN) job_kill(&l->job[k[i]]), l->job[k[i]].state = JS_IDLE;
}

/* a refresh is a chain, one child at a time: device (state, connection) -> saved profiles if stale -> wifi list */
static void wifi_pump(lk_t *l)
{
    static char *const dev[] = {"nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", NULL};
    if (!l->w_want || nm_busy(l) || l->job[J_DEV].state != JS_IDLE) return;
    l->w_want = 0;
    job_start(l, J_DEV, dev);
}

static void wifi_refresh(lk_t *l)
{
    l->w_at = l->now;
    l->w_want = 1;
    wifi_pump(l);
}

static void list_start(lk_t *l)
{
    static char *const list[] = {"nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                                 "ifname", (char *)WLAN, "--rescan", "no", NULL};
    job_start(l, J_LIST, list);
}

static void merge_signal(lk_t *l)
{
    for (int i = 0; i < l->n_net; i++) {
        l->net[i].signal = -1;
        for (int k = 0; k < l->n_scan; k++)
            if (!strcmp(l->scan[k].ssid, l->net[i].ssid)) l->net[i].signal = l->scan[k].signal;
    }
}

static void on_cons(lk_t *l)
{
    static char *argv[8 + NETS] = {"nmcli", "-t", "-f",
        "connection.id,connection.uuid,connection.timestamp,connection.autoconnect,802-11-wireless.ssid,802-11-wireless.mode",
        "connection", "show"};
    int n = l->job[J_CONS].code ? 0 : lk_nm_wifi_uuids(l->job[J_CONS].out, l->uuids, NETS);
    if (!n) { l->n_net = 0; list_start(l); return; }
    for (int i = 0; i < n; i++) argv[6 + i] = l->uuids[i];
    argv[6 + n] = NULL;
    if (job_start(l, J_DETAIL, argv)) list_start(l);
}

static void on_dev(lk_t *l, const char *was)
{
    static char *const cons[] = {"nmcli", "-t", "-f", "UUID,TYPE", "connection", "show", NULL};
    if (l->job[J_DEV].code) { l->n_scan = 0; merge_signal(l); return; }   /* NetworkManager is down */
    if (strcmp(was, l->w_con)) l->w_dirty = 1;   /* a join: its timestamp moved */
    if (!l->w_dirty || job_start(l, J_CONS, cons)) list_start(l);
    else l->w_dirty = 0;
}

static void on_detail(lk_t *l)
{
    l->n_net = l->job[J_DETAIL].code ? 0 : lk_nm_profiles(l->job[J_DETAIL].out, l->net, NETS);
    for (int i = 0; i < l->n_net; i++) snprintf(l->net[i].via, sizeof l->net[i].via, "%s", via_of(l, l->net[i].ssid));
    merge_signal(l);
    list_start(l);
}

static void join(lk_t *l, const char *ssid)
{
    lk_net_t *w = net_by_ssid(l, ssid);
    char *argv[] = {"nmcli", "-w", "40", "connection", "up", "uuid", w ? w->uuid : "", "ifname", (char *)WLAN, NULL};
    l->w_failed = 0;
    l->reach_at = 0;   /* an answer from the last network says nothing about this one */
    nm_abort(l);
    if (!w || job_start(l, J_JOIN, argv)) l->join_res = 0, l->w_failed = 1, l->join_done = l->now;
}

static void ts_refresh(lk_t *l)
{
    static char *const argv[] = {"tailscale", "status", "--json", NULL};
    l->ts_at = l->now;
    if (!l->run && !l->dry && !exe("tailscale")) {
        memset(&l->ts, 0, sizeof l->ts);
        strcpy(l->ts.state, "missing");
        return;
    }
    job_start(l, J_TS, argv);
}

/* One peer ping at a time, rotating, only while Tailscale says Running but offline and somebody needs to know
 * (a chain waiting, or the Tailscale tab shown): the control plane may be blocked while DERP and direct paths work. */
static void ts_ping(lk_t *l)
{
    static char addr[16];
    int chain = l->ch.step == CH_VIA_TS || l->ch.step == CH_TARGET_TS;
    double every = chain ? PING_EVERY : l->ts_asked && l->now - l->ts_ask < SHOWN_S ? TS_SHOWN : 0;
    const lk_ts_t *t = &l->ts;
    if (!every || strcmp(t->state, "Running") || t->online || !l->ts_sample || l->ts_sample < l->join_done + TS_SETTLE ||
        busy(l, J_PING) || l->now - l->ping_at < every)
        return;
    for (int k = 0; k < t->n_peer; k++) {
        const lk_peer_t *p = &t->peer[(l->ping_i + k) % t->n_peer];
        if (p->addr[0] < '0' || p->addr[0] > '9') continue;
        char *argv[] = {"tailscale", "ping", "-c", "1", "--timeout", "3s", addr, NULL};
        snprintf(addr, sizeof addr, "%s", p->addr);
        l->ping_i = (int)(p - t->peer) + 1;
        l->ping_at = l->now;
        job_start(l, J_PING, argv);
        return;
    }
}

static int ts_blocked(const lk_t *l)
{
    return !strcmp(l->ts.state, "Running") && !l->ts.online && l->reach_at && l->now - l->reach_at < PING_OK_S;
}

static void chain_tick(lk_t *l)
{
    lk_chain_t *c = &l->ch;
    if (c->step == CH_IDLE && !c->owe) return;
    if (l->job[J_ACT].state == JS_RUN) return;   /* one nmcli at a time: the step waits for it */
    int fresh = l->ts_sample >= l->join_done + TS_SETTLE, run = !strcmp(l->ts.state, "Running");
    /* Online (the login server answers), else a peer answered a ping after the join: the data plane is what's needed */
    int ts_up = run && fresh && (l->ts.online || l->reach_at >= l->join_done + TS_SETTLE);
    c->blocked = ts_up && !l->ts.online;
    snprintf(c->why, sizeof c->why, "%s", l->ts.health[0] ? l->ts.health : run ? "" : l->ts.state);
    int jr = busy(l, J_JOIN) ? -1 : l->join_res;
    l->join_res = -1;
    const char *s = lk_chain_step(c, l->now, jr, ts_up, l->wait);
    if (s) join(l, s);
    if ((c->step == CH_VIA_TS || c->step == CH_TARGET_TS) && l->now - l->ts_at >= CHAIN_POLL) ts_refresh(l);
    if (c->step == CH_IDLE && !c->owe) {
        snprintf(l->note, sizeof l->note, "%s", c->note);
        wifi_refresh(l);
    }
}

static int chain_busy(const lk_t *l) { return l->ch.step != CH_IDLE || l->ch.owe || busy(l, J_JOIN); }

/* ---------------- replies ---------------- */

/* appends " <word>" to r if all of it fits */
static void put_w(char *r, size_t n, const char *w)
{
    char q[200];
    size_t l = strlen(r);
    if (ctl_quote(w, q, sizeof q) < 0) strcpy(q, "\"\"");
    if (l + strlen(q) + 2 < n) snprintf(r + l, n - l, " %s", q);
}

static void put_i(char *r, size_t n, long long v)
{
    char b[24];
    snprintf(b, sizeof b, "%lld", v);
    put_w(r, n, b);
}

static int err(char *r, size_t n, const char *fmt, const char *a)
{
    char m[160];
    snprintf(m, sizeof m, fmt, a);
    snprintf(r, n, "ERR %s", m);
    return -1;
}

static int wifi_reply(lk_t *l, char *r, size_t n)
{
    static const char *const st[] = {"off", "connecting", "up", "failed"};
    static const char *const step[] = {"idle", "via", "ts", "target", "target", "back"};
    const char *j = joined_ssid(l);
    int sig = -1, s = l->w_state == LK_W_OFF && l->w_failed ? LK_W_FAILED : l->w_state;
    for (int k = 0; k < l->n_scan; k++)
        if (l->scan[k].in_use || (sig < 0 && !strcmp(l->scan[k].ssid, j))) sig = l->scan[k].signal;
    snprintf(r, n, "OK %s", st[s]);
    put_w(r, n, j);
    put_i(r, n, j[0] ? sig : -1);
    put_w(r, n, step[l->ch.step]);
    put_w(r, n, l->ch.step ? l->ch.to : "");
    put_w(r, n, l->ch.step ? l->ch.via : "");
    put_w(r, n, l->note);
    long long t = (long long)time(NULL);
    for (int i = 0; i < l->n_net; i++) {
        put_w(r, n, l->net[i].ssid);
        put_w(r, n, l->net[i].via);
        put_i(r, n, l->net[i].signal);
        put_i(r, n, l->net[i].stamp > 0 && t >= l->net[i].stamp ? t - l->net[i].stamp : -1);
    }
    return 0;
}

static int wifi_cmd(lk_t *l, const ctl_cmd_t *c, char *r, size_t n)
{
    lk_net_t *w = net_by_ssid(l, c->arg1);
    if (c->verb == CTL_WIFI_ADD && w) return err(r, n, "%s is saved already", c->arg1);
    if (c->verb != CTL_WIFI_ADD && !w) return err(r, n, "no saved network %s", c->arg1);
    if (chain_busy(l)) return err(r, n, "busy connecting: wait%s", "");
    if (c->verb == CTL_WIFI_CONNECT) {
        const char *via = net_by_ssid(l, w->via) ? w->via : "";
        l->note[0] = 0;
        l->w_failed = 0;
        l->join_res = -1;
        l->join_done = l->now;
        lk_chain_start(&l->ch, w->ssid, via, joined_ssid(l), l->now, l->wait);
        chain_tick(l);
        return snprintf(r, n, "OK"), 0;
    }
    if (busy(l, J_ACT)) return err(r, n, "busy: wait%s", "");
    nm_abort(l);
    if (c->verb == CTL_WIFI_ADD) {
        char *argv[] = {"nmcli", "connection", "add", "type", "wifi", "ifname", (char *)WLAN, "con-name", (char *)c->arg1,
                        "ssid", (char *)c->arg1, "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", (char *)c->arg2, NULL};
        if (!c->arg2[0]) argv[11] = NULL;   /* open network */
        snprintf(l->act_what, sizeof l->act_what, "add %.32s", c->arg1);
        if (job_start(l, J_ACT, argv)) return err(r, n, "cannot run nmcli%s", "");
        return snprintf(r, n, "OK"), 0;
    }
    if (c->verb == CTL_WIFI_FORGET) {
        char *argv[] = {"nmcli", "connection", "delete", "uuid", w->uuid, NULL};
        snprintf(l->act_what, sizeof l->act_what, "forget %.32s", c->arg1);
        if (job_start(l, J_ACT, argv)) return err(r, n, "cannot run nmcli%s", "");
        /* shortcut: networks that went via this one keep autoconnect off; fine while via networks are rare */
        via_set(l, c->arg1, "");
        for (int i = l->n_vias - 1; i >= 0; i--)
            if (!strcmp(l->vias[i][1], c->arg1)) via_set(l, l->vias[i][0], "");
        via_save(l);
        return snprintf(r, n, "OK"), 0;
    }
    /* via: NetworkManager must not join the target by itself and skip the via */
    if (c->arg2[0] && (!net_by_ssid(l, c->arg2) || !strcmp(c->arg2, c->arg1)))
        return err(r, n, "via: another saved network%s", "");
    char *argv[] = {"nmcli", "connection", "modify", "uuid", w->uuid, "connection.autoconnect", c->arg2[0] ? "no" : "yes", NULL};
    via_set(l, c->arg1, c->arg2);
    if (via_save(l)) {
        via_load(l);
        return err(r, n, "cannot save the via file%s", "");
    }
    snprintf(w->via, sizeof w->via, "%.32s", c->arg2);
    snprintf(l->act_what, sizeof l->act_what, "change %.32s", c->arg1);
    job_start(l, J_ACT, argv);
    return snprintf(r, n, "OK"), 0;
}

static int scan_reply(lk_t *l, char *r, size_t n)
{
    static char *const argv[] = {"nmcli", "device", "wifi", "rescan", "ifname", (char *)WLAN, NULL};
    if ((!l->rescan_at || l->now - l->rescan_at >= RESCAN_S) && !nm_busy(l)) {
        l->rescan_at = l->now;
        job_start(l, J_RESCAN, argv);
    }
    snprintf(r, n, "OK");
    for (int k = 0; k < l->n_scan; k++) {
        if (net_by_ssid(l, l->scan[k].ssid)) continue;
        put_w(r, n, l->scan[k].ssid);
        put_i(r, n, l->scan[k].signal);
        put_i(r, n, l->scan[k].secure);
    }
    return 0;
}

static int ts_reply(lk_t *l, char *r, size_t n)
{
    const lk_ts_t *t = &l->ts;
    /* Running but not online: "Reachable" when a peer answers (the login server is blocked, Tailscale works) */
    const char *st = !t->state[0] ? "NoState" : !strcmp(t->state, "Running") && !t->online ? ts_blocked(l) ? "Reachable" : "Starting" : t->state;
    snprintf(r, n, "OK");
    put_w(r, n, st);
    put_w(r, n, t->addr);
    put_w(r, n, t->tailnet);
    put_w(r, n, t->url);
    put_w(r, n, l->ts_err);
    for (int i = 0; i < t->n_peer; i++) {
        put_w(r, n, t->peer[i].name);
        put_i(r, n, t->peer[i].online);
        put_w(r, n, t->peer[i].addr);
    }
    return 0;
}

/* ---------------- ports ---------------- */

static int rdv(char *out, size_t n, const char *fmt, va_list ap)
{
    char p[512];
    int l = snprintf(p, sizeof p, "%s", lk_sys_root);
    vsnprintf(p + l, sizeof p - (size_t)l, fmt, ap);
    out[0] = 0;
    int fd = open(p, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) return -1;
    ssize_t r = read(fd, out, n - 1);
    close(fd);
    if (r < 0) return -1;
    out[r] = 0;
    while (r > 0 && (out[r - 1] == '\n' || out[r - 1] == ' ')) out[--r] = 0;
    return 0;
}

static int rd(char *out, size_t n, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int r = rdv(out, n, fmt, ap);
    va_end(ap);
    return r;
}

static long rdl(const char *fmt, ...)   /* a number, -1 unreadable */
{
    char b[32];
    va_list ap;
    va_start(ap, fmt);
    int r = rdv(b, sizeof b, fmt, ap);
    va_end(ap);
    return r || !b[0] ? -1 : atol(b);
}

static void sum(jb_port_t *p, int st, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    p->st = st;
    vsnprintf(p->sum, sizeof p->sum, fmt, ap);
    va_end(ap);
}

static void det(jb_port_t *p, const char *fmt, ...)
{
    va_list ap;
    if (p->n_det >= PORT_LINES) return;
    va_start(ap, fmt);
    vsnprintf(p->det[p->n_det++], sizeof p->det[0], fmt, ap);
    va_end(ap);
}

/* the basename of the first match of root + pattern ("" none); link: of where that symlink points */
static void first_match(const char *pat, int link, char *out, size_t n)
{
    char p[512], t[512];
    glob_t g;
    out[0] = 0;
    snprintf(p, sizeof p, "%s%s", lk_sys_root, pat);
    if (glob(p, 0, NULL, &g)) return;
    ssize_t k = link ? readlink(g.gl_pathv[0], t, sizeof t - 1) : -1;
    const char *s = g.gl_pathv[0];
    if (k > 0) t[k] = 0, s = t;
    snprintf(out, n, "%.*s", (int)n - 1, strrchr(s, '/') ? strrchr(s, '/') + 1 : s);
    globfree(&g);
}

/* CALIBRATE ON THE DEVICE: GL852G hub port -> connector. From docs/HARDWARE.md (host mode: 1 Ethernet, 2 USB-A,
 * 3 USB-C, 4 Cap pins 1/3); only port 1 (the SR9900A) is verified on cp0. Plug a USB stick into each connector, run
 * `ls /sys/bus/usb/devices/` and fix this table; which USB-C is "1" is unverified too. */
#define USB_HUB "1-1"
static const struct { const char *path, *label; int port, hubport; } usb_map[] = {
    {"1-1.1", "Ethernet", PORT_ETH, 1}, {"1-1.2", "USB-A", PORT_USBA, 2}, {"1-1.3", "USB-C 1", PORT_USBC1, 3},
    {"1-1.4", "Cap", PORT_CAP, 4}};
#define N_USB (int)(sizeof usb_map / sizeof *usb_map)
#define USBDEV "/sys/bus/usb/devices/"

/* the USB device on hub path (e.g. "1-1.2"): 0 none, else its lines added, what it is in what */
static int usb_dev(jb_port_t *p, const char *path, char *what, size_t wn)
{
    char v[8], pid[8], prod[40], man[40], spd[16], drv[32], node[24], pat[96];
    if (rd(v, sizeof v, USBDEV "%s/idVendor", path)) return 0;
    rd(pid, sizeof pid, USBDEV "%s/idProduct", path);
    if (rd(prod, sizeof prod, USBDEV "%s/product", path) || !prod[0]) snprintf(prod, sizeof prod, "%s:%s", v, pid);
    rd(man, sizeof man, USBDEV "%s/manufacturer", path);
    rd(spd, sizeof spd, USBDEV "%s/speed", path);
    snprintf(pat, sizeof pat, USBDEV "%s:1.*/driver", path);
    first_match(pat, 1, drv, sizeof drv);
    static const char *const nodes[] = {"%s:1.*/ttyUSB*", "%s:1.*/tty/tty*", "%s:1.*/host*/target*/*/block/*", "%s:1.*/net/*"};
    node[0] = 0;
    for (int i = 0; i < 4 && !node[0]; i++) {   /* a tty, a disk, else a network interface */
        char full[120], nm[16];
        snprintf(pat, sizeof pat, USBDEV "%s", nodes[i]);
        snprintf(full, sizeof full, pat, path);
        first_match(full, 0, nm, sizeof nm);
        if (nm[0]) snprintf(node, sizeof node, "%s%s", i < 3 ? "/dev/" : "", nm);
    }
    long ports = rdl(USBDEV "%s/maxchild", path);
    det(p, "Device   %s", prod);
    if (man[0]) det(p, "ID       %s:%s (%s)", v, pid, man);
    else det(p, "ID       %s:%s", v, pid);
    if (drv[0]) det(p, "Driver   %s", drv);
    if (spd[0]) det(p, "Speed    %s Mb/s", spd);
    if (node[0]) det(p, "Node     %s", node);
    if (ports > 0) det(p, "Hub      %ld ports", ports);
    if (node[0]) snprintf(what, wn, "%.24s -> %s", prod, node + (strncmp(node, "/dev/", 5) ? 0 : 5));
    else snprintf(what, wn, "%s", prod);
    return 1;
}

static const char *onoff(long v) { return v == 1 ? "on" : v == 0 ? "off" : "?"; }

void lk_ports_read(jb_port_t p[PORT_COUNT], const char *i2c, int jack)
{
    char b[64], c[64];
    memset(p, 0, sizeof *p * PORT_COUNT);
    for (int i = 0; i < PORT_COUNT; i++) p[i].st = -1;
    int hub = !rd(b, sizeof b, USBDEV USB_HUB "/idVendor");
    long g_mode = rdl("/sys/class/leds/grove_fun/brightness"), g_5v = rdl("/sys/class/leds/grove_5v_out/brightness");
    long cap_5v = rdl("/sys/class/leds/ext_5v_out/brightness"), cap_usb = rdl("/sys/class/leds/ext_usb_gpio_fun/brightness");

    /* power first: USB-C 2 shows the input */
    char ue[2048], status[24] = "";
    long cap = -1, uv = 0, ua = 0, temp = -10000;
    if (!rd(ue, sizeof ue, POWER_BATTERY "/uevent")) {
        LINES(q, ue) {
            sscanf(q, "POWER_SUPPLY_STATUS=%23[^\n]", status);
            sscanf(q, "POWER_SUPPLY_CAPACITY=%ld", &cap);
            sscanf(q, "POWER_SUPPLY_VOLTAGE_NOW=%ld", &uv);
            sscanf(q, "POWER_SUPPLY_CURRENT_NOW=%ld", &ua);
            sscanf(q, "POWER_SUPPLY_TEMP=%ld", &temp);
        }
    }
    int input = !strcmp(status, "Charging") || !strcmp(status, "Full") || ua > 0;
    if (cap >= 0) {
        jb_port_t *w = &p[PORT_POWER];
        snprintf(b, sizeof b, "%s", status);
        for (char *s = b; *s; s++) *s = (char)(*s | 0x20);
        if (input) sum(w, LS_UP, "in, %s %ld%%", b, cap);
        else sum(w, cap < 15 ? LS_FAULT : LS_UP, "battery %ld%%, %.2f V", cap, uv / 1e6);
        det(w, "Input    %s", input ? "yes (USB-C 2 or Cap)" : "none, on battery");
        det(w, "Battery  %ld%%  %.2f V  %+ld mA", cap, uv / 1e6, ua / 1000);
        det(w, "Gauge    BQ27220, %s", status);
        if (temp > -10000) det(w, "Temp     %.1f C", temp / 10.0);
        det(w, "Cap 5V   %s   Grove 5V %s", onoff(cap_5v), onoff(g_5v));
        det(w, "Budget   USB+Grove+Cap < 3 W");
    }

    /* Ethernet: the SR9900A on hub port 1 */
    jb_port_t *e = &p[PORT_ETH];
    long carrier = rdl("/sys/class/net/eth0/carrier");
    if (rd(b, sizeof b, "/sys/class/net/eth0/address")) {
        if (hub) sum(e, LS_FAULT, "adapter not found");
        else sum(e, LS_OFF, "off (USB device mode)");
    } else {
        char ipb[24] = "";
        rd(c, sizeof c, "/sys/class/net/eth0/duplex");
        long sp = carrier == 1 ? rdl("/sys/class/net/eth0/speed") : -1;
        if (!lk_sys_root[0]) {   /* the real interface (tests have no such device) */
            ip_info_t ip;
            net_ip_read("eth0", &ip);
            snprintf(ipb, sizeof ipb, "%.23s", ip.addr);
        }
        char *slash = strchr(ipb, '/');
        if (carrier != 1) sum(e, LS_OFF, "no cable");
        else sum(e, LS_UP, "%ldM %s%s%.*s", sp, c, ipb[0] ? ", " : "", slash ? (int)(slash - ipb) : 15, ipb);
        char prod[40], v[8], pid[8];
        if (!rd(prod, sizeof prod, USBDEV "1-1.1/product") && !rd(v, sizeof v, USBDEV "1-1.1/idVendor") &&
            !rd(pid, sizeof pid, USBDEV "1-1.1/idProduct"))
            det(e, "Chip     %.20s %s:%s", prod, v, pid);
        det(e, "Hub port 1 (internal)");
        if (carrier == 1) det(e, "Link     %ld Mb/s %s duplex", sp, c);
        else det(e, "Link     no cable");
        if (ipb[0]) det(e, "eth0     %s", ipb);
        det(e, "MAC      %s", b);
    }

    /* the hub's outside ports */
    for (int i = 1; i < N_USB; i++) {
        jb_port_t *u = &p[usb_map[i].port];
        char what[48];
        if (!hub && usb_map[i].port == PORT_CAP) continue;   /* the Cap still has 5V OUT: below */
        if (!hub) {
            sum(u, LS_OFF, "off (USB device mode)");
            det(u, "The hub is off in USB device mode");
        } else if (usb_dev(u, usb_map[i].path, what, sizeof what)) {
            det(u, "Hub port %d", usb_map[i].hubport);
            if (usb_map[i].port != PORT_CAP) sum(u, LS_UP, "%s", what);
            else snprintf(u->sum, sizeof u->sum, "%s", what);   /* the Cap's row is written below */
        } else if (usb_map[i].port != PORT_CAP) {
            sum(u, LS_OFF, usb_map[i].port == PORT_USBC1 ? "host, empty" : "empty");
            det(u, "Device   none");
            det(u, "Hub port %d", usb_map[i].hubport);
        }
    }
    jb_port_t *c2 = &p[PORT_USBC2];
    if (!hub) sum(c2, LS_UP, "USB gadget (device mode)");
    else if (input) sum(c2, LS_UP, "power in%s", !strcmp(status, "Charging") ? ", charging" : "");
    else sum(c2, LS_OFF, "empty");
    det(c2, "Power    %s", input ? "in" : "none seen");
    det(c2, "Data     %s", hub ? "none (host mode: the hub is on)" : "USB gadget (ADB)");
    det(c2, "Charging is through this port");

    /* Cap: 5V OUT, pins 1/3 as USB on hub port 4, and what jbweb's Detect last found on its SPI chip selects */
    jb_port_t *k = &p[PORT_CAP];
    if (cap_5v >= 0) {
        int dev = k->n_det > 0;
        char what[48], cf[512], name[40] = "", ce1[32] = "", ce2[32] = "";
        long when = 0;
        if (!rd(cf, sizeof cf, CAP_FILE)) {
            LINES(q, cf) {
                sscanf(q, "name=%39[^\n]", name);
                sscanf(q, "time=%ld", &when);
                sscanf(q, "ce1=%31[^\n]", ce1);
                sscanf(q, "ce2=%31[^\n]", ce2);
            }
        }
        int named = name[0] && strcmp(name, "none detected");
        snprintf(what, sizeof what, "%s", k->sum);
        memmove(k->det[2], k->det[0], sizeof k->det[0] * (PORT_LINES - 2));
        snprintf(k->det[0], sizeof k->det[0], "5V OUT   %s", onoff(cap_5v));
        snprintf(k->det[1], sizeof k->det[1], "Pins 1/3 %s", cap_usb == 1 ? "USB (hub port 4)" : "GPIO (not USB)");
        k->n_det = k->n_det + 2 > PORT_LINES ? PORT_LINES : k->n_det + 2;
        if (name[0]) {
            char t[24] = "?";
            time_t tt = (time_t)when;
            struct tm tm;
            if (when > 0 && localtime_r(&tt, &tm)) strftime(t, sizeof t, "%Y-%m-%d %H:%M", &tm);
            det(k, "Cap      %s", name);
            det(k, "Detected %s", t);
            if (ce1[0]) det(k, "CE1      %s", ce1);
            if (ce2[0]) det(k, "CE2      %s", ce2);
        }
        if (!dev) det(k, "UART     shared with Grove");
        if (named && !dev) sum(k, LS_UP, "%.30s, 5V OUT %s", name, onoff(cap_5v));
        else sum(k, cap_5v == 1 || dev ? LS_UP : LS_OFF, "5V OUT %s%s%s", onoff(cap_5v), dev ? ", " : "", dev ? what : "");
    }

    /* Console: USB serial adapters and the connector they are on */
    jb_port_t *t = &p[PORT_CONSOLE];
    int nt = 0;
    for (int pass = 0; pass < 2; pass++) {
        char pat[512], lnk[512];
        glob_t g;
        snprintf(pat, sizeof pat, "%s/sys/class/tty/%s", lk_sys_root, pass ? "ttyACM*" : "ttyUSB*");
        if (glob(pat, 0, NULL, &g)) continue;
        for (size_t i = 0; i < g.gl_pathc; i++) {
            ssize_t r = readlink(g.gl_pathv[i], lnk, sizeof lnk - 1);
            const char *where = "USB";
            if (r > 0) {
                lnk[r] = 0;
                for (int m = 1; m < N_USB; m++) {
                    char x[16];
                    snprintf(x, sizeof x, "/%s/", usb_map[m].path);
                    if (strstr(lnk, x)) where = usb_map[m].label;
                }
            }
            const char *name = strrchr(g.gl_pathv[i], '/') + 1;
            det(t, "%-8s on %s", name, where);
            if (!nt++) sum(t, LS_UP, "%s on %s", name, where);
        }
        globfree(&g);
    }
    if (nt > 1) snprintf(t->sum + strlen(t->sum), sizeof t->sum - strlen(t->sum), " +%d", nt - 1);
    if (!nt) sum(t, LS_OFF, "no USB serial");
    if (g_mode >= 0) det(t, "ttyAMA0  Grove/Cap UART%s", g_mode == 1 ? " (Grove is I2C)" : "");

    /* Grove: UART or I2C, 5V; the I2C scan only on request */
    jb_port_t *gr = &p[PORT_GROVE];
    if (g_mode >= 0) {
        int i2 = g_mode == 1;
        sum(gr, g_5v == 1 ? LS_UP : LS_OFF, "%s, 5V %s%s%.28s", i2 ? "I2C" : "UART", onoff(g_5v),
            i2 && i2c[0] ? ": " : "", i2 ? i2c : "");
        det(gr, "Mode     %s", i2 ? "I2C (G2 SDA, G3 SCL)" : "UART (ttyAMA0)");
        det(gr, "5V       %s (< 500 mA)", onoff(g_5v));
        if (i2 && i2c[0]) det(gr, "Found    %.34s", i2c);
        if (i2) det(gr, "Enter    scans I2C (read only)");
        else det(gr, "I2C scan: set Grove to I2C first");
        det(gr, "Skipped  0x10 0x32 0x34 0x4F 0x55");
        det(gr, "         0x68 (internal chips)");
    }

    /* HDMI */
    first_match("/sys/class/drm/card*-HDMI-A-*", 0, c, sizeof c);
    if (c[0]) {
        jb_port_t *h = &p[PORT_HDMI];
        char st[24], mode[24];
        rd(st, sizeof st, "/sys/class/drm/%s/status", c);
        rd(mode, sizeof mode, "/sys/class/drm/%s/modes", c);
        mode[strcspn(mode, "\n")] = 0;
        if (!strcmp(st, "connected")) sum(h, LS_UP, "connected, %s", mode);
        else sum(h, LS_OFF, "not connected");
        det(h, "Status   %s", st);
        if (mode[0]) det(h, "Mode     %s", mode);
    }

    /* the headphone jack (the ES8389's ALSA jack control) */
    if (jack >= 0) {
        sum(&p[PORT_AUDIO], jack ? LS_UP : LS_OFF, jack ? "headphones in" : "nothing plugged");
        det(&p[PORT_AUDIO], "Jack     %s", jack ? "in use" : "empty");
    }

    /* camera: the sensor's V4L2 subdevice name; the camera itself is never opened (jbweb may be streaming) */
    first_match("/sys/class/video4linux/v4l-subdev*", 0, c, sizeof c);
    if (c[0] && !rd(b, sizeof b, "/sys/class/video4linux/%s/name", c) && b[0]) {
        b[strcspn(b, " ")] = 0;
        for (char *s = b; *s; s++) *s = (char)(*s >= 'a' && *s <= 'z' ? *s - 32 : *s);
        sum(&p[PORT_CAM], LS_UP, "%s detected", b);
        det(&p[PORT_CAM], "Sensor   %s", b);
        det(&p[PORT_CAM], "Bus      CSI");
    }

    /* SD card */
    long sectors = rdl("/sys/block/mmcblk0/size");
    struct statvfs vs;
    if (sectors > 0) {
        double gb = sectors * 512.0 / 1e9, fr = -1;
        if (!statvfs(lk_sys_root[0] ? lk_sys_root : "/", &vs)) fr = (double)vs.f_bavail * vs.f_frsize / 1e9;
        sum(&p[PORT_SD], LS_UP, "%.1f GB, %.1f GB free", gb, fr);
        det(&p[PORT_SD], "Card     %.1f GB (mmcblk0)", gb);
        det(&p[PORT_SD], "Root     %.1f GB free", fr);
    }
}

int lk_i2c_skip(int a)
{
    /* the internal chips on I2C1: ES8389, RX8130, TCA8418, M5IOE1, BQ27220, BMI270; and the reserved ranges */
    return a < 0x08 || a > 0x77 || a == 0x10 || a == 0x32 || a == 0x34 || a == 0x4f || a == 0x55 || a == 0x68;
}

static void ports_refresh(lk_t *l)
{
    static char *const jack[] = {"amixer", "-c", "ES8389Audio", "cget", "iface=CARD,name=Headphones Jack", NULL};
    if (!l->jack_at || l->now - l->jack_at >= 10) {
        l->jack_at = l->now;
        job_start(l, J_JACK, jack);
    }
    if (l->port_at && l->now - l->port_at < 2) return;
    l->port_at = l->now;
    lk_ports_read(l->port, l->i2c, l->jack);
}

/* wlan0's operstate and carrier are plain file reads: when they change, ask NetworkManager again at once */
static void net_watch(lk_t *l)
{
    char s[24] = "", c[8] = "", k[40];
    if (l->now - l->sys_at < 1) return;
    l->sys_at = l->now;
    rd(s, sizeof s, "/sys/class/net/%s/operstate", WLAN);
    rd(c, sizeof c, "/sys/class/net/%s/carrier", WLAN);
    snprintf(k, sizeof k, "%s/%s", s, c);
    if (l->sys_key[0] && strcmp(k, l->sys_key) && l->now - l->w_at >= 2) wifi_refresh(l);
    strcpy(l->sys_key, k);
}

/* the interval polls: only for what was asked, and slower when nobody is looking */
static void schedule(lk_t *l)
{
    if (l->w_asked) {
        net_watch(l);
        int shown = l->now - l->w_ask < SHOWN_S;
        if (l->w_at && l->now - l->w_at >= (shown ? W_SHOWN : W_IDLE)) wifi_refresh(l);
    }
    if (l->ts_asked && l->ts_at && l->now - l->ts_at >= (l->now - l->ts_ask < SHOWN_S ? TS_SHOWN : TS_IDLE))
        ts_refresh(l);
    ts_ping(l);
}

/* ---------------- open, tick, commands ---------------- */

lk_t *lk_open(const char *var_dir, lk_run_t run, int dry)
{
    lk_t *l = calloc(1, sizeof *l);
    if (!l) return NULL;
    for (int k = 0; k < J_N; k++) {
        l->job[k].fd = -1;
        if (!(l->job[k].out = malloc(jdef[k].cap))) { lk_close(l); return NULL; }
    }
    l->run = run;
    l->dry = dry;
    l->wait = 45;
    l->jack = -1;
    l->join_res = -1;
    l->w_dirty = 1;
    snprintf(l->via_path, sizeof l->via_path, "%s/wifi-via", var_dir);
    via_load(l);
    return l;
}

void lk_close(lk_t *l)
{
    if (!l) return;
    for (int k = 0; k < J_N; k++) {
        if (l->job[k].state == JS_RUN) job_kill(&l->job[k]);
        free(l->job[k].out);
    }
    free(l);
}

void lk_set_via_wait(lk_t *l, int secs) { l->wait = secs; }

void lk_tick(lk_t *l, double now)
{
    job_t *j = l->job;
    l->now = now;
    if (job_poll(l, J_DEV)) {
        char was[sizeof l->w_con];
        memcpy(was, l->w_con, sizeof was);
        l->w_state = j[J_DEV].code ? LK_W_OFF : lk_nm_device(j[J_DEV].out, WLAN, l->w_con, sizeof l->w_con);
        on_dev(l, was);
    }
    if (l->w_state == LK_W_UP) l->w_failed = 0;
    if (job_poll(l, J_CONS)) on_cons(l);
    if (job_poll(l, J_DETAIL)) on_detail(l);
    if (job_poll(l, J_LIST)) {
        l->n_scan = j[J_LIST].code ? 0 : lk_nm_scan(j[J_LIST].out, l->scan, SCANS);
        merge_signal(l);
    }
    if (job_poll(l, J_RESCAN)) wifi_refresh(l);   /* list again */
    if (job_poll(l, J_ACT)) {
        char e[80];
        last_line(j[J_ACT].out, e, sizeof e);
        if (j[J_ACT].code) snprintf(l->note, sizeof l->note, "Could not %.30s: %.36s", l->act_what, e[0] ? e : "nmcli failed");
        l->w_dirty = 1;
        wifi_refresh(l);
    }
    if (job_poll(l, J_JOIN)) {
        l->join_res = !j[J_JOIN].code;
        l->w_failed = !l->join_res;
        l->join_done = now;
        l->reach_at = 0;
        l->w_dirty = 1;
        wifi_refresh(l);
    }
    if (job_poll(l, J_TS)) {
        if (lk_ts_parse(j[J_TS].out, &l->ts)) {   /* tailscaled down: its message */
            strcpy(l->ts.state, "failed");
            last_line(j[J_TS].out, l->ts_err, sizeof l->ts_err);
        } else {
            l->ts_sample = now;
            if (!busy(l, J_TSACT) && !strcmp(l->ts.state, "Running")) l->ts_err[0] = 0;
        }
    }
    if (job_poll(l, J_PING) && !j[J_PING].code && strstr(j[J_PING].out, "pong")) l->reach_at = now;
    if (job_poll(l, J_TSACT)) {
        if (j[J_TSACT].code == -1) snprintf(l->ts_err, sizeof l->ts_err, "login not finished: Enter tries again");
        else if (j[J_TSACT].code) last_line(j[J_TSACT].out, l->ts_err, sizeof l->ts_err);
        ts_refresh(l);
    }
    if (job_poll(l, J_I2C)) {
        char e[64];
        last_line(j[J_I2C].out, e, sizeof e);
        snprintf(l->i2c, sizeof l->i2c, "%s", j[J_I2C].code ? "scan failed" : e[0] ? e : "nothing answered");
        l->port_at = 0;
    }
    if (job_poll(l, J_JACK)) {
        const char *v = j[J_JACK].code ? NULL : strstr(j[J_JACK].out, "values=");
        int was = l->jack;
        l->jack = !v ? -1 : !strncmp(v + 7, "on", 2);
        if (was != l->jack) l->port_at = 0;
    }
    chain_tick(l);
    wifi_pump(l);
    schedule(l);
}

int lk_command(lk_t *l, const ctl_cmd_t *c, char *r, size_t n)
{
    switch (c->verb) {
    case CTL_WIFI:
        l->w_asked = 1, l->w_ask = l->now;
        if (!l->w_at) wifi_refresh(l);
        return wifi_reply(l, r, n);
    case CTL_WIFI_SCAN:
        l->w_asked = 1, l->w_ask = l->now;
        if (!l->w_at) wifi_refresh(l);
        return scan_reply(l, r, n);
    case CTL_WIFI_CONNECT:
    case CTL_WIFI_ADD:
    case CTL_WIFI_FORGET:
    case CTL_WIFI_VIA:
        return wifi_cmd(l, c, r, n);
    case CTL_TS:
        l->ts_asked = 1, l->ts_ask = l->now;
        if (!l->ts_at) ts_refresh(l);
        return ts_reply(l, r, n);
    case CTL_TS_UP:
    case CTL_TS_DOWN: {
        char *argv[] = {"tailscale", c->verb == CTL_TS_UP ? "up" : "down", NULL};
        if (busy(l, J_TSACT)) return err(r, n, "busy: wait%s", "");
        l->ts_err[0] = 0;
        if (job_start(l, J_TSACT, argv)) return err(r, n, "cannot run tailscale%s", "");
        return snprintf(r, n, "OK"), 0;
    }
    case CTL_PORTS:
        ports_refresh(l);
        snprintf(r, n, "OK");
        for (int i = 0; i < PORT_COUNT; i++) {
            if (l->port[i].st < 0) continue;
            put_w(r, n, jb_port_names[i]);
            put_i(r, n, l->port[i].st);
            put_w(r, n, l->port[i].sum);
        }
        return 0;
    case CTL_PORT: {
        const jb_port_t *p = &l->port[jb_port_find(c->arg1)];
        ports_refresh(l);
        snprintf(r, n, "OK");
        for (int i = 0; i < p->n_det; i++) put_w(r, n, p->det[i]);
        return 0;
    }
    case CTL_GROVE_SCAN: {
        static char *const argv[] = {"@i2c", "1", NULL};
        if (rdl("/sys/class/leds/grove_fun/brightness") != 1) return err(r, n, "Grove is in UART mode: set it to I2C mode first%s", "");
        if (busy(l, J_I2C)) return err(r, n, "busy: wait%s", "");
        if (job_start(l, J_I2C, argv)) return err(r, n, "cannot scan%s", "");
        snprintf(l->i2c, sizeof l->i2c, "scanning...");
        l->port_at = 0;
        return snprintf(r, n, "OK"), 0;
    }
    default:
        return err(r, n, "unknown command%s", "");
    }
}
