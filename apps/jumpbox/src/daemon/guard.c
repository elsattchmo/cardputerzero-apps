/* cp0's always-on firewall guard: the zone/port matrix, its nft table, and the `fw status` text. */
#include "guard.h"
#include "fwswitch.h"

#include <arpa/inet.h>
#include <fnmatch.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* zone -> interfaces. Anything not listed (USB NICs, usb0) is "other": it reaches the device on SSH only */
const fw_zone_t fw_zones[FW_NZONES] = {
    [FW_WIFI] = { "wifi", { "wlan0" } },                 /* the Wi-Fi uplink, usually the trusted side */
    [FW_ETH] = { "eth", { "eth0", "eth0.*" } },          /* the gear/OT side: the port and its VLANs */
    [FW_HOTSPOT] = { "hotspot", { "ap0" } },
    [FW_TAILSCALE] = { "tailscale", { "tailscale0" } },
    /* PAN clients: jbweb-btd's NAP bridge. Its bnep ports never reach input by their own name: a bridge port hands
     * what is for cp0 up as the bridge (iifname pan0) */
    [FW_BLUETOOTH] = { "bluetooth", { "pan0" } },
    /* cp0 as the phone's client: a bnep* at input is unbridged, so cp0's own PANU link to the phone (phone_bt); wlan0
     * only while fw_phone_wlan, else it stays Wi-Fi */
    [FW_PHONE] = { "phone", { "bnep*", "wlan0" } },
    [FW_OTHER] = { "other", { NULL } },
};

/* The allow matrix: everything else arriving new on these zones is dropped. keep 1: the management baseline (SSH on
 * every named zone, the web too where a phone or laptop sits: hotspot, Tailscale, Bluetooth), never removable.
 * Order = rule order within a zone; each zone's rows are followed by the switches' rows (fwswitch.h), in registry
 * order, when fw_rules is built */
static const fw_rule_t own_rows[] = {
    { FW_WIFI, "ssh", "tcp", "22", FW_LIMITED, 1 },
    { FW_WIFI, "mdns", "udp", "5353", FW_OPEN, 0 },
    { FW_WIFI, "tailscale-wg", "udp", NULL, FW_OPEN, 0 },   /* NULL: tailscaled's port (fw_ts_port) */
    { FW_ETH, "ssh", "tcp", "22", FW_LIMITED, 1 },
    { FW_ETH, "sftp", "tcp", "2222", FW_LIMITED, 0 },
    { FW_ETH, "ftp", "tcp", "21", FW_FTP, 0 },
    { FW_ETH, "ftp-data", "tcp", "50000-50009", FW_FTP, 0 },
    { FW_ETH, "tailscale-wg", "udp", NULL, FW_OPEN, 0 },
    { FW_HOTSPOT, "ssh", "tcp", "22", FW_LIMITED, 1 },
    { FW_HOTSPOT, "sftp", "tcp", "2222", FW_LIMITED, 0 },
    { FW_HOTSPOT, "jbweb", "tcp", "8780", FW_OPEN, 1 },
    { FW_HOTSPOT, "jbweb-tls", "tcp", "8443", FW_OPEN, 1 },
    { FW_HOTSPOT, "jbweb-http", "tcp", "80", FW_OPEN, 1 },   /* http://cp0.local, no port to type */
    { FW_HOTSPOT, "usbip", "tcp", "3240", FW_USBIP, 0 },
    { FW_HOTSPOT, "ftp", "tcp", "21", FW_FTP, 0 },
    { FW_HOTSPOT, "ftp-data", "tcp", "50000-50009", FW_FTP, 0 },
    { FW_HOTSPOT, "dhcp", "udp", "67", FW_OPEN, 0 },
    { FW_HOTSPOT, "dns", "udp", "53", FW_OPEN, 0 },
    { FW_HOTSPOT, "dns", "tcp", "53", FW_OPEN, 0 },
    { FW_HOTSPOT, "mdns", "udp", "5353", FW_OPEN, 0 },
    { FW_HOTSPOT, "tailscale-wg", "udp", NULL, FW_OPEN, 0 },
    { FW_TAILSCALE, "ssh", "tcp", "22", FW_LIMITED, 1 },
    { FW_TAILSCALE, "jbweb", "tcp", "8780", FW_OPEN, 1 },   /* besides `tailscale serve` on loopback */
    { FW_TAILSCALE, "jbweb-tls", "tcp", "8443", FW_OPEN, 1 },
    { FW_TAILSCALE, "sftp", "tcp", "2222", FW_LIMITED, 0 },
    { FW_TAILSCALE, "usbip", "tcp", "3240", FW_USBIP, 0 },
    { FW_TAILSCALE, "ftp", "tcp", "21", FW_FTP_TS, 0 },
    { FW_TAILSCALE, "ftp-data", "tcp", "50000-50009", FW_FTP_TS, 0 },
    { FW_BLUETOOTH, "ssh", "tcp", "22", FW_LIMITED, 1 },   /* paired + trusted phones and laptops: as the hotspot */
    { FW_BLUETOOTH, "sftp", "tcp", "2222", FW_LIMITED, 0 },
    { FW_BLUETOOTH, "jbweb", "tcp", "8780", FW_OPEN, 1 },
    { FW_BLUETOOTH, "jbweb-tls", "tcp", "8443", FW_OPEN, 1 },
    { FW_BLUETOOTH, "jbweb-http", "tcp", "80", FW_OPEN, 1 },
    { FW_BLUETOOTH, "usbip", "tcp", "3240", FW_USBIP, 0 },
    { FW_BLUETOOTH, "ftp", "tcp", "21", FW_FTP, 0 },
    { FW_BLUETOOTH, "ftp-data", "tcp", "50000-50009", FW_FTP, 0 },
    { FW_BLUETOOTH, "dhcp", "udp", "67", FW_OPEN, 0 },
    { FW_BLUETOOTH, "mdns", "udp", "5353", FW_OPEN, 0 },
    { FW_PHONE, "ssh", "tcp", "22", FW_LIMITED, 1 },   /* the phone (its hotspot or Bluetooth tethering): its web too */
    { FW_PHONE, "jbweb", "tcp", "8780", FW_OPEN, 1 },
    { FW_PHONE, "jbweb-tls", "tcp", "8443", FW_OPEN, 1 },
    { FW_PHONE, "jbweb-http", "tcp", "80", FW_OPEN, 1 },
    { FW_PHONE, "mdns", "udp", "5353", FW_OPEN, 0 },
    { FW_OTHER, "ssh", "tcp", "22", FW_LIMITED, 0 },
    { FW_OTHER, "tailscale-wg", "udp", NULL, FW_OPEN, 0 },
};
fw_rule_t fw_rules[FW_RULES_MAX];
int fw_nrules, fw_nrules_base = sizeof own_rows / sizeof *own_rows;

