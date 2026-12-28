#pragma once
#include <stdint.h>

/* Timestamps in thirds of a microsecond keep the 30 Hz clock exact. */
#define PACE_SLOTS 4
#define PACE_STEP 100000
typedef struct {
    int64_t due3;
    unsigned head, count, drops;
} pace_clock;

static inline unsigned pace_push(pace_clock *q, int64_t us)
{
    if (!q->count && (!q->due3 || 3*us > q->due3 + 6*PACE_STEP))
        q->due3 = 3*us + 3*PACE_STEP;
    if (q->count == PACE_SLOTS) {
        q->head = (q->head + 1) % PACE_SLOTS;
        q->count--;
        q->drops++;
    }
    unsigned slot = (q->head + q->count) % PACE_SLOTS;
    q->count++;
    return slot;
}

static inline int pace_pop(pace_clock *q, int64_t us)
{
    if (!q->count || 3*us < q->due3) return -1;
    unsigned slot = q->head;
    q->head = (q->head + 1) % PACE_SLOTS;
    q->count--;
    q->due3 += PACE_STEP;
    /* Never burst stale frames after a blocked display or an empty queue. */
    if (q->due3 < 3*us + PACE_STEP/2) q->due3 = 3*us + PACE_STEP;
    return (int)slot;
}
