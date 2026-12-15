/* The CYD pages the CYD Screen app and JumpBox's CYD tab both show (views.h). Moved from the CYD app's main.c. */
#define _DEFAULT_SOURCE
#include "views.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "appsock.h"
#include "ui/gfx.h"

#define C_BG RGB(10, 12, 16)
#define C_PANEL RGB(26, 30, 38)
#define C_LINE RGB(48, 54, 66)
#define C_TEXT RGB(232, 234, 238)
#define C_DIM RGB(138, 146, 158)
#define C_ACCENT RGB(0, 174, 239)
#define C_GREEN RGB(46, 204, 113)
#define C_AMBER RGB(243, 166, 40)
#define C_YELLOW RGB(255, 214, 0)

#define NOT_RUNNING "CYD service not running"
#define POLL_MS 250
#define SCREENS_ASK_MS 4000 /* a close waits for the app to quit (up to 3 s) */
#define CONFIRM_MS 3000
#define VIDEO_ASK_MS 8000 /* the service answers a play once the picture is set up */
#define FW_ASK_MS 20000   /* the service answers a firmware update once it has the link (Grove + Wi-Fi: up to 15 s) */
#define LINK_MAX 400
#define SCR_MAX 40 /* apps the Screens page lists */
#define MAXROWS 32 /* Settings: one per setting (SET_MAX) */
#define SET_MAX 32

enum { ROW_SERVICE, ROW_LINK, ROW_FIRMWARE };                                       /* Status */
enum { ROW_V_SOURCE = 10, ROW_V_FILE, ROW_V_LINK, ROW_V_SOUND, ROW_V_PICTURE, ROW_V_QUALITY, /* Video */
       ROW_V_PLAY, ROW_V_PAUSE, ROW_V_MUTE, ROW_V_VOLUME };                         /* Play: or Stop while playing */
enum { ROW_S_APPS = 20, ROW_S_CP0, ROW_S_CYD, ROW_S_KEYS, ROW_S_MOVE, ROW_S_CLOSE_CP0, /* Screens */
       ROW_S_CLOSE_CYD, ROW_S_CLOSE_BOTH, ROW_S_OPEN };

/* Picture: the settings both apps change here (through the service, which saves them) */
static const struct {
    const char *key, *label, *vals[6], *names[6];
} PIC[2] = {
    {"mode", "Mode", {"mirror", "extend", "swap", "apps", "off"}, {"Mirror", "Extend", "Swap", "Apps", "Off"}},
    {"fill", "Picture", {"off", "on", "zoom", "full"}, {"1:1", "Fill screen", "Zoom", "Full screen"}},
};

/* Settings: the schema's groups in the order jbweb's CYD page shows them (cydscreen.py GROUPS); others after */
static const char *const GROUPS[] = {"Connection", "Picture", "Display", "Touch", "Power"};
#define NGROUPS (int)(sizeof GROUPS / sizeof GROUPS[0])

static const int VQ[] = {30, 40, 50, 60, 70, 80, 90, 95};
#define NVQ (int)(sizeof VQ / sizeof VQ[0])

struct cyd_views {
    int page, sel[CYD_V_PAGES];
    double at;   /* the last poll */
    int polled;  /* ... was there one (0: poll at the next tick) */
    int running; /* the service answered the last poll */
    char why[64];
    char msg[64];
    long msg_until;
    int edit; /* typing the video link */
    int row_h; /* the host's row height (touch), 0: the views' own */
    char text[LINK_MAX + 8];
    /* the service's status */
    int linked;
    char version[24], link[64], mode[16], fw_state[16], fw_msg[48], video_why[96];
    int fw_pct;
    /* its firmware reply: answered, can_update */
    int fwr_ok, fwr_can;
    char fwr_why[64], fwr_fw[24], fwr_bundled[24];
    /* its settings: mode, fill */
    int pic_ok;
    char pic[2][16];
    /* Video: the choices, the lists the service gave, and its last video-state */
    int vsrc, vfile, vsink, vfull, vfull_changed, vq; /* source 0 pattern 1 file 2 link; file and sink indexes; picture; VQ index */
    int nvf, nvs, vloaded;
    /* shortcut: names up to 127 (files) / 200 (sinks, the service's limit) chars; a longer one is skipped, never cut.
       The lists come in one 4096-byte reply: past that the list stays empty. Upgrade: a bigger reply buffer (appsock). */
    char vfiles[16][128], vsinks[8][201], vdef[201], vlink[LINK_MAX + 1];
    char vstate[16], vmsg[96], verr[64];
    int vpaused, vmuted, vvol, vsound;
    double vpos, vlen; /* seconds; vlen < 0: unknown */
    long verr_until;
    /* Screens: the service's `screens` reply */
    int scr_ok, scr_apps, scr_kb_cyd, scr_frozen, nscr, scr_pick; /* answered; Apps mode; keyboard on the CYD; apps listed; chosen */
    char scr_top[48], scr_cp0[48], scr_err[64], prev_mode[16];
    char scr_list[SCR_MAX][2][64]; /* id, name */
    int scr_confirm;               /* the row waiting for a second press ... */
    long scr_confirm_until;        /* ... until here */
    /* Settings: on (the host's choice); the service's `settings` reply as rows */
    int set_on, nset;
    struct setting {
        char key[24], label[48], group[16], val[40];
        int nch; /* 0: not a choice (shown, not changed here) */
        char vals[8][24], names[8][24];
    } set[SET_MAX];
};

void (*cyd_views_redraw)(void);

static long now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000;
}

static void redraw(void) {
    if (cyd_views_redraw)
        cyd_views_redraw();
}

static void toast(cyd_views_t *v, const char *msg, long ms) {
    snprintf(v->msg, sizeof v->msg, "%.*s", (int)sizeof v->msg - 1, msg);
    v->msg_until = now_ms() + ms;
}

/* ---- the service's replies: one line of JSON, as json.dumps writes it ("key": value) ---- */
const char *cv_json_at(const char *line, const char *key) {
    char k[48];
    snprintf(k, sizeof k, "\"%s\": ", key);
    const char *p = strstr(line, k);
    return p ? p + strlen(k) : NULL;
}

void cv_json_str(const char *line, const char *key, char *out, size_t n) {
    const char *p = cv_json_at(line, key);
    size_t o = 0;
    if (p && *p == '"')
        for (p++; *p && *p != '"' && o + 1 < n; p++) {
            if (*p == '\\' && p[1]) {
                p++;
                if (*p == 'u') { /* not ASCII: one ? for it */
                    for (int i = 0; i < 4 && p[1]; i++)
                        p++;
                    out[o++] = '?';
                    continue;
                }
            }
            out[o++] = *p;
        }
    out[o] = 0;
}

int cv_json_true(const char *reply) {
    const char *o = cv_json_at(reply, "ok");
    return o && !strncmp(o, "true", 4);
}

/* The strings of a JSON array under key, unescaped like json_str: each into out[i * w], up to max; their count. */
static int json_list(const char *line, const char *key, char *out, size_t w, int max) {
    const char *p = cv_json_at(line, key);
    int n = 0;
    if (!p || *p != '[')
        return 0;
    for (p++; n < max && *p && *p != ']'; p++) {
        if (*p != '"')
            continue;
        char *o = out + (size_t)n * w;
        size_t k = 0;
        int cut = 0;
        for (p++; *p && *p != '"'; p++) {
            if (*p == '\\' && p[1])
                p++;
            if (k + 1 < w)
                o[k++] = *p;
            else
                cut = 1;
        }
        o[k] = 0;
        if (!cut) /* a name that doesn't fit would play as a wrong one: skip it */
            n++;
        if (!*p)
            break;
    }
    return n;
}

