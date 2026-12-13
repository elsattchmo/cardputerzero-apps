/* jumpboxd's view of the links it watches but doesn't own: the Wi-Fi uplink and saved networks (NetworkManager,
 * wlan0), Tailscale, and what is on each physical port (sysfs). Every outside command runs as a child off the main
 * loop with a timeout; the ctl replies come from the cache (ctl.h has the reply formats). */
#ifndef JB_LINKS_H
#define JB_LINKS_H

#include <stddef.h>
#include "../common/ctl.h"
#include "../common/ports.h"

typedef struct lk lk_t;
/* tests: runs argv synchronously, its output (stdout and stderr) in out; the exit code, -1 if it could not run.
 * argv[0] "@i2c" is the Grove I2C scan (argv[1] the bus number). */
typedef int (*lk_run_t)(char *const argv[], char *out, size_t n);
#define LK_RUN_PENDING (-100)   /* a fake runner's "still running": the job stays running until lk_test_finish */
#ifdef JB_TESTS
void lk_test_finish(lk_t *, int which, int code, const char *out);   /* LK_LATER_*'s job ends: code, output */
#endif

/* "via" per saved network lives in <var>/wifi-via. run NULL: real children; dry without run: runs nothing */
lk_t *lk_open(const char *var_dir, lk_run_t run, int dry);
void lk_close(lk_t *);                 /* kills the children still running */
void lk_tick(lk_t *, double now);
void lk_set_via_wait(lk_t *, int secs);
/* The uplink checker (jbd.c, uplink.h). lk_set_uplink gives the order and the phone's ids (phone_hotspot uuid,
 * phone_bt MAC, "" none). From them, one `nmcli connection modify` at a time on the J_ACT slot, each profile once per
 * value (again after the order, the phone ids or the saved profiles change):
 *   ipv4.route-metric and ipv6.route-metric = uplink_metric of its kind on every saved Wi-Fi profile, the phone
 *     hotspot (its uuid is phone_hs) and, with phone_bt set, the profile jumpbox-phone-bt: the default route then
 *     follows the order (eth0's connection is NetworkManager's own, left at its default 100), and live on wlan0
 *     (`nmcli device modify wlan0 ...`) for the network it is on;
 *   connection.autoconnect-priority on the phone hotspot: one above every other saved network's priority when
 *     phone-hotspot comes before wifi in the order, else one below (-999..999); and on the networks listed in the
 *     preferred order (lk_set_wifi_order): 10 x (n - i) for the i-th of the n listed that are saved, top highest.
 *     Unlisted networks' priorities, and all of them while no order is set, are never written; autoconnect only by
 *     `wifi auto` (a network with a via keeps autoconnect=no). */
void lk_set_uplink(lk_t *, const char *order, const char *phone_hs, const char *phone_bt);
void lk_set_wifi_order(lk_t *, const char *uuids);   /* wifi_order: comma list of uuids, top first; "" none */
/* auto-join's switch: join `to` (no via); if that fails, join `back` again (the note: "Could not join <to>: back on
 * <back>"). 0 "OK" started; -1 "ERR ..." (not saved, busy) */
int  lk_wifi_switch(lk_t *, const char *to, const char *back, char *r, size_t n);
int  lk_switch_failed(lk_t *, char *ssid, size_t n);   /* 1 once with the SSID whose switch failed, else 0 */
int  lk_wifi_busy(const lk_t *);                        /* a connect (wifi connect, a switch) is running */
void lk_wifi_watch(lk_t *);                       /* read the Wi-Fi facts again now (NetworkManager's scan list, no rescan) */
const struct lk_net *lk_nets(const lk_t *, int *n);   /* the saved networks; signal -1 when not in the scan list */
/* the profile wlan0 is joined to; "" none, not known yet, or wlan0's operstate/carrier changed (read every second,
 * asked or not) since NetworkManager was last read */
const char *lk_joined_uuid(const lk_t *);
int  lk_phone_bt_up(lk_t *, char *r, size_t n);    /* `nmcli -w 15 connection up id jumpbox-phone-bt`: OK started, ERR busy */
/* the phone verbs (ctl.h): one nmcli on the J_ACT slot; 0 "OK" started, -1 "ERR ..." (busy, also until the saved
 * profiles were read once). cur: the setting now (phone_hotspot or phone_bt). Forget: the caller clears the setting.
 * Add/modify: lk_phone_done then gives 1 with key ("phone_hotspot"|"phone_bt") and id (the uuid or MAC) to store once
 * nmcli succeeded, -1 failed (nothing to store), 0 nothing (yet); each outcome once */
