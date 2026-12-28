/* Unit tests for the firewall guard: matrix -> ruleset, timed openings, coexistence with the plan table,
 * the nft listing and journal parsers, and the fw status line. */
#define _POSIX_C_SOURCE 200809L
#include "../src/daemon/guard.h"
#include "../src/daemon/fwswitch.h"
#include "../src/daemon/plans.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_STR(a, b) do { if (strcmp((a), (b))) { printf("FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); failures++; } } while (0)

static char rs[16384];

static int count_of(const char *hay, const char *needle)
{
    int n = 0;
    for (const char *p = hay; (p = strstr(p, needle)); p++) n++;
    return n;
}

/* the text of "chain <name> {...}" ("" if absent); one of 16 rotating copies, so several can be held at once */
static const char *chain(const char *r, const char *name)
{
    static char c[16][4096];
    static int k;
    char head[48], *o = c[k++ % 16];
    snprintf(head, sizeof head, "\tchain %s {\n", name);
    const char *p = strstr(r, head), *e = p ? strstr(p, "\n\t}\n") : NULL;
    o[0] = 0;
    if (e) snprintf(o, sizeof c[0], "%.*s", (int)(e - p + 3), p);
    return o;
}

static void test_ruleset(void)
{
    int n = fw_guard_ruleset(rs, sizeof rs);
    CHECK(n > 0 && (size_t)n == strlen(rs));
    CHECK(!strncmp(rs, "table inet cp0_guard\ndelete table inet cp0_guard\ntable inet cp0_guard {\n", 69));
    CHECK(!strstr(rs, "policy drop"));   /* a drop policy would drop other tables' traffic too (Tailscale) */
    CHECK(strstr(chain(rs, "input"), "type filter hook input priority filter; policy accept;\n"
                                     "\t\tiif \"lo\" accept\n\t\tct state established,related accept\n"
                                     "\t\tct state invalid drop\n"
                                     "\t\tiifname \"wlan0\" jump z_wifi\n\t\tiifname \"eth0\" jump z_eth\n"
                                     "\t\tiifname \"eth0.*\" jump z_eth\n\t\tiifname \"ap0\" jump z_hotspot\n"
                                     "\t\tiifname \"tailscale0\" jump z_tailscale\n\t\tiifname \"pan0\" jump z_bluetooth\n"
                                     "\t\tiifname \"bnep*\" jump z_phone\n\t\tjump z_other\n\t}") != NULL);
    /* every row of the matrix becomes exactly its rule, in its zone's chain */
    for (int i = 0; i < fw_nrules; i++) {
        const fw_rule_t *r = &fw_rules[i];
        char ch[24], want[160];
        snprintf(ch, sizeof ch, "%s_%s", r->keep ? "keep" : "z", fw_zones[r->zone].name);
        if (r->kind >= FW_SWITCH)   /* a switch's row: unsolicited packets to its ports, the source learned */
            snprintf(want, sizeof want, "\t\tudp dport %s meta nfproto ipv4 update @%s4 { ip saddr } accept\n", r->ports,
                     fw_switches[r->kind - FW_SWITCH]->id);
        else if (r->kind == FW_OPEN || r->kind == FW_LIMITED)
            snprintf(want, sizeof want, "\t\t%s dport %s accept\n", r->proto, fw_rule_ports(r));
        else
            snprintf(want, sizeof want, "\t\t%s dport %s %s dport @%s accept\n", r->proto, fw_rule_ports(r), r->proto,
                     r->kind == FW_FTP ? "ftp" : r->kind == FW_FTP_TS ? "ftp_ts" : "usbip");
        if (!strstr(chain(rs, ch), want)) printf("  missing in %s: %s", ch, want);
        CHECK(strstr(chain(rs, ch), want) != NULL);
    }
    /* per zone: bans first, the essentials, the baseline, safe mode, then the rest; silent non-unicast drop,
     * rate-limited log, counted drop last */
    for (int z = 0; z < FW_NZONES; z++) {
        char ch[24], want[400];
        const char *zn = fw_zones[z].name;
        snprintf(ch, sizeof ch, "z_%s", zn);
        const char *c = chain(rs, ch);
        snprintf(want, sizeof want, "\tchain z_%s {\n\t\tip saddr @banned4 counter name drop_%s drop\n"
                                    "\t\tip6 saddr @banned6 counter name drop_%s drop\n\t\tjump base\n%s%s%s"
                                    "\t\ttcp dport { 22, 8780, 8443 } tcp dport @safe accept\n", zn, zn, zn,
                 z == FW_OTHER ? "" : "\t\tjump keep_", z == FW_OTHER ? "" : zn, z == FW_OTHER ? "" : "\n");
        CHECK(!strncmp(c, want, strlen(want)));
        /* the baseline chain comes before the zone chains (nft resolves jumps in file order) */
        snprintf(want, sizeof want, "\tchain keep_%s {\n", zn);
        CHECK(z == FW_OTHER ? !strstr(rs, want) : strstr(rs, want) && strstr(rs, want) < strstr(rs, "\tchain z_wifi {"));
        snprintf(want, sizeof want, "\t\tmeta pkttype != host drop\n\t\tmeta l4proto igmp drop\n"
                                    "\t\tip daddr { 224.0.0.0/4, 255.255.255.255 } drop\n\t\tip6 daddr ff00::/8 drop\n\t\tlimit rate 10/minute burst 5 packets log prefix "
                                    "\"cp0fw drop %s \" level info\n\t\tcounter name drop_%s drop\n\t}", zn, zn);
        CHECK(strlen(c) > strlen(want) && !strcmp(c + strlen(c) - strlen(want), want));
        snprintf(want, sizeof want, "\tcounter drop_%s {\n\t}\n", zn);
        CHECK(strstr(rs, want) != NULL);
    }
    /* SSH limit and ban on 22 and 2222, v4 and v6, before the accept, in every zone that has them */
    const char *eth = chain(rs, "keep_eth");
    const char *ban = strstr(eth, "\t\ttcp dport 22 update @ssh4 { ip saddr limit rate over 6/minute burst 6 packets } "
                                  "add @banned4 { ip saddr } log prefix \"cp0fw ban eth \" level info counter name drop_eth drop\n");
    const char *ban6 = strstr(eth, "\t\ttcp dport 22 update @ssh6 { ip6 saddr limit rate over 6/minute burst 6 packets } "
                                   "add @banned6 { ip6 saddr } log prefix \"cp0fw ban eth \" level info counter name drop_eth drop\n");
    const char *acc = strstr(eth, "\t\ttcp dport 22 accept\n");
    CHECK(ban && ban6 && acc && ban < ban6 && ban6 < acc);
    eth = chain(rs, "z_eth");
    CHECK(strstr(eth, "\t\ttcp dport 2222 update @ssh4 {") != NULL);
    CHECK(count_of(rs, "update @ssh4") == 11 && count_of(rs, "update @ssh6") == 11);   /* 22 x7 zones, 2222 x4 */
    CHECK(strstr(rs, "\tset banned4 {\n\t\ttype ipv4_addr\n\t\tsize 4096\n\t\tflags dynamic,timeout\n\t\ttimeout 15m\n\t}\n"));
    CHECK(strstr(rs, "\tset banned6 {\n\t\ttype ipv6_addr\n"));
    CHECK(strstr(rs, "\tset ssh4 {\n\t\ttype ipv4_addr\n\t\tsize 4096\n\t\tflags dynamic,timeout\n\t\ttimeout 1m\n\t}\n"));
    for (int k = 0; k < 3; k++) {
        char want[80];
        snprintf(want, sizeof want, "\tset %s {\n\t\ttype inet_service\n\t\tflags timeout\n\t}\n",
                 k == 0 ? "ftp" : k == 1 ? "ftp_ts" : "usbip");
        CHECK(strstr(rs, want) != NULL);
    }
    /* zone specifics: Wi-Fi is SSH (+mDNS) only; jbweb only on the hotspot; FTP over Tailscale only by its own set */
    const char *wifi = chain(rs, "z_wifi");
    CHECK(!strstr(wifi, "2222") && !strstr(wifi, "8780 accept") && !strstr(wifi, "@ftp") && !strstr(wifi, "3240"));
    CHECK(strstr(wifi, "udp dport 5353 accept") && !strstr(eth, "5353") && !strstr(chain(rs, "z_tailscale"), "5353"));
    CHECK(count_of(rs, "8780 accept") == 4 && count_of(rs, "8443 accept") == 4 && strstr(chain(rs, "keep_hotspot"), "8780"));
    CHECK(strstr(chain(rs, "keep_tailscale"), "tcp dport 8780 accept") && !strstr(chain(rs, "keep_wifi"), "8780"));
    /* Bluetooth PAN: the hotspot's services, no DNS (none is served there) and no Tailscale */
    const char *bt = chain(rs, "z_bluetooth");
    CHECK(strstr(chain(rs, "keep_bluetooth"), "tcp dport 8780 accept") && strstr(bt, "tcp dport 2222 accept") &&
          strstr(bt, "udp dport 67 accept") && !strstr(bt, "35057"));
    CHECK(strstr(bt, "dport @usbip accept") && strstr(bt, "tcp dport 21 tcp dport @ftp accept") && !strstr(bt, "@ftp_ts"));
    CHECK(!strstr(bt, "dport 53 ") && !strstr(bt, "41641"));
    CHECK(!strstr(chain(rs, "z_tailscale"), "@ftp accept") && strstr(chain(rs, "z_tailscale"), "@ftp_ts accept"));
    CHECK(!strstr(eth, "3240") && !strstr(eth, "53 accept\n\t\tudp dport 5353"));
    CHECK(!strstr(eth, "udp dport 67") && strstr(chain(rs, "z_hotspot"), "udp dport 67 accept"));
    const char *other = chain(rs, "z_other");
    CHECK(strstr(other, "tcp dport 22 accept") && !strstr(other, "2222") && !strstr(other, "dport @ftp") &&
          !strstr(other, "dport @usbip"));
    /* ICMP essentials, ping rate-limited, DHCP client replies */
    const char *base = chain(rs, "base");
    CHECK(strstr(base, "icmp type echo-request limit rate 5/second burst 10 packets accept"));
    CHECK(strstr(base, "nd-neighbor-solicit") && strstr(base, "packet-too-big") && strstr(base, "udp sport 67 udp dport 68 accept"));
    CHECK(fw_guard_ruleset(rs, 100) == -1);
}

