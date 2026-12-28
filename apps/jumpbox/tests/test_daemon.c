/* Unit tests for the jumpboxd core: dry netctl, fake clock, fake environment, in-process commands. */
#define _GNU_SOURCE
#include "../src/daemon/jbd.h"
#include "../src/daemon/links.h"
#include "../../lanprobe/src/lan/netctl.h"
#include "../src/common/ctl.h"
#include "net/net.h"

#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_STR(a, b) do { if (strcmp((a), (b))) { printf("FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); failures++; } } while (0)

/* ---- fake environment ---- */
static int f_link = 1, f_chan = 6, f_inet_eth = 1, f_inet_wlan = 1, f_clients = 1, f_reply = 1, f_ts = 0;
static int f_calls, f_inet_calls, f_eth_probes;   /* env calls that would touch the network (internet(NULL) only cancels) */
static int f_bnep;   /* bnep0 (the phone's Bluetooth tethering) is up */
static int e_link(const char *d) { f_calls++; return strcmp(d, "eth0") ? f_bnep : f_link; }
static int e_chan(const char *w) { (void)w; f_calls++; return f_chan; }
static int f_inet_pending;   /* the next N internet() calls are still connecting (-1) */
static int e_inet(const char *d) { if (!d) return 0; f_calls++; f_inet_calls++; f_eth_probes += !strcmp(d, "eth0"); if (f_inet_pending > 0) { f_inet_pending--; return -1; } return !strcmp(d, "eth0") ? f_inet_eth : f_inet_wlan; }
static const char *f_clients_list = "aa:bb:cc:00:00:01@10.77.0.10";
static int e_clients(char *list, size_t n) { f_calls++; snprintf(list, n, "%s", f_clients ? f_clients_list : ""); return f_clients; }
static int e_reply(int s, const char *g, const char *d) { (void)s; (void)g; (void)d; f_calls++; return f_reply; }
static int e_ts(void) { return f_ts; }
/* reach: a real child that writes f_reach_out, sleeps f_reach_sleep s and exits f_reach_code */
static const char *f_reach_out = "hello\n";
static int f_reach_code, f_reach_sleep, f_reach_trace = -1, f_reach_fail;
static char f_reach_ip[32], f_reach_dev[32];
static int e_reach(int trace, const char *ip, const char *dev, int *fd)
{
    int p[2];
    f_reach_trace = trace;
    snprintf(f_reach_ip, sizeof f_reach_ip, "%s", ip);
    snprintf(f_reach_dev, sizeof f_reach_dev, "%s", dev);
    if (f_reach_fail || pipe(p)) return -1;
    pid_t pid = fork();
    if (pid == 0) {
        close(p[0]);
        if (write(p[1], f_reach_out, strlen(f_reach_out)) < 0) _exit(9);
        sleep((unsigned)f_reach_sleep);
        _exit(f_reach_code);
    }
    close(p[1]);
    fcntl(p[0], F_SETFL, O_NONBLOCK);
    *fd = p[0];
    return pid;
}
/* nmcli and tailscale for the Wi-Fi tests: saved Phone and Work, Tailscale online when f_ts_online */
static int f_ts_online;
static const char *f_ts_addrs = "";   /* Self.Addrs entries in tailscale status */
static char f_con[32] = "Phone", f_runs[16384];
static int f_nft_fail;   /* the guard's `nft -f` fails */
static int f_ll;         /* eth0 holds the Links address (169.254.1.250/16) */
static int f_ts_pending; /* tailscale set / logout keep running until lk_test_finish */
static int f_phone_prof; /* a third saved network, Pixel: the phone's hotspot (uuid PU), in range */
#define PU "0b4c3c1e-1111-4222-8333-944455556666"
/* the preferred-order tests: saved Home, Shed and Van (Van joins through Home), all autoconnect but Van */
static int f_home, f_shed_range, f_shed_auto, f_shed_fail;
#define HU "11111111-1111-4111-8111-111111111111"
#define SU "22222222-2222-4222-8222-222222222222"
#define VU "33333333-3333-4333-8333-333333333333"
static int e_run_home(const char *all, char *out, size_t n)
{
    if (strstr(all, "UUID,TYPE"))
        snprintf(out, n, HU ":802-11-wireless\n" SU ":802-11-wireless\n" VU ":802-11-wireless\n%s",
                 f_phone_prof ? PU ":802-11-wireless\n" : "");
    else if (strstr(all, "connection show " HU))
        snprintf(out, n, "connection.id:Home\nconnection.uuid:" HU "\nconnection.autoconnect:yes\n802-11-wireless.ssid:Home\n\n"
                         "connection.id:Shed\nconnection.uuid:" SU "\nconnection.autoconnect:%s\n802-11-wireless.ssid:Shed\n\n"
                         "connection.id:Van\nconnection.uuid:" VU "\nconnection.autoconnect:no\n802-11-wireless.ssid:Van\n%s",
                 f_shed_auto ? "yes" : "no",
                 f_phone_prof ? "\nconnection.id:Pixel\nconnection.uuid:" PU "\nconnection.autoconnect:yes\n802-11-wireless.ssid:Pixel\n" : "");
    else if (strstr(all, "wifi list"))
        snprintf(out, n, " :Home:60:WPA2:6\n%s :Van:40:WPA2:6\n%s", f_shed_range ? " :Shed:50:WPA2:6\n" : "",
                 f_phone_prof ? " :Pixel:80:WPA2:6\n" : "");
    else if (strstr(all, "connection up uuid " SU) && f_shed_fail) {
        f_con[0] = 0;   /* NetworkManager leaves wlan0 disconnected */
        snprintf(out, n, "Error: Connection activation failed.\n");
        return 4;
    } else if (strstr(all, "connection up uuid "))
        snprintf(f_con, sizeof f_con, "%s", strstr(all, SU) ? "Shed" : strstr(all, VU) ? "Van" : strstr(all, PU) ? "Pixel" : "Home");
    else if (strstr(all, "DEVICE,TYPE,STATE,CONNECTION"))
        snprintf(out, n, "wlan0:wifi:%s:%s\n", f_con[0] ? "connected" : "disconnected", f_con);
    return 0;
}
static int e_run(char *const argv[], char *out, size_t n)
{
    char all[512] = "";
    for (int i = 0; argv[i]; i++) snprintf(all + strlen(all), sizeof all - strlen(all), "%s ", argv[i]);
    snprintf(f_runs + strlen(f_runs), sizeof f_runs - strlen(f_runs), "%s\n", all);
    out[0] = 0;
    if (f_home && strstr(all, "nmcli ")) return e_run_home(all, out, n);
    if (f_ts_pending && (strstr(all, "tailscale set ") || strstr(all, "tailscale logout "))) return LK_RUN_PENDING;
    if (strstr(all, "tailscale ping ")) {
        snprintf(out, n, "pong from p (100.64.0.9) via 192.0.2.7:41641 in 3ms\n");
        return 0;
    }
    if (f_nft_fail && strstr(all, "guard.nft")) {
        snprintf(out, n, "Error: Could not process rule: No such file or directory\n");
        return 1;
    }
    if (strstr(all, "ip addr replace 169.254.1.250/16 dev eth0 ")) f_ll = 1;
    if (strstr(all, "ip addr del 169.254.1.250/16 dev eth0 ")) f_ll = 0;
    if (strstr(all, "ip -o -4 addr show dev eth0 "))
        snprintf(out, n, "2: eth0    inet 198.51.100.20/24 brd 198.51.100.255 scope global eth0\\       valid_lft forever preferred_lft forever\n%s",
                 f_ll ? "2: eth0    inet 169.254.1.250/16 scope global eth0\\       valid_lft 1799sec preferred_lft 1799sec\n" : "");
    else if (strstr(all, "list table inet cp0_guard"))
        snprintf(out, n, "table inet cp0_guard {\n\tcounter drop_eth {\n\t\tpackets 7 bytes 420\n\t}\n}\n");
    else if (strstr(all, "tailscale status"))
        snprintf(out, n, "{\"BackendState\": \"Running\", \"Self\": {\"Online\": %s, \"Addrs\": [%s]}}",
                 f_ts_online ? "true" : "false", f_ts_addrs);
    else if (strstr(all, "DEVICE,TYPE,STATE,CONNECTION"))
        snprintf(out, n, "wlan0:wifi:connected:%s\n", f_con);
    else if (strstr(all, "UUID,TYPE"))
        snprintf(out, n, "u-phone:802-11-wireless\nu-work:802-11-wireless\n%s", f_phone_prof ? PU ":802-11-wireless\n" : "");
    else if (strstr(all, "connection show u-phone"))
        snprintf(out, n, "connection.id:Phone\nconnection.uuid:u-phone\nconnection.autoconnect-priority:10\n802-11-wireless.ssid:Phone\n\n"
                         "connection.id:Work\nconnection.uuid:u-work\nconnection.autoconnect-priority:5\n"
                         "802-11-wireless.ssid:Work Corp\n%s",
                 f_phone_prof ? "\nconnection.id:Pixel\nconnection.uuid:" PU "\n802-11-wireless.ssid:Pixel\n" : "");
    else if (strstr(all, "wifi list"))
        snprintf(out, n, " :Phone:70:WPA2:6\n :Work Corp:55:WPA2:6\n%s", f_phone_prof ? " :Pixel:80:WPA2:6\n" : "");
    else if (strstr(all, "connection up uuid " PU))
        snprintf(f_con, sizeof f_con, "Pixel");
    else if (strstr(all, "connection up uuid u-work"))
        snprintf(f_con, sizeof f_con, "Work");
    else if (strstr(all, "connection up uuid u-phone"))
        snprintf(f_con, sizeof f_con, "Phone");
    return 0;
}
static const jbd_env_t fake = { e_link, e_chan, e_inet, e_clients, e_reply, e_ts, e_reach, e_run };

static char root[64], etc[96], var[96], run[96], fwd[96], conf[96], netd[96], reply[16384];
static double now;

static void put_file(const char *dir, const char *name, const char *text)
{
    char p[160];
    snprintf(p, sizeof p, "%s/%s", dir, name);
    FILE *f = fopen(p, "w");
    if (!f) { perror(p); exit(1); }
    fputs(text, f);
    fclose(f);
}

/* the kernel's net.ipv4.conf.<dev>.arp_ignore */
static void put_arp(const char *dev, const char *v)
{
    char d[160];
    snprintf(d, sizeof d, "%s/%s", conf, dev);
    mkdir(conf, 0755);
    mkdir(d, 0755);
    put_file(d, "arp_ignore", v);
}

static char *slurp(const char *dir, const char *name)
{
    static char buf[32768];   /* the guard ruleset is past 8 KB */
    char p[160];
    snprintf(p, sizeof p, "%s/%s", dir, name);
    FILE *f = fopen(p, "r");
    if (!f) return NULL;
    buf[fread(buf, 1, sizeof buf - 1, f)] = 0;
    fclose(f);
    return buf;
}

static int exists(const char *dir, const char *name)
{
    char p[160];
    snprintf(p, sizeof p, "%s/%s", dir, name);
    return access(p, F_OK) == 0;
}

/* fresh dirs, default fake env; settings with a known PSK */
static void fresh(const char *conf, const char *profiles)
{
    char cmd[640];
    snprintf(cmd, sizeof cmd, "rm -rf %s/etc %s/var %s/run %s/net && mkdir -p %s/etc %s/var %s/run %s/net/bnep0", root, root,
             root, root, root, root, root, root);
    if (system(cmd)) exit(1);   /* net: /sys/class/net, bnep0 unbridged (up when f_bnep) */
    put_file(etc, "jumpbox.conf", conf ? conf : "ssid=JumpBox-TEST\npsk=Secr3tPassW0\n");
    if (profiles) put_file(etc, "profiles.conf", profiles);
    f_link = 1; f_chan = 6; f_inet_eth = 1; f_inet_wlan = 1; f_clients = 1; f_reply = 1; f_ts = 0; f_inet_pending = 0;
    f_bnep = f_phone_prof = f_home = f_shed_fail = 0;
    f_shed_range = f_shed_auto = 1;
    jbd_test_ssh(-1);
    f_reach_out = "hello\n"; f_reach_code = f_reach_sleep = f_reach_fail = 0;
    now = 1000;
    FILE *f = fopen(fwd, "w");   /* the kernel's ip_forward, off */
    if (!f) { perror(fwd); exit(1); }
    fputs("0\n", f);
    fclose(f);
    put_arp("eth0", "0\n");
    put_arp("wlan0", "0\n");
}

static jbd_t *open_jbd(void)
{
    jbd_test_env(&fake);
    jbd_t *j = jbd_open(etc, var, run, 1);
    if (!j) { printf("jbd_open failed\n"); exit(1); }
    return j;
}

static const char *cmd(jbd_t *j, const char *line)
{
    jbd_command(j, line, reply, sizeof reply);
    return reply;
}

/* value of key in the status line ("" if missing) */
static const char *field(jbd_t *j, const char *key)
{
    static char v[256];
    char k[40];
    cmd(j, "status");
    snprintf(k, sizeof k, " %s=", key);
    const char *p = strstr(reply, k);
    v[0] = 0;
    if (p) {
        p += strlen(k);
        size_t l = !strcmp(key, "err") ? strcspn(p, "\n") : strcspn(p, " \n");
        snprintf(v, sizeof v, "%.*s", (int)l, p);
    }
    return v;
}

/* tick at the current fake time until netctl is idle */
static void settle(jbd_t *j)
{
    for (int i = 0; i < 60; i++) {
        jbd_tick(j, now);
        if (!strcmp(field(j, "busy"), "0")) return;
    }
    printf("settle: still busy\n");
    failures++;
}

static void at(jbd_t *j, double t) { now = t; settle(j); }

static int count(const char *hay, const char *needle)
{
    int n = 0;
    for (const char *p = hay; (p = strstr(p, needle)); p++) n++;
    return n;
}

/* the needles appear in hay in this order */
static int in_order(const char *hay, const char *const *needles)
{
    for (; *needles; needles++) {
        const char *p = strstr(hay, *needles);
        if (!p) { printf("  missing/out of order: %s\n", *needles); return 0; }
        hay = p + strlen(*needles);
    }
    return 1;
}

static void test_on_off(void)
{
    fresh(NULL, "v20 20 10.20.0.250/24 10.20.0.1\n");
    jbd_t *j = open_jbd();
    at(j, now);
    CHECK_STR(cmd(j, "profile on v20"), "OK");
    CHECK_STR(cmd(j, "on"), "OK");
    settle(j);
    char nft[160];
    snprintf(nft, sizeof nft, "nft -f %s/rules.nft\n", run);
    /* per-interface ARP, then the firewall before forwarding, the AP and any VLAN */
    const char *const want[] = { "sysctl -w net.ipv4.conf.eth0.arp_ignore=1\n",
                                 "sysctl -w net.ipv4.conf.wlan0.arp_ignore=1\n", nft, "sysctl -w net.ipv4.ip_forward=1\n", "iw dev wlan0 interface add ap0 type __ap\n",
                                 "nmcli connection add type wifi ifname ap0 con-name jumpbox-ap save no mode ap ssid JumpBox-TEST "
                                 "wifi.band bg wifi.channel 6 ipv4.method shared ipv4.addresses 10.77.0.1/24 "
                                 "wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp wifi-sec.pmf disable ",
                                 "nmcli -w 20 connection up jumpbox-ap\n", "nmcli device set eth0 managed yes\n",
                                 "nmcli -w 20 device connect eth0\n", "nmcli -w 20 connection up jumpbox-v-v20\n", NULL };
    CHECK(in_order(jbd_dry_log(j), want));
    CHECK(count(jbd_dry_log(j), "nft -f ") == 1);   /* the VLAN was already in the first ruleset */
    CHECK(strstr(slurp(run, "rules.nft"), "oifname \"eth0.20\" masquerade") != NULL);
    CHECK(!strstr(jbd_dry_log(j), "Secr3tPassW0"));
    CHECK_STR(field(j, "ap"), "1");
    CHECK_STR(field(j, "routing"), "1");
    CHECK(exists(run, "eth0.lock"));
    struct stat st;
    char p[160];
    snprintf(p, sizeof p, "%s/rules.nft", run);
    CHECK(lstat(p, &st) == 0 && (st.st_mode & 0777) == 0640);
    CHECK(strstr(slurp(run, "rules.nft"), "oifname \"eth0\" masquerade") != NULL);

    size_t mark = strlen(jbd_dry_log(j));
    CHECK_STR(cmd(j, "off"), "OK");
    settle(j);
    CHECK_STR(jbd_dry_log(j) + mark, "nmcli connection delete jumpbox-v-v20\nnmcli connection delete jumpbox-ap\n"
                                     "iw dev ap0 del\nsysctl -w net.ipv4.ip_forward=0\nnft delete table inet jumpbox\n"
                                     "sysctl -e -w net.ipv4.conf.wlan0.arp_ignore=0\nsysctl -e -w net.ipv4.conf.eth0.arp_ignore=0\n");
    CHECK_STR(field(j, "ap"), "0");
    CHECK_STR(field(j, "routing"), "0");
    CHECK(!exists(run, "eth0.lock"));
    CHECK_STR(slurp(var, "state"), "");
    jbd_close(j);
}

static void test_ap_only_loads_nft(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    CHECK_STR(cmd(j, "ap on"), "OK");
    settle(j);
    const char *log = jbd_dry_log(j);
    CHECK(strstr(log, "interface add ap0") && strstr(log, "nft -f "));
    CHECK(!strstr(log, "ip_forward") && !strstr(log, "device connect eth0"));
    CHECK(!exists(run, "eth0.lock"));
    CHECK_STR(field(j, "routing"), "0");
    jbd_close(j);
}

static void test_start_replays_before_restore(void)
{
    fresh(NULL, NULL);
    put_file(var, "state", "sysctl -w net.ipv4.conf.eth0.arp_ignore=0\nnmcli connection delete jumpbox-v-old\nrm -rf /\n");
    put_file(var, "last", "ap=1\nrouting=0\nactive=\n");
    jbd_t *j = open_jbd();
    CHECK(strncmp(jbd_dry_log(j), "nmcli connection delete jumpbox-v-old\nsysctl -e -w net.ipv4.conf.eth0.arp_ignore=0\n", 83) == 0);   /* pre-0.8.5 line gets -e */
    CHECK(!strstr(jbd_dry_log(j), "rm -rf"));
    at(j, now);
    const char *const want[] = { "nmcli connection delete jumpbox-v-old\n", "iw dev wlan0 interface add ap0", NULL };
    CHECK(in_order(jbd_dry_log(j), want));
    CHECK_STR(field(j, "ap"), "1");
    CHECK_STR(field(j, "routing"), "0");
    jbd_close(j);
}

static const char *const RADIOS = "epmp_ap 30 10.0.0.250/24 10.0.0.1\n"
                                  "epmp_sm 40 10.0.0.251/24 10.0.0.2\n"
                                  "v20 20 10.20.0.250/24 10.20.0.1\n"
                                  "hot 50 10.77.0.5/24 10.77.0.1\n"
                                  "dh native dhcp\n";

