#include "state.h"

#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static int name_ok(const char *s)
{
    size_t l = strlen(s);
    if (l < 1 || l >= 24) return 0;
    for (; *s; s++)
        if (!((*s >= 'a' && *s <= 'z') || (*s >= 'A' && *s <= 'Z') || (*s >= '0' && *s <= '9') || *s == '_' || *s == '-'))
            return 0;
    return 1;
}

static int parse_active(char *v, jb_last_t *l)
{
    while (*v) {
        size_t len = strcspn(v, ",");
        char save = v[len];
        v[len] = 0;
        if (!name_ok(v) || l->n_active >= LAN_MAX_PROFILES) return -1;
        strcpy(l->active[l->n_active++], v);
        v += len + (save == ',');
        if (save == ',' && !*v) return -1;   /* trailing comma */
    }
    return 0;
}

int jb_last_load(const char *path, jb_last_t *l)
{
    char buf[1536];
    memset(l, 0, sizeof *l);
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return 0;   /* missing (or unreadable): start all off */
    ssize_t r = read(fd, buf, sizeof buf);
    close(fd);
    if (r < 0 || r >= (ssize_t)sizeof buf) goto bad;
    buf[r] = 0;
    for (char *line = buf, *nl; *line; line = nl) {
        nl = line + strcspn(line, "\n");
        if (*nl) *nl++ = 0;
        if (!*line) continue;
        if (!strcmp(line, "ap=0") || !strcmp(line, "ap=1")) l->ap = line[3] - '0';
        else if (!strcmp(line, "routing=0") || !strcmp(line, "routing=1")) l->routing = line[8] - '0';
        else if (!strncmp(line, "active=", 7)) { if (parse_active(line + 7, l)) goto bad; }
        else goto bad;
    }
    return 0;
bad:
    memset(l, 0, sizeof *l);
    return -1;
}

int jb_last_save(const char *path, const jb_last_t *l)
{
    char buf[1536], tmp[512];
    int n = snprintf(buf, sizeof buf, "ap=%d\nrouting=%d\nactive=", !!l->ap, !!l->routing);
    if (l->n_active < 0 || l->n_active > LAN_MAX_PROFILES) return -1;
    for (int i = 0; i < l->n_active; i++) {
        if (!name_ok(l->active[i])) return -1;
        n += snprintf(buf + n, sizeof buf - n, "%s%s", i ? "," : "", l->active[i]);
    }
    n += snprintf(buf + n, sizeof buf - n, "\n");
    if (n >= (int)sizeof buf || snprintf(tmp, sizeof tmp, "%s.tmp", path) >= (int)sizeof tmp) return -1;
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return -1;
    int ok = write(fd, buf, n) == n && fsync(fd) == 0;
    ok = close(fd) == 0 && ok && rename(tmp, path) == 0;
    if (!ok) unlink(tmp);
    return ok ? 0 : -1;
}
