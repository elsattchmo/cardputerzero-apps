/* views.c against a fake cydscreen socket (appsock_ask below) and a fake gfx that records what is drawn.
 * make test */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ui/gfx.h"
#include "views.h"

/* ---- fake gfx: the text drawn, and anything outside the area ---- */
uint16_t gfx_fb[GFX_H][GFX_W];
static char drawn[16384];
static int ax, ay, aw, ah, outside;
static void inside(int x, int y, int w, int h) {
    if (x < ax || y < ay || x + w > ax + aw || y + h > ay + ah)
        outside++;
}
void gfx_clear(uint16_t c) { (void)c; }
void gfx_rect(int x, int y, int w, int h, uint16_t c) { (void)c, inside(x, y, w, h); }
void gfx_frame(int x, int y, int w, int h, uint16_t c) { (void)c, inside(x, y, w, h); }
int gfx_font_w(font_id_t f) { return f == FONT_SMALL ? 7 : 10; }
int gfx_font_h(font_id_t f) { return f == FONT_SMALL ? 14 : 20; }
int gfx_text(font_id_t f, int x, int y, const char *s, uint16_t c, int max_w) {
    (void)f, (void)c;
    int w = (int)strlen(s) * 7;
    inside(x, y, w < max_w || max_w <= 0 ? w : max_w, 14);
    snprintf(drawn + strlen(drawn), sizeof drawn - strlen(drawn), "%s\n", s);
    return x + w;
}
void gfx_text_r(font_id_t f, int x_right, int y, const char *s, uint16_t c) {
    (void)f, (void)c;
    inside(x_right - (int)strlen(s) * 7, y, (int)strlen(s) * 7, 14);
    snprintf(drawn + strlen(drawn), sizeof drawn - strlen(drawn), "%s\n", s);
}
int gfx_save_ppm(const char *path) { (void)path; return 0; }

/* ---- fake socket: canned replies by command, every request kept ---- */
static char asked[16384];
static int down; /* the service isn't there */
static int settings_slow; /* the settings ask times out (the status ask still answers) */
static char screens_reply[8192] =
    "{\"ok\": true, \"apps_mode\": true, \"keyboard\": \"cp0\", \"top\": {\"app\": \"Notes\", \"id\": \"notes\", "
    "\"frozen\": false}, \"cp0\": {\"app\": \"Terminal\"}, \"apps\": [{\"id\": \"a-1\", \"name\": \"Alpha\"}, "
    "{\"id\": \"b.2\", \"name\": \"Beta\"}, {\"id\": \"c3\", \"name\": \"Gamma\"}], \"error\": \"\"}";
static const char *mode = "extend", *bsleep = "0";

