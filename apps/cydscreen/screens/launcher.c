/* cyd-launcher: our touch launcher for the CYD (the top screen in mode Apps).
 *
 * cpzs-slot runs it in a mount namespace where /dev/fb0 is the virtual screen, /dev/input/event3 a clone of the
 * keyboard and /dev/input/by-id/cydscreen-touch a touchscreen in screen pixels. It lists the stock launcher's apps
 * (big rows: tap to open, drag to scroll, Up/Down/Enter), runs one as its child and, like the stock launcher, lets go
 * of the screen and the inputs until it exits.
 *
 *   cyd-launcher [--version]
 *
 * Socket $CYD_LAUNCHER_SOCK, else /run/user/<uid>/cydscreen-top/launcher.sock (0600), one line each way:
 *   status     -> {"app": name|null, "id": id|null, "pid": n|null}
 *   open <id>  -> {"ok": true} or {"ok": false, "error": msg}
 *   cp0 [name] -> {"ok": true} or {"ok": false, "error": "bad name"}: the app on cp0 (none without a name), for the
 *                 memory message; up to 47 printable ASCII characters
 *   close      -> {"ok": true}, once the app and its descendants are gone (SIGTERM, SIGKILL after 3 s)
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
/* linux/input.h's KEY_BACK, KEY_NEXT and KEY_OK would replace plat.h's key kinds */
#undef KEY_BACK
#undef KEY_NEXT
#undef KEY_OK

#include "platform/plat.h"
#include "ui/gfx.h"
#include "desktop.h"
#include "listview.h"
#include "proc.h"

#ifndef APP_VERSION
#define APP_VERSION "dev"
#endif

#define C_BG RGB(10, 12, 16)
#define C_PANEL RGB(26, 30, 38)
#define C_LINE RGB(48, 54, 66)
#define C_TEXT RGB(232, 234, 238)
#define C_DIM RGB(138, 146, 158)
#define C_ACCENT RGB(0, 174, 239)
#define C_AMBER RGB(243, 166, 40)

#ifndef APPLAUNCH_DIR /* the stock launcher's working directory: a relative Exec resolves here; tests point it elsewhere */
#define APPLAUNCH_DIR "/usr/share/APPLaunch"
#endif
#ifndef APPS_DIR
#define APPS_DIR APPLAUNCH_DIR "/applications"
#endif
#ifndef EXTRA_APPS_DIR /* ours: the stock menu's built-in Store and Calculator */
#define EXTRA_APPS_DIR "/usr/share/cydscreen/applications"
#endif
#ifndef TOUCH_DEV /* tests too */
#define TOUCH_DEV "/dev/input/by-id/cydscreen-touch"
#endif
#define HEAD_H 24
#define ROW_H 36 /* about 41 CYD pixels with the key bar on (192/170 x 36) */
#define LIST_H (GFX_H - HEAD_H)
#define TAP_PX 12
#define MAXAPPS 128

static volatile sig_atomic_t stop;
static struct app_entry apps[MAXAPPS], cur; /* cur: the app running */
static int napps, dirty = 1, touch_fd = -1, sock_fd = -1;
static struct listview lv;
static pid_t app_pid;
static char sock_path[108], toast[160], cp0_app[48]; /* cp0_app: from cydscreen (verb cp0), "" none */
static long toast_until;

static void on_signal(int s) { (void)s; stop = 1; }

static long now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000;
}

static void say(const char *msg) {
    snprintf(toast, sizeof toast, "%s", msg);
    toast_until = now_ms() + 3000;
    dirty = 1;
}

/* the list again (the .desktop files may have changed), keeping the selection where it can */
static void load(void) {
    int sel = lv.sel, top = lv.top, n = desktop_load_all(APPS_DIR, EXTRA_APPS_DIR, APPLAUNCH_DIR, apps, MAXAPPS);
    napps = n < 0 ? 0 : n;
    lv_init(&lv, napps, LIST_H, ROW_H);
    lv.sel = sel < napps ? sel : napps ? napps - 1 : 0;
    lv.top = top;
    lv_key(&lv, 0); /* clamps top and keeps sel visible */
    dirty = 1;
}

