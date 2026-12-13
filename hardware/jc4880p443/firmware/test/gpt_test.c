/* main/gpt.c natively: canned protective MBR + GPT header + entries. make -C hardware/jc4880p443/firmware/test gpt_test && ./gpt_test */
#include "gpt.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#define DISK_N 1000000
static uint8_t disk[40][512];   /* LBA 0..39: the MBR, the header and the entries; anything above reads as zeros */

static int rd(uint32_t lba, uint8_t *buf)
{
    if (lba >= DISK_N) return -1;
    if (lba < 40) memcpy(buf, disk[lba], 512); else memset(buf, 0, 512);
    return 0;
}

static void put32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> 8 * i); }
static void put64(uint8_t *p, uint64_t v) { put32(p, (uint32_t)v); put32(p + 4, (uint32_t)(v >> 32)); }
static uint32_t crc32(const uint8_t *p, uint32_t n)
{
    uint32_t c = 0xFFFFFFFF;
    while (n--) { c ^= *p++; for (int k = 0; k < 8; k++) c = c >> 1 ^ (0xEDB88320 & -(c & 1)); }
    return ~c;
}
static const uint8_t BASIC[16] = { 0xA2, 0xA0, 0xD0, 0xEB, 0xE5, 0xB9, 0x33, 0x44, 0x87, 0xC0, 0x68, 0xB6, 0xB7, 0x26, 0x99, 0xC7 };
static const uint8_t ESP[16] = { 0x28, 0x73, 0x2A, 0xC1, 0x1F, 0xF8, 0xD2, 0x11, 0xBA, 0x4B, 0x00, 0xA0, 0xC9, 0x3E, 0xC9, 0x3B };

static void entry(unsigned i, const uint8_t *type, uint64_t first, uint64_t last)
{
    uint8_t *e = disk[2 + i / 4] + i % 4 * 128;
    memcpy(e, type, 16);
    put64(e + 32, first); put64(e + 40, last);
}

static void card(void)   /* sgdisk-like: 128 entries of 128 bytes at LBA 2 */
{
    memset(disk, 0, sizeof disk);
    disk[0][446 + 4] = 0xEE; put32(disk[0] + 446 + 8, 1); put32(disk[0] + 446 + 12, DISK_N - 1);
    disk[0][510] = 0x55; disk[0][511] = 0xAA;
    uint8_t *h = disk[1];
    memcpy(h, "EFI PART", 8); put32(h + 8, 0x10000); put32(h + 12, 92);
    put64(h + 24, 1); put64(h + 32, DISK_N - 1); put64(h + 40, 34); put64(h + 48, DISK_N - 34);
    put64(h + 72, 2); put32(h + 80, 128); put32(h + 84, 128);
}
static void seal(void) { put32(disk[1] + 16, 0); put32(disk[1] + 16, crc32(disk[1], 92)); }

int main(void)
{
    uint8_t buf[512];
    uint32_t s = 0, n = 0;

    card(); entry(0, BASIC, 2048, DISK_N - 34); seal();   /* the user's card: one Basic Data partition */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) == 0 && s == 2048 && n == DISK_N - 34 - 2048 + 1);

    card(); entry(0, ESP, 2048, 4095); entry(5, BASIC, 8192, 9999); seal();   /* Basic Data wins, in the 2nd sector */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) == 0 && s == 8192 && n == 1808);

    card(); entry(1, ESP, 40, 99); seal();   /* no Basic Data: the first used entry */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) == 0 && s == 40 && n == 60);

    card(); entry(0, BASIC, 2048, DISK_N); entry(1, BASIC, 100, 199); seal();   /* past the card's end: skipped */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) == 0 && s == 100 && n == 100);

    card(); entry(0, BASIC, 2048, 4095); seal(); disk[1][40] ^= 1;   /* header CRC wrong */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) != 0);

    card(); entry(0, BASIC, 2048, 4095); disk[0][446 + 4] = 0x0C; seal();   /* an MBR card (FAT32 LBA): not GPT */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) != 0);

    card(); entry(0, BASIC, 2048, 4095); put32(disk[1] + 84, 96); seal();   /* odd entry size */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) != 0);

    card(); seal();   /* no partitions */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) != 0);

    memset(disk, 0, sizeof disk);   /* blank / superfloppy without the signature */
    assert(gpt_find(buf, rd, DISK_N, &s, &n) != 0);

    puts("gpt_test: ok");
    return 0;
}
