/* jumpboxd core. The ctl commands only change the wanted state (ap, routing, active profiles, settings);
 * reconcile() moves the applied state towards it one netctl batch at a time, in a fixed order. */
#define _GNU_SOURCE   /* accept4, pipe2 */
#include "jbd.h"
#include "plans.h"
#include "guard.h"
#include "links.h"
#include "pin.h"
#include "uplink.h"
#include "../common/ctl.h"
#include "../common/state.h"
#include "net/net.h"

#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <grp.h>
#include <ifaddrs.h>
#include <pwd.h>
#include <linux/capability.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static const char ETH[] = "eth0", WLAN[] = "wlan0";   /* fixed names (eth0.lock); phone-bt's is found (find_tether) */
static const char VPRE[] = "jumpbox-v-";   /* VLAN connection names: never LanProbe's lanprobe-<name> */
static char fwd_path[300] = "/proc/sys/net/ipv4/ip_forward";   /* tests: jbd_test_ip_forward_path */
static char udc_dir[200] = "/sys/class/udc";                       /* tests: jbd_test_udc_dir */
static char net_dir[200] = "/sys/class/net";                   /* tests: jbd_test_net_dir */
static char conf_dir[200] = "/proc/sys/net/ipv4/conf";         /* tests: jbd_test_ipv4_conf_dir */
#define MAX_CLIENTS 4
#define AP_TRIES 3   /* then give up until the user asks again: a failed start drops wlan0's DHCP for a moment */

static char cpufreq_dir[200];   /* "" = the real one, except in a dry run (tests: jbd_test_cpufreq_dir) */
static char rfkill_dir[200];   /* "" = /sys/class/rfkill, except in a dry run (tests: jbd_test_rfkill_dir) */
static int gov_writes;          /* write() calls on scaling_governor files (tests: one per policy per apply) */
#define REACH_OUT 600     /* bytes of reach output kept */
#define REACH_SECS 10
#define EXPORT_CHUNK 600  /* raw bytes per "export" reply (800 base64 chars, well under 1023) */
#define IMPORT_MAX 65536

enum { T_AP_ON = 1, T_AP_OFF, T_UPLINK, T_FWD, T_PROF_ON, T_PROF_OFF, T_REUP, T_NFT, T_TS, T_ARP, T_WPS };
enum { R_NONE, R_RUNNING, R_DONE, R_FAILED };   /* reach states */

typedef struct { int fd; size_t len; char buf[1024]; int uid, later; } client_t;   /* later: LK_LATER_* awaited, 0 none */   /* uid: the peer's (SO_PEERCRED), -1 unknown */   /* >= 513: a 512+ line is seen as too long */

struct jbd {
    char conf[300], profs[300], last[300], rules[300], lock[300], sock[300];
    netctl_t *nc;
    jbd_env_t env;
    jb_settings_t s;
    lan_config_t cfg;
    /* wanted */
    int want_ap, want_routing;
    char active[LAN_MAX_PROFILES][24]; int n_active;
    /* applied */
    int ap_on, ap_chan; jb_settings_t ap_s;   /* the settings the AP was started with */
    int uplink_on, fwd_on, arp_on, dirty, reup, locked, undo_failed;   /* undo_failed: leftovers may hold eth0 */
    lan_profile_t prof[LAN_MAX_PROFILES]; int reach[LAN_MAX_PROFILES], n_prof;
    char nft[8192], ts[512], ts_want[512];   /* ts: routes tailscale has; "?" unknown at start, "!" after a failure */
    double ts_retry_at;
    int ap_fails; double ap_retry_at;
    /* checks */
    double now, next10, next60, idle_since;
    int link, sta_chan, clients, inet_eth, internet, inet_step;   /* inet_step: 1 probing eth0, 2 the uplink, 0 idle */
    double sta_since, ap_moved_at;   /* when sta_chan last changed; the last AP channel move (desired_chan) */
    const char *uplink;   /* ETH, WLAN, bnep or NULL: the best usable kind in uplink_order (checks60) */
    char bnep[16];        /* the phone-bt tether's device (find_tether), "" none */
    int bt_up;            /* it is up (phone_bt set) */
    int zone_owed;        /* wlan0's zone change did not load: fw_sync retries it every 60 s */
    ul_busy_t ub;         /* what keeps the uplink in use (jbweb's busy signals in it) */
    double af_next, af_switch;   /* the checker's next look; its last switch */
    double aj_next; int aj_read; /* auto-join's next look (autojoin); NetworkManager read again for it */
    int aj_state; char aj_name[33];   /* AJ_*, from the last look; the network it joins or waits for */
    struct { char ssid[33]; double at; } aj_fail[16];   /* switches that failed: not tried again for AJ_RETRY s */
    double bt_look, bt_next; int bt_wait;   /* tether_keep: its next look (every 5 s), next rejoin try, wait after the last (s) */
    int bt_idx, bt_set;   /* tether_keep: the next bt_pref candidate (auto 1) to try; its profile set, the up due */
    double bt_busy, bt_due;   /* an up in flight until; the set's phone_done is awaited until */
    char bt_name[18];     /* the candidate tried last (autojoin) */
    char bt_addr[16];     /* cp0's IPv4 on the phone tether (tether_keep), "" none: status phone_bt= */
    char af_log[160];     /* the checker's last journal line: logged once per change */
    /* netctl batch in flight */
    int busy, tag; char job[24];
    nc_step_t st[4 * LAN_MAX_PROFILES];
    char err[256];
    int lfd; client_t cl[MAX_CLIENTS];
    int dry, wps_owed;            /* wps_owed: wlan_powersave to apply once the hotspot is off */
    char clients_list[300];       /* shortcut: about 8 entries fit; the count is in clients= (widen with the reply limit) */
    struct { int id, state, pid, fd; double end; size_t len; char out[REACH_OUT]; } rch;   /* the last reach */
    int imp_on; size_t imp_len; char imp[IMPORT_MAX + 1];   /* import in progress */
    lk_t *lk;                     /* Wi-Fi, Tailscale, Ports (links.c) */
    /* the firewall guard (guard.h): openings kept in <run>/fw so a restart puts them back (a reboot does not) */
    char guardf[300], fwf[300], armf[300], conff[300], holdf[300];   /* the last three: jumpbox-fw's, in <var> */
    char policyf[300];            /* <var>/fw-policy: the switches and the custom rules, kept across reboots */
    int guard_ok, ftp_ts, usbip;
    long long ftp_until;          /* wall clock (time()), 0 closed */
    long long safe_until;         /* safe mode (fw safe), wall clock, 0 off */
    long long try_until;          /* an opted-in "try" change undoes itself then unless `fw confirm`, 0 none */
    fw_policy_t try_prev;         /* ... back to this */
    int peer_uid;                 /* the ctl client's uid for the command being run, -1 unknown */
    double fw_next;               /* next check that the table is there / USB/IP refresh */
    fw_log_t fwlog;               /* sshd failures and guard drops, from the journal follower */
    int jfd; pid_t jpid; double j_retry; size_t jlen; char jbuf[4096];
    pin_t pin;                    /* the Cardputer screen PIN (pin.h) */
};

static void set_err(jbd_t *j, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(j->err, sizeof j->err, fmt, ap);
    va_end(ap);
    for (char *p = j->err; *p; p++) if (*p == '\n') *p = ' ';   /* status is one line */
}

/* ---- files ---- */

static int read_file(const char *path, char *buf, size_t n)
{
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) return -1;
    ssize_t r = read(fd, buf, n - 1);
    close(fd);
    if (r < 0 || (size_t)r >= n - 1) { errno = EFBIG; return -1; }
    buf[r] = 0;
    return (int)r;
}

/* atomic: tmp (O_NOFOLLOW, mode) + fsync + rename */
static int write_file(const char *path, const char *text, mode_t mode)
{
    char tmp[320];
    if (snprintf(tmp, sizeof tmp, "%s.tmp", path) >= (int)sizeof tmp) return -1;
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, mode);
    if (fd < 0) return -1;
    size_t l = strlen(text);
    int ok = fchmod(fd, mode) == 0 && write(fd, text, l) == (ssize_t)l && fsync(fd) == 0;
    ok = close(fd) == 0 && ok && rename(tmp, path) == 0;
    if (!ok) unlink(tmp);
    return ok ? 0 : -1;
}

static int save_settings(jbd_t *j, const jb_settings_t *s)
{
    char buf[2048];
    return jb_settings_format(s, buf, sizeof buf) < 0 ? -1 : write_file(j->conf, buf, 0600);
}

static void save_last(jbd_t *j, int ap, int routing)
{
    jb_last_t l = { .ap = ap, .routing = routing, .n_active = j->n_active };
    memcpy(l.active, j->active, sizeof l.active);
    if (jb_last_save(j->last, &l)) set_err(j, "cannot save the last state");
}

static void load_profiles(jbd_t *j)
{
    if (config_load_path(j->profs, &j->cfg)) set_err(j, "profiles.conf: %.200s", j->cfg.errors);
}

/* ---- profiles ---- */

static int find_profile(const jbd_t *j, const char *name)
{
    for (int i = 0; i < j->cfg.n; i++)
        if (!strcmp(j->cfg.p[i].name, name)) return i;
    return -1;
}

static int is_active(const jbd_t *j, const char *name)
{
    for (int i = 0; i < j->n_active; i++)
        if (!strcmp(j->active[i], name)) return 1;
    return 0;
}

static int applied_idx(const jbd_t *j, const char *name)
{
    for (int i = 0; i < j->n_prof; i++)
        if (!strcmp(j->prof[i].name, name)) return i;
    return -1;
}

static void deactivate(jbd_t *j, const char *name)
{
    for (int i = 0; i < j->n_active; i++)
        if (!strcmp(j->active[i], name)) {
            memmove(j->active[i], j->active[i + 1], (size_t)(j->n_active - i - 1) * sizeof j->active[0]);
            j->n_active--;
            return;
        }
}

/* 0 ok (now active); 1 refused, reason in msg */
static int activate(jbd_t *j, const char *name, char *msg, size_t n)
{
    int idx = find_profile(j, name), act[LAN_MAX_PROFILES] = {0}, na = 0;
    if (idx < 0) { snprintf(msg, n, "no such profile"); return 1; }
    if (is_active(j, name)) return 0;
    for (int i = 0; i < j->n_active; i++) act[na++] = find_profile(j, j->active[i]);
    if (jb_profile_clash(&j->cfg, act, na, idx, j->s.subnet, msg, n)) return 1;
    const lan_profile_t *p = &j->cfg.p[idx];
    for (int i = 0; i < na; i++) {
        if (act[i] < 0 || j->cfg.p[act[i]].vlan != p->vlan) continue;
        if (p->vlan) snprintf(msg, n, "VLAN %d already in use by %s", p->vlan, j->cfg.p[act[i]].name);
        else snprintf(msg, n, "VLAN native already in use by %s", j->cfg.p[act[i]].name);
        return 1;
    }
    if (!p->vlan && !p->dhcp && uplink_priority(j->s.uplink_order, UL_ETH) >= 0) {   /* it would fight `device connect eth0` */
        snprintf(msg, n, "native static profile conflicts with the wired uplink");
        return 1;
    }
    snprintf(j->active[j->n_active++], sizeof j->active[0], "%s", name);
    return 0;
}

static void dev_of(const lan_profile_t *p, char *dev, size_t n)
{
    if (p->vlan) snprintf(dev, n, "%s.%d", ETH, p->vlan);
    else snprintf(dev, n, "%s", ETH);
}

/* "vlan:addr" part of name:vlan:addr:x */
static int put_profile(char *o, size_t n, const lan_profile_t *p, const char *state)
{
    char v[8] = "native", a[24] = "dhcp";
    if (p->vlan) snprintf(v, sizeof v, "%d", p->vlan);
    if (!p->dhcp) snprintf(a, sizeof a, "%s/%d", p->addr, p->prefix);
    return snprintf(o, n, "%s:%s:%s:%s", p->name, v, a, state);
}

/* network of a static profile: "10.20.0.0/24" */
static void net_of(const lan_profile_t *p, char *o, size_t n)
{
    struct in_addr a;
    inet_pton(AF_INET, p->addr, &a);
    uint32_t m = p->prefix ? 0xffffffffu << (32 - p->prefix) : 0, x = ntohl(a.s_addr) & m;
    snprintf(o, n, "%u.%u.%u.%u/%d", x >> 24, x >> 16 & 255, x >> 8 & 255, x & 255, p->prefix);
}

/* ---- reconcile ---- */

static void sync_lock(jbd_t *j)
{
    int want = j->want_routing || j->n_prof > 0 || j->undo_failed;   /* eth0 is ours while VLANs may remain */
    if (want == j->locked) return;
    if (want) {
        int fd = open(j->lock, O_WRONLY | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0644);
        if (fd < 0) { set_err(j, "cannot create %s", j->lock); return; }
        fchmod(fd, 0644);   /* LanProbe (pi, not in group jumpbox) must see it */
        close(fd);
    } else {
        unlink(j->lock);
    }
    j->locked = want;
}

static void everything_off(jbd_t *j)
{
    j->want_ap = j->want_routing = 0;
    save_last(j, 0, 0);
}

static void on_done(jbd_t *j, int tag, int ok, const char *e)
{
    if (tag == NC_TAG_UNDO) j->undo_failed = !ok;
    if (tag == T_TS) strcpy(j->ts, ok ? j->ts_want : "!");
    if (ok && tag != T_AP_ON) return;
    switch (tag) {
    case T_AP_ON:
        if (ok) { j->ap_fails = 0; j->ap_retry_at = 0; j->idle_since = j->now; break; }
        if (++j->ap_fails >= AP_TRIES) {
            j->want_ap = 0;
            save_last(j, 0, j->want_routing);
            set_err(j, "AP start failed, gave up (turn it on again): %s", e);
        } else {
            int wait = j->ap_fails == 1 ? 30 : 120;
            j->ap_retry_at = j->now + wait;
            set_err(j, "AP start failed, retry in %d s: %s", wait, e);
        }
        break;
    case T_PROF_ON:   /* still applied: reconcile removes what was half made */
        set_err(j, "profile %s: %s", j->job, e);
        deactivate(j, j->job);
        save_last(j, j->want_ap, j->want_routing);
        break;
    case T_FWD:
    case T_NFT:   /* never route without the firewall */
        set_err(j, "%s failed, turned off: %s", tag == T_NFT ? "firewall" : "forwarding", e);
        everything_off(j);
        break;
    case T_PROF_OFF:   /* the VLAN may still be on eth0 (its undo stays journaled): keep the lock */
        j->undo_failed = 1;
        set_err(j, "%s", e);
        break;
    case T_TS:
        j->ts_retry_at = j->now + 60;
        set_err(j, "tailscale: %s", e);
        break;
    case NC_TAG_UNDO: set_err(j, "undo: %s", e); break;
    default: set_err(j, "%s", e); break;
    }
}

static void submit(jbd_t *j, int n, int tag, int removal)
{
    int r = n <= 0 ? -EINVAL : removal ? nc_submit_removal(j->nc, j->st, n, tag) : nc_submit(j->nc, j->st, n, tag);
    if (r) { on_done(j, tag, 0, "plan rejected"); return; }
    j->busy = 1;
    j->tag = tag;
}

static int step_cmd(jbd_t *j, int i, const char *fmt, const char *arg)
{
    memset(&j->st[i], 0, sizeof j->st[i]);
    return nc_cmd_set(&j->st[i].do_, fmt, arg) ? -1 : i + 1;
}

/* remaking ap0 knocks wlan0 off and it may rejoin through another BSSID on another channel, so the AP follows a
 * station that has settled for CHAN_SETTLE, at most once per CHAN_HOLD (cp0 looped every 10 s between two BSSIDs) */
#define CHAN_SETTLE 30.0
#define CHAN_HOLD 300.0
static int desired_chan(const jbd_t *j)
{
    if (j->sta_chan <= 0) return j->ap_on ? j->ap_chan : 6;   /* no station: stay put */
    if (j->ap_on && (j->now - j->sta_since < CHAN_SETTLE || j->now - j->ap_moved_at < CHAN_HOLD)) return j->ap_chan;
    return j->sta_chan;
}

static int ts_usable(jbd_t *j) { return j->s.tailscale && j->env.have_tailscale(); }

/* run `tailscale set` when the routes differ from what it has; an unknown start state only when Tailscale is in use */
static int ts_owed(jbd_t *j, const char *routes)
{
    return strcmp(routes, j->ts) && (strcmp(j->ts, "?") || ts_usable(j));
}

static void ts_routes(jbd_t *j, char *o, size_t n)
{
    size_t l = 0;
    o[0] = 0;
    if (!ts_usable(j)) return;
    for (int i = 0; i < j->n_prof && l < n; i++) {
        if (j->prof[i].dhcp) continue;
        char net[24];
        net_of(&j->prof[i], net, sizeof net);
        l += snprintf(o + l, n - l, "%s%s", l ? "," : "", net);
    }
}

static int up_devs(jbd_t *j, const char **d);

