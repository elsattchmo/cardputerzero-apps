/* The uplink checker's pure parts (uplink.h). */
#include "uplink.h"

#include <stdio.h>
#include <string.h>

const char *const ul_ids[UL_N] = {"ethernet", "wifi", "phone-hotspot", "phone-bt"};
static const char *const sig[4] = {"shell", "screen", "files", "page"};   /* jbweb's busy signals, ul_busy_t.until */

int ul_kind(const char *id)
{
    for (int k = 0; k < UL_N; k++)
        if (!strcmp(id, ul_ids[k])) return k;
    return -1;
}

int uplink_priority(const char *order, int kind)
{
    if (kind < 0 || kind >= UL_N) return -1;
    size_t l = strlen(ul_ids[kind]);
    int i = 0;
    for (const char *p = order; *p; i++) {
        size_t w = strcspn(p, ",");
        if (w == l && !strncmp(p, ul_ids[kind], l)) return i < 3 ? 40 - 10 * i : 10;
        p += w + (p[w] == ',');
    }
    return -1;
}

int uplink_metric(const char *order, int kind)
{
    int p = uplink_priority(order, kind), e = uplink_priority(order, UL_ETH);
    if (p < 0) return 100 * (UL_N + 1);
    /* 10 x (pos - pos_eth): priorities step by 10. No ethernet in the order: from 200, clear of eth0's NM 100 */
    return e < 0 ? 100 * ((40 - p) / 10 + 2) : 100 + (e - p);
}

ul_action_t uplink_decide(const ul_state_t *s)
{
    ul_action_t a = {UL_STAY, -1, ""};
    int best = -1, bp = -1, cp = s->current >= 0 ? uplink_priority(s->order, s->current) : -1;
    for (int k = 0; k < UL_N; k++) {
        int p = uplink_priority(s->order, k);
        if ((s->in_range & 1u << k) && p > bp) best = k, bp = p;
    }
    if (!s->autofind) snprintf(a.reason, sizeof a.reason, "auto-find off");
    else if (best < 0) snprintf(a.reason, sizeof a.reason, "nothing in range");
    else if (s->current >= 0 && bp <= cp) snprintf(a.reason, sizeof a.reason, "on the best in range");
    else if (!s->idle && !s->preempt)   /* no uplink too: a Wi-Fi join moves the hotspot's channel */
        snprintf(a.reason, sizeof a.reason, "stayed: %.24s in use", s->busy && s->busy[0] ? s->busy : "link");
    else {
        a.action = UL_SWITCH;
        a.target = best;
        snprintf(a.reason, sizeof a.reason, "%s", s->current < 0 ? "no uplink" : s->idle ? "idle" : "in use, preempt on");
    }
    return a;
}

int uplink_busy(ul_busy_t *b, const char *what, int secs, time_t now)
{
    for (int i = 0; i < 4; i++)
        if (!strcmp(what, sig[i])) {
            if (secs < 1 || secs > 120) return -1;
            if (now + secs > b->until[i]) b->until[i] = now + secs;
            return 0;
        }
    return -1;
}

int uplink_idle(const ul_busy_t *b, time_t now, char *what, size_t n)
{
    const char *w = b->ssh > 0 ? "ssh" : b->usbip ? "usbip" : b->clients > 0 ? "clients" : "";
    for (int i = 0; i < 4 && !w[0]; i++)
        if (now < b->until[i]) w = sig[i];
    snprintf(what, n, "%s", w);
    return !w[0];
}
