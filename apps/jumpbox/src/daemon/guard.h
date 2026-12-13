/* cp0's always-on firewall guard: nft table "inet cp0_guard", loaded at boot (cp0-guard.service) and kept by
 * jumpboxd whether or not the hotspot is on. It is the only input filter: the hotspot plan's table (plans.c)
 * has forward and NAT chains only, so the two can never disagree about what reaches the device.
 *
 * The zones and the port matrix below are the one policy source: the ruleset, `fw status` and the README come
 * from them. Pure: text in, text out (jbd.c runs nft). */
#ifndef JB_GUARD_H
#define JB_GUARD_H

#include <stddef.h>

#define FW_TABLE "inet cp0_guard"

enum { FW_WIFI, FW_ETH, FW_HOTSPOT, FW_TAILSCALE, FW_BLUETOOTH, FW_PHONE, FW_OTHER, FW_NZONES };
typedef struct {
    const char *name;            /* wifi, eth, hotspot, tailscale, bluetooth, phone, other: also the log prefix and counter suffix */
    const char *ifaces[3];       /* nft iifname patterns ("eth0.*" = every VLAN); other: none, it is the rest */
} fw_zone_t;
extern const fw_zone_t fw_zones[FW_NZONES];
/* wlan0 is joined to the phone's hotspot (the profile whose uuid is phone_hotspot): wlan0 is then in the phone zone,
 * not Wi-Fi, in the ruleset, fw_zone_of_iface and `fw status` (jumpboxd sets it and loads the guard again) */
extern int fw_phone_wlan;

/* how a matrix row opens: always, always but rate-limited (and banning), only while a timed set holds it, or while
 * switch FW_SWITCH + i is on (fw_policy.sw[i], fwswitch.h: the built-in Cambium and any add-on's) */
enum { FW_OPEN, FW_LIMITED, FW_FTP, FW_FTP_TS, FW_USBIP, FW_SWITCH };
typedef struct {
    int zone;
    const char *svc, *proto, *ports;   /* "ssh", "tcp", "22" or "50000-50009"; NULL: tailscaled's port */
    int kind;
    int keep;   /* the protected management baseline: its own chain (keep_<zone>), evaluated before any custom rule;
                   nothing (custom deny, switch, safe mode ending) can take it away */
} fw_rule_t;
#define FW_RULES_MAX 96
extern fw_rule_t fw_rules[FW_RULES_MAX];   /* built: each zone's own rows, then the switches' (fwswitch.h) */
extern int fw_nrules, fw_nrules_base;      /* all rows; the zones' own */
/* tailscaled's WireGuard port(s), open on the zones with a tailscale-wg row (direct paths instead of DERP relays; the
 * packets are Tailscale's own, authenticated). tailscaled may not use PORT= (it takes another when that one is
 * busy), so jumpboxd reads the ports it really has from `tailscale status --json` at each load and every minute */
#define FW_TS_MAX 4
extern int fw_ts_ports[FW_TS_MAX], fw_ts_n;
void fw_load_ts_port(const char *path);   /* the fallback list: PORT= in /etc/default/tailscaled, else 41641 */
/* the ports of Self.Addrs endpoints on private/link-local addresses (`tailscale status --json`) replace the list.
 * The count found; 0 (none, or not that JSON) leaves the list as it was */
int fw_ts_from_status(const char *json);
/* r->ports, or tailscaled's as text: "41641" or "41641+51136" (a static buffer; the ruleset makes it an nft set) */
const char *fw_rule_ports(const fw_rule_t *r);
int fw_zone_find(const char *name);       /* "eth" -> FW_ETH, -1 unknown */
int fw_zone_of_iface(const char *ifname); /* by the zones' patterns; "lo" -1, anything unlisted FW_OTHER */
const char *fw_zone_label(int zone);      /* "Ethernet", "the hotspot"... for messages */

/* ---- the user's policy: the switches and custom rules, kept by jumpboxd in <var>/fw-policy ----
 * A switch on: every zone with one of its rows admits those packets, and each source heard that way joins the timed
 * sets <id>4/<id>6 (FW_PEER_TTL, refreshed by each packet): everything from those peers is admitted on those zones. */
#define FW_CUSTOM_MAX 32
#define FW_PEER_TTL "30m"
typedef struct { int id, deny, zone; char proto[4], ports[12], src[46]; } fw_custom_t;   /* src "": any source */
/* Cambium on (the default, jumpbox >= 0.3.10): every zone with a cambium-snmp row admits UDP from port 161 (SNMP replies,
 * also to a query sent to a broadcast address, which conntrack can't pair) and to port 162 (traps), and each source
 * heard that way joins cambium4/cambium6 (FW_PEER_TTL): everything from those radios is admitted on those zones. */
#define FW_MAX_SWITCHES 8
#define FW_POLICY_EXTRA 320
typedef struct {
    int sw[FW_MAX_SWITCHES];   /* the switches, by registry index */
    int n, next_id;
    fw_custom_t c[FW_CUSTOM_MAX];
    char extra[FW_POLICY_EXTRA];   /* "<key>=0|1\n" lines of switches not registered here, kept verbatim and written back */
    int extra_pre;                 /* extra's first extra_pre bytes stood before this build's switches: written there */
} fw_policy_t;
extern fw_policy_t fw_policy;   /* what fw_guard_ruleset() builds */
void fw_policy_default(fw_policy_t *p);   /* every switch at its def_on, no custom rules */
/* "cambium=1\nnext=3\nrule=1 allow eth udp 161 -\n" (format: extra's lines where they stood) / the same text back (parse: bad lines skipped) */
int fw_policy_format(const fw_policy_t *p, char *out, size_t n);
void fw_policy_parse(const char *text, fw_policy_t *p);
void fw_load_policy(const char *path);   /* into fw_policy; missing or unreadable: the default */
/* spec "<zone> <tcp|udp> <port|lo-hi> [<addr>|-]": validated (a deny that would cover the baseline is refused).
 * The new id, or -1 with why */
