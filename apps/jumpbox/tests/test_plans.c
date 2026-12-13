/* Unit tests for JumpBox network plans and the nft ruleset. */
#define _POSIX_C_SOURCE 200809L
#include "../src/daemon/plans.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_STR(a, b) do { if (strcmp((a), (b))) { printf("FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); failures++; } } while (0)

static nc_step_t st[16];
static char dir[64], state[96];
static const char *const PSK = "Secr3tPassW0";

static void join(const nc_cmd_t *c, char *out, size_t n)
{
    out[0] = 0;
    for (int i = 0; c->argv[i]; i++) {
        if (i) strncat(out, " ", n - strlen(out) - 1);
        strncat(out, c->argv[i], n - strlen(out) - 1);
    }
}

static char *slurp(const char *path)
{
    static char buf[4096];
    FILE *f = fopen(path, "r");
    if (!f) return NULL;
    size_t n = fread(buf, 1, sizeof buf - 1, f);
    buf[n] = 0;
    fclose(f);
    return buf;
}

static int count_of(const char *hay, const char *needle)
{
    int n = 0;
    for (const char *p = hay; (p = strstr(p, needle)); p++) n++;
    return n;
}

static void settings(jb_settings_t *s)
{
    memset(s, 0, sizeof *s);
    strcpy(s->ssid, "JumpBox-ABCD");
    strcpy(s->psk, PSK);
    strcpy(s->subnet, "10.77.0.0/24");
    s->internet_passthrough = 1;
}

static void test_plan_ap(void)
{
    jb_settings_t s;
    settings(&s);
    char line[600];
    int n = jb_plan_ap_on(&s, "wlan0", 11, st, 16);
    CHECK(n == 3);
    if (n != 3) return;
    join(&st[0].do_, line, sizeof line);
    CHECK_STR(line, "iw dev wlan0 interface add ap0 type __ap");
    CHECK(st[0].undo_valid);
    join(&st[0].undo, line, sizeof line);
    CHECK_STR(line, "iw dev ap0 del");
    join(&st[1].do_, line, sizeof line);
    CHECK_STR(line, "nmcli connection add type wifi ifname ap0 con-name jumpbox-ap save no mode ap ssid JumpBox-ABCD "
                    "wifi.band bg wifi.channel 11 ipv4.method shared ipv4.addresses 10.77.0.1/24 "
                    "wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp wifi-sec.pmf disable "
                    "wifi-sec.psk Secr3tPassW0 ipv6.method disabled wifi.powersave 2");
    CHECK(st[1].undo_valid);
    join(&st[1].undo, line, sizeof line);
    CHECK_STR(line, "nmcli connection delete jumpbox-ap");
    join(&st[2].do_, line, sizeof line);
    CHECK_STR(line, "nmcli -w 20 connection up jumpbox-ap");
    CHECK(!st[2].undo_valid);

    CHECK(jb_plan_ap_on(&s, "wlan0", 0, st, 16) == 3);
    join(&st[1].do_, line, sizeof line);
    CHECK(strstr(line, "wifi.channel 6 ") != NULL);
    strcpy(s.subnet, "10.50.0.0/26");
    CHECK(jb_plan_ap_on(&s, "wlan0", 1, st, 16) == 3);
    join(&st[1].do_, line, sizeof line);
    CHECK(strstr(line, "ipv4.addresses 10.50.0.1/26 ") != NULL);
    settings(&s);
    CHECK(jb_plan_ap_on(&s, "wlan0", 15, st, 16) == -1);
    CHECK(jb_plan_ap_on(&s, "wlan0", 11, st, 2) == -1);   /* no room */
    s.psk[0] = 0;
    CHECK(jb_plan_ap_on(&s, "wlan0", 11, st, 16) == -1);   /* no PSK: never an open AP */

    /* dry run: neither the journal nor the dry log (nor an error) holds the PSK */
    settings(&s);
    n = jb_plan_ap_on(&s, "wlan0", 11, st, 16);
    unlink(state);
    netctl_t *nc = nc_open(state, 1);
    CHECK(nc != NULL);
    if (!nc) return;
    int t = 0, ok = 0;
    char err[256] = "";
    CHECK(nc_submit(nc, st, n, 7) == 0);
    for (int i = 0; i < 100 && !nc_poll(nc, &t, &ok, err, sizeof err); i++) {}
    CHECK(ok == 1);
    const char *log = nc_dry_log(nc);
    CHECK(!strstr(log, PSK));
    CHECK(strstr(log, "wifi-sec.psk ******** ipv6.method disabled wifi.powersave 2\n") != NULL);
    char *j = slurp(state);
    CHECK(j && !strstr(j, PSK));
    CHECK(j && !strcmp(j, "iw dev ap0 del\nnmcli connection delete jumpbox-ap\n"));
    nc_set_undo_validator(nc, jb_undo_line_ok);
    CHECK(nc_undo_all(nc, 1) == 0);
    CHECK(strstr(nc_dry_log(nc), "nmcli connection delete jumpbox-ap\niw dev ap0 del\n") != NULL);

    nc_test_fail_at(1);   /* the connection add fails: error text is masked too */
    CHECK(nc_submit(nc, st, n, 8) == 0);
    for (int i = 0; i < 100 && !nc_poll(nc, &t, &ok, err, sizeof err); i++) {}
    CHECK(ok == 0 && !strstr(err, PSK));
    nc_test_fail_at(-1);
    nc_close(nc);
}

