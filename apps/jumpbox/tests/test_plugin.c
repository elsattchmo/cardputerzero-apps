/* Add-ons: the loader takes every *.so in JB_PLUGIN_DIR that has jb_plugin_init and accepts the host's ABI; anything
 * else is skipped with a log line. The demo add-on (fixtures/plugin_demo.c) adds a switch and a tab. */
#define _GNU_SOURCE
#include "../src/screen/app.h"
#include "../src/common/plugin.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

static char root[64];

/* a fresh <root>/<name> holding file src as <as> (src NULL: nothing); JB_PLUGIN_DIR points at it */
static void plugin_dir(const char *name, const char *src, const char *as)
{
    char dir[128], cmd[512];
    snprintf(dir, sizeof dir, "%s/%s", root, name);
    mkdir(dir, 0755);
    if (src) {
        snprintf(cmd, sizeof cmd, "cp '%s' '%s/%s'", src, dir, as);
        if (system(cmd)) { printf("cannot copy %s\n", src); exit(1); }
    }
    setenv("JB_PLUGIN_DIR", dir, 1);
}

int main(void)
{
    snprintf(root, sizeof root, "/tmp/jb-plugin-XXXXXX");
    if (!mkdtemp(root)) { perror("mkdtemp"); return 1; }
    int tabs = app_ntabs(), sws = fw_n_switches;

    setenv("JB_PLUGIN_DIR", "/nonexistent/jb-plugins", 1);   /* missing */
    CHECK(app_plugins_load() == 0 && plugins_count() == 0);
    plugin_dir("empty", NULL, NULL);
    CHECK(app_plugins_load() == 0 && plugins_count() == 0);
    plugin_dir("abi", DEMO_ABI_SO, "demo.so");               /* built for another ABI: it declines */
    CHECK(app_plugins_load() == 0 && plugins_count() == 0);
    plugin_dir("version", DEMO_VER_SO, "demo.so");           /* built for another jumpbox version: it declines */
    CHECK(app_plugins_load() == 0 && plugins_count() == 0);
    plugin_dir("noinit", DEMO_NOINIT_SO, "demo.so");         /* a .so without jb_plugin_init */
    CHECK(app_plugins_load() == 0 && plugins_count() == 0);
    plugin_dir("junk", NULL, NULL);
    char junk[160];
    snprintf(junk, sizeof junk, "%s/junk.so", getenv("JB_PLUGIN_DIR"));
    FILE *f = fopen(junk, "w");
    if (f) { fputs("not an ELF file\n", f); fclose(f); }
    CHECK(app_plugins_load() == 0 && plugins_count() == 0);
    CHECK(app_ntabs() == tabs && fw_n_switches == sws);       /* nothing half-registered */

    plugin_dir("good", DEMO_SO, "demo.so");
    snprintf(junk, sizeof junk, "%s/README", getenv("JB_PLUGIN_DIR"));   /* not a .so: not looked at */
    if ((f = fopen(junk, "w"))) { fputs("hi\n", f); fclose(f); }
    CHECK(app_plugins_load() == 1 && plugins_count() == 1);
    CHECK(app_ntabs() == tabs + 1 && !strcmp(app_tab_name(app_ntabs() - 1), "DEMO"));
    CHECK(fw_switch_find("demo") >= 0);
    fw_policy_default(&fw_policy);
    fw_nft_t nft;
    fw_log_t log;
    memset(&nft, 0, sizeof nft);
    memset(&log, 0, sizeof log);
    fw_state_t s = { 1, 0, 0, 0, 0, 0, 0 };
    static char out[16384];
    CHECK(fw_status_format(&s, &nft, &log, 0, out, sizeof out) > 0 && strstr(out, " demo=1") != NULL);

    char cmd[128];
    snprintf(cmd, sizeof cmd, "rm -rf %s", root);
    if (system(cmd)) return 1;
    if (failures) { printf("%d failure(s)\n", failures); return 1; }
    puts("plugin tests passed");
    return 0;
}