/* the Cambium switch: SNMP replies (from 161) and traps (to 162) on wifi, eth and other, each source a peer */
static void test_cambium(void)
{
    fw_policy_default(&fw_policy);
    fw_guard_ruleset(rs, sizeof rs);
    CHECK(strstr(rs, "\tset cambium4 {\n\t\ttype ipv4_addr\n\t\tsize 1024\n\t\tflags dynamic,timeout\n\t\ttimeout 30m\n\t}\n"));
    CHECK(strstr(rs, "\tset cambium6 {\n\t\ttype ipv6_addr\n"));
    static const char *const zones[] = { "z_eth", "z_wifi", "z_other", NULL };
    for (int i = 0; zones[i]; i++) {
        const char *c = chain(rs, zones[i]);
        const char *sp = strstr(c, "\t\tudp sport 161 meta nfproto ipv4 update @cambium4 { ip saddr } accept\n");
        const char *dp6 = strstr(c, "\t\tudp dport 162 meta nfproto ipv6 update @cambium6 { ip6 saddr } accept\n");
        const char *peer = strstr(c, "\t\tip saddr @cambium4 accept\n\t\tip6 saddr @cambium6 accept\n");
        const char *quiet = strstr(c, "meta pkttype != host drop");
        CHECK(sp && dp6 && peer && quiet && sp < quiet && peer < quiet);   /* before the silent broadcast drop */
    }
    CHECK(!strstr(chain(rs, "z_hotspot"), "cambium") && !strstr(chain(rs, "z_bluetooth"), "cambium"));
    CHECK(count_of(rs, "update @cambium4") == 6 && count_of(rs, "@cambium6 accept") == 3);
    fw_session_t trap = { FW_ETH, 162, "udp", "169.254.1.1" }, hot = { FW_HOTSPOT, 162, "udp", "10.77.0.9" };
    CHECK(fw_admits(&fw_policy, &trap) && !fw_admits(&fw_policy, &hot));
    fw_policy.sw[fw_switch_find("cambium")] = 0;
    CHECK(!fw_admits(&fw_policy, &trap));
    fw_guard_ruleset(rs, sizeof rs);
    CHECK(!strstr(rs, "@cambium4 {") && !strstr(rs, "@cambium4 accept") && strstr(rs, "set cambium4"));
    fw_nft_t nft;
    CHECK(fw_nft_parse("table inet cp0_guard {\n\tset cambium4 {\n\t\ttype ipv4_addr\n\t\tsize 1024\n\t\tflags dynamic,timeout\n"
                       "\t\ttimeout 30m\n\t\telements = { 169.254.1.1 timeout 30m expires 29m10s }\n\t}\n}\n", &nft) == 0);
    int cam = fw_switch_find("cambium");
    CHECK(nft.n_peer[cam] == 1 && nft.peers[cam] == 1 && !strcmp(nft.peer[cam][0].addr, "169.254.1.1") &&
          nft.peer[cam][0].secs == 1750);
    char out[16384];
    fw_log_t empty;
    memset(&empty, 0, sizeof empty);
    fw_state_t s = { 1, 0, 0, 0, 0, 0, 0 };
    CHECK(fw_status_format(&s, &nft, &empty, 0, out, sizeof out) > 0);
    CHECK(strstr(out, ",eth/cambium-snmp/udp/162/closed/0,") && strstr(out, " cambium=0 cpeers=169.254.1.1/1750"));
    fw_policy_default(&fw_policy);
}

/* custom rules: validation, the baseline can't be denied, their place in the chain, the policy file round trip */
static void test_custom(void)
{
    fw_policy_t p;
    char why[160], text[4096];
    fw_policy_default(&p);
    CHECK(fw_custom_add(&p, 0, "eth udp 161", why, sizeof why) == 1);
    CHECK(fw_custom_add(&p, 0, "wifi tcp 8000-8010 192.0.2.10", why, sizeof why) == 2);
    CHECK(fw_custom_add(&p, 1, "eth tcp 23 10.20.0.7", why, sizeof why) == 3);
    CHECK(fw_custom_add(&p, 1, "other tcp 22", why, sizeof why) == 4);   /* other: SSH is not baseline there */
    CHECK(fw_custom_add(&p, 0, "eth udp 161", why, sizeof why) == -1 && strstr(why, "already"));
    static const char *const bad[] = { "", "eth", "eth udp", "lan udp 1", "eth icmp 1", "eth udp 0", "eth udp 65536",
                                       "eth udp 9-1", "eth udp 1-2000", "eth udp 1x", "eth udp 1 10.0.0", "eth udp 1 10.0.0.1/24",
                                       "eth udp 1 - x", NULL };
    for (int i = 0; bad[i]; i++) CHECK(fw_custom_add(&p, 0, bad[i], why, sizeof why) == -1);
    /* the baseline: SSH on every named zone, the web on hotspot, Tailscale and Bluetooth, can never be denied */
    static const char *const keep[] = { "hotspot tcp 22", "hotspot tcp 8780", "hotspot tcp 8443", "eth tcp 22", "wifi tcp 22",
                                        "tailscale tcp 8443", "bluetooth tcp 8780", "eth tcp 1-100", "hotspot tcp 22 10.77.0.5", NULL };
    for (int i = 0; keep[i]; i++) {
        CHECK(fw_custom_add(&p, 1, keep[i], why, sizeof why) == -1);
        if (i == 0) CHECK(strstr(why, "always reachable") != NULL);
    }
    CHECK(fw_custom_add(&p, 0, "hotspot tcp 22", why, sizeof why) > 0);   /* an allow on top of it is harmless */
    fw_custom_del(&p, 5);
    CHECK(p.n == 4 && fw_custom_del(&p, 99) == -1);
    /* round trip, ids kept; a bad line is skipped, not fatal */
    CHECK(fw_policy_format(&p, text, sizeof text) > 0);
    CHECK_STR(text, "cambium=1\nnext=6\nrule=1 allow eth udp 161 -\nrule=2 allow wifi tcp 8000-8010 192.0.2.10\n"
                    "rule=3 deny eth tcp 23 10.20.0.7\nrule=4 deny other tcp 22 -\n");
    fw_policy_t q;
    strcat(text, "rule=9 deny hotspot tcp 22 -\nrule=x junk\ncambium=0\n");
    fw_policy_parse(text, &q);
    int cam = fw_switch_find("cambium");
    CHECK(q.n == 4 && q.sw[cam] == 0 && q.next_id == 6 && q.c[1].id == 2 && !strcmp(q.c[1].src, "192.0.2.10"));
    fw_policy_parse("", &q);
    CHECK(q.n == 0 && q.sw[cam] == 1 && q.next_id == 1);   /* an old file has no cambium=: on */
    fw_load_policy("/nonexistent/fw-policy");
    CHECK(fw_policy.sw[cam] == 1 && fw_policy.n == 0);
    /* in the chain: denies after the baseline and safe mode, before the matrix; allows after it */
    fw_policy = p;
    fw_guard_ruleset(rs, sizeof rs);
    const char *eth = chain(rs, "z_eth");
    const char *deny = strstr(eth, "\t\tip saddr 10.20.0.7 tcp dport 23 counter name drop_eth drop\n");
    const char *allow = strstr(eth, "\t\tudp dport 161 accept\n");
    CHECK(deny && allow && deny > strstr(eth, "@safe accept") && deny < strstr(eth, "dport 2222") && allow > strstr(eth, "dport 2222"));
    CHECK(strstr(chain(rs, "z_wifi"), "\t\tip saddr 192.0.2.10 tcp dport 8000-8010 accept\n"));
    CHECK(strstr(chain(rs, "z_other"), "\t\ttcp dport 22 counter name drop_other drop\n"));
    char out[16384];
    fw_nft_t none;
    fw_log_t empty;
    memset(&none, 0, sizeof none);
    memset(&empty, 0, sizeof empty);
    fw_state_t s = { 1, 0, 0, 0, 0, 0, 120 };
    fw_status_format(&s, &none, &empty, 0, out, sizeof out);
    CHECK(strstr(out, " custom=1/allow/eth/udp/161/-,2/allow/wifi/tcp/8000-8010/192.0.2.10,3/deny/eth/tcp/23/10.20.0.7,"
                      "4/deny/other/tcp/22/- safe=120 "));
    fw_policy_default(&fw_policy);
}

