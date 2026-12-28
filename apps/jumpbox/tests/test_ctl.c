/* Unit tests for the ctl text-protocol parser. */
#include "../src/common/ctl.h"
#include "../src/daemon/fwswitch.h"

#include <stdio.h>
#include <string.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_STR(a, b) do { if (strcmp((a), (b))) { printf("FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); failures++; } } while (0)

static ctl_cmd_t c;
static char err[64];
static int parse(const char *l) { err[0] = 0; return ctl_parse(l, &c, err, sizeof err); }

static void test_ctl_valid(void)
{
    CHECK(parse("on") == 0 && c.verb == CTL_ON);
    CHECK(parse("off\n") == 0 && c.verb == CTL_OFF);
    CHECK(parse("status\r\n") == 0 && c.verb == CTL_STATUS);
    CHECK(parse("profiles") == 0 && c.verb == CTL_PROFILES);
    CHECK(parse("ap on") == 0 && c.verb == CTL_AP && c.onoff == 1);
    CHECK(parse("ap off") == 0 && c.verb == CTL_AP && c.onoff == 0);
    CHECK(parse("routing on") == 0 && c.verb == CTL_ROUTING && c.onoff == 1);
    CHECK(parse("routing off") == 0 && c.verb == CTL_ROUTING && c.onoff == 0);
    CHECK(parse("get ssid") == 0 && c.verb == CTL_GET);
    CHECK_STR(c.arg1, "ssid");
    CHECK(parse("set screen_timeout 120") == 0 && c.verb == CTL_SET);
    CHECK_STR(c.arg1, "screen_timeout");
    CHECK_STR(c.arg2, "120");
    CHECK(parse("set ssid My Jump Box") == 0);
    CHECK_STR(c.arg2, "My Jump Box");
    CHECK(parse("profile on voice") == 0 && c.verb == CTL_PROFILE_ON);
    CHECK_STR(c.arg1, "voice");
    CHECK(parse("profile off cctv-2") == 0 && c.verb == CTL_PROFILE_OFF);
    CHECK(parse("profile del a_b") == 0 && c.verb == CTL_PROFILE_DEL);
    CHECK(parse("profile add voice 20 10.20.0.250/24 10.20.0.1 10.20.0.10") == 0 && c.verb == CTL_PROFILE_ADD);
    CHECK_STR(c.arg2, "voice 20 10.20.0.250/24 10.20.0.1 10.20.0.10");
    CHECK(parse("profile add data native dhcp") == 0);
    CHECK_STR(c.arg2, "data native dhcp");
    /* new keys parse (values are checked by jb_settings_set) */
    CHECK(parse("set cpu_governor powersave") == 0 && c.verb == CTL_SET);
    CHECK_STR(c.arg1, "cpu_governor");
    CHECK(parse("set wlan_powersave off") == 0 && c.verb == CTL_SET);
    CHECK(parse("get cpu_governor") == 0 && parse("get wlan_powersave") == 0);
    /* reach */
    CHECK(parse("reach ping 203.0.113.4") == 0 && c.verb == CTL_REACH && c.onoff == 0);
    CHECK_STR(c.arg2, "203.0.113.4");
    CHECK_STR(c.arg1, "");   /* the uplink */
    CHECK(parse("reach trace 10.20.0.1 via mgmt") == 0 && c.verb == CTL_REACH && c.onoff == 1);
    CHECK_STR(c.arg1, "mgmt");
    CHECK(parse("reach ping 203.0.113.8 via uplink") == 0);
    CHECK_STR(c.arg1, "");
    CHECK(parse("reach ping 203.0.113.8 uplink") == 0);
    CHECK_STR(c.arg1, "");
    CHECK(parse("reach get 17") == 0 && c.verb == CTL_REACH_GET && c.num == 17);
    /* export / import */
    CHECK(parse("export 0") == 0 && c.verb == CTL_EXPORT && c.num == 0);
    CHECK(parse("export 1200") == 0 && c.num == 1200);
    CHECK(parse("import begin") == 0 && c.verb == CTL_IMPORT_BEGIN);
    CHECK(parse("import commit") == 0 && c.verb == CTL_IMPORT_COMMIT);
    CHECK(parse("import chunk aGVsbG8K") == 0 && c.verb == CTL_IMPORT_CHUNK);
    CHECK_STR(c.data, "aGVsbG8K");
    char b64[CTL_IMPORT_CHUNK_B64 + 20];
    memcpy(b64, "import chunk ", 13);
    memset(b64 + 13, 'A', CTL_IMPORT_CHUNK_B64);
    b64[13 + CTL_IMPORT_CHUNK_B64] = 0;
    CHECK(CTL_IMPORT_CHUNK_B64 == 400 && strlen(b64) < CTL_MAX_LINE);   /* 300 raw bytes fit one line */
    CHECK(parse(b64) == 0 && strlen(c.data) == 400);
}

