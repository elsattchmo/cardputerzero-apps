/* The CardputerZero keyboard mapping (plat_fbdev.c): evdev events through a pipe standing in for the device. */
#include "../plat_fbdev.c"
#include <sys/stat.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

static int wfd;

static void ev(int code, int value)
{
    struct input_event e = {.type = EV_KEY, .code = (unsigned short)code, .value = value};
    if (write(wfd, &e, sizeof e) != (ssize_t)sizeof e) exit(1);
}

/* one key press; the key it gives */
static key_t_ press(int code)
{
    key_t_ k = {KEY_NONE_, 0};
    ev(code, 1);
    ev(code, 0);
    CHECK(plat_poll_key(&k) == 1);
    return k;
}

#define IS(code, kind_, ch_) do { key_t_ k = press(code); CHECK(k.kind == (kind_) && k.ch == (ch_)); } while (0)

/* the test's stand-in for EVIOCGNAME: a device's name is in "<its path>.name" */
static int fake_name(int fd, char *buf, size_t n)
{
    char link[64], path[300];
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    ssize_t l = readlink(link, path, sizeof path - 6);
    if (l < 0) return -1;
    strcpy(path + l, ".name");
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    int ok = fgets(buf, (int)n, f) != NULL;
    fclose(f);
    if (ok) buf[strcspn(buf, "\n")] = 0;
    return ok ? 0 : -1;
}

static void put(const char *dir, const char *file, const char *text)
{
    char p[300];
    snprintf(p, sizeof p, "%s/%s", dir, file);
    FILE *f = fopen(p, "w");
    if (!f || fputs(text, f) < 0 || fclose(f)) exit(1);
}

/* jbweb's virtual keyboard (jbweb-remote-keys): found by name among the event devices, looked for again every 2 s
 * while missing (jbweb may start after the app, or restart), and its keys read like the built-in keyboard's */
static void test_remote_keys(const char *dir)
{
    key_t_ k;
    char fifo[300];
    put(dir, "event0", "");
    put(dir, "event0.name", "AT keyboard\n");
    rk_next_scan = 0;
    CHECK(plat_poll_key(&k) == 0 && rk_fd < 0);                  /* not there yet */
    snprintf(fifo, sizeof fifo, "%s/event7", dir);
    if (mkfifo(fifo, 0600)) exit(1);
    put(dir, "event7.name", "jbweb-remote-keys\n");
    CHECK(plat_poll_key(&k) == 0 && rk_fd < 0);                  /* within 2 s of the last look: not rescanned */
    int w = open(fifo, O_RDWR | O_NONBLOCK);                     /* the device's other end (a FIFO without one reads EOF) */
    CHECK(w >= 0);
    rk_next_scan = mono() - 0.01;                                 /* 2 s on */
    CHECK(plat_poll_key(&k) == 0 && rk_fd >= 0);
    struct input_event e[] = {{.type = EV_KEY, .code = KEY_F, .value = 1}, {.type = EV_KEY, .code = KEY_F, .value = 0},
                              {.type = EV_KEY, .code = KEY_ENTER, .value = 1}};
    if (write(w, e, sizeof e) != (ssize_t)sizeof e) exit(1);
    CHECK(plat_poll_key(&k) == 1 && k.kind == KEY_CHAR && k.ch == 'f');
    CHECK(plat_poll_key(&k) == 1 && k.kind == KEY_OK);
    close(w);                                                     /* jbweb went away: the device is gone */
    CHECK(plat_poll_key(&k) == 0 && rk_fd < 0);
    w = open(fifo, O_RDWR | O_NONBLOCK);
    rk_next_scan = mono() - 0.01;
    CHECK(plat_poll_key(&k) == 0 && rk_fd >= 0);                  /* and found again once it is back */
    close(w);
}

static void tev(int type, int code, int value)
{
    struct input_event e = {.type = (unsigned short)type, .code = (unsigned short)code, .value = value};
    if (write(wfd, &e, sizeof e) != (ssize_t)sizeof e) exit(1);
}

/* the touchscreen: ABS_X/ABS_Y/BTN_TOUCH, one event per SYN_REPORT; a keyboard stream gives none */
static void test_touch_events(void)
{
    int d = -1, x = -1, y = -1, p[2];
    if (pipe(p) || fcntl(p[0], F_SETFL, O_NONBLOCK)) exit(1);
    int kw = wfd;
    ts_fd = p[0];
    wfd = p[1];
    int fds[4], nf = plat_input_fds(fds, 4), has = 0;
    for (int i = 0; i < nf; i++) has |= fds[i] == ts_fd;
    CHECK(!has);                                  /* opt-in: not polled until the app asks about touch */
    CHECK(plat_has_touch() == 1);
    nf = plat_input_fds(fds, 4);
    for (int i = 0; i < nf; i++) has |= fds[i] == ts_fd;
    CHECK(has);
    CHECK(plat_poll_touch(&d, &x, &y) == 0);
    tev(EV_ABS, ABS_X, 10); tev(EV_ABS, ABS_Y, 20); tev(EV_KEY, BTN_TOUCH, 1); tev(EV_SYN, SYN_REPORT, 0);
    CHECK(plat_poll_touch(&d, &x, &y) == 1 && d == 1 && x == 10 && y == 20);
    tev(EV_ABS, ABS_X, 15); tev(EV_SYN, SYN_REPORT, 0);
    CHECK(plat_poll_touch(&d, &x, &y) == 1 && d == 1 && x == 15 && y == 20);
    tev(EV_KEY, BTN_TOUCH, 0); tev(EV_SYN, SYN_REPORT, 0);
    CHECK(plat_poll_touch(&d, &x, &y) == 1 && d == 0 && x == 15 && y == 20);
    tev(EV_KEY, KEY_A, 1); tev(EV_KEY, KEY_A, 0); tev(EV_SYN, SYN_REPORT, 0);
    CHECK(plat_poll_touch(&d, &x, &y) == 0);
    close(wfd);
    close(ts_fd);
    ts_fd = -1;
    wfd = kw;
    CHECK(plat_has_touch() == 0 && plat_poll_touch(&d, &x, &y) == 0);
}