void fw_rules_build(void)
{
    int k = 0;
    for (int z = 0; z < FW_NZONES; z++) {
        for (int i = 0; i < fw_nrules_base; i++)
            if (own_rows[i].zone == z) fw_rules[k++] = own_rows[i];
        for (int s = 0; s < fw_n_switches; s++)
            for (int i = 0; i < fw_switches[s]->n_rows; i++)
                if (fw_switches[s]->rows[i].zone == z) {
                    fw_rules[k] = fw_switches[s]->rows[i];
                    fw_rules[k++].kind = FW_SWITCH + s;
                }
    }
    fw_nrules = k;
}

static const char *const set_of[] = { [FW_FTP] = "ftp", [FW_FTP_TS] = "ftp_ts", [FW_USBIP] = "usbip" };

fw_policy_t fw_policy = { .next_id = 1 };   /* the switches' defaults: set as they register */
int fw_phone_wlan;

/* zone z's k-th interface pattern now, NULL none: wlan0 is the phone zone's while fw_phone_wlan, else Wi-Fi's */
static const char *zone_if(int z, int k)
{
    const char *f = fw_zones[z].ifaces[k];
    return f && !strcmp(f, "wlan0") && (z == FW_PHONE) != (fw_phone_wlan != 0) ? NULL : f;
}

int fw_zone_find(const char *name)
{
    for (int z = 0; z < FW_NZONES; z++)
        if (!strcmp(fw_zones[z].name, name)) return z;
    return -1;
}

int fw_zone_of_iface(const char *ifname)
{
    if (!strcmp(ifname, "lo")) return -1;
    for (int z = 0; z < FW_NZONES; z++)
        for (int k = 0; k < 3; k++)
            if (zone_if(z, k) && !fnmatch(zone_if(z, k), ifname, 0)) return z;
    return FW_OTHER;
}

const char *fw_zone_label(int z)
{
    static const char *const l[FW_NZONES] = { "Wi-Fi", "Ethernet", "the hotspot", "Tailscale", "Bluetooth", "the phone", "another interface" };
    return z >= 0 && z < FW_NZONES ? l[z] : "?";
}

/* "22", "50000-50009" or "41641+51136" holds port */
static int port_in(const char *ports, int port)
{
    for (const char *p = ports; *p;) {
        int a = 0, b = -1;
        if (sscanf(p, "%d-%d", &a, &b) != 2) b = a;
        if (port >= a && port <= b) return 1;
        p += strcspn(p, "+");
        if (*p) p++;
    }
    return 0;
}

static int same_addr(const char *a, const char *b)
{
    unsigned char x[16], y[16];
    int fa = strchr(a, ':') ? AF_INET6 : AF_INET, fb = strchr(b, ':') ? AF_INET6 : AF_INET;
    return fa == fb && inet_pton(fa, a, x) == 1 && inet_pton(fb, b, y) == 1 && !memcmp(x, y, fa == AF_INET ? 4 : 16);
}

void fw_policy_default(fw_policy_t *p)
{
    memset(p, 0, sizeof *p);
    for (int i = 0; i < fw_n_switches; i++) p->sw[i] = fw_switches[i]->def_on != 0;
    p->next_id = 1;
}

/* a custom rule's ports ("161" or "lo-hi") overlap row r's */
static int overlaps(const fw_custom_t *c, const fw_rule_t *r)
{
    int a = 0, b = -1;
    if (sscanf(c->ports, "%d-%d", &a, &b) != 2) b = a;
    for (int p = a; p <= b; p++)
        if (port_in(fw_rule_ports(r), p)) return 1;
    return 0;
}

int fw_custom_add(fw_policy_t *p, int deny, const char *spec, char *why, size_t wn)
{
    char zone[16], proto[8], ports[16], src[64] = "-", extra[2];
    fw_custom_t c;
    unsigned char b[16];
    int lo = 0, hi = -1, k = sscanf(spec, "%15s %7s %15s %63s %1s", zone, proto, ports, src, extra);
    memset(&c, 0, sizeof c);
    c.deny = deny;
    if (k < 3 || k > 4) return snprintf(why, wn, "expected <zone> <tcp|udp> <port|lo-hi> [<address>]"), -1;
    if ((c.zone = fw_zone_find(zone)) < 0) return snprintf(why, wn, "unknown zone %s", zone), -1;
    if (strcmp(proto, "tcp") && strcmp(proto, "udp")) return snprintf(why, wn, "protocol must be tcp or udp"), -1;
    int got = strspn(ports, "0123456789-") == strlen(ports) ? sscanf(ports, "%d-%d", &lo, &hi) : 0;
    if (got == 1) hi = lo;
    if (got < 1 || lo < 1 || hi > 65535 || hi < lo || hi - lo > 1000)
        return snprintf(why, wn, "port must be 1-65535 or a range lo-hi (at most 1000 ports)"), -1;
    if (strcmp(src, "-") && ((inet_pton(AF_INET, src, b) != 1 && inet_pton(AF_INET6, src, b) != 1) || strlen(src) >= sizeof c.src))
        return snprintf(why, wn, "source must be one IPv4 or IPv6 address"), -1;
    strcpy(c.proto, proto);
    if (lo == hi) snprintf(c.ports, sizeof c.ports, "%d", lo);
    else snprintf(c.ports, sizeof c.ports, "%d-%d", lo, hi);
    if (strcmp(src, "-")) strcpy(c.src, src);
    if (deny)
        for (int i = 0; i < fw_nrules; i++)
            if (fw_rules[i].keep && fw_rules[i].zone == c.zone && !strcmp(fw_rules[i].proto, c.proto) && overlaps(&c, &fw_rules[i]))
                return snprintf(why, wn, "%s (%s %s) on %s is always reachable: it can't be blocked", fw_rules[i].svc,
                                fw_rules[i].proto, fw_rule_ports(&fw_rules[i]), fw_zone_label(c.zone)), -1;
    for (int i = 0; i < p->n; i++)
        if (p->c[i].deny == deny && p->c[i].zone == c.zone && !strcmp(p->c[i].proto, c.proto) &&
            !strcmp(p->c[i].ports, c.ports) && !strcmp(p->c[i].src, c.src))
            return snprintf(why, wn, "the same rule is already there (#%d)", p->c[i].id), -1;
    if (p->n >= FW_CUSTOM_MAX) return snprintf(why, wn, "at most %d custom rules", FW_CUSTOM_MAX), -1;
    c.id = p->next_id++;
    p->c[p->n++] = c;
    return c.id;
}

