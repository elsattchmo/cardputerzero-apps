/* Unit tests for jumpboxd's links: nmcli / tailscale parsers on captured output, the via chain on a fake clock,
 * the ctl commands over a fake command runner, and the ports from a sysfs tree in a temp dir. */
#define _GNU_SOURCE
#include "../src/daemon/links.h"

#include <ftw.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_STR(a, b) do { if (strcmp((a), (b))) { printf("FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); failures++; } } while (0)

static char *fixture(const char *name)
{
    static char buf[4][65536];
    static int k;
    char p[512];
    snprintf(p, sizeof p, "%s/%s", FIXTURES, name);
    FILE *f = fopen(p, "r");
    if (!f) { perror(p); exit(1); }
    char *b = buf[k++ % 4];
    b[fread(b, 1, sizeof buf[0] - 1, f)] = 0;
    fclose(f);
    return b;
}

static void test_nm_parsers(void)
{
    char f[4][96], con[64], uu[8][40];
    CHECK(lk_nm_fields("a\\:b:c::x\\\\", f, 4) == 4);
    CHECK_STR(f[0], "a:b");
    CHECK_STR(f[1], "c");
    CHECK_STR(f[2], "");
    CHECK_STR(f[3], "x\\");

    CHECK(lk_nm_device(fixture("nmcli_device.txt"), "wlan0", con, sizeof con) == LK_W_UP);
    CHECK_STR(con, "The Wifi");
    CHECK(lk_nm_device("wlan0:wifi:connecting (getting IP configuration):Home\n", "wlan0", con, sizeof con) == LK_W_CONNECTING);
    CHECK_STR(con, "Home");
    CHECK(lk_nm_device("wlan0:wifi:disconnected:\n", "wlan0", con, sizeof con) == LK_W_OFF && !con[0]);
    CHECK(lk_nm_device("ap0:wifi:connected:jumpbox-ap\n", "wlan0", con, sizeof con) == LK_W_OFF);

    CHECK(lk_nm_wifi_uuids(fixture("nmcli_connections.txt"), uu, 8) == 2);
    CHECK_STR(uu[1], "24015e53-2fb9-424d-8d20-023b87aae087");

    lk_net_t w[4];
    CHECK(lk_nm_profiles(fixture("nmcli_details.txt"), w, 4) == 1);   /* jumpbox-ap (mode ap) left out */
    CHECK_STR(w[0].id, "The Wifi");
    CHECK_STR(w[0].ssid, "The Wifi");
    CHECK_STR(w[0].uuid, "24015e53-2fb9-424d-8d20-023b87aae087");
    CHECK(w[0].stamp == 1795725365LL && w[0].autoconnect == 1 && w[0].signal == -1);
    CHECK(lk_nm_profiles("connection.id:preconfigured\nconnection.uuid:u1\nconnection.timestamp:0\n"
                         "connection.autoconnect:no\nconnection.autoconnect-priority:-5\n802-11-wireless.ssid:Cafe\\: Guest\n"
                         "802-11-wireless.mode:\n", w, 4) == 1);
    CHECK_STR(w[0].ssid, "Cafe: Guest");   /* the SSID, not the profile name, names it */
    CHECK(w[0].autoconnect == 0 && w[0].stamp == 0 && w[0].prio == -5);

    lk_scan_t s[8];
    int n = lk_nm_scan(" :Cafe Guest:40::11\n :Cafe Guest:60:WPA2:1\n ::30:WPA2:6\n :a\\:b:20:WPA1 WPA2:6\n", s, 8);
    CHECK(n == 2);
    CHECK_STR(s[0].ssid, "Cafe Guest");
    CHECK(s[0].signal == 60 && s[0].secure == 1 && !s[0].in_use);
    CHECK_STR(s[1].ssid, "a:b");
    CHECK(lk_nm_scan(fixture("nmcli_wifi_list.txt"), s, 8) == 1 && s[0].in_use && s[0].signal == 77 && s[0].secure);
}

static void test_ts_parse(void)
{
    lk_ts_t t;
    CHECK(lk_ts_parse(fixture("ts_status.json"), &t) == 0);
    CHECK_STR(t.state, "Running");
    CHECK(t.online == 1);
    CHECK_STR(t.addr, "100.64.0.2");
    CHECK_STR(t.tailnet, "tail-example.ts.net");
    CHECK_STR(t.url, "");
    CHECK(t.n_peer == 4);
    CHECK(t.peer[0].online && t.peer[1].online && !t.peer[2].online && !t.peer[3].online);   /* online first */
    CHECK_STR(t.peer[0].name, "laptop");              /* DNS label, not the HostName "Laptop's? " */
    CHECK_STR(t.peer[0].addr, "100.64.0.3");
    CHECK_STR(t.peer[3].name, "phone");               /* HostName "localhost" */
    CHECK(lk_ts_parse("{\"BackendState\": \"NeedsLogin\", \"AuthURL\": \"https://login.tailscale.com/a/1a2b\","
                      " \"Self\": {\"Online\": false, \"TailscaleIPs\": null, \"Note\": \"q\\\"}{\"}, \"Peer\": null}", &t) == 0);
    CHECK_STR(t.state, "NeedsLogin");
    CHECK_STR(t.url, "https://login.tailscale.com/a/1a2b");
    CHECK(!t.online && !t.addr[0] && t.n_peer == 0);
    CHECK(lk_ts_parse("{\"BackendState\": \"Running\", \"Health\": [\"Network equipment may be blocking\", \"second\"], \"Self\": {}}", &t) == 0);
    CHECK_STR(t.health, "Network equipment may be blocking");
    CHECK(lk_ts_parse("{\"BackendState\": \"Running\", \"Health\": null, \"Self\": {}}", &t) == 0 && !t.health[0]);
    CHECK(lk_ts_parse("failed to connect to local tailscaled", &t) == -1);
    CHECK(lk_ts_parse("{\"BackendState\": \"Running\", \"Self\": {", &t) == -1);   /* cut short */
}

