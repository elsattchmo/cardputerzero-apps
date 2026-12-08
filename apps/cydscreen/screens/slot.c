/* cpzs-slot: run our launcher on the CYD's top screen (setuid root, installed root:cydnet 4750; no arguments).
 *
 * It clones the built-in keyboard as a uinput device, adds a uinput touchscreen (cydscreen-touch), and forks a child
 * that enters its own mount namespace (slot_plan: cpzvfb.0 as fb0, the clone as event3 and its own name, the touchscreen by its own name,
 * dummy backlight, bl_power, blank and reset files, no DRM), drops to the caller and execs /usr/lib/cydscreen/cyd-launcher. The parent
 * keeps both uinput devices, takes `key <code> <value>` and `touch <x> <y> <0|1>` lines from cydscreen on
 * /run/cydscreen-top/slot.sock and exits with the launcher's status. Any setup failure: one stderr line, exit 1.
 * Fixed paths only: nothing done as root comes from the environment or the caller.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "slotplan.h"

#define LAUNCHER "/usr/lib/cydscreen/cyd-launcher"
#define RUN "/run/cydscreen-top"
#define SOCK RUN "/slot.sock"
#define REAL_KBD "/dev/input/event3"
#define BACKLIGHT "/sys/class/backlight/backlight/brightness"
#define BL_POWER "/sys/class/backlight/backlight/bl_power"
#define GROUP "cydnet"
#define W 320 /* the virtual screen in pixels: the touchscreen's range */
#define H 170
#define MAXOTHERS 16
#define MAXCLI 4

static uid_t ruid;
static gid_t rgid, groups[NGROUPS_MAX];
static int ngroups;
static mode_t umask0;

static void die(const char *what) {
    fprintf(stderr, "cpzs-slot: %s: %s\n", what, strerror(errno));
    exit(1);
}

static void fail(const char *msg) {
    fprintf(stderr, "cpzs-slot: %s\n", msg);
    exit(1);
}

/* Back to the caller's user and groups for good, then the launcher with the caller's environment. */
static void exec_launcher(void) {
    uid_t u[3];
    gid_t g[3];
    if (setgroups(ngroups, groups) || setresgid(rgid, rgid, rgid) || setresuid(ruid, ruid, ruid)) die("drop privileges");
    if (getresuid(&u[0], &u[1], &u[2]) || getresgid(&g[0], &g[1], &g[2]) || u[0] != ruid || u[1] != ruid ||
        u[2] != ruid || g[0] != rgid || g[1] != rgid || g[2] != rgid || (ruid && setuid(0) == 0)) {
        fprintf(stderr, "cpzs-slot: privileges not dropped\n");
        _exit(1);
    }
    umask(umask0);
    char *argv[] = {LAUNCHER, NULL};
    execv(LAUNCHER, argv);
    die("exec " LAUNCHER);
}

static int in_group(void) {
    struct group *gr = getgrnam(GROUP);
    if (!gr) return 0;
    if (rgid == gr->gr_gid) return 1;
    for (int i = 0; i < ngroups; i++)
        if (groups[i] == gr->gr_gid) return 1;
    return 0;
}

static int readfile(const char *path, char *buf, size_t n) {
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    ssize_t r = read(fd, buf, n - 1);
    close(fd);
    if (r < 0) return -1;
    buf[r] = 0;
    buf[strcspn(buf, "\n")] = 0;
    return 0;
}

/* The /dev/fbN whose sysfs device is platform cpzvfb.0, checked against its dev numbers; 0 when there is none. */
static int find_fb(char *fbdev, size_t n, dev_t *rdev) {
    char p[320], l[256], dv[32];
    DIR *d = opendir("/sys/class/graphics");
    if (!d) die("/sys/class/graphics");
    struct dirent *e;
    while ((e = readdir(d))) {
        unsigned fbn, ma, mi;
        if (sscanf(e->d_name, "fb%u", &fbn) != 1) continue;
        snprintf(p, sizeof p, "/sys/class/graphics/%s/device", e->d_name);
        ssize_t r = readlink(p, l, sizeof l - 1);
        if (r <= 0) continue;
        l[r] = 0;
        const char *b = strrchr(l, '/');
        if (strcmp(b ? b + 1 : l, "cpzvfb.0")) continue;
        snprintf(p, sizeof p, "/sys/class/graphics/%s/dev", e->d_name);
        struct stat st;
        snprintf(fbdev, n, "/dev/fb%u", fbn);
        if (readfile(p, dv, sizeof dv) || sscanf(dv, "%u:%u", &ma, &mi) != 2 || lstat(fbdev, &st) ||
            !S_ISCHR(st.st_mode) || st.st_rdev != makedev(ma, mi))
            break;
        closedir(d);
        *rdev = st.st_rdev;
        return 1;
    }
    closedir(d);
    return 0;
}

