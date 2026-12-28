#include "settings.h"

#include <ctype.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>

static int fail(char *err, size_t n, const char *msg)
{
    if (err && n) snprintf(err, n, "%s", msg);
    return -1;
}

int jb_gen_psk(char *out, size_t n)
{
    const size_t al = sizeof JB_PSK_ALPHABET - 1;
    if (n < JB_PSK_GEN_LEN + 1) return -1;
    int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    size_t got = 0;
    while (got < JB_PSK_GEN_LEN) {
        unsigned char b;
        if (read(fd, &b, 1) != 1) { close(fd); out[0] = 0; return -1; }
        if (b < 256 - 256 % al) out[got++] = JB_PSK_ALPHABET[b % al];   /* rejection: no modulo bias */
    }
    close(fd);
    out[got] = 0;
    return 0;
}

void jb_settings_default(jb_settings_t *s, const uint8_t m[6])
{
    memset(s, 0, sizeof *s);
    snprintf(s->ssid, sizeof s->ssid, "JumpBox-%02X%02X", m[4], m[5]);
    if (jb_gen_psk(s->psk, sizeof s->psk)) s->psk[0] = 0;
    strcpy(s->subnet, "10.77.0.0/24");
    s->internet_passthrough = 1; s->screen_timeout = 60; s->idle_off_min = 30; s->via_wait = 45;
    s->uplink = JB_UPLINK_AUTO;
    strcpy(s->cpu_governor, "ondemand");
    s->wlan_powersave = 1;
    s->wifi_radio = s->bt_radio = s->wifi_autojoin = s->bt_autojoin = 1;
    strcpy(s->uplink_order, JB_UPLINK_IDS);
    s->autofind = 1; s->autofind_every = 60;
}

int jb_uplink_order_parse(const char *in, char *out, size_t n)
{
    static const char *const ids[] = { "ethernet", "wifi", "phone-hotspot", "phone-bt" };
    size_t o = 0;
    if (!n) return 0;
    out[0] = 0;
    for (const char *p = in; *p;) {
        char w[24];
        size_t l = strcspn(p, ","), a = 0, b = l;
        while (a < b && isspace((unsigned char)p[a])) a++;
        while (b > a && isspace((unsigned char)p[b - 1])) b--;
        for (size_t i = 0; i < b - a && i < sizeof w - 1; i++) w[i] = (char)tolower((unsigned char)p[a + i]);
        w[b - a < sizeof w - 1 ? b - a : sizeof w - 1] = 0;
        p += l + (p[l] == ',');
        for (size_t i = 0; i < 4; i++) {
            size_t il = strlen(ids[i]);
            if (strcmp(w, ids[i]) || o + il + (o != 0) >= n) continue;
            const char *f = strstr(out, ids[i]);   /* already listed (no id is a substring of another) */
            if (f && (f == out || f[-1] == ',') && (f[il] == ',' || !f[il])) break;
            o += (size_t)snprintf(out + o, n - o, "%s%s", o ? "," : "", ids[i]);
        }
    }
    if (!o) snprintf(out, n, "%s", JB_UPLINK_IDS);
    return 0;
}

int jb_tabs_parse(const char *in, char *out, size_t n)
{
    static const char *const ids[] = { "conn", "status", "ports", "wifi", "ts", "join", "vlans", "cyd", "settings", "mesh" };
    int seen[10] = {0}, any = 0;
    char tmp[96] = "conn";
    size_t o = 4;
    if (!n) return 0;
    seen[0] = 1;   /* conn is always first */
    for (const char *p = in; *p;) {
        char w[24];
        size_t l = strcspn(p, ","), a = 0, b = l;
        while (a < b && isspace((unsigned char)p[a])) a++;
        while (b > a && isspace((unsigned char)p[b - 1])) b--;
        for (size_t i = 0; i < b - a && i < sizeof w - 1; i++) w[i] = (char)tolower((unsigned char)p[a + i]);
        w[b - a < sizeof w - 1 ? b - a : sizeof w - 1] = 0;
        p += l + (p[l] == ',');
        for (int i = 0; i < 10; i++)
            if (!strcmp(w, ids[i])) {
                any = 1;
                if (!seen[i]) { seen[i] = 1; o += (size_t)snprintf(tmp + o, sizeof tmp - o, ",%s", ids[i]); }
                break;
            }
    }
    if (!any) { out[0] = 0; return 0; }   /* "" = unset: the screen app shows every available tab */
    if (!seen[8]) snprintf(tmp + o, sizeof tmp - o, ",settings");
    snprintf(out, n, "%s", tmp);
    return 0;
}

