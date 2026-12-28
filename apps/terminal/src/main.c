/* cpz-terminal: a shell (or the given command) on a pty, drawn on the framebuffer at whatever size it has now. */
#define _DEFAULT_SOURCE
#include "platform/plat.h"

#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "keys.h"
#include "pty.h"
#include "render.h"
#include "vt.h"

_Static_assert(KEYS_SYM == PLAT_RAW_CHAR, "keys.h and plat.h agree");

#ifndef APP_VERSION
#define APP_VERSION "dev"
#endif
#define EV_KEY_ESC 1 /* KEY_ESC; linux/input.h's KEY_* names clash with plat.h's */
#define BLINK 0.5
#define FRAME 0.033
#define LONG_ESC 0.8

static volatile sig_atomic_t quit_sig, child_sig;
static void on_quit(int s) { (void)s; quit_sig = 1; }
static void on_child(int s) { (void)s; child_sig = 1; }

static double mono(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + ts.tv_nsec / 1e9;
}

static void put(int fd, const char *b, size_t n)
{
    while (n) {
        ssize_t w = write(fd, b, n);
        if (w < 0 && errno == EINTR) continue;
        if (w <= 0) return; /* a full pty buffer drops the rest, as a slow serial line would */
        b += w, n -= (size_t)w;
    }
}

static void present(void) { plat_present_buf(render_fb, render_w, render_h); }

int main(int argc, char **argv)
{
    if (argc > 1 && !strcmp(argv[1], "--version")) {
        printf("cpz-terminal " APP_VERSION "\n");
        return 0;
    }
    if (plat_init() < 0) {
        fprintf(stderr, "cpz-terminal: no framebuffer\n");
        return 1;
    }
    int w, h;
    if (plat_screen_size(&w, &h) || w < 48 || h < 48) w = 320, h = 170;
    if (render_set_size(w, h)) {
        fprintf(stderr, "cpz-terminal: out of memory\n");
        plat_shutdown();
        return 1;
    }
    int font = FONT_6X8, cols, rows;
    render_geometry(font, w, h, &cols, &rows);

    struct sigaction sa = {0};
    sa.sa_handler = on_quit; /* no SA_RESTART: poll() wakes up */
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    sa.sa_handler = on_child;
    sigaction(SIGCHLD, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    vt *t = vt_new(cols, rows, 500);
    pid_t pid;
    int fd = t ? pty_spawn(argc > 1 ? argv + 1 : NULL, cols, rows, &pid) : -1;
    if (fd < 0) {
        fprintf(stderr, "cpz-terminal: can't start the shell\n");
        plat_shutdown();
        return 1;
    }

    render_title("Terminal " APP_VERSION);
    present();
    double now = mono(), title_until = now + 1, next_blink = now + BLINK, last_frame = 0, esc_at = 0;
    int blink = 1, view_off = 0, full = 1, pending = 1, kill_child = 0;
    keys_state ks = {0};
    char buf[4096];

    for (;;) {
        /* sleep until the next thing due */
        double due = next_blink;
        if (now < title_until) due = title_until < due ? title_until : due;
        else if (pending) due = last_frame + FRAME < due ? last_frame + FRAME : due;
        if (esc_at > 0 && esc_at + LONG_ESC < due) due = esc_at + LONG_ESC;
        struct pollfd pf[4] = {{.fd = fd, .events = POLLIN}};
        int in[3], nin = plat_input_fds(in, 3);
        for (int i = 0; i < nin; i++) pf[1 + i] = (struct pollfd){.fd = in[i], .events = POLLIN};
        int ms = (int)((due - now) * 1000) + 1;
        poll(pf, 1 + nin, ms < 0 ? 0 : ms);
        now = mono();

        if (quit_sig) { kill_child = 1; break; }
        if (child_sig) {
            child_sig = 0;
            if (waitpid(pid, NULL, WNOHANG) == pid) break;
        }

        /* shell output */
        /* bounded: a flooding child (yes) must not starve keys, rendering or the quit checks */
        ssize_t n = -1;
        errno = EAGAIN;
        for (int i = 0; i < 16 && mono() - now < FRAME; i++) {
            if ((n = read(fd, buf, sizeof buf)) <= 0) break;
            vt_feed(t, buf, (size_t)n);
            pending = 1;
        }
        if (n == 0 || (n < 0 && errno != EAGAIN && errno != EINTR)) break; /* EOF, EIO: the shell is gone */
        size_t r = vt_take_reply(t, buf, sizeof buf);
        if (r) put(fd, buf, r);

        /* keys */
        int code, value;
        while (plat_poll_raw(&code, &value)) {
            if (code == EV_KEY_ESC) {
                if (value == 1 && esc_at == 0) esc_at = now;
                if (value == 0 && esc_at > 0 && now - esc_at < LONG_ESC) { /* a late release still quits, below */
                    put(fd, "\x1b", 1);
                    esc_at = 0;
                    view_off = 0, pending = 1;
                }
                continue;
            }
            char out[8];
            int action, k = keys_translate(&ks, code, value, vt_app_cursor(t), out, &action);
            if (k > 0) {
                put(fd, out, (size_t)k);
                view_off = 0, pending = 1;
            } else if (k < 0 && (action == KEYS_SCROLL_UP || action == KEYS_SCROLL_DOWN) && !vt_alt(t)) {
                view_off += (action == KEYS_SCROLL_UP ? 1 : -1) * (rows / 2 ? rows / 2 : 1);
                if (view_off > vt_scrollback_len(t)) view_off = vt_scrollback_len(t);
                if (view_off < 0) view_off = 0;
                pending = 1;
            } else if (k < 0 && (action == KEYS_FONT_BIGGER || action == KEYS_FONT_SMALLER)) {
                int f = action == KEYS_FONT_BIGGER ? FONT_7X14 : FONT_6X8;
                if (f != font) {
                    font = f;
                    render_geometry(font, render_w, render_h, &cols, &rows);
                    vt_resize(t, cols, rows);
                    pty_resize(fd, cols, rows);
                    full = pending = 1;
                }
            }
        }
        if (esc_at > 0 && now - esc_at >= LONG_ESC) { kill_child = 1; break; }

        /* blink, and follow the screen size (the CYD's Picture menu switches it live) */
        if (now >= next_blink) {
            blink = !blink, pending = 1;
            next_blink = now + BLINK;
            if (!plat_screen_size(&w, &h) && w >= 48 && h >= 48 && (w != render_w || h != render_h) &&
                !render_set_size(w, h)) {
                render_geometry(font, w, h, &cols, &rows);
                vt_resize(t, cols, rows);
                pty_resize(fd, cols, rows);
                full = 1;
            }
        }

        if (now >= title_until && pending && now - last_frame >= FRAME) {
            if (vt_alt(t)) view_off = 0;
            if (render(t, font, view_off, blink, full)) present();
            vt_clear_dirty(t);
            full = pending = 0, last_frame = now;
        }
    }

    if (kill_child) pty_kill_tree(pid, 1000);
    memset(render_fb, 0, (size_t)render_w * render_h * sizeof *render_fb);
    present();
    plat_shutdown();
    return 0;
}