static void reconcile(jbd_t *j)
{
    if (j->busy) return;
    sync_lock(j);
    if (!j->want_ap && !j->want_routing && j->dirty) {
        if (nc_undo_all(j->nc, 0)) { set_err(j, "undo could not start"); return; }
        j->busy = 1;
        j->tag = NC_TAG_UNDO;
        j->ap_on = j->uplink_on = j->fwd_on = j->arp_on = j->n_prof = j->dirty = j->reup = 0;
        j->nft[0] = 0;
        return;
    }
    int want_ap = j->want_ap && j->now >= j->ap_retry_at, ch = desired_chan(j);
    if (j->ap_on && (!want_ap || ch != j->ap_chan || strcmp(j->ap_s.ssid, j->s.ssid) ||
                     strcmp(j->ap_s.psk, j->s.psk) || strcmp(j->ap_s.subnet, j->s.subnet))) {
        if (want_ap && ch != j->ap_chan) set_err(j, "AP moved to channel %d", ch), j->ap_moved_at = j->now;
        j->ap_on = 0;
        submit(j, step_cmd(j, 0, "nmcli connection delete %s", "jumpbox-ap") < 0 ? -1
                  : step_cmd(j, 1, "iw dev %s del", "ap0"), T_AP_OFF, 1);
        return;
    }
    for (int i = 0; i < j->n_prof; i++)
        if (!j->want_routing || !is_active(j, j->prof[i].name)) {
            char con[40];
            snprintf(con, sizeof con, "%s%s", VPRE, j->prof[i].name);
            memmove(&j->prof[i], &j->prof[i + 1], (size_t)(j->n_prof - i - 1) * sizeof j->prof[0]);
            j->n_prof--;
            submit(j, step_cmd(j, 0, "nmcli connection delete %s", con), T_PROF_OFF, 1);
            return;
        }
    int routing = j->want_routing, link = j->link > 0;
    /* eth0 and wlan0 share a LAN on site: each answers ARP only for its own address, else the LAN's ARP for
     * wlan0 may land on eth0, whose new connections the firewall drops. Before the firewall, once per on. */
    if ((j->want_ap || routing) && !j->arp_on) {
        int n = 0;
        j->arp_on = 1;
        for (int k = 0; k < 2 && n >= 0; k++) {
            const char *dev = k ? WLAN : ETH;
            char p[240], v[8];
            snprintf(p, sizeof p, "%s/%s/arp_ignore", conf_dir, dev);
            if (read_file(p, v, sizeof v) < 0 || v[0] != '0') continue;   /* absent, or someone else's: left alone */
            int r = jb_plan_arp_ignore_on(dev, j->st + n, 2 - n);
            n = r < 0 ? -1 : n + r;
        }
        if (n) {
            j->dirty = 1;
            submit(j, n, T_ARP, 0);
            return;
        }
    }
    /* the firewall first, whenever anything is on (NM's shared mode turns forwarding on by itself). Its VLAN
     * devices are the applied profiles plus the ones about to come up: nft matches names not yet present. */
    if (j->want_ap || routing) {
        char devs[LAN_MAX_PROFILES][24], rs[sizeof j->nft];
        if (!j->guard_ok) {   /* the plan table has no input chain: never up without the guard */
            on_done(j, T_NFT, 0, "firewall guard not loaded");
            return;
        }
        const char *dv[LAN_MAX_PROFILES];
        int nd = 0;
        for (int i = 0; i < j->n_prof; i++) dev_of(&j->prof[i], devs[nd++], sizeof devs[0]);
        for (int i = 0; routing && i < j->n_active; i++) {
            int idx = find_profile(j, j->active[i]);
            if (idx >= 0 && applied_idx(j, j->active[i]) < 0) dev_of(&j->cfg.p[idx], devs[nd++], sizeof devs[0]);
        }
        for (int i = 0; i < nd; i++) dv[i] = devs[i];
        const char *up[UL_N];
        if (jb_nft_ruleset(&j->s, ETH, WLAN, up, up_devs(j, up), dv, nd, rs, sizeof rs) < 0) {
            on_done(j, T_NFT, 0, "ruleset");
            return;
        }
        if (strcmp(rs, j->nft)) {
            strcpy(j->nft, rs);
            j->dirty = 1;
            if (write_file(j->rules, rs, 0640)) { on_done(j, T_NFT, 0, "cannot write rules.nft"); return; }
            submit(j, jb_plan_nft_apply(j->rules, j->st, 1), T_NFT, 0);
            return;
        }
    }
    if (routing && !j->fwd_on) {
        char v[8];
        j->fwd_on = 1;
        if (read_file(fwd_path, v, sizeof v) < 0 || v[0] != '1') {   /* already on: someone else's, left alone */
            j->dirty = 1;
            submit(j, jb_plan_forward_on(j->st, 1), T_FWD, 0);
            return;
        }
    }
    if (want_ap && !j->ap_on) {
        j->ap_on = j->dirty = 1;
        j->ap_chan = ch;
        j->ap_s = j->s;
        submit(j, jb_plan_ap_on(&j->s, WLAN, ch, j->st, 3), T_AP_ON, 0);
        return;
    }
    /* eth0 DHCP for the wired uplink; with ethernet not in uplink_order eth0 is left alone */
    if (routing && link && !j->uplink_on && uplink_priority(j->s.uplink_order, UL_ETH) >= 0) {
        j->uplink_on = 1;
        submit(j, jb_plan_uplink_on(ETH, j->st, 2), T_UPLINK, 0);
        return;
    }
    if (!routing || !j->n_prof) j->reup = 0;
    if (j->reup && link) {   /* cable back: bring the VLANs up again; NM kept the connections */
        int n = 0;
        nc_step_t tmp[4];
        j->reup = 0;
        for (int i = 0; i < j->n_prof; i++) {
            int k = nc_plan_profile(ETH, VPRE, &j->prof[i], tmp, 4);
            for (int s = 0; s < k; s++)
                if (!tmp[s].undo_valid) j->st[n++] = tmp[s];   /* not the add: that would duplicate it */
        }
        submit(j, n, T_REUP, 0);
        return;
    }
    if (routing && link)
        for (int i = 0; i < j->n_active; i++) {
            int idx = find_profile(j, j->active[i]);
            if (idx < 0 || applied_idx(j, j->active[i]) >= 0) continue;
            j->prof[j->n_prof] = j->cfg.p[idx];
            j->reach[j->n_prof++] = 0;
            j->dirty = 1;
            snprintf(j->job, sizeof j->job, "%s", j->active[i]);
            submit(j, nc_plan_profile(ETH, VPRE, &j->cfg.p[idx], j->st, 4), T_PROF_ON, 0);
            return;
        }
    /* station power save: persistent, not journaled; only while the hotspot is off (it shares the radio) */
    if (j->wps_owed && !j->want_ap && !j->ap_on) {
        j->wps_owed = 0;
        submit(j, step_cmd(j, 0, j->s.wlan_powersave ? "iw dev %s set power_save on" : "iw dev %s set power_save off",
                           WLAN), T_WPS, 0);
        return;
    }
    char ts[sizeof j->ts];
    ts_routes(j, ts, sizeof ts);
    /* no undo: set back to empty when off. Fully off, a failed set waits for the next on */
    if (ts_owed(j, ts) && j->now >= j->ts_retry_at && (j->want_ap || j->want_routing || strcmp(j->ts, "!"))) {
        strcpy(j->ts_want, ts);
        submit(j, step_cmd(j, 0, "tailscale set --advertise-routes=%s", ts), T_TS, 0);
    }
}

/* ---- the firewall guard ---- */

static int reply_err(char *r, size_t n, const char *why);

/* nft (or anything nc_exec_path knows) synchronously, at most 3 s: exit code, output in out. Tests: env.run; a dry
 * run without it runs nothing (0) */
static int fw_exec(jbd_t *j, char *const argv[], char *out, size_t n)
{
    out[0] = 0;
    if (j->env.run) return j->env.run(argv, out, n);
    const char *path = nc_exec_path(argv[0]);
    int p[2], st;
    if (j->dry) return 0;
    if (!path || pipe2(p, O_CLOEXEC)) return -1;
    pid_t pid = fork();
    if (pid == 0) {
        int nul = open("/dev/null", O_RDWR);
        dup2(nul, 0);
        dup2(p[1], 1);
        dup2(p[1], 2);
        signal(SIGPIPE, SIG_DFL);
        static char *const env[] = {"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C", NULL};
        execve(path, argv, env);
        _exit(127);
    }
    close(p[1]);
    if (pid < 0) { close(p[0]); return -1; }
    size_t l = 0;
    double end = net_now() + 3;
    for (;;) {
        struct pollfd f = { p[0], POLLIN, 0 };
        int ms = (int)((end - net_now()) * 1000), r = ms > 0 ? poll(&f, 1, ms) : 0;
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) { kill(pid, SIGKILL); break; }   /* stuck: killed */
        char b[1024];
        ssize_t k = read(p[0], b, sizeof b);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) break;
        size_t c = (size_t)k < n - 1 - l ? (size_t)k : n - 1 - l;
        memcpy(out + l, b, c);
        out[l += c] = 0;
    }
    close(p[0]);
    while (waitpid(pid, &st, 0) < 0)
        if (errno != EINTR) return -1;
    return WIFEXITED(st) ? WEXITSTATUS(st) : -1;
}

static int nft(jbd_t *j, const char *cmd, char *out, size_t n)
{
    char *argv[] = { "nft", (char *)cmd, NULL };
    return fw_exec(j, argv, out, n);
}

static int safe_left(const jbd_t *j)
{
    long long l = j->safe_until - (long long)time(NULL);
    return l > 0 ? (int)l : 0;
}

static int ftp_left(const jbd_t *j)
{
    long long l = j->ftp_until - (long long)time(NULL);
    return l > 0 ? (int)l : 0;
}

static void fw_save(jbd_t *j)
{
    char t[128];
    snprintf(t, sizeof t, "ftp_until=%lld ftp_ts=%d usbip=%d safe_until=%lld\n", ftp_left(j) ? j->ftp_until : 0, j->ftp_ts,
             j->usbip, j->safe_until);
    if (write_file(j->fwf, t, 0640)) set_err(j, "cannot write %s", j->fwf);
}

/* the openings jumpboxd holds, into the (re)loaded table. 0 all done */
static int fw_reopen(jbd_t *j)
{
    char c[512], out[256];
    int bad = 0, left = ftp_left(j);
    if (left && (fw_open_cmd("ftp", left, c, sizeof c) < 0 || nft(j, c, out, sizeof out))) bad = 1;
    if (left && j->ftp_ts && (fw_open_cmd("ftp_ts", left, c, sizeof c) < 0 || nft(j, c, out, sizeof out))) bad = 1;
    if (j->usbip && (fw_open_cmd("usbip", FW_USBIP_TTL, c, sizeof c) < 0 || nft(j, c, out, sizeof out))) bad = 1;
    if (safe_left(j) && (fw_safe_cmd(safe_left(j), c, sizeof c) < 0 || nft(j, c, out, sizeof out))) bad = 1;
    return bad ? -1 : 0;
}

/* tailscaled's UDP port(s) as it reports them (it may not be on PORT=), else PORT= / 41641. 1 when they changed */
static int ts_ports(jbd_t *j)
{
    static char st[8192];
    char *argv[] = { "tailscale", "status", "--json", NULL };
    int was[FW_TS_MAX], n = fw_ts_n;
    memcpy(was, fw_ts_ports, sizeof was);
    fw_load_ts_port("/etc/default/tailscaled");
    if (j->env.have_tailscale() && fw_exec(j, argv, st, sizeof st) == 0) fw_ts_from_status(st);
    return n != fw_ts_n || memcmp(was, fw_ts_ports, sizeof was[0] * (size_t)n);
}

static int phone_hs_joined(jbd_t *j);

/* (re)load the whole guard: an atomic replace, then the openings again. wlan0's zone is the one the links say now;
 * fw_phone_wlan keeps the loaded one, so on a failed load it stays as before and zone_owed asks fw_sync to retry.
 * -1: nothing loaded (fw-hold, or nft failed) */
static int guard_load(jbd_t *j)
{
    char rs[16384], out[512];
    char *argv[] = { "nft", "-f", j->guardf, NULL };
    int was = fw_phone_wlan;
    if (!access(j->holdf, F_OK)) {   /* jumpbox-fw reverted an unconfirmed guard: whatever is loaded stays */
        j->guard_ok = 1;             /* the hotspot may run (its table never filters input) */
        j->zone_owed = phone_hs_joined(j) != was;
        return -1;
    }
    fw_phone_wlan = phone_hs_joined(j);
    int len = fw_guard_ruleset(rs, sizeof rs);
    j->guard_ok = len > 0 && !write_file(j->guardf, rs, 0640) && fw_exec(j, argv, out, sizeof out) == 0;
    if (!j->guard_ok) {
        fw_phone_wlan = was;   /* nft -f is atomic: the old ruleset, with the old zone, is the one loaded */
        j->zone_owed = phone_hs_joined(j) != was;
        out[strcspn(out, "\n")] = 0;
        set_err(j, "firewall guard not loaded: %s", len > 0 ? out : "ruleset");
        return -1;
    }
    j->zone_owed = 0;
    if (fw_reopen(j)) set_err(j, "firewall: could not restore the FTP/USB/IP openings");
    return 0;
}

/* every 60 s: the table is still there (someone may have flushed the ruleset), tailscaled's port is the one open
 * and USB/IP sharing stays alive */
static void fw_sync(jbd_t *j)
{
    char c[256], out[256];
    if (!access(j->holdf, F_OK)) return;
    if (ts_ports(j) || j->zone_owed) {   /* zone_owed: wlan0's zone change did not load at the tick */
        guard_load(j);
        return;
    }
    if (j->usbip && j->guard_ok && fw_open_cmd("usbip", FW_USBIP_TTL, c, sizeof c) > 0 && nft(j, c, out, sizeof out) == 0)
        return;
    if (!j->usbip && j->guard_ok && nft(j, "list set " FW_TABLE " ftp", out, sizeof out) == 0) return;
    guard_load(j);
}

/* seconds left on an armed, unconfirmed guard (jumpbox-fw writes fw-armed; `fw confirm` copies it to fw-confirmed) */
static int armed_left(jbd_t *j, char *armed, size_t n)
{
    char conf[32];
    long long dl;
    if (read_file(j->armf, armed, n) < 0 || sscanf(armed, "%lld", &dl) != 1) return 0;
    if (read_file(j->conff, conf, sizeof conf) >= 0 && !strcmp(conf, armed)) return 0;
    long long l = dl - (long long)time(NULL);
    return l > 0 ? (int)l : 0;
}

static int policy_save(jbd_t *j)
{
    char t[4096];
    return fw_policy_format(&fw_policy, t, sizeof t) < 0 || write_file(j->policyf, t, 0640) ? -1 : 0;
}

/* the sessions a policy change must keep: every established SSH one, and the caller's own (via) */
static int sessions(jbd_t *j, const char *via, fw_session_t *ss, int max)
{
    static char text[32768];
    char ifn[16][16], ad[16][46];
    int nif = 0, k = 0;
    struct ifaddrs *ia = NULL;
    if (!j->dry && !getifaddrs(&ia))
        for (struct ifaddrs *i = ia; i && nif < 16; i = i->ifa_next) {
            int f = i->ifa_addr ? i->ifa_addr->sa_family : 0;
            void *a = f == AF_INET ? (void *)&((struct sockaddr_in *)i->ifa_addr)->sin_addr
                    : f == AF_INET6 ? (void *)&((struct sockaddr_in6 *)i->ifa_addr)->sin6_addr : NULL;
            if (!a || !inet_ntop(f, a, ad[nif], sizeof ad[0])) continue;
            snprintf(ifn[nif++], sizeof ifn[0], "%.15s", i->ifa_name);
        }
    if (ia) freeifaddrs(ia);
    for (int v = 0; v < 2 && nif; v++)
        if (read_file(v ? "/proc/net/tcp6" : "/proc/net/tcp", text, sizeof text) >= 0)
            k += fw_ssh_sessions(text, ifn, ad, nif, ss + k, max - 1 - k);
    char zone[24], addr[64];
    int port;
    unsigned char b[16];
    if (via[0] && sscanf(via, "%23s %d %63s", zone, &port, addr) == 3 && fw_zone_find(zone) >= 0 && port > 0 && port < 65536 &&
        (inet_pton(AF_INET, addr, b) == 1 || inet_pton(AF_INET6, addr, b) == 1) && strlen(addr) < sizeof ss[0].src) {
        memset(&ss[k], 0, sizeof ss[k]);
        ss[k].zone = fw_zone_find(zone);
        ss[k].port = port;
        strcpy(ss[k].proto, "tcp");
        strcpy(ss[k++].src, addr);
    }
    return k;
}

