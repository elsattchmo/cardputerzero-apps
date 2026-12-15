/* CYD Screen: the settings app for cydscreen (the Cheap Yellow Display as a second screen).
 *
 * It edits ~/.config/cydscreen/settings.conf (the cydscreen service rereads it within a second), shows the
 * service's ~/.cache/cydscreen/status, and starts/stops the service (a systemd user unit).
 *
 *   cydscreen-app [--version] [--screenshots DIR]
 *
 * The pages JumpBox's CYD tab shows too (Video, Screens, and Picture's Mode and fill rows) are in views.c, one copy
 * for both apps; they go through the service's control socket only.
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
#include "views.h"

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
    {"setup", "Setup", {"grove", "usb", "grove_wifi", "wifi", "p4_uart", "p4_auto"}, {"Grove", "USB", "Grove power + Wi-Fi picture", "Own power + Wi-Fi", "P4 CN2 data only", "P4 Auto"}},
    {"baud", "Grove speed", {"auto", "1500000", "2000000", "2500000", "3000000"}, {"Auto", "1.5 Mbaud", "2 Mbaud", "2.5 Mbaud", "3 Mbaud"}},
    {"keys", "Touch keys", {"on", "off"}, {"On", "Off"}},
    {"key_bar", "Key bar", {"on", "off"}, {"Shown", "Hidden"}},
    {"status_line", "Status line", {"on", "off"}, {"Shown", "Hidden"}},
    {"follow_backlight", "Follow the screen", {"on", "off"}, {"On", "Off"}},
    {"brightness", "Brightness", {"25", "40", "60", "80", "100"}, {"25%", "40%", "60%", "80%", "100%"}},
    {"sleep_after", "Sleep after dark (plugged in)", {"0", "30", "60", "300", "900"}, {"Never", "30 s", "1 min", "5 min", "15 min"}},
    {"wake_touch", "Wake on touch", {"on", "off"}, {"On", "Off"}},
    {"battery_brightness", "On battery", {"20", "30", "40", "60"}, {"20%", "30%", "40%", "60%"}},
    {"battery_low", "Battery low sleep", {"0", "10", "15", "25"}, {"Off", "<10%", "<15%", "<25%"}},
    {"board", "CYD board", {"auto", "cyd2usb", "cyd2usb-ili", "cyd", "p4"}, {"Auto", "2-USB ST7789", "2-USB ILI9341", "Original", "ESP32-P4 4.3in"}},
    {"fill", "Picture", {"off", "on", "zoom", "full"}, {"1:1", "Fill screen", "Zoom", "Full screen"}},
    {"touch", "Touch to cp0", {"off", "on"}, {"Off", "On"}},
    {"screensaver", "Screensaver", {"off", "maze"}, {"Off", "Maze"}},
    {"battery_sleep_after", "Sleep on battery", {"0", "30", "60", "300", "900"}, {"Never", "30 s", "1 min", "5 min", "15 min"}},
    {"layout", "Layout", {"auto", "big", "classic"}, {"Auto", "Big screen", "Classic"}},
    {"wifi_radio", "Wi-Fi radio", {"on", "off"}, {"On", "Off"}},          /* boards with radio switches (the P4) */
    {"bt_radio", "Bluetooth radio", {"on", "off"}, {"On", "Off"}},
    {"sd_mode", "SD card", {"board", "cp0", "off"}, {"Board", "cp0 drive", "Off"}}, /* boards with a microSD slot (the P4) */
    {"p4_stream", "P4 video", {"auto", "sharp", "balanced", "smooth", "performance"}, {"Auto", "Sharp", "Balanced", "Smooth", "Performance"}},
    {"p4_fps", "P4 video FPS", {"20", "30", "45", "60"}, {"20", "30", "45", "60"}},
};
#define NOPTS (int)(sizeof OPTS / sizeof OPTS[0])
#define ROW_MODE 0  /* OPTS indexes of "mode" and "fill": the views draw and change them, through the service */
#define ROW_SETUP 3 /* OPTS index of "setup": it goes through the service, not the file */
#define ROW_FILL 15
#define ROW_WIFI_RADIO 20 /* OPTS indexes of the radio switches: shown only when the board has them */
#define ROW_BT_RADIO 21
#define ROW_SD_MODE 22 /* shown only when the linked board has a microSD slot */
#define ROW_P4_STREAM 23
#define ROW_P4_FPS 24

