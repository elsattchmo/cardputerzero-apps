/* CardputerZero backend: ST7789V framebuffer + TCA8418 keyboard via evdev.
 *
 * Framebuffer: $LP_FBDEV, else the /proc/fb entry named *st7789*, else
 * /dev/fb_lcd (udev symlink), else /dev/fb0. HDMI may own fb0, so never
 * assume it. Keyboard: $LP_EVDEV, else the internal-keyboard symlinks,
 * else the first event device that reports KEY_A. Also jbweb's virtual keyboard (the
 * screen mirror's remote keys, an evdev device named jbweb-remote-keys), read exactly like the built-in one. */
#define _DEFAULT_SOURCE
#include "plat.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/input.h>
/* linux/input.h defines KEY_BACK (158), KEY_NEXT (407) and KEY_OK (352) as macros, which replaced our key kinds
 * from plat.h in this file: Enter, Tab/Right and Esc reached the apps as unknown kinds. Use plat.h's names here. */
#undef KEY_BACK
#undef KEY_NEXT
#undef KEY_OK
_Static_assert(KEY_BACK < 32 && KEY_NEXT < 32 && KEY_OK < 32, "plat.h key kinds, not evdev codes");
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "../ui/gfx.h"

static int fb_fd = -1, kb_fd = -1, rk_fd = -1;   /* rk: jbweb's remote keys */
static uint8_t *fb_mem;
static size_t fb_len;
static struct fb_var_screeninfo vinfo;
static struct fb_fix_screeninfo finfo;
static double esc_down_at;
static int esc_long_sent, shift;
static double rk_next_scan;                       /* look for the remote keys again from then (every 2 s) */
static const char *input_dir = "/dev/input";      /* tests point these elsewhere */
static int evdev_name(int fd, char *buf, size_t n) { return ioctl(fd, EVIOCGNAME(n), buf) < 0 ? -1 : 0; }
static int (*dev_name)(int fd, char *buf, size_t n) = evdev_name;
#define REMOTE_KEYS "jbweb-remote-keys"

static double mono(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + ts.tv_nsec / 1e9;
}

static void find_fb(char *path, size_t n)
{
    const char *env = getenv("LP_FBDEV");
    if (env) {
        snprintf(path, n, "%s", env);
        return;
    }
    FILE *f = fopen("/proc/fb", "r");
    if (f) {
        int idx;
        char name[64];
        while (fscanf(f, "%d %63s", &idx, name) == 2) {
            if (strstr(name, "st7789")) {
                snprintf(path, n, "/dev/fb%d", idx);
                fclose(f);
                return;
            }
        }
        fclose(f);
    }
    snprintf(path, n, "%s", access("/dev/fb_lcd", F_OK) == 0 ? "/dev/fb_lcd" : "/dev/fb0");
}

static int is_keyboard(int fd)
{
    unsigned long bits[KEY_MAX / (8 * sizeof(unsigned long)) + 1];
    memset(bits, 0, sizeof bits);
    if (ioctl(fd, EVIOCGBIT(EV_KEY, sizeof bits), bits) < 0)
        return 0;
    return (bits[KEY_A / (8 * sizeof(unsigned long))] >> (KEY_A % (8 * sizeof(unsigned long)))) & 1;
}

static int open_kb(void)
{
    const char *cands[] = {getenv("LP_EVDEV"), "/dev/input/cardputer-zero-internal",
                           "/dev/input/by-path/platform-3f804000.i2c-event"};
    for (size_t i = 0; i < 3; i++) {
        if (!cands[i])
            continue;
        int fd = open(cands[i], O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd >= 0)
            return fd;
    }
    DIR *d = opendir("/dev/input");
    if (!d)
        return -1;
    struct dirent *e;
    int found = -1;
    while (found < 0 && (e = readdir(d))) {
        if (strncmp(e->d_name, "event", 5))
            continue;
        char p[300];
        snprintf(p, sizeof p, "/dev/input/%s", e->d_name);
        int fd = open(p, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0)
            continue;
        if (is_keyboard(fd))
            found = fd;
        else
            close(fd);
    }
    closedir(d);
    return found;
}

/* jbweb creates its device at start and keeps it; it may start after this app, or restart */
static int open_remote_keys(void)
{
    DIR *d = opendir(input_dir);
    if (!d)
        return -1;
    struct dirent *e;
    int found = -1;
    while (found < 0 && (e = readdir(d))) {
        if (strncmp(e->d_name, "event", 5))
            continue;
        char p[300], name[64] = "";
        snprintf(p, sizeof p, "%s/%s", input_dir, e->d_name);
        int fd = open(p, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0)
            continue;
        if (!dev_name(fd, name, sizeof name) && !strcmp(name, REMOTE_KEYS))
            found = fd;
        else
            close(fd);
    }
    closedir(d);
    return found;
}

