/* The guard's switch registry (fwswitch.h). */
#include "fwswitch.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

const fw_switch_t *fw_switches[FW_MAX_SWITCHES];
int fw_n_switches;

void fw_put(fw_text_t *o, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int r = o->over ? -1 : vsnprintf(o->b + o->len, o->n - o->len, fmt, ap);
    va_end(ap);
    if (r < 0 || (size_t)r >= o->n - o->len) o->over = 1;
    else o->len += (size_t)r;
}

int fw_switch_find(const char *id)
{
    for (int i = 0; i < fw_n_switches; i++)
        if (!strcmp(fw_switches[i]->id, id)) return i;
    return -1;
}

/* "<id>=0|1" lines in fw_policy.extra (a policy loaded before it registered): taken out; the last one's value, -1 none */
static int take_extra(const char *id)
{
    int v = -1;
    size_t l = strlen(id);
    for (char *p = fw_policy.extra; *p;) {
        char *e = p + strcspn(p, "\n");
        e += *e == '\n';
        if (!strncmp(p, id, l) && p[l] == '=') {
            v = p[l + 1] == '1';
            if (p - fw_policy.extra < fw_policy.extra_pre) fw_policy.extra_pre -= (int)(e - p);
            memmove(p, e, strlen(e) + 1);
        } else
            p = e;
    }
    return v;
}

int fw_switch_register(const fw_switch_t *sw)
{
    static const char *const reserved[] = { "next", "rule", "status", "open", "close", "allow-ftp-tailscale", "confirm",
                                            "unban", "allow", "deny", "unallow", "safe", NULL };
    int rows = 0, at, v;
    /* the id is a policy key, a ctl word and part of nft set names */
    if (fw_n_switches >= FW_MAX_SWITCHES || !sw || !sw->id || !sw->id[0] || strlen(sw->id) > 24 ||
        strspn(sw->id, "abcdefghijklmnopqrstuvwxyz0123456789_") != strlen(sw->id) || fw_switch_find(sw->id) >= 0 ||
        sw->n_rows < 0 || (sw->n_rows && !sw->rows))
        return -1;
    for (int i = 0; reserved[i]; i++)
        if (!strcmp(sw->id, reserved[i])) return -1;
    for (int i = 0; i < fw_n_switches; i++) rows += fw_switches[i]->n_rows;
    for (int i = 0; i < sw->n_rows; i++)
        if (sw->rows[i].zone < 0 || sw->rows[i].zone >= FW_NZONES) return -1;
    if (fw_nrules_base + rows + sw->n_rows > FW_RULES_MAX) return -1;
    for (at = fw_n_switches; at > 0 && fw_switches[at - 1]->order > sw->order; at--) {   /* sorted by order */
        fw_switches[at] = fw_switches[at - 1];
        fw_policy.sw[at] = fw_policy.sw[at - 1];
    }
    fw_switches[at] = sw;
    fw_policy.sw[at] = (v = take_extra(sw->id)) >= 0 ? v : sw->def_on != 0;
    fw_n_switches++;
    fw_rules_build();
    return 0;
}

void fw_peer_sets(fw_text_t *o, const char *id)
{
    for (int v = 4; v <= 6; v += 2)
        fw_put(o, "\tset %s%d {\n\t\ttype ipv%d_addr\n\t\tsize 1024\n\t\tflags dynamic,timeout\n\t\ttimeout " FW_PEER_TTL "\n\t}\n",
               id, v, v);
}

void fw_peer_accept(fw_text_t *o, const char *id)
{
    fw_put(o, "\t\tip saddr @%s4 accept\n\t\tip6 saddr @%s6 accept\n", id, id);
}

void fw_peer_rows(fw_text_t *o, const char *id, const char *from, const char *ports)
{
    for (int d = 0; d < 2; d++)
        for (int v = 4; v <= 6; v += 2)
            fw_put(o, "\t\tudp %s %s meta nfproto ipv%d update @%s%d { %s saddr } accept\n", d ? "dport" : "sport",
                   d ? ports : from, v, id, v, v == 4 ? "ip" : "ip6");
}

void fw_peer_parse(const char *listing, const char *id, fw_nft_t *o)
{
    int s = fw_switch_find(id);
    char set[32];
    if (s < 0) return;
    for (int v = 4; v <= 6; v += 2) {
        snprintf(set, sizeof set, "%s%d", id, v);
        fw_parse_set(listing, set, o->peer[s], &o->n_peer[s], &o->peers[s]);
    }
}

void fw_peer_status(fw_text_t *o, const char *key, const char *id, const fw_nft_t *nft)
{
    int s = fw_switch_find(id), n = s < 0 ? 0 : nft->n_peer[s];
    fw_put(o, " %s=", key);
    for (int i = 0; i < n; i++) fw_put(o, "%s%s/%d", i ? "," : "", nft->peer[s][i].addr, nft->peer[s][i].secs);
    if (!n) fw_put(o, "-");
}