/* "aa:bb:cc:dd:ee:ff" shape; lowercases into out (>= 18). */
static int mac_ok(const char *v, char *out)
{
    if (strlen(v) != 17) return 0;
    for (int i = 0; i < 17; i++) {
        if (i % 3 == 2 ? v[i] != ':' : !isxdigit((unsigned char)v[i])) return 0;
        out[i] = (char)tolower((unsigned char)v[i]);
    }
    out[17] = 0;
    return 1;
}

/* 8-4-4-4-12 hex; lowercases into out (>= 37). */
static int uuid_ok(const char *v, char *out)
{
    if (strlen(v) != 36) return 0;
    for (int i = 0; i < 36; i++) {
        if (i == 8 || i == 13 || i == 18 || i == 23 ? v[i] != '-' : !isxdigit((unsigned char)v[i])) return 0;
        out[i] = (char)tolower((unsigned char)v[i]);
    }
    out[36] = 0;
    return 1;
}

/* a.b.c.d/p -> host-order addr and prefix; strict syntax (digits and dots only). */
static int parse_cidr(const char *s, uint32_t *addr, int *p)
{
    unsigned o[4]; int pos = 0, pp;
    for (const char *c = s; *c; c++)   /* no leading zeros: "010" may be read as octal downstream */
        if (*c == '0' && (c == s || c[-1] == '.' || c[-1] == '/') && c[1] >= '0' && c[1] <= '9') return -1;
    for (const char *c = s; *c; c++) if ((*c < '0' || *c > '9') && *c != '.' && *c != '/') return -1;
    if (sscanf(s, "%3u.%3u.%3u.%3u/%2d%n", &o[0], &o[1], &o[2], &o[3], &pp, &pos) != 5 || s[pos]) return -1;
    for (int i = 0; i < 4; i++) if (o[i] > 255) return -1;
    if (pp < 0 || pp > 32) return -1;
    *addr = o[0] << 24 | o[1] << 16 | o[2] << 8 | o[3]; *p = pp;
    return 0;
}

static uint32_t mask_of(int p) { return p ? 0xFFFFFFFFu << (32 - p) : 0; }

int subnet_overlaps(const char *a, const char *b)
{
    uint32_t xa, xb; int pa, pb;
    if (parse_cidr(a, &xa, &pa) || parse_cidr(b, &xb, &pb)) return -1;
    uint32_t m = mask_of(pa < pb ? pa : pb);   /* the shorter prefix decides */
    return (xa & m) == (xb & m);
}

static int private_subnet_ok(const char *v)
{
    uint32_t a; int p;
    if (parse_cidr(v, &a, &p) || p < 16 || p > 29) return 0;
    if (a & ~mask_of(p)) return 0;   /* host bits set */
    return (a >> 24) == 10 || (a >> 20) == 0xAC1 || (a >> 16) == 0xC0A8;
}

static int parse_int(const char *v, int *out)
{
    if (!*v || strlen(v) > 4) return 0;
    for (const char *c = v; *c; c++) if (*c < '0' || *c > '9') return 0;
    *out = atoi(v);
    return 1;
}