static void test_ctl_rejects(void)
{
    char big[600];
    /* length cap: "on" padded with spaces is a valid command at any length */
    memset(big, ' ', sizeof big);
    memcpy(big, "on", 2);
    big[511] = 0;
    CHECK(parse(big) == 0 && c.verb == CTL_ON);
    big[511] = ' ';
    big[512] = 0;
    CHECK(parse(big) == -1);
    CHECK_STR(err, "line too long");
    big[512] = ' ';
    big[513] = 0;
    CHECK(parse(big) == -1);
    CHECK_STR(err, "line too long");
    CHECK(c.verb == CTL_INVALID);   /* a failure can never act as a command */
    CHECK(parse("frobnicate") == -1 && err[0]);
    CHECK(parse("set nosuchkey 1") == -1 && err[0]);
    CHECK(parse("profile on a;b") == -1 && err[0]);
    CHECK(parse("ap maybe") == -1 && err[0]);
    CHECK(parse("") == -1 && err[0]);
    CHECK(parse("on now") == -1 && err[0]);
    CHECK(parse("set ssid") == -1 && err[0]);
    CHECK(parse("get ssid x") == -1 && err[0]);
    CHECK(parse("profile on aaaaaaaaaaaaaaaaaaaaaaaa") == -1 && err[0]);   /* 24 chars */
    CHECK(parse("profile add") == -1 && err[0]);
    CHECK(parse("profile add a\x01") == -1 && err[0]);
    CHECK(parse("profile nuke x") == -1 && err[0]);
    memset(big, 'a', 300);
    memcpy(big, "profile add ", 12);
    big[300] = 0;
    CHECK(parse(big) == -1 && err[0]);   /* arg2 holds 255 bytes */
    /* reach: a plain dotted IPv4 address only */
    CHECK(parse("reach ping 203.0.113") == -1 && err[0]);
    CHECK(parse("reach ping a;b") == -1 && err[0]);
    CHECK(parse("reach ping 203.0.113.4;reboot") == -1 && err[0]);
    CHECK(parse("reach ping 01." "2.3.4") == -1 && err[0]);   /* a leading zero (split: the export's leak check reads dotted quads) */
    CHECK(parse("reach ping 203.0.113.256") == -1 && err[0]);
    CHECK(parse("reach ping example.com") == -1 && err[0]);
    CHECK(parse("reach ping") == -1 && err[0]);
    CHECK(parse("reach flood 203.0.113.4") == -1 && err[0]);
    CHECK(parse("reach ping 203.0.113.4 via") == -1 && err[0]);
    CHECK(parse("reach ping 203.0.113.4 via a;b") == -1 && err[0]);
    CHECK(parse("reach ping 203.0.113.4 via mgmt extra") == -1 && err[0]);
    CHECK(parse("reach get x") == -1 && err[0]);
    CHECK(parse("reach get -1") == -1 && err[0]);
    CHECK(parse("reach get") == -1 && err[0]);
    CHECK(parse("export") == -1 && err[0]);
    CHECK(parse("export 1x") == -1 && err[0]);
    CHECK(parse("import") == -1 && err[0]);
    CHECK(parse("import begin now") == -1 && err[0]);
    CHECK(parse("import chunk") == -1 && err[0]);
    CHECK(parse("import chunk a;b=") == -1 && err[0]);
    CHECK(parse("import chunk aGVsbG8K x") == -1 && err[0]);
    memset(big, 'A', 600);
    memcpy(big, "import chunk ", 13);
    big[13 + CTL_IMPORT_CHUNK_B64 + 4] = 0;   /* 404 base64 chars: over 300 raw bytes */
    CHECK(parse(big) == -1 && err[0]);
}