/* fw allow|deny|unallow|<switch>: the change on a copy, refused if it would cut a session it now admits */
static int fw_policy_command(jbd_t *j, const ctl_cmd_t *c, char *r, size_t n)
{
    fw_policy_t q = fw_policy;
    char why[160];
    int id = 0;
    if (c->verb == CTL_FW_ALLOW && (id = fw_custom_add(&q, c->onoff, c->arg2, why, sizeof why)) < 0) return reply_err(r, n, why);
    if (c->verb == CTL_FW_UNALLOW && fw_custom_del(&q, c->num)) return reply_err(r, n, "no such custom rule");
    if (c->verb == CTL_FW_SWITCH) q.sw[c->num] = c->onoff;
    fw_session_t ss[17];
    int k = sessions(j, c->via, ss, 17);
    for (int i = 0; i < k; i++)
        if (fw_admits(&fw_policy, &ss[i]) && !fw_admits(&q, &ss[i])) {
            snprintf(why, sizeof why, "This would cut off your own connection via %s (%s, port %d) - use another route first",
                     fw_zone_label(ss[i].zone), ss[i].src, ss[i].port);
            return reply_err(r, n, why);
        }
    if (c->try_ && !j->try_until) {
        j->try_prev = fw_policy;
        j->try_until = (long long)time(NULL) + 300;
    }
    fw_policy = q;
    if (policy_save(j)) set_err(j, "cannot write %s", j->policyf);
    guard_load(j);
    if (!j->guard_ok) return reply_err(r, n, "firewall guard not loaded");
    if (id) snprintf(r, n, "OK %d", id);
    else snprintf(r, n, "OK");
    return 0;
}

static int fw_command(jbd_t *j, const ctl_cmd_t *c, char *r, size_t n)
{
    char cmd[512], out[512];
    int ftp = c->arg1[0] == 'f', bad = 0;
    if (c->verb == CTL_FW_ALLOW || c->verb == CTL_FW_UNALLOW || c->verb == CTL_FW_SWITCH)
        return fw_policy_command(j, c, r, n);
    if (c->verb == CTL_FW_SAFE) {
        struct passwd *pw = getpwnam("pi");
        if (j->peer_uid != 0 && (!pw || (int)pw->pw_uid != j->peer_uid))
            return reply_err(r, n, "safe mode is only for the Cardputer's own screen");
        if (!j->guard_ok) return reply_err(r, n, "firewall guard not loaded");
        if (fw_safe_cmd(c->num * 60, cmd, sizeof cmd) < 0 || nft(j, cmd, out, sizeof out))
            return reply_err(r, n, "firewall: nft failed");
        j->safe_until = (long long)time(NULL) + c->num * 60;
        fprintf(stderr, "jumpboxd: firewall safe mode: SSH and web open on every zone for %d min (uid %d)\n", c->num,
                j->peer_uid);
        fw_save(j);
        snprintf(r, n, "OK");
        return 0;
    }
    if (c->verb == CTL_FW_CONFIRM) {
        char armed[32];
        if (j->try_until) {   /* an opted-in try: kept */
            j->try_until = 0;
            snprintf(r, n, "OK");
            return 0;
        }
        if (!armed_left(j, armed, sizeof armed)) return reply_err(r, n, "nothing to confirm");
        if (write_file(j->conff, armed, 0644)) return reply_err(r, n, "cannot write fw-confirmed");
        snprintf(r, n, "OK");
        return 0;
    }
    if (c->verb == CTL_FW_UNBAN) {
        if (fw_unban_cmd(c->arg1, cmd, sizeof cmd) < 0) return reply_err(r, n, "expected an IPv4 or IPv6 address");
        if (nft(j, cmd, out, sizeof out)) {
            out[strcspn(out, "\n")] = 0;
            snprintf(cmd, sizeof cmd, "firewall: %.200s", out[0] ? out : "nft failed");
            return reply_err(r, n, cmd);
        }
        snprintf(r, n, "OK");
        return 0;
    }
    if (c->verb == CTL_FW_STATUS) {
        static char listing[32768];
        char armed[32];
        fw_nft_t t;
        long long tl = j->try_until - (long long)time(NULL);
        int al = armed_left(j, armed, sizeof armed);
        fw_state_t s = { j->guard_ok, ftp_left(j), j->ftp_ts, j->usbip, tl > al ? (int)tl : al, !access(j->holdf, F_OK),
                         safe_left(j) };
        if (nft(j, "list table " FW_TABLE, listing, sizeof listing) || fw_nft_parse(listing, &t)) memset(&t, 0, sizeof t);
        if (fw_status_format(&s, &t, &j->fwlog, j->now, r, n) < 0) return reply_err(r, n, "reply too long");
        return 0;
    }
    if (!j->guard_ok && c->verb == CTL_FW_OPEN) return reply_err(r, n, "firewall guard not loaded");
    switch (c->verb) {
    case CTL_FW_OPEN: {
        int secs = ftp ? c->num * 60 : FW_USBIP_TTL;
        bad = fw_open_cmd(c->arg1, secs, cmd, sizeof cmd) < 0 || nft(j, cmd, out, sizeof out);
        if (!bad && ftp && j->ftp_ts) bad = fw_open_cmd("ftp_ts", secs, cmd, sizeof cmd) < 0 || nft(j, cmd, out, sizeof out);
        if (!bad && ftp) j->ftp_until = (long long)time(NULL) + secs;
        if (!bad && !ftp) j->usbip = 1;
        break;
    }
    case CTL_FW_CLOSE:
        bad = nft(j, ftp ? "flush set " FW_TABLE " ftp; flush set " FW_TABLE " ftp_ts" : "flush set " FW_TABLE " usbip",
                  out, sizeof out);
        if (ftp) j->ftp_until = 0;   /* closed in our books either way: the element timeouts finish the job */
        else j->usbip = 0;
        break;
    case CTL_FW_FTP_TS: {
        int left = ftp_left(j);
        j->ftp_ts = c->onoff;
        if (c->onoff && left) bad = fw_open_cmd("ftp_ts", left, cmd, sizeof cmd) < 0 || nft(j, cmd, out, sizeof out);
        if (!c->onoff) bad = nft(j, "flush set " FW_TABLE " ftp_ts", out, sizeof out) != 0;
        break;
    }
    default: return reply_err(r, n, "unknown command");
    }
    fw_save(j);
    if (bad) {
        out[strcspn(out, "\n")] = 0;
        snprintf(cmd, sizeof cmd, "firewall: %.200s", out[0] ? out : "nft failed");
        return reply_err(r, n, cmd);
    }
    snprintf(r, n, "OK");
    return 0;
}

/* ---- the journal follower: sshd auth failures and the guard's drop log, for fw status ---- */

static void follow_stop(jbd_t *j)
{
    if (j->jfd < 0) return;
    kill(j->jpid, SIGKILL);
    while (waitpid(j->jpid, NULL, 0) < 0 && errno == EINTR) {}
    close(j->jfd);
    j->jfd = -1;
    j->jlen = 0;
}

static void follow(jbd_t *j)
{
    static const char jc[] = "/usr/bin/journalctl";
    if (j->jfd < 0) {
        int p[2];
        if (j->dry || j->now < j->j_retry || access(jc, X_OK) || pipe2(p, O_CLOEXEC)) return;
        j->j_retry = j->now + 30;   /* a follower that dies is started again, at most every 30 s */
        pid_t pid = fork();
        if (pid == 0) {
            int nul = open("/dev/null", O_RDWR);
            dup2(nul, 0);
            dup2(p[1], 1);
            dup2(nul, 2);
            signal(SIGPIPE, SIG_DFL);
            static char *const argv[] = { "journalctl", "-f", "-n", "0", "-q", "-o", "json",
                                          "--output-fields=MESSAGE,_SYSTEMD_UNIT,_TRANSPORT", "_TRANSPORT=kernel", "+",
                                          "SYSLOG_IDENTIFIER=sshd-session", "SYSLOG_IDENTIFIER=sshd", NULL };
            static char *const env[] = {"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C", NULL};
            execve(jc, argv, env);
            _exit(127);
        }
        close(p[1]);
        if (pid < 0) { close(p[0]); return; }
        fcntl(p[0], F_SETFL, O_NONBLOCK);
        j->jfd = p[0];
        j->jpid = pid;
        j->jlen = 0;
    }
    for (;;) {
        ssize_t r = read(j->jfd, j->jbuf + j->jlen, sizeof j->jbuf - 1 - j->jlen);
        if (r == 0 || (r < 0 && errno != EAGAIN && errno != EINTR)) { follow_stop(j); return; }
        if (r < 0) return;
        j->jlen += (size_t)r;
        j->jbuf[j->jlen] = 0;
        char *s = j->jbuf, *nl;
        while ((nl = strchr(s, '\n'))) {
            *nl = 0;
            fw_log_line(&j->fwlog, s, j->now);
            s = nl + 1;
        }
        j->jlen -= (size_t)(s - j->jbuf);
        memmove(j->jbuf, s, j->jlen);
        if (j->jlen == sizeof j->jbuf - 1) j->jlen = 0;   /* a line longer than the buffer: dropped */
    }
}

/* ---- checks ---- */

static void idle_off(jbd_t *j)
{
    int keep_routing = j->s.tailscale && j->env.have_tailscale();
    set_err(j, "no clients for %d min: %s off", j->s.idle_off_min, keep_routing ? "hotspot" : "everything");
    j->want_ap = 0;
    if (!keep_routing) j->want_routing = 0;
    save_last(j, 0, j->want_routing);
}

static void checks10(jbd_t *j)
{
    int link = j->env.wired_link(ETH);
    if (link && j->link == 0) j->reup = 1;
    if (link != j->link) j->inet_eth = 0, j->next60 = j->now;   /* a moved cable may be on a LAN now: no NAT onto it until a new probe, run now */
    if (!link) j->uplink_on = 0;   /* run again when the cable is back */
    j->link = link;
    int sta = j->env.station_channel(WLAN);
    if (sta != j->sta_chan) j->sta_since = j->now;
    j->sta_chan = sta;
    j->clients = j->env.clients(j->clients_list, sizeof j->clients_list);
    if (!j->ap_on || j->clients > 0) j->idle_since = j->now;
    else if (j->s.idle_off_min && j->now - j->idle_since >= j->s.idle_off_min * 60.0) idle_off(j);
    for (int i = 0; i < j->n_prof; i++) {
        char dev[24];
        dev_of(&j->prof[i], dev, sizeof dev);
        j->reach[i] = j->env.gw_reply(i, j->prof[i].gateway, dev);
    }
}

static int phone_hs_joined(jbd_t *j)
{
    return j->s.phone_hotspot[0] && !strcmp(lk_joined_uuid(j->lk), j->s.phone_hotspot);
}

/* the device kind k would use now, NULL if it can't. Ethernet: the cable in (routing on) and the probe answered, or the
 * cable alone when ethernet is the only uplink in the order */
static const char *usable(jbd_t *j, int k)
{
    switch (k) {
    case UL_ETH: return j->want_routing && j->link > 0 && (j->inet_eth || !strchr(j->s.uplink_order, ',')) ? ETH : NULL;
    case UL_WIFI: return j->sta_chan > 0 && !phone_hs_joined(j) ? WLAN : NULL;
    case UL_PHONE_HS: return j->sta_chan > 0 && phone_hs_joined(j) ? WLAN : NULL;
    default: return j->bt_up ? j->bnep : NULL;
    }
}

static int cur_kind(jbd_t *j)
{
    return j->uplink == ETH ? UL_ETH : j->uplink == j->bnep ? UL_PHONE_BT : !j->uplink ? -1
         : phone_hs_joined(j) ? UL_PHONE_HS : UL_WIFI;
}

/* every uplink device that is up, of a kind in the order: each gets NAT, since the default route follows
 * NetworkManager's metrics, not j->uplink. eth0 only as usable() says (internet, or ethernet the only kind): a device
 * LAN or mesh port with DHCP on eth0 never becomes reachable from the hotspot by itself */
static int up_devs(jbd_t *j, const char **d)
{
    int n = 0;
    if (usable(j, UL_ETH) && uplink_priority(j->s.uplink_order, UL_ETH) >= 0) d[n++] = ETH;   /* never a LAN without internet */
    if (usable(j, UL_WIFI) && uplink_priority(j->s.uplink_order, UL_WIFI) >= 0) d[n++] = WLAN;
    else if (usable(j, UL_PHONE_HS) && uplink_priority(j->s.uplink_order, UL_PHONE_HS) >= 0) d[n++] = WLAN;
    if (j->bt_up && uplink_priority(j->s.uplink_order, UL_PHONE_BT) >= 0) d[n++] = j->bnep;
    return n;
}

/* the phone-bt tether: the first bnep* in no bridge, "" none. jbweb-btd's NAP ports are bnep%d too, each with a
 * master (pan0), so with a laptop on cp0's Bluetooth network the tether may well be bnep1.
 * shortcut: a NAP port not yet enslaved reads as unbridged for a moment; the next 60 s look corrects it */
static void find_tether(char *out, size_t n)
{
    char p[260], m[300];
    glob_t g;
    out[0] = 0;
    snprintf(p, sizeof p, "%s/bnep*", net_dir);
    if (glob(p, 0, NULL, &g)) return;
    for (size_t i = 0; i < g.gl_pathc && !out[0]; i++) {
        const char *b = strrchr(g.gl_pathv[i], '/') + 1;
        snprintf(m, sizeof m, "%s/master", g.gl_pathv[i]);
        if (access(m, F_OK)) snprintf(out, n, "%s", b);   /* the ruleset checks the name (plans.c ifname_ok) */
    }
    globfree(&g);
}

/* the internet probes never block: env.internet returns -1 while connecting, so this resumes on later ticks */
static void checks60(jbd_t *j)
{
    /* eth0 only with routing: without it eth0.lock is not held and LanProbe may keep eth0 silent */
    int eth = j->want_routing && j->link > 0;
    if (j->inet_step <= 1) {
        if (!eth) j->env.internet(NULL);   /* the cable went (or routing off) mid-probe: drop it */
        int r = eth ? j->env.internet(ETH) : 0;
        j->inet_step = 1;
        if (r < 0) return;
        j->inet_eth = r;
        find_tether(j->bnep, sizeof j->bnep);
        j->bt_up = j->s.phone_bt[0] && j->bnep[0] && j->env.wired_link(j->bnep) > 0;
        j->uplink = NULL;   /* the highest kind in uplink_order that can be used now */
        for (int k = 0, bp = -1; k < UL_N; k++) {
            int p = uplink_priority(j->s.uplink_order, k);
            const char *d = p > bp ? usable(j, k) : NULL;
            if (d) j->uplink = d, bp = p;
        }
        j->inet_step = 2;
    }
    int r = j->uplink == ETH ? j->inet_eth : j->uplink ? j->env.internet(j->uplink) : 0;
    if (r < 0) return;
    j->internet = r;
    j->inet_step = 0;
}

/* ---- reach: one child at a time, its output read without blocking ---- */

static void reach_read(jbd_t *j)
{
    char b[512];
    ssize_t r;
    while ((r = read(j->rch.fd, b, sizeof b)) > 0) {   /* past REACH_OUT: drained and dropped */
        size_t k = (size_t)r < REACH_OUT - j->rch.len ? (size_t)r : REACH_OUT - j->rch.len;
        memcpy(j->rch.out + j->rch.len, b, k);
        j->rch.len += k;
    }
    if (r == 0 || (r < 0 && errno != EAGAIN && errno != EINTR)) {
        close(j->rch.fd);
        j->rch.fd = -1;
    }
}

/* kill a running child (cap reached, or close): failed */
static void reach_kill(jbd_t *j, const char *why)
{
    kill(j->rch.pid, SIGKILL);
    while (waitpid(j->rch.pid, NULL, 0) < 0 && errno == EINTR) {}   /* SIGKILLed: returns at once */
    if (j->rch.fd >= 0) close(j->rch.fd);
    j->rch.fd = -1;
    size_t l = strlen(why);
    if (j->rch.len + l <= REACH_OUT) { memcpy(j->rch.out + j->rch.len, why, l); j->rch.len += l; }
    j->rch.state = R_FAILED;
}

static void reach_poll(jbd_t *j)
{
    int st;
    if (j->rch.state != R_RUNNING) return;
    if (j->rch.fd >= 0) reach_read(j);
    pid_t w = j->rch.fd < 0 ? waitpid(j->rch.pid, &st, WNOHANG) : 0;
    if (w == j->rch.pid)
        j->rch.state = WIFEXITED(st) && !WEXITSTATUS(st) ? R_DONE : R_FAILED;
    else if (w < 0 && errno != EINTR)
        j->rch.state = R_FAILED;   /* reaped by someone else: unknown */
    else if (j->now >= j->rch.end)
        reach_kill(j, "stopped after 10 s\n");
}

static void autofind(jbd_t *j);
static void autojoin(jbd_t *j);
static void tether_keep(jbd_t *j);
static void phone_done(jbd_t *j);

