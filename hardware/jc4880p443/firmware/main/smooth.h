#pragma once
#include <stdint.h>
#include <string.h>

/* The PPA rounds 5/3 down to 26/16. Map source pixel boundaries instead:
 * every three pixels become five, with the two outer samples repeated.
 * Coordinates are in the 800-wide host canvas. VIEW centres the 480 columns.
 * The caller serialises access to the line buffer with the RX mutex. */
static inline int smooth_edge(int v) { return (5 * v + 1) / 3; }

static inline void smooth_blit(uint16_t *dst, uint16_t *line, int x, int y, int w, int h,
                               const uint16_t *src, uint16_t fill)
{
    int a = x < 160 ? 160 : x, b = x + w > 640 ? 640 : x + w;
    if (a >= b || y < 0 || y >= 288) return;
    int left = smooth_edge(a - 160), right = smooth_edge(b - 160);
    for (int j = y; j < y + h && j < 288; ++j) {
        if (src && a == 160 && b == 640) {
            const uint16_t *p = src + (j - y) * w + a - x;
            for (int i = 0; i < 800; i += 5, p += 3) {
                line[i] = line[i+1] = p[0];
                line[i+2] = p[1];
                line[i+3] = line[i+4] = p[2];
            }
        } else if (src || j == y) {
            for (int i = a; i < b; ++i) {
                uint16_t v = src ? src[(j-y)*w + i-x] : fill;
                for (int k = smooth_edge(i-160); k < smooth_edge(i-159); ++k) line[k] = v;
            }
        }
        for (int r = smooth_edge(j); r < smooth_edge(j+1); ++r)
            memcpy(dst + 800*r + left, line + left, (right-left)*sizeof(*line));
    }
}
