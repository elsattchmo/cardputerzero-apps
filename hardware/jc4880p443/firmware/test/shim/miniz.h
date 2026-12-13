#pragma once
#include <zlib.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
/* the ROM's tinfl, over zlib: mem_to_mem for ZRECT; tinfl_decompress (a streaming inflate into the caller's ring) for
 * the VNC viewer's zlib streams */
#define TINFL_FLAG_PARSE_ZLIB_HEADER 1
#define TINFL_FLAG_HAS_MORE_INPUT 2
#define TINFL_LZ_DICT_SIZE 32768
typedef enum { TINFL_STATUS_FAILED = -1, TINFL_STATUS_DONE = 0, TINFL_STATUS_NEEDS_MORE_INPUT = 1, TINFL_STATUS_HAS_MORE_OUTPUT = 2 } tinfl_status;
typedef struct { int m_state, live; z_stream z; } tinfl_decompressor;   /* zeroed before its first tinfl_init */
#define tinfl_init(r) do { (r)->m_state = 0; } while (0)

static inline size_t tinfl_decompress_mem_to_mem(void *out, size_t out_len, const void *in, size_t in_len, int flags)
{
    (void)flags; uLongf n = out_len;
    return uncompress(out, &n, in, in_len) == Z_OK ? n : (size_t)-1;
}

static inline tinfl_status tinfl_decompress(tinfl_decompressor *r, const uint8_t *in, size_t *in_n, uint8_t *out_start,
                                            uint8_t *out_next, size_t *out_n, uint32_t flags)
{
    (void)out_start; (void)flags;   /* zlib keeps its own window */
    if (!r->m_state) {
        if (r->live) inflateReset(&r->z);
        else { memset(&r->z, 0, sizeof r->z); if (inflateInit(&r->z) != Z_OK) return TINFL_STATUS_FAILED; r->live = 1; }
        r->m_state = 1;
    }
    r->z.next_in = (Bytef *)in; r->z.avail_in = (uInt)*in_n;
    r->z.next_out = out_next; r->z.avail_out = (uInt)*out_n;
    int e = inflate(&r->z, Z_SYNC_FLUSH);
    *in_n -= r->z.avail_in; *out_n -= r->z.avail_out;
    if (e == Z_STREAM_END) return TINFL_STATUS_DONE;
    if (e != Z_OK && e != Z_BUF_ERROR) return TINFL_STATUS_FAILED;
    return r->z.avail_out ? TINFL_STATUS_NEEDS_MORE_INPUT : TINFL_STATUS_HAS_MORE_OUTPUT;
}
