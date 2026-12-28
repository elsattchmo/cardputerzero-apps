#ifndef KEYS_H
#define KEYS_H

enum { MOD_SHIFT = 1, MOD_CTRL = 2, MOD_ALT = 4, MOD_FN = 8 };
typedef struct { int mods; } keys_state;
#define KEYS_SYM 0x1000   /* plat.h's PLAT_RAW_CHAR (main.c checks): code is KEYS_SYM | the character */

enum { KEYS_NONE, KEYS_SCROLL_UP, KEYS_SCROLL_DOWN, KEYS_FONT_BIGGER, KEYS_FONT_SMALLER };

/* One evdev event (code/value from linux/input-event-codes.h). Updates modifier state on modifier keys.
 * Writes the shell bytes into out (max 8) and returns their count; 0 for nothing.
 * Returns -1 for app actions, with *action set (otherwise *action = KEYS_NONE). Esc is not handled here. */
int keys_translate(keys_state *, int code, int value, int app_cursor, char *out, int *action);

#endif
