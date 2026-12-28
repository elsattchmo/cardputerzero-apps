/* Unit tests for settings, PSK/overlap rules and saved state. */
#include "../src/common/settings.h"
#include "../src/common/state.h"

#include <stdio.h>
#include <string.h>
#include <unistd.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)
#define CHECK_STR(a, b) do { if (strcmp((a), (b))) { printf("FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); failures++; } } while (0)

static jb_settings_t s;
static char err[96];
static int set(const char *k, const char *v) { return jb_settings_set(&s, k, v, err, sizeof err); }

static void test_defaults(void)
{
    const uint8_t mac[6] = { 0xaa, 0xbb, 0xcc, 0xdd, 0xab, 0xcd };
    jb_settings_default(&s, mac);
    CHECK_STR(s.ssid, "JumpBox-ABCD");
    CHECK(strlen(s.psk) == 12);
    CHECK(strspn(s.psk, JB_PSK_ALPHABET) == 12);
    CHECK(!strpbrk(s.psk, "0O1lI"));
    CHECK_STR(s.subnet, "10.77.0.0/24");
    CHECK(s.uplink == JB_UPLINK_AUTO);
    CHECK_STR(s.cpu_governor, "ondemand");   /* the device's own default */
    CHECK(s.wlan_powersave == 1);            /* the driver's default */
}

static void test_psk_rules(void)
{
    CHECK(set("psk", "short7!") == -1);
    CHECK(set("psk", "0123456789012345678901234567890123456789012345678901234567890123") == -1);   /* 64 */
    CHECK(set("psk", "good\tpass") == -1);
    CHECK(set("psk", "goodpass") == 0 && !strcmp(s.psk, "goodpass"));
    /* netctl's word charset only: an argv word, no space or shell-ish chars */
    CHECK(set("psk", "has space1") == -1);
    CHECK(set("psk", "bang!word") == 0 && set("psk", "a#b=c;\"\\$(x)") == 0 && !strcmp(s.psk, "a#b=c;\"\\$(x)"));
    CHECK(set("psk", "A.b_c/d:e=f-9") == 0);
    CHECK(set("psk", "-leading1") == -1);
    CHECK(!s.web_name[0] && set("web_name", "Van-2.local") == 0 && !strcmp(s.web_name, "van-2"));
    CHECK(set("web_name", "a b") == -1 && set("web_name", "-a") == -1 && set("web_name", "a-") == -1 && set("web_name", "a.b") == -1);
    CHECK(set("web_name", "a/b") == -1 && set("web_name", "localhost") == -1 && set("web_name", "a12345678901234567890123456789012") == -1);
    CHECK(!strcmp(s.web_name, "van-2") && set("web_name", "") == 0 && !s.web_name[0]);
}

/* 172.b.0.0/p from numbers: the leak check passes only the whole block (172.16.0.0/12) written out, and the 172 range
   needs a network inside it and one just past it */
static const char *net172(int b, int p)
{
    static char buf[4][24];
    static int i;
    i = (i + 1) % 4;
    snprintf(buf[i], sizeof buf[i], "172.%d.0.0/%d", b, p);
    return buf[i];
}

