/* The Set up page: a phone links to this JumpBox in three screens, the rest happens in jbweb's Connect wizard.
 *   1. QR 1 joins the JumpBox hotspot (the Join tab's Wi-Fi payload).
 *   2. QR 2 opens <jb_web_url>/setup?t=<token> on the phone: jbweb's "setup token" is a one-time sign-in (10 min, one
 *      use), fetched again each time this screen shows, at 9 min and when the screen wakes. An ERR from jbweb is shown
 *      as text, never as a QR.
 *   3. "Continue on your phone": jbweb's "setup progress" (OK <done steps|->) ticked off, polled every 2 s.
 * Nothing is polled while the backlight is off. Enter moves on (and closes the last screen), Esc leaves; H still
 * switches the hotspot. It opens by itself once per run when jumpboxd's setup_done is 0 and its saved Wi-Fi list has
 * been read ("wifi read") and is empty, with nothing half-typed open; and from Settings > Set up. */
#include "app.h"
#include "../common/settings.h"
#include "../../../linkprobe/src/platform/plat.h"
#include "ui/gfx.h"
#include "ui/tabs.h"

#include <stdio.h>
#include <string.h>

#define ROW 14         /* ui.c's ROW_H */
#define VAL_COLS 22    /* the Settings value column: (GFX_W - 164) / 7 */

static const char *const steps[][2] = {{"link", "Phone linked"}, {"password", "Web password"}, {"bluetooth", "Bluetooth"},
                                       {"wifi", "Wi-Fi uplink"}, {"tailscale", "Tailscale"}, {"order", "Uplink order"},
                                       {"autofind", "Auto-find"}};
#define N_STEPS (int)(sizeof steps / sizeof *steps)

/* the Uplink order row's presets; Enter goes to the next one */
static const char *const presets[] = {JB_UPLINK_IDS, "wifi,ethernet,phone-hotspot,phone-bt",
                                      "phone-hotspot,phone-bt,wifi,ethernet"};
static const char *const ids[][2] = {{"ethernet", "Eth"}, {"wifi", "WiFi"}, {"phone-hotspot", "HS"}, {"phone-bt", "BT"}};

static int preset(const char *order)
{
    for (int i = 0; i < 3; i++)
        if (!strcmp(order, presets[i])) return i;
    return -1;
}

const char *setup_order_next(const char *order) { return presets[(preset(order) + 1) % 3]; }

void setup_order_label(const char *order, char *out, size_t n)
{
    size_t l = 0;
    out[0] = 0;
    for (const char *p = order; *p && l < n;) {
        size_t len = strcspn(p, ",");
        const char *w = NULL;
        for (int i = 0; i < 4; i++)
            if (strlen(ids[i][0]) == len && !strncmp(p, ids[i][0], len)) w = ids[i][1];
        int k = snprintf(out + l, n - l, "%s%.*s", l ? "," : "", w ? (int)strlen(w) : (int)len, w ? w : p);
        l += k > 0 ? (size_t)k : 0;
        p += len + (p[len] == ',');
    }
    if (preset(order) < 0 && l < n) snprintf(out + l, n - l, "%s(custom)", l + 9 <= VAL_COLS ? " " : "");
}

/* a whole word of a comma list */
static int has(const char *list, const char *w)
{
    size_t l = strlen(w);
    for (const char *p = list; (p = strstr(p, w)); p += l)
        if ((p == list || p[-1] == ',') && (!p[l] || p[l] == ',')) return 1;
    return 0;
}

