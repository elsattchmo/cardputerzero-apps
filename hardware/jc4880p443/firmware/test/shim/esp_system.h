#pragma once
#include <stdlib.h>
#include <stdio.h>
#define ESP_RST_SW 3
static inline int esp_reset_reason(void) { return 1; } /* simulator always cold boots */
static inline void esp_restart(void) { fprintf(stderr, "RESTART\n"); exit(42); }
