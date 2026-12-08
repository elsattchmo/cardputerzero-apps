/* The add-on loader (plugin.h). */
#define _DEFAULT_SOURCE
#include "plugin.h"

#include <dirent.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int loaded;

int plugins_count(void) { return loaded; }

const char *plugins_dir(void)
{
    const char *d = getenv("JB_PLUGIN_DIR");
    return d && d[0] ? d : JB_PLUGIN_DIR;
}

static int is_so(const struct dirent *d)
{
    size_t l = strlen(d->d_name);
    return l > 3 && !strcmp(d->d_name + l - 3, ".so");
}

int plugins_load(const char *dir, const jb_host_t *host)
{
    struct dirent **e;
    int n, ok = 0;
    if (!dir) dir = plugins_dir();
    if ((n = scandir(dir, &e, is_so, alphasort)) < 0) return 0;   /* no directory: no add-ons */
    for (int i = 0; i < n; i++) {
        char path[512];
        snprintf(path, sizeof path, "%s/%s", dir, e[i]->d_name);
        free(e[i]);
        /* now: an import this host lacks fails here, skipped, never later mid-call */
        void *h = dlopen(path, RTLD_NOW | RTLD_LOCAL);
        jb_plugin_init_t init = h ? (jb_plugin_init_t)dlsym(h, "jb_plugin_init") : NULL;
        if (!h) {
            fprintf(stderr, "jumpbox: add-on %s skipped: %s\n", path, dlerror());
        } else if (!init) {
            fprintf(stderr, "jumpbox: add-on %s skipped: no jb_plugin_init\n", path);
            dlclose(h);
        } else if (init(host)) {   /* kept open: it may have registered something before it declined */
            fprintf(stderr, "jumpbox: add-on %s skipped: it declined (host ABI %d, version %s)\n", path, host->abi, host->version);
        } else {
            ok++;
        }
    }
    free(e);
    loaded += ok;
    return ok;
}
