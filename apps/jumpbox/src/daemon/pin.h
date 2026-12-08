/* The Cardputer screen PIN, kept by jumpboxd: a salted, iterated SHA-256 in <var>/pin (0600, jumpboxd's 0700 state
 * directory), never sent anywhere. ctl lines (jbd.c hands over everything after "pin"):
 *   pin status              OK set=0|1 idle=<min> wait=<secs>      wait: seconds left of a wrong-PIN delay, 0 none
 *   pin check <pin>         OK | ERR wrong PIN (<n> tries before a delay) | ERR wait <secs> s
 *   pin set <new>           admin (jbweb after a fresh web password, root), or anyone while no PIN is set
 *   pin set <old> <new>     anyone: the current PIN first (a wrong one counts as a wrong try)
 *   pin clear [<old>]       "Forgot PIN" is the admin form, from the web only
 *   pin idle <1-60>         admin: lock after that many minutes without a key (default 5)
 * PINs are 4-8 digits. 5 wrong tries in a row: 60 s delay, doubling after each further wrong try (at most 1 h); a
 * right one resets it. Each change and every delay goes to stderr (the journal). */
#ifndef JB_PIN_H
#define JB_PIN_H

#include <stddef.h>

typedef struct {
    char path[300];
    char salt[33], hash[65];   /* hex; hash[0] == 0: no PIN */
    int idle_min;
    int fails;                 /* wrong tries in a row */
    long long wait_until;      /* wall clock; no tries before it */
    int delay;                 /* the next delay, s */
} pin_t;

void pin_open(pin_t *p, const char *var_dir);   /* loads <var>/pin if there is one */
int pin_command(pin_t *p, const char *args, int admin, long long now, char *r, size_t n);   /* 0 OK, -1 ERR */

void sha256(const void *data, size_t len, unsigned char out[32]);
/* hex of SHA-256 iterated 10000 times over salt + pin */
void pin_hash(const char *salt, const char *pin, char out[65]);

#endif