int plat_init(void)
{
    char path[64];
    find_fb(path, sizeof path);
    fb_fd = open(path, O_RDWR | O_CLOEXEC);
    if (fb_fd < 0) {
        perror(path);
        return -1;
    }
    if (ioctl(fb_fd, FBIOGET_VSCREENINFO, &vinfo) < 0 || ioctl(fb_fd, FBIOGET_FSCREENINFO, &finfo) < 0)
        return -1;
    fb_len = (size_t)finfo.line_length * vinfo.yres_virtual;
    fb_mem = mmap(NULL, fb_len, PROT_READ | PROT_WRITE, MAP_SHARED, fb_fd, 0);
    if (fb_mem == MAP_FAILED) {
        fb_mem = NULL;
        return -1;
    }
    fprintf(stderr, "linkprobe: %s %ux%u %ubpp\n", path, vinfo.xres, vinfo.yres, vinfo.bits_per_pixel);
    kb_fd = open_kb();
    if (kb_fd < 0)
        fprintf(stderr, "linkprobe: no keyboard found\n");
    return 0;
}

void plat_present(const uint16_t *src)
{
    if (!fb_mem)
        return;
    unsigned w = vinfo.xres < GFX_W ? vinfo.xres : GFX_W;
    unsigned h = vinfo.yres < GFX_H ? vinfo.yres : GFX_H;
    uint8_t *base = fb_mem + (size_t)vinfo.yoffset * finfo.line_length;
    for (unsigned y = 0; y < h; y++) {
        uint8_t *row = base + (size_t)y * finfo.line_length;
        const uint16_t *s = src + (size_t)y * GFX_W;
        if (vinfo.bits_per_pixel == 16) {
            memcpy(row, s, w * 2);
        } else if (vinfo.bits_per_pixel == 32) {
            uint32_t *d = (uint32_t *)row;
            for (unsigned x = 0; x < w; x++) {
                uint16_t p = s[x];
                uint32_t r = (p >> 11) << 3, g = ((p >> 5) & 63) << 2, b = (p & 31) << 3;
                d[x] = r << vinfo.red.offset | g << vinfo.green.offset | b << vinfo.blue.offset;
            }
        }
    }
}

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
    if (code == KEY_SPACE) return ' ';
    if (code == KEY_MINUS) return sh ? '_' : '-';
    if (code == KEY_EQUAL) return sh ? '+' : '=';
    return 0;
}

static int read_keys(int fd, key_t_ *k);

int plat_poll_key(key_t_ *k)
{
    k->kind = KEY_NONE_;
    k->ch = 0;
    if (esc_down_at > 0 && !esc_long_sent && mono() - esc_down_at >= 0.8) {
        esc_long_sent = 1;
        k->kind = KEY_QUIT;
        return 1;
    }
    if (rk_fd < 0 && mono() >= rk_next_scan) {
        rk_fd = open_remote_keys();
        rk_next_scan = mono() + 2;
    }
    if (kb_fd >= 0 && read_keys(kb_fd, k))
        return 1;
    if (rk_fd >= 0) {
        int r = read_keys(rk_fd, k);
        if (r < 0) {   /* jbweb destroyed it (stopped or restarting): look again in 2 s */
            close(rk_fd);
            rk_fd = -1;
            rk_next_scan = mono() + 2;
        }
        return r > 0;
    }
    return 0;
}

/* one event: 1 and *k set if it is a key for the app */
static int key_event(struct input_event ev, key_t_ *k)
{
    if (ev.type != EV_KEY)
        return 0;
    if (ev.code == KEY_LEFTSHIFT || ev.code == KEY_RIGHTSHIFT) {
        shift = ev.value != 0;
        return 0;
    }
    if (ev.code == KEY_ESC) {
        if (ev.value == 1) {
            esc_down_at = mono();
            esc_long_sent = 0;
        } else if (ev.value == 0) {
            int was_short = esc_down_at > 0 && !esc_long_sent;
            esc_down_at = 0;
            if (was_short) {
                k->kind = KEY_BACK;
                return 1;
            }
        }
        return 0;
    }
    if (ev.value == 0)
        return 0; /* release */
    switch (ev.code) {
    /* Cardputer convention: , / . ; double as arrows (Fn layer); .ch still says which, for text entry */
    case KEY_SLASH: k->ch = shift ? '?' : '/'; /* fall through */
    case KEY_TAB: case KEY_RIGHT: k->kind = KEY_NEXT; return 1;
    case KEY_COMMA: k->ch = shift ? '<' : ','; /* fall through */
    case KEY_LEFT: k->kind = KEY_PREV; return 1;
    case KEY_SEMICOLON: k->ch = shift ? ':' : ';'; /* fall through */
    case KEY_UP: k->kind = KEY_UP_; return 1;
    case KEY_DOT: k->ch = shift ? '>' : '.'; /* fall through */
    case KEY_DOWN: k->kind = KEY_DOWN_; return 1;
    case KEY_ENTER: k->kind = KEY_OK; return 1;
    case KEY_BACKSPACE: case KEY_DELETE: k->kind = KEY_BKSP; return 1;
    default: {
        char c = key_char(ev.code, shift);
        if (c) {
            k->kind = KEY_CHAR;
            k->ch = c;
            return 1;
        }
    }
    }
    return 0;
}