static void test_chain(void)
{
    lk_chain_t c;
    const double W = 45;
    /* success: Home -> Phone -> Tailscale -> Work-Corp -> Tailscale */
    lk_chain_start(&c, "Work-Corp", "Phone", "Home", 0, W);
    CHECK_STR(lk_chain_step(&c, 0, -1, 0, W) ? c.via : "", "Phone");
    CHECK(c.step == CH_VIA && !lk_chain_step(&c, 1, -1, 0, W));
    CHECK(!lk_chain_step(&c, 3, 1, 0, W) && c.step == CH_VIA_TS);
    CHECK(!lk_chain_step(&c, 20, -1, 0, W));
    const char *j = lk_chain_step(&c, 21, -1, 1, W);
    CHECK(j && !strcmp(j, "Work-Corp") && c.step == CH_TARGET);
    CHECK(!lk_chain_step(&c, 25, 1, 0, W) && c.step == CH_TARGET_TS);
    CHECK(!lk_chain_step(&c, 30, -1, 1, W) && c.step == CH_IDLE);
    CHECK_STR(c.note, "Joined Work-Corp");

    /* Tailscale never comes up on via: stays there */
    lk_chain_start(&c, "Work-Corp", "Phone", "Home", 0, W);
    lk_chain_step(&c, 0, -1, 0, W);
    lk_chain_step(&c, 3, 1, 0, W);
    CHECK(!lk_chain_step(&c, 47, -1, 0, W) && c.step == CH_VIA_TS);
    CHECK(!lk_chain_step(&c, 48.5, -1, 0, W) && c.step == CH_IDLE);
    CHECK_STR(c.note, "No Tailscale: stayed on Phone");

    /* the target join fails: back to via */
    lk_chain_start(&c, "Work-Corp", "Phone", "Phone", 0, W);   /* on via already: no join, straight to the wait */
    CHECK(c.step == CH_VIA_TS && !lk_chain_step(&c, 0, -1, 0, W));
    lk_chain_step(&c, 2, -1, 1, W);
    j = lk_chain_step(&c, 9, 0, 0, W);
    CHECK(j && !strcmp(j, "Phone") && c.step == CH_BACK);
    CHECK(!lk_chain_step(&c, 12, 1, 0, W) && c.step == CH_IDLE);
    CHECK_STR(c.note, "Could not join Work-Corp: back on Phone");

    /* joined the target, but no Tailscale there in time: back to via */
    lk_chain_start(&c, "Work-Corp", "Phone", "Phone", 0, W);
    lk_chain_step(&c, 2, -1, 1, W);
    lk_chain_step(&c, 5, 1, 0, W);
    CHECK(!lk_chain_step(&c, 49, -1, 0, W) && c.step == CH_TARGET_TS);
    j = lk_chain_step(&c, 50.5, -1, 0, W);
    CHECK(j && !strcmp(j, "Phone") && c.step == CH_BACK);
    lk_chain_step(&c, 53, 1, 0, W);
    CHECK_STR(c.note, "No Tailscale: stayed on Phone");

    /* Tailscale's reason in the fallback note, cut to fit 79 chars */
    lk_chain_start(&c, "Public1", "The Wifi", "The Wifi", 0, W);
    snprintf(c.why, sizeof c.why, "Network equipment from \"Fortinet\" may be blocking Tailscale traffic");
    lk_chain_step(&c, 2, -1, 1, W);
    lk_chain_step(&c, 5, 1, 0, W);
    j = lk_chain_step(&c, 51, -1, 0, W);
    CHECK(j && !strcmp(j, "The Wifi") && c.step == CH_BACK);
    lk_chain_step(&c, 54, 1, 0, W);
    CHECK_STR(c.note, "No Tailscale on Public1 (Network equipment from \"Fortinet\"): stayed on The Wifi");
    CHECK(strlen(c.note) < 80);

    /* up by a peer's answer, not Self.Online: joined, and the note says so */
    lk_chain_start(&c, "Public1", "The Wifi", "The Wifi", 0, W);
    lk_chain_step(&c, 2, -1, 1, W);
    lk_chain_step(&c, 5, 1, 0, W);
    c.blocked = 1;
    lk_chain_step(&c, 9, -1, 1, W);
    CHECK(c.step == CH_IDLE);
    CHECK_STR(c.note, "Joined Public1 (Tailscale works; login server blocked)");

    /* no via: one join */
    lk_chain_start(&c, "Home", "", "", 0, W);
    j = lk_chain_step(&c, 0, -1, 0, W);
    CHECK(j && !strcmp(j, "Home") && c.step == CH_TARGET);
    CHECK(!lk_chain_step(&c, 4, 0, 0, W) && c.step == CH_IDLE);
    CHECK_STR(c.note, "Could not join Home");

    /* no via, a back (auto-join's switch): a failed join goes back to where it was */
    lk_chain_start(&c, "Van", "", "Home", 0, W);
    snprintf(c.back, sizeof c.back, "Home");
    j = lk_chain_step(&c, 0, -1, 0, W);
    CHECK(j && !strcmp(j, "Van") && c.step == CH_TARGET);
    j = lk_chain_step(&c, 4, 0, 0, W);
    CHECK(j && !strcmp(j, "Home") && c.step == CH_BACK);
    CHECK(!lk_chain_step(&c, 8, 1, 0, W) && c.step == CH_IDLE);
    CHECK_STR(c.note, "Could not join Van: back on Home");
    lk_chain_start(&c, "Van", "", "Home", 0, W);
    snprintf(c.back, sizeof c.back, "Home");
    lk_chain_step(&c, 0, -1, 0, W);
    CHECK(!lk_chain_step(&c, 4, 1, 0, W) && c.step == CH_IDLE);   /* joined: no Tailscale wait without a via */
    CHECK_STR(c.note, "Joined Van");
}

/* ---- the commands over a fake runner ---- */
static char log_[8192];
static int f_join_ok = 1, f_ts_online = 1, f_add_rc, f_peer, f_pong;   /* an online peer; it answers pings */
static int f_ts_fix, f_serve, f_act_rc;   /* status from ts_status.json; serving; login/logout/set/serve's exit code */
static int f_prefs_fail;                   /* `tailscale debug prefs` fails */
static int f_act_pend;                     /* up/login/logout/set/serve keep running (with f_act_out) until their limit */
static const char *f_act_out = "";
static const char *f_ts_state = "Running", *f_health = "";
static int n_nm, n_tsq;   /* spawns: nmcli, tailscale status */
static int f_bt_prof;     /* NetworkManager has a connection named jumpbox-phone-bt */
static char f_con[64] = "The Wifi";   /* wlan0's connection */

static int fake_run(char *const argv[], char *out, size_t n)
{
    n_nm += !strcmp(argv[0], "nmcli");
    n_tsq += !strcmp(argv[0], "tailscale") && !strcmp(argv[1], "status");
    size_t l = strlen(log_);
    for (int i = 0; argv[i]; i++) l += (size_t)snprintf(log_ + l, sizeof log_ - l, "%s[%s]", i ? " " : "", argv[i]);
    snprintf(log_ + l, sizeof log_ - l, "\n");
    out[0] = 0;
    char all[512] = "";
    for (int i = 0; argv[i]; i++) snprintf(all + strlen(all), sizeof all - strlen(all), "%s ", argv[i]);
    if (!strcmp(argv[0], "@i2c")) { snprintf(out, n, "0x44 0x76\n"); return 0; }
    if (f_ts_fix && strstr(all, "tailscale status")) { snprintf(out, n, "%s", fixture("ts_status.json")); return 0; }
    if (strstr(all, "tailscale debug prefs")) {
        snprintf(out, n, "%s", f_prefs_fail ? "failed to connect to local tailscaled\n" : fixture("ts_prefs.json"));
        return f_prefs_fail;
    }
    if (strstr(all, "tailscale serve status --json")) { snprintf(out, n, "%s", f_serve ? fixture("ts_serve.json") : "{}\n"); return 0; }
    if (strstr(all, "tailscale status")) {
        snprintf(out, n, "{\"BackendState\": \"%s\", \"Health\": [%s], \"Self\": {\"Online\": %s, \"TailscaleIPs\": [\"100.64.0.9\"]},"
                 " \"MagicDNSSuffix\": \"t.ts.net\", \"Peer\": {%s}}", f_ts_state, f_health, f_ts_online ? "true" : "false",
                 f_peer == 1 ? "\"k\": {\"DNSName\": \"laptop.t.ts.net.\", \"Online\": true, \"TailscaleIPs\": [\"100.64.0.5\"]}"
                 : f_peer == 2 ? "\"k\": {\"DNSName\": \"laptop.t.ts.net.\", \"Online\": false, \"TailscaleIPs\": [\"100.64.0.5\"]}"
                 : f_peer == 3 ? "\"k\": {\"DNSName\": \"build-server-in-the-basement-rack-2.t.ts.net.\", \"Online\": true,"
                                 " \"TailscaleIPs\": [\"100.64.0.7\"]}" : "");
        if (f_peer == 4) {   /* 6 online peers, then an online and an offline exit node and one more: past LK_PEERS */
            char *e = out + strlen(out) - 2;   /* back over "}}" */
            for (int i = 1; i <= 9; i++)
                e += sprintf(e, "%s\"k%d\": {\"DNSName\": \"%s%d.t.ts.net.\", \"Online\": %s, \"ExitNodeOption\": %s,"
                             " \"TailscaleIPs\": [\"100.64.1.%d\"]}", i > 1 ? ", " : "", i, i < 7 ? "p" : "x", i,
                             i == 8 ? "false" : "true", i == 7 || i == 8 ? "true" : "false", i);
            strcpy(e, "}}");
        }
        return 0;
    }
    if (strstr(all, "tailscale ping ")) {
        if (f_pong == 2) snprintf(out, n, "pong from server (100.64.0.6) via 192.0.2.7:41641 in 3ms\n");
        else if (f_pong) snprintf(out, n, "pong from laptop (100.64.0.5) via DERP(fra) in 114ms\n");
        else snprintf(out, n, "ping \"100.64.0.5\" timed out\n");
        return f_pong ? 0 : 1;
    }
    if (f_act_pend && (strstr(all, "tailscale up") || strstr(all, "tailscale login") || strstr(all, "tailscale logout") ||
                       strstr(all, "tailscale set") || strstr(all, "tailscale serve"))) {
        snprintf(out, n, "%s", f_act_out);
        return LK_RUN_PENDING;
    }
    if (strstr(all, "tailscale up") || strstr(all, "tailscale down")) return 0;
    if (strstr(all, "tailscale login") || strstr(all, "tailscale logout") || strstr(all, "tailscale set") ||
        strstr(all, "tailscale serve")) {
        snprintf(out, n, "%s", f_act_out);
        return f_act_rc;
    }
    if (strstr(all, " device wifi list ")) {
        snprintf(out, n, "%s:The Wifi:77:WPA2:6\n :Phone:70:WPA2:6\n :Work Corp:55:WPA2:11\n :Cafe Guest:40::1\n",
                 !strcmp(f_con, "The Wifi") ? "*" : " ");
        return 0;
    }
    if (strstr(all, " device wifi rescan ")) return 0;
    if (strstr(all, "-f DEVICE,TYPE,STATE,CONNECTION device")) {
        snprintf(out, n, "wlan0:wifi:%s:%s\nap0:wifi:connected:jumpbox-ap\n", f_con[0] ? "connected" : "disconnected", f_con);
        return 0;
    }
    if (strstr(all, "-f UUID,TYPE,NAME connection show")) {
        snprintf(out, n, "u-ap:802-11-wireless:jumpbox-ap\nu-wifi:802-11-wireless:The Wifi\nu-phone:802-11-wireless:Phone\n"
                 "u-work:802-11-wireless:Work Corp\n%s", f_bt_prof ? "u-bt:bluetooth:jumpbox-phone-bt\n" : "");
        return 0;
    }
    if (strstr(all, "connection add type bluetooth ")) {
        if (f_add_rc) snprintf(out, n, "Error: bluetooth is off\n");
        f_bt_prof |= !f_add_rc;
        return f_add_rc;
    }
    if (strstr(all, "connection show u-ap")) {
        snprintf(out, n, "connection.id:jumpbox-ap\nconnection.uuid:u-ap\n802-11-wireless.ssid:JumpBox-1\n802-11-wireless.mode:ap\n\n"
                 "connection.id:The Wifi\nconnection.uuid:u-wifi\nconnection.timestamp:100\nconnection.autoconnect:yes\n"
                 "802-11-wireless.ssid:The Wifi\n802-11-wireless.mode:infrastructure\n\n"
                 "connection.id:Phone\nconnection.uuid:u-phone\nconnection.timestamp:0\nconnection.autoconnect:yes\n"
                 "802-11-wireless.ssid:Phone\n802-11-wireless.mode:infrastructure\n802-11-wireless-security.key-mgmt:wpa-psk\n\n"
                 "connection.id:Work Corp\nconnection.uuid:u-work\nconnection.timestamp:0\nconnection.autoconnect:no\n"
                 "connection.autoconnect-priority:30\n"
                 "802-11-wireless.ssid:Work Corp\n802-11-wireless.mode:infrastructure\n");
        return 0;
    }
    if (strstr(all, "connection up uuid ")) {
        if (!f_join_ok) {   /* NetworkManager leaves wlan0 disconnected */
            f_con[0] = 0;
            snprintf(out, n, "Error: Connection activation failed.\n");
            return 4;
        }
        snprintf(f_con, sizeof f_con, "%s", strstr(all, "u-phone") ? "Phone" : strstr(all, "u-work") ? "Work Corp" : "The Wifi");
        return 0;
    }
    if (strstr(all, "connection add ")) {
        if (f_add_rc) snprintf(out, n, "Error: bad psk\n");
        return f_add_rc;
    }
    return 0;   /* delete, modify */
}

