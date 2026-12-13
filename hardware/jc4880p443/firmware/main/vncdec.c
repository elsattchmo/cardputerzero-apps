/* The VNC viewer's compressed encodings, on the cast task: Tight (fill, JPEG by the hardware decoder, zlib "basic" with
 * the copy and palette filters) and ZRLE, both into vnc_fb at 16 bpp (TPIXEL = CPIXEL = 2 bytes, little-endian).
 * Each zlib stream (Tight 0-3, ZRLE 4) keeps its state for the whole connection: a rect's compressed bytes are read
 * whole into cbuf (PSRAM, grow-only, at most 8 MB), then pulled through the ROM's tinfl into the stream's 32 KB ring
 * (PSRAM too: the internal RAM is the C6's). Every length from the server is checked: nothing lands outside the rect. */
#include "vnc.h"
#include "cydproto.h"
#include <string.h>
#include "esp_heap_caps.h"
#include "miniz.h"

#define CBUF_MAX (8u << 20)     /* a rect's compressed bytes */
#define TIGHT_MAX 4000000u      /* a Tight compact length: 4 MB (decimal), so its largest, 0x3FFFFF, is over it */
#define RING TINFL_LZ_DICT_SIZE
#define NZS 5                   /* Tight 0-3, ZRLE */

typedef struct { tinfl_decompressor d; uint8_t ring[RING]; size_t rd, wr; int more; } zs;   /* ring[rd, wr): out, not
                                                                                * yet read; more: tinfl holds output */
static zs *zst[NZS];            /* made at a stream's first use, kept (43 KB of PSRAM each) */
static uint8_t *cbuf;
static size_t ccap, clen, cpos;
static zs *cur;                 /* where src_read reads: a stream, or the socket (NULL) */

void vncdec_reset(void)         /* a new connection: every stream fresh, cbuf freed */
{
    for (int i = 0; i < NZS; i++)
        if (zst[i]) { tinfl_init(&zst[i]->d); zst[i]->rd = zst[i]->wr = 0; zst[i]->more = 0; }
    free(cbuf); cbuf = NULL; ccap = clen = cpos = 0;
}

static int bad(const char *what) { return vnc_fail(CYD_VNC_W_PROTOCOL, "%s", what); }

static int load(size_t n)       /* the rect's n compressed bytes into cbuf */
{
    if (n > CBUF_MAX) return bad("Compressed data too big");
    if (n > ccap) {
        free(cbuf); ccap = 0;
        if (!(cbuf = heap_caps_malloc(n, MALLOC_CAP_SPIRAM))) return vnc_fail(CYD_VNC_W_SIZE, "Not enough memory for the compressed data");
        ccap = n;
    }
    clen = n; cpos = 0;
    return vnc_read(cbuf, n);
}

static zs *stream(int i)        /* stream i, made if new; NULL after vnc_fail */
{
    if (!zst[i]) {
        if (!(zst[i] = heap_caps_malloc(sizeof *zst[i], MALLOC_CAP_SPIRAM))) {
            vnc_fail(CYD_VNC_W_SIZE, "Not enough memory for the compressed data");
            return NULL;
        }
        memset(zst[i], 0, sizeof *zst[i]);
        tinfl_init(&zst[i]->d);
    }
    return zst[i];
}

static int inflate_more(zs *z, size_t *out)   /* tinfl over cbuf's rest into the ring; 0 (progress), or -1 (none, or bad) */
{
    if (z->wr == RING) z->rd = z->wr = 0;     /* only when all read: what tinfl still refers to is the ring's last 32 KB */
    size_t in = clen - cpos;
    *out = RING - z->wr;
    tinfl_status s = tinfl_decompress(&z->d, cbuf + cpos, &in, z->ring, z->ring + z->wr, out,
                                      TINFL_FLAG_PARSE_ZLIB_HEADER | TINFL_FLAG_HAS_MORE_INPUT);
    cpos += in; z->wr += *out; z->more = s == TINFL_STATUS_HAS_MORE_OUTPUT;
    return s < 0 || (!in && !*out) ? -1 : 0;
}