/* devtmpfs makes the node root:root 0600 and udev relaxes it a moment later: wait up to 3 s for that (fixed path). */
static void wait_fb_perms(const char *fbdev, dev_t rdev) {
    struct timespec ts = {0, 50 * 1000 * 1000};
    for (int i = 0; i < 60; i++) {
        struct stat st;
        if (!lstat(fbdev, &st) && S_ISCHR(st.st_mode) && st.st_rdev == rdev && fb_perms_ready(st.st_gid, st.st_mode))
            return;
        nanosleep(&ts, NULL);
    }
    fprintf(stderr, "cpzs-slot: %s permissions not set by udev yet\n", fbdev);
}

/* The virtual screen isn't loaded at boot: load it now, it stays until reboot (fixed path, argv and environment). */
static void load_vfb(void) {
    pid_t p = fork();
    if (p < 0) die("fork");
    if (p == 0) {
        char *argv[] = {"modprobe", "cpzvfb", NULL};
        char *envp[] = {"PATH=/usr/sbin:/usr/bin:/sbin:/bin", NULL};
        if (setresgid(0, 0, 0) || setresuid(0, 0, 0)) _exit(127);
        execve("/usr/sbin/modprobe", argv, envp);
        _exit(127);
    }
    int st;
    while (waitpid(p, &st, 0) < 0 && errno == EINTR) {}
}

/* The event node (its name and numbers) the kernel made for a created uinput device. */
static void uinput_node(int u, struct input_node *node) {
    char sys[64], p[384], dv[32];
    if (ioctl(u, UI_GET_SYSNAME(sizeof sys), sys) < 0) die("uinput sysname");
    snprintf(p, sizeof p, "/sys/devices/virtual/input/%s", sys);
    DIR *d = opendir(p);
    if (!d) die(p);
    struct dirent *e;
    unsigned ma, mi;
    int ok = 0;
    while (!ok && (e = readdir(d))) {
        if (strncmp(e->d_name, "event", 5)) continue;
        snprintf(p, sizeof p, "/sys/devices/virtual/input/%s/%s/dev", sys, e->d_name);
        ok = !readfile(p, dv, sizeof dv) && sscanf(dv, "%u:%u", &ma, &mi) == 2 &&
             strlen(e->d_name) < sizeof node->name;
        if (ok) strcpy(node->name, e->d_name);
    }
    closedir(d);
    if (!ok) fail("no event node for a uinput device");
    node->major = ma, node->minor = mi, node->mode = 0660;
}

/* A uinput keyboard with the built-in one's name, id and keys. */
static int clone_kbd(int kfd, struct input_node *node) {
    struct uinput_setup us = {0};
    unsigned char keys[KEY_MAX / 8 + 1] = {0};
    if (ioctl(kfd, EVIOCGNAME(sizeof us.name - 1), us.name) < 0 || ioctl(kfd, EVIOCGID, &us.id) < 0 ||
        ioctl(kfd, EVIOCGBIT(EV_KEY, sizeof keys), keys) < 0)
        die("read keyboard");
    int u = open("/dev/uinput", O_WRONLY | O_NONBLOCK | O_CLOEXEC);
    if (u < 0) die("/dev/uinput");
    /* no EV_REP: cydscreen forwards the real keyboard's repeats (value 2), the kernel must not add its own */
    if (ioctl(u, UI_SET_EVBIT, EV_KEY) < 0 || ioctl(u, UI_SET_EVBIT, EV_SYN) < 0) die("uinput keyboard evbits");
    for (int k = 0; k <= KEY_MAX; k++)
        if (keys[k / 8] & (1 << (k % 8)) && ioctl(u, UI_SET_KEYBIT, k) < 0) die("uinput keyboard keybit");
    /* same name/id so apps in the namespace find it; a distinct phys so host rules and apps can tell it from the real one */
    if (ioctl(u, UI_SET_PHYS, "cydscreen/top-kbd") < 0 || ioctl(u, UI_DEV_SETUP, &us) < 0 || ioctl(u, UI_DEV_CREATE) < 0)
        die("uinput create keyboard");
    uinput_node(u, node);
    return u;
}