static lk_t *lk;
static double now = 100;
static char r[2048];

static void tick(double secs) { for (double end = now + secs; now < end; now += 0.5) lk_tick(lk, now); }
static int cmd(const char *line)
{
    ctl_cmd_t c;
    char why[96];
    if (ctl_parse(line, &c, why, sizeof why)) { snprintf(r, sizeof r, "ERR %s", why); return -1; }
    return lk_command(lk, &c, r, sizeof r);
}

static char tmp[64];
static int rm_entry(const char *p, const struct stat *st, int f, struct FTW *w) { (void)st; (void)f; (void)w; return remove(p); }

static void test_wifi_commands(void)
{
    snprintf(tmp, sizeof tmp, "/tmp/jb-links-XXXXXX");
    CHECK(mkdtemp(tmp) != NULL);
    lk = lk_open(tmp, fake_run, 0);
    CHECK(lk != NULL);
    lk_set_via_wait(lk, 45);
    CHECK(cmd("wifi read") == 0);   /* nothing read yet: the empty list means "don't know" */
    CHECK_STR(r, "OK 0");
    CHECK(cmd("wifi") == 0);   /* nothing cached yet: refreshes */
    tick(1);
    CHECK(cmd("wifi read") == 0);   /* read: sticky from now on */
    CHECK_STR(r, "OK 1");
    CHECK(cmd("wifi") == 0);
    CHECK(!strncmp(r, "OK up \"The Wifi\" 77 idle \"\" \"\" \"\" ", 34));
    /* <name> <via> <signal> <age> <prio> <auto>: priority and autoconnect as NetworkManager has them */
    CHECK(strstr(r, " \"The Wifi\" \"\" 77 ") && strstr(r, " Phone \"\" 70 -1 0 1 ") && strstr(r, " \"Work Corp\" \"\" 55 -1 30 0"));
    CHECK(!strstr(r, "JumpBox-1"));   /* the hotspot's own profile */
    CHECK(cmd("wifi scan") == 0);
    CHECK_STR(r, "OK \"Cafe Guest\" 40 0");   /* in range and not saved */
    CHECK(strstr(log_, "[device] [wifi] [rescan] [ifname] [wlan0]") != NULL);

    log_[0] = 0;
    CHECK(cmd("wifi add \"Cafe Guest\" \"pass word!\"") == 0);
    tick(0.5);
    CHECK(strstr(log_, "[con-name] [Cafe Guest] [ssid] [Cafe Guest] [wifi-sec.key-mgmt] [wpa-psk] [wifi-sec.psk] [pass word!]") != NULL);
    CHECK(cmd("wifi add Phone") == -1 && strstr(r, "saved already"));
    f_add_rc = 2;
    CHECK(cmd("wifi add Other \"12345678\"") == 0);
    tick(0.5);
    f_add_rc = 0;
    CHECK(cmd("wifi") == 0 && strstr(r, "Could not add Other: Error: bad psk"));

    /* via: the state file, and NetworkManager stops joining the target by itself */
    log_[0] = 0;
    CHECK(cmd("wifi via \"Work Corp\" Ghost") == -1);
    CHECK(cmd("wifi via \"Work Corp\" \"Work Corp\"") == -1);
    CHECK(cmd("wifi via \"Work Corp\" Phone") == 0);
    tick(0.5);
    CHECK(strstr(log_, "[connection] [modify] [uuid] [u-work] [connection.autoconnect] [no]") != NULL);
    CHECK(cmd("wifi") == 0 && strstr(r, " \"Work Corp\" Phone 55 "));
    lk_close(lk);
    lk = lk_open(tmp, fake_run, 0);   /* kept across a daemon restart */
    cmd("wifi");
    tick(1);
    CHECK(cmd("wifi") == 0 && strstr(r, " \"Work Corp\" Phone 55 "));

    /* the chain: The Wifi -> Phone -> Tailscale -> Work Corp -> Tailscale. Nobody asks in between (the screen app
     * restarting): it runs on regardless */
    log_[0] = 0;
    CHECK(cmd("wifi connect \"Work Corp\"") == 0);
    CHECK(cmd("wifi connect Phone") == -1 && strstr(r, "busy"));
    tick(1);
    CHECK(strstr(log_, "[connection] [up] [uuid] [u-phone]") != NULL);
    CHECK(cmd("wifi") == 0 && strstr(r, " ts \"Work Corp\" Phone "));
    tick(8);
    CHECK(strstr(log_, "[connection] [up] [uuid] [u-work]") != NULL);
    tick(10);
    CHECK(cmd("wifi") == 0 && !strncmp(r, "OK up \"Work Corp\" 55 idle ", 26) && strstr(r, "\"Joined Work Corp\""));

    /* Tailscale never comes up on the target: back to Phone */
    log_[0] = 0;
    f_con[0] = 0;
    f_ts_online = 1;
    cmd("wifi connect \"Work Corp\"");
    for (int i = 0; i < 40 && !strstr(log_, "[uuid] [u-work]"); i++) tick(0.5);   /* Phone, then Work Corp */
    f_ts_online = 0;
    tick(50);
    CHECK(strstr(log_, "[uuid] [u-work]") && strstr(strstr(log_, "[uuid] [u-work]"), "[uuid] [u-phone]"));   /* Phone again after Work Corp */
    CHECK(cmd("wifi") == 0 && strstr(r, "\"No Tailscale: stayed on Phone\"") && strstr(r, "OK up Phone "));

    /* Tailscale's state on Work Corp (Online false) while the chain is joining it; peer pings answer or not */
#define TS_ON_WORK(...) do { f_ts_online = 1; log_[0] = 0; f_con[0] = 0; cmd("wifi connect \"Work Corp\"");         for (int i = 0; i < 60 && !strstr(log_, "[uuid] [u-work]"); i++) tick(0.5);         f_ts_online = 0; __VA_ARGS__; log_[0] = 0; tick(70); } while (0)
    /* a peer answers over Tailscale (login server blocked): joined, usable */
    f_peer = 1; f_pong = 1; f_health = "\"Network equipment from \\\"Fortinet\\\" may be blocking\"";
    TS_ON_WORK();
    CHECK(strstr(log_, "[tailscale] [ping] [-c] [1] [--timeout] [3s] [100.64.0.5]") != NULL);
    CHECK(cmd("wifi") == 0 && strstr(r, "\"Joined Work Corp (Tailscale works; login server blocked)\"") && strstr(r, "OK up \"Work Corp\" "));
    cmd("ts");   /* shown: a peer ping is kept going, so the answer stays fresh */
    tick(3);
    CHECK(cmd("ts") == 0 && !strncmp(r, "OK Reachable 100.64.0.9 ", 24));

    /* nobody answers: back to Phone, with Tailscale's reason in the note */
    f_pong = 0;
    TS_ON_WORK();
    CHECK(cmd("wifi") == 0 && strstr(r, "\"No Tailscale on Work Corp (Network equipment from \\\"Fortinet\\\"): stayed on Phone\"") != NULL);
    CHECK(cmd("ts") == 0 && !strncmp(r, "OK Starting ", 12));

    /* NeedsLogin is never usable, even with a peer that answers */
    f_pong = 1; f_health = "";
    TS_ON_WORK(f_ts_state = "NeedsLogin");
    CHECK(cmd("wifi") == 0 && strstr(r, "\"No Tailscale on Work Corp (NeedsLogin): stayed on Phone\"") != NULL);
    CHECK(!strstr(log_, "[ping]"));   /* no pings unless Running */
    f_ts_state = "Running"; f_ts_online = 1; f_peer = 0; f_pong = 0;

    /* the target join fails: back to Phone */
    f_ts_online = 1;
    cmd("wifi connect \"The Wifi\"");   /* no via: one join */
    tick(2);
    f_join_ok = 0;
    cmd("wifi connect \"Work Corp\"");
    tick(12);
    CHECK(cmd("wifi") == 0 && strstr(r, "OK failed ") && strstr(r, "Could not join Phone"));
    f_join_ok = 1;
    lk_close(lk);
    nftw(tmp, rm_entry, 8, FTW_DEPTH | FTW_PHYS);
}

