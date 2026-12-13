#pragma once
#include "FreeRTOS.h"
#include <stdlib.h>
static inline SemaphoreHandle_t xSemaphoreCreateMutex(void)
{
    pthread_mutexattr_t a; pthread_mutexattr_init(&a); pthread_mutexattr_settype(&a, PTHREAD_MUTEX_RECURSIVE);
    pthread_mutex_t *m = malloc(sizeof *m); pthread_mutex_init(m, &a); return m;
}
#define xSemaphoreTake(m, t) pthread_mutex_lock(m)
#define xSemaphoreGive(m) pthread_mutex_unlock(m)