static void test_station_channel(void)
{
    CHECK(jb_station_channel("Interface wlan0\n\tifindex 3\n\twdev 0x1\n\taddr b8:27:eb:00:00:01\n"
                             "\tssid home\n\ttype managed\n\twiphy 0\n"
                             "\tchannel 11 (2462 MHz), width: 20 MHz, center1: 2462 MHz\n\ttxpower 31.00 dBm\n") == 11);
    CHECK(jb_station_channel("Interface wlan0\n\tifindex 3\n\ttype managed\n\twiphy 0\n\ttxpower 31.00 dBm\n") == 0);
    CHECK(jb_station_channel("") == 0);
}

static const char *const vlans[] = { "eth0.20", "eth0.30" };

static void test_nft_ruleset(void)
{
    jb_settings_t s;
    settings(&s);
    char r[4096];
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"eth0"}, 1, vlans, 2, r, sizeof r) > 0);
    CHECK(!strncmp(r, "table inet jumpbox\ndelete table inet jumpbox\ntable inet jumpbox {\n", 64));
    CHECK(!strstr(r, "policy drop"));   /* a drop policy would also drop other tables' forwarding */
    CHECK(strstr(r, "oifname \"eth0.20\" masquerade") != NULL);
    CHECK(strstr(r, "oifname \"eth0.30\" masquerade") != NULL);
    CHECK(strstr(r, "oifname \"eth0\" masquerade") != NULL);
    CHECK(strstr(r, "iifname \"ap0\" oifname \"eth0.20\" accept") != NULL);
    CHECK(strstr(r, "iifname \"ap0\" oifname \"eth0\" accept") != NULL);
    CHECK(strstr(r, "ct state established,related accept") != NULL);
    /* forward: nothing new into the hotspot; hotspot only to VLANs and the chosen uplink */
    /* ...nor between VLANs, wired and station: not an open router */
    CHECK(strstr(r, "\t\tiifname { \"eth0.20\", \"eth0.30\", \"eth0\", \"wlan0\" } ct state new drop\n") != NULL);
    CHECK(strstr(r, "type filter hook forward priority 0; policy accept;\n\t\tct state established,related accept\n"
                    "\t\tct state invalid drop\n\t\tiifname { \"eth0.20\", \"eth0.30\", \"eth0\", \"wlan0\" } ct state new drop\n") != NULL);
    /* only hotspot clients are NATed */
    CHECK(strstr(r, "\t\tip saddr 10.77.0.0/24 oifname \"eth0.20\" masquerade\n") != NULL);
    CHECK(strstr(r, "\t\tip saddr 10.77.0.0/24 oifname \"eth0.30\" masquerade\n") != NULL);
    CHECK(strstr(r, "\t\tip saddr 10.77.0.0/24 oifname \"eth0\" masquerade\n") != NULL);
    CHECK(!strstr(r, "\t\toifname"));   /* no masquerade without the saddr */
    CHECK(strstr(r, "iifname \"ap0\" oifname != { \"eth0.20\", \"eth0.30\", \"eth0\" } drop\n") != NULL);
    CHECK(!strstr(r, "oifname \"wlan0\" accept"));
    CHECK(!strstr(r, "iifname \"eth0.20\" oifname"));   /* no VLAN -> hotspot/WLAN accept */
    /* no input chain: the always-on guard (guard.c, test_guard) is the only input filter */
    CHECK(!strstr(r, "hook input") && !strstr(r, "dport") && count_of(r, "8780") == 0);
    CHECK(!strcmp(r + strlen(r) - 5, "\t}\n}\n"));

    s.internet_passthrough = 0;
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"eth0"}, 1, vlans, 2, r, sizeof r) > 0);
    CHECK(!strstr(r, "oifname \"eth0\" masquerade"));
    CHECK(!strstr(r, "oifname \"eth0\" accept"));
    CHECK(strstr(r, "oifname \"eth0.20\" masquerade") != NULL);
    /* NM's shared mode forwards+NATs on its own: hotspot -> eth0/wlan0 must be dropped explicitly */
    CHECK(strstr(r, "iifname \"ap0\" oifname != { \"eth0.20\", \"eth0.30\" } drop\n") != NULL);
    CHECK(!strstr(r, "hook input"));   /* regardless */
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"eth0"}, 1, vlans, 2, r, 64) == -1);   /* too small */
    static const char *const evil[] = { "eth0\" accept" };
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"eth0"}, 1, evil, 1, r, sizeof r) == -1);

    /* no VLANs, no uplink: the hotspot reaches nothing */
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", NULL, 0, NULL, 0, r, sizeof r) > 0);
    CHECK(strstr(r, "\t\tiifname \"ap0\" drop\n") != NULL);
    CHECK(strstr(r, "\t\tiifname { \"eth0\", \"wlan0\" } ct state new drop\n") != NULL);   /* forward */
    strcpy(s.subnet, "10.77.0.0/24 x");
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", NULL, 0, NULL, 0, r, sizeof r) == -1);   /* subnet goes in the text */
}