int fw_custom_del(fw_policy_t *p, int id)
{
    for (int i = 0; i < p->n; i++)
        if (p->c[i].id == id) {
            memmove(&p->c[i], &p->c[i + 1], (size_t)(p->n - i - 1) * sizeof p->c[0]);
            p->n--;
            return 0;
        }
    return -1;
}

int fw_policy_format(const fw_policy_t *p, char *out, size_t n)
{
    fw_text_t o = { out, n, 0, !n };
    /* switches this build lacks (an add-on not installed) where they stood, before or after this build's: a file
     * from a build with that add-on comes back unchanged */
    fw_put(&o, "%.*s", p->extra_pre, p->extra);
    for (int i = 0; i < fw_n_switches; i++) fw_put(&o, "%s=%d\n", fw_switches[i]->id, p->sw[i]);
    fw_put(&o, "%snext=%d\n", p->extra + p->extra_pre, p->next_id);
    for (int i = 0; i < p->n; i++) {
        const fw_custom_t *c = &p->c[i];
        fw_put(&o, "rule=%d %s %s %s %s %s\n", c->id, c->deny ? "deny" : "allow", fw_zones[c->zone].name, c->proto, c->ports,
               c->src[0] ? c->src : "-");
    }
    return o.over ? -1 : (int)o.len;
}

void fw_policy_parse(const char *text, fw_policy_t *p)
{
    char line[200], why[120];
    int next = 1, pre = -1;
    fw_policy_default(p);
    for (const char *t = text; t && *t;) {
        int id, v, sw = -1, k = 0;
        char kind[8], spec[160], key[32];
        size_t l = strcspn(t, "\n");
        snprintf(line, sizeof line, "%.*s", (int)(l < sizeof line ? l : sizeof line - 1), t);
        t += l;
        if (*t) t++;
        if (sscanf(line, "%31[a-z0-9_]=%n", key, &k) == 1 && k && (sw = fw_switch_find(key)) >= 0 &&
            sscanf(line + k, "%d", &v) == 1) {
            p->sw[sw] = v != 0;
            if (pre < 0) pre = (int)strlen(p->extra);   /* the extra lines so far stood before the switches */
        }
        else if (sscanf(line, "next=%d", &v) == 1 && v > 0) { if (v > next) next = v; }
        else if (sscanf(line, "rule=%d %7s %159[^\n]", &id, kind, spec) == 3 && id > 0 &&
                 (!strcmp(kind, "allow") || !strcmp(kind, "deny"))) {
            p->next_id = id;   /* the stored id */
            if (fw_custom_add(p, kind[0] == 'd', spec, why, sizeof why) < 0) continue;   /* a bad line: skipped */
            if (id >= next) next = id + 1;
        } else if (sw < 0 && k && strcmp(key, "next") && strcmp(key, "rule") && (!strcmp(line + k, "0") || !strcmp(line + k, "1")) &&
                   strlen(p->extra) + strlen(line) + 2 <= sizeof p->extra)   /* another build's switch: kept */
            snprintf(p->extra + strlen(p->extra), sizeof p->extra - strlen(p->extra), "%s\n", line);
    }
    p->next_id = next;
    p->extra_pre = pre < 0 ? (int)strlen(p->extra) : pre;   /* no switch of this build in it: before them */
}

void fw_load_policy(const char *path)
{
    char text[4096];
    FILE *f = fopen(path, "r");
    size_t l = f ? fread(text, 1, sizeof text - 1, f) : 0;
    if (f) fclose(f);
    text[l] = 0;
    fw_policy_parse(text, &fw_policy);
}

int fw_admits(const fw_policy_t *p, const fw_session_t *s)
{
    for (int i = 0; i < fw_nrules; i++) {
        const fw_rule_t *r = &fw_rules[i];
        if (r->keep && r->zone == s->zone && !strcmp(r->proto, s->proto) && port_in(fw_rule_ports(r), s->port)) return 1;
    }
    for (int i = 0; i < p->n; i++) {   /* custom denies come before the matrix */
        const fw_custom_t *c = &p->c[i];
        if (c->deny && c->zone == s->zone && !strcmp(c->proto, s->proto) && port_in(c->ports, s->port) &&
            (!c->src[0] || same_addr(c->src, s->src)))
            return 0;
    }
    for (int i = 0; i < fw_nrules; i++) {
        const fw_rule_t *r = &fw_rules[i];
        if (r->zone != s->zone || strcmp(r->proto, s->proto) || !port_in(fw_rule_ports(r), s->port)) continue;
        if (r->kind == FW_OPEN || r->kind == FW_LIMITED || (r->kind >= FW_SWITCH && p->sw[r->kind - FW_SWITCH])) return 1;
    }
    for (int i = 0; i < p->n; i++) {
        const fw_custom_t *c = &p->c[i];
        if (!c->deny && c->zone == s->zone && !strcmp(c->proto, s->proto) && port_in(c->ports, s->port) &&
            (!c->src[0] || same_addr(c->src, s->src)))
            return 1;
    }
    return 0;
}

/* /proc/net/tcp's "0100007F" (32-bit words, each in host order) -> text; a v4-mapped v6 one as plain IPv4 */
static int proc_addr(const char *hex, int v6, char *out, size_t n)
{
    static const unsigned char mapped[12] = { 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xff, 0xff };
    unsigned char b[16];
    int words = v6 ? 4 : 1;
    if (strspn(hex, "0123456789ABCDEFabcdef") != (size_t)words * 8 || strlen(hex) != (size_t)words * 8) return -1;
    for (int w = 0; w < words; w++) {
        unsigned v;
        char h[9];
        memcpy(h, hex + w * 8, 8);
        h[8] = 0;
        if (sscanf(h, "%8x", &v) != 1) return -1;
        memcpy(b + w * 4, &v, 4);
    }
    if (v6 && !memcmp(b, mapped, 12)) return inet_ntop(AF_INET, b + 12, out, (socklen_t)n) ? 0 : -1;
    return inet_ntop(v6 ? AF_INET6 : AF_INET, b, out, (socklen_t)n) ? 0 : -1;
}