static void test_profile_on_clash(void)
{
    fresh(NULL, RADIOS);
    jbd_t *j = open_jbd();
    CHECK_STR(cmd(j, "profile on epmp_ap"), "OK");
    CHECK_STR(cmd(j, "profile on epmp_sm"), "ERR 10.0.0.0/24 already on VLAN 30");
    CHECK_STR(cmd(j, "profile on hot"), "ERR 10.77.0.0/24 overlaps the hotspot");
    CHECK_STR(cmd(j, "profile on nope"), "ERR no such profile");
    CHECK_STR(cmd(j, "profile off epmp_ap"), "OK");
    CHECK_STR(cmd(j, "profile on epmp_sm"), "OK");
    CHECK_STR(cmd(j, "set subnet 10.0.0.0/24"), "ERR subnet overlaps profile epmp_sm");
    jbd_close(j);
}

static void test_profile_add_del(void)
{
    fresh(NULL, "# mine\nv20 20 10.20.0.250/24 10.20.0.1\n");
    jbd_t *j = open_jbd();
    CHECK_STR(cmd(j, "profile add x1 50 10.50.0.2/24 10.50.0.1"), "OK");
    CHECK_STR(slurp(etc, "profiles.conf"), "# mine\nv20 20 10.20.0.250/24 10.20.0.1\nx1 50 10.50.0.2/24 10.50.0.1\n");
    CHECK(strncmp(cmd(j, "profile add x1 51 dhcp"), "ERR", 3) == 0);
    CHECK(strncmp(cmd(j, "profile add x2 5000 dhcp"), "ERR", 3) == 0);
    CHECK(strncmp(cmd(j, "profile add dns_name example.org"), "ERR", 3) == 0);
    CHECK_STR(cmd(j, "profiles"), "OK v20:20:10.20.0.250/24:off,x1:50:10.50.0.2/24:off");
    CHECK_STR(cmd(j, "profile on x1"), "OK");
    CHECK_STR(cmd(j, "profile del x1"), "ERR turn it off first");
    CHECK_STR(cmd(j, "profile off x1"), "OK");
    CHECK_STR(cmd(j, "profile del x1"), "OK");
    CHECK_STR(cmd(j, "profile del x1"), "ERR no such profile");
    CHECK_STR(slurp(etc, "profiles.conf"), "# mine\nv20 20 10.20.0.250/24 10.20.0.1\n");
    jbd_close(j);
}

static void test_idle_off(void)
{
    fresh(NULL, NULL);
    f_clients = 0;
    jbd_t *j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    at(j, 1000 + 29 * 60);
    CHECK_STR(field(j, "ap"), "1");
    at(j, 1000 + 30 * 60 + 10);
    CHECK_STR(field(j, "ap"), "0");
    CHECK_STR(field(j, "routing"), "0");
    CHECK(strstr(slurp(var, "last"), "ap=0\nrouting=0\n") != NULL);
    jbd_close(j);

    /* idle-off in the tick that also starts a 60 s round: no probe once off */
    fresh(NULL, NULL);
    f_clients = 0;
    j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    f_inet_calls = 0;
    jbd_tick(j, 1000 + 30 * 60);   /* a multiple of 60 s and of 10 s after the first round */
    CHECK_STR(field(j, "ap"), "0");
    CHECK(f_inet_calls == 0);
    settle(j);
    CHECK(f_inet_calls == 0);
    jbd_close(j);

    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\ntailscale=1\n", NULL);
    f_clients = 0; f_ts = 1;
    j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    f_clients = 2;   /* a client resets the timer */
    at(j, 1000 + 20 * 60);
    CHECK_STR(field(j, "clients"), "2");
    f_clients = 0;
    at(j, 1000 + 45 * 60);
    CHECK_STR(field(j, "ap"), "1");
    at(j, 1000 + 50 * 60 + 20);
    CHECK_STR(field(j, "ap"), "0");
    CHECK_STR(field(j, "routing"), "1");
    CHECK(exists(run, "eth0.lock"));
    jbd_close(j);
}

static void test_eth_replug_reapplies(void)
{
    fresh(NULL, RADIOS);
    jbd_t *j = open_jbd();
    cmd(j, "profile on v20");
    cmd(j, "on");
    at(j, 1000);
    const char *up = "nmcli -w 20 connection up jumpbox-v-v20\n";
    CHECK(count(jbd_dry_log(j), up) == 1);
    CHECK(count(jbd_dry_log(j), "nmcli connection add type vlan con-name jumpbox-v-v20") == 1);
    f_link = 0;
    at(j, 1010);
    f_link = 1;
    at(j, 1020);
    at(j, 1030);
    at(j, 1040);
    CHECK(count(jbd_dry_log(j), up) == 2);
    CHECK(count(jbd_dry_log(j), "nmcli connection add type vlan") == 1);   /* NM keeps it: no duplicate */
    CHECK(count(jbd_dry_log(j), "nmcli -w 20 device connect eth0") == 2);
    CHECK(strstr(slurp(run, "rules.nft"), "oifname \"eth0.20\" masquerade") != NULL);
    jbd_close(j);
}

static void test_status_contract(void)
{
    fresh(NULL, RADIOS);
    jbd_t *j = open_jbd();
    cmd(j, "status");
    CHECK(strncmp(reply, "OK ", 3) == 0);
    const char *keys[] = { "ap", "routing", "busy", "ssid", "channel", "clients", "uplink", "internet", "tailscale",
                           "profiles", "clients_list", "phone_bt", "phone_hs", "usb", "wifi_radio", "bt_radio", "err", NULL };
    const char *p = reply + 3;
    for (int i = 0; keys[i]; i++) {
        size_t l = strlen(keys[i]);
        CHECK(strncmp(p, keys[i], l) == 0 && p[l] == '=');
        if (!strcmp(keys[i], "err")) break;
        p = strchr(p, ' ');
        if (!p) { CHECK(0); break; }
        p++;
    }
    CHECK_STR(reply, "OK ap=0 routing=0 busy=0 ssid=JumpBox-TEST channel=0 clients=0 uplink=none internet=0 "
                     "tailscale=off profiles=- clients_list=- phone_bt=- phone_hs=- usb=- wifi_radio=1 bt_radio=1 err=-");
    cmd(j, "profile on v20");
    cmd(j, "on");
    at(j, 1000);
    CHECK_STR(cmd(j, "status"), "OK ap=1 routing=1 busy=0 ssid=JumpBox-TEST channel=6 clients=1 uplink=wired internet=1 "
                                "tailscale=off profiles=v20:20:10.20.0.250/24:down "
                                "clients_list=aa:bb:cc:00:00:01@10.77.0.10 phone_bt=- phone_hs=- usb=- wifi_radio=1 bt_radio=1 err=-");
    at(j, 1010);   /* the first ping's reply arrives by the next round */
    CHECK_STR(field(j, "profiles"), "v20:20:10.20.0.250/24:up");
    f_reply = 0;
    at(j, 1020);
    CHECK_STR(field(j, "profiles"), "v20:20:10.20.0.250/24:down");
    f_ts = 1;
    CHECK_STR(cmd(j, "set tailscale 1"), "OK");
    CHECK_STR(field(j, "tailscale"), "on");
    f_ts = 0;
    CHECK_STR(field(j, "tailscale"), "missing");
    jbd_close(j);
}

static void test_channel_follow(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    CHECK_STR(field(j, "channel"), "6");
    f_chan = 11;
    size_t mark = strlen(jbd_dry_log(j));
    at(j, 1010);
    at(j, 1020);
    at(j, 1030);
    const char *log = jbd_dry_log(j) + mark;
    CHECK(count(log, "wifi.channel") == 0);   /* the station has to stay on 11 for 30 s first */
    CHECK_STR(field(j, "channel"), "6");
    at(j, 1040);
    log = jbd_dry_log(j) + mark;
    const char *const want[] = { "nmcli connection delete jumpbox-ap\n", "iw dev ap0 del\n",
                                 "iw dev wlan0 interface add ap0", "wifi.channel 11 ", "connection up jumpbox-ap", NULL };
    CHECK(in_order(log, want));
    CHECK(count(log, "wifi.channel") == 1);
    CHECK_STR(field(j, "channel"), "11");
    CHECK_STR(field(j, "err"), "AP moved to channel 11");
    f_chan = 0;   /* station lost: the AP stays where it is */
    at(j, 1050);
    CHECK_STR(field(j, "channel"), "11");
    CHECK(count(jbd_dry_log(j), "wifi.channel") == 2);
    jbd_close(j);
}

/* remaking ap0 knocks wlan0 off and it may rejoin through another BSSID on another channel: a station that roams
 * every tick never moves the AP, and real moves are at least 5 minutes apart (cp0 restarted its AP every 10 s) */
static void test_channel_hold(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    CHECK_STR(field(j, "channel"), "6");
    size_t mark = strlen(jbd_dry_log(j));
    for (int t = 1010; t <= 1200; t += 10) {
        f_chan = (t / 10) % 2 ? 11 : 1;
        at(j, t);
    }
    CHECK(count(jbd_dry_log(j) + mark, "wifi.channel") == 0);
    CHECK_STR(field(j, "channel"), "6");
    f_chan = 11;   /* settles at 1210 */
    for (int t = 1210; t <= 1240; t += 10) at(j, t);
    CHECK_STR(field(j, "channel"), "11");
    CHECK(count(jbd_dry_log(j) + mark, "wifi.channel") == 1);
    f_chan = 1;    /* a real roam right after: settled at 1280, but held until 1240 + 300 */
    for (int t = 1250; t <= 1530; t += 10) at(j, t);
    CHECK_STR(field(j, "channel"), "11");
    CHECK(count(jbd_dry_log(j) + mark, "wifi.channel") == 1);
    at(j, 1540);
    CHECK_STR(field(j, "channel"), "1");
    CHECK(count(jbd_dry_log(j) + mark, "wifi.channel") == 2);
    jbd_close(j);
}

static void test_uplink_auto(void)
{
    fresh(NULL, NULL);
    f_inet_eth = 0;
    jbd_t *j = open_jbd();
    at(j, 1000);   /* uplink known before on */
    cmd(j, "on");
    at(j, 1000);
    const char *r = slurp(run, "rules.nft");   /* eth0's cable is in but no internet: never forwarded to (a LAN) */
    CHECK(strstr(r, "oifname \"wlan0\" masquerade") && !strstr(r, "oifname \"eth0\""));
    CHECK_STR(field(j, "uplink"), "wifi");
    f_inet_eth = 1;
    at(j, 1030);   /* not re-evaluated before 60 s */
    CHECK_STR(field(j, "uplink"), "wifi");
    at(j, 1060);
    r = slurp(run, "rules.nft");
    CHECK(strstr(r, "oifname \"eth0\" masquerade") && strstr(r, "oifname \"wlan0\" masquerade"));
    CHECK_STR(field(j, "uplink"), "wired");
    CHECK(strstr(r, "\t\tiifname \"ap0\" oifname \"eth0\" accept\n") != NULL);   /* internet on eth0: both get NAT */
    CHECK(count(jbd_dry_log(j), "nft -f ") == 2);
    CHECK_STR(cmd(j, "set uplink wifi"), "OK");   /* the order becomes "wifi": eth0 is no uplink, never forwarded to */
    at(j, 1061);
    CHECK_STR(field(j, "uplink"), "wifi");
    CHECK(count(jbd_dry_log(j), "nft -f ") == 3);
    CHECK(!strstr(slurp(run, "rules.nft"), "oifname \"eth0\""));
    CHECK_STR(cmd(j, "set internet_passthrough 0"), "OK");
    at(j, 1062);
    CHECK(!strstr(slurp(run, "rules.nft"), "masquerade"));
    jbd_close(j);
}

/* a cable moved from an internet port to a device LAN: no NAT onto eth0 from the link's edge until a new probe passes */
static void test_eth_moved_no_nat(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    CHECK(strstr(slurp(run, "rules.nft"), "oifname \"eth0\" masquerade") != NULL);
    f_link = 0;   /* unplugged */
    at(j, 1010);
    CHECK(!strstr(slurp(run, "rules.nft"), "oifname \"eth0\""));
    f_link = 1, f_inet_eth = 0;   /* into a LAN port: probed at once, no internet */
    at(j, 1020);
    CHECK(!strstr(slurp(run, "rules.nft"), "oifname \"eth0\""));
    f_inet_eth = 1;   /* the LAN gains internet: still nothing until the next probe passes */
    at(j, 1030);
    CHECK(!strstr(slurp(run, "rules.nft"), "oifname \"eth0\""));
    at(j, 1080);
    CHECK(strstr(slurp(run, "rules.nft"), "\t\tiifname \"ap0\" oifname \"eth0\" accept\n") != NULL);
    cmd(j, "routing off");   /* routing off forgets the probe too */
    at(j, 1081);
    CHECK(!strstr(slurp(run, "rules.nft"), "oifname \"eth0\""));
    jbd_close(j);
}

/* the internet probe is asked again on later ticks while it is connecting: no tick ever waits for it */
static void test_internet_nonblocking(void)
{
    fresh(NULL, NULL);
    f_inet_pending = 3;
    jbd_t *j = open_jbd();
    cmd(j, "on");   /* off, nothing is probed; eth0 only with routing */
    now = 1000;
    for (int i = 0; i < 3; i++) {
        jbd_tick(j, now);
        CHECK_STR(field(j, "uplink"), "none");
        CHECK_STR(field(j, "internet"), "0");
    }
    jbd_tick(j, now);
    CHECK_STR(field(j, "uplink"), "wired");
    CHECK_STR(field(j, "internet"), "1");
    f_inet_eth = 0;
    f_inet_wlan = 1;
    f_inet_pending = 2;   /* next round: eth0 answers late, then Wi-Fi is the uplink */
    for (int i = 0; i < 3; i++) jbd_tick(j, now = 1060 + i);
    CHECK_STR(field(j, "uplink"), "wifi");
    CHECK_STR(field(j, "internet"), "1");
    jbd_close(j);
}

static int open_fds(void)
{
    int n = 0;
    DIR *d = opendir("/proc/self/fd");
    if (!d) return -1;
    while (readdir(d)) n++;
    closedir(d);
    return n;
}

static int probe_wait(const char *dev)
{
    int r = -1;
    for (int i = 0; i < 200 && (r = jbd_test_real_internet(dev)) < 0; i++) usleep(10000);
    return r;
}

/* the real probe's bookkeeping, against a listener on lo: cancel and expiry leave no socket behind, and a
 * probe asked about long after its limit is started again instead of reporting an old connect */
static void test_real_internet_probe(void)
{
    struct sockaddr_in a = { .sin_family = AF_INET };
    socklen_t al = sizeof a;
    inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
    int l = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0), f[2];
    CHECK(!bind(l, (struct sockaddr *)&a, sizeof a) && !listen(l, 0) && !getsockname(l, (struct sockaddr *)&a, &al));
    jbd_test_internet_target("127.0.0.1", ntohs(a.sin_port), 0.3);
    int base = open_fds();
    CHECK(probe_wait("lo") == 1);   /* listening: connects */
    CHECK(open_fds() == base);
    close(accept(l, NULL, NULL));

    for (int i = 0; i < 2; i++) {   /* fill the accept queue: the probe's SYNs are dropped, it stays pending */
        f[i] = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
        CHECK(connect(f[i], (struct sockaddr *)&a, sizeof a) == 0 || errno == EINPROGRESS);
    }
    usleep(50000);
    base = open_fds();
    CHECK(jbd_test_real_internet("lo") == -1);
    CHECK(open_fds() == base + 1);
    CHECK(jbd_test_real_internet(NULL) == 0);   /* cancel */
    CHECK(open_fds() == base);

    CHECK(jbd_test_real_internet("lo") == -1);   /* pending, then it completes (SYN retransmit at ~1 s) */
    CHECK(listen(l, 16) == 0);
    for (int c; (c = accept(l, NULL, NULL)) >= 0;) close(c);
    usleep(1500000);   /* well past limit + limit: stale */
    for (int c; (c = accept(l, NULL, NULL)) >= 0;) close(c);
    close(l);   /* the port is closed now: a fresh probe is refused */
    close(f[0]);
    close(f[1]);
    CHECK(open_fds() == base - 3 + 1);   /* the stale probe is still held */
    CHECK(probe_wait("lo") == 0);
    CHECK(open_fds() == base - 3);
    jbd_test_internet_target("1.1.1.1", 443, 2);
}

/* ssid / psk / subnet changed while on: the AP is removed and made again with the new values, nft follows the subnet */
static void test_settings_reapply_ap(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    size_t mark = strlen(jbd_dry_log(j));
    CHECK_STR(cmd(j, "set psk N3wPassword9"), "OK");
    CHECK_STR(field(j, "busy"), "1");
    at(j, 1001);
    const char *log = jbd_dry_log(j) + mark;
    const char *const want[] = { "nmcli connection delete jumpbox-ap\n", "iw dev ap0 del\n", "interface add ap0",
                                 "wifi-sec.psk ********", "connection up jumpbox-ap\n", NULL };
    CHECK(in_order(log, want));
    CHECK(!strstr(jbd_dry_log(j), "N3wPassword9"));
    CHECK(!strstr(log, "nft -f "));
    CHECK_STR(field(j, "ap"), "1");

    mark = strlen(jbd_dry_log(j));
    CHECK_STR(cmd(j, "set subnet 10.88.0.0/24"), "OK");
    at(j, 1002);
    log = jbd_dry_log(j) + mark;
    CHECK(count(log, "nmcli connection delete jumpbox-ap\n") == 1 && count(log, "ipv4.addresses 10.88.0.1/24") == 1);
    CHECK(count(log, "nft -f ") == 1);
    CHECK(strstr(slurp(run, "rules.nft"), "10.88.0.0/24") != NULL);

    mark = strlen(jbd_dry_log(j));
    CHECK_STR(cmd(j, "set ssid JumpBox-NEW"), "OK");
    at(j, 1003);
    CHECK(count(jbd_dry_log(j) + mark, "ssid JumpBox-NEW") == 1);
    CHECK_STR(field(j, "ssid"), "JumpBox-NEW");
    jbd_close(j);
}

static void test_user_off_stays_off(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    cmd(j, "off");
    at(j, 1001);
    jbd_close(j);
    j = open_jbd();
    at(j, 2000);
    at(j, 2100);
    CHECK_STR(jbd_dry_log(j), "");
    CHECK_STR(field(j, "ap"), "0");
    jbd_close(j);
}