static void draw(void) {
    gfx_clear(C_BG);
    for (int i = lv.top / ROW_H; i < napps; i++) {
        int y = HEAD_H + i * ROW_H - lv.top;
        if (y >= GFX_H)
            break;
        if (i == lv.sel) {
            gfx_rect(0, y, GFX_W, ROW_H - 1, C_PANEL);
            gfx_rect(0, y, 4, ROW_H - 1, C_ACCENT);
        }
        gfx_text(FONT_BIG, 14, y + (ROW_H - 1 - gfx_font_h(FONT_BIG)) / 2, apps[i].name, C_TEXT, GFX_W - 14 - 8);
        gfx_rect(0, y + ROW_H - 1, GFX_W, 1, C_LINE);
    }
    if (!napps)
        gfx_text(FONT_MID, 14, HEAD_H + 20, "No apps found", C_DIM, 0);
    if (napps * ROW_H > LIST_H) {
        int total = napps * ROW_H;
        gfx_rect(GFX_W - 3, HEAD_H + lv.top * LIST_H / total, 3, LIST_H * LIST_H / total, C_DIM);
    }
    gfx_rect(0, 0, GFX_W, HEAD_H, C_BG); /* over rows scrolled up under it */
    gfx_text(FONT_MID, 6, 3, "Apps on the CYD", C_ACCENT, 0);
    gfx_text_r(FONT_SMALL, GFX_W - 6, 5, "v" APP_VERSION, C_DIM);
    gfx_rect(0, HEAD_H - 1, GFX_W, 1, C_LINE);
    if (now_ms() < toast_until) {
        gfx_rect(0, GFX_H - 22, GFX_W, 22, C_PANEL);
        gfx_text(FONT_MID, 6, GFX_H - 20, toast, C_AMBER, GFX_W - 12);
    }
}