int fw_ssh_sessions(const char *proc, char (*ifname)[16], char (*addr)[46], int nif, fw_session_t *out, int max)
{
    int k = 0;
    for (const char *t = proc; t && *t && k < max;) {
        char la[40], ra[40], loc[46], rem[46];
        unsigned lp, rp, st;
        int ok = sscanf(t, " %*d: %39[0-9A-Fa-f]:%x %39[0-9A-Fa-f]:%x %x", la, &lp, ra, &rp, &st) == 5 && st == 1 && lp == 22;
        t += strcspn(t, "\n");
        if (*t) t++;
        if (!ok) continue;
        int v6 = strlen(la) == 32, z = -1;
        if (proc_addr(la, v6, loc, sizeof loc) || proc_addr(ra, v6, rem, sizeof rem)) continue;
        for (int i = 0; i < nif && z < 0; i++)
            if (same_addr(addr[i], loc)) z = fw_zone_of_iface(ifname[i]);
        if (z < 0) continue;   /* loopback, or an address no interface has */
        memset(&out[k], 0, sizeof out[k]);
        out[k].zone = z;
        out[k].port = 22;
        strcpy(out[k].proto, "tcp");
        snprintf(out[k++].src, sizeof out[0].src, "%s", rem);
    }
    return k;
}

int fw_safe_cmd(int secs, char *out, size_t n)
{
    if (secs < 1) return -1;
    int r = snprintf(out, n, "flush set " FW_TABLE " safe; add element " FW_TABLE " safe { 22 timeout %ds, 8780 timeout %ds, "
                     "8443 timeout %ds }", secs, secs, secs);
    return r < 0 || (size_t)r >= n ? -1 : r;
}

int fw_ts_ports[FW_TS_MAX] = { 41641 }, fw_ts_n = 1;

const char *fw_rule_ports(const fw_rule_t *r)
{
    static char b[FW_TS_MAX * 6 + 1];
    if (r->ports) return r->ports;
    b[0] = 0;
    for (int i = 0; i < fw_ts_n; i++) snprintf(b + strlen(b), sizeof b - strlen(b), "%s%d", i ? "+" : "", fw_ts_ports[i]);
    return b;
}

void fw_load_ts_port(const char *path)
{
    char line[200];
    FILE *f = fopen(path, "r");
    fw_ts_ports[0] = 41641;
    fw_ts_n = 1;
    while (f && fgets(line, sizeof line, f)) {
        int p;
        /* PORT="41641" (quotes optional); 0 = tailscaled picks one: nothing fixed to open, the default stays */
        if ((sscanf(line, "PORT=\"%d\"", &p) == 1 || sscanf(line, "PORT=%d", &p) == 1) && p > 0 && p < 65536)
            fw_ts_ports[0] = p;
    }
    if (f) fclose(f);
}

/* an endpoint on a private or link-local address is one of cp0's own: its port is the one tailscaled listens on (a
 * public one from STUN carries the NAT's mapped port instead). shortcut: a box with a public address on the LAN
 * keeps the fallback; pass cp0's own addresses in if that turns up */
static int local_ep(const char *host)
{
    unsigned char b[16];
    if (inet_pton(AF_INET, host, b) == 1)
        return b[0] == 10 || (b[0] == 172 && (b[1] & 0xf0) == 16) || (b[0] == 192 && b[1] == 168) || (b[0] == 169 && b[1] == 254);
    return inet_pton(AF_INET6, host, b) == 1 && ((b[0] == 0xfe && (b[1] & 0xc0) == 0x80) || (b[0] & 0xfe) == 0xfc);
}

int fw_ts_from_status(const char *json)
{
    const char *p = json ? strstr(json, "\"Self\"") : NULL, *peer = p ? strstr(p, "\"Peer\"") : NULL;
    int ports[FW_TS_MAX], n = 0;
    if (!p || !(p = strstr(p, "\"Addrs\"")) || (peer && p > peer)) return 0;   /* Self without Addrs: never a peer's */
    p += 7 + strspn(p + 7, " \t\n:");   /* the list itself: "Addrs": null must not run on into a peer's */
    if (*p++ != '[') return 0;
    while (n < FW_TS_MAX) {
        p += strspn(p, " \t\n,");
        const char *q = *p == '"' ? strchr(p + 1, '"') : NULL;   /* a string, else the list's end (or junk) */
        char ep[64], *c;
        if (!q || q - p >= (long)sizeof ep) break;
        snprintf(ep, sizeof ep, "%.*s", (int)(q - p - 1), p + 1);   /* "10.77.0.1:41641" or "[fe80::1]:41641" */
        p = q + 1;
        if (!(c = strrchr(ep, ':')) || !c[1] || strspn(c + 1, "0123456789") != strlen(c + 1)) continue;
        *c = 0;
        int port = atoi(c + 1), seen = 0;
        char *h = ep;
        if (h[0] == '[' && c[-1] == ']') { h++; c[-1] = 0; }
        if (port < 1 || port > 65535 || !local_ep(h)) continue;
        for (int i = 0; i < n; i++) seen |= ports[i] == port;
        if (!seen) ports[n++] = port;
    }
    if (n) {
        memcpy(fw_ts_ports, ports, sizeof ports[0] * (size_t)n);
        fw_ts_n = n;
    }
    return n;
}

/* "41641+51136" -> "{ 41641, 51136 }" (an nft anonymous set); one port or a range stays as it is */
static void nft_ports(const char *in, char *out, size_t n)
{
    size_t l = 0;
    if (!strchr(in, '+')) { snprintf(out, n, "%s", in); return; }
    l = (size_t)snprintf(out, n, "{ ");
    for (; *in && l + 4 < n; in++) {
        if (*in == '+') { out[l++] = ','; out[l++] = ' '; }
        else out[l++] = *in;
    }
    snprintf(out + l, n - l, " }");
}

/* one matrix row as its rule(s) in zone chain zn */
static void put_rule(fw_text_t *o, const fw_rule_t *r)
{
    char ports[64];
    const char *zn = fw_zones[r->zone].name;
    nft_ports(fw_rule_ports(r), ports, sizeof ports);
    if (r->kind >= FW_SWITCH) {
        const fw_switch_t *sw = fw_switches[r->kind - FW_SWITCH];
        if (!fw_policy.sw[r->kind - FW_SWITCH]) return;
        if (sw->row_rule) sw->row_rule(o, r, ports);
        else fw_put(o, "\t\t%s dport %s accept\n", r->proto, ports);
        return;
    }
    if (r->kind == FW_LIMITED)
        for (int v = 4; v <= 6; v += 2)
            fw_put(o, "\t\t%s dport %s update @ssh%d { %s saddr limit rate over 6/minute burst 6 packets } "
                   "add @banned%d { %s saddr } log prefix \"cp0fw ban %s \" level info counter name drop_%s drop\n",
                r->proto, ports, v, v == 4 ? "ip" : "ip6", v, v == 4 ? "ip" : "ip6", zn, zn);
    if (r->kind == FW_OPEN || r->kind == FW_LIMITED)
        fw_put(o, "\t\t%s dport %s accept\n", r->proto, ports);
    else   /* the matrix's ports AND the set: a stray element can never open anything else */
        fw_put(o, "\t\t%s dport %s %s dport @%s accept\n", r->proto, ports, r->proto, set_of[r->kind]);
}

