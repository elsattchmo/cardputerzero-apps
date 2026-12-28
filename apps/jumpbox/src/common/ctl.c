#include "ctl.h"
#include "ports.h"
#include "settings.h"
#include "../daemon/fwswitch.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <stdio.h>
#include <string.h>

static const char *const keys[] = {"ssid", "psk", "subnet", "internet_passthrough", "screen_timeout",
                                   "idle_off_min", "start_on_boot", "tailscale", "uplink", "cpu_governor",
                                   "wlan_powersave", "via_wait", "uplink_order", "autofind", "autofind_every",
                                   "autofind_preempt", "phone_bt", "phone_hotspot", "setup_done", "tabs", "wifi_radio", "bt_radio",
                                   "wifi_order", "wifi_autojoin", "bt_pref", "bt_autojoin", "web_name", NULL};

const char *const jb_port_names[PORT_COUNT] = {"eth", "usba", "usbc1", "usbc2", "console", "power",
                                               "grove", "cap", "hdmi", "audio", "cam", "sd"};

int jb_port_find(const char *name)
{
    for (int i = 0; i < PORT_COUNT; i++)
        if (!strcmp(name, jb_port_names[i])) return i;
    return -1;
}

int ctl_word(const char **p, char *w, size_t n)
{
    const char *s = *p + strspn(*p, " ");
    size_t l = 0;
    if (*s != '"') {
        l = strcspn(s, " \"");
        if (!l || l >= n || s[l] == '"') return 0;
        memcpy(w, s, l);
        s += l;
    } else {
        for (s++; *s != '"'; s++) {
            if (!*s || (*s == '\\' && !*++s) || l + 1 >= n) return 0;   /* unterminated, or too long */
            w[l++] = *s;
        }
        if (*++s && *s != ' ') return 0;
    }
    w[l] = 0;
    *p = s + strspn(s, " ");
    return 1;
}

int ctl_quote(const char *s, char *out, size_t n)
{
    size_t l = 0, bare = *s && !strpbrk(s, " \"\\");
    if (bare && strlen(s) < n) return (int)strlen(strcpy(out, s));
    if (n) out[l++] = '"';
    for (; *s && l + 3 < n; s++) {
        if (*s == '"' || *s == '\\') out[l++] = '\\';
        out[l++] = *s;
    }
    if (*s || l + 2 > n) {
        if (n) out[0] = 0;
        return -1;
    }
    out[l++] = '"';
    out[l] = 0;
    return (int)l;
}

/* one SSID word: 1-32 bytes */
static int ssid_word(const char **p, char *w, size_t n)
{
    return ctl_word(p, w, n < 33 ? n : 33) && w[0];
}

/* w is one of the comma-separated words of list */
static int in_list(const char *list, const char *w)
{
    size_t l = strlen(w);
    for (const char *p = list; l && (p = strstr(p, w)); p++)
        if ((p == list || p[-1] == ',') && (p[l] == ',' || !p[l])) return 1;
    return 0;
}

static int fail(char *err, size_t n, const char *why) { snprintf(err, n, "%s", why); return -1; }

static int is_key(const char *s)
{
    for (int i = 0; keys[i]; i++)
        if (!strcmp(s, keys[i])) return 1;
    return 0;
}

/* LanProbe profile-name rule: [A-Za-z0-9_-], under 24 bytes */
static int is_name(const char *s)
{
    if (!*s || strlen(s) >= 24) return 0;
    for (; *s; s++)
        if (!isalnum((unsigned char)*s) && *s != '_' && *s != '-') return 0;
    return 1;
}

/* Takes the next space-delimited word of *p into w; *p then points at the rest (leading spaces skipped). */
static int word(const char **p, char *w, size_t n)
{
    const char *s = *p + strspn(*p, " ");
    size_t l = strcspn(s, " ");
    if (!l || l >= n) return 0;
    memcpy(w, s, l);
    w[l] = 0;
    *p = s + l + strspn(s + l, " ");
    return 1;
}

