/* netctl: build nmcli/ip/sysctl plans, run them one child at a time without a
 * shell, and journal each step's undo (one argv line) before running it. */
#define _DEFAULT_SOURCE   /* flock, syscall */
#include "netctl.h"

#include <errno.h>
#include <fcntl.h>
#include <linux/capability.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define ERR_KEEP 200

/* ---- commands ---- */

static int arg_char_ok(char ch)
{
    return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') ||
           (ch && strchr("._/:=-", ch))
#ifdef JB_ALLOW_TAILSCALE
           || ch == ','   /* tailscale set --advertise-routes=a/p,b/p */
#endif
           ;
}

/* one argument value from outside (ifname, profile field): non-empty, safe chars, length cap */
static int word_ok(const char *s, size_t max)
{
    size_t n = strlen(s);
    if (!n || n > max) return 0;
    for (; *s; s++) if (!arg_char_ok(*s)) return 0;
    return 1;
}

/* Split c->buf (args joined by single spaces) into argv. Rejects empty args,
 * chars outside [A-Za-z0-9._/:=-] (a Wi-Fi password, the word after wifi-sec.psk: any but space) and any program other than nmcli/ip/sysctl/nft/iw/lldpcli. */
static int cmd_split(nc_cmd_t *c)
{
    int argc = 0;
    char *p = c->buf;
    memset(c->argv, 0, sizeof c->argv);
    while (*p) {
        if (argc == NC_MAX_ARGS - 1) return -1;
        c->argv[argc++] = p;
        int psk = argc > 1 && !strcmp(c->argv[argc - 2], "wifi-sec.psk");   /* execve, no shell: nothing reads it */
        for (; *p && *p != ' '; p++) if (!arg_char_ok(*p) && !(psk && *p > ' ' && *p < 0x7f)) return -1;
        if (p == c->argv[argc - 1]) return -1;          /* empty arg */
        if (*p) { *p++ = 0; if (!*p) return -1; }       /* trailing space */
    }
    if (!argc) return -1;
    const char *a0 = c->argv[0];
    return nc_exec_path(a0) ? 0 : -1;
}

int nc_cmd_set(nc_cmd_t *c, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(c->buf, sizeof c->buf, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= sizeof c->buf) return -1;
    return cmd_split(c);
}

static void join(const nc_cmd_t *c, char *out, size_t n, int mask)
{
    size_t len = 0;
    out[0] = 0;
    for (int i = 0; c->argv[i] && len < n; i++)
        len += snprintf(out + len, n - len, i ? " %s" : "%s",
                        mask && i && !strcmp(c->argv[i - 1], "wifi-sec.psk") ? "********" : c->argv[i]);
}

static void cmd_join(const nc_cmd_t *c, char *out, size_t n) { join(c, out, n, 0); }
static void cmd_show(const nc_cmd_t *c, char *out, size_t n) { join(c, out, n, 1); }   /* logs/errors: PSK masked */

/* ---- plans ---- */

static int step(nc_step_t *out, int *n, int max, const char *ifname, const char *do_fmt, const char *undo_fmt)
{
    if (*n >= max) return -1;
    nc_step_t *s = &out[(*n)++];
    memset(s, 0, sizeof *s);
    if (nc_cmd_set(&s->do_, do_fmt, ifname)) return -1;
    if (undo_fmt) {
        if (nc_cmd_set(&s->undo, undo_fmt, ifname)) return -1;
        s->undo_valid = 1;
    }
    return 0;
}

int nc_plan_silent(const char *ifname, int with_lldp, nc_step_t *out, int max)
{
    int n = 0;
    if (!word_ok(ifname, 15) ||
        (with_lldp && step(out, &n, max, ifname, "lldpcli configure ports %s lldp status rx-only",
                           "lldpcli configure ports %s lldp status rx-and-tx")) ||   /* first: lldpd stops sending */
        step(out, &n, max, ifname, "nmcli device set %s managed no", "nmcli device set %s managed yes") ||
        step(out, &n, max, ifname, "ip addr flush dev %s", NULL) ||   /* NM re-adds on managed yes */
        step(out, &n, max, ifname, "ip link set %s up arp off multicast off", "ip link set %s arp on multicast on") ||
        step(out, &n, max, ifname, "sysctl -w net.ipv6.conf.%s.disable_ipv6=1", "sysctl -w net.ipv6.conf.%s.disable_ipv6=0"))
        return -1;
    return n;
}

