#include "config.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define DNS_CHARS "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-"

/* Appends "line N: <msg>\n" to c->errors; silently truncates when full. */
static void err(lan_config_t *c, int line, const char *msg, const char *arg)
{
    size_t len = strlen(c->errors);
    char m[128];
    snprintf(m, sizeof m, msg, arg);
    snprintf(c->errors + len, sizeof c->errors - len, "line %d: %s\n", line, m);
}

static int parse_ip(const char *s, struct in_addr *a)
{
    return strlen(s) < 16 && inet_pton(AF_INET, s, a) == 1;
}

static int is_int(const char *s, long lo, long hi, int *out)
{
    char *e;
    long v;
    if (!*s) return 0;
    v = strtol(s, &e, 10);
    if (*e || v < lo || v > hi) return 0;
    *out = (int)v;
    return 1;
}

/* Parses one profile line's tokens. Returns 0 on success, else sets *why (a printf format) and *arg. */
static int parse_profile(char **t, int nt, lan_profile_t *p, const char **why, const char **arg)
{
    struct in_addr a, gw;
    int i = 3;

    memset(p, 0, sizeof *p);
    *arg = t[0];
    if (strlen(t[0]) >= sizeof p->name) { *why = "name too long '%s'"; return 1; }
    for (const char *c = t[0]; *c; c++)
        if (!isalnum((unsigned char)*c) && *c != '_' && *c != '-') { *why = "bad name '%s'"; return 1; }
    snprintf(p->name, sizeof p->name, "%s", t[0]);

    *arg = t[1];
    if (strcmp(t[1], "native") && !is_int(t[1], 1, 4094, &p->vlan)) { *why = "bad vlan '%s'"; return 1; }

    *arg = t[2];
    if (!strcmp(t[2], "dhcp")) p->dhcp = 1;
    else {
        char buf[32], *slash;
        uint32_t mask;
        if (strlen(t[2]) >= sizeof buf) { *why = "bad address '%s'"; return 1; }
        strcpy(buf, t[2]);
        slash = strchr(buf, '/');
        if (!slash) { *why = "bad address '%s'"; return 1; }
        *slash = 0;
        if (!parse_ip(buf, &a) || !is_int(slash + 1, 1, 32, &p->prefix)) { *why = "bad address '%s'"; return 1; }
        snprintf(p->addr, sizeof p->addr, "%.15s", buf);
        *arg = "";
        if (nt < 4 || !strncmp(t[3], "dns=", 4)) { *why = "missing gateway%s"; return 1; }
        *arg = t[3];
        if (!parse_ip(t[3], &gw)) { *why = "bad gateway '%s'"; return 1; }
        mask = htonl(0xffffffffu << (32 - p->prefix)); /* prefix >= 1, so the shift is defined */
        if ((a.s_addr & mask) != (gw.s_addr & mask)) { *why = "gateway not in subnet%s"; *arg = ""; return 1; }
        snprintf(p->gateway, sizeof p->gateway, "%s", t[3]);
        i = 4;
    }

    for (; i < nt; i++) {
        *arg = t[i];
        if (!strncmp(t[i], "dns=", 4)) {
            if (!parse_ip(t[i] + 4, &a)) { *why = "bad dns '%s'"; return 1; }
            snprintf(p->dns, sizeof p->dns, "%s", t[i] + 4);
        } else {
            if (p->n_extra >= LAN_MAX_EXTRA) { *why = "too many extra addresses%s"; *arg = ""; return 1; }
            if (!parse_ip(t[i], &a)) { *why = "bad extra address '%s'"; return 1; }
            snprintf(p->extra[p->n_extra++], 16, "%s", t[i]);
        }
    }
    return 0;
}