static void test_set_validation(void)
{
    CHECK(set("ssid", "") == -1);
    CHECK(set("ssid", " lead") == -1);
    CHECK(set("ssid", "012345678901234567890123456789012") == -1);   /* 33 */
    CHECK(set("ssid", "My Box") == -1);   /* netctl word charset only */
    CHECK(set("ssid", "Box!") == -1);
    CHECK(set("ssid", "-Box") == -1);
    CHECK(set("ssid", "My-Box_1.a/b:c=d") == 0);
    CHECK(set("ssid", "01234567890123456789012345678901") == 0);   /* 32 */
    CHECK(set("subnet", "203.0.113.0/24") == -1);   /* public */
    CHECK(set("subnet", "10.77.0.0/30") == -1);
    CHECK(set("subnet", "10.77.0.1/24") == -1);
    CHECK(set("subnet", net172(32, 24)) == -1);   /* just past 172.16.0.0/12 */
    CHECK(set("subnet", "172.16.0.0/12") == -1);   /* wider than /16 */
    CHECK(set("subnet", "010.77.0.0/24") == -1);   /* leading zeros */
    CHECK(set("subnet", "10.077.0.0/24") == -1);
    CHECK(set("subnet", "10.77.0.0/024") == -1);
    CHECK(set("subnet", "10.77.0.0/24") == 0);
    CHECK(set("subnet", net172(16, 16)) == 0);
    CHECK(set("subnet", "192.168.0.0/16") == 0);
    CHECK(set("screen_timeout", "45") == -1);
    CHECK(set("screen_timeout", "0") == 0 && s.screen_timeout == 0);
    CHECK(set("screen_timeout", "300") == 0 && s.screen_timeout == 300);
    CHECK(set("idle_off_min", "4") == -1);
    CHECK(set("idle_off_min", "241") == -1);
    CHECK(set("idle_off_min", "-5") == -1);
    CHECK(set("idle_off_min", "0") == 0 && set("idle_off_min", "240") == 0);
    CHECK(set("tailscale", "2") == -1);
    CHECK(set("tailscale", "on") == 0 && s.tailscale == 1);
    CHECK(set("start_on_boot", "yes") == -1);
    CHECK(set("uplink", "wifi") == 0 && s.uplink == JB_UPLINK_WIFI);
    CHECK(set("uplink", "lte") == -1);
    CHECK(set("bogus", "1") == -1);
    CHECK(set("cpu_governor", "performance") == -1);
    CHECK(set("cpu_governor", "userspace") == -1);
    CHECK(set("cpu_governor", "") == -1);
    CHECK(set("cpu_governor", "powersave") == 0 && !strcmp(s.cpu_governor, "powersave"));
    CHECK(set("cpu_governor", "conservative") == 0 && set("cpu_governor", "ondemand") == 0);
    CHECK(set("wlan_powersave", "maybe") == -1);
    CHECK(set("wlan_powersave", "off") == 0 && s.wlan_powersave == 0);
    CHECK(set("wlan_powersave", "on") == 0 && s.wlan_powersave == 1);
}

static void test_overlap(void)
{
    CHECK(subnet_overlaps("10.77.0.0/24", "10.77.0.128/25") == 1);
    CHECK(subnet_overlaps("10.77.0.0/24", "10.78.0.0/24") == 0);
    CHECK(subnet_overlaps("10.77.0.0/24", "garbage") == -1);
    CHECK(subnet_overlaps("10.77.0.0/24", "10.77.0.0/33") == -1);

    lan_config_t c;
    int bad = config_parse("voice 30 192.0.2.250/24 192.0.2.1\n"
                           "cctv 40 192.0.2.250/24 192.0.2.1\n"
                           "hot 50 10.77.0.5/24 10.77.0.1\n"
                           "nat native 198.51.100.1/24 198.51.100.254\n"
                           "dyn 60 dhcp\n"
                           "ok 70 10.9.0.2/24 10.9.0.1\n", &c);
    int active[] = { 0, 3 };
    char msg[96];
    CHECK(bad == 0 && c.n == 6);
    CHECK(jb_profile_clash(&c, active, 2, 1, "10.77.0.0/24", msg, sizeof msg) == 1);
    CHECK_STR(msg, "192.0.2.0/24 already on VLAN 30");
    CHECK(jb_profile_clash(&c, active, 2, 2, "10.77.0.0/24", msg, sizeof msg) == 1);
    CHECK(strstr(msg, "hotspot") && strstr(msg, "10.77.0.0/24"));
    CHECK(jb_profile_clash(&c, active, 2, 4, "10.77.0.0/24", msg, sizeof msg) == 0);
    CHECK(jb_profile_clash(&c, active, 2, 5, "10.77.0.0/24", msg, sizeof msg) == 0);
    int bogus[] = { 99 };
    CHECK(jb_profile_clash(&c, bogus, 1, 1, "10.77.0.0/24", msg, sizeof msg) == 1);
    CHECK_STR(msg, "bad profile data");
    CHECK(jb_profile_clash(&c, active, 2, 99, "10.77.0.0/24", msg, sizeof msg) == 1);
    CHECK(jb_profile_clash(&c, active, 2, 1, "junk", msg, sizeof msg) == 1);
    int act2[] = { 3 };
    snprintf(c.p[1].addr, sizeof c.p[1].addr, "198.51.100.9");
    CHECK(jb_profile_clash(&c, act2, 1, 1, "10.77.0.0/24", msg, sizeof msg) == 1);
    CHECK_STR(msg, "198.51.100.0/24 already on VLAN native");
}