static void test_close_undoes(void)
{
    fresh(NULL, RADIOS);
    jbd_t *j = open_jbd();
    cmd(j, "profile on v20");
    cmd(j, "on");
    at(j, 1000);
    CHECK(strlen(slurp(var, "state")) > 0);
    jbd_close(j);   /* systemd stop */
    CHECK_STR(slurp(var, "state"), "");
    CHECK_STR(slurp(var, "last"), "ap=0\nrouting=0\nactive=v20\n");
    CHECK(!exists(run, "eth0.lock"));
    /* start_on_boot: back on with the saved profiles */
    put_file(etc, "jumpbox.conf", "ssid=JumpBox-TEST\npsk=Secr3tPassW0\nstart_on_boot=1\n");
    j = open_jbd();
    at(j, 2000);
    CHECK_STR(field(j, "ap"), "1");
    CHECK_STR(field(j, "routing"), "1");
    CHECK(count(jbd_dry_log(j), "connection up jumpbox-v-v20") == 1);
    jbd_close(j);
}

static void test_psk_refused(void)
{
    fresh("ssid=JumpBox-TEST\npsk=\n", NULL);   /* unreadable conf: no usable PSK */
    jbd_t *j = open_jbd();
    CHECK(strncmp(field(j, "err"), "jumpbox.conf", 12) == 0);
    CHECK(strncmp(cmd(j, "on"), "ERR", 3) == 0);
    CHECK(strncmp(cmd(j, "ap on"), "ERR", 3) == 0);
    CHECK_STR(field(j, "ap"), "0");
    CHECK_STR(cmd(j, "get psk"), "OK ");   /* empty psk (failed load) stays empty, not "-" */
    CHECK_STR(cmd(j, "set psk Abcdefgh1"), "OK");
    CHECK_STR(cmd(j, "get psk"), "OK Abcdefgh1");
    CHECK(strstr(slurp(etc, "jumpbox.conf"), "psk=Abcdefgh1\n") != NULL);
    CHECK_STR(cmd(j, "ap on"), "OK");
    CHECK_STR(cmd(j, "get phone_bt"), "OK -");
    CHECK_STR(cmd(j, "set phone_bt AA:BB:CC:DD:EE:FF"), "OK");
    CHECK_STR(cmd(j, "get phone_bt"), "OK aa:bb:cc:dd:ee:ff");
    CHECK_STR(cmd(j, "set phone_bt -"), "OK");
    CHECK_STR(cmd(j, "get phone_bt"), "OK -");
    CHECK_STR(cmd(j, "set phone_hotspot 12345678-1234-1234-1234-123456789abc"), "OK");
    CHECK_STR(cmd(j, "set phone_hotspot -"), "OK");
    CHECK_STR(cmd(j, "get phone_hotspot"), "OK -");
    CHECK_STR(cmd(j, "get web_name"), "OK -");
    CHECK_STR(cmd(j, "set web_name Van"), "OK");
    CHECK_STR(cmd(j, "get web_name"), "OK van");
    CHECK_STR(cmd(j, "set web_name -"), "OK");
    CHECK_STR(cmd(j, "get web_name"), "OK -");
    CHECK_STR(cmd(j, "set uplink_order wifi"), "OK");
    CHECK_STR(cmd(j, "get uplink_order"), "OK wifi");
    CHECK_STR(cmd(j, "set uplink_order -"), "OK");
    CHECK_STR(cmd(j, "get uplink_order"), "OK ethernet,wifi,phone-hotspot,phone-bt");
    CHECK_STR(cmd(j, "get tabs"), "OK -");   /* unset: every available tab */
    CHECK_STR(cmd(j, "set tabs ts,bogus,status"), "OK");
    CHECK_STR(cmd(j, "get tabs"), "OK conn,ts,status,settings");
    CHECK_STR(cmd(j, "set tabs -"), "OK");
    CHECK_STR(cmd(j, "get tabs"), "OK -");
    CHECK_STR(cmd(j, "set tabs conn,status,ports,wifi,ts,join,vlans,settings"), "OK");
    CHECK_STR(cmd(j, "get tabs"), "OK conn,status,ports,wifi,ts,join,vlans,settings");   /* exact: hides CYD / Mesh */
    CHECK(strncmp(cmd(j, "set phone_bt zz"), "ERR", 3) == 0);
    CHECK_STR(cmd(j, "set ssid bad ssid"), "ERR ssid must be 1-32 characters from A-Z a-z 0-9 . _ / : = -");
    CHECK_STR(cmd(j, "bogus"), "ERR unknown command");
    jbd_close(j);
}

static void test_ap_backoff(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    const char *add = "interface add ap0";
    at(j, 1000);
    nc_test_fail_at(3);   /* steps 0-1 arp_ignore, 2 the firewall, 3 the AP */
    cmd(j, "ap on");
    at(j, 1000);
    CHECK(count(jbd_dry_log(j), add) == 1);
    CHECK(strncmp(field(j, "err"), "AP start failed", 15) == 0);
    at(j, 1010);
    at(j, 1020);
    CHECK(count(jbd_dry_log(j), add) == 1);   /* no tight retry */
    nc_test_fail_at(0);
    at(j, 1031);
    CHECK(count(jbd_dry_log(j), add) == 2);
    at(j, 1100);
    CHECK(count(jbd_dry_log(j), add) == 2);
    nc_test_fail_at(0);
    at(j, 1031 + 121);
    CHECK(count(jbd_dry_log(j), add) == 3);
    CHECK_STR(field(j, "ap"), "0");   /* gave up */
    CHECK(strstr(field(j, "err"), "gave up") != NULL);
    at(j, 3000);
    CHECK(count(jbd_dry_log(j), add) == 3);
    nc_test_fail_at(-1);
    CHECK_STR(cmd(j, "ap on"), "OK");   /* the user asks again */
    at(j, 3001);
    CHECK(count(jbd_dry_log(j), add) == 4);
    CHECK_STR(field(j, "ap"), "1");
    jbd_close(j);
}

static void test_tailscale(void)
{
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\ntailscale=1\n", RADIOS);
    f_ts = 1;
    jbd_t *j = open_jbd();
    cmd(j, "profile on v20");
    cmd(j, "profile on epmp_ap");
    cmd(j, "profile on dh");
    cmd(j, "on");
    at(j, 1000);
    CHECK(count(jbd_dry_log(j), "tailscale set --advertise-routes=10.20.0.0/24,10.0.0.0/24\n") == 1);
    cmd(j, "off");
    at(j, 1001);
    CHECK(count(jbd_dry_log(j), "tailscale set --advertise-routes=\n") == 2);   /* at start, then at off */
    jbd_close(j);

    /* a restart after a crash clears routes the old run may have left */
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\ntailscale=1\n", RADIOS);
    f_ts = 1;
    j = open_jbd();
    at(j, 1000);
    at(j, 1001);
    CHECK_STR(jbd_dry_log(j), "tailscale set --advertise-routes=\n");

    /* a failed set is retried, at most once a minute */
    cmd(j, "profile on v20");
    cmd(j, "on");
    at(j, 1002);
    CHECK(count(jbd_dry_log(j), "tailscale set --advertise-routes=10.20.0.0/24\n") == 1);
    size_t mark = strlen(jbd_dry_log(j));
    nc_test_fail_at(0);
    CHECK_STR(cmd(j, "set tailscale 0"), "OK");
    at(j, 1003);
    CHECK(count(jbd_dry_log(j) + mark, "tailscale set --advertise-routes=\n") == 1);
    CHECK(strncmp(field(j, "err"), "tailscale", 9) == 0);
    at(j, 1030);
    at(j, 1050);
    CHECK(count(jbd_dry_log(j) + mark, "tailscale set --advertise-routes=\n") == 1);
    at(j, 1064);
    CHECK(count(jbd_dry_log(j) + mark, "tailscale set --advertise-routes=\n") == 2);
    at(j, 1200);
    CHECK(count(jbd_dry_log(j) + mark, "tailscale set") == 2);   /* done: not again */
    jbd_close(j);

    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\ntailscale=1\n", RADIOS);   /* not installed: never run */
    j = open_jbd();
    cmd(j, "profile on v20");
    cmd(j, "on");
    at(j, 1000);
    CHECK(!strstr(jbd_dry_log(j), "tailscale"));
    jbd_close(j);
}

static void test_clients_list(void)
{
    const char *dump = "Station aa:bb:cc:00:00:01 (on ap0)\n"
                       "\tinactive time:\t1200 ms\n\trx bytes:\t31337\n\tsignal:  \t-48 dBm\n"
                       "\tauthorized:\tyes\n"
                       "Station AA:BB:CC:00:00:02 (on ap0)\n"
                       "\tinactive time:\t40 ms\n\tconnected time:\t65 seconds\n"
                       "Station aa:bb:cc:00:00:03 (on ap0)\n";
    const char *arp = "IP address       HW type     Flags       HW address            Mask     Device\n"
                      "10.77.0.10       0x1         0x2         aa:bb:cc:00:00:01     *        ap0\n"
                      "198.51.100.9     0x1         0x2         aa:bb:cc:00:00:03     *        wlan0\n"
                      "10.77.0.66       0x1         0x0         aa:bb:cc:00:00:03     *        ap0\n";
    const char *leases = "1764200000 aa:bb:cc:00:00:02 10.77.0.20 phone 01:aa:bb:cc:00:00:02\n"
                         "1764200000 aa:bb:cc:00:00:09 10.77.0.99 gone *\n";
    char out[256];
    /* arp first (complete entries on ap0 only), then the DHCP leases, else "-" */
    CHECK(jbd_clients_list(dump, arp, leases, out, sizeof out) == 3);
    CHECK_STR(out, "aa:bb:cc:00:00:01@10.77.0.10,aa:bb:cc:00:00:02@10.77.0.20,aa:bb:cc:00:00:03@-");
    CHECK(jbd_clients_list(dump, "", "", out, sizeof out) == 3);
    CHECK_STR(out, "aa:bb:cc:00:00:01@-,aa:bb:cc:00:00:02@-,aa:bb:cc:00:00:03@-");
    CHECK(jbd_clients_list(dump, arp, leases, out, 40) == 3);   /* whole entries only; the count stays */
    CHECK_STR(out, "aa:bb:cc:00:00:01@10.77.0.10");
    CHECK(jbd_clients_list("", arp, leases, out, sizeof out) == 0 && !out[0]);
    CHECK(jbd_clients_list(NULL, NULL, NULL, out, sizeof out) == 0 && !out[0]);
    CHECK(jbd_clients_list("Station bad;mac (on ap0)\n", arp, leases, out, sizeof out) == 1);
    CHECK_STR(out, "");   /* counted, never echoed */

    /* in the status line: only while the hotspot is up, before err */
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    CHECK_STR(field(j, "clients_list"), "-");
    f_clients = 2;
    f_clients_list = "aa:bb:cc:00:00:01@10.77.0.10,aa:bb:cc:00:00:02@-";
    cmd(j, "ap on");
    at(j, 1000);
    CHECK_STR(field(j, "clients"), "2");
    CHECK(strstr(cmd(j, "status"), " clients_list=aa:bb:cc:00:00:01@10.77.0.10,aa:bb:cc:00:00:02@- phone_bt=- phone_hs=- usb=- wifi_radio=1 bt_radio=1 err=-") != NULL);
    f_clients = 0;
    at(j, 1010);
    CHECK_STR(field(j, "clients_list"), "-");
    f_clients = 2;
    cmd(j, "off");
    at(j, 1011);
    CHECK_STR(field(j, "clients_list"), "-");
    f_clients_list = "aa:bb:cc:00:00:01@10.77.0.10";
    jbd_close(j);
}

static char cpufreq[96];

static char *governor(int policy)
{
    char d[128];
    snprintf(d, sizeof d, "%s/policy%d", cpufreq, policy);
    return slurp(d, "scaling_governor");
}

static void put_governor(int policy, const char *v)
{
    char d[128];
    snprintf(d, sizeof d, "%s/policy%d", cpufreq, policy);
    mkdir(cpufreq, 0755);
    mkdir(d, 0755);
    put_file(d, "scaling_governor", v);
}

static void test_cpu_governor(void)
{
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\ncpu_governor=conservative\n", NULL);
    put_governor(0, "performance\n");
    put_governor(1, "performance\n");
    jbd_t *j = open_jbd();
    CHECK_STR(governor(0), "conservative\n");   /* applied at start, every policy */
    CHECK_STR(governor(1), "conservative\n");
    CHECK_STR(field(j, "err"), "-");
    int w0 = jbd_test_governor_writes();
    CHECK_STR(cmd(j, "set cpu_governor powersave"), "OK");
    /* sysfs runs store() once per write(): the name and its newline must go in one write per policy file,
     * or the lone "\n" store fails with EINVAL on the device */
    CHECK(jbd_test_governor_writes() - w0 == 2);
    CHECK_STR(governor(0), "powersave\n");
    CHECK_STR(governor(1), "powersave\n");
    CHECK_STR(cmd(j, "get cpu_governor"), "OK powersave");
    CHECK(strstr(slurp(etc, "jumpbox.conf"), "\ncpu_governor=powersave\n") != NULL);
    CHECK(strncmp(cmd(j, "set cpu_governor performance"), "ERR ", 4) == 0);
    CHECK_STR(governor(0), "powersave\n");
    CHECK_STR(jbd_dry_log(j), "");   /* not a netctl step */
    /* no cpufreq policy: refused and not saved */
    char c[200];
    snprintf(c, sizeof c, "rm -rf %s", cpufreq);
    if (system(c)) {}
    CHECK(strncmp(cmd(j, "set cpu_governor ondemand"), "ERR ", 4) == 0);
    CHECK(strstr(slurp(etc, "jumpbox.conf"), "\ncpu_governor=powersave\n") != NULL);
    CHECK_STR(cmd(j, "get cpu_governor"), "OK powersave");
    jbd_close(j);
    j = open_jbd();   /* a failed write at start shows as the error */
    CHECK(strstr(field(j, "err"), "cpu_governor") != NULL);
    jbd_close(j);
    put_governor(0, "ondemand\n");
}

static void test_wlan_powersave(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    at(j, 1000);
    CHECK(!strstr(jbd_dry_log(j), "power_save"));   /* default on = the driver's: nothing to do */
    CHECK_STR(cmd(j, "set wlan_powersave off"), "OK");   /* hotspot off: applied now */
    at(j, 1001);
    CHECK(count(jbd_dry_log(j), "iw dev wlan0 set power_save off\n") == 1);
    CHECK_STR(cmd(j, "get wlan_powersave"), "OK 0");
    cmd(j, "ap on");
    at(j, 1002);
    size_t mark = strlen(jbd_dry_log(j));
    CHECK_STR(cmd(j, "set wlan_powersave on"), "OK stored (applies when hotspot is off)");
    at(j, 1003);
    CHECK(!strstr(jbd_dry_log(j) + mark, "power_save"));   /* deferred while the hotspot runs */
    CHECK(strstr(slurp(etc, "jumpbox.conf"), "\nwlan_powersave=1\n") != NULL);
    cmd(j, "off");
    at(j, 1004);
    const char *del = strstr(jbd_dry_log(j) + mark, "iw dev ap0 del\n"), *ps = strstr(jbd_dry_log(j) + mark, "power_save on");
    CHECK(count(jbd_dry_log(j) + mark, "iw dev wlan0 set power_save on\n") == 1);
    CHECK(del && ps && del < ps);
    CHECK_STR(slurp(var, "state"), "");   /* never journaled */
    at(j, 1100);
    CHECK(count(jbd_dry_log(j), "power_save") == 2);   /* once per change */
    CHECK(strncmp(cmd(j, "set wlan_powersave maybe"), "ERR ", 4) == 0);
    jbd_close(j);

    /* persistent: a saved off is applied at start */
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nwlan_powersave=0\n", NULL);
    j = open_jbd();
    at(j, 1000);
    CHECK(count(jbd_dry_log(j), "iw dev wlan0 set power_save off\n") == 1);
    jbd_close(j);
}

/* tick (fake clock) and wait (real time) until the reach child is done */
static const char *reach_wait(jbd_t *j, const char *get)
{
    for (int i = 0; i < 300; i++) {
        jbd_tick(j, now);
        if (!strstr(cmd(j, get), "state=running")) break;
        usleep(10000);
    }
    return reply;
}

static void test_reach(void)
{
    fresh(NULL, "v20 20 10.20.0.250/24 10.20.0.1\nidle 30 10.30.0.2/24 10.30.0.1\n");
    jbd_t *j = open_jbd();
    at(j, 1000);
    CHECK_STR(cmd(j, "reach ping 203.0.113.1"), "ERR no uplink");   /* off: no uplink chosen */
    cmd(j, "profile on v20");
    cmd(j, "on");
    at(j, 1000);
    CHECK_STR(field(j, "uplink"), "wired");
    CHECK_STR(cmd(j, "reach ping 203.0.113.1"), "OK id=1");
    CHECK(f_reach_trace == 0);
    CHECK_STR(f_reach_ip, "203.0.113.1");
    CHECK_STR(f_reach_dev, "eth0");
    CHECK_STR(cmd(j, "reach ping 203.0.113.1"), "ERR busy");   /* one at a time */
    CHECK_STR(cmd(j, "reach trace 203.0.113.1"), "ERR busy");
    CHECK_STR(reach_wait(j, "reach get 1"), "OK state=done out=aGVsbG8K");   /* base64 of "hello\n" */
    CHECK_STR(cmd(j, "reach get 1"), "OK state=done out=aGVsbG8K");      /* kept until the next one */
    CHECK_STR(cmd(j, "reach get 2"), "ERR no such reach");

    /* via a profile: its VLAN device; a non-zero exit is failed */
    f_reach_code = 1;
    f_reach_out = "cannot bind to eth0.20\n";
    CHECK_STR(cmd(j, "reach trace 10.20.0.1 via v20"), "OK id=2");
    CHECK(f_reach_trace == 1);
    CHECK_STR(f_reach_dev, "eth0.20");
    CHECK(strncmp(reach_wait(j, "reach get 2"), "OK state=failed out=", 20) == 0);
    CHECK_STR(cmd(j, "reach get 1"), "ERR no such reach");
    CHECK_STR(cmd(j, "reach ping 10.30.0.1 via idle"), "ERR profile not up");
    CHECK_STR(cmd(j, "reach ping 10.30.0.1 via nosuch"), "ERR profile not up");
    CHECK_STR(cmd(j, "reach ping 203.0.113.1 via uplink"), "OK id=3");
    reach_wait(j, "reach get 3");

    /* output capped at 600 bytes (800 base64 chars) */
    static char big[2000];
    memset(big, 'x', sizeof big - 1);
    f_reach_out = big;
    f_reach_code = 0;
    CHECK_STR(cmd(j, "reach ping 203.0.113.1"), "OK id=4");
    reach_wait(j, "reach get 4");
    CHECK(strncmp(reply, "OK state=done out=", 18) == 0 && strlen(reply + 18) == 800);
    CHECK(strlen(reply) < 1024);

    /* the 10 s cap: still running at 9.9 s, killed (failed) at 10 s; the tick never waits for it */
    f_reach_out = "slow\n";
    f_reach_sleep = 30;
    CHECK_STR(cmd(j, "reach ping 203.0.113.1"), "OK id=5");
    double t0 = now;
    now = t0 + 9.9;
    jbd_tick(j, now);
    CHECK(strncmp(cmd(j, "reach get 5"), "OK state=running", 16) == 0);
    double w = net_now();
    now = t0 + 10;
    jbd_tick(j, now);
    CHECK(net_now() - w < 1);
    CHECK(strncmp(cmd(j, "reach get 5"), "OK state=failed out=", 20) == 0);
    f_reach_sleep = 0;
    CHECK_STR(cmd(j, "reach ping 203.0.113.1"), "OK id=6");   /* free again */
    reach_wait(j, "reach get 6");

    /* the runner could not start */
    f_reach_fail = 1;
    CHECK_STR(cmd(j, "reach ping 203.0.113.1"), "ERR cannot start");
    f_reach_fail = 0;
    jbd_close(j);
}