int config_parse(const char *text, lan_config_t *out)
{
    const char *s = text;
    int line = 0, bad = 0;

    memset(out, 0, sizeof *out);
    strcpy(out->dns_name, "example.com");
    strcpy(out->http_url, "http://example.com/");
    strcpy(out->trace_ip, "1.1.1.1");

    while (*s) {
        char buf[256], *t[16], *tok, *save, *hash;
        size_t len = strcspn(s, "\n");
        int nt = 0;

        line++;
        snprintf(buf, sizeof buf, "%.*s", (int)(len < sizeof buf - 1 ? len : sizeof buf - 1), s);
        s += len + (s[len] == '\n');
        if ((hash = strchr(buf, '#'))) *hash = 0;
        for (tok = strtok_r(buf, " \t\r", &save); tok && nt < 16; tok = strtok_r(NULL, " \t\r", &save))
            t[nt++] = tok;
        if (!nt) continue;

        if (!strcmp(t[0], "dns_name") || !strcmp(t[0], "http_url") || !strcmp(t[0], "trace_ip")) {
            struct in_addr a;
            const char *v = nt == 2 ? t[1] : "";
            const char *why = NULL;
            if (nt != 2) why = "expected one value for '%s'";
            else if (t[0][0] == 't') { if (!parse_ip(v, &a)) why = "bad trace_ip '%s'"; }
            else if (t[0][0] == 'd') {
                if (!*v || strlen(v) >= sizeof out->dns_name || strspn(v, DNS_CHARS) != strlen(v))
                    why = "bad dns_name '%s'";
            } else if (strlen(v) >= sizeof out->http_url ||
                       (strncmp(v, "http://", 7) && strncmp(v, "https://", 8)))
                why = "bad http_url '%s'";
            else for (const char *c = v; *c; c++)
                if ((unsigned char)*c < 0x21 || *c == 0x7f) { why = "bad http_url (control character)%s"; v = ""; break; }
            if (why) { err(out, line, why, nt == 2 ? v : t[0]); bad++; }
            else if (t[0][0] == 'd') strcpy(out->dns_name, v);
            else if (t[0][0] == 'h') strcpy(out->http_url, v);
            else strcpy(out->trace_ip, v);
            continue;
        }

        {
            lan_profile_t p;
            const char *why = "", *arg = "";
            if (nt < 3) { err(out, line, "too few fields%s", ""); bad++; }
            else if (parse_profile(t, nt, &p, &why, &arg)) { err(out, line, why, arg); bad++; }
            else if (out->n >= LAN_MAX_PROFILES) { err(out, line, "too many profiles%s", ""); bad++; }
            else out->p[out->n++] = p;
        }
    }
    return bad;
}

int lan_home(char *buf, size_t n)
{
    struct passwd *pw = getpwuid(1000);
    int w = snprintf(buf, n, "%s", pw && pw->pw_dir && *pw->pw_dir ? pw->pw_dir : "/root");
    return w < 0 || (size_t)w >= n ? -1 : 0;
}

static int load_fail(lan_config_t *out, const char *msg)
{
    config_parse("", out);
    snprintf(out->errors, sizeof out->errors, "profiles.conf: %s\n", msg);
    return 1;
}

int config_load_path(const char *path, lan_config_t *out)
{
    char *text;
    FILE *f = fopen(path, "rb");
    long sz;
    int bad;

    if (!f) return errno == ENOENT ? config_parse("", out) : load_fail(out, strerror(errno));
    if (fseek(f, 0, SEEK_END) || (sz = ftell(f)) < 0 || fseek(f, 0, SEEK_SET)) {
        fclose(f);
        return load_fail(out, "cannot read file");
    }
    if (sz > 65536) { fclose(f); return load_fail(out, "file too large"); }
    if (!(text = malloc((size_t)sz + 1))) { fclose(f); return load_fail(out, "out of memory"); }
    text[fread(text, 1, (size_t)sz, f)] = 0;
    fclose(f);
    bad = config_parse(text, out);
    free(text);
    return bad;
}

int config_load(lan_config_t *out)
{
    char path[320], home[256];

    if (lan_home(home, sizeof home) ||
        snprintf(path, sizeof path, "%s/.config/lanprobe/profiles.conf", home) >= (int)sizeof path)
        return load_fail(out, "bad home directory");
    return config_load_path(path, out);
}
