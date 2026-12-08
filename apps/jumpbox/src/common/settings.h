/* JumpBox settings: validation (the trust boundary for `set`), PSK rules, subnet/profile clash rules. */
#ifndef JB_SETTINGS_H
#define JB_SETTINGS_H

#include <stddef.h>
#include <stdint.h>
#include "../../../lanprobe/src/lan/config.h"

enum { JB_UPLINK_AUTO, JB_UPLINK_WIRED, JB_UPLINK_WIFI };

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
} jb_settings_t;

/* Fill out (n >= 13) with a random PSK from /dev/urandom. 0 ok, -1 if urandom is unreadable (fails closed). */
int  jb_gen_psk(char *out, size_t n);
/* Defaults; SSID "JumpBox-XXXX" from the last two MAC bytes. If urandom fails, psk is left "" (invalid):
 * the caller must not start the AP. */
void jb_settings_default(jb_settings_t *s, const uint8_t wlan_mac[6]);
/* Parse over an already-initialised *s (missing keys keep their value). `key=value` lines, '#' comments.
 * 0 ok; -1 with "line N: ..." in err, and *s untouched. */
int  jb_settings_parse(const char *text, jb_settings_t *s, char *err, size_t n);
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