/* the real reach child (root only: raw ICMP, SO_BINDTODEVICE): only the pipe open, CAP_NET_RAW only, and it pings */
static void test_real_reach_child(void)
{
    if (geteuid()) { printf("skip: real reach child (needs root)\n"); return; }
    int fd = -1, pid = jbd_test_real_reach(0, "127.0.0.1", "lo", &fd);
    CHECK(pid > 0 && fd >= 0);
    if (pid <= 0) return;
    char p[64], buf[4096] = "";
    int nfd = 0, maxfd = -1;
    usleep(300000);   /* past the fd and capability setup */
    snprintf(p, sizeof p, "/proc/%d/fd", pid);
    DIR *d = opendir(p);
    for (struct dirent *e; d && (e = readdir(d));)
        if (e->d_name[0] != '.') { nfd++; if (atoi(e->d_name) > maxfd) maxfd = atoi(e->d_name); }
    if (d) closedir(d);
    /* 0-2, the pipe as 3, and the ping's socket (opened after the cleanup) as 4: none of the parent's */
    CHECK(nfd == 5 && maxfd == 4);
    snprintf(p, sizeof p, "/proc/%d/status", pid);
    FILE *f = fopen(p, "r");
    size_t n = f ? fread(buf, 1, sizeof buf - 1, f) : 0;
    if (f) fclose(f);
    buf[n] = 0;
    CHECK(strstr(buf, "\nCapEff:\t0000000000002000\n") != NULL);   /* CAP_NET_RAW (13) only */
    CHECK(strstr(buf, "\nCapPrm:\t0000000000002000\n") != NULL);
    size_t got = 0;
    struct pollfd pf = { fd, POLLIN, 0 };
    while (poll(&pf, 1, 8000) > 0) {
        ssize_t r = read(fd, buf + got, sizeof buf - 1 - got);
        if (r <= 0) break;
        got += (size_t)r;
    }
    buf[got] = 0;
    int st = -1;
    waitpid(pid, &st, 0);
    close(fd);
    CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0);
    CHECK(strstr(buf, "4 sent, 4 received") != NULL);
    if (failures) printf("reach child said: %s\n", buf);
}

/* ---- export / import ---- */
static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static size_t b64_dec(const char *in, char *out)
{
    size_t o = 0;
    unsigned v = 0;
    int bits = 0;
    for (; *in && *in != '=' && *in != ' '; in++) {
        v = v << 6 | (unsigned)(strchr(B64, *in) - B64);
        if ((bits += 6) >= 8) { bits -= 8; out[o++] = (char)(v >> bits & 255); }
    }
    out[o] = 0;
    return o;
}

static void b64_enc(const char *in, size_t n, char *out)
{
    size_t o = 0;
    for (size_t i = 0; i < n; i += 3) {
        unsigned v = (unsigned)(unsigned char)in[i] << 16 | (i + 1 < n ? (unsigned)(unsigned char)in[i + 1] << 8 : 0) |
                     (i + 2 < n ? (unsigned char)in[i + 2] : 0);
        out[o++] = B64[v >> 18];
        out[o++] = B64[v >> 12 & 63];
        out[o++] = i + 1 < n ? B64[v >> 6 & 63] : '=';
        out[o++] = i + 2 < n ? B64[v & 63] : '=';
    }
    out[o] = 0;
}

static char blob[70000];

static const char *export_between;   /* a command run after the first chunk */

/* the whole export through "export <offset>" chunks of at most 600 bytes */
static size_t export_all(jbd_t *j)
{
    size_t got = 0, total = 0;
    char c[40];
    do {
        snprintf(c, sizeof c, "export %zu", got);
        cmd(j, c);
        if (strncmp(reply, "OK total=", 9)) { printf("export: %s\n", reply); failures++; return 0; }
        total = (size_t)atol(reply + 9);
        const char *d = strstr(reply, " data=");
        if (!d) { failures++; return 0; }
        size_t k = b64_dec(d + 6, blob + got);
        if (k > 600 || (!k && got < total)) { failures++; return 0; }
        if (!got && export_between) cmd(j, export_between);   /* a change mid-export */
        got += k;
    } while (got < total);
    blob[got] = 0;
    return got;
}

/* import text in 300-byte chunks; the commit's reply */
static const char *import_all(jbd_t *j, const char *text)
{
    size_t n = strlen(text);
    char c[CTL_MAX_LINE], b[420];
    if (strcmp(cmd(j, "import begin"), "OK")) return reply;
    for (size_t i = 0; i < n; i += 300) {
        b64_enc(text + i, n - i < 300 ? n - i : 300, b);
        snprintf(c, sizeof c, "import chunk %s", b);
        if (strcmp(cmd(j, c), "OK")) return reply;
    }
    return cmd(j, "import commit");
}

static void test_export_import(void)
{
    char profs[2048], line[220];
    memset(line, 'c', sizeof line - 1);
    line[0] = '#';
    line[sizeof line - 1] = 0;
    snprintf(profs, sizeof profs, "# site A\n%s\n%s\n%s\nv20 20 10.20.0.250/24 10.20.0.1\n"
                                  "epmp_ap 30 10.0.0.250/24 10.0.0.1\ndh native dhcp\n", line, line, line);
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nscreen_timeout=120\n", profs);
    jbd_t *j = open_jbd();
    size_t n = export_all(j);
    CHECK(n > 600);   /* more than one chunk */
    CHECK(strncmp(blob, "[settings]\nssid=JumpBox-TEST\npsk=Secr3tPassW0\n", 46) == 0);
    CHECK(strstr(blob, "\nscreen_timeout=120\n") && strstr(blob, "\ncpu_governor=ondemand\nwlan_powersave=1\n"));
    CHECK(strstr(blob, "\n[profiles]\n# site A\n") != NULL);
    CHECK(strstr(blob, "\nv20 20 10.20.0.250/24 10.20.0.1\n") != NULL);
    static char saved[8192];
    snprintf(saved, sizeof saved, "%.8000s", blob);
    CHECK(strncmp(cmd(j, "export 99999"), "ERR ", 4) == 0);

    /* change things, then restore the export */
    cmd(j, "set screen_timeout 300");
    cmd(j, "set ssid Other");
    cmd(j, "profile del dh");
    cmd(j, "profile add new 60 10.60.0.2/24 10.60.0.1");
    CHECK_STR(import_all(j, saved), "OK");
    CHECK_STR(cmd(j, "get screen_timeout"), "OK 120");
    CHECK_STR(cmd(j, "get ssid"), "OK JumpBox-TEST");
    CHECK_STR(cmd(j, "profiles"), "OK v20:20:10.20.0.250/24:off,epmp_ap:30:10.0.0.250/24:off,dh:native:dhcp:off");
    CHECK_STR(slurp(etc, "profiles.conf"), profs);
    export_all(j);
    CHECK_STR(blob, saved);   /* round trip */

    /* a set between chunks does not tear the backup: later offsets read the offset-0 snapshot */
    export_between = "set screen_timeout 30";
    export_all(j);
    export_between = NULL;
    CHECK_STR(blob, saved);
    CHECK_STR(cmd(j, "get screen_timeout"), "OK 30");
    export_all(j);   /* a new offset 0 takes a new snapshot */
    CHECK(strstr(blob, "\nscreen_timeout=30\n") != NULL);
    CHECK_STR(import_all(j, saved), "OK");

    /* a later step fails: the governor applied first is put back */
    char tmpdir[200];
    snprintf(tmpdir, sizeof tmpdir, "%s/profiles.conf.tmp", etc);
    mkdir(tmpdir, 0755);   /* write_file's tmp cannot be created */
    CHECK_STR(import_all(j, "[settings]\ncpu_governor=powersave\n[profiles]\n"), "ERR cannot write profiles.conf");
    CHECK_STR(governor(0), "ondemand\n");
    CHECK_STR(cmd(j, "get cpu_governor"), "OK ondemand");
    rmdir(tmpdir);

    /* one bad profile line: nothing changes; the error names the blob's line */
    static char conf_before[2048], profs_before[2048];
    cmd(j, "profile on v20");
    snprintf(conf_before, sizeof conf_before, "%s", slurp(etc, "jumpbox.conf"));
    snprintf(profs_before, sizeof profs_before, "%s", slurp(etc, "profiles.conf"));
    CHECK(strncmp(import_all(j, "[settings]\nscreen_timeout=30\nssid=Changed\n[profiles]\nok 70 10.9.0.2/24 10.9.0.1\n"
                                "broken 5000 10.9.1.2/24 10.9.1.1\n"), "ERR 6: ", 7) == 0);
    CHECK(strstr(reply, "vlan") != NULL);
    CHECK_STR(slurp(etc, "jumpbox.conf"), conf_before);
    CHECK_STR(slurp(etc, "profiles.conf"), profs_before);
    CHECK_STR(cmd(j, "get screen_timeout"), "OK 120");
    CHECK_STR(cmd(j, "get ssid"), "OK JumpBox-TEST");
    CHECK(strstr(cmd(j, "profiles"), "v20:20:10.20.0.250/24:on") && !strstr(reply, "ok:"));
    /* a bad setting, a duplicate profile, a line outside a section, a control character, a missing section */
    CHECK_STR(import_all(j, "[settings]\n# c\nscreen_timeout=7\n[profiles]\n"),
              "ERR 3: screen_timeout must be 30, 60, 120, 300 or 0 (never)");
    CHECK_STR(import_all(j, "[settings]\ncpu_governor=performance\n[profiles]\n"),
              "ERR 2: cpu_governor must be powersave, ondemand or conservative");
    CHECK_STR(import_all(j, "[settings]\n[profiles]\na 20 dhcp\na 30 dhcp\n"), "ERR 4: profile exists");
    CHECK_STR(import_all(j, "ssid=x\n"), "ERR 1: expected [settings] or [profiles]");
    CHECK_STR(import_all(j, "[settings]\nssid=a\tb\n[profiles]\n"),
              "ERR 2: ssid must be 1-32 characters from A-Z a-z 0-9 . _ / : = -");
    CHECK_STR(import_all(j, "[settings]\nssid=a\001b\n[profiles]\n"), "ERR 2: control character");
    CHECK_STR(import_all(j, "[settings]\nssid=abc\n"), "ERR missing [profiles] section");
    CHECK_STR(slurp(etc, "jumpbox.conf"), conf_before);
    CHECK_STR(slurp(etc, "profiles.conf"), profs_before);

    /* the active set is checked again: a profile that is gone or now clashes is dropped */
    CHECK_STR(import_all(j, "[settings]\nsubnet=10.20.0.0/24\n[profiles]\nv20 20 10.20.0.250/24 10.20.0.1\n"), "OK");
    CHECK_STR(cmd(j, "profiles"), "OK v20:20:10.20.0.250/24:off");
    CHECK_STR(field(j, "profiles"), "-");

    /* sequencing and limits */
    CHECK(strncmp(cmd(j, "import commit"), "ERR ", 4) == 0);            /* no begin */
    CHECK(strncmp(cmd(j, "import chunk aGVsbG8K"), "ERR ", 4) == 0);    /* no begin */
    cmd(j, "import begin");
    CHECK(strncmp(cmd(j, "import chunk aGVsbG8"), "ERR ", 4) == 0);     /* not base64 */
    cmd(j, "import begin");
    CHECK(strncmp(cmd(j, "import chunk aG=sbG8K"), "ERR ", 4) == 0);
    CHECK(strncmp(cmd(j, "import commit"), "ERR ", 4) == 0);            /* a bad chunk ends the session */
    static char huge[70000];
    memset(huge, '#', sizeof huge - 1);
    CHECK_STR(import_all(j, huge), "ERR import too large (64 KB max)");
    CHECK(strncmp(cmd(j, "import commit"), "ERR ", 4) == 0);            /* the session ended */
    cmd(j, "on");
    at(j, now);
    CHECK_STR(import_all(j, saved), "ERR turn JumpBox off first");
    jbd_close(j);
}

static void test_vlan_and_native_conflicts(void)
{
    fresh(NULL, "a 30 10.30.0.5/24 10.30.0.1\nb 30 10.31.0.5/24 10.31.0.1\n"
                "d1 native dhcp\nd2 native dhcp\nn1 native 10.9.0.5/24 10.9.0.1\n");
    jbd_t *j = open_jbd();
    CHECK_STR(cmd(j, "profile on a"), "OK");
    CHECK_STR(cmd(j, "profile on b"), "ERR VLAN 30 already in use by a");
    CHECK_STR(cmd(j, "profile on d1"), "OK");
    CHECK_STR(cmd(j, "profile on d2"), "ERR VLAN native already in use by d1");
    CHECK_STR(cmd(j, "profile off d1"), "OK");
    CHECK_STR(cmd(j, "profile on n1"), "ERR native static profile conflicts with the wired uplink");
    CHECK_STR(cmd(j, "set uplink wifi"), "OK");
    CHECK_STR(cmd(j, "profile on n1"), "OK");
    CHECK_STR(cmd(j, "set uplink auto"), "ERR native static profile conflicts with the wired uplink");
    CHECK_STR(cmd(j, "on"), "OK");
    at(j, now);
    CHECK(!strstr(jbd_dry_log(j), "device connect eth0"));   /* uplink=wifi leaves eth0 alone */
    jbd_close(j);
}

static void test_journal_bounded(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    at(j, now);
    cmd(j, "on");
    at(j, now);
    for (int i = 0; i < 50; i++) {   /* 50 ruleset rewrites */
        cmd(j, i % 2 ? "set internet_passthrough 1" : "set internet_passthrough 0");
        at(j, now + 1);
    }
    CHECK(count(jbd_dry_log(j), "nft -f ") == 51);
    CHECK(count(slurp(var, "state"), "nft delete table inet jumpbox\n") == 1);
    jbd_close(j);
}

static void test_undo_failures_keep_lock(void)
{
    /* replay fails: eth0 stays locked, and the next off tries again */
    fresh(NULL, NULL);
    put_file(var, "state", "nmcli connection delete jumpbox-v-old\n");
    put_file(run, "eth0.lock", "");
    nc_test_undo_exit_at(0, 1);
    jbd_t *j = open_jbd();
    CHECK(strncmp(field(j, "err"), "journal replay", 14) == 0);
    CHECK(exists(run, "eth0.lock"));
    CHECK_STR(cmd(j, "off"), "OK");
    at(j, now);
    CHECK(count(jbd_dry_log(j), "nmcli connection delete jumpbox-v-old\n") == 2);
    CHECK(!exists(run, "eth0.lock"));
    CHECK_STR(slurp(var, "state"), "");
    jbd_close(j);

    /* reboot: tmpfs run dir has no lock, the journal survived and its replay fails: the lock is made */
    fresh(NULL, NULL);
    put_file(var, "state", "nmcli connection delete jumpbox-v-old\n");
    nc_test_undo_exit_at(0, 1);
    j = open_jbd();
    CHECK(exists(run, "eth0.lock"));
    CHECK_STR(cmd(j, "routing on"), "OK");
    at(j, now);
    CHECK(exists(run, "eth0.lock"));
    CHECK_STR(cmd(j, "off"), "OK");
    at(j, now + 1);
    CHECK(!exists(run, "eth0.lock"));
    jbd_close(j);

    /* the stop's undo fails: the lock stays for LanProbe to see */
    fresh(NULL, "v20 20 10.20.0.250/24 10.20.0.1\n");
    j = open_jbd();
    cmd(j, "profile on v20");
    cmd(j, "on");
    at(j, now);
    nc_test_undo_exit_at(0, 1);
    int err = dup(2), nul = open("/dev/null", O_WRONLY);   /* the expected "undo failed" line */
    dup2(nul, 2);
    jbd_close(j);
    dup2(err, 2);
    close(err);
    close(nul);
    CHECK(exists(run, "eth0.lock"));
    CHECK(strstr(slurp(var, "state"), "jumpbox-v-v20") != NULL);
    nc_test_undo_exit_at(-1, 0);
}

/* a failed VLAN removal may leave it on eth0: the lock stays until an undo clears it */
static void test_profile_off_failure_keeps_lock(void)
{
    fresh(NULL, "v20 20 10.20.0.250/24 10.20.0.1\n");
    jbd_t *j = open_jbd();
    cmd(j, "profile on v20");
    cmd(j, "on");
    at(j, 1000);
    nc_test_fail_at(0);   /* the removal's connection delete */
    CHECK_STR(cmd(j, "profile off v20"), "OK");
    at(j, 1001);
    nc_test_fail_at(-1);
    CHECK(count(jbd_dry_log(j), "nmcli connection delete jumpbox-v-v20\n") == 1);
    CHECK_STR(cmd(j, "routing off"), "OK");
    at(j, 1002);
    CHECK(exists(run, "eth0.lock"));
    CHECK_STR(cmd(j, "off"), "OK");
    at(j, 1003);
    CHECK(count(jbd_dry_log(j), "nmcli connection delete jumpbox-v-v20\n") == 2);   /* the undo runs it again */
    CHECK(!exists(run, "eth0.lock"));
    jbd_close(j);
}

/* forwarding someone else turned on is left alone: no step, no undo */
static void test_forward_already_on(void)
{
    fresh(NULL, NULL);
    FILE *f = fopen(fwd, "w");
    if (f) { fputs("1\n", f); fclose(f); }
    jbd_t *j = open_jbd();
    cmd(j, "on");
    at(j, 1000);
    CHECK_STR(field(j, "routing"), "1");
    CHECK(strstr(jbd_dry_log(j), "nft -f ") != NULL);
    CHECK(!strstr(jbd_dry_log(j), "ip_forward"));
    CHECK(!strstr(slurp(var, "state"), "ip_forward"));
    cmd(j, "off");
    at(j, 1001);
    CHECK(!strstr(jbd_dry_log(j), "ip_forward"));
    CHECK(!exists(run, "eth0.lock"));
    jbd_close(j);
}