int jb_settings_set(jb_settings_t *s, const char *key, const char *v, char *err, size_t n)
{
    int x;
    if (!strcmp(key, "ssid")) {
        /* one netctl argv word too, like the psk */
        size_t l = strlen(v);
        if (l < 1 || l > 32 || v[0] == '-' ||
            strspn(v, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._/:=-") != l)
            return fail(err, n, "ssid must be 1-32 characters from A-Z a-z 0-9 . _ / : = -");
        strcpy(s->ssid, v);
    } else if (!strcmp(key, "psk")) {
        /* it becomes one netctl argv word: no space, no leading '-' */
        if (!jb_psk_ok(v)) return fail(err, n, "psk must be 8-63 characters: letters, digits, symbols; no space, no - first");
        strcpy(s->psk, v);
    } else if (!strcmp(key, "subnet")) {
        if (!private_subnet_ok(v)) return fail(err, n, "subnet must be a private IPv4 network /16-/29, e.g. 10.77.0.0/24");
        strcpy(s->subnet, v);
    } else if (!strcmp(key, "internet_passthrough") || !strcmp(key, "start_on_boot") || !strcmp(key, "tailscale") ||
               !strcmp(key, "wlan_powersave")) {
        if (!strcmp(v, "1") || !strcmp(v, "on")) x = 1;
        else if (!strcmp(v, "0") || !strcmp(v, "off")) x = 0;
        else return fail(err, n, "value must be 0 or 1");
        *(key[0] == 'i' ? &s->internet_passthrough : key[0] == 's' ? &s->start_on_boot
          : key[0] == 'w' ? &s->wlan_powersave : &s->tailscale) = x;
    } else if (!strcmp(key, "cpu_governor")) {
        if (strcmp(v, "powersave") && strcmp(v, "ondemand") && strcmp(v, "conservative"))
            return fail(err, n, "cpu_governor must be powersave, ondemand or conservative");
        strcpy(s->cpu_governor, v);
    } else if (!strcmp(key, "screen_timeout")) {
        if (!parse_int(v, &x) || (x != 0 && x != 30 && x != 60 && x != 120 && x != 300))
            return fail(err, n, "screen_timeout must be 30, 60, 120, 300 or 0 (never)");
        s->screen_timeout = x;
    } else if (!strcmp(key, "idle_off_min")) {
        if (!parse_int(v, &x) || (x != 0 && (x < 5 || x > 240)))
            return fail(err, n, "idle_off_min must be 0 (never) or 5-240");
        s->idle_off_min = x;
    } else if (!strcmp(key, "via_wait")) {
        if (!parse_int(v, &x) || x < 5 || x > 300) return fail(err, n, "via_wait must be 5-300 (seconds)");
        s->via_wait = x;
    } else if (!strcmp(key, "uplink")) {
        if (!strcmp(v, "auto")) s->uplink = JB_UPLINK_AUTO;
        else if (!strcmp(v, "wired")) s->uplink = JB_UPLINK_WIRED;
        else if (!strcmp(v, "wifi")) s->uplink = JB_UPLINK_WIFI;
        else return fail(err, n, "uplink must be auto, wired or wifi");
    } else if (!strcmp(key, "uplink_order")) {
        jb_uplink_order_parse(v, s->uplink_order, sizeof s->uplink_order);
    } else if (!strcmp(key, "tabs")) {
        jb_tabs_parse(v, s->tabs, sizeof s->tabs);
    } else if (!strcmp(key, "wifi_radio") || !strcmp(key, "bt_radio")) {
        if (!strcmp(v, "1") || !strcmp(v, "on")) x = 1;
        else if (!strcmp(v, "0") || !strcmp(v, "off")) x = 0;
        else return fail(err, n, "value must be 0 or 1");
        *(key[0] == 'w' ? &s->wifi_radio : &s->bt_radio) = x;
    } else if (!strcmp(key, "wifi_order")) {
        char o[sizeof s->wifi_order];
        size_t k = 0;
        for (const char *p = v; *p; k++) {   /* 1-16 uuids, lowercased */
            char u[37], w[40];
            size_t l = strcspn(p, ",");
            snprintf(w, sizeof w, "%.*s", (int)(l < 39 ? l : 39), p);
            if (k == 16 || !uuid_ok(w, u) || (p[l] == ',' && !p[l + 1]))
                return fail(err, n, "wifi_order must be up to 16 connection uuids, comma separated");
            memcpy(o + 37 * k, u, 36);
            o[37 * k + 36] = ',';
            p += l + (p[l] == ',');
        }
        o[k ? 37 * k - 1 : 0] = 0;
        strcpy(s->wifi_order, o);
    } else if (!strcmp(key, "bt_pref")) {
        if (jb_bt_pref_norm(v, s->bt_pref, sizeof s->bt_pref))
            return fail(err, n, "bt_pref must be up to 8 entries aa:bb:cc:dd:ee:ff:0|1, comma separated");
    } else if (!strcmp(key, "autofind") ||!strcmp(key, "autofind_preempt") || !strcmp(key, "setup_done") ||
               !strcmp(key, "wifi_autojoin") || !strcmp(key, "bt_autojoin")) {
        if (!strcmp(v, "1") || !strcmp(v, "on")) x = 1;
        else if (!strcmp(v, "0") || !strcmp(v, "off")) x = 0;
        else return fail(err, n, "value must be 0 or 1");
        int *dst = !strcmp(key, "autofind") ? &s->autofind : !strcmp(key, "setup_done") ? &s->setup_done
                 : !strcmp(key, "wifi_autojoin") ? &s->wifi_autojoin : !strcmp(key, "bt_autojoin") ? &s->bt_autojoin
                 : &s->autofind_preempt;
        *dst = x;
    } else if (!strcmp(key, "autofind_every")) {
        if (!parse_int(v, &x) || x < 30 || x > 600) return fail(err, n, "autofind_every must be 30-600 (seconds)");
        s->autofind_every = x;
    } else if (!strcmp(key, "phone_bt")) {
        char m[18] = "";
        if (*v && !mac_ok(v, m)) return fail(err, n, "phone_bt must be a MAC like aa:bb:cc:dd:ee:ff, or empty");
        strcpy(s->phone_bt, m);
    } else if (!strcmp(key, "phone_hotspot")) {
        char u[37] = "";
        if (*v && !uuid_ok(v, u)) return fail(err, n, "phone_hotspot must be a connection uuid, or empty");
        strcpy(s->phone_hotspot, u);
    } else if (!strcmp(key, "web_name")) {   /* one DNS label; a typed ".local" is dropped */
        char w[40];
        size_t l = strlen(v);
        if (l > 6 && !strcasecmp(v + l - 6, ".local")) l -= 6;
        if (l > 32 || (l && (v[0] == '-' || v[l - 1] == '-')))
            return fail(err, n, "web_name must be 1-32 letters, digits or - (not first or last), or empty");
        for (size_t i = 0; i < l; i++) {
            w[i] = (char)tolower((unsigned char)v[i]);
            if (!strchr("abcdefghijklmnopqrstuvwxyz0123456789-", w[i]))
                return fail(err, n, "web_name must be 1-32 letters, digits or - (not first or last), or empty");
        }
        w[l] = 0;
        if (!strcmp(w, "localhost")) return fail(err, n, "web_name cannot be localhost");
        strcpy(s->web_name, w);
    } else
        return fail(err, n, "unknown key");
    return 0;
}

/* saw (or NULL): bit 0 a bt_autojoin line, bit 1 a bt_pref line */
static int parse_text(const char *text, jb_settings_t *s, char *err, size_t n, int *saw)
{
    jb_settings_t t = *s;
    int saw_order = 0, saw_uplink = 0, saw_autojoin = 0, saw_pref = 0;
    for (int line = 1; *text; line++) {
        char buf[1024], why[96];   /* wifi_order: 16 uuids, about 600 bytes */
        size_t len = strcspn(text, "\n");
        const char *next = text + len + (text[len] == '\n');
        if (len && text[len - 1] == '\r') len--;
        if (len >= sizeof buf) { if (err && n) snprintf(err, n, "line %d: too long", line); return -1; }
        memcpy(buf, text, len); buf[len] = 0;
        text = next;
        char *k = buf;
        while (*k == ' ' || *k == '\t') k++;
        if (!*k || *k == '#') continue;
        char *eq = strchr(k, '=');
        if (!eq) { if (err && n) snprintf(err, n, "line %d: expected key=value", line); return -1; }
        for (char *q = eq; q > k && (q[-1] == ' ' || q[-1] == '\t'); q--) q[-1] = 0;
        *eq = 0;   /* value stays verbatim (jb_settings_set validates it) */
        saw_order |= !strcmp(k, "uplink_order"); saw_uplink |= !strcmp(k, "uplink");
        saw_autojoin |= !strcmp(k, "bt_autojoin"); saw_pref |= !strcmp(k, "bt_pref");
        if (jb_settings_set(&t, k, eq + 1, why, sizeof why)) {
            if (err && n) snprintf(err, n, "line %d: %s", line, why);
            return -1;
        }
    }
    if (saw_uplink && !saw_order)   /* an old file: the order follows the old uplink choice */
        strcpy(t.uplink_order, t.uplink == JB_UPLINK_WIRED ? "ethernet" : t.uplink == JB_UPLINK_WIFI ? "wifi" : JB_UPLINK_IDS);
    if (saw) *saw = saw_autojoin | saw_pref << 1;
    *s = t;
    return 0;
}

/* a blob or one line: keys it lacks keep their value in s */
int jb_settings_parse(const char *text, jb_settings_t *s, char *err, size_t n)
{
    return parse_text(text, s, err, n, NULL);
}

/* a whole jumpbox.conf: an old file's missing keys follow the old ones */
int jb_settings_load(const char *text, jb_settings_t *s, char *err, size_t n)
{
    int saw;
    jb_settings_t t = *s;
    if (parse_text(text, &t, err, n, &saw)) return -1;
    if (!(saw & 1)) t.bt_autojoin = t.autofind;   /* the rejoin followed auto-find */
    if (!(saw & 2) && t.phone_bt[0]) snprintf(t.bt_pref, sizeof t.bt_pref, "%s:1", t.phone_bt);   /* and the one phone */
    *s = t;
    return 0;
}

int jb_settings_format(const jb_settings_t *s, char *buf, size_t n)
{
    static const char *const up[] = { "auto", "wired", "wifi" };
    int r = snprintf(buf, n,
        "ssid=%s\npsk=%s\nsubnet=%s\ninternet_passthrough=%d\nscreen_timeout=%d\nidle_off_min=%d\n"
        "start_on_boot=%d\ntailscale=%d\nuplink=%s\ncpu_governor=%s\nwlan_powersave=%d\nvia_wait=%d\n"
        "uplink_order=%s\nautofind=%d\nautofind_every=%d\nautofind_preempt=%d\nphone_bt=%s\nphone_hotspot=%s\n"
        "setup_done=%d\ntabs=%s\nwifi_radio=%d\nbt_radio=%d\nwifi_order=%s\nwifi_autojoin=%d\nbt_pref=%s\nbt_autojoin=%d\nweb_name=%s\n",
        s->ssid, s->psk, s->subnet, s->internet_passthrough, s->screen_timeout, s->idle_off_min,
        s->start_on_boot, s->tailscale, up[s->uplink], s->cpu_governor, s->wlan_powersave, s->via_wait,
        s->uplink_order, s->autofind, s->autofind_every, s->autofind_preempt, s->phone_bt, s->phone_hotspot,
        s->setup_done, s->tabs, s->wifi_radio, s->bt_radio, s->wifi_order, s->wifi_autojoin, s->bt_pref, s->bt_autojoin, s->web_name);
    return r < 0 || (size_t)r >= n ? -1 : r;
}

int jb_profile_clash(const lan_config_t *cfg, const int *active, int n_active, int idx,
                     const char *hotspot, char *msg, size_t n)
{
    const lan_profile_t *p;
    char c[32];
    if (idx < 0 || idx >= cfg->n) goto bad;
    p = &cfg->p[idx];
    if (p->dhcp) return 0;
    snprintf(c, sizeof c, "%s/%d", p->addr, p->prefix);
    int h = subnet_overlaps(c, hotspot);
    if (h < 0) goto bad;
    if (h == 1) {
        snprintf(msg, n, "%s overlaps the hotspot", hotspot);
        return 1;
    }
    for (int i = 0; i < n_active; i++) {
        const lan_profile_t *q;
        char d[32], vlan[8] = "native";
        uint32_t a; int pp, o;
        if (active[i] < 0 || active[i] >= cfg->n) goto bad;
        q = &cfg->p[active[i]];
        if (active[i] == idx || q->dhcp) continue;
        snprintf(d, sizeof d, "%s/%d", q->addr, q->prefix);
        o = subnet_overlaps(c, d);
        if (o < 0 || parse_cidr(d, &a, &pp)) goto bad;
        if (o == 0) continue;
        a &= mask_of(pp);
        if (q->vlan) snprintf(vlan, sizeof vlan, "%d", q->vlan);
        snprintf(msg, n, "%u.%u.%u.%u/%d already on VLAN %s", a >> 24, a >> 16 & 255, a >> 8 & 255, a & 255, pp, vlan);
        return 1;
    }
    return 0;
bad:
    snprintf(msg, n, "bad profile data");
    return 1;
}
