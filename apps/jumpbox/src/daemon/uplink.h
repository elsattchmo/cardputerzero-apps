/* The uplink checker's pure parts: priorities from uplink_order, the switch decision, and what keeps the link in use.
 * jbd.c gathers the facts and acts; links.c writes the priorities into NetworkManager. */
#ifndef JB_UPLINK_H
#define JB_UPLINK_H

#include <stddef.h>
#include <time.h>

/* the kinds, in JB_UPLINK_IDS order (settings.h) */
enum { UL_ETH, UL_WIFI, UL_PHONE_HS, UL_PHONE_BT, UL_N };
extern const char *const ul_ids[UL_N];   /* "ethernet", "wifi", "phone-hotspot", "phone-bt" */
int ul_kind(const char *id);             /* UL_*, -1 unknown */

/* 40 for the first id in order, 30 the second, then 20, then 10; -1 when kind isn't in the list */
int uplink_priority(const char *order, int kind);

/* the route metric for kind, kept on the NetworkManager profiles so the default route agrees with the order. With
 * ethernet in the order: 100 + 10 x (its position - ethernet's), 70-130 around eth0's untouched NetworkManager default
 * of 100; without: 100 x (position + 2), never tying eth0's 100. 500 when kind isn't in the list */
int uplink_metric(const char *order, int kind);

enum { UL_STAY, UL_SWITCH };
typedef struct {
    const char *order;   /* uplink_order */
    int current;         /* UL_* in use, -1 none */
    unsigned in_range;   /* 1 << UL_* for each kind that could be used now */
    int idle, preempt, autofind;
    const char *busy;    /* what is in use when !idle (uplink_idle's what), for the reason */
} ul_state_t;
typedef struct { int action, target; char reason[64]; } ul_action_t;   /* target UL_*, -1 with UL_STAY */
/* UL_SWITCH only when autofind is on, a kind strictly higher in the order than the current one (any, with no current
 * uplink) is in range, and the link is idle or preempt is on: with no uplink too, a busy link stays (a Wi-Fi join
 * moves the hotspot's channel and drops its clients). The JumpBox hotspot is not a kind: never a target. */
ul_action_t uplink_decide(const ul_state_t *s);

/* what keeps the link in use: jumpboxd's own counts, and jbweb's busy signals (shell, screen, files, page) */
typedef struct { int ssh, usbip, clients; time_t until[4]; } ul_busy_t;
/* `busy <what> <secs>`: in use until now + secs (a shorter later signal never cuts an earlier one).
 * 0 ok, -1 what not shell|screen|files|page or secs not 1-120 */
int uplink_busy(ul_busy_t *b, const char *what, int secs, time_t now);
/* 1 idle; 0 in use, the first thing in use in what (ssh, usbip, clients, shell, screen, files, page; "" when idle) */
int uplink_idle(const ul_busy_t *b, time_t now, char *what, size_t n);

#endif
