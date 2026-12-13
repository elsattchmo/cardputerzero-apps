#pragma once
#include <stdint.h>
#include <pthread.h>
#include <unistd.h>
typedef pthread_mutex_t *SemaphoreHandle_t;
#define portMAX_DELAY 0xFFFFFFFF
#define pdTRUE 1
#define pdPASS 1
#define pdMS_TO_TICKS(ms) (ms)