static void put_custom(fw_text_t *o, const fw_custom_t *c, const char *zn)
{
    char from[64] = "";
    if (c->src[0]) snprintf(from, sizeof from, "%s saddr %s ", strchr(c->src, ':') ? "ip6" : "ip", c->src);
    if (c->deny) fw_put(o, "\t\t%s%s dport %s counter name drop_%s drop\n", from, c->proto, c->ports, zn);
    else fw_put(o, "\t\t%s%s dport %s accept\n", from, c->proto, c->ports);
}

int fw_guard_ruleset(char *buf, size_t n)
{
    fw_text_t o = { buf, n, 0, 0 };
    if (!n) return -1;
    /* create-then-delete: `nft -f` replaces the table atomically, loaded or not */
    fw_put(&o, "table " FW_TABLE "\ndelete table " FW_TABLE "\ntable " FW_TABLE " {\n");
    for (int z = 0; z < FW_NZONES; z++) fw_put(&o, "\tcounter drop_%s {\n\t}\n", fw_zones[z].name);
    /* ssh4/6: per-source new-connection rate on 22/2222 (6 a minute after a burst of 6: an editor's Remote-SSH or
     * scp opens several at once); over it, the source is banned for 15 min on every port */
    for (int v = 4; v <= 6; v += 2) {
        fw_put(&o, "\tset banned%d {\n\t\ttype ipv%d_addr\n\t\tsize 4096\n\t\tflags dynamic,timeout\n\t\ttimeout 15m\n\t}\n", v, v);
        fw_put(&o, "\tset ssh%d {\n\t\ttype ipv%d_addr\n\t\tsize 4096\n\t\tflags dynamic,timeout\n\t\ttimeout 1m\n\t}\n", v, v);
    }
    for (int s = 0; s < fw_n_switches; s++)
        if (fw_switches[s]->nft_sets) fw_switches[s]->nft_sets(&o);
    /* the timed openings: elements carry their own timeout, so nothing stays open if jumpboxd dies */
    for (int k = FW_FTP; k <= FW_USBIP; k++)
        fw_put(&o, "\tset %s {\n\t\ttype inet_service\n\t\tflags timeout\n\t}\n", set_of[k]);
    fw_put(&o, "\tset safe {\n\t\ttype inet_service\n\t\tflags timeout\n\t}\n");
    /* every zone: ICMP essentials (ping rate-limited), DHCP and DHCPv6 client replies */
    fw_put(&o, "\tchain base {\n"
            "\t\ticmp type echo-request limit rate 5/second burst 10 packets accept\n"
            "\t\ticmp type { destination-unreachable, time-exceeded, parameter-problem } accept\n"
            "\t\ticmpv6 type echo-request limit rate 5/second burst 10 packets accept\n"
            "\t\ticmpv6 type { destination-unreachable, packet-too-big, time-exceeded, parameter-problem, "
            "nd-router-advert, nd-neighbor-solicit, nd-neighbor-advert, mld-listener-query } accept\n"
            "\t\tudp sport 67 udp dport 68 accept\n"
            "\t\tip6 saddr fe80::/10 udp sport 547 udp dport 546 accept\n"
            "\t}\n");
    /* the management baseline, a chain per zone that has one, jumped to before any custom rule */
    for (int z = 0; z < FW_NZONES; z++) {
        int any = 0;
        for (int i = 0; i < fw_nrules; i++) any |= fw_rules[i].zone == z && fw_rules[i].keep;
        if (!any) continue;
        fw_put(&o, "\tchain keep_%s {\n", fw_zones[z].name);
        for (int i = 0; i < fw_nrules; i++)
            if (fw_rules[i].zone == z && fw_rules[i].keep) put_rule(&o, &fw_rules[i]);
        fw_put(&o, "\t}\n");
    }
    for (int z = 0; z < FW_NZONES; z++) {
        const char *zn = fw_zones[z].name;
        int keep = 0, on[FW_MAX_SWITCHES] = {0};   /* on[s]: switch s is on and has a row in this zone */
        for (int i = 0; i < fw_nrules; i++) {
            keep |= fw_rules[i].zone == z && fw_rules[i].keep;
            if (fw_rules[i].zone == z && fw_rules[i].kind >= FW_SWITCH)
                on[fw_rules[i].kind - FW_SWITCH] = fw_policy.sw[fw_rules[i].kind - FW_SWITCH];
        }
        fw_put(&o, "\tchain z_%s {\n", zn);
        fw_put(&o, "\t\tip saddr @banned4 counter name drop_%s drop\n\t\tip6 saddr @banned6 counter name drop_%s drop\n"
                "\t\tjump base\n", zn, zn);
        if (keep) fw_put(&o, "\t\tjump keep_%s\n", zn);
        fw_put(&o, "\t\ttcp dport { 22, 8780, 8443 } tcp dport @safe accept\n");   /* safe mode (the Cardputer's screen) */
        for (int i = 0; i < fw_policy.n; i++)
            if (fw_policy.c[i].zone == z && fw_policy.c[i].deny) put_custom(&o, &fw_policy.c[i], zn);
        for (int i = 0; i < fw_nrules; i++)
            if (fw_rules[i].zone == z && !fw_rules[i].keep) put_rule(&o, &fw_rules[i]);
        for (int i = 0; i < fw_policy.n; i++)
            if (fw_policy.c[i].zone == z && !fw_policy.c[i].deny) put_custom(&o, &fw_policy.c[i], zn);
        /* after the matrix: a peer's SSH still meets the rate limit above. Before the silent drops: its broadcasts too */
        for (int s = 0; s < fw_n_switches; s++)
            if (on[s] && fw_switches[s]->zone_rules) fw_switches[s]->zone_rules(&o, z);
        /* broadcast/multicast chatter (NetBIOS, SSDP, the router's IGMP queries...) is dropped silently: counters and
         * the log show only unicast attempts at the device. By address too: a Wi-Fi AP that turns multicast into
         * unicast frames (IGMP to 224.0.0.1 every 20 s) delivers it as pkttype host */
        fw_put(&o, "\t\tmeta pkttype != host drop\n"
                "\t\tmeta l4proto igmp drop\n"
                "\t\tip daddr { 224.0.0.0/4, 255.255.255.255 } drop\n"
                "\t\tip6 daddr ff00::/8 drop\n"
                "\t\tlimit rate 10/minute burst 5 packets log prefix \"cp0fw drop %s \" level info\n"
                "\t\tcounter name drop_%s drop\n\t}\n", zn, zn);
    }
    fw_put(&o, "\tchain input {\n\t\ttype filter hook input priority filter; policy accept;\n"
            "\t\tiif \"lo\" accept\n\t\tct state established,related accept\n\t\tct state invalid drop\n");
    for (int z = 0; z < FW_NZONES; z++)
        for (int k = 0; k < 3; k++)
            if (zone_if(z, k)) fw_put(&o, "\t\tiifname \"%s\" jump z_%s\n", zone_if(z, k), fw_zones[z].name);
    fw_put(&o, "\t\tjump z_other\n\t}\n}\n");
    return o.over ? -1 : (int)o.len;
}

