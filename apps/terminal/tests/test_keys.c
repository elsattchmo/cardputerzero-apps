#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <linux/input-event-codes.h>
#include "keys.h"

static keys_state ks;
static char out[8];
static int act;

static int key(int code, int app_cursor) { return keys_translate(&ks, code, 1, app_cursor, out, &act); }
static void mod(int code, int down) { assert(keys_translate(&ks, code, down, 0, out, &act) == 0); }
static void is(int n, const char *s) { assert(n == (int)strlen(s) && memcmp(out, s, n) == 0); assert(act == KEYS_NONE); }

int main(void)
{
    is(key(KEY_A, 0), "a");
    mod(KEY_LEFTSHIFT, 1);
    is(key(KEY_A, 0), "A");
    is(key(KEY_2, 0), "@");
    mod(KEY_LEFTSHIFT, 0);

    mod(KEY_LEFTCTRL, 1);
    is(key(KEY_C, 0), "\x03");
    is(key(KEY_LEFTBRACE, 0), "\x1b");
    assert(key(KEY_SPACE, 0) == 1 && out[0] == 0);
    mod(KEY_LEFTCTRL, 0);
    is(key(KEY_C, 0), "c");

    mod(KEY_LEFTALT, 1);
    is(key(KEY_X, 0), "\x1bx");
    is(key(KEY_BACKSPACE, 0), "\x1b\x7f");
    is(key(KEY_ENTER, 0), "\x1b\r");
    is(key(KEY_LEFT, 0), "\x1b\x1b[D");
    is(key(KEY_UP, 1), "\x1b\x1bOA");
    is(key(KEY_HOME, 0), "\x1b\x1b[H");
    is(key(KEY_END, 0), "\x1b\x1b[F");
    is(key(KEY_PAGEUP, 0), "\x1b\x1b[5~");
    is(key(KEY_PAGEDOWN, 0), "\x1b\x1b[6~");
    is(key(KEY_DELETE, 0), "\x1b\x1b[3~");
    mod(KEY_LEFTALT, 0);

    mod(KEY_LEFTCTRL, 1);
    is(key(KEY_SLASH, 0), "\x1f");
    mod(KEY_LEFTCTRL, 0);

    is(key(KEY_UP, 0), "\x1b[A");
    is(key(KEY_UP, 1), "\x1bOA");
    is(key(KEY_ENTER, 0), "\r");
    is(key(KEY_BACKSPACE, 0), "\x7f");
    is(key(KEY_TAB, 0), "\t");
    is(key(KEY_DELETE, 0), "\x1b[3~");

    mod(KEY_FN, 1);
    is(key(KEY_SEMICOLON, 0), "\x1b[A");
    is(key(KEY_SLASH, 0), "\x1b[C");
    mod(KEY_FN, 0);

    mod(KEY_RIGHTSHIFT, 1);
    is(key(KEY_TAB, 0), "\x1b[Z");
    assert(key(KEY_UP, 0) == -1 && act == KEYS_SCROLL_UP);
    assert(key(KEY_DOWN, 0) == -1 && act == KEYS_SCROLL_DOWN);
    mod(KEY_RIGHTSHIFT, 0);

    mod(KEY_RIGHTCTRL, 1);
    assert(key(KEY_EQUAL, 0) == -1 && act == KEYS_FONT_BIGGER);
    assert(key(KEY_MINUS, 0) == -1 && act == KEYS_FONT_SMALLER);
    mod(KEY_RIGHTCTRL, 0);

    is(key(0x1000 | '#', 0), "#");   /* PLAT_RAW_CHAR: the built-in keyboard's Sym layer */
    is(key(0x1000 | '|', 0), "|");
    mod(KEY_LEFTCTRL, 1);
    assert(key(0x1000 | '=', 0) == -1 && act == KEYS_FONT_BIGGER);
    assert(key(0x1000 | '-', 0) == -1 && act == KEYS_FONT_SMALLER);
    mod(KEY_LEFTCTRL, 0);

    assert(keys_translate(&ks, KEY_A, 0, 0, out, &act) == 0);
    assert(keys_translate(&ks, KEY_A, 2, 0, out, &act) == 1);
    printf("test_keys: PASS\n");
    return 0;
}
