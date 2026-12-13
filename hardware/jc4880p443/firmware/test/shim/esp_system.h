#pragma once
#include <stdlib.h>
#include <stdio.h>
static inline void esp_restart(void) { fprintf(stderr, "RESTART\n"); exit(42); }