void jbd_tick(jbd_t *j, double now)
{
    int tag, ok;
    char e[300];
    j->now = now;
    reach_poll(j);
    follow(j);
    if (now >= j->fw_next) {
        j->fw_next = now + 60;
        fw_sync(j);
    }
    if (j->try_until && time(NULL) >= j->try_until) {   /* an opted-in try nobody confirmed: the policy before it */
        j->try_until = 0;
        fw_policy = j->try_prev;
        if (policy_save(j)) set_err(j, "cannot write %s", j->policyf);
        guard_load(j);
        set_err(j, "firewall: the change on trial was not confirmed, so it was undone");
    }
    lk_set_via_wait(j->lk, j->s.via_wait);
    lk_set_uplink(j->lk, j->s.uplink_order, j->s.phone_hotspot, j->s.phone_bt);
    lk_set_wifi_order(j->lk, j->s.wifi_order);
    lk_tick(j->lk, now);
    autojoin(j);
    phone_done(j);
    tether_keep(j);
    /* wlan0 joined or left the phone's hotspot: its zone follows. Fail-closed: any change of wlan0's link makes the
     * joined uuid unknown (links.c net_watch, every second), so wlan0 is Wi-Fi again until NetworkManager is read.
     * fw_phone_wlan is the zone loaded: a load that fails leaves it, and fw_sync retries every 60 s, not every tick */
    if (phone_hs_joined(j) == fw_phone_wlan) j->zone_owed = 0;
    else if (!j->zone_owed) guard_load(j);
    if (j->busy && nc_poll(j->nc, &tag, &ok, e, sizeof e)) {
        j->busy = 0;
        on_done(j, tag, ok, e);
    }
    if ((j->want_ap || j->want_routing) && now >= j->next10) { j->next10 = now + 10; checks10(j); }
    if (!j->want_ap && !j->want_routing) {   /* off (maybe by checks10's idle-off): no network activity but tether_keep */
        if (j->inet_step) j->env.internet(NULL);
        j->inet_step = j->internet = j->sta_chan = j->clients = 0;
        j->clients_list[0] = 0;
        j->uplink = NULL;
        j->link = -1;   /* unknown, as at start */
        j->inet_eth = 0;
        j->next10 = j->next60 = j->af_next = now;   /* the checks run on the first tick once on */
    } else {
        if (now >= j->next60) {
            j->next60 = now + 60;
            j->env.internet(NULL);   /* a new round: nothing left from the last one */
            j->inet_step = 1;
            checks60(j);
        }
        else if (j->inet_step) checks60(j);
        if (j->s.autofind && !j->inet_step && now >= j->af_next) {   /* after a round: the uplink as now chosen */
            j->af_next = now + j->s.autofind_every;
            autofind(j);
        }
    }
    reconcile(j);
}

/* ---- commands ---- */

static int reply_err(char *r, size_t n, const char *why) { snprintf(r, n, "ERR %s", why); return -1; }

static int profile_add(jbd_t *j, const char *line, char *r, size_t n)
{
    lan_config_t *c = malloc(sizeof *c);
    char text[65536 + 300];
    int bad = c ? config_parse(line, c) : -1, len;
    if (!c) return reply_err(r, n, "out of memory");
    if (bad || c->n != 1) {
        c->errors[strcspn(c->errors, "\n")] = 0;
        snprintf(text, 256, "%.200s", bad ? c->errors : "not a profile line");
        free(c);
        return reply_err(r, n, text);
    }
    int exists = find_profile(j, c->p[0].name) >= 0;
    free(c);
    if (exists) return reply_err(r, n, "profile exists");
    if (j->cfg.n >= LAN_MAX_PROFILES) return reply_err(r, n, "too many profiles");
    len = read_file(j->profs, text, 65536);
    if (len < 0 && errno != ENOENT) return reply_err(r, n, "cannot read profiles.conf");
    if (len < 0) len = 0;
    snprintf(text + len, sizeof text - len, "%s%s\n", len && text[len - 1] != '\n' ? "\n" : "", line);
    if (write_file(j->profs, text, 0640)) return reply_err(r, n, "cannot write profiles.conf");
    load_profiles(j);
    return 0;
}

static int profile_del(jbd_t *j, const char *name, char *r, size_t n)
{
    char text[65536], out[65536];
    size_t o = 0;
    if (find_profile(j, name) < 0) return reply_err(r, n, "no such profile");
    if (is_active(j, name)) return reply_err(r, n, "turn it off first");
    if (read_file(j->profs, text, sizeof text) < 0) return reply_err(r, n, "cannot read profiles.conf");
    for (char *l = text; *l;) {
        size_t len = strcspn(l, "\n"), w = strspn(l, " \t"), t = strcspn(l + w, " \t\r\n#");
        int drop = t == strlen(name) && !strncmp(l + w, name, t);
        len += l[len] == '\n';
        if (!drop) { memcpy(out + o, l, len); o += len; }
        l += len;
    }
    out[o] = 0;
    if (write_file(j->profs, out, 0640)) return reply_err(r, n, "cannot write profiles.conf");
    load_profiles(j);
    return 0;
}

/* every <cpufreq>/policyN/scaling_governor (group jumpbox 0664 via the package's tmpfiles rule). Not journaled:
 * a persistent setting. 0 ok, -1 none found or a write failed. A dry run without a test dir writes nothing. */
static int apply_governor(jbd_t *j, const char *gov)
{
    char pat[260];
    glob_t g;
    int bad = 0;
    if (!cpufreq_dir[0] && j->dry) return 0;
    snprintf(pat, sizeof pat, "%s/policy*/scaling_governor", cpufreq_dir[0] ? cpufreq_dir : "/sys/devices/system/cpu/cpufreq");
    if (glob(pat, 0, NULL, &g)) return -1;
    char v[24];
    int l = snprintf(v, sizeof v, "%s\n", gov);
    for (size_t i = 0; i < g.gl_pathc; i++) {
        int fd = open(g.gl_pathv[i], O_WRONLY | O_CLOEXEC | O_NOFOLLOW | O_TRUNC);
        /* one write(): sysfs runs store() once per write, and a lone "\n" store is -EINVAL */
        bad |= fd < 0 || (gov_writes++, write(fd, v, (size_t)l)) != l;
        if (fd >= 0) bad |= close(fd) != 0;
    }
    globfree(&g);
    return bad ? -1 : 0;
}

static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static void b64_enc(const unsigned char *in, size_t n, char *out)
{
    for (size_t i = 0; i < n; i += 3) {
        unsigned long v = (unsigned long)in[i] << 16 | (i + 1 < n ? (unsigned long)in[i + 1] << 8 : 0) | (i + 2 < n ? in[i + 2] : 0);
        *out++ = B64[v >> 18];
        *out++ = B64[v >> 12 & 63];
        *out++ = i + 1 < n ? B64[v >> 6 & 63] : '=';
        *out++ = i + 2 < n ? B64[v & 63] : '=';
    }
    *out = 0;
}

/* strict: groups of 4, '=' only as the last one or two characters. Bytes written, -1 if malformed */
static int b64_dec(const char *in, unsigned char *out)
{
    size_t l = strlen(in), o = 0;
    if (l % 4) return -1;
    for (size_t i = 0; i < l; i += 4) {
        unsigned long v = 0;
        int pad = 0;
        for (int k = 0; k < 4; k++) {
            const char *p = in[i + k] ? strchr(B64, in[i + k]) : NULL;
            if (in[i + k] == '=' && i + 4 == l && k >= 2) pad++;
            else if (pad || !p) return -1;
            v = v << 6 | (p ? (unsigned long)(p - B64) : 0);
        }
        out[o++] = (unsigned char)(v >> 16);
        if (pad < 2) out[o++] = (unsigned char)(v >> 8);
        if (pad < 1) out[o++] = (unsigned char)v;
    }
    return (int)o;
}

static int reach_start(jbd_t *j, const ctl_cmd_t *c, char *r, size_t n)
{
    char dev[24];
    int fd = -1;
    if (j->rch.state == R_RUNNING) return reply_err(r, n, "busy");
    if (!c->arg1[0]) {
        if (!j->uplink) return reply_err(r, n, "no uplink");
        snprintf(dev, sizeof dev, "%s", j->uplink);
    } else {
        int a = applied_idx(j, c->arg1);
        if (a < 0) return reply_err(r, n, "profile not up");
        dev_of(&j->prof[a], dev, sizeof dev);
    }
    if (!j->env.reach) return reply_err(r, n, "reach not available");
    int pid = j->env.reach(c->onoff, c->arg2, dev, &fd);
    if (pid <= 0) return reply_err(r, n, "cannot start");
    j->rch.id++;
    j->rch.state = R_RUNNING;
    j->rch.pid = pid;
    j->rch.fd = fd;
    j->rch.end = j->now + REACH_SECS;
    j->rch.len = 0;
    snprintf(r, n, "OK id=%d", j->rch.id);
    return 0;
}

static int reach_get(jbd_t *j, int id, char *r, size_t n)
{
    static const char *const st[] = { "", "running", "done", "failed" };
    char b[REACH_OUT / 3 * 4 + 8];
    if (!id || id != j->rch.id || j->rch.state == R_NONE) return reply_err(r, n, "no such reach");
    if (j->rch.fd >= 0) reach_read(j);
    b64_enc((const unsigned char *)j->rch.out, j->rch.len, b);
    snprintf(r, n, "OK state=%s out=%s", st[j->rch.state], b);
    return 0;
}

/* "[settings]\n<jumpbox.conf>[profiles]\n<profiles.conf verbatim>". Length, or -1 */
static int export_blob(jbd_t *j, char *buf, size_t n)
{
    int l = snprintf(buf, n, "[settings]\n"), k = jb_settings_format(&j->s, buf + l, n - (size_t)l);
    if (k < 0) return -1;
    l += k;
    l += snprintf(buf + l, n - (size_t)l, "[profiles]\n");
    k = read_file(j->profs, buf + l, n - (size_t)l - 1);
    if (k < 0 && errno != ENOENT) return -1;
    if (k > 0) {
        l += k;
        if (buf[l - 1] != '\n') buf[l++] = '\n', buf[l] = 0;
    }
    return l;
}

static int export_chunk(jbd_t *j, size_t off, char *r, size_t n)
{
    /* offset 0 takes a snapshot; later offsets read it, so a change between chunks cannot tear the backup */
    static char blob[IMPORT_MAX + 1024];
    static int total = -1;
    char b[EXPORT_CHUNK / 3 * 4 + 8];
    if (!off && (total = export_blob(j, blob, sizeof blob)) < 0) return reply_err(r, n, "cannot read the settings or profiles");
    if (total < 0) return reply_err(r, n, "export 0 first");
    if (off > (size_t)total) return reply_err(r, n, "offset past the end");
    size_t k = (size_t)total - off < EXPORT_CHUNK ? (size_t)total - off : EXPORT_CHUNK;
    b64_enc((const unsigned char *)blob + off, k, b);
    snprintf(r, n, "OK total=%d data=%s", total, b);
    return 0;
}

static int import_chunk(jbd_t *j, const char *b64, char *r, size_t n)
{
    unsigned char b[CTL_IMPORT_CHUNK_B64];
    if (!j->imp_on) return reply_err(r, n, "no import in progress (import begin)");
    int k = b64_dec(b64, b);
    if (k < 0 || j->imp_len + (size_t)k > IMPORT_MAX) {
        j->imp_on = 0;   /* a partial blob is never committed */
        return reply_err(r, n, k < 0 ? "bad base64" : "import too large (64 KB max)");
    }
    memcpy(j->imp + j->imp_len, b, (size_t)k);
    j->imp_len += (size_t)k;
    return 0;
}

/* the blob checked line by line with jb_settings_parse and config_parse (as set and profile add); written only
 * if all of it is valid. Off only: nothing applied changes under a running hotspot or VLAN */
static int import_commit(jbd_t *j, char *r, size_t n)
{
    static char profs[IMPORT_MAX + 1], old[IMPORT_MAX + 1];
    char why[300], names[LAN_MAX_PROFILES][24], keep[LAN_MAX_PROFILES][24];
    int sec = 0, seen = 0, np = 0, line = 1, nk;
    size_t pl = 0;
    jb_settings_t t = j->s;
    lan_config_t *c;
    if (!j->imp_on) return reply_err(r, n, "no import in progress (import begin)");
    j->imp_on = 0;
    if (j->want_ap || j->want_routing || j->busy) return reply_err(r, n, "turn JumpBox off first");
    if (!(c = malloc(sizeof *c))) return reply_err(r, n, "out of memory");
    j->imp[j->imp_len] = 0;
    why[0] = 0;
    for (const char *p = j->imp; *p && !why[0]; line++) {
        char buf[1024];   /* wifi_order: about 600 bytes */
        size_t len = strcspn(p, "\n");
        const char *nx = p + len + (p[len] == '\n');
        if (len && p[len - 1] == '\r') len--;
        if (len >= sizeof buf) { snprintf(why, sizeof why, "%d: line too long", line); break; }
        memcpy(buf, p, len);
        buf[len] = 0;
        p = nx;
        for (size_t i = 0; i < len; i++)
            if (((unsigned char)buf[i] < 0x20 && buf[i] != '\t') || buf[i] == 0x7f)
                snprintf(why, sizeof why, "%d: control character", line);
        if (why[0]) break;
        if (!strcmp(buf, "[settings]") || !strcmp(buf, "[profiles]")) {
            sec = buf[1] == 's' ? 1 : 2;
            seen |= sec;
            continue;
        }
        if (sec == 2) {   /* as profile add: one line through LanProbe's parser, plus the name and count rules */
            if (config_parse(buf, c)) {
                c->errors[strcspn(c->errors, "\n")] = 0;
                const char *e = strncmp(c->errors, "line 1: ", 8) ? c->errors : c->errors + 8;
                snprintf(why, sizeof why, "%d: %.200s", line, e);
                break;
            }
            if (c->n == 1) {
                for (int i = 0; i < np; i++)
                    if (!strcmp(names[i], c->p[0].name)) snprintf(why, sizeof why, "%d: profile exists", line);
                if (!why[0] && np >= LAN_MAX_PROFILES) snprintf(why, sizeof why, "%d: too many profiles", line);
                if (why[0]) break;
                snprintf(names[np++], sizeof names[0], "%s", c->p[0].name);
            }
            pl += (size_t)snprintf(profs + pl, sizeof profs - pl, "%s\n", buf);
            continue;
        }
        const char *k = buf + strspn(buf, " \t");
        if (!*k || *k == '#') continue;
        if (!sec) { snprintf(why, sizeof why, "%d: expected [settings] or [profiles]", line); break; }
        if (jb_settings_parse(buf, &t, why, sizeof why)) {   /* "line 1: <reason>" */
            char e[sizeof why];
            snprintf(e, sizeof e, "%s", strncmp(why, "line 1: ", 8) ? why : why + 8);
            snprintf(why, sizeof why, "%d: %.250s", line, e);
        }
    }
    free(c);
    if (!why[0] && strlen(j->imp) != j->imp_len) snprintf(why, sizeof why, "%d: control character", line);
    if (!why[0] && !(seen & 1)) snprintf(why, sizeof why, "missing [settings] section");
    if (!why[0] && !(seen & 2)) snprintf(why, sizeof why, "missing [profiles] section");
    if (why[0]) return reply_err(r, n, why);

    /* apply: governor, then profiles.conf, then jumpbox.conf; a later failure puts the earlier ones back */
    t.wifi_radio = j->s.wifi_radio;   /* only the radio verb changes these: the radios themselves are untouched */
    t.bt_radio = j->s.bt_radio;
    int had = read_file(j->profs, old, sizeof old), gov = strcmp(t.cpu_governor, j->s.cpu_governor) != 0;
    if (had < 0 && errno != ENOENT) return reply_err(r, n, "cannot read profiles.conf");
    if (gov && apply_governor(j, t.cpu_governor)) {
        apply_governor(j, j->s.cpu_governor);   /* a partial write across policies */
        return reply_err(r, n, "cannot write the CPU governor");
    }
    int bad = write_file(j->profs, profs, 0640) ? 1 : save_settings(j, &t) ? 2 : 0;
    if (bad) {
        if (bad == 2 && (had >= 0 ? write_file(j->profs, old, 0640) : unlink(j->profs)))
            set_err(j, "import: profiles.conf not restored");
        if (gov && apply_governor(j, j->s.cpu_governor)) set_err(j, "import: cpu_governor not restored");
        return reply_err(r, n, bad == 1 ? "cannot write profiles.conf" : "cannot save settings");
    }
    if (t.wlan_powersave != j->s.wlan_powersave) j->wps_owed = 1;
    j->s = t;
    load_profiles(j);
    /* the remembered active set, checked again against the new profiles and subnet */
    nk = j->n_active;
    memcpy(keep, j->active, sizeof keep);
    j->n_active = 0;
    for (int i = 0; i < nk; i++)
        if (activate(j, keep[i], why, sizeof why)) set_err(j, "import: profile %s dropped: %s", keep[i], why);
    save_last(j, j->want_ap, j->want_routing);
    return 0;
}

static void if_v4(const char *name, char *out, size_t n);

/* the USB device port: '1' cabled to a host (a UDC is "configured"), '0' a UDC but no host, '-' no UDC */
static char usb_state(void)
{
    char p[260], b[32];
    glob_t g;
    char st = '-';
    snprintf(p, sizeof p, "%s/*/state", udc_dir);
    if (glob(p, 0, NULL, &g)) return st;
    for (size_t i = 0; i < g.gl_pathc && st != '1'; i++) {
        FILE *f = fopen(g.gl_pathv[i], "r");
        st = '0';
        if (f && fgets(b, sizeof b, f) && !strncmp(b, "configured", 10)) st = '1';
        if (f) fclose(f);
    }
    globfree(&g);
    return st;
}

