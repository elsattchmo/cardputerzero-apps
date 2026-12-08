#include "vt.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { S_GROUND, S_ESC, S_ESC_INT, S_CSI, S_OSC };
#define NPARAM 16

struct vt {
    int cols, rows;
    vt_cell *grid[2]; /* main, alternate */
    int alt;
    int cx, cy, wrap_pending;
    int sx, sy;       /* ESC 7 / ?1049h saved cursor */
    int top, bot;     /* scroll region, inclusive */
    int autowrap, cursor_vis, app_cursor;
    uint8_t fg, bg, attr;
    vt_cell *sb;      /* scrollback ring: sb_cap lines of cols cells */
    int sb_cap, sb_len, sb_head; /* sb_head = slot for the next line */
    uint8_t *dirty;
    int state;
    int param[NPARAM], nparam;
    char priv, inter;
    uint32_t cp;
    int utf_need;
    char reply[64];
    size_t reply_len;
};

/* Unicode for CP437 0x80-0xFF */
static const uint16_t cp437_hi[128] = {
    0x00C7, 0x00FC, 0x00E9, 0x00E2, 0x00E4, 0x00E0, 0x00E5, 0x00E7, 0x00EA, 0x00EB, 0x00E8, 0x00EF, 0x00EE, 0x00EC, 0x00C4, 0x00C5,
    0x00C9, 0x00E6, 0x00C6, 0x00F4, 0x00F6, 0x00F2, 0x00FB, 0x00F9, 0x00FF, 0x00D6, 0x00DC, 0x00A2, 0x00A3, 0x00A5, 0x20A7, 0x0192,
    0x00E1, 0x00ED, 0x00F3, 0x00FA, 0x00F1, 0x00D1, 0x00AA, 0x00BA, 0x00BF, 0x2310, 0x00AC, 0x00BD, 0x00BC, 0x00A1, 0x00AB, 0x00BB,
    0x2591, 0x2592, 0x2593, 0x2502, 0x2524, 0x2561, 0x2562, 0x2556, 0x2555, 0x2563, 0x2551, 0x2557, 0x255D, 0x255C, 0x255B, 0x2510,
    0x2514, 0x2534, 0x252C, 0x251C, 0x2500, 0x253C, 0x255E, 0x255F, 0x255A, 0x2554, 0x2569, 0x2566, 0x2560, 0x2550, 0x256C, 0x2567,
    0x2568, 0x2564, 0x2565, 0x2559, 0x2558, 0x2552, 0x2553, 0x256B, 0x256A, 0x2518, 0x250C, 0x2588, 0x2584, 0x258C, 0x2590, 0x2580,
    0x03B1, 0x00DF, 0x0393, 0x03C0, 0x03A3, 0x03C3, 0x00B5, 0x03C4, 0x03A6, 0x0398, 0x03A9, 0x03B4, 0x221E, 0x03C6, 0x03B5, 0x2229,
    0x2261, 0x00B1, 0x2265, 0x2264, 0x2320, 0x2321, 0x00F7, 0x2248, 0x00B0, 0x2219, 0x00B7, 0x221A, 0x207F, 0x00B2, 0x25A0, 0x00A0,
};

/* xterm's default 16 colours */
static const uint8_t pal16[16][3] = {
    {0, 0, 0}, {205, 0, 0}, {0, 205, 0}, {205, 205, 0}, {0, 0, 238}, {205, 0, 205}, {0, 205, 205}, {229, 229, 229},
    {127, 127, 127}, {255, 0, 0}, {0, 255, 0}, {255, 255, 0}, {92, 92, 255}, {255, 0, 255}, {0, 255, 255}, {255, 255, 255},
};

static uint8_t to_cp437(uint32_t u)
{
    if (u < 0x80) return u >= 0x20 ? (uint8_t)u : '?';
    for (int i = 0; i < 128; i++)
        if (cp437_hi[i] == u) return (uint8_t)(0x80 + i);
    return '?';
}

