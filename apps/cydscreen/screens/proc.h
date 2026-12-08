/* The launcher's dealings with processes: the memory floor and closing an app with everything it started. */
#ifndef CYD_PROC_H
#define CYD_PROC_H

#include <stdbool.h>
#include <stddef.h>
#include <sys/types.h>

#define MEM_FLOOR_KB 81920

bool mem_ok(long mem_available_kb); /* >= MEM_FLOOR_KB */
/* "Not enough memory: close <cp0_app> first", "an app" when cp0_app is NULL or "" */
void mem_msg(char *out, size_t n, const char *cp0_app);
long mem_available_kb(void);        /* MemAvailable from /proc/meminfo, -1 unknown */
/* SIGTERM to root (our child) and its descendants, SIGKILL to those left after grace_ms; reaps root. */
void kill_tree(pid_t root, int grace_ms);
/* the same for every process under the caller (its children and what they started), one shared grace_ms; reaps them */
void kill_children(int grace_ms);

#endif