/* the phone verbs: nmcli argv only; the setting's new value only once nmcli succeeded; bad input refused before any argv */
static char p_key[16], p_id[40];
static int phone(const char *line, const char *cur)
{
    ctl_cmd_t c;
    char why[96];
    if (ctl_parse(line, &c, why, sizeof why)) { snprintf(r, sizeof r, "ERR %s", why); return -1; }
    return lk_phone(lk, &c, cur, r, sizeof r);
}
static int phone_done(void)   /* after a tick: 1 stored (p_key, p_id), -1 failed, 0 nothing */
{
    tick(0.5);
    return lk_phone_done(lk, p_key, p_id);
}

static void test_phone_commands(void)
{
    char want[400];
    snprintf(tmp, sizeof tmp, "/tmp/jb-links-XXXXXX");
    CHECK(mkdtemp(tmp) != NULL);
    lk = lk_open(tmp, fake_run, 0);

    /* the saved profiles not read yet: refused (never a second jumpbox-phone-hs), and they are read now */
    log_[0] = 0;
    CHECK(phone("phone hotspot Pixel password1", "") == -1 && !strcmp(r, "ERR busy: wait"));
    CHECK(!strstr(log_, "[add]"));
    tick(1);
    CHECK(strstr(log_, "[UUID,TYPE,NAME] [connection] [show]") != NULL);

    /* new: added with our own uuid, autoconnect on, WPA; the uuid comes back once nmcli is done */
    log_[0] = 0;
    CHECK(phone("phone hotspot \"My Phone\" \"pass word1\"", "") == 0 && !strcmp(r, "OK"));
    CHECK(phone_done() == 1 && !strcmp(p_key, "phone_hotspot"));
    CHECK(strlen(p_id) == 36 && p_id[8] == '-' && p_id[14] == '4');
    snprintf(want, sizeof want, "[nmcli] [connection] [add] [type] [wifi] [ifname] [wlan0] [con-name] [jumpbox-phone-hs] "
             "[connection.uuid] [%s] [ssid] [My Phone] [connection.autoconnect] [yes] [wifi-sec.key-mgmt] [wpa-psk] "
             "[wifi-sec.psk] [pass word1]\n", p_id);
    CHECK(strstr(log_, want) != NULL);
    CHECK(phone_done() == 0);   /* each outcome once */
    /* saved already (its uuid): modified in place, the uuid kept. Open now: a secured one's security goes */
    tick(2);
    log_[0] = 0;
    CHECK(phone("phone hotspot Pixel", "u-phone") == 0 && phone_done() == 1 && !strcmp(p_id, "u-phone"));
    CHECK(strstr(log_, "[nmcli] [connection] [modify] [uuid] [u-phone] [ssid] [Pixel] [connection.autoconnect] [yes] "
                       "[remove] [802-11-wireless-security]\n") != NULL);
    tick(2);
    log_[0] = 0;
    CHECK(phone("phone hotspot Work \"\"", "u-work") == 0 && phone_done() == 1);   /* "" is open too; Work Corp is open */
    CHECK(strstr(log_, "[modify] [uuid] [u-work] [ssid] [Work] [connection.autoconnect] [yes]\n") != NULL);

    /* Bluetooth: PANU to the phone's MAC (lowercased). Add or modify by whether jumpbox-phone-bt exists, never by the
     * setting: a failed add (Bluetooth off) stores nothing, and the next one adds again */
    tick(2);
    log_[0] = 0;
    f_add_rc = 2;
    CHECK(phone("phone bt AA:BB:CC:DD:EE:0F", "aa:bb:cc:dd:ee:0f") == 0 && phone_done() == -1);
    f_add_rc = 0;
    CHECK(strstr(log_, "[nmcli] [connection] [add] [type] [bluetooth] [con-name] [jumpbox-phone-bt] [bt-type] [panu] "
                       "[bluetooth.bdaddr] [aa:bb:cc:dd:ee:0f]\n") != NULL);
    tick(2);
    log_[0] = 0;
    CHECK(phone("phone bt AA:BB:CC:DD:EE:0F", "aa:bb:cc:dd:ee:0f") == 0 && phone_done() == 1);
    CHECK(!strcmp(p_key, "phone_bt") && !strcmp(p_id, "aa:bb:cc:dd:ee:0f"));
    CHECK(strstr(log_, "[connection] [add] [type] [bluetooth] ") != NULL);
    /* right after it, before the connections are read again: busy, never a second add */
    CHECK(phone("phone bt AA:BB:CC:DD:EE:0F", "aa:bb:cc:dd:ee:0f") == -1 && !strcmp(r, "ERR busy: wait"));
    {
        const char *a = strstr(log_, "[add] [type] [bluetooth]");
        CHECK(a && !strstr(a + 1, "[add] [type] [bluetooth]"));
    }
    tick(2);   /* the connections read again: it exists now */
    log_[0] = 0;
    CHECK(phone("phone bt 11:22:33:44:55:66", "") == 0 && phone_done() == 1 && !strcmp(p_id, "11:22:33:44:55:66"));
    CHECK(strstr(log_, "[nmcli] [connection] [modify] [id] [jumpbox-phone-bt] [bluetooth.bdaddr] [11:22:33:44:55:66]\n") != NULL);

    /* forget: the profile deleted (the caller clears the setting) */
    tick(2);
    log_[0] = 0;
    CHECK(phone("phone forget hotspot", "u-phone") == 0 && phone_done() == 0);
    CHECK(strstr(log_, "[nmcli] [connection] [delete] [uuid] [u-phone]\n") != NULL);
    tick(2);
    log_[0] = 0;
    CHECK(phone("phone forget bt", "11:22:33:44:55:66") == 0);
    tick(0.5);
    CHECK(strstr(log_, "[nmcli] [connection] [delete] [id] [jumpbox-phone-bt]\n") != NULL);
    f_bt_prof = 0;
    tick(2);

    /* refused before any argv */
    log_[0] = 0;
    n_nm = 0;
    static const char *const bad[] = {
        "phone bt 11:22:33", "phone bt 11:22:33:44:55:6g", "phone bt 11-22-33-44-55-66", "phone bt",
        "phone hotspot \"Pix\x01el\" password1", "phone hotspot Pixel \"pass\x7fword\"", "phone hotspot Pixel \"pass\x1bword\"",
        "phone hotspot Pixel short", "phone hotspot Pixel \"pass\xc3\xa4word\"",
        "phone hotspot 123456789012345678901234567890123 password1", "phone hotspot \"\" password1",
        "phone hotspot Pixel 1234567890123456789012345678901234567890123456789012345678901234",
        "phone forget wifi", "phone forget", "phone", "phone hotspot Pixel password1 extra" };
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++) {
        if (phone(bad[i], "") != -1) printf("  accepted: %s\n", bad[i]);
        CHECK(!strncmp(r, "ERR ", 4));
    }
    CHECK(!log_[0] && !n_nm);
    lk_close(lk);
    nftw(tmp, rm_entry, 8, FTW_DEPTH | FTW_PHYS);
}