static uint8_t nearest16(int r, int g, int b)
{
    int best = 0, bd = 1 << 30;
    for (int i = 0; i < 16; i++) {
        int dr = r - pal16[i][0], dg = g - pal16[i][1], db = b - pal16[i][2];
        int d = dr * dr + dg * dg + db * db;
        if (d < bd) bd = d, best = i;
    }
    return (uint8_t)best;
}

static uint8_t from256(int n)
{
    static const int lv[6] = {0, 95, 135, 175, 215, 255};
    if (n < 16) return (uint8_t)(n < 0 ? 0 : n);
    if (n < 232) { n -= 16; return nearest16(lv[n / 36], lv[n / 6 % 6], lv[n % 6]); }
    int g = 8 + 10 * ((n > 255 ? 255 : n) - 232);
    return nearest16(g, g, g);
}

static vt_cell blank(const vt *t) { return (vt_cell){' ', t->fg, t->bg, 0}; }
static vt_cell *line(vt *t, int y) { return t->grid[t->alt] + (size_t)y * t->cols; }
static void dirty_all(vt *t) { memset(t->dirty, 1, t->rows); }

static void fill(vt *t, int y, int x0, int x1) /* blank cols [x0, x1) of row y */
{
    vt_cell *l = line(t, y), b = blank(t);
    for (int x = x0; x < x1; x++) l[x] = b;
    t->dirty[y] = 1;
}

static void sb_push(vt *t, const vt_cell *l)
{
    if (!t->sb_cap) return;
    memcpy(t->sb + (size_t)t->sb_head * t->cols, l, sizeof(vt_cell) * t->cols);
    t->sb_head = (t->sb_head + 1) % t->sb_cap;
    if (t->sb_len < t->sb_cap) t->sb_len++;
}

static void scroll_up(vt *t, int top, int bot, int n, int keep)
{
    if (n > bot - top + 1) n = bot - top + 1;
    for (int i = 0; keep && i < n; i++) sb_push(t, line(t, top + i));
    memmove(line(t, top), line(t, top + n), sizeof(vt_cell) * t->cols * (bot - top + 1 - n));
    for (int y = bot - n + 1; y <= bot; y++) fill(t, y, 0, t->cols);
    dirty_all(t);
}

static void scroll_down(vt *t, int top, int bot, int n)
{
    if (n > bot - top + 1) n = bot - top + 1;
    memmove(line(t, top + n), line(t, top), sizeof(vt_cell) * t->cols * (bot - top + 1 - n));
    for (int y = top; y < top + n; y++) fill(t, y, 0, t->cols);
    dirty_all(t);
}

static void index_down(vt *t) /* LF / IND */
{
    if (t->cy == t->bot)
        scroll_up(t, t->top, t->bot, 1, !t->alt && t->top == 0 && t->bot == t->rows - 1);
    else if (t->cy < t->rows - 1)
        t->cy++;
}

static void clear_screen(vt *t)
{
    for (int y = 0; y < t->rows; y++) fill(t, y, 0, t->cols);
}

static void move_to(vt *t, int x, int y)
{
    t->cx = x < 0 ? 0 : x >= t->cols ? t->cols - 1 : x;
    t->cy = y < 0 ? 0 : y >= t->rows ? t->rows - 1 : y;
    t->wrap_pending = 0;
}

static void reset(vt *t)
{
    t->alt = 0;
    t->fg = 7, t->bg = 0, t->attr = 0;
    t->top = 0, t->bot = t->rows - 1;
    t->autowrap = 1, t->cursor_vis = 1, t->app_cursor = 0;
    t->sx = t->sy = 0;
    t->state = S_GROUND, t->utf_need = 0;
    clear_screen(t);
    move_to(t, 0, 0);
}