/* revert the silent settings NM does not manage; the silent journal lines stay as they are */
static int plan_unsilence(const char *ifname, nc_step_t *out, int *n, int max)
{
    return step(out, n, max, ifname, "ip link set %s arp on multicast on", NULL) ||
           step(out, n, max, ifname, "sysctl -w net.ipv6.conf.%s.disable_ipv6=0", NULL);
}

int nc_plan_profile(const char *ifname, const char *pre, const lan_profile_t *p, nc_step_t *out, int max)
{
    int n = 0;
    char dev[128], ip4[192] = "ipv4.method auto", dns[32] = "";
    if (!word_ok(ifname, 15) || !word_ok(pre, 15) || !word_ok(p->name, sizeof p->name - 1) || p->vlan < 0 || p->vlan > 4094)
        return -1;
    if (p->vlan) {
        char sub[32];
        snprintf(sub, sizeof sub, "%s.%d", ifname, p->vlan);
        if (strlen(sub) > 15) return -1;
        snprintf(dev, sizeof dev, "type vlan con-name %s%s ifname %s dev %s id %d", pre, p->name, sub, ifname, p->vlan);
    } else {
        snprintf(dev, sizeof dev, "type ethernet con-name %s%s ifname %s", pre, p->name, ifname);
    }
    if (!p->dhcp) {
        if (!word_ok(p->addr, sizeof p->addr - 1) || p->prefix < 1 || p->prefix > 32) return -1;
        snprintf(ip4, sizeof ip4, "ipv4.method manual ipv4.addresses %s/%d", p->addr, p->prefix);
        if (p->gateway[0]) {
            if (!word_ok(p->gateway, sizeof p->gateway - 1)) return -1;
            size_t l = strlen(ip4);
            snprintf(ip4 + l, sizeof ip4 - l, " ipv4.gateway %s", p->gateway);
        }
    }
    if (p->dns[0]) {
        if (!word_ok(p->dns, sizeof p->dns - 1)) return -1;
        snprintf(dns, sizeof dns, " ipv4.dns %s", p->dns);
    }
    if (plan_unsilence(ifname, out, &n, max) || n + 2 > max) return -1;

    nc_step_t *add = &out[n], *up = &out[n + 1];
    memset(add, 0, 2 * sizeof *add);
    if (nc_cmd_set(&add->do_, "nmcli connection add %s save no %s%s ipv4.dad-timeout 2000 ipv6.method disabled",
                dev, ip4, dns) ||
        nc_cmd_set(&add->undo, "nmcli connection delete %s%s", pre, p->name) ||
        nc_cmd_set(&up->do_, "nmcli -w 20 connection up %s%s", pre, p->name))
        return -1;
    add->undo_valid = 1;
    return n + 2;
}

int nc_plan_native_dhcp(const char *ifname, nc_step_t *out, int max)
{
    int n = 0;
    if (!word_ok(ifname, 15) || plan_unsilence(ifname, out, &n, max) ||
        step(out, &n, max, ifname, "nmcli device set %s managed yes", NULL))
        return -1;
    return n;
}

/* ---- journal ---- */

struct netctl {
    char path[256];
    int dry, lock_fd;
    uid_t uid; gid_t gid;           /* root: owner given to files we create; else -1 */
    char *log; size_t log_len;      /* dry run record */
    nc_step_t *steps; int n, cur, tag, busy, undo_batch, removal, batch_ok;
    pid_t pid; int fd;              /* running child and its output pipe */
    char err[ERR_KEEP + 1]; size_t err_len;
    int have_result, res_tag, res_ok; char res_err[ERR_KEEP + 64];
    int (*undo_ok)(const char *line);   /* which journal lines may be replayed */
};

static int fail_at = -1;   /* test hook: index of the do_ step to fail, counted down */
static int undo_fail_at = -1, undo_fail_code;   /* test hook: dry-run exit status of the n-th undo line */

#ifdef LAN_TESTS
void nc_test_fail_at(int n) { fail_at = n; }
void nc_test_undo_exit_at(int n, int code) { undo_fail_at = n; undo_fail_code = code; }
#endif

