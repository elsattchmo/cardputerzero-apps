/* gpt.h: pure C, no IDF (test/gpt_test builds it natively) */
#include "gpt.h"
#include <string.h>

static uint32_t u32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static uint64_t u64(const uint8_t *p) { return u32(p) | (uint64_t)u32(p + 4) << 32; }

static uint32_t crc32(const uint8_t *p, uint32_t n)   /* the GPT header's (IEEE, reflected) */
{
    uint32_t c = 0xFFFFFFFF;
    while (n--) { c ^= *p++; for (int k = 0; k < 8; k++) c = c >> 1 ^ (0xEDB88320 & -(c & 1)); }
    return ~c;
}

/* EBD0A0A2-B9E5-4433-87C0-68B6B72699C7 as it is on disk */
static const uint8_t BASIC_DATA[16] = { 0xA2, 0xA0, 0xD0, 0xEB, 0xE5, 0xB9, 0x33, 0x44, 0x87, 0xC0, 0x68, 0xB6, 0xB7, 0x26, 0x99, 0xC7 };
static const uint8_t UNUSED[16];

int gpt_find(uint8_t *buf, gpt_read_fn rd, uint32_t disk_n, uint32_t *start, uint32_t *n)
{
    if (rd(0, buf) || buf[510] != 0x55 || buf[511] != 0xAA) return -1;
    int prot = 0;
    for (int i = 0; i < 4; i++) prot |= buf[446 + 16 * i + 4] == 0xEE;
    if (!prot || rd(1, buf) || memcmp(buf, "EFI PART", 8)) return -1;
    uint32_t hsz = u32(buf + 12), hcrc = u32(buf + 16);
    if (hsz < 92 || hsz > 512 || u64(buf + 24) != 1) return -1;
    memset(buf + 16, 0, 4);
    if (crc32(buf, hsz) != hcrc) return -1;
    uint64_t pt = u64(buf + 72);
    uint32_t num = u32(buf + 80), esz = u32(buf + 84);
    /* entries a power-of-two multiple of 128 bytes, up to a sector: none straddles two sectors */
    if (pt < 2 || pt >= disk_n || esz < 128 || esz > 512 || (esz & (esz - 1)) || num == 0 || num > 4096) return -1;
    uint32_t per = 512 / esz, sectors = (num + per - 1) / per;
    if (pt + sectors > disk_n) return -1;
    uint64_t first = 0, last = 0;
    for (uint32_t i = 0; i < num; i++) {
        const uint8_t *e = buf + i % per * esz;
        if (i % per == 0 && rd((uint32_t)pt + i / per, buf)) return -1;
        if (!memcmp(e, UNUSED, 16)) continue;
        uint64_t f = u64(e + 32), l = u64(e + 40);
        if (f < 1 || l < f || l >= disk_n) continue;   /* outside the card: not ours to mount */
        int basic = !memcmp(e, BASIC_DATA, 16);
        if (!first || basic) { first = f; last = l; }
        if (basic) break;
    }
    if (!first) return -1;
    *start = (uint32_t)first;
    *n = (uint32_t)(last - first + 1);
    return 0;
}
