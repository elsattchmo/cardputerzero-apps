/* jumpboxd core: desired state (ap, routing, profiles) reconciled one netctl batch at a time,
 * the periodic checks (station channel, wired link, uplink/internet, clients, gateway pings) and the ctl socket. */
#ifndef JB_JBD_H
#define JB_JBD_H

#include <stddef.h>

typedef struct jbd jbd_t;

/* Replays the journal (<var>/state), loads <etc>/jumpbox.conf, <etc>/profiles.conf and <var>/last, then
 * restores the last state (or turns on with start_on_boot). NULL if the journal lock is held or a dir is bad. */
jbd_t *jbd_open(const char *etc_dir, const char *var_dir, const char *run_dir, int dry_run);
void jbd_tick(jbd_t *, double now);                                 /* drives netctl, idle timer, pings */
int  jbd_command(jbd_t *, const char *line, char *reply, size_t n); /* same handler the socket uses; 0 OK, -1 ERR */
void jbd_close(jbd_t *);   /* blocking undo of everything journaled; last state saved as off (keeps the profiles) */

/* ctl socket: listen on path (mode 0660, group jumpbox if that group exists), at most 4 clients */
int  jbd_listen(jbd_t *, const char *path);
void jbd_serve(jbd_t *, int timeout_ms);   /* one poll round: accept, read lines, one reply line each */

/* hotspot clients: the stations in `iw dev ap0 station dump` output (lines starting "Station "), returned as the
 * count. out gets "mac@ip,..." (whole entries that fit, "" if none): the IP from a complete /proc/net/arp entry on
 * ap0, else from the dnsmasq leases text, else "-". Any text may be NULL. */
int jbd_clients_list(const char *dump, const char *arp, const char *leases, char *out, size_t n);

/* The outside world, so everything runs in tests without a network. */
typedef struct {
    int (*wired_link)(const char *dev);        /* 1 present with carrier */
    int (*station_channel)(const char *wlan);  /* 0 not connected */
    int (*internet)(const char *dev);          /* 1 TCP 1.1.1.1:443 connects bound to dev, 0 not,
                                                  -1 still connecting: asked again next tick (never blocks).
                                                  NULL: cancel every probe (close its socket), returns 0 */
    int (*clients)(char *list, size_t n);      /* stations associated to ap0; list as jbd_clients_list */
    int (*gw_reply)(int slot, const char *gw, const char *dev);   /* 1 reply since the last call; sends the next.
                                                                     gw "" = DHCP: the lease's gateway */
    int (*have_tailscale)(void);               /* /usr/bin/tailscale exists */
    /* reach: start the ping (trace 0) or trace (1) child bound to dev. Its pid, with its output on *fd (non-blocking,
     * EOF when done; exit 0 = ran, else failed). -1 if it could not start. NULL: no reach (the screen app's demo) */
    int (*reach)(int trace, const char *ip, const char *dev, int *fd);
    /* the Wi-Fi / Tailscale / Ports commands (nmcli, tailscale, amixer, the I2C scan): links.h's lk_run_t.
     * NULL: real children (none in a dry run) */
    int (*run)(char *const argv[], char *out, size_t n);
} jbd_env_t;

/* used by the next jbd_open; NULL = real. Tests and the screen app's --demo only (jumpboxd never calls it). */
void jbd_test_env(const jbd_env_t *e);
#ifdef JB_TESTS
const char *jbd_dry_log(const jbd_t *);  /* the dry netctl's command log */
int  jbd_test_real_internet(const char *dev);                         /* the real probe (NULL cancels) */
void jbd_test_internet_target(const char *ip, int port, double limit); /* instead of 1.1.1.1:443, 2 s */
void jbd_test_ip_forward_path(const char *path);   /* instead of /proc/sys/net/ipv4/ip_forward */
void jbd_test_ipv4_conf_dir(const char *dir);      /* instead of /proc/sys/net/ipv4/conf */
void jbd_test_udc_dir(const char *dir);            /* instead of /sys/class/udc (status usb=) */
void jbd_test_net_dir(const char *dir);            /* instead of /sys/class/net (the phone-bt tether's bnep*) */
void jbd_test_rfkill_dir(const char *dir);         /* instead of /sys/class/rfkill (a dry run without it never
                                                      writes it) */
void jbd_test_cpufreq_dir(const char *dir);        /* instead of /sys/devices/system/cpu/cpufreq (a dry run without
                                                      it never writes the governor) */
int  jbd_test_governor_writes(void);               /* write() calls on scaling_governor files so far */
int  jbd_test_real_reach(int trace, const char *ip, const char *dev, int *fd);   /* the real runner */
void jbd_test_peer_uid(jbd_t *, int uid);
struct lk *jbd_test_lk(jbd_t *);                  /* its links (lk_test_finish) */
void jbd_test_ssh(int n);                          /* n SSH sessions (-1: the real count, none in a dry run) */
void jbd_test_try_expire(jbd_t *);                 /* an opted-in try: its deadline now */         /* the uid jbd_command runs as (a socket client: SO_PEERCRED) */
#endif

#endif
