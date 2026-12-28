/* JumpBox settings: validation (the trust boundary for `set`), PSK rules, subnet/profile clash rules. */
#ifndef JB_SETTINGS_H
#define JB_SETTINGS_H

#include <ctype.h>
#include <stdio.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "../../../lanprobe/src/lan/config.h"

enum { JB_UPLINK_AUTO, JB_UPLINK_WIRED, JB_UPLINK_WIFI };

/* Uplink ids, and the default order. */
#define JB_UPLINK_IDS "ethernet,wifi,phone-hotspot,phone-bt"

/* "mac:0|1,..." (1-8 entries, any case) -> out (>= sizeof bt_pref) lowercase, a repeated MAC dropped. 0, or -1 for a bad entry
 * or a 9th; "" is fine (unset) */
static inline int jb_bt_pref_norm(const char *in, char *out, size_t n)   /* inline: ctl.c and settings.c share it */
{
    char o[8 * 20] = "";
    for (const char *p = in; *p;) {
        size_t l = strcspn(p, ",");
        int ok = l == 19 && (p[18] == '0' || p[18] == '1') && (p[l] != ',' || p[l + 1]);
        char m[18];
        for (int i = 0; ok && i < 17; i++) {
            ok = i % 3 == 2 ? p[i] == ':' : isxdigit((unsigned char)p[i]) != 0;
            m[i] = (char)tolower((unsigned char)p[i]);
        }
        m[17] = 0;
        if (!ok) return -1;
        if (!strstr(o, m)) {   /* a repeated MAC is dropped; the 9th entry is refused */
            if (strlen(o) + 20 > sizeof o) return -1;
            snprintf(o + strlen(o), sizeof o - strlen(o), "%s%s:%c", o[0] ? "," : "", m, p[18]);
        }
        p += l + (p[l] == ',');
    }
    if (strlen(o) >= n) return -1;
    strcpy(out, o);
    return 0;
}
/* a hotspot password: 8-63 printable characters, no space, no '-' first */
static inline int jb_psk_ok(const char *v)   /* inline: settings.c and plans.c share it */
{
    size_t l = 0;
    while (v[l] > ' ' && v[l] < 0x7f) l++;
    return !v[l] && l >= 8 && l <= 63 && v[0] != '-';
}
/* Normalise an uplink list: trim, lowercase, drop unknown ids and duplicates; empty -> the default. Always 0. */
int  jb_uplink_order_parse(const char *in, char *out, size_t n);

/* Screen tab ids (also cyd, mesh), and the default list. */
#define JB_TAB_IDS "conn,status,ports,wifi,ts,join,vlans,settings"

/* Normalise a tab list: trim, lowercase, drop unknown ids and duplicates; conn first, settings kept or appended last;
 * no known id -> "" (unset: every available tab shows). Always 0. */
int  jb_tabs_parse(const char *in, char *out, size_t n);

/* Generated PSKs: 12 chars from this alphabet (no 0 O 1 l I). */
#define JB_PSK_ALPHABET "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
#define JB_PSK_GEN_LEN 12

typedef struct {
    char ssid[33]; char psk[64]; char subnet[19];   /* "10.77.0.0/24" */
    int internet_passthrough, screen_timeout, idle_off_min, start_on_boot, tailscale;
    int uplink;   /* JB_UPLINK_* */
    char cpu_governor[16];   /* powersave, ondemand (default) or conservative */
    int wlan_powersave;      /* station power save, 1 (the driver's default) */
    int via_wait;            /* Wi-Fi "via" joins: seconds to wait for Tailscale, 45 (5-300) */
    char uplink_order[64];   /* comma list of JB_UPLINK_IDS, best first (normalised) */
    int autofind;            /* 1: look for a better uplink in the background */
    int autofind_every;      /* seconds between looks, 30-600 (60) */
    int autofind_preempt;    /* 1: switch even when the link is in use */
    char phone_bt[18];       /* the phone's Bluetooth MAC, lowercase, or "" */
    char phone_hotspot[37];  /* the NetworkManager uuid of the phone's hotspot profile, or "" */
    int setup_done;          /* 0 until the connect wizard finishes */
    char tabs[96];           /* the screen app's tabs, comma list (normalised), "" unset = every tab */
    int wifi_radio, bt_radio; /* 1 on (default), 0 off: kept across restarts; changed with the radio verb, not set */
    char wifi_order[16 * 37 + 1]; /* preferred Wi-Fi: comma list of NetworkManager uuids, top first; "" unset (wifi order) */
    char bt_pref[8 * 20];    /* preferred phones: "mac:0|1,..." (lowercase, up to 8, no duplicates), top first; "" unset (bt pref) */
    int bt_autojoin;         /* 1: rejoin the Bluetooth tether from bt_pref (default: the old autofind) */
    char web_name[33];       /* the web address's name, <web_name>.local (lowercase); "" unset: the hostname */
    int wifi_autojoin;       /* 1: switch to a higher network in wifi_order when one is in range (default) */
} jb_settings_t;

/* Fill out (n >= 13) with a random PSK from /dev/urandom. 0 ok, -1 if urandom is unreadable (fails closed). */
int  jb_gen_psk(char *out, size_t n);
/* Defaults; SSID "JumpBox-XXXX" from the last two MAC bytes. If urandom fails, psk is left "" (invalid):
 * the caller must not start the AP. */
void jb_settings_default(jb_settings_t *s, const uint8_t wlan_mac[6]);
/* Parse over an already-initialised *s (missing keys keep their value; a text with `uplink` but no `uplink_order` derives the order from it). `key=value` lines, '#' comments.
 * 0 ok; -1 with "line N: ..." in err, and *s untouched. */
int  jb_settings_parse(const char *text, jb_settings_t *s, char *err, size_t n);
/* jb_settings_parse of a whole jumpbox.conf, then the old-file migration (no bt_autojoin line: it follows autofind; no
 * bt_pref line and a phone_bt: that phone is the list). An import keeps the keys its blob lacks, so it uses parse */
int  jb_settings_load(const char *text, jb_settings_t *s, char *err, size_t n);
/* Bytes written, or -1 if buf is too small. */
int  jb_settings_format(const jb_settings_t *s, char *buf, size_t n);
/* Validate and apply one key. 0 ok; -1 with a reason in err (and *s untouched). */
int  jb_settings_set(jb_settings_t *s, const char *key, const char *val, char *err, size_t n);

/* 1 overlap, 0 none, -1 bad input. Any a.b.c.d/0..32. */
int  subnet_overlaps(const char *a_cidr, const char *b_cidr);
/* Would bringing up profile idx clash with the hotspot or an active profile? 0 ok; 1 clash, reason in msg.
 * DHCP profiles have no known subnet, so never clash. */
int  jb_profile_clash(const lan_config_t *cfg, const int *active, int n_active, int idx,
                      const char *hotspot_subnet, char *msg, size_t n);

#endif