int  lk_phone(lk_t *, const ctl_cmd_t *c, const char *cur, char *r, size_t n);
int  lk_phone_done(lk_t *, char *key /* >= 16 */, char *id /* >= 40 */);

/* the wifi/ts/ports verbs: 0 "OK ...", -1 "ERR ...", or LK_LATER_ACT / LK_LATER_PING: r is unset, the reply comes
 * from lk_later once tailscale has answered (a set within 10 s, a ping within 5 s) */
int  lk_command(lk_t *, const ctl_cmd_t *c, char *r, size_t n);
enum { LK_LATER_ACT = 1, LK_LATER_PING };
int  lk_later(lk_t *, int which, char *r, size_t n);   /* 1 with the reply in r, 0 not yet (call again after lk_tick) */
void lk_cancel(lk_t *, int which);   /* its client is gone: the result goes nowhere, new work is no longer held back */
extern long (*lk_boot_time)(void);     /* tests: a fixed boot time */
extern const char *lk_sys_root;        /* "" on the device; tests: a temp dir holding sys/... */

/* ---- parsers (pure) ---- */
enum { LK_W_OFF, LK_W_CONNECTING, LK_W_UP, LK_W_FAILED };
int lk_nm_fields(const char *line, char (*f)[96], int max);   /* nmcli -t: split at unescaped ':', \: and \\ undone */
int lk_nm_device(const char *out, const char *dev, char *con, size_t n);   /* `device` lines: LK_W_* of dev, con its connection */
int lk_nm_wifi_uuids(const char *out, char (*uuid)[40], int max);          /* `connection show` UUID,TYPE: the Wi-Fi ones */
typedef struct lk_net { char id[64], uuid[40], ssid[33], via[33]; long long stamp; int autoconnect, prio, signal, secure; } lk_net_t;
/* the detail blocks of `connection show <uuid>...`: station profiles (mode infrastructure), never jumpbox-ap */
int lk_nm_profiles(const char *out, lk_net_t *w, int max);
typedef struct { char ssid[33]; int signal, secure, in_use; } lk_scan_t;
int lk_nm_scan(const char *out, lk_scan_t *s, int max);   /* `device wifi list`: one per SSID (strongest), hidden skipped */

#define LK_PEERS 6
typedef struct { char name[64], addr[16]; int online, exit_ok, exit_on; } lk_peer_t;   /* ExitNodeOption, ExitNode */
typedef struct {
    char state[16], addr[16], tailnet[48], url[100];   /* BackendState, Self's 100.x, MagicDNS suffix, AuthURL */
    char host[64];                                       /* Self.HostName */
    char dns[100];                                       /* Self.DNSName without its last dot: cp0.tail-example.ts.net */
    char health[100];                                    /* the first Health message */
    int online;                                          /* Self.Online */
    lk_peer_t peer[LK_PEERS]; int n_peer;                /* online ones first */
    lk_peer_t all[64]; int n_all;                        /* every peer as listed: names to resolve */
} lk_ts_t;
int lk_ts_parse(const char *json, lk_ts_t *t);   /* `tailscale status --json`: 0 ok, -1 not that */

/* the "via" connect chain: join via, Tailscale up, join the target, Tailscale up there; else back to via */
enum { CH_IDLE, CH_VIA, CH_VIA_TS, CH_TARGET, CH_TARGET_TS, CH_BACK };
/* back: with no via, where a failed join goes back to ("" nowhere) */
typedef struct { int step, owe, blocked; char to[33], via[33], back[33], note[80], back_note[80], why[100]; double until; } lk_chain_t;
/* why: Tailscale's reason for a fallback note; blocked: ts_up by a peer's answer, not Self.Online (set by the caller) */
void lk_chain_start(lk_chain_t *, const char *to, const char *via, const char *joined, double now, double wait);
/* join: the last join -1 none/running, 0 failed, 1 done; ts_up: Tailscale up since that join.
 * The SSID to join now, else NULL. */
const char *lk_chain_step(lk_chain_t *, double now, int join, int ts_up, double wait);

int  lk_i2c_skip(int addr);   /* internal chips and reserved addresses: never probed */
/* every port from lk_sys_root; i2c: the last Grove scan ("" none), jack: headphones 1/0, -1 unknown (row hidden) */
void lk_ports_read(jb_port_t p[PORT_COUNT], const char *i2c, int jack);

#endif