/* s as the inside of a JSON string: it is typed by the user (a link), so quotes, backslashes and control characters. */
static void json_esc(char *out, size_t n, const char *s) {
    size_t o = 0;
    for (; *s && o + 7 < n; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\')
            out[o++] = '\\', out[o++] = (char)c;
        else if (c < 0x20)
            o += (size_t)snprintf(out + o, 7, "\\u%04x", c);
        else
            out[o++] = (char)c;
    }
    out[o] = 0;
}

/* A failed or refused socket call as the message: "<what>: <service's reason>" */
static void ask_failed(cyd_views_t *v, const char *what, const char *reply, int sock_err) {
    char why[64] = "";
    if (sock_err)
        snprintf(why, sizeof why, "%.60s", reply);
    else
        cv_json_str(reply, "err", why, sizeof why);
    snprintf(v->msg, sizeof v->msg, "%.12s: %.49s", what, why[0] ? why : "refused"); /* fits msg */
    v->msg_until = now_ms() + 6000;
}

/* ---- drawing helpers ---- */
/* The service's text for the screen: ASCII only (the font has no more), cut with "..." to px pixels. */
void cv_fit(char *out, size_t n, const char *s, int px) {
    size_t o = 0, max = (size_t)(px / gfx_font_w(FONT_SMALL));
    for (; *s && o + 4 < n; s++) {
        if (!((unsigned char)*s & 0x80))
            out[o++] = *s;
        else if (!strncmp(s, "\xe2\x80\xa6", 3)) { /* the ellipsis the service writes */
            out[o++] = '.', out[o++] = '.', out[o++] = '.';
            s += 2;
        } else if (((unsigned char)*s & 0xc0) != 0x80) /* the first byte of any other character */
            out[o++] = '?';
    }
    out[o] = 0;
    if (o > max && max > 3)
        strcpy(out + max - 3, "...");
}

void cv_draw_row(int x, int y, int w, const char *label, const char *value, uint16_t vc, int selected) {
    int fh = gfx_font_h(FONT_SMALL);
    if (selected) {
        gfx_rect(x + 4, y - 2, w - 8, fh + 4, C_PANEL);
        gfx_rect(x + 4, y - 2, 3, fh + 4, C_ACCENT);
    }
    int room = w - 24 - (int)strlen(value) * gfx_font_w(FONT_SMALL) - 8; /* a long label may use a short value's room */
    char left[128], right[256];
    cv_fit(left, sizeof left, label, room > 84 ? room : 84);
    cv_fit(right, sizeof right, value, w - 32 - (int)strlen(left) * gfx_font_w(FONT_SMALL));
    gfx_text(FONT_SMALL, x + 12, y, left, selected ? C_TEXT : C_DIM, w - 24);
    gfx_text_r(FONT_SMALL, x + w - 12, y, right, vc);
}

/* ---- polls ---- */
static void status_parse(cyd_views_t *v, const char *r) {
    char st[16];
    const char *p;
    cv_json_str(r, "state", st, sizeof st);
    v->linked = !strcmp(st, "linked");
    cv_json_str(r, "version", v->version, sizeof v->version);
    cv_json_str(r, "mode", v->mode, sizeof v->mode);
    v->link[0] = v->fw_state[0] = v->fw_msg[0] = v->video_why[0] = 0;
    if ((p = cv_json_at(r, "connected")))
        cv_json_str(p, "text", v->link, sizeof v->link);
    if ((p = strstr(r, "\"firmware\": {"))) { /* the update's progress; not the top-level fw / fw_bundled */
        cv_json_str(p, "state", v->fw_state, sizeof v->fw_state);
        cv_json_str(p, "msg", v->fw_msg, sizeof v->fw_msg);
        v->fw_pct = (p = cv_json_at(p, "pct")) ? atoi(p) : 0;
    }
    /* why Play is not possible now (caps.video), or "" */
    if ((p = strstr(r, "\"caps\": {")) && (p = cv_json_at(p, "video")) && (r = cv_json_at(p, "ok")) && strncmp(r, "true", 4))
        cv_json_str(p, "why", v->video_why, sizeof v->video_why);
}

/* Status: the service's own word on the firmware (can_update, why, what is on the CYD and in the package) */
static void fw_info(cyd_views_t *v) {
    char r[1024];
    v->fwr_ok = !appsock_ask("{\"cmd\":\"firmware\"}", r, sizeof r, POLL_MS) && cv_json_true(r);
    if (!v->fwr_ok)
        return;
    const char *c = cv_json_at(r, "can_update");
    v->fwr_can = c && !strncmp(c, "true", 4);
    cv_json_str(r, "why", v->fwr_why, sizeof v->fwr_why);
    cv_json_str(r, "fw", v->fwr_fw, sizeof v->fwr_fw);
    cv_json_str(r, "fw_bundled", v->fwr_bundled, sizeof v->fwr_bundled);
}

static void pic_parse(cyd_views_t *v, const char *r) {
    const char *p = strstr(r, "\"values\": {");
    v->pic_ok = p != NULL;
    for (int i = 0; p && i < 2; i++)
        cv_json_str(p, PIC[i].key, v->pic[i], sizeof v->pic[i]);
}

static void pic_poll(cyd_views_t *v) {
    static char r[16384]; /* values, then the schema with its help texts */
    v->pic_ok = 0;
    if (!appsock_ask("{\"cmd\":\"settings\"}", r, sizeof r, POLL_MS) && cv_json_true(r))
        pic_parse(v, r);
}

static int video_playing(const cyd_views_t *v) { return !strcmp(v->vstate, "playing"); }

/* The service's word on the video (once a second while the page is shown), and the lists on the first visit */
static void video_poll(cyd_views_t *v) {
    static char r[4096];
    if (!v->vloaded && !appsock_ask("{\"cmd\":\"videos\"}", r, sizeof r, POLL_MS) && cv_json_true(r)) {
        v->nvf = json_list(r, "files", &v->vfiles[0][0], sizeof v->vfiles[0], 16);
        if (v->vfile >= v->nvf)
            v->vfile = 0;
        if (!appsock_ask("{\"cmd\":\"sinks\"}", r, sizeof r, 1000) && cv_json_true(r)) {
            cv_json_str(r, "default", v->vdef, sizeof v->vdef);
            v->nvs = json_list(r, "sinks", &v->vsinks[0][0], sizeof v->vsinks[0], 8);
            if (v->vsink > v->nvs)
                v->vsink = 0;
            v->vloaded = 1;
        }
    }
    if (!v->running || appsock_ask("{\"cmd\":\"video-state\"}", r, sizeof r, POLL_MS) || !cv_json_true(r)) {
        v->vstate[0] = v->vmsg[0] = 0;
        return;
    }
    const char *p;
    cv_json_str(r, "state", v->vstate, sizeof v->vstate);
    cv_json_str(r, "msg", v->vmsg, sizeof v->vmsg);
    v->vpaused = (p = cv_json_at(r, "paused")) && !strncmp(p, "true", 4);
    v->vmuted = (p = cv_json_at(r, "muted")) && !strncmp(p, "true", 4);
    v->vsound = !(p = cv_json_at(r, "sound")) || strncmp(p, "false", 5);
    v->vvol = (p = cv_json_at(r, "volume")) ? atoi(p) : 100;
    v->vpos = (p = cv_json_at(r, "position_s")) ? atof(p) : 0;
    v->vlen = (p = cv_json_at(r, "length_s")) && *p != 'n' ? atof(p) : -1; /* null: unknown */
}

