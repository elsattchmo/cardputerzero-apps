#include <stdio.h>
#include "../kmod/cpzvfb_modes.h"

static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)

int main(void)
{
	unsigned i;

	CHECK(cpzvfb_find_mode(320, 170) == 0);
	CHECK(cpzvfb_find_mode(320, 240) == 1);
	CHECK(cpzvfb_find_mode(800, 480) == 2);
	CHECK(cpzvfb_find_mode(480, 800) == -1);
	CHECK(cpzvfb_find_mode(320, 171) == -1);
	CHECK(cpzvfb_modes[0].w == CPZVFB_DEFAULT_W && cpzvfb_modes[0].h == CPZVFB_DEFAULT_H);
	CHECK(CPZVFB_MAX_BYTES == 768000);
	for (i = 0; i < sizeof(cpzvfb_modes) / sizeof(cpzvfb_modes[0]); i++)
		CHECK(cpzvfb_modes[i].w * cpzvfb_modes[i].h * 2u <= CPZVFB_MAX_BYTES);
	printf(fails ? "test_vfbmodes: %d FAILED\n" : "test_vfbmodes: all passed\n", fails);
	return fails != 0;
}