static void test_nft_uplink_wifi(void)
{
    jb_settings_t s;
    settings(&s);
    char r[4096];
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"wlan0"}, 1, vlans, 2, r, sizeof r) > 0);
    CHECK(strstr(r, "ip saddr 10.77.0.0/24 oifname \"wlan0\" masquerade") != NULL);
    CHECK(strstr(r, "\t\tiifname { \"eth0.20\", \"eth0.30\", \"wlan0\", \"eth0\" } ct state new drop\n") != NULL);
    CHECK(strstr(r, "iifname \"ap0\" oifname \"wlan0\" accept") != NULL);
    CHECK(strstr(r, "iifname \"ap0\" oifname != { \"eth0.20\", \"eth0.30\", \"wlan0\" } drop\n") != NULL);
    CHECK(!strstr(r, "oifname \"eth0\" accept") && !strstr(r, "oifname \"eth0\" masquerade"));
}

/* every uplink that is up gets NAT: the default route (NetworkManager's metric) may pick one the order didn't */
static void test_nft_every_up_uplink(void)
{
    jb_settings_t s;
    settings(&s);
    char r[4096];
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"bnep0", "wlan0", "eth0"}, 3, vlans, 2, r, sizeof r) > 0);
    for (int i = 0; i < 3; i++) {
        char m[96], a[64];
        const char *d = i == 0 ? "bnep0" : i == 1 ? "wlan0" : "eth0";
        snprintf(m, sizeof m, "\t\tip saddr 10.77.0.0/24 oifname \"%s\" masquerade\n", d);
        snprintf(a, sizeof a, "\t\tiifname \"ap0\" oifname \"%s\" accept\n", d);
        CHECK(strstr(r, m) != NULL && strstr(r, a) != NULL);
    }
    CHECK(strstr(r, "iifname \"ap0\" oifname != { \"eth0.20\", \"eth0.30\", \"bnep0\", \"wlan0\", \"eth0\" } drop\n") != NULL);
    /* nothing new forwarded in from any uplink: the phone-bt tether too, whatever its number; pan0 untouched */
    CHECK(strstr(r, "\t\tiifname { \"eth0.20\", \"eth0.30\", \"bnep0\", \"wlan0\", \"eth0\" } ct state new drop\n") != NULL);
    CHECK(strstr(r, "\t\tiifname \"bnep*\" ct state new drop\n") != NULL && !strstr(r, "pan0"));
    s.internet_passthrough = 0;   /* no NAT on any of them, and nothing forwarded to them; new inbound still dropped */
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"bnep0", "wlan0"}, 2, vlans, 2, r, sizeof r) > 0);
    CHECK(!strstr(r, "oifname \"bnep0\"") && !strstr(r, "oifname \"wlan0\""));
    CHECK(strstr(r, "\t\tiifname { \"eth0.20\", \"eth0.30\", \"bnep0\", \"wlan0\", \"eth0\" } ct state new drop\n") != NULL);
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"a", "b", "c", "d", "e"}, 5, vlans, 2, r, sizeof r) == -1);
}