/* what a new connection meets: the baseline, then denies, the matrix, allows */
static void test_admits(void)
{
    fw_policy_t p;
    char why[160];
    fw_policy_default(&p);
    fw_session_t s = { FW_HOTSPOT, 22, "tcp", "10.77.0.5" };
    CHECK(fw_admits(&p, &s));
    s.zone = FW_ETH; s.port = 23; strcpy(s.src, "10.20.0.7");
    CHECK(!fw_admits(&p, &s));
    fw_custom_add(&p, 0, "eth tcp 23", why, sizeof why);
    CHECK(fw_admits(&p, &s));
    fw_custom_add(&p, 1, "eth tcp 23 10.20.0.7", why, sizeof why);   /* the deny wins over the allow */
    CHECK(!fw_admits(&p, &s));
    strcpy(s.src, "10.20.0.8");
    CHECK(fw_admits(&p, &s));
    s.zone = FW_OTHER; s.port = 22;
    CHECK(fw_admits(&p, &s));
    fw_custom_add(&p, 1, "other tcp 22", why, sizeof why);
    CHECK(!fw_admits(&p, &s));
    fw_session_t ts = { FW_TAILSCALE, 8443, "tcp", "100.64.0.9" };
    CHECK(fw_admits(&p, &ts));
}

/* SSH sessions from /proc/net/tcp(6): their zone from the local address */
static void test_sessions(void)
{
    char ifn[4][16] = { "lo", "wlan0", "eth0.20", "ap0" }, ad[4][46] = { "127.0.0.1", "192.0.2.24", "10.20.0.250", "fe80::1" };
    fw_session_t s[8];
    /* 192.0.2.24:22 <- 192.0.2.10 (established), a listener, a session to another port, loopback */
    const char *v4 = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
                     "   0: 180200C0:0016 0A0200C0:C822 01 00000000:00000000 02:000A7D3A 00000000     0        0 1 1 0\n"
                     "   1: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2 1 0\n"
                     "   2: 180200C0:1F90 0A0200C0:C823 01 00000000:00000000 00:00000000 00000000     0        0 3 1 0\n"
                     "   3: 0100007F:0016 0100007F:D000 01 00000000:00000000 00:00000000 00000000     0        0 4 1 0\n"
                     "   4: FA00140A:0016 0700140A:9C40 01 00000000:00000000 00:00000000 00000000     0        0 5 1 0\n";
    int n = fw_ssh_sessions(v4, ifn, ad, 4, s, 8);
    CHECK(n == 2 && s[0].zone == FW_WIFI && s[0].port == 22 && !strcmp(s[0].src, "192.0.2.10"));
    CHECK(s[1].zone == FW_ETH && !strcmp(s[1].src, "10.20.0.7"));
    /* IPv6: link-local on ap0, and a v4-mapped one */
    const char *v6 = "   0: 000080FE000000000000000001000000:0016 000080FE000000000000000005000000:C000 01 0\n"
                     "   1: 0000000000000000FFFF0000180200C0:0016 0000000000000000FFFF00000B0200C0:C001 01 0\n";
    n = fw_ssh_sessions(v6, ifn, ad, 4, s, 8);
    CHECK(n == 2 && s[0].zone == FW_HOTSPOT && !strcmp(s[0].src, "fe80::5") && s[1].zone == FW_WIFI && !strcmp(s[1].src, "192.0.2.11"));
    CHECK(fw_ssh_sessions("junk\n", ifn, ad, 4, s, 8) == 0 && fw_ssh_sessions(NULL, ifn, ad, 4, s, 8) == 0);
    CHECK(fw_ssh_sessions(v4, ifn, ad, 4, s, 1) == 1);
    CHECK(fw_zone_of_iface("eth0.30") == FW_ETH && fw_zone_of_iface("bnep0") == FW_PHONE && fw_zone_of_iface("pan0") == FW_BLUETOOTH && fw_zone_of_iface("usb0") == FW_OTHER &&
          fw_zone_of_iface("lo") == -1);
    char c[256];
    CHECK(fw_safe_cmd(1800, c, sizeof c) > 0);
    CHECK_STR(c, "flush set inet cp0_guard safe; add element inet cp0_guard safe { 22 timeout 1800s, 8780 timeout 1800s, "
                 "8443 timeout 1800s }");
    CHECK(fw_safe_cmd(0, c, sizeof c) == -1);
}

/* the blocked groups: one per zone + proto + source + port, counted, the least recent replaced when full */
static void test_blocked(void)
{
    fw_log_t l;
    memset(&l, 0, sizeof l);
    const char *a = "{\"MESSAGE\":\"cp0fw drop wifi SRC=192.0.2.15 PROTO=UDP SPT=35057 DPT=56415 \",\"_TRANSPORT\":\"kernel\"}";
    const char *b = "{\"MESSAGE\":\"cp0fw drop eth SRC=10.20.0.7 PROTO=TCP DPT=23 \",\"_TRANSPORT\":\"kernel\"}";
    fw_log_line(&l, a, 100);
    fw_log_line(&l, a, 150);
    fw_log_line(&l, b, 120);
    fw_log_line(&l, "{\"MESSAGE\":\"cp0fw ban eth SRC=10.20.0.7 PROTO=TCP DPT=22 \",\"_TRANSPORT\":\"kernel\"}", 130);
    CHECK(l.n_blk == 2 && l.blk[0].count == 2 && l.blk[0].first == 100 && l.blk[0].last == 150 && l.blk[1].count == 1);
    char out[16384];
    fw_nft_t none;
    memset(&none, 0, sizeof none);
    fw_state_t s = { 1, 0, 0, 0, 0, 0, 0 };
    fw_status_format(&s, &none, &l, 200, out, sizeof out);
    CHECK(strstr(out, " blocked=wifi/udp/192.0.2.15/56415/2/100/50,eth/tcp/10.20.0.7/23/1/80/80") != NULL);
    for (int i = 0; i < FW_BLOCKS; i++) {
        char j[200];
        snprintf(j, sizeof j, "{\"MESSAGE\":\"cp0fw drop eth SRC=10.0.0.1 PROTO=TCP DPT=%d \",\"_TRANSPORT\":\"kernel\"}", 1000 + i);
        fw_log_line(&l, j, 300 + i);
    }
    CHECK(l.n_blk == FW_BLOCKS);
    int has_a = 0;
    for (int i = 0; i < l.n_blk; i++) has_a |= l.blk[i].dport == 56415;
    CHECK(!has_a);   /* the two oldest went */
    fw_status_format(&s, &none, &l, 400, out, sizeof out);
    CHECK(strstr(out, " blocked=eth/tcp/10.0.0.1/1063/1/37/37,") && count_of(strstr(out, " blocked="), "/10.0.0.1/") == FW_BLOCKS_SHOW);
}