static void screens_parse(cyd_views_t *v, const char *r) {
    const char *p, *q;
    v->scr_ok = 1;
    v->scr_apps = (q = cv_json_at(r, "apps_mode")) && !strncmp(q, "true", 4);
    char kb[8];
    cv_json_str(r, "keyboard", kb, sizeof kb);
    v->scr_kb_cyd = !strcmp(kb, "cyd");
    v->scr_top[0] = v->scr_cp0[0] = 0;
    if ((p = cv_json_at(r, "top"))) {
        cv_json_str(p, "app", v->scr_top, sizeof v->scr_top);
        v->scr_frozen = (q = cv_json_at(p, "frozen")) && !strncmp(q, "true", 4);
    }
    if ((p = cv_json_at(r, "cp0")))
        cv_json_str(p, "app", v->scr_cp0, sizeof v->scr_cp0);
    cv_json_str(r, "error", v->scr_err, sizeof v->scr_err);
    /* shortcut: SCR_MAX apps of 63 characters, and the whole reply in 8192 bytes (a longer one is an error here); the
       jbweb page has no such limit. Upgrade: a bigger reply buffer (appsock) and a longer list. */
    const char *end = strstr(r, "\"error\": ");
    v->nscr = 0;
    if ((p = cv_json_at(r, "apps")))
        for (const char *nx; v->nscr < SCR_MAX && (nx = cv_json_at(p, "id")) && (!end || nx < end); p = nx) {
            cv_json_str(p, "id", v->scr_list[v->nscr][0], sizeof v->scr_list[0][0]);
            cv_json_str(nx, "name", v->scr_list[v->nscr][1], sizeof v->scr_list[0][1]);
            if (v->scr_list[v->nscr][0][0])
                v->nscr++;
        }
    if (v->scr_pick >= v->nscr)
        v->scr_pick = 0;
}

/* The service's word on the screens (once a second while the page is shown) */
static void screens_poll(cyd_views_t *v) {
    static char r[8192]; /* 40 apps of 63 + 47 characters: about 6 KB */
    v->scr_ok = 0;
    if (appsock_ask("{\"cmd\":\"screens\"}", r, sizeof r, 500) || !cv_json_true(r))
        return;
    screens_parse(v, r);
}

/* past the JSON value at p (a string, or an object / array with strings in it) */
static const char *json_skip(const char *p) {
    int depth = 0;
    do {
        if (*p == '"') {
            for (p++; *p && *p != '"'; p++)
                if (*p == '\\' && p[1])
                    p++;
        } else if (*p == '{' || *p == '[')
            depth++;
        else if (*p == '}' || *p == ']')
            depth--;
        if (*p)
            p++;
    } while (*p && depth > 0);
    return p;
}

static int group_rank(const char *g) {
    for (int i = 0; i < NGROUPS; i++)
        if (!strcmp(g, GROUPS[i]))
            return i;
    return NGROUPS;
}

/* The `settings` reply (values and schema) or a `set` reply (values): the rows, then their values */
static void settings_parse(cyd_views_t *v, const char *r) {
    const char *vals = strstr(r, "\"values\": {"), *p = strstr(r, "\"schema\": {");
    if (!vals)
        return;
    if (p) {
        static char e[4096];
        v->nset = 0;
        for (p += strlen("\"schema\": {"); *p == '"' && v->nset < SET_MAX;) {
            char key[24];
            size_t k = 0;
            for (p++; *p && *p != '"'; p++)
                if (k + 1 < sizeof key)
                    key[k++] = *p;
            key[k] = 0;
            if (*p)
                p++;
            if (strncmp(p, ": ", 2))
                break;
            const char *end = json_skip(p += 2);
            snprintf(e, sizeof e, "%.*s", (int)(end - p), p);
            for (p = end; *p == ',' || *p == ' ';)
                p++;
            /* mode and fill: the Picture page; setup: its own flow; a secret ("set" in its entry) never shows */
            if (!strcmp(key, "mode") || !strcmp(key, "fill") || !strcmp(key, "setup") || cv_json_at(e, "set"))
                continue;
            struct setting *s = &v->set[v->nset++];
            char type[16];
            snprintf(s->key, sizeof s->key, "%s", key);
            cv_json_str(e, "label", s->label, sizeof s->label);
            cv_json_str(e, "group", s->group, sizeof s->group);
            cv_json_str(e, "type", type, sizeof type);
            s->nch = 0;
            if (!strcmp(type, "choice")) {
                int nv = json_list(e, "choices", &s->vals[0][0], sizeof s->vals[0], 8);
                int nn = json_list(e, "names", &s->names[0][0], sizeof s->names[0], 8);
                s->nch = nv == nn ? nv : 0; /* a name too long is skipped: the rest would name the wrong choices */
            }
            if (!s->label[0])
                snprintf(s->label, sizeof s->label, "%s", key);
            for (int i = v->nset - 1; i > 0 && group_rank(v->set[i].group) < group_rank(v->set[i - 1].group); i--) {
                struct setting t = v->set[i]; /* by group; the schema's order within one */
                v->set[i] = v->set[i - 1];
                v->set[i - 1] = t;
            }
        }
    }
    for (int i = 0; i < v->nset; i++)
        if (cv_json_at(vals, v->set[i].key)) /* one the reply leaves out keeps its value */
            cv_json_str(vals, v->set[i].key, v->set[i].val, sizeof v->set[i].val);
}

/* The service's settings (once a second while the page is shown); a read: never "use" (that would wake the CYD) */
static void settings_poll(cyd_views_t *v) {
    static char r[16384]; /* values, then the schema with its help texts */
    if (!appsock_ask("{\"cmd\":\"settings\"}", r, sizeof r, POLL_MS) && cv_json_true(r))
        settings_parse(v, r); /* a failed ask (slow) keeps the last rows: an outage clears them in cyd_views_tick */
}

/* the setting's current choice, -1 none */
static int set_cur(const cyd_views_t *v, int i) {
    for (int c = 0; c < v->set[i].nch; c++)
        if (!strcmp(v->set[i].vals[c], v->set[i].val))
            return c;
    return -1;
}

static void settings_step(cyd_views_t *v, int i, int step) {
    static char r[16384];
    char req[160], m[64];
    int n = v->set[i].nch, cur = set_cur(v, i);
    if (!n)
        return;
    cur = cur < 0 ? 0 : (cur + step + n) % n;
    snprintf(req, sizeof req, "{\"cmd\":\"set\",\"key\":\"%s\",\"value\":\"%s\"}", v->set[i].key, v->set[i].vals[cur]);
    int sock_err = appsock_ask(req, r, sizeof r, 1000);
    if (sock_err || !cv_json_true(r))
        return ask_failed(v, v->set[i].label, r, sock_err);
    settings_parse(v, r);
    snprintf(m, sizeof m, "%.30s: %.30s", v->set[i].label, v->set[i].names[cur]);
    toast(v, m, 1500);
}

