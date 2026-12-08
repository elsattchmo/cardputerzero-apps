/* slot_plan: the mounts that give the CYD's top screen its own fb0, keyboard, touchscreen, backlight, blanking
 * and panel reset
 * (pure, no syscalls). */
#ifndef SLOTPLAN_H
#define SLOTPLAN_H

struct input_node { /* a real /dev/input char node to recreate in the slot */
    char name[32];  /* entry in /dev/input, e.g. "event0" */
    unsigned major, minor, mode;
};

struct mount_op {
    enum { OP_BIND_FILE, OP_TMPFS, OP_MKNOD, OP_SYMLINK, OP_EMPTY_DIR } kind;
    char src[96], dst[96]; /* OP_SYMLINK: src is the link target */
    unsigned major, minor, mode;
};

/* Fills ops (at most max); returns how many, or -1 for a bad fbdev/node name or too small max. */
/* kbd and touch: the uinput clones' real nodes (name as the kernel made it, e.g. "event6"). The keyboard is also
 * event3 (where stock apps open it); libinput asks udev, which names the real node, so that exists too. */
int slot_plan(const char *fbdev, const struct input_node *kbd, const struct input_node *touch,
              const struct input_node *others, int n, struct mount_op *ops, int max);

/* 1 when udev has applied its rule to a fresh device node: group no longer root with group access, or other access. */
int fb_perms_ready(unsigned gid, unsigned mode);

#endif