/* QR 2's payload from a new token; jbweb's refusal (or a reply that isn't a token) into why */
static void token(app_t *a)
{
    char buf[160], base[64];
    const char *t = buf + 3;
    a->setup.url[0] = a->setup.why[0] = 0;
    a->setup.token_at = a->now;
    if (app_web(a, "setup token", buf, sizeof buf)) {
        snprintf(a->setup.why, sizeof a->setup.why, "%.127s", buf);
        return;
    }
    size_t l = buf[2] ? strlen(t) : 0;   /* urlsafe base64: nothing that needs escaping in the URL */
    if (!l || l > 80 || strspn(t, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-") != l) {
        snprintf(a->setup.why, sizeof a->setup.why, "Web sent no token (update jbweb)");
        return;
    }
    jb_web_url(a->subnet, base, sizeof base);
    snprintf(a->setup.url, sizeof a->setup.url, "%s/setup?t=%s", base, t);
}

/* nothing half-done waits behind the page: an editor, form, menu, picker or an add-on's tab (its text entry) */
static int busy(const app_t *a)
{
    return a->ed.on || a->form || a->menu || a->wadd || a->tabed || a->pdet || a->ts_ask || a->ts_pick || a->call_screen ||
           a->align.screen || a->locked || app_tab(a->tab);
}

void setup_open(app_t *a)
{
    a->setup.screen = a->setup.checked = 1;   /* opened once: never again by itself this run */
    a->setup.step = 0;
    a->setup.url[0] = a->setup.why[0] = a->setup.progress[0] = 0;
}

void setup_tick(app_t *a, double now)
{
    char buf[160];
    /* first boot: setup_done=0 and jumpboxd has read the saved Wi-Fi list ("wifi read") and it is empty */
    if (!a->setup.checked && a->st.valid && a->setup.done >= 0 && a->setup.wifi_read && !busy(a)) {
        a->setup.checked = 1;
        if (!a->setup.done && !a->sim.n_saved) setup_open(a);
    }
    if (a->bl == 0) {   /* the screen is off: nothing to poll for */
        a->setup.dark = 1;
        return;
    }
    int woke = a->setup.dark;
    a->setup.dark = 0;
    if (!a->setup.screen) return;
    if (a->setup.step == 1 && (woke || now - a->setup.token_at >= 540)) token(a);   /* never a dead token on show */
    if (a->setup.step != 2 || now < a->setup.next) return;
    a->setup.next = now + 2;
    if (app_web(a, "setup progress", buf, sizeof buf)) {
        snprintf(a->setup.why, sizeof a->setup.why, "%.127s", buf);
        return;
    }
    a->setup.why[0] = 0;
    snprintf(a->setup.progress, sizeof a->setup.progress, "%s", !buf[2] || !strcmp(buf + 3, "-") ? "" : buf + 3);
}

int setup_key(app_t *a, int kind, char ch)
{
    if (!a->setup.screen) return 0;
    if (kind == KEY_CHAR && (ch | 0x20) == 'h') return 0;   /* the hotspot, for QR 1 */
    if (kind == KEY_BACK || (kind == KEY_OK && a->setup.step == 2)) a->setup.screen = 0;
    else if (kind == KEY_OK && ++a->setup.step == 1) token(a);   /* each time QR 2 shows: a new token */
    else if (kind == KEY_OK) a->setup.why[0] = 0, a->setup.next = 0;   /* the progress: poll now */
    return 1;   /* modal: digits don't switch tabs */
}

static int title(int x, const char *t)
{
    gfx_text(FONT_SMALL, x, BODY_Y + 2, t, C_ACCENT, GFX_W - x - 4);
    return BODY_Y + 2 + ROW + 4;
}

void setup_draw(const app_t *a)
{
    char payload[256];
    int avail = FTR_Y - BODY_Y - 2;
    if (a->setup.step == 0) {   /* QR 1: the hotspot, as the Join tab */
        const jb_status_t *s = &a->st;
        if (!s->valid || !s->ssid[0] || !a->psk[0] || jb_qr_payload(s->ssid, a->psk, payload, sizeof payload)) {
            int y = title(8, "1 of 3  Join the JumpBox hotspot");
            ui_wrap(8, y, GFX_W - 16, !s->valid ? jb_conn_hint(a->conn_err) : "No hotspot password yet: Enter skips ahead",
                    C_AMBER);
            return;
        }
        int side = ui_qr(4, BODY_Y + 1, avail, payload), x = side + 12, w = GFX_W - x - 4;
        int y = ui_wrap(x, title(x, "1 of 3"), w, "Scan to join the JumpBox hotspot", C_TEXT) + 4;
        gfx_text(FONT_SMALL, x, y, "Wi-Fi name", C_DIM, 0);
        y = ui_wrap(x, y + ROW, w, s->ssid, C_TEXT) + 4;
        gfx_text(FONT_SMALL, x, y, "Password", C_DIM, 0);
        y = ui_wrap(x, y + ROW, w, a->psk, C_TEXT) + 4;
        ui_wrap(x, y, w, s->ap == 1 ? "Joined? Enter" : "Hotspot is off: H turns it on", s->ap == 1 ? C_DIM : C_AMBER);
        return;
    }
    if (a->setup.step == 1) {   /* QR 2: the phone's page, signed in by the token */
        int side = a->setup.url[0] ? ui_qr(4, BODY_Y + 1, avail, a->setup.url) : 0;
        if (!side) {
            int y = ui_wrap(8, title(8, "2 of 3  Open the setup page"), GFX_W - 16,
                            a->setup.why[0] ? a->setup.why : "That address doesn't fit a QR code", C_AMBER);
            ui_wrap(8, y + 4, GFX_W - 16, "Esc, then Settings > Set up to try again.", C_DIM);
            return;
        }
        int x = side + 12, w = GFX_W - x - 4;
        int y = ui_wrap(x, title(x, "2 of 3"), w, "Scan to open the setup page", C_TEXT) + 4;
        y = ui_wrap(x, y, w, a->setup.url, C_DIM) + 4;
        ui_wrap(x, y, w, "Works once, for 10 min", C_DIM);
        return;
    }
    /* the progress, below the privacy bars (a Bluetooth pairing shows there); with any bar up, the steps take two
     * columns (4 rows fit under all four bars) and the note goes below them if it fits */
    int bars = ui_bars_h(a), top = BODY_Y + 2 + bars, two = bars > 0, done = 0, rows = two ? 4 : N_STEPS;
    gfx_text(FONT_SMALL, 8, top, "3 of 3  Continue on your phone", C_ACCENT, GFX_W - 16);
    top += ROW + (two ? 0 : 4);
    for (int i = 0; i < N_STEPS; i++) {
        int ok = has(a->setup.progress, steps[i][0]), x = 10 + i / rows * 150, y = top + i % rows * ROW;
        done += ok;
        if (ok) gfx_rect(x, y + 2, 9, 9, C_GREEN);
        else gfx_frame(x, y + 2, 9, 9, C_LINE);
        gfx_text(FONT_SMALL, x + 16, y, steps[i][1], ok ? C_TEXT : C_DIM, 0);
    }
    const char *note = a->setup.why[0] ? a->setup.why : done == N_STEPS ? "All done." : "Follow the steps on the phone. Skipped ones stay open.";
    uint16_t c = a->setup.why[0] ? C_AMBER : done == N_STEPS ? C_GREEN : C_TEXT;
    if (!two) ui_wrap(150, top, GFX_W - 156, note, c);
    else if (top + rows * ROW + ROW <= FTR_Y) gfx_text(FONT_SMALL, 8, top + rows * ROW, note, c, GFX_W - 16);
}