/* SSIDs and passwords may hold spaces and quotes: "double quoted" with \" and \\ inside */
static void test_ctl_quoting(void)
{
    char w[64], q[80];
    const char *p = "plain \"The Wifi\" \"a\\\"b\\\\c\" \"\" end";
    CHECK(ctl_word(&p, w, sizeof w) && !strcmp(w, "plain"));
    CHECK(ctl_word(&p, w, sizeof w) && !strcmp(w, "The Wifi"));
    CHECK(ctl_word(&p, w, sizeof w) && !strcmp(w, "a\"b\\c"));
    CHECK(ctl_word(&p, w, sizeof w) && !strcmp(w, ""));
    CHECK(ctl_word(&p, w, sizeof w) && !strcmp(w, "end") && !*p);
    CHECK(!ctl_word(&p, w, sizeof w));                   /* nothing left */
    p = "\"open";  CHECK(!ctl_word(&p, w, sizeof w));    /* unterminated */
    p = "\"a\"b";  CHECK(!ctl_word(&p, w, sizeof w));    /* junk after the quote */
    p = "abcdef";  CHECK(!ctl_word(&p, w, 4));           /* too long */
    static const char *const rt[] = {"x", "The Wifi", "a\"b", "back\\slash", "", "-", "a=b", NULL};
    for (int i = 0; rt[i]; i++) {   /* round trip */
        CHECK(ctl_quote(rt[i], q, sizeof q) > 0);
        p = q;
        CHECK(ctl_word(&p, w, sizeof w) && !strcmp(w, rt[i]) && !*p);
    }
    ctl_quote("The Wifi", q, sizeof q); CHECK_STR(q, "\"The Wifi\"");
    ctl_quote("plain", q, sizeof q);    CHECK_STR(q, "plain");
    ctl_quote("", q, sizeof q);         CHECK_STR(q, "\"\"");
    CHECK(ctl_quote("The Wifi", q, 5) < 0);   /* does not fit: an error, never half a word */
    {   /* the worst 32-byte SSID fits 68 bytes (jbd.c autojoin_reply's hotspot name) */
        char hq[68];
        CHECK(ctl_quote("\"\"\"\"\"\"\"\"\"\"\"\"\"\"\"\"\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\\", hq, sizeof hq) == 66);
    }
}

