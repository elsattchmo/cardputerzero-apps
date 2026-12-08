/* Switch-neighbour information decoded from CDP or LLDP frames. */
#ifndef LP_NEIGHBOR_H
#define LP_NEIGHBOR_H

#include <stddef.h>
#include <stdint.h>
#include <time.h>

typedef enum { NB_NONE = 0, NB_CDP, NB_LLDP } nb_proto_t;

/* Speed/duplex modes advertised by the switch (LLDP 802.3 MAC/PHY TLV). */
enum {
    NB_ADV_10HD = 1 << 0,
    NB_ADV_10FD = 1 << 1,
    NB_ADV_100HD = 1 << 2,
    NB_ADV_100FD = 1 << 3,
    NB_ADV_1000HD = 1 << 4,
    NB_ADV_1000FD = 1 << 5,
};

typedef struct {
    nb_proto_t proto;
    char sys_name[64];     /* CDP Device-ID / LLDP System Name */
    char chassis_id[48];
    char port_id[64];      /* e.g. "GigabitEthernet1/0/12" */
    char port_desc[64];    /* interface description, if configured */
    char platform[64];     /* CDP platform, e.g. "cisco WS-C3850-48P" */
    char sw_version[160];  /* CDP software version / LLDP system description */
    char mgmt_ip[48];
    char caps[48];         /* "Switch Router" ... */
    char vtp_domain[33];
    char duplex[8];        /* "full" / "half" / "" */
    int native_vlan;       /* -1 = unknown */
    int voice_vlan;        /* -1 = unknown */
    int ttl;               /* seconds, -1 = unknown */

    /* Power information the switch advertises (-1 = not present). */
    int poe_class;         /* 0..8 */
    int poe_alloc_mw;      /* power the PSE allocated */
    int poe_req_mw;        /* power the PD requested (echoed back) */
    int poe_avail_mw;      /* CDP "power available" */

    unsigned autoneg_adv;  /* NB_ADV_* bits, 0 = unknown */
    int autoneg_enabled;   /* -1 unknown, 0/1 */

    uint8_t src_mac[6];
    time_t last_seen;
} neighbor_t;

void neighbor_init(neighbor_t *nb);

/* Parse a full Ethernet frame (dst MAC first). Optional 802.1Q tag is
 * skipped. Returns 1 and fills `out` if the frame is CDP or LLDP, else 0. */
int neighbor_parse_frame(const uint8_t *frame, size_t len, neighbor_t *out);

/* Lower-level entry points (payload after the EtherType / SNAP header). */
int lldp_parse(const uint8_t *p, size_t len, neighbor_t *out);
int cdp_parse(const uint8_t *p, size_t len, neighbor_t *out);

/* Render the NB_ADV_* bits as text, e.g. "10/100/1000 FD". */
void neighbor_adv_str(unsigned adv, char *buf, size_t n);

#endif