/* a sudo run creates its files as the state dir's owner (pi), so the app can open them later */
static int own(const netctl_t *nc, int fd)
{
    if (fd >= 0 && nc->uid != (uid_t)-1) (void)!fchown(fd, nc->uid, nc->gid);
    return fd;
}

static char *journal_read(const netctl_t *nc);

/* 1 if the journal already holds this exact line (with its "\n") */
static int journal_has(const netctl_t *nc, const char *line)
{
    char *j = journal_read(nc);
    size_t l = strlen(line);
    int has = 0;
    for (char *p = j; p && *p && !has; p += strcspn(p, "\n") + (p[strcspn(p, "\n")] == '\n'))
        has = strcspn(p, "\n") + 1 == l && !strncmp(p, line, l - 1);
    free(j);
    return has;
}

static int journal_append(netctl_t *nc, const nc_cmd_t *c)
{
    char line[sizeof c->buf + 1];
    cmd_join(c, line, sizeof line - 1);
    strcat(line, "\n");
    if (journal_has(nc, line)) return 0;   /* undos are idempotent: once is enough (bounded under churn) */
    int fd = own(nc, open(nc->path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK, 0600));
    if (fd < 0) return -1;
    size_t len = strlen(line);
    int ok = write(fd, line, len) == (ssize_t)len && fsync(fd) == 0;
    close(fd);
    return ok ? 0 : -1;
}

/* Read the journal into a malloc'd string ("" if missing). */
static char *journal_read(const netctl_t *nc)
{
    int fd = open(nc->path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);   /* no symlink, no FIFO hang */
    FILE *f = fd >= 0 ? fdopen(fd, "r") : NULL;
    if (fd >= 0 && !f) close(fd);
    char *buf = NULL;
    size_t len = 0;
    if (f) {
        char chunk[512];
        size_t r;
        while ((r = fread(chunk, 1, sizeof chunk, f)) > 0) {
            char *nb = realloc(buf, len + r + 1);
            if (!nb) break;
            buf = nb;
            memcpy(buf + len, chunk, r);
            len += r;
        }
        fclose(f);
    }
    if (!buf) buf = calloc(1, 1);
    else buf[len] = 0;
    return buf;
}

/* After an undo batch, rewrite the journal with only the lines still owed: the ones
 * that failed (marked with undo_valid) and, if it was cancelled, the ones never run. */
static void journal_keep(netctl_t *nc)
{
    char tmp[sizeof nc->path + 8], line[sizeof nc->steps->do_.buf + 1];
    snprintf(tmp, sizeof tmp, "%s.tmp", nc->path);
    int fd = own(nc, open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK, 0600));
    if (fd < 0) return;   /* journal stays as it was: every line is retried */
    int ok = 1;
    for (int i = nc->n - 1; i >= 0; i--) {   /* steps ran last-first: write back in journal order */
        if (i < nc->cur && !nc->steps[i].undo_valid) continue;
        cmd_join(&nc->steps[i].do_, line, sizeof line - 1);
        strcat(line, "\n");
        size_t len = strlen(line);
        ok &= write(fd, line, len) == (ssize_t)len;
    }
    ok &= fsync(fd) == 0;
    close(fd);
    if (!ok || rename(tmp, nc->path)) unlink(tmp);
}

/* ---- runner ---- */

static void log_add(netctl_t *nc, const nc_cmd_t *c)
{
    char line[sizeof c->buf + 1];
    cmd_show(c, line, sizeof line - 1);
    strcat(line, "\n");
    size_t l = strlen(line);
    char *nl = realloc(nc->log, nc->log_len + l + 1);
    if (!nl) return;
    nc->log = nl;
    memcpy(nc->log + nc->log_len, line, l + 1);
    nc->log_len += l;
}

static void keep_tail(netctl_t *nc, const char *b, size_t r)
{
    if (r >= ERR_KEEP) { memcpy(nc->err, b + r - ERR_KEEP, ERR_KEEP); nc->err_len = ERR_KEEP; return; }
    if (nc->err_len + r > ERR_KEEP) {
        size_t drop = nc->err_len + r - ERR_KEEP;
        memmove(nc->err, nc->err + drop, nc->err_len - drop);
        nc->err_len -= drop;
    }
    memcpy(nc->err + nc->err_len, b, r);
    nc->err_len += r;
}