/* the events waiting on fd: 1 at the first key (the rest stay queued), 0 none, -1 the device is gone */
static int read_keys(int fd, key_t_ *k)
{
    struct input_event ev;
    ssize_t n;
    while ((n = read(fd, &ev, sizeof ev)) == (ssize_t)sizeof ev)
        if (key_event(ev, k))
            return 1;
    return n < 0 && (errno == EAGAIN || errno == EINTR) ? 0 : -1;
}

/* the next EV_KEY on fd: 1, 0 none, -1 the device is gone */
static int read_raw(int fd, int *code, int *value)
{
    struct input_event ev;
    ssize_t n;
    while ((n = read(fd, &ev, sizeof ev)) == (ssize_t)sizeof ev)
        if (ev.type == EV_KEY) {
            *code = ev.code, *value = ev.value;
            return 1;
        }
    return n < 0 && (errno == EAGAIN || errno == EINTR) ? 0 : -1;
}

int plat_poll_raw(int *code, int *value)
{
    if (rk_fd < 0 && mono() >= rk_next_scan) {
        rk_fd = open_remote_keys();
        rk_next_scan = mono() + 2;
    }
    if (kb_fd >= 0) {
        int r = read_raw(kb_fd, code, value);
        if (r > 0)
            return 1;
        if (r < 0) {   /* gone: stop polling it, or poll() would wake on its error forever */
            close(kb_fd);
            kb_fd = -1;
        }
    }
    if (rk_fd >= 0) {
        int r = read_raw(rk_fd, code, value);
        if (r < 0) {
            close(rk_fd);
            rk_fd = -1;
            rk_next_scan = mono() + 2;
        }
        return r > 0;
    }
    return 0;
}

int plat_input_fds(int *fds, int n)
{
    int k = 0;
    if (kb_fd >= 0 && k < n) fds[k++] = kb_fd;
    if (rk_fd >= 0 && k < n) fds[k++] = rk_fd;
    return k;
}

int plat_screen_size(int *w, int *h)
{
    if (fb_fd < 0 || ioctl(fb_fd, FBIOGET_VSCREENINFO, &vinfo) < 0 || ioctl(fb_fd, FBIOGET_FSCREENINFO, &finfo) < 0)
        return -1;
    /* a mode switch (cpzvfb: 320x170 / 320x240 / 800x480) can need more than was mapped at start */
    size_t need = (size_t)finfo.line_length * vinfo.yres_virtual;
    if (need > fb_len) {
        size_t len = finfo.smem_len > need ? finfo.smem_len : need;
        void *m = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_SHARED, fb_fd, 0);
        if (m == MAP_FAILED)
            return -1;
        if (fb_mem) munmap(fb_mem, fb_len);
        fb_mem = m, fb_len = len;
    }
    *w = (int)vinfo.xres, *h = (int)vinfo.yres;
    return 0;
}

int plat_present_buf(const uint16_t *buf, int w, int h)
{
    if (!fb_mem || vinfo.bits_per_pixel != 16 || w != (int)vinfo.xres || h != (int)vinfo.yres)
        return -1;
    uint8_t *base = fb_mem + (size_t)vinfo.yoffset * finfo.line_length;
    if ((size_t)vinfo.yoffset * finfo.line_length + (size_t)h * finfo.line_length > fb_len)
        return -1;
    for (int y = 0; y < h; y++)
        memcpy(base + (size_t)y * finfo.line_length, buf + (size_t)y * w, (size_t)w * 2);
    return 0;
}

void plat_shutdown(void)
{
    if (fb_mem) {
        memset(fb_mem, 0, fb_len);
        munmap(fb_mem, fb_len);
    }
    if (fb_fd >= 0) close(fb_fd);
    if (kb_fd >= 0) close(kb_fd);
    if (rk_fd >= 0) close(rk_fd);
    fb_mem = NULL; /* plat_init may follow (cyd-launcher lets go of the screen and keys while an app runs) */
    fb_fd = kb_fd = rk_fd = -1;
    esc_down_at = 0;
}
