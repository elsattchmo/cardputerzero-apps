#include "../main/smooth.h"
#include <assert.h>
#include <stdio.h>

static uint16_t canvas[800*480], original[480*288], row[800];

static void verify(void)
{
    for (int y=0; y<480; y++) for (int x=0; x<800; x++)
        assert(canvas[800*y+x] == original[((y*3+1)/5)*480+(x*3+1)/5]);
}

int main(void)
{
    for (int i=0; i<480*288; ++i) original[i] = (uint16_t)(i*31+13);
    smooth_blit(canvas, row, 160, 0, 480, 288, original, 0);
    verify();
    smooth_blit(canvas, row, 0, 0, 800, 480, NULL, 0);
    for (int i=0; i<800*480; i++) assert(!canvas[i]);
    for (int y=0; y<288; ++y) for (int x=0; x<480; x+=16)
        smooth_blit(canvas, row, 160+x, y, 16, 1, original+480*y+x, 0);
    verify();
    smooth_blit(canvas, row, 639, 287, 1, 1, NULL, 0xffff);
    original[480*288-1]=0xffff;
    verify();
    puts("smooth: all 384000 pixels match");
}