static void test_ts_commands(void)
{
    lk = lk_open("/nonexistent", fake_run, 0);
    log_[0] = 0;
    CHECK(cmd("ts") == 0);
    tick(1);
    CHECK(cmd("ts") == 0);
    CHECK_STR(r, "OK Running 100.64.0.9 t.ts.net \"\" \"\"");
    CHECK(cmd("ts down") == 0);
    CHECK(cmd("ts up") == 0 || strstr(r, "busy"));
    tick(1);
    CHECK(strstr(log_, "[tailscale] [down]") != NULL);
    /* login server blocked, a peer answers: `ts` keeps asking lazily (one ping per ~15 s, none while fresh) */
    f_ts_online = 0, f_peer = 2, f_pong = 1;   /* every peer flagged offline (that flag comes from the blocked control plane): still pinged */
    log_[0] = 0;
    cmd("ts");
    tick(1);
    int stale = 0, pings = 0;
    for (int i = 0; i < 15; i++) {   /* 60 s, jbweb asking every 4 s */
        tick(4);
        cmd("ts");
        CHECK(i < 5 || !strncmp(r, "OK Reachable ", 13));   /* the first status is up to one poll old */
    }
    for (const char *q = log_; (q = strstr(q, "[tailscale] [ping]")); q++) pings++;
    CHECK(pings >= 3 && pings <= 6);   /* about one per 15 s, not one per ask */
    pings = 0;
    log_[0] = 0;
    tick(8);   /* nobody asks: no ping, the answer goes stale after 40 s */
    for (const char *q = log_; (q = strstr(q, "[tailscale] [ping]")); q++) pings++;
    CHECK(pings == 0 && !stale);
    f_ts_online = 1, f_peer = 0, f_pong = 0;
    lk_close(lk);
    lk = lk_open("/nonexistent", NULL, 1);   /* dry run, no fake: runs nothing */
    CHECK(cmd("ts") == 0);
    CHECK(cmd("ts logout") == -1);
    CHECK_STR(r, "ERR cannot run tailscale");
    tick(1);
    CHECK(cmd("wifi") == 0 && !strncmp(r, "OK off ", 7));
    lk_close(lk);
}

