/* The CYD pages both the CYD Screen app and JumpBox's CYD tab show (one copy, compiled by both): Status (service, link,
 * firmware with Update), Picture (mode, fill), Screens (what each screen runs, Keyboard, Close, Open), Video (state,
 * Play/Stop and the controls) and, for a host that asks, Settings (the rest of the service's settings). Everything comes from the cydscreen service's socket (appsock_ask): nothing here reads
 * or writes pi's files, so a host running as another user (JumpBox) can show them. Drawn with gfx_* inside the rectangle
 * the host gives. Keys: Left/Right (and , / z c) the page (not taken past the first / last: the host's tabs), Up/Down
 * the row, Enter/Bksp change; Esc is the host's. */
#ifndef CYD_VIEWS_H
#define CYD_VIEWS_H
#include <stddef.h>
#include <stdint.h>

#include "platform/plat.h"

typedef struct cyd_views cyd_views_t; /* opaque: page, selection, the last replies */
cyd_views_t *cyd_views_new(void);
void cyd_views_tick(cyd_views_t *v, double now); /* polls app.sock (appsock_ask) once a second, <= 1 s each */
void cyd_views_draw(const cyd_views_t *v, int x, int y, int w, int h); /* gfx_* into the given area */
int cyd_views_key(cyd_views_t *v, const key_t_ *k);                    /* 1 = taken */
int cyd_views_running(const cyd_views_t *v);                           /* cydscreen answered lately */

/* For the hosts' frames */
enum { CYD_V_STATUS, CYD_V_PICTURE, CYD_V_SCREENS, CYD_V_VIDEO, CYD_V_SETTINGS, CYD_V_PAGES };
/* Settings (after Video): every setting of cydscreen's schema not on another page (not mode, fill, setup or a secret),
 * by group; Enter / Bksp the next / previous choice. Off unless the host turns it on (JumpBox; the CYD Screen app has
 * its own pages for these) */
void cyd_views_set_settings_page(cyd_views_t *v, int on);
void cyd_views_page(cyd_views_t *v, int page);   /* the host's own tabs chose a page (-1: none of these) */
const char *cyd_views_msg(const cyd_views_t *v); /* what the last action said, for a few seconds; else NULL */
int cyd_views_editing(const cyd_views_t *v);     /* typing the video link: every key goes to cyd_views_key */
/* Taps: the page's row under (px, py) as cyd_views_draw(v, x, y, w, h) drew it, -1 none (also while not running or
 * typing); the selected row. A host selects with Up/Down, then sends Enter */
int cyd_views_row_at(const cyd_views_t *v, int x, int y, int w, int h, int px, int py);
int cyd_views_sel(const cyd_views_t *v);
void cyd_views_screen(cyd_views_t *v, int p4);
void cyd_views_set_row_h(cyd_views_t *v, int h); /* touch: rows this tall (draw and row_at); 0: the views' own */
void cyd_views_demo(cyd_views_t *v);             /* screenshots: a running service, a link playing, Notes on the CYD */
extern void (*cyd_views_redraw)(void);           /* the host draws and shows its screen now (before a long ask) */

/* The CYD Screen app's Picture page holds Mode (i 0) and Picture (i 1, fill) among its own rows */
void cyd_views_picture_row(const cyd_views_t *v, int i, int x, int y, int w, int sel);
void cyd_views_picture_step(cyd_views_t *v, int i, int step);

/* Helpers the CYD Screen app shares: the service's one-line JSON replies, and its rows */
const char *cv_json_at(const char *line, const char *key);
void cv_json_str(const char *line, const char *key, char *out, size_t n);
int cv_json_true(const char *reply);
void cv_fit(char *out, size_t n, const char *s, int px);
void cv_draw_row(int x, int y, int w, const char *label, const char *value, uint16_t vc, int selected);

#endif
