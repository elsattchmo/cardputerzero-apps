/* The Connections page's view model: JumpBox's status and the app's Wi-Fi / Tailscale / port reads turned into the
 * In / Out lines and the six tiles; the CYD strip's text from cydscreen's status. Pure: no I/O. Words are ASCII ("-" where jbweb shows a dot or a dash). */
#ifndef JB_CONN_H
#define JB_CONN_H

#include "app.h"

enum { CT_WIFI, CT_ETH, CT_TS, CT_PHONE, CT_USB, CT_HOTSPOT, CT_N };
#define CT_CYD CT_N   /* conn_sel on the CYD strip: the 7th target, under the tiles */
/* every text fits whole (never clipped): the In/Out lines and the strip's text from x CONN_TEXT_X, CONN_LINE_CH
 * small chars; in a tile CONN_PAD each side */
#define CONN_TEXT_X 32
#define CONN_LINE_CH ((GFX_W - CONN_TEXT_X - 4) / 7)
#define CONN_PAD 3
#define CONN_COL_W(c) ((c) == 1 ? 90 : 111)   /* the middle column's words are short; the outer ones hold addresses */
typedef struct { char label[12], big[34], detail[32]; int st; } conn_tile_t;   /* st: LS_UP | LS_OFF | LS_BUSY | LS_FAULT */
typedef struct {
    char ins[4][20]; int n_in;   /* the live ways in */
    char up[48]; int inet;       /* the uplink line; inet: 1 ok, 0 no, -1 unknown */
    char in_line[64], out_line[64];   /* "Tailscale, Phone BT" | "-"; "Wi-Fi X -> internet ok" | "-> ?" */
    conn_tile_t t[CT_N];
} conn_view_t;

void conn_view(const app_t *a, conn_view_t *v);
/* what Enter (or a tap) on a tile does: Wi-Fi, Ports (eth) or Tailscale tab, the Set up page, the USB how-to page,
 * the hotspot switch (app.c); the tile's rectangle on screen, one place for drawing and hit-testing (ui.c) */
void conn_open(app_t *a, int tile);
void conn_tile_rect(int tile, int strip, int *x, int *y, int *w, int *h);   /* strip: the CYD strip is under them */
/* a tile h tall: its text rows' y offsets (label, big, detail; the second may be the detail), n rows, and how
 * tall each is; one place for drawing and the tests (ui.c) */
int conn_tile_rows(int h, int y[3], int rh[3]);

void conn_cyd_parse(const char *reply, conn_cyd_t *c);   /* "" or not linked: linked 0 */
void conn_cyd_text(const conn_cyd_t *c, char *out, size_t n);   /* the strip after "CYD", CONN_LINE_CH at most */
int conn_strip(const app_t *a);   /* the strip shows: a CYD backend, linked or asleep (app.c) */
void conn_cyd(app_t *a, double now);   /* polls cydscreen while Connections shows and the screen is on (app.c) */

#endif
