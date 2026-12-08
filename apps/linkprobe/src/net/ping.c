#define _DEFAULT_SOURCE
#include "net.h"

#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <netinet/ip.h>
#include <netinet/ip_icmp.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static uint16_t csum(const void *data, size_t len)
{
    const uint8_t *p = data;
    uint32_t s = 0;
    for (size_t i = 0; i + 1 < len; i += 2)
        s += (uint32_t)(p[i] << 8 | p[i + 1]);
    if (len & 1)
        s += (uint32_t)(p[len - 1] << 8);
    while (s >> 16)
        s = (s & 0xffff) + (s >> 16);
    return htons((uint16_t)~s);
}

int ping_start(ping_t *p, const char *target)
{
    memset(p, 0, sizeof *p);
    p->fd = -1;
    snprintf(p->target, sizeof p->target, "%s", target);
    struct in_addr a;
    if (inet_pton(AF_INET, target, &a) != 1)
        return -EINVAL;
    /* Unprivileged ICMP "ping socket" first, raw socket as fallback. */
    p->fd = socket(AF_INET, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, IPPROTO_ICMP);
    if (p->fd < 0) {
        p->fd = socket(AF_INET, SOCK_RAW | SOCK_NONBLOCK | SOCK_CLOEXEC, IPPROTO_ICMP);
        p->raw = 1;
    }
    if (p->fd < 0)
        return -errno;
    p->ident = (uint16_t)(getpid() & 0xffff);
    p->min_ms = 1e9;
    return 0;
}

int ping_send(ping_t *p)
{
    if (p->fd < 0)
        return -EBADF;
    uint8_t pkt[sizeof(struct icmphdr) + 32];
    memset(pkt, 0, sizeof pkt);
    struct icmphdr *h = (struct icmphdr *)pkt;
    h->type = ICMP_ECHO;
    h->un.echo.id = htons(p->ident); /* kernel rewrites this for ping sockets */
    h->un.echo.sequence = htons(p->seq);
    memcpy(pkt + sizeof *h, "CardputerZero LinkProbe ping....", 32);
    h->checksum = csum(pkt, sizeof pkt);

    struct sockaddr_in dst = {.sin_family = AF_INET};
    inet_pton(AF_INET, p->target, &dst.sin_addr);
    p->sent_at[p->seq % 64] = net_now();
    if (sendto(p->fd, pkt, sizeof pkt, 0, (struct sockaddr *)&dst, sizeof dst) < 0)
        return -errno;
    p->seq++;
    p->sent++;
    return 0;
}

void ping_poll(ping_t *p)
{
    if (p->fd < 0)
        return;
    uint8_t buf[1500];
    for (;;) {
        ssize_t n = recv(p->fd, buf, sizeof buf, 0);
        if (n <= 0)
            return;
        const uint8_t *icmp = buf;
        size_t len = (size_t)n;
        if (p->raw) { /* raw sockets include the IP header */
            size_t ihl = (size_t)(buf[0] & 0x0f) * 4;
            if (len < ihl + sizeof(struct icmphdr))
                continue;
            icmp += ihl;
            len -= ihl;
        }
        if (len < sizeof(struct icmphdr))
            continue;
        const struct icmphdr *h = (const struct icmphdr *)icmp;
        if (h->type != ICMP_ECHOREPLY)
            continue;
        if (p->raw && ntohs(h->un.echo.id) != p->ident)
            continue;
        uint16_t seq = ntohs(h->un.echo.sequence);
        if ((uint16_t)(p->seq - seq) > 64)
            continue; /* stale */
        double ms = (net_now() - p->sent_at[seq % 64]) * 1000.0;
        p->received++;
        p->last_ms = ms;
        p->sum_ms += ms;
        if (ms < p->min_ms) p->min_ms = ms;
        if (ms > p->max_ms) p->max_ms = ms;
    }
}

void ping_stop(ping_t *p)
{
    if (p->fd >= 0)
        close(p->fd);
    p->fd = -1;
}

int ping_bind_iface(ping_t *p, const char *ifname)
{
    if (p->fd < 0)
        return -EBADF;
    if (setsockopt(p->fd, SOL_SOCKET, SO_BINDTODEVICE, ifname, (socklen_t)strlen(ifname) + 1) < 0)
        return -errno;
    return 0;
}