static const char *DEFAULT_VAL[NOPTS] = {"mirror", "auto", "80", "grove", "auto", "on", "on", "on", "on",
                                         "60",     "60",   "on",    "40",  "15", "auto", "off", "off", "off", "30",
                                         "auto",   "on",   "on",   "board", "auto", "30"};
/* OPTS indexes: keep PAGE_OPTS in step when a row is added */
_Static_assert(sizeof DEFAULT_VAL / sizeof DEFAULT_VAL[0] == NOPTS, "a default for every option");

#define MAXKV 96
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
enum { P_STATUS, P_PICTURE, P_CONNECTION, P_TOUCH, P_POWER, P_TOOLS, P_VIDEO, P_SCREENS, P_DIAG, NPAGES };
static const char *PAGE_NAMES[NPAGES] = {"Status", "Picture", "Connection", "Touch", "Power", "Tools", "Video", "Screens", "Diagnostics"};
#define ROW_UI 107
#define ROW_IDLE 108
#define MAXROWS 9
static const int PAGE_OPTS[NPAGES][MAXROWS] = {
    {-1}, {0, 15, ROW_P4_STREAM, ROW_P4_FPS, 1, 2, 19, 6, 7}, {3, 4, 14, 20, 21, 22, -1}, {5, 16, -1}, {8, 9, 12, 10, 18, 17, 13, 11, -1}, {-1}, {-1}, {-1}, {-1}};
#define ROW_SERVICE 100 /* Status page actions */
#define ROW_BOOT 101
#define ROW_FIRMWARE 102
#define ROW_BENCH 103
#define ROW_WIFI_NET 104 /* Connection page: the network the CYD joins (typed in) */
#define ROW_SCAN 105     /* Tools: a Wi-Fi scan by the CYD (the service asks it on its link) */
#define ROW_MONITOR 106  /* Tools: Wi-Fi monitor mode on the CYD (the service captures, monitor.json says how it goes) */
#define SCAN_WAIT_MS 8000
#define SCAN_BORROW_MS 30000 /* Grove + Wi-Fi: the scan waits for the Grove link first (up to 15 s), then 8 s */
#define FW_ASK_MS 20000    /* the service answers a firmware update once it has the link (Grove + Wi-Fi: up to 15 s) */
#define SETUP_ASK_MS 35000 /* a switch to a Wi-Fi setup: the service checks the CYD joins (up to 20 s) */
#define SETUP_REST_MS 2000 /* Setup: Enter cycles the shown choice; it is sent once Enter rests this long */
#define FW_DIR "/usr/share/cydscreen/firmware"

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
    int edit;          /* typing: 0 no, 1 the Wi-Fi network name, 2 its password */
    int setup_pick;    /* Setup: the choice shown while cycling (OPTS index + 1; 0 none), sent once Enter rests */
    long setup_at;     /* ... at this time */
    char text[72], ssid[40];
    cyd_views_t *views; /* the pages shared with JumpBox: Picture's Mode and fill rows, Video, Screens */
} app_t;

static long now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000;
}

static int advanced(const app_t *a) {
    return !strcmp(kv_get(&a->set, "screen_ui", "easy"), "advanced");
}

static int visible(const app_t *a, int page) {
    return advanced(a) || (page != P_TOUCH && page != P_TOOLS && page != P_DIAG);
}

static int present(const app_t *a) {
    const char *state = kv_get(&a->st, "state", "");
    return a->active && time(NULL) - atol(kv_get(&a->st, "updated", "0")) < 10 &&
           (!strcmp(state, "linked") || !strcmp(state, "asleep"));
}

static int p4(const app_t *a) {
    return present(a) && (!strcmp(kv_get(&a->st, "screen_board", ""), "p4") ||
        !strcmp(kv_get(&a->st, "panel", ""), "JC4880P443") ||
        (!strcmp(kv_get(&a->st, "screen_w", ""), "800") && !strcmp(kv_get(&a->st, "screen_h", ""), "480")));
}

