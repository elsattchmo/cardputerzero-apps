/* A one-line client for the cydscreen service's control socket (/run/cydscreen/app.sock). */
#ifndef APPSOCK_H
#define APPSOCK_H
#include <stddef.h>

/* Sends json_line (one JSON object, no newline) and reads the one-line reply into reply (NUL ended, newline dropped).
 * 0: reply holds the service's answer. -1: no answer; reply holds a short reason ("no socket", "timeout", ...).
 * timeout_ms bounds the whole exchange, so the screen never waits longer. The path is CYDSCREEN_SOCK if set. */
int appsock_ask(const char *json_line, char *reply, size_t n, int timeout_ms);

#endif