static void test_tabs_parse(void)
{
    char o[96];
    CHECK(jb_tabs_parse("status,bogus,wifi", o, sizeof o) == 0);
    CHECK_STR(o, "conn,status,wifi,settings");
    jb_tabs_parse("settings,conn,ts,ts", o, sizeof o);
    CHECK_STR(o, "conn,settings,ts");
    jb_tabs_parse("", o, sizeof o);
    CHECK_STR(o, "");   /* empty = unset (every available tab) */
    jb_tabs_parse("-,bogus", o, sizeof o);
    CHECK_STR(o, "");
    jb_tabs_parse(JB_TAB_IDS, o, sizeof o);
    CHECK_STR(o, JB_TAB_IDS);   /* the 8 built-ins alone: kept exact, not unset */
    jb_tabs_parse("cyd,mesh", o, sizeof o);
    CHECK_STR(o, "conn,cyd,mesh,settings");
    jb_tabs_parse(" WiFi ,\tTS", o, sizeof o);
    CHECK_STR(o, "conn,wifi,ts,settings");
    {   /* the file: round trip (set and unset), and a file without tabs= is unset */
        jb_settings_t b; char buf[1024];
        const uint8_t mac[6] = { 1, 2, 3, 4, 5, 6 };
        jb_settings_default(&b, mac);
        CHECK_STR(b.tabs, "");
        CHECK(jb_settings_format(&b, buf, sizeof buf) > 0);
        jb_settings_default(&s, mac);
        CHECK(jb_settings_set(&s, "tabs", "ts", err, sizeof err) == 0);
        CHECK(jb_settings_parse(buf, &s, err, sizeof err) == 0);
        CHECK_STR(s.tabs, "");
        CHECK(jb_settings_set(&b, "tabs", "mesh,cyd", err, sizeof err) == 0);
        CHECK_STR(b.tabs, "conn,mesh,cyd,settings");
        CHECK(jb_settings_format(&b, buf, sizeof buf) > 0);
        jb_settings_default(&s, mac);
        CHECK(jb_settings_parse(buf, &s, err, sizeof err) == 0);
        CHECK_STR(s.tabs, "conn,mesh,cyd,settings");
        jb_settings_default(&s, mac);
        CHECK(jb_settings_parse("ssid=Zed\n", &s, err, sizeof err) == 0);
        CHECK_STR(s.tabs, "");
    }
}

static void test_uplink_order_parse(void)
{
    char o[64];
    CHECK(jb_uplink_order_parse(" WiFi, ethernet,wifi,bogus", o, sizeof o) == 0);
    CHECK_STR(o, "wifi,ethernet");
    CHECK(jb_uplink_order_parse("", o, sizeof o) == 0);
    CHECK_STR(o, JB_UPLINK_IDS);
    CHECK(jb_uplink_order_parse(",,bogus", o, sizeof o) == 0);
    CHECK_STR(o, JB_UPLINK_IDS);
    CHECK(jb_uplink_order_parse("\twifi\t,\tphone-bt ", o, sizeof o) == 0);
    CHECK_STR(o, "wifi,phone-bt");
    CHECK(jb_uplink_order_parse("phone-bt", o, sizeof o) == 0);
    CHECK_STR(o, "phone-bt");
    CHECK(jb_uplink_order_parse("phone-bt,phone-hotspot,phone-bt", o, sizeof o) == 0);
    CHECK_STR(o, "phone-bt,phone-hotspot");
    CHECK(set("uplink_order", "WIFI , nope") == 0);
    CHECK_STR(s.uplink_order, "wifi");
}

