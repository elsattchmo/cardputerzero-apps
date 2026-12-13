/* The VNC viewer (cydproto VNC_*, CAPS vnc): a cast of a PC's or phone's desktop onto the screen, started from cp0.
 * Or started by the PC or phone (Accept casts: VNC's reverse connection, with an approve prompt on the board).
 * Lock order everywhere: cyd's mtx, then the fb lock, then vmtx, then txm. */
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "display.h"

void vnc_init(void);                                  /* cyd_init: the last source from NVS "cydvnc" */
int  vnc_start(const uint8_t *p, uint16_t len);       /* 0 or CYD_E_*; never blocks, never draws; creates the cast's task */
void vnc_stop(void);                                  /* why STOPPED; shutdown() wakes the task */
int  vnc_key(const uint8_t *p, uint16_t len);         /* a KeyEvent queued for the cast; NAK RANGE unless ON */
uint16_t vnc_state(uint8_t *out);                     /* VNC_STATE payload (at most 218 bytes) */
int  vnc_busy(void);                                  /* CONNECTING, ASKING or ON */
uint32_t vnc_shown_gen(void);                         /* the number of the cast that is ASKING or ON (each cast its own),
                                                       * else 0: cyd.c wakes a sleeping board for a new one */
void vnc_touch(uint8_t id, int down, int x, int y);   /* the cast's mouse (queued, never blocks); under cyd's mtx */
void vnc_tick(int awake);                             /* cyd_tick, outside cyd's mtx: the top-left hold stops; the
                                                       * listener follows VNC_LISTEN, awake and the Wi-Fi */
int  vnc_take(const uint16_t **src, int *sw, int *sh, display_pic *p);   /* under the fb lock: 1 and the changed 16-pixel
                                                                         * blocks of vnc_fb for display_put_from, or 0 */
void vnc_listen(int on);                              /* VNC_LISTEN: Accept casts on or off (off at boot) */
int  vnc_approve(const uint8_t *p, uint16_t len);     /* VNC_APPROVE: 0 or CYD_E_* (RANGE unless ASKING) */
int  vnc_allowed(const uint8_t *p, uint16_t len, const uint8_t **out);   /* VNC_ALLOWED: VNC_ALLOWED_R's length (*out), or
                                                                         * -CYD_E_*; under cyd's mtx */
int  vnc_listen_port(void);                           /* the port listened on, 0 when not (p4sim's "lport") */
uint16_t vnc_result_pack(uint8_t *a, const uint8_t ip[4], uint16_t port, const char *name, const char *host);   /* <= 134 */

/* the cast task's session, for vncdec.c (Task 4): the remote framebuffer, RGB565, vnc_fw x vnc_fh (the task writes it,
 * then marks what changed) */
extern uint16_t *vnc_fb;
extern int vnc_fw, vnc_fh;
extern int vnc_jpeg_off;                          /* a JPEG was refused this cast: the later ones aren't logged */
int  vnc_read(void *dst, size_t n);               /* exactly n bytes from the server, or -1 (failed LOST, unless a stop) */
int  vnc_fail(int why, const char *fmt, ...) __attribute__((format(printf, 2, 3)));   /* FAILED with that why and reason (a stop, or an earlier failure, wins); -1 */
void vnc_mark(int x, int y, int w, int h);        /* vnc_fb's rectangle changed: in the next vnc_take */
void vnc_jpeg_bad(void);                          /* a JPEG rect the decoder refused: JPEG off for the rest of the cast
                                                   * (SetEncodings again without it, then a full update) */
enum { VNC_RK_JPEG, VNC_RK_ZLIB, VNC_RK_RAW, VNC_RK_COPY, VNC_RK_FILL, VNC_RK_N };
extern unsigned vnc_rects[VNC_RK_N];             /* the task: rects by kind since the last stats line (vncdec.c counts Tight's) */
extern uint32_t vnc_blit_us;                      /* cyd.c's flush adds its time (atomic): the stats line's blit share */

/* vncdec.c: Tight and ZRLE rects (inside vnc_fb, checked by the caller) into vnc_fb; 0, or -1 after vnc_fail */
int  vnc_tight(int x, int y, int w, int h);
int  vnc_zrle(int x, int y, int w, int h);
void vncdec_reset(void);                          /* each connection: fresh zlib streams; at the end its buffer freed */

/* cyd.c, for vnc.c (never with the fb lock, vmtx or txm held) */
void cyd_cast_state(void);   /* VNC_STATE unasked on the active link */
void cyd_cast_ended(void);   /* takes mtx: display_view(0,0,0,bar_y) (black), draw_bar, draw_status, or the waiting screen */
void cyd_cast_dirty(void);   /* wakes the flush task */

/* wifi.c (p4sim fakes them) */
int  wifi_cyd_vnc_why(void);                    /* 0 joined, else CYD_VNC_W_WIFI_OFF / _WIFI_UNSET / _NOT_JOINED */
int  wifi_cyd_vnc_scan(int link, uint16_t ms);  /* 0 or CYD_E_RANGE */
int  wifi_cyd_peer(uint32_t ip, uint8_t mac[6]); /* an incoming peer (ip in network order): 0 and its MAC (ARP); 1 it is
                                                 * the gateway (a relay); -1 no ARP entry (not on this network) */
void wifi_cyd_fast(int on);                     /* the cast task: 1 Wi-Fi power save off (connecting or ON), 0 the mode before
                                                 * it back (every end); logged, skipped if the C6 refuses */