static int status(jbd_t *j, char *r, size_t n)
{
    char hs[16] = "";
    if (phone_hs_joined(j)) if_v4(WLAN, hs, sizeof hs);
    char profs[LAN_MAX_PROFILES * 64] = "-";
    size_t l = 0;
    for (int i = 0; i < j->n_active; i++) {
        int idx = find_profile(j, j->active[i]), a = applied_idx(j, j->active[i]);
        if (idx < 0) continue;
        if (l) profs[l++] = ',';
        l += put_profile(profs + l, sizeof profs - l, &j->cfg.p[idx], a >= 0 && j->reach[a] ? "up" : "down");
    }
    const char *ts = !j->s.tailscale ? "off" : j->env.have_tailscale() ? "on" : "missing";
    snprintf(r, n, "OK ap=%d routing=%d busy=%d ssid=%s channel=%d clients=%d uplink=%s internet=%d tailscale=%s "
                   "profiles=%s clients_list=%s phone_bt=%s phone_hs=%s usb=%c wifi_radio=%d bt_radio=%d err=%s",
             j->want_ap, j->want_routing, j->busy, j->s.ssid, j->ap_on ? j->ap_chan : 0, j->ap_on ? j->clients : 0,
             j->uplink == ETH ? "wired" : j->uplink ? ul_ids[cur_kind(j)] : "none", j->internet, ts, profs,
             j->ap_on && j->clients_list[0] ? j->clients_list : "-", j->bt_addr[0] ? j->bt_addr : "-", hs[0] ? hs : "-", usb_state(), j->s.wifi_radio, j->s.bt_radio, j->err[0] ? j->err : "-");
    return 0;
}

static int set_key(jbd_t *j, const char *key, const char *val, char *r, size_t n)
{
    jb_settings_t t = j->s;
    char why[128];
    if (!strcmp(key, "wifi_radio") || !strcmp(key, "bt_radio")) return reply_err(r, n, "use radio wifi|bt on|off");
    if (!strcmp(key, "wifi_order")) return reply_err(r, n, "use wifi order");
    if (!strcmp(key, "bt_pref")) return reply_err(r, n, "use bt pref");
    /* ctl cannot carry an empty value: "-" clears phone_bt / phone_hotspot / tabs / web_name and resets uplink_order */
    if (!strcmp(val, "-") && (!strcmp(key, "phone_bt") || !strcmp(key, "phone_hotspot") || !strcmp(key, "uplink_order") || !strcmp(key, "tabs") ||
                              !strcmp(key, "web_name")))
        val = "";
    if (jb_settings_set(&t, key, val, why, sizeof why)) return reply_err(r, n, why);
    for (int i = 0; i < j->n_active && strcmp(t.subnet, j->s.subnet); i++) {
        int idx = find_profile(j, j->active[i]);
        char net[32];
        if (idx < 0 || j->cfg.p[idx].dhcp) continue;
        snprintf(net, sizeof net, "%s/%d", j->cfg.p[idx].addr, j->cfg.p[idx].prefix);
        if (subnet_overlaps(net, t.subnet) != 0) {
            snprintf(why, sizeof why, "subnet overlaps profile %s", j->active[i]);
            return reply_err(r, n, why);
        }
    }
    if (!strcmp(key, "uplink"))   /* the old key: the order follows it, as for an old jumpbox.conf */
        strcpy(t.uplink_order, t.uplink == JB_UPLINK_WIRED ? "ethernet" : t.uplink == JB_UPLINK_WIFI ? "wifi" : JB_UPLINK_IDS);
    for (int i = 0; i < j->n_active && uplink_priority(t.uplink_order, UL_ETH) >= 0; i++) {
        int idx = find_profile(j, j->active[i]);
        if (idx >= 0 && !j->cfg.p[idx].vlan && !j->cfg.p[idx].dhcp)
            return reply_err(r, n, "native static profile conflicts with the wired uplink");
    }
    if (!strcmp(key, "cpu_governor") && apply_governor(j, t.cpu_governor))
        return reply_err(r, n, "cannot write the CPU governor");
    if (save_settings(j, &t)) return reply_err(r, n, "cannot save settings");
    j->s = t;
    if (!strcmp(key, "uplink") || !strcmp(key, "uplink_order")) j->next60 = j->now;   /* choose again at the next tick */
    if (!strcmp(key, "wlan_powersave")) j->wps_owed = 1;
    return 0;
}

static int get_key(jbd_t *j, const char *key, char *r, size_t n)
{
    char buf[2048], k[sizeof ((ctl_cmd_t *)0)->arg1 + 2];   /* newline, key (max 63), "=", NUL */
    if (jb_settings_format(&j->s, buf + 1, sizeof buf - 1) < 0) return reply_err(r, n, "settings");
    buf[0] = '\n';
    snprintf(k, sizeof k, "\n%s=", key);
    const char *p = strstr(buf, k);
    if (!p) return reply_err(r, n, "unknown key");
    p += strlen(k);
    if ((!*p || *p == '\n') && (!strcmp(key, "phone_bt") || !strcmp(key, "phone_hotspot") || !strcmp(key, "tabs") ||
                                 !strcmp(key, "wifi_order") || !strcmp(key, "bt_pref") || !strcmp(key, "web_name")))
        p = "-";   /* only these: jbweb reads ssid/psk verbatim; tabs "-" = unset, every available tab */
    snprintf(r, n, "OK %.*s", (int)strcspn(p, "\n"), p);
    return 0;
}

/* ---- the uplink checker (uplink.h): NetworkManager joins, jumpboxd only goes back up the order ---- */

static int test_ssh = -1;   /* tests: SSH sessions instead of /proc/net/tcp */
#ifdef JB_TESTS
void jbd_test_ssh(int n) { test_ssh = n; }
#endif

/* uuid's place in wifi_order, 0 top; 16 (below every listed one) when not listed */
static int wifi_rank(const jbd_t *j, const char *uuid)
{
    const char *p = strstr(j->s.wifi_order, uuid);
    return uuid[0] && p ? (int)(p - j->s.wifi_order) / 37 : 16;   /* 36-character uuids, comma separated */
}

static int is_phone_hs(const jbd_t *j, const lk_net_t *w)
{
    return j->s.phone_hotspot[0] && !strcmp(w->uuid, j->s.phone_hotspot);
}

/* the saved network to join for kind (wifi: any but the phone's hotspot), the strongest in range; with wifi_order set,
 * wifi: the best-ranked autoconnect one in range (auto-join agrees). any: else one out of range too. NULL none */
static const char *wifi_target(jbd_t *j, int kind, int any)
{
    int n;
    const lk_net_t *w = lk_nets(j->lk, &n), *best = NULL;
    for (int i = 0; kind == UL_WIFI && j->s.wifi_order[0] && i < n; i++) {
        int d = best ? wifi_rank(j, w[i].uuid) - wifi_rank(j, best->uuid) : -1;   /* unlisted ones: the strongest */
        if (!is_phone_hs(j, &w[i]) && w[i].signal >= 0 && w[i].autoconnect && (d < 0 || (!d && w[i].signal > best->signal)))
            best = &w[i];
    }
    if (best) return best->ssid;
    for (int i = 0; i < n; i++) {
        int hs = j->s.phone_hotspot[0] && !strcmp(w[i].uuid, j->s.phone_hotspot);
        if (hs == (kind == UL_PHONE_HS) && (any || w[i].signal >= 0) && (!best || w[i].signal > best->signal)) best = &w[i];
    }
    return best ? best->ssid : NULL;
}

/* what keeps the link in use now (the idle rule's counts) */
static void busy_read(jbd_t *j)
{
    fw_session_t ss[17];
    j->ub.ssh = test_ssh >= 0 ? test_ssh : sessions(j, "", ss, 17);
    j->ub.usbip = j->usbip;
    j->ub.clients = j->ap_on ? j->clients : 0;
}

static ul_action_t uplink_state(jbd_t *j, ul_state_t *s, char *what, size_t wn)
{
    unsigned in = 0;
    for (int k = 0; k < UL_N; k++)   /* Wi-Fi kinds: in the last scan list. shortcut: phone-bt only once its bnep is up
                                        (no cheap presence check); a Bluetooth inquiry if the checker must find it */
        if (k == UL_WIFI || k == UL_PHONE_HS ? j->s.wifi_radio && wifi_target(j, k, 0) != NULL
            : k == UL_PHONE_BT ? j->s.bt_radio && usable(j, k) != NULL : usable(j, k) != NULL) in |= 1u << k;
    busy_read(j);
    *s = (ul_state_t){ j->s.uplink_order, cur_kind(j), in, uplink_idle(&j->ub, (time_t)j->now, what, wn),
                       j->s.autofind_preempt, j->s.autofind, what };
    return uplink_decide(s);
}

/* store a phone setting ("" clears it); 0, -1 with why */
static int phone_store(jbd_t *j, const char *key, const char *val, char *why, size_t wn)
{
    jb_settings_t t = j->s;
    if (jb_settings_set(&t, key, val, why, wn)) return -1;
    if (save_settings(j, &t)) return snprintf(why, wn, "cannot save settings"), -1;
    j->s = t;
    return 0;
}

static int run_command(jbd_t *j, const ctl_cmd_t *c, char *r, size_t n);

/* Bluetooth on/off: rfkill soft block (1 = blocked) of every bluetooth adapter (an off one already blocked is left as
 * it is). The number found, or -1 with why */
static int bt_rfkill(int on, char *why, size_t wn)
{
    char pat[260], b[32], path[300];
    glob_t g;
    int found = 0;
    snprintf(pat, sizeof pat, "%s/rfkill*/type", rfkill_dir[0] ? rfkill_dir : "/sys/class/rfkill");
    if (glob(pat, 0, NULL, &g)) return 0;
    for (size_t i = 0; i < g.gl_pathc; i++) {
        FILE *f = fopen(g.gl_pathv[i], "r");
        int bt = f && fgets(b, sizeof b, f) && !strncmp(b, "bluetooth", 9);
        if (f) fclose(f);
        if (!bt) continue;
        snprintf(path, sizeof path, "%.*ssoft", (int)(strlen(g.gl_pathv[i]) - 4), g.gl_pathv[i]);
        if (!on && (f = fopen(path, "r"))) {
            int blocked = fgets(b, sizeof b, f) && b[0] == '1';
            fclose(f);
            if (blocked) {
                found++;
                continue;
            }
        }
        f = fopen(path, "w");
        if (!f || fputs(on ? "0" : "1", f) == EOF || fclose(f) == EOF) {
            snprintf(why, wn, "cannot write %s: %s", path, strerror(errno));
            globfree(&g);
            return -1;
        }
        found++;
    }
    globfree(&g);
    return found;
}

/* nmcli radio wifi on|off; 0, or -1 with its text in why */
static int wifi_rfkill(jbd_t *j, int on, char *why, size_t wn)
{
    char *argv[] = { "nmcli", "radio", "wifi", on ? "on" : "off", NULL };
    if (!fw_exec(j, argv, why, wn)) return 0;
    why[strcspn(why, "\n")] = 0;
    if (!why[0]) snprintf(why, wn, "nmcli radio wifi %s failed", argv[3]);
    return -1;
}

/* radio wifi|bt on|off: the radio first, the setting only once it worked. Off kept across restarts (jbd_open) */
static int radio_command(jbd_t *j, const ctl_cmd_t *c, char *r, size_t n)
{
    int wifi = !strcmp(c->arg1, "wifi"), off_too = 0;
    char why[200];
    if (wifi && !c->onoff && j->want_ap) {   /* the hotspot cannot run without the radio */
        ctl_cmd_t o = { .verb = CTL_OFF };
        run_command(j, &o, r, n);
        off_too = 1;
    }
    if (wifi) {
        if (wifi_rfkill(j, c->onoff, why, sizeof why)) return reply_err(r, n, why);
    } else {
        int found = bt_rfkill(c->onoff, why, sizeof why);
        if (found < 0) return reply_err(r, n, why);
        if (!found) return reply_err(r, n, "no Bluetooth adapter");
    }
    if (phone_store(j, wifi ? "wifi_radio" : "bt_radio", c->onoff ? "1" : "0", why, sizeof why)) return reply_err(r, n, why);
    snprintf(r, n, off_too ? "OK the hotspot is off too" : "OK");
    return 0;
}

/* the phone verbs: nmcli through the links. Forget clears the setting at once; a new uuid or MAC is stored only once
 * nmcli succeeded (phone_done, at the tick) */
static int phone_cmd(jbd_t *j, const ctl_cmd_t *c, char *r, size_t n)
{
    int bt = c->verb == CTL_PHONE_BT || (c->verb == CTL_PHONE_FORGET && !strcmp(c->arg1, "bt"));
    char why[128];
    if (c->verb == CTL_PHONE_BT && !j->s.bt_radio) return reply_err(r, n, "Bluetooth is off");
    if (lk_phone(j->lk, c, bt ? j->s.phone_bt : j->s.phone_hotspot, r, n)) return -1;
    char mac[18];
    snprintf(mac, sizeof mac, "%s", j->s.phone_bt);
    if (c->verb == CTL_PHONE_FORGET && phone_store(j, bt ? "phone_bt" : "phone_hotspot", "", why, sizeof why))
        return reply_err(r, n, why);
    if (c->verb == CTL_PHONE_FORGET && bt && mac[0]) {   /* and off the preferred list */
        char o[sizeof j->s.bt_pref] = "";
        for (const char *p = j->s.bt_pref; *p; p += 19 + (p[19] == ','))
            if (strncmp(p, mac, 17)) snprintf(o + strlen(o), sizeof o - strlen(o), "%s%.19s", o[0] ? "," : "", p);
        if (phone_store(j, "bt_pref", o, why, sizeof why)) return reply_err(r, n, why);
    }
    return 0;
}

static void phone_done(jbd_t *j)
{
    char key[16], id[40], why[128];
    if (lk_phone_done(j->lk, key, id) != 1) return;
    if (phone_store(j, key, id, why, sizeof why)) return set_err(j, "%s: %s", key, why);
    if (!strcmp(key, "phone_bt") && !strstr(j->s.bt_pref, id)) {   /* a phone not on the list yet: added, on */
        char o[sizeof j->s.bt_pref + 20];
        snprintf(o, sizeof o, "%s%s%.17s:1", j->s.bt_pref, j->s.bt_pref[0] ? "," : "", id);
        if (phone_store(j, "bt_pref", o, why, sizeof why)) set_err(j, "bt_pref: %s", why);
    }
}

/* `uplink try` and the checker's switch: the same joins as the Wi-Fi page */
static int uplink_join(jbd_t *j, int kind, char *r, size_t n)
{
    if (kind == UL_ETH) return usable(j, UL_ETH) ? (snprintf(r, n, "OK"), 0) : reply_err(r, n, "ethernet: no cable or no internet on it");
    if (kind == UL_PHONE_BT && !j->s.bt_radio) return reply_err(r, n, "Bluetooth is off");
    if (kind != UL_PHONE_BT && !j->s.wifi_radio) return reply_err(r, n, "Wi-Fi is off");
    if (kind == UL_PHONE_BT) return j->s.phone_bt[0] ? lk_phone_bt_up(j->lk, r, n) : reply_err(r, n, "no phone set up for Bluetooth");
    if (kind == UL_PHONE_HS && !j->s.phone_hotspot[0]) return reply_err(r, n, "no phone hotspot set up");
    const char *ssid = wifi_target(j, kind, 1);
    if (!ssid) return reply_err(r, n, kind == UL_WIFI ? "no saved Wi-Fi network" : "the phone hotspot profile is not saved");
    ctl_cmd_t c = { .verb = CTL_WIFI_CONNECT };
    snprintf(c.arg1, sizeof c.arg1, "%s", ssid);
    return lk_command(j->lk, &c, r, n);
}

/* the phone's Bluetooth tether is a way in (the phone zone), JumpBox on or off: with auto-find on it is rejoined
 * whenever it is missing, whatever the uplink (its route metric keeps it below). A phone not offering it costs a 15 s
 * try: 60 s apart, doubling to 10 min */
static void if_v4(const char *name, char *out, size_t n)
{
    struct ifaddrs *ia = NULL;
    out[0] = 0;
    if (getifaddrs(&ia)) return;
    for (struct ifaddrs *i = ia; i && !out[0]; i = i->ifa_next)
        if (i->ifa_addr && i->ifa_addr->sa_family == AF_INET && !strcmp(i->ifa_name, name))
            inet_ntop(AF_INET, &((struct sockaddr_in *)i->ifa_addr)->sin_addr, out, n);
    freeifaddrs(ia);
}

/* the nth bt_pref entry with auto 1: its MAC in mac (>= 18), *last 1 when no later one has auto 1 */
static int bt_cand(const jbd_t *j, int n, char *mac, int *last)
{
    for (const char *p = j->s.bt_pref; *p; p += 19 + (p[19] == ','))
        if (p[18] == '1' && !n--) {
            memcpy(mac, p, 17), mac[17] = 0;
            *last = 1;
            for (const char *q = p + 19 + (p[19] == ','); *q; q += 19 + (q[19] == ','))
                if (q[18] == '1') *last = 0;
            return 1;
        }
    return 0;
}

/* with bt_autojoin on (and Bluetooth), the candidates of bt_pref in order: a phone other than phone_bt is set first
 * (`phone bt`, stored by phone_done), the up comes at the next look; the next candidate 20 s after an up, and after the
 * last the wait. Never while a tether is up */