static void test_settings_migrate_uplink(void)
{
    const uint8_t mac[6] = { 0 };
    jb_settings_t a;
    jb_settings_default(&a, mac);
    CHECK(jb_settings_parse("uplink=wired\n", &a, err, sizeof err) == 0);
    CHECK_STR(a.uplink_order, "ethernet");
    CHECK(jb_settings_parse("uplink=wifi\n", &a, err, sizeof err) == 0);
    CHECK_STR(a.uplink_order, "wifi");
    CHECK(jb_settings_parse("uplink=auto\n", &a, err, sizeof err) == 0);
    CHECK_STR(a.uplink_order, JB_UPLINK_IDS);
    CHECK(jb_settings_parse("uplink=wired\nuplink_order=wifi,ethernet\n", &a, err, sizeof err) == 0);
    CHECK_STR(a.uplink_order, "wifi,ethernet");   /* a file with the key keeps it */
    CHECK(jb_settings_parse("ssid=Q\n", &a, err, sizeof err) == 0);
    CHECK_STR(a.uplink_order, "wifi,ethernet");   /* no uplink either: untouched */
}

static void test_settings_ranges(void)
{
    const uint8_t mac[6] = { 0 };
    jb_settings_default(&s, mac);
    CHECK(s.autofind == 1 && s.autofind_every == 60 && s.autofind_preempt == 0 && s.setup_done == 0);
    CHECK_STR(s.phone_bt, ""); CHECK_STR(s.phone_hotspot, "");
    CHECK(set("autofind_every", "10") == -1 && set("autofind_every", "601") == -1 && s.autofind_every == 60);
    CHECK(set("autofind_every", "30") == 0 && set("autofind_every", "600") == 0 && s.autofind_every == 600);
    CHECK(set("autofind", "2") == -1 && set("autofind", "0") == 0 && s.autofind == 0);
    CHECK(set("autofind_preempt", "1") == 0 && s.autofind_preempt == 1 && s.autofind == 0);
    CHECK(set("setup_done", "1") == 0 && s.setup_done == 1 && s.autofind_preempt == 1);
    CHECK(set("phone_bt", "zz") == -1 && set("phone_bt", "AA:BB:CC:DD:EE:F") == -1);
    CHECK(set("phone_bt", "AA:BB:CC:DD:EE:FF") == 0);
    CHECK_STR(s.phone_bt, "aa:bb:cc:dd:ee:ff");
    CHECK(set("phone_bt", "AA-BB-CC-DD-EE-FF") == -1);
    CHECK_STR(s.phone_bt, "aa:bb:cc:dd:ee:ff");   /* untouched on error */
    CHECK(set("phone_bt", "") == 0 && !s.phone_bt[0]);
    CHECK(set("phone_hotspot", "not-a-uuid") == -1);
    CHECK(set("phone_hotspot", "12345678-1234-1234-1234-12345678901g") == -1);
    CHECK(set("phone_hotspot", "12345678-1234-1234-1234-123456789ABC") == 0);
    CHECK_STR(s.phone_hotspot, "12345678-1234-1234-1234-123456789abc");
    CHECK(set("phone_hotspot", "") == 0 && !s.phone_hotspot[0]);
    {   /* bad file lines: "line N" error, settings untouched */
        jb_settings_t b = s, keep = s;
        CHECK(jb_settings_parse("ssid=Zed\nphone_bt=zz\n", &b, err, sizeof err) == -1);
        CHECK(strncmp(err, "line 2:", 7) == 0 && !memcmp(&b, &keep, sizeof b));
        CHECK(jb_settings_parse("# c\nphone_hotspot=nope\n", &b, err, sizeof err) == -1);
        CHECK(strncmp(err, "line 2:", 7) == 0 && !memcmp(&b, &keep, sizeof b));
    }
    {   /* round trip */
        jb_settings_t b; char buf[1024];
        set("phone_bt", "aa:bb:cc:dd:ee:ff"); set("uplink_order", "phone-bt,wifi"); set("setup_done", "1");
        CHECK(jb_settings_format(&s, buf, sizeof buf) > 0);
        jb_settings_default(&b, mac);
        CHECK(jb_settings_parse(buf, &b, err, sizeof err) == 0);
        CHECK_STR(b.uplink_order, "phone-bt,wifi"); CHECK_STR(b.phone_bt, "aa:bb:cc:dd:ee:ff");
        CHECK(b.setup_done == 1 && b.autofind_every == 600);
    }
}

