#define _DEFAULT_SOURCE
#include "net.h"

#include <dirent.h>
#include <errno.h>
#include <linux/ethtool.h>
#include <linux/sockios.h>
#include <net/if.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

double net_now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + ts.tv_nsec / 1e9;
}

static int read_sysfs_int(const char *ifname, const char *attr, int *out)
{
    char path[300], buf[32];
    snprintf(path, sizeof path, "/sys/class/net/%s/%s", ifname, attr);
    FILE *f = fopen(path, "r");
    if (!f)
        return -1;
    int ok = fgets(buf, sizeof buf, f) != NULL;
    fclose(f);
    if (!ok)
        return -1;
    *out = atoi(buf);
    return 0;
}

static void iface_driver(const char *ifname, char *out, size_t n)
{
    char path[300], target[256];
    snprintf(path, sizeof path, "/sys/class/net/%s/device/driver", ifname);
    ssize_t len = readlink(path, target, sizeof target - 1);
    out[0] = 0;
    if (len > 0) {
        target[len] = 0;
        const char *base = strrchr(target, '/');
        snprintf(out, n, "%s", base ? base + 1 : target);
    }
}

/* Preference: the PoE Cap's NIC (rev F gigabit r8152 / LAN78xx, rev G W5500 "w5100"), then "eth"/"en"
 * names, then anything. */
static int iface_score(const char *nm)
{
    char drv[256];
    iface_driver(nm, drv, sizeof drv);
    if (!strcmp(drv, "r8152") || !strcmp(drv, "lan78xx") || !strcmp(drv, "w5100"))
        return 3;
    if (!strncmp(nm, "eth", 3) || !strncmp(nm, "en", 2))
        return 2;
    return 1;
}

int net_find_wired_iface(char *name, int n)
{
    DIR *d = opendir("/sys/class/net");
    if (!d)
        return -1;
    struct dirent *e;
    int best = 0;
    while ((e = readdir(d))) {
        const char *nm = e->d_name;
        if (nm[0] == '.' || !strcmp(nm, "lo"))
            continue;
        char p[300];
        struct stat st;
        int type = 0;
        snprintf(p, sizeof p, "/sys/class/net/%s/wireless", nm);
        if (stat(p, &st) == 0)
            continue; /* Wi-Fi */
        snprintf(p, sizeof p, "/sys/class/net/%s/device", nm);
        if (stat(p, &st) != 0)
            continue; /* virtual (bridge, veth, tun...) */
        if (read_sysfs_int(nm, "type", &type) || type != 1)
            continue; /* not ARPHRD_ETHER */
        int score = iface_score(nm);
        if (score > best) {
            best = score;
            snprintf(name, (size_t)n, "%s", nm);
        }
    }
    closedir(d);
    return best ? 0 : -1;
}

/* ethtool link-mode bit -> NB_ADV_* */
static unsigned modes_to_adv(const uint32_t *m, int nwords)
{
    static const struct { int bit; unsigned adv; } t[] = {
        {ETHTOOL_LINK_MODE_10baseT_Half_BIT, NB_ADV_10HD},
        {ETHTOOL_LINK_MODE_10baseT_Full_BIT, NB_ADV_10FD},
        {ETHTOOL_LINK_MODE_100baseT_Half_BIT, NB_ADV_100HD},
        {ETHTOOL_LINK_MODE_100baseT_Full_BIT, NB_ADV_100FD},
        {ETHTOOL_LINK_MODE_1000baseT_Half_BIT, NB_ADV_1000HD},
        {ETHTOOL_LINK_MODE_1000baseT_Full_BIT, NB_ADV_1000FD},
    };
    unsigned a = 0;
    for (size_t i = 0; i < sizeof t / sizeof t[0]; i++) {
        int w = t[i].bit / 32;
        if (w < nwords && (m[w] >> (t[i].bit % 32) & 1))
            a |= t[i].adv;
    }
    return a;
}

static int ethtool_ioctl(int fd, const char *ifname, void *data)
{
    struct ifreq ifr;
    memset(&ifr, 0, sizeof ifr);
    snprintf(ifr.ifr_name, sizeof ifr.ifr_name, "%s", ifname);
    ifr.ifr_data = data;
    return ioctl(fd, SIOCETHTOOL, &ifr);
}

static int read_link_ksettings(int fd, const char *ifname, link_info_t *li)
{
    struct {
        struct ethtool_link_settings s;
        uint32_t maps[3 * 127];
    } req;
    memset(&req, 0, sizeof req);
    req.s.cmd = ETHTOOL_GLINKSETTINGS;
    /* handshake: kernel replies with -nwords */
    if (ethtool_ioctl(fd, ifname, &req) < 0 || req.s.link_mode_masks_nwords >= 0)
        return -1;
    int nw = -req.s.link_mode_masks_nwords;
    if (nw > 127)
        return -1;
    memset(&req, 0, sizeof req);
    req.s.cmd = ETHTOOL_GLINKSETTINGS;
    req.s.link_mode_masks_nwords = (int8_t)nw;
    if (ethtool_ioctl(fd, ifname, &req) < 0)
        return -1;
    const uint32_t *sup = req.maps, *adv = req.maps + nw, *lp = req.maps + 2 * nw;
    li->supported = modes_to_adv(sup, nw);
    li->local_adv = modes_to_adv(adv, nw);
    li->partner_adv = modes_to_adv(lp, nw);
    li->autoneg = req.s.autoneg == AUTONEG_ENABLE;
    if (req.s.speed != (uint32_t)SPEED_UNKNOWN && req.s.speed != 0)
        li->speed_mbps = (int)req.s.speed;
    if (req.s.duplex == DUPLEX_FULL)
        li->full_duplex = 1;
    else if (req.s.duplex == DUPLEX_HALF)
        li->full_duplex = 0;
    return 0;
}

