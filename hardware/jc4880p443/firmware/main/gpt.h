/* A GPT-partitioned card's FAT partition (FatFs here is built without FF_LBA64, so it can't read GPT itself) */
#pragma once
#include <stdint.h>

/* Reads one 512-byte sector into buf: 0 on success */
typedef int (*gpt_read_fn)(uint32_t lba, uint8_t *buf);

/* A protective MBR (type 0xEE) at sector 0 and a valid GPT header at LBA 1: the first Microsoft Basic Data partition,
 * else the first used entry, inside the disk's disk_n sectors and below 2^32. buf: 512 bytes for rd. 0 on success. */
int gpt_find(uint8_t *buf, gpt_read_fn rd, uint32_t disk_n, uint32_t *start, uint32_t *n);