static void tether_keep(jbd_t *j)
{
    char b[16], r[160], mac[18];
    int last;
    if (j->now < j->bt_look) return;
    j->bt_look = j->now + 5;
    /* Bluetooth off: an adapter that came up after open (UART attach at boot) or was unblocked behind our back is
     * blocked again, quietly (open reports a failure; bt_radio 1 is never touched) */
    if (!j->s.bt_radio && (!rfkill_dir[0] ? !j->dry : 1)) bt_rfkill(0, r, sizeof r);
    find_tether(b, sizeof b);   /* the address shows whenever a tether is up (the screens: "open http://<it>:8780") */
    if (b[0] && j->s.phone_bt[0]) if_v4(b, j->bt_addr, sizeof j->bt_addr);
    else j->bt_addr[0] = 0;
    if (!j->s.bt_autojoin || !j->s.bt_pref[0] || !j->s.bt_radio || (b[0] && j->env.wired_link(b) > 0)) {   /* off, or joined */
        j->bt_wait = 0, j->bt_next = 0, j->bt_idx = 0, j->bt_set = 0, j->bt_busy = 0;
        return;
    }
    if (j->now < j->bt_next) return;
    if (!bt_cand(j, j->bt_idx, mac, &last) && (j->bt_idx = 0, !bt_cand(j, 0, mac, &last))) return;
    snprintf(j->bt_name, sizeof j->bt_name, "%s", mac);
    if (strcmp(mac, j->s.phone_bt)) {
        /* one NetworkManager profile (BT_CON) for the phone tether: each candidate re-points it, so phone_bt follows */
        if (!j->bt_set) {
            ctl_cmd_t c = { .verb = CTL_PHONE_BT };
            snprintf(c.arg1, sizeof c.arg1, "%s", mac);
            if (!lk_phone(j->lk, &c, j->s.phone_bt, r, sizeof r)) j->bt_set = 1, j->bt_due = j->now + 30;
            j->bt_next = j->now + 5;   /* busy: soon; started: the up at the next look */
            return;
        }
        if (j->now < j->bt_due) {   /* phone_done has not stored it yet */
            j->bt_next = j->now + 5;
            return;
        }
        j->bt_set = 0;   /* nmcli failed to save it: on to the next */
    } else {
        j->bt_set = 0;
        if (lk_phone_bt_up(j->lk, r, sizeof r)) {   /* NetworkManager busy: soon */
            j->bt_next = j->now + 5;
            return;
        }
        j->bt_busy = j->now + 15;
    }
    if (!last) {
        j->bt_idx++, j->bt_next = j->now + 20;
        return;
    }
    j->bt_idx = 0;
    j->bt_wait = !j->bt_wait ? 60 : j->bt_wait >= 300 ? 600 : 2 * j->bt_wait;
    j->bt_next = j->now + j->bt_wait;
}

#define AF_HOLD 300   /* s after a switch before the next: a join that fails can't drop wlan0 every look */
static void autofind(jbd_t *j)
{
    ul_state_t s;
    char what[16], msg[sizeof j->af_log] = "", r[160];
    lk_wifi_watch(j->lk);   /* fresh scan results for the next look */
    ul_action_t a = uplink_state(j, &s, what, sizeof what);
    if (a.action == UL_SWITCH && j->af_switch && j->now - j->af_switch < AF_HOLD) return;
    if (a.action == UL_SWITCH) {
        j->af_switch = j->now;
        int bad = uplink_join(j, a.target, r, sizeof r);
        snprintf(msg, sizeof msg, "switch to %s (%s)%s%.60s", ul_ids[a.target], a.reason, bad ? ": " : "", bad ? r : "");
    } else if (!strncmp(a.reason, "stayed:", 7))
        snprintf(msg, sizeof msg, "%s", a.reason);
    if (strcmp(msg, j->af_log) || a.action == UL_SWITCH) {   /* every switch attempt; a stay once per change */
        if (msg[0]) fprintf(stderr, "jumpboxd: uplink: %s\n", msg);
        strcpy(j->af_log, msg);
    }
}

/* `wifi order <ssid>...|-`: every SSID saved, else nothing stored; the phone hotspot's dropped (Uplink order places it) */
static int wifi_order_command(jbd_t *j, const char *list, char *r, size_t n)
{
    char uuids[sizeof j->s.wifi_order] = "", ssid[33], why[128];
    int nn;
    const lk_net_t *w = lk_nets(j->lk, &nn);
    for (const char *p = list; strcmp(list, "-") && ctl_word(&p, ssid, sizeof ssid);) {
        int i = 0;
        while (i < nn && strcmp(w[i].ssid, ssid)) i++;
        if (i == nn) {
            snprintf(why, sizeof why, "no saved network %s", ssid);
            return reply_err(r, n, why);
        }
        if (is_phone_hs(j, &w[i]) || strstr(uuids, w[i].uuid)) continue;   /* the hotspot; a name given twice */
        snprintf(uuids + strlen(uuids), sizeof uuids - strlen(uuids), "%s%s", uuids[0] ? "," : "", w[i].uuid);
    }
    if (phone_store(j, "wifi_order", uuids, why, sizeof why)) return reply_err(r, n, why);
    return snprintf(r, n, "OK"), 0;
}

/* auto-join (Wi-Fi): every autofind_every s, JumpBox on or off, from the saved network wlan0 is on to a higher one in
 * wifi_order that NetworkManager's scan list holds (no rescan), autoconnect, no via, not failed in the last AJ_RETRY s;
 * under the idle rule unless autofind_preempt. Never the phone's hotspot, never ap0, iw or pings */
enum { AJ_OFF, AJ_NO_ORDER, AJ_RADIO_OFF, AJ_IDLE, AJ_JOINING, AJ_WAITING };
#define AJ_RETRY 600
static int aj_failed(jbd_t *j, const char *ssid)
{
    for (int i = 0; i < 16; i++)
        if (j->aj_fail[i].at && !strcmp(j->aj_fail[i].ssid, ssid)) return j->now - j->aj_fail[i].at < AJ_RETRY;
    return 0;
}

static void autojoin(jbd_t *j)
{
    char ssid[33], what[16], r[160];
    if (lk_switch_failed(j->lk, ssid, sizeof ssid)) {   /* the oldest entry gives way */
        int o = 0;
        for (int i = 1; i < 16; i++) if (j->aj_fail[i].at < j->aj_fail[o].at) o = i;
        for (int i = 0; i < 16; i++) if (!strcmp(j->aj_fail[i].ssid, ssid)) o = i;
        snprintf(j->aj_fail[o].ssid, sizeof j->aj_fail[o].ssid, "%s", ssid);
        j->aj_fail[o].at = j->now;
    }
    int on = j->s.wifi_autojoin && j->s.wifi_radio && j->s.wifi_order[0];
    if (on && !j->aj_read && j->now >= j->aj_next - 5) lk_wifi_watch(j->lk), j->aj_read = 1;   /* fresh for the look */
    if (j->now < j->aj_next) return;
    j->aj_next = j->now + j->s.autofind_every;
    j->aj_read = 0;
    j->aj_state = !j->s.wifi_autojoin ? AJ_OFF : !j->s.wifi_radio ? AJ_RADIO_OFF : !j->s.wifi_order[0] ? AJ_NO_ORDER : AJ_IDLE;
    j->aj_name[0] = 0;
    if (!on) return;
    int n, cur = -1;
    const lk_net_t *w = lk_nets(j->lk, &n), *best = NULL;
    const char *ju = lk_joined_uuid(j->lk);
    for (int i = 0; i < n; i++) if (ju[0] && !strcmp(w[i].uuid, ju)) cur = i;
    if (cur < 0 || is_phone_hs(j, &w[cur]) || lk_wifi_busy(j->lk)) return;
    for (int i = 0; i < n; i++) {
        int rk = wifi_rank(j, w[i].uuid);
        if (rk < wifi_rank(j, w[cur].uuid) && (!best || rk < wifi_rank(j, best->uuid)) && w[i].signal >= 0 &&
            w[i].autoconnect && !w[i].via[0] && !is_phone_hs(j, &w[i]) && !aj_failed(j, w[i].ssid)) best = &w[i];
    }
    if (!best) return;
    snprintf(j->aj_name, sizeof j->aj_name, "%s", best->ssid);
    busy_read(j);
    if (!j->s.autofind_preempt && !uplink_idle(&j->ub, (time_t)j->now, what, sizeof what)) {
        j->aj_state = AJ_WAITING;
        return;
    }
    j->aj_state = AJ_JOINING;
    int bad = lk_wifi_switch(j->lk, best->ssid, w[cur].ssid, r, sizeof r);
    fprintf(stderr, "jumpboxd: auto-join: %s to %s%s%s\n", w[cur].ssid, j->aj_name, bad ? ": " : "", bad ? r : "");
    if (bad) j->aj_state = AJ_IDLE, j->aj_name[0] = 0;
}

static int autojoin_reply(jbd_t *j, char *r, size_t n)
{
    static const char *const st[] = {"off", "no-order", "radio-off", "idle", "joining", "waiting"};
    char q[80];
    int s = !j->s.wifi_autojoin ? AJ_OFF : !j->s.wifi_radio ? AJ_RADIO_OFF : !j->s.wifi_order[0] ? AJ_NO_ORDER
          : j->aj_state == AJ_JOINING && !lk_wifi_busy(j->lk) ? AJ_IDLE : j->aj_state < AJ_IDLE ? AJ_IDLE : j->aj_state;
    ctl_quote(s >= AJ_JOINING ? j->aj_name : "", q, sizeof q);
    int bs = !j->s.bt_autojoin || !j->s.bt_pref[0] ? 0 : !j->s.bt_radio ? 1
           : j->bt_set || j->bt_idx || j->now < j->bt_busy ? 3 : j->bt_wait ? 4 : 2;
    char bq[24];
    ctl_quote(bs == 3 ? j->bt_name : "", bq, sizeof bq);
    char hq[68] = "\"\"";   /* the saved network that is the phone's hotspot ("" none): Preferred networks leaves it out of the order; 68: any 32-byte SSID quoted */
    int nn;
    const lk_net_t *w = lk_nets(j->lk, &nn);
    for (int i = 0; i < nn; i++)
        if (is_phone_hs(j, &w[i])) ctl_quote(w[i].ssid, hq, sizeof hq);
    snprintf(r, n, "OK %s %s %s %s %s", st[s], q, (const char *const[]){"off", "radio-off", "idle", "joining", "waiting"}[bs], bq, hq);
    return 0;
}

static int uplink_reply(jbd_t *j, char *r, size_t n)
{
    ul_state_t s;
    char what[16], in[64] = "";
    ul_action_t a = uplink_state(j, &s, what, sizeof what);
    for (int k = 0; k < UL_N; k++)
        if (s.in_range & 1u << k) snprintf(in + strlen(in), sizeof in - strlen(in), "%s%s", in[0] ? "," : "", ul_ids[k]);
    snprintf(r, n, "OK %s %s %s %s%s %s", s.current >= 0 ? ul_ids[s.current] : "none", s.order, in[0] ? in : "-",
             a.action == UL_SWITCH ? "switch:" : "stay", a.action == UL_SWITCH ? ul_ids[a.target] : "", a.reason);
    return 0;
}

/* linklocal on|off|status (the Links page: a factory Cambium SM answers on 169.254.1.1/16). Never saved: the address
 * carries a lifetime, so the kernel removes it after LL_SECS even if jbweb forgets and jumpboxd is gone */
#define LL_ADDR "169.254.1.250/16"
#define LL_SECS "1800"
static int linklocal_command(jbd_t *j, const ctl_cmd_t *c, char *r, size_t n)
{
    char out[2048];
    char *add[] = { "ip", "addr", "replace", LL_ADDR, "dev", "eth0", "valid_lft", LL_SECS, "preferred_lft", LL_SECS, NULL };
    char *del[] = { "ip", "addr", "del", LL_ADDR, "dev", "eth0", NULL };
    char *show[] = { "ip", "-o", "-4", "addr", "show", "dev", "eth0", NULL };
    if (c->num == 1 && fw_exec(j, add, out, sizeof out)) {
        out[strcspn(out, "\n")] = 0;
        return reply_err(r, n, out[0] ? out : "ip addr failed");
    }
    if (c->num == 0) fw_exec(j, del, out, sizeof out);   /* not there: nothing to do */
    int on = 0, left = 0;
    const char *p;
    if (!fw_exec(j, show, out, sizeof out) && (p = strstr(out, "inet " LL_ADDR " "))) {
        on = 1;
        const char *v = strstr(p, "valid_lft ");
        if (v) left = atoi(v + 10);   /* "1799sec" */
    }
    snprintf(r, n, "OK %s %d", on ? "on" : "off", left);
    if (c->num == 1) fprintf(stderr, "jumpboxd: eth0 has %s for %s s (Links: a factory Cambium radio)\n", LL_ADDR, LL_SECS);
    return 0;
}

static int run_command(jbd_t *j, const ctl_cmd_t *c, char *r, size_t n)
{
    char msg[160];
    int psk_ok = strlen(j->s.psk) >= 8;
    switch (c->verb) {
    case CTL_STATUS: return status(j, r, n);
    case CTL_GET: return get_key(j, c->arg1, r, n);
    case CTL_SET:
        if (set_key(j, c->arg1, c->arg2, r, n)) return -1;
        if (!strcmp(c->arg1, "wlan_powersave") && (j->want_ap || j->ap_on)) {
            snprintf(r, n, "OK stored (applies when hotspot is off)");
            return 0;
        }
        break;
    case CTL_REACH: return reach_start(j, c, r, n);
    case CTL_RADIO: return radio_command(j, c, r, n);
    case CTL_WIFI_ORDER: return wifi_order_command(j, c->list, r, n);
    case CTL_AUTOJOIN: return autojoin_reply(j, r, n);
    case CTL_BT_PREF: {
        char why[128];
        if (phone_store(j, "bt_pref", c->arg2, why, sizeof why)) return reply_err(r, n, why);
        j->bt_idx = j->bt_set = 0;   /* the list changed: from the top */
        snprintf(r, n, "OK");
        return 0;
    }
    case CTL_WIFI_CONNECT:
        if (!j->s.wifi_radio) return reply_err(r, n, "Wi-Fi is off");
        return lk_command(j->lk, c, r, n);
    case CTL_WIFI: case CTL_WIFI_SCAN: case CTL_WIFI_READ: case CTL_WIFI_ADD: case CTL_WIFI_FORGET: case CTL_WIFI_VIA:
    case CTL_WIFI_AUTO:
    case CTL_TS: case CTL_TS_UP: case CTL_TS_DOWN: case CTL_PORTS: case CTL_PORT: case CTL_GROVE_SCAN:
    case CTL_TS_LOGIN: case CTL_TS_LOGOUT: case CTL_TS_EXIT: case CTL_TS_OFFER_EXIT: case CTL_TS_ACCEPT_ROUTES:
    case CTL_TS_ACCEPT_DNS: case CTL_TS_SERVE: case CTL_TS_HOSTNAME: case CTL_TS_PING: case CTL_TS_INFO:
        return lk_command(j->lk, c, r, n);
    case CTL_REACH_GET: return reach_get(j, c->num, r, n);
    case CTL_FW_STATUS: case CTL_FW_OPEN: case CTL_FW_CLOSE: case CTL_FW_FTP_TS: case CTL_FW_CONFIRM: case CTL_FW_UNBAN:
    case CTL_FW_ALLOW: case CTL_FW_UNALLOW: case CTL_FW_SWITCH: case CTL_FW_SAFE:
        return fw_command(j, c, r, n);
    case CTL_LINKLOCAL: return linklocal_command(j, c, r, n);
    case CTL_UPLINK: return uplink_reply(j, r, n);
    case CTL_UPLINK_ORDER:
        if (set_key(j, "uplink_order", c->arg2, r, n)) return -1;
        lk_wifi_watch(j->lk);   /* the saved profiles, for their priorities */
        snprintf(r, n, "OK %s", j->s.uplink_order);
        return 0;
    case CTL_UPLINK_TRY: return uplink_join(j, ul_kind(c->arg1), r, n);
    case CTL_PHONE_HS: case CTL_PHONE_BT: case CTL_PHONE_FORGET: return phone_cmd(j, c, r, n);
    case CTL_IDLE: {
        ul_state_t s;
        char w[16];
        uplink_state(j, &s, w, sizeof w);
        snprintf(r, n, "OK %s%s", w[0] ? "busy " : "idle", w);
        return 0;
    }
    case CTL_BUSY:
        if (uplink_busy(&j->ub, c->arg1, c->num, (time_t)j->now)) return reply_err(r, n, "expected busy shell|screen|files|page <secs 1-120>");
        break;
    case CTL_EXPORT: return export_chunk(j, (size_t)c->num, r, n);
    case CTL_IMPORT_BEGIN: j->imp_on = 1; j->imp_len = 0; break;
    case CTL_IMPORT_CHUNK: if (import_chunk(j, c->data, r, n)) return -1; break;
    case CTL_IMPORT_COMMIT: if (import_commit(j, r, n)) return -1; break;
    case CTL_ON:
    case CTL_AP:
        if ((c->verb == CTL_ON || c->onoff) && !j->s.wifi_radio) return reply_err(r, n, "Wi-Fi is off: turn it on first");
        if ((c->verb == CTL_ON || c->onoff) && !psk_ok)
            return reply_err(r, n, "no hotspot password: set psk first");
        if (c->verb == CTL_ON) j->want_routing = 1;
        j->want_ap = c->verb == CTL_ON || c->onoff;
        j->ap_fails = 0;
        j->ap_retry_at = j->ts_retry_at = 0;   /* a tailscale set that failed while off runs now */
        j->err[0] = 0;
        save_last(j, j->want_ap, j->want_routing);
        break;
    case CTL_OFF:
    case CTL_ROUTING:
        if (c->verb == CTL_OFF) {
            j->want_ap = 0;
            j->env.internet(NULL);
            j->inet_step = 0;
        }
        if (c->verb == CTL_OFF && j->undo_failed) j->dirty = 1;   /* try the leftovers again */
        j->want_routing = c->verb == CTL_ROUTING && c->onoff;
        if (!j->want_routing) j->inet_eth = 0;   /* probed again once routing is back */
        j->err[0] = 0;
        save_last(j, j->want_ap, j->want_routing);
        break;
    case CTL_PROFILE_ON:
        if (activate(j, c->arg1, msg, sizeof msg)) return reply_err(r, n, msg);
        save_last(j, j->want_ap, j->want_routing);
        break;
    case CTL_PROFILE_OFF:
        if (find_profile(j, c->arg1) < 0) return reply_err(r, n, "no such profile");
        deactivate(j, c->arg1);
        save_last(j, j->want_ap, j->want_routing);
        break;
    case CTL_PROFILE_ADD: if (profile_add(j, c->arg2, r, n)) return -1; break;
    case CTL_PROFILE_DEL: if (profile_del(j, c->arg1, r, n)) return -1; break;
    case CTL_PROFILES: {
        size_t l = (size_t)snprintf(r, n, "OK %s", j->cfg.n ? "" : "-");
        for (int i = 0; i < j->cfg.n && l < n; i++) {
            if (i) l += (size_t)snprintf(r + l, n - l, ",");
            if (l < n)
                l += (size_t)put_profile(r + l, n - l, &j->cfg.p[i], is_active(j, j->cfg.p[i].name) ? "on" : "off");
        }
        return 0;
    }
    default: return reply_err(r, n, "unknown command");
    }
    snprintf(r, n, "OK");
    return 0;
}

