#include "gfx.h"

#include <stdio.h>
#include <string.h>

#include "font_data.h"

uint16_t gfx_fb[GFX_H][GFX_W];

static const struct {
    int w, h;
    const uint8_t *data;
} fonts[] = {
    {FONT_SMALL_W, FONT_SMALL_H, &font_small_data[0][0]},
    {FONT_MID_W, FONT_MID_H, &font_mid_data[0][0]},
    {FONT_BIG_W, FONT_BIG_H, &font_big_data[0][0]},
};

void gfx_clear(uint16_t c)
{
    for (int y = 0; y < GFX_H; y++)
        for (int x = 0; x < GFX_W; x++)
            gfx_fb[y][x] = c;
}

void gfx_rect(int x, int y, int w, int h, uint16_t c)
{
    int x0 = x < 0 ? 0 : x, y0 = y < 0 ? 0 : y;
    int x1 = x + w > GFX_W ? GFX_W : x + w, y1 = y + h > GFX_H ? GFX_H : y + h;
    for (int yy = y0; yy < y1; yy++)
        for (int xx = x0; xx < x1; xx++)
            gfx_fb[yy][xx] = c;
}

void gfx_frame(int x, int y, int w, int h, uint16_t c)
{
    gfx_rect(x, y, w, 1, c);
    gfx_rect(x, y + h - 1, w, 1, c);
    gfx_rect(x, y, 1, h, c);
    gfx_rect(x + w - 1, y, 1, h, c);
}

int gfx_font_w(font_id_t f) { return fonts[f].w; }
int gfx_font_h(font_id_t f) { return fonts[f].h; }

static uint16_t blend(uint16_t bg, uint16_t fg, unsigned a)
{
    unsigned br = bg >> 11, bgc = (bg >> 5) & 0x3f, bb = bg & 0x1f;
    unsigned fr = fg >> 11, fgc = (fg >> 5) & 0x3f, fb = fg & 0x1f;
    unsigned r = (fr * a + br * (255 - a)) / 255;
    unsigned g = (fgc * a + bgc * (255 - a)) / 255;
    unsigned b = (fb * a + bb * (255 - a)) / 255;
    return (uint16_t)(r << 11 | g << 5 | b);
}

static void glyph(font_id_t f, int x, int y, char ch, uint16_t c)
{
    if (ch < 32 || ch > 126)
        ch = '?';
    int w = fonts[f].w, h = fonts[f].h;
    const uint8_t *g = fonts[f].data + (size_t)(ch - 32) * (size_t)(w * h);
    for (int yy = 0; yy < h; yy++) {
        int py = y + yy;
        if (py < 0 || py >= GFX_H)
            continue;
        for (int xx = 0; xx < w; xx++) {
            int px = x + xx;
            unsigned a = g[yy * w + xx];
            if (!a || px < 0 || px >= GFX_W)
                continue;
            gfx_fb[py][px] = a == 255 ? c : blend(gfx_fb[py][px], c, a);
        }
    }
}

int gfx_text(font_id_t f, int x, int y, const char *s, uint16_t c, int max_w)
{
    int w = fonts[f].w;
    if (max_w <= 0)
        max_w = GFX_W - x;
    int max_chars = max_w / w;
    int len = (int)strlen(s);
    for (int i = 0; i < len && i < max_chars; i++) {
        char ch = (len > max_chars && i == max_chars - 1) ? '~' : s[i];
        glyph(f, x, y, ch, c);
        x += w;
    }
    return x;
}

void gfx_text_r(font_id_t f, int x_right, int y, const char *s, uint16_t c)
{
    gfx_text(f, x_right - (int)strlen(s) * fonts[f].w, y, s, c, 0);
}

int gfx_save_ppm(const char *path)
{
    FILE *fp = fopen(path, "wb");
    if (!fp)
        return -1;
    fprintf(fp, "P6\n%d %d\n255\n", GFX_W, GFX_H);
    for (int y = 0; y < GFX_H; y++)
        for (int x = 0; x < GFX_W; x++) {
            uint16_t p = gfx_fb[y][x];
            uint8_t rgb[3] = {(uint8_t)((p >> 11) * 255 / 31), (uint8_t)(((p >> 5) & 63) * 255 / 63),
                              (uint8_t)((p & 31) * 255 / 31)};
            fwrite(rgb, 1, 3, fp);
        }
    return fclose(fp);
}