static int zs_read(zs *z, uint8_t *dst, size_t n)   /* n bytes out of the stream (the ring's first), or -1 after vnc_fail */
{
    while (n) {
        size_t k = z->wr - z->rd, out;
        if (!k) {
            if (inflate_more(z, &out)) return bad("Bad compressed data from the server");
            continue;
        }
        if (k > n) k = n;
        memcpy(dst, z->ring + z->rd, k);
        z->rd += k; dst += k; n -= k;
    }
    return 0;
}

static int zs_end(zs *z)        /* the rect's last compressed bytes (the sync flush), and what tinfl still holds: no
                                 * more output in them (none carried into the next rect) */
{
    size_t out;
    while (z->rd == z->wr && (cpos < clen || z->more) && !inflate_more(z, &out) && !out) {}
    return z->rd != z->wr || cpos < clen || z->more ? bad("Bad compressed data from the server") : 0;
}

static int src_read(void *dst, size_t n) { return cur ? zs_read(cur, dst, n) : vnc_read(dst, n); }

static void fill(uint16_t *d, int w, int h, uint16_t c)   /* w x h in vnc_fb from d */
{
    for (int j = 0; j < h; j++, d += vnc_fw)
        for (int i = 0; i < w; i++) d[i] = c;
}

static int compact(uint32_t *len)   /* Tight's compact length */
{
    uint8_t b;
    *len = 0;
    for (int i = 0; i < 3; i++) {   /* 7 bits per byte, the high bit says another follows; the third has 8 */
        if (vnc_read(&b, 1)) return -1;
        *len |= (uint32_t)(i < 2 ? b & 0x7F : b) << (7 * i);
        if (i == 2 || !(b & 0x80)) break;
    }
    return *len > TIGHT_MAX ? bad("Compressed data too big") : 0;
}

int vnc_tight(int x, int y, int w, int h)
{
    uint8_t ctl, f = 0;
    uint16_t *d = vnc_fb + (size_t)y * vnc_fw + x, pal[256];
    if (vnc_read(&ctl, 1)) return -1;
    for (int i = 0; i < 4; i++)
        if ((ctl >> i & 1) && zst[i]) { tinfl_init(&zst[i]->d); zst[i]->rd = zst[i]->wr = 0; zst[i]->more = 0; }
    int comp = ctl >> 4;
    if (comp == 8) {                /* fill */
        if (vnc_read(pal, 2)) return -1;
        fill(d, w, h, pal[0]);
        vnc_rects[VNC_RK_FILL]++;
        return 0;
    }
    uint32_t len;
    if (comp == 9) {                /* JPEG, exactly the rect's size; one the decoder refuses isn't fatal (its bytes are read) */
        if (compact(&len) || load(len)) return -1;
        vnc_rects[VNC_RK_JPEG]++;
        if (display_jpeg_decode(cbuf, len, d, vnc_fw, w, h, vnc_jpeg_off) != ESP_OK) vnc_jpeg_bad();   /* the first logged */
        return 0;
    }
    if (comp > 9) return bad("Bad Tight data");
    int n = 0;                      /* basic: palette colours, or 0 (copy) */
    if ((ctl & 0x40) && vnc_read(&f, 1)) return -1;
    if (f == 2) return bad("Tight gradient filter isn't supported");
    if (f > 2) return bad("Bad Tight data");
    if (f == 1) {
        uint8_t m;
        if (vnc_read(&m, 1) || vnc_read(pal, 2 * (m + 1))) return -1;
        n = m + 1;
    }
    vnc_rects[VNC_RK_ZLIB]++;       /* basic (under 12 bytes not compressed, counted here too) */
    size_t row = n == 0 ? (size_t)w * 2 : n == 2 ? (size_t)(w + 7) / 8 : (size_t)w;
    cur = NULL;
    if (row * h >= 12) {            /* under 12 bytes come as they are */
        if (compact(&len) || load(len) || !(cur = stream(comp & 3))) return -1;
    }
    uint8_t b[256];
    for (int j = 0; j < h; j++, d += vnc_fw) {
        if (!n) { if (src_read(d, row)) return -1; continue; }
        for (int i = 0; i < w;) {   /* palette indices, in pieces of at most 256 bytes */
            int k = n == 2 ? (w - i < 2048 ? w - i : 2048) : (w - i < 256 ? w - i : 256);
            if (src_read(b, n == 2 ? (size_t)(k + 7) / 8 : (size_t)k)) return -1;
            for (int t = 0; t < k; t++, i++) {
                int v = n == 2 ? b[t >> 3] >> (7 - (t & 7)) & 1 : b[t];
                if (v >= n) return bad("Bad Tight data");
                d[i] = pal[v];
            }
        }
    }
    return cur ? zs_end(cur) : 0;
}