#ifdef JB_TESTS
void jbd_test_peer_uid(jbd_t *j, int uid) { j->peer_uid = uid; }
void jbd_test_try_expire(jbd_t *j) { if (j->try_until) j->try_until = 1; }
struct lk *jbd_test_lk(jbd_t *j) { return j->lk; }
#endif

/* jbd_command, but a verb that waits for tailscale returns LK_LATER_* with reply "" (the socket's lk_later) */
static int command(jbd_t *j, const char *line, char *reply, size_t n)
{
    ctl_cmd_t c;
    char why[96];
    if (!strncmp(line, "pin", 3) && (line[3] == ' ' || !line[3])) {   /* pin.h; admin: root or jbweb (fresh web password) */
        struct passwd *pw = getpwnam("jbweb");
        int admin = j->peer_uid == 0 || (pw && j->peer_uid >= 0 && (int)pw->pw_uid == j->peer_uid);
        return pin_command(&j->pin, line + 3, admin, (long long)time(NULL), reply, n);
    }
    if (ctl_parse(line, &c, why, sizeof why)) return reply_err(reply, n, why);   /* verb is CTL_INVALID */
    int r = run_command(j, &c, reply, n);
    if (r > 0 && n) reply[0] = 0;
    reconcile(j);
    return r;
}

/* in-process callers can't wait: an action is left running (its failure shows in ts info's err), a ping is dropped */
int jbd_command(jbd_t *j, const char *line, char *reply, size_t n)
{
    int r = command(j, line, reply, n);
    if (r <= 0) return r;
    lk_cancel(j->lk, r);
    snprintf(reply, n, "%s", r == LK_LATER_ACT ? "OK" : "ERR no answer");
    return r == LK_LATER_ACT ? 0 : -1;
}

/* ---- the real environment ---- */

static int real_link(const char *dev)
{
    link_info_t li;
    net_link_read(dev, &li);
    return li.present && li.up;
}

/* read-only `iw ...` output into out; killed after 2 s so a hung iw can't freeze the daemon */
static void run_iw(char *const argv[], char *out, size_t n)
{
    size_t len = 0;
    int fds[2];
    const char *path = nc_exec_path("iw");
    out[0] = 0;
    if (!path || pipe2(fds, O_CLOEXEC)) return;
    pid_t pid = fork();
    if (pid == 0) {
        static char *const env[] = { "PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C", NULL };
        int nul = open("/dev/null", O_RDWR);
        dup2(nul, 0);
        dup2(nul, 2);
        dup2(fds[1], 1);
        execve(path, argv, env);
        _exit(127);
    }
    close(fds[1]);
    double end = net_now() + 2;
    while (pid > 0 && len < n - 1) {
        struct pollfd p = { fds[0], POLLIN, 0 };
        int left = (int)((end - net_now()) * 1000);
        int pr = left > 0 ? poll(&p, 1, left) : 0;
        if (pr < 0 && errno == EINTR) continue;
        if (pr <= 0) { kill(pid, SIGKILL); break; }
        ssize_t r = read(fds[0], out + len, n - 1 - len);
        if (r > 0) len += (size_t)r;
        else if (r == 0 || errno != EINTR) break;
    }
    close(fds[0]);
    if (pid > 0) {
        if (len >= n - 1) kill(pid, SIGKILL);   /* more than we read: stop it */
        while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
    }
    out[len] = 0;
}

static int real_station_channel(const char *wlan)
{
    char out[4096];
    char *const argv[] = { "iw", "dev", (char *)wlan, "info", NULL };
    run_iw(argv, out, sizeof out);
    return jb_station_channel(out);
}

/* TCP 1.1.1.1:443 bound to dev, without blocking: starts a connect, then polls it on later calls (2 s limit).
 * dev NULL cancels every probe. A probe nobody asked about for a while (past its limit plus the same again) is
 * stale: it is dropped and started afresh rather than trusting a connect that finished long ago. */
static char inet_ip[16] = "1.1.1.1";
static int inet_port = 443;
static double inet_limit = 2;
static struct { int fd; double end; } inet_pr[2] = { { -1, 0 }, { -1, 0 } };   /* eth0, anything else (wlan0) */

static void inet_drop(int i)
{
    if (inet_pr[i].fd >= 0) close(inet_pr[i].fd);
    inet_pr[i].fd = -1;
}

static int real_internet(const char *dev)
{
    if (!dev) { inet_drop(0); inet_drop(1); return 0; }
    int i = strcmp(dev, ETH) != 0, e = 0, ok;
    socklen_t el = sizeof e;
    if (inet_pr[i].fd >= 0 && net_now() > inet_pr[i].end + inet_limit) inet_drop(i);
    if (inet_pr[i].fd < 0) {
        struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons((uint16_t)inet_port) };
        int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        inet_pton(AF_INET, inet_ip, &a.sin_addr);
        if (fd < 0) return 0;
        if (setsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, dev, (socklen_t)strlen(dev) + 1) ||
            (connect(fd, (struct sockaddr *)&a, sizeof a) && errno != EINPROGRESS)) {
            close(fd);
            return 0;
        }
        inet_pr[i].fd = fd;
        inet_pr[i].end = net_now() + inet_limit;
    }
    struct pollfd p = { inet_pr[i].fd, POLLOUT, 0 };
    int k = poll(&p, 1, 0);
    if (k == 0 && net_now() < inet_pr[i].end) return -1;
    ok = k == 1 && !getsockopt(inet_pr[i].fd, SOL_SOCKET, SO_ERROR, &e, &el) && !e;
    inet_drop(i);
    return ok;
}

static int real_clients(char *list, size_t n)
{
    static char out[32768], arp[16384], leases[16384];
    char *const argv[] = { "iw", "dev", "ap0", "station", "dump", NULL };
    run_iw(argv, out, sizeof out);
    if (read_file("/proc/net/arp", arp, sizeof arp) < 0) arp[0] = 0;
    if (read_file("/var/lib/NetworkManager/dnsmasq-ap0.leases", leases, sizeof leases) < 0) leases[0] = 0;
    return jbd_clients_list(out, arp, leases, list, n);
}

/* ---- the reach child (forked, never exec'd): a report on fd, exit 0 ran, 1 could not run ---- */

static uint16_t icmp_csum(const uint8_t *p, size_t n)
{
    uint32_t s = 0;
    for (size_t i = 0; i + 1 < n; i += 2) s += (uint32_t)(p[i] << 8 | p[i + 1]);
    while (s >> 16) s = (s & 0xffff) + (s >> 16);
    return (uint16_t)~s;
}

/* reply to our echo (ident, seq): 2 from the target, 1 time exceeded from a hop (its address in ip), else 0.
 * The same checks as LanProbe's trace_classify. */
static int trace_kind(const uint8_t *pkt, size_t n, uint16_t ident, uint16_t seq, char ip[16])
{
    size_t ihl = n >= 20 && pkt[0] >> 4 == 4 ? (size_t)(pkt[0] & 15) * 4 : 0;
    if (ihl < 20 || n < ihl + 8) return 0;
    const uint8_t *ic = pkt + ihl, *probe = ic;
    int kind = 2;
    if (ic[0] == 11) {
        const uint8_t *in = ic + 8;
        size_t iihl = n >= ihl + 28 && in[0] >> 4 == 4 && in[9] == 1 ? (size_t)(in[0] & 15) * 4 : 0;
        if (iihl < 20 || n < ihl + 8 + iihl + 8 || in[iihl] != 8) return 0;
        probe = in + iihl;
        kind = 1;
    } else if (ic[0] != 0) {
        return 0;
    }
    if ((probe[4] << 8 | probe[5]) != ident || (probe[6] << 8 | probe[7]) != seq) return 0;
    snprintf(ip, 16, "%u.%u.%u.%u", pkt[12], pkt[13], pkt[14], pkt[15]);
    return kind;
}

static int reach_child(int trace, const char *ip, const char *dev, int o)
{
    struct sockaddr_in dst = { .sin_family = AF_INET };
    inet_pton(AF_INET, ip, &dst.sin_addr);
    if (!trace) {   /* 4 echoes, 1 s apart */
        ping_t p;
        if (ping_start(&p, ip) || ping_bind_iface(&p, dev)) { dprintf(o, "cannot bind to %s\n", dev); return 1; }
        dprintf(o, "ping %s via %s\n", ip, dev);
        for (int i = 0; i < 4; i++) {
            int had = p.received, e = ping_send(&p);
            double end = net_now() + 1;
            while (!e && p.received == had && net_now() < end) {
                struct pollfd pf = { p.fd, POLLIN, 0 };
                poll(&pf, 1, (int)((end - net_now()) * 1000) + 1);
                ping_poll(&p);
            }
            if (e) dprintf(o, "seq %d: %s\n", i, strerror(-e));
            else if (p.received > had) dprintf(o, "seq %d: reply in %.1f ms\n", i, p.last_ms);
            else dprintf(o, "seq %d: timeout\n", i);
            while (i < 3 && net_now() < end) usleep(20000);
        }
        dprintf(o, "%d sent, %d received\n", p.sent, p.received);
        ping_stop(&p);
        return 0;
    }
    /* ICMP echo with TTL 1..15, 0.6 s per hop: at most 9 s, inside the 10 s cap */
    int fd = socket(AF_INET, SOCK_RAW | SOCK_CLOEXEC, IPPROTO_ICMP);
    if (fd < 0 || setsockopt(fd, SOL_SOCKET, SO_BINDTODEVICE, dev, (socklen_t)strlen(dev) + 1)) {
        dprintf(o, "cannot bind to %s\n", dev);
        return 1;
    }
    uint16_t ident = (uint16_t)(getpid() ^ 0x4a42);
    dprintf(o, "trace %s via %s\n", ip, dev);
    for (int ttl = 1; ttl <= 15; ttl++) {
        uint8_t pkt[8 + 16] = { 8, 0, 0, 0, ident >> 8, ident & 255, 0, (uint8_t)ttl };
        memcpy(pkt + 8, "JumpBox reach...", 16);
        uint16_t c = icmp_csum(pkt, sizeof pkt);
        pkt[2] = c >> 8;
        pkt[3] = c & 255;
        char hop[16] = "";
        int kind = 0;
        double t0 = net_now(), end = t0 + 0.6;
        if (setsockopt(fd, IPPROTO_IP, IP_TTL, &ttl, sizeof ttl) ||
            sendto(fd, pkt, sizeof pkt, 0, (struct sockaddr *)&dst, sizeof dst) < 0) {
            dprintf(o, "%2d  %s\n", ttl, strerror(errno));
            break;
        }
        while (!kind && net_now() < end) {
            struct pollfd pf = { fd, POLLIN, 0 };
            uint8_t b[1500];
            if (poll(&pf, 1, (int)((end - net_now()) * 1000) + 1) <= 0) continue;
            ssize_t r = recv(fd, b, sizeof b, MSG_DONTWAIT);
            if (r > 0) kind = trace_kind(b, (size_t)r, ident, (uint16_t)ttl, hop);
        }
        if (kind) dprintf(o, "%2d  %s  %.1f ms\n", ttl, hop, (net_now() - t0) * 1000);
        else dprintf(o, "%2d  *\n", ttl);
        if (kind == 2) break;
    }
    close(fd);
    return 0;
}

static int real_reach(int trace, const char *ip, const char *dev, int *fd)
{
    int p[2];
    if (pipe2(p, O_CLOEXEC)) return -1;
    pid_t pid = fork();
    if (pid == 0) {
        /* only the pipe, as fd 3: not the ctl sockets, the journal's flock or the probe sockets */
        if (p[1] != 3 && dup2(p[1], 3) != 3) _exit(1);
        if (close_range(4, ~0U, 0))
            for (long f = 4, m = sysconf(_SC_OPEN_MAX); f < m && f < 65536; f++) close((int)f);
        signal(SIGTERM, SIG_DFL);   /* not the daemon's undo-on-stop handler */
        signal(SIGINT, SIG_DFL);
        /* CAP_NET_RAW only (raw ICMP, SO_BINDTODEVICE): never NET_ADMIN in code that parses network input */
        struct __user_cap_header_struct h = { _LINUX_CAPABILITY_VERSION_3, 0 };
        struct __user_cap_data_struct d[_LINUX_CAPABILITY_U32S_3];
        memset(d, 0, sizeof d);
        d[CAP_TO_INDEX(CAP_NET_RAW)].permitted = d[CAP_TO_INDEX(CAP_NET_RAW)].effective = CAP_TO_MASK(CAP_NET_RAW);
        prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0);
        if (syscall(SYS_capset, &h, d)) {
            /* not holding NET_RAW (a dev box): drop everything instead */
            memset(d, 0, sizeof d);
            if (syscall(SYS_capset, &h, d)) { dprintf(3, "cannot drop capabilities\n"); _exit(1); }
        }
        _exit(reach_child(trace, ip, dev, 3));
    }
    close(p[1]);
    if (pid < 0) { close(p[0]); return -1; }
    fcntl(p[0], F_SETFL, O_NONBLOCK);
    *fd = p[0];
    return pid;
}

static int real_gw_reply(int slot, const char *gw, const char *dev)
{
    static ping_t p[LAN_MAX_PROFILES];
    static char key[LAN_MAX_PROFILES][64];
    static int started[LAN_MAX_PROFILES], seen[LAN_MAX_PROFILES];
    char k[64];
    ip_info_t ip;
    if (slot < 0 || slot >= LAN_MAX_PROFILES) return 0;
    if (!gw[0]) {   /* DHCP profile: the lease's gateway */
        net_ip_read(dev, &ip);
        gw = ip.gateway;
    }
    if (!gw[0]) return 0;
    snprintf(k, sizeof k, "%s %s", gw, dev);
    if (!started[slot] || strcmp(k, key[slot])) {
        if (started[slot]) ping_stop(&p[slot]);
        started[slot] = 1;
        seen[slot] = 0;
        snprintf(key[slot], sizeof key[slot], "%s", k);
        if (ping_start(&p[slot], gw) || ping_bind_iface(&p[slot], dev)) { ping_stop(&p[slot]); return 0; }
    }
    if (p[slot].fd < 0) return 0;
    ping_poll(&p[slot]);
    int up = p[slot].received > seen[slot];
    seen[slot] = p[slot].received;
    ping_send(&p[slot]);
    return up;
}

static int real_have_tailscale(void) { return access("/usr/bin/tailscale", X_OK) == 0; }

static const jbd_env_t real_env = { real_link, real_station_channel, real_internet, real_clients, real_gw_reply,
                                    real_have_tailscale, real_reach, NULL };

static jbd_env_t test_env;
static int have_test_env;
void jbd_test_env(const jbd_env_t *e) { have_test_env = e != NULL; if (e) test_env = *e; }
#ifdef JB_TESTS
const char *jbd_dry_log(const jbd_t *j) { return nc_dry_log(j->nc); }
int jbd_test_real_internet(const char *dev) { return real_internet(dev); }
void jbd_test_internet_target(const char *ip, int port, double limit)
{
    snprintf(inet_ip, sizeof inet_ip, "%s", ip);
    inet_port = port;
    inet_limit = limit;
}
void jbd_test_ip_forward_path(const char *path) { snprintf(fwd_path, sizeof fwd_path, "%s", path); }
void jbd_test_ipv4_conf_dir(const char *dir) { snprintf(conf_dir, sizeof conf_dir, "%s", dir); }
void jbd_test_udc_dir(const char *dir) { snprintf(udc_dir, sizeof udc_dir, "%s", dir); }
void jbd_test_net_dir(const char *dir) { snprintf(net_dir, sizeof net_dir, "%s", dir); }

