#include "render.h"

#include <stdlib.h>
#include <string.h>

#include "font6x8.h"
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-const-variable" /* font_data.h also holds fonts we don't use */
#include "ui/font_data.h"
#pragma GCC diagnostic pop

uint16_t *render_fb;
int render_w, render_h;

#define RGB(r, g, b) (uint16_t)(((r) >> 3) << 11 | ((g) >> 2) << 5 | ((b) >> 3))
static const uint16_t pal[16] = { /* xterm defaults */
    RGB(0, 0, 0),       RGB(205, 0, 0),   RGB(0, 205, 0),   RGB(205, 205, 0), RGB(0, 0, 238),   RGB(205, 0, 205),
    RGB(0, 205, 205),   RGB(229, 229, 229), RGB(127, 127, 127), RGB(255, 0, 0), RGB(0, 255, 0), RGB(255, 255, 0),
    RGB(92, 92, 255),   RGB(255, 0, 255), RGB(0, 255, 255), RGB(255, 255, 255)};

static int force_full = 1, last_font = -1, last_view = -1, cur_x = -1, cur_y = -1, cur_on;

int render_set_size(int w, int h)
{
    uint16_t *p = realloc(render_fb, (size_t)w * h * sizeof *p);
    if (!p) return -1;
    render_fb = p, render_w = w, render_h = h, force_full = 1;
    memset(render_fb, 0, (size_t)w * h * sizeof *p);
    return 0;
}

static void cell_size(int font, int *cw, int *ch)
{
    *cw = font == FONT_7X14 ? FONT_SMALL_W : 6;
    *ch = font == FONT_7X14 ? FONT_SMALL_H : 8;
}

void render_geometry(int font, int w, int h, int *cols, int *rows)
{
    int cw, ch;
    cell_size(font, &cw, &ch);
    *cols = w / cw, *rows = h / ch;
}

static uint16_t blend(uint16_t fg, uint16_t bg, int a)
{
    int r = ((bg >> 11) * (255 - a) + (fg >> 11) * a) / 255;
    int g = (((bg >> 5) & 63) * (255 - a) + ((fg >> 5) & 63) * a) / 255;
    int b = ((bg & 31) * (255 - a) + (fg & 31) * a) / 255;
    return (uint16_t)(r << 11 | g << 5 | b);
}

/* the 7x14 font is ASCII only: CP437 box drawing becomes - | +, everything else outside ASCII ? */
static int ascii(uint8_t c)
{
    if (c >= 0x20 && c < 0x7f) return c;
    if (c == 0xb3 || c == 0xba) return '|';
    if (c == 0xc4 || c == 0xcd) return '-';
    if (c >= 0xb4 && c <= 0xda) return '+';
    return '?';
}

static void draw_cell(int font, int px, int py, vt_cell c, int cursor)
{
    int fgi = c.fg & 15, bgi = c.bg & 15;
    if ((c.attr & VT_BOLD) && fgi < 8) fgi += 8;
    uint16_t fg = pal[fgi], bg = pal[bgi], t;
    if (c.attr & VT_REVERSE) t = fg, fg = bg, bg = t;
    if (cursor) t = fg, fg = bg, bg = t;
    int cw, chh;
    cell_size(font, &cw, &chh);
    for (int y = 0; y < chh; y++) {
        uint16_t *row = render_fb + (size_t)(py + y) * render_w + px;
        if ((c.attr & VT_UNDERLINE) && y == chh - 1) {
            for (int x = 0; x < cw; x++) row[x] = fg;
            continue;
        }
        for (int x = 0; x < cw; x++) {
            if (font == FONT_7X14)
                row[x] = blend(fg, bg, font_small_data[ascii(c.ch) - 0x20][y * FONT_SMALL_W + x]);
            else
                row[x] = x < 5 && (font6x8[c.ch][x] >> y & 1) ? fg : bg;
        }
    }
}

static void draw_row(const vt *t, int font, int view_off, int y, int cols, int cx)
{
    int cw, ch;
    cell_size(font, &cw, &ch);
    const vt_cell *r = vt_row(t, y, view_off);
    for (int x = 0; x < cols; x++) draw_cell(font, x * cw, y * ch, r[x], x == cx);
}

int render(const vt *t, int font, int view_off, int blink_on, int full)
{
    if (!render_fb) return 0;
    if (vt_alt(t)) view_off = 0;
    int cols, rows, cw, ch;
    render_geometry(font, render_w, render_h, &cols, &rows);
    cell_size(font, &cw, &ch);
    if (force_full || font != last_font || view_off != last_view) full = 1;
    int on = vt_cursor_visible(t) && blink_on && view_off == 0;
    int cx = vt_cursor_x(t), cy = vt_cursor_y(t);
    if (cx >= cols) cx = cols - 1; /* pending wrap */
    int moved = on != cur_on || cx != cur_x || cy != cur_y;
    if (full) memset(render_fb, 0, (size_t)render_w * render_h * sizeof *render_fb); /* the margins */
    int drawn = 0;
    for (int y = 0; y < rows; y++) {
        if (full || vt_row_dirty(t, y) || (moved && (y == cy || y == cur_y))) {
            draw_row(t, font, view_off, y, cols, on && y == cy ? cx : -1);
            drawn = 1;
        }
    }
    force_full = 0, last_font = font, last_view = view_off, cur_x = cx, cur_y = cy, cur_on = on;
    return drawn;
}

void render_title(const char *text)
{
    if (!render_fb) return;
    memset(render_fb, 0, (size_t)render_w * render_h * sizeof *render_fb);
    int y0 = (render_h - 12) / 2, x0 = (render_w - (int)strlen(text) * 6) / 2;
    if (x0 < 0) x0 = 0;
    for (int y = y0; y < y0 + 12; y++)
        for (int x = 0; x < render_w; x++) render_fb[(size_t)y * render_w + x] = pal[4];
    for (int i = 0; text[i] && x0 + (i + 1) * 6 <= render_w; i++)
        draw_cell(FONT_6X8, x0 + i * 6, y0 + 2, (vt_cell){(uint8_t)text[i], 15, 4, 0}, 0);
    force_full = 1;
}