void cyd_views_set_settings_page(cyd_views_t *v, int on) { v->set_on = on; }

cyd_views_t *cyd_views_new(void) {
    cyd_views_t *v = calloc(1, sizeof *v);
    if (v)
        v->vq = 2; /* 50, the service's default */
    return v;
}

void cyd_views_tick(cyd_views_t *v, double now) {
    static char r[16384]; /* the status reply: a few KB */
    if (v->polled && now >= v->at && now - v->at < 1.0)
        return;
    v->polled = 1;
    v->at = now;
    int sock_err = appsock_ask("{\"cmd\":\"status\"}", r, sizeof r, POLL_MS);
    v->running = !sock_err && cv_json_true(r);
    if (!v->running) {
        snprintf(v->why, sizeof v->why, "%.63s", sock_err ? r : "no answer");
        v->scr_ok = v->pic_ok = v->fwr_ok = v->nset = 0;
        v->vstate[0] = v->vmsg[0] = 0;
        return;
    }
    status_parse(v, r);
    if (v->page == CYD_V_STATUS)
        fw_info(v);
    else if (v->page == CYD_V_PICTURE)
        pic_poll(v);
    else if (v->page == CYD_V_SCREENS)
        screens_poll(v);
    else if (v->page == CYD_V_SETTINGS)
        settings_poll(v);
    else
        video_poll(v);
}

int cyd_views_running(const cyd_views_t *v) { return v->running; }

void cyd_views_page(cyd_views_t *v, int page) {
    if (page != v->page)
        v->polled = 0; /* the new page's replies at the next tick */
    if (page >= 0 && page < CYD_V_PAGES && (page != CYD_V_SETTINGS || v->set_on))
        v->page = page;
    else
        v->edit = 0; /* the host left: a half-typed link is dropped */
    if (page != CYD_V_VIDEO)
        v->vloaded = 0; /* the lists are asked again on the next visit */
    v->scr_confirm = 0; /* leaving cancels a pending "press again" */
}

const char *cyd_views_msg(const cyd_views_t *v) { return v->msg_until > now_ms() ? v->msg : NULL; }

int cyd_views_editing(const cyd_views_t *v) { return v->edit; }

/* ---- actions ---- */
static void fw_update(cyd_views_t *v) {
    char r[1024];
    if (!strcmp(v->fw_state, "running"))
        return; /* one at a time: the service would refuse it anyway */
    if (!v->fwr_ok || !v->fwr_can) {
        snprintf(v->msg, sizeof v->msg, "Firmware: %.50s", v->fwr_ok && v->fwr_why[0] ? v->fwr_why : "not now");
        v->msg_until = now_ms() + 5000;
        return;
    }
    toast(v, "Firmware: starting...", FW_ASK_MS);
    redraw();
    int sock_err = appsock_ask("{\"cmd\":\"firmware-update\"}", r, sizeof r, FW_ASK_MS);
    if (sock_err || !cv_json_true(r))
        ask_failed(v, "Firmware", r, sock_err);
    else
        toast(v, "Firmware: sending... keep cp0 on its charger", 3000);
    v->polled = 0; /* its progress at the next tick */
}

void cyd_views_picture_step(cyd_views_t *v, int i, int step) {
    char req[128], r[16384], m[64];
    int n = 0, cur = 0;
    if (!v->running || !v->pic_ok)
        return;
    while (n < 6 && PIC[i].vals[n]) {
        if (!strcmp(PIC[i].vals[n], v->pic[i]))
            cur = n;
        n++;
    }
    cur = (cur + step + n) % n;
    snprintf(req, sizeof req, "{\"cmd\":\"set\",\"key\":\"%s\",\"value\":\"%s\"}", PIC[i].key, PIC[i].vals[cur]);
    int sock_err = appsock_ask(req, r, sizeof r, 1000);
    if (sock_err || !cv_json_true(r))
        return ask_failed(v, PIC[i].label, r, sock_err);
    pic_parse(v, r);
    snprintf(m, sizeof m, "%s: %s", PIC[i].label, PIC[i].names[cur]);
    toast(v, m, 1500);
}

static void video_fail(cyd_views_t *v, const char *reply, int sock_err) {
    if (sock_err)
        snprintf(v->verr, sizeof v->verr, "%.60s", reply);
    else
        cv_json_str(reply, "err", v->verr, sizeof v->verr);
    if (!v->verr[0])
        snprintf(v->verr, sizeof v->verr, "refused");
    v->verr_until = now_ms() + 6000;
}

static void video_play(cyd_views_t *v) {
    static char req[3200], r[256], src[LINK_MAX + 8], e1[2600], e2[400];
    if (v->video_why[0])
        return video_fail(v, v->video_why, 1);
    if (v->vsrc == 1 && !v->nvf)
        return video_fail(v, "no files in ~/Videos", 1);
    if (v->vsrc == 2 && !v->vlink[0])
        return video_fail(v, "type a link first", 1);
    snprintf(src, sizeof src, "%s%s", v->vsrc == 1 ? "file:" : v->vsrc == 2 ? "url:" : "pattern",
             v->vsrc == 1 ? v->vfiles[v->vfile] : v->vsrc == 2 ? v->vlink : "");
    json_esc(e1, sizeof e1, src);
    json_esc(e2, sizeof e2, v->vsink ? v->vsinks[v->vsink - 1] : "");
    snprintf(req, sizeof req, "{\"cmd\":\"video\",\"source\":\"%s\",%s%s%s\"picture\":\"%s\",\"quality\":%d}", e1,
             v->vsink ? "\"sink\":\"" : "", e2, v->vsink ? "\"," : "", v->vfull ? "full" : "half", VQ[v->vq]);
    snprintf(v->vmsg, sizeof v->vmsg, "starting...");
    v->vstate[0] = 0;
    redraw();
    int sock_err = appsock_ask(req, r, sizeof r, VIDEO_ASK_MS);
    if (sock_err || !cv_json_true(r))
        video_fail(v, r, sock_err);
    video_poll(v);
}

/* A control that changes the playing video: toggles or steps, the service says if it can't (no sound output...) */
static void video_ctl(cyd_views_t *v, const char *req) {
    char r[256];
    int sock_err = appsock_ask(req, r, sizeof r, 2000);
    if (sock_err || !cv_json_true(r))
        video_fail(v, r, sock_err);
    video_poll(v);
}

/* The Video rows: Enter/Bksp go forward/back through the choices (step) */
static void video_change(cyd_views_t *v, int row, int step) {
    if (row == ROW_V_SOURCE)
        v->vsrc = (v->vsrc + step + 3) % 3;
    else if (row == ROW_V_FILE && v->nvf)
        v->vfile = (v->vfile + step + v->nvf) % v->nvf;
    else if (row == ROW_V_LINK) {
        if (step > 0) {
            v->edit = 1;
            snprintf(v->text, sizeof v->text, "%s", v->vlink);
        }
    } else if (row == ROW_V_SOUND)
        v->vsink = (v->vsink + step + v->nvs + 1) % (v->nvs + 1);
    else if (row == ROW_V_PICTURE)
        v->vfull_changed = 1, v->vfull = !v->vfull;
    else if (row == ROW_V_QUALITY)
        v->vq = (v->vq + step + NVQ) % NVQ;
    else if (row == ROW_V_PLAY) {
        if (step < 0)
            return;
        if (video_playing(v))
            video_ctl(v, "{\"cmd\":\"video-stop\"}");
        else
            video_play(v);
    } else if (step < 0 && row != ROW_V_VOLUME)
        return;
    else if (row == ROW_V_PAUSE)
        video_ctl(v, "{\"cmd\":\"video-pause\"}");
    else if (row == ROW_V_MUTE)
        video_ctl(v, "{\"cmd\":\"video-mute\"}");
    else if (row == ROW_V_VOLUME)
        video_ctl(v, step > 0 ? "{\"cmd\":\"video-volume\",\"step\":1}" : "{\"cmd\":\"video-volume\",\"step\":-1}");
}

