#include "../main/pace.h"
#include <assert.h>
#include <stdio.h>

int main(void)
{
    pace_clock q = {0};
    assert(pace_pop(&q, 0) == -1);
    for (int i = 0; i < 4; i++) assert(pace_push(&q, i*31000) == (unsigned)i);
    assert(pace_pop(&q, 99999) == -1);
    assert(pace_pop(&q, 100000) == 0);
    assert(pace_pop(&q, 133333) == -1);
    assert(pace_pop(&q, 133334) == 1);
    assert(pace_pop(&q, 166667) == 2);
    assert(pace_pop(&q, 200000) == 3);
    assert(!q.count);
    pace_push(&q, 260000);
    assert(pace_pop(&q, 260000) == 0);
    pace_push(&q, 260001);
    assert(pace_pop(&q, 260002) == -1);
    assert(pace_pop(&q, 293334) == 1);
    for (int i = 0; i < 5; i++) pace_push(&q, 900000+i);
    assert(q.count == 4 && q.drops == 1);
    assert(pace_pop(&q, 999999) == -1);
    assert(pace_pop(&q, 1000000) == 3);
    q = (pace_clock){0};
    for (int64_t i=0;i<18000;i++) {
        int64_t at = 100000+(i*100000+2)/3;
        pace_push(&q, at-100000);
        assert(pace_pop(&q, at-1) == -1);
        assert(pace_pop(&q, at) == i%4);
    }
    puts("pace: startup, jitter, starvation, overflow, resume and 10 minute clock passed");
}