/* the slot's touchscreen (cydscreen-touch) is opened only by an app drawing on the slot's cpzvfb framebuffer; the
 * Cardputer's own LCD app leaves it alone */
static void test_touch_slot_only(const char *dir)
{
    char p[300];
    put(dir, "event3", "");
    put(dir, "event3.name", "cydscreen-touch\n");
    snprintf(p, sizeof p, "mkdir -p %s/sys/class/graphics/fb0 %s/sys/class/graphics/fb1", dir, dir);
    if (system(p)) exit(1);
    snprintf(p, sizeof p, "%s/sys/class/graphics/fb0/device", dir);
    if (symlink("../../../devices/platform/cpzvfb.0", p)) exit(1);
    snprintf(p, sizeof p, "%s/sys/class/graphics/fb1/device", dir);
    if (symlink("../../../devices/platform/soc/spi0.0", p)) exit(1);
    sys_root = dir;
    int fd = open_touch(0);   /* the CYD slot's app: on cpzvfb.0 */
    CHECK(fd >= 0);
    if (fd >= 0) close(fd);
    CHECK(open_touch(1) < 0);    /* the LCD (st7789 on SPI) */
    CHECK(open_touch(-1) < 0);   /* not a framebuffer device */
    sys_root = "";
}

/* the CardputerZero's own keyboard: its Sym layer's codes are characters, the rest as on any keyboard */
static void test_m5_symbols(void)
{
    static const int code[] = {26, 27, 39, 40, 41, 43, 51, 52, 53, 94, 55, 69, 70, 71, 72, 73, 74, 75, 76, 77,
                               79, 80, 81, 82, 83, 85, 86, 89, 90, 91, 92, 93};
    static const char want[] = "!@#$%^&*()~`_-+=[]{};:'\"<>\\|,./?";
    int c, v;
    CHECK(sizeof code / sizeof *code == strlen(want));
    kb_m5 = 1;
    for (size_t i = 0; i < strlen(want); i++) IS(code[i], KEY_CHAR, want[i]);
    IS(KEY_A, KEY_CHAR, 'a');
    IS(KEY_UP, KEY_UP_, 0);
    ev(KEY_LEFTSHIFT, 1);
    IS(KEY_A, KEY_CHAR, 'A');
    ev(KEY_LEFTSHIFT, 0);
    key_t_ k;
    CHECK(plat_poll_key(&k) == 0);                /* no key left over from the releases */
    ev(39, 1);
    CHECK(plat_poll_raw(&c, &v) == 1 && c == (PLAT_RAW_CHAR | '#') && v == 1);
    ev(KEY_B, 1);
    CHECK(plat_poll_raw(&c, &v) == 1 && c == KEY_B);
    kb_m5 = 0;
    IS(KEY_SEMICOLON, KEY_UP_, ';');              /* another keyboard, and jbweb's: the PC layout */
}

int main(void)
{
    int p[2];
    if (pipe(p) || fcntl(p[0], F_SETFL, O_NONBLOCK)) return 1;
    kb_fd = p[0];
    wfd = p[1];
    char dir[] = "/tmp/plat-keys-XXXXXX";
    if (!mkdtemp(dir)) return 1;
    input_dir = dir;
    dev_name = fake_name;

    IS(KEY_A, KEY_CHAR, 'a');
    IS(KEY_1, KEY_CHAR, '1');
    IS(KEY_MINUS, KEY_CHAR, '-');
    IS(KEY_BACKSPACE, KEY_BKSP, 0);
    IS(KEY_DELETE, KEY_BKSP, 0);
    IS(KEY_TAB, KEY_NEXT, 0);
    IS(KEY_RIGHT, KEY_NEXT, 0);
    IS(KEY_UP, KEY_UP_, 0);
    IS(KEY_ENTER, KEY_OK, 0);
    /* the nav keys keep their kind and say which character they are */
    IS(KEY_SEMICOLON, KEY_UP_, ';');
    IS(KEY_DOT, KEY_DOWN_, '.');
    IS(KEY_COMMA, KEY_PREV, ',');
    IS(KEY_SLASH, KEY_NEXT, '/');

    ev(KEY_LEFTSHIFT, 1);
    IS(KEY_A, KEY_CHAR, 'A');
    IS(KEY_1, KEY_CHAR, '!');
    IS(KEY_0, KEY_CHAR, ')');
    IS(KEY_MINUS, KEY_CHAR, '_');
    IS(KEY_EQUAL, KEY_CHAR, '+');
    IS(KEY_SEMICOLON, KEY_UP_, ':');
    IS(KEY_DOT, KEY_DOWN_, '>');
    IS(KEY_COMMA, KEY_PREV, '<');
    IS(KEY_SLASH, KEY_NEXT, '?');
    IS(KEY_ENTER, KEY_OK, 0);
    ev(KEY_LEFTSHIFT, 0);
    IS(KEY_EQUAL, KEY_CHAR, '=');
    test_m5_symbols();
    test_remote_keys(dir);
    test_touch_events();
    test_touch_slot_only(dir);

    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    printf("all key tests passed\n");
    return 0;
}