/* One call to the service; a refusal ("Close Notes on the CYD first", "Apps mode isn't on") is the message */
static void screens_ask(cyd_views_t *v, const char *what, const char *req) {
    char r[512];
    int sock_err = appsock_ask(req, r, sizeof r, SCREENS_ASK_MS);
    if (sock_err || !cv_json_true(r))
        ask_failed(v, what, r, sock_err);
    screens_poll(v);
}

static void screens_change(cyd_views_t *v, int row, int step) {
    char req[256];
    if (row == ROW_S_OPEN && step < 0) { /* Bksp: the next app in the list */
        if (v->nscr)
            v->scr_pick = (v->scr_pick + 1) % v->nscr;
        return;
    }
    if (step < 0 || row == ROW_S_CP0 || row == ROW_S_CYD)
        return;
    if (row == ROW_S_APPS) {
        const char *to = v->scr_apps ? v->prev_mode[0] ? v->prev_mode : "mirror" : "apps";
        if (!v->scr_apps) { /* what to go back to; shortcut: forgotten when the views restart in Apps mode (then Mirror) */
            snprintf(v->prev_mode, sizeof v->prev_mode, "%.15s", v->mode[0] ? v->mode : "mirror");
            if (!strcmp(v->prev_mode, "apps"))
                v->prev_mode[0] = 0;
        }
        snprintf(req, sizeof req, "{\"cmd\":\"set\",\"key\":\"mode\",\"value\":\"%s\"}", to);
        screens_ask(v, "Apps mode", req);
        return;
    }
    if (row == ROW_S_KEYS) {
        screens_ask(v, "Keyboard", "{\"cmd\":\"screens-keyboard\",\"to\":\"toggle\"}");
        return;
    }
    if (row == ROW_S_OPEN) {
        if (!v->nscr)
            return toast(v, "No apps to open", 1500);
        char e[140];
        json_esc(e, sizeof e, v->scr_list[v->scr_pick][0]);
        snprintf(req, sizeof req, "{\"cmd\":\"screens-open\",\"id\":\"%s\"}", e);
        screens_ask(v, "Open", req);
        return;
    }
    /* move and the closes lose what the app hadn't saved: the second press within CONFIRM_MS does it */
    if (v->scr_confirm != row || now_ms() > v->scr_confirm_until) {
        v->scr_confirm = row;
        v->scr_confirm_until = now_ms() + CONFIRM_MS;
        toast(v, "Press again: unsaved work is lost", CONFIRM_MS);
        return;
    }
    v->scr_confirm = 0;
    if (row == ROW_S_MOVE)
        screens_ask(v, "Open on the CYD", "{\"cmd\":\"screens-move-up\"}");
    else
        screens_ask(v, "Close",
                    row == ROW_S_CLOSE_CP0 ? "{\"cmd\":\"screens-close\",\"which\":\"cp0\"}"
                    : row == ROW_S_CLOSE_CYD ? "{\"cmd\":\"screens-close\",\"which\":\"cyd\"}"
                                             : "{\"cmd\":\"screens-close\",\"which\":\"both\"}");
}

static int page_rows(const cyd_views_t *v, int *rows) {
    int n = 0;
    if (v->page == CYD_V_STATUS) {
        for (int r = ROW_SERVICE; r <= ROW_FIRMWARE; r++)
            rows[n++] = r;
    } else if (v->page == CYD_V_PICTURE) {
        rows[n++] = 0;
        rows[n++] = 1;
    } else if (v->page == CYD_V_VIDEO) {
        rows[n++] = ROW_V_SOURCE;
        if (v->vsrc)
            rows[n++] = v->vsrc == 1 ? ROW_V_FILE : ROW_V_LINK;
        for (int r = ROW_V_SOUND; r <= ROW_V_VOLUME; r++)
            rows[n++] = r;
    } else if (v->page == CYD_V_SETTINGS) {
        for (int r = 0; r < v->nset; r++)
            rows[n++] = r;
    } else
        for (int r = ROW_S_APPS; r <= ROW_S_OPEN; r++)
            rows[n++] = r;
    return n;
}

static void change(cyd_views_t *v, int row, int step) {
    if (v->page == CYD_V_STATUS) {
        if (row == ROW_FIRMWARE && step > 0)
            fw_update(v);
    } else if (v->page == CYD_V_PICTURE)
        cyd_views_picture_step(v, row, step);
    else if (v->page == CYD_V_VIDEO)
        video_change(v, row, step);
    else if (v->page == CYD_V_SETTINGS)
        settings_step(v, row, step);
    else
        screens_change(v, row, step);
}

/* typing the video link; Enter sets it, Esc leaves it as it was */
static void edit_key(cyd_views_t *v, const key_t_ *k) {
    size_t len = strlen(v->text);
    if (k->kind == KEY_QUIT || k->kind == KEY_BACK) {
        toast(v, "Link not changed", 1500);
        v->edit = 0;
    } else if (k->kind == KEY_BKSP) {
        if (len)
            v->text[len - 1] = 0;
    } else if (k->kind == KEY_OK) {
        snprintf(v->vlink, sizeof v->vlink, "%.*s", LINK_MAX, v->text);
        v->edit = 0;
        toast(v, v->vlink[0] ? "Link set" : "Link cleared", 1500);
    } else if (k->ch >= ' ' && k->ch <= '~' && len < LINK_MAX) { /* a typed key, or ; . , / (also arrows) */
        v->text[len] = k->ch;
        v->text[len + 1] = 0;
    }
}

int cyd_views_key(cyd_views_t *v, const key_t_ *k) {
    int rows[MAXROWS], n = page_rows(v, rows), *sel = &v->sel[v->page];
    char c = k->kind == KEY_CHAR ? k->ch : 0;
    if (v->edit) {
        edit_key(v, k);
        return 1;
    }
    if (k->kind == KEY_QUIT || k->kind == KEY_BACK)
        return 0;
    if (*sel >= n) /* fewer rows than last time (Settings) */
        *sel = n ? n - 1 : 0;
    if (k->kind != KEY_OK || !n || rows[*sel] != v->scr_confirm) /* any other key (or row) cancels a pending "press again" */
        v->scr_confirm = 0;
    if (k->kind == KEY_NEXT || c == '/' || c == 'c') {
        if (v->page == (v->set_on ? CYD_V_SETTINGS : CYD_V_VIDEO))
            return 0; /* the last page: the host's next tab */
        cyd_views_page(v, v->page + 1);
    } else if (k->kind == KEY_PREV || c == ',' || c == 'z') {
        if (v->page == 0)
            return 0; /* the first page: the host's previous tab */
        cyd_views_page(v, v->page - 1);
    } else if (!v->running)
        return 0; /* nothing to offer */
    else if (!n) /* Settings before the service's answer: nothing to move to or change */
        return k->kind == KEY_UP_ || k->kind == KEY_DOWN_ || k->kind == KEY_OK || k->kind == KEY_BKSP;
    else if (k->kind == KEY_UP_ || c == ';' || c == 'f')
        *sel = (*sel + n - 1) % n;
    else if (k->kind == KEY_DOWN_ || c == '.' || c == 'x')
        *sel = (*sel + 1) % n;
    else if (k->kind == KEY_OK)
        change(v, rows[*sel], 1);
    else if (k->kind == KEY_BKSP)
        change(v, rows[*sel], -1);
    else
        return 0;
    return 1;
}

