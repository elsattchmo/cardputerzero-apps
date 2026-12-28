#include <linux/input-event-codes.h>
#include <string.h>
#include "keys.h"

/* US layout, same rows as key_char in linkprobe's plat_fbdev.c plus [ ] \ ' ` ; , . / */
static char key_char(int code, int sh)
{
    static const char *row1 = "1234567890", *row1s = "!@#$%^&*()", *rowq = "qwertyuiop", *rowa = "asdfghjkl",
                      *rowz = "zxcvbnm";
    char c = 0;
    if (code >= KEY_1 && code <= KEY_0) return (sh ? row1s : row1)[code - KEY_1];
    if (code >= KEY_Q && code <= KEY_P) c = rowq[code - KEY_Q];
    if (code >= KEY_A && code <= KEY_L) c = rowa[code - KEY_A];
    if (code >= KEY_Z && code <= KEY_M) c = rowz[code - KEY_Z];
    if (c) return sh ? (char)(c - 32) : c;
    switch (code) {
    case KEY_SPACE: return ' ';
    case KEY_MINUS: return sh ? '_' : '-';
    case KEY_EQUAL: return sh ? '+' : '=';
    case KEY_LEFTBRACE: return sh ? '{' : '[';
    case KEY_RIGHTBRACE: return sh ? '}' : ']';
    case KEY_BACKSLASH: return sh ? '|' : '\\';
    case KEY_APOSTROPHE: return sh ? '"' : '\'';
    case KEY_GRAVE: return sh ? '~' : '`';
    case KEY_SEMICOLON: return sh ? ':' : ';';
    case KEY_COMMA: return sh ? '<' : ',';
    case KEY_DOT: return sh ? '>' : '.';
    case KEY_SLASH: return sh ? '?' : '/';
    }
    return 0;
}

static int put(char *out, const char *s)
{
    int n = (int)strlen(s);
    memcpy(out, s, n);
    return n;
}

int keys_translate(keys_state *k, int code, int value, int app_cursor, char *out, int *action)
{
    int bit = 0, sh, ctrl;
    char c;
    *action = KEYS_NONE;
    switch (code) {
    case KEY_LEFTSHIFT: case KEY_RIGHTSHIFT: bit = MOD_SHIFT; break;
    case KEY_LEFTCTRL: case KEY_RIGHTCTRL: bit = MOD_CTRL; break;
    case KEY_LEFTALT: case KEY_RIGHTALT: bit = MOD_ALT; break;
    case KEY_FN: bit = MOD_FN; break;
    }
    if (bit) {
        if (value) k->mods |= bit; else k->mods &= ~bit;
        return 0;
    }
    if (value == 0) return 0;
    char sym = code & KEYS_SYM ? (char)(code & 0x7f) : 0;   /* the built-in keyboard's Sym layer */
    sh = k->mods & MOD_SHIFT;
    ctrl = k->mods & MOD_CTRL;

    if (k->mods & MOD_FN)   /* Fn + ; . , / = arrows */
        switch (code) {
        case KEY_SEMICOLON: code = KEY_UP; break;
        case KEY_DOT: code = KEY_DOWN; break;
        case KEY_COMMA: code = KEY_LEFT; break;
        case KEY_SLASH: code = KEY_RIGHT; break;
        }

    if (ctrl && (code == KEY_EQUAL || sym == '=' || sym == '+')) { *action = KEYS_FONT_BIGGER; return -1; }
    if (ctrl && (code == KEY_MINUS || sym == '-')) { *action = KEYS_FONT_SMALLER; return -1; }
    if (sh && code == KEY_UP) { *action = KEYS_SCROLL_UP; return -1; }
    if (sh && code == KEY_DOWN) { *action = KEYS_SCROLL_DOWN; return -1; }

    int n = (k->mods & MOD_ALT) ? 1 : 0; /* Alt: ESC before whatever the key sends */
    out[0] = '\x1b';
    switch (code) {
    case KEY_UP: case KEY_DOWN: case KEY_RIGHT: case KEY_LEFT: {
        static const char dir[] = { [KEY_UP] = 'A', [KEY_DOWN] = 'B', [KEY_RIGHT] = 'C', [KEY_LEFT] = 'D' };
        out[n] = '\x1b';
        out[n + 1] = app_cursor ? 'O' : '[';
        out[n + 2] = dir[code];
        return n + 3;
    }
    case KEY_HOME: return n + put(out + n, "\x1b[H");
    case KEY_END: return n + put(out + n, "\x1b[F");
    case KEY_PAGEUP: return n + put(out + n, "\x1b[5~");
    case KEY_PAGEDOWN: return n + put(out + n, "\x1b[6~");
    case KEY_DELETE: return n + put(out + n, "\x1b[3~");
    case KEY_ENTER: return n + put(out + n, "\r");
    case KEY_BACKSPACE: return n + put(out + n, "\x7f");
    case KEY_TAB: return n + put(out + n, sh ? "\x1b[Z" : "\t");
    }

    c = sym ? sym : key_char(code, sh);
    if (!c) return 0;
    if (ctrl) {
        if (c == ' ') c = 0;
        else if (c == '/') c = 0x1f;
        else if (c >= 'a' && c <= 'z') c &= 0x1f;
        else if (c >= '@' && c <= '_') c &= 0x1f;
    }
    out[n] = c;
    return n + 1;
}
