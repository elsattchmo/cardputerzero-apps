/* cpzvfb's screen modes: plain C, no includes, shared by the kernel module and the user-space test. */
#ifndef CPZVFB_MODES_H
#define CPZVFB_MODES_H

struct cpzvfb_mode { unsigned w, h; };

#define CPZVFB_DEFAULT_W 320
#define CPZVFB_DEFAULT_H 170

static const struct cpzvfb_mode cpzvfb_modes[] = {{CPZVFB_DEFAULT_W, CPZVFB_DEFAULT_H}, {320, 240}, {800, 480}}; /* [0] is the default */

#define CPZVFB_MAX_BYTES (800u * 480u * 2u)

/* index of the listed mode w x h, or -1 */
static inline int cpzvfb_find_mode(unsigned w, unsigned h)
{
	unsigned i;

	for (i = 0; i < sizeof(cpzvfb_modes) / sizeof(cpzvfb_modes[0]); i++)
		if (cpzvfb_modes[i].w == w && cpzvfb_modes[i].h == h)
			return (int)i;
	return -1;
}

#endif