vt *vt_new(int cols, int rows, int scrollback)
{
    vt *t = calloc(1, sizeof *t);
    if (!t) return NULL;
    t->cols = cols, t->rows = rows, t->sb_cap = scrollback;
    t->grid[0] = calloc((size_t)cols * rows, sizeof(vt_cell));
    t->grid[1] = calloc((size_t)cols * rows, sizeof(vt_cell));
    t->sb = calloc((size_t)cols * (scrollback ? scrollback : 1), sizeof(vt_cell));
    t->dirty = calloc(rows, 1);
    if (!t->grid[0] || !t->grid[1] || !t->sb || !t->dirty) { vt_free(t); return NULL; }
    reset(t);
    t->alt = 1, clear_screen(t), t->alt = 0;
    return t;
}

void vt_free(vt *t)
{
    if (!t) return;
    free(t->grid[0]), free(t->grid[1]), free(t->sb), free(t->dirty), free(t);
}

static void put(vt *t, uint8_t c)
{
    if (t->wrap_pending && t->autowrap) {
        t->cx = 0;
        index_down(t);
    }
    t->wrap_pending = 0;
    line(t, t->cy)[t->cx] = (vt_cell){c, t->fg, t->bg, t->attr};
    t->dirty[t->cy] = 1;
    if (t->cx < t->cols - 1) t->cx++;
    else t->wrap_pending = 1;
}

static void reply(vt *t, const char *s)
{
    size_t n = strlen(s);
    if (t->reply_len + n <= sizeof t->reply) memcpy(t->reply + t->reply_len, s, n), t->reply_len += n;
}

static void set_alt(vt *t, int on)
{
    if (on == t->alt) return;
    if (on) {
        t->sx = t->cx, t->sy = t->cy;
        t->alt = 1;
        clear_screen(t);
    } else {
        t->alt = 0;
        move_to(t, t->sx, t->sy);
    }
    dirty_all(t);
}

static void sgr(vt *t)
{
    if (!t->nparam) t->nparam = 1, t->param[0] = 0;
    for (int i = 0; i < t->nparam; i++) {
        int p = t->param[i];
        if (p == 0) t->fg = 7, t->bg = 0, t->attr = 0;
        else if (p == 1) t->attr |= VT_BOLD;
        else if (p == 4) t->attr |= VT_UNDERLINE;
        else if (p == 7) t->attr |= VT_REVERSE;
        else if (p == 22) t->attr &= ~VT_BOLD;
        else if (p == 24) t->attr &= ~VT_UNDERLINE;
        else if (p == 27) t->attr &= ~VT_REVERSE;
        else if (p >= 30 && p <= 37) t->fg = p - 30;
        else if (p == 39) t->fg = 7;
        else if (p >= 40 && p <= 47) t->bg = p - 40;
        else if (p == 49) t->bg = 0;
        else if (p >= 90 && p <= 97) t->fg = p - 90 + 8;
        else if (p >= 100 && p <= 107) t->bg = p - 100 + 8;
        else if (p == 38 || p == 48) {
            uint8_t c;
            if (i + 2 < t->nparam && t->param[i + 1] == 5) c = from256(t->param[i + 2]), i += 2;
            else if (i + 4 < t->nparam && t->param[i + 1] == 2)
                c = nearest16(t->param[i + 2], t->param[i + 3], t->param[i + 4]), i += 4;
            else return;
            if (p == 38) t->fg = c; else t->bg = c;
        }
    }
}