int appsock_ask(const char *json_line, char *reply, size_t n, int timeout_ms) {
    (void)timeout_ms;
    snprintf(asked + strlen(asked), sizeof asked - strlen(asked), "%s\n", json_line);
    if (down) {
        snprintf(reply, n, "service not running");
        return -1;
    }
    char cmd[32] = "";
    sscanf(json_line, "{\"cmd\":\"%31[^\"]", cmd);
    if (settings_slow && !strcmp(cmd, "settings")) {
        snprintf(reply, n, "timed out");
        return -1;
    }
    if (!strcmp(cmd, "status"))
        snprintf(reply, n,
                 "{\"ok\": true, \"version\": \"0.22.0\", \"state\": \"linked\", \"link\": \"grove\", \"fw\": \"0.15.9\", "
                 "\"fw_bundled\": \"0.15.10\", \"fps\": 18.2, \"mode\": \"%s\", \"busy\": \"none\", "
                 "\"firmware\": {\"state\": \"idle\", \"pct\": 0, \"msg\": \"\"}, \"setup\": \"grove\", "
                 "\"connected\": {\"kind\": \"grove\", \"text\": \"Grove, 2.5 Mbaud\", \"fps\": 18.2}, "
                 "\"caps\": {\"firmware\": {\"ok\": true}, \"video\": {\"ok\": false, \"why\": \"no ffmpeg\"}}}",
                 mode);
    else if (!strcmp(cmd, "firmware"))
        snprintf(reply, n, "{\"ok\": true, \"fw\": \"0.15.9\", \"fw_bundled\": \"0.15.10\", \"can_update\": true}");
    else if (!strcmp(cmd, "settings")) /* as cmd_settings: values, then the schema (out of group order here) */
        snprintf(reply, n, "{\"ok\": true, \"values\": {\"setup\": \"grove\", \"baud\": \"2500000\", \"wifi_ssid\": "
                 "\"Site\", \"wifi_pass\": \"\", \"mode\": \"%s\", \"fill\": \"on\", \"brightness\": \"60\", "
                 "\"battery_sleep_after\": \"%s\", \"touch\": \"off\"}, \"schema\": {"
                 "\"setup\": {\"type\": \"choice\", \"choices\": [\"grove\", \"usb\"], \"names\": [\"Grove\", \"USB\"], "
                 "\"label\": \"Setup\", \"group\": \"Connection\", \"help\": [\"a {brace} and \\\"quote\\\"\", \"b\"]}, "
                 "\"brightness\": {\"type\": \"choice\", \"choices\": [\"25\", \"60\", \"100\"], \"names\": [\"25%%\", "
                 "\"60%%\", \"100%%\"], \"label\": \"Brightness\", \"group\": \"Display\"}, "
                 "\"baud\": {\"type\": \"choice\", \"choices\": [\"auto\", \"2500000\"], \"names\": [\"Auto\", "
                 "\"2.5 Mbaud\"], \"label\": \"Grove speed\", \"group\": \"Connection\"}, "
                 "\"wifi_ssid\": {\"type\": \"str\", \"min\": 0, \"max\": 32, \"label\": \"Wi-Fi network name (SSID)\", "
                 "\"group\": \"Connection\"}, "
                 "\"wifi_pass\": {\"type\": \"str\", \"min\": 0, \"max\": 64, \"label\": \"Wi-Fi password\", "
                 "\"group\": \"Connection\", \"set\": true}, "
                 "\"mode\": {\"type\": \"choice\", \"choices\": [\"mirror\", \"extend\"], \"names\": [\"Mirror\", "
                 "\"Extend\"], \"label\": \"Mode\", \"group\": \"Picture\"}, "
                 "\"fill\": {\"type\": \"choice\", \"choices\": [\"off\", \"on\"], \"names\": [\"1:1\", \"Fill screen\"], "
                 "\"label\": \"Picture\", \"group\": \"Picture\"}, "
                 "\"battery_sleep_after\": {\"type\": \"choice\", \"choices\": [\"0\", \"30\", \"60\"], \"names\": "
                 "[\"Never\", \"30 s\", \"1 min\"], \"label\": \"Sleep on battery\", \"group\": \"Power\"}, "
                 "\"touch\": {\"type\": \"choice\", \"choices\": [\"off\", \"on\"], \"names\": [\"Off\", \"On\"], "
                 "\"label\": \"Touch to cp0\", \"group\": \"Touch\"}}}",
                 mode, bsleep);
    else if (!strcmp(cmd, "set") && strstr(json_line, "battery_sleep_after")) {
        bsleep = "30";
        snprintf(reply, n, "{\"ok\": true, \"values\": {\"mode\": \"%s\", \"fill\": \"on\", \"battery_sleep_after\": "
                           "\"30\", \"touch\": \"off\"}}", mode);
    } else if (!strcmp(cmd, "set"))
        snprintf(reply, n, "{\"ok\": true, \"values\": {\"mode\": \"swap\", \"fill\": \"on\"}}");
    else if (!strcmp(cmd, "screens"))
        snprintf(reply, n, "%s", screens_reply);
    else if (!strcmp(cmd, "video-state"))
        snprintf(reply, n, "{\"state\": \"playing\", \"msg\": \"\", \"paused\": false, \"muted\": false, \"volume\": 80, "
                           "\"position_s\": 83.4, \"length_s\": 212, \"sound\": true, \"ok\": true}");
    else if (!strcmp(cmd, "videos"))
        snprintf(reply, n, "{\"ok\": true, \"files\": [\"a.mp4\"]}");
    else if (!strcmp(cmd, "sinks"))
        snprintf(reply, n, "{\"ok\": true, \"default\": \"hdmi\", \"sinks\": [\"hdmi\"]}");
    else
        snprintf(reply, n, "{\"ok\": true}");
    return 0;
}

static int fails;
#define CHECK(c)                                                                                                       \
    do {                                                                                                               \
        if (!(c)) {                                                                                                    \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #c);                                               \
            fails++;                                                                                                   \
        }                                                                                                              \
    } while (0)

