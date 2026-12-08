/* jumpboxd: hotspot + VLAN routing daemon.
 *
 *   jumpboxd [--etc DIR] [--var DIR] [--run DIR] [--dry-run]
 *   jumpboxd --guard-rules      print the firewall guard's nft table with /var/lib/jumpbox/fw-policy (cp0-guard.service loads it at boot)
 *
 * Add-ons in /usr/lib/jumpbox/plugins (plugin.h; never its screen/ subdirectory) load first: their switches are in
 * the policy and the guard.
 *
 * SIGTERM/SIGINT (systemd stop): undo everything, then exit.
 */
#include "jbd.h"
#include "guard.h"
#include "../common/plugin.h"
#include "net/net.h"

#include <signal.h>
#include <stdio.h>
#include <string.h>

static volatile sig_atomic_t stop;
static void on_signal(int sig) { (void)sig; stop = 1; }

int main(int argc, char **argv)
{
    const char *etc = "/etc/jumpbox", *var = "/var/lib/jumpbox", *run = "/run/jumpbox";
    int dry = 0;
    static const jb_host_t host = { JB_PLUGIN_ABI, APP_VERSION, fw_switch_register, NULL, NULL };   /* no screen here */
    plugins_load(NULL, &host);
    if (argc == 2 && !strcmp(argv[1], "--guard-rules")) {
        static char rs[16384];
        fw_load_ts_port("/etc/default/tailscaled");   /* boot: tailscaled may not be up; jumpboxd corrects it */
        fw_load_policy("/var/lib/jumpbox/fw-policy");   /* the switches and custom rules, as jumpboxd keeps them */
        if (fw_guard_ruleset(rs, sizeof rs) < 0) return 1;
        fputs(rs, stdout);
        return fflush(stdout) ? 1 : 0;
    }
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--etc") && i + 1 < argc)
            etc = argv[++i];
        else if (!strcmp(argv[i], "--var") && i + 1 < argc)
            var = argv[++i];
        else if (!strcmp(argv[i], "--run") && i + 1 < argc)
            run = argv[++i];
        else if (!strcmp(argv[i], "--dry-run"))
            dry = 1;
        else {
            fprintf(stderr, "usage: %s [--etc DIR] [--var DIR] [--run DIR] [--dry-run]\n", argv[0]);
            return 2;
        }
    }
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;   /* no SA_RESTART: poll returns at once */
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    jbd_t *j = jbd_open(etc, var, run, dry);
    if (!j) {
        fprintf(stderr, "jumpboxd: cannot start (another instance running, or bad --etc/--var/--run)\n");
        return 1;
    }
    char sock[300];
    snprintf(sock, sizeof sock, "%s/ctl", run);
    if (jbd_listen(j, sock)) {
        fprintf(stderr, "jumpboxd: cannot listen on %s\n", sock);
        jbd_close(j);
        return 1;
    }
    while (!stop) {
        jbd_serve(j, 200);
        jbd_tick(j, net_now());
    }
    jbd_close(j);
    return 0;
}