static void csi(vt *t, char f)
{
    int p0 = t->nparam ? t->param[0] : 0, n = p0 ? p0 : 1;
    int p1 = t->nparam > 1 && t->param[1] ? t->param[1] : 1;
    if (t->inter) return;
    if (t->priv == '?') {
        if (f != 'h' && f != 'l') return;
        for (int i = 0; i < t->nparam; i++) {
            int on = f == 'h';
            switch (t->param[i]) {
            case 1: t->app_cursor = on; break;
            case 7: t->autowrap = on; break;
            case 25: t->cursor_vis = on; break;
            case 1049: set_alt(t, on); break;
            }
        }
        return;
    }
    if (t->priv) return;
    char buf[32];
    int up_lim = t->cy >= t->top ? t->top : 0, down_lim = t->cy <= t->bot ? t->bot : t->rows - 1; /* stop at the margins */
    switch (f) {
    case 'A': move_to(t, t->cx, t->cy - n < up_lim ? up_lim : t->cy - n); break;
    case 'B': move_to(t, t->cx, t->cy + n > down_lim ? down_lim : t->cy + n); break;
    case 'C': move_to(t, t->cx + n, t->cy); break;
    case 'D': move_to(t, t->cx - n, t->cy); break;
    case 'H': case 'f': move_to(t, p1 - 1, n - 1); break;
    case 'G': move_to(t, n - 1, t->cy); break;
    case 'd': move_to(t, t->cx, n - 1); break;
    case 'J':
        if (p0 == 0) {
            fill(t, t->cy, t->cx, t->cols);
            for (int y = t->cy + 1; y < t->rows; y++) fill(t, y, 0, t->cols);
        } else if (p0 == 1) {
            for (int y = 0; y < t->cy; y++) fill(t, y, 0, t->cols);
            fill(t, t->cy, 0, t->cx + 1);
        } else if (p0 == 2) {
            clear_screen(t);
        } else if (p0 == 3) {
            t->sb_len = 0;
        }
        dirty_all(t);
        break;
    case 'K':
        if (p0 == 0) fill(t, t->cy, t->cx, t->cols);
        else if (p0 == 1) fill(t, t->cy, 0, t->cx + 1);
        else if (p0 == 2) fill(t, t->cy, 0, t->cols);
        break;
    case 'L': if (t->cy >= t->top && t->cy <= t->bot) scroll_down(t, t->cy, t->bot, n); break;
    case 'M': if (t->cy >= t->top && t->cy <= t->bot) scroll_up(t, t->cy, t->bot, n, 0); break;
    case 'S': scroll_up(t, t->top, t->bot, n, 0); break;
    case 'T': scroll_down(t, t->top, t->bot, n); break;
    case '@': case 'P': case 'X': {
        vt_cell *l = line(t, t->cy);
        int rest = t->cols - t->cx;
        if (n > rest) n = rest;
        if (f == '@') memmove(l + t->cx + n, l + t->cx, sizeof(vt_cell) * (rest - n)), fill(t, t->cy, t->cx, t->cx + n);
        else if (f == 'P') memmove(l + t->cx, l + t->cx + n, sizeof(vt_cell) * (rest - n)), fill(t, t->cy, t->cols - n, t->cols);
        else fill(t, t->cy, t->cx, t->cx + n);
        t->wrap_pending = 0;
        break;
    }
    case 'r': {
        int top = n - 1, bot = (t->nparam > 1 && t->param[1] ? t->param[1] : t->rows) - 1;
        if (bot >= t->rows) bot = t->rows - 1;
        if (top < bot) t->top = top, t->bot = bot, move_to(t, 0, 0);
        break;
    }
    case 'm': sgr(t); break;
    case 'n':
        if (p0 == 6) snprintf(buf, sizeof buf, "\x1b[%d;%dR", t->cy + 1, t->cx + 1), reply(t, buf);
        else if (p0 == 5) reply(t, "\x1b[0n");
        break;
    case 'c': if (p0 == 0) reply(t, "\x1b[?1;2c"); break;
    }
}