static void test_radio_settings(void)
{
    const uint8_t mac[6] = { 1, 2, 3, 4, 5, 6 };
    jb_settings_t b;
    char buf[1024];
    jb_settings_default(&s, mac);
    CHECK(s.wifi_radio == 1 && s.bt_radio == 1);
    CHECK(set("bt_radio", "off") == 0 && s.bt_radio == 0 && s.wifi_radio == 1);
    CHECK(set("wifi_radio", "0") == 0 && s.wifi_radio == 0);
    CHECK(set("wifi_radio", "2") == -1);
    CHECK(jb_settings_format(&s, buf, sizeof buf) > 0);
    CHECK(strstr(buf, "\ntabs=\nwifi_radio=0\nbt_radio=0\n") != NULL);
    jb_settings_default(&b, mac);
    CHECK(jb_settings_parse(buf, &b, err, sizeof err) == 0 && b.wifi_radio == 0 && b.bt_radio == 0);
    jb_settings_default(&b, mac);
    CHECK(jb_settings_parse("ssid=Zed\n", &b, err, sizeof err) == 0 && b.wifi_radio == 1 && b.bt_radio == 1);
}

/* the preferred Wi-Fi order: up to 16 NetworkManager uuids, top first; "" unset. Auto-join on by default */
static void test_wifi_order_settings(void)
{
    const uint8_t mac[6] = { 1, 2, 3, 4, 5, 6 };
    jb_settings_t b;
    char buf[2048], list[17 * 37 + 1] = "";
    jb_settings_default(&s, mac);
    CHECK_STR(s.wifi_order, "");
    CHECK(s.wifi_autojoin == 1);
    CHECK(set("wifi_order", "AAAAAAAA-1111-4222-8333-944455556666,0b4c3c1e-1111-4222-8333-944455556667") == 0);
    CHECK_STR(s.wifi_order, "aaaaaaaa-1111-4222-8333-944455556666,0b4c3c1e-1111-4222-8333-944455556667");
    CHECK(set("wifi_order", "not-a-uuid") == -1);
    CHECK(set("wifi_order", "aaaaaaaa-1111-4222-8333-944455556666,") == -1);
    for (int i = 0; i < 17; i++)
        snprintf(list + strlen(list), sizeof list - strlen(list), "%saaaaaaaa-1111-4222-8333-9444555566%02d", i ? "," : "", i);
    CHECK(set("wifi_order", list) == -1);   /* 17 */
    *strrchr(list, ',') = 0;
    CHECK(set("wifi_order", list) == 0 && !strcmp(s.wifi_order, list));   /* 16: a 600-byte line */
    CHECK(set("wifi_autojoin", "2") == -1);
    CHECK(set("wifi_autojoin", "0") == 0 && s.wifi_autojoin == 0);
    CHECK(jb_settings_format(&s, buf, sizeof buf) > 0);
    CHECK(strstr(buf, "\nbt_radio=1\nwifi_order=aaaaaaaa-1111-4222-8333-944455556600,") != NULL);
    CHECK(strstr(buf, "\nwifi_autojoin=0\n") != NULL);
    jb_settings_default(&b, mac);
    CHECK(jb_settings_parse(buf, &b, err, sizeof err) == 0 && !strcmp(b.wifi_order, list) && b.wifi_autojoin == 0);
    CHECK(set("wifi_order", "") == 0 && !s.wifi_order[0]);
}

