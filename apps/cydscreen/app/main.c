/* CYD Screen: the settings app for cydscreen (the Cheap Yellow Display as a second screen).
 *
 * It edits ~/.config/cydscreen/settings.conf (the cydscreen service rereads it within a second), shows the
 * service's ~/.cache/cydscreen/status, and starts/stops the service (a systemd user unit).
 *
 *   cydscreen-app [--version] [--screenshots DIR]
 *
 * The benchmark and the firmware update go through the service's control socket (appsock.c); the Wi-Fi scan and
 * monitor use request files. What the CYD can do now (can=/cant= in the status file) comes from the service.
 *
 * Keys: left/right page, up/down row, Enter next value, Backspace previous value, Esc exit. On "Wi-Fi network",
 * Enter asks for the network name, then its password (typed keys, Backspace, Enter; Esc cancels).
 */
#define _DEFAULT_SOURCE
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "platform/plat.h"
#include "ui/gfx.h"
#include "appsock.h"

#ifndef APP_VERSION
#define APP_VERSION "dev"
#endif

#define C_BG RGB(10, 12, 16)
#define C_PANEL RGB(26, 30, 38)
#define C_LINE RGB(48, 54, 66)
#define C_TEXT RGB(232, 234, 238)
#define C_DIM RGB(138, 146, 158)
#define C_ACCENT RGB(0, 174, 239)
#define C_GREEN RGB(46, 204, 113)
#define C_AMBER RGB(243, 166, 40)
#define C_RED RGB(231, 76, 60)
#define C_YELLOW RGB(255, 214, 0)

#define UNIT "cydscreen.service"

/* ---- settings: what the service reads ---- */
typedef struct {
    const char *key, *label;
    const char *vals[7], *names[7];
} opt_t;

static const opt_t OPTS[] = {
    {"mode", "Mode", {"mirror", "extend", "swap", "apps", "off"}, {"Mirror", "Extend", "Swap", "Apps", "Off"}},
    {"codec", "Encoding", {"auto", "zlib", "jpeg"}, {"Auto", "Lossless", "JPEG"}},
    {"quality", "JPEG quality", {"60", "70", "80", "90"}, {"60", "70", "80", "90"}},
    {"setup", "Setup", {"grove", "usb", "grove_wifi", "wifi"}, {"Grove", "USB", "Grove power + Wi-Fi picture", "Own power + Wi-Fi"}},
    {"baud", "Grove speed", {"auto", "1500000", "2000000", "2500000"}, {"Auto", "1.5 Mbaud", "2 Mbaud", "2.5 Mbaud"}},
    {"keys", "Touch keys", {"on", "off"}, {"On", "Off"}},
    {"key_bar", "Key bar", {"on", "off"}, {"Shown", "Hidden"}},
    {"status_line", "Status line", {"on", "off"}, {"Shown", "Hidden"}},
    {"follow_backlight", "Follow the screen", {"on", "off"}, {"On", "Off"}},
    {"brightness", "Brightness", {"25", "40", "60", "80", "100"}, {"25%", "40%", "60%", "80%", "100%"}},
    {"sleep_after", "Sleep after dark", {"0", "30", "60", "300", "900"}, {"Never", "30 s", "1 min", "5 min", "15 min"}},
    {"wake_touch", "Wake on touch", {"on", "off"}, {"On", "Off"}},
    {"battery_brightness", "On battery", {"20", "30", "40", "60"}, {"20%", "30%", "40%", "60%"}},
    {"battery_low", "Battery low sleep", {"0", "10", "15", "25"}, {"Off", "<10%", "<15%", "<25%"}},
    {"board", "CYD board", {"auto", "cyd2usb", "cyd2usb-ili", "cyd"}, {"Auto", "2-USB ST7789", "2-USB ILI9341", "Original"}},
    {"fill", "Picture", {"off", "on", "zoom", "full"}, {"1:1", "Fill screen", "Zoom", "Full screen"}},
    {"touch", "Touch to cp0", {"off", "on"}, {"Off", "On"}},
    {"screensaver", "Screensaver", {"off", "maze"}, {"Off", "Maze"}},
};
#define NOPTS (int)(sizeof OPTS / sizeof OPTS[0])
#define ROW_SETUP 3 /* OPTS index of "setup": it goes through the service, not the file */

static const char *DEFAULT_VAL[NOPTS] = {"mirror", "auto", "80", "grove", "auto", "on", "on", "on", "on",
                                         "60",     "60",   "on",    "40",  "15", "auto", "off", "off", "off"};
/* OPTS indexes: keep PAGE_OPTS in step when a row is added */
_Static_assert(sizeof DEFAULT_VAL / sizeof DEFAULT_VAL[0] == NOPTS, "a default for every option");

#define MAXKV 48
typedef struct {
    char k[MAXKV][32], v[MAXKV][256]; /* a WPA key is up to 64 characters; the status file's cant= is long */
    int n;
} kv_t;

static void kv_load(kv_t *kv, const char *path) {
    kv->n = 0;
    FILE *f = fopen(path, "r");
    if (!f)
        return;
    char line[512];
    while (kv->n < MAXKV && fgets(line, sizeof line, f)) {
        char *eq = strchr(line, '=');
        if (line[strspn(line, " \t")] == '#' || !eq) /* whole-line comments only: a password may hold a # */
            continue;
        *eq = 0;
        char *k = line, *v = eq + 1;
        while (*k == ' ') k++;
        while (*v == ' ') v++;
        for (char *e = k + strlen(k); e > k && (e[-1] == ' ' || e[-1] == '\t'); e--) e[-1] = 0;
        for (char *e = v + strlen(v); e > v && (e[-1] == ' ' || e[-1] == '\n' || e[-1] == '\r'); e--) e[-1] = 0;
        snprintf(kv->k[kv->n], sizeof kv->k[0], "%s", k);
        snprintf(kv->v[kv->n], sizeof kv->v[0], "%s", v);
        kv->n++;
    }
    fclose(f);
}

static const char *kv_get(const kv_t *kv, const char *k, const char *def) {
    for (int i = 0; i < kv->n; i++)
        if (!strcmp(kv->k[i], k))
            return kv->v[i];
    return def;
}

static void kv_set(kv_t *kv, const char *k, const char *v) {
    for (int i = 0; i < kv->n; i++)
        if (!strcmp(kv->k[i], k)) {
            snprintf(kv->v[i], sizeof kv->v[0], "%s", v);
            return;
        }
    if (kv->n < MAXKV) {
        snprintf(kv->k[kv->n], sizeof kv->k[0], "%s", k);
        snprintf(kv->v[kv->n], sizeof kv->v[0], "%s", v);
        kv->n++;
    }
}

static char settings_path[256], status_path[256], scan_req_path[256], scan_path[256], mon_req_path[256],
    mon_path[256];

static void mkdirs(const char *path) { /* the parents of path */
    char p[256];
    snprintf(p, sizeof p, "%s", path);
    for (char *s = p + 1; *s; s++)
        if (*s == '/') {
            *s = 0;
            mkdir(p, 0755);
            *s = '/';
        }
}

static int kv_save(const kv_t *kv, const char *path) {
    char tmp[300];
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    mkdirs(path);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0600); /* it holds the Wi-Fi password */
    if (fd < 0)
        return -1;
    fchmod(fd, 0600); /* a leftover tmp keeps its old mode otherwise */
    FILE *f = fdopen(fd, "w");
    if (!f) {
        close(fd);
        return -1;
    }
    fprintf(f, "# cydscreen settings (the CYD Screen app writes this; the service rereads it)\n");
    for (int i = 0; i < kv->n; i++)
        fprintf(f, "%s=%s\n", kv->k[i], kv->v[i]);
    fclose(f);
    return rename(tmp, path);
}

/* ---- the service ---- */
static int sh_ok(const char *cmd) { return system(cmd) == 0; }

static void svc_state(int *active, int *enabled) {
    *active = sh_ok("systemctl --user is-active --quiet " UNIT);
    *enabled = sh_ok("systemctl --user is-enabled --quiet " UNIT);
}

/* ---- the app ---- */
enum { P_STATUS, P_PICTURE, P_CONNECTION, P_TOUCH, P_POWER, P_TOOLS, P_VIDEO, P_SCREENS, NPAGES };
static const char *PAGE_NAMES[NPAGES] = {"Status", "Picture", "Connection", "Touch", "Power", "Tools", "Video", "Screens"};
static const char *TAB_NAMES[NPAGES] = {"Status", "Pic", "Conn", "Touch", "Power", "Tools", "Video", "Screen"}; /* 8 tabs: 313 of 316 px */
#define MAXROWS 9
static const int PAGE_OPTS[NPAGES][8] = {
    {-1}, {0, 15, 6, 7, 1, 2, -1}, {3, 4, 14, -1}, {5, 16, -1}, {8, 9, 12, 10, 17, 13, 11, -1}, {-1}, {-1}, {-1}};
#define ROW_SERVICE 100 /* Status page actions */
#define ROW_BOOT 101
#define ROW_FIRMWARE 102
#define ROW_BENCH 103
#define ROW_WIFI_NET 104 /* Connection page: the network the CYD joins (typed in) */
#define ROW_SCAN 105     /* Tools: a Wi-Fi scan by the CYD (the service asks it on its link) */
#define ROW_MONITOR 106  /* Tools: Wi-Fi monitor mode on the CYD (the service captures, monitor.json says how it goes) */
#define ROW_V_SOURCE 110 /* Video page: Test pattern / File / Link */
#define ROW_V_FILE 111
#define ROW_V_LINK 112
#define ROW_V_SOUND 113
#define ROW_V_PICTURE 114
#define ROW_V_QUALITY 115
#define ROW_V_PLAY 116 /* Play, or Stop while a video plays */
#define ROW_V_PAUSE 117
#define ROW_V_MUTE 118
#define ROW_V_VOLUME 119
#define ROW_S_APPS 120 /* Screens page: Apps mode on/off */
#define ROW_S_CP0 121  /* what cp0 runs (information) */
#define ROW_S_CYD 122  /* what the CYD runs (information) */
#define ROW_S_KEYS 123
#define ROW_S_MOVE 124
#define ROW_S_CLOSE_CP0 125
#define ROW_S_CLOSE_CYD 126
#define ROW_S_CLOSE_BOTH 127
#define ROW_S_OPEN 128
#define SCREENS_ASK_MS 4000 /* a close waits for the app to quit (up to 3 s) */
#define CONFIRM_MS 3000
#define VIDEO_ASK_MS 8000 /* the service answers a play once the picture is set up */
#define LINK_MAX 400
#define SCAN_WAIT_MS 8000
#define SCAN_BORROW_MS 30000 /* Grove + Wi-Fi: the scan waits for the Grove link first (up to 15 s), then 8 s */
#define FW_ASK_MS 20000    /* the service answers a firmware update once it has the link (Grove + Wi-Fi: up to 15 s) */
#define SETUP_ASK_MS 35000 /* a switch to a Wi-Fi setup: the service checks the CYD joins (up to 20 s) */
#define SETUP_REST_MS 2000 /* Setup: Enter cycles the shown choice; it is sent once Enter rests this long */
#define FW_DIR "/usr/share/cydscreen/firmware"