static void esc(vt *t, uint8_t c)
{
    t->state = S_GROUND;
    switch (c) {
    case '[': t->state = S_CSI, t->nparam = 0, t->priv = 0, t->inter = 0, memset(t->param, 0, sizeof t->param); break;
    case ']': case 'P': case 'X': case '^': case '_': t->state = S_OSC; break; /* strings ignored up to BEL/ST */
    case '7': t->sx = t->cx, t->sy = t->cy; break;
    case '8': move_to(t, t->sx, t->sy); break;
    case 'M':
        if (t->cy == t->top) scroll_down(t, t->top, t->bot, 1);
        else if (t->cy > 0) t->cy--;
        t->wrap_pending = 0;
        break;
    case 'D': index_down(t), t->wrap_pending = 0; break;
    case 'E': t->cx = 0, index_down(t), t->wrap_pending = 0; break;
    case 'c': reset(t), dirty_all(t); break;
    default: if (c >= 0x20 && c <= 0x2F) t->state = S_ESC_INT; break; /* e.g. ESC ( B: swallow the final byte */
    }
}

static void control(vt *t, uint8_t c)
{
    switch (c) {
    case '\r': t->cx = 0, t->wrap_pending = 0; break;
    case '\n': case '\v': case '\f': index_down(t), t->wrap_pending = 0; break;
    case '\b': move_to(t, t->cx - 1, t->cy); break;
    case '\t': move_to(t, (t->cx / 8 + 1) * 8, t->cy); break;
    }
}

void vt_feed(vt *t, const char *buf, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        uint8_t c = (uint8_t)buf[i];
        if (t->utf_need) {
            if ((c & 0xC0) == 0x80) {
                t->cp = t->cp << 6 | (c & 0x3F);
                if (--t->utf_need == 0) put(t, to_cp437(t->cp));
                continue;
            }
            t->utf_need = 0;
            put(t, '?'); /* truncated sequence; c is handled below */
        }
        if (c == 0x1B && t->state != S_OSC) { t->state = S_ESC; continue; }
        if (c == 0x18 || c == 0x1A) { t->state = S_GROUND; continue; }
        switch (t->state) {
        case S_GROUND:
            if (c < 0x20) control(t, c);
            else if (c < 0x7F) put(t, c);
            else if (c >= 0xC2 && c <= 0xF4) t->utf_need = c >= 0xF0 ? 3 : c >= 0xE0 ? 2 : 1, t->cp = c & (0x3F >> t->utf_need);
            else if (c != 0x7F) put(t, '?');
            break;
        case S_ESC: esc(t, c); break;
        case S_ESC_INT: if (c >= 0x30) t->state = S_GROUND; break;
        case S_OSC:
            if (c == 0x07) t->state = S_GROUND;
            else if (c == 0x1B) t->state = S_ESC; /* ESC \ ends it; ESC '\' is a no-op in esc() */
            break;
        case S_CSI:
            if (c >= '0' && c <= '9') {
                if (!t->nparam) t->nparam = 1;
                if (t->nparam <= NPARAM && t->param[t->nparam - 1] < 10000)
                    t->param[t->nparam - 1] = t->param[t->nparam - 1] * 10 + (c - '0');
            } else if (c == ';' || c == ':') {
                if (!t->nparam) t->nparam = 1;
                t->nparam++;
            } else if (c >= '<' && c <= '?') {
                t->priv = (char)c;
            } else if (c >= 0x20 && c <= 0x2F) {
                t->inter = (char)c;
            } else if (c >= 0x40 && c <= 0x7E) {
                if (t->nparam > NPARAM) t->nparam = NPARAM;
                t->state = S_GROUND;
                csi(t, (char)c);
            } else if (c < 0x20) {
                control(t, c);
            }
            break;
        }
    }
}

/* dst row y = src row y + off */
static void regrid(vt_cell *dst, int dc, int dr, const vt_cell *src, int sc, int sr, int off, vt_cell b)
{
    for (int y = 0; y < dr; y++)
        for (int x = 0; x < dc; x++) {
            int oy = y + off;
            dst[(size_t)y * dc + x] = oy >= 0 && oy < sr && x < sc ? src[(size_t)oy * sc + x] : b;
        }
}

