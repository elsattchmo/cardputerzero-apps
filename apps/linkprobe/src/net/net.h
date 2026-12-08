/* Linux network probing: link state, neighbour capture, IP config, ping. */
#ifndef LP_NET_H
#define LP_NET_H

#include <stdint.h>
#include "../proto/neighbor.h"

/* ---- interface selection ---- */
/* Pick the first wired Ethernet interface (not lo / wireless / virtual).
 * Returns 0 on success. */
int net_find_wired_iface(char *name, int n);

/* ---- link (ethtool) ---- */
typedef struct {
    int present;        /* interface exists */
    int up;             /* carrier */
    int speed_mbps;     /* -1 unknown */
    int full_duplex;    /* -1 unknown */
    int autoneg;        /* -1 unknown */
    unsigned local_adv; /* NB_ADV_* we advertise */
    unsigned partner_adv; /* NB_ADV_* the switch advertises (0 = unknown) */
    unsigned supported;   /* NB_ADV_* our PHY supports */
    uint8_t mac[6];
    char driver[32];
} link_info_t;

void net_link_read(const char *ifname, link_info_t *li);

/* WIZnet W5500 (PoE Cap rev G, Linux driver "w5100"). The driver has no link-settings support and,
 * with no link GPIO wired, reports carrier as always on, so LinkProbe reads the chip's PHY status
 * register instead: PHYCFGR (common register 0x2E, in the driver's ethtool register dump).
 *   bit 0 LNK (1 = link up), bit 1 SPD (1 = 100 Mb/s), bit 2 DPX (1 = full duplex),
 *   bits 5:3 OPMDC: 111 = all capable, auto-negotiation (rev G leaves PMODE0-2 open = this mode). */
#define NET_W5500_PHYCFGR 0x2e
#define NET_W5500_VERSIONR 0x39   /* reads 0x04 on a W5500 */
static inline void net_w5500_phy(uint8_t phycfgr, link_info_t *li)
{
    li->up = phycfgr & 1;
    li->speed_mbps = li->up ? (phycfgr & 2 ? 100 : 10) : -1;
    li->full_duplex = li->up ? !!(phycfgr & 4) : -1;
    li->supported = NB_ADV_10HD | NB_ADV_10FD | NB_ADV_100HD | NB_ADV_100FD;
    unsigned opmdc = (phycfgr >> 3) & 7;
    static const unsigned adv[8] = {NB_ADV_10HD, NB_ADV_10FD, NB_ADV_100HD, NB_ADV_100FD, NB_ADV_100HD, 0, 0,
                                    NB_ADV_10HD | NB_ADV_10FD | NB_ADV_100HD | NB_ADV_100FD};
    li->local_adv = adv[opmdc];
    li->autoneg = opmdc == 4 || opmdc == 7;
    li->partner_adv = 0;   /* not visible on the W5500 */
}

/* Gigabit downshift: we and the switch both do 1000 but the link came up slower. 1000BASE-T
 * needs all four pairs, so this usually means a bad pair 4/5 or 7/8 (or a 2-pair cable).
 * sw_adv = NB_ADV_* the switch advertises (autoneg partner or LLDP). */
static inline int net_link_downshift(const link_info_t *li, unsigned sw_adv)
{
    unsigned g = NB_ADV_1000HD | NB_ADV_1000FD;
    return li->up && li->speed_mbps > 0 && li->speed_mbps < 1000 && (li->supported & g) && (sw_adv & g);
}

/* Bring the interface down/up (needs CAP_NET_ADMIN). Used to blink the
 * switch-port LED so the port can be found in a patch panel. */
int net_link_set_up(const char *ifname, int up);

/* ---- CDP/LLDP capture ---- */
typedef struct {
    int fd;
    int ifindex;
} capture_t;

/* Opens an AF_PACKET socket bound to the interface and joins the CDP and
 * LLDP multicast groups. Needs CAP_NET_RAW. Returns 0 or -errno. */
int capture_open(capture_t *c, const char *ifname);
/* Non-blocking: drain pending frames; returns 1 if `nb` was updated. */
int capture_poll(capture_t *c, neighbor_t *nb);
/* Same, and hands every received frame to on_frame first (NULL: none). */
int capture_poll_cb(capture_t *c, neighbor_t *nb, void (*on_frame)(const uint8_t *f, size_t n, void *ctx), void *ctx);
void capture_close(capture_t *c);

/* ---- IP configuration ---- */
typedef struct {
    char addr[48];      /* "10.20.30.57/24" or "" */
    char gateway[48];
    char dns[2][48];
    int ndns;
} ip_info_t;

void net_ip_read(const char *ifname, ip_info_t *ip);

/* ---- ping ---- */
typedef struct {
    int fd;
    int raw;            /* using SOCK_RAW instead of the ping socket */
    uint16_t ident, seq;
    char target[48];
    int sent, received;
    double last_ms, min_ms, max_ms, sum_ms;
    double sent_at[64]; /* monotonic send time per seq % 64 */
} ping_t;

int ping_start(ping_t *p, const char *target_ipv4);
int ping_send(ping_t *p);   /* send one echo request */
void ping_poll(ping_t *p);  /* collect replies (non-blocking) */
void ping_stop(ping_t *p);
int ping_bind_iface(ping_t *p, const char *ifname);   /* after ping_start: send via this interface only */

double net_now(void);       /* monotonic seconds */

#endif
