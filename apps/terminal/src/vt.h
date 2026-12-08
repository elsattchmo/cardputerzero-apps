/* VT screen model and escape-sequence parser: text, colours, cursor, scrollback, the alternate screen, replies. */
#ifndef VT_H
#define VT_H
#include <stddef.h>
#include <stdint.h>

enum { VT_BOLD = 1, VT_REVERSE = 2, VT_UNDERLINE = 4 };
typedef struct { uint8_t ch; uint8_t fg, bg; uint8_t attr; } vt_cell; /* ch is CP437; fg/bg 0-15, default fg 7 bg 0 */
typedef struct vt vt;

vt *vt_new(int cols, int rows, int scrollback);   /* scrollback lines, 500 in the app */
void vt_free(vt *);
void vt_feed(vt *, const char *buf, size_t n);     /* keeps parser + UTF-8 state between calls */
void vt_resize(vt *, int cols, int rows);          /* keeps the bottom rows, clamps cursor/scroll region, both screens */
const vt_cell *vt_row(const vt *, int y, int view_off); /* view_off 0 = live; >0 lines back into scrollback */
int vt_cursor_x(const vt *);
int vt_cursor_y(const vt *);
int vt_cursor_visible(const vt *);
int vt_scrollback_len(const vt *);
int vt_alt(const vt *);                           /* 1 while the alternate screen is active */
int vt_app_cursor(const vt *);                     /* DECCKM (ESC[?1h) */
size_t vt_take_reply(vt *, char *out, size_t max); /* bytes owed to the shell: DSR "\x1b[<r>;<c>R", DA "\x1b[?1;2c" */
int vt_row_dirty(const vt *, int y);               /* any scroll, clear or screen switch marks every row */
void vt_clear_dirty(vt *);

#endif