static int page_rows(const app_t *a, int page, int *rows) {
    int n = 0;
    if (page == P_STATUS) {
        rows[n++] = ROW_UI;
        rows[n++] = ROW_SERVICE;
        rows[n++] = ROW_BOOT;
        return n;
    }
    if (page == P_TOOLS) {
        rows[n++] = ROW_FIRMWARE;
        rows[n++] = ROW_BENCH;
        rows[n++] = ROW_SCAN;
        if (!p4(a)) rows[n++] = ROW_MONITOR;
        return n;
    }
    for (int i = 0; i < MAXROWS && PAGE_OPTS[page][i] >= 0; i++) {
        int o = PAGE_OPTS[page][i];
        if (!advanced(a) && o != ROW_MODE && o != ROW_FILL && o != ROW_P4_STREAM && o != ROW_P4_FPS &&
            o != ROW_SETUP && o != 9 && o != 10 && o != 12 && o != 18)
            continue;
        if (o == 4 && p4(a) && strncmp(kv_get(&a->set, "setup", ""), "p4_", 3))
            continue;
        if ((o == ROW_P4_STREAM || o == ROW_P4_FPS) && (!p4(a) || !strcmp(kv_get(&a->st, "screen_video", "1"), "0")))
            continue;
        if ((o == ROW_WIFI_RADIO || o == ROW_BT_RADIO) && (!present(a) || strcmp(kv_get(&a->st, "screen_radio", "0"), "1")))
            continue; /* only for a board with radio switches (the service says) */
        if (o == ROW_SD_MODE && (!present(a) || strcmp(kv_get(&a->st, "sd", "0"), "1")))
            continue; /* only for a board with a microSD slot */
        rows[n++] = o;
    }
    if (page == P_POWER && advanced(a)) rows[n++] = ROW_IDLE;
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

static void mon_load(app_t *a);
static void fw_follow(app_t *a);
static void fw_info(app_t *a);

static void refresh(app_t *a, int force) {
    long t = now_ms();
    if (!force && t - a->st_at < 1000)
        return;
    a->st_at = t;
    kv_load(&a->st, status_path);
    svc_state(&a->active, &a->enabled);
    kv_load(&a->set, settings_path);
    if (!visible(a, a->page)) a->page = P_STATUS;
    if (present(a)) cyd_views_screen(a->views, p4(a));
    for (int page = 0; page < NPAGES; page++) {
        int rows[MAXROWS], n = page_rows(a, page, rows);
        if (a->sel[page] >= n) a->sel[page] = 0;
    }
    mon_load(a);
    if (a->fw_watch)
        fw_follow(a);
    else if (a->page == P_TOOLS && a->active)
        fw_info(a);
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

/* A failed or refused socket call as a toast: "<what>: <service's reason>" */
static void ask_failed(app_t *a, const char *what, const char *reply, int sock_err) {
    char why[64] = "";
    if (sock_err)
        snprintf(why, sizeof why, "%.60s", reply);
    else
        cv_json_str(reply, "err", why, sizeof why);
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
    if (!sock_err && !cv_json_true(r)) {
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
    cv_json_str(f, "state", st, sizeof st);
    cv_json_str(f, "msg", msg, sizeof msg);
    const char *pct = cv_json_at(f, "pct");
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
    a->fwr_ok = !appsock_ask("{\"cmd\":\"firmware\"}", r, sizeof r, 250) && cv_json_true(r);
    if (!a->fwr_ok)
        return;
    const char *c = cv_json_at(r, "can_update");
    a->fwr_can = c && !strncmp(c, "true", 4);
    cv_json_str(r, "why", a->fwr_why, sizeof a->fwr_why);
    cv_json_str(r, "fw", a->fwr_fw, sizeof a->fwr_fw);
    cv_json_str(r, "fw_bundled", a->fwr_bundled, sizeof a->fwr_bundled);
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
    else if (!cv_json_true(r))
        ask_failed(a, "Benchmark", r, 0);
    else {
        const char *fps = cv_json_at(r, "fps"), *kb = cv_json_at(r, "kbits"), *ping = cv_json_at(r, "ping_ms"),
                   *err = cv_json_at(r, "errors");
        snprintf(a->bench[0], sizeof a->bench[0], "%.1f fps, %d kbit/s", fps ? atof(fps) : 0.0, kb ? atoi(kb) : 0);
        snprintf(a->bench[1], sizeof a->bench[1], "%.1f ms, %d errors", ping ? atof(ping) : 0.0, err ? atoi(err) : 0);
        toast(a, "Benchmark: done");
        a->toast_until = now_ms() + 5000;
    }
    refresh(a, 1);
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
        if (cv_json_at(line, "error"))
            cv_json_str(line, "error", err, sizeof err);
        if (!cv_json_at(line, "bssid"))
            continue;
        total++;
        if (n < 4) { /* the service lists them strongest first */
            const char *ch = cv_json_at(line, "channel"), *rssi = cv_json_at(line, "rssi");
            cv_json_str(line, "ssid", a->scan[n][0], sizeof a->scan[0][0]);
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
    const char *r = cv_json_at(line, "running");
    long age = mtime_ms(mon_path) < 0 ? -1 : (long)time(NULL) - mtime_ms(mon_path) / 1000;
    a->mon_running = r && !strncmp(r, "true", 4) && age >= 0 && age < 10;
    const char *v;
    a->mon_aps = (v = cv_json_at(line, "ap_count")) ? atoi(v) : 0;
    a->mon_clients = (v = cv_json_at(line, "client_count")) ? atoi(v) : 0;
    a->mon_alerts = (v = cv_json_at(line, "alert_count")) ? atoi(v) : 0;
    a->mon_deauth = (v = cv_json_at(line, "deauth_count")) ? atoi(v) : 0;
    char path[200];
    cv_json_str(line, "file", path, sizeof path);
    const char *base = strrchr(path, '/');
    snprintf(a->mon_file, sizeof a->mon_file, "%.47s", base ? base + 1 : path);
    cv_json_str(line, "error", a->mon_err, sizeof a->mon_err);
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
    if (sock_err || !cv_json_true(r)) {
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

static void change(app_t *a, int row, int step) {
    char why[96], m[128];
    if (row == ROW_IDLE || row == ROW_UI) {
        kv_load(&a->set, settings_path);
        if (row == ROW_IDLE)
            kv_set(&a->set, "app_idle", !strcmp(kv_get(&a->set, "app_idle", "on"), "on") ? "off" : "on");
        else
            kv_set(&a->set, "screen_ui", advanced(a) ? "easy" : "advanced");
        if (kv_save(&a->set, settings_path)) {
            kv_load(&a->set, settings_path);
            toast(a, "Cannot save controls");
            return;
        }
        if (row == ROW_IDLE) return;
        memset(a->sel, 0, sizeof a->sel);
        if (!visible(a, a->page)) a->page = P_STATUS;
        return;
    }
    const char *cap = row == ROW_MONITOR ? "monitor" : row == ROW_SCAN ? "scan" : row == ROW_BENCH ? "bench"
                      : row == ROW_FIRMWARE ? "firmware" : NULL;
    if (cap && step > 0 && !(row == ROW_MONITOR && a->mon_running) && !cap_ok(a, cap, why, sizeof why)) {
        snprintf(m, sizeof m, "%s: %s", row == ROW_MONITOR ? "Wi-Fi monitor" : row == ROW_SCAN ? "Wi-Fi scan"
                                        : row == ROW_BENCH ? "Benchmark" : "Firmware", why);
        toast(a, m); /* a stopped monitor can't be stopped here; a running one always can */
        a->toast_until = now_ms() + 5000;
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
    if (row == ROW_MODE || row == ROW_FILL) {
        cyd_views_picture_step(a->views, row == ROW_FILL, step);
        return;
    }
    const opt_t *o = &OPTS[row];
    int n = 0;
    while (n < 7 && o->vals[n]) n++;
    kv_load(&a->set, settings_path); /* what the service saved meanwhile (its Wi-Fi token, the CYD's address) stays */
    if (row == ROW_SETUP) {
        int i = ((a->setup_pick ? a->setup_pick - 1 : opt_index(o, kv_get(&a->set, o->key, DEFAULT_VAL[row]))) + step + n) % n;
        int is_p4 = p4(a) || !strncmp(kv_get(&a->set, "setup", ""), "p4_", 3);
        while ((is_p4 && (i == 0 || i == 2)) || (!is_p4 && i >= 4))
            i = (i + step + n) % n;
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
    size_t len = strlen(a->text), max = a->edit == 1 ? 32 : 64;
    if (k->kind == KEY_QUIT || k->kind == KEY_BACK) {
        toast(a, "Wi-Fi network not changed");
        a->edit = 0;
    } else if (k->kind == KEY_BKSP) {
        if (len)
            a->text[len - 1] = 0;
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

/* This app's page as a page of the views, or -1 */
static int views_page(int page) {
    return page == P_PICTURE ? CYD_V_PICTURE : page == P_VIDEO ? CYD_V_VIDEO : page == P_SCREENS ? CYD_V_SCREENS : -1;
}

static void app_key(app_t *a, const key_t_ *k) {
    int rows[MAXROWS], n = page_rows(a, a->page, rows), *sel = &a->sel[a->page];
    if (*sel >= n) /* rows went (the radio switches, when the board changed) */
        *sel = n > 0 ? n - 1 : 0;
    char c = k->kind == KEY_CHAR ? k->ch : 0;
    if (a->edit) {
        edit_key(a, k);
    } else if (cyd_views_editing(a->views)) {
        cyd_views_key(a->views, k);
    } else if (k->kind == KEY_QUIT || k->kind == KEY_BACK) {
        a->quit = 1;
    } else if (c == 'm' || c == 'M') {
        change(a, ROW_UI, 1);
        cyd_views_page(a->views, views_page(a->page));
    } else if (k->kind == KEY_NEXT || c == '/' || c == 'c') {
        do { a->page = (a->page + 1) % NPAGES; } while (!visible(a, a->page));
        cyd_views_page(a->views, views_page(a->page));
    } else if (k->kind == KEY_PREV || c == ',' || c == 'z') {
        do { a->page = (a->page + NPAGES - 1) % NPAGES; } while (!visible(a, a->page));
        cyd_views_page(a->views, views_page(a->page));
    } else if (a->page == P_VIDEO || a->page == P_SCREENS) {
        cyd_views_key(a->views, k);
    } else if (!n) {
        return;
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
    cv_draw_row(0, y, GFX_W, label, value, vc, selected);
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
    for (int i = 0; i < 4 && y + fh <= GFX_H - 16 && a->scan[i][0][0]; i++, y += fh + 2)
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

static void draw_line(int y, const char *label, const char *value, uint16_t vc) {
    char v[96];
    cv_fit(v, sizeof v, value, GFX_W - 88);
    gfx_text(FONT_SMALL, 12, y, label, C_DIM, 66);
    gfx_text(FONT_SMALL, 80, y, v, vc, GFX_W - 88);
}

/* Status: the service's four lines (connected, powered, can, can't) and what it is doing now */
static void draw_diagnostics(const app_t *a, int y) {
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
        cv_fit(cut, sizeof cut, first, GFX_W - 88 - (int)strlen(tail) * gfx_font_w(FONT_SMALL));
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
        cv_fit(v, sizeof v, why, GFX_W - 24 - 7 * (int)strlen(label) - 12);
        draw_row(y, label, v, C_DIM, sel);
    }
}

static void app_draw(const app_t *a) {
    fh = gfx_font_h(FONT_SMALL);
    gfx_clear(C_BG);
    gfx_rect(0, 0, GFX_W, 24, C_PANEL);
    gfx_text(FONT_MID, 8, 4, PAGE_NAMES[a->page], C_TEXT, 108);
    const char *link = kv_get(&a->st, "link", "");
    char info[96];
    snprintf(info, sizeof info, "%s  %s", p4(a) ? "P4" : "CYD",
             !strcmp(link,"wifi") ? "Wi-Fi" : !strcmp(link,"usb") ? "USB" : link);
    gfx_text_r(FONT_SMALL, 214, 5, present(a) ? info : "Offline", present(a) ? C_GREEN : C_AMBER);
    gfx_rect(225, 3, 90, 18, C_ACCENT);
    gfx_text(FONT_SMALL, 231, 5, advanced(a) ? "M  Advanced" : "M  Easy", C_BG, 83);
    int pages = 0;
    for (int p = 0; p < NPAGES; p++) pages += visible(a, p);
    for (int p = 0, j = 0; p < NPAGES; p++) {
        if (!visible(a, p)) continue;
        gfx_rect(j++ * GFX_W / pages, 24, GFX_W / pages - 2, 2, p == a->page ? C_ACCENT : C_LINE);
    }
    int rows[MAXROWS], n = page_rows(a, a->page, rows), y = 33;
    int step = a->page == P_TOOLS ? 18 : 24;
    if (a->page == P_DIAG) draw_diagnostics(a, y);
    if (a->page == P_STATUS) {
        gfx_rect(5, 31, GFX_W - 10, 52, C_PANEL);
        snprintf(info, sizeof info, "%s x %s", kv_get(&a->st,"screen_w",p4(a) ? "800" : "320"),
                 kv_get(&a->st,"screen_h",p4(a) ? "480" : "240"));
        gfx_text(FONT_BIG, 13, 35, present(a) ? info : a->active ? "Searching" : "Stopped", C_TEXT, 148);
        if (present(a)) {
            snprintf(info, sizeof info, "FW %.14s", kv_get(&a->st,"fw","-"));
            gfx_text_r(FONT_SMALL, 304, 40, info, C_DIM);
            snprintf(info, sizeof info, "%.14s    %.6s FPS    %.5s errors", kv_get(&a->st,"panel","CYD"),
                     kv_get(&a->st,"fps","-"), kv_get(&a->st,"errors","-"));
        } else snprintf(info, sizeof info, "%s", a->active ? "Check power and Connection" : "Start the service below");
        gfx_text(FONT_SMALL, 13, 62, info, C_DIM, GFX_W - 24);
        y = 90;
        step = 22;
    }
    int sel = a->sel[a->page], first = sel >= 5 ? sel - 4 : 0;
    if (n > 5) {
        gfx_rect(GFX_W - 4, 31, 3, 118, C_LINE);
        gfx_rect(GFX_W - 4, 31 + first * 118 / n, 3, 5 * 118 / n, C_ACCENT);
    }
    for (int i = first; i < n && i < first + 5; i++) {
        int r = rows[i];
        const char *val;
        uint16_t vc = C_ACCENT;
        if (r == ROW_IDLE) {
            draw_row(y, "Slow idle apps", !strcmp(kv_get(&a->set, "app_idle", "on"), "on") ? "On" : "Off", C_ACCENT, sel == i);
        } else if (r == ROW_UI) {
            draw_row(y, "Controls", advanced(a) ? "Advanced" : "Easy", C_ACCENT, sel == i);
        } else if (r == ROW_SERVICE) {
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
        } else if (r == ROW_MODE || r == ROW_FILL) {
            cyd_views_picture_row(a->views, r == ROW_FILL, 0, y, GFX_W, a->sel[a->page] == i);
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
    if (a->page == P_VIDEO || a->page == P_SCREENS) /* the body between the tabs and the footer */
        cyd_views_draw(a->views, 0, 28, GFX_W, GFX_H - 44);
    if (a->edit) { /* typing: a box over the page */
        char t[80];
        int bx = 10, by = 50, bw = GFX_W - 20;
        gfx_rect(bx, by, bw, 3 * fh + 26, C_PANEL);
        gfx_rect(bx, by, bw, 1, C_ACCENT);
        gfx_text(FONT_SMALL, bx + 8, by + 6, a->edit == 1 ? "Wi-Fi network name (SSID)" : "Wi-Fi password",
                 C_YELLOW, bw - 16);
        gfx_rect(bx + 6, by + fh + 12, bw - 12, fh + 6, C_BG);
        size_t len = strlen(a->text), fit = (size_t)((bw - 24) / gfx_font_w(FONT_SMALL)) - 1;
        snprintf(t, sizeof t, "%s_", len > fit ? a->text + len - fit : a->text); /* the end shows as it grows */
        if (a->edit == 2) memset(t, '*', strlen(t) - 1);
        gfx_text(FONT_SMALL, bx + 10, by + fh + 15, t, C_TEXT, bw - 20);
        gfx_text(FONT_SMALL, bx + 8, by + 2 * fh + 22, a->edit == 1 ? "Empty: no network" : "Empty: an open network",
                 C_DIM, bw - 16);
    }
    /* footer: a hint, or what just changed (here or in the views) */
    const char *said = cyd_views_msg(a->views);
    int typing = a->edit || cyd_views_editing(a->views);
    if (!said && a->toast_until > now_ms())
        said = a->toast;
    gfx_rect(0, GFX_H - 16, GFX_W, 16, C_PANEL);
    if (typing)
        gfx_text(FONT_SMALL, 6, GFX_H - 14, "type  Bksp delete  Enter next/save  Esc cancel", C_DIM, GFX_W - 12);
    else if (said)
        gfx_text(FONT_SMALL, 6, GFX_H - 14, said, C_YELLOW, GFX_W - 12);
    else
        gfx_text(FONT_SMALL, 6, GFX_H - 14, "<>page ^v row Enter+ Bksp- Esc quit", C_DIM, GFX_W - 66);
    if (!typing && !said)
        gfx_text_r(FONT_SMALL, GFX_W - 6, GFX_H - 14, "v" APP_VERSION, C_DIM);
}

/* The views ask the service for long (a video's start): the screen says so first */
static const app_t *shown;
static void redraw_now(void) {
    app_draw(shown);
    plat_present(&gfx_fb[0][0]);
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
    a.views = cyd_views_new(); /* the views' pages: a link playing, Notes on the CYD */
    if (!a.views)
        return 1;
    cyd_views_demo(a.views);
    kv_set(&a.set, "screen_ui", getenv("SHOT_ADV") ? "advanced" : "easy");
    if (getenv("SHOT_P4")) {
        kv_set(&a.st, "link", "wifi");
        kv_set(&a.st, "panel", "JC4880P443");
        kv_set(&a.st, "fw", "1.3.0");
        kv_set(&a.st, "screen_radio", "1");
        kv_set(&a.st, "sd", "1");
        kv_set(&a.set, "setup", "wifi");
        cyd_views_screen(a.views, 1);
        if (getenv("SHOT_SCROLL")) a.sel[P_PICTURE] = 8;
    }
    cyd_views_set_row_h(a.views, 20);
    for (int p = 0; p < NPAGES; p++) {
        char path[512];
        a.page = p;
        cyd_views_page(a.views, views_page(p));
        app_draw(&a);
        snprintf(path, sizeof path, "%s/%d-%s.ppm", dir, p + 1, PAGE_NAMES[p]);
        if (gfx_save_ppm(path))
            return 1;
        printf("wrote %s\n", path);
    }
    return 0;
}

int main(int argc, char **argv) {
    const char *shots = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--version")) {
            puts("cydscreen-app " APP_VERSION);
            return 0;
        } else if (!strcmp(argv[i], "--screenshots") && i + 1 < argc)
            shots = argv[++i];
        else {
            fprintf(stderr, "usage: %s [--version] [--screenshots DIR]\n", argv[0]);
            return 2;
        }
    }
    paths();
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
    a.views = cyd_views_new();
    if (!a.views)
        return 1;
    cyd_views_set_row_h(a.views, 20);
    shown = &a;
    cyd_views_redraw = redraw_now;
    kv_load(&a.set, settings_path);
    refresh(&a, 1);
    while (!stop && !a.quit) {
        key_t_ k;
        while (plat_poll_key(&k))
            app_key(&a, &k);
        refresh(&a, 0);
        if (views_page(a.page) >= 0)
            cyd_views_tick(a.views, now_ms() / 1000.0);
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
