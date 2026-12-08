/* Draws a vt screen into an RGB565 canvas the size of the framebuffer, in the 6x8 (glcdfont) or 7x14 font. */
#ifndef RENDER_H
#define RENDER_H
#include <stdint.h>
#include "vt.h"

enum { FONT_6X8 = 0, FONT_7X14 = 1 };
/* The canvas: w x h RGB565, (re)allocated by render_set_size; NULL before. */
extern uint16_t *render_fb;
extern int render_w, render_h;
int render_set_size(int w, int h);                                  /* 0, or -1 on allocation failure (keeps the old canvas) */
void render_geometry(int font, int w, int h, int *cols, int *rows); /* w/cell_w x h/cell_h */
/* Draw dirty rows (all if full) of t into render_fb with the given view offset; cursor as a block if visible &&
 * blink_on && view_off==0. Also redraws the rows the cursor left and entered (vt does not mark cursor moves dirty).
 * While t is on the alternate screen, view_off is treated as 0. Returns 1 if anything was drawn.
 * t must be render_geometry(font, render_w, render_h) in size. The caller clears t's dirty rows afterwards. */
int render(const vt *t, int font, int view_off, int blink_on, int full);
void render_title(const char *text); /* one-line bar, used for ~1 s at start */

#endif