void vt_resize(vt *t, int cols, int rows)
{
    if (cols == t->cols && rows == t->rows) return;
    vt_cell b = {' ', 7, 0, 0};
    vt_cell *g0 = malloc(sizeof(vt_cell) * cols * rows), *g1 = malloc(sizeof(vt_cell) * cols * rows);
    vt_cell *sb = malloc(sizeof(vt_cell) * cols * (t->sb_cap ? t->sb_cap : 1));
    uint8_t *d = malloc(rows);
    if (!g0 || !g1 || !sb || !d) { free(g0), free(g1), free(sb), free(d); return; }
    /* main screen: drop only as many top rows as keep its cursor on screen, into scrollback;
     * the alternate screen keeps its bottom rows */
    int drop = t->rows > rows ? t->rows - rows : 0, moff = (t->alt ? t->sy : t->cy) - (rows - 1);
    moff = moff < 0 ? 0 : moff > drop ? drop : moff;
    int aoff = t->rows - rows;
    for (int y = 0; y < moff; y++) sb_push(t, t->grid[0] + (size_t)y * t->cols);
    regrid(g0, cols, rows, t->grid[0], t->cols, t->rows, moff, b);
    regrid(g1, cols, rows, t->grid[1], t->cols, t->rows, aoff, b);
    /* scrollback is truncated or padded, oldest line first so the ring restarts at 0 */
    for (int i = 0; i < t->sb_len; i++) {
        int slot = (t->sb_head - t->sb_len + i + t->sb_cap) % t->sb_cap;
        regrid(sb + (size_t)i * cols, cols, 1, t->sb + (size_t)slot * t->cols, t->cols, 1, 0, b);
    }
    t->sb_head = t->sb_cap ? t->sb_len % t->sb_cap : 0;
    free(t->grid[0]), free(t->grid[1]), free(t->sb), free(t->dirty);
    t->grid[0] = g0, t->grid[1] = g1, t->sb = sb, t->dirty = d;
    int cx = t->cx, cy = t->cy, full = t->top == 0 && t->bot == t->rows - 1;
    t->cols = cols, t->rows = rows;
    move_to(t, t->sx, t->sy - moff), t->sx = t->cx, t->sy = t->cy; /* the saved cursor is the main screen's */
    move_to(t, cx, cy - (t->alt ? aoff : moff));
    if (full || t->bot >= rows) t->bot = rows - 1;
    if (t->top >= t->bot) t->top = 0, t->bot = rows - 1;
    dirty_all(t);
}

const vt_cell *vt_row(const vt *t, int y, int view_off)
{
    if (view_off > t->sb_len) view_off = t->sb_len;
    int l = y - view_off; /* < 0: into scrollback, -1 is the newest line */
    if (l >= 0) return t->grid[t->alt] + (size_t)l * t->cols;
    int slot = ((t->sb_head + l) % t->sb_cap + t->sb_cap) % t->sb_cap;
    return t->sb + (size_t)slot * t->cols;
}

int vt_cursor_x(const vt *t) { return t->cx; }
int vt_cursor_y(const vt *t) { return t->cy; }
int vt_cursor_visible(const vt *t) { return t->cursor_vis; }
int vt_scrollback_len(const vt *t) { return t->sb_len; }
int vt_alt(const vt *t) { return t->alt; }
int vt_app_cursor(const vt *t) { return t->app_cursor; }
int vt_row_dirty(const vt *t, int y) { return y >= 0 && y < t->rows && t->dirty[y]; }
void vt_clear_dirty(vt *t) { memset(t->dirty, 0, t->rows); }

size_t vt_take_reply(vt *t, char *out, size_t max)
{
    size_t n = t->reply_len < max ? t->reply_len : max;
    memcpy(out, t->reply, n);
    memmove(t->reply, t->reply + n, t->reply_len - n);
    t->reply_len -= n;
    return n;
}