/* A touchscreen in the virtual screen's pixels, for our launcher and touch-aware apps. */
static int make_touch(struct input_node *node) {
    struct uinput_setup us = {.id = {.bustype = BUS_VIRTUAL}, .name = "cydscreen-touch"};
    struct uinput_abs_setup ax = {.code = ABS_X, .absinfo = {.maximum = W - 1}};
    struct uinput_abs_setup ay = {.code = ABS_Y, .absinfo = {.maximum = H - 1}};
    int u = open("/dev/uinput", O_WRONLY | O_NONBLOCK | O_CLOEXEC);
    if (u < 0) die("/dev/uinput");
    if (ioctl(u, UI_SET_EVBIT, EV_KEY) < 0 || ioctl(u, UI_SET_EVBIT, EV_ABS) < 0 || ioctl(u, UI_SET_EVBIT, EV_SYN) < 0 ||
        ioctl(u, UI_SET_KEYBIT, BTN_TOUCH) < 0 || ioctl(u, UI_SET_PROPBIT, INPUT_PROP_DIRECT) < 0 ||
        ioctl(u, UI_SET_PHYS, "cydscreen/top-touch") < 0 ||
        ioctl(u, UI_ABS_SETUP, &ax) < 0 || ioctl(u, UI_ABS_SETUP, &ay) < 0 || ioctl(u, UI_DEV_SETUP, &us) < 0 ||
        ioctl(u, UI_DEV_CREATE) < 0)
        die("uinput create touchscreen");
    uinput_node(u, node);
    return u;
}

/* Real non-keyboard inputs to show in the slot: char nodes in /dev/input that aren't virtual (uinput devices). */
static int scan_others(dev_t kbd, struct input_node *o) {
    int n = 0;
    DIR *d = opendir("/dev/input");
    if (!d) return 0;
    struct dirent *e;
    while (n < MAXOTHERS && (e = readdir(d))) {
        char p[300], l[256];
        struct stat st;
        if (strlen(e->d_name) >= sizeof o->name) continue;
        snprintf(p, sizeof p, "/dev/input/%s", e->d_name);
        if (lstat(p, &st) || !S_ISCHR(st.st_mode) || st.st_rdev == kbd) continue;
        snprintf(p, sizeof p, "/sys/dev/char/%u:%u", major(st.st_rdev), minor(st.st_rdev));
        ssize_t r = readlink(p, l, sizeof l - 1);
        if (r <= 0) continue;
        l[r] = 0;
        if (strstr(l, "/virtual/")) continue;
        snprintf(o[n].name, sizeof o->name, "%s", e->d_name);
        o[n].major = major(st.st_rdev), o[n].minor = minor(st.st_rdev), o[n].mode = st.st_mode & 0777;
        n++;
    }
    closedir(d);
    return n;
}

/* A root-owned 0755 directory, refusing anything else already there (a symlink or someone's own dir). */
static void own_dir(const char *p) {
    struct stat st;
    if (mkdir(p, 0755) && errno != EEXIST) die(p);
    if (lstat(p, &st) || !S_ISDIR(st.st_mode) || st.st_uid != 0 || (st.st_mode & 022))
        fail(RUN " is not a root-owned, non-writable directory");
}

static void caller_file(const char *p, const char *content) {
    int fd = open(p, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0 || fchown(fd, ruid, rgid) || write(fd, content, strlen(content)) < 0) die(p);
    close(fd);
}

static int exists(const char *p) {
    struct stat st;
    return lstat(p, &st) == 0;
}