static void inputs_open(void) {
    touch_fd = open(TOUCH_DEV, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (touch_fd < 0)
        perror("cyd-launcher: " TOUCH_DEV);
}

/* Starts apps[i] (no app running): NULL, or why not (also shown on the screen) */
static const char *start(int i) {
    static char err[160];
    if (!mem_ok(mem_available_kb())) {
        mem_msg(err, sizeof err, cp0_app);
        say(err);
        return err;
    }
    char exec[sizeof apps[i].exec], *argv[32];
    snprintf(exec, sizeof exec, "%s", apps[i].exec);
    if (desktop_argv(exec, argv, 32) < 1) {
        snprintf(err, sizeof err, "%s: Exec has too many words", apps[i].name);
        say(err);
        return err;
    }
    plat_shutdown(); /* the app gets the screen and the inputs; first, so our blanking can't wipe its first frame */
    if (touch_fd >= 0)
        close(touch_fd);
    touch_fd = -1;
    pid_t pid = fork();
    if (pid < 0) {
        snprintf(err, sizeof err, "could not start %s: %s", apps[i].name, strerror(errno));
        if (plat_init() != 0)
            exit(1);
        inputs_open();
        say(err);
        return err;
    }
    if (pid == 0) {
        signal(SIGPIPE, SIG_DFL); /* an ignored signal stays ignored across exec */
        if (chdir(APPLAUNCH_DIR) != 0) {
            fprintf(stderr, "cyd-launcher: chdir " APPLAUNCH_DIR ": %s\n", strerror(errno));
            _exit(127);
        }
        execvp(argv[0], argv);
        _exit(127);
    }
    cur = apps[i];
    app_pid = pid;
    fprintf(stderr, "cyd-launcher: started %s (pid %d)\n", cur.name, (int)pid);
    return NULL;
}

/* the app is gone (reaped): the screen and inputs back */
static void ended(int status) {
    fprintf(stderr, "cyd-launcher: %s ended (status %d)\n", cur.name, status);
    app_pid = 0;
    if (plat_init() != 0) {
        fprintf(stderr, "cyd-launcher: display init failed\n");
        exit(1);
    }
    inputs_open();
    load();
    if (WIFEXITED(status) && WEXITSTATUS(status) == 127) {
        char m[96];
        snprintf(m, sizeof m, "Could not start %s", cur.name);
        say(m);
    }
}

static void close_app(void) {
    if (!app_pid)
        return;
    kill_children(3000);
    ended(0);
}

static void on_touch(void) {
    static int x, y, down, x0 = -1, y0, last_y, dragging;
    struct input_event ev;
    while (read(touch_fd, &ev, sizeof ev) == (ssize_t)sizeof ev) {
        if (ev.type == EV_ABS && ev.code == ABS_X)
            x = ev.value;
        else if (ev.type == EV_ABS && ev.code == ABS_Y)
            y = ev.value;
        else if (ev.type == EV_KEY && ev.code == BTN_TOUCH) {
            if (ev.value && !down)
                dragging = 0, x0 = -1;
            down = ev.value;
        } else if (ev.type == EV_SYN && ev.code == SYN_REPORT) {
            if (down && x0 < 0) /* the first report of a touch: where it started */
                x0 = x, y0 = last_y = y;
            else if (down) {
                if (abs(x - x0) > TAP_PX || abs(y - y0) > TAP_PX)
                    dragging = 1;
                if (dragging && y != last_y) {
                    lv_drag(&lv, y - last_y);
                    last_y = y;
                    dirty = 1;
                }
            } else if (x0 >= 0) { /* lifted */
                int row = dragging ? -1 : lv_hit(&lv, y0 - HEAD_H);
                x0 = -1;
                if (row >= 0) {
                    lv.sel = row;
                    dirty = 1;
                    start(row);
                    return; /* on start the fd is closed */
                }
            }
        }
    }
}

static void on_keys(void) {
    key_t_ k;
    while (!app_pid && plat_poll_key(&k)) {
        if (k.kind == KEY_NONE_) { /* plat_fbdev's read error: the keyboard clone, so cpzs-slot, is gone */
            stop = 1;
            return;
        }
        if (k.kind == KEY_UP_ || k.kind == KEY_DOWN_) {
            lv_key(&lv, k.kind == KEY_UP_ ? KEY_UP : KEY_DOWN);
            dirty = 1;
        } else if (k.kind == KEY_OK && napps)
            start(lv.sel);
    }
}

static int sock_open(void) {
    const char *env = getenv("CYD_LAUNCHER_SOCK");
    if (env && *env)
        snprintf(sock_path, sizeof sock_path, "%s", env);
    else {
        char dir[64];
        snprintf(dir, sizeof dir, "/run/user/%d/cydscreen-top", (int)getuid());
        if (mkdir(dir, 0700) && errno != EEXIST) {
            perror(dir);
            return -1;
        }
        snprintf(sock_path, sizeof sock_path, "%s/launcher.sock", dir);
    }
    struct sockaddr_un a = {.sun_family = AF_UNIX};
    snprintf(a.sun_path, sizeof a.sun_path, "%s", sock_path);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    unlink(sock_path);
    mode_t old = umask(0177); /* 0600 from the start */
    int ok = fd >= 0 && !bind(fd, (struct sockaddr *)&a, sizeof a) && !listen(fd, 4);
    umask(old);
    if (!ok) {
        perror(sock_path);
        if (fd >= 0)
            close(fd);
        return -1;
    }
    return fd;
}

/* s inside a JSON string */
static void json_esc(char *out, size_t n, const char *s) {
    size_t o = 0;
    for (; *s && o + 7 < n; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\')
            out[o++] = '\\', out[o++] = (char)c;
        else if (c < 0x20)
            o += (size_t)snprintf(out + o, 7, "\\u%04x", c);
        else
            out[o++] = (char)c;
    }
    out[o] = 0;
}

static void serve(void) {
    int c = accept4(sock_fd, NULL, NULL, SOCK_CLOEXEC);
    if (c < 0)
        return;
    char req[256], out[512], e1[200], e2[200];
    size_t n = 0;
    ssize_t r;
    /* 1 s for the whole request: a slow client can't hold the loop (drawing, touch, reaping the app) for longer */
    for (long end = now_ms() + 1000, left; n + 1 < sizeof req && !memchr(req, '\n', n) && (left = end - now_ms()) > 0;) {
        struct pollfd p = {c, POLLIN, 0};
        if (poll(&p, 1, (int)left) <= 0 || (r = recv(c, req + n, sizeof req - 1 - n, MSG_DONTWAIT)) <= 0)
            break;
        n += (size_t)r;
    }
    req[n] = 0;
    req[strcspn(req, "\r\n")] = 0;
    if (!strcmp(req, "status")) {
        json_esc(e1, sizeof e1, cur.name);
        json_esc(e2, sizeof e2, cur.id);
        if (app_pid)
            snprintf(out, sizeof out, "{\"app\": \"%s\", \"id\": \"%s\", \"pid\": %d}\n", e1, e2, (int)app_pid);
        else
            snprintf(out, sizeof out, "{\"app\": null, \"id\": null, \"pid\": null}\n");
    } else if (!strncmp(req, "open ", 5)) {
        const char *why;
        int i = -1;
        if (!app_pid) {
            load();
            for (int j = 0; j < napps && i < 0; j++)
                if (!strcmp(apps[j].id, req + 5))
                    i = j;
        }
        if (app_pid) {
            snprintf(e2, sizeof e2, "an app is already open: %s", cur.name);
            why = e2;
        } else if (i < 0) {
            snprintf(e2, sizeof e2, "unknown app: %.180s", req + 5);
            why = e2;
        } else {
            lv.sel = i;
            lv_key(&lv, 0);
            why = start(i);
        }
        json_esc(e1, sizeof e1, why ? why : "");
        snprintf(out, sizeof out, why ? "{\"ok\": false, \"error\": \"%s\"}\n" : "{\"ok\": true}\n", e1);
    } else if (!strcmp(req, "cp0") || !strncmp(req, "cp0 ", 4)) {
        const char *name = req[3] ? req + 4 : "";
        int ok = strlen(name) < sizeof cp0_app;
        for (const char *q = name; ok && *q; q++)
            ok = *q >= 0x20 && *q <= 0x7e;
        if (ok)
            memcpy(cp0_app, name, strlen(name) + 1); /* fits: checked above */
        snprintf(out, sizeof out, ok ? "{\"ok\": true}\n" : "{\"ok\": false, \"error\": \"bad name\"}\n");
    } else if (!strcmp(req, "close")) {
        close_app();
        snprintf(out, sizeof out, "{\"ok\": true}\n");
    } else
        snprintf(out, sizeof out, "{\"ok\": false, \"error\": \"unknown command\"}\n");
    if (send(c, out, strlen(out), MSG_NOSIGNAL | MSG_DONTWAIT) < 0)
        perror("cyd-launcher: reply");
    close(c);
}

int main(int argc, char **argv) {
    if (argc > 1) {
        if (!strcmp(argv[1], "--version")) {
            puts("cyd-launcher " APP_VERSION);
            return 0;
        }
        fprintf(stderr, "usage: %s [--version]\n", argv[0]);
        return 2;
    }
    /* cpzs-slot owns our inputs: when it dies, so do we (and the app). Set here: its privilege drop clears it. */
    prctl(PR_SET_PDEATHSIG, SIGTERM);
    prctl(PR_SET_CHILD_SUBREAPER, 1); /* an app's detached helpers come to us, so Exit can end them */
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal; /* no SA_RESTART: poll returns at once */
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);
    /* shortcut: died before the prctl is only seen when we went to init (a subreaper isn't pid 1); the vanished
     * uinput devices below catch the rest */
    if (getppid() == 1)
        return 1;
    sock_fd = sock_open(); /* without it the list still works; cydscreen reports the launcher not answering */
    if (plat_init() != 0) {
        fprintf(stderr, "cyd-launcher: display init failed\n");
        return 1;
    }
    inputs_open();
    load();
    int toast_shown = 0;
    while (!stop) {
        int st;
        for (pid_t r; (r = waitpid(-1, &st, WNOHANG)) > 0;) /* adopted orphans too: no zombies */
            if (r == app_pid) {
                kill_children(3000); /* the app is gone: whatever it left behind goes too */
                ended(st);
            }
        struct pollfd p[2] = {{sock_fd, POLLIN, 0}, {app_pid ? -1 : touch_fd, POLLIN, 0}};
        poll(p, 2, app_pid ? 200 : 50);
        if (p[1].revents & (POLLHUP | POLLERR)) /* the touchscreen is gone with cpzs-slot */
            stop = 1;
        if (p[0].revents & POLLIN)
            serve();
        if (app_pid)
            continue;
        if (touch_fd >= 0)
            on_touch();
        on_keys();
        if (app_pid)
            continue;
        int shown = now_ms() < toast_until;
        if (shown != toast_shown)
            toast_shown = shown, dirty = 1;
        if (dirty) {
            draw();
            plat_present(&gfx_fb[0][0]);
            dirty = 0;
        }
    }
    if (app_pid) {
        kill_children(3000);
    } else
        plat_shutdown();
    if (sock_fd >= 0)
        unlink(sock_path);
    return 0;
}