static int run(int left, int *len)   /* a ZRLE run length: bytes summed while 255, plus 1; at most left */
{
    uint8_t b;
    *len = 1;
    do {
        if (src_read(&b, 1)) return -1;
        *len += b;
        if (*len > left) return bad("Bad ZRLE data");
    } while (b == 255);
    return 0;
}

int vnc_zrle(int x, int y, int w, int h)
{
    uint8_t l[4];
    if (vnc_read(l, 4) || load((size_t)l[0] << 24 | (size_t)l[1] << 16 | (size_t)l[2] << 8 | l[3]) || !(cur = stream(4)))
        return -1;
    vnc_rects[VNC_RK_ZLIB]++;
    uint16_t pal[127];
    for (int ty = 0; ty < h; ty += 64)
        for (int tx = 0; tx < w; tx += 64) {
            int tw = w - tx < 64 ? w - tx : 64, th = h - ty < 64 ? h - ty : 64;
            uint16_t *t = vnc_fb + (size_t)(y + ty) * vnc_fw + x + tx;
            uint8_t sub, b[32];
            if (src_read(&sub, 1)) return -1;
            if (sub == 0) {                         /* raw */
                for (int j = 0; j < th; j++)
                    if (src_read(t + (size_t)j * vnc_fw, (size_t)tw * 2)) return -1;
            } else if (sub == 1) {                  /* solid */
                if (src_read(pal, 2)) return -1;
                fill(t, tw, th, pal[0]);
            } else if (sub <= 16) {                 /* packed palette: 1, 2 or 4 bits per index, rows padded to a byte */
                int bits = sub == 2 ? 1 : sub <= 4 ? 2 : 4;
                if (src_read(pal, 2 * sub)) return -1;
                for (int j = 0; j < th; j++) {
                    if (src_read(b, (size_t)(tw * bits + 7) / 8)) return -1;
                    for (int i = 0; i < tw; i++) {
                        int v = b[i * bits >> 3] >> (8 - bits - (i * bits & 7)) & ((1 << bits) - 1);
                        if (v >= sub) return bad("Bad ZRLE data");
                        t[(size_t)j * vnc_fw + i] = pal[v];
                    }
                }
            } else if (sub == 128 || sub >= 130) {  /* plain RLE, or palette RLE (palette sub - 128) */
                int np = sub - 128, len;
                if (np && src_read(pal, 2 * np)) return -1;
                for (int p = 0, total = tw * th; p < total;) {
                    uint16_t c;
                    if (!np) {
                        if (src_read(&c, 2) || run(total - p, &len)) return -1;
                    } else {
                        if (src_read(b, 1)) return -1;
                        int v = b[0] & 0x7F;
                        if (v >= np) return bad("Bad ZRLE data");
                        c = pal[v]; len = 1;
                        if ((b[0] & 0x80) && run(total - p, &len)) return -1;
                    }
                    for (; len--; p++) t[(size_t)(p / tw) * vnc_fw + p % tw] = c;
                }
            } else return bad("Bad ZRLE data");
        }
    return zs_end(cur);
}
