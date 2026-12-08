#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "vt.h"

static void feed(vt *t, const char *s) { vt_feed(t, s, strlen(s)); }
static int ch(const vt *t, int x, int y) { return vt_row(t, y, 0)[x].ch; }

int main(void)
{
    vt *t = vt_new(53, 21, 500);

    /* text lands where the cursor is */
    feed(t, "hello");
    assert(ch(t, 0, 0) == 'h' && ch(t, 4, 0) == 'o' && ch(t, 5, 0) == ' ');
    assert(vt_cursor_x(t) == 5 && vt_cursor_y(t) == 0);
    assert(vt_row_dirty(t, 0));
    vt_clear_dirty(t);
    assert(!vt_row_dirty(t, 0));

    /* autowrap: 54 chars at 53 cols */
    feed(t, "\x1b[2J\x1b[H");
    for (int i = 0; i < 53; i++) feed(t, "a");
    feed(t, "b");
    assert(ch(t, 52, 0) == 'a' && ch(t, 0, 1) == 'b');
    assert(vt_cursor_x(t) == 1 && vt_cursor_y(t) == 1);

    /* CUP */
    feed(t, "\x1b[5;10H");
    assert(vt_cursor_x(t) == 9 && vt_cursor_y(t) == 4);

    /* EL 1 */
    feed(t, "\x1b[H\x1b[2Kab\x1b[1K");
    assert(ch(t, 0, 0) == ' ' && ch(t, 1, 0) == ' ');

    /* ED 2 blanks every cell */
    feed(t, "\x1b[3;3Hxyz\x1b[2J");
    for (int y = 0; y < 21; y++)
        for (int x = 0; x < 53; x++) assert(ch(t, x, y) == ' ');

    /* scroll region: LF on its bottom row scrolls only rows 1-3, no scrollback */
    vt *r = vt_new(53, 21, 500);
    feed(r, "\x1b[1;1H0\x1b[2;1H1\x1b[3;1H2\x1b[4;1H3\x1b[5;1H4\x1b[6;1H5");
    feed(r, "\x1b[2;4r\x1b[4;1H");
    vt_clear_dirty(r);
    feed(r, "\n");
    assert(ch(r, 0, 0) == '0' && ch(r, 0, 1) == '2' && ch(r, 0, 2) == '3' && ch(r, 0, 3) == ' ');
    assert(ch(r, 0, 4) == '4' && ch(r, 0, 5) == '5');
    assert(vt_scrollback_len(r) == 0);
    assert(vt_row_dirty(r, 20));
    vt_free(r);

    /* scrollback: 30 LFs at 21 rows */
    vt *s = vt_new(53, 21, 500);
    char line[16];
    for (int i = 0; i < 30; i++) {
        snprintf(line, sizeof line, "L%d\r\n", i);
        feed(s, line);
    }
    assert(vt_scrollback_len(s) >= 9);
    assert(vt_row(s, 0, 1)[0].ch == 'L' && vt_row(s, 0, 1)[1].ch == '9' && vt_row(s, 0, 1)[2].ch == ' ');
    assert(vt_row(s, 0, 0)[0].ch == 'L' && vt_row(s, 0, 0)[1].ch == '1' && vt_row(s, 0, 0)[2].ch == '0');
    vt_free(s);

    /* SGR */
    feed(t, "\x1b[H\x1b[31;44;7mX\x1b[0m");
    const vt_cell *c = &vt_row(t, 0, 0)[0];
    assert(c->fg == 1 && c->bg == 4 && (c->attr & VT_REVERSE));
    feed(t, "\x1b[38;5;196mX\x1b[0m");
    assert(vt_row(t, 0, 0)[1].fg == 9);
    feed(t, "\x1b[38;2;92;92;255;1mX\x1b[m");
    assert(vt_row(t, 0, 0)[2].fg == 12 && (vt_row(t, 0, 0)[2].attr & VT_BOLD));
    feed(t, "Y");
    assert(vt_row(t, 0, 0)[3].fg == 7 && vt_row(t, 0, 0)[3].bg == 0 && vt_row(t, 0, 0)[3].attr == 0);

    /* alternate screen restores the main text and cursor */
    feed(t, "\x1b[2J\x1b[2;3Hmain");
    assert(!vt_alt(t));
    feed(t, "\x1b[?1049h");
    assert(vt_alt(t));
    assert(ch(t, 3, 1) == ' ');
    feed(t, "\x1b[10;10Halt");
    feed(t, "\x1b[?1049l");
    assert(!vt_alt(t));
    assert(ch(t, 2, 1) == 'm' && ch(t, 5, 1) == 'n' && ch(t, 9, 9) == ' ');
    assert(vt_cursor_x(t) == 6 && vt_cursor_y(t) == 1);

    /* DSR and DA */
    char out[64];
    feed(t, "\x1b[4;3H\x1b[6n");
    size_t n = vt_take_reply(t, out, sizeof out);
    assert(n == 6 && memcmp(out, "\x1b[4;3R", 6) == 0);
    assert(vt_take_reply(t, out, sizeof out) == 0);
    feed(t, "\x1b[c");
    n = vt_take_reply(t, out, sizeof out);
    assert(n == 7 && memcmp(out, "\x1b[?1;2c", 7) == 0);

    /* a sequence split across two feeds */
    feed(t, "\x1b[H\x1b[3");
    feed(t, "1mX\x1b[m");
    assert(ch(t, 0, 0) == 'X' && vt_row(t, 0, 0)[0].fg == 1);

    /* UTF-8, also split */
    feed(t, "\x1b[H\x1b[2K\xe2\x94");
    feed(t, "\x80\xc3\xa9Z\xf0\x9f\x98\x80Q");
    assert(ch(t, 0, 0) == 0xC4 && ch(t, 1, 0) == 0x82 && ch(t, 2, 0) == 'Z');
    assert(ch(t, 3, 0) == '?' && ch(t, 4, 0) == 'Q');

    /* cursor visibility, DECCKM, autowrap off */
    feed(t, "\x1b[?25l\x1b[?1h");
    assert(!vt_cursor_visible(t) && vt_app_cursor(t));
    feed(t, "\x1b[?25h\x1b[?1l\x1b[?7l\x1b[H\x1b[2K");
    assert(vt_cursor_visible(t) && !vt_app_cursor(t));
    for (int i = 0; i < 60; i++) feed(t, i < 59 ? "a" : "z");
    assert(ch(t, 52, 0) == 'z' && ch(t, 0, 1) != 'a');
    feed(t, "\x1b[?7h");

    /* OSC is ignored */
    feed(t, "\x1b[2J\x1b[H\x1b]0;title\x07ok\x1b]2;x\x1b\\!");
    assert(ch(t, 0, 0) == 'o' && ch(t, 1, 0) == 'k' && ch(t, 2, 0) == '!');
    /* unknown CSI / charset designation are swallowed */
    feed(t, "\x1b[>0c\x1b[1 q\x1b(B.");
    assert(ch(t, 3, 0) == '.' && vt_take_reply(t, out, sizeof out) == 0);

    /* line editing: ICH DCH ECH IL DL */
    feed(t, "\x1b[H\x1b[2Kabcdef\x1b[1;2H\x1b[2@");
    assert(ch(t, 0, 0) == 'a' && ch(t, 1, 0) == ' ' && ch(t, 3, 0) == 'b');
    feed(t, "\x1b[2P");
    assert(ch(t, 1, 0) == 'b');
    feed(t, "\x1b[2X");
    assert(ch(t, 1, 0) == ' ' && ch(t, 2, 0) == ' ' && ch(t, 3, 0) == 'd');
    feed(t, "\x1b[2;1Hrow1\x1b[1;1H\x1b[L");
    assert(ch(t, 0, 0) == ' ' && ch(t, 0, 1) == 'a' && ch(t, 0, 2) == 'r');
    feed(t, "\x1b[M");
    assert(ch(t, 0, 0) == 'a' && ch(t, 0, 1) == 'r');

    /* reverse index at the top scrolls down; ESC 7 / ESC 8 */
    feed(t, "\x1b[3;4H\x1b" "7\x1b[H\x1bM");
    assert(ch(t, 0, 0) == ' ' && ch(t, 0, 1) == 'a');
    feed(t, "\x1b" "8");
    assert(vt_cursor_x(t) == 3 && vt_cursor_y(t) == 2);
    vt_free(t);

    /* resize with the alternate screen active: cursor clamps, bottom rows kept on both screens */
    vt *z = vt_new(53, 21, 500);
    feed(z, "\x1b[21;1HM\x1b[?1049h\x1b[10;1HA\x1b[21;1HZ\x1b[21;51H");
    assert(vt_cursor_x(z) == 50 && vt_cursor_y(z) == 20);
    vt_resize(z, 45, 12);
    assert(vt_cursor_x(z) == 44 && vt_cursor_y(z) == 11);
    assert(ch(z, 0, 0) == 'A' && ch(z, 0, 11) == 'Z');
    feed(z, "\x1b[?1049l");
    assert(ch(z, 0, 11) == 'M');
    assert(vt_cursor_x(z) == 1 && vt_cursor_y(z) == 11);
    feed(z, "\x1b[99;99H\x1b[6n");
    n = vt_take_reply(z, out, sizeof out);
    assert(n == 8 && memcmp(out, "\x1b[12;45R", 8) == 0);
    vt_free(z);

    /* shrink with the cursor near the top (fresh shell): the top rows stay, nothing goes to scrollback */
    vt *f = vt_new(53, 21, 500);
    feed(f, "a\r\nb\r\nc");
    vt_resize(f, 45, 12);
    assert(ch(f, 0, 0) == 'a' && ch(f, 0, 1) == 'b' && ch(f, 0, 2) == 'c');
    assert(vt_cursor_x(f) == 1 && vt_cursor_y(f) == 2 && vt_scrollback_len(f) == 0);
    vt_free(f);

    /* shrink with the cursor on the last row: the rows dropped off the top go to scrollback */
    vt *q = vt_new(53, 21, 500);
    for (int i = 0; i < 21; i++) {
        snprintf(line, sizeof line, i ? "\r\nL%d" : "L%d", i);
        feed(q, line);
    }
    assert(vt_cursor_y(q) == 20 && vt_scrollback_len(q) == 0);
    vt_resize(q, 45, 12);
    assert(vt_scrollback_len(q) == 9 && vt_cursor_y(q) == 11);
    assert(ch(q, 0, 0) == 'L' && ch(q, 1, 0) == '9' && ch(q, 1, 11) == '2' && ch(q, 2, 11) == '0');
    assert(vt_row(q, 0, 9)[1].ch == '0' && vt_row(q, 8, 9)[1].ch == '8');
    vt_free(q);

    /* shrink then grow back: a full-screen scroll region follows the new height */
    vt *g = vt_new(53, 21, 500);
    vt_resize(g, 45, 12);
    vt_resize(g, 53, 21);
    for (int i = 0; i < 30; i++) {
        snprintf(line, sizeof line, "G%d\r\n", i);
        feed(g, line);
    }
    assert(vt_scrollback_len(g) >= 9 && vt_cursor_y(g) == 20);
    assert(vt_row(g, 19, 0)[0].ch == 'G' && vt_row(g, 19, 0)[1].ch == '2' && vt_row(g, 19, 0)[2].ch == '9');
    vt_free(g);

    /* ESC c resets */
    vt *e = vt_new(10, 3, 10);
    feed(e, "\x1b[31mhi\x1b[?25l\x1b" "c");
    assert(ch(e, 0, 0) == ' ' && vt_cursor_x(e) == 0 && vt_cursor_visible(e));
    feed(e, "q");
    assert(vt_row(e, 0, 0)[0].fg == 7);
    vt_free(e);

    printf("test_vt: PASS\n");
    return 0;
}
