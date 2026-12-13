#pragma once
#include <stddef.h>
#include <stdint.h>
void logbuf_init(void);   /* first thing in app_main: every later ESP_LOG line is also kept in a 16 KB RAM ring */
/* copies up to max bytes of the log from absolute offset `from` (moved up to the oldest byte kept); *start is where
 * the copy began, *end the total written so far */
size_t logbuf_read(uint32_t from, uint8_t *out, size_t max, uint32_t *start, uint32_t *end);