static void drain(netctl_t *nc, int block)
{
    char b[256];
    while (nc->fd >= 0) {
        ssize_t r = read(nc->fd, b, sizeof b);
        if (r > 0) { keep_tail(nc, b, (size_t)r); continue; }
        if (r < 0 && errno == EINTR) continue;
        if (r < 0 && errno == EAGAIN) {
            if (!block) return;
            struct pollfd p = { nc->fd, POLLIN, 0 };
            poll(&p, 1, -1);
            continue;
        }
        close(nc->fd);   /* EOF or error */
        nc->fd = -1;
    }
}

static void finish(netctl_t *nc, int ok)
{
    nc->busy = 0;
    nc->have_result = 1;
    nc->res_tag = nc->tag;
    nc->res_ok = ok;
    if (ok) nc->res_err[0] = 0;
    if (nc->undo_batch && nc->n)
        journal_keep(nc);
    free(nc->steps);
    nc->steps = NULL;
}

/* record why a step failed: "<cmd>: <last output bytes>" */
static void set_err(netctl_t *nc, const nc_cmd_t *c, const char *why)
{
    char cmdline[sizeof c->buf];
    cmd_show(c, cmdline, sizeof cmdline);
    nc->err[nc->err_len] = 0;
    for (int i = 1; c->argv[i]; i++)   /* the child may echo the PSK back */
        if (!strcmp(c->argv[i - 1], "wifi-sec.psk"))
            for (char *p; (p = strstr(nc->err, c->argv[i])); ) memset(p, '*', strlen(c->argv[i]));
    while (nc->err_len && (nc->err[nc->err_len - 1] == '\n' || nc->err[nc->err_len - 1] == ' '))
        nc->err[--nc->err_len] = 0;
    snprintf(nc->res_err, sizeof nc->res_err, "%.40s: %s", cmdline, nc->err_len ? nc->err : why);
}

static void step_done(netctl_t *nc, int ok)
{
    nc_step_t *s = &nc->steps[nc->cur];
    if (nc->undo_batch || nc->removal) {   /* best effort: every undo line runs; a failed one stays journaled */
        if (!ok) {
            nc->batch_ok = 0;
            if (s->do_.argv[0])
                set_err(nc, &s->do_, "failed");
            else
                snprintf(nc->res_err, sizeof nc->res_err, "dropped a tampered journal line");
            s->undo_valid = s->do_.argv[0] != NULL;   /* keep it; a rejected (tampered) line is dropped */
        }
        nc->cur++;
        return;
    }
    if (!ok) { set_err(nc, &s->do_, "failed"); finish(nc, 0); return; }
    nc->cur++;
}

int nc_undo_already_done(const char *argv0, int code, const char *out)
{
    return (code == 10 && !strcmp(argv0, "nmcli")) ||   /* connection/device not found */
           (code == 237 && !strcmp(argv0, "iw")) ||      /* -ENODEV: interface gone */
           (code && !strcmp(argv0, "lldpcli")) ||        /* lldpd unreachable/restarted: our rx-only is not in effect */
           (code == 1 && !strcmp(argv0, "nft") && strstr(out, "No such file or directory"));   /* table gone */
}

/* exit status -> success; for an undo, "already gone" counts as done */
static int exit_ok(netctl_t *nc, int code)
{
    nc->err[nc->err_len] = 0;
    return code == 0 || ((nc->undo_batch || nc->removal) && nc_undo_already_done(nc->steps[nc->cur].do_.argv[0], code, nc->err));
}

const char *nc_exec_path(const char *argv0)
{
    static const char *const ip[] = { "/usr/bin/ip", "/usr/sbin/ip", "/sbin/ip", NULL };   /* device: /usr/bin/ip */
    static const char *const sysctl[] = { "/usr/sbin/sysctl", "/sbin/sysctl", NULL };
    static const char *const nft[] = { "/usr/sbin/nft", "/sbin/nft", NULL };   /* JumpBox only */
    static const char *const iw[] = { "/usr/sbin/iw", "/sbin/iw", NULL };
    static const char *const lldpcli[] = { "/usr/sbin/lldpcli", "/usr/bin/lldpcli", NULL };   /* LanProbe only */
    if (!strcmp(argv0, "nmcli")) return "/usr/bin/nmcli";
#ifdef JB_ALLOW_TAILSCALE
    if (!strcmp(argv0, "tailscale")) return "/usr/bin/tailscale";   /* JumpBox only */
#endif
    const char *const *c = !strcmp(argv0, "ip") ? ip : !strcmp(argv0, "sysctl") ? sysctl
                         : !strcmp(argv0, "nft") ? nft : !strcmp(argv0, "iw") ? iw
                         : !strcmp(argv0, "lldpcli") ? lldpcli : NULL;
    if (!c) return NULL;
    int i = 0;
    while (c[i + 1] && access(c[i], X_OK)) i++;   /* first executable one; else the last (exec reports it) */
    return c[i];
}