int fw_open_cmd(const char *set, int secs, char *out, size_t n)
{
    int kind = -1;
    unsigned seen[65536 / 32] = {0};
    for (int k = FW_FTP; k <= FW_USBIP; k++)
        if (!strcmp(set, set_of[k])) kind = k;
    if (kind < 0 || secs < 1 || !n) return -1;
    fw_text_t o = { out, n, 0, 0 };
    const char *sep = "{ ";
    /* flush first: `add` leaves an existing element's timeout alone, so a new window would not extend it */
    fw_put(&o, "flush set " FW_TABLE " %s; add element " FW_TABLE " %s ", set, set);
    for (int i = 0; i < fw_nrules; i++) {
        if (fw_rules[i].kind != kind) continue;
        int a = 0, b = -1;
        if (sscanf(fw_rule_ports(&fw_rules[i]), "%d-%d", &a, &b) != 2) b = a;
        for (int p = a; p <= b && p > 0 && p < 65536; p++) {
            if (seen[p / 32] & 1u << (p % 32)) continue;   /* the same port in several zones: one element */
            seen[p / 32] |= 1u << (p % 32);
            fw_put(&o, "%s%d timeout %ds", sep, p, secs);
            sep = ", ";
        }
    }
    fw_put(&o, " }");
    return o.over ? -1 : (int)o.len;
}

/* ---- status ---- */

int fw_duration(const char *s)
{
    long long ms = 0;
    if (!*s) return -1;
    while (*s) {
        char *e;
        long long v = strtoll(s, &e, 10);
        if (e == s || v < 0) return -1;
        if (!strncmp(e, "ms", 2)) { ms += v; e += 2; }
        else if (*e == 'd') { ms += v * 86400000; e++; }
        else if (*e == 'h') { ms += v * 3600000; e++; }
        else if (*e == 'm') { ms += v * 60000; e++; }
        else if (*e == 's') { ms += v * 1000; e++; }
        else return -1;
        s = e;
    }
    return (int)(ms / 1000);
}

void fw_parse_set(const char *listing, const char *set, fw_ban_t *ban, int *shown, int *all)
{
    char head[32];
    snprintf(head, sizeof head, "set %s {", set);
    const char *p = strstr(listing, head), *end;
    if (!p || !(end = strstr(p, "\n\t}"))) return;
    if (!(p = strstr(p, "elements = {")) || p > end) return;
    p += 12;
    while (p < end && *p != '}') {
        p += strspn(p, " \t\n,");
        size_t l = strcspn(p, ",}");   /* one element: "<addr> [timeout 15m] [expires 14m2s]" */
        if (!l) break;
        char el[160], addr[46];
        snprintf(el, sizeof el, "%.*s", (int)(l < sizeof el ? l : sizeof el - 1), p);
        p += l;
        if (sscanf(el, "%45s", addr) != 1) continue;
        const char *ex = strstr(el, "expires ");
        char d[32] = "";
        if (ex) sscanf(ex + 8, "%31[0-9dhms]", d);
        (*all)++;
        if (*shown < FW_SHOW) {
            snprintf(ban[*shown].addr, sizeof ban[0].addr, "%s", addr);
            ban[(*shown)++].secs = d[0] ? fw_duration(d) : -1;
        }
    }
}

int fw_nft_parse(const char *listing, fw_nft_t *o)
{
    memset(o, 0, sizeof *o);
    if (!listing || !strstr(listing, "table " FW_TABLE " {")) return -1;
    o->ok = 1;
    for (int z = 0; z < FW_NZONES; z++) {
        char head[48];
        snprintf(head, sizeof head, "counter drop_%s {", fw_zones[z].name);
        const char *p = strstr(listing, head);
        if (p && (p = strstr(p, "packets "))) o->drops[z] = strtoll(p + 8, NULL, 10);
    }
    fw_parse_set(listing, "banned4", o->ban, &o->n_ban, &o->bans);
    fw_parse_set(listing, "banned6", o->ban, &o->n_ban, &o->bans);
    for (int s = 0; s < fw_n_switches; s++)
        if (fw_switches[s]->nft_parse) fw_switches[s]->nft_parse(listing, o);
    return 0;
}

/* "KEY":"value" of a flat journald JSON object, unescaped (\uXXXX becomes '?'). 0 absent or not a string */
static int json_str(const char *json, const char *key, char *out, size_t n)
{
    char k[40];
    snprintf(k, sizeof k, "\"%s\":\"", key);
    const char *p = json;
    while ((p = strstr(p, k)) && p > json && p[-1] != '{' && p[-1] != ',' && p[-1] != ' ') p++;
    if (!p) return 0;
    size_t l = 0;
    for (p += strlen(k); *p && *p != '"'; p++) {
        char c = *p;
        if (c == '\\') {
            c = *++p;
            if (!c) return 0;
            if (c == 'u') { c = '?'; for (int i = 0; i < 4 && p[1]; i++) p++; }
            else if (c == 'n' || c == 't' || c == 'r') c = ' ';
        }
        if (l + 1 < n) out[l++] = c;
    }
    out[l] = 0;
    return *p == '"';
}