/* the verbs added for the Tailscale tab and page: their argv, ts info, busy, errors */
static void test_ts_actions(void)
{
    static const char *const want = "OK cp0 server 0 1 0 1 - cp0.tail-example.ts.net laptop 100.64.0.3 1 0 server 100.64.0.6 1 1 "
                                    "pc 100.64.0.4 0 0 phone 100.64.0.5 0 0";
    f_ts_fix = 1, f_serve = 1;
    lk = lk_open("/nonexistent", fake_run, 0);
    log_[0] = 0;
    CHECK(cmd("ts info") == 0);
    tick(1);
    CHECK(cmd("ts info") == 0);
    CHECK_STR(r, want);
    CHECK(strstr(log_, "[tailscale] [debug] [prefs]") && strstr(log_, "[tailscale] [serve] [status] [--json]"));
    log_[0] = 0;
    tick(5);
    cmd("ts info");
    CHECK(!strstr(log_, "[debug] [prefs]"));   /* cached for 10 s */
    tick(6);
    cmd("ts info");
    CHECK(strstr(log_, "[debug] [prefs]") != NULL);

    static const char *const verbs[][2] = {
        {"ts logout", "[tailscale] [logout]\n"},
        /* the name, resolved from the last status; LAN access kept, else the hotspot and LAN replies go into tailscale0 */
        {"ts exit server", "[tailscale] [set] [--exit-node=100.64.0.6] [--exit-node-allow-lan-access=true]\n"},
        {"ts exit SERVER", "[tailscale] [set] [--exit-node=100.64.0.6] [--exit-node-allow-lan-access=true]\n"},
        {"ts exit 100.64.0.3", "[tailscale] [set] [--exit-node=100.64.0.3] [--exit-node-allow-lan-access=true]\n"},
        {"ts exit off", "[tailscale] [set] [--exit-node=]\n"},
        {"ts offer-exit on", "[tailscale] [set] [--advertise-exit-node=true]\n"},
        {"ts offer-exit off", "[tailscale] [set] [--advertise-exit-node=false]\n"},
        {"ts accept-routes on", "[tailscale] [set] [--accept-routes=true]\n"},
        {"ts accept-routes 0", "[tailscale] [set] [--accept-routes=false]\n"},
        {"ts accept-dns 1", "[tailscale] [set] [--accept-dns=true]\n"},
        {"ts accept-dns off", "[tailscale] [set] [--accept-dns=false]\n"},
        {"ts hostname Cp0-B", "[tailscale] [set] [--hostname=cp0-b]\n"},
        {"ts serve 0", "[tailscale] [serve] [--https=443] [off]\n"},
    };
    for (size_t i = 0; i < sizeof verbs / sizeof *verbs; i++) {
        log_[0] = 0;
        CHECK(cmd(verbs[i][0]) == 0);   /* waited for the exit */
        CHECK_STR(r, "OK");
        if (strncmp(log_, verbs[i][1], strlen(verbs[i][1]))) printf("FAIL %s: %s", verbs[i][0], log_), failures++;
        tick(1);
        CHECK(strstr(log_, "[debug] [prefs]") != NULL);   /* fresh prefs after any action */
    }
    log_[0] = 0;
    CHECK(cmd("ts exit nobody") == -1);
    CHECK_STR(r, "ERR no such peer");
    CHECK(cmd("ts exit pc") == -1);   /* status says offline: refused here, whichever client asked */
    CHECK_STR(r, "ERR pc is offline");
    CHECK(cmd("ts exit 100.64.0.5") == -1);
    CHECK_STR(r, "ERR phone is offline");
    CHECK(cmd("ts ping nobody") == -1);
    CHECK_STR(r, "ERR no such peer");
    CHECK(!log_[0]);   /* nothing ran */

    /* ping: OK <ms> <direct|relay> <via> */
    f_pong = 1;
    CHECK(cmd("ts ping laptop") == 0);
    CHECK_STR(r, "OK 114 relay fra");
    CHECK(strstr(log_, "[tailscale] [ping] [-c] [1] [--timeout] [3s] [100.64.0.3]\n") != NULL);
    f_pong = 2;
    CHECK(cmd("ts ping 100.64.0.6") == 0);
    CHECK_STR(r, "OK 3 direct 192.0.2.7:41641");
    f_pong = 0;
    CHECK(cmd("ts ping server") == -1);
    CHECK_STR(r, "ERR ping \"100.64.0.5\" timed out");
    tick(1);

    /* login and serve 1 answer at once; while one runs, another action is busy, the reads still answer */
    log_[0] = 0;
    CHECK(cmd("ts login") == 0);
    CHECK_STR(r, "OK");
    CHECK(strstr(log_, "[tailscale] [login] [--timeout=300s]\n") != NULL);
    CHECK(cmd("ts hostname x") == -1);
    CHECK_STR(r, "ERR busy: wait");
    CHECK(cmd("ts serve 1") == -1);
    CHECK_STR(r, "ERR busy: wait");
    CHECK(cmd("ts info") == 0 && cmd("ts") == 0);
    f_pong = 1;
    CHECK(cmd("ts ping laptop") == 0);
    f_pong = 0;
    tick(1);
    log_[0] = 0;
    CHECK(cmd("ts serve 1") == 0);
    CHECK_STR(r, "OK");
    CHECK(strstr(log_, "[tailscale] [serve] [--bg] [8780]\n") != NULL);
    tick(1);

    /* logout and down cancel a pending login (it can run 300 s): the login's error says so, then they run */
    CHECK(cmd("ts login") == 0);
    CHECK(cmd("ts hostname x") == -1);   /* anything else still waits for it */
    log_[0] = 0;
    CHECK(cmd("ts logout") == 0);
    CHECK_STR(r, "OK");
    CHECK(strstr(log_, "[tailscale] [logout]\n") != NULL);
    CHECK(cmd("ts") == 0 && strstr(r, " \"login cancelled\"") != NULL);
    tick(1);
    CHECK(cmd("ts login") == 0);
    log_[0] = 0;
    CHECK(cmd("ts down") == 0);
    CHECK(strstr(log_, "[tailscale] [down]\n") != NULL);
    tick(1);

    /* errors pass through: a later one in ts info's err, a waited one in the reply */
    f_act_rc = 1, f_act_out = "some note\naccess denied\n";
    CHECK(cmd("ts serve 1") == 0);
    tick(1);
    CHECK(cmd("ts info") == 0);
    CHECK(strstr(r, "OK cp0 server 0 1 0 1 \"access denied\" cp0.tail-example.ts.net laptop ") == r);
    CHECK(cmd("ts accept-dns on") == -1);
    CHECK_STR(r, "ERR access denied");
    tick(1);
    f_act_rc = -1, f_act_out = "";   /* no binary */
    CHECK(cmd("ts logout") == -1);
    CHECK_STR(r, "ERR cannot run tailscale");
    tick(1);
    f_act_rc = 0;
    CHECK(cmd("ts logout") == 0);
    tick(1);
    CHECK(cmd("ts info") == 0 && strstr(r, " 1 - cp0.tail-example.ts.net laptop "));   /* an action that worked clears the error */
    f_act_rc = -3, f_act_out = "";   /* tailscale killed by a signal: not "cannot run" */
    CHECK(cmd("ts logout") == -1);
    CHECK_STR(r, "ERR tailscale died on a signal");
    f_act_rc = 0;
    tick(1);
    lk_close(lk);

    /* the prefs can't be read: unknown ("-"), not off, and why in err */
    f_prefs_fail = 1;
    lk = lk_open("/nonexistent", fake_run, 0);
    cmd("ts info");
    tick(1);
    CHECK(cmd("ts info") == 0);
    CHECK_STR(r, "OK cp0 - - - - 1 \"failed to connect to local tailscaled\" cp0.tail-example.ts.net laptop 100.64.0.3 1 0 "
                 "server 100.64.0.6 1 1 "
                 "pc 100.64.0.4 0 0 phone 100.64.0.5 0 0");
    f_prefs_fail = 0;
    f_ts_fix = f_serve = 0;
    lk_close(lk);

    /* a peer name past 23 characters: matched whole, shown whole in ts info, cut to 23 in ts as before */
    f_peer = 3;
    lk = lk_open("/nonexistent", fake_run, 0);
    cmd("ts");
    tick(1);
    log_[0] = 0;
    CHECK(cmd("ts exit build-server-in-the-basement-rack-2") == 0);
    CHECK(strstr(log_, "[tailscale] [set] [--exit-node=100.64.0.7] [--exit-node-allow-lan-access=true]\n") != NULL);
    CHECK(cmd("ts exit build-server-in-the-bas") == -1);   /* the 23-character cut is not a name */
    CHECK(cmd("ts") == 0 && strstr(r, " build-server-in-the-bas 1 100.64.0.7"));
    CHECK(cmd("ts info") == 0 && strstr(r, " build-server-in-the-basement-rack-2 100.64.0.7 1 0"));
    f_peer = 0;
    lk_close(lk);
}

/* an action that worked shows at once in ts info (the switches don't flip back); the refresh then corrects it */
static void test_ts_patch(void)
{
    f_ts_fix = 1;
    lk = lk_open("/nonexistent", fake_run, 0);
    cmd("ts info");
    tick(1);
    CHECK(cmd("ts info") == 0 && strstr(r, "OK cp0 server 0 1 0 0 ") == r);   /* offer 0, routes 1, dns 0, serve 0 */
    CHECK(cmd("ts accept-dns on") == 0 && cmd("ts info") == 0 && strstr(r, "OK cp0 server 0 1 1 0 ") == r);
    CHECK(cmd("ts offer-exit 1") == 0 && cmd("ts info") == 0 && strstr(r, "OK cp0 server 1 1 1 0 ") == r);
    CHECK(cmd("ts serve 1") == 0 && cmd("ts info") == 0 && strstr(r, "OK cp0 server 1 1 1 1 ") == r);   /* answers at once */
    tick(1);
    CHECK(cmd("ts exit 100.64.0.3") == 0 && cmd("ts info") == 0 && strstr(r, "OK cp0 laptop ") == r);   /* not the old one */
    CHECK(cmd("ts exit off") == 0 && cmd("ts info") == 0 && strstr(r, "OK cp0 - ") == r);
    CHECK(cmd("ts hostname jb-2") == 0 && cmd("ts info") == 0 && strstr(r, "OK jb-2 ") == r);
    f_act_rc = 1;   /* a failed one changes nothing */
    CHECK(cmd("ts accept-routes off") == -1 && cmd("ts info") == 0 && strstr(r, "OK jb-2 - 0 1 0 0 ") == r);
    f_act_rc = 0;
    tick(2);   /* the refresh: the fake's prefs say otherwise, and win */
    CHECK(cmd("ts info") == 0 && strstr(r, "OK cp0 server 0 1 0 0 ") == r);
    f_ts_fix = 0;
    lk_close(lk);
}

/* the time limits: set verbs and serve 15 s, login and up 300 s; a link tailscale waited on is the error; down and
 * logout end an action nobody waits for, not one somebody does */
