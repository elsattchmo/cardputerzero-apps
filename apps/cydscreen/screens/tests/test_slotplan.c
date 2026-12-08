/* Tests for slot_plan: run with `make test`. */
#include <stdio.h>
#include <string.h>

#include "../slotplan.h"

static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __func__, __LINE__, #c); fails++; } } while (0)

static struct mount_op ops[64];

static int find(int n, int kind, const char *src, const char *dst) {
    for (int i = 0; i < n; i++)
        if ((int)ops[i].kind == kind && (!src || !strcmp(ops[i].src, src)) && !strcmp(ops[i].dst, dst)) return i;
    return -1;
}

static const struct input_node K = {"event6", 13, 70, 0}, T = {"event7", 13, 71, 0};
static int plan(const struct input_node *o, int no) { return slot_plan("/dev/fb1", &K, &T, o, no, ops, 64); }

static void test_plan_binds_fb(void) {
    int n = plan(NULL, 0);
    CHECK(n > 0);
    CHECK(find(n, OP_BIND_FILE, "/dev/fb1", "/dev/fb0") >= 0);
    CHECK(find(n, OP_BIND_FILE, "/dev/fb1", "/dev/fb_lcd") >= 0);
}

static void test_plan_kbd_real_name(void) { /* 0.18.6: libinput (the stock launcher) opens the node udev names */
    int n = plan(NULL, 0);
    int r = find(n, OP_MKNOD, NULL, "/dev/input/event6");
    CHECK(r > find(n, OP_TMPFS, NULL, "/dev/input"));
    if (r >= 0) CHECK(ops[r].major == 13 && ops[r].minor == 70 && ops[r].mode == 0660);
}

static void test_plan_input_tmpfs(void) {
    int n = plan(NULL, 0);
    int t = find(n, OP_TMPFS, NULL, "/dev/input"), k = find(n, OP_MKNOD, NULL, "/dev/input/event3");
    int l1 = find(n, OP_SYMLINK, "event3", "/dev/input/cardputer-zero-internal");
    int l2 = find(n, OP_SYMLINK, "../event3", "/dev/input/by-path/platform-3f804000.i2c-event");
    CHECK(t >= 0 && k > t && l1 > k && l2 > k);
    if (k >= 0) CHECK(ops[k].major == 13 && ops[k].minor == 70 && ops[k].mode == 0660);
}

static void test_plan_others_copied(void) {
    struct input_node o[] = {
        {"event0", 13, 64, 0660}, {"event3", 13, 67, 0660}, {"event6", 13, 68, 0660}, {"mouse0", 13, 32, 0640}};
    int n = plan(o, 4);
    int a = find(n, OP_MKNOD, NULL, "/dev/input/event0"), b = find(n, OP_MKNOD, NULL, "/dev/input/mouse0");
    int d = find(n, OP_TMPFS, NULL, "/dev/input");
    CHECK(a > d && b > d);
    if (a >= 0) CHECK(ops[a].major == 13 && ops[a].minor == 64 && ops[a].mode == 0660);
    if (b >= 0) CHECK(ops[b].major == 13 && ops[b].minor == 32 && ops[b].mode == 0640);
    int k = 0, r = 0; /* event3 and event6 are the slot's keyboard only, never the real nodes */
    for (int i = 0; i < n; i++) {
        if (ops[i].kind != OP_MKNOD) continue;
        if (!strcmp(ops[i].dst, "/dev/input/event3")) { k++; CHECK(ops[i].minor == 70); }
        if (!strcmp(ops[i].dst, "/dev/input/event6")) { r++; CHECK(ops[i].minor == 70); }
    }
    CHECK(k == 1 && r == 1);
}

static void test_plan_dri_empty(void) {
    int n = plan(NULL, 0);
    CHECK(find(n, OP_EMPTY_DIR, NULL, "/dev/dri") >= 0);
}

static void test_plan_backlight(void) {
    int n = plan(NULL, 0);
    CHECK(find(n, OP_BIND_FILE, "/run/cydscreen-top/brightness", "/sys/class/backlight/backlight/brightness") >= 0);
    CHECK(find(n, OP_BIND_FILE, "/run/cydscreen-top/reset", "/sys/class/graphics/fb0/device/reset") >= 0);
}

static void test_plan_blank_dummies(void) { /* bl_power and fb0/blank would turn the real panel off */
    int n = plan(NULL, 0);
    CHECK(find(n, OP_BIND_FILE, "/run/cydscreen-top/bl_power", "/sys/class/backlight/backlight/bl_power") >= 0);
    CHECK(find(n, OP_BIND_FILE, "/run/cydscreen-top/blank", "/sys/class/graphics/fb0/blank") >= 0);
}

static void test_plan_bad_input(void) {
    CHECK(slot_plan("/tmp/fb1", &K, &T, NULL, 0, ops, 64) == -1);
    CHECK(slot_plan(NULL, &K, &T, NULL, 0, ops, 64) == -1);
    struct input_node k3 = {"event3", 13, 70, 0}, kx = {"../event6", 13, 70, 0};
    CHECK(slot_plan("/dev/fb1", &k3, &T, NULL, 0, ops, 64) == -1);   /* event3 is the alias, never a clone's name */
    CHECK(slot_plan("/dev/fb1", &kx, &T, NULL, 0, ops, 64) == -1);
    CHECK(slot_plan("/dev/fb1", &K, &K, NULL, 0, ops, 64) == -1);
    struct input_node bad[] = {{"../x", 1, 2, 0660}};
    CHECK(plan(bad, 1) == -1);
}

static void test_plan_touch_node(void) {
    int n = plan(NULL, 0);
    int t = find(n, OP_MKNOD, NULL, "/dev/input/event7");
    CHECK(t >= 0 && find(n, OP_SYMLINK, "../event7", "/dev/input/by-id/cydscreen-touch") > t);
    if (t >= 0) CHECK(ops[t].major == 13 && ops[t].minor == 71 && ops[t].mode == 0660);
}

static void test_plan_overflow(void) {
    int n = plan(NULL, 0);
    CHECK(slot_plan("/dev/fb1", &K, &T, NULL, 0, ops, n - 1) == -1);
    CHECK(slot_plan("/dev/fb1", &K, &T, NULL, 0, ops, n) == n);
}

static void test_fb_perms_ready(void) {
    CHECK(!fb_perms_ready(0, 020600));
    CHECK(fb_perms_ready(44, 020660));
    CHECK(!fb_perms_ready(0, 020660));
    CHECK(fb_perms_ready(0, 020666));
    CHECK(!fb_perms_ready(44, 020600));
}

int main(void) {
    test_fb_perms_ready();
    test_plan_binds_fb();
    test_plan_input_tmpfs();
    test_plan_kbd_real_name();
    test_plan_others_copied();
    test_plan_dri_empty();
    test_plan_backlight();
    test_plan_blank_dummies();
    test_plan_bad_input();
    test_plan_touch_node();
    test_plan_overflow();
    printf(fails ? "%d FAILED\n" : "all PASS\n", fails);
    return fails != 0;
}
