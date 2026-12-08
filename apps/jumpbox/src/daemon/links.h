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

/* "via" per saved network lives in <var>/wifi-via. run NULL: real children; dry without run: runs nothing */
lk_t *lk_open(const char *var_dir, lk_run_t run, int dry);
void lk_close(lk_t *);                 /* kills the children still running */
void lk_tick(lk_t *, double now);
void lk_set_via_wait(lk_t *, int secs);
int  lk_command(lk_t *, const ctl_cmd_t *c, char *r, size_t n);   /* the wifi/ts/ports verbs: 0 "OK ...", -1 "ERR ..." */
extern const char *lk_sys_root;        /* "" on the device; tests: a temp dir holding sys/... */

/* ---- parsers (pure) ---- */
enum { LK_W_OFF, LK_W_CONNECTING, LK_W_UP, LK_W_FAILED };
int lk_nm_fields(const char *line, char (*f)[96], int max);   /* nmcli -t: split at unescaped ':', \: and \\ undone */
int lk_nm_device(const char *out, const char *dev, char *con, size_t n);   /* `device` lines: LK_W_* of dev, con its connection */
int lk_nm_wifi_uuids(const char *out, char (*uuid)[40], int max);          /* `connection show` UUID,TYPE: the Wi-Fi ones */
typedef struct { char id[64], uuid[40], ssid[33], via[33]; long long stamp; int autoconnect, signal; } lk_net_t;
/* the detail blocks of `connection show <uuid>...`: station profiles (mode infrastructure), never jumpbox-ap */
int lk_nm_profiles(const char *out, lk_net_t *w, int max);
typedef struct { char ssid[33]; int signal, secure, in_use; } lk_scan_t;
int lk_nm_scan(const char *out, lk_scan_t *s, int max);   /* `device wifi list`: one per SSID (strongest), hidden skipped */

#define LK_PEERS 6
typedef struct { char name[24], addr[16]; int online; } lk_peer_t;
typedef struct {
    char state[16], addr[16], tailnet[48], url[100];   /* BackendState, Self's 100.x, MagicDNS suffix, AuthURL */
    char health[100];                                    /* the first Health message */
    int online;                                          /* Self.Online */
    lk_peer_t peer[LK_PEERS]; int n_peer;                /* online ones first */
} lk_ts_t;
int lk_ts_parse(const char *json, lk_ts_t *t);   /* `tailscale status --json`: 0 ok, -1 not that */

/* the "via" connect chain: join via, Tailscale up, join the target, Tailscale up there; else back to via */
enum { CH_IDLE, CH_VIA, CH_VIA_TS, CH_TARGET, CH_TARGET_TS, CH_BACK };
typedef struct { int step, owe, blocked; char to[33], via[33], note[80], back_note[80], why[100]; double until; } lk_chain_t;
/* why: Tailscale's reason for a fallback note; blocked: ts_up by a peer's answer, not Self.Online (set by the caller) */
void lk_chain_start(lk_chain_t *, const char *to, const char *via, const char *joined, double now, double wait);
/* join: the last join -1 none/running, 0 failed, 1 done; ts_up: Tailscale up since that join.
 * The SSID to join now, else NULL. */
const char *lk_chain_step(lk_chain_t *, double now, int join, int ts_up, double wait);

int  lk_i2c_skip(int addr);   /* internal chips and reserved addresses: never probed */
/* every port from lk_sys_root; i2c: the last Grove scan ("" none), jack: headphones 1/0, -1 unknown (row hidden) */
void lk_ports_read(jb_port_t p[PORT_COUNT], const char *i2c, int jack);

#endif