/* arp_ignore someone else set is left alone, per interface; the AP alone sets it too */
static void test_arp_ignore_already_set(void)
{
    fresh(NULL, NULL);
    put_arp("wlan0", "2\n");
    jbd_t *j = open_jbd();
    cmd(j, "ap on");
    at(j, 1000);
    const char *const want[] = { "sysctl -w net.ipv4.conf.eth0.arp_ignore=1\n", "nft -f ", NULL };
    CHECK(in_order(jbd_dry_log(j), want));
    CHECK(!strstr(jbd_dry_log(j), "wlan0.arp_ignore"));
    CHECK(count(slurp(var, "state"), "arp_ignore") == 1);
    cmd(j, "routing on");   /* once per on */
    at(j, 1001);
    CHECK(count(jbd_dry_log(j), "arp_ignore=1") == 1);
    size_t mark = strlen(jbd_dry_log(j));
    cmd(j, "off");
    at(j, 1002);
    CHECK(strstr(jbd_dry_log(j) + mark, "sysctl -e -w net.ipv4.conf.eth0.arp_ignore=0\n") != NULL);
    CHECK(!strstr(jbd_dry_log(j), "wlan0.arp_ignore"));
    cmd(j, "on");   /* on again: set again */
    at(j, 1003);
    CHECK(count(jbd_dry_log(j), "eth0.arp_ignore=1") == 2);
    jbd_close(j);   /* close restores it */
    CHECK(!strstr(slurp(var, "state"), "arp_ignore"));

    /* no wlan0 (its file is absent): skipped */
    fresh(NULL, NULL);
    char p[160];
    snprintf(p, sizeof p, "%s/wlan0/arp_ignore", conf);
    unlink(p);
    j = open_jbd();
    cmd(j, "ap on");
    at(j, 1000);
    CHECK(count(jbd_dry_log(j), "arp_ignore=1") == 1 && !strstr(jbd_dry_log(j), "wlan0.arp_ignore"));
    jbd_close(j);
}

/* fully off: no probes, no iw, no batches; status says uplink=none internet=0; checks resume when on */
static void test_off_is_silent(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    f_calls = 0;
    for (int i = 0; i < 5; i++) at(j, 1000 + 60 * i);
    CHECK(f_calls == 0);
    CHECK_STR(jbd_dry_log(j), "");
    CHECK_STR(field(j, "uplink"), "none");
    CHECK_STR(field(j, "internet"), "0");
    cmd(j, "on");
    at(j, 1300);
    CHECK(f_calls > 0);
    CHECK_STR(field(j, "uplink"), "wired");
    CHECK_STR(field(j, "internet"), "1");
    cmd(j, "off");
    at(j, 1301);
    CHECK_STR(field(j, "uplink"), "none");
    CHECK_STR(field(j, "internet"), "0");
    /* hotspot only: eth0 is never probed (LanProbe may hold it silent), the uplink is wlan0 */
    cmd(j, "ap on");
    f_eth_probes = 0;
    for (int i = 0; i < 3; i++) at(j, 1301 + 60 * i);
    CHECK(f_eth_probes == 0);
    CHECK_STR(field(j, "uplink"), "wifi");
    cmd(j, "off");
    at(j, 1301 + 180);
    CHECK_STR(field(j, "uplink"), "none");
    CHECK_STR(field(j, "internet"), "0");
    size_t mark = strlen(jbd_dry_log(j));
    f_calls = 0;
    for (int i = 0; i < 5; i++) at(j, 1302 + 180 + 60 * i);
    CHECK(f_calls == 0);
    CHECK(strlen(jbd_dry_log(j)) == mark);
    jbd_close(j);

    /* fully off, the tailscale clear at start fails: kept as the error, retried only at the next on */
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\ntailscale=1\n", NULL);
    f_ts = 1;
    nc_test_fail_at(0);
    j = open_jbd();
    at(j, 1000);
    nc_test_fail_at(-1);
    CHECK(count(jbd_dry_log(j), "tailscale set") == 1);
    for (int i = 1; i < 5; i++) at(j, 1000 + 60 * i);
    CHECK(count(jbd_dry_log(j), "tailscale set") == 1);
    CHECK(strncmp(field(j, "err"), "tailscale", 9) == 0);
    cmd(j, "ap on");
    at(j, 1300);
    CHECK(count(jbd_dry_log(j), "tailscale set") == 2);
    jbd_close(j);
}

static void test_socket(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    char path[108];
    snprintf(path, sizeof path, "%s/ctl", run);
    CHECK(jbd_listen(j, path) == 0);
    struct stat st;
    CHECK(lstat(path, &st) == 0 && S_ISSOCK(st.st_mode) && (st.st_mode & 0777) == 0660);

    struct sockaddr_un a = { .sun_family = AF_UNIX };
    snprintf(a.sun_path, sizeof a.sun_path, "%s", path);
    int c[5];
    for (int i = 0; i < 5; i++) {
        c[i] = socket(AF_UNIX, SOCK_STREAM, 0);
        CHECK(connect(c[i], (struct sockaddr *)&a, sizeof a) == 0);
        jbd_serve(j, 10);
    }
    char buf[2048] = "";
    /* one line per command, two commands in one write */
    CHECK(write(c[0], "status\nget ssid\n", 16) == 16);
    size_t got = 0;
    for (int i = 0; i < 20 && count(buf, "\n") < 2; i++) {
        jbd_serve(j, 10);
        ssize_t r = recv(c[0], buf + got, sizeof buf - 1 - got, MSG_DONTWAIT);
        if (r > 0) got += (size_t)r;
        buf[got] = 0;
    }
    CHECK(strncmp(buf, "OK ap=0 routing=0", 17) == 0);
    CHECK(strstr(buf, "\nOK JumpBox-TEST\n") != NULL);

    /* NUL byte */
    CHECK(write(c[1], "sta\0tus\n", 8) == 8);
    got = 0;
    buf[0] = 0;
    for (int i = 0; i < 20 && !strchr(buf, '\n'); i++) {
        jbd_serve(j, 10);
        ssize_t r = recv(c[1], buf + got, sizeof buf - 1 - got, MSG_DONTWAIT);
        if (r > 0) got += (size_t)r;
        buf[got] = 0;
    }
    CHECK_STR(buf, "ERR NUL byte\n");

    /* 512 characters + newline: too long */
    char line[600];
    memset(line, 'a', 512);
    line[512] = '\n';
    CHECK(write(c[2], line, 513) == 513);
    got = 0;
    buf[0] = 0;
    for (int i = 0; i < 20 && !strchr(buf, '\n'); i++) {
        jbd_serve(j, 10);
        ssize_t r = recv(c[2], buf + got, sizeof buf - 1 - got, MSG_DONTWAIT);
        if (r > 0) got += (size_t)r;
        buf[got] = 0;
    }
    CHECK_STR(buf, "ERR line too long\n");

    /* the fifth client was turned away */
    struct pollfd p = { c[4], POLLIN, 0 };
    CHECK(poll(&p, 1, 200) == 1);
    ssize_t r = recv(c[4], buf, sizeof buf - 1, 0);
    CHECK(r > 0 && strncmp(buf, "ERR too many clients\n", (size_t)r) == 0);
    for (int i = 0; i < 5; i++) close(c[i]);
    jbd_serve(j, 10);
    jbd_close(j);
    CHECK(!exists(run, "ctl"));
}

/* ts verbs that wait for tailscale over the socket: the reply comes later, to that client only; nothing else stalls */
static int ctl_client(const char *path)
{
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    snprintf(a.sun_path, sizeof a.sun_path, "%s", path);
    int c = socket(AF_UNIX, SOCK_STREAM, 0);
    CHECK(connect(c, (struct sockaddr *)&a, sizeof a) == 0);
    return c;
}

static void say(int c, const char *line) { CHECK(write(c, line, strlen(line)) == (ssize_t)strlen(line)); }

/* what c was sent over up to `rounds` serve + tick rounds of 0.1 s ("" nothing) */
static const char *heard(jbd_t *j, int c, int rounds)
{
    static char buf[4096];
    size_t got = 0;
    buf[0] = 0;
    for (int i = 0; i < rounds && !strchr(buf, '\n'); i++) {
        jbd_serve(j, 0);
        jbd_tick(j, now += 0.1);
        ssize_t r = recv(c, buf + got, sizeof buf - 1 - got, MSG_DONTWAIT);
        if (r > 0) got += (size_t)r;
        buf[got] = 0;
    }
    return buf;
}

static void test_ts_later(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    char path[108];
    snprintf(path, sizeof path, "%s/ctl", run);
    CHECK(jbd_listen(j, path) == 0);
    lk_t *lk = jbd_test_lk(j);
    now = 1000;
    jbd_tick(j, now);
    int a = ctl_client(path), b = ctl_client(path), c = ctl_client(path);
    f_ts_pending = 1;

    /* A waits; B's reads and C's busy answer meanwhile; finishing gives A its OK and nobody else anything */
    say(a, "ts accept-dns on\n");
    CHECK_STR(heard(j, a, 5), "");
    say(b, "ts info\n");
    CHECK(!strncmp(heard(j, b, 5), "OK ", 3));
    say(b, "wifi\n");
    CHECK(!strncmp(heard(j, b, 5), "OK ", 3));
    say(c, "ts logout\n");
    CHECK_STR(heard(j, c, 5), "ERR busy: wait\n");
    lk_test_finish(lk, LK_LATER_ACT, 0, "");
    CHECK_STR(heard(j, a, 5), "OK\n");
    CHECK_STR(heard(j, b, 2), "");
    CHECK_STR(heard(j, c, 2), "");

    /* no exit in 10 s: A is told so; the child keeps its slot until it ends */
    say(a, "ts accept-dns off\n");
    CHECK_STR(heard(j, a, 5), "");
    CHECK_STR(heard(j, a, 120), "ERR tailscale did not finish in 10 s\n");
    lk_test_finish(lk, LK_LATER_ACT, 0, "");
    heard(j, a, 2);

    /* A's child has exited, not yet reaped, when B's ping and C's action arrive in one round: each gets its own */
    say(a, "ts accept-dns on\n");
    CHECK_STR(heard(j, a, 3), "");
    lk_test_finish(lk, LK_LATER_ACT, 0, "");
    say(b, "ts ping 100.64.0.9\n");
    say(c, "ts logout\n");
    jbd_serve(j, 100);
    CHECK_STR(heard(j, c, 3), "ERR busy: wait\n");
    CHECK_STR(heard(j, b, 3), "OK 3 direct 192.0.2.7:41641\n");
    CHECK_STR(heard(j, a, 3), "OK\n");

    /* A hangs up while it waits: its slot frees at once and its pending reply wedges nothing */
    say(a, "ts accept-dns off\n");
    CHECK_STR(heard(j, a, 3), "");
    close(a);
    heard(j, b, 3);
    int d = ctl_client(path), e = ctl_client(path);   /* the 4th and 5th: only if A's slot is free */
    say(e, "ts info\n");
    CHECK(!strncmp(heard(j, e, 5), "OK ", 3));
    lk_test_finish(lk, LK_LATER_ACT, 0, "");
    heard(j, b, 3);
    say(b, "ts accept-dns on\n");
    CHECK_STR(heard(j, b, 3), "");
    lk_test_finish(lk, LK_LATER_ACT, 0, "");
    CHECK_STR(heard(j, b, 3), "OK\n");
    f_ts_pending = 0;
    close(b), close(c), close(d), close(e);
    jbd_serve(j, 10);
    jbd_close(j);
}

/* the via chain runs in the daemon: the screen app (a ctl client) may quit and come back mid-chain.
 * via_wait from jumpbox.conf: Tailscale never comes up on the target, so back to Phone after 10 s, not 45 */
static void test_wifi_via_over_socket(void)
{
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nvia_wait=10\n", NULL);
    jbd_t *j = open_jbd();
    char path[108], buf[2048];
    snprintf(path, sizeof path, "%s/ctl", run);
    CHECK(jbd_listen(j, path) == 0);
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    snprintf(a.sun_path, sizeof a.sun_path, "%s", path);
    f_runs[0] = 0;
    f_ts_online = 1;
    snprintf(f_con, sizeof f_con, "Phone");
    cmd(j, "wifi");
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK_STR(cmd(j, "wifi via \"Work Corp\" Phone"), "OK");
    const char *lines[] = { "wifi connect \"Work Corp\"\n", "wifi\n" };
    for (int k = 0; k < 2; k++) {   /* a client sends one line, reads its reply and goes */
        int c = socket(AF_UNIX, SOCK_STREAM, 0);
        CHECK(connect(c, (struct sockaddr *)&a, sizeof a) == 0);
        jbd_serve(j, 10);
        CHECK(write(c, lines[k], strlen(lines[k])) == (ssize_t)strlen(lines[k]));
        size_t got = 0;
        buf[0] = 0;
        for (int i = 0; i < 20 && !strchr(buf, '\n'); i++) {
            jbd_serve(j, 10);
            ssize_t r = recv(c, buf + got, sizeof buf - 1 - got, MSG_DONTWAIT);
            if (r > 0) got += (size_t)r;
            buf[got] = 0;
        }
        close(c);
        if (!k) {
            CHECK_STR(buf, "OK\n");
            /* nobody connected: on Phone with Tailscale up it joins Work Corp, where Tailscale never comes up */
            for (int i = 0; i < 20 && !strstr(f_runs, "connection up uuid u-work"); i++) { jbd_serve(j, 0); jbd_tick(j, now += 0.5); }
            f_ts_online = 0;
            for (int i = 0; i < 26; i++) { jbd_serve(j, 0); jbd_tick(j, now += 0.5); }   /* 13 s: past via_wait */
        }
    }
    const char *w = strstr(f_runs, "connection up uuid u-work");
    CHECK(w && strstr(w, "connection up uuid u-phone"));   /* then back on Phone */
    CHECK(strstr(buf, "\"No Tailscale: stayed on Phone\"") != NULL);
    CHECK(!strncmp(buf, "OK up Phone ", 12));
    jbd_close(j);
}

/* the uplink checker: busy signals, NetworkManager priorities from the order, and never a switch away from a link in use */
static void test_uplink_checker(void)
{
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nphone_hotspot=" PU "\nphone_bt=aa:bb:cc:dd:ee:ff\n", NULL);
    f_phone_prof = 1;
    snprintf(f_con, sizeof f_con, "Pixel");
    jbd_t *j = open_jbd();
    f_runs[0] = 0;
    at(j, 1000);
    CHECK_STR(cmd(j, "idle"), "OK idle");
    CHECK_STR(cmd(j, "busy page 30"), "OK");
    CHECK_STR(cmd(j, "idle"), "OK busy page");
    at(j, 1029);
    CHECK_STR(cmd(j, "idle"), "OK busy page");
    at(j, 1030);
    CHECK_STR(cmd(j, "idle"), "OK idle");
    CHECK(!strncmp(cmd(j, "busy ssh 30"), "ERR ", 4));
    CHECK(!strncmp(cmd(j, "busy page 121"), "ERR ", 4));

    /* route metrics from the order (100 x position, from 200: no ethernet in it) on every saved profile and phone-bt;
     * a priority on the phone hotspot only, just above or below the user's own (Phone 10, Work 5: kept); one nmcli at
     * a time, once per value */
#define MOD "nmcli connection modify "
    CHECK_STR(cmd(j, "uplink order phone-hotspot, wifi,bogus"), "OK phone-hotspot,wifi");
    for (int i = 0; i < 12; i++) jbd_tick(j, now += 0.5);
    CHECK(count(f_runs, MOD "uuid " PU " ipv4.route-metric 200 ipv6.route-metric 200 connection.autoconnect-priority 11 \n") == 1);
    CHECK(count(f_runs, MOD "uuid u-phone ipv4.route-metric 300 ipv6.route-metric 300 \n") == 1);
    CHECK(count(f_runs, MOD "uuid u-work ipv4.route-metric 300 ipv6.route-metric 300 \n") == 1);
    CHECK(count(f_runs, MOD "id jumpbox-phone-bt ipv4.route-metric 500 ipv6.route-metric 500 \n") == 1);   /* not in it */
    CHECK_STR(cmd(j, "uplink order -"), "OK ethernet,wifi,phone-hotspot,phone-bt");
    for (int i = 0; i < 12; i++) jbd_tick(j, now += 0.5);
    /* ethernet in the order: around its position, eth0 keeping NetworkManager's 100 (wifi 110, hotspot 120, bt 130) */
    CHECK(count(f_runs, MOD "uuid " PU " ipv4.route-metric 120 ipv6.route-metric 120 connection.autoconnect-priority 4 \n") == 1);
    CHECK(count(f_runs, MOD "uuid u-work ipv4.route-metric 110 ipv6.route-metric 110 \n") == 1);
    CHECK(count(f_runs, MOD "id jumpbox-phone-bt ipv4.route-metric 130 ipv6.route-metric 130 \n") == 2);   /* at open, and now */
    CHECK(count(f_runs, "connection modify") == 9);
    /* live on wlan0 (on Pixel, the phone hotspot): its profile's new metric applies only at the next connection */
    CHECK(count(f_runs, "nmcli device modify wlan0 ipv4.route-metric 200 ipv6.route-metric 200 \n") == 1);
    CHECK(count(f_runs, "nmcli device modify wlan0 ipv4.route-metric 120 ipv6.route-metric 120 \n") == 1);
    CHECK(count(f_runs, "autoconnect-priority ") == 2);   /* the user's own priorities are never written */
    CHECK(!strstr(f_runs, "autoconnect "));   /* a via network's autoconnect=no is never touched */

    /* on the phone's hotspot, a higher kind (Wi-Fi) in range, an SSH session up: never a connection up */
    f_inet_eth = 0, f_clients = 0, f_bnep = 1;
    jbd_test_ssh(1);
    cmd(j, "on");
    f_runs[0] = 0;
    for (int i = 0; i < 60; i++) at(j, now + 5);
    CHECK(!strstr(f_runs, "connection up"));
    CHECK_STR(cmd(j, "uplink"), "OK phone-hotspot ethernet,wifi,phone-hotspot,phone-bt wifi,phone-hotspot,phone-bt stay "
                               "stayed: ssh in use");
    CHECK_STR(cmd(j, "idle"), "OK busy ssh");
    CHECK_STR(field(j, "uplink"), "phone-hotspot");
    for (int i = 0; i < 2; i++) {   /* wlan0 and bnep0 are up: NAT on each */
        char m[80];
        snprintf(m, sizeof m, "oifname \"%s\" masquerade", i ? "bnep0" : "wlan0");
        CHECK(strstr(slurp(run, "rules.nft"), m) != NULL);
    }
    CHECK(!strstr(slurp(run, "rules.nft"), "oifname \"eth0\""));   /* eth0's cable is in, no internet: a LAN, left alone */
    jbd_test_ssh(0);   /* idle: back to the strongest saved Wi-Fi in range at the next look */
    for (int i = 0; i < 14; i++) at(j, now + 5);
    CHECK(strstr(f_runs, "connection up uuid u-phone ") && !strstr(f_runs, "connection up uuid " PU));
    for (int i = 0; i < 14; i++) at(j, now + 5);
    CHECK_STR(field(j, "uplink"), "wifi");
    CHECK(!strncmp(cmd(j, "uplink"), "OK wifi ", 8));

    /* uplink try: the same join path; phone-bt brings its profile up */
    f_runs[0] = 0;
    CHECK_STR(cmd(j, "uplink try phone-hotspot"), "OK");
    for (int i = 0; i < 6; i++) jbd_tick(j, now += 0.5);
    CHECK(strstr(f_runs, "connection up uuid " PU " ifname wlan0") != NULL);
    CHECK_STR(cmd(j, "uplink try phone-bt"), "OK");
    CHECK(strstr(f_runs, "nmcli -w 15 connection up id jumpbox-phone-bt \n") != NULL);
    CHECK(!strncmp(cmd(j, "uplink try bogus"), "ERR ", 4));
    f_inet_eth = 0;
    CHECK(!strncmp(cmd(j, "uplink try ethernet"), "ERR ", 4));

    /* the phone's Bluetooth tethering as the uplink: NAT and the status follow bnep0 */
    CHECK_STR(cmd(j, "uplink order phone-bt,wifi"), "OK phone-bt,wifi");
    at(j, now + 1);
    CHECK_STR(field(j, "uplink"), "phone-bt");
    CHECK(strstr(slurp(run, "rules.nft"), "oifname \"bnep0\" masquerade") != NULL);
    CHECK_STR(cmd(j, "uplink order -"), "OK ethernet,wifi,phone-hotspot,phone-bt");
    f_inet_eth = 1;   /* internet on eth0: forwarded to and masqueraded, next to the others */
    at(j, now + 61);
    CHECK(strstr(slurp(run, "rules.nft"), "\t\tiifname \"ap0\" oifname \"eth0\" accept\n") != NULL);
    CHECK(strstr(slurp(run, "rules.nft"), "\t\tip saddr 10.77.0.0/24 oifname \"eth0\" masquerade\n") != NULL);
    jbd_close(j);
}