/* 0-999999999, digits only */
static int number(const char *s, int *out)
{
    size_t n = strlen(s);
    if (!n || n > 9 || strspn(s, "0123456789") != n) return 0;
    *out = 0;
    for (; *s; s++) *out = *out * 10 + (*s - '0');
    return 1;
}

static int onoff(const char *s)
{
    return !strcmp(s, "on") ? 1 : !strcmp(s, "off") ? 0 : -1;
}

/* a Tailscale peer: an IPv4 address in 100.64.0.0/10, or a name; never a leading '-' (it goes near an argv) */
static int is_peer(const char *s)
{
    unsigned char b[4];
    size_t l = strlen(s);
    if (inet_pton(AF_INET, s, b) == 1) return b[0] == 100 && (b[1] & 0xc0) == 64;
    return l && l <= 63 && isalnum((unsigned char)s[0]) &&
           strspn(s, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-") == l;
}

/* a hostname label, folded to lowercase: [a-z0-9]([a-z0-9-]{0,61}[a-z0-9])? */
static int is_host(char *s)
{
    size_t l = strlen(s);
    for (char *q = s; *q; q++) *q = (char)tolower((unsigned char)*q);
    return l && l <= 63 && strspn(s, "abcdefghijklmnopqrstuvwxyz0123456789-") == l && s[0] != '-' && s[l - 1] != '-';
}

int ctl_parse(const char *line, ctl_cmd_t *out, char *err, size_t errn)
{
    char buf[CTL_MAX_LINE], v[32], a[64] = "";
    size_t n = strlen(line);

    memset(out, 0, sizeof *out);
    out->verb = CTL_INVALID;

    while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) n--;
    if (n >= CTL_MAX_LINE) return fail(err, errn, "line too long");
    memcpy(buf, line, n);
    buf[n] = 0;
    for (size_t i = 0; i < n; i++)
        if ((unsigned char)buf[i] < 0x20 || buf[i] == 0x7f) return fail(err, errn, "control character");
    while (n && buf[n - 1] == ' ') buf[--n] = 0;

    const char *p = buf;
    if (!word(&p, v, sizeof v)) return fail(err, errn, "empty command");

    if (!strcmp(v, "on") || !strcmp(v, "off") || !strcmp(v, "status") || !strcmp(v, "profiles")) {
        if (*p) return fail(err, errn, "unexpected argument");
        out->verb = !strcmp(v, "on") ? CTL_ON : !strcmp(v, "off") ? CTL_OFF
                  : !strcmp(v, "status") ? CTL_STATUS : CTL_PROFILES;
    } else if (!strcmp(v, "ap") || !strcmp(v, "routing")) {
        if (!word(&p, a, sizeof a) || *p || (out->onoff = onoff(a)) < 0) return fail(err, errn, "expected on|off");
        out->verb = !strcmp(v, "ap") ? CTL_AP : CTL_ROUTING;
    } else if (!strcmp(v, "get") || !strcmp(v, "set")) {
        if (!word(&p, a, sizeof a) || !is_key(a)) return fail(err, errn, "unknown key");
        snprintf(out->arg1, sizeof out->arg1, "%s", a);
        if (!strcmp(v, "get")) {
            if (*p) return fail(err, errn, "unexpected argument");
            out->verb = CTL_GET;
        } else {
            if (!*p) return fail(err, errn, "missing value");
            if (strlen(p) >= sizeof out->arg2) return fail(err, errn, "value too long");
            snprintf(out->arg2, sizeof out->arg2, "%s", p);
            out->verb = CTL_SET;
        }
    } else if (!strcmp(v, "profile")) {
        if (!word(&p, a, sizeof a)) return fail(err, errn, "expected on|off|add|del");
        if (!strcmp(a, "add")) {
            if (!*p) return fail(err, errn, "missing profile line");
            if (strlen(p) >= sizeof out->arg2) return fail(err, errn, "profile line too long");
            snprintf(out->arg2, sizeof out->arg2, "%s", p);
            out->verb = CTL_PROFILE_ADD;
        } else if (!strcmp(a, "on") || !strcmp(a, "off") || !strcmp(a, "del")) {
            char nm[64];
            if (!word(&p, nm, sizeof nm) || *p || !is_name(nm)) return fail(err, errn, "bad profile name");
            snprintf(out->arg1, sizeof out->arg1, "%s", nm);
            out->verb = !strcmp(a, "on") ? CTL_PROFILE_ON : !strcmp(a, "off") ? CTL_PROFILE_OFF : CTL_PROFILE_DEL;
        } else
            return fail(err, errn, "expected on|off|add|del");
    } else if (!strcmp(v, "reach")) {
        if (!word(&p, a, sizeof a)) return fail(err, errn, "expected ping|trace|get");
        if (!strcmp(a, "get")) {
            if (!word(&p, a, sizeof a) || *p || !number(a, &out->num)) return fail(err, errn, "bad reach id");
            out->verb = CTL_REACH_GET;
        } else if (!strcmp(a, "ping") || !strcmp(a, "trace")) {
            struct in_addr x;
            out->onoff = a[0] == 't';
            /* inet_pton: exactly four decimal octets, no leading zeros */
            if (!word(&p, out->arg2, 16) || inet_pton(AF_INET, out->arg2, &x) != 1)
                return fail(err, errn, "expected a dotted IPv4 address");
            /* [[via] <profile>|uplink]; "uplink" (or nothing) leaves arg1 "" */
            char t[64] = "uplink";
            if (*p && (!word(&p, t, sizeof t) || (!strcmp(t, "via") && !word(&p, t, sizeof t)) || *p ||
                       (strcmp(t, "uplink") && !is_name(t))))
                return fail(err, errn, "expected via <profile>|uplink");
            if (strcmp(t, "uplink")) snprintf(out->arg1, sizeof out->arg1, "%s", t);
            out->verb = CTL_REACH;
        } else
            return fail(err, errn, "expected ping|trace|get");
    } else if (!strcmp(v, "export")) {
        if (!word(&p, a, sizeof a) || *p || !number(a, &out->num)) return fail(err, errn, "expected export <offset>");
        out->verb = CTL_EXPORT;
    } else if (!strcmp(v, "import")) {
        if (!word(&p, a, sizeof a)) return fail(err, errn, "expected begin|chunk|commit");
        if (!strcmp(a, "chunk")) {
            size_t l = strlen(p);
            if (!l || l > CTL_IMPORT_CHUNK_B64 || l % 4 ||
                strspn(p, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=") != l)
                return fail(err, errn, "expected base64, at most 400 characters");
            memcpy(out->data, p, l + 1);
            out->verb = CTL_IMPORT_CHUNK;
        } else if (!strcmp(a, "begin") || !strcmp(a, "commit")) {
            if (*p) return fail(err, errn, "unexpected argument");
            out->verb = a[0] == 'b' ? CTL_IMPORT_BEGIN : CTL_IMPORT_COMMIT;
        } else
            return fail(err, errn, "expected begin|chunk|commit");
    } else if (!strcmp(v, "wifi")) {
        if (!*p) { out->verb = CTL_WIFI; return 0; }
        if (!word(&p, a, sizeof a)) return fail(err, errn, "expected scan|connect|add|forget|via|order|auto");
        if (!strcmp(a, "scan") || !strcmp(a, "read")) {
            if (*p) return fail(err, errn, "unexpected argument");
            out->verb = a[0] == 's' ? CTL_WIFI_SCAN : CTL_WIFI_READ;
            return 0;
        }
        if (!strcmp(a, "order")) {
            const char *q = p;
            char w[33];
            int k = 0;
            while (*q && k <= 16 && ssid_word(&q, w, sizeof w)) k++;
            if (*q || !k || k > 16) return fail(err, errn, "expected wifi order <ssid>... (1-16, quote names with spaces)|-");
            snprintf(out->list, sizeof out->list, "%s", p);
            out->verb = CTL_WIFI_ORDER;
            return 0;
        }
        if (!strcmp(a, "auto")) {
            if (!ssid_word(&p, out->arg1, sizeof out->arg1) || !word(&p, a, sizeof a) || *p || (strcmp(a, "0") && strcmp(a, "1")))
                return fail(err, errn, "expected wifi auto <ssid> 0|1");
            out->num = a[0] == '1';
            out->verb = CTL_WIFI_AUTO;
            return 0;
        }
        int verb = !strcmp(a, "connect") ? CTL_WIFI_CONNECT : !strcmp(a, "add") ? CTL_WIFI_ADD
                 : !strcmp(a, "forget") ? CTL_WIFI_FORGET : !strcmp(a, "via") ? CTL_WIFI_VIA : CTL_INVALID;
        if (verb == CTL_INVALID) return fail(err, errn, "expected scan|connect|add|forget|via|order|auto");
        if (!ssid_word(&p, out->arg1, sizeof out->arg1)) return fail(err, errn, "expected an SSID (1-32 bytes)");
        if (verb == CTL_WIFI_VIA) {
            if (!ssid_word(&p, out->arg2, sizeof out->arg2)) return fail(err, errn, "expected via <ssid>|-");
            if (!strcmp(out->arg2, "-")) out->arg2[0] = 0;
        } else if (verb == CTL_WIFI_ADD && *p) {   /* WPA: 8-63 printable characters */
            size_t l;
            if (!ctl_word(&p, out->arg2, 64) || (l = strlen(out->arg2)) < 8 || l > 63)
                return fail(err, errn, "password: 8-63 characters");
        }
        if (*p) return fail(err, errn, "unexpected argument (quote names with spaces)");
        out->verb = (ctl_verb_t)verb;
    } else if (!strcmp(v, "ts")) {
        static const struct { const char *w; ctl_verb_t verb; int arg; } ts[] = {   /* arg: 1 on|off, 2 a peer, 3 a name */
            {"", CTL_TS, 0}, {"up", CTL_TS_UP, 0}, {"down", CTL_TS_DOWN, 0}, {"login", CTL_TS_LOGIN, 0},
            {"logout", CTL_TS_LOGOUT, 0}, {"info", CTL_TS_INFO, 0}, {"exit", CTL_TS_EXIT, 2}, {"ping", CTL_TS_PING, 2},
            {"hostname", CTL_TS_HOSTNAME, 3}, {"offer-exit", CTL_TS_OFFER_EXIT, 1},
            {"accept-routes", CTL_TS_ACCEPT_ROUTES, 1}, {"accept-dns", CTL_TS_ACCEPT_DNS, 1}, {"serve", CTL_TS_SERVE, 1}};
        size_t i = 0, nts = sizeof ts / sizeof *ts;
        if (*p && !word(&p, a, sizeof a)) a[0] = '?';
        while (i < nts && strcmp(a, ts[i].w)) i++;
        if (i == nts)
            return fail(err, errn, "expected ts [up|down|login|logout|info|exit|ping|hostname|offer-exit|"
                                   "accept-routes|accept-dns|serve]");
        if (ts[i].arg == 1) {
            if (!word(&p, a, sizeof a) || *p) return fail(err, errn, "expected on|off");
            out->onoff = !strcmp(a, "1") ? 1 : !strcmp(a, "0") ? 0 : onoff(a);
            if (out->onoff < 0) return fail(err, errn, "expected on|off");
        } else if (ts[i].arg == 2) {
            if (!word(&p, out->arg1, sizeof out->arg1) || *p || !is_peer(out->arg1))
                return fail(err, errn, "expected a peer: a 100.64.0.0/10 address or a name");
            if (ts[i].verb == CTL_TS_EXIT && !strcmp(out->arg1, "off")) out->arg1[0] = 0;
        } else if (ts[i].arg == 3) {
            if (!word(&p, out->arg1, sizeof out->arg1) || *p || !is_host(out->arg1))
                return fail(err, errn, "hostname: a-z 0-9 -, 1-63, no - at the ends");
        } else if (*p)
            return fail(err, errn, "unexpected argument");
        out->verb = ts[i].verb;
    } else if (!strcmp(v, "ports")) {
        if (*p) return fail(err, errn, "unexpected argument");
        out->verb = CTL_PORTS;
    } else if (!strcmp(v, "port")) {
        if (!word(&p, out->arg1, sizeof out->arg1) || *p || jb_port_find(out->arg1) < 0)
            return fail(err, errn, "expected port <name>");
        out->verb = CTL_PORT;
    } else if (!strcmp(v, "grove")) {
        if (!word(&p, a, sizeof a) || *p || strcmp(a, "scan")) return fail(err, errn, "expected grove scan");
        out->verb = CTL_GROVE_SCAN;
    } else if (!strcmp(v, "uplink")) {
        if (!*p) out->verb = CTL_UPLINK;
        else if (!word(&p, a, sizeof a)) return fail(err, errn, "expected uplink [order <list>|try <kind>]");
        else if (!strcmp(a, "order")) {
            if (!*p) return fail(err, errn, "expected uplink order <list>|-");
            if (strlen(p) >= sizeof out->arg2) return fail(err, errn, "list too long");
            snprintf(out->arg2, sizeof out->arg2, "%s", p);
            out->verb = CTL_UPLINK_ORDER;
        } else if (!strcmp(a, "try")) {
            if (!word(&p, out->arg1, sizeof out->arg1) || *p || !in_list(JB_UPLINK_IDS, out->arg1))
                return fail(err, errn, "expected uplink try " JB_UPLINK_IDS);
            out->verb = CTL_UPLINK_TRY;
        } else
            return fail(err, errn, "expected uplink [order <list>|try <kind>]");
    } else if (!strcmp(v, "phone")) {
        if (!word(&p, a, sizeof a)) return fail(err, errn, "expected phone hotspot|bt|forget");
        if (!strcmp(a, "hotspot")) {
            static const char pw[] = "password: 8-63 printable ASCII characters, or \"\" for none";
            if (!ssid_word(&p, out->arg1, sizeof out->arg1)) return fail(err, errn, "expected an SSID (1-32 bytes)");
            if (*p && !ctl_word(&p, out->arg2, 64)) return fail(err, errn, pw);
            size_t l = strlen(out->arg2), i = 0;
            while (i < l && (unsigned char)out->arg2[i] >= 0x20 && (unsigned char)out->arg2[i] < 0x7f) i++;
            if (i < l || (l && (l < 8 || l > 63))) return fail(err, errn, pw);
            out->verb = CTL_PHONE_HS;
        } else if (!strcmp(a, "bt")) {
            int i = 0;   /* aa:bb:cc:dd:ee:ff, lowercased (settings.c's phone_bt check) */
            if (word(&p, out->arg1, sizeof out->arg1) && strlen(out->arg1) == 17)
                for (; i < 17 && (i % 3 == 2 ? out->arg1[i] == ':' : isxdigit((unsigned char)out->arg1[i])); i++)
                    out->arg1[i] = (char)tolower((unsigned char)out->arg1[i]);
            if (i < 17) return fail(err, errn, "expected a MAC like aa:bb:cc:dd:ee:ff");
            out->verb = CTL_PHONE_BT;
        } else if (!strcmp(a, "forget")) {
            if (!word(&p, out->arg1, sizeof out->arg1) || (strcmp(out->arg1, "hotspot") && strcmp(out->arg1, "bt")))
                return fail(err, errn, "expected phone forget hotspot|bt");
            out->verb = CTL_PHONE_FORGET;
        } else
            return fail(err, errn, "expected phone hotspot|bt|forget");
        if (*p) return fail(err, errn, "unexpected argument (quote names with spaces)");
    } else if (!strcmp(v, "bt")) {
        char w[24], l[sizeof out->arg2] = "";
        if (!word(&p, a, sizeof a) || strcmp(a, "pref") || !word(&p, w, sizeof w))
            return fail(err, errn, "expected bt pref <mac:0|1>...|-");
        for (int k = 0; strcmp(w, "-") && k < 9; k++) {   /* a 9th: jb_bt_pref_norm refuses */
            snprintf(l + strlen(l), sizeof l - strlen(l), "%s%s", l[0] ? "," : "", w);
            if (!*p) break;
            if (!word(&p, w, sizeof w)) return fail(err, errn, "expected bt pref <mac:0|1>...|-");
        }
        if (*p || jb_bt_pref_norm(l, out->arg2, sizeof out->arg2))
            return fail(err, errn, "expected bt pref up to 8 entries aa:bb:cc:dd:ee:ff:0|1, or -");
        out->verb = CTL_BT_PREF;
    } else if (!strcmp(v, "radio")) {
        if (!word(&p, out->arg1, sizeof out->arg1) || (strcmp(out->arg1, "wifi") && strcmp(out->arg1, "bt")) ||
            !word(&p, a, sizeof a) || *p || (out->onoff = !strcmp(a, "1") ? 1 : !strcmp(a, "0") ? 0 : onoff(a)) < 0)
            return fail(err, errn, "expected radio wifi|bt on|off");
        out->verb = CTL_RADIO;
    } else if (!strcmp(v, "autojoin")) {
        if (*p) return fail(err, errn, "unexpected argument");
        out->verb = CTL_AUTOJOIN;
    } else if (!strcmp(v, "idle")) {
        if (*p) return fail(err, errn, "unexpected argument");
        out->verb = CTL_IDLE;
    } else if (!strcmp(v, "busy")) {
        if (!word(&p, out->arg1, sizeof out->arg1) || !in_list("shell,screen,files,page", out->arg1) ||
            !word(&p, a, sizeof a) || *p || !number(a, &out->num) || out->num < 1 || out->num > 120)
            return fail(err, errn, "expected busy shell|screen|files|page <secs 1-120>");
        out->verb = CTL_BUSY;
    } else if (!strcmp(v, "linklocal")) {
        if (!word(&p, a, sizeof a) || *p || (strcmp(a, "on") && strcmp(a, "off") && strcmp(a, "status")))
            return fail(err, errn, "expected linklocal on|off|status");
        out->num = a[0] == 's' ? 2 : a[1] == 'n';
        out->verb = CTL_LINKLOCAL;
    } else if (!strcmp(v, "fw")) {
        char subs[400] = "expected status|open|close|allow-ftp-tailscale|confirm|unban|allow|deny|unallow|";
        for (int i = 0; i < fw_n_switches; i++)
            snprintf(subs + strlen(subs), sizeof subs - strlen(subs), "%s|", fw_switches[i]->id);
        strncat(subs, "safe", sizeof subs - strlen(subs) - 1);
        int sw = -1;
        if (!word(&p, a, sizeof a)) return fail(err, errn, subs);
        if (!strcmp(a, "status")) {
            if (*p) return fail(err, errn, "unexpected argument");
            out->verb = CTL_FW_STATUS;
        } else if (!strcmp(a, "open") || !strcmp(a, "close")) {
            int op = a[0] == 'o';
            if (!word(&p, out->arg1, sizeof out->arg1) || (strcmp(out->arg1, "ftp") && strcmp(out->arg1, "usbip")))
                return fail(err, errn, "expected ftp|usbip");
            if (op && out->arg1[0] == 'f' && (!word(&p, a, sizeof a) || !number(a, &out->num) || out->num < 1 ||
                                                out->num > 240))
                return fail(err, errn, "expected fw open ftp <minutes 1-240>");
            if (*p) return fail(err, errn, "unexpected argument");
            out->verb = op ? CTL_FW_OPEN : CTL_FW_CLOSE;
        } else if (!strcmp(a, "allow-ftp-tailscale")) {
            if (!word(&p, a, sizeof a) || *p || (strcmp(a, "0") && strcmp(a, "1"))) return fail(err, errn, "expected 0|1");
            out->onoff = a[0] == '1';
            out->verb = CTL_FW_FTP_TS;
        } else if (!strcmp(a, "confirm")) {
            if (*p) return fail(err, errn, "unexpected argument");
            out->verb = CTL_FW_CONFIRM;
        } else if (!strcmp(a, "unban")) {
            unsigned char b[16];   /* one plain address: no prefix, no %zone (it goes into an nft command) */
            if (!word(&p, out->arg1, 46) || *p ||
                (inet_pton(AF_INET, out->arg1, b) != 1 && inet_pton(AF_INET6, out->arg1, b) != 1))
                return fail(err, errn, "expected fw unban <IPv4|IPv6 address>");
            out->verb = CTL_FW_UNBAN;
        } else if ((sw = fw_switch_find(a)) >= 0 || !strcmp(a, "allow") || !strcmp(a, "deny") || !strcmp(a, "unallow")) {
            char w[10][64];
            int k = 0;
            while (k < 10 && word(&p, w[k], sizeof w[0])) k++;
            if (*p) return fail(err, errn, "unexpected argument");
            if (k && !strcmp(w[k - 1], "try")) { out->try_ = 1; k--; }
            if (k >= 4 && !strcmp(w[k - 4], "via")) {
                snprintf(out->via, sizeof out->via, "%.20s %.8s %.45s", w[k - 3], w[k - 2], w[k - 1]);
                k -= 4;
            }
            for (int i = 0; i < k; i++)   /* the spec: guard.c validates it; here only plain words */
                if (strspn(w[i], "abcdefghijklmnopqrstuvwxyzABCDEF0123456789.:-") != strlen(w[i]))
                    return fail(err, errn, "bad argument");
            if (sw < 0 && !strcmp(a, "unallow")) {
                if (k != 1 || !number(w[0], &out->num) || out->num < 1) return fail(err, errn, "expected fw unallow <id>");
                out->verb = CTL_FW_UNALLOW;
            } else if (sw >= 0) {
                if (k != 1 || (strcmp(w[0], "all") && strcmp(w[0], "off"))) {
                    char e[96];
                    snprintf(e, sizeof e, "expected fw %s all|off", a);
                    return fail(err, errn, e);
                }
                out->onoff = w[0][0] == 'a';
                out->num = sw;
                out->verb = CTL_FW_SWITCH;
            } else {
                if (k < 3 || k > 4) return fail(err, errn, "expected fw allow|deny <zone> <tcp|udp> <port> [<address>]");
                out->arg2[0] = 0;
                for (int i = 0; i < k; i++) {
                    strcat(out->arg2, i ? " " : "");
                    strcat(out->arg2, w[i]);
                }
                out->onoff = a[0] == 'd';
                out->verb = CTL_FW_ALLOW;
            }
        } else if (!strcmp(a, "safe")) {
            if (!word(&p, a, sizeof a) || *p || !number(a, &out->num) || out->num < 1 || out->num > 60)
                return fail(err, errn, "expected fw safe <minutes 1-60>");
            out->verb = CTL_FW_SAFE;
        } else
            return fail(err, errn, subs);
    } else
        return fail(err, errn, "unknown command");
    return 0;
}