static void test_open_cmd(void)
{
    char c[512];
    CHECK(fw_open_cmd("ftp", 600, c, sizeof c) > 0);
    CHECK_STR(c, "flush set inet cp0_guard ftp; add element inet cp0_guard ftp { 21 timeout 600s, 50000 timeout 600s, "
                 "50001 timeout 600s, 50002 timeout 600s, 50003 timeout 600s, 50004 timeout 600s, 50005 timeout 600s, "
                 "50006 timeout 600s, 50007 timeout 600s, 50008 timeout 600s, 50009 timeout 600s }");
    CHECK(fw_open_cmd("ftp_ts", 30, c, sizeof c) > 0 && count_of(c, "timeout 30s") == 11 && strstr(c, "ftp_ts { 21 "));
    CHECK(fw_open_cmd("usbip", 180, c, sizeof c) > 0);
    CHECK_STR(c, "flush set inet cp0_guard usbip; add element inet cp0_guard usbip { 3240 timeout 180s }");
    CHECK(fw_open_cmd("ssh", 60, c, sizeof c) == -1);
    CHECK(fw_open_cmd("ftp", 0, c, sizeof c) == -1);
    CHECK(fw_open_cmd("ftp", 60, c, 40) == -1);
}

/* the hotspot plan's table never filters input, so it cannot open (or close) what the guard decides */
static void test_coexistence(void)
{
    static const char *const vlans[] = { "eth0.20", "eth0.30" };
    jb_settings_t s;
    char r[4096];
    memset(&s, 0, sizeof s);
    strcpy(s.subnet, "10.77.0.0/24");
    for (int pass = 0; pass < 2; pass++) {
        s.internet_passthrough = pass;
        for (int k = 0; k < 3; k++) {
            int n = k == 0 ? jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"eth0"}, 1, vlans, 2, r, sizeof r)
                  : k == 1 ? jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"wlan0"}, 1, vlans, 2, r, sizeof r)
                           : jb_nft_ruleset(&s, "eth0", "wlan0", NULL, 0, NULL, 0, r, sizeof r);
            CHECK(n > 0);
            CHECK(!strstr(r, "hook input") && !strstr(r, "hook prerouting") && !strstr(r, "dport") &&
                  !strstr(r, "type route"));
            CHECK(count_of(r, "hook ") == 2 && strstr(r, "hook forward") && strstr(r, "hook postrouting"));
        }
    }
    /* the guard has the only input hook; it never touches forwarding */
    fw_guard_ruleset(rs, sizeof rs);
    CHECK(count_of(rs, "hook ") == 1 && !strstr(rs, "forward") && !strstr(rs, "masquerade"));
}

static const char LISTING[] =
    "table inet cp0_guard {\n"
    "\tcounter drop_wifi {\n\t\tpackets 3 bytes 180\n\t}\n"
    "\tcounter drop_eth {\n\t\tpackets 1234567890123 bytes 9\n\t}\n"
    "\tcounter drop_hotspot {\n\t\tpackets 0 bytes 0\n\t}\n"
    "\tset banned4 {\n\t\ttype ipv4_addr\n\t\tsize 4096\n\t\tflags dynamic,timeout\n\t\ttimeout 15m\n"
    "\t\telements = { 10.1.2.3 timeout 15m expires 14m2s340ms, 198.51.100.9 timeout 15m expires 59s,\n"
    "\t\t\t     203.0.113.1 timeout 15m }\n\t}\n"
    "\tset banned6 {\n\t\ttype ipv6_addr\n\t\tsize 4096\n\t\tflags dynamic,timeout\n\t\ttimeout 15m\n"
    "\t\telements = { fe80::1 timeout 15m expires 1h2m3s }\n\t}\n"
    "\tset ssh4 {\n\t\ttype ipv4_addr\n\t\telements = { 10.9.9.9 limit rate over 6/minute burst 6 packets timeout 1m expires 30s }\n\t}\n"
    "}\n";

static void test_nft_parse(void)
{
    fw_nft_t t;
    CHECK(fw_duration("14m2s340ms") == 842 && fw_duration("1h2m3s") == 3723 && fw_duration("59s") == 59);
    CHECK(fw_duration("2d") == 172800 && fw_duration("500ms") == 0 && fw_duration("") == -1 && fw_duration("5x") == -1);
    CHECK(fw_nft_parse(LISTING, &t) == 0 && t.ok);
    CHECK(t.drops[FW_WIFI] == 3 && t.drops[FW_ETH] == 1234567890123LL && t.drops[FW_HOTSPOT] == 0);
    CHECK(t.drops[FW_TAILSCALE] == 0 && t.drops[FW_OTHER] == 0);   /* absent */
    CHECK(t.bans == 4 && t.n_ban == 4);
    CHECK_STR(t.ban[0].addr, "10.1.2.3");
    CHECK(t.ban[0].secs == 842 && t.ban[1].secs == 59 && t.ban[2].secs == -1);
    CHECK_STR(t.ban[3].addr, "fe80::1");
    CHECK(t.ban[3].secs == 3723);
    CHECK(fw_nft_parse("Error: No such file or directory\n", &t) == -1 && !t.ok);
    CHECK(fw_nft_parse(NULL, &t) == -1);
}

static void test_log_lines(void)
{
    fw_log_t l;
    memset(&l, 0, sizeof l);
    CHECK(fw_log_line(&l, "{\"__CURSOR\":\"s=1\",\"MESSAGE\":\"Failed password for pi from 10.0.0.9 port 51234 ssh2\","
                          "\"_SYSTEMD_UNIT\":\"ssh.service\",\"_TRANSPORT\":\"syslog\"}", 100) == 1);
    CHECK(fw_log_line(&l, "{\"MESSAGE\":\"Invalid user admin from 10.0.0.9 port 51240\",\"_TRANSPORT\":\"syslog\"}", 110) == 1);
    CHECK(l.n_fail == 1 && l.fail[0].count == 2 && l.fail[0].port == 22 && l.fail[0].last == 110);
    /* the 2222 listener is its own unit */
    CHECK(fw_log_line(&l, "{\"MESSAGE\":\"Failed password for jbbackup from fd7a::5 port 4000 ssh2\","
                          "\"_SYSTEMD_UNIT\":\"cp0-sftp.service\",\"_TRANSPORT\":\"syslog\"}", 120) == 1);
    CHECK(l.n_fail == 2 && l.fail[1].port == 2222);
    CHECK_STR(l.fail[1].addr, "fd7a::5");
    /* a user name holding " from <addr> port " cannot pick the source: the last one counts */
    CHECK(fw_log_line(&l, "{\"MESSAGE\":\"Invalid user x from 203.0.113.66 port 1 from 10.0.0.9 port 9\",\"_TRANSPORT\":\"syslog\"}", 130));
    CHECK(l.n_fail == 2 && l.fail[0].count == 3);
    /* not failures */
    CHECK(!fw_log_line(&l, "{\"MESSAGE\":\"Accepted publickey for pi from 10.0.0.9 port 1 ssh2\",\"_TRANSPORT\":\"syslog\"}", 1));
    CHECK(!fw_log_line(&l, "{\"MESSAGE\":\"Failed password for pi from nowhere port 1 ssh2\"}", 1));
    CHECK(!fw_log_line(&l, "{\"MESSAGE\":[1,2,3]}", 1));
    CHECK(!fw_log_line(&l, "not json", 1));
    /* old failures are forgotten after the window */
    CHECK(fw_log_line(&l, "{\"MESSAGE\":\"Failed password for pi from 10.0.0.9 port 1 ssh2\"}", 130 + FW_FAIL_WINDOW + 1));
    CHECK(l.fail[0].count == 1);
    /* guard drops from the kernel only */
    const char *k = "{\"MESSAGE\":\"cp0fw drop eth IN=eth0.20 OUT= MAC=aa SRC=10.20.0.7 DST=10.20.0.250 LEN=60 PROTO=TCP "
                    "SPT=40000 DPT=23 WINDOW=1 SYN \",\"_TRANSPORT\":\"kernel\"}";
    CHECK(fw_log_line(&l, k, 200) == 1 && l.n_ev == 1);
    CHECK_STR(l.ev[0].kind, "drop");
    CHECK_STR(l.ev[0].zone, "eth");
    CHECK_STR(l.ev[0].proto, "tcp");
    CHECK_STR(l.ev[0].src, "10.20.0.7");
    CHECK(l.ev[0].dport == 23);
    CHECK(fw_log_line(&l, "{\"MESSAGE\":\"cp0fw ban wifi IN=wlan0 SRC=2001:db8::1 DST=x PROTO=TCP SPT=1 DPT=22 \","
                          "\"_TRANSPORT\":\"kernel\"}", 210) == 1);
    CHECK_STR(l.ev[0].kind, "ban");
    CHECK_STR(l.ev[1].zone, "eth");   /* newest first */
    CHECK(!fw_log_line(&l, "{\"MESSAGE\":\"cp0fw drop eth SRC=203.0.113.4 PROTO=TCP DPT=1 \",\"_TRANSPORT\":\"syslog\"}", 1));
    for (int i = 0; i < 20; i++) fw_log_line(&l, k, 300 + i);
    CHECK(l.n_ev == FW_EVENTS && l.ev[0].at == 319);
}