/* ---- drawing ---- */
void cyd_views_picture_row(const cyd_views_t *v, int i, int x, int y, int w, int sel) {
    int cur = 0;
    if (!v->running || !v->pic_ok)
        return cv_draw_row(x, y, w, PIC[i].label, v->running ? "-" : NOT_RUNNING, C_DIM, sel);
    for (int n = 0; n < 6 && PIC[i].vals[n]; n++)
        if (!strcmp(PIC[i].vals[n], v->pic[i]))
            cur = n;
    cv_draw_row(x, y, w, PIC[i].label, PIC[i].names[cur], C_ACCENT, sel);
}

static void status_row(const cyd_views_t *v, int x, int y, int w, int r, int sel) {
    char val[96], f[96];
    if (r == ROW_SERVICE) {
        snprintf(val, sizeof val, "Running%s%s", v->version[0] ? " v" : "", v->version);
        cv_draw_row(x, y, w, "Service", val, C_GREEN, sel);
    } else if (r == ROW_LINK) {
        cv_fit(f, sizeof f, v->link[0] ? v->link : "-", w - 24 - 7 * 4 - 12);
        cv_draw_row(x, y, w, "Link", f, v->linked ? C_GREEN : C_AMBER, sel);
    } else if (!strcmp(v->fw_state, "running")) {
        snprintf(val, sizeof val, "%d%%: %s", v->fw_pct, v->fw_msg);
        cv_fit(f, sizeof f, val, w - 24 - 7 * 12 - 12);
        cv_draw_row(x, y, w, "CYD firmware", f, C_AMBER, sel);
    } else if (!v->fwr_ok)
        cv_draw_row(x, y, w, "CYD firmware", "-", C_DIM, sel);
    else if (!v->fwr_bundled[0])
        cv_draw_row(x, y, w, "CYD firmware", "none in the package", C_DIM, sel);
    else if (v->fwr_fw[0] && !strcmp(v->fwr_fw, v->fwr_bundled))
        cv_draw_row(x, y, w, "CYD firmware", (snprintf(val, sizeof val, "%s (up to date)", v->fwr_bundled), val), C_GREEN, sel);
    else if (v->fwr_can)
        cv_draw_row(x, y, w, "CYD firmware", (snprintf(val, sizeof val, "Enter: install %s", v->fwr_bundled), val), C_AMBER, sel);
    else {
        cv_fit(f, sizeof f, v->fwr_why[0] ? v->fwr_why : "not now", w - 24 - 7 * 12 - 12);
        cv_draw_row(x, y, w, "CYD firmware", f, C_DIM, sel);
    }
}

/* "M:SS / M:SS - vol N %" (paused, muted: as the CYD's bar says), or the service's message / state */
static void video_status(const cyd_views_t *v, char *out, size_t n) {
    char t[96], len[32] = "";
    if (v->verr_until > now_ms())
        snprintf(out, n, "%s", v->verr);
    else if (v->vmsg[0])
        snprintf(out, n, "%s%s%s", video_playing(v) ? "" : v->vstate, video_playing(v) ? "" : ": ", v->vmsg);
    else if (!video_playing(v))
        snprintf(out, n, "%s", v->vstate[0] ? v->vstate : "no video");
    else {
        if (v->vlen >= 0)
            snprintf(len, sizeof len, " / %d:%02d", (int)v->vlen / 60, (int)v->vlen % 60);
        if (!v->vsound)
            snprintf(t, sizeof t, "no sound");
        else if (v->vmuted)
            snprintf(t, sizeof t, "muted");
        else
            snprintf(t, sizeof t, "vol %d %%", v->vvol);
        snprintf(out, n, "%s%d:%02d%s - %s", v->vpaused ? "paused " : "", (int)v->vpos / 60, (int)v->vpos % 60, len, t);
    }
}

/* One Video row */
static void video_row(const cyd_views_t *v, int x, int y, int w, int r, int sel) {
    char f[96];
    int playing = video_playing(v);
    if (r == ROW_V_SOURCE)
        cv_draw_row(x, y, w, "Source", v->vsrc == 1 ? "File" : v->vsrc == 2 ? "Link" : "Test pattern", C_ACCENT, sel);
    else if (r == ROW_V_FILE) {
        cv_fit(f, sizeof f, v->nvf ? v->vfiles[v->vfile] : "none in ~/Videos", w - 24 - 7 * 6 - 12);
        cv_draw_row(x, y, w, "File", f, v->nvf ? C_ACCENT : C_DIM, sel);
    } else if (r == ROW_V_LINK) {
        size_t l = strlen(v->vlink);
        if (!l)
            snprintf(f, sizeof f, "Enter: type");
        else
            snprintf(f, sizeof f, "%s%s", l > 32 ? "..." : "", v->vlink + (l > 32 ? l - 32 : 0)); /* the end shows */
        cv_draw_row(x, y, w, "Link", f, l ? C_ACCENT : C_DIM, sel);
    } else if (r == ROW_V_SOUND) {
        const char *s = v->vsink ? v->vsinks[v->vsink - 1] : "Off";
        char name[72];
        snprintf(name, sizeof name, "%.60s%s", s, v->vsink && !strcmp(s, v->vdef) ? " (default)" : "");
        cv_fit(f, sizeof f, name, w - 24 - 7 * 6 - 12);
        cv_draw_row(x, y, w, "Sound", f, C_ACCENT, sel);
    } else if (r == ROW_V_PICTURE)
        cv_draw_row(x, y, w, "Picture", v->vfull ? "Full" : "Half", C_ACCENT, sel);
    else if (r == ROW_V_QUALITY) {
        snprintf(f, sizeof f, "%d", VQ[v->vq]);
        cv_draw_row(x, y, w, "Quality", f, C_ACCENT, sel);
    } else if (r == ROW_V_PLAY) {
        if (playing)
            cv_draw_row(x, y, w, "Play / Stop", "Enter: stop", C_GREEN, sel);
        else if (v->video_why[0]) {
            cv_fit(f, sizeof f, v->video_why, w - 24 - 7 * 11 - 12);
            cv_draw_row(x, y, w, "Play / Stop", f, C_DIM, sel);
        } else
            cv_draw_row(x, y, w, "Play / Stop", "Enter: play", C_ACCENT, sel);
    } else if (r == ROW_V_PAUSE)
        cv_draw_row(x, y, w, "Pause", v->vpaused && playing ? "Paused (Enter: resume)" : "Enter: pause", playing ? C_ACCENT : C_DIM, sel);
    else if (r == ROW_V_MUTE)
        cv_draw_row(x, y, w, "Mute", v->vmuted && playing ? "Muted (Enter: unmute)" : "Enter: mute", playing ? C_ACCENT : C_DIM, sel);
    else {
        snprintf(f, sizeof f, "Bksp -  %d %%  + Enter", playing ? v->vvol : 100);
        cv_draw_row(x, y, w, "Volume", f, playing ? C_ACCENT : C_DIM, sel);
    }
}

