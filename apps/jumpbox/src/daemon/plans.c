/* JumpBox network plans on top of LanProbe's netctl, and the nft ruleset text. */
#include "plans.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

/* same rule as LanProbe's undo validator: [A-Za-z0-9._-], 1-15, no leading '-' */
static int ifname_ok(const char *s)
{
    size_t n = s ? strlen(s) : 0;
    return n >= 1 && n <= 15 && s[0] != '-' && strspn(s, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
                                                          "0123456789._-") == n;
}

/* one argv word (SSID, PSK, path): netctl's charset, no space (it would split into extra arguments) */
static int word_ok(const char *s)
{
    size_t n = strlen(s);
    return n && s[0] != '-' && strspn(s, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._/:=-") == n;
}

static nc_step_t *next(nc_step_t *out, int *n, int max)
{
    if (*n >= max) return NULL;
    memset(&out[*n], 0, sizeof *out);
    return &out[(*n)++];
}

/* "a.b.c.d/p" -> first host "a.b.c.(d+1)/p" */
static int gateway(const char *subnet, char *out, size_t n)
{
    unsigned a, b, c, d;
    int p;
    char end;
    if (sscanf(subnet, "%u.%u.%u.%u/%d%c", &a, &b, &c, &d, &p, &end) != 5 || a > 255 || b > 255 || c > 255 ||
        d > 255 || p < 1 || p > 30)
        return -1;
    unsigned long ip = ((unsigned long)a << 24 | b << 16 | c << 8 | d) & (0xffffffffUL << (32 - p) & 0xffffffffUL);
    ip++;
    snprintf(out, n, "%lu.%lu.%lu.%lu/%d", ip >> 24, ip >> 16 & 255, ip >> 8 & 255, ip & 255, p);
    return 0;
}

int jb_plan_ap_on(const jb_settings_t *s, const char *wlan, int channel, nc_step_t *out, int max)
{
    int n = 0;
    char gw[24];
    nc_step_t *iw, *add, *up;
    if (!channel) channel = 6;   /* station not connected */
    /* shortcut: SSID limited to netctl's charset (no spaces, no !#...); widen netctl if users need them.
     * The PSK rule in settings matches word_ok (WPA2: 8-63). */
    size_t pl = strlen(s->psk);
    if (!ifname_ok(wlan) || channel < 1 || channel > 14 || !word_ok(s->ssid) || !word_ok(s->psk) || pl < 8 || pl > 63 ||
        gateway(s->subnet, gw, sizeof gw) ||
        !(iw = next(out, &n, max)) || !(add = next(out, &n, max)) || !(up = next(out, &n, max)))
        return -1;
    if (nc_cmd_set(&iw->do_, "iw dev %s interface add ap0 type __ap", wlan) ||
        nc_cmd_set(&iw->undo, "iw dev ap0 del") ||
        nc_cmd_set(&add->do_, "nmcli connection add type wifi ifname ap0 con-name jumpbox-ap save no mode ap ssid %s "
                              "wifi.band bg wifi.channel %d ipv4.method shared ipv4.addresses %s "
                              "wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp wifi-sec.pmf disable "
                              "wifi-sec.psk %s ipv6.method disabled wifi.powersave 2",   /* WPA2-AES only: with PMF on NM adds SAE (WPA3), without rsn it falls to WPA1; ESP32s skip both */
                   s->ssid, channel, gw, s->psk) ||
        nc_cmd_set(&add->undo, "nmcli connection delete jumpbox-ap") ||
        nc_cmd_set(&up->do_, "nmcli -w 20 connection up jumpbox-ap"))
        return -1;
    iw->undo_valid = add->undo_valid = 1;
    return n;
}

int jb_station_channel(const char *t)
{
    for (const char *p = t; (p = strstr(p, "channel ")); p++) {
        const char *q = p;   /* only "<indent>channel N" at the start of a line */
        while (q > t && (q[-1] == '\t' || q[-1] == ' ')) q--;
        int ch;
        if ((q == t || q[-1] == '\n') && sscanf(p + 8, "%d", &ch) == 1 && ch > 0) return ch;
    }
    return 0;
}

int jb_plan_uplink_on(const char *eth, nc_step_t *out, int max)
{
    int n = 0;
    nc_step_t *a, *b;
    /* no undo: eth0 was NM-managed before JumpBox and stays so */
    if (!ifname_ok(eth) || !(a = next(out, &n, max)) || !(b = next(out, &n, max)) ||
        nc_cmd_set(&a->do_, "nmcli device set %s managed yes", eth) ||
        nc_cmd_set(&b->do_, "nmcli -w 20 device connect %s", eth))
        return -1;
    return n;
}

int jb_plan_forward_on(nc_step_t *out, int max)
{
    int n = 0;
    nc_step_t *a = next(out, &n, max);
    if (!a || nc_cmd_set(&a->do_, "sysctl -w net.ipv4.ip_forward=1") ||
        nc_cmd_set(&a->undo, "sysctl -w net.ipv4.ip_forward=0"))
        return -1;
    a->undo_valid = 1;
    return n;
}

int jb_plan_arp_ignore_on(const char *dev, nc_step_t *out, int max)
{
    int n = 0;
    nc_step_t *a;
    /* no '.': sysctl reads it as '/', so "all..x" would reach conf/all */
    if (!ifname_ok(dev) || strchr(dev, '.') || !strcmp(dev, "all") || !strcmp(dev, "default") || !(a = next(out, &n, max)) ||
        nc_cmd_set(&a->do_, "sysctl -w net.ipv4.conf.%s.arp_ignore=1", dev) ||
        nc_cmd_set(&a->undo, "sysctl -e -w net.ipv4.conf.%s.arp_ignore=0", dev))   /* -e: eth0 is gone in USB device mode, and the setting with it */
        return -1;
    a->undo_valid = 1;
    return n;
}

int jb_plan_nft_apply(const char *rules_path, nc_step_t *out, int max)
{
    int n = 0;
    nc_step_t *a = next(out, &n, max);
    if (!a || !word_ok(rules_path) || nc_cmd_set(&a->do_, "nft -f %s", rules_path) || nc_cmd_set(&a->undo, "nft delete table inet jumpbox"))
        return -1;
    a->undo_valid = 1;
    return n;
}

typedef struct { char *b; size_t n, len; int over; } text_t;

static void put(text_t *o, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int r = o->over ? -1 : vsnprintf(o->b + o->len, o->n - o->len, fmt, ap);
    va_end(ap);
    if (r < 0 || (size_t)r >= o->n - o->len) o->over = 1;
    else o->len += (size_t)r;
}

/* `{ "v0", ..., "a", "b" }` from the VLAN devs plus up to two extras (NULL skipped), duplicates dropped */
static void put_set(text_t *o, const char *const *v, int n, const char *a, const char *b)
{
    const char *sep = "{ ";
    for (int k = 0; k < n + 2; k++) {
        const char *x = k < n ? v[k] : k == n ? a : b;
        int dup = !x;
        for (int j = 0; j < k && !dup; j++) {
            const char *y = j < n ? v[j] : a;
            dup = y && !strcmp(x, y);
        }
        if (!dup) { put(o, "%s\"%s\"", sep, x); sep = ", "; }
    }
    put(o, " }");
}

int jb_nft_ruleset(const jb_settings_t *s, const char *wired_dev, const char *station_dev, const char *const *up_devs, int n_up,
                   const char *const *vlan_devs, int n, char *buf, size_t bn)
{
    char gw[24];   /* subnet goes into the ruleset: digits, dots and a slash only, and must parse */
    const char *out[LAN_MAX_PROFILES + 4];   /* where ap0 may forward: the VLANs, then the uplinks */
    if (!ifname_ok(wired_dev) || !ifname_ok(station_dev) || n < 0 || n > LAN_MAX_PROFILES || n_up < 0 || n_up > 4 || !bn ||
        strspn(s->subnet, "0123456789./") != strlen(s->subnet) || gateway(s->subnet, gw, sizeof gw))
        return -1;
    for (int i = 0; i < n + n_up; i++)
        if (!ifname_ok(out[i] = i < n ? vlan_devs[i] : up_devs[i - n])) return -1;
    /* uplinks only with passthrough: without NAT, client packets must not leave unmasqueraded */
    int nu = s->internet_passthrough ? n_up : 0;
    text_t o = { buf, bn, 0, 0 };
    /* create-then-delete makes `nft -f` an atomic replace whether or not the table exists.
     * Base chains keep policy accept: a drop policy would also drop forwarding other tables allow (Tailscale). */
    put(&o, "table inet jumpbox\ndelete table inet jumpbox\ntable inet jumpbox {\n"
            "\tchain forward {\n\t\ttype filter hook forward priority 0; policy accept;\n"
            "\t\tct state established,related accept\n\t\tct state invalid drop\n\t\tiifname ");
    /* nothing new forwarded from VLANs, wired, station or any uplink (to ap0 or between them): not an open router.
     * Every bnep* too: the phone-bt tether whatever its number. jbweb-btd's NAP ports are bridged, so what
     * they forward arrives as pan0 and is not matched here. Tailscale enters on tailscale0; its replies are established. */
    put_set(&o, out, n + n_up, wired_dev, station_dev);
    put(&o, " ct state new drop\n\t\tiifname \"bnep*\" ct state new drop\n");
    for (int i = 0; i < n; i++) put(&o, "\t\tiifname \"ap0\" oifname \"%s\" accept\n", vlan_devs[i]);
    for (int i = 0; i < nu; i++) put(&o, "\t\tiifname \"ap0\" oifname \"%s\" accept\n", up_devs[i]);
    /* explicit: NM's shared mode forwards and NATs the hotspot on its own */
    if (n || nu) {
        put(&o, "\t\tiifname \"ap0\" oifname != ");
        put_set(&o, out, n + nu, NULL, NULL);
        put(&o, " drop\n");
    } else {
        put(&o, "\t\tiifname \"ap0\" drop\n");
    }
    put(&o, "\t}\n\tchain postrouting {\n\t\ttype nat hook postrouting priority 100; policy accept;\n");
    /* only hotspot clients are NATed */
    for (int i = 0; i < n; i++) put(&o, "\t\tip saddr %s oifname \"%s\" masquerade\n", s->subnet, vlan_devs[i]);
    for (int i = 0; i < nu; i++) put(&o, "\t\tip saddr %s oifname \"%s\" masquerade\n", s->subnet, up_devs[i]);
    /* no input chain: what reaches the device is the always-on guard's job (guard.c, table inet cp0_guard), so
     * the hotspot can never open (or close) a port the guard decides */
    put(&o, "\t}\n}\n");
    return o.over ? -1 : (int)o.len;
}

int jb_undo_line_ok(const char *line)
{
    static const char *const own[] = {
        "nmcli connection delete jumpbox-ap", "iw dev ap0 del", "nft delete table inet jumpbox",
        "sysctl -w net.ipv4.ip_forward=0",
    };
    static const char vlan[] = "nmcli connection delete jumpbox-v-";   /* nc_plan_profile with jbd's prefix */
    static const char arp[] = "sysctl -w net.ipv4.conf.", arp_end[] = ".arp_ignore=0";
    for (size_t i = 0; i < sizeof own / sizeof *own; i++)
        if (!strcmp(line, own[i])) return 1;
    char plain[96];   /* the plan's "sysctl -e -w" (since 0.8.5) checked as the older "sysctl -w" a state file may hold */
    if (!strncmp(line, "sysctl -e -w ", 13) && snprintf(plain, sizeof plain, "sysctl -w %s", line + 13) < (int)sizeof plain)
        line = plain;
    size_t l = strlen(line);
    if (!strncmp(line, arp, sizeof arp - 1) && l > sizeof arp + sizeof arp_end - 2 &&
        !strcmp(line + l - (sizeof arp_end - 1), arp_end)) {
        char dev[16];
        size_t dl = l - (sizeof arp - 1) - (sizeof arp_end - 1);
        if (dl >= sizeof dev) return 0;
        memcpy(dev, line + sizeof arp - 1, dl);
        dev[dl] = 0;
        return ifname_ok(dev) && !strchr(dev, '.') && strcmp(dev, "all") && strcmp(dev, "default");   /* as the plan */
    }
    if (strncmp(line, vlan, sizeof vlan - 1)) return 0;
    const char *name = line + sizeof vlan - 1;   /* a profile name: [A-Za-z0-9_-], 1-23 */
    size_t n = strlen(name);
    return n >= 1 && n < sizeof ((lan_profile_t *)0)->name &&
           strspn(name, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-") == n;
}