static unsigned legacy_to_adv(uint32_t m)
{
    unsigned a = 0;
    if (m & ADVERTISED_10baseT_Half) a |= NB_ADV_10HD;
    if (m & ADVERTISED_10baseT_Full) a |= NB_ADV_10FD;
    if (m & ADVERTISED_100baseT_Half) a |= NB_ADV_100HD;
    if (m & ADVERTISED_100baseT_Full) a |= NB_ADV_100FD;
    if (m & ADVERTISED_1000baseT_Half) a |= NB_ADV_1000HD;
    if (m & ADVERTISED_1000baseT_Full) a |= NB_ADV_1000FD;
    return a;
}

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
static int read_link_legacy(int fd, const char *ifname, link_info_t *li)
{
    struct ethtool_cmd cmd;
    memset(&cmd, 0, sizeof cmd);
    cmd.cmd = ETHTOOL_GSET;
    if (ethtool_ioctl(fd, ifname, &cmd) < 0)
        return -1;
    li->supported = legacy_to_adv(cmd.supported);
    li->local_adv = legacy_to_adv(cmd.advertising);
    li->partner_adv = legacy_to_adv(cmd.lp_advertising);
    li->autoneg = cmd.autoneg == AUTONEG_ENABLE;
    uint32_t sp = ethtool_cmd_speed(&cmd);
    if (sp != (uint32_t)SPEED_UNKNOWN && sp != 0)
        li->speed_mbps = (int)sp;
    if (cmd.duplex == DUPLEX_FULL)
        li->full_duplex = 1;
    else if (cmd.duplex == DUPLEX_HALF)
        li->full_duplex = 0;
    return 0;
}
#pragma GCC diagnostic pop

void net_link_read(const char *ifname, link_info_t *li)
{
    memset(li, 0, sizeof *li);
    li->speed_mbps = -1;
    li->full_duplex = -1;
    li->autoneg = -1;
    if (!ifname || !ifname[0] || if_nametoindex(ifname) == 0)
        return;
    li->present = 1;

    int carrier = 0;
    if (read_sysfs_int(ifname, "carrier", &carrier) == 0)
        li->up = carrier == 1;

    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0)
        return;
    struct ifreq ifr;
    memset(&ifr, 0, sizeof ifr);
    snprintf(ifr.ifr_name, sizeof ifr.ifr_name, "%s", ifname);
    if (ioctl(fd, SIOCGIFHWADDR, &ifr) == 0)
        memcpy(li->mac, ifr.ifr_hwaddr.sa_data, 6);

    struct ethtool_drvinfo drv;
    memset(&drv, 0, sizeof drv);
    drv.cmd = ETHTOOL_GDRVINFO;
    if (ethtool_ioctl(fd, ifname, &drv) == 0)
        snprintf(li->driver, sizeof li->driver, "%s", drv.driver);

    if (!strcmp(li->driver, "w5100")) {
        /* W5500: carrier is always on and there are no link settings; read PHYCFGR from the
         * driver's register dump (common registers 0x00-0x3f come first) */
        struct {
            struct ethtool_regs r;
            uint8_t data[256];
        } rq;
        memset(&rq, 0, sizeof rq);
        rq.r.cmd = ETHTOOL_GREGS;
        rq.r.len = sizeof rq.data;
        if (ethtool_ioctl(fd, ifname, &rq) == 0 && rq.r.len > NET_W5500_VERSIONR &&
            rq.data[NET_W5500_VERSIONR] == 0x04)
            net_w5500_phy(rq.data[NET_W5500_PHYCFGR], li);
    } else if (read_link_ksettings(fd, ifname, li) != 0) {
        (void)read_link_legacy(fd, ifname, li);
    }
    close(fd);

    if (!li->up) { /* speed/duplex are meaningless without carrier */
        li->speed_mbps = -1;
        li->full_duplex = -1;
        li->partner_adv = 0;
    }
}

int net_link_set_up(const char *ifname, int up)
{
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0)
        return -errno;
    struct ifreq ifr;
    memset(&ifr, 0, sizeof ifr);
    snprintf(ifr.ifr_name, sizeof ifr.ifr_name, "%s", ifname);
    int rc = ioctl(fd, SIOCGIFFLAGS, &ifr);
    if (rc == 0) {
        if (up)
            ifr.ifr_flags |= IFF_UP;
        else
            ifr.ifr_flags &= ~IFF_UP;
        rc = ioctl(fd, SIOCSIFFLAGS, &ifr);
    }
    int err = rc < 0 ? -errno : 0;
    close(fd);
    return err;
}
