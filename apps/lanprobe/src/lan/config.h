/* profiles.conf parser: VLAN/IP profiles and probe targets. */
#ifndef LAN_CONFIG_H
#define LAN_CONFIG_H

#include <stddef.h>

#define LAN_MAX_PROFILES 32
#define LAN_MAX_EXTRA 4

typedef struct {
    char name[24];             /* [A-Za-z0-9_-] only */
    int vlan;                  /* 1..4094, 0 = native/untagged */
    int dhcp;                  /* 1 = DHCP, else static */
    char addr[20]; int prefix; /* "10.20.0.250", 24 */
    char gateway[16];
    char extra[LAN_MAX_EXTRA][16]; int n_extra;
    char dns[16];              /* "" = use gateway/DHCP DNS */
} lan_profile_t;

typedef struct {
    lan_profile_t p[LAN_MAX_PROFILES]; int n;
    char dns_name[128];        /* default "example.com" */
    char http_url[192];        /* default "http://example.com/" */
    char trace_ip[16];         /* default "1.1.1.1" */
    char errors[512];          /* "line 4: bad vlan 'abc'\n..." */
} lan_config_t;

int  config_parse(const char *text, lan_config_t *out);  /* returns number of bad lines */
int  config_load(lan_config_t *out);                     /* missing file = defaults, 0 profiles */
int  config_load_path(const char *path, lan_config_t *out); /* config_load for an explicit file */
int  lan_home(char *buf, size_t n);                      /* uid 1000 home, else "/root" */

#endif