/* nft takes the plan table, with VLANs and an uplink, and bare (jbweb/usbipd ports are the guard's now) */
static void test_nft_check(void)
{
    jb_settings_t s;
    settings(&s);
    char r[4096], path[128], cmd[200];
    CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){"eth0"}, 1, vlans, 2, r, sizeof r) > 0);
    if (access("/usr/sbin/nft", X_OK) || geteuid()) { printf("skip: nft -c (needs nft and root)\n"); return; }
    snprintf(path, sizeof path, "%s/rules.nft", dir);
    for (int k = 0; k < 2; k++) {   /* with VLANs and an uplink, and bare */
        if (k) CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", NULL, 0, NULL, 0, r, sizeof r) > 0);
        FILE *f = fopen(path, "w");
        CHECK(f != NULL);
        if (!f) return;
        fputs(r, f);
        fclose(f);
        snprintf(cmd, sizeof cmd, "nft -c -f %s", path);
        CHECK(system(cmd) == 0);
    }
}

static void test_undo_already_done(void)
{
    CHECK(nc_undo_already_done("nmcli", 10, ""));
    CHECK(nc_undo_already_done("iw", 237, "command failed: No such device (-19)\n"));
    CHECK(nc_undo_already_done("nft", 1, "Error: Could not process rule: No such file or directory\n"
                                         "delete table inet jumpbox\n^^^^^^^^^^^^^^^^^^^^^^^^^^\n"));
    CHECK(!nc_undo_already_done("nft", 1, "Error: Could not process rule: Operation not permitted\n"));
    CHECK(!nc_undo_already_done("iw", 1, ""));
    CHECK(!nc_undo_already_done("ip", 237, ""));
    CHECK(!nc_undo_already_done("nmcli", 1, ""));

    /* dry run: a replayed `iw dev ap0 del` that finds ap0 gone (exit 237) is done, not owed */
    FILE *f = fopen(state, "w");
    CHECK(f != NULL);
    if (!f) return;
    fputs("iw dev ap0 del\n", f);
    fclose(f);
    netctl_t *nc = nc_open(state, 1);
    CHECK(nc != NULL);
    if (!nc) return;
    nc_set_undo_validator(nc, NULL);   /* NULL keeps the default (LanProbe's): the line is dropped as tampered */
    CHECK(nc_replay_leftovers(nc) == -1);
    nc_close(nc);
    f = fopen(state, "w");
    if (f) { fputs("iw dev ap0 del\n", f); fclose(f); }
    nc = nc_open(state, 1);
    CHECK(nc != NULL);
    if (!nc) return;
    nc_set_undo_validator(nc, jb_undo_line_ok);
    nc_test_undo_exit_at(0, 237);
    CHECK(nc_replay_leftovers(nc) == 1);
    char *j = slurp(state);
    CHECK(j == NULL || !*j);
    nc_test_undo_exit_at(-1, 0);
    nc_close(nc);
}

