#pragma once
#include "FreeRTOS.h"
#include <errno.h>
#include <stdlib.h>
#include <time.h>
#define vTaskDelay(ms) usleep((ms) * 1000)

/* each task its own notify counter (cyd.c's flush task, vnc.c's cast task); the main thread has one too. Weak: one
 * copy across the translation units that include this */
typedef struct sim_task *TaskHandle_t;
struct sim_task { void (*fn)(void *); void *arg; pthread_mutex_t m; pthread_cond_t c; unsigned note; };
__attribute__((weak)) struct sim_task sim_main_task = { NULL, NULL, PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, 0 };
__attribute__((weak)) __thread struct sim_task *sim_self;
static inline void *sim_task_run(void *t) { struct sim_task *s = t; sim_self = s; s->fn(s->arg); return NULL; }
static inline int xTaskCreate(void (*fn)(void *), const char *name, int stack, void *arg, int prio, TaskHandle_t *h)
{
    (void)name; (void)stack; (void)prio;
    struct sim_task *t = calloc(1, sizeof *t);
    t->fn = fn; t->arg = arg;
    pthread_mutex_init(&t->m, NULL); pthread_cond_init(&t->c, NULL);
    if (h) *h = t;
    pthread_t th;
    if (pthread_create(&th, NULL, sim_task_run, t)) return 0;
    pthread_detach(th);
    return 1;
}
static inline void vTaskDelete(TaskHandle_t h)   /* only a task itself (NULL), as the firmware uses it */
{ (void)h; struct sim_task *s = sim_self; sim_self = NULL; free(s); pthread_exit(NULL); }
static inline unsigned uxTaskGetStackHighWaterMark(TaskHandle_t h) { (void)h; return 0; }   /* the board logs it */
static inline void xTaskNotifyGive(TaskHandle_t h)
{ pthread_mutex_lock(&h->m); h->note++; pthread_cond_signal(&h->c); pthread_mutex_unlock(&h->m); }
static inline uint32_t ulTaskNotifyTake(int clear, uint32_t ms)
{
    struct sim_task *s = sim_self ? sim_self : &sim_main_task;
    struct timespec t; clock_gettime(CLOCK_REALTIME, &t);
    t.tv_nsec += (long)(ms % 1000) * 1000000; t.tv_sec += ms / 1000 + t.tv_nsec / 1000000000; t.tv_nsec %= 1000000000;
    pthread_mutex_lock(&s->m);
    while (!s->note && (ms == portMAX_DELAY ? pthread_cond_wait(&s->c, &s->m) : pthread_cond_timedwait(&s->c, &s->m, &t)) != ETIMEDOUT) {}
    uint32_t n = s->note;
    s->note = clear ? 0 : n ? n - 1 : 0;
    pthread_mutex_unlock(&s->m);
    return n;
}

/* The display worker ORs band and whole-frame bits and consumes them together. */
enum { eSetBits = 1 };
static inline int xTaskNotify(TaskHandle_t h, uint32_t bits, int action)
{
    (void)action;
    pthread_mutex_lock(&h->m);
    h->note |= bits;
    pthread_cond_signal(&h->c);
    pthread_mutex_unlock(&h->m);
    return pdPASS;
}
static inline int xTaskNotifyWait(uint32_t entry, uint32_t exit_bits, uint32_t *bits, uint32_t ms)
{
    (void)entry; (void)exit_bits; /* used with 0, UINT32_MAX */
    *bits = ulTaskNotifyTake(pdTRUE, ms);
    return *bits != 0;
}