#define SCR_MAX 40 /* apps the Screens page lists */
typedef struct {
    int page, sel[NPAGES], quit;
    kv_t set, st;
    int active, enabled;
    long st_at, toast_until;
    char toast[64];
    char bench[2][64]; /* the last benchmark: speed, then ping and errors (Tools page) */
    int fw_watch;      /* a firmware update was started: follow its progress in the service's status (failed asks left) */
    int fw_seen;       /* ... and the service has said "running" once: only then done/error end it */
    long fw_until;     /* ... and gives up here whatever happens */
    int fwr_ok, fwr_can; /* the service's firmware reply (Tools page): answered, can_update */
    char fwr_why[64], fwr_fw[24], fwr_bundled[24];
    char scan[4][2][48]; /* the last scan's strongest networks: SSID, "ch 6  -52 dBm" */
    int tools_show;      /* under the Tools rows: 0 the benchmark, 1 the scan, 2 the monitor */
    int mon_running, mon_aps, mon_clients, mon_alerts, mon_deauth; /* from monitor.json */
    char mon_file[48], mon_err[48];
    int edit;          /* typing: 0 no, 1 the Wi-Fi network name, 2 its password, 3 the video link */
    int setup_pick;    /* Setup: the choice shown while cycling (OPTS index + 1; 0 none), sent once Enter rests */
    long setup_at;     /* ... at this time */
    char text[LINK_MAX + 8], ssid[40];
    /* Video page: the choices, the lists the service gave, and its last video-state */
    int vsrc, vfile, vsink, vfull, vq; /* source 0 pattern 1 file 2 link; file and sink indexes; picture; VQ index */
    int nvf, nvs, vloaded;
    /* shortcut: names up to 127 (files) / 200 (sinks, the service's limit) chars; a longer one is skipped, never cut.
       The lists come in one 4096-byte reply: past that the list stays empty. Upgrade: a bigger reply buffer (appsock). */
    char vfiles[16][128], vsinks[8][201], vdef[201], link[LINK_MAX + 1];
    char vstate[16], vmsg[96], verr[64];
    int vpaused, vmuted, vvol, vsound;
    double vpos, vlen; /* seconds; vlen < 0: unknown */
    long verr_until;
    /* Screens page: the service's `screens` reply */
    int scr_ok, scr_apps, scr_kb_cyd, scr_frozen, nscr, scr_pick; /* answered; Apps mode; keyboard on the CYD; apps listed; chosen */
    char scr_top[48], scr_cp0[48], scr_err[64], prev_mode[16];
    char scr_list[SCR_MAX][2][64]; /* id, name */
    int scr_confirm;          /* the row waiting for a second press ... */
    long scr_confirm_until;   /* ... until here */
} app_t;
static const int VQ[] = {30, 40, 50, 60, 70, 80, 90, 95};
#define NVQ (int)(sizeof VQ / sizeof VQ[0])

static long now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000;
}

static int page_rows(int page, int a_vsrc, int *rows) {
    int n = 0;
    if (page == P_STATUS) {
        rows[n++] = ROW_SERVICE;
        rows[n++] = ROW_BOOT;
        return n;
    }
    if (page == P_TOOLS) {
        rows[n++] = ROW_FIRMWARE;
        rows[n++] = ROW_BENCH;
        rows[n++] = ROW_SCAN;
        rows[n++] = ROW_MONITOR;
        return n;
    }
    if (page == P_VIDEO) {
        rows[n++] = ROW_V_SOURCE;
        if (a_vsrc)
            rows[n++] = a_vsrc == 1 ? ROW_V_FILE : ROW_V_LINK;
        for (int r = ROW_V_SOUND; r <= ROW_V_VOLUME; r++)
            rows[n++] = r;
        return n;
    }
    if (page == P_SCREENS) {
        for (int r = ROW_S_APPS; r <= ROW_S_OPEN; r++)
            rows[n++] = r;
        return n;
    }
    for (int i = 0; i < 8 && PAGE_OPTS[page][i] >= 0; i++)
        rows[n++] = PAGE_OPTS[page][i];
    if (page == P_CONNECTION)
        rows[n++] = ROW_WIFI_NET;
    return n;
}

static int opt_index(const opt_t *o, const char *v) {
    for (int i = 0; i < 7 && o->vals[i]; i++)
        if (!strcmp(o->vals[i], v))
            return i;
    return 0;
}

static void toast(app_t *a, const char *msg) {
    snprintf(a->toast, sizeof a->toast, "%.*s", (int)sizeof a->toast - 1, msg);
    a->toast_until = now_ms() + 1500;
}

static const char *json_at(const char *line, const char *key);
static void json_str(const char *line, const char *key, char *out, size_t n);
static void mon_load(app_t *a);
static void fw_follow(app_t *a);
static void fw_info(app_t *a);
static void video_poll(app_t *a);
static void screens_poll(app_t *a);

static void refresh(app_t *a, int force) {
    long t = now_ms();
    if (!force && t - a->st_at < 1000)
        return;
    a->st_at = t;
    kv_load(&a->st, status_path);
    svc_state(&a->active, &a->enabled);
    mon_load(a);
    if (a->fw_watch)
        fw_follow(a);
    else if (a->page == P_TOOLS && a->active)
        fw_info(a);
    if (a->page != P_VIDEO)
        a->vloaded = 0; /* the lists are asked again on the next visit */
    else if (a->active)
        video_poll(a);
    if (a->page == P_SCREENS && a->active)
        screens_poll(a);
}

static void bundled_fw(char *v, size_t n) {
    FILE *f = fopen(FW_DIR "/VERSION", "r");
    v[0] = 0;
    if (f) {
        if (fgets(v, (int)n, f))
            v[strcspn(v, "\r\n")] = 0;
        fclose(f);
    }
}

/* The CYD's firmware is older than 0.15.10 (no CYD_BAR): Apps mode works but restarts the CYD's link to hide the bar. */
static int fw_before_bar(const char *v) {
    int m = 0, n = 0, p = 0;
    return sscanf(v, "%d.%d.%d", &m, &n, &p) == 3 && m == 0 && (n < 15 || (n == 15 && p < 10));
}

static void app_draw(const app_t *a);

/* What the CYD can do now, as the service decided (can= / cant= in its status file): 1, or 0 with the reason.
   A stopped or silent service can do nothing. */
static int cap_ok(const app_t *a, const char *name, char *why, size_t n) {
    const kv_t *s = &a->st;
    long upd = atol(kv_get(s, "updated", "0"));
    size_t len = strlen(name);
    snprintf(why, n, "%s", !a->active ? "service stopped" : !upd || time(NULL) - upd >= 10 ? "service not answering" : "");
    if (why[0])
        return 0;
    for (const char *p = kv_get(s, "can", ""); *p;) {
        const char *e = p + strcspn(p, ",");
        if ((size_t)(e - p) >= len && !strncmp(p, name, len) && (p[len] == ',' || p[len] == ' ' || !p[len]))
            return 1; /* "name" or "name (note)" */
        p = *e ? e + 1 : e;
    }
    snprintf(why, n, "not available");
    for (const char *p = kv_get(s, "cant", ""); *p;) { /* "name: why | name: why" */
        const char *e = strstr(p, " | ");
        size_t l = e ? (size_t)(e - p) : strlen(p);
        if (l > len + 2 && !strncmp(p, name, len) && p[len] == ':') {
            snprintf(why, n, "%.*s", (int)(l - len - 2), p + len + 2);
            break;
        }
        if (!e)
            break;
        p = e + 3;
    }
    return 0;
}

static int json_true(const char *reply) {
    const char *o = json_at(reply, "ok");
    return o && !strncmp(o, "true", 4);
}

/* A failed or refused socket call as a toast: "<what>: <service's reason>" */
static void ask_failed(app_t *a, const char *what, const char *reply, int sock_err) {
    char why[64] = "";
    if (sock_err)
        snprintf(why, sizeof why, "%.60s", reply);
    else
        json_str(reply, "err", why, sizeof why);
    snprintf(a->toast, sizeof a->toast, "%s: %s", what, why[0] ? why : "refused");
    a->toast_until = now_ms() + 6000;
}

/* Firmware: the service starts the update (its reply comes at once) and the progress is in its status (fw_follow). */
static void update_firmware(app_t *a) {
    char r[1024];
    if (a->fw_watch)
        return; /* one at a time: the service would refuse it anyway */
    toast(a, "Firmware: starting...");
    a->toast_until = now_ms() + FW_ASK_MS;
    app_draw(a);
    plat_present(&gfx_fb[0][0]);
    int sock_err = appsock_ask("{\"cmd\":\"firmware-update\"}", r, sizeof r, FW_ASK_MS);
    if (!sock_err && !json_true(r)) {
        ask_failed(a, "Firmware", r, 0);
        return;
    }
    a->fw_watch = 30; /* also when the answer was late: if the service took it, its progress shows */
    a->fw_seen = 0;
    a->fw_until = now_ms() + 180000;
    if (sock_err)
        ask_failed(a, "Firmware", r, 1);
    else {
        toast(a, "Firmware: sending... keep cp0 on its charger");
        a->toast_until = now_ms() + 3000;
    }
}