static void test_plan_nft_apply(void)
{
    char line[600];
    CHECK(jb_plan_nft_apply("/run/jumpbox/rules.nft", st, 16) == 1);
    join(&st[0].do_, line, sizeof line);
    CHECK_STR(line, "nft -f /run/jumpbox/rules.nft");
    join(&st[0].undo, line, sizeof line);
    CHECK(st[0].undo_valid);
    CHECK_STR(line, "nft delete table inet jumpbox");
    CHECK(jb_plan_nft_apply("/run/x y", st, 16) == -1);
}

static void test_plan_forward(void)
{
    char line[600];
    CHECK(jb_plan_forward_on(st, 16) == 1);
    join(&st[0].do_, line, sizeof line);
    CHECK_STR(line, "sysctl -w net.ipv4.ip_forward=1");
    join(&st[0].undo, line, sizeof line);
    CHECK(st[0].undo_valid);
    CHECK_STR(line, "sysctl -w net.ipv4.ip_forward=0");
}

static void test_plan_arp_ignore(void)
{
    char line[600];
    CHECK(jb_plan_arp_ignore_on("wlan0", st, 16) == 1);
    join(&st[0].do_, line, sizeof line);
    CHECK_STR(line, "sysctl -w net.ipv4.conf.wlan0.arp_ignore=1");
    join(&st[0].undo, line, sizeof line);
    CHECK(st[0].undo_valid);
    CHECK_STR(line, "sysctl -e -w net.ipv4.conf.wlan0.arp_ignore=0");
    CHECK(jb_plan_arp_ignore_on("eth0", st, 0) == -1);
    CHECK(jb_plan_arp_ignore_on("all", st, 16) == -1);   /* interfaces only */
    CHECK(jb_plan_arp_ignore_on("default", st, 16) == -1);
    CHECK(jb_plan_arp_ignore_on("all.", st, 16) == -1);   /* sysctl reads '.' as '/' */
    CHECK(jb_plan_arp_ignore_on("a.b", st, 16) == -1);
}

static void test_plan_uplink(void)
{
    char line[600];
    CHECK(jb_plan_uplink_on("eth0", st, 16) == 2);
    join(&st[0].do_, line, sizeof line);
    CHECK_STR(line, "nmcli device set eth0 managed yes");
    join(&st[1].do_, line, sizeof line);
    CHECK_STR(line, "nmcli -w 20 device connect eth0");
    CHECK(!st[0].undo_valid && !st[1].undo_valid);
}