/* Child side, as root in its own namespace: carry out the plan. */
static void apply(const struct mount_op *ops, int n, gid_t input_gid) {
    for (int i = 0; i < n; i++) {
        const struct mount_op *o = &ops[i];
        int r = 0;
        switch (o->kind) {
        case OP_BIND_FILE: /* a missing target (fb_lcd, a panel without reset) has nothing to hide */
            if (exists(o->dst)) r = mount(o->src, o->dst, NULL, MS_BIND, NULL);
            break;
        case OP_TMPFS:
            r = mount("tmpfs", o->dst, "tmpfs", MS_NOSUID | MS_NOEXEC, "mode=0755,size=64k");
            break;
        case OP_MKNOD:
            r = mknod(o->dst, S_IFCHR | o->mode, makedev(o->major, o->minor));
            if (!r) r = chown(o->dst, 0, input_gid);
            if (!r) r = chmod(o->dst, o->mode); /* mknod's mode went through the umask */
            break;
        case OP_SYMLINK: {
            char dir[96];
            snprintf(dir, sizeof dir, "%s", o->dst);
            *strrchr(dir, '/') = 0;
            if (mkdir(dir, 0755) && errno != EEXIST) r = -1;
            if (!r) r = symlink(o->src, o->dst);
            break;
        }
        case OP_EMPTY_DIR:
            if (exists(o->dst))
                r = mount("tmpfs", o->dst, "tmpfs", MS_RDONLY | MS_NOSUID | MS_NOEXEC | MS_NODEV, "mode=0755,size=4k");
            break;
        }
        if (r) die(o->dst);
    }
}

static void emit(int fd, struct input_event *ev, int n) {
    if (write(fd, ev, n * sizeof *ev) < 0) perror("cpzs-slot: uinput");
}

/* One line from cydscreen; anything malformed or out of range is ignored. */
static void line(const char *s, int kbd, int touch) {
    unsigned code;
    int a, b, c;
    if (sscanf(s, "key %u %d", &code, &a) == 2 && code <= KEY_MAX && a >= 0 && a <= 2) {
        struct input_event ev[] = {{.type = EV_KEY, .code = code, .value = a}, {.type = EV_SYN}};
        emit(kbd, ev, 2);
    } else if (sscanf(s, "touch %d %d %d", &a, &b, &c) == 3 && a >= 0 && a < W && b >= 0 && b < H && (c == 0 || c == 1)) {
        struct input_event ev[] = {{.type = EV_ABS, .code = ABS_X, .value = a},
                                   {.type = EV_ABS, .code = ABS_Y, .value = b},
                                   {.type = EV_KEY, .code = BTN_TOUCH, .value = c},
                                   {.type = EV_SYN}};
        emit(touch, ev, 4);
    }
}