/* Each refresh while an update runs: the toast says how far it is. A "done" or "error" counts only after "running"
   was seen (an older result may still be there); gives up after 3 minutes or 30 unanswered asks in a row. */
static void fw_follow(app_t *a) {
    static char r[16384]; /* the status reply: a few KB */
    char st[16] = "", msg[48] = "";
    if (now_ms() > a->fw_until) {
        a->fw_watch = 0;
        return;
    }
    if (appsock_ask("{\"cmd\":\"status\"}", r, sizeof r, 250)) {
        a->fw_watch--;
        return;
    }
    a->fw_watch = 30;
    const char *f = strstr(r, "\"firmware\": {"); /* not the top-level fw / fw_bundled */
    if (!f)
        return;
    json_str(f, "state", st, sizeof st);
    json_str(f, "msg", msg, sizeof msg);
    const char *pct = json_at(f, "pct");
    if (!strcmp(st, "running")) {
        a->fw_seen = 1;
        snprintf(a->toast, sizeof a->toast, "Firmware %d%%: %s", pct ? atoi(pct) : 0, msg);
        a->toast_until = now_ms() + 3000;
    } else if (a->fw_seen && (!strcmp(st, "done") || !strcmp(st, "error"))) {
        a->fw_watch = 0;
        snprintf(a->toast, sizeof a->toast, "Firmware: %s", msg);
        a->toast_until = now_ms() + 8000;
    }
}

/* Tools page: the service's own word on the firmware (can_update, why, what is on the CYD and in the package) */
static void fw_info(app_t *a) {
    char r[1024];
    a->fwr_ok = !appsock_ask("{\"cmd\":\"firmware\"}", r, sizeof r, 250) && json_true(r);
    if (!a->fwr_ok)
        return;
    const char *c = json_at(r, "can_update");
    a->fwr_can = c && !strncmp(c, "true", 4);
    json_str(r, "why", a->fwr_why, sizeof a->fwr_why);
    json_str(r, "fw", a->fwr_fw, sizeof a->fwr_fw);
    json_str(r, "fw_bundled", a->fwr_bundled, sizeof a->fwr_bundled);
}

/* The benchmark: the service sends whole screens for 3 s and answers (the service keeps running). The reply is
   waited for up to 20 s; the screen says so first. */
static void benchmark(app_t *a) {
    char r[1024];
    snprintf(a->toast, sizeof a->toast, "Benchmark: about 4 s...");
    a->toast_until = now_ms() + 20000;
    app_draw(a);
    plat_present(&gfx_fb[0][0]);
    memset(a->bench, 0, sizeof a->bench);
    if (appsock_ask("{\"cmd\":\"bench\",\"seconds\":3}", r, sizeof r, 20000))
        ask_failed(a, "Benchmark", r, 1);
    else if (!json_true(r))
        ask_failed(a, "Benchmark", r, 0);
    else {
        const char *fps = json_at(r, "fps"), *kb = json_at(r, "kbits"), *ping = json_at(r, "ping_ms"),
                   *err = json_at(r, "errors");
        snprintf(a->bench[0], sizeof a->bench[0], "%.1f fps, %d kbit/s", fps ? atof(fps) : 0.0, kb ? atoi(kb) : 0);
        snprintf(a->bench[1], sizeof a->bench[1], "%.1f ms, %d errors", ping ? atof(ping) : 0.0, err ? atoi(err) : 0);
        toast(a, "Benchmark: done");
        a->toast_until = now_ms() + 5000;
    }
    refresh(a, 1);
}

/* scan.json is written by the service with one network per line: a key's value is found in its line. */
static const char *json_at(const char *line, const char *key) {
    char k[24];
    snprintf(k, sizeof k, "\"%s\": ", key);
    const char *p = strstr(line, k);
    return p ? p + strlen(k) : NULL;
}