static void test_rejects(void)
{
    jb_settings_t s;
    settings(&s);
    char r[4096];
    static const char *const bad[] = { "wl an0", "wlan0;rm", "-wlan0", "", "abcdefghijklmnop", "eth0\"" };
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++) {
        CHECK(jb_plan_ap_on(&s, bad[i], 6, st, 16) == -1);
        CHECK(jb_plan_uplink_on(bad[i], st, 16) == -1);
        CHECK(jb_plan_arp_ignore_on(bad[i], st, 16) == -1);
        CHECK(jb_nft_ruleset(&s, "eth0", "wlan0", (const char *[]){bad[i]}, 1, vlans, 2, r, sizeof r) == -1);
        CHECK(jb_nft_ruleset(&s, "eth0", bad[i], (const char *[]){"eth0"}, 1, vlans, 2, r, sizeof r) == -1);
        CHECK(jb_nft_ruleset(&s, bad[i], "wlan0", (const char *[]){"eth0"}, 1, vlans, 2, r, sizeof r) == -1);
    }
    CHECK(jb_nft_ruleset(&s, NULL, "wlan0", (const char *[]){"eth0"}, 1, vlans, 2, r, sizeof r) == -1);   /* wired/station required */
    CHECK(jb_nft_ruleset(&s, "eth0", NULL, (const char *[]){"eth0"}, 1, vlans, 2, r, sizeof r) == -1);
    strcpy(s.psk, "short7");   /* WPA2: 8-63 */
    CHECK(jb_plan_ap_on(&s, "wlan0", 6, st, 16) == -1);
    memset(s.psk, 'a', 64);
    s.psk[63] = 0;
    CHECK(jb_plan_ap_on(&s, "wlan0", 6, st, 16) == 3);   /* 63 ok */
    strcpy(s.psk, "has space1");   /* netctl args cannot carry spaces */
    CHECK(jb_plan_ap_on(&s, "wlan0", 6, st, 16) == -1);
    strcpy(s.psk, "goodpass wifi-sec.key-mgmt none");   /* would inject nmcli properties */
    CHECK(jb_plan_ap_on(&s, "wlan0", 6, st, 16) == -1);
    settings(&s);
    strcpy(s.ssid, "a;b");
    CHECK(jb_plan_ap_on(&s, "wlan0", 6, st, 16) == -1);
}