/* the phone's Bluetooth tether is rejoined whenever it is missing (it is the way in), backing off while the phone
 * doesn't offer it; once it is up, no more tries */
static void test_phone_tether_rejoin(void)
{
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nphone_bt=aa:bb:cc:dd:ee:ff\n", NULL);
    jbd_t *j = open_jbd();   /* JumpBox off: the tether is a way in all the same */
    CHECK(strstr(cmd(j, "status"), " phone_bt=- phone_hs=- usb=- wifi_radio=1 bt_radio=1 err=") != NULL);   /* no tether: no address */
    f_runs[0] = 0;
    for (int i = 0; i < 20; i++) at(j, now + 5);   /* 100 s: a try at once, the next 60 s later */
    int n1 = count(f_runs, "connection up id jumpbox-phone-bt");
    CHECK(n1 >= 1 && n1 <= 2);
    for (int i = 0; i < 120; i++) at(j, now + 5);   /* 10 min more: waits of 60, 120, 240 s, not a try a minute */
    int n2 = count(f_runs, "connection up id jumpbox-phone-bt");
    CHECK(n2 > n1 && n2 - n1 <= 4);
    f_bnep = 1;   /* the phone offered it: joined */
    for (int i = 0; i < 30; i++) at(j, now + 5);
    f_runs[0] = 0;
    for (int i = 0; i < 120; i++) at(j, now + 5);
    CHECK(count(f_runs, "connection up id jumpbox-phone-bt") == 0);
    f_bnep = 0;
    CHECK_STR(cmd(j, "set autofind 0"), "OK");   /* auto-find no longer gates it: bt_autojoin does */
    f_runs[0] = 0;
    for (int i = 0; i < 120; i++) at(j, now + 5);
    CHECK(count(f_runs, "connection up id jumpbox-phone-bt") > 0);
    CHECK_STR(cmd(j, "set bt_autojoin 0"), "OK");   /* off: never a try */
    f_runs[0] = 0;
    for (int i = 0; i < 120; i++) at(j, now + 5);
    CHECK(count(f_runs, "connection up id jumpbox-phone-bt") == 0);
    jbd_close(j);
}

/* the preferred phones: the entries with auto 1, in order, a phone other than phone_bt is set first */
#define A_MAC "aa:bb:cc:dd:ee:ff"
#define B_MAC "11:22:33:44:55:66"
#define C_MAC "77:88:99:aa:bb:cc"
/* the reply "OK <wifi> <wifi_name> <bt> <bt_name> <hotspot>" split into words (a "quoted" word is one): words 3 and 4 equal want */
static int bt_part(const char *want)
{
    char w[8][64];
    int nw = 0;
    for (const char *p = reply; *p && nw < 8;) {
        while (*p == ' ') p++;
        if (!*p) break;
        const char *e = p;
        if (*p == '"') { for (e = p + 1; *e && *e != '"'; e++) if (*e == '\\' && e[1]) e++; if (*e) e++; }
        else while (*e && *e != ' ') e++;
        snprintf(w[nw++], sizeof w[0], "%.*s", (int)(e - p), p);
        p = e;
    }
    char got[140];
    snprintf(got, sizeof got, "%s %s", nw > 4 ? w[3] : "", nw > 4 ? w[4] : "");
    return nw == 6 && !strcmp(got, want + 1);   /* want has its leading space */
}
#define BT_PART(j, want) (cmd(j, "autojoin"), bt_part(want))
static const char *nm_cmd(jbd_t *j, const char *line);
static void test_bt_pref_rejoin(void)
{
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nphone_bt=" A_MAC "\nbt_pref=" A_MAC ":1," B_MAC ":1," C_MAC ":0\n", NULL);
    char rd[400];
    snprintf(rd, sizeof rd, "%s/rfkill", root);
    jbd_test_rfkill_dir(rd);
    snprintf(rd, sizeof rd, "rm -rf %s/rfkill && mkdir -p %s/rfkill/rfkill1", root, root);
    if (system(rd)) exit(1);
    snprintf(rd, sizeof rd, "%s/rfkill/rfkill1", root);
    put_file(rd, "type", "bluetooth\n"); put_file(rd, "soft", "0\n");
    jbd_t *j = open_jbd();
    CHECK(BT_PART(j, " idle \"\""));
    f_runs[0] = 0;
    at(j, now + 5);
    at(j, now + 5);   /* the first look finds NetworkManager busy */
    CHECK(count(f_runs, "connection up id jumpbox-phone-bt") == 1 && !strstr(f_runs, "bluetooth.bdaddr"));   /* A: phone_bt */
    CHECK(BT_PART(j, " joining " A_MAC));
    for (int i = 0; i < 6; i++) at(j, now + 5);   /* 20 s later B: set, stored, then the up */
    const char *up1 = strstr(f_runs, "connection up id jumpbox-phone-bt"), *set_b = strstr(f_runs, "bluetooth.bdaddr " B_MAC);
    CHECK(up1 && set_b && up1 < set_b);
    const char *up2 = set_b ? strstr(set_b, "connection up id jumpbox-phone-bt") : NULL;
    CHECK(up2 != NULL);
    CHECK_STR(cmd(j, "get phone_bt"), "OK " B_MAC);
    CHECK_STR(cmd(j, "get bt_pref"), "OK " A_MAC ":1," B_MAC ":1," C_MAC ":0");
    CHECK(BT_PART(j, " joining " B_MAC));
    for (int i = 0; i < 4; i++) at(j, now + 5);   /* the up (15 s) is over */
    CHECK(BT_PART(j, " waiting \"\""));   /* after the last candidate: the wait */
    for (int i = 0; i < 60; i++) at(j, now + 5);
    CHECK(!strstr(f_runs, C_MAC));   /* auto 0: never tried */
    CHECK(count(f_runs, "bluetooth.bdaddr " A_MAC) >= 1);   /* the next round starts with A again */
    f_bnep = 1;   /* a tether up stops every try */
    for (int i = 0; i < 6; i++) at(j, now + 5);
    CHECK(BT_PART(j, " idle \"\""));
    f_runs[0] = 0;
    for (int i = 0; i < 120; i++) at(j, now + 5);
    CHECK(count(f_runs, "connection up id jumpbox-phone-bt") == 0 && !strstr(f_runs, "bluetooth.bdaddr"));
    f_bnep = 0;
    CHECK_STR(cmd(j, "radio bt off"), "OK");   /* mid-run: the tries stop */
    CHECK(BT_PART(j, " radio-off \"\""));
    f_runs[0] = 0;
    for (int i = 0; i < 120; i++) at(j, now + 5);
    CHECK(count(f_runs, "connection up id jumpbox-phone-bt") == 0 && !strstr(f_runs, "bluetooth.bdaddr"));
    jbd_close(j);
    /* Bluetooth off: no tries */
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nbt_radio=0\nbt_pref=" A_MAC ":1\nphone_bt=" A_MAC "\n", NULL);
    j = open_jbd();
    f_runs[0] = 0;
    for (int i = 0; i < 120; i++) at(j, now + 5);
    CHECK(count(f_runs, "connection up id jumpbox-phone-bt") == 0 && BT_PART(j, " radio-off \"\""));
    jbd_close(j);
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\n", NULL);
    j = open_jbd();
    CHECK_STR(cmd(j, "set bt_pref " A_MAC ":1"), "ERR use bt pref");
    CHECK_STR(cmd(j, "bt pref " B_MAC ":0 " A_MAC ":1"), "OK");
    CHECK_STR(cmd(j, "get bt_pref"), "OK " B_MAC ":0," A_MAC ":1");
    CHECK_STR(cmd(j, "set bt_autojoin 0"), "OK");
    CHECK(BT_PART(j, " off \"\""));
    CHECK_STR(cmd(j, "bt pref -"), "OK");
    CHECK_STR(cmd(j, "get bt_pref"), "OK -");
    /* phone bt <C> appends C:1; phone forget bt drops it */
    CHECK_STR(nm_cmd(j, "phone bt " C_MAC), "OK");
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK_STR(cmd(j, "get bt_pref"), "OK " C_MAC ":1");
    CHECK_STR(nm_cmd(j, "phone bt " A_MAC), "OK");
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK_STR(cmd(j, "get bt_pref"), "OK " C_MAC ":1," A_MAC ":1");
    for (int i = 0; i < 20; i++) jbd_tick(j, now += 0.5);
    CHECK_STR(nm_cmd(j, "phone forget bt"), "OK");
    CHECK_STR(cmd(j, "get bt_pref"), "OK " C_MAC ":1");
    CHECK_STR(cmd(j, "get phone_bt"), "OK -");
    jbd_close(j);
}

/* the phone zone follows wlan0: joined to the profile whose uuid is phone_hotspot, wlan0 is in it; any other network,
 * or the setting forgotten, and it is Wi-Fi again. The verbs store the setting */
/* a verb that takes NetworkManager's one slot: the checker's own route writes go first */
static const char *nm_cmd(jbd_t *j, const char *line)
{
    for (int i = 0; i < 40 && !strcmp(cmd(j, line), "ERR busy: wait"); i++) jbd_tick(j, now += 0.5);
    return reply;
}

static void test_phone_zone(void)
{
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nphone_hotspot=" PU "\n", NULL);
    f_phone_prof = 1;
    snprintf(f_con, sizeof f_con, "Phone");
    jbd_t *j = open_jbd();
#define WLAN_TO(z) (strstr(slurp(run, "guard.nft"), "\t\tiifname \"wlan0\" jump z_" z "\n") != NULL)
    cmd(j, "wifi");
    for (int i = 0; i < 6; i++) jbd_tick(j, now += 0.5);
    CHECK(WLAN_TO("wifi"));
    CHECK_STR(cmd(j, "wifi connect Pixel"), "OK");
    for (int i = 0; i < 20; i++) jbd_tick(j, now += 0.5);
    CHECK(!strcmp(f_con, "Pixel") && WLAN_TO("phone"));
    CHECK_STR(cmd(j, "wifi connect Phone"), "OK");
    for (int i = 0; i < 20; i++) jbd_tick(j, now += 0.5);
    CHECK(!strcmp(f_con, "Phone") && WLAN_TO("wifi"));
    CHECK_STR(cmd(j, "wifi connect Pixel"), "OK");
    for (int i = 0; i < 20; i++) jbd_tick(j, now += 0.5);
    CHECK(WLAN_TO("phone"));
    f_runs[0] = 0;
    CHECK_STR(nm_cmd(j, "phone forget hotspot"), "OK");
    CHECK_STR(cmd(j, "get phone_hotspot"), "OK -");
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK(strstr(f_runs, "nmcli connection delete uuid " PU " \n") && WLAN_TO("wifi"));
    /* a new phone hotspot: its uuid (the one nmcli was given) is stored once nmcli succeeded; Bluetooth: the MAC */
    f_runs[0] = 0;
    CHECK_STR(nm_cmd(j, "phone hotspot Pixel password1"), "OK");
    CHECK_STR(cmd(j, "get phone_hotspot"), "OK -");   /* not before */
    char u[64], want[160];
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK(sscanf(cmd(j, "get phone_hotspot"), "OK %63s", u) == 1 && strlen(u) == 36);
    snprintf(want, sizeof want, "con-name jumpbox-phone-hs connection.uuid %s ssid Pixel ", u);
    CHECK(strstr(f_runs, want) != NULL);
    for (int i = 0; i < 20; i++) jbd_tick(j, now += 0.5);   /* the earlier ones: one nmcli at a time */
    CHECK_STR(nm_cmd(j, "phone bt AA:BB:CC:DD:EE:FF"), "OK");
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK_STR(cmd(j, "get phone_bt"), "OK aa:bb:cc:dd:ee:ff");
    for (int i = 0; i < 20; i++) jbd_tick(j, now += 0.5);
    CHECK_STR(nm_cmd(j, "phone forget bt"), "OK");
    CHECK_STR(cmd(j, "get phone_bt"), "OK -");
#undef WLAN_TO
    jbd_close(j);
}

/* fail-closed: wlan0's link changes (here NetworkManager moved it from the phone's hotspot to another network) and
 * the ruleset has wlan0 in Wi-Fi at the very next look, before NetworkManager is read again; back in the phone zone
 * only after a fresh read shows the phone's hotspot */
static void test_phone_zone_carrier(void)
{
    char d[160], mk[200];
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nphone_hotspot=" PU "\n", NULL);
    f_phone_prof = 1;
    snprintf(f_con, sizeof f_con, "Pixel");
    snprintf(d, sizeof d, "%s/sys/class/net/wlan0", root);
    snprintf(mk, sizeof mk, "mkdir -p %s", d);
    if (system(mk)) exit(1);
    put_file(d, "operstate", "up\n");
    put_file(d, "carrier", "1\n");
    put_file(d, "carrier_changes", "4\n");
    lk_sys_root = root;
    jbd_t *j = open_jbd();
#define WLAN_TO(z) (strstr(slurp(run, "guard.nft"), "\t\tiifname \"wlan0\" jump z_" z "\n") != NULL)
    cmd(j, "wifi");
    for (int i = 0; i < 6; i++) jbd_tick(j, now += 0.5);
    CHECK(WLAN_TO("phone"));
    snprintf(f_con, sizeof f_con, "Work");   /* a flap between two looks: only carrier_changes tells */
    put_file(d, "carrier_changes", "6\n");
    jbd_tick(j, now += 1);
    CHECK(WLAN_TO("wifi"));
    for (int i = 0; i < 10; i++) jbd_tick(j, now += 0.5);
    CHECK(WLAN_TO("wifi"));
    snprintf(f_con, sizeof f_con, "Pixel");   /* back on the phone's hotspot: Wi-Fi until NetworkManager says so */
    put_file(d, "operstate", "dormant\n");
    jbd_tick(j, now += 1);
    CHECK(WLAN_TO("wifi"));
    for (int i = 0; i < 6; i++) jbd_tick(j, now += 0.5);
    CHECK(WLAN_TO("phone"));
#undef WLAN_TO
    jbd_close(j);
    lk_sys_root = "";
}

/* the firewall guard: loaded at open whatever the hotspot does, timed openings through nft, kept across a restart */
static void test_fw(void)
{
    char p[160];
    fresh(NULL, NULL);
    f_runs[0] = 0;
    jbd_t *j = open_jbd();
    snprintf(p, sizeof p, "nft -f %s/guard.nft \n", run);
    CHECK(strstr(f_runs, p) != NULL);   /* hotspot off: loaded anyway */
    CHECK(strstr(slurp(run, "guard.nft"), "table inet cp0_guard {\n") != NULL);
    CHECK_STR(field(j, "ap"), "0");
    CHECK(!strstr(jbd_dry_log(j), "nft"));   /* not part of the journaled (undone) plan */
    at(j, now);   /* first tick: the table is checked */
    CHECK(strstr(f_runs, "nft list set inet cp0_guard ftp \n") != NULL);

    f_runs[0] = 0;
    CHECK_STR(cmd(j, "fw open ftp 10"), "OK");
    CHECK(strstr(f_runs, "nft flush set inet cp0_guard ftp; add element inet cp0_guard ftp { 21 timeout 600s, 50000 timeout 600s,"));
    CHECK(!strstr(f_runs, "ftp_ts"));   /* Tailscale not ticked */
    CHECK_STR(cmd(j, "fw allow-ftp-tailscale 1"), "OK");
    CHECK(strstr(f_runs, "add element inet cp0_guard ftp_ts { 21 timeout ") != NULL);
    CHECK(!strncmp(slurp(run, "fw"), "ftp_until=", 10) && strstr(slurp(run, "fw"), " ftp_ts=1 usbip=0 safe_until=0\n"));
    CHECK_STR(cmd(j, "fw open usbip"), "OK");
    CHECK(strstr(f_runs, "nft flush set inet cp0_guard usbip; add element inet cp0_guard usbip { 3240 timeout 180s } \n"));
    cmd(j, "fw status");
    CHECK(!strncmp(reply, "OK guard=1 armed=0 reverted=0 ftp=", 34) && atoi(reply + 34) >= 598 && atoi(reply + 34) <= 600);
    CHECK(strstr(reply, " ftp_tailscale=1 usbip=1 zones=wifi/wlan0,") && strstr(reply, ",tailscale/ftp/tcp/21/timed/"));
    CHECK(strstr(reply, " drops=wifi/0,eth/7,hotspot/0,") && strstr(reply, ",hotspot/usbip/tcp/3240/open/0,"));
    CHECK(strstr(reply, " bans=0 banned=- fails=- events=-") && !strchr(reply, '\n'));

    /* USB/IP is kept alive once a minute; nothing else is re-run */
    f_runs[0] = 0;
    at(j, now + 61);
    CHECK(count(f_runs, "usbip { 3240 timeout 180s }") == 1 && !strstr(f_runs, "guard.nft"));

    /* a restart (crash, Restart=on-failure) loads the guard again and puts the openings back */
    jbd_close(j);
    f_runs[0] = 0;
    j = open_jbd();
    const char *g = strstr(f_runs, p), *f = strstr(f_runs, "ftp { 21 timeout "), *t = strstr(f_runs, "ftp_ts { 21 timeout "),
               *u = strstr(f_runs, "usbip { 3240 timeout 180s }");
    CHECK(g && f && t && u && g < f && f < t && t < u);

    f_runs[0] = 0;
    CHECK_STR(cmd(j, "fw close ftp"), "OK");
    CHECK(strstr(f_runs, "nft flush set inet cp0_guard ftp; flush set inet cp0_guard ftp_ts \n") != NULL);
    CHECK_STR(cmd(j, "fw close usbip"), "OK");
    CHECK(strstr(f_runs, "nft flush set inet cp0_guard usbip \n") != NULL);
    CHECK_STR(cmd(j, "fw allow-ftp-tailscale 0"), "OK");
    CHECK_STR(slurp(run, "fw"), "ftp_until=0 ftp_ts=0 usbip=0 safe_until=0\n");
    cmd(j, "fw status");
    CHECK(!strncmp(reply, "OK guard=1 armed=0 reverted=0 ftp=0 ftp_tailscale=0 usbip=0 ", 60) && strstr(reply, ",eth/ftp/tcp/21/closed/0,"));
    CHECK_STR(cmd(j, "fw open ftp 0"), "ERR expected fw open ftp <minutes 1-240>");
    CHECK_STR(cmd(j, "fw open ssh"), "ERR expected ftp|usbip");

    /* tailscaled on another port than 41641: the minute check finds it and reloads the guard with it; a check
     * that finds the same ports again leaves the guard alone */
    f_ts = 1;
    f_ts_addrs = "\"203.0.113.139:18814\", \"10.50.0.24:51136\"";
    f_runs[0] = 0;
    at(j, now + 200);
    CHECK(strstr(f_runs, "tailscale status --json") && strstr(f_runs, "guard.nft"));
    CHECK(strstr(slurp(run, "guard.nft"), "\t\tudp dport 51136 accept\n") && !strstr(slurp(run, "guard.nft"), "41641"));
    cmd(j, "fw status");
    CHECK(strstr(reply, ",wifi/tailscale-wg/udp/51136/open/0,") != NULL);
    f_runs[0] = 0;
    at(j, now + 300);
    CHECK(strstr(f_runs, "tailscale status --json") && !strstr(f_runs, "guard.nft"));
    f_ts = 0;
    f_ts_addrs = "";
    at(j, now + 400);   /* Tailscale gone: back to the fallback */
    CHECK(strstr(slurp(run, "guard.nft"), "\t\tudp dport 41641 accept\n") != NULL);

    /* the hotspot still applies its own (forward/NAT) table after the guard */
    CHECK_STR(cmd(j, "ap on"), "OK");
    settle(j);
    CHECK(count(jbd_dry_log(j), "nft -f ") == 1 && !strstr(slurp(run, "rules.nft"), "hook input"));
    CHECK_STR(cmd(j, "off"), "OK");
    settle(j);
    jbd_close(j);
}