static double now;
static void draw(cyd_views_t *v) {
    drawn[0] = 0;
    outside = 0;
    ax = 0, ay = 18, aw = 320, ah = 135; /* JumpBox's body */
    cyd_views_draw(v, ax, ay, aw, ah);
    CHECK(outside == 0);
}
static void show(cyd_views_t *v, int page) {
    cyd_views_page(v, page);
    now += 2;
    cyd_views_tick(v, now);
    draw(v);
}
static int key(cyd_views_t *v, int kind) {
    key_t_ k = {.kind = kind};
    return cyd_views_key(v, &k);
}
static void keys(cyd_views_t *v, int kind, int n) {
    while (n--)
        key(v, kind);
}

int main(void) {
    cyd_views_t *v = cyd_views_new();

    /* each page from canned replies */
    show(v, CYD_V_STATUS);
    CHECK(cyd_views_running(v));
    CHECK(strstr(drawn, "Running"));
    CHECK(strstr(drawn, "Grove, 2.5 Mbaud"));
    CHECK(strstr(drawn, "Enter: install 0.15.10"));
    show(v, CYD_V_PICTURE);
    CHECK(strstr(drawn, "Mode\n") && strstr(drawn, "Extend\n") && strstr(drawn, "Fill screen\n"));
    show(v, CYD_V_SCREENS);
    CHECK(strstr(drawn, "Notes\n") && strstr(drawn, "Terminal\n") && strstr(drawn, "Keyboard\n"));
    CHECK(strstr(drawn, "Close CYD app\n") && !strstr(drawn, "Open on the CYD\n")); /* 7 rows shown: the 9th scrolls */
    show(v, CYD_V_VIDEO);
    CHECK(strstr(drawn, "1:23 / 3:32 - vol 80 %"));
    CHECK(strstr(drawn, "Enter: stop"));

    /* Left/Right walk the four pages, not past either end (the host's tabs); Esc is the host's */
    cyd_views_page(v, CYD_V_STATUS);
    CHECK(key(v, KEY_NEXT) == 1);
    now += 2, cyd_views_tick(v, now), draw(v);
    CHECK(strstr(drawn, "Fill screen\n"));
    CHECK(key(v, KEY_PREV) == 1 && key(v, KEY_PREV) == 0); /* Status, then not taken */
    now += 2, cyd_views_tick(v, now), draw(v);
    CHECK(strstr(drawn, "Enter: install 0.15.10"));
    CHECK(key(v, KEY_NEXT) == 1 && key(v, KEY_NEXT) == 1 && key(v, KEY_NEXT) == 1 && key(v, KEY_NEXT) == 0);
    now += 2, cyd_views_tick(v, now), draw(v);
    CHECK(strstr(drawn, "Enter: stop"));
    CHECK(key(v, KEY_BACK) == 0 && key(v, KEY_QUIT) == 0);

    /* Picture: Enter on Mode sends set mode (Extend -> Swap) */
    show(v, CYD_V_PICTURE);
    asked[0] = 0;
    CHECK(key(v, KEY_OK) == 1);
    CHECK(strstr(asked, "{\"cmd\":\"set\",\"key\":\"mode\",\"value\":\"swap\"}"));
    draw(v);
    CHECK(strstr(drawn, "Swap\n"));
    CHECK(cyd_views_msg(v) && !strcmp(cyd_views_msg(v), "Mode: Swap"));

    /* Video: Play/Stop while playing sends video-stop (rows: Source, Sound, Picture, Quality, Play) */
    show(v, CYD_V_VIDEO);
    keys(v, KEY_DOWN_, 4);
    asked[0] = 0;
    key(v, KEY_OK);
    CHECK(strstr(asked, "{\"cmd\":\"video-stop\"}"));

    /* Screens: Close CYD app asks, Down cancels, Up, Enter asks again, Enter closes; a page change cancels too */
    show(v, CYD_V_SCREENS);
    keys(v, KEY_DOWN_, 6); /* Apps, cp0, CYD, Keyboard, Open cp0 app on CYD, Close cp0 app, Close CYD app */
    asked[0] = 0;
    key(v, KEY_OK);
    draw(v);
    CHECK(strstr(drawn, "Press again\n"));
    CHECK(cyd_views_msg(v) && strstr(cyd_views_msg(v), "Press again"));
    key(v, KEY_DOWN_);
    key(v, KEY_UP_);
    draw(v);
    CHECK(!strstr(drawn, "Press again\n"));
    key(v, KEY_OK);
    CHECK(!strstr(asked, "screens-close"));
    key(v, KEY_OK);
    CHECK(strstr(asked, "{\"cmd\":\"screens-close\",\"which\":\"cyd\"}"));
    key(v, KEY_OK);
    cyd_views_page(v, -1); /* the host left for its own page */
    cyd_views_page(v, CYD_V_SCREENS);
    asked[0] = 0;
    key(v, KEY_OK);
    CHECK(!strstr(asked, "screens-close"));

    /* Keyboard sends the toggle; the Apps mode switch goes back to the mode before it */
    cyd_views_page(v, -1), show(v, CYD_V_SCREENS); /* cancel the pending press */
    keys(v, KEY_UP_, 3);
    asked[0] = 0;
    key(v, KEY_OK);
    CHECK(strstr(asked, "{\"cmd\":\"screens-keyboard\",\"to\":\"toggle\"}"));
    keys(v, KEY_UP_, 3);
    asked[0] = 0;
    key(v, KEY_OK); /* Apps mode on: off, back to the mode before (none seen here: Mirror) */
    CHECK(strstr(asked, "{\"cmd\":\"set\",\"key\":\"mode\",\"value\":\"mirror\"}"));

    /* Open on the CYD: Bksp walks the 40 listed apps (a 41st doesn't fit the list) */
    {
        char *p = screens_reply;
        p += sprintf(p, "{\"ok\": true, \"apps_mode\": true, \"keyboard\": \"cp0\", \"top\": {\"app\": null, \"id\": null, "
                        "\"frozen\": false}, \"cp0\": {\"app\": null}, \"apps\": [");
        for (int i = 0; i < 41; i++) {
            p += sprintf(p, "%s{\"id\": \"%02d", i ? ", " : "", i);
            for (int j = 0; j < 61; j++) *p++ = 'i';
            p += sprintf(p, "\", \"name\": \"%02d", i);
            for (int j = 0; j < 45; j++) *p++ = 'n';
            p += sprintf(p, "\"}");
        }
        sprintf(p, "], \"error\": \"\"}");
        CHECK(strlen(screens_reply) < 8192);
    }
    show(v, CYD_V_SCREENS);
    keys(v, KEY_DOWN_, 8); /* Open on the CYD */
    for (int i = 0; i < 41; i++) {
        char want[8];
        draw(v);
        snprintf(want, sizeof want, "\n%02dnnn", i % 40);
        CHECK(strstr(drawn, want));
        key(v, KEY_BKSP);
    }
    asked[0] = 0;
    key(v, KEY_OK);
    CHECK(strstr(asked, "{\"cmd\":\"screens-open\",\"id\":\"01iii"));

    /* Settings: off by default (the CYD Screen app has its own pages for these): Video stays the last page */
    show(v, CYD_V_VIDEO);
    CHECK(key(v, KEY_NEXT) == 0);
    cyd_views_page(v, CYD_V_SETTINGS);
    now += 2, cyd_views_tick(v, now), draw(v);
    CHECK(!strstr(drawn, "Sleep on battery") && strstr(drawn, "Enter: stop"));
    /* on (JumpBox): Right from Video; a row per setting, by group, without mode, fill, setup and the password */
    cyd_views_set_settings_page(v, 1);
    show(v, CYD_V_VIDEO);
    asked[0] = 0;
    CHECK(key(v, KEY_NEXT) == 1);
    now += 2, cyd_views_tick(v, now), draw(v);
    CHECK(strstr(asked, "{\"cmd\":\"settings\"}") && !strstr(asked, "use"));
    {
        const char *a = strstr(drawn, "Grove speed\n2.5 Mbaud\n"), *b = strstr(drawn, "Wi-Fi network name (SSID)\nSite\n"),
                   *c = strstr(drawn, "Brightness\n60%\n"), *d = strstr(drawn, "Touch to cp0\nOff\n"),
                   *e = strstr(drawn, "Sleep on battery\nNever\n");
        CHECK(a && b && c && d && e && a < b && b < c && c < d && d < e); /* Connection, Display, Touch, Power */
    }
    CHECK(!strstr(drawn, "Setup") && !strstr(drawn, "password") && !strstr(drawn, "Mode") && !strstr(drawn, "Fill screen"));
    CHECK(strstr(drawn, "Connection"));                  /* the selected row's group, on the bottom line */
    CHECK(key(v, KEY_NEXT) == 0 && key(v, KEY_PREV) == 1); /* the last page now; back to Video */
    cyd_views_page(v, CYD_V_SETTINGS);
    keys(v, KEY_DOWN_, 4);
    asked[0] = 0;
    CHECK(key(v, KEY_OK) == 1);
    CHECK(strstr(asked, "{\"cmd\":\"set\",\"key\":\"battery_sleep_after\",\"value\":\"30\"}") && !strstr(asked, "use"));
    draw(v);
    CHECK(strstr(drawn, "Sleep on battery\n30 s\n") && strstr(drawn, "Power"));
    CHECK(cyd_views_msg(v) && !strcmp(cyd_views_msg(v), "Sleep on battery: 30 s"));
    keys(v, KEY_UP_, 3); /* the SSID: not a choice, Enter sends nothing */
    asked[0] = 0;
    key(v, KEY_OK);
    CHECK(!strstr(asked, "set"));
    draw(v); /* a row with no choices: the bottom line says where it is set, not the keys */
    CHECK(strstr(drawn, "Set in the CYD Screen app or jbweb") && !strstr(drawn, "Enter: next"));
    key(v, KEY_DOWN_);
    draw(v);
    CHECK(strstr(drawn, "Enter: next") && !strstr(drawn, "Set in the CYD Screen app"));
    /* a settings poll that fails (slow) while the service answers: the rows and the selection stay */
    settings_slow = 1;
    now += 2, cyd_views_tick(v, now), draw(v);
    settings_slow = 0;
    CHECK(strstr(drawn, "Brightness\n60%\n") && !strstr(drawn, "No settings") && cyd_views_sel(v) == 2);

    /* the service gone: one line says so, and nothing is offered */
    down = 1;
    for (int p = 0; p < CYD_V_PAGES; p++) {
        show(v, p);
        CHECK(!cyd_views_running(v));
        CHECK(strstr(drawn, "CYD service not running"));
        CHECK(!strstr(drawn, "Enter"));
        asked[0] = 0;
        CHECK(key(v, KEY_OK) == 0 && key(v, KEY_DOWN_) == 0 && key(v, KEY_BKSP) == 0);
        CHECK(!asked[0]);
    }

    /* the demo: all four pages, drawn inside a smaller area */
    cyd_views_demo(v);
    for (int p = 0; p < CYD_V_PAGES; p++) {
        cyd_views_page(v, p);
        drawn[0] = 0, outside = 0, ax = 40, ay = 30, aw = 260, ah = 120;
        cyd_views_draw(v, ax, ay, aw, ah);
        CHECK(outside == 0);
        CHECK(!strstr(drawn, "not running"));
    }

    /* touch rows (30 px): drawn inside, and row_at finds them where they are drawn */
    cyd_views_set_row_h(v, 30);
    for (int p = 0; p < CYD_V_PAGES; p++) {
        cyd_views_page(v, p);
        while (cyd_views_sel(v)) /* the first rows in view */
            key(v, KEY_UP_);
        drawn[0] = 0, outside = 0;
        cyd_views_draw(v, ax, ay, aw, ah);
        CHECK(outside == 0);
        CHECK(cyd_views_row_at(v, ax, ay, aw, ah, ax + 50, ay + (p < 2 ? 4 : 3) + 30 + 15) == 1);
        CHECK(p != CYD_V_SETTINGS || strstr(drawn, "Grove speed")); /* the demo has settings too */
        CHECK(cyd_views_row_at(v, ax, ay, aw, ah, ax - 1, ay + 40) == -1);
    }
    cyd_views_set_row_h(v, 0);

    /* the host leaving (page -1) ends a half-typed link */
    cyd_views_page(v, CYD_V_VIDEO);
    while (cyd_views_sel(v) != 1) /* Source, Link (the demo's source is a link) */
        key(v, KEY_UP_);
    key(v, KEY_OK);
    CHECK(cyd_views_editing(v));
    cyd_views_page(v, -1);
    CHECK(!cyd_views_editing(v));

    if (fails)
        return 1;
    printf("test_views: ok\n");
    return 0;
}
