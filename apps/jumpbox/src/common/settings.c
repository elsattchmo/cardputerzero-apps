#include "settings.h"

#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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
        /* it becomes one netctl argv word: netctl's charset, no leading '-' */
        size_t l = strlen(v);
        if (l < 8 || l > 63 || v[0] == '-' ||
            strspn(v, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._/:=-") != l)
            return fail(err, n, "psk must be 8-63 characters from A-Z a-z 0-9 . _ / : = -");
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
    } else
        return fail(err, n, "unknown key");
    return 0;
}

int jb_settings_parse(const char *text, jb_settings_t *s, char *err, size_t n)
{
    jb_settings_t t = *s;
    for (int line = 1; *text; line++) {
        char buf[256], why[96];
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
        if (jb_settings_set(&t, k, eq + 1, why, sizeof why)) {
            if (err && n) snprintf(err, n, "line %d: %s", line, why);
            return -1;
        }
    }
    *s = t;
    return 0;
}

int jb_settings_format(const jb_settings_t *s, char *buf, size_t n)
{
    static const char *const up[] = { "auto", "wired", "wifi" };
    int r = snprintf(buf, n,
        "ssid=%s\npsk=%s\nsubnet=%s\ninternet_passthrough=%d\nscreen_timeout=%d\nidle_off_min=%d\n"
        "start_on_boot=%d\ntailscale=%d\nuplink=%s\ncpu_governor=%s\nwlan_powersave=%d\nvia_wait=%d\n",
        s->ssid, s->psk, s->subnet, s->internet_passthrough, s->screen_timeout, s->idle_off_min,
        s->start_on_boot, s->tailscale, up[s->uplink], s->cpu_governor, s->wlan_powersave, s->via_wait);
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