static int addr_ok(const char *a)
{
    unsigned char b[16];
    return inet_pton(AF_INET, a, b) == 1 || inet_pton(AF_INET6, a, b) == 1;
}

static int ssh_failure(fw_log_t *l, const char *msg, const char *unit, double now)
{
    if (strncmp(msg, "Failed ", 7) && strncmp(msg, "Invalid user ", 13)) return 0;
    /* the last " from <addr> port ": the user name before it is the client's and may hold anything */
    const char *p = NULL;
    for (const char *q = msg; (q = strstr(q, " from ")); q++) p = q;
    char addr[46];
    int port;
    if (!p || sscanf(p + 6, "%45[0-9A-Fa-f.:] port %d", addr, &port) != 2 || !addr_ok(addr)) return 0;
    port = !strcmp(unit, "cp0-sftp.service") ? 2222 : 22;
    int i = 0, old = 0;
    while (i < l->n_fail && strcmp(l->fail[i].addr, addr)) i++;
    if (i == l->n_fail) {
        if (l->n_fail < FW_FAILS) l->n_fail++;
        else {
            for (int k = 1; k < FW_FAILS; k++)
                if (l->fail[k].last < l->fail[old].last) old = k;
            i = old;
        }
        memset(&l->fail[i], 0, sizeof l->fail[i]);
        snprintf(l->fail[i].addr, sizeof l->fail[i].addr, "%s", addr);
    }
    fw_fail_t *f = &l->fail[i];
    if (f->count && now - f->last > FW_FAIL_WINDOW) f->count = 0;
    if (!f->count) f->first = now;
    f->count++;
    f->last = now;
    f->port = port;
    return 1;
}

static void field(const char *msg, const char *key, char *out, size_t n)
{
    const char *p = strstr(msg, key);
    out[0] = 0;
    if (p) snprintf(out, n, "%.*s", (int)strcspn(p + strlen(key), " "), p + strlen(key));
}

static int guard_event(fw_log_t *l, const char *msg, double now)
{
    fw_event_t e = { .at = now };
    char port[8];
    if (sscanf(msg, "cp0fw %5[a-z] %11[a-z] ", e.kind, e.zone) != 2) return 0;
    field(msg, " SRC=", e.src, sizeof e.src);
    field(msg, " PROTO=", e.proto, sizeof e.proto);
    field(msg, " DPT=", port, sizeof port);
    if (!addr_ok(e.src) || strspn(e.proto, "ABCDEFGHIJKLMNOPQRSTUVWXYZv0123456789") != strlen(e.proto)) return 0;
    for (char *c = e.proto; *c; c++)
        if (*c >= 'A' && *c <= 'Z') *c += 32;
    e.dport = atoi(port);
    if (!strcmp(e.kind, "drop")) {   /* grouped: what is being blocked, from where */
        int i = 0, old = 0;
        while (i < l->n_blk && (strcmp(l->blk[i].zone, e.zone) || strcmp(l->blk[i].proto, e.proto) ||
                                strcmp(l->blk[i].src, e.src) || l->blk[i].dport != e.dport))
            i++;
        if (i == l->n_blk) {
            if (l->n_blk < FW_BLOCKS) l->n_blk++;
            else {
                for (int k = 1; k < FW_BLOCKS; k++)
                    if (l->blk[k].last < l->blk[old].last) old = k;
                i = old;
            }
            fw_block_t *b = &l->blk[i];
            memset(b, 0, sizeof *b);
            snprintf(b->zone, sizeof b->zone, "%s", e.zone);
            snprintf(b->proto, sizeof b->proto, "%s", e.proto);
            snprintf(b->src, sizeof b->src, "%s", e.src);
            b->dport = e.dport;
            b->first = now;
        }
        l->blk[i].count++;
        l->blk[i].last = now;
    }
    memmove(&l->ev[1], &l->ev[0], (FW_EVENTS - 1) * sizeof l->ev[0]);
    l->ev[0] = e;
    if (l->n_ev < FW_EVENTS) l->n_ev++;
    return 1;
}

int fw_log_line(fw_log_t *l, const char *json, double now)
{
    char msg[600], unit[64] = "", tr[16] = "";
    if (!json_str(json, "MESSAGE", msg, sizeof msg)) return 0;
    json_str(json, "_SYSTEMD_UNIT", unit, sizeof unit);
    json_str(json, "_TRANSPORT", tr, sizeof tr);
    if (!strcmp(tr, "kernel")) return !strncmp(msg, "cp0fw ", 6) && guard_event(l, msg, now);
    return ssh_failure(l, msg, unit, now);
}

/* " <id>=0|1" and its tail, for the switches whose status_mid is mid */
static void status_switches(fw_text_t *o, const fw_nft_t *nft, int mid)
{
    for (int s = 0; s < fw_n_switches; s++)
        if (!fw_switches[s]->status_mid == !mid) {
            fw_put(o, " %s=%d", fw_switches[s]->id, fw_policy.sw[s]);
            if (fw_switches[s]->status_tail) fw_switches[s]->status_tail(o, nft);
        }
}

