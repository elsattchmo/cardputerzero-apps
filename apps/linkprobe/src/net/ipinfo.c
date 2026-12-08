#define _DEFAULT_SOURCE
#include "net.h"

#include <arpa/inet.h>
#include <ifaddrs.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int mask_bits(uint32_t m)
{
    int b = 0;
    m = ntohl(m);
    while (m & 0x80000000u) {
        b++;
        m <<= 1;
    }
    return b;
}

void net_ip_read(const char *ifname, ip_info_t *ip)
{
    memset(ip, 0, sizeof *ip);
    if (!ifname || !ifname[0])
        return;

    struct ifaddrs *ifa = NULL;
    if (getifaddrs(&ifa) == 0) {
        for (struct ifaddrs *a = ifa; a; a = a->ifa_next) {
            if (!a->ifa_addr || a->ifa_addr->sa_family != AF_INET || strcmp(a->ifa_name, ifname))
                continue;
            char s[INET_ADDRSTRLEN];
            struct sockaddr_in *sin = (struct sockaddr_in *)a->ifa_addr;
            inet_ntop(AF_INET, &sin->sin_addr, s, sizeof s);
            int bits = a->ifa_netmask ? mask_bits(((struct sockaddr_in *)a->ifa_netmask)->sin_addr.s_addr) : 32;
            snprintf(ip->addr, sizeof ip->addr, "%s/%d", s, bits);
            break;
        }
        freeifaddrs(ifa);
    }

    /* default route on this interface: /proc/net/route, little-endian hex */
    FILE *f = fopen("/proc/net/route", "r");
    if (f) {
        char line[256], dev[32];
        unsigned long dest, gw, flags;
        if (fgets(line, sizeof line, f)) { /* header */
            while (fgets(line, sizeof line, f)) {
                if (sscanf(line, "%31s %lx %lx %lx", dev, &dest, &gw, &flags) != 4)
                    continue;
                if (strcmp(dev, ifname) || dest != 0 || !(flags & 0x2))
                    continue;
                struct in_addr g = {.s_addr = (uint32_t)gw};
                inet_ntop(AF_INET, &g, ip->gateway, sizeof ip->gateway);
                break;
            }
        }
        fclose(f);
    }

    f = fopen("/etc/resolv.conf", "r");
    if (f) {
        char line[256], ns[48];
        while (ip->ndns < 2 && fgets(line, sizeof line, f)) {
            if (sscanf(line, "nameserver %47s", ns) == 1)
                snprintf(ip->dns[ip->ndns++], sizeof ip->dns[0], "%s", ns);
        }
        fclose(f);
    }
}