int fw_custom_add(fw_policy_t *p, int deny, const char *spec, char *why, size_t wn);
int fw_custom_del(fw_policy_t *p, int id);   /* 0, -1 no such id */

/* would a NEW connection (zone, proto, port, from src) be admitted under p? Bans, timed openings (closed) and the
 * switches' peer sets (learned at run time) are left out */
typedef struct { int zone, port; char proto[4], src[46]; } fw_session_t;
int fw_admits(const fw_policy_t *p, const fw_session_t *s);
/* the established SSH sessions (local port 22) in /proc/net/tcp or tcp6 text, their zone from which of cp0's
 * addresses (ifname[i] has addr[i]) they arrived on; loopback ones skipped. Count written */
int fw_ssh_sessions(const char *proc, char (*ifname)[16], char (*addr)[46], int nif, fw_session_t *out, int max);

/* `fw safe`: SSH and the web (22, 8780, 8443) on every zone for secs, through the timed set "safe" */
int fw_safe_cmd(int secs, char *out, size_t n);

/* `fw unban`: "destroy element ... banned4|6 { addr }; destroy element ... ssh4|6 { addr }". -1 not an address */
int fw_unban_cmd(const char *addr, char *out, size_t n);

#define FW_FTP_MAX_MIN 240   /* jbweb-ftp.service's RuntimeMaxSec backstop */
#define FW_USBIP_TTL 180     /* usbip element timeout; jumpboxd refreshes it every 60 s while sharing */

/* the whole table: "table ... delete table ... table inet cp0_guard {...}" (an atomic replace). Bytes, -1 too small */
int fw_guard_ruleset(char *buf, size_t n);

/* nft command text that (re)opens a timed set for secs, one transaction:
 * "flush set inet cp0_guard ftp; add element inet cp0_guard ftp { 21 timeout 600s, 50000 timeout 600s, ... }".
 * set: "ftp", "ftp_ts" or "usbip"; the ports are the matrix rows of that kind. -1 bad set or secs < 1 */
int fw_open_cmd(const char *set, int secs, char *out, size_t n);

/* ---- status ---- */
#define FW_SHOW 8   /* entries per list in `fw status` */
typedef struct { char addr[46]; int secs; } fw_ban_t;
typedef struct {
    int ok;                         /* the table was listed */
    long long drops[FW_NZONES];     /* counter drop_<zone> packets */
    fw_ban_t ban[FW_SHOW]; int n_ban, bans;   /* bans: all of them, ban[]: the first FW_SHOW */
    /* each switch's peers (<id>4/<id>6, fw_peer_parse), by registry index: secs until they expire */
    fw_ban_t peer[FW_MAX_SWITCHES][FW_SHOW]; int n_peer[FW_MAX_SWITCHES], peers[FW_MAX_SWITCHES];
} fw_nft_t;
/* `nft list table inet cp0_guard` -> counters and the banned4/banned6 elements. 0, -1 when not that listing */
int fw_nft_parse(const char *listing, fw_nft_t *o);
int fw_duration(const char *s);   /* nft "1h2m3s400ms" -> seconds (rounded down), -1 bad */

#define FW_FAILS 16
#define FW_EVENTS 8
#define FW_FAIL_WINDOW 3600   /* failures older than this are forgotten */
#define FW_BLOCKS 64          /* logged drops grouped by zone + proto + source + port; the least recent goes when full */
#define FW_BLOCKS_SHOW 24
typedef struct { char addr[46]; int count, port; double first, last; } fw_fail_t;
typedef struct { double at; char kind[6], zone[12], proto[8], src[46]; int dport; } fw_event_t;
typedef struct { char zone[12], proto[8], src[46]; int dport, count; double first, last; } fw_block_t;
typedef struct {
    fw_fail_t fail[FW_FAILS]; int n_fail;
    fw_event_t ev[FW_EVENTS]; int n_ev;   /* newest first */
    fw_block_t blk[FW_BLOCKS]; int n_blk;
} fw_log_t;
/* one `journalctl -o json` line: sshd/sshd-session auth failures ("Failed ...", "Invalid user ...") and the
 * guard's kernel log lines ("cp0fw drop|ban <zone> ... SRC= PROTO= DPT="). 1 counted, 0 ignored */
int fw_log_line(fw_log_t *l, const char *json, double now);

typedef struct {
    int loaded;      /* the guard table is in the kernel */
    int ftp_left;    /* seconds left on the FTP window, 0 closed */
    int ftp_ts;      /* "Allow FTP over Tailscale" ticked */
    int usbip;       /* USB/IP sharing open */
    int armed;       /* seconds left before an unconfirmed new guard reverts (jumpbox-fw), 0 none */
    int reverted;    /* a revert holds the guard off (fw-hold) until the next `jumpbox-fw arm` */
    int safe;        /* seconds left in safe mode, 0 off */
} fw_state_t;
/* the `fw status` reply (ctl.h has the format) */
int fw_status_format(const fw_state_t *s, const fw_nft_t *nft, const fw_log_t *log, double now, char *out, size_t n);

#endif