/* jumpbox-fw's install-time arm: armed= counts down, `fw confirm` writes fw-confirmed (what the revert timer checks),
 * a revert's fw-hold keeps jumpboxd's hands off the guard; and `fw unban` */
static void test_fw_arm_confirm_hold(void)
{
    char dl[32];
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    CHECK_STR(cmd(j, "fw confirm"), "ERR nothing to confirm");
    cmd(j, "fw status");
    CHECK(strstr(reply, "OK guard=1 armed=0 reverted=0 ") == reply);
    snprintf(dl, sizeof dl, "%lld\n", (long long)time(NULL) + 200);
    put_file(var, "fw-armed", dl);
    cmd(j, "fw status");
    CHECK(!strncmp(reply, "OK guard=1 armed=", 17) && atoi(reply + 17) >= 198 && atoi(reply + 17) <= 200);
    CHECK_STR(cmd(j, "fw confirm"), "OK");
    CHECK_STR(slurp(var, "fw-confirmed"), dl);   /* byte for byte: jumpbox-fw compares the two files */
    cmd(j, "fw status");
    CHECK(strstr(reply, " armed=0 ") != NULL);
    CHECK_STR(cmd(j, "fw confirm"), "ERR nothing to confirm");
    snprintf(dl, sizeof dl, "%lld\n", (long long)time(NULL) - 5);   /* past its deadline: the timer's business */
    put_file(var, "fw-armed", dl);
    CHECK_STR(cmd(j, "fw confirm"), "ERR nothing to confirm");

    f_runs[0] = 0;
    CHECK_STR(cmd(j, "fw unban 10.1.2.3"), "OK");
    CHECK(strstr(f_runs, "nft destroy element inet cp0_guard banned4 { 10.1.2.3 }; destroy element inet cp0_guard ssh4 "
                         "{ 10.1.2.3 } \n") != NULL);
    CHECK_STR(cmd(j, "fw unban fd7a::1"), "OK");
    CHECK(strstr(f_runs, "banned6 { fd7a::1 }") != NULL);
    CHECK_STR(cmd(j, "fw unban 10.1.2.3/8"), "ERR expected fw unban <IPv4|IPv6 address>");
    jbd_close(j);

    /* reverted: jumpboxd neither loads nor reloads the guard, and the hotspot still runs */
    put_file(var, "fw-hold", "");
    f_runs[0] = 0;
    j = open_jbd();
    at(j, now + 61);
    CHECK(!strstr(f_runs, "guard.nft") && !strstr(f_runs, "list set"));
    cmd(j, "fw status");
    CHECK(strstr(reply, " reverted=1 ") != NULL);
    CHECK_STR(cmd(j, "ap on"), "OK");
    settle(j);
    CHECK(strstr(jbd_dry_log(j), "nft -f ") && strstr(jbd_dry_log(j), "iw dev wlan0 interface add ap0"));
    CHECK_STR(cmd(j, "off"), "OK");
    settle(j);
    jbd_close(j);
}

/* Links: the temporary link-local address on eth0, through `ip` (never saved; the kernel's lifetime ends it), and the
 * Cambium switch, kept in fw-policy */
static void test_linklocal_and_cambium(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    f_runs[0] = 0;
    f_ll = 0;
    CHECK_STR(cmd(j, "linklocal status"), "OK off 0");
    CHECK_STR(cmd(j, "linklocal on"), "OK on 1799");
    CHECK(strstr(f_runs, "ip addr replace 169.254.1.250/16 dev eth0 valid_lft 1800 preferred_lft 1800 \n") != NULL);
    CHECK_STR(cmd(j, "linklocal on"), "OK on 1799");   /* again: renewed, not doubled */
    CHECK_STR(cmd(j, "linklocal off"), "OK off 0");
    CHECK(strstr(f_runs, "ip addr del 169.254.1.250/16 dev eth0 \n") != NULL);
    CHECK_STR(cmd(j, "linklocal off"), "OK off 0");
    CHECK(!strncmp(cmd(j, "linklocal maybe"), "ERR expected linklocal", 22));
    CHECK(strstr(slurp(run, "guard.nft"), "udp sport 161 meta nfproto ipv4 update @cambium4") != NULL);
    cmd(j, "fw status");
    CHECK(strstr(reply, ",eth/cambium-snmp/udp/162/open/0,") && strstr(reply, " cambium=1 cpeers=-"));
    CHECK_STR(cmd(j, "fw cambium off"), "OK");
    CHECK(!strstr(slurp(run, "guard.nft"), "@cambium4 {") && strstr(slurp(var, "fw-policy"), "cambium=0\n"));
    cmd(j, "fw status");
    CHECK(strstr(reply, ",eth/cambium-snmp/udp/162/closed/0,") && strstr(reply, " cambium=0 cpeers=-"));
    jbd_close(j);
    j = open_jbd();   /* kept across a restart */
    CHECK(!strstr(slurp(run, "guard.nft"), "@cambium4 {"));
    CHECK_STR(cmd(j, "fw cambium all"), "OK");
    CHECK(strstr(slurp(run, "guard.nft"), "@cambium4 {") != NULL);
    jbd_close(j);
}

/* the user's policy: custom rules, kept in <var>/fw-policy across a restart; a change that
 * would cut the caller's own connection is refused; an opted-in try undoes itself; safe mode for the screen only */
static void test_fw_policy(void)
{
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    cmd(j, "fw status");
    CHECK(strstr(reply, " events=- keep=wifi/ssh/tcp/22,") && strstr(reply, " custom=- safe=0 blocked=-"));
    f_runs[0] = 0;
    CHECK_STR(cmd(j, "fw allow eth udp 161"), "OK 1");
    CHECK(strstr(f_runs, "guard.nft") && strstr(slurp(run, "guard.nft"), "\t\tudp dport 161 accept\n"));
    CHECK_STR(cmd(j, "fw deny eth tcp 23 10.20.0.7"), "OK 2");
    CHECK_STR(cmd(j, "fw deny hotspot tcp 22"), "ERR ssh (tcp 22) on the hotspot is always reachable: it can't be blocked");
    CHECK_STR(cmd(j, "fw deny ap0 tcp 22"), "ERR unknown zone ap0");
    CHECK_STR(cmd(j, "fw allow eth udp 161"), "ERR the same rule is already there (#1)");
    CHECK_STR(slurp(var, "fw-policy"), "cambium=1\nnext=3\nrule=1 allow eth udp 161 -\nrule=2 deny eth tcp 23 10.20.0.7\n");
    cmd(j, "fw status");
    CHECK(strstr(reply, " custom=1/allow/eth/udp/161/-,2/deny/eth/tcp/23/10.20.0.7 ") != NULL);
    /* kept across a restart (and so a reboot: <var>) */
    jbd_close(j);
    j = open_jbd();
    CHECK(strstr(slurp(run, "guard.nft"), "\t\tudp dport 161 accept\n") != NULL);

    /* the caller's own connection (jbweb's requester via ...) */
    CHECK_STR(cmd(j, "fw allow other tcp 8780"), "OK 3");
    CHECK_STR(cmd(j, "fw unallow 3 via other 8780 10.9.0.5"),
              "ERR This would cut off your own connection via another interface (10.9.0.5, port 8780) - use another route first");
    CHECK_STR(cmd(j, "fw deny other tcp 22 via other 22 10.9.0.5"),
              "ERR This would cut off your own connection via another interface (10.9.0.5, port 22) - use another route first");
    CHECK_STR(cmd(j, "fw deny other tcp 22 10.9.0.6 via other 22 10.9.0.5"), "OK 4");   /* another source: fine */
    CHECK_STR(cmd(j, "fw unallow 3 via hotspot 8780 10.77.0.5"), "OK");   /* the hotspot is baseline anyway */
    CHECK_STR(cmd(j, "fw unallow 3"), "ERR no such custom rule");
    CHECK_STR(cmd(j, "fw unallow x"), "ERR expected fw unallow <id>");

    /* try: the previous policy comes back unless confirmed */
    CHECK_STR(cmd(j, "fw allow eth tcp 8080 try"), "OK 5");
    cmd(j, "fw status");
    CHECK(!strncmp(reply, "OK guard=1 armed=", 17) && atoi(reply + 17) >= 298 && atoi(reply + 17) <= 300);
    CHECK_STR(cmd(j, "fw confirm"), "OK");
    CHECK(strstr(slurp(var, "fw-policy"), "rule=5 allow eth tcp 8080 -\n") != NULL);
    CHECK_STR(cmd(j, "fw allow eth tcp 8081 try"), "OK 6");
    jbd_test_try_expire(j);
    at(j, now + 1);
    CHECK(!strstr(slurp(var, "fw-policy"), "8081") && strstr(slurp(var, "fw-policy"), "8080"));
    CHECK(!strstr(slurp(run, "guard.nft"), "8081"));
    CHECK(strstr(field(j, "err"), "not confirmed, so it was undone") != NULL);

    /* safe mode: the screen (root or pi) only, kept across a restart */
    CHECK_STR(cmd(j, "fw safe 30"), "ERR safe mode is only for the Cardputer's own screen");   /* -1: not a socket peer */
    jbd_test_peer_uid(j, 4242);
    CHECK_STR(cmd(j, "fw safe 30"), "ERR safe mode is only for the Cardputer's own screen");
    jbd_test_peer_uid(j, 0);
    f_runs[0] = 0;
    CHECK_STR(cmd(j, "fw safe 30"), "OK");
    CHECK(strstr(f_runs, "nft flush set inet cp0_guard safe; add element inet cp0_guard safe { 22 timeout 1800s, 8780 timeout "
                         "1800s, 8443 timeout 1800s } \n") != NULL);
    cmd(j, "fw status");
    CHECK(strstr(reply, " safe=1800 ") || strstr(reply, " safe=1799 "));
    CHECK_STR(cmd(j, "fw safe 61"), "ERR expected fw safe <minutes 1-60>");
    jbd_close(j);
    f_runs[0] = 0;
    j = open_jbd();
    CHECK(strstr(f_runs, "add element inet cp0_guard safe { 22 timeout 1") != NULL);
    jbd_close(j);
}

/* no guard, no hotspot: the plan table has no input chain, so it never comes up alone */
static void test_fw_guard_failure(void)
{
    fresh(NULL, NULL);
    f_nft_fail = 1;
    jbd_t *j = open_jbd();
    CHECK(strstr(field(j, "err"), "firewall guard not loaded: Error: Could not process rule") != NULL);
    CHECK_STR(cmd(j, "fw open ftp 5"), "ERR firewall guard not loaded");
    cmd(j, "fw status");
    CHECK(!strncmp(reply, "OK guard=0 ", 11));
    CHECK_STR(cmd(j, "ap on"), "OK");
    settle(j);
    CHECK(!strstr(jbd_dry_log(j), "nft -f") && !strstr(jbd_dry_log(j), "iw dev wlan0 interface add"));
    CHECK_STR(field(j, "ap"), "0");
    CHECK(strstr(field(j, "err"), "firewall failed, turned off: firewall guard not loaded") != NULL);
    /* the next minute's check loads it; then the hotspot may start */
    f_nft_fail = 0;
    at(j, now + 61);
    CHECK_STR(cmd(j, "ap on"), "OK");
    settle(j);
    CHECK(strstr(jbd_dry_log(j), "nft -f ") != NULL && strstr(jbd_dry_log(j), "iw dev wlan0 interface add ap0"));
    CHECK_STR(cmd(j, "fw open ftp 5"), "OK");
    CHECK_STR(cmd(j, "off"), "OK");
    settle(j);
    jbd_close(j);
}

/* setup_done: a jumpbox.conf without the key is an existing box's (1); no file at all is a first boot (0, saved) */
static void test_setup_done_migration(void)
{
    char p[160];
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    CHECK_STR(cmd(j, "get setup_done"), "OK 1");
    jbd_close(j);
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nsetup_done=0\n", NULL);
    j = open_jbd();
    CHECK_STR(cmd(j, "get setup_done"), "OK 0");
    jbd_close(j);
    fresh(NULL, NULL);
    snprintf(p, sizeof p, "%s/jumpbox.conf", etc);
    unlink(p);
    j = open_jbd();
    CHECK_STR(cmd(j, "get setup_done"), "OK 0");
    CHECK(strstr(slurp(etc, "jumpbox.conf"), "\nsetup_done=0\n") != NULL);   /* written: stays a first boot until done */
    jbd_close(j);
    /* a conf that does not parse is still a configured box's: never Set up's first boot */
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nsetup_done=0\nbogus=1\n", NULL);
    j = open_jbd();
    CHECK(strstr(field(j, "err"), "jumpbox.conf: ") != NULL);
    CHECK_STR(cmd(j, "get setup_done"), "OK 1");
    jbd_close(j);
}

/* phone-bt's device is the bnep* in no bridge: a laptop on cp0's Bluetooth network holds bnep0 (a pan0 port), so
 * the phone's tether is bnep1, and the uplink, NAT and the drop of new inbound connections follow it */
static void test_phone_bt_tether(void)
{
    char p[160];
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nphone_bt=aa:bb:cc:dd:ee:ff\nuplink_order=phone-bt,wifi\n", NULL);
    snprintf(p, sizeof p, "mkdir -p %s/bnep1", netd);
    if (system(p)) exit(1);
    snprintf(p, sizeof p, "%s/bnep0", netd);
    put_file(p, "master", "");   /* in sysfs a link to pan0: only that it is there matters */
    f_bnep = 1;
    jbd_t *j = open_jbd();
    CHECK_STR(cmd(j, "on"), "OK");
    at(j, now + 1);
    CHECK_STR(field(j, "uplink"), "phone-bt");
    const char *rs = slurp(run, "rules.nft");
    CHECK(strstr(rs, "\t\tip saddr 10.77.0.0/24 oifname \"bnep1\" masquerade\n") != NULL);
    CHECK(strstr(rs, "\t\tiifname { \"wlan0\", \"bnep1\", \"eth0\" } ct state new drop\n") != NULL);
    CHECK(strstr(rs, "\t\tiifname \"bnep*\" ct state new drop\n") != NULL);
    CHECK(!strstr(rs, "\"bnep0\""));   /* the NAP's port: pan0's business */
    CHECK(!strstr(rs, "pan0"));
    CHECK_STR(cmd(j, "off"), "OK");
    settle(j);
    jbd_close(j);
}

/* wlan0 joins the phone's hotspot but the guard does not load: fw_phone_wlan stays the loaded zone (Wi-Fi), the load
 * is not retried every tick, and the next minute's check loads the phone zone */
static void test_phone_zone_load_fails(void)
{
    fresh("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nphone_hotspot=" PU "\n", NULL);
    f_phone_prof = 1;
    snprintf(f_con, sizeof f_con, "Phone");
    jbd_t *j = open_jbd();
    cmd(j, "wifi");
    for (int i = 0; i < 6; i++) jbd_tick(j, now += 0.5);
    CHECK(strstr(cmd(j, "fw status"), " zones=wifi/wlan0,") != NULL);
    f_nft_fail = 1;
    f_runs[0] = 0;
    CHECK_STR(cmd(j, "wifi connect Pixel"), "OK");
    for (int i = 0; i < 20; i++) jbd_tick(j, now += 0.5);
    CHECK(!strcmp(f_con, "Pixel") && count(f_runs, "guard.nft") == 1);   /* tried once */
    CHECK(strstr(cmd(j, "fw status"), " zones=wifi/wlan0,") != NULL);     /* still what is loaded */
    f_nft_fail = 0;
    for (int i = 0; i < 20; i++) jbd_tick(j, now += 0.5);
    CHECK(count(f_runs, "guard.nft") == 1);
    jbd_tick(j, now += 40);   /* fw_sync */
    CHECK(count(f_runs, "guard.nft") == 2);
    CHECK(strstr(cmd(j, "fw status"), " zones=wifi/-,") != NULL);
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK(count(f_runs, "guard.nft") == 2);
    jbd_close(j);
}

