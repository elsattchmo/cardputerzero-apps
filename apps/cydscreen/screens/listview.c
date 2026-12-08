/* A scrolling list of equal rows (the launcher's app list). */
#include "listview.h"

#include <linux/input.h>

static void clamp(struct listview *v) {
    int max = v->count * v->row_h - v->height;
    if (v->top > max)
        v->top = max;
    if (v->top < 0)
        v->top = 0;
}

void lv_init(struct listview *v, int count, int height, int row_h) {
    *v = (struct listview){count, 0, 0, row_h, height};
}

int lv_hit(const struct listview *v, int y) {
    if (y < 0 || y >= v->height)
        return -1;
    int i = (y + v->top) / v->row_h;
    return i < v->count ? i : -1;
}

void lv_drag(struct listview *v, int dy) {
    v->top -= dy;
    clamp(v);
}

void lv_key(struct listview *v, int code) {
    if (code == KEY_UP && v->sel > 0)
        v->sel--;
    else if (code == KEY_DOWN && v->sel < v->count - 1)
        v->sel++;
    if (v->sel * v->row_h < v->top)
        v->top = v->sel * v->row_h;
    if ((v->sel + 1) * v->row_h > v->top + v->height)
        v->top = (v->sel + 1) * v->row_h - v->height;
    clamp(v);
}