int fw_status_format(const fw_state_t *s, const fw_nft_t *nft, const fw_log_t *log, double now, char *out, size_t n)
{
    fw_text_t o = { out, n, 0, 0 };
    if (!n) return -1;
    fw_put(&o, "OK guard=%d armed=%d reverted=%d ftp=%d ftp_tailscale=%d usbip=%d zones=", s->loaded && nft->ok, s->armed,
        s->reverted, s->ftp_left, s->ftp_ts, s->usbip);
    for (int z = 0; z < FW_NZONES; z++) {
        fw_put(&o, "%s%s/", z ? "," : "", fw_zones[z].name);
        int any = 0;
        for (int k = 0; k < 3; k++)
            if (zone_if(z, k)) fw_put(&o, "%s%s", any++ ? "+" : "", zone_if(z, k));
        if (!any) fw_put(&o, z == FW_OTHER ? "*" : "-");   /* -: none now (Wi-Fi while wlan0 is the phone's) */
    }
    fw_put(&o, " rules=");
    for (int i = 0; i < fw_nrules; i++) {
        const fw_rule_t *r = &fw_rules[i];
        int open = r->kind == FW_FTP ? s->ftp_left > 0 : r->kind == FW_FTP_TS ? s->ftp_ts && s->ftp_left > 0
                 : r->kind == FW_USBIP ? s->usbip : 1;
        if (r->kind >= FW_SWITCH) open = fw_policy.sw[r->kind - FW_SWITCH];
        const char *st = r->kind == FW_LIMITED ? "limited" : !open ? "closed"
                       : r->kind == FW_FTP || r->kind == FW_FTP_TS ? "timed" : "open";
        fw_put(&o, "%s%s/%s/%s/%s/%s/%d", i ? "," : "", fw_zones[r->zone].name, r->svc, r->proto, fw_rule_ports(r), st,
            !strcmp(st, "timed") ? s->ftp_left : 0);
    }
    fw_put(&o, " drops=");
    for (int z = 0; z < FW_NZONES; z++) fw_put(&o, "%s%s/%lld", z ? "," : "", fw_zones[z].name, nft->drops[z]);
    fw_put(&o, " bans=%d banned=", nft->bans);
    for (int i = 0; i < nft->n_ban; i++) fw_put(&o, "%s%s/%d", i ? "," : "", nft->ban[i].addr, nft->ban[i].secs);
    if (!nft->n_ban) fw_put(&o, "-");
    /* failures in the window, newest first */
    int idx[FW_FAILS], k = 0;
    for (int i = 0; i < log->n_fail; i++)
        if (now - log->fail[i].last <= FW_FAIL_WINDOW) idx[k++] = i;
    for (int a = 1; a < k; a++)
        for (int b = a; b > 0 && log->fail[idx[b]].last > log->fail[idx[b - 1]].last; b--) {
            int t = idx[b]; idx[b] = idx[b - 1]; idx[b - 1] = t;
        }
    fw_put(&o, " fails=");
    for (int i = 0; i < k && i < FW_SHOW; i++) {
        const fw_fail_t *f = &log->fail[idx[i]];
        fw_put(&o, "%s%s/%d/%d/%d", i ? "," : "", f->addr, f->count, f->port, (int)(now - f->last));
    }
    if (!k) fw_put(&o, "-");
    fw_put(&o, " events=");
    for (int i = 0; i < log->n_ev; i++) {
        const fw_event_t *e = &log->ev[i];
        fw_put(&o, "%s%d/%s/%s/%s/%s/%d", i ? "," : "", (int)(now - e->at), e->kind, e->zone, e->proto[0] ? e->proto : "-",
            e->src, e->dport);
    }
    if (!log->n_ev) fw_put(&o, "-");
    status_switches(&o, nft, 1);
    fw_put(&o, " keep=");
    for (int i = 0, k = 0; i < fw_nrules; i++)
        if (fw_rules[i].keep)
            fw_put(&o, "%s%s/%s/%s/%s", k++ ? "," : "", fw_zones[fw_rules[i].zone].name, fw_rules[i].svc, fw_rules[i].proto,
                fw_rule_ports(&fw_rules[i]));
    fw_put(&o, " custom=");
    for (int i = 0; i < fw_policy.n; i++) {
        const fw_custom_t *c = &fw_policy.c[i];
        fw_put(&o, "%s%d/%s/%s/%s/%s/%s", i ? "," : "", c->id, c->deny ? "deny" : "allow", fw_zones[c->zone].name, c->proto,
            c->ports, c->src[0] ? c->src : "-");
    }
    if (!fw_policy.n) fw_put(&o, "-");
    fw_put(&o, " safe=%d blocked=", s->safe);
    /* the groups, most recent first */
    int bi[FW_BLOCKS], nb = 0;
    for (int i = 0; i < log->n_blk; i++) bi[nb++] = i;
    for (int a = 1; a < nb; a++)
        for (int b = a; b > 0 && log->blk[bi[b]].last > log->blk[bi[b - 1]].last; b--) {
            int t = bi[b]; bi[b] = bi[b - 1]; bi[b - 1] = t;
        }
    for (int i = 0; i < nb && i < FW_BLOCKS_SHOW; i++) {
        const fw_block_t *b = &log->blk[bi[i]];
        fw_put(&o, "%s%s/%s/%s/%d/%d/%d/%d", i ? "," : "", b->zone, b->proto[0] ? b->proto : "-", b->src, b->dport, b->count,
            (int)(now - b->first), (int)(now - b->last));
    }
    if (!nb) fw_put(&o, "-");
    status_switches(&o, nft, 0);
    return o.over ? -1 : (int)o.len;
}

int fw_unban_cmd(const char *addr, char *out, size_t n)
{
    unsigned char b[16];
    int v = inet_pton(AF_INET, addr, b) == 1 ? 4 : inet_pton(AF_INET6, addr, b) == 1 ? 6 : 0;
    if (!v) return -1;
    /* the rate element too, or the next connection bans it again; destroy: no error when absent */
    int r = snprintf(out, n, "destroy element " FW_TABLE " banned%d { %s }; destroy element " FW_TABLE " ssh%d { %s }",
                     v, addr, v, addr);
    return r < 0 || (size_t)r >= n ? -1 : r;
}

/* ---- the built-in switch (an add-on registers its own the same way, plugin.h) ---- */

/* Cambium (PMP 450 and others): SNMP replies (from 161, to our query port) and traps (to 162) */
static const fw_rule_t cambium_rows[] = {
    { FW_WIFI, "cambium-snmp", "udp", "162", FW_SWITCH, 0 },
    { FW_ETH, "cambium-snmp", "udp", "162", FW_SWITCH, 0 },   /* PMP 450 traps, and SNMP replies (from 161) */
    { FW_OTHER, "cambium-snmp", "udp", "162", FW_SWITCH, 0 },
};
static void cambium_sets(fw_text_t *o) { fw_peer_sets(o, "cambium"); }
static void cambium_zone(fw_text_t *o, int zone) { (void)zone; fw_peer_accept(o, "cambium"); }
static void cambium_row(fw_text_t *o, const fw_rule_t *r, const char *ports) { (void)r; fw_peer_rows(o, "cambium", "161", ports); }
static void cambium_parse(const char *listing, fw_nft_t *o) { fw_peer_parse(listing, "cambium", o); }
static void cambium_status(fw_text_t *o, const fw_nft_t *nft) { fw_peer_status(o, "cpeers", "cambium", nft); }
static const fw_switch_t fw_sw_cambium = { "cambium", 1, cambium_rows, sizeof cambium_rows / sizeof *cambium_rows,
                                           cambium_sets, cambium_zone, cambium_status, cambium_row, cambium_parse, 0, 20 };

/* at startup, by the add-on path; .order (not this call order) is the wire order (rules=, fw-policy, the ruleset) */
__attribute__((constructor)) static void builtin_switches(void)
{
    fw_rules_build();   /* the zones' own rows, whatever registers */
    fw_switch_register(&fw_sw_cambium);
}
