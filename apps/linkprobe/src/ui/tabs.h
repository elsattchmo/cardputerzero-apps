/* Link / Switch / IP detail tabs, shared by LinkProbe and LanProbe. */
#ifndef LP_TABS_H
#define LP_TABS_H

#include <stddef.h>
#include <stdint.h>

#include "../net/net.h"
#include "gfx.h"

#define C_BG RGB(10, 12, 16)
#define C_PANEL RGB(26, 30, 38)
#define C_LINE RGB(48, 54, 66)
#define C_TEXT RGB(232, 234, 238)
#define C_DIM RGB(138, 146, 158)
#define C_ACCENT RGB(0, 174, 239)
#define C_GREEN RGB(46, 204, 113)
#define C_AMBER RGB(243, 166, 40)
#define C_RED RGB(231, 76, 60)
#define C_GREY RGB(90, 96, 108)

#define HDR_H 18
#define FTR_Y 155
#define BODY_Y (HDR_H + 2)

/* label/value rows with wrapping and scrolling */
typedef struct {
    int scroll;   /* first visible row */
    int row;      /* logical row counter */
} rows_t;

void rows_begin(rows_t *r, int scroll);
void row_c(rows_t *r, const char *label, const char *value, uint16_t c);
void row(rows_t *r, const char *label, const char *value);
void rows_end(const rows_t *r);   /* draws the scrollbar */

/* what the port tabs show; filled from each app's state */
typedef struct {
    const char *ifname;
    int have_iface;
    const link_info_t *link;
    int link_ups;
    double link_up_at;
    const neighbor_t *nb;
    int cap_err;
    const ip_info_t *ip;
    const ping_t *ping;
    int ping_on;
    const char *ping_target;
    double now;
    const char *ip_note;   /* NULL normally; "silent" etc. replaces the address rows */
    const char *downshift_hint;   /* appended in brackets to the downshift row; NULL: none */
} port_view_t;

void tabs_draw_link(const port_view_t *v, rows_t *r);
void tabs_draw_switch(const port_view_t *v, rows_t *r);
void tabs_draw_ip(const port_view_t *v, rows_t *r);

/* helpers the Summary tiles share */
void short_ifname(const char *in, char *out, size_t n);
void short_host(const char *in, char *out, size_t n);
void short_platform(const char *in, char *out, size_t n);
int max_speed(unsigned adv);
void link_str(const link_info_t *l, char *out, size_t n);
unsigned switch_adv(const link_info_t *l, const neighbor_t *nb);
void fmt_mac(const uint8_t *m, char *s, size_t n);

#endif
