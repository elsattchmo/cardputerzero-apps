/* Last on/off state, saved by the daemon so a crash or reboot can resume. */
#ifndef JB_STATE_H
#define JB_STATE_H

#include "../../../lanprobe/src/lan/config.h"

typedef struct { int ap, routing; char active[LAN_MAX_PROFILES][24]; int n_active; } jb_last_t;

/* Missing file: all off, returns 0. Malformed: all off, returns -1 (caller logs). */
int jb_last_load(const char *path, jb_last_t *l);
/* Atomic (tmp + fsync + rename). 0 ok, -1 on error or an invalid profile name. */
int jb_last_save(const char *path, const jb_last_t *l);

#endif
