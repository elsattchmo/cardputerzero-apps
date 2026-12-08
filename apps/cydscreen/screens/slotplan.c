/* slot_plan: what cpzs-slot mounts in the top screen's namespace, kept pure so it can be tested off the device. */
#include <stdio.h>
#include <string.h>

#include "slotplan.h"

#define KBD "event3"   /* the built-in keyboard's node on cp0; apps open it (or its links) by name */
#define RUN "/run/cydscreen-top"

static int add(struct mount_op *ops, int *n, int max, int kind, const char *src, const char *dst, unsigned major,
               unsigned minor, unsigned mode) {
    if (*n >= max || strlen(src) >= sizeof ops->src || strlen(dst) >= sizeof ops->dst) return -1;
    struct mount_op *o = &ops[(*n)++];
    memset(o, 0, sizeof *o);
    o->kind = kind;
    strcpy(o->src, src);
    strcpy(o->dst, dst);
    o->major = major, o->minor = minor, o->mode = mode;
    return 0;
}

static int bad_name(const char *nm) { return !nm[0] || strchr(nm, '/') || nm[0] == '.' || strlen(nm) >= 32; }

int slot_plan(const char *fbdev, const struct input_node *kbd, const struct input_node *touch,
              const struct input_node *others, int n_others, struct mount_op *ops, int max) {
    if (!fbdev || strncmp(fbdev, "/dev/fb", 7) || bad_name(kbd->name) || bad_name(touch->name)) return -1;
    if (!strcmp(kbd->name, KBD) || !strcmp(touch->name, KBD) || !strcmp(kbd->name, touch->name)) return -1;
    char p[96];
    int n = 0, e = 0;
    e |= add(ops, &n, max, OP_BIND_FILE, fbdev, "/dev/fb0", 0, 0, 0);
    e |= add(ops, &n, max, OP_BIND_FILE, fbdev, "/dev/fb_lcd", 0, 0, 0);
    e |= add(ops, &n, max, OP_TMPFS, "", "/dev/input", 0, 0, 0755);
    e |= add(ops, &n, max, OP_MKNOD, "", "/dev/input/" KBD, kbd->major, kbd->minor, 0660);
    snprintf(p, sizeof p, "/dev/input/%s", kbd->name);
    e |= add(ops, &n, max, OP_MKNOD, "", p, kbd->major, kbd->minor, 0660);
    e |= add(ops, &n, max, OP_SYMLINK, KBD, "/dev/input/cardputer-zero-internal", 0, 0, 0);
    e |= add(ops, &n, max, OP_SYMLINK, "../" KBD, "/dev/input/by-path/platform-3f804000.i2c-event", 0, 0, 0);
    snprintf(p, sizeof p, "/dev/input/%s", touch->name);
    e |= add(ops, &n, max, OP_MKNOD, "", p, touch->major, touch->minor, 0660);
    snprintf(p, sizeof p, "../%s", touch->name);
    e |= add(ops, &n, max, OP_SYMLINK, p, "/dev/input/by-id/cydscreen-touch", 0, 0, 0);
    /* shortcut: other inputs get their node but no by-id/by-path links, add them if an app opens one by link */
    for (int i = 0; i < n_others; i++) {
        const char *nm = others[i].name;
        if (bad_name(nm)) return -1;
        if (!strcmp(nm, KBD) || !strcmp(nm, kbd->name) || !strcmp(nm, touch->name)) continue; /* the slot's own */
        snprintf(p, sizeof p, "/dev/input/%s", nm);
        e |= add(ops, &n, max, OP_MKNOD, "", p, others[i].major, others[i].minor, others[i].mode & 0777);
    }
    e |= add(ops, &n, max, OP_EMPTY_DIR, "", "/dev/dri", 0, 0, 0755);
    /* dummies: the top screen must never dim, blank, power off or reset cp0's real LCD */
    e |= add(ops, &n, max, OP_BIND_FILE, RUN "/brightness", "/sys/class/backlight/backlight/brightness", 0, 0, 0);
    e |= add(ops, &n, max, OP_BIND_FILE, RUN "/bl_power", "/sys/class/backlight/backlight/bl_power", 0, 0, 0);
    e |= add(ops, &n, max, OP_BIND_FILE, RUN "/blank", "/sys/class/graphics/fb0/blank", 0, 0, 0);
    e |= add(ops, &n, max, OP_BIND_FILE, RUN "/reset", "/sys/class/graphics/fb0/device/reset", 0, 0, 0);
    return e ? -1 : n;
}

int fb_perms_ready(unsigned gid, unsigned mode) { return (gid != 0 && (mode & 060)) || (mode & 006); }
