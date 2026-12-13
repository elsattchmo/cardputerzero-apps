#pragma once
#include <stdlib.h>
#define MALLOC_CAP_SPIRAM 0
#define heap_caps_malloc(n, c) malloc(n)
#define MALLOC_CAP_INTERNAL 0
#define MALLOC_CAP_DMA 0
#define heap_caps_get_free_size(c) ((size_t)1 << 20)   /* plenty: a cast starts */
#define heap_caps_get_largest_free_block(c) ((size_t)1 << 20)