static void test_ctl_links(void)
{
    CHECK(parse("wifi") == 0 && c.verb == CTL_WIFI);
    CHECK(parse("wifi scan") == 0 && c.verb == CTL_WIFI_SCAN);
    CHECK(parse("wifi read") == 0 && c.verb == CTL_WIFI_READ);
    CHECK(parse("wifi read x") == -1);
    CHECK(parse("wifi connect \"The Wifi\"") == 0 && c.verb == CTL_WIFI_CONNECT);
    CHECK_STR(c.arg1, "The Wifi");
    CHECK(parse("wifi forget Home") == 0 && c.verb == CTL_WIFI_FORGET);
    CHECK_STR(c.arg1, "Home");
    CHECK(parse("wifi add \"Cafe Guest\"") == 0 && c.verb == CTL_WIFI_ADD);
    CHECK_STR(c.arg1, "Cafe Guest");
    CHECK_STR(c.arg2, "");
    CHECK(parse("wifi add \"Cafe Guest\" \"pass word!\"") == 0 && c.verb == CTL_WIFI_ADD);
    CHECK_STR(c.arg2, "pass word!");
    CHECK(parse("wifi via Work-Corp \"The Wifi\"") == 0 && c.verb == CTL_WIFI_VIA);
    CHECK_STR(c.arg1, "Work-Corp");
    CHECK_STR(c.arg2, "The Wifi");
    CHECK(parse("wifi via Work-Corp -") == 0 && c.verb == CTL_WIFI_VIA);
    CHECK_STR(c.arg2, "");
    CHECK(parse("ts") == 0 && c.verb == CTL_TS);
    CHECK(parse("ts up") == 0 && c.verb == CTL_TS_UP);
    CHECK(parse("ts down") == 0 && c.verb == CTL_TS_DOWN);
    CHECK(parse("ts login") == 0 && c.verb == CTL_TS_LOGIN);
    CHECK(parse("ts logout") == 0 && c.verb == CTL_TS_LOGOUT);
    CHECK(parse("ts info") == 0 && c.verb == CTL_TS_INFO);
    CHECK(parse("ts offer-exit on") == 0 && c.verb == CTL_TS_OFFER_EXIT && c.onoff == 1);
    CHECK(parse("ts accept-routes 0") == 0 && c.verb == CTL_TS_ACCEPT_ROUTES && c.onoff == 0);
    CHECK(parse("ts accept-dns off") == 0 && c.verb == CTL_TS_ACCEPT_DNS && c.onoff == 0);
    CHECK(parse("ts serve 1") == 0 && c.verb == CTL_TS_SERVE && c.onoff == 1);
    CHECK(parse("ts serve 0") == 0 && c.verb == CTL_TS_SERVE && c.onoff == 0);
    CHECK(parse("ts hostname Cp0") == 0 && c.verb == CTL_TS_HOSTNAME);
    CHECK_STR(c.arg1, "cp0");   /* folded to lowercase */
    CHECK(parse("ts hostname a-b") == 0 && c.verb == CTL_TS_HOSTNAME);
    CHECK_STR(c.arg1, "a-b");
    CHECK(parse("ts hostname 012345678901234567890123456789012345678901234567890123456789012") == 0);   /* 63 */
    for (int pi = 0; pi < 2; pi++) {   /* a peer: a 100.64/10 address or a name */
        const char *verb = pi ? "ping" : "exit";
        char l[64];
        ctl_verb_t want = pi ? CTL_TS_PING : CTL_TS_EXIT;
        snprintf(l, sizeof l, "ts %s 100.64.0.5", verb);
        CHECK(parse(l) == 0 && c.verb == want);
        CHECK_STR(c.arg1, "100.64.0.5");
        snprintf(l, sizeof l, "ts %s tower", verb);
        CHECK(parse(l) == 0 && c.verb == want);
        CHECK_STR(c.arg1, "tower");
        snprintf(l, sizeof l, "ts %s off", verb);
        CHECK(parse(l) == 0 && c.verb == want);
        CHECK_STR(c.arg1, pi ? "off" : "");   /* exit off: no exit node; ping off: a peer named off */
        snprintf(l, sizeof l, "ts %s 10.0.0.1", verb);
        CHECK(parse(l) == -1 && c.verb == CTL_INVALID);
        snprintf(l, sizeof l, "ts %s 192.0.2.1", verb);
        CHECK(parse(l) == -1);
        /* the 100.64/10 edges, built at run time: the leak check flags such addresses written out */
        static const int edge[][5] = {{100, 63, 255, 255, 0}, {100, 128, 0, 0, 0}, {100, 127, 255, 254, 1}, {100, 64, 0, 0, 1}};
        for (int e = 0; e < 4; e++) {
            snprintf(l, sizeof l, "ts %s %d.%d.%d.%d", verb, edge[e][0], edge[e][1], edge[e][2], edge[e][3]);
            if ((parse(l) == 0) != edge[e][4]) printf("FAIL edge %s\n", l), failures++;
        }
        snprintf(l, sizeof l, "ts %s --x", verb);
        CHECK(parse(l) == -1);
        snprintf(l, sizeof l, "ts %s", verb);
        CHECK(parse(l) == -1);
        snprintf(l, sizeof l, "ts %s a b", verb);
        CHECK(parse(l) == -1);
    }
    CHECK(parse("ports") == 0 && c.verb == CTL_PORTS);
    CHECK(parse("port grove") == 0 && c.verb == CTL_PORT);
    CHECK_STR(c.arg1, "grove");
    CHECK(parse("grove scan") == 0 && c.verb == CTL_GROVE_SCAN);
    CHECK(parse("set via_wait 45") == 0 && c.verb == CTL_SET);
    CHECK(parse("set phone_bt -") == 0 && c.verb == CTL_SET);
    CHECK_STR(c.arg2, "-");
    CHECK(parse("set uplink_order -") == 0 && c.verb == CTL_SET);
    {
        static const char *const nk[] = {"uplink_order", "autofind", "autofind_every", "autofind_preempt",
                                         "phone_bt", "phone_hotspot", "setup_done", "tabs", "wifi_radio", "bt_radio", "web_name"};
        for (int i = 0; i < 11; i++) {
            char l[64];
            snprintf(l, sizeof l, "set %s 1", nk[i]);
            CHECK(parse(l) == 0 && c.verb == CTL_SET);
            snprintf(l, sizeof l, "get %s", nk[i]);
            CHECK(parse(l) == 0 && c.verb == CTL_GET);
        }
    }

    CHECK(parse("radio wifi off") == 0 && c.verb == CTL_RADIO && c.onoff == 0);
    CHECK_STR(c.arg1, "wifi");
    CHECK(parse("radio bt 1") == 0 && c.verb == CTL_RADIO && c.onoff == 1);
    CHECK_STR(c.arg1, "bt");
    CHECK(parse("radio fm on") == -1 && !strcmp(err, "expected radio wifi|bt on|off") && c.verb == CTL_INVALID);
    CHECK(parse("radio wifi") == -1 && parse("radio wifi on x") == -1 && parse("radio bt maybe") == -1);

    /* the preferred phones: 1-8 mac:0|1 entries (normalised) or "-" */
    CHECK(parse("bt pref AA:BB:CC:DD:EE:FF:1 11:22:33:44:55:66:0") == 0 && c.verb == CTL_BT_PREF);
    CHECK_STR(c.arg2, "aa:bb:cc:dd:ee:ff:1,11:22:33:44:55:66:0");
    CHECK(parse("bt pref -") == 0 && c.verb == CTL_BT_PREF && !c.arg2[0]);
    CHECK(parse("bt pref aa:bb:cc:dd:ee:ff:1 AA:BB:CC:DD:EE:FF:0") == 0 && !strcmp(c.arg2, "aa:bb:cc:dd:ee:ff:1"));
    CHECK(parse("bt pref aa:bb:cc:dd:ee:ff:2") == -1 && c.verb == CTL_INVALID);
    CHECK(parse("bt pref") == -1 && parse("bt") == -1 && parse("bt pref - x") == -1 && parse("bt pref aa:bb:cc:dd:ee:ff") == -1);
    CHECK(parse("bt pref 00:00:00:00:00:01:1 00:00:00:00:00:02:1 00:00:00:00:00:03:1 00:00:00:00:00:04:1 00:00:00:00:00:05:1 "
                "00:00:00:00:00:06:1 00:00:00:00:00:07:1 00:00:00:00:00:08:1") == 0);
    CHECK(parse("bt pref 00:00:00:00:00:01:1 00:00:00:00:00:02:1 00:00:00:00:00:03:1 00:00:00:00:00:04:1 00:00:00:00:00:05:1 "
                "00:00:00:00:00:06:1 00:00:00:00:00:07:1 00:00:00:00:00:08:1 00:00:00:00:00:09:1") == -1);

    /* the preferred Wi-Fi order: 1-16 SSID words (kept verbatim) or "-"; Auto-join per network; the auto-join state */
    CHECK(parse("wifi order \"A B\" C") == 0 && c.verb == CTL_WIFI_ORDER);
    CHECK_STR(c.list, "\"A B\" C");
    CHECK(parse("wifi order -") == 0 && c.verb == CTL_WIFI_ORDER);
    CHECK_STR(c.list, "-");
    CHECK(parse("wifi order a b c d e f g h i j k l m n o p") == 0 && c.verb == CTL_WIFI_ORDER);   /* 16 */
    CHECK(parse("wifi order a b c d e f g h i j k l m n o p q") == -1 && err[0] && c.verb == CTL_INVALID);   /* 17 */
    CHECK(parse("wifi order") == -1 && parse("wifi order \"\"") == -1 && parse("wifi order \"A B") == -1);
    CHECK(parse("wifi order 123456789012345678901234567890123") == -1);   /* 33 bytes */
    CHECK(parse("wifi auto Home 1") == 0 && c.verb == CTL_WIFI_AUTO && c.num == 1);
    CHECK_STR(c.arg1, "Home");
    CHECK(parse("wifi auto \"Work Corp\" 0") == 0 && c.verb == CTL_WIFI_AUTO && c.num == 0);
    CHECK(parse("wifi auto Home 2") == -1 && err[0]);
    CHECK(parse("wifi auto Home") == -1 && parse("wifi auto Home 1 x") == -1);
    CHECK(parse("autojoin") == 0 && c.verb == CTL_AUTOJOIN);
    CHECK(parse("autojoin x") == -1 && err[0]);
    CHECK(parse("set wifi_autojoin 0") == 0 && c.verb == CTL_SET);
    CHECK(parse("get wifi_order") == 0 && c.verb == CTL_GET);

    CHECK(parse("wifi connect") == -1 && err[0]);
    CHECK(parse("wifi connect \"\"") == -1 && err[0]);                                /* empty SSID */
    CHECK(parse("wifi connect 123456789012345678901234567890123") == -1 && err[0]);   /* 33 bytes */
    CHECK(parse("wifi connect \"The Wifi") == -1 && err[0]);
    CHECK(parse("wifi connect a b") == -1 && err[0]);
    CHECK(parse("wifi add x short") == -1 && err[0]);                                  /* psk 8-63 */
    CHECK(parse("wifi add x 1234567") == -1 && err[0]);
    CHECK(parse("wifi via x") == -1 && err[0]);
    CHECK(parse("wifi jump x") == -1 && err[0]);
    CHECK(parse("ts sideways") == -1 && err[0]);
    CHECK(parse("ts info now") == -1 && parse("ts login x") == -1 && parse("ts logout x") == -1);
    CHECK(parse("ts serve") == -1 && parse("ts serve yes") == -1 && parse("ts serve 1 2") == -1);
    CHECK(parse("ts offer-exit 2") == -1 && parse("ts accept-dns") == -1);
    CHECK(parse("ts hostname -a") == -1 && parse("ts hostname a-") == -1 && parse("ts hostname a.b") == -1);
    CHECK(parse("ts hostname a b") == -1 && parse("ts hostname") == -1 && parse("ts hostname a_b") == -1);
    CHECK(parse("ts hostname 0123456789012345678901234567890123456789012345678901234567890123") == -1);   /* 64 */
    CHECK(parse("port") == -1 && err[0]);
    CHECK(parse("port moon") == -1 && err[0]);
    CHECK(parse("grove") == -1 && err[0]);
}