static void test_status(void)
{
    fw_nft_t t;
    fw_log_t l;
    char out[4096];
    memset(&l, 0, sizeof l);
    fw_nft_parse(LISTING, &t);
    fw_log_line(&l, "{\"MESSAGE\":\"Failed password for pi from 10.0.0.9 port 1 ssh2\"}", 100);
    fw_log_line(&l, "{\"MESSAGE\":\"Failed password for x from 10.0.0.8 port 1 ssh2\",\"_SYSTEMD_UNIT\":\"cp0-sftp.service\"}", 150);
    fw_log_line(&l, "{\"MESSAGE\":\"cp0fw drop eth SRC=10.20.0.7 PROTO=UDP DPT=161 \",\"_TRANSPORT\":\"kernel\"}", 190);
    fw_state_t s = { 1, 540, 0, 1, 250, 0, 0 };
    CHECK(fw_status_format(&s, &t, &l, 200, out, sizeof out) > 0);
    CHECK_STR(out,
        "OK guard=1 armed=250 reverted=0 ftp=540 ftp_tailscale=0 usbip=1 "
        "zones=wifi/wlan0,eth/eth0+eth0.*,hotspot/ap0,tailscale/tailscale0,bluetooth/pan0,phone/bnep*,other/* "
        "rules=wifi/ssh/tcp/22/limited/0,wifi/mdns/udp/5353/open/0,wifi/tailscale-wg/udp/41641/open/0,"
        "wifi/cambium-snmp/udp/162/open/0,eth/ssh/tcp/22/limited/0,eth/sftp/tcp/2222/limited/0,"
        "eth/ftp/tcp/21/timed/540,eth/ftp-data/tcp/50000-50009/timed/540,eth/tailscale-wg/udp/41641/open/0,"
        "eth/cambium-snmp/udp/162/open/0,hotspot/ssh/tcp/22/limited/0,"
        "hotspot/sftp/tcp/2222/limited/0,hotspot/jbweb/tcp/8780/open/0,hotspot/jbweb-tls/tcp/8443/open/0,hotspot/jbweb-http/tcp/80/open/0,"
        "hotspot/usbip/tcp/3240/open/0,hotspot/ftp/tcp/21/timed/540,hotspot/ftp-data/tcp/50000-50009/timed/540,"
        "hotspot/dhcp/udp/67/open/0,hotspot/dns/udp/53/open/0,hotspot/dns/tcp/53/open/0,hotspot/mdns/udp/5353/open/0,"
        "hotspot/tailscale-wg/udp/41641/open/0,"
        "tailscale/ssh/tcp/22/limited/0,tailscale/jbweb/tcp/8780/open/0,tailscale/jbweb-tls/tcp/8443/open/0,"
        "tailscale/sftp/tcp/2222/limited/0,tailscale/usbip/tcp/3240/open/0,"
        "tailscale/ftp/tcp/21/closed/0,tailscale/ftp-data/tcp/50000-50009/closed/0,"
        "bluetooth/ssh/tcp/22/limited/0,bluetooth/sftp/tcp/2222/limited/0,bluetooth/jbweb/tcp/8780/open/0,"
        "bluetooth/jbweb-tls/tcp/8443/open/0,bluetooth/jbweb-http/tcp/80/open/0,bluetooth/usbip/tcp/3240/open/0,bluetooth/ftp/tcp/21/timed/540,"
        "bluetooth/ftp-data/tcp/50000-50009/timed/540,bluetooth/dhcp/udp/67/open/0,bluetooth/mdns/udp/5353/open/0,"
        "phone/ssh/tcp/22/limited/0,phone/jbweb/tcp/8780/open/0,phone/jbweb-tls/tcp/8443/open/0,phone/jbweb-http/tcp/80/open/0,phone/mdns/udp/5353/open/0,"
        "other/ssh/tcp/22/limited/0,other/tailscale-wg/udp/41641/open/0,other/cambium-snmp/udp/162/open/0 "
        "drops=wifi/3,eth/1234567890123,hotspot/0,tailscale/0,bluetooth/0,phone/0,other/0 "
        "bans=4 banned=10.1.2.3/842,198.51.100.9/59,203.0.113.1/-1,fe80::1/3723 "
        "fails=10.0.0.8/1/2222/50,10.0.0.9/1/22/100 "
        "events=10/drop/eth/udp/10.20.0.7/161 "
        "keep=wifi/ssh/tcp/22,eth/ssh/tcp/22,hotspot/ssh/tcp/22,hotspot/jbweb/tcp/8780,hotspot/jbweb-tls/tcp/8443,hotspot/jbweb-http/tcp/80,"
        "tailscale/ssh/tcp/22,tailscale/jbweb/tcp/8780,tailscale/jbweb-tls/tcp/8443,bluetooth/ssh/tcp/22,"
        "bluetooth/jbweb/tcp/8780,bluetooth/jbweb-tls/tcp/8443,bluetooth/jbweb-http/tcp/80,phone/ssh/tcp/22,phone/jbweb/tcp/8780,"
        "phone/jbweb-tls/tcp/8443,phone/jbweb-http/tcp/80 custom=- safe=0 blocked=eth/udp/10.20.0.7/161/1/10/10 "
        "cambium=1 cpeers=-");
    /* closed, nothing loaded, nothing seen */
    fw_nft_t none;
    fw_log_t empty;
    memset(&none, 0, sizeof none);
    memset(&empty, 0, sizeof empty);
    fw_state_t c = { 1, 0, 1, 0, 0, 1, 0 };
    CHECK(fw_status_format(&c, &none, &empty, 0, out, sizeof out) > 0);
    CHECK(!strncmp(out, "OK guard=0 armed=0 reverted=1 ftp=0 ftp_tailscale=1 usbip=0 ", 60));
    CHECK(strstr(out, ",eth/ftp/tcp/21/closed/0,") && strstr(out, ",tailscale/ftp/tcp/21/closed/0,"));
    CHECK(strstr(out, ",hotspot/usbip/tcp/3240/closed/0,"));
    CHECK(strstr(out, " bans=0 banned=- fails=- events=- keep=") && strstr(out, " custom=- safe=0 blocked=-") &&
          !strchr(out, '\n'));
    /* Tailscale FTP follows the window once ticked */
    c.ftp_left = 60;
    CHECK(fw_status_format(&c, &none, &empty, 0, out, sizeof out) > 0 && strstr(out, ",tailscale/ftp/tcp/21/timed/60,"));
    /* the worst case still fits the daemon's 16384-byte reply: every list full */
    fw_log_t full;
    memset(&full, 0, sizeof full);
    for (int i = 0; i < FW_FAILS; i++) {
        char j[200];
        snprintf(j, sizeof j, "{\"MESSAGE\":\"Failed password for x from 2001:db8:aaaa:bbbb:cccc:dddd:eeee:%x port 1 ssh2\"}", i);
        fw_log_line(&full, j, 10);
    }
    for (int i = 0; i < FW_EVENTS; i++)
        fw_log_line(&full, "{\"MESSAGE\":\"cp0fw drop tailscale SRC=2001:db8:aaaa:bbbb:cccc:dddd:eeee:ffff PROTO=TCP DPT=65535 \","
                           "\"_TRANSPORT\":\"kernel\"}", 10);
    fw_nft_t many = t;
    for (int i = 0; i < FW_SHOW; i++) snprintf(many.ban[i].addr, sizeof many.ban[i].addr, "2001:db8:aaaa:bbbb:cccc:dddd:eeee:%x", i);
    many.n_ban = FW_SHOW;
    for (int k = 0; k < fw_n_switches; k++) {
        for (int i = 0; i < FW_SHOW; i++) { many.peer[k][i] = many.ban[i]; many.peer[k][i].secs = 1799; }
        many.n_peer[k] = FW_SHOW;
    }
    for (int i = 0; i < FW_BLOCKS; i++) {
        char j[300];
        snprintf(j, sizeof j, "{\"MESSAGE\":\"cp0fw drop bluetooth SRC=2001:db8:aaaa:bbbb:cccc:dddd:eeee:%x PROTO=UDP DPT=%d \","
                              "\"_TRANSPORT\":\"kernel\"}", i, 60000 + i);
        fw_log_line(&full, j, 10);
    }
    fw_policy_t keep = fw_policy;
    char why[160], spec[120];
    for (int i = 0; i < FW_CUSTOM_MAX; i++) {
        snprintf(spec, sizeof spec, "bluetooth udp 60000-60999 2001:db8:aaaa:bbbb:cccc:dddd:eeee:%x", i);
        CHECK(fw_custom_add(&fw_policy, i & 1, spec, why, sizeof why) > 0);
    }
    fw_ts_n = FW_TS_MAX;   /* four tailscaled ports on four rows */
    for (int i = 0; i < FW_TS_MAX; i++) fw_ts_ports[i] = 65530 + i;
    static char big[16384];
    int n = fw_status_format(&s, &many, &full, 9999, big, sizeof big);
    CHECK(n > 0 && n < 16000);
    fw_policy = keep;
    fw_ts_n = 1;
    fw_ts_ports[0] = 41641;
    CHECK(fw_status_format(&s, &t, &l, 200, out, 100) == -1);
}