/* One Screens row */
static void screens_row(const cyd_views_t *v, int x, int y, int w, int r, int sel) {
    char f[96];
    const char *top = v->scr_frozen ? "Frozen (CYD lost)" : v->scr_top[0] ? v->scr_top : "List";
    if (!v->scr_ok) {
        const char *l = r == ROW_S_APPS ? "Apps on the CYD" : r == ROW_S_CP0 ? "cp0" : r == ROW_S_CYD ? "CYD"
                      : r == ROW_S_KEYS ? "Keyboard" : r == ROW_S_MOVE ? "Open cp0 app on CYD"
                      : r == ROW_S_CLOSE_CP0 ? "Close cp0 app" : r == ROW_S_CLOSE_CYD ? "Close CYD app"
                      : r == ROW_S_CLOSE_BOTH ? "Close both" : "Open on the CYD";
        cv_draw_row(x, y, w, l, "no answer", C_DIM, sel);
    } else if (r == ROW_S_APPS)
        cv_draw_row(x, y, w, "Apps on the CYD", v->scr_apps ? "On" : "Off", v->scr_apps ? C_GREEN : C_DIM, sel);
    else if (r == ROW_S_CP0) {
        cv_fit(f, sizeof f, v->scr_cp0[0] ? v->scr_cp0 : "Launcher", w - 24 - 7 * 4 - 12);
        cv_draw_row(x, y, w, "cp0", f, v->scr_cp0[0] ? C_TEXT : C_DIM, sel);
    } else if (r == ROW_S_CYD) {
        cv_fit(f, sizeof f, v->scr_apps ? top : "Apps mode is off", w - 24 - 7 * 4 - 12);
        cv_draw_row(x, y, w, "CYD", f, v->scr_apps && v->scr_top[0] ? C_TEXT : C_DIM, sel);
    } else if (r == ROW_S_KEYS)
        cv_draw_row(x, y, w, "Keyboard", v->scr_kb_cyd ? "CYD (Enter: cp0)" : "cp0 (Enter: CYD)", C_ACCENT, sel);
    else if (r == ROW_S_OPEN) {
        if (!v->nscr)
            cv_draw_row(x, y, w, "Open on the CYD", "no apps", C_DIM, sel);
        else {
            cv_fit(f, sizeof f, v->scr_list[v->scr_pick][1][0] ? v->scr_list[v->scr_pick][1] : v->scr_list[v->scr_pick][0],
                   w - 24 - 7 * 15 - 12);
            cv_draw_row(x, y, w, "Open on the CYD", f, C_ACCENT, sel);
        }
    } else {
        const char *l = r == ROW_S_MOVE ? "Open cp0 app on CYD" : r == ROW_S_CLOSE_CP0 ? "Close cp0 app"
                      : r == ROW_S_CLOSE_CYD ? "Close CYD app" : "Close both";
        cv_draw_row(x, y, w, l, v->scr_confirm == r && v->scr_confirm_until > now_ms() ? "Press again" : "Enter", C_ACCENT, sel);
    }
}

/* One Settings row: its label and the current choice's name (or the value: not a choice) */
static void settings_row(const cyd_views_t *v, int x, int y, int w, int i, int sel) {
    char f[96];
    int c = set_cur(v, i);
    cv_fit(f, sizeof f, c >= 0 ? v->set[i].names[c] : v->set[i].val[0] ? v->set[i].val : "-", w / 2 - 12);
    cv_draw_row(x, y, w, v->set[i].label, f, c >= 0 ? C_ACCENT : C_DIM, sel);
}

/* The rows' one geometry (draw and row_at): row i's slot is [*slot0 + (i - *i0) * *pitch, + *pitch), its text *off
 * below the slot's top; returns how many show from *i0. Status and Picture don't scroll; Video and Screens keep the
 * selection in view above the bottom line */
static int rows_geo(const cyd_views_t *v, int y, int h, int n, int *slot0, int *pitch, int *off, int *i0) {
    int fh = gfx_font_h(FONT_SMALL), sel = v->sel[v->page], fixed = v->page == CYD_V_STATUS || v->page == CYD_V_PICTURE;
    *pitch = v->row_h ? v->row_h : fh + (fixed ? 8 : 2);
    *off = (*pitch - fh) / 2;
    *slot0 = y + (fixed ? 4 : 3);
    *i0 = 0;
    if (fixed)
        return n;
    int line_y = y + h - fh - 2, nvis = (line_y - 4 - (*slot0 + *off) - fh) / *pitch + 1;
    *i0 = sel > nvis - 1 ? sel - (nvis - 1) : 0;
    return *i0 + nvis < n ? nvis : n - *i0;
}

void cyd_views_screen(cyd_views_t *v, int p4) {
    if (!v->vfull_changed)
        v->vfull = p4;
}

void cyd_views_set_row_h(cyd_views_t *v, int h) { v->row_h = h; }

void cyd_views_draw(const cyd_views_t *v, int x, int y, int w, int h) {
    int fh = gfx_font_h(FONT_SMALL), rows[MAXROWS], n = page_rows(v, rows), sel = v->sel[v->page];
    int line_y = y + h - fh - 2; /* the bottom line (Video, Screens), under a rule */
    char f[96];
    if (!v->running) {
        gfx_text(FONT_SMALL, x + 12, y + 8, NOT_RUNNING, C_AMBER, w - 24);
        if (v->why[0] && strcmp(v->why, "service not running"))
            gfx_text(FONT_SMALL, x + 12, y + 8 + fh + 4, v->why, C_DIM, w - 24);
        return;
    }
    int slot0, pitch, off, i0, nshow = rows_geo(v, y, h, n, &slot0, &pitch, &off, &i0);
    for (int i = i0; i < i0 + nshow; i++) {
        int ty = slot0 + (i - i0) * pitch + off;
        if (v->page == CYD_V_STATUS)
            status_row(v, x, ty, w, rows[i], sel == i);
        else if (v->page == CYD_V_PICTURE)
            cyd_views_picture_row(v, rows[i], x, ty, w, sel == i);
        else if (v->page == CYD_V_VIDEO)
            video_row(v, x, ty, w, rows[i], sel == i);
        else if (v->page == CYD_V_SETTINGS)
            settings_row(v, x, ty, w, rows[i], sel == i);
        else
            screens_row(v, x, ty, w, rows[i], sel == i);
    }
    if (v->page == CYD_V_SETTINGS) { /* the bottom line: the selected row's group, what the keys do */
        char s[96];
        if (!n)
            snprintf(s, sizeof s, "No settings from the service");
        else if (sel < n && !v->set[sel].nch) /* a text setting (the SSID): not editable here */
            snprintf(s, sizeof s, "Set in the CYD Screen app or jbweb");
        else
            snprintf(s, sizeof s, "%s  Enter: next  Bksp: back", sel < n ? v->set[sel].group : "");
        gfx_rect(x + 8, line_y - 4, w - 16, 1, C_LINE);
        cv_fit(f, sizeof f, s, w - 24);
        gfx_text(FONT_SMALL, x + 12, line_y, f, C_DIM, w - 24);
    }
    if (v->page == CYD_V_VIDEO || v->page == CYD_V_SCREENS) { /* the bottom line, under a rule */
        gfx_rect(x + 8, line_y - 4, w - 16, 1, C_LINE);
        if (v->page == CYD_V_VIDEO) {
            char s[160];
            video_status(v, s, sizeof s);
            cv_fit(f, sizeof f, s, w - 24);
            gfx_text(FONT_SMALL, x + 12, line_y, f, v->verr_until > now_ms() ? C_AMBER : C_TEXT, w - 24);
        } else { /* the service's error, or where a move goes */
            cv_fit(f, sizeof f, v->scr_err[0] ? v->scr_err : "Bksp: next app in the list", w - 24);
            gfx_text(FONT_SMALL, x + 12, line_y, f, v->scr_err[0] ? C_AMBER : C_DIM, w - 24);
        }
    }
    if (v->edit) { /* typing: a box over the page */
        char t[80];
        int bx = x + 10, by = y + 32, bw = w - 20;
        gfx_rect(bx, by, bw, 3 * fh + 26, C_PANEL);
        gfx_rect(bx, by, bw, 1, C_ACCENT);
        gfx_text(FONT_SMALL, bx + 8, by + 6, "Video link", C_YELLOW, bw - 16);
        gfx_rect(bx + 6, by + fh + 12, bw - 12, fh + 6, C_BG);
        size_t len = strlen(v->text), fits = (size_t)((bw - 24) / gfx_font_w(FONT_SMALL)) - 1;
        snprintf(t, sizeof t, "%.78s_", len > fits ? v->text + len - fits : v->text); /* the end shows as it grows */
        gfx_text(FONT_SMALL, bx + 10, by + fh + 15, t, C_TEXT, bw - 20);
        gfx_text(FONT_SMALL, bx + 8, by + 2 * fh + 22, "Enter: set  (up to 400 characters)", C_DIM, bw - 16);
    }
}

