/* Tests for listview.c: run with `make test`. */
#include <linux/input.h>
#include <stdio.h>

#include "../listview.h"

static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __func__, __LINE__, #c); fails++; } } while (0)

static void test_lv_hit_rows(void) {
    struct listview v;
    lv_init(&v, 3, 146, 36);
    CHECK(lv_hit(&v, 0) == 0 && lv_hit(&v, 35) == 0 && lv_hit(&v, 36) == 1 && lv_hit(&v, 107) == 2);
    CHECK(lv_hit(&v, 108) == -1); /* below the last row */
    CHECK(lv_hit(&v, -1) == -1 && lv_hit(&v, 146) == -1);
    lv_init(&v, 10, 146, 36);
    v.top = 20;
    CHECK(lv_hit(&v, 0) == 0 && lv_hit(&v, 16) == 1);
}

static void test_lv_drag_clamps(void) {
    struct listview v;
    lv_init(&v, 10, 146, 36); /* 360 px of rows: scrolls 0..214 */
    lv_drag(&v, 30);
    CHECK(v.top == 0);
    lv_drag(&v, -50);
    CHECK(v.top == 50);
    lv_drag(&v, -1000);
    CHECK(v.top == 214);
    lv_init(&v, 2, 146, 36); /* fits: never scrolls */
    lv_drag(&v, -40);
    CHECK(v.top == 0);
}

static void test_lv_key_keeps_visible(void) {
    struct listview v;
    lv_init(&v, 10, 146, 36);
    lv_key(&v, KEY_UP);
    CHECK(v.sel == 0 && v.top == 0);
    for (int i = 0; i < 4; i++) lv_key(&v, KEY_DOWN);
    CHECK(v.sel == 4 && v.top == 5 * 36 - 146);
    for (int i = 0; i < 20; i++) lv_key(&v, KEY_DOWN);
    CHECK(v.sel == 9 && v.top == 214);
    lv_drag(&v, 1000); /* scrolled away; a key brings the selection back */
    lv_key(&v, KEY_UP);
    CHECK(v.sel == 8 && v.top == 8 * 36 + 36 - 146);
    for (int i = 0; i < 20; i++) lv_key(&v, KEY_UP);
    CHECK(v.sel == 0 && v.top == 0);
    lv_init(&v, 0, 146, 36);
    lv_key(&v, KEY_DOWN);
    CHECK(v.sel == 0 && v.top == 0);
}

int main(void) {
    test_lv_hit_rows();
    test_lv_drag_clamps();
    test_lv_key_keeps_visible();
    printf(fails ? "%d FAILED\n" : "all PASS\n", fails);
    return fails != 0;
}