/* tailscaled's port: PORT= in /etc/default/tailscaled as the fallback, the real ones from tailscale status;
 * unban commands only for real addresses */
static void test_ts_port_unban(void)
{
    char path[] = "/tmp/jb_ts_XXXXXX", c[256];
    int fd = mkstemp(path);
    FILE *f = fd >= 0 ? fdopen(fd, "w") : NULL;
    CHECK(f != NULL);
    if (!f) return;
    fputs("# Set the port\nPORT=\"40000\"\nFLAGS=\"\"\n", f);
    fclose(f);
    fw_load_ts_port(path);
    CHECK(fw_ts_n == 1 && fw_ts_ports[0] == 40000);
    fw_guard_ruleset(rs, sizeof rs);
    CHECK(strstr(chain(rs, "z_eth"), "\t\tudp dport 40000 accept\n") && !strstr(rs, "41641"));
    f = fopen(path, "w");
    fputs("PORT=0\n", f);   /* tailscaled picks: the default stays */
    fclose(f);
    fw_load_ts_port(path);
    CHECK(fw_ts_n == 1 && fw_ts_ports[0] == 41641);
    unlink(path);
    fw_load_ts_port(path);   /* no file (no Tailscale) */
    CHECK(fw_ts_n == 1 && fw_ts_ports[0] == 41641);
    fw_guard_ruleset(rs, sizeof rs);
    CHECK(count_of(rs, "udp dport 41641 accept") == 4 && !strstr(chain(rs, "z_tailscale"), "41641"));

    /* the ports tailscaled really has: its endpoints on cp0's own (private, link-local) addresses; the STUN one
     * (public, the NAT's port) and junk are skipped, duplicates folded, peers' never read */
    const char *st = "{\"Version\": \"1.9\", \"Self\": {\"HostName\": \"cp0\", \"Addrs\": [\"203.0.113.139:18814\", "
                     "\"10.50.0.24:51136\", \"10.77.0.1:51136\", \"[fe80::1]:51137\", \"[2001:db8::1]:9\", \"10.0.0.1:\", "
                     "\"10.0.0.1:99999\", \"oops\"], \"CurAddr\": \"\"}, \"Peer\": {\"x\": {\"Addrs\": [\"10.1.1.1:1\"]}}}";
    CHECK(fw_ts_from_status(st) == 2 && fw_ts_n == 2 && fw_ts_ports[0] == 51136 && fw_ts_ports[1] == 51137);
    fw_rule_t ts = { FW_WIFI, "tailscale-wg", "udp", NULL, FW_OPEN, 0 };
    CHECK_STR(fw_rule_ports(&ts), "51136+51137");
    fw_guard_ruleset(rs, sizeof rs);
    CHECK(count_of(rs, "\t\tudp dport { 51136, 51137 } accept\n") == 4 && !strstr(rs, "41641"));
    /* tailscaled stopped (no endpoints), only a public one, or not that JSON: the list stays as it was */
    CHECK(fw_ts_from_status("{\"BackendState\": \"Stopped\", \"Self\": {\"Addrs\": null}}") == 0 && fw_ts_n == 2);
    CHECK(fw_ts_from_status("{\"Self\": {\"Addrs\": [\"203.0.113.139:18814\"]}}") == 0 && fw_ts_n == 2);
    CHECK(fw_ts_from_status("failed to connect to local tailscaled") == 0 && fw_ts_from_status(NULL) == 0);
    /* Self with no Addrs key at all: a peer's LAN endpoints are never taken for ours */
    CHECK(fw_ts_from_status("{\"Self\": {\"Online\": true}, \"Peer\": {\"x\": {\"Addrs\": [\"10.1.1.1:1\"]}}}") == 0 && fw_ts_n == 2);
    fw_load_ts_port(path);   /* back to the fallback for the tests after this */
    CHECK(fw_ts_n == 1 && fw_ts_ports[0] == 41641);

    CHECK(fw_unban_cmd("10.1.2.3", c, sizeof c) > 0);
    CHECK_STR(c, "destroy element inet cp0_guard banned4 { 10.1.2.3 }; destroy element inet cp0_guard ssh4 { 10.1.2.3 }");
    CHECK(fw_unban_cmd("fe80::1", c, sizeof c) > 0);
    CHECK_STR(c, "destroy element inet cp0_guard banned6 { fe80::1 }; destroy element inet cp0_guard ssh6 { fe80::1 }");
    const char *bad[] = { "", "10.1.2", "10.1.2.3/24", "fe80::1%eth0", "203.0.113.4 }; flush ruleset", "host", NULL };
    for (int i = 0; bad[i]; i++) CHECK(fw_unban_cmd(bad[i], c, sizeof c) == -1);
    CHECK(fw_unban_cmd("10.1.2.3", c, 20) == -1);
}