/* child: hand CAP_NET_ADMIN (from our file caps) on to ip/sysctl/nft/iw. Fails harmlessly as root. */
static void raise_net_admin(void)
{
    struct __user_cap_header_struct h = { _LINUX_CAPABILITY_VERSION_3, 0 };
    struct __user_cap_data_struct d[_LINUX_CAPABILITY_U32S_3];
    if (syscall(SYS_capget, &h, d)) return;
    d[CAP_TO_INDEX(CAP_NET_ADMIN)].inheritable |= CAP_TO_MASK(CAP_NET_ADMIN);
    if (syscall(SYS_capset, &h, d)) return;
    prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_RAISE, CAP_NET_ADMIN, 0, 0);
}

static void start_step(netctl_t *nc)
{
    const nc_step_t *s = &nc->steps[nc->cur];
    const nc_cmd_t *c = &s->do_;
    nc->err_len = 0;
    if (!c->argv[0]) { step_done(nc, 0); return; }   /* rejected journal line: never run */
    /* journal the undo before the change; undos are idempotent, so one for a step
     * that then fails is harmless. No journal = no change. */
    if (!nc->undo_batch && s->undo_valid && journal_append(nc, &s->undo)) {
        set_err(nc, c, "state file write failed");
        finish(nc, 0);
        return;
    }
    if (nc->dry) {
        log_add(nc, c);
        int code = 0;
        if (!nc->undo_batch && fail_at >= 0 && fail_at-- == 0) code = 1;
        if (nc->undo_batch && undo_fail_at >= 0 && undo_fail_at-- == 0) code = undo_fail_code;
        step_done(nc, exit_ok(nc, code));
        return;
    }
    /* fixed program path and env: with ambient caps, PATH must not choose what runs */
    const char *path = nc_exec_path(c->argv[0]);
    static char *const env[] = { "PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C", NULL };
    int fds[2];
    if (!path || pipe(fds)) { step_done(nc, 0); return; }
    pid_t pid = fork();
    if (pid == 0) {
        int nul = open("/dev/null", O_RDONLY);
        if (nul >= 0) dup2(nul, 0);
        dup2(fds[1], 1);
        dup2(fds[1], 2);
        close(fds[0]);
        close(fds[1]);
        if (strcmp(c->argv[0], "nmcli") && strcmp(c->argv[0], "lldpcli"))
            raise_net_admin();   /* nmcli goes via polkit, lldpcli via lldpd's socket */
        execve(path, c->argv, env);
        _exit(127);
    }
    close(fds[1]);
    if (pid < 0) { close(fds[0]); step_done(nc, 0); return; }
    fcntl(fds[0], F_SETFD, FD_CLOEXEC);
    fcntl(fds[0], F_SETFL, O_NONBLOCK);
    nc->pid = pid;
    nc->fd = fds[0];
}

/* Collect the running child; returns 0 if it is still running (only when !block). */
static int reap(netctl_t *nc, int block)
{
    int status;
    pid_t r;
    drain(nc, block);
    do r = waitpid(nc->pid, &status, block ? 0 : WNOHANG);
    while (r < 0 && errno == EINTR && block);
    if (r == 0 || (r < 0 && errno == EINTR)) return 0;
    drain(nc, 0);
    if (nc->fd >= 0) { close(nc->fd); nc->fd = -1; }
    nc->pid = 0;
    step_done(nc, r > 0 && WIFEXITED(status) && exit_ok(nc, WEXITSTATUS(status)));
    return 1;
}

/* Advance the current batch; returns 1 when it has finished. */
static int pump(netctl_t *nc, int block)
{
    while (nc->busy) {
        if (nc->pid > 0) {
            if (!reap(nc, block)) return 0;
            continue;
        }
        if (nc->cur == nc->n) { finish(nc, nc->batch_ok); return 1; }
        start_step(nc);
    }
    return 1;
}

