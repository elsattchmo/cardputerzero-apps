/* The Cardputer's Alignment view (jbweb's links module polls a Cambium SM over SNMP; this screen shows it full size):
 * big receive power, SNR V/H, a bar with the peak mark, best so far. jbweb's ctl socket, one line each way:
 *   align status|watch|start|stop|beep 0|1  ->  OK <on|off> <rx x10|-> <snr V|-> <snr H|-> <peak x10|-> <best x10|->
 *                                                <state> <beep 0|1>
 * "watch" is "status" from an open view: it keeps jbweb's poll alive (it stops itself 20 s after nobody watches).
 * The beep plays on cp0's speaker through jbweb (its pitch follows the signal); B toggles it. */
#ifndef JB_ALIGN_H
#define JB_ALIGN_H

#define AL_NONE (-32768)   /* a value jbweb sent as "-" */

typedef struct {
    int screen;                          /* the full-screen view is up (A from any tab, or jbweb started a poll) */
    int known;                           /* jbweb answered an align line (else an older jbweb or Links off) */
    int on;                              /* jbweb is polling a radio */
    int rx10, snrv, snrh, peak10, best10;   /* dBm x10 and dB, AL_NONE unknown */
    int beep;
    char state[24];                      /* registered, scanning, no_answer... */
    char why[96];                        /* jbweb's ERR text, "" none */
    double next;                         /* the next poll */
} align_t;

/* jbweb's "OK on -634 28 26 -612 -598 registered 1" into al; 0 ok, -1 not an align line (al->known 0) */
int align_parse(const char *reply, align_t *al);
/* the bar: -95 dBm empty, -45 dBm full (jbweb's align.py), 0-100 */
int align_bar(int rx10);
/* the rest takes the app: app.h declares align_tick, align_key, align_open and align_draw */
#endif