/* nft itself takes the guard and the opening commands */
static void test_nft_check(void)
{
    char path[] = "/tmp/jb_guard_XXXXXX", c[512], cmd[200];
    if (access("/usr/sbin/nft", X_OK) || geteuid()) { printf("skip: nft -c (needs nft and root)\n"); return; }
    int fd = mkstemp(path);
    FILE *f = fd >= 0 ? fdopen(fd, "w") : NULL;
    CHECK(f != NULL);
    if (!f) return;
    fw_guard_ruleset(rs, sizeof rs);
    fputs(rs, f);
    fw_policy_t keep = fw_policy;
    char why[120];
    fw_custom_add(&fw_policy, 0, "eth udp 161", why, sizeof why);
    fw_custom_add(&fw_policy, 0, "wifi tcp 8000-8010 192.0.2.10", why, sizeof why);
    fw_custom_add(&fw_policy, 1, "eth tcp 23 fe80::7", why, sizeof why);
    fw_guard_ruleset(rs, sizeof rs);
    fw_policy = keep;
    fputs(rs, f);
    fw_safe_cmd(600, c, sizeof c);
    fprintf(f, "%s\n", c);
    const char *sets[] = { "ftp", "ftp_ts", "usbip" };
    for (int i = 0; i < 3; i++) {
        fw_open_cmd(sets[i], 600, c, sizeof c);
        fprintf(f, "%s\n", c);
    }
    fprintf(f, "flush set inet cp0_guard ftp; flush set inet cp0_guard ftp_ts\n");
    fw_unban_cmd("10.1.2.3", c, sizeof c);   /* not banned: destroy is still fine */
    fprintf(f, "%s\n", c);
    fw_unban_cmd("2001:db8::7", c, sizeof c);
    fprintf(f, "%s\n", c);
    fclose(f);
    snprintf(cmd, sizeof cmd, "nft -c -f %s", path);
    CHECK(system(cmd) == 0);
    unlink(path);
}

/* a policy file written by a build with switches this one lacks (a private add-on's, another build's): their key=0|1
 * lines come back verbatim and where they stood (before or after the switches here), no error; the known switch is
 * honoured */
static void test_public_policy_keeps_private_keys(void)
{
    fw_policy_t q;
    char text[512];
    int cam = fw_switch_find("cambium");
    CHECK(fw_switch_find("acme") == -1 && fw_switch_find("zzz") == -1);
    fw_policy_parse("acme=0\nzzz=1\ncambium=0\nnext=3\n", &q);
    CHECK(q.sw[cam] == 0 && q.next_id == 3 && q.n == 0);
    CHECK(fw_policy_format(&q, text, sizeof text) > 0);
    CHECK_STR(text, "acme=0\nzzz=1\ncambium=0\nnext=3\n");
    fw_policy_parse("cambium=1\nzzz=1\nnext=3\n", &q);   /* after the switches here: kept after them */
    CHECK(fw_policy_format(&q, text, sizeof text) > 0);
    CHECK_STR(text, "cambium=1\nzzz=1\nnext=3\n");
    fw_policy_parse("zzz=1\nnext=3\n", &q);   /* none of this build's switches in it: before them */
    CHECK(fw_policy_format(&q, text, sizeof text) > 0);
    CHECK_STR(text, "zzz=1\ncambium=1\nnext=3\n");
    /* only key=0|1: next=, rule= and other values are never kept */
    fw_policy_parse("zzz=7\nnext=0\nrule=x junk\nZ Z=1\n", &q);
    CHECK(!q.extra[0]);
    fw_policy_default(&q);
    CHECK(!q.extra[0] && q.sw[cam] == 1);
}

/* the switch table: the built-in Cambium alone, each zone's own rows before the switches' rows; the fw status line is
 * byte for byte the one from before the table */
static void test_switch_table_order(void)
{
    fw_nft_t t;
    fw_log_t l;
    char out[4096];
    CHECK(fw_n_switches == 1 && !strcmp(fw_switches[0]->id, "cambium"));
    CHECK(fw_switch_find("cambium") == 0 && fw_switch_find("nosuch") == -1);
    fw_policy_default(&fw_policy);
    memset(&l, 0, sizeof l);
    fw_nft_parse(LISTING, &t);
    fw_log_line(&l, "{\"MESSAGE\":\"Failed password for pi from 10.0.0.9 port 1 ssh2\"}", 100);
    fw_log_line(&l, "{\"MESSAGE\":\"Failed password for x from 10.0.0.8 port 1 ssh2\",\"_SYSTEMD_UNIT\":\"cp0-sftp.service\"}", 150);
    fw_log_line(&l, "{\"MESSAGE\":\"cp0fw drop eth SRC=10.20.0.7 PROTO=UDP DPT=161 \",\"_TRANSPORT\":\"kernel\"}", 190);
    fw_state_t s = { 1, 540, 0, 1, 250, 0, 0 };
    CHECK(fw_status_format(&s, &t, &l, 200, out, sizeof out) > 0);
    CHECK_STR(out,
        "OK guard=1 armed=250 reverted=0 ftp=540 ftp_tailscale=0 usbip=1 "
        "zones=wifi/wlan0,eth/eth0+eth0.*,hotspot/ap0,tailscale/tailscale0,bluetooth/pan0,phone/bnep*,other/* "
        "rules=wifi/ssh/tcp/22/limited/0,wifi/mdns/udp/5353/open/0,wifi/tailscale-wg/udp/41641/open/0,"
        "wifi/cambium-snmp/udp/162/open/0,eth/ssh/tcp/22/limited/0,eth/sftp/tcp/2222/limited/0,"
        "eth/ftp/tcp/21/timed/540,eth/ftp-data/tcp/50000-50009/timed/540,eth/tailscale-wg/udp/41641/open/0,"
        "eth/cambium-snmp/udp/162/open/0,hotspot/ssh/tcp/22/limited/0,"
        "hotspot/sftp/tcp/2222/limited/0,hotspot/jbweb/tcp/8780/open/0,hotspot/jbweb-tls/tcp/8443/open/0,hotspot/jbweb-http/tcp/80/open/0,"
        "hotspot/usbip/tcp/3240/open/0,hotspot/ftp/tcp/21/timed/540,hotspot/ftp-data/tcp/50000-50009/timed/540,"
        "hotspot/dhcp/udp/67/open/0,hotspot/dns/udp/53/open/0,hotspot/dns/tcp/53/open/0,hotspot/mdns/udp/5353/open/0,"
        "hotspot/tailscale-wg/udp/41641/open/0,"
        "tailscale/ssh/tcp/22/limited/0,tailscale/jbweb/tcp/8780/open/0,tailscale/jbweb-tls/tcp/8443/open/0,"
        "tailscale/sftp/tcp/2222/limited/0,tailscale/usbip/tcp/3240/open/0,"
        "tailscale/ftp/tcp/21/closed/0,tailscale/ftp-data/tcp/50000-50009/closed/0,"
        "bluetooth/ssh/tcp/22/limited/0,bluetooth/sftp/tcp/2222/limited/0,bluetooth/jbweb/tcp/8780/open/0,"
        "bluetooth/jbweb-tls/tcp/8443/open/0,bluetooth/jbweb-http/tcp/80/open/0,bluetooth/usbip/tcp/3240/open/0,bluetooth/ftp/tcp/21/timed/540,"
        "bluetooth/ftp-data/tcp/50000-50009/timed/540,bluetooth/dhcp/udp/67/open/0,bluetooth/mdns/udp/5353/open/0,"
        "phone/ssh/tcp/22/limited/0,phone/jbweb/tcp/8780/open/0,phone/jbweb-tls/tcp/8443/open/0,phone/jbweb-http/tcp/80/open/0,phone/mdns/udp/5353/open/0,"
        "other/ssh/tcp/22/limited/0,other/tailscale-wg/udp/41641/open/0,other/cambium-snmp/udp/162/open/0 "
        "drops=wifi/3,eth/1234567890123,hotspot/0,tailscale/0,bluetooth/0,phone/0,other/0 "
        "bans=4 banned=10.1.2.3/842,198.51.100.9/59,203.0.113.1/-1,fe80::1/3723 "
        "fails=10.0.0.8/1/2222/50,10.0.0.9/1/22/100 "
        "events=10/drop/eth/udp/10.20.0.7/161 "
        "keep=wifi/ssh/tcp/22,eth/ssh/tcp/22,hotspot/ssh/tcp/22,hotspot/jbweb/tcp/8780,hotspot/jbweb-tls/tcp/8443,hotspot/jbweb-http/tcp/80,"
        "tailscale/ssh/tcp/22,tailscale/jbweb/tcp/8780,tailscale/jbweb-tls/tcp/8443,bluetooth/ssh/tcp/22,"
        "bluetooth/jbweb/tcp/8780,bluetooth/jbweb-tls/tcp/8443,bluetooth/jbweb-http/tcp/80,phone/ssh/tcp/22,phone/jbweb/tcp/8780,"
        "phone/jbweb-tls/tcp/8443,phone/jbweb-http/tcp/80 custom=- safe=0 blocked=eth/udp/10.20.0.7/161/1/10/10 "
        "cambium=1 cpeers=-");
}