static void json_str(const char *line, const char *key, char *out, size_t n) {
    const char *p = json_at(line, key);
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

static long mtime_ms(const char *path) {
    struct stat s;
    return stat(path, &s) ? -1 : s.st_mtim.tv_sec * 1000L + s.st_mtim.tv_nsec / 1000000;
}

/* A Wi-Fi scan by the CYD: the service (running, linked) sees the request file and writes scan.json. */
static void wifi_scan(app_t *a) {
    long wait = strcmp(kv_get(&a->st, "setup", ""), "grove_wifi") ? SCAN_WAIT_MS : SCAN_BORROW_MS;
    snprintf(a->toast, sizeof a->toast, "Wi-Fi scan by the CYD...");
    a->toast_until = now_ms() + wait + 1000;
    app_draw(a);
    plat_present(&gfx_fb[0][0]);
    mkdirs(scan_req_path);
    int fd = open(scan_req_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd >= 0)
        close(fd);
    utimensat(AT_FDCWD, scan_req_path, NULL, 0); /* now, even if the file was there */
    long asked = mtime_ms(scan_req_path), until = now_ms() + wait;
    while (asked >= 0 && mtime_ms(scan_path) < asked && now_ms() < until)
        nanosleep(&(struct timespec){0, 200000000L}, NULL);
    FILE *f = asked >= 0 && mtime_ms(scan_path) >= asked ? fopen(scan_path, "r") : NULL;
    a->tools_show = 1;
    memset(a->scan, 0, sizeof a->scan);
    if (!f) {
        toast(a, a->active ? "Wi-Fi scan: no answer (is the CYD linked?)" : "Wi-Fi scan: start the service first");
        return;
    }
    char line[256], err[48] = "";
    int n = 0, total = 0;
    while (fgets(line, sizeof line, f)) {
        if (json_at(line, "error"))
            json_str(line, "error", err, sizeof err);
        if (!json_at(line, "bssid"))
            continue;
        total++;
        if (n < 4) { /* the service lists them strongest first */
            const char *ch = json_at(line, "channel"), *rssi = json_at(line, "rssi");
            json_str(line, "ssid", a->scan[n][0], sizeof a->scan[0][0]);
            if (!a->scan[n][0][0])
                snprintf(a->scan[n][0], sizeof a->scan[0][0], "(hidden)");
            snprintf(a->scan[n][1], sizeof a->scan[0][1], "ch %d  %d dBm", ch ? atoi(ch) : 0, rssi ? atoi(rssi) : 0);
            n++;
        }
    }
    fclose(f);
    char m[64];
    if (err[0])
        snprintf(m, sizeof m, "Wi-Fi scan: %s", err);
    else
        snprintf(m, sizeof m, "Wi-Fi scan: %d networks", total);
    toast(a, m);
    a->toast_until = now_ms() + 5000;
}

/* monitor.json: the counts and the file are on its first line; running only while the service keeps it fresh */
static void mon_load(app_t *a) {
    char line[1024] = "";
    FILE *f = fopen(mon_path, "r");
    if (f) {
        if (!fgets(line, sizeof line, f))
            line[0] = 0;
        fclose(f);
    }
    const char *r = json_at(line, "running");
    long age = mtime_ms(mon_path) < 0 ? -1 : (long)time(NULL) - mtime_ms(mon_path) / 1000;
    a->mon_running = r && !strncmp(r, "true", 4) && age >= 0 && age < 10;
    const char *v;
    a->mon_aps = (v = json_at(line, "ap_count")) ? atoi(v) : 0;
    a->mon_clients = (v = json_at(line, "client_count")) ? atoi(v) : 0;
    a->mon_alerts = (v = json_at(line, "alert_count")) ? atoi(v) : 0;
    a->mon_deauth = (v = json_at(line, "deauth_count")) ? atoi(v) : 0;
    char path[200];
    json_str(line, "file", path, sizeof path);
    const char *base = strrchr(path, '/');
    snprintf(a->mon_file, sizeof a->mon_file, "%.47s", base ? base + 1 : path);
    json_str(line, "error", a->mon_err, sizeof a->mon_err);
}

/* Enter: Off -> hop 60 s -> Off. The service takes the request file (it must run, linked by a cable). */
static void wifi_monitor(app_t *a) {
    mon_load(a);
    const char *req = a->mon_running ? "{\"stop\": true}\n" : "{\"hop\": true, \"seconds\": 60}\n";
    char tmp[300];
    snprintf(tmp, sizeof tmp, "%s.tmp", mon_req_path);
    mkdirs(mon_req_path);
    FILE *f = fopen(tmp, "w");
    if (!f || fputs(req, f) < 0 || fclose(f) || rename(tmp, mon_req_path)) {
        toast(a, "Wi-Fi monitor: could not write the request");
        return;
    }
    a->tools_show = 2;
    toast(a, !a->active ? "Wi-Fi monitor: start the service first"
             : a->mon_running ? "Wi-Fi monitor: stopping" : "Wi-Fi monitor: hopping 1-13 for 60 s (Wi-Fi link drops)");
    a->toast_until = now_ms() + 4000;
}

/* Setup goes through the service (it checks a switch to Wi-Fi first), once: Enter only cycles the shown choice and
   the last one is sent when Enter has rested SETUP_REST_MS (setup_tick), so nothing relinks through the ones between. */
static void setup_send(app_t *a) {
    const opt_t *o = &OPTS[ROW_SETUP];
    int i = a->setup_pick - 1;
    char req[128], r[1024], m[64];
    a->setup_pick = 0;
    kv_load(&a->set, settings_path);
    const char *cur = kv_get(&a->set, "setup", DEFAULT_VAL[ROW_SETUP]);
    if (!strcmp(cur, o->vals[i]))
        return; /* cycled back to what it is */
    if (!a->active) {
        toast(a, "Setup: start the service first");
        return;
    }
    int wifi = !strcmp(o->vals[i], "grove_wifi") || !strcmp(o->vals[i], "wifi");
    toast(a, wifi && (!strcmp(cur, "grove") || !strcmp(cur, "usb")) ? "Setup: checking the CYD joins Wi-Fi (up to 20 s)..."
                                                                     : "Setup: saving...");
    a->toast_until = now_ms() + SETUP_ASK_MS;
    app_draw(a);
    plat_present(&gfx_fb[0][0]);
    snprintf(req, sizeof req, "{\"cmd\":\"set\",\"key\":\"setup\",\"value\":\"%s\"}", o->vals[i]);
    int sock_err = appsock_ask(req, r, sizeof r, SETUP_ASK_MS);
    if (sock_err || !json_true(r)) {
        ask_failed(a, "Setup", r, sock_err);
        return;
    }
    kv_load(&a->set, settings_path);
    snprintf(m, sizeof m, "Setup: %s", o->names[i]);
    toast(a, m);
    a->toast_until = now_ms() + 3000;
}

static void setup_tick(app_t *a) {
    if (a->setup_pick && now_ms() >= a->setup_at)
        setup_send(a);
}

/* ---- Video: the service plays (video, video-state ...); this page chooses and controls ---- */
/* The strings of a JSON array under key, unescaped like json_str: each into out[i * w], up to max; their count. */
static int json_list(const char *line, const char *key, char *out, size_t w, int max) {
    const char *p = json_at(line, key);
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

/* Why Play is not possible now (the service's cant= entry "video: why"), or "" */
static void video_cant(const app_t *a, char *why, size_t n) {
    long upd = atol(kv_get(&a->st, "updated", "0"));
    snprintf(why, n, "%s", !a->active ? "service stopped" : !upd || time(NULL) - upd >= 10 ? "service not answering" : "");
    for (const char *p = why[0] ? "" : kv_get(&a->st, "cant", ""); *p;) {
        const char *e = strstr(p, " | ");
        size_t l = e ? (size_t)(e - p) : strlen(p);
        if (!strncmp(p, "video: ", 7) && l > 7) {
            snprintf(why, n, "%.*s", (int)(l - 7), p + 7);
            break;
        }
        if (!e)
            break;
        p = e + 3;
    }
}

static int video_playing(const app_t *a) { return !strcmp(a->vstate, "playing"); }

/* The service's word on the video (once a second while the page is shown), and the lists on the first visit */
static void video_poll(app_t *a) {
    static char r[4096];
    if (!a->vloaded && !appsock_ask("{\"cmd\":\"videos\"}", r, sizeof r, 250) && json_true(r)) {
        a->nvf = json_list(r, "files", &a->vfiles[0][0], sizeof a->vfiles[0], 16);
        if (a->vfile >= a->nvf)
            a->vfile = 0;
        if (!appsock_ask("{\"cmd\":\"sinks\"}", r, sizeof r, 1000) && json_true(r)) {
            json_str(r, "default", a->vdef, sizeof a->vdef);
            a->nvs = json_list(r, "sinks", &a->vsinks[0][0], sizeof a->vsinks[0], 8);
            if (a->vsink > a->nvs)
                a->vsink = 0;
            a->vloaded = 1;
        }
    }
    if (!a->active || appsock_ask("{\"cmd\":\"video-state\"}", r, sizeof r, 250) || !json_true(r)) {
        a->vstate[0] = a->vmsg[0] = 0;
        return;
    }
    const char *v;
    json_str(r, "state", a->vstate, sizeof a->vstate);
    json_str(r, "msg", a->vmsg, sizeof a->vmsg);
    a->vpaused = (v = json_at(r, "paused")) && !strncmp(v, "true", 4);
    a->vmuted = (v = json_at(r, "muted")) && !strncmp(v, "true", 4);
    a->vsound = !(v = json_at(r, "sound")) || strncmp(v, "false", 5);
    a->vvol = (v = json_at(r, "volume")) ? atoi(v) : 100;
    a->vpos = (v = json_at(r, "position_s")) ? atof(v) : 0;
    a->vlen = (v = json_at(r, "length_s")) && *v != 'n' ? atof(v) : -1; /* null: unknown */
}

static void video_fail(app_t *a, const char *reply, int sock_err) {
    if (sock_err)
        snprintf(a->verr, sizeof a->verr, "%.60s", reply);
    else
        json_str(reply, "err", a->verr, sizeof a->verr);
    if (!a->verr[0])
        snprintf(a->verr, sizeof a->verr, "refused");
    a->verr_until = now_ms() + 6000;
}

static void video_play(app_t *a) {
    static char req[3200], r[256], src[LINK_MAX + 8], e1[2600], e2[400];
    char why[96];
    video_cant(a, why, sizeof why);
    if (why[0])
        return video_fail(a, why, 1);
    if (a->vsrc == 1 && !a->nvf)
        return video_fail(a, "no files in ~/Videos", 1);
    if (a->vsrc == 2 && !a->link[0])
        return video_fail(a, "type a link first", 1);
    snprintf(src, sizeof src, "%s%s", a->vsrc == 1 ? "file:" : a->vsrc == 2 ? "url:" : "pattern",
             a->vsrc == 1 ? a->vfiles[a->vfile] : a->vsrc == 2 ? a->link : "");
    json_esc(e1, sizeof e1, src);
    json_esc(e2, sizeof e2, a->vsink ? a->vsinks[a->vsink - 1] : "");
    snprintf(req, sizeof req, "{\"cmd\":\"video\",\"source\":\"%s\",%s%s%s\"picture\":\"%s\",\"quality\":%d}", e1,
             a->vsink ? "\"sink\":\"" : "", e2, a->vsink ? "\"," : "", a->vfull ? "full" : "half", VQ[a->vq]);
    snprintf(a->vmsg, sizeof a->vmsg, "starting...");
    a->vstate[0] = 0;
    app_draw(a);
    plat_present(&gfx_fb[0][0]);
    int sock_err = appsock_ask(req, r, sizeof r, VIDEO_ASK_MS);
    if (sock_err || !json_true(r))
        video_fail(a, r, sock_err);
    video_poll(a);
}

/* A control that changes the playing video: toggles or steps, the service says if it can't (no sound output...) */
static void video_ctl(app_t *a, const char *req) {
    char r[256];
    int sock_err = appsock_ask(req, r, sizeof r, 2000);
    if (sock_err || !json_true(r))
        video_fail(a, r, sock_err);
    video_poll(a);
}

/* The Video rows: Enter/Bksp go forward/back through the choices (step) */
static void video_change(app_t *a, int row, int step) {
    if (row == ROW_V_SOURCE)
        a->vsrc = (a->vsrc + step + 3) % 3;
    else if (row == ROW_V_FILE && a->nvf)
        a->vfile = (a->vfile + step + a->nvf) % a->nvf;
    else if (row == ROW_V_LINK) {
        if (step > 0) {
            a->edit = 3;
            snprintf(a->text, sizeof a->text, "%s", a->link);
        }
    } else if (row == ROW_V_SOUND)
        a->vsink = (a->vsink + step + a->nvs + 1) % (a->nvs + 1);
    else if (row == ROW_V_PICTURE)
        a->vfull = !a->vfull;
    else if (row == ROW_V_QUALITY)
        a->vq = (a->vq + step + NVQ) % NVQ;
    else if (row == ROW_V_PLAY) {
        if (step < 0)
            return;
        if (video_playing(a))
            video_ctl(a, "{\"cmd\":\"video-stop\"}");
        else
            video_play(a);
    } else if (step < 0 && row != ROW_V_VOLUME)
        return;
    else if (row == ROW_V_PAUSE)
        video_ctl(a, "{\"cmd\":\"video-pause\"}");
    else if (row == ROW_V_MUTE)
        video_ctl(a, "{\"cmd\":\"video-mute\"}");
    else if (row == ROW_V_VOLUME)
        video_ctl(a, step > 0 ? "{\"cmd\":\"video-volume\",\"step\":1}" : "{\"cmd\":\"video-volume\",\"step\":-1}");
}

/* ---- Screens: Apps mode, what each screen runs, the keyboard, close and open (the service decides all of it) ---- */
/* The service's word on the screens (once a second while the page is shown) */
static void screens_parse(app_t *a, const char *r);
static void screens_poll(app_t *a) {
    static char r[8192]; /* 40 apps of 63 + 47 characters: about 6 KB */
    a->scr_ok = 0;
    if (appsock_ask("{\"cmd\":\"screens\"}", r, sizeof r, 500) || !json_true(r))
        return;
    screens_parse(a, r);
}

static void screens_parse(app_t *a, const char *r) {
    const char *v, *p;
    a->scr_ok = 1;
    a->scr_apps = (v = json_at(r, "apps_mode")) && !strncmp(v, "true", 4);
    char kb[8];
    json_str(r, "keyboard", kb, sizeof kb);
    a->scr_kb_cyd = !strcmp(kb, "cyd");
    a->scr_top[0] = a->scr_cp0[0] = 0;
    if ((p = json_at(r, "top"))) {
        json_str(p, "app", a->scr_top, sizeof a->scr_top);
        a->scr_frozen = (v = json_at(p, "frozen")) && !strncmp(v, "true", 4);
    }
    if ((p = json_at(r, "cp0")))
        json_str(p, "app", a->scr_cp0, sizeof a->scr_cp0);
    json_str(r, "error", a->scr_err, sizeof a->scr_err);
    /* shortcut: SCR_MAX apps of 63 characters, and the whole reply in 8192 bytes (a longer one is an error here); the
       jbweb page has no such limit. Upgrade: a bigger reply buffer (appsock) and a longer list. */
    const char *end = strstr(r, "\"error\": ");
    a->nscr = 0;
    if ((p = json_at(r, "apps")))
        for (const char *nx; a->nscr < SCR_MAX && (nx = json_at(p, "id")) && (!end || nx < end); p = nx) {
            json_str(p, "id", a->scr_list[a->nscr][0], sizeof a->scr_list[0][0]);
            json_str(nx, "name", a->scr_list[a->nscr][1], sizeof a->scr_list[0][1]);
            if (a->scr_list[a->nscr][0][0])
                a->nscr++;
        }
    if (a->scr_pick >= a->nscr)
        a->scr_pick = 0;
}

/* One call to the service; a refusal ("Close Notes on the CYD first", "Apps mode isn't on") is the toast */
static void screens_ask(app_t *a, const char *what, const char *req) {
    char r[512];
    int sock_err = appsock_ask(req, r, sizeof r, SCREENS_ASK_MS);
    if (sock_err || !json_true(r))
        ask_failed(a, what, r, sock_err);
    screens_poll(a);
}

static void screens_change(app_t *a, int row, int step) {
    char req[256];
    if (row == ROW_S_OPEN && step < 0) { /* Bksp: the next app in the list */
        if (a->nscr)
            a->scr_pick = (a->scr_pick + 1) % a->nscr;
        return;
    }
    if (step < 0 || row == ROW_S_CP0 || row == ROW_S_CYD)
        return;
    if (row == ROW_S_APPS) {
        const char *to = a->scr_apps ? a->prev_mode[0] ? a->prev_mode : "mirror" : "apps";
        if (!a->scr_apps) { /* what to go back to; shortcut: forgotten when this app is restarted in Apps mode (then Mirror) */
            kv_load(&a->set, settings_path);
            snprintf(a->prev_mode, sizeof a->prev_mode, "%.15s", kv_get(&a->set, "mode", "mirror"));
            if (!strcmp(a->prev_mode, "apps"))
                a->prev_mode[0] = 0;
        }
        snprintf(req, sizeof req, "{\"cmd\":\"set\",\"key\":\"mode\",\"value\":\"%s\"}", to);
        screens_ask(a, "Apps mode", req);
        return;
    }
    if (row == ROW_S_KEYS) {
        screens_ask(a, "Keyboard", "{\"cmd\":\"screens-keyboard\",\"to\":\"toggle\"}");
        return;
    }
    if (row == ROW_S_OPEN) {
        if (!a->nscr)
            return toast(a, "No apps to open");
        char e[140];
        json_esc(e, sizeof e, a->scr_list[a->scr_pick][0]);
        snprintf(req, sizeof req, "{\"cmd\":\"screens-open\",\"id\":\"%s\"}", e);
        screens_ask(a, "Open", req);
        return;
    }
    /* move and the closes lose what the app hadn't saved: the second press within CONFIRM_MS does it */
    if (a->scr_confirm != row || now_ms() > a->scr_confirm_until) {
        a->scr_confirm = row;
        a->scr_confirm_until = now_ms() + CONFIRM_MS;
        toast(a, "Press again: unsaved work is lost");
        a->toast_until = a->scr_confirm_until;
        return;
    }
    a->scr_confirm = 0;
    if (row == ROW_S_MOVE)
        screens_ask(a, "Open on the CYD", "{\"cmd\":\"screens-move-up\"}");
    else
        screens_ask(a, "Close",
                    row == ROW_S_CLOSE_CP0 ? "{\"cmd\":\"screens-close\",\"which\":\"cp0\"}"
                    : row == ROW_S_CLOSE_CYD ? "{\"cmd\":\"screens-close\",\"which\":\"cyd\"}"
                                             : "{\"cmd\":\"screens-close\",\"which\":\"both\"}");
}

static void change(app_t *a, int row, int step) {
    char why[96], m[128];
    const char *cap = row == ROW_MONITOR ? "monitor" : row == ROW_SCAN ? "scan" : row == ROW_BENCH ? "bench"
                      : row == ROW_FIRMWARE ? "firmware" : NULL;
    if (cap && step > 0 && !(row == ROW_MONITOR && a->mon_running) && !cap_ok(a, cap, why, sizeof why)) {
        snprintf(m, sizeof m, "%s: %s", row == ROW_MONITOR ? "Wi-Fi monitor" : row == ROW_SCAN ? "Wi-Fi scan"
                                        : row == ROW_BENCH ? "Benchmark" : "Firmware", why);
        toast(a, m); /* a stopped monitor can't be stopped here; a running one always can */
        a->toast_until = now_ms() + 5000;
        return;
    }
    if (row >= ROW_S_APPS) {
        screens_change(a, row, step);
        return;
    }
    if (row >= ROW_V_SOURCE) {
        video_change(a, row, step);
        return;
    }
    if (row == ROW_MONITOR) {
        if (step > 0)
            wifi_monitor(a);
        return;
    }
    if (row == ROW_SCAN) {
        if (step > 0)
            wifi_scan(a);
        return;
    }
    if (row == ROW_WIFI_NET) {
        kv_load(&a->set, settings_path);
        if (step > 0 && !strcmp(kv_get(&a->set, "setup", ""), "wifi")) { /* as the service says: no cable to hand it over */
            toast(a, "Plug the CYD in by Grove or USB to give it a new network");
            a->toast_until = now_ms() + 5000;
        } else if (step > 0) {
            a->edit = 1;
            snprintf(a->text, sizeof a->text, "%s", kv_get(&a->set, "wifi_ssid", ""));
        }
        return;
    }
    if (row == ROW_BENCH) {
        if (step > 0) {
            benchmark(a);
            a->tools_show = 0;
        }
        return;
    }
    if (row == ROW_FIRMWARE) {
        if (step > 0)
            update_firmware(a);
        return;
    }
    if (row == ROW_SERVICE) {
        sh_ok(a->active ? "systemctl --user stop " UNIT : "systemctl --user start " UNIT);
        toast(a, a->active ? "Service stopped" : "Service started");
        refresh(a, 1);
        return;
    }
    if (row == ROW_BOOT) {
        sh_ok(a->enabled ? "systemctl --user disable " UNIT " >/dev/null 2>&1"
                         : "systemctl --user enable " UNIT " >/dev/null 2>&1");
        toast(a, a->enabled ? "Won't start at boot" : "Starts at boot");
        refresh(a, 1);
        return;
    }
    const opt_t *o = &OPTS[row];
    int n = 0;
    while (n < 7 && o->vals[n]) n++;
    kv_load(&a->set, settings_path); /* what the service saved meanwhile (its Wi-Fi token, the CYD's address) stays */
    if (row == ROW_SETUP) {
        int i = ((a->setup_pick ? a->setup_pick - 1 : opt_index(o, kv_get(&a->set, o->key, DEFAULT_VAL[row]))) + step + n) % n;
        char m[64];
        a->setup_pick = i + 1;
        a->setup_at = now_ms() + SETUP_REST_MS;
        snprintf(m, sizeof m, "Setup: %s (Enter: next)", o->names[i]);
        toast(a, m);
        a->toast_until = a->setup_at;
        return;
    }
    int i = (opt_index(o, kv_get(&a->set, o->key, DEFAULT_VAL[row])) + step + n) % n;
    kv_set(&a->set, o->key, o->vals[i]);
    if (kv_save(&a->set, settings_path))
        toast(a, "Could not save the settings");
    else {
        char m[64];
        snprintf(m, sizeof m, "%s: %s", o->label, o->names[i]);
        toast(a, m);
    }
}

/* typing the Wi-Fi network: name, then password; saved when Enter ends the password */
static void edit_key(app_t *a, const key_t_ *k) {
    size_t len = strlen(a->text), max = a->edit == 1 ? 32 : a->edit == 3 ? LINK_MAX : 64;
    if (k->kind == KEY_QUIT || k->kind == KEY_BACK) {
        toast(a, a->edit == 3 ? "Link not changed" : "Wi-Fi network not changed");
        a->edit = 0;
    } else if (k->kind == KEY_BKSP) {
        if (len)
            a->text[len - 1] = 0;
    } else if (k->kind == KEY_OK && a->edit == 3) {
        snprintf(a->link, sizeof a->link, "%.*s", LINK_MAX, a->text);
        a->edit = 0;
        toast(a, a->link[0] ? "Link set" : "Link cleared");
    } else if (k->kind == KEY_OK && a->edit == 1 && len) {
        snprintf(a->ssid, sizeof a->ssid, "%.32s", a->text);
        snprintf(a->text, sizeof a->text, "%s", strcmp(a->ssid, kv_get(&a->set, "wifi_ssid", "")) ? ""
                                                     : kv_get(&a->set, "wifi_pass", ""));
        a->edit = 2;
    } else if (k->kind == KEY_OK) { /* the password, or an empty name: no network */
        if (a->edit == 1)
            a->ssid[0] = a->text[0] = 0;
        a->edit = 0;
        kv_load(&a->set, settings_path);
        kv_set(&a->set, "wifi_ssid", a->ssid);
        kv_set(&a->set, "wifi_pass", a->text);
        toast(a, kv_save(&a->set, settings_path) ? "Could not save the settings"
                 : a->ssid[0] ? "Wi-Fi network saved: the CYD gets it over the cable" : "Wi-Fi network cleared");
    } else if (k->ch >= ' ' && k->ch <= '~' && len < max) { /* a typed key, or ; . , / (also arrows) */
        a->text[len] = k->ch;
        a->text[len + 1] = 0;
    }
}

static void app_key(app_t *a, const key_t_ *k) {
    int rows[MAXROWS], n = page_rows(a->page, a->vsrc, rows), *sel = &a->sel[a->page];
    char c = k->kind == KEY_CHAR ? k->ch : 0;
    if (k->kind != KEY_OK || rows[*sel] != a->scr_confirm) /* any other key (or row) cancels a pending "press again" */
        a->scr_confirm = 0;
    if (a->edit) {
        edit_key(a, k);
    } else if (k->kind == KEY_QUIT || k->kind == KEY_BACK) {
        a->quit = 1;
    } else if (k->kind == KEY_NEXT || c == '/' || c == 'c') {
        a->page = (a->page + 1) % NPAGES;
    } else if (k->kind == KEY_PREV || c == ',' || c == 'z') {
        a->page = (a->page + NPAGES - 1) % NPAGES;
    } else if (k->kind == KEY_UP_ || c == ';' || c == 'f') {
        *sel = (*sel + n - 1) % n;
    } else if (k->kind == KEY_DOWN_ || c == '.' || c == 'x') {
        *sel = (*sel + 1) % n;
    } else if (k->kind == KEY_OK) {
        change(a, rows[*sel], 1);
    } else if (k->kind == KEY_BKSP) {
        change(a, rows[*sel], -1);
    }
}

/* ---- drawing ---- */
static int fh;

static void draw_row(int y, const char *label, const char *value, uint16_t vc, int selected) {
    if (selected) {
        gfx_rect(4, y - 2, GFX_W - 8, fh + 4, C_PANEL);
        gfx_rect(4, y - 2, 3, fh + 4, C_ACCENT);
    }
    gfx_text(FONT_SMALL, 12, y, label, selected ? C_TEXT : C_DIM, 150);
    gfx_text_r(FONT_SMALL, GFX_W - 12, y, value, vc);
}

/* Tools: the last benchmark, as the service measured it */
static void draw_bench(const app_t *a, int y) {
    if (!a->bench[0][0]) {
        gfx_text(FONT_SMALL, 12, y, "Whole screens over the link.", C_DIM, GFX_W - 24);
        return;
    }
    draw_row(y, "Speed", a->bench[0], C_GREEN, 0);
    draw_row(y + fh + 2, "Ping", a->bench[1], C_GREEN, 0);
}

/* Tools: the last scan's strongest networks */
static void draw_scan(const app_t *a, int y) {
    if (!a->scan[0][0][0]) {
        gfx_text(FONT_SMALL, 12, y, "No networks.", C_DIM, GFX_W - 24);
        return;
    }
    for (int i = 0; i < 4 && a->scan[i][0][0]; i++, y += fh + 2)
        draw_row(y, a->scan[i][0], a->scan[i][1], C_GREEN, 0);
}

/* Tools: the monitor's counts and its capture file (the last one, once it has stopped) */
static void draw_monitor(const app_t *a, int y) {
    char v[64];
    if (a->mon_err[0] && !a->mon_running) {
        gfx_text(FONT_SMALL, 12, y, a->mon_err, C_AMBER, GFX_W - 24);
        return;
    }
    if (!a->mon_file[0]) {
        gfx_text(FONT_SMALL, 12, y, "Listen only: 2.4 GHz, headers.", C_DIM, GFX_W - 24);
        return;
    }
    snprintf(v, sizeof v, "%d APs, %d clients", a->mon_aps, a->mon_clients);
    draw_row(y, a->mon_running ? "Hearing" : "Heard", v, C_GREEN, 0);
    y += fh + 2;
    snprintf(v, sizeof v, "%d alerts, %d deauth", a->mon_alerts, a->mon_deauth);
    draw_row(y, "Alerts", v, a->mon_alerts ? C_RED : C_GREEN, 0);
    y += fh + 2;
    draw_row(y, "File", a->mon_file, C_DIM, 0);
}

/* The service's text for the screen: ASCII only (the font has no more), cut with "..." to px pixels. */
static void fit(char *out, size_t n, const char *s, int px) {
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

static void draw_line(int y, const char *label, const char *value, uint16_t vc) {
    char v[96];
    fit(v, sizeof v, value, GFX_W - 88);
    gfx_text(FONT_SMALL, 12, y, label, C_DIM, 66);
    gfx_text(FONT_SMALL, 80, y, v, vc, GFX_W - 88);
}

/* Status: the service's four lines (connected, powered, can, can't) and what it is doing now */
static void draw_status(const app_t *a, int y) {
    const kv_t *s = &a->st;
    const char *state = kv_get(s, "state", ""), *busy = kv_get(s, "busy", "none");
    char v[256];
    long upd = atol(kv_get(s, "updated", "0"));
    int fresh = a->active && upd && time(NULL) - upd < 10, linked = fresh && !strcmp(state, "linked"), step = fh + 2;
    if (!a->active)
        draw_line(y, "Connected", "service stopped", C_DIM);
    else if (!fresh)
        draw_line(y, "Connected", "looking for it...", C_AMBER);
    else
        draw_line(y, "Connected", kv_get(s, "connected", state), linked ? C_GREEN : C_AMBER);
    y += step;
    draw_line(y, "Powered", fresh ? kv_get(s, "powered", "-") : "-", fresh ? C_TEXT : C_DIM);
    y += step;
    v[0] = 0; /* no Video row in this app: its entries stay out of the lines */
    for (const char *p = fresh ? kv_get(s, "can", "") : ""; *p;) {
        const char *e = p + strcspn(p, ",");
        if (strncmp(p, "video", 5) || (p[5] != ',' && p[5] != ' ' && p[5]))
            snprintf(v + strlen(v), sizeof v - strlen(v), "%s%.*s", v[0] ? " " : "", (int)(e - p), p);
        p = *e ? e + 1 : e;
    }
    draw_line(y, "Can", v[0] ? v : "-", v[0] ? C_GREEN : C_DIM);
    y += step;
    char first[200] = "";
    int more = 0;
    for (const char *p = fresh ? kv_get(s, "cant", "") : ""; *p;) { /* "name: why | name: why": the first, then how many more */
        const char *e = strstr(p, " | ");
        size_t l = e ? (size_t)(e - p) : strlen(p);
        if (strncmp(p, "video:", 6)) {
            if (!first[0])
                snprintf(first, sizeof first, "%.*s", (int)l, p);
            else
                more++;
        }
        if (!e)
            break;
        p = e + 3;
    }
    if (more) { /* the count stays visible when the reason is cut */
        char tail[16], cut[96];
        snprintf(tail, sizeof tail, " (+%d)", more);
        fit(cut, sizeof cut, first, GFX_W - 88 - (int)strlen(tail) * gfx_font_w(FONT_SMALL));
        snprintf(v, sizeof v, "%s%s", cut, tail);
    } else
        snprintf(v, sizeof v, "%s", first);
    draw_line(y, "Can't", v[0] ? v : "-", v[0] ? C_AMBER : C_DIM);
    y += step;
    if (!fresh)
        draw_line(y, "Now", "-", C_DIM);
    else if (!strcmp(busy, "video"))
        draw_line(y, "Now", "video test running", C_GREEN);
    else if (strcmp(busy, "none") && *busy) {
        snprintf(v, sizeof v, "%s running", !strcmp(busy, "bench") ? "benchmark" : busy);
        draw_line(y, "Now", v, C_AMBER);
    } else if (linked) {
        snprintf(v, sizeof v, "%s fps, %s KB/s, %s errors", kv_get(s, "fps", "0"), kv_get(s, "kbs", "0"),
                 kv_get(s, "errors", "0"));
        draw_line(y, "Now", v, C_TEXT);
    } else
        draw_line(y, "Now", "-", C_DIM);
}

/* A Tools row: its value, or why the CYD can't do it now (dimmed) */
static void tool_row(const app_t *a, int y, const char *label, const char *cap, const char *val, uint16_t vc, int sel) {
    char why[96], v[96];
    if (cap_ok(a, cap, why, sizeof why))
        draw_row(y, label, val, vc, sel);
    else {
        fit(v, sizeof v, why, GFX_W - 24 - 7 * (int)strlen(label) - 12);
        draw_row(y, label, v, C_DIM, sel);
    }
}

/* "M:SS / M:SS - vol N %" (paused, muted: as the CYD's bar says), or the service's message / state */
static void video_status(const app_t *a, char *out, size_t n) {
    char t[96], len[32] = "";
    if (a->verr_until > now_ms())
        snprintf(out, n, "%s", a->verr);
    else if (a->vmsg[0])
        snprintf(out, n, "%s%s%s", video_playing(a) ? "" : a->vstate, video_playing(a) ? "" : ": ", a->vmsg);
    else if (!video_playing(a))
        snprintf(out, n, "%s", a->vstate[0] ? a->vstate : "no video");
    else {
        if (a->vlen >= 0)
            snprintf(len, sizeof len, " / %d:%02d", (int)a->vlen / 60, (int)a->vlen % 60);
        if (!a->vsound)
            snprintf(t, sizeof t, "no sound");
        else if (a->vmuted)
            snprintf(t, sizeof t, "muted");
        else
            snprintf(t, sizeof t, "vol %d %%", a->vvol);
        snprintf(out, n, "%s%d:%02d%s - %s", a->vpaused ? "paused " : "", (int)a->vpos / 60, (int)a->vpos % 60, len, t);
    }
}

/* One Video row */
static void video_row(const app_t *a, int y, int r, int sel) {
    char v[96], why[96];
    int playing = video_playing(a);
    if (r == ROW_V_SOURCE)
        draw_row(y, "Source", a->vsrc == 1 ? "File" : a->vsrc == 2 ? "Link" : "Test pattern", C_ACCENT, sel);
    else if (r == ROW_V_FILE) {
        fit(v, sizeof v, a->nvf ? a->vfiles[a->vfile] : "none in ~/Videos", GFX_W - 24 - 7 * 6 - 12);
        draw_row(y, "File", v, a->nvf ? C_ACCENT : C_DIM, sel);
    } else if (r == ROW_V_LINK) {
        size_t l = strlen(a->link);
        if (!l)
            snprintf(v, sizeof v, "Enter: type");
        else
            snprintf(v, sizeof v, "%s%s", l > 32 ? "..." : "", a->link + (l > 32 ? l - 32 : 0)); /* the end shows */
        draw_row(y, "Link", v, l ? C_ACCENT : C_DIM, sel);
    } else if (r == ROW_V_SOUND) {
        const char *s = a->vsink ? a->vsinks[a->vsink - 1] : "Off";
        char name[72];
        snprintf(name, sizeof name, "%s%s", s, a->vsink && !strcmp(s, a->vdef) ? " (default)" : "");
        fit(v, sizeof v, name, GFX_W - 24 - 7 * 6 - 12);
        draw_row(y, "Sound", v, C_ACCENT, sel);
    } else if (r == ROW_V_PICTURE)
        draw_row(y, "Picture", a->vfull ? "Full" : "Half", C_ACCENT, sel);
    else if (r == ROW_V_QUALITY) {
        snprintf(v, sizeof v, "%d", VQ[a->vq]);
        draw_row(y, "Quality", v, C_ACCENT, sel);
    } else if (r == ROW_V_PLAY) {
        video_cant(a, why, sizeof why);
        if (playing)
            draw_row(y, "Play / Stop", "Enter: stop", C_GREEN, sel);
        else if (why[0]) {
            fit(v, sizeof v, why, GFX_W - 24 - 7 * 11 - 12);
            draw_row(y, "Play / Stop", v, C_DIM, sel);
        } else
            draw_row(y, "Play / Stop", "Enter: play", C_ACCENT, sel);
    } else if (r == ROW_V_PAUSE)
        draw_row(y, "Pause", a->vpaused && playing ? "Paused (Enter: resume)" : "Enter: pause", playing ? C_ACCENT : C_DIM, sel);
    else if (r == ROW_V_MUTE)
        draw_row(y, "Mute", a->vmuted && playing ? "Muted (Enter: unmute)" : "Enter: mute", playing ? C_ACCENT : C_DIM, sel);
    else {
        snprintf(v, sizeof v, "Bksp -  %d %%  + Enter", playing ? a->vvol : 100);
        draw_row(y, "Volume", v, playing ? C_ACCENT : C_DIM, sel);
    }
}

/* One Screens row */
static void screens_row(const app_t *a, int y, int r, int sel) {
    char v[96];
    const char *top = a->scr_frozen ? "Frozen (CYD lost)" : a->scr_top[0] ? a->scr_top : "List";
    if (!a->active || !a->scr_ok) {
        const char *l = r == ROW_S_APPS ? "Apps on the CYD" : r == ROW_S_CP0 ? "cp0" : r == ROW_S_CYD ? "CYD"
                      : r == ROW_S_KEYS ? "Keyboard" : r == ROW_S_MOVE ? "Open cp0 app on CYD"
                      : r == ROW_S_CLOSE_CP0 ? "Close cp0 app" : r == ROW_S_CLOSE_CYD ? "Close CYD app"
                      : r == ROW_S_CLOSE_BOTH ? "Close both" : "Open on the CYD";
        draw_row(y, l, !a->active ? "service stopped" : "no answer", C_DIM, sel);
    } else if (r == ROW_S_APPS)
        draw_row(y, "Apps on the CYD", a->scr_apps ? "On" : "Off", a->scr_apps ? C_GREEN : C_DIM, sel);
    else if (r == ROW_S_CP0) {
        fit(v, sizeof v, a->scr_cp0[0] ? a->scr_cp0 : "Launcher", GFX_W - 24 - 7 * 4 - 12);
        draw_row(y, "cp0", v, a->scr_cp0[0] ? C_TEXT : C_DIM, sel);
    } else if (r == ROW_S_CYD) {
        fit(v, sizeof v, a->scr_apps ? top : "Apps mode is off", GFX_W - 24 - 7 * 4 - 12);
        draw_row(y, "CYD", v, a->scr_apps && a->scr_top[0] ? C_TEXT : C_DIM, sel);
    } else if (r == ROW_S_KEYS)
        draw_row(y, "Keyboard", a->scr_kb_cyd ? "CYD (Enter: cp0)" : "cp0 (Enter: CYD)", C_ACCENT, sel);
    else if (r == ROW_S_OPEN) {
        if (!a->nscr)
            draw_row(y, "Open on the CYD", "no apps", C_DIM, sel);
        else {
            fit(v, sizeof v, a->scr_list[a->scr_pick][1][0] ? a->scr_list[a->scr_pick][1] : a->scr_list[a->scr_pick][0],
                GFX_W - 24 - 7 * 15 - 12);
            draw_row(y, "Open on the CYD", v, C_ACCENT, sel);
        }
    } else {
        const char *l = r == ROW_S_MOVE ? "Open cp0 app on CYD" : r == ROW_S_CLOSE_CP0 ? "Close cp0 app"
                      : r == ROW_S_CLOSE_CYD ? "Close CYD app" : "Close both";
        draw_row(y, l, a->scr_confirm == r && a->scr_confirm_until > now_ms() ? "Press again" : "Enter", C_ACCENT, sel);
    }
}

static void app_draw(const app_t *a) {
    fh = gfx_font_h(FONT_SMALL);
    gfx_clear(C_BG);
    /* header: title and page tabs */
    gfx_rect(0, 0, GFX_W, 18, C_PANEL);
    int x = GFX_W - 4; /* seven tabs fill the header: no title */
    for (int p = NPAGES - 1; p >= 0; p--) {
        int w = (int)strlen(TAB_NAMES[p]) * gfx_font_w(FONT_SMALL) + 5;
        x -= w;
        if (p == a->page)
            gfx_rect(x, 1, w - 2, 16, C_ACCENT);
        gfx_text(FONT_SMALL, x + 2, 3, TAB_NAMES[p], p == a->page ? C_BG : C_DIM, w);
    }
    int rows[MAXROWS], n = page_rows(a->page, a->vsrc, rows), y = 26;
    if (a->page == P_STATUS) {
        y = 22;
        draw_status(a, y);
        y += 5 * (fh + 2) + 6;
        gfx_rect(8, y - 4, GFX_W - 16, 1, C_LINE);
    }
    int step = a->page == P_TOOLS ? fh + 4 : fh + 8; /* Tools: room for the results below */
    if (y + n * step > GFX_H - 18) /* six rows: closer together */
        step = (GFX_H - 18 - y) / n;
    int i0 = 0, imax = n;
    if (a->page == P_VIDEO || a->page == P_SCREENS) { /* the rows scroll (the status line takes the last one) */
        y = 22;
        step = fh + 2;
        i0 = a->sel[a->page] > 6 ? a->sel[a->page] - 6 : 0;
        imax = i0 + 7 < n ? i0 + 7 : n;
    }
    for (int i = i0; i < imax; i++) {
        int r = rows[i];
        const char *val;
        uint16_t vc = C_ACCENT;
        if (r == ROW_SERVICE) {
            val = a->active ? "Running" : "Stopped";
            vc = a->active ? C_GREEN : C_RED;
            draw_row(y, "Service", val, vc, a->sel[a->page] == i);
        } else if (r == ROW_WIFI_NET) {
            char v[64];
            const char *ssid = kv_get(&a->set, "wifi_ssid", ""), *st = kv_get(&a->st, "wifi_state", "");
            if (!*ssid)
                snprintf(v, sizeof v, "Enter: set");
            else
                snprintf(v, sizeof v, "%.32s%s%s", ssid, *st && strcmp(st, "off") ? ", " : "",
                         strcmp(st, "off") ? st : "");
            draw_row(y, "Wi-Fi network", v, *ssid ? C_ACCENT : C_DIM, a->sel[a->page] == i);
        } else if (r == ROW_BENCH) {
            tool_row(a, y, "Benchmark", "bench", "Enter: run (4 s)", C_ACCENT, a->sel[a->page] == i);
        } else if (r == ROW_SCAN) {
            tool_row(a, y, "Wi-Fi scan", "scan", "Enter: scan", C_ACCENT, a->sel[a->page] == i);
        } else if (r == ROW_MONITOR) {
            if (a->mon_running) /* stopping always works */
                draw_row(y, "Wi-Fi monitor", "Hop 60 s (Enter: off)", C_GREEN, a->sel[a->page] == i);
            else
                tool_row(a, y, "Wi-Fi monitor", "monitor", "Off (Enter: hop 60 s)", C_ACCENT, a->sel[a->page] == i);
        } else if (r == ROW_FIRMWARE) {
            char fw[24], v[64];
            bundled_fw(fw, sizeof fw);
            const char *bund = a->fwr_ok ? a->fwr_bundled : fw, *cur = a->fwr_ok ? a->fwr_fw : kv_get(&a->st, "fw", "");
            if (!*bund)
                draw_row(y, "CYD firmware", "none in the package", C_DIM, a->sel[a->page] == i);
            else if (*cur && !strcmp(cur, bund))
                draw_row(y, "CYD firmware", (snprintf(v, sizeof v, "%s (up to date)", bund), v), C_GREEN,
                         a->sel[a->page] == i);
            else {
                /* shortened: "Update the CYD for a seamless Apps mode" doesn't fit the row */
                snprintf(v, sizeof v, "Enter: install %s", bund);
                if (*cur && fw_before_bar(cur))
                    snprintf(v, sizeof v, "Update: seamless Apps mode");
                tool_row(a, y, "CYD firmware", "firmware", v, C_AMBER, a->sel[a->page] == i);
            }
        } else if (r >= ROW_S_APPS) {
            screens_row(a, y, r, a->sel[a->page] == i);
        } else if (r >= ROW_V_SOURCE) {
            video_row(a, y, r, a->sel[a->page] == i);
        } else if (r == ROW_BOOT) {
            draw_row(y, "Start at boot", a->enabled ? "On" : "Off", a->enabled ? C_GREEN : C_DIM,
                     a->sel[a->page] == i);
        } else {
            const opt_t *o = &OPTS[r];
            int pick = r == ROW_SETUP && a->setup_pick;
            val = o->names[pick ? a->setup_pick - 1 : opt_index(o, kv_get(&a->set, o->key, DEFAULT_VAL[r]))];
            draw_row(y, o->label, val, pick ? C_YELLOW : vc, a->sel[a->page] == i);
        }
        y += step;
    }
    if (a->page == P_TOOLS) {
        gfx_rect(8, y, GFX_W - 16, 1, C_LINE);
        if (a->tools_show == 2)
            draw_monitor(a, y + 4);
        else if (a->tools_show)
            draw_scan(a, y + 4);
        else
            draw_bench(a, y + 4);
    }
    if (a->page == P_VIDEO) {
        char v[160], f[96];
        video_status(a, v, sizeof v);
        fit(f, sizeof f, v, GFX_W - 24);
        gfx_rect(8, GFX_H - 18 - fh - 4, GFX_W - 16, 1, C_LINE);
        gfx_text(FONT_SMALL, 12, GFX_H - 18 - fh, f, a->verr_until > now_ms() ? C_AMBER : C_TEXT, GFX_W - 24);
    }
    if (a->page == P_SCREENS) { /* the service's error, or where a move goes */
        char f[96];
        fit(f, sizeof f, a->scr_err[0] ? a->scr_err : "Bksp: next app in the list", GFX_W - 24);
        gfx_rect(8, GFX_H - 18 - fh - 4, GFX_W - 16, 1, C_LINE);
        gfx_text(FONT_SMALL, 12, GFX_H - 18 - fh, f, a->scr_err[0] ? C_AMBER : C_DIM, GFX_W - 24);
    }
    if (a->edit) { /* typing: a box over the page */
        char t[80];
        int bx = 10, by = 50, bw = GFX_W - 20;
        gfx_rect(bx, by, bw, 3 * fh + 26, C_PANEL);
        gfx_rect(bx, by, bw, 1, C_ACCENT);
        gfx_text(FONT_SMALL, bx + 8, by + 6, a->edit == 1 ? "Wi-Fi network name (SSID)" : a->edit == 3 ? "Video link" : "Wi-Fi password",
                 C_YELLOW, bw - 16);
        gfx_rect(bx + 6, by + fh + 12, bw - 12, fh + 6, C_BG);
        size_t len = strlen(a->text), fit = (size_t)((bw - 24) / gfx_font_w(FONT_SMALL)) - 1;
        snprintf(t, sizeof t, "%s_", len > fit ? a->text + len - fit : a->text); /* the end shows as it grows */
        gfx_text(FONT_SMALL, bx + 10, by + fh + 15, t, C_TEXT, bw - 20);
        gfx_text(FONT_SMALL, bx + 8, by + 2 * fh + 22, a->edit == 1 ? "Empty: no network" : a->edit == 3 ? "Enter: set  (up to 400 characters)" : "Empty: an open network",
                 C_DIM, bw - 16);
    }
    /* footer: a hint, or what just changed */
    gfx_rect(0, GFX_H - 16, GFX_W, 16, C_PANEL);
    if (a->edit)
        gfx_text(FONT_SMALL, 6, GFX_H - 14, "type  Bksp delete  Enter next/save  Esc cancel", C_DIM, GFX_W - 12);
    else if (a->toast_until > now_ms())
        gfx_text(FONT_SMALL, 6, GFX_H - 14, a->toast, C_YELLOW, GFX_W - 12);
    else
        gfx_text(FONT_SMALL, 6, GFX_H - 14, "<>page ^v row Enter change Esc exit", C_DIM, GFX_W - 66);
    if (!a->edit && a->toast_until <= now_ms())
        gfx_text_r(FONT_SMALL, GFX_W - 6, GFX_H - 14, "v" APP_VERSION, C_DIM);
}

static volatile sig_atomic_t stop;
static void on_signal(int s) {
    (void)s;
    stop = 1;
}

static void paths(void) {
    const char *home = getenv("HOME");
    const char *cfg = getenv("XDG_CONFIG_HOME"), *cache = getenv("XDG_CACHE_HOME");
    char base[200];
    snprintf(base, sizeof base, "%s/.config", home ? home : "/home/pi");
    snprintf(settings_path, sizeof settings_path, "%s/cydscreen/settings.conf", cfg && *cfg ? cfg : base);
    snprintf(base, sizeof base, "%s/.cache", home ? home : "/home/pi");
    snprintf(status_path, sizeof status_path, "%s/cydscreen/status", cache && *cache ? cache : base);
    snprintf(scan_req_path, sizeof scan_req_path, "%s/cydscreen/scan.request", cache && *cache ? cache : base);
    snprintf(scan_path, sizeof scan_path, "%s/cydscreen/scan.json", cache && *cache ? cache : base);
    snprintf(mon_req_path, sizeof mon_req_path, "%s/cydscreen/monitor.request", cache && *cache ? cache : base);
    snprintf(mon_path, sizeof mon_path, "%s/cydscreen/monitor.json", cache && *cache ? cache : base);
}

static int screenshots(const char *dir) {
    static app_t a;
    kv_load(&a.set, settings_path);
    kv_set(&a.st, "state", "linked");
    kv_set(&a.st, "link", "grove");
    kv_set(&a.st, "port", "/dev/serial0");
    kv_set(&a.st, "baud", "2500000");
    kv_set(&a.st, "fw", "0.5.0");
    kv_set(&a.st, "panel", "ST7789");
    kv_set(&a.st, "fps", "18.2");
    kv_set(&a.st, "kbs", "191");
    kv_set(&a.st, "errors", "0");
    kv_set(&a.st, "battery", "83");
    kv_set(&a.st, "on_battery", "1");
    kv_set(&a.st, "battery_ma", "-612");
    kv_set(&a.st, "cyd_backlight", "40");
    kv_set(&a.st, "setup", "grove_wifi");
    kv_set(&a.st, "connected", "Grove, 2.5 Mbaud");
    kv_set(&a.st, "powered", "by cp0 through Grove");
    kv_set(&a.st, "can", "firmware,scan,monitor,sleep,bench,video");
    kv_set(&a.st, "cant", "");
    kv_set(&a.st, "busy", "none");
    if (getenv("SHOT_CANT")) { /* a cable-less Wi-Fi setup: the service's own words */
        kv_set(&a.st, "setup", "wifi");
        kv_set(&a.st, "connected", "Wi-Fi \"home\", -61 dBm, 192.0.2.40");
        kv_set(&a.st, "powered", "by its own supply");
        kv_set(&a.st, "can", "scan,monitor,sleep,bench,video");
        kv_set(&a.st, "cant", "firmware: needs a cable: plug in Grove or USB");
    }
    if (getenv("SHOT_VIDEO")) {
        kv_set(&a.st, "busy", "video");
        kv_set(&a.st, "can", "sleep");
        kv_set(&a.st, "cant", "firmware: busy: video | scan: busy: video | monitor: busy: video | bench: busy: video");
    }
    if (getenv("SHOT_FW")) { /* an older CYD firmware than the package's */
        a.fwr_ok = 1;
        snprintf(a.fwr_fw, sizeof a.fwr_fw, "0.15.9");
        snprintf(a.fwr_bundled, sizeof a.fwr_bundled, "0.15.10");
    }
    char upd[24];
    snprintf(upd, sizeof upd, "%ld", (long)time(NULL));
    kv_set(&a.st, "updated", upd);
    a.active = a.enabled = 1;
    a.tools_show = 2; /* the monitor running */
    a.mon_running = 1;
    a.mon_aps = 14;
    a.mon_clients = 9;
    a.mon_alerts = 1;
    a.mon_deauth = 23;
    snprintf(a.mon_file, sizeof a.mon_file, "cyd-20261203-101500.pcap");
    for (int i = 0; i < 4; i++) {
        snprintf(a.scan[i][0], sizeof a.scan[0][0], "%s", (const char *[]){"home", "JumpBox", "(hidden)", "cafe"}[i]);
        snprintf(a.scan[i][1], sizeof a.scan[0][1], "ch %d  %d dBm", 1 + 5 * i, -41 - 9 * i);
    }
    a.scr_ok = a.scr_apps = 1; /* the Screens page: Notes on the CYD, the keyboard with cp0 */
    snprintf(a.scr_top, sizeof a.scr_top, "Notes");
    snprintf(a.scr_cp0, sizeof a.scr_cp0, "Terminal");
    a.nscr = 2;
    snprintf(a.scr_list[0][0], sizeof a.scr_list[0][0], "notes");
    snprintf(a.scr_list[0][1], sizeof a.scr_list[0][1], "Notes");
    snprintf(a.scr_list[1][0], sizeof a.scr_list[1][0], "calc");
    snprintf(a.scr_list[1][1], sizeof a.scr_list[1][1], "Calculator");
    a.vsrc = 2; /* the Video page: a link playing */
    a.vq = 2;
    a.nvf = 2;
    a.nvs = 2;
    a.vsink = 2;
    snprintf(a.vsinks[0], sizeof a.vsinks[0], "alsa_output.usb");
    snprintf(a.vsinks[1], sizeof a.vsinks[1], "alsa_output.hdmi");
    snprintf(a.vdef, sizeof a.vdef, "alsa_output.hdmi");
    snprintf(a.link, sizeof a.link, "https://www.youtube.com/watch?v=dQw4w9WgXcQ");
    snprintf(a.vstate, sizeof a.vstate, "playing");
    a.vpos = 83.4;
    a.vlen = 212;
    a.vvol = 80;
    a.vsound = 1;
    for (int p = 0; p < NPAGES; p++) {
        char path[512];
        a.page = p;
        app_draw(&a);
        snprintf(path, sizeof path, "%s/%d-%s.ppm", dir, p + 1, PAGE_NAMES[p]);
        if (gfx_save_ppm(path))
            return 1;
        printf("wrote %s\n", path);
    }
    return 0;
}

static int selftest_screens(void) {
    static app_t a;
    static char r[8192];
    r[fread(r, 1, sizeof r - 1, stdin)] = 0;
    screens_parse(&a, r);
    for (int i = 0; i < a.nscr; i++)
        printf("%s|%s\n", a.scr_list[i][0], a.scr_list[i][1]);
    a.page = P_SCREENS;
    a.sel[P_SCREENS] = ROW_S_CLOSE_CYD - ROW_S_APPS;
    key_t_ ok = {.kind = KEY_OK}, dn = {.kind = KEY_DOWN_}, up = {.kind = KEY_UP_}, nx = {.kind = KEY_NEXT};
    const key_t_ *script[] = {&ok, &dn, &up, &ok, &nx};
    printf("confirm");
    for (int i = 0; i < 5; i++) {
        app_key(&a, script[i]);
        printf(" %d", a.scr_confirm);
    }
    printf("\n");
    return 0;
}

int main(int argc, char **argv) {
    const char *shots = NULL;
    int selftest = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--version")) {
            puts("cydscreen-app " APP_VERSION);
            return 0;
        } else if (!strcmp(argv[i], "--selftest-screens"))
            selftest = 1;
        else if (!strcmp(argv[i], "--screenshots") && i + 1 < argc)
            shots = argv[++i];
        else {
            fprintf(stderr, "usage: %s [--version] [--selftest-screens] [--screenshots DIR]\n", argv[0]);
            return 2;
        }
    }
    paths();
    if (selftest) /* tests: a screens reply on stdin through the parser, then the confirm rule through app_key */
        return selftest_screens();
    if (shots)
        return screenshots(shots);
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    if (plat_init() != 0) {
        fprintf(stderr, "cydscreen-app: display init failed\n");
        return 1;
    }
    static app_t a;
    a.vq = 2; /* 50, the service's default */
    kv_load(&a.set, settings_path);
    refresh(&a, 1);
    while (!stop && !a.quit) {
        key_t_ k;
        while (plat_poll_key(&k))
            app_key(&a, &k);
        refresh(&a, 0);
        setup_tick(&a);
        app_draw(&a);
        plat_present(&gfx_fb[0][0]);
        nanosleep(&(struct timespec){0, 50000000L}, NULL);
    }
    if (a.setup_pick) /* left with a choice shown: it is what the user picked */
        setup_send(&a);
    plat_shutdown();
    return 0;
}