/* preferred phones: "mac:0|1,..." up to 8, a repeated MAC dropped; the old autofind and phone_bt migrate */
static void test_bt_pref_settings(void)
{
    const uint8_t mac[6] = { 1, 2, 3, 4, 5, 6 };
    jb_settings_t b;
    char buf[2048], list[8 * 20 + 20] = "";
    jb_settings_default(&s, mac);
    CHECK_STR(s.bt_pref, "");
    CHECK(s.bt_autojoin == 1);
    CHECK(set("bt_pref", "AA:BB:CC:DD:EE:FF:1,11:22:33:44:55:66:0,aa:bb:cc:dd:ee:ff:0") == 0);
    CHECK_STR(s.bt_pref, "aa:bb:cc:dd:ee:ff:1,11:22:33:44:55:66:0");   /* the repeat dropped */
    CHECK(set("bt_pref", "aa:bb:cc:dd:ee:ff:2") == -1 && set("bt_pref", "aa:bb:cc:dd:ee:ff") == -1);
    CHECK(set("bt_pref", "aa:bb:cc:dd:ee:ff:1,") == -1);
    for (int i = 0; i < 9; i++)
        snprintf(list + strlen(list), sizeof list - strlen(list), "%s00:00:00:00:00:0%d:1", i ? "," : "", i);
    CHECK(set("bt_pref", list) == -1);   /* a 9th */
    *strrchr(list, ',') = 0;
    CHECK(set("bt_pref", list) == 0 && !strcmp(s.bt_pref, list));
    CHECK(set("bt_autojoin", "2") == -1 && set("bt_autojoin", "0") == 0 && s.bt_autojoin == 0);
    CHECK(jb_settings_format(&s, buf, sizeof buf) > 0 && strstr(buf, "\nbt_autojoin=0\n") != NULL);
    jb_settings_default(&b, mac);
    CHECK(jb_settings_parse(buf, &b, err, sizeof err) == 0 && !strcmp(b.bt_pref, list) && b.bt_autojoin == 0);
    /* an old file: bt_autojoin follows autofind, the phone becomes the one preferred phone */
    jb_settings_default(&b, mac);
    CHECK(jb_settings_load("autofind=0\nphone_bt=AA:BB:CC:DD:EE:FF\n", &b, err, sizeof err) == 0);
    CHECK(b.bt_autojoin == 0 && !strcmp(b.bt_pref, "aa:bb:cc:dd:ee:ff:1"));
    jb_settings_default(&b, mac);
    CHECK(jb_settings_load("autofind=0\nbt_autojoin=1\nphone_bt=aa:bb:cc:dd:ee:ff\nbt_pref=\n", &b, err, sizeof err) == 0);
    CHECK(b.bt_autojoin == 1 && !b.bt_pref[0]);   /* the new keys win */
    jb_settings_default(&b, mac);
    CHECK(jb_settings_load("ssid=Zed\n", &b, err, sizeof err) == 0 && b.bt_autojoin == 1 && !b.bt_pref[0]);
    /* an import parses line by line over the live settings: no migration, absent keys keep their value */
    jb_settings_default(&b, mac);
    CHECK(jb_settings_parse("bt_autojoin=0\n", &b, err, sizeof err) == 0 && jb_settings_parse("ssid=Zed\n", &b, err, sizeof err) == 0);
    CHECK(b.bt_autojoin == 0);
    CHECK(jb_settings_parse("bt_pref=aa:bb:cc:dd:ee:ff:1,11:22:33:44:55:66:0\n", &b, err, sizeof err) == 0);
    CHECK(jb_settings_parse("phone_bt=77:88:99:aa:bb:cc\n", &b, err, sizeof err) == 0);
    CHECK_STR(b.bt_pref, "aa:bb:cc:dd:ee:ff:1,11:22:33:44:55:66:0");
}