static void test_ts_limits(void)
{
    static const char *const serve_out = "Serve is not enabled on your tailnet.\nTo enable, visit:\n\n"
                                         "         https://login.tailscale.com/f/serve?node=nExample\n";
    lk = lk_open("/nonexistent", fake_run, 0);
    cmd("ts");
    tick(1);
    f_act_pend = 1, f_act_out = serve_out;
    CHECK(cmd("ts serve 1") == 0);
    tick(14);
    CHECK(cmd("ts hostname x") == -1 && !strcmp(r, "ERR busy: wait"));
    tick(2);   /* killed at 15 s: the link it waited on is the error, not "did not finish" */
    CHECK(cmd("ts info") == 0 && strstr(r, " https://login.tailscale.com/f/serve?node=nExample ") != NULL);

    f_act_out = "";
    CHECK(cmd("ts accept-dns on") == LK_LATER_ACT);   /* a waited set verb: its client gives up at 10 s */
    tick(11);
    CHECK(lk_later(lk, LK_LATER_ACT, r, sizeof r) == 1);
    CHECK_STR(r, "ERR tailscale did not finish in 10 s");
    tick(5);   /* and the child is gone at 15 */
    CHECK(cmd("ts info") == 0 && strstr(r, " \"tailscale did not finish\" ") != NULL);

    CHECK(cmd("ts up") == 0);   /* up may wait for a login: long */
    tick(20);
    CHECK(cmd("ts hostname x") == -1 && !strcmp(r, "ERR busy: wait"));
    f_act_pend = 0;
    CHECK(cmd("ts down") == 0);   /* nobody waits for up: down ends it */
    CHECK(strstr(log_, "[tailscale] [down]") != NULL);
    tick(1);

    f_act_pend = 1, f_act_out = serve_out;
    CHECK(cmd("ts serve 1") == 0);
    f_act_pend = 0;
    CHECK(cmd("ts logout") == 0);   /* a serve on waiting for Serve to be enabled: cancelled, its link kept */
    CHECK(cmd("ts") == 0 && strstr(r, " https://login.tailscale.com/f/serve?node=nExample") != NULL);
    tick(1);

    f_act_pend = 1, f_act_out = "";
    CHECK(cmd("ts accept-dns on") == LK_LATER_ACT);   /* somebody waits: not cancelled */
    CHECK(cmd("ts down") == -1 && !strcmp(r, "ERR busy: wait"));
    lk_cancel(lk, LK_LATER_ACT);   /* the waiter hung up */
    f_act_pend = 0;
    CHECK(cmd("ts down") == 0);
    CHECK(cmd("ts") == 0 && strstr(r, " \"the last change was cancelled\"") != NULL);
    tick(1);
    lk_close(lk);
}

/* more than LK_PEERS peers: the exit-capable ones past them are listed too, offline ones included */
static void test_ts_many_peers(void)
{
    f_peer = 4;
    lk = lk_open("/nonexistent", fake_run, 0);
    cmd("ts info");
    tick(1);
    CHECK(cmd("ts info") == 0);
    CHECK(strstr(r, " p1 100.64.1.1 1 0 p2 ") && strstr(r, " p6 100.64.1.6 1 0 x7 100.64.1.7 1 1 x8 100.64.1.8 0 1"));
    CHECK(!strstr(r, "x9"));   /* neither in the first six nor exit-capable */
    CHECK(cmd("ts exit x7") == 0);
    CHECK(cmd("ts exit x8") == -1 && !strcmp(r, "ERR x8 is offline"));
    f_peer = 0;
    lk_close(lk);
}

/* ---- ports from a sysfs tree ---- */
static void put(const char *rel, const char *text)
{
    char p[512], d[600];
    snprintf(p, sizeof p, "%s/%s", tmp, rel);
    snprintf(d, sizeof d, "mkdir -p \"$(dirname '%s')\"", p);
    if (system(d)) exit(1);
    FILE *f = fopen(p, "w");
    if (!f) { perror(p); exit(1); }
    fputs(text, f);
    fclose(f);
}

static void link_(const char *rel, const char *target)
{
    char p[512], d[600];
    snprintf(p, sizeof p, "%s/%s", tmp, rel);
    snprintf(d, sizeof d, "mkdir -p \"$(dirname '%s')\"", p);
    if (system(d) || symlink(target, p)) exit(1);
}

static long boot_1764320000(void) { return 1764320000 - 100; }
static long boot_after(void) { return 1764320000 + 1000; }