/* the registry: no duplicate or bad id, at most FW_MAX_SWITCHES; a registered switch is a policy key and a row
 * kind like the built-ins (put back as it was at the end) */
static void test_register_duplicate_and_full(void)
{
    static const fw_rule_t row = { FW_ETH, "test-sw", "udp", "7007", FW_OPEN, 0 };
    static fw_switch_t sw[FW_MAX_SWITCHES];
    static char ids[FW_MAX_SWITCHES][16];
    int n0 = fw_n_switches, rows0 = fw_nrules;
    fw_switch_t dup = { .id = "cambium" }, next = { .id = "next" }, bad = { .id = "Bad-id" }, late = { .id = "late" };
    CHECK(fw_switch_register(&dup) == -1 && fw_switch_register(&next) == -1 && fw_switch_register(&bad) == -1);
    CHECK(fw_n_switches == n0 && fw_nrules == rows0);
    for (int i = n0; i < FW_MAX_SWITCHES; i++) {
        snprintf(ids[i], sizeof ids[i], "t%d", i);
        sw[i].id = ids[i];
        sw[i].rows = &row;
        sw[i].n_rows = 1;
        sw[i].order = 100 + i;   /* after the built-ins */
        CHECK(fw_switch_register(&sw[i]) == 0);
    }
    CHECK(fw_n_switches == FW_MAX_SWITCHES && fw_nrules == rows0 + FW_MAX_SWITCHES - n0);
    CHECK(fw_switch_register(&late) == -1 && fw_switch_find("late") == -1);   /* full */
    CHECK(fw_switch_find("t2") == 2 && fw_policy.sw[2] == 0);   /* def_on 0 */
    int last_eth = -1;   /* t7's row: the last of eth's, kind FW_SWITCH + its index */
    for (int i = 0; i < fw_nrules; i++)
        if (fw_rules[i].zone == FW_ETH) last_eth = i;
    CHECK(last_eth >= 0 && fw_rules[last_eth].kind == FW_SWITCH + FW_MAX_SWITCHES - 1 && !strcmp(fw_rules[last_eth].svc, "test-sw"));
    fw_policy_t q;
    char text[512];
    fw_policy_parse("t2=1\nnext=1\n", &q);
    CHECK(q.sw[2] == 1 && !q.extra[0] && fw_policy_format(&q, text, sizeof text) > 0 && strstr(text, "\nt2=1\nt3=0\n"));
    fw_session_t s = { FW_ETH, 7007, "udp", "10.0.0.1" };
    CHECK(fw_admits(&q, &s) && !fw_admits(&fw_policy, &s));
    fw_n_switches = n0;   /* put the table back */
    fw_rules_build();
    fw_policy_default(&fw_policy);
    CHECK(fw_nrules == rows0 && fw_switch_find("t2") == -1);
}

/* registry order comes from .order, not the call order (an add-on ordered first, registering last); a switch that
 * registers after the policy was loaded takes its saved value out of extra, so it is written once; fixed fw
 * subcommands and policy keys are no ids */
static void test_register_order_and_saved_value(void)
{
    const fw_switch_t *cam = fw_switches[0];
    static const fw_switch_t early = { .id = "early", .def_on = 1, .order = 10 };
    static const fw_switch_t acme = { .id = "acme", .def_on = 1, .order = 30 };
    static const char *const fixed[] = { "status", "open", "close", "confirm", "unban", "allow", "deny", "unallow", "safe",
                                         "allow-ftp-tailscale", "next", "rule", NULL };
    char text[512];
    for (int i = 0; fixed[i]; i++) {
        fw_switch_t x = { .id = fixed[i] };
        CHECK(fw_switch_register(&x) == -1);
    }
    CHECK(fw_n_switches == 1);
    fw_n_switches = 0;   /* an empty registry: the policy's switch lines all land in extra */
    fw_policy_parse("cambium=0\nearly=1\nacme=0\nnext=1\n", &fw_policy);
    CHECK(fw_switch_register(cam) == 0 && fw_switch_register(&acme) == 0 && fw_switch_register(&early) == 0);
    CHECK(fw_n_switches == 3 && fw_switches[0] == &early && fw_switches[1] == cam && fw_switches[2] == &acme);
    CHECK(fw_policy.sw[0] == 1 && fw_policy.sw[1] == 0 && fw_policy.sw[2] == 0 && !fw_policy.extra[0]);
    fw_policy.sw[2] = 1;   /* the user turns acme on: saved once, and it stays on */
    CHECK(fw_policy_format(&fw_policy, text, sizeof text) > 0);
    CHECK_STR(text, "early=1\ncambium=0\nacme=1\nnext=1\n");
    fw_policy_t q;
    fw_policy_parse(text, &q);
    CHECK(q.sw[2] == 1 && !q.extra[0]);
    fw_switches[0] = cam;   /* without them: today's table, today's text */
    fw_n_switches = 1;
    fw_rules_build();
    fw_policy_default(&fw_policy);
    CHECK(fw_policy_format(&fw_policy, text, sizeof text) > 0);
    CHECK_STR(text, "cambium=1\nnext=1\n");
    test_switch_table_order();
}

/* the phone zone: cp0 as the phone's client. bnep* (PANU: never a port of pan0, whose ports reach input as pan0) always;
 * wlan0 only while it is joined to the phone's hotspot, else wlan0 stays Wi-Fi */
static void test_phone_zone(void)
{
    char out[4096];
    fw_nft_t none;
    fw_log_t empty;
    fw_state_t st = { 1, 0, 0, 0, 0, 0, 0 };
    memset(&none, 0, sizeof none);
    memset(&empty, 0, sizeof empty);
    fw_policy_default(&fw_policy);
    fw_phone_wlan = 0;
    CHECK(fw_guard_ruleset(rs, sizeof rs) > 0);
    CHECK(strstr(chain(rs, "input"), "\t\tiifname \"wlan0\" jump z_wifi\n") && !strstr(chain(rs, "input"), "\"wlan0\" jump z_phone"));
    CHECK(!strstr(chain(rs, "z_wifi"), "8780 accept") && !strstr(chain(rs, "keep_wifi"), "8780"));
    CHECK(strstr(chain(rs, "input"), "\t\tiifname \"bnep*\" jump z_phone\n") != NULL);
    CHECK(fw_zone_of_iface("wlan0") == FW_WIFI);
    fw_phone_wlan = 1;
    CHECK(fw_guard_ruleset(rs, sizeof rs) > 0);
    CHECK(strstr(chain(rs, "input"), "\t\tiifname \"wlan0\" jump z_phone\n") && !strstr(chain(rs, "input"), "\"wlan0\" jump z_wifi"));
    CHECK(strstr(chain(rs, "z_phone"), "\t\tjump keep_phone\n") != NULL);
    CHECK(strstr(chain(rs, "keep_phone"), "\t\ttcp dport 8780 accept\n") && strstr(chain(rs, "keep_phone"), "\t\ttcp dport 8443 accept\n"));
    CHECK(strstr(chain(rs, "z_phone"), "\t\tudp dport 5353 accept\n") && !strstr(chain(rs, "z_phone"), "2222"));
    CHECK(fw_zone_of_iface("wlan0") == FW_PHONE && fw_zone_of_iface("bnep0") == FW_PHONE);
    CHECK(fw_status_format(&st, &none, &empty, 0, out, sizeof out) > 0);
    CHECK(strstr(out, " zones=wifi/-,eth/eth0+eth0.*,hotspot/ap0,tailscale/tailscale0,bluetooth/pan0,phone/bnep*+wlan0,other/* ") != NULL);
    fw_phone_wlan = 0;
}

int main(void)
{
    test_ruleset();
    test_cambium();
    test_custom();
    test_admits();
    test_sessions();
    test_blocked();
    test_open_cmd();
    test_coexistence();
    test_nft_parse();
    test_log_lines();
    test_status();
    test_ts_port_unban();
    test_nft_check();
    test_public_policy_keeps_private_keys();
    test_switch_table_order();
    test_register_duplicate_and_full();
    test_register_order_and_saved_value();
    test_phone_zone();
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    printf("test_guard: all passed\n");
    return 0;
}