static void test_undo_validator(void)
{
    jb_settings_t s;
    settings(&s);
    lan_config_t c;
    CHECK(config_parse("voice 20 10.20.0.250/24 10.20.0.1\ndata native dhcp\n", &c) == 0);
    char line[600];
    int seen = 0;
    for (int k = 0; k < 7; k++) {
        int n = k == 6 ? jb_plan_arp_ignore_on("eth0", st, 16)
              : k == 0 ? jb_plan_ap_on(&s, "wlan0", 6, st, 16)
              : k == 1 ? jb_plan_uplink_on("eth0", st, 16)
              : k == 2 ? jb_plan_forward_on(st, 16)
              : k == 3 ? jb_plan_nft_apply("/run/jumpbox/rules.nft", st, 16)
              : nc_plan_profile("eth0", "jumpbox-v-", &c.p[k - 4], st, 16);
        CHECK(n > 0);
        for (int i = 0; i < n; i++) {
            const char *a0 = st[i].do_.argv[0];
            CHECK(a0 && (!strcmp(a0, "nmcli") || !strcmp(a0, "ip") || !strcmp(a0, "sysctl") ||
                         !strcmp(a0, "nft") || !strcmp(a0, "iw")));
            if (!st[i].undo_valid) continue;
            join(&st[i].undo, line, sizeof line);
            CHECK(jb_undo_line_ok(line));
            if (!jb_undo_line_ok(line)) printf("  rejected plan undo: %s\n", line);
            seen++;
        }
    }
    CHECK(seen == 7);
    CHECK(jb_undo_line_ok("sysctl -w net.ipv4.conf.wlan0.arp_ignore=0"));      /* a state file from before 0.8.5 */
    CHECK(jb_undo_line_ok("sysctl -e -w net.ipv4.conf.eth0.arp_ignore=0"));   /* -e: eth0 gone in USB device mode is fine */
    CHECK(!jb_undo_line_ok("sysctl -e -w net.ipv4.conf.all.arp_ignore=0"));
    static const char *const bad[] = {
        "iw dev wlan0 del", "nft flush ruleset", "nft delete table inet other", "sysctl -w net.ipv4.ip_forward=1",
        "ip netns exec x sh", "nmcli connection delete jumpbox-ap2", "iw dev ap0 del ", "",
        "nmcli connection delete lanprobe-voice", "nmcli device set eth0 managed yes", "nmcli connection delete jumpbox-v-",
        "nmcli connection delete jumpbox-v-a.b", "nmcli connection delete jumpbox-v-a b", "nmcli connection delete jumpbox-v-x;y",
        "nmcli connection delete jumpbox-v-abcdefghijklmnopqrstuvwxyz",
        "sysctl -w net.ipv4.conf.eth0.arp_ignore=1", "sysctl -w net.ipv4.conf.all.arp_ignore=0",
        "sysctl -w net.ipv4.conf.default.arp_ignore=0", "sysctl -w net.ipv4.conf..arp_ignore=0",
        "sysctl -w net.ipv4.conf.eth0.rp_filter=0", "sysctl -w net.ipv4.conf.eth0.arp_ignore=0 ",
        "sysctl -w net.ipv4.conf.-x.arp_ignore=0", "sysctl -w net.ipv4.conf.a;b.arp_ignore=0",
        "sysctl -w net.ipv4.conf.abcdefghijklmnop.arp_ignore=0", "sysctl -w net.ipv4.conf.eth0.arp_ignore=00",
        "sysctl -w net.ipv4.conf.eth0.arp_announce=0", "sysctl -w net.ipv6.conf.eth0.arp_ignore=0",
        "sysctl -w net.ipv4.conf.all..arp_ignore=0", "sysctl -w net.ipv4.conf..default.arp_ignore=0",
        "sysctl -w net.ipv4.conf.a.b.arp_ignore=0", "sysctl -w net.ipv4.conf.eth0.20.arp_ignore=0",
    };
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++) {
        CHECK(!jb_undo_line_ok(bad[i]));
        if (jb_undo_line_ok(bad[i])) printf("  accepted: %s\n", bad[i]);
    }

    /* with the JumpBox validator a replay runs its lines; LanProbe's default drops them */
    FILE *f = fopen(state, "w");
    CHECK(f != NULL);
    if (!f) return;
    fputs("sysctl -w net.ipv4.ip_forward=0\nnft delete table inet jumpbox\nnft flush ruleset\n", f);
    fclose(f);
    netctl_t *nc = nc_open(state, 1);
    CHECK(nc != NULL);
    if (!nc) return;
    nc_set_undo_validator(nc, jb_undo_line_ok);
    CHECK(nc_replay_leftovers(nc) == -1);   /* the planted line is reported as tampered */
    CHECK_STR(nc_dry_log(nc), "nft delete table inet jumpbox\nsysctl -w net.ipv4.ip_forward=0\n");
    nc_close(nc);
}

static void test_exec_path(void)
{
    CHECK(!strcmp(nc_exec_path("nft"), "/usr/sbin/nft") || !strcmp(nc_exec_path("nft"), "/sbin/nft"));
    CHECK(!strcmp(nc_exec_path("iw"), "/usr/sbin/iw") || !strcmp(nc_exec_path("iw"), "/sbin/iw"));
}

int main(void)
{
    strcpy(dir, "/tmp/jb_plans_XXXXXX");
    if (!mkdtemp(dir)) { perror("mkdtemp"); return 1; }
    snprintf(state, sizeof state, "%s/state", dir);

    test_plan_ap();
    test_station_channel();
    test_nft_ruleset();
    test_nft_uplink_wifi();
    test_nft_every_up_uplink();
    test_nft_check();
    test_undo_already_done();
    test_plan_nft_apply();
    test_plan_forward();
    test_plan_arp_ignore();
    test_plan_uplink();
    test_rejects();
    test_undo_validator();
    test_exec_path();

    char cmd[160];
    snprintf(cmd, sizeof cmd, "rm -rf %s", dir);
    if (system(cmd)) {}
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    printf("test_plans: all passed\n");
    return 0;
}
