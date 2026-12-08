#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "font6x8.h"
#include "render.h"
#include "vt.h"

static void feed(vt *t, const char *s) { vt_feed(t, s, strlen(s)); }
static uint16_t px(int x, int y) { return render_fb[(size_t)y * render_w + x]; }
static const uint16_t WHITE7 = (229 >> 3) << 11 | (229 >> 2) << 5 | (229 >> 3); /* xterm colour 7 */

int main(void)
{
    int c, r;
    render_geometry(FONT_6X8, 320, 170, &c, &r);
    assert(c == 53 && r == 21);
    render_geometry(FONT_7X14, 320, 170, &c, &r);
    assert(c == 45 && r == 12);
    render_geometry(FONT_6X8, 320, 240, &c, &r);
    assert(c == 53 && r == 30);
    render_geometry(FONT_6X8, 800, 480, &c, &r);
    assert(c == 133 && r == 60);

    /* 320x240: row 29 is drawn */
    assert(render_fb == NULL);
    assert(render_set_size(320, 240) == 0 && render_w == 320 && render_h == 240 && render_fb);
    vt *t = vt_new(53, 30, 500);
    feed(t, "\x1b[30;1H\x1b[7m \x1b[0m");
    assert(render(t, FONT_6X8, 0, 0, 1) == 1);
    assert(px(0, 29 * 8) == WHITE7);  /* the reversed space at row 29 */
    vt_free(t);

    /* 320x170: an 'A' at (0,0) in colour 7 on black */
    assert(render_set_size(320, 170) == 0 && render_w == 320 && render_h == 170);
    t = vt_new(53, 21, 500);
    feed(t, "A");
    assert(render(t, FONT_6X8, 0, 0, 1) == 1);
    int ax = -1, ay = -1; /* the first lit pixel of 'A', scanning rows */
    for (int y = 0; y < 8 && ax < 0; y++)
        for (int x = 0; x < 5 && ax < 0; x++)
            if (font6x8['A'][x] >> y & 1) ax = x, ay = y;
    assert(ax >= 0);
    assert(px(ax, ay) == WHITE7);
    assert(px(0, 8) == 0);
    vt_clear_dirty(t);
    assert(render(t, FONT_6X8, 0, 0, 0) == 0); /* nothing dirty */

    /* reverse: the cell's background is colour 7 */
    feed(t, "\r\x1b[7mA");
    assert(render(t, FONT_6X8, 0, 0, 0) == 1);
    assert(px(5, 0) == WHITE7); /* column 5 is always background in the 6x8 cell */
    vt_clear_dirty(t);

    /* a blinking cursor redraws its row without anything dirty */
    assert(render(t, FONT_6X8, 0, 1, 0) == 1);
    assert(render(t, FONT_6X8, 0, 1, 0) == 0);
    assert(render(t, FONT_6X8, 0, 0, 0) == 1);

    /* 7x14 font draws too */
    render_geometry(FONT_7X14, 320, 170, &c, &r);
    vt_resize(t, c, r);
    assert(render(t, FONT_7X14, 0, 0, 1) == 1);
    vt_free(t);

    printf("test_render: ok\n");
    return 0;
}