void jbd_test_rfkill_dir(const char *dir) { snprintf(rfkill_dir, sizeof rfkill_dir, "%s", dir); }
void jbd_test_cpufreq_dir(const char *dir) { snprintf(cpufreq_dir, sizeof cpufreq_dir, "%s", dir); }
int jbd_test_governor_writes(void) { return gov_writes; }
int jbd_test_real_reach(int trace, const char *ip, const char *dev, int *fd) { return real_reach(trace, ip, dev, fd); }
#endif

/* the IP of mac in /proc/net/arp (complete, on ap0) or the dnsmasq leases ("expiry mac ip ..."), "-" if none */
static void client_ip(const char *mac, const char *arp, const char *leases, char ip[16])
{
    strcpy(ip, "-");
    for (int k = 0; k < 2; k++)
        for (const char *p = k ? leases : arp; p && *p; p += strcspn(p, "\n") + (p[strcspn(p, "\n")] == '\n')) {
            char a[16], hw[18], dev[16];
            unsigned flags = 2;
            int ok = k ? sscanf(p, "%*s %17s %15s", hw, a) == 2
                       : sscanf(p, "%15s %*s %x %17s %*s %15s", a, &flags, hw, dev) == 4 && !strcmp(dev, "ap0");
            struct in_addr x;
            if (ok && (flags & 2) && !strcasecmp(hw, mac) && inet_pton(AF_INET, a, &x) == 1) {
                strcpy(ip, a);
                return;
            }
        }
}

int jbd_clients_list(const char *dump, const char *arp, const char *leases, char *out, size_t n)
{
    int count = 0;
    size_t l = 0;
    if (n) out[0] = 0;
    for (const char *p = dump; p && *p; p += strcspn(p, "\n") + (p[strcspn(p, "\n")] == '\n')) {
        char mac[18] = "", ip[16], e[40];
        if (strncmp(p, "Station ", 8)) continue;
        count++;
        /* only a well-formed MAC is echoed into the status line */
        if (sscanf(p + 8, "%17s", mac) != 1 || strlen(mac) != 17) continue;
        int good = 1;
        for (int i = 0; i < 17; i++) {
            mac[i] = (char)tolower((unsigned char)mac[i]);
            good &= i % 3 == 2 ? mac[i] == ':' : isxdigit((unsigned char)mac[i]) != 0;
        }
        if (!good) continue;
        client_ip(mac, arp, leases, ip);
        int k = snprintf(e, sizeof e, "%s%s@%s", l ? "," : "", mac, ip);
        if (l + (size_t)k < n) { memcpy(out + l, e, (size_t)k + 1); l += (size_t)k; }
        else l = n;   /* full: later entries would be out of order */
    }
    return count;
}

/* ---- open / close ---- */

/* A journal from before 0.8.5 holds "sysctl -w net.ipv4.conf.<dev>.arp_ignore=0": with eth0 gone (USB device
 * mode) that fails on every off and stays owed. Give those lines the -e the plan writes now. */
static void journal_upgrade(const char *path)
{
    static const char old[] = "sysctl -w net.ipv4.conf.";
    char tmp[320], line[256];
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    FILE *in = fd >= 0 ? fdopen(fd, "r") : NULL;
    if (!in) { if (fd >= 0) close(fd); return; }
    int n = 0;
    while (fgets(line, sizeof line, in)) n += !strncmp(line, old, sizeof old - 1);
    if (!n || snprintf(tmp, sizeof tmp, "%s.tmp", path) >= (int)sizeof tmp) { fclose(in); return; }
    int ofd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    FILE *out = ofd >= 0 ? fdopen(ofd, "w") : NULL;
    if (!out) { if (ofd >= 0) close(ofd); fclose(in); return; }
    rewind(in);
    int ok = 1;
    while (fgets(line, sizeof line, in))
        ok &= (!strncmp(line, old, sizeof old - 1) ? fprintf(out, "sysctl -e -w %s", line + 10)
                                                   : fputs(line, out)) >= 0;
    fclose(in);
    ok &= fflush(out) == 0 && fsync(fileno(out)) == 0;
    ok &= fclose(out) == 0;
    if (!ok || rename(tmp, path)) unlink(tmp);
}

jbd_t *jbd_open(const char *etc, const char *var, const char *run, int dry_run)
{
    jbd_t *j = calloc(1, sizeof *j);
    char state[300], text[2048], why[128];
    if (!j) return NULL;
    j->ap_moved_at = -1e9;   /* the first move is never held */
    int bad = snprintf(j->conf, sizeof j->conf, "%s/jumpbox.conf", etc) >= (int)sizeof j->conf ||
              snprintf(j->profs, sizeof j->profs, "%s/profiles.conf", etc) >= (int)sizeof j->profs ||
              snprintf(j->last, sizeof j->last, "%s/last", var) >= (int)sizeof j->last ||
              snprintf(state, sizeof state, "%s/state", var) >= (int)sizeof state ||
              snprintf(j->rules, sizeof j->rules, "%s/rules.nft", run) >= (int)sizeof j->rules ||
              snprintf(j->guardf, sizeof j->guardf, "%s/guard.nft", run) >= (int)sizeof j->guardf ||
              snprintf(j->fwf, sizeof j->fwf, "%s/fw", run) >= (int)sizeof j->fwf ||
              snprintf(j->armf, sizeof j->armf, "%s/fw-armed", var) >= (int)sizeof j->armf ||
              snprintf(j->conff, sizeof j->conff, "%s/fw-confirmed", var) >= (int)sizeof j->conff ||
              snprintf(j->holdf, sizeof j->holdf, "%s/fw-hold", var) >= (int)sizeof j->holdf ||
              snprintf(j->policyf, sizeof j->policyf, "%s/fw-policy", var) >= (int)sizeof j->policyf ||
              snprintf(j->lock, sizeof j->lock, "%s/eth0.lock", run) >= (int)sizeof j->lock;
    j->env = have_test_env ? test_env : real_env;
    j->lfd = -1;
    for (int i = 0; i < MAX_CLIENTS; i++) j->cl[i].fd = -1;
    j->link = -1;
    j->dry = dry_run;
    j->rch.fd = -1;
    j->jfd = -1;
    j->peer_uid = -1;
    pin_open(&j->pin, var);
    strcpy(j->ts, "?");   /* a crash may have left routes: set them once at start */
    if (!bad) journal_upgrade(state);
    if (bad || (mkdir(run, 0755) && errno != EEXIST) || !(j->nc = nc_open(state, dry_run))) {
        free(j);
        return NULL;
    }
    if (!(j->lk = lk_open(var, j->env.run, dry_run))) {
        nc_close(j->nc);
        free(j);
        return NULL;
    }
    /* 1. replay the journal, with JumpBox's undo shapes allowed */
    nc_set_undo_validator(j->nc, jb_undo_line_ok);
    if (nc_replay_leftovers(j->nc) < 0) {   /* a later off retries; eth0 stays locked meanwhile */
        set_err(j, "journal replay: some undo steps failed");
        j->dirty = j->undo_failed = 1;
    } else {
        unlink(j->lock);   /* a crash left it; made again if routing comes back */
    }
    sync_lock(j);   /* locked means the file exists: (re)create it now if leftovers may hold eth0 */

    /* 2. the firewall guard, hotspot or not, with the openings a restart found in <run>/fw (tmpfs: none after a
     * reboot). Checked again at the first tick (fw_next 0) and every minute after */
    if (read_file(j->fwf, text, sizeof text) < 0 ||
        sscanf(text, "ftp_until=%lld ftp_ts=%d usbip=%d safe_until=%lld", &j->ftp_until, &j->ftp_ts, &j->usbip,
               &j->safe_until) < 3)
        j->ftp_until = j->ftp_ts = j->usbip = j->safe_until = 0;
    fw_load_policy(j->policyf);   /* missing: every switch at its default, no custom rules */
    j->ftp_ts = j->ftp_ts == 1;
    j->usbip = j->usbip == 1;
    ts_ports(j);
    fw_phone_wlan = 0;   /* wlan0 is Wi-Fi until the links say it joined the phone's hotspot */
    guard_load(j);

    /* 2b. settings, profiles, last state */
    link_info_t li;
    net_link_read(WLAN, &li);
    jb_settings_default(&j->s, li.mac);
    if (read_file(j->conf, text, sizeof text) >= 0) {
        jb_settings_t t = j->s;
        t.psk[0] = 0;   /* a file without psk: no hotspot until one is set */
        t.setup_done = 1;   /* a file without setup_done is an existing box's: not a first boot */
        if (jb_settings_load(text, &t, why, sizeof why)) {
            j->s.psk[0] = 0;   /* fail closed: no hotspot with a password nobody knows */
            j->s.setup_done = 1;   /* a conf file at all: a box already set up, never Set up's first boot */
            set_err(j, "jumpbox.conf: %s", why);
        } else {
            j->s = t;
        }
    } else if (errno != ENOENT) {
        j->s.psk[0] = 0;
        j->s.setup_done = 1;   /* there, but unreadable: as a bad parse */
        set_err(j, "jumpbox.conf: cannot read");
    } else if (!j->s.psk[0]) {
        set_err(j, "no hotspot password (urandom failed): set psk");
    } else if (save_settings(j, &j->s)) {
        set_err(j, "cannot save jumpbox.conf");
    }
    load_profiles(j);
    /* persistent device settings: the governor now, station power save at the first tick with the hotspot off
     * (on is the driver's default: nothing to do) */
    if (apply_governor(j, j->s.cpu_governor)) set_err(j, "cpu_governor: cannot write %s", j->s.cpu_governor);
    j->wps_owed = !j->s.wlan_powersave;
    /* a radio the user turned off stays off (never turned on here: a restart must not undo it) */
    if (!j->s.wifi_radio && wifi_rfkill(j, 0, why, sizeof why)) set_err(j, "Wi-Fi off: %s", why);
    if (!j->s.bt_radio && (!rfkill_dir[0] ? !j->dry : 1) && bt_rfkill(0, why, sizeof why) < 0) set_err(j, "Bluetooth off: %s", why);
    jb_last_t l;
    if (jb_last_load(j->last, &l)) set_err(j, "last state unreadable: starting off");

    /* 3. restore: on when it died, or start on boot */
    int on = l.ap || l.routing;
    j->want_ap = on ? l.ap : j->s.start_on_boot;
    j->want_routing = on ? l.routing : j->s.start_on_boot;
    if (strlen(j->s.psk) < 8) j->want_ap = 0;
    if (!j->s.wifi_radio && j->want_ap) {
        j->want_ap = 0;
        set_err(j, "Wi-Fi is off: the hotspot was not started");
    }
    for (int i = 0; i < l.n_active; i++)
        if (activate(j, l.active[i], why, sizeof why)) set_err(j, "profile %s: %s", l.active[i], why);
    return j;
}

static void drop_client(client_t *c)
{
    if (c->fd >= 0) close(c->fd);
    c->fd = -1;
    c->len = 0;
    c->later = 0;
}

void jbd_close(jbd_t *j)
{
    if (!j) return;
    if (j->rch.state == R_RUNNING) reach_kill(j, "");
    follow_stop(j);   /* the guard stays loaded: it is not part of the undo */
    j->env.internet(NULL);
    int undo_ok = nc_undo_all(j->nc, 1) == 0;
    if (!undo_ok) fprintf(stderr, "jumpboxd: undo failed, the journal keeps the rest\n");
    if (ts_owed(j, "") && step_cmd(j, 0, "tailscale set --advertise-routes=%s", "") > 0 &&
        nc_submit(j->nc, j->st, 1, T_TS) == 0)
        for (int i = 0; i < 500 && !nc_poll(j->nc, NULL, NULL, NULL, 0); i++) usleep(10000);
    save_last(j, 0, 0);   /* a clean stop is off: only start_on_boot brings it back */
    if (undo_ok) unlink(j->lock);   /* else LanProbe must not take a port with leftover VLANs */
    for (int i = 0; i < MAX_CLIENTS; i++) drop_client(&j->cl[i]);
    if (j->lfd >= 0) { close(j->lfd); unlink(j->sock); }
    nc_close(j->nc);
    lk_close(j->lk);
    free(j);
}

/* ---- ctl socket ---- */

int jbd_listen(jbd_t *j, const char *path)
{
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    if (strlen(path) >= sizeof a.sun_path || strlen(path) >= sizeof j->sock) return -1;
    strcpy(a.sun_path, path);
    unlink(path);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    mode_t old = umask(0117);   /* no window with a wider mode */
    int r = bind(fd, (struct sockaddr *)&a, sizeof a);
    umask(old);
    if (r || chmod(path, 0660) || listen(fd, 8)) { close(fd); return -1; }
    struct group *g = getgrnam("jumpbox");   /* absent in tests and dev boxes */
    if (g && chown(path, (uid_t)-1, g->gr_gid)) fprintf(stderr, "jumpboxd: chown %s failed\n", path);
    strcpy(j->sock, path);
    j->lfd = fd;
    return 0;
}

static int send_line(client_t *c, const char *s)
{
    size_t l = strlen(s);
    if (send(c->fd, s, l, MSG_NOSIGNAL | MSG_DONTWAIT) != (ssize_t)l) { drop_client(c); return -1; }
    return 0;
}

static char reply[16384];   /* fw status: about 2.5 KB, up to ~10 KB with custom rules and blocked groups */

/* the buffered lines, one reply each in order; a deferred reply (lk_later) holds the rest back */
static void client_lines(jbd_t *j, client_t *c)
{
    char *nl, line[CTL_MAX_LINE + 1];
    while (c->fd >= 0 && !c->later && (nl = memchr(c->buf, '\n', c->len))) {
        size_t l = (size_t)(nl - c->buf);
        int rc = 0;
        if (l >= CTL_MAX_LINE) snprintf(reply, sizeof reply, "ERR line too long");
        else if (memchr(c->buf, 0, l)) snprintf(reply, sizeof reply, "ERR NUL byte");
        else {
            memcpy(line, c->buf, l);
            line[l] = 0;
            j->peer_uid = c->uid;
            rc = command(j, line, reply, sizeof reply - 1);
            j->peer_uid = -1;
        }
        c->len -= l + 1;
        memmove(c->buf, nl + 1, c->len);
        if (rc > 0) { c->later = rc; return; }
        strcat(reply, "\n");
        send_line(c, reply);
    }
}

/* the deferred replies that are ready, then those clients' next lines */
static void clients_later(jbd_t *j)
{
    for (int i = 0; i < MAX_CLIENTS; i++) {
        client_t *c = &j->cl[i];
        if (c->fd < 0 || !c->later || !lk_later(j->lk, c->later, reply, sizeof reply - 1)) continue;
        c->later = 0;
        strcat(reply, "\n");
        if (!send_line(c, reply)) client_lines(j, c);
    }
}

static void client_read(jbd_t *j, client_t *c)
{
    ssize_t r = read(c->fd, c->buf + c->len, sizeof c->buf - c->len);
    if (r == 0 || (r < 0 && errno != EAGAIN && errno != EINTR)) { drop_client(c); return; }
    if (r < 0) return;
    c->len += (size_t)r;
    client_lines(j, c);
    if (c->fd >= 0 && c->len >= CTL_MAX_LINE) {   /* no newline in sight */
        send_line(c, "ERR line too long\n");
        drop_client(c);
    }
}

void jbd_serve(jbd_t *j, int timeout_ms)
{
    struct pollfd p[1 + MAX_CLIENTS];
    int n = 0;
    clients_later(j);
    if (j->lfd >= 0) p[n++] = (struct pollfd){ j->lfd, POLLIN, 0 };
    for (int i = 0; i < MAX_CLIENTS; i++)   /* one awaiting a reply is not read meanwhile, only watched for a hangup */
        if (j->cl[i].fd >= 0) p[n++] = (struct pollfd){ j->cl[i].fd, j->cl[i].later ? 0 : POLLIN, 0 };
    if (!n) { usleep((useconds_t)timeout_ms * 1000); return; }
    if (poll(p, (nfds_t)n, timeout_ms) <= 0) return;
    for (int k = 0; k < n; k++) {
        if (!p[k].revents) continue;
        if (p[k].fd == j->lfd) {
            int fd = accept4(j->lfd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC), i = 0;
            if (fd < 0) continue;
            while (i < MAX_CLIENTS && j->cl[i].fd >= 0) i++;
            if (i == MAX_CLIENTS) {
                (void)!send(fd, "ERR too many clients\n", 21, MSG_NOSIGNAL | MSG_DONTWAIT);
                close(fd);
                continue;
            }
            struct ucred cr;
            socklen_t cl = sizeof cr;
            j->cl[i].fd = fd;
            j->cl[i].len = 0;
            j->cl[i].later = 0;
            j->cl[i].uid = getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cr, &cl) ? -1 : (int)cr.uid;
            continue;
        }
        for (int i = 0; i < MAX_CLIENTS; i++) {
            client_t *c = &j->cl[i];
            if (c->fd != p[k].fd) continue;
            if (!c->later) client_read(j, c);
            else if (p[k].revents & (POLLHUP | POLLERR)) lk_cancel(j->lk, c->later), drop_client(c);   /* gone mid-wait */
        }
    }
}
