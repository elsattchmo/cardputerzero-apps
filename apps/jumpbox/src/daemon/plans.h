/* JumpBox network plans: hotspot on ap0, uplink, IP forwarding and the nft ruleset.
 * Pure: they only fill nc_step_t lists (run by LanProbe's netctl) or text. -1 on bad input. */
#ifndef JB_PLANS_H
#define JB_PLANS_H

#include <stddef.h>
#include "../common/settings.h"
#include "../../../lanprobe/src/lan/netctl.h"

/* iw dev WLAN interface add ap0 type __ap; NM AP on ap0 (channel 0 = not connected -> 6) */
int jb_plan_ap_on(const jb_settings_t *s, const char *wlan, int channel, nc_step_t *out, int max);
int jb_station_channel(const char *iw_info_text);   /* parse `iw dev wlan0 info` -> channel, 0 if not connected */
int jb_plan_uplink_on(const char *eth, nc_step_t *out, int max);            /* NM DHCP on native */
int jb_plan_forward_on(nc_step_t *out, int max);                             /* ip_forward=1, undo =0 */
int jb_plan_arp_ignore_on(const char *dev, nc_step_t *out, int max);        /* conf.DEV.arp_ignore=1, undo =0 */
/* full "table inet jumpbox {...}": forward and NAT only (input is the guard's, guard.h). wired_dev (eth0) and station_dev (wlan0) are required; up_devs
 * are the n_up (0-4) uplink devices that are up: hotspot clients go out and are masqueraded through each, so a default
 * route the order didn't pick still has NAT. Bytes written, -1 on bad input or too small */
int jb_nft_ruleset(const jb_settings_t *s, const char *wired_dev, const char *station_dev, const char *const *up_devs, int n_up,
                   const char *const *vlan_devs, int n, char *buf, size_t bn);
int jb_plan_nft_apply(const char *rules_path, nc_step_t *out, int max);      /* nft -f PATH; undo: nft delete table inet jumpbox */
int jb_undo_line_ok(const char *line);   /* JumpBox's undo shapes only, VLANs as jumpbox-v-<name> (for nc_set_undo_validator) */

#endif