static void test_ports(void)
{
    static jb_port_t p[PORT_COUNT];
    snprintf(tmp, sizeof tmp, "/tmp/jb-sys-XXXXXX");
    CHECK(mkdtemp(tmp) != NULL);
    lk_sys_root = tmp;
    const char *U = "sys/bus/usb/devices/";
    put("sys/class/net/eth0/carrier", "1\n");
    put("sys/class/net/eth0/speed", "100\n");
    put("sys/class/net/eth0/duplex", "full\n");
    put("sys/class/net/eth0/address", "00:0e:c6:00:00:2a\n");
    char b[256];
    static const char *const hub[][2] = {{"idVendor", "05e3\n"}, {"idProduct", "0610\n"}, {"product", "USB2.0 Hub\n"}};
    for (int i = 0; i < 3; i++) { snprintf(b, sizeof b, "%s1-1/%s", U, hub[i][0]); put(b, hub[i][1]); }
    static const char *const eth[][2] = {{"idVendor", "0fe6\n"}, {"idProduct", "9900\n"}, {"product", "USB 10/100 LAN\n"},
                                         {"manufacturer", "CoreChips\n"}, {"speed", "480\n"}};
    for (int i = 0; i < 5; i++) { snprintf(b, sizeof b, "%s1-1.1/%s", U, eth[i][0]); put(b, eth[i][1]); }
    static const char *const ftdi[][2] = {{"idVendor", "0403\n"}, {"idProduct", "6001\n"}, {"product", "FT232R USB UART\n"},
                                          {"manufacturer", "FTDI\n"}, {"speed", "12\n"}};
    for (int i = 0; i < 5; i++) { snprintf(b, sizeof b, "%s1-1.2/%s", U, ftdi[i][0]); put(b, ftdi[i][1]); }
    put("sys/bus/usb/devices/1-1.2:1.0/ttyUSB0/uevent", "");
    put("drivers/ftdi_sio/bind", "");
    snprintf(b, sizeof b, "%s/drivers/ftdi_sio", tmp);
    link_("sys/bus/usb/devices/1-1.2:1.0/driver", b);
    link_("sys/class/tty/ttyUSB0", "../../devices/platform/soc/3f980000.usb/usb1/1-1/1-1.2/1-1.2:1.0/ttyUSB0/tty/ttyUSB0");
    snprintf(b, sizeof b, "sys/class/power_supply/bq27220-0/uevent");
    put(b, fixture("bq27220_uevent"));
    put("sys/class/leds/grove_fun/brightness", "0\n");
    put("sys/class/leds/grove_5v_out/brightness", "1\n");
    put("sys/class/leds/ext_5v_out/brightness", "0\n");
    put("sys/class/leds/ext_usb_gpio_fun/brightness", "0\n");
    put("sys/class/drm/card0-HDMI-A-1/status", "connected\n");
    put("sys/class/drm/card0-HDMI-A-1/modes", "1920x1080\n1280x720\n");
    put("sys/class/video4linux/v4l-subdev0/name", "imx219 10-0010\n");
    put("sys/block/mmcblk0/size", "61069312\n");

    lk_ports_read(p, "", -1);
    CHECK(p[PORT_ETH].st == 2);
    CHECK_STR(p[PORT_ETH].sum, "100M full");
    CHECK(p[PORT_USBA].st == 2);
    CHECK_STR(p[PORT_USBA].sum, "FT232R USB UART -> ttyUSB0");
    int has = 0;
    for (int i = 0; i < p[PORT_USBA].n_det; i++) has += !strcmp(p[PORT_USBA].det[i], "ID       0403:6001 (FTDI)") +
                                                     !strcmp(p[PORT_USBA].det[i], "Driver   ftdi_sio") +
                                                     !strcmp(p[PORT_USBA].det[i], "Speed    12 Mb/s");
    CHECK(has == 3);
    CHECK(p[PORT_USBC1].st == 0);
    CHECK_STR(p[PORT_CONSOLE].sum, "ttyUSB0 on USB-A");
    CHECK(p[PORT_POWER].st == 2);
    CHECK_STR(p[PORT_POWER].sum, "in, charging 71%");
    CHECK(!strcmp(p[PORT_POWER].det[1], "Battery  71%  3.98 V  +547 mA"));
    CHECK_STR(p[PORT_GROVE].sum, "UART, 5V on");
    lk_boot_time = boot_1764320000;   /* the results below were found after this boot */
    CHECK_STR(p[PORT_CAP].sum, "5V OUT off");
    /* the Cap card: jbweb's Detect result names the Cap (5 V stays off) */
    put("var/lib/jbweb-cap/cap", "name=CC1101 sub-GHz + NFC\ntime=1764320000\nce1=cc1101 0x14\nce2=absent\nnfc=not checked\n");
    lk_ports_read(p, "", -1);
    CHECK(p[PORT_CAP].st == 0);   /* remembered, not seen: grey */
    CHECK_STR(p[PORT_CAP].sum, "last Detect: CC1101 sub-GHz + NFC, 5V OUT off");
    CHECK_STR(p[PORT_CAP].det[0], "5V OUT   off");
    CHECK_STR(p[PORT_CAP].det[2], "Found    CC1101 sub-GHz + NFC");
    CHECK(!strncmp(p[PORT_CAP].det[3], "Detected 2025-11-2", 18));   /* 2025-11-28 08:53 UTC, in local time */
    CHECK_STR(p[PORT_CAP].det[4], "CE1      cc1101 0x14");
    CHECK_STR(p[PORT_CAP].det[5], "CE2      absent");
    put("var/lib/jbweb-cap/cap", "name=none detected\ntime=1764320000\nce1=none\nce2=absent\n");
    lk_ports_read(p, "", -1);
    CHECK_STR(p[PORT_CAP].sum, "5V OUT off");   /* nothing found: not "attached" */
    CHECK(p[PORT_CAP].st == 0);
    CHECK_STR(p[PORT_CAP].det[2], "Found    none detected");
    /* a result from before this boot is not shown as the hat that is fitted */
    put("var/lib/jbweb-cap/cap", "name=CC1101 sub-GHz + NFC\ntime=1764320000\nce1=cc1101 0x14\nce2=absent\n");
    lk_boot_time = boot_after;
    lk_ports_read(p, "", -1);
    CHECK_STR(p[PORT_CAP].sum, "not checked since restart, 5V OUT off");
    CHECK(p[PORT_CAP].st == 0);
    int named_line = 0, detected = 0;
    for (int i = 0; i < p[PORT_CAP].n_det; i++) {
        named_line += !!strstr(p[PORT_CAP].det[i], "CC1101") + !strncmp(p[PORT_CAP].det[i], "CE", 2);
        detected += !strncmp(p[PORT_CAP].det[i], "Detected 2025-11-2", 18) && strstr(p[PORT_CAP].det[i], "(before restart)") != NULL;
    }
    CHECK(named_line == 0 && detected == 1);
    lk_boot_time = boot_1764320000;
    snprintf(b, sizeof b, "%s/var/lib/jbweb-cap/cap", tmp);
    unlink(b);
    lk_ports_read(p, "", -1);
    CHECK_STR(p[PORT_HDMI].sum, "connected, 1920x1080");
    CHECK(p[PORT_AUDIO].st == -1);   /* jack unknown: hidden */
    CHECK_STR(p[PORT_CAM].sum, "IMX219 detected");
    CHECK(p[PORT_SD].st == 2 && !strncmp(p[PORT_SD].sum, "31.3 GB, ", 9));

    /* the commands: ports, port <name>, grove scan only in I2C mode */
    lk = lk_open("/nonexistent", fake_run, 0);
    CHECK(cmd("ports") == 0 && strstr(r, "OK eth 2 \"100M full\" usba 2 \"FT232R USB UART -> ttyUSB0\" ") == r);
    CHECK(!strstr(r, " audio "));
    CHECK(cmd("port usba") == 0 && strstr(r, "\"Driver   ftdi_sio\""));
    CHECK(cmd("grove scan") == -1 && strstr(r, "I2C mode"));
    put("sys/class/leds/grove_fun/brightness", "1\n");
    log_[0] = 0;
    now += 5;
    CHECK(cmd("grove scan") == 0);
    tick(1);
    CHECK(strstr(log_, "[@i2c] [1]") != NULL);
    CHECK(cmd("ports") == 0 && strstr(r, " grove 2 \"I2C, 5V on: 0x44 0x76\" "));
    lk_close(lk);
    /* no hub (USB device mode): the hub's ports say so */
    nftw(tmp, rm_entry, 8, FTW_DEPTH | FTW_PHYS);
    mkdir(tmp, 0700);
    lk_ports_read(p, "", -1);
    CHECK(p[PORT_ETH].st == -1 || p[PORT_ETH].st == 0);
    CHECK(p[PORT_POWER].st == -1 && p[PORT_CAM].st == -1 && p[PORT_HDMI].st == -1);
    CHECK_STR(p[PORT_USBA].sum, "off (USB device mode)");
    nftw(tmp, rm_entry, 8, FTW_DEPTH | FTW_PHYS);
    lk_sys_root = "";

    CHECK(lk_i2c_skip(0x10) && lk_i2c_skip(0x32) && lk_i2c_skip(0x34) && lk_i2c_skip(0x4f) && lk_i2c_skip(0x68));
    CHECK(lk_i2c_skip(0x55) && lk_i2c_skip(0x03) && lk_i2c_skip(0x78));   /* the fuel gauge; reserved ranges */
    CHECK(!lk_i2c_skip(0x44) && !lk_i2c_skip(0x76) && !lk_i2c_skip(0x08) && !lk_i2c_skip(0x77));
}

/* spawns in 60 s of fake clock: the screen app asks every `every` s, wifi and ts (as it does on a watched tab: 1 s) */
static void load(double every, int ask_wifi, int ask_ts, int *nm, int *tsq)
{
    lk = lk_open("/nonexistent", fake_run, 0);
    now = 100;
    n_nm = n_tsq = 0;
    double next = now;
    for (double end = now + 60; now < end; now += 0.5) {
        if (now >= next) {
            next += every;
            if (ask_wifi) cmd("wifi");
            if (ask_ts) cmd("ts");
        }
        lk_tick(lk, now);
    }
    *nm = n_nm, *tsq = n_tsq;
    lk_close(lk);
}

static void test_poll_load(void)
{
    int nm, tsq;
    load(1, 1, 1, &nm, &tsq);   /* shown: before this change 3 nmcli per 3 s = 60 and 20 tailscale */
    printf("poll load per minute: shown %d nmcli %d tailscale", nm, tsq);
    CHECK(nm >= 10 && nm <= 16 && tsq >= 4 && tsq <= 5);   /* first read 4, then device+list every 10 s */
    load(30, 1, 1, &nm, &tsq);   /* another tab: asks every 30 s */
    printf("; elsewhere %d, %d", nm, tsq);
    CHECK(nm <= 8 && tsq <= 3);
    load(1, 0, 0, &nm, &tsq);    /* nobody asks for Wi-Fi or Tailscale */
    printf("; unasked %d, %d\n", nm, tsq);
    CHECK(nm == 0 && tsq == 0);

    /* wlan0 changes state: asked again at once, not at the 10 s mark */
    snprintf(tmp, sizeof tmp, "/tmp/jb-links-XXXXXX");
    CHECK(mkdtemp(tmp) != NULL);
    put("sys/class/net/wlan0/operstate", "up\n");
    put("sys/class/net/wlan0/carrier", "1\n");
    lk_sys_root = tmp;
    lk = lk_open("/nonexistent", fake_run, 0);
    now = 100;
    cmd("wifi");
    for (int i = 0; i < 8; i++, now += 0.5) lk_tick(lk, now);   /* 4 s on a quiet link */
    int quiet = n_nm;
    put("sys/class/net/wlan0/operstate", "down\n");
    for (int i = 0; i < 6; i++, now += 0.5) lk_tick(lk, now);
    CHECK(n_nm > quiet);
    lk_close(lk);
    lk_sys_root = "";
    nftw(tmp, rm_entry, 8, FTW_DEPTH | FTW_PHYS);
}

int main(void)
{
    test_nm_parsers();
    test_ts_parse();
    test_chain();
    test_wifi_commands();
    test_phone_commands();
    test_ts_commands();
    test_ts_actions();
    test_ts_patch();
    test_ts_limits();
    test_ts_many_peers();
    test_ports();
    test_poll_load();
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    puts("links ok");
    return 0;
}
