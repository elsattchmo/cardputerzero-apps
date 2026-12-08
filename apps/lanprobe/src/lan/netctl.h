/* netctl: the only code that changes the device's networking (nmcli/ip/sysctl).
 * Plans are pure argv lists; the runner executes one child at a time without a
 * shell and journals each step's undo to a state file before running it. */
#ifndef LAN_NETCTL_H
#define LAN_NETCTL_H

#include "config.h"

#define NC_MAX_ARGS 48   /* the hotspot profile (jumpbox) is 39 args + NULL */
#define NC_TAG_UNDO (-1)   /* tag nc_poll reports for nc_undo_all(nc, 0) */

typedef struct { char *argv[NC_MAX_ARGS]; char buf[512]; } nc_cmd_t;   /* argv points into buf */
typedef struct nc_step { nc_cmd_t do_, undo; int undo_valid; } nc_step_t;

/* Plans (pure, no side effects). Return number of steps written, -1 on bad input. */
/* with_lldp: lldpd is running; make it receive-only first (undo: rx-and-tx) */
int nc_plan_silent(const char *ifname, int with_lldp, nc_step_t *out, int max);
int nc_plan_profile(const char *ifname, const char *pre, const lan_profile_t *p, nc_step_t *out, int max);   /* con-name <pre><name> */
int nc_plan_native_dhcp(const char *ifname, nc_step_t *out, int max);   /* hand port back to NM */

/* Runner */
typedef struct netctl netctl_t;
netctl_t *nc_open(const char *state_path, int dry_run);   /* dry_run: record argv lines, never exec.
                                                             Not dry: NULL if another instance holds <state_path>.lock */
void nc_close(netctl_t *);
int  nc_replay_leftovers(netctl_t *);   /* run undo lines found in state file (reverse order); returns lines run,
                                           -1 if any failed (those stay in the state file) */
int  nc_submit(netctl_t *, const nc_step_t *steps, int n, int tag);     /* queue; returns 0, -EBUSY or -EINVAL */
/* Run the steps' do_ commands best effort (each runs; "already gone" as for undo counts as done), journal
 * nothing: takes one part down while the rest stays up. Its undo lines stay journaled for nc_undo_all. */
int  nc_submit_removal(netctl_t *, const nc_step_t *steps, int n, int tag);
int  nc_poll(netctl_t *, int *tag_done, int *ok, char *err, size_t errn); /* 1 when a submitted batch finished */
int  nc_undo_all(netctl_t *, int wait);  /* undo every journaled step in reverse; wait=1 blocks (exit path).
                                            wait=1: 0 = all undo steps ok, -1 = some failed.
                                            wait=0: queued as a batch reported with NC_TAG_UNDO, or -EBUSY.
                                            A failed undo line stays journaled; nmcli exit 10 (not found) is success. */
const char *nc_dry_log(const netctl_t *); /* dry_run: "nmcli device set eth0 managed no\n..." */
int nc_undo_line_ok(const char *line);   /* 1: exactly an undo line a plan emits (only these are replayed) */
/* Which journal lines may be replayed; NULL = the default nc_undo_line_ok. Call it right after nc_open,
 * BEFORE nc_replay_leftovers, or the replay drops the other lines as tampered. */
void nc_set_undo_validator(netctl_t *, int (*ok)(const char *line));
/* An undo that failed only because its work is already done: nmcli 10, iw 237 (-ENODEV),
 * nft 1 with "No such file or directory" in its output, lldpcli any failure (cannot reach lldpd). */
int nc_undo_already_done(const char *argv0, int code, const char *output);
const char *nc_exec_path(const char *argv0);   /* program actually run for nmcli/ip/sysctl/nft/iw/lldpcli (absolute), else NULL.
                                                  Built with JB_ALLOW_TAILSCALE (JumpBox): also tailscale, and ',' in args */
/* Fill c from a printf format (args joined by single spaces). 0 ok, -1 if too long or not allowed.
 * The dry log and error text mask the argument after "wifi-sec.psk" as ********. */
int nc_cmd_set(nc_cmd_t *c, const char *fmt, ...);

#ifdef LAN_TESTS
void nc_test_fail_at(int n);   /* dry run: the n-th do_ step executed from now (0-based) fails; -1 = off */
void nc_test_undo_exit_at(int n, int code);   /* dry run: the n-th undo line run from now exits with code; -1 = off */
#endif

#endif