static void test_settings_roundtrip(void)
{
    const uint8_t mac[6] = { 0, 0, 0, 0, 0x12, 0x34 };
    jb_settings_t a, b;
    char buf[1024], buf2[1024];
    jb_settings_default(&a, mac);
    strcpy(a.psk, "A.b_c/d:e=f-9");
    a.uplink = JB_UPLINK_WIRED; a.tailscale = 1; a.idle_off_min = 0; a.screen_timeout = 120;
    strcpy(a.cpu_governor, "conservative"); a.wlan_powersave = 0; a.via_wait = 90;
    CHECK(jb_settings_format(&a, buf, sizeof buf) > 0);
    CHECK(jb_settings_format(&a, buf2, 10) == -1);
    jb_settings_default(&b, mac);
    CHECK(jb_settings_parse(buf, &b, err, sizeof err) == 0);
    CHECK(jb_settings_format(&b, buf2, sizeof buf2) > 0 && !strcmp(buf, buf2));
    CHECK_STR(b.psk, "A.b_c/d:e=f-9");
    CHECK(b.via_wait == 90 && strstr(buf, "\nvia_wait=90\n"));
    CHECK(jb_settings_set(&b, "via_wait", "4", err, sizeof err) == -1 && jb_settings_set(&b, "via_wait", "301", err, sizeof err) == -1);
    CHECK(jb_settings_set(&b, "via_wait", "5", err, sizeof err) == 0 && b.via_wait == 5);
    CHECK_STR(b.cpu_governor, "conservative");
    CHECK(b.wlan_powersave == 0);
    CHECK(strstr(buf, "\ncpu_governor=conservative\nwlan_powersave=0\n") != NULL);

    b = a;
    CHECK(jb_settings_parse("# c\n\nssid=X\nscreen_timeout=7\n", &b, err, sizeof err) == -1);
    CHECK_STR(err, "line 4: screen_timeout must be 30, 60, 120, 300 or 0 (never)");
    CHECK_STR(b.ssid, a.ssid);   /* untouched on error */
    CHECK(jb_settings_parse("ssid=A\r\nnope\n", &b, err, sizeof err) == -1);
    CHECK(strncmp(err, "line 2:", 7) == 0);
    CHECK(jb_settings_parse("# c\nssid=Y\n", &b, err, sizeof err) == 0);
    CHECK_STR(b.ssid, "Y");
}

static void test_last_roundtrip(void)
{
    const char *path = "/tmp/jb_test_last";
    jb_last_t l, r;
    unlink(path);
    memset(&r, 7, sizeof r);
    CHECK(jb_last_load(path, &r) == 0);
    CHECK(r.ap == 0 && r.routing == 0 && r.n_active == 0);

    memset(&l, 0, sizeof l);
    l.ap = 1; l.routing = 1; l.n_active = 2;
    strcpy(l.active[0], "voice"); strcpy(l.active[1], "cctv-2");
    CHECK(jb_last_save(path, &l) == 0);
    CHECK(jb_last_load(path, &r) == 0);
    CHECK(r.ap == 1 && r.routing == 1 && r.n_active == 2);
    CHECK_STR(r.active[0], "voice"); CHECK_STR(r.active[1], "cctv-2");

    strcpy(l.active[1], "bad name");
    CHECK(jb_last_save(path, &l) == -1);
    CHECK(jb_last_load(path, &r) == 0 && r.n_active == 2);   /* old file kept */

    FILE *f = fopen(path, "w");
    fputs("ap=1\nrouting=maybe\n", f);
    fclose(f);
    CHECK(jb_last_load(path, &r) == -1);
    CHECK(r.ap == 0 && r.n_active == 0);
    unlink(path);
}

int main(void)
{
    test_defaults();
    test_psk_rules();
    test_set_validation();
    test_overlap();
    test_uplink_order_parse();
    test_tabs_parse();
    test_settings_migrate_uplink();
    test_settings_ranges();
    test_radio_settings();
    test_wifi_order_settings();
    test_bt_pref_settings();
    test_settings_roundtrip();
    test_last_roundtrip();
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    printf("test_settings: all passed\n");
    return 0;
}