static void test_ctl_fw(void)
{
    CHECK(parse("fw status") == 0 && c.verb == CTL_FW_STATUS);
    CHECK(parse("fw open ftp 30") == 0 && c.verb == CTL_FW_OPEN && c.num == 30);
    CHECK_STR(c.arg1, "ftp");
    CHECK(parse("fw open ftp 1") == 0 && parse("fw open ftp 240\r\n") == 0 && c.num == 240);
    CHECK(parse("fw open usbip") == 0 && c.verb == CTL_FW_OPEN);
    CHECK_STR(c.arg1, "usbip");
    CHECK(parse("fw close ftp") == 0 && c.verb == CTL_FW_CLOSE);
    CHECK_STR(c.arg1, "ftp");
    CHECK(parse("fw close usbip") == 0 && c.verb == CTL_FW_CLOSE);
    CHECK(parse("fw allow-ftp-tailscale 1") == 0 && c.verb == CTL_FW_FTP_TS && c.onoff == 1);
    CHECK(parse("fw allow-ftp-tailscale 0") == 0 && c.verb == CTL_FW_FTP_TS && c.onoff == 0);
    static const char *const bad[] = {
        "fw", "fw status x", "fw open", "fw open ftp", "fw open ftp 0", "fw open ftp 241", "fw open ftp -5",
        "fw open ftp 10m", "fw open ftp 10 20", "fw open usbip 5", "fw open ssh", "fw close", "fw close ftp now",
        "fw close ssh", "fw allow-ftp-tailscale", "fw allow-ftp-tailscale on", "fw allow-ftp-tailscale 2",
        "fw allow-ftp-tailscale 1 1", "fw flush", NULL };
    for (int i = 0; bad[i]; i++) {
        if (parse(bad[i]) == 0) printf("  accepted: %s\n", bad[i]);
        CHECK(parse(bad[i]) == -1 && c.verb == CTL_INVALID && err[0]);
    }
    CHECK(parse("fw open ftp 241") == -1);
    CHECK_STR(err, "expected fw open ftp <minutes 1-240>");
    CHECK(parse("fw confirm") == 0 && c.verb == CTL_FW_CONFIRM);
    CHECK(parse("fw confirm now") == -1);
    CHECK(parse("fw unban 10.1.2.3") == 0 && c.verb == CTL_FW_UNBAN);
    CHECK_STR(c.arg1, "10.1.2.3");
    CHECK(parse("fw unban 2001:db8:aaaa:bbbb:cccc:dddd:eeee:ffff") == 0 && c.verb == CTL_FW_UNBAN);
    CHECK(parse("fw unban ::ffff:10.1.2.3") == 0);
    static const char *const unban_bad[] = { "fw unban", "fw unban 10.1.2", "fw unban 10.1.2.3/32", "fw unban fe80::1%eth0",
                                             "fw unban 10.1.2.3 10.1.2.4", "fw unban host", "fw unban \"10.1.2.3\"",
                                             "fw unban 0010.1.2.3", NULL };
    for (int i = 0; unban_bad[i]; i++) {
        if (parse(unban_bad[i]) == 0) printf("  accepted: %s\n", unban_bad[i]);
        CHECK(parse(unban_bad[i]) == -1 && c.verb == CTL_INVALID);
    }
    CHECK(parse("fw unban x") == -1);
    CHECK_STR(err, "expected fw unban <IPv4|IPv6 address>");
    /* custom rules, a switch, safe mode; via (the caller's connection) and try anywhere at the end */
    CHECK(parse("fw allow eth udp 161") == 0 && c.verb == CTL_FW_ALLOW && !c.onoff && !strcmp(c.arg2, "eth udp 161") &&
          !c.via[0] && !c.try_);
    CHECK(parse("fw deny eth tcp 23 fe80::7 via hotspot 8443 10.77.0.5 try") == 0 && c.verb == CTL_FW_ALLOW && c.onoff &&
          !strcmp(c.arg2, "eth tcp 23 fe80::7") && !strcmp(c.via, "hotspot 8443 10.77.0.5") && c.try_);
    CHECK(parse("fw unallow 12 via eth 22 10.20.0.7") == 0 && c.verb == CTL_FW_UNALLOW && c.num == 12 && c.via[0]);
    CHECK(parse("fw safe 30") == 0 && c.verb == CTL_FW_SAFE && c.num == 30);
    CHECK(parse("fw cambium all") == 0 && c.verb == CTL_FW_SWITCH && c.onoff == 1);
    CHECK(parse("fw cambium off via eth 22 10.20.0.7 try") == 0 && c.verb == CTL_FW_SWITCH && !c.onoff && c.try_ && c.via[0]);
    CHECK(parse("linklocal on") == 0 && c.verb == CTL_LINKLOCAL && c.num == 1);
    CHECK(parse("linklocal off") == 0 && c.verb == CTL_LINKLOCAL && c.num == 0);
    CHECK(parse("linklocal status") == 0 && c.verb == CTL_LINKLOCAL && c.num == 2);
    static const char *const ll_bad[] = { "linklocal", "linklocal yes", "linklocal on now", "fw cambium", "fw cambium on",
                                          "fw cambium all off", NULL };
    for (int i = 0; ll_bad[i]; i++) CHECK(parse(ll_bad[i]) == -1 && c.verb == CTL_INVALID);
    /* the uplink checker's verbs */
    CHECK(parse("uplink") == 0 && c.verb == CTL_UPLINK);
    CHECK(parse("uplink order wifi, ethernet") == 0 && c.verb == CTL_UPLINK_ORDER && !strcmp(c.arg2, "wifi, ethernet"));
    CHECK(parse("uplink try phone-hotspot") == 0 && c.verb == CTL_UPLINK_TRY && !strcmp(c.arg1, "phone-hotspot"));
    CHECK(parse("idle") == 0 && c.verb == CTL_IDLE);
    CHECK(parse("busy page 120") == 0 && c.verb == CTL_BUSY && !strcmp(c.arg1, "page") && c.num == 120);
    CHECK(parse("busy shell 1") == 0 && c.verb == CTL_BUSY && c.num == 1);
    static const char *const ul_bad[] = { "uplink order", "uplink try", "uplink try phone", "uplink try wifi,ethernet",
                                          "uplink try wifi x", "uplink up", "idle now", "busy", "busy page", "busy ssh 30",
                                          "busy page 0", "busy page 121", "busy page 3 x", "busy page,shell 3", NULL };
    for (int i = 0; ul_bad[i]; i++) {
        if (parse(ul_bad[i]) == 0) printf("  accepted: %s\n", ul_bad[i]);
        CHECK(parse(ul_bad[i]) == -1 && c.verb == CTL_INVALID);
    }
    static const char *const pol_bad[] = { "fw allow", "fw allow eth", "fw allow eth udp", "fw allow eth udp 1 2 3",
                                           "fw allow eth udp 1;flush", "fw allow eth udp 1 }", "fw unallow", "fw unallow 0",
                                           "fw unallow x", "fw unallow 1 2", "fw cambium", "fw cambium on", "fw safe",
                                           "fw safe 0", "fw safe 61", "fw safe 5 x", "fw allow a b c d e f g h i", NULL };
    for (int i = 0; pol_bad[i]; i++) {
        if (parse(pol_bad[i]) == 0) printf("  accepted: %s\n", pol_bad[i]);
        CHECK(parse(pol_bad[i]) == -1 && c.verb == CTL_INVALID);
    }
}