static int begin(netctl_t *nc, nc_step_t *steps, int n, int tag, int undo_batch)
{
    nc->steps = steps;
    nc->n = n;
    nc->cur = 0;
    nc->tag = tag;
    nc->undo_batch = undo_batch;
    nc->removal = 0;
    nc->batch_ok = 1;
    nc->busy = 1;
    nc->have_result = 0;
    return 0;
}

static int submit(netctl_t *nc, const nc_step_t *steps, int n, int tag, int removal)
{
    if (nc->busy) return -EBUSY;
    if (n <= 0) return -EINVAL;
    nc_step_t *copy = calloc((size_t)n, sizeof *copy);
    if (!copy) return -ENOMEM;
    for (int i = 0; i < n; i++) {   /* re-split: argv must point into the copy, and re-validates */
        cmd_join(&steps[i].do_, copy[i].do_.buf, sizeof copy[i].do_.buf);
        int bad = cmd_split(&copy[i].do_);
        if (steps[i].undo_valid && !removal) {
            cmd_join(&steps[i].undo, copy[i].undo.buf, sizeof copy[i].undo.buf);
            bad |= cmd_split(&copy[i].undo);
            copy[i].undo_valid = 1;
        }
        if (bad) { free(copy); return -EINVAL; }
    }
    begin(nc, copy, n, tag, 0);
    nc->removal = removal;
    return 0;
}

int nc_submit(netctl_t *nc, const nc_step_t *steps, int n, int tag) { return submit(nc, steps, n, tag, 0); }
int nc_submit_removal(netctl_t *nc, const nc_step_t *steps, int n, int tag) { return submit(nc, steps, n, tag, 1); }

int nc_poll(netctl_t *nc, int *tag_done, int *ok, char *err, size_t errn)
{
    pump(nc, 0);
    if (!nc->have_result) return 0;
    nc->have_result = 0;
    if (tag_done) *tag_done = nc->res_tag;
    if (ok) *ok = nc->res_ok;
    if (err && errn) snprintf(err, errn, "%s", nc->res_err);
    return 1;
}

/* Queue the journal's lines last-first as an undo batch; returns the line count (-1: no memory). */
static int span_ok(const char *s, size_t n, const char *extra)
{
    for (size_t i = 0; i < n; i++)
        if (!((s[i] >= 'A' && s[i] <= 'Z') || (s[i] >= 'a' && s[i] <= 'z') || (s[i] >= '0' && s[i] <= '9') ||
              strchr(extra, s[i])))
            return 0;
    return 1;
}

/* The journal dir is pi's, and a sudo run replays it as root: only the undo lines the
 * plans emit may run. <if>: [A-Za-z0-9._-], 1-15, no leading '-'; <name>: a profile name. */
int nc_undo_line_ok(const char *line)
{
    static const struct { const char *pre, *post; int name; } shape[] = {
        {"nmcli device set ", " managed yes", 0},
        {"ip link set ", " arp on multicast on", 0},
        {"sysctl -w net.ipv6.conf.", ".disable_ipv6=0", 0},
        {"nmcli connection delete lanprobe-", "", 1},
        {"lldpcli configure ports ", " lldp status rx-and-tx", 0},
    };
    size_t len = strlen(line);
    for (size_t k = 0; k < sizeof shape / sizeof *shape; k++) {
        size_t pl = strlen(shape[k].pre), ql = strlen(shape[k].post);
        if (len <= pl + ql || strncmp(line, shape[k].pre, pl) || strcmp(line + len - ql, shape[k].post))
            continue;
        const char *mid = line + pl;
        size_t n = len - pl - ql;
        if (shape[k].name ? n < sizeof ((lan_profile_t *)0)->name && span_ok(mid, n, "_-")
                          : n <= 15 && mid[0] != '-' && span_ok(mid, n, "._-"))
            return 1;
    }
    return 0;
}

