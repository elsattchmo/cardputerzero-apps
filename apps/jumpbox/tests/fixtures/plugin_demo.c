/* The smallest add-on, for test_plugin: a switch "demo" (no rows) and a tab "DEMO". Built four ways: as is,
 * DEMO_OTHER_ABI (declines the host's ABI), DEMO_OTHER_VERSION (built for another jumpbox: declines) and
 * DEMO_NO_INIT (no jb_plugin_init: not an add-on). */
#include "../../src/common/plugin.h"

#include <stddef.h>
#include <string.h>

#ifdef DEMO_OTHER_VERSION
#define BUILT_FOR "0.0.1"
#else
#define BUILT_FOR APP_VERSION
#endif

static const fw_switch_t demo_sw = { .id = "demo", .def_on = 1, .order = 30 };
static void tab_init(void *ctx, int demo) { (void)ctx; (void)demo; }
static void tab_tick(void *ctx, double now, int shown) { (void)ctx; (void)now; (void)shown; }
static void tab_draw(void *ctx, int x, int y, int w, int h) { (void)ctx; (void)x; (void)y; (void)w; (void)h; }
static int tab_key(void *ctx, const key_t_ *k) { (void)ctx; (void)k; return 0; }
static const jb_tab_t demo_tab = { .title = "DEMO", .init = tab_init, .tick = tab_tick, .draw = tab_draw, .key = tab_key };

#ifdef DEMO_NO_INIT
JB_PLUGIN_EXPORT int not_jb_plugin_init(const jb_host_t *host)
#else
JB_PLUGIN_EXPORT int jb_plugin_init(const jb_host_t *host)
#endif
{
#ifdef DEMO_OTHER_ABI
    if (host->abi != JB_PLUGIN_ABI + 1) return -1;
#else
    if (host->abi != JB_PLUGIN_ABI) return -1;
#endif
    if (strcmp(host->version, BUILT_FOR)) return -1;
    if (host->fw_switch_register(&demo_sw)) return -1;
    if (host->tab_register && host->tab_register(&demo_tab) < 0) return -1;
    return 0;
}
