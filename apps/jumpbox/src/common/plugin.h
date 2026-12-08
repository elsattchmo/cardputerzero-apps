/* Add-ons: a private module installed beside JumpBox (its own package) is a shared object in JB_PLUGIN_DIR. The
 * screen app and jumpboxd load every one at start: dlopen (immediate binding), then jb_plugin_init(host). An add-on
 * registers what the host offers (a firewall switch everywhere; tabs and Status links in the screen app only) and
 * calls the host's own functions (fw_peer_*, gfx_text, ...), which the executables export. One that uses the screen's
 * functions (gfx_*) goes in JB_PLUGIN_DIR/screen, which only the screen app loads: jumpboxd never opens it.
 *
 * It uses the host's internals (those functions, key_t_, lv_t, fw_rule_t...), so jb_plugin_init checks first, before
 * it registers anything, that host->abi is JB_PLUGIN_ABI and host->version is the APP_VERSION it was built with, and
 * declines (non-zero) otherwise: an add-on left over from another jumpbox is skipped, never run. Nothing here names an
 * add-on. */
#ifndef JB_PLUGIN_H
#define JB_PLUGIN_H

#include "../daemon/fwswitch.h"
#include "platform/plat.h"

#define JB_PLUGIN_ABI 1
#define JB_PLUGIN_DIR "/usr/lib/jumpbox/plugins"   /* env JB_PLUGIN_DIR overrides it (tests) */
#define JB_PLUGIN_EXPORT __attribute__((visibility("default")))

/* one Status link or I/O icon as the screen shows it: its state (LS_*, ports.h), signal (Wi-Fi arcs), a count beside
 * the icon (-1 none), the Status detail line */
typedef struct {
    int st, level, count;
    char detail[64];
} lv_t;

typedef struct jb_tab {   /* an extra main tab, after the built-in ones; its number key follows theirs (8, 9) */
    const char *title;
    int private_tag;                                  /* the title gets the Private chip */
    void (*init)(void *ctx, int demo);                /* optional: at app start (and each app_init) */
    void (*tick)(void *ctx, double now, int shown);   /* optional: every frame; shown: it is the current tab */
    void (*draw)(void *ctx, int x, int y, int w, int h);   /* the body box between the header and the footer */
    int (*key)(void *ctx, const key_t_ *k);           /* after the app's overlays, arrows mapped: 1 = handled */
    int (*grab)(void *ctx, const key_t_ *k);          /* optional: offered every raw key first (a text entry): 1 = taken */
    const char *(*footer)(void *ctx);                 /* optional: the footer hint; NULL the default */
    void *ctx;
} jb_tab_t;

typedef struct jb_link {   /* a Status link (and its header icon), after the built-in links */
    const char *name, *label;              /* "mesh" (ui_icon_state), "Mesh" (the Status row) */
    const char *const *bmp;                /* 12 rows of 12: '#' lit, '.' off */
    void (*state)(void *ctx, lv_t *v);     /* v->st LS_ABSENT: not shown */
    int tab;                               /* the tab Enter opens (tab_register's number) */
    void *ctx;
} jb_link_t;

typedef struct jb_host {   /* what JumpBox gives an add-on */
    int abi;                              /* JB_PLUGIN_ABI of the host: an add-on built for another declines */
    const char *version;                  /* APP_VERSION of the host (plain, never " private") */
    int (*fw_switch_register)(const fw_switch_t *);   /* 0, -1 (fwswitch.h) */
    int (*tab_register)(const jb_tab_t *);            /* the tab's number, -1; screen app only, NULL in jumpboxd */
    int (*link_register)(const jb_link_t *);          /* 0, -1; screen app only */
} jb_host_t;

/* each add-on exports: JB_PLUGIN_EXPORT int jb_plugin_init(const jb_host_t *host);  0 = loaded */
typedef int (*jb_plugin_init_t)(const jb_host_t *host);

/* dlopen every *.so in dir (NULL: plugins_dir()), in name order; one that won't load (an import the host lacks),
 * lacks jb_plugin_init or declines is skipped with a line on stderr. The count loaded; a missing dir is 0 */
int plugins_load(const char *dir, const jb_host_t *host);
const char *plugins_dir(void);   /* $JB_PLUGIN_DIR, else JB_PLUGIN_DIR */
int plugins_count(void);   /* loaded so far; > 0: the version shows "<v> private" */

#endif