static int begin_undo(netctl_t *nc, int tag)
{
    char *j = journal_read(nc);
    if (!j) return -1;
    int lines = 0;
    for (char *p = j; *p; p++) lines += *p == '\n';
    lines++;   /* the last line may lack its newline */
    nc_step_t *s = calloc((size_t)lines + 1, sizeof *s);
    if (!s) { free(j); return -1; }
    int n = 0;
    for (char *save = NULL, *l = strtok_r(j, "\n", &save); l; l = strtok_r(NULL, "\n", &save)) {
        n++;
        snprintf(s[lines - n].do_.buf, sizeof s[0].do_.buf, "%s", l);
    }
    free(j);
    /* strtok skipped empty lines: compact to the n real ones */
    memmove(s, s + (lines - n), (size_t)n * sizeof *s);
    for (int i = 0; i < n; i++)
        if (!nc->undo_ok(s[i].do_.buf) || cmd_split(&s[i].do_)) {   /* tampered: never exec, dropped */
            memset(&s[i].do_, 0, sizeof s[i].do_);
        }
    begin(nc, s, n, tag, 1);
    return n;
}

int nc_undo_all(netctl_t *nc, int wait)
{
    if (!wait) {
        if (nc->busy) return -EBUSY;
        return begin_undo(nc, NC_TAG_UNDO) < 0 ? -1 : 0;
    }
    if (nc->busy) {   /* let the running child end, then drop the rest of the batch; unrun undo lines stay journaled */
        if (nc->pid > 0) reap(nc, 1);
        if (nc->busy) { snprintf(nc->res_err, sizeof nc->res_err, "cancelled"); finish(nc, 0); }
    }
    if (begin_undo(nc, NC_TAG_UNDO) < 0) return -1;
    pump(nc, 1);
    int ok = nc->res_ok;
    nc->have_result = 0;
    return ok ? 0 : -1;
}

void nc_set_undo_validator(netctl_t *nc, int (*ok)(const char *line)) { nc->undo_ok = ok ? ok : nc_undo_line_ok; }

int nc_replay_leftovers(netctl_t *nc)
{
    if (nc->busy) return -EBUSY;
    int n = begin_undo(nc, NC_TAG_UNDO);
    if (n < 0) return -1;
    pump(nc, 1);
    nc->have_result = 0;
    return nc->res_ok ? n : -1;   /* failed lines stay in the journal */
}

netctl_t *nc_open(const char *state_path, int dry_run)
{
    if (strlen(state_path) >= sizeof ((netctl_t *)0)->path) return NULL;
    char dir[256];
    snprintf(dir, sizeof dir, "%s", state_path);
    char *slash = strrchr(dir, '/');
    if (slash && slash != dir) {   /* mkdir -p of the parent */
        *slash = 0;
        for (char *p = dir + 1; ; p++) {
            if (*p == '/' || !*p) {
                char c = *p;
                *p = 0;
                if (mkdir(dir, 0700) && errno != EEXIST) return NULL;
                *p = c;
                if (!c) break;
            }
        }
    }
    netctl_t *nc = calloc(1, sizeof *nc);
    if (!nc) return NULL;
    snprintf(nc->path, sizeof nc->path, "%s", state_path);
    nc->dry = dry_run;
    nc->undo_ok = nc_undo_line_ok;
    nc->fd = -1;
    nc->lock_fd = -1;
    nc->uid = (uid_t)-1;
    nc->gid = (gid_t)-1;
    struct stat st;
    if (geteuid() == 0 && slash && slash != dir && stat(dir, &st) == 0) {
        nc->uid = st.st_uid;
        nc->gid = st.st_gid;
        (void)!lchown(state_path, nc->uid, nc->gid);   /* left root-owned by an older version */
    }
    if (!dry_run) {   /* one instance per journal: a second would replay the first one's undo lines */
        char lock[sizeof nc->path + 8];
        snprintf(lock, sizeof lock, "%s.lock", state_path);
        nc->lock_fd = own(nc, open(lock, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK, 0600));
        if (nc->lock_fd < 0 || flock(nc->lock_fd, LOCK_EX | LOCK_NB)) {
            nc_close(nc);
            return NULL;
        }
    }
    return nc;
}

void nc_close(netctl_t *nc)
{
    if (!nc) return;
    if (nc->pid > 0) {
        drain(nc, 1);
        waitpid(nc->pid, NULL, 0);
    }
    if (nc->fd >= 0) close(nc->fd);
    if (nc->lock_fd >= 0) close(nc->lock_fd);
    free(nc->steps);
    free(nc->log);
    free(nc);
}

const char *nc_dry_log(const netctl_t *nc)
{
    return nc->log ? nc->log : "";
}