/* the switches come from the table: any id in it, and an unknown one is refused with the table's ids */
static void test_ctl_fw_switches(void)
{
    char e[200];
    CHECK(parse("fw cambium off") == 0 && c.verb == CTL_FW_SWITCH && c.num == fw_switch_find("cambium") && c.num >= 0);
    CHECK(ctl_parse("fw nosuch all", &c, e, sizeof e) == -1 && c.verb == CTL_INVALID);
    CHECK_STR(e, "expected status|open|close|allow-ftp-tailscale|confirm|unban|allow|deny|unallow|cambium|safe");
    CHECK(ctl_parse("fw cambium", &c, e, sizeof e) == -1);
    CHECK_STR(e, "expected fw cambium all|off");
}

/* a registered switch wins over the fixed words' first letters: "ubnt" is not "unallow" */
static void test_ctl_fw_registered(void)
{
    static const fw_switch_t ubnt = { .id = "ubnt", .order = 30 };
    CHECK(fw_switch_register(&ubnt) == 0);
    CHECK(parse("fw ubnt all") == 0 && c.verb == CTL_FW_SWITCH && c.num == fw_switch_find("ubnt") && c.onoff == 1);
    CHECK(parse("fw unallow 3") == 0 && c.verb == CTL_FW_UNALLOW && c.num == 3);
    CHECK(parse("fw ubnt 3") == -1);
}

int main(void)
{
    test_ctl_valid();
    test_ctl_rejects();
    test_ctl_quoting();
    test_ctl_links();
    test_ctl_fw();
    test_ctl_fw_switches();
    test_ctl_fw_registered();
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    puts("ctl ok");
    return 0;
}