/* usb=: 1 when a UDC is configured (cabled to a host), 0 when one exists but isn't, - when there is none */
static void test_usb_state(void)
{
    char d[128], c[400];
    snprintf(d, sizeof d, "%s/udc", root);
    snprintf(c, sizeof c, "rm -rf %s && mkdir -p %s", d, d);
    fresh(NULL, NULL);
    jbd_t *j = open_jbd();
    if (system(c)) exit(1);
    CHECK(strstr(cmd(j, "status"), " usb=- wifi_radio=1 bt_radio=1 err=") != NULL);
    snprintf(c, sizeof c, "%s/x", d);
    mkdir(c, 0755);
    put_file(c, "state", "not attached\n");
    CHECK(strstr(cmd(j, "status"), " usb=0 wifi_radio=1 bt_radio=1 err=") != NULL);
    put_file(c, "state", "configured\n");
    CHECK(strstr(cmd(j, "status"), " usb=1 wifi_radio=1 bt_radio=1 err=") != NULL);
    snprintf(c, sizeof c, "rm -rf %s", d);   /* the other tests: no UDC */
    if (system(c)) exit(1);
    jbd_close(j);
}

/* radio wifi|bt on|off: nmcli / rfkill, the setting kept across a restart, the gates while off */
static void test_radio(void)
{
    char d[400];
    snprintf(d, sizeof d, "%s/rfkill", root);
    jbd_test_rfkill_dir(d);
    fresh(NULL, NULL);
    snprintf(d, sizeof d, "rm -rf %s/rfkill && mkdir -p %s/rfkill/rfkill0 %s/rfkill/rfkill1", root, root, root);
    if (system(d)) exit(1);
    snprintf(d, sizeof d, "%s/rfkill/rfkill0", root);
    put_file(d, "type", "wlan\n"); put_file(d, "soft", "0\n");
    snprintf(d, sizeof d, "%s/rfkill/rfkill1", root);
    put_file(d, "type", "bluetooth\n"); put_file(d, "soft", "0\n");
    jbd_t *j = open_jbd();
    CHECK_STR(field(j, "wifi_radio"), "1");
    f_runs[0] = 0;
    CHECK_STR(cmd(j, "radio wifi off"), "OK");
    CHECK(strstr(f_runs, "nmcli radio wifi off \n") != NULL);
    cmd(j, "status");
    CHECK(strstr(reply, " wifi_radio=0 bt_radio=1 err=") != NULL);
    CHECK_STR(cmd(j, "on"), "ERR Wi-Fi is off: turn it on first");
    CHECK_STR(cmd(j, "ap on"), "ERR Wi-Fi is off: turn it on first");
    CHECK_STR(cmd(j, "wifi connect Phone"), "ERR Wi-Fi is off");
    CHECK_STR(cmd(j, "uplink try wifi"), "ERR Wi-Fi is off");
    CHECK_STR(cmd(j, "uplink try phone-hotspot"), "ERR Wi-Fi is off");
    CHECK_STR(cmd(j, "set wifi_radio 1"), "ERR use radio wifi|bt on|off");
    CHECK_STR(cmd(j, "get wifi_radio"), "OK 0");
    CHECK_STR(cmd(j, "radio bt off"), "OK");
    CHECK(slurp(d, "soft")[0] == '1');
    snprintf(d, sizeof d, "%s/rfkill/rfkill0", root);
    CHECK(slurp(d, "soft")[0] == '0');   /* the wlan one is not Bluetooth */
    f_runs[0] = 0;   /* an import keeps the live radio state */
    CHECK_STR(import_all(j, "[settings]\nwifi_radio=1\nbt_radio=1\n[profiles]\n"), "OK");
    CHECK_STR(field(j, "wifi_radio"), "0");
    CHECK_STR(field(j, "bt_radio"), "0");
    CHECK(!strstr(f_runs, "radio wifi on"));
    CHECK_STR(cmd(j, "phone bt aa:bb:cc:dd:ee:ff"), "ERR Bluetooth is off");
    CHECK_STR(cmd(j, "uplink try phone-bt"), "ERR Bluetooth is off");
    jbd_close(j);
    /* a restart keeps both off: turns them off again, never on */
    f_runs[0] = 0;
    j = open_jbd();
    CHECK(strstr(f_runs, "nmcli radio wifi off \n") != NULL && !strstr(f_runs, "radio wifi on"));
    CHECK_STR(field(j, "wifi_radio"), "0");
    CHECK_STR(field(j, "bt_radio"), "0");
    CHECK_STR(cmd(j, "radio wifi on"), "OK");
    CHECK(strstr(f_runs, "nmcli radio wifi on \n") != NULL);
    CHECK_STR(cmd(j, "radio bt on"), "OK");
    snprintf(d, sizeof d, "%s/rfkill/rfkill1", root);
    CHECK(slurp(d, "soft")[0] == '0');
    CHECK_STR(cmd(j, "on"), "OK");
    CHECK_STR(cmd(j, "radio wifi off"), "OK the hotspot is off too");
    CHECK_STR(field(j, "ap"), "0");
    settle(j);
    jbd_close(j);
    /* last state on, Wi-Fi off: the hotspot is not restored */
    put_file(var, "last", "ap=1\nrouting=1\n");
    j = open_jbd();
    CHECK_STR(field(j, "wifi_radio"), "0");
    CHECK_STR(field(j, "ap"), "0");
    CHECK_STR(field(j, "err"), "Wi-Fi is off: the hotspot was not started");
    jbd_close(j);
    /* no Bluetooth adapter */
    snprintf(d, sizeof d, "rm -rf %s/rfkill/rfkill1", root);
    if (system(d)) exit(1);
    j = open_jbd();
    CHECK_STR(cmd(j, "radio bt off"), "ERR no Bluetooth adapter");
    CHECK_STR(field(j, "bt_radio"), "1");   /* unchanged */
    /* Bluetooth on: an adapter that appears later is left as it is */
    snprintf(d, sizeof d, "mkdir -p %s/rfkill/rfkill1", root);
    if (system(d)) exit(1);
    snprintf(d, sizeof d, "%s/rfkill/rfkill1", root);
    put_file(d, "type", "bluetooth\n"); put_file(d, "soft", "0\n");
    for (int i = 0; i < 12; i++) jbd_tick(j, now += 0.5);
    CHECK(slurp(d, "soft")[0] == '0');
    CHECK_STR(cmd(j, "radio bt off"), "OK");
    jbd_close(j);
    /* Bluetooth off, the adapter only appears after open (UART attach at boot): the next look blocks it again */
    snprintf(d, sizeof d, "rm -rf %s/rfkill/rfkill1", root);
    if (system(d)) exit(1);
    j = open_jbd();
    CHECK_STR(field(j, "bt_radio"), "0");
    snprintf(d, sizeof d, "mkdir -p %s/rfkill/rfkill1", root);
    if (system(d)) exit(1);
    snprintf(d, sizeof d, "%s/rfkill/rfkill1", root);
    put_file(d, "type", "bluetooth\n"); put_file(d, "soft", "0\n");
    for (int i = 0; i < 12; i++) jbd_tick(j, now += 0.5);
    CHECK(slurp(d, "soft")[0] == '1');
    jbd_close(j);
    jbd_test_rfkill_dir("");
}

/* JumpBox off, wlan0 on Home (on Pixel, the phone hotspot, with phone), the saved profiles read and auto-join's first
 * look done with Shed out of range; then Shed in range as shed_range says. The run log from open */
static jbd_t *home_open(const char *conf_text, int phone, int shed_auto, int shed_range)
{
    fresh(conf_text, NULL);
    f_home = 1;
    f_phone_prof = phone, f_shed_auto = shed_auto, f_shed_range = 0;
    snprintf(f_con, sizeof f_con, "%s", phone ? "Pixel" : "Home");
    put_file(var, "wifi-via", "Van Home\n");
    f_runs[0] = 0;
    jbd_t *j = open_jbd();
    cmd(j, "wifi");
    for (int i = 0; i < 8; i++) jbd_tick(j, now += 0.5);
    f_shed_range = shed_range;
    return j;
}

/* the preferred order: NetworkManager's autoconnect-priority, top highest, only once the user saved an order */
static void test_wifi_order(void)
{
    jbd_t *j = home_open("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nphone_hotspot=" PU "\n", 1, 1, 1);
    for (int i = 0; i < 16; i++) jbd_tick(j, now += 0.5);
    CHECK(count(f_runs, "autoconnect-priority ") == 1 && strstr(f_runs, "uuid " PU " ") != NULL);   /* the hotspot's only */
    CHECK_STR(cmd(j, "get wifi_order"), "OK -");
    CHECK_STR(cmd(j, "set wifi_order " SU), "ERR use wifi order");
    CHECK_STR(cmd(j, "wifi order Shed Pixel Home"), "OK");   /* the phone hotspot keeps its Uplink-order place */
    CHECK_STR(cmd(j, "get wifi_order"), "OK " SU "," HU);
    for (int i = 0; i < 12; i++) jbd_tick(j, now += 0.5);
    CHECK(count(f_runs, MOD "uuid " SU " ipv4.route-metric 110 ipv6.route-metric 110 connection.autoconnect-priority 20 \n") == 1);
    CHECK(count(f_runs, MOD "uuid " HU " ipv4.route-metric 110 ipv6.route-metric 110 connection.autoconnect-priority 10 \n") == 1);
    CHECK(!strstr(f_runs, "uuid " VU " ipv4.route-metric 110 ipv6.route-metric 110 connection.autoconnect-priority"));
    /* the very next "wifi" reply shows the written priorities (no re-read of the profiles needed) */
    int sp = -1, hp = -1, sig, age;
    const char *w = strstr(cmd(j, "wifi"), " Shed \"\" ");
    CHECK(w && sscanf(w + 9, "%d %d %d", &sig, &age, &sp) == 3 && sp == 20);
    w = strstr(reply, " Home \"\" ");
    CHECK(w && sscanf(w + 9, "%d %d %d", &sig, &age, &hp) == 3 && hp == 10);
    CHECK_STR(cmd(j, "wifi order Nope"), "ERR no saved network Nope");
    CHECK_STR(cmd(j, "wifi order Home Nope"), "ERR no saved network Nope");   /* refused whole */
    CHECK_STR(cmd(j, "get wifi_order"), "OK " SU "," HU);
    CHECK_STR(cmd(j, "wifi auto Van 1"), "ERR joins through Home: connect by hand");
    CHECK_STR(nm_cmd(j, "wifi auto Shed 0"), "OK");
    CHECK(strstr(f_runs, "nmcli connection modify uuid " SU " connection.autoconnect no \n") != NULL);
    CHECK_STR(cmd(j, "wifi order -"), "OK");
    CHECK_STR(cmd(j, "get wifi_order"), "OK -");
    jbd_close(j);
    /* a uuid whose profile is gone is skipped: the rest keep their order */
    j = home_open("ssid=JumpBox-TEST\npsk=Secr3tPassW0\nwifi_order=44444444-4444-4444-8444-444444444444," SU "," HU "\n", 0, 1, 1);
    for (int i = 0; i < 12; i++) jbd_tick(j, now += 0.5);
    CHECK(count(f_runs, "uuid " SU " ipv4.route-metric 110 ipv6.route-metric 110 connection.autoconnect-priority 20 \n") == 1);
    CHECK(count(f_runs, "uuid " HU " ipv4.route-metric 110 ipv6.route-metric 110 connection.autoconnect-priority 10 \n") == 1);
    CHECK(!strstr(f_runs, "44444444-"));
    CHECK(!strncmp(cmd(j, "wifi"), "OK up Home ", 11));
    CHECK(strstr(reply, " Home \"\" 60 -1 10 1 Shed \"\" -1 -1 20 1 Van Home 40 -1 0 0") != NULL);   /* six fields each; the written priorities */
    /* with an order, the uplink's Wi-Fi join takes the best-ranked in range, not the strongest (Home 60, Shed 50) */
    cmd(j, "wifi scan");
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK(strstr(cmd(j, "wifi"), " Shed \"\" 50 ") != NULL);
    CHECK_STR(nm_cmd(j, "uplink try wifi"), "OK");
    for (int i = 0; i < 4; i++) jbd_tick(j, now += 0.5);
    CHECK(strstr(f_runs, "connection up uuid " SU) && !strstr(f_runs, "connection up uuid " HU));
    jbd_close(j);
}

/* look until t: 1 if Shed's join appeared */
static int shed_join_by(jbd_t *j, double t)
{
    while (now < t && !strstr(f_runs, "connection up uuid " SU)) jbd_tick(j, now += 0.5);
    return strstr(f_runs, "connection up uuid " SU) != NULL;
}

/* auto-join: from a lower to a higher network in the order, every autofind_every s, JumpBox on or off */
static void test_autojoin(void)
{
    static const char *const C = "ssid=JumpBox-TEST\npsk=Secr3tPassW0\nwifi_order=" SU "," HU "\n";
    for (int on = 0; on < 2; on++) {
        jbd_t *j = home_open(C, 0, 1, 1);
        f_clients = 0;   /* on: nobody on the hotspot (else waiting: clients in use) */
        if (on) CHECK_STR(cmd(j, "on"), "OK");
        f_runs[0] = 0;
        double t0 = now;
        CHECK(!shed_join_by(j, t0 + 40));   /* the first look: Shed was out of range */
        CHECK(shed_join_by(j, t0 + 70));
        CHECK_STR(cmd(j, "autojoin"), "OK joining Shed off \"\" \"\"");
        for (int i = 0; i < 10; i++) jbd_tick(j, now += 0.5);
        CHECK(!strncmp(cmd(j, "wifi"), "OK up Shed ", 11));
        CHECK_STR(cmd(j, "autojoin"), "OK idle \"\" off \"\" \"\"");
        if (!on) CHECK(!strstr(f_runs, "iw ") && !strstr(f_runs, "ap0") && !strstr(f_runs, "ping"));   /* off: NetworkManager only */
        jbd_close(j);
    }
    /* the link in use: waits (autofind_preempt off) */
    jbd_t *j = home_open(C, 0, 1, 1);
    CHECK_STR(cmd(j, "busy shell 60"), "OK");
    f_runs[0] = 0;
    CHECK(!shed_join_by(j, now + 59));
    CHECK_STR(cmd(j, "autojoin"), "OK waiting Shed off \"\" \"\"");
    jbd_close(j);
    /* Shed fails to join: back on Home, and Shed is not tried again for 600 s */
    j = home_open(C, 0, 1, 1);
    f_shed_fail = 1;
    f_runs[0] = 0;
    CHECK(shed_join_by(j, now + 70));
    double t1 = now;
    for (int i = 0; i < 10; i++) jbd_tick(j, now += 0.5);
    const char *sj = strstr(f_runs, "connection up uuid " SU);
    CHECK(sj && strstr(sj, "connection up uuid " HU));
    CHECK(!strncmp(cmd(j, "wifi"), "OK up Home ", 11) && strstr(reply, "\"Could not join Shed: back on Home\""));
    f_runs[0] = 0;
    CHECK(!shed_join_by(j, t1 + 595));
    CHECK(shed_join_by(j, t1 + 670));   /* then again */
    jbd_close(j);
    /* no switch: auto-join off, no order, the radio off, on the phone hotspot, Shed not autoconnect, out of range */
    static const struct { const char *conf; int phone, auto_, range; const char *state; } no[] = {
        {"wifi_autojoin=0\nwifi_order=" SU "," HU "\n", 0, 1, 1, "OK off \"\" off \"\" \"\""},
        {"", 0, 1, 1, "OK no-order \"\" off \"\" \"\""},
        {"wifi_radio=0\nwifi_order=" SU "," HU "\n", 0, 1, 1, "OK radio-off \"\" off \"\" \"\""},
        {"phone_hotspot=" PU "\nwifi_order=" SU "," HU "\n", 1, 1, 1, "OK idle \"\" off \"\" Pixel"},   /* the phone's hotspot is named */
        {"wifi_order=" SU "," HU "\n", 0, 0, 1, "OK idle \"\" off \"\" \"\""},
        {"wifi_order=" SU "," HU "\n", 0, 1, 0, "OK idle \"\" off \"\" \"\""}};
    for (size_t k = 0; k < sizeof no / sizeof *no; k++) {
        char c[300];
        snprintf(c, sizeof c, "ssid=JumpBox-TEST\npsk=Secr3tPassW0\n%s", no[k].conf);
        j = home_open(c, no[k].phone, no[k].auto_, no[k].range);
        f_runs[0] = 0;
        CHECK(!shed_join_by(j, now + 130));
        if (strcmp(cmd(j, "autojoin"), no[k].state)) printf("  case %zu: %s\n", k, reply);
        CHECK_STR(reply, no[k].state);
        jbd_close(j);
    }
}

int main(void)
{
    strcpy(root, "/tmp/jb_daemon_XXXXXX");
    if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    snprintf(etc, sizeof etc, "%s/etc", root);
    snprintf(var, sizeof var, "%s/var", root);
    snprintf(run, sizeof run, "%s/run", root);
    snprintf(fwd, sizeof fwd, "%s/ip_forward", root);
    jbd_test_ip_forward_path(fwd);
    snprintf(conf, sizeof conf, "%s/conf", root);
    jbd_test_ipv4_conf_dir(conf);
    snprintf(netd, sizeof netd, "%s/net", root);
    jbd_test_net_dir(netd);
    { char u[96]; snprintf(u, sizeof u, "%s/udc", root); jbd_test_udc_dir(u); }
    snprintf(cpufreq, sizeof cpufreq, "%s/cpufreq", root);
    put_governor(0, "ondemand\n");
    jbd_test_cpufreq_dir(cpufreq);

    test_on_off();
    test_setup_done_migration();
    test_ap_only_loads_nft();
    test_start_replays_before_restore();
    test_profile_on_clash();
    test_profile_add_del();
    test_idle_off();
    test_eth_replug_reapplies();
    test_status_contract();
    test_usb_state();
    test_channel_follow();
    test_channel_hold();
    test_uplink_auto();
    test_eth_moved_no_nat();
    test_internet_nonblocking();
    test_real_internet_probe();
    test_settings_reapply_ap();
    test_user_off_stays_off();
    test_close_undoes();
    test_psk_refused();
    test_ap_backoff();
    test_tailscale();
    test_clients_list();
    test_cpu_governor();
    test_wlan_powersave();
    test_reach();
    test_real_reach_child();
    test_export_import();
    test_vlan_and_native_conflicts();
    test_journal_bounded();
    test_undo_failures_keep_lock();
    test_profile_off_failure_keeps_lock();
    test_forward_already_on();
    test_arp_ignore_already_set();
    test_off_is_silent();
    test_socket();
    test_ts_later();
    test_wifi_via_over_socket();
    test_uplink_checker();
    test_phone_tether_rejoin();
    test_bt_pref_rejoin();
    test_phone_zone();
    test_phone_zone_carrier();
    test_phone_zone_load_fails();
    test_phone_bt_tether();
    test_fw();
    test_fw_guard_failure();
    test_fw_arm_confirm_hold();
    test_fw_policy();
    test_linklocal_and_cambium();
    test_radio();
    test_wifi_order();
    test_autojoin();

    char c[160];
    snprintf(c, sizeof c, "rm -rf %s", root);
    if (system(c)) {}
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    printf("test_daemon: all passed\n");
    return 0;
}