int cyd_views_sel(const cyd_views_t *v) { return v->sel[v->page]; }

/* the rows' places as cyd_views_draw puts them */
int cyd_views_row_at(const cyd_views_t *v, int x, int y, int w, int h, int px, int py) {
    int rows[MAXROWS], n = page_rows(v, rows), slot0, pitch, off, i0, nshow = rows_geo(v, y, h, n, &slot0, &pitch, &off, &i0);
    if (!v->running || v->edit || px < x || px >= x + w || py < slot0)
        return -1;
    int i = (py - slot0) / pitch;
    return i < nshow ? i0 + i : -1;
}

/* Screenshots: what the CYD Screen app's screenshot mode showed (a link playing, Notes on the CYD) */
void cyd_views_demo(cyd_views_t *v) {
    v->running = v->polled = 1;
    v->linked = 1;
    snprintf(v->version, sizeof v->version, "0.22.2");
    snprintf(v->link, sizeof v->link, "Grove, 2.5 Mbaud");
    snprintf(v->mode, sizeof v->mode, "mirror");
    v->fwr_ok = v->fwr_can = 1;
    snprintf(v->fwr_fw, sizeof v->fwr_fw, "0.15.9");
    snprintf(v->fwr_bundled, sizeof v->fwr_bundled, "0.15.10");
    v->pic_ok = 1;
    snprintf(v->pic[0], sizeof v->pic[0], "mirror");
    snprintf(v->pic[1], sizeof v->pic[1], "off");
    v->scr_ok = v->scr_apps = 1; /* the Screens page: Notes on the CYD, the keyboard with cp0 */
    snprintf(v->scr_top, sizeof v->scr_top, "Notes");
    snprintf(v->scr_cp0, sizeof v->scr_cp0, "Terminal");
    v->nscr = 2;
    snprintf(v->scr_list[0][0], sizeof v->scr_list[0][0], "notes");
    snprintf(v->scr_list[0][1], sizeof v->scr_list[0][1], "Notes");
    snprintf(v->scr_list[1][0], sizeof v->scr_list[1][0], "calc");
    snprintf(v->scr_list[1][1], sizeof v->scr_list[1][1], "Calculator");
    v->vsrc = 2; /* the Video page: a link playing */
    v->vq = 2;
    v->nvf = 2;
    v->nvs = 2;
    v->vsink = 2;
    snprintf(v->vsinks[0], sizeof v->vsinks[0], "alsa_output.usb");
    snprintf(v->vsinks[1], sizeof v->vsinks[1], "alsa_output.hdmi");
    snprintf(v->vdef, sizeof v->vdef, "alsa_output.hdmi");
    snprintf(v->vlink, sizeof v->vlink, "https://www.youtube.com/watch?v=dQw4w9WgXcQ");
    snprintf(v->vstate, sizeof v->vstate, "playing");
    v->vpos = 83.4;
    v->vlen = 212;
    v->vvol = 80;
    v->vsound = 1;
    settings_parse(v, /* the Settings page: some of the service's settings */
                   "{\"values\": {\"baud\": \"2500000\", \"wifi_ssid\": \"Site Wi-Fi\", \"codec\": \"auto\", "
                   "\"brightness\": \"80\", \"key_bar\": \"on\", \"keys\": \"on\", \"touch\": \"off\", \"sleep_after\": "
                   "\"300\", \"battery_sleep_after\": \"60\"}, \"schema\": {"
                   "\"baud\": {\"type\": \"choice\", \"choices\": [\"auto\", \"2500000\"], \"names\": [\"Auto\", "
                   "\"2.5 Mbaud\"], \"label\": \"Grove speed\", \"group\": \"Connection\"}, "
                   "\"wifi_ssid\": {\"type\": \"str\", \"label\": \"Wi-Fi network name (SSID)\", \"group\": \"Connection\"}, "
                   "\"codec\": {\"type\": \"choice\", \"choices\": [\"auto\", \"zlib\", \"jpeg\"], \"names\": [\"Auto\", "
                   "\"Lossless\", \"JPEG\"], \"label\": \"Encoding\", \"group\": \"Picture\"}, "
                   "\"brightness\": {\"type\": \"choice\", \"choices\": [\"60\", \"80\", \"100\"], \"names\": [\"60%\", "
                   "\"80%\", \"100%\"], \"label\": \"Brightness\", \"group\": \"Display\"}, "
                   "\"key_bar\": {\"type\": \"choice\", \"choices\": [\"on\", \"off\"], \"names\": [\"Shown\", "
                   "\"Hidden\"], \"label\": \"Key bar\", \"group\": \"Display\"}, "
                   "\"keys\": {\"type\": \"choice\", \"choices\": [\"on\", \"off\"], \"names\": [\"On\", \"Off\"], "
                   "\"label\": \"Touch keys\", \"group\": \"Touch\"}, "
                   "\"touch\": {\"type\": \"choice\", \"choices\": [\"off\", \"on\"], \"names\": [\"Off\", \"On\"], "
                   "\"label\": \"Touch to cp0\", \"group\": \"Touch\"}, "
                   "\"sleep_after\": {\"type\": \"choice\", \"choices\": [\"0\", \"300\"], \"names\": [\"Never\", "
                   "\"5 min\"], \"label\": \"Sleep after dark (plugged in)\", \"group\": \"Power\"}, "
                   "\"battery_sleep_after\": {\"type\": \"choice\", \"choices\": [\"0\", \"60\"], \"names\": [\"Never\", "
                   "\"1 min\"], \"label\": \"Sleep on battery\", \"group\": \"Power\"}}}");
}