int main(int argc, char **argv) {
    (void)argv;
    ruid = getuid(), rgid = getgid();
    ngroups = getgroups(NGROUPS_MAX, groups);
    if (ngroups < 0) die("getgroups");
    if (argc != 1) {
        fprintf(stderr, "usage: cpzs-slot\n");
        return 2;
    }
    if (!in_group()) fail("caller is not in group " GROUP);
    if (geteuid() != 0) fail("not setuid root");
    umask0 = umask(022);

    char fbdev[32], bl[32] = "", blp[32] = "0";
    dev_t fbrdev = 0;
    if (!find_fb(fbdev, sizeof fbdev, &fbrdev)) {
        load_vfb();
        if (!find_fb(fbdev, sizeof fbdev, &fbrdev)) fail("the virtual screen isn't available");
    }
    wait_fb_perms(fbdev, fbrdev);
    int kfd = open(REAL_KBD, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    struct stat kst;
    if (kfd < 0 || fstat(kfd, &kst) || !S_ISCHR(kst.st_mode)) die(REAL_KBD);
    struct input_node knode, tnode;
    int kbd = clone_kbd(kfd, &knode);
    close(kfd);
    int touch = make_touch(&tnode);
    struct input_node others[MAXOTHERS];
    int no = scan_others(kst.st_rdev, others);
    struct mount_op ops[64];
    int nops = slot_plan(fbdev, &knode, &tnode, others, no, ops, 64);
    if (nops < 0) fail("no mount plan");

    own_dir(RUN);
    readfile(BACKLIGHT, bl, sizeof bl - 1);
    strcat(bl, "\n");
    caller_file(RUN "/brightness", bl);
    if (readfile(BL_POWER, blp, sizeof blp - 1)) strcpy(blp, "0"); /* 0: on */
    strcat(blp, "\n");
    caller_file(RUN "/bl_power", blp);
    caller_file(RUN "/blank", "");
    caller_file(RUN "/reset", "");

    struct sockaddr_un sa = {.sun_family = AF_UNIX, .sun_path = SOCK};
    int lfd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    unlink(SOCK);
    umask(077);
    if (lfd < 0 || bind(lfd, (struct sockaddr *)&sa, sizeof sa) || listen(lfd, MAXCLI)) die(SOCK);
    umask(022);
    if (chown(SOCK, ruid, rgid)) die(SOCK); /* RUN is root's and not writable, so the path can't be swapped */

    sigset_t sigs, old;
    sigemptyset(&sigs);
    sigaddset(&sigs, SIGTERM), sigaddset(&sigs, SIGINT), sigaddset(&sigs, SIGHUP), sigaddset(&sigs, SIGCHLD);
    sigprocmask(SIG_BLOCK, &sigs, &old);
    pid_t child = fork();
    if (child < 0) die("fork");
    if (child == 0) {
        close(kbd), close(touch), close(lfd);
        sigprocmask(SIG_SETMASK, &old, NULL);
        if (unshare(CLONE_NEWNS) || mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL)) die("mount namespace");
        apply(ops, nops, kst.st_gid);
        exec_launcher();
    }

    int sfd = signalfd(-1, &sigs, SFD_CLOEXEC);
    if (sfd < 0) die("signalfd");
    struct pollfd pf[2 + MAXCLI];
    char buf[MAXCLI][128];
    size_t len[MAXCLI] = {0};
    int ncli = 0;
    pf[0] = (struct pollfd){.fd = sfd, .events = POLLIN};
    pf[1] = (struct pollfd){.fd = lfd, .events = POLLIN};
    for (;;) {
        if (poll(pf, 2 + ncli, -1) < 0) {
            if (errno == EINTR) continue;
            die("poll");
        }
        if (pf[0].revents & POLLIN) {
            struct signalfd_siginfo si;
            if (read(sfd, &si, sizeof si) == sizeof si && si.ssi_signo != SIGCHLD) kill(child, SIGTERM);
            int st;
            if (waitpid(child, &st, WNOHANG) == child) {
                unlink(SOCK);
                return WIFEXITED(st) ? WEXITSTATUS(st) : 128 + WTERMSIG(st);
            }
        }
        if (pf[1].revents & POLLIN) {
            int c = accept4(lfd, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
            if (c >= 0 && ncli < MAXCLI) {
                char h[96];
                int hl = snprintf(h, sizeof h, "hello %d %s\n", (int)child, fbdev);
                if (write(c, h, hl) == hl) {
                    pf[2 + ncli] = (struct pollfd){.fd = c, .events = POLLIN};
                    len[ncli++] = 0;
                    c = -1;
                }
            }
            if (c >= 0) close(c);
        }
        for (int i = 0; i < ncli; i++) {
            if (!pf[2 + i].revents) continue;
            ssize_t r = read(pf[2 + i].fd, buf[i] + len[i], sizeof buf[i] - 1 - len[i]);
            if (r <= 0) { /* gone: the last client takes its place */
                close(pf[2 + i].fd);
                ncli--;
                pf[2 + i] = pf[2 + ncli], len[i] = len[ncli];
                memcpy(buf[i], buf[ncli], len[i]);
                i--;
                continue;
            }
            len[i] += r;
            char *nl;
            while ((nl = memchr(buf[i], '\n', len[i]))) {
                *nl = 0;
                line(buf[i], kbd, touch);
                len[i] -= nl + 1 - buf[i];
                memmove(buf[i], nl + 1, len[i]);
            }
            if (len[i] == sizeof buf[i] - 1) len[i] = 0; /* an over-long line: drop it */
        }
    }
}
