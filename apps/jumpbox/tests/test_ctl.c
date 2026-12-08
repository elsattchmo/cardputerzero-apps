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
}

static void test_ctl_links(void)
{
    CHECK(parse("wifi") == 0 && c.verb == CTL_WIFI);
    CHECK(parse("wifi scan") == 0 && c.verb == CTL_WIFI_SCAN);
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
    CHECK(parse("ports") == 0 && c.verb == CTL_PORTS);
    CHECK(parse("port grove") == 0 && c.verb == CTL_PORT);
    CHECK_STR(c.arg1, "grove");
    CHECK(parse("grove scan") == 0 && c.verb == CTL_GROVE_SCAN);
    CHECK(parse("set via_wait 45") == 0 && c.verb == CTL_SET);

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
