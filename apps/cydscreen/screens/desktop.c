/* The apps the CYD's launcher lists, from the stock launcher's .desktop files. */
#define _DEFAULT_SOURCE
#include "desktop.h"

#include <ctype.h>
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

/* Exec without its field codes (%f %F %u %U ...; %% is a %), spaces squeezed: 0, or -1 if it doesn't fit */
static int strip_codes(const char *s, size_t len, char *out, size_t n) {
    size_t o = 0;
    for (size_t i = 0; i < len; i++) {
        char c = s[i];
        if (c == '%' && i + 1 < len && s[i + 1] != '%') {
            i++;
            continue;
        }
        if (c == '%')
            i++;
        if (c == ' ' && (o == 0 || out[o - 1] == ' '))
            continue;
        if (o + 1 >= n)
            return -1;
        out[o++] = c;
    }
    while (o && out[o - 1] == ' ')
        o--;
    out[o] = 0;
    return 0;
}

int desktop_parse(const char *text, const char *id, struct app_entry *e) {
    int in_entry = 0, skip = 0, have_exec = 0;
    memset(e, 0, sizeof *e);
    if (strlen(id) >= sizeof e->id)
        return -1;
    snprintf(e->id, sizeof e->id, "%s", id);
    for (const char *p = text; *p;) {
        size_t len = strcspn(p, "\n");
        const char *next = p + len + (p[len] == '\n');
        while (len && (p[len - 1] == '\r' || p[len - 1] == ' '))
            len--;
        if (*p == '[')
            in_entry = len == 15 && !strncmp(p, "[Desktop Entry]", 15);
        else if (in_entry) {
            const char *eq = memchr(p, '=', len);
            if (eq) {
                size_t kl = (size_t)(eq - p), vl = len - kl - 1;
                const char *v = eq + 1;
                while (kl && p[kl - 1] == ' ')
                    kl--;
                while (vl && *v == ' ')
                    v++, vl--;
#define IS(k) (kl == strlen(k) && !strncmp(p, k, kl))
#define VAL(s) (vl == strlen(s) && !strncmp(v, s, vl))
                if (IS("Name"))
                    snprintf(e->name, sizeof e->name, "%.*s", (int)vl, v);
                else if (IS("Exec"))
                    have_exec = !strip_codes(v, vl, e->exec, sizeof e->exec) && e->exec[0];
                else if (IS("Type"))
                    skip |= !VAL("Application");
                else if (IS("Terminal") || IS("NoDisplay") || IS("Hidden"))
                    skip |= VAL("true");
#undef IS
#undef VAL
            }
        }
        p = next;
    }
    if (skip || !have_exec)
        return -1;
    if (!e->name[0])
        snprintf(e->name, sizeof e->name, "%s", id);
    return 0;
}

int desktop_argv(char *exec, char **argv, int max) {
    int n = 0;
    char *r = exec, *w = exec;
    /* shortcut: double quotes only, no backslash escapes inside them, upgrade if a .desktop file needs them */
    while (*r) {
        while (*r == ' ')
            r++;
        if (!*r)
            break;
        if (n + 1 >= max)
            return -1;
        argv[n++] = w;
        int q = 0;
        for (; *r && (q || *r != ' '); r++)
            if (*r == '"')
                q = !q;
            else
                *w++ = *r;
        if (*r)
            r++;
        *w++ = 0;
    }
    argv[n] = NULL;
    return n;
}

static int by_name(const void *a, const void *b) {
    return strcasecmp(((const struct app_entry *)a)->name, ((const struct app_entry *)b)->name);
}

/* the program of an Exec exists and is executable */
static int exec_ok(const char *exec, const char *root) {
    char cp[256], *argv[64], path[1024]; /* room for its arguments too: desktop_argv refuses a list that won't fit */
    snprintf(cp, sizeof cp, "%s", exec);
    if (desktop_argv(cp, argv, 64) < 1)
        return 0;
    struct stat st;
    if (strchr(argv[0], '/')) {
        snprintf(path, sizeof path, argv[0][0] == '/' ? "%s%s" : "%s/%s", argv[0][0] == '/' ? "" : root, argv[0]);
        return !stat(path, &st) && S_ISREG(st.st_mode) && !access(path, X_OK);
    }
    const char *p = getenv("PATH");
    for (p = p ? p : "/usr/bin:/bin"; *p;) {
        size_t l = strcspn(p, ":");
        snprintf(path, sizeof path, "%.*s/%s", (int)l, p, argv[0]);
        if (!stat(path, &st) && S_ISREG(st.st_mode) && !access(path, X_OK))
            return 1;
        p += l + (p[l] == ':');
    }
    return 0;
}

int desktop_load_all(const char *dir, const char *extra, const char *root, struct app_entry *out, int max) {
    int n = desktop_load(dir, out, max);
    if (n < 0)
        n = 0;
    struct app_entry x[32];
    int m = desktop_load(extra, x, 32);
    for (int i = 0; i < m && n < max; i++) {
        int dup = 0;
        for (int j = 0; j < n; j++)
            dup |= !strcmp(out[j].id, x[i].id);
        if (!dup && exec_ok(x[i].exec, root))
            out[n++] = x[i];
    }
    qsort(out, (size_t)n, sizeof *out, by_name);
    return n;
}

int desktop_load(const char *dir, struct app_entry *out, int max) {
    DIR *d = opendir(dir);
    if (!d)
        return -1;
    struct dirent *de;
    int n = 0;
    while (n < max && (de = readdir(d))) {
        size_t l = strlen(de->d_name);
        if (l <= 8 || strcmp(de->d_name + l - 8, ".desktop"))
            continue;
        char path[512], text[8192], id[256];
        snprintf(path, sizeof path, "%s/%s", dir, de->d_name);
        snprintf(id, sizeof id, "%.*s", (int)(l - 8), de->d_name);
        FILE *f = fopen(path, "r");
        if (!f)
            continue;
        size_t got = fread(text, 1, sizeof text - 1, f); /* shortcut: first 8 KB of a file, fine for launcher entries */
        fclose(f);
        text[got] = 0;
        if (!desktop_parse(text, id, &out[n]))
            n++;
    }
    closedir(d);
    qsort(out, (size_t)n, sizeof *out, by_name);
    return n;
}
