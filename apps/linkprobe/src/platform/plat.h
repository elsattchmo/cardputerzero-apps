/* Display + keyboard backend: SDL2 (desktop simulator) or Linux
 * framebuffer + evdev (CardputerZero). Selected at build time. */
#ifndef LP_PLAT_H
#define LP_PLAT_H

#include <stdint.h>

typedef enum {
    KEY_NONE_ = 0,
    KEY_BACK,   /* short Esc */
    KEY_QUIT,   /* long Esc (>= 0.8 s) or window close */
    KEY_NEXT,   /* Tab / Right */
    KEY_PREV,   /* Left */
    KEY_UP_,
    KEY_DOWN_,
    KEY_OK,     /* Enter */
    KEY_CHAR,   /* printable: see .ch */
    KEY_BKSP,   /* Backspace / Delete */
} key_kind_t;

typedef struct {
    key_kind_t kind;
    char ch;   /* KEY_CHAR; also the character of a nav key that has one (; . , /), else 0 */
} key_t_;

int plat_init(void);
void plat_present(const uint16_t *fb565); /* 320x170 RGB565 */
int plat_poll_key(key_t_ *k);           /* 1 if a key was returned */
void plat_shutdown(void);

/* Raw EV_KEY events from the same keyboard (+ jbweb remote keys) plat_poll_key reads. 1 if one was returned.
 * Don't mix with plat_poll_key in one app. */
int plat_poll_raw(int *code, int *value);
#define PLAT_RAW_CHAR 0x1000   /* plat_poll_raw: PLAT_RAW_CHAR | c is the built-in keyboard's Sym-layer character c */
/* Touchscreen (JumpBox's screen app; LinkProbe doesn't call these). 1 if an event was returned: *down 1 on press and
 * while moving, 0 on release; x, y in the panel's units (cydscreen-touch: 0..319, 0..169). Simulator: left mouse button. */
int plat_poll_touch(int *down, int *x, int *y);
int plat_has_touch(void);   /* 1 when a touchscreen is open. Opt-in: plat_input_fds lists the touch fd only once this has
                             * been called, so apps that never poll touch (terminal, LinkProbe) never spin on its events. */
/* The open input fds (for poll()); returns how many written, max n. */
int plat_input_fds(int *fds, int n);
/* The framebuffer's current size (FBIOGET_VSCREENINFO each call, cheap). 0 on success. */
int plat_screen_size(int *w, int *h);
/* Present a w x h RGB565 buffer (w, h = the current screen size; anything else is ignored and returns -1). */
int plat_present_buf(const uint16_t *buf, int w, int h);

#endif
