#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "esp_err.h"
#include "panel_types.h"

esp_err_t display_init(void);
void display_size(int *w, int *h);                 /* logical size for the current rotation */
void display_set_rotation(int quarter_turns);      /* 0..3; 1 = landscape 800x480 (default) */
int  display_rotation(void);
void display_blit(const panel_blit *b, const uint16_t *px);      /* raw RGB565, scaled */
esp_err_t display_blit_jpeg(const panel_blit *b, const uint8_t *jpg, size_t n);
void display_fill(int x, int y, int w, int h, uint16_t c);
void display_fill_fb(int x, int y, int w, int h, uint16_t c);   /* into fb even between pic_begin/end: never the canvas, so no mtx needed */
void display_present(void);
/* VIEW: the host's vw x vh picture scaled onto area_h rows (stretch, or zoom = the same both ways), by the PPA.
 * vh 0: 1:1. Between display_pic_begin/end the picture's draws go to a landscape canvas; display_pic_flush has the PPA
 * turn what changed onto the panel in two steps. display_pic_take, under the caller's lock that also covers the
 * canvas draws: the pass to make (1:1: the changed rectangles' union, clipped to area_h rows; VIEW: the whole picture),
 * and the changes are cleared; returns 1 and the logical rows it will cover [y0, y1), or 0 if nothing changed.
 * display_pic_put: that PPA pass, with no caller lock needed (it takes the fb lock), so the canvas keeps taking draws
 * meanwhile; those are in the next take. */
void display_view(int vw, int vh, int zoom, int area_h);
int  display_view_on(void);
int  display_pic_begin(void);   /* 1: into the canvas; 0: straight into fb (no PPA) */
int display_pic_end(void);   /* true after decoding a whole view */
typedef struct { int x, y, w, h, ox, oy; float sx, sy; } display_pic;   /* canvas block, scale, logical spot */
int  display_pic_take(int area_h, display_pic *p, int *y0, int *y1);
void display_pic_put(const display_pic *p);
void display_pic_copy(uint16_t *dst, const display_pic *p);
/* that PPA pass from any RGB565 source sw x sh (the cast's remote framebuffer): block x, y, w, h scaled by sx, sy onto
 * logical ox, oy; it takes the fb lock. display_pic_put(p) is display_put_from(canvas, lw, lh, p) */
void display_put_from(const uint16_t *src, int sw, int sh, const display_pic *p);
/* fb lock (recursive): every fb writer takes it; hold it across several draws that must land together. Never take
 * another lock (cyd's mtx) while holding it */
void display_lock(void);
void display_unlock(void);
void display_backlight(int percent, int fade_ms);
int  display_backlight_get(void);
void display_splash(uint32_t t);
/* camera preview: YUV420 frame -> scaled, rotated, centred on the panel by the PPA (no CPU per pixel) */
void display_preview_yuv420(const void *yuv, int w, int h);
/* text and shapes for the firmware's own UI (key bar, status line, messages); logical coordinates */
int  display_text(int x, int y, const char *s, uint16_t fg, uint16_t bg);   /* returns the x after the text */
int  display_text_width(const char *s);
void display_triangle(int x0, int y0, int x1, int y1, int x2, int y2, uint16_t c);
/* cydproto JPEG: a baseline JPEG with its top-left at x,y (its size from its header), clipped to max_y */
esp_err_t display_jpeg_at(int x, int y, const uint8_t *jpg, size_t n, int max_y);
/* a w x h baseline JPEG into dst (the cast's vnc_fb), its rows stride pixels apart; ESP_ERR_INVALID_ARG when its size
 * differs. Its SOF may be rewritten (display_jpeg_fit). A refusal is logged with its geometry unless quiet. The hardware
 * decoder and its buffer are shared with the JPEG blits, under their own mutex */
esp_err_t display_jpeg_decode(uint8_t *jpg, size_t n, uint16_t *dst, int stride, int w, int h, int quiet);
void display_jpeg_trim(void);   /* the cast's end: the decoder's buffer freed if a JPEG grew it past the screen's */
/* a JPEG's baseline SOF (FF C0: +5 height, +7 width, +9 components, +11 the first one's sampling): its offset, or -1
 * when none comes before the scan. Shared with p4sim's stand-in decoder */
static inline int display_jpeg_sof(const uint8_t *j, size_t n)
{
    size_t i = 2;
    while (i + 4 <= n && j[i] == 0xFF) {
        uint8_t m = j[i + 1];
        if (m == 0xFF) { i++; continue; }   /* a fill byte */
        if (m == 0xC0) return i + 12 <= n ? (int)i : -1;
        if (m == 0xDA || m == 0xD9) return -1;
        i += 2 + (size_t)(j[i + 2] << 8 | j[i + 3]);
    }
    return -1;
}
/* the SOF at o says w x h: 0, else -1. esp_driver_jpeg refuses a picture whose width x height isn't a multiple of 8 (a
 * 37x5 Tight rect, say); its scan has whole MCUs anyway, so such a SOF is rewritten to the MCU-padded size, which
 * decodes the same MCUs into the same output (the padding is never copied out) */
static inline int display_jpeg_fit(uint8_t *j, int o, int w, int h)
{
    if (o < 0 || (j[o + 5] << 8 | j[o + 6]) != h || (j[o + 7] << 8 | j[o + 8]) != w) return -1;
    if ((w * h) % 8 == 0) return 0;
    int mx = j[o + 9] == 1 ? 8 : (j[o + 11] >> 4) * 8, my = j[o + 9] == 1 ? 8 : (j[o + 11] & 15) * 8;
    if (!mx || !my) return 0;   /* no sampling factor: the decoder refuses it anyway */
    int pw = (w + mx - 1) / mx * mx, ph = (h + my - 1) / my * my;
    j[o + 5] = (uint8_t)(ph >> 8); j[o + 6] = (uint8_t)ph; j[o + 7] = (uint8_t)(pw >> 8); j[o + 8] = (uint8_t)pw;
    return 0;
}
/* the decoder's output (out bytes, each side padded up to its mx x my MCU) -> the first rows of its w x h into dst, rows
 * dstride pixels apart; -1 (nothing copied) when out isn't that padded size. Shared with p4sim's stand-in decoder */
static inline int display_jpeg_rows(uint16_t *dst, int dstride, const uint16_t *src, uint32_t out, int mx, int my,
                                    int w, int h, int rows)
{
    int sw = (w + mx - 1) / mx * mx, sh = (h + my - 1) / my * my;
    if (out != (uint32_t)sw * (uint32_t)sh * 2) return -1;
    for (int y = 0; y < rows; y++) memcpy(dst + (size_t)y * dstride, src + (size_t)y * sw, (size_t)w * 2);
    return 0;
}
/* map a physical touch point to logical coordinates */
void display_phys_to_logical(int px, int py, int *lx, int *ly);
