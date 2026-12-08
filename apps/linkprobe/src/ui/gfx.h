/* Minimal 320x170 RGB565 canvas with anti-aliased monospace text. */
#ifndef LP_GFX_H
#define LP_GFX_H

#include <stdint.h>

#define GFX_W 320
#define GFX_H 170

typedef enum { FONT_SMALL = 0, FONT_MID, FONT_BIG } font_id_t;

#define RGB(r, g, b) ((uint16_t)((((r) & 0xf8) << 8) | (((g) & 0xfc) << 3) | ((b) >> 3)))

extern uint16_t gfx_fb[GFX_H][GFX_W];

void gfx_clear(uint16_t c);
void gfx_rect(int x, int y, int w, int h, uint16_t c);
void gfx_frame(int x, int y, int w, int h, uint16_t c);
int gfx_font_w(font_id_t f);
int gfx_font_h(font_id_t f);
/* Draws text clipped to max_w pixels (<=0: to screen edge); text that does
 * not fit ends in "~". Returns the x after the last glyph. */
int gfx_text(font_id_t f, int x, int y, const char *s, uint16_t c, int max_w);
/* Right-aligned variant: text ends at x_right. */
void gfx_text_r(font_id_t f, int x_right, int y, const char *s, uint16_t c);
/* Write the canvas as a binary PPM (for screenshots). */
int gfx_save_ppm(const char *path);

#endif
